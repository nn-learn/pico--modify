import json
import sys

from pico import FakeModelClient, Pico, SessionStore, WorkspaceContext
from pico.run_coordinator import RunCoordinator


def write_pytest_verification(project_root, *, repair_rounds=1):
    config = project_root / ".pico" / "verification.json"
    config.parent.mkdir(exist_ok=True)
    config.write_text(
        json.dumps(
            {
                "version": 1,
                "commands": [
                    {
                        "id": "pytest",
                        "argv": [sys.executable, "-m", "pytest", "-q"],
                        "timeout": 60,
                    }
                ],
                "max_repair_rounds": repair_rounds,
            }
        ),
        encoding="utf-8",
    )


def test_run_coordinator_preserves_legacy_agent_loop_delegation():
    calls = []

    class FakeLoop:
        def __init__(self, agent):
            calls.append(("init", agent))

        def run(self, user_message):
            calls.append(("run", user_message))
            return "done"

    agent = object()
    coordinator = RunCoordinator(agent, loop_factory=FakeLoop)

    assert coordinator.run("inspect") == "done"
    assert calls == [("init", agent), ("run", "inspect")]


def test_staged_run_writes_only_execution_root_and_persists_changeset(tmp_path):
    project_root = tmp_path / "project"
    project_root.mkdir()
    (project_root / "app.py").write_text("value = 1\n", encoding="utf-8")
    agent = Pico(
        model_client=FakeModelClient(
            [
                '<tool name="write_file" path="app.py"><content>value = 2\n</content></tool>',
                "<final>Updated.</final>",
            ]
        ),
        workspace=WorkspaceContext.build(project_root),
        session_store=SessionStore(project_root / ".pico" / "sessions"),
        approval_policy="auto",
        workspace_mode="staged",
        workspace_backend="snapshot",
        apply_changes="never",
    )

    assert agent.ask("Update app.py") == "Updated."

    assert (project_root / "app.py").read_text(encoding="utf-8") == "value = 1\n"
    assert agent.current_run_context.execution_root.joinpath("app.py").read_text(encoding="utf-8") == "value = 2\n"
    assert agent.current_changeset.summary() == {
        "created": 0,
        "modified": 1,
        "deleted": 0,
        "total": 1,
    }
    events = [
        event["event"]
        for event in agent.run_store.load_trace(agent.current_task_state.run_id)
    ]
    assert events.index("workspace_staged") < events.index("model_requested")
    assert events.index("changeset_created") < events.index("run_finished")
    report = agent.run_store.load_report(agent.current_task_state.run_id)
    assert report["workspace"]["workspace_mode"] == "staged"
    assert report["changeset"]["summary"]["modified"] == 1
    assert report["verification"]["status"] == "not_run"
    assert agent.current_task_state.phase == "review_blocked"
    assert agent.run_store.report_html_path(agent.current_task_state.run_id).is_file()


def test_staged_local_run_rejects_unconfined_shell_before_execution(tmp_path):
    project_root = tmp_path / "project"
    project_root.mkdir()
    target = project_root / "app.py"
    target.write_text("safe\n", encoding="utf-8")
    agent = Pico(
        model_client=FakeModelClient(
            [
                '<tool>{"name":"run_shell","args":{"command":"echo unsafe > app.py","network":false}}</tool>',
                "<final>Stopped.</final>",
            ]
        ),
        workspace=WorkspaceContext.build(project_root),
        session_store=SessionStore(project_root / ".pico" / "sessions"),
        approval_policy="auto",
        workspace_mode="staged",
        workspace_backend="snapshot",
        apply_changes="never",
    )

    assert agent.ask("Run an unsafe local command") == "Stopped."

    assert target.read_text(encoding="utf-8") == "safe\n"
    tool_event = next(
        event
        for event in agent.run_store.load_trace(agent.current_task_state.run_id)
        if event["event"] == "tool_executed"
    )
    assert tool_event["tool_error_code"] == "staged_local_process_unconfined"
    assert tool_event["execution_attempted"] is False


def test_current_changeset_apply_updates_task_trace_and_report(tmp_path):
    project_root = tmp_path / "project"
    project_root.mkdir()
    target = project_root / "app.py"
    target.write_text("value = 1\n", encoding="utf-8")
    agent = Pico(
        model_client=FakeModelClient(
            [
                '<tool name="write_file" path="app.py"><content>value = 2\n</content></tool>',
                "<final>Updated.</final>",
            ]
        ),
        workspace=WorkspaceContext.build(project_root),
        session_store=SessionStore(project_root / ".pico" / "sessions"),
        approval_policy="auto",
        workspace_mode="staged",
        workspace_backend="snapshot",
        apply_changes="never",
    )
    agent.ask("Update app.py")

    result = agent.apply_current_changes(force=True)

    assert result.status == "applied"
    assert target.read_text(encoding="utf-8") == "value = 2\n"
    assert agent.current_task_state.apply_status == "applied"
    assert agent.current_task_state.phase == "applied"
    events = [
        event["event"]
        for event in agent.run_store.load_trace(agent.current_task_state.run_id)
    ]
    assert "apply_started" in events
    assert "apply_action_completed" in events
    assert events[-1] == "apply_completed"
    report = agent.run_store.load_report(agent.current_task_state.run_id)
    assert report["apply"]["status"] == "applied"


def test_current_changeset_discard_removes_stage_and_keeps_project(tmp_path):
    project_root = tmp_path / "project"
    project_root.mkdir()
    target = project_root / "app.py"
    target.write_text("value = 1\n", encoding="utf-8")
    agent = Pico(
        model_client=FakeModelClient(
            [
                '<tool name="write_file" path="app.py"><content>value = 2\n</content></tool>',
                "<final>Updated.</final>",
            ]
        ),
        workspace=WorkspaceContext.build(project_root),
        session_store=SessionStore(project_root / ".pico" / "sessions"),
        approval_policy="auto",
        workspace_mode="staged",
        workspace_backend="snapshot",
        apply_changes="never",
    )
    agent.ask("Update app.py")
    storage_root = agent.current_run_workspace.storage_root

    result = agent.discard_current_changes()

    assert result.status == "discarded"
    assert target.read_text(encoding="utf-8") == "value = 1\n"
    assert not storage_root.exists()
    assert agent.current_task_state.apply_status == "discarded"


def test_staged_verifier_failure_triggers_bounded_repair_then_passes(tmp_path):
    project_root = tmp_path / "project"
    project_root.mkdir()
    (project_root / "app.py").write_text("def value():\n    return 0\n", encoding="utf-8")
    (project_root / "test_app.py").write_text(
        "from app import value\n\ndef test_value():\n    assert value() == 2\n",
        encoding="utf-8",
    )
    write_pytest_verification(project_root, repair_rounds=1)
    agent = Pico(
        model_client=FakeModelClient(
            [
                '<tool name="write_file" path="app.py"><content>def value():\n    return 1\n</content></tool>',
                "<final>Initial implementation complete.</final>",
                '<tool name="write_file" path="app.py"><content>def value():\n    return 2\n</content></tool>',
                "<final>Repaired the failing test.</final>",
            ]
        ),
        workspace=WorkspaceContext.build(project_root),
        session_store=SessionStore(project_root / ".pico" / "sessions"),
        approval_policy="auto",
        workspace_mode="staged",
        workspace_backend="snapshot",
        apply_changes="never",
        max_repair_rounds=1,
    )

    answer = agent.ask("Make value return 2")

    assert answer == "Repaired the failing test."
    assert agent.current_task_state.repair_round == 1
    assert agent.current_task_state.verification_status == "passed"
    assert agent.current_task_state.phase == "ready_for_review"
    assert (project_root / "app.py").read_text(encoding="utf-8") == "def value():\n    return 0\n"
    artifact = agent.run_store.load_verification(agent.current_task_state.run_id)
    assert [attempt["status"] for attempt in artifact["attempts"]] == ["failed", "passed"]
    events = [
        event["event"]
        for event in agent.run_store.load_trace(agent.current_task_state.run_id)
    ]
    assert events.count("run_finished") == 1
    assert events.count("repair_started") == 1
    assert events.count("repair_completed") == 1


def test_staged_verifier_stops_after_repair_budget_is_exhausted(tmp_path):
    project_root = tmp_path / "project"
    project_root.mkdir()
    original = "def value():\n    return 0\n"
    (project_root / "app.py").write_text(original, encoding="utf-8")
    (project_root / "test_app.py").write_text(
        "from app import value\n\ndef test_value():\n    assert value() == 2\n",
        encoding="utf-8",
    )
    write_pytest_verification(project_root, repair_rounds=1)
    agent = Pico(
        model_client=FakeModelClient(
            [
                '<tool name="write_file" path="app.py"><content>def value():\n    return 1\n</content></tool>',
                "<final>Initial implementation complete.</final>",
                "<final>I could not repair it.</final>",
            ]
        ),
        workspace=WorkspaceContext.build(project_root),
        session_store=SessionStore(project_root / ".pico" / "sessions"),
        approval_policy="auto",
        workspace_mode="staged",
        workspace_backend="snapshot",
        apply_changes="auto",
        max_repair_rounds=1,
    )

    agent.ask("Make value return 2")

    assert agent.current_task_state.repair_round == 1
    assert agent.current_task_state.verification_status == "failed"
    assert agent.current_task_state.phase == "review_blocked"
    assert agent.current_task_state.apply_status == "not_requested"
    assert (project_root / "app.py").read_text(encoding="utf-8") == original


def test_passed_verification_allows_auto_apply(tmp_path):
    project_root = tmp_path / "project"
    project_root.mkdir()
    (project_root / "app.py").write_text("def value():\n    return 0\n", encoding="utf-8")
    (project_root / "test_app.py").write_text(
        "from app import value\n\ndef test_value():\n    assert value() == 2\n",
        encoding="utf-8",
    )
    write_pytest_verification(project_root, repair_rounds=0)
    agent = Pico(
        model_client=FakeModelClient(
            [
                '<tool name="write_file" path="app.py"><content>def value():\n    return 2\n</content></tool>',
                "<final>Implemented and verified.</final>",
            ]
        ),
        workspace=WorkspaceContext.build(project_root),
        session_store=SessionStore(project_root / ".pico" / "sessions"),
        approval_policy="auto",
        workspace_mode="staged",
        workspace_backend="snapshot",
        apply_changes="auto",
        max_repair_rounds=0,
    )

    agent.ask("Make value return 2")

    assert agent.current_task_state.verification_status == "passed"
    assert agent.current_task_state.apply_status == "applied"
    assert agent.current_task_state.phase == "applied"
    assert (project_root / "app.py").read_text(encoding="utf-8") == "def value():\n    return 2\n"
