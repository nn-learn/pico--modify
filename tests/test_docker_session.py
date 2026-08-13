import subprocess

from pico.docker_environment import DockerEnvironment, SandboxConfig
from pico.docker_session import TaskContainerSession
from pico.environment import ProcessResult
from pico.process_protocol import ProcessRequest


def test_task_session_builds_hardened_offline_container_and_structured_exec(tmp_path):
    calls = []
    events = []

    def runner(command, **kwargs):
        calls.append((command, kwargs))
        if command[:2] == ["docker", "exec"]:
            return subprocess.CompletedProcess(command, 0, "ok\n", "")
        return subprocess.CompletedProcess(command, 0, "created\n", "")

    session = TaskContainerSession(
        root=tmp_path,
        run_id="run-task",
        config=SandboxConfig(image="example/sandbox:test"),
        runner=runner,
        shell_env_provider=lambda: {},
        cache_mode="read-write",
        event_sink=lambda event, payload: events.append((event, payload)),
        name_factory=lambda: "pico-task-test",
    )
    request = ProcessRequest(
        argv=("python", "-c", "print('ok')"),
        cwd=".",
        env={"PYTHONUTF8": "1"},
        timeout_seconds=20,
    )

    result = session.execute(request)
    cleanup = session.close()

    create_command = calls[1][0]
    exec_command = calls[3][0]
    assert calls[0][0][:3] == ["docker", "volume", "create"]
    assert create_command[:2] == ["docker", "create"]
    assert create_command[create_command.index("--network") + 1] == "none"
    assert "--read-only" in create_command
    assert "1000:1000" in create_command
    assert "pico.managed=true" in create_command
    assert create_command[-3:] == ["example/sandbox:test", "sleep", "infinity"]
    assert exec_command[:2] == ["docker", "exec"]
    assert exec_command[-3:] == ["python", "-c", "print('ok')"]
    assert "bash" not in exec_command
    assert "PYTHONUTF8=1" in exec_command
    assert result.exit_code == 0
    assert result.metadata["execution_mode"] == "task"
    assert result.metadata["network"] == "none"
    assert cleanup.succeeded is True
    assert [event for event, _ in events] == [
        "container_session_started",
        "container_session_stopped",
    ]


def test_task_environment_keeps_offline_process_in_session_and_network_one_shot(tmp_path):
    session_calls = []
    runner_calls = []

    class FakeSession:
        environment_volume = "pico-run-test-venv"

        def execute(self, request):
            session_calls.append(("process", request))
            return ProcessResult(
                request.argv,
                0,
                "offline\n",
                "",
                1,
                metadata={"type": "docker", "execution_mode": "task", "network": "none"},
            )

        def execute_shell(self, command, timeout=30):
            session_calls.append(("shell", command, timeout))
            return ProcessResult(command, 0, "offline shell\n", "", 1)

        def close(self):
            session_calls.append(("close",))
            return None

    fake_session = FakeSession()

    def runner(command, **kwargs):
        runner_calls.append(command)
        return subprocess.CompletedProcess(command, 0, "network\n", "")

    environment = DockerEnvironment(
        root=tmp_path,
        config=SandboxConfig(image="example/sandbox:test"),
        runner=runner,
        name_factory=lambda: "pico-network-command",
        execution_mode="task",
        run_id="run-routing",
        session_factory=lambda **kwargs: fake_session,
    )
    environment._preflight_complete = True

    offline = environment.execute_process(
        ProcessRequest(argv=("python", "-m", "pytest", "-q"))
    )
    network = environment.execute_process(
        ProcessRequest(argv=("python", "download.py"), network=True)
    )
    environment.close()

    assert offline.stdout == "offline\n"
    assert session_calls[0][0] == "process"
    assert network.stdout == "network\n"
    assert len(runner_calls) == 1
    run_command = runner_calls[0]
    assert run_command[:3] == ["docker", "run", "--rm"]
    assert run_command[run_command.index("--network") + 1] == "bridge"
    assert "pico.resource_kind=network-command" in run_command
    assert run_command[run_command.index("example/sandbox:test") + 1 :] == [
        "python",
        "download.py",
    ]
    assert session_calls[-1] == ("close",)


def test_cache_read_mode_mounts_named_volumes_read_only(tmp_path):
    environment = DockerEnvironment(
        root=tmp_path,
        cache_mode="read",
    )

    command = environment.build_process_command(
        ProcessRequest(argv=("python", "-m", "pytest", "-q")),
        container_name="pico-cache-read",
    )

    cache_mounts = [
        command[index + 1]
        for index, value in enumerate(command)
        if value == "--mount" and index + 1 < len(command)
        and "pico-cache-" in command[index + 1]
    ]
    assert len(cache_mounts) == 4
    assert all(value.endswith(",readonly") for value in cache_mounts)
