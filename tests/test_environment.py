import sys
from unittest.mock import patch

import pytest

from pico import FakeModelClient, Pico, SessionStore, WorkspaceContext
from pico.environment import LocalEnvironment, ProcessResult
from pico.process_protocol import ProcessRequest
from pico.task_state import TaskState


def test_process_result_positional_construction_is_preserved():
    result = ProcessResult("echo ok", 0, "ok", "", 5)

    assert result.timed_out is False
    assert result.metadata == {}


def test_local_environment_reads_and_writes_inside_workspace(tmp_path):
    environment = LocalEnvironment(root=tmp_path)

    environment.write_text("nested/example.txt", "hello")

    assert environment.read_text("nested/example.txt") == "hello"
    assert environment.resolve_path("nested/example.txt") == tmp_path / "nested" / "example.txt"
    assert environment.is_dir("nested")
    assert environment.is_file("nested/example.txt")
    assert list(environment.iterdir("nested")) == [tmp_path / "nested" / "example.txt"]
    assert list(environment.rglob(".", "*.txt")) == [tmp_path / "nested" / "example.txt"]


def test_local_environment_rejects_paths_outside_workspace(tmp_path):
    environment = LocalEnvironment(root=tmp_path)

    with pytest.raises(ValueError, match="outside workspace"):
        environment.resolve_path("../outside.txt")


def test_local_environment_executes_command_and_returns_structured_result(tmp_path):
    environment = LocalEnvironment(root=tmp_path)
    command = f'"{sys.executable}" -c "print(123)"'

    result = environment.execute(command, timeout=10)

    assert result.exit_code == 0
    assert result.stdout.strip() == "123"
    assert result.stderr == ""
    assert result.duration_ms >= 0
    assert "exit_code: 0" in result.render()


def test_local_environment_executes_argument_list_without_shell_quoting(tmp_path):
    environment = LocalEnvironment(root=tmp_path)

    result = environment.execute([sys.executable, "-c", "print(456)"], timeout=10)

    assert result.exit_code == 0
    assert result.stdout.strip() == "456"
    assert result.metadata == {"type": "local", "root": str(tmp_path.resolve())}


def test_local_environment_executes_structured_process_without_shell_interpretation(tmp_path):
    environment = LocalEnvironment(root=tmp_path)
    request = ProcessRequest(
        argv=(sys.executable, "-c", "import sys; print(sys.argv[1])", "a;b&&c"),
        cwd=".",
        timeout_seconds=10,
    )

    result = environment.execute_process(request)

    assert result.exit_code == 0
    assert result.stdout.strip() == "a;b&&c"
    assert result.command == request.argv
    assert result.metadata["shell"] is False


def test_pico_exposes_injected_environment_to_tools_and_report(tmp_path):
    class StubEnvironment:
        def describe(self):
            return {"type": "stub", "isolation": "test"}

    environment = StubEnvironment()
    (tmp_path / "README.md").write_text("demo\n", encoding="utf-8")
    agent = Pico(
        model_client=FakeModelClient(["<final>unused</final>"]),
        workspace=WorkspaceContext.build(tmp_path),
        session_store=SessionStore(tmp_path / ".pico" / "sessions"),
        environment=environment,
    )
    state = TaskState.create(run_id="run-env", task_id="task-env", user_request="inspect")

    assert agent.tool_context().environment is environment
    assert agent.build_report(state)["environment"] == {"type": "stub", "isolation": "test"}


def test_delegate_inherits_parent_environment(tmp_path):
    (tmp_path / "README.md").write_text("demo\n", encoding="utf-8")
    environment = LocalEnvironment(root=tmp_path)
    agent = Pico(
        model_client=FakeModelClient(["<final>unused</final>"]),
        workspace=WorkspaceContext.build(tmp_path),
        session_store=SessionStore(tmp_path / ".pico" / "sessions"),
        environment=environment,
    )

    with patch("pico.runtime.Pico.ask", autospec=True, return_value="child done") as child_ask:
        result = agent.spawn_delegate({"task": "inspect", "max_steps": 1})

    child = child_ask.call_args.args[0]
    assert result == "delegate_result:\nchild done"
    assert child.environment is environment
