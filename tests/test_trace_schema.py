import pytest

from pico.trace_schema import TRACE_SCHEMA_VERSION, normalize_trace_event, validate_trace_event


@pytest.mark.parametrize(
    ("event", "phase"),
    [
        ("policy_decided", "policy"),
        ("approval_requested", "approval"),
        ("approval_decided", "approval"),
        ("workspace_staged", "workspace"),
        ("capability_decided", "capability"),
        ("verification_completed", "verification"),
        ("apply_completed", "apply"),
        ("run_cleanup_completed", "cleanup"),
    ],
)
def test_security_events_have_explicit_phases(event, phase):
    normalized = normalize_trace_event(event, {}, "run-1", "task-1", 1)

    assert normalized["phase"] == phase


def test_normalize_trace_event_adds_stable_envelope():
    event = normalize_trace_event(
        event="run_started",
        payload={"request": "inspect"},
        run_id="run-1",
        task_id="task-1",
        sequence=1,
    )

    assert event["schema_version"] == TRACE_SCHEMA_VERSION
    assert event["event_id"] == "run-1:000001"
    assert event["sequence"] == 1
    assert event["run_id"] == "run-1"
    assert event["task_id"] == "task-1"
    assert event["event"] == "run_started"
    assert event["phase"] == "lifecycle"
    assert event["request"] == "inspect"
    assert event["created_at"]
    assert validate_trace_event(event) == []


def test_validate_trace_event_reports_missing_envelope_fields():
    errors = validate_trace_event({"event": "run_started"})

    assert "schema_version" in errors
    assert "event_id" in errors
    assert "sequence" in errors
    assert "created_at" in errors
