import json

from pico.cli import main
from pico.report_html import build_report_html, write_report_html
from pico.run_store import RunStore
from pico.task_state import TaskState


def build_run(tmp_path, secret="secret-value"):
    run_store = RunStore(tmp_path / ".pico" / "runs")
    state = TaskState.create(
        run_id="run-html",
        task_id="task-html",
        user_request="render report",
    )
    state.phase = "ready_for_review"
    state.verification_status = "passed"
    run_store.start_run(state)
    run_store.write_report(
        state,
        {
            "run_id": state.run_id,
            "task_id": state.task_id,
            "status": "completed",
            "final_answer": f"<script>alert('{secret}')</script>",
            "tool_steps": 1,
            "task_state": state.to_dict(),
            "capability_summary": {"requested": 1, "granted": 1},
            "environment_summary": {"docker_executions": 1},
        },
    )
    run_store.append_trace(
        state,
        {
            "sequence": 1,
            "event": "capability_requested",
            "phase": "capability",
            "capability": "workspace.write",
            "detail": secret,
        },
    )
    run_store.changeset_path(state.run_id).write_text(
        json.dumps(
            {
                "changeset_id": "change-1",
                "summary": {"total": 1},
                "entries": [{"path": "<img src=x onerror=alert(1)>"}],
            }
        ),
        encoding="utf-8",
    )
    run_store.patch_path(state.run_id).write_text(
        "+<script>alert(1)</script>\n",
        encoding="utf-8",
    )
    run_store.verification_path(state.run_id).write_text(
        json.dumps({"status": "passed", "attempts": []}),
        encoding="utf-8",
    )
    return run_store, state, secret


def test_html_report_has_all_panels_escapes_injection_and_redacts_secret(tmp_path, monkeypatch):
    run_store, state, secret = build_run(tmp_path)
    monkeypatch.setenv("PICO_REPORT_SECRET", secret)

    rendered = build_report_html(
        run_store,
        state.run_id,
        secret_env_names=("PICO_REPORT_SECRET",),
    )

    for heading in (
        "Timeline",
        "ChangeSet",
        "Verification",
        "Capabilities",
        "Docker",
        "Apply",
    ):
        assert f"<h2>{heading}" in rendered
    assert secret not in rendered
    assert "<script>alert" not in rendered
    assert "&lt;script&gt;alert" in rendered
    assert "onerror=alert" in rendered
    assert "<img src=x" not in rendered


def test_write_html_report_uses_run_directory_by_default(tmp_path):
    run_store, state, _ = build_run(tmp_path)

    path = write_report_html(run_store, state.run_id)

    assert path == run_store.report_html_path(state.run_id)
    assert path.is_file()
    assert path.read_text(encoding="utf-8").startswith("<!doctype html>")


def test_report_cli_generates_html_without_model_initialization(tmp_path, capsys):
    run_store, state, _ = build_run(tmp_path)

    exit_code = main(["report", state.run_id, "--cwd", str(tmp_path)])

    assert exit_code == 0
    assert run_store.report_html_path(state.run_id).is_file()
    assert str(run_store.report_html_path(state.run_id)) in capsys.readouterr().out
