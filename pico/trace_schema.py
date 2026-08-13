"""Canonical trace event envelope for run observability and replay."""

from .workspace import now

TRACE_SCHEMA_VERSION = "pico-trace-v1"

EVENT_PHASES = {
    "run_started": "lifecycle",
    "run_finished": "lifecycle",
    "prompt_built": "context",
    "checkpoint_created": "checkpoint",
    "runtime_identity_mismatch": "runtime",
    "model_requested": "model",
    "model_completed": "model",
    "model_parsed": "model",
    "policy_decided": "policy",
    "approval_requested": "approval",
    "approval_decided": "approval",
    "tool_executed": "tool",
    "workspace_stage_started": "workspace",
    "workspace_staged": "workspace",
    "workspace_stage_failed": "workspace",
    "container_session_started": "environment",
    "container_session_health": "environment",
    "container_session_stopped": "environment",
    "capability_requested": "capability",
    "capability_decided": "capability",
    "capability_granted": "capability",
    "changeset_created": "workspace",
    "verification_started": "verification",
    "verification_command_completed": "verification",
    "verification_completed": "verification",
    "repair_started": "verification",
    "repair_completed": "verification",
    "apply_requested": "apply",
    "apply_decided": "apply",
    "apply_started": "apply",
    "apply_action_completed": "apply",
    "apply_completed": "apply",
    "apply_failed": "apply",
    "rollback_started": "apply",
    "rollback_completed": "apply",
    "run_cleanup_completed": "cleanup",
}

REQUIRED_TRACE_FIELDS = (
    "schema_version",
    "event_id",
    "sequence",
    "run_id",
    "task_id",
    "event",
    "phase",
    "created_at",
)


def normalize_trace_event(event, payload, run_id, task_id, sequence):
    normalized = dict(payload or {})
    normalized.update(
        {
            "schema_version": TRACE_SCHEMA_VERSION,
            "event_id": f"{run_id}:{int(sequence):06d}",
            "sequence": int(sequence),
            "run_id": run_id,
            "task_id": task_id,
            "event": event,
            "phase": EVENT_PHASES.get(event, "runtime"),
            "created_at": normalized.get("created_at") or now(),
        }
    )
    return normalized


def validate_trace_event(event):
    errors = [field for field in REQUIRED_TRACE_FIELDS if field not in event]
    if "schema_version" in event and event["schema_version"] != TRACE_SCHEMA_VERSION:
        errors.append("schema_version")
    if "sequence" in event and (not isinstance(event["sequence"], int) or event["sequence"] < 1):
        errors.append("sequence")
    return list(dict.fromkeys(errors))
