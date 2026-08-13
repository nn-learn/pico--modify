import asyncio
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from pico.docker_environment import DockerEnvironment, DockerEnvironmentError, SandboxConfig
from pico.process_protocol import ProcessRequest


def test_sandbox_config_defaults():
    assert SandboxConfig() == SandboxConfig(
        image="pico-sandbox:local",
        cpus=2.0,
        memory_mb=2048,
        pids_limit=128,
        timeout_seconds=120,
    )


@pytest.mark.parametrize(
    "image",
    [
        "--privileged",
        "--network=host",
        "--env=SECRET=x",
        "pico sandbox:local",
        "pico\nsandbox:local",
        "pico\tsandbox:local",
        "registry.example.com//pico:local",
        "/pico:local",
        "pico:local/",
        "Example/Repo:tag",
        "example/Repo:tag",
        "repo::tag",
        "repo:tag:again",
        "registry.example.com:abc/repo:tag",
        "registry.example.com:/repo:tag",
        "registry.example.com:0/repo:tag",
        "registry.example.com:65536/repo:tag",
        "registry.example.com::5000/repo:tag",
    ],
)
def test_sandbox_config_rejects_unsafe_image_references(image):
    with pytest.raises(ValueError, match="image"):
        SandboxConfig(image=image)


@pytest.mark.parametrize(
    "image",
    [
        "pico-sandbox:local",
        "ghcr.io/astral-sh/uv:0.12.0-python3.12-trixie-slim",
        "registry.example.com:5000/project/image:Tag_1",
        f"repository@sha256:{'a' * 64}",
        f"repository:tag@sha256:{'a' * 64}",
    ],
)
def test_build_run_command_accepts_tag_and_digest_image_references(tmp_path, image):
    environment = DockerEnvironment(root=tmp_path, config=SandboxConfig(image=image))

    command = environment.build_run_command("pytest -q")

    image_index = command.index(image)
    assert command[image_index - 1] == "--"
    assert command[image_index + 1 :] == ["bash", "-lc", "pytest -q"]


def test_build_process_command_passes_argv_without_bash(tmp_path):
    environment = DockerEnvironment(root=tmp_path)
    request = ProcessRequest(
        argv=("python", "-c", "print('a;b')"),
        cwd="src",
        env={"PYTHONUTF8": "1"},
        timeout_seconds=20,
    )

    command = environment.build_process_command(request, container_name="pico-process")

    image_index = command.index(environment.config.image)
    assert command[image_index + 1 :] == ["python", "-c", "print('a;b')"]
    assert "bash" not in command[image_index + 1 :]
    assert command[command.index("--workdir") + 1] == "/workspace/src"
    assert "PYTHONUTF8=1" in command


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("image", ""),
        ("image", "   "),
        ("cpus", 0),
        ("cpus", 64.1),
        ("cpus", True),
        ("memory_mb", 127),
        ("memory_mb", 262145),
        ("memory_mb", True),
        ("pids_limit", 15),
        ("pids_limit", 32769),
        ("pids_limit", False),
        ("timeout_seconds", 0),
        ("timeout_seconds", 3601),
        ("timeout_seconds", True),
    ],
)
def test_sandbox_config_rejects_invalid_values(field, value):
    values = {
        "image": "pico-sandbox:local",
        "cpus": 2.0,
        "memory_mb": 2048,
        "pids_limit": 128,
        "timeout_seconds": 120,
    }
    values[field] = value

    with pytest.raises(ValueError):
        SandboxConfig(**values)


def test_build_run_command_has_required_isolation_flags(tmp_path):
    environment = DockerEnvironment(
        root=tmp_path,
        config=SandboxConfig(),
        runner=lambda *args, **kwargs: None,
        name_factory=lambda: "pico-test-call",
    )

    command = environment.build_run_command(
        "pytest -q",
        timeout=120,
        network=False,
        container_name="pico-test-call",
    )

    assert command[:3] == ["docker", "run", "--rm"]
    assert command[command.index("--name") : command.index("--name") + 2] == [
        "--name",
        "pico-test-call",
    ]
    assert command[command.index("--network") : command.index("--network") + 2] == [
        "--network",
        "none",
    ]
    assert "--read-only" in command
    assert command[command.index("--user") : command.index("--user") + 2] == [
        "--user",
        "1000:1000",
    ]
    assert command[command.index("--cpus") : command.index("--cpus") + 2] == [
        "--cpus",
        "2.0",
    ]
    assert command[command.index("--memory") : command.index("--memory") + 2] == [
        "--memory",
        "2048m",
    ]
    assert command[command.index("--pids-limit") : command.index("--pids-limit") + 2] == [
        "--pids-limit",
        "128",
    ]
    assert command[command.index("--cap-drop") : command.index("--cap-drop") + 2] == [
        "--cap-drop",
        "ALL",
    ]
    assert command[
        command.index("--security-opt") : command.index("--security-opt") + 2
    ] == ["--security-opt", "no-new-privileges"]
    assert "/tmp:rw,nosuid,nodev,noexec,size=256m" in command
    assert "/home/pico:rw,nosuid,nodev,size=256m" in command
    assert "pico.managed=true" in command
    assert any("target=/home/pico/.cache/uv" in value for value in command)
    joined = " ".join(command)
    assert "type=bind" in joined
    assert f"source={Path(tmp_path).resolve()}" in joined
    assert "target=/workspace" in joined
    assert "target=/workspace/.venv" in joined
    bind_index = next(
        index
        for index, argument in enumerate(command)
        if "type=bind" in argument
    )
    anonymous_volume_index = next(
        index
        for index, argument in enumerate(command)
        if "target=/workspace/.venv" in argument
    )
    assert bind_index < anonymous_volume_index
    assert command[command.index("--workdir") : command.index("--workdir") + 2] == [
        "--workdir",
        "/workspace",
    ]
    assert command[-5:] == [
        "--",
        "pico-sandbox:local",
        "bash",
        "-lc",
        "pytest -q",
    ]


def test_build_run_command_keeps_shell_payload_as_one_argv_item(tmp_path):
    environment = DockerEnvironment(root=tmp_path)
    payload = 'printf "%s" "$TOKEN"; touch /workspace/result.txt'

    command = environment.build_run_command(payload, timeout=20, network=False)

    assert command[-1] == payload
    assert command[-3:-1] == ["bash", "-lc"]


def test_network_true_changes_only_current_command_to_bridge(tmp_path):
    environment = DockerEnvironment(root=tmp_path, runner=lambda *args, **kwargs: None)
    command = environment.build_run_command(
        "python download.py",
        timeout=20,
        network=True,
        container_name="pico-net-call",
    )
    next_command = environment.build_run_command(
        "pytest -q",
        timeout=20,
        network=False,
        container_name="pico-offline-call",
    )

    index = command.index("--network")
    next_index = next_command.index("--network")
    assert command[index + 1] == "bridge"
    assert next_command[next_index + 1] == "none"


def test_build_run_command_rejects_invalid_workspace_before_building(tmp_path):
    missing_root = tmp_path / "missing"

    with pytest.raises(DockerEnvironmentError) as exc_info:
        DockerEnvironment(root=missing_root)

    assert exc_info.value.code == "invalid_workspace"


def test_docker_environment_rejects_host_filesystem_root(tmp_path):
    host_root = Path(tmp_path.anchor)

    with pytest.raises(DockerEnvironmentError) as exc_info:
        DockerEnvironment(root=host_root)

    assert exc_info.value.code == "invalid_workspace"


def test_docker_environment_rejects_workspace_with_mount_delimiter(tmp_path):
    workspace = tmp_path / "comma,workspace"
    workspace.mkdir()

    with pytest.raises(DockerEnvironmentError, match="comma") as exc_info:
        DockerEnvironment(root=workspace)

    assert exc_info.value.code == "invalid_workspace"


@pytest.mark.parametrize(
    "container_name",
    [
        "--privileged",
        ".hidden",
        "bad name",
        "bad\nname",
        "",
        "a" * 129,
    ],
)
def test_build_run_command_rejects_unsafe_container_names(tmp_path, container_name):
    environment = DockerEnvironment(
        root=tmp_path,
        name_factory=lambda: container_name,
    )

    with pytest.raises(ValueError, match="container_name"):
        environment.build_run_command("pytest -q")


def test_describe_reports_docker_configuration(tmp_path):
    config = SandboxConfig(
        image="example/sandbox:test",
        cpus=1.5,
        memory_mb=512,
        pids_limit=32,
        timeout_seconds=45,
    )
    environment = DockerEnvironment(root=tmp_path, config=config)

    assert environment.describe() == {
        "type": "docker",
        "root": str(tmp_path.resolve()),
        "image": "example/sandbox:test",
        "network_default": "none",
        "cpus": 1.5,
        "memory_mb": 512,
        "pids_limit": 32,
        "timeout_seconds": 45,
        "execution_mode": "command",
        "cache_mode": "read-write",
        "cache_volumes": [
            "pico-cache-0e0ce990799b213c8953-uv",
            "pico-cache-0e0ce990799b213c8953-pip",
            "pico-cache-0e0ce990799b213c8953-npm",
            "pico-cache-0e0ce990799b213c8953-maven",
        ],
    }


def test_preflight_uses_argv_runner_for_version_and_image(tmp_path):
    calls = []
    safe_env = {"PATH": "C:\\safe-docker"}

    def runner(command, **kwargs):
        calls.append((command, kwargs))
        return subprocess.CompletedProcess(command, 0, stdout="ok", stderr="")

    environment = DockerEnvironment(
        root=tmp_path,
        config=SandboxConfig(image="example/sandbox:test"),
        runner=runner,
        shell_env_provider=lambda: safe_env,
    )

    environment.preflight()

    assert calls == [
        (
            ["docker", "version", "--format", "{{.Server.Version}}"],
            {
                "capture_output": True,
                "text": True,
                "shell": False,
                "timeout": 10,
                "env": safe_env,
            },
        ),
        (
            ["docker", "image", "inspect", "example/sandbox:test"],
            {
                "capture_output": True,
                "text": True,
                "shell": False,
                "timeout": 10,
                "env": safe_env,
            },
        ),
    ]


@pytest.mark.parametrize(
    "failure",
    [
        FileNotFoundError(),
        OSError("unavailable"),
        subprocess.TimeoutExpired(["docker", "version"], 10),
    ],
)
def test_preflight_maps_runner_errors_to_docker_unavailable(tmp_path, failure):
    def runner(command, **kwargs):
        raise failure

    environment = DockerEnvironment(root=tmp_path, runner=runner)

    with pytest.raises(DockerEnvironmentError) as exc_info:
        environment.preflight()

    assert exc_info.value.code == "docker_unavailable"


def test_preflight_maps_version_nonzero_to_docker_unavailable(tmp_path):
    environment = DockerEnvironment(
        root=tmp_path,
        runner=lambda *args, **kwargs: SimpleNamespace(returncode=1, stderr="daemon down"),
    )

    with pytest.raises(DockerEnvironmentError) as exc_info:
        environment.preflight()

    assert exc_info.value.code == "docker_unavailable"


def test_preflight_maps_missing_image_to_docker_image_missing(tmp_path):
    results = iter(
        [
            SimpleNamespace(returncode=0, stdout="27.0"),
            SimpleNamespace(returncode=1, stderr="No such image"),
        ]
    )
    environment = DockerEnvironment(
        root=tmp_path,
        runner=lambda *args, **kwargs: next(results),
    )

    with pytest.raises(DockerEnvironmentError) as exc_info:
        environment.preflight()

    assert exc_info.value.code == "docker_image_missing"
    assert "docker build -f Dockerfile.sandbox -t pico-sandbox:local ." in str(exc_info.value)


def test_preflight_missing_custom_image_uses_configured_tag_in_build_command(tmp_path):
    results = iter(
        [
            SimpleNamespace(returncode=0, stdout="27.0"),
            SimpleNamespace(returncode=1, stderr="No such image"),
        ]
    )
    environment = DockerEnvironment(
        root=tmp_path,
        config=SandboxConfig(image="registry.example/team/pico-sandbox:review"),
        runner=lambda *args, **kwargs: next(results),
    )

    with pytest.raises(DockerEnvironmentError) as exc_info:
        environment.preflight()

    assert exc_info.value.code == "docker_image_missing"
    assert (
        "docker build -f Dockerfile.sandbox "
        "-t registry.example/team/pico-sandbox:review ."
    ) in str(exc_info.value)


def test_execute_shell_returns_structured_docker_result(tmp_path):
    calls = []
    safe_env = {"PATH": "C:\\safe-docker"}

    def runner(command, **kwargs):
        calls.append((command, kwargs))
        return subprocess.CompletedProcess(command, 0, "154 passed\n", "")

    environment = DockerEnvironment(
        root=tmp_path,
        config=SandboxConfig(
            image="example/sandbox:test",
            cpus=1.5,
            memory_mb=512,
            pids_limit=32,
            timeout_seconds=15,
        ),
        runner=runner,
        name_factory=lambda: "pico-success",
        shell_env_provider=lambda: safe_env,
    )
    environment._preflight_complete = True

    result = environment.execute_shell("pytest -q", timeout=20)

    assert result.command == "pytest -q"
    assert result.exit_code == 0
    assert result.stdout == "154 passed\n"
    assert result.stderr == ""
    assert result.timed_out is False
    assert result.metadata == {
        "type": "docker",
        "image": "example/sandbox:test",
        "network": "none",
        "cpu_limit": 1.5,
        "memory_limit_mb": 512,
        "pids_limit": 32,
        "container_name": "pico-success",
        "cleanup": {
            "kill": {"attempted": False, "succeeded": None, "exit_code": None},
            "remove": {"attempted": False, "succeeded": None, "exit_code": None},
        },
            "cleanup_succeeded": True,
            "error_code": "",
            "execution_mode": "command",
            "cache_mode": "read-write",
    }
    docker_command, kwargs = calls[0]
    assert docker_command[docker_command.index("--name") + 1] == "pico-success"
    assert kwargs == {
        "cwd": tmp_path.resolve(),
        "capture_output": True,
        "text": True,
        "timeout": 15,
        "shell": False,
        "env": safe_env,
    }


def test_execute_shell_default_host_environment_excludes_secrets(
    tmp_path,
    monkeypatch,
):
    calls = []
    name_calls = []
    monkeypatch.setenv("PATH", "C:\\safe-docker")
    monkeypatch.setenv("SystemRoot", "C:\\Windows")
    monkeypatch.setenv("OPENAI_API_KEY", "provider-secret")
    monkeypatch.setenv("PICO_PROVIDER_API_KEY", "pico-secret")
    monkeypatch.setenv("UNRELATED_PRIVATE_VALUE", "private")

    def runner(command, **kwargs):
        calls.append((command, kwargs))
        return subprocess.CompletedProcess(command, 0, "", "")

    def name_factory():
        name_calls.append("called")
        return "pico-minimal-env"

    environment = DockerEnvironment(
        root=tmp_path,
        runner=runner,
        name_factory=name_factory,
    )

    result = environment.execute_shell("pytest -q")

    assert name_calls == ["called"]
    for _, kwargs in calls:
        child_env = {key.upper(): value for key, value in kwargs["env"].items()}
        assert child_env["PATH"] == "C:\\safe-docker"
        assert child_env["SYSTEMROOT"] == "C:\\Windows"
        assert "OPENAI_API_KEY" not in child_env
        assert "PICO_PROVIDER_API_KEY" not in child_env
        assert "UNRELATED_PRIVATE_VALUE" not in child_env
    docker_command, _ = calls[-1]
    assert docker_command[docker_command.index("--name") + 1] == "pico-minimal-env"
    assert result.metadata["container_name"] == "pico-minimal-env"
    assert "--env" not in docker_command
    assert "-e" not in docker_command


@pytest.mark.parametrize(
    ("command", "timeout", "network", "container_name"),
    [
        ("", 20, False, "pico-invalid-command"),
        ("pytest -q", 0, False, "pico-invalid-timeout"),
        ("pytest -q", 20, "bridge", "pico-invalid-network"),
        ("pytest -q", 20, False, "--privileged"),
    ],
)
def test_execute_shell_rejects_invalid_call_before_preflight(
    tmp_path,
    command,
    timeout,
    network,
    container_name,
):
    runner_calls = []

    def runner(argv, **kwargs):
        runner_calls.append((argv, kwargs))
        return subprocess.CompletedProcess(argv, 0, "", "")

    environment = DockerEnvironment(
        root=tmp_path,
        runner=runner,
        name_factory=lambda: container_name,
    )

    with pytest.raises(ValueError):
        environment.execute_shell(command, timeout=timeout, network=network)

    assert runner_calls == []


def test_execute_shell_timeout_decodes_partial_output_and_cleans_up_in_order(tmp_path):
    calls = []

    def runner(command, **kwargs):
        calls.append((command, kwargs))
        if len(calls) == 1:
            raise subprocess.TimeoutExpired(
                command,
                kwargs["timeout"],
                output=b"partial \xff",
                stderr="still running",
            )
        return subprocess.CompletedProcess(command, 0, "cleaned\n", "")

    environment = DockerEnvironment(
        root=tmp_path,
        runner=runner,
        name_factory=lambda: "pico-timeout",
    )
    environment._preflight_complete = True

    result = environment.execute_shell("sleep 60", timeout=5)

    assert calls[1][0] == ["docker", "kill", "pico-timeout"]
    assert calls[2][0] == ["docker", "rm", "-f", "pico-timeout"]
    assert result.exit_code == 124
    assert result.stdout == "partial \ufffd"
    assert result.stderr == "still running"
    assert result.timed_out is True
    assert result.metadata["container_name"] == "pico-timeout"
    assert result.metadata["cleanup_succeeded"] is True
    assert result.metadata["cleanup"] == {
        "kill": {"attempted": True, "succeeded": True, "exit_code": 0},
        "remove": {"attempted": True, "succeeded": True, "exit_code": 0},
    }
    assert result.metadata["error_code"] == "docker_timeout"


def test_execute_shell_timeout_keeps_primary_error_when_cleanup_fails(tmp_path):
    calls = []

    def runner(command, **kwargs):
        calls.append(command)
        if len(calls) == 1:
            raise subprocess.TimeoutExpired(command, kwargs["timeout"])
        if command[:2] == ["docker", "kill"]:
            return subprocess.CompletedProcess(command, 1, "", "not running")
        raise OSError("daemon disconnected")

    environment = DockerEnvironment(
        root=tmp_path,
        runner=runner,
        name_factory=lambda: "pico-cleanup-failure",
    )
    environment._preflight_complete = True

    result = environment.execute_shell("sleep 60", timeout=5)

    assert calls[0][:3] == ["docker", "run", "--rm"]
    assert calls[1:] == [
        ["docker", "kill", "pico-cleanup-failure"],
        ["docker", "rm", "-f", "pico-cleanup-failure"],
    ]
    assert result.exit_code == 124
    assert result.timed_out is True
    assert result.metadata["cleanup_succeeded"] is False
    assert result.metadata["cleanup"] == {
        "kill": {"attempted": True, "succeeded": False, "exit_code": 1},
        "remove": {"attempted": True, "succeeded": False, "exit_code": None},
    }
    assert result.metadata["error_code"] == "docker_timeout"


@pytest.mark.parametrize(
    "interruption",
    [
        KeyboardInterrupt("user stopped Docker"),
        asyncio.CancelledError("task cancelled"),
    ],
    ids=["keyboard-interrupt", "asyncio-cancelled-error"],
)
def test_execute_shell_interruption_cleans_up_and_reraises_original(
    tmp_path,
    monkeypatch,
    interruption,
):
    calls = []
    local_calls = []
    monkeypatch.setattr(
        "pico.environment.LocalEnvironment.execute_shell",
        lambda *args, **kwargs: local_calls.append((args, kwargs)),
    )

    def runner(command, **kwargs):
        calls.append(command)
        if len(calls) == 1:
            raise interruption
        return subprocess.CompletedProcess(command, 0, "", "")

    environment = DockerEnvironment(
        root=tmp_path,
        runner=runner,
        name_factory=lambda: "pico-interrupted",
    )
    environment._preflight_complete = True

    with pytest.raises(type(interruption)) as exc_info:
        environment.execute_shell("sleep 60")

    run_command = calls[0]
    assert run_command[run_command.index("--name") + 1] == "pico-interrupted"
    assert calls[1:] == [
        ["docker", "kill", "pico-interrupted"],
        ["docker", "rm", "-f", "pico-interrupted"],
    ]
    assert exc_info.value is interruption
    assert exc_info.value.docker_container_name == "pico-interrupted"
    assert exc_info.value.docker_cleanup == {
        "kill": {"attempted": True, "succeeded": True, "exit_code": 0},
        "remove": {"attempted": True, "succeeded": True, "exit_code": 0},
    }
    assert exc_info.value.docker_cleanup_succeeded is True
    assert local_calls == []


def test_execute_shell_cancellation_attaches_actual_network_execution_metadata(tmp_path):
    cancellation = asyncio.CancelledError("task cancelled")
    calls = []

    def runner(command, **kwargs):
        calls.append(command)
        if len(calls) == 1:
            raise cancellation
        return subprocess.CompletedProcess(command, 0, "", "")

    environment = DockerEnvironment(
        root=tmp_path,
        config=SandboxConfig(image="example/sandbox:test"),
        runner=runner,
        name_factory=lambda: "pico-network-cancelled",
    )
    environment._preflight_complete = True

    with pytest.raises(asyncio.CancelledError) as exc_info:
        environment.execute_shell("pytest -q", network=True)

    assert exc_info.value is cancellation
    assert exc_info.value.docker_execution_metadata == {
        "type": "docker",
        "image": "example/sandbox:test",
        "network": "bridge",
        "cpu_limit": 2.0,
        "memory_limit_mb": 2048,
        "pids_limit": 128,
        "container_name": "pico-network-cancelled",
        "cleanup": {
            "kill": {"attempted": True, "succeeded": True, "exit_code": 0},
            "remove": {"attempted": True, "succeeded": True, "exit_code": 0},
        },
        "cleanup_succeeded": True,
        "error_code": "",
        "execution_mode": "command",
        "cache_mode": "read-write",
    }


@pytest.mark.parametrize(
    "cleanup_failure",
    [RuntimeError("cleanup runner failed"), KeyboardInterrupt("cleanup interrupted")],
    ids=["exception", "base-exception"],
)
def test_execute_shell_timeout_continues_cleanup_after_runner_raises(
    tmp_path,
    cleanup_failure,
):
    calls = []

    def runner(command, **kwargs):
        calls.append(command)
        if len(calls) == 1:
            raise subprocess.TimeoutExpired(command, kwargs["timeout"])
        if command[:2] == ["docker", "kill"]:
            raise cleanup_failure
        return subprocess.CompletedProcess(command, 0, "", "")

    environment = DockerEnvironment(
        root=tmp_path,
        runner=runner,
        name_factory=lambda: "pico-cleanup-interrupted",
    )
    environment._preflight_complete = True

    result = environment.execute_shell("sleep 60", timeout=5)

    assert calls[1:] == [
        ["docker", "kill", "pico-cleanup-interrupted"],
        ["docker", "rm", "-f", "pico-cleanup-interrupted"],
    ]
    assert result.exit_code == 124
    assert result.timed_out is True
    assert result.metadata["cleanup_succeeded"] is False
    assert result.metadata["cleanup"] == {
        "kill": {"attempted": True, "succeeded": False, "exit_code": None},
        "remove": {"attempted": True, "succeeded": True, "exit_code": 0},
    }
    assert result.metadata["error_code"] == "docker_timeout"


def test_execute_shell_cleanup_failure_does_not_replace_cancellation(tmp_path):
    calls = []
    cancellation = asyncio.CancelledError("task cancelled")

    def runner(command, **kwargs):
        calls.append(command)
        if len(calls) == 1:
            raise cancellation
        if command[:2] == ["docker", "kill"]:
            raise KeyboardInterrupt("cleanup interrupted")
        return subprocess.CompletedProcess(command, 0, "", "")

    environment = DockerEnvironment(
        root=tmp_path,
        runner=runner,
        name_factory=lambda: "pico-cancel-cleanup-failure",
    )
    environment._preflight_complete = True

    with pytest.raises(asyncio.CancelledError) as exc_info:
        environment.execute_shell("sleep 60")

    assert calls[1:] == [
        ["docker", "kill", "pico-cancel-cleanup-failure"],
        ["docker", "rm", "-f", "pico-cancel-cleanup-failure"],
    ]
    assert exc_info.value is cancellation
    assert exc_info.value.docker_container_name == "pico-cancel-cleanup-failure"
    assert exc_info.value.docker_cleanup == {
        "kill": {"attempted": True, "succeeded": False, "exit_code": None},
        "remove": {"attempted": True, "succeeded": True, "exit_code": 0},
    }
    assert exc_info.value.docker_cleanup_succeeded is False


def test_execute_shell_maps_docker_exit_125_without_local_fallback(tmp_path, monkeypatch):
    local_calls = []
    monkeypatch.setattr(
        "pico.environment.LocalEnvironment.execute_shell",
        lambda *args, **kwargs: local_calls.append((args, kwargs)),
    )

    def runner(command, **kwargs):
        return subprocess.CompletedProcess(command, 125, "", "daemon unavailable")

    environment = DockerEnvironment(
        root=tmp_path,
        runner=runner,
        name_factory=lambda: "pico-daemon-loss",
    )
    environment._preflight_complete = True

    result = environment.execute_shell("pytest -q")

    assert local_calls == []
    assert result.exit_code == 125
    assert result.stderr == "daemon unavailable"
    assert result.metadata["error_code"] == "docker_execution_failed"
    assert result.metadata["type"] == "docker"


def test_execute_shell_maps_runner_failure_to_structured_docker_error(tmp_path):
    def runner(command, **kwargs):
        raise OSError("docker executable disappeared")

    environment = DockerEnvironment(
        root=tmp_path,
        runner=runner,
        name_factory=lambda: "pico-runner-failure",
    )
    environment._preflight_complete = True

    with pytest.raises(DockerEnvironmentError) as exc_info:
        environment.execute_shell("pytest -q")

    assert exc_info.value.code == "docker_execution_failed"
