import json

from pico.run_store import RunStore
from pico.task_state import STOP_REASON_FINAL_ANSWER_RETURNED, TaskState


def test_run_store_creates_run_directory_and_state_file(tmp_path):
    store = RunStore(tmp_path / ".pico" / "runs")
    state = TaskState.create(run_id="run_001", task_id="task_001", user_request="Inspect the repo.")

    run_dir = store.start_run(state)

    assert run_dir == store.run_dir(state.run_id)
    assert run_dir.exists()
    persisted = json.loads((run_dir / "task_state.json").read_text(encoding="utf-8"))
    assert persisted["schema_version"] == "pico-run-v1"
    assert persisted["task_id"] == "task_001"
    assert persisted["run_id"] == "run_001"
    assert persisted["user_request"] == "Inspect the repo."


def test_run_store_appends_trace_jsonl(tmp_path):
    store = RunStore(tmp_path / ".pico" / "runs")
    state = TaskState.create(run_id="run_002", task_id="task_002", user_request="Trace the run.")
    store.start_run(state)

    store.append_trace(state, {"event": "run_started", "created_at": "2026-04-07T00:00:00+00:00"})
    store.append_trace(
        state.run_id,
        {
            "event": "prompt_built",
            "created_at": "2026-04-07T00:00:01+00:00",
            "prompt_metadata": {"prompt_chars": 128, "secret_env_count": 1},
        },
    )
    store.append_trace(state.run_id, {"event": "run_finished", "created_at": "2026-04-07T00:00:02+00:00"})

    lines = (store.trace_path(state.run_id)).read_text(encoding="utf-8").splitlines()
    assert len(lines) == 3
    assert json.loads(lines[0])["schema_version"] == "pico-run-v1"
    assert json.loads(lines[0])["event"] == "run_started"
    assert json.loads(lines[1])["event"] == "prompt_built"
    assert json.loads(lines[2])["event"] == "run_finished"


def test_run_store_writes_report_json(tmp_path):
    store = RunStore(tmp_path / ".pico" / "runs")
    state = TaskState.create(run_id="run_003", task_id="task_003", user_request="Report the run.")
    store.start_run(state)
    state.finish_success("Done.")

    store.write_task_state(state)
    store.write_report(state, {"task_state": state.to_dict(), "stop_reason": state.stop_reason})

    report = json.loads(store.report_path(state.run_id).read_text(encoding="utf-8"))
    assert report["schema_version"] == "pico-run-v1"
    assert report["stop_reason"] == STOP_REASON_FINAL_ANSWER_RETURNED
    assert report["task_state"]["final_answer"] == "Done."


def test_run_store_tolerates_missing_final_report(tmp_path):
    store = RunStore(tmp_path / ".pico" / "runs")
    state = TaskState.create(run_id="run_004", task_id="task_004", user_request="Crash before finalize.")

    store.start_run(state)
    store.append_trace(state, {"event": "run_started"})

    assert store.trace_path(state.run_id).exists()
    assert not store.report_path(state.run_id).exists()


def test_run_store_preserves_more_specific_trace_schema(tmp_path):
    store = RunStore(tmp_path / ".pico" / "runs")
    state = TaskState.create(run_id="run_005", task_id="task_005", user_request="Keep schema.")
    store.start_run(state)

    store.append_trace(state, {"schema_version": "pico-trace-v1", "event": "run_started"})

    event = json.loads(store.trace_path(state.run_id).read_text(encoding="utf-8"))
    assert event["schema_version"] == "pico-trace-v1"


def test_load_trace_preserves_jsonl_sequence(tmp_path):
    store = RunStore(tmp_path)
    task_state = TaskState.create(run_id="run_006", task_id="task_006", user_request="Load the trace.")
    store.start_run(task_state)
    store.append_trace(task_state, {"event": "tool_executed", "sequence": 2})
    store.append_trace(task_state, {"event": "policy_decided", "sequence": 1})

    events = store.load_trace(task_state.run_id)

    assert [event["event"] for event in events] == [
        "policy_decided",
        "tool_executed",
    ]


def test_load_trace_returns_empty_list_for_missing_or_empty_trace(tmp_path):
    store = RunStore(tmp_path)
    task_state = TaskState.create(run_id="run_007", task_id="task_007", user_request="Load an empty trace.")
    store.start_run(task_state)

    assert store.load_trace(task_state.run_id) == []

    store.trace_path(task_state.run_id).write_text("\n\n", encoding="utf-8")

    assert store.load_trace(task_state.run_id) == []


def test_run_store_exposes_transaction_artifact_paths(tmp_path):
    store = RunStore(tmp_path / "runs")

    assert store.run_context_path("run_1").name == "run_context.json"
    assert store.baseline_path("run_1").name == "baseline.json"
    assert store.changeset_path("run_1").name == "changeset.json"
    assert store.patch_path("run_1").name == "patch.diff"
    assert store.verification_path("run_1").name == "verification.json"
    assert store.apply_plan_path("run_1").name == "apply_plan.json"
    assert store.apply_journal_path("run_1").name == "apply_journal.jsonl"
