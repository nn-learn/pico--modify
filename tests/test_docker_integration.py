import subprocess

import pytest

from pico.docker_environment import DockerEnvironment, SandboxConfig


pytestmark = pytest.mark.docker_integration

_IMAGE = "pico-sandbox:local"
_PREREQUISITE_TIMEOUT_SECONDS = 5
_COMMAND_TIMEOUT_SECONDS = 10


def _require_command(command, description):
    try:
        completed = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=_PREREQUISITE_TIMEOUT_SECONDS,
            shell=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        pytest.skip(f"{description} unavailable: {exc}")
    if completed.returncode != 0:
        detail = completed.stderr.strip() or completed.stdout.strip()
        pytest.skip(f"{description} unavailable: {detail or 'command failed'}")


@pytest.fixture(scope="module", autouse=True)
def require_docker_sandbox_image():
    _require_command(["docker", "version"], "Docker daemon")
    _require_command(
        ["docker", "image", "inspect", _IMAGE],
        f"Docker image {_IMAGE}",
    )


def _docker_environment(workspace):
    return DockerEnvironment(workspace, config=SandboxConfig(image=_IMAGE))


def _assert_container_absent(container_name):
    completed = subprocess.run(
        [
            "docker",
            "ps",
            "-a",
            "--filter",
            f"name={container_name}",
            "--format",
            "{{.Names}}",
        ],
        capture_output=True,
        text=True,
        timeout=_PREREQUISITE_TIMEOUT_SECONDS,
        shell=False,
    )
    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.strip() == ""


def test_sandbox_executes_python_command(tmp_path):
    result = _docker_environment(tmp_path).execute_shell(
        'python -c "print(\'sandbox-ok\')"',
        timeout=_COMMAND_TIMEOUT_SECONDS,
    )

    assert result.exit_code == 0
    assert result.stdout.strip() == "sandbox-ok"
    assert result.timed_out is False


def test_sandbox_persists_workspace_writes(tmp_path):
    result = _docker_environment(tmp_path).execute_shell(
        "python -c \"from pathlib import Path; "
        "Path('sandbox-write.txt').write_text('persisted', encoding='utf-8')\"",
        timeout=_COMMAND_TIMEOUT_SECONDS,
    )

    assert result.exit_code == 0
    assert (tmp_path / "sandbox-write.txt").read_text(encoding="utf-8") == "persisted"


def test_sandbox_default_network_has_no_eth0(tmp_path):
    result = _docker_environment(tmp_path).execute_shell(
        'python -c "from pathlib import Path; '
        "print(int(Path('/sys/class/net/eth0').exists()))\"",
        timeout=_COMMAND_TIMEOUT_SECONDS,
    )

    assert result.exit_code == 0
    assert result.stdout.strip() == "0"
    assert result.metadata["network"] == "none"


def test_sandbox_approved_network_uses_bridge_with_eth0(tmp_path):
    result = _docker_environment(tmp_path).execute_shell(
        'python -c "from pathlib import Path; '
        "print(int(Path('/sys/class/net/eth0').exists()))\"",
        timeout=_COMMAND_TIMEOUT_SECONDS,
        network=True,
    )

    assert result.exit_code == 0
    assert result.stdout.strip() == "1"
    assert result.metadata["network"] == "bridge"


def test_sandbox_discards_container_global_state_between_commands(tmp_path):
    environment = _docker_environment(tmp_path)
    created = environment.execute_shell(
        'python -c "from pathlib import Path; '
        "Path('/tmp/pico-global-state').write_text('present', encoding='utf-8')\"",
        timeout=_COMMAND_TIMEOUT_SECONDS,
    )
    observed = environment.execute_shell(
        'python -c "from pathlib import Path; '
        "print(int(Path('/tmp/pico-global-state').exists()))\"",
        timeout=_COMMAND_TIMEOUT_SECONDS,
    )

    assert created.exit_code == 0
    assert observed.exit_code == 0
    assert observed.stdout.strip() == "0"
    assert created.metadata["container_name"] != observed.metadata["container_name"]


def test_sandbox_success_leaves_no_surviving_container(tmp_path):
    result = _docker_environment(tmp_path).execute_shell(
        "true",
        timeout=_COMMAND_TIMEOUT_SECONDS,
    )

    assert result.exit_code == 0
    _assert_container_absent(result.metadata["container_name"])


def test_sandbox_timeout_returns_124_and_removes_container(tmp_path):
    result = _docker_environment(tmp_path).execute_shell(
        'python -c "import time; time.sleep(2)"',
        timeout=1,
    )

    assert result.exit_code == 124
    assert result.timed_out is True
    assert result.metadata["error_code"] == "docker_timeout"

    _assert_container_absent(result.metadata["container_name"])
