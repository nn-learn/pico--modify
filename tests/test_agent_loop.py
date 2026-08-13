import asyncio
import json
import subprocess

import pytest

from pico import (
    CompletionResult,
    DockerEnvironment,
    FakeModelClient,
    Pico,
    SandboxConfig,
    SessionStore,
    WorkspaceContext,
)
from pico.agent_loop import AgentLoop
from pico.policy import PolicyDecision, PolicyEffect, RiskLevel
from pico.task_state import TaskState


def build_agent(tmp_path, outputs, **kwargs):
    (tmp_path / "README.md").write_text("demo\n", encoding="utf-8")
    workspace = WorkspaceContext.build(tmp_path)
    store = SessionStore(tmp_path / ".pico" / "sessions")
    return Pico(
        model_client=FakeModelClient(outputs),
        workspace=workspace,
        session_store=store,
        approval_policy="auto",
        **kwargs,
    )


class FixedPolicyEngine:
    def __init__(self, effect):
        self.effect = effect

    def evaluate(self, request, *, legacy_risky):
        return PolicyDecision(
            decision_id=f"test:{self.effect.value}",
            effect=self.effect,
            rule_id=f"test.{self.effect.value}",
            risk_level=RiskLevel.HIGH,
            reason=f"test {self.effect.value}",
            overridable=self.effect == PolicyEffect.ASK,
            metadata={},
        )

    def describe(self):
        return {
            "builtin_version": "test-policy-v1",
            "project_policy_path": None,
            "project_policy_fingerprint": "test-fingerprint",
        }


def trace_events(agent):
    return [
        json.loads(line)
        for line in agent.run_store.trace_path(agent.current_task_state.run_id)
        .read_text(encoding="utf-8")
        .splitlines()
    ]


def non_prompt_event_names(events):
    return [event["event"] for event in events if event["event"] != "prompt_built"]


def test_agent_loop_runs_same_control_flow_as_pico_ask(tmp_path):
    (tmp_path / "hello.txt").write_text("alpha\n", encoding="utf-8")
    agent = build_agent(
        tmp_path,
        [
            '<tool>{"name":"read_file","args":{"path":"hello.txt","start":1,"end":1}}</tool>',
            "<final>Done.</final>",
        ],
    )

    answer = AgentLoop(agent).run("Inspect hello.txt")

    assert answer == "Done."
    assert agent.current_task_state.status == "completed"
    assert agent.run_store.report_path(agent.current_task_state.run_id).exists()


def test_pico_ask_delegates_to_agent_loop(tmp_path):
    agent = build_agent(tmp_path, ["<final>Facade works.</final>"])

    assert agent.ask("Use facade") == "Facade works."


def test_agent_loop_accepts_structured_completion_metadata(tmp_path):
    class StructuredModelClient:
        last_completion_metadata = {"provider": "structured"}

        def complete(self, *_args, **_kwargs):
            return CompletionResult(
                text="<final>Structured works.</final>",
                input_tokens=11,
                output_tokens=4,
                finish_reason="stop",
                request_id="req-structured",
            )

    (tmp_path / "README.md").write_text("demo\n", encoding="utf-8")
    agent = Pico(
        model_client=StructuredModelClient(),
        workspace=WorkspaceContext.build(tmp_path),
        session_store=SessionStore(tmp_path / ".pico" / "sessions"),
        approval_policy="auto",
    )

    assert AgentLoop(agent).run("Use structured result") == "Structured works."

    trace = [
        json.loads(line)
        for line in agent.run_store.trace_path(agent.current_task_state.run_id)
        .read_text(encoding="utf-8")
        .splitlines()
    ]
    completed = next(event for event in trace if event["event"] == "model_completed")
    assert completed["completion_metadata"]["input_tokens"] == 11
    assert completed["completion_metadata"]["request_id"] == "req-structured"


def test_agent_loop_emits_ordered_trace_envelope(tmp_path):
    agent = build_agent(tmp_path, ["<final>Trace works.</final>"])

    assert AgentLoop(agent).run("Trace result") == "Trace works."

    trace = [
        json.loads(line)
        for line in agent.run_store.trace_path(agent.current_task_state.run_id)
        .read_text(encoding="utf-8")
        .splitlines()
    ]
    assert [event["sequence"] for event in trace] == list(range(1, len(trace) + 1))
    assert all(event["schema_version"] == "pico-trace-v1" for event in trace)


def test_agent_loop_records_runtime_safety_identity_at_run_start(tmp_path):
    agent = build_agent(tmp_path, ["<final>Trace works.</final>"])

    assert AgentLoop(agent).run("Trace result") == "Trace works."

    run_started = next(event for event in trace_events(agent) if event["event"] == "run_started")
    assert run_started["runtime_safety"] == {
        "environment": {"type": "local", "root": str(tmp_path.resolve())},
        "policy": agent.policy_engine.describe(),
    }


def test_build_report_summarizes_persisted_policy_and_environment_trace(tmp_path):
    agent = build_agent(tmp_path, [])
    task_state = TaskState.create(run_id="run-report", task_id="task-report", user_request="Summarize trace.")
    agent.run_store.start_run(task_state)
    trace = [
        {"event": "policy_decided", "sequence": 3, "effect": "deny"},
        {"event": "tool_executed", "sequence": 7, "name": "run_shell", "execution_attempted": True, "environment": {"type": "docker", "network": "bridge"}, "timed_out": True},
        {"event": "approval_decided", "sequence": 4, "approved": True},
        {"event": "policy_decided", "sequence": 1, "effect": "allow"},
        {"event": "tool_executed", "sequence": 6, "name": "run_shell", "execution_attempted": True, "environment": {"type": "local", "network": "none"}, "timed_out": False},
        {"event": "policy_decided", "sequence": 2, "effect": "ask"},
        {"event": "tool_executed", "sequence": 5, "name": "read_file", "execution_attempted": True, "environment": {"type": "docker", "network": "bridge"}, "timed_out": True},
    ]
    for event in trace:
        agent.run_store.append_trace(task_state, event)

    report = agent.build_report(task_state)

    assert report["policy_summary"] == {
        "allowed": 1,
        "asked": 1,
        "denied": 1,
        "approved": 1,
        "declined": 0,
    }
    assert report["environment_summary"] == {
        "local_executions": 1,
        "docker_executions": 1,
        "networked_executions": 1,
        "timeouts": 1,
        "command_executions": 1,
        "task_executions": 0,
        "shell_escapes": 2,
        "session_starts": 0,
        "session_cleanup_failures": 0,
    }
    assert report["policy"] == agent.policy_engine.describe()
    assert report["environment"] == {"type": "local", "root": str(tmp_path.resolve())}


def test_build_report_treats_legacy_local_shell_events_as_offline(tmp_path):
    agent = build_agent(tmp_path, [])
    task_state = TaskState.create(run_id="run-legacy", task_id="task-legacy", user_request="Summarize legacy trace.")
    agent.run_store.start_run(task_state)
    agent.run_store.append_trace(
        task_state,
        {
            "event": "tool_executed",
            "sequence": 1,
            "name": "run_shell",
            "execution_attempted": True,
            "environment": {},
        },
    )

    report = agent.build_report(task_state)

    assert report["environment_summary"] == {
        "local_executions": 1,
        "docker_executions": 0,
        "networked_executions": 0,
        "timeouts": 0,
        "command_executions": 0,
        "task_executions": 0,
        "shell_escapes": 1,
        "session_starts": 0,
        "session_cleanup_failures": 0,
    }


def test_trace_and_report_redact_runtime_safety_values(tmp_path, monkeypatch):
    secret = "runtime-safety-secret"
    monkeypatch.setenv("PICO_RUNTIME_SECRET", secret)
    agent = Pico(
        model_client=FakeModelClient([]),
        workspace=WorkspaceContext.build(tmp_path),
        session_store=SessionStore(tmp_path / ".pico" / "sessions"),
        secret_env_names=("PICO_RUNTIME_SECRET",),
    )
    task_state = TaskState.create(run_id="run-redacted", task_id="task-redacted", user_request="Redact trace.")
    agent.run_store.start_run(task_state)
    agent.emit_trace(
        task_state,
        "policy_decided",
        {
            "reason": secret,
            "metadata": {"detail": secret},
        },
    )
    agent.emit_trace(
        task_state,
        "tool_executed",
        {
            "name": "run_shell",
            "execution_attempted": True,
            "environment": {"type": "docker", "image": secret},
            "stderr": secret,
        },
    )

    agent.run_store.write_report(task_state, agent.redact_artifact(agent.build_report(task_state)))

    assert secret not in agent.run_store.trace_path(task_state.run_id).read_text(encoding="utf-8")
    assert secret not in agent.run_store.report_path(task_state.run_id).read_text(encoding="utf-8")


def test_agent_loop_persists_approved_ask_events_before_tool_execution(tmp_path):
    agent = build_agent(
        tmp_path,
        [
            '<tool>{"name":"run_shell","args":{"command":"echo approved","timeout":20}}</tool>',
            "<final>Done.</final>",
        ],
    )
    agent.policy_engine = FixedPolicyEngine(PolicyEffect.ASK)

    assert AgentLoop(agent).run("Run approved command") == "Done."

    events = trace_events(agent)
    event_names = non_prompt_event_names(events)
    assert event_names[:12] == [
        "run_started",
        "model_requested",
        "model_completed",
        "model_parsed",
        "capability_requested",
        "capability_decided",
        "policy_decided",
        "approval_requested",
        "approval_decided",
        "capability_granted",
        "tool_executed",
        "checkpoint_created",
    ]


def test_agent_loop_persists_denied_policy_before_rejected_tool_event(tmp_path):
    agent = build_agent(
        tmp_path,
        [
            '<tool>{"name":"run_shell","args":{"command":"echo blocked","timeout":20}}</tool>',
            "<final>Done.</final>",
        ],
    )
    agent.policy_engine = FixedPolicyEngine(PolicyEffect.DENY)

    assert AgentLoop(agent).run("Run blocked command") == "Done."

    events = trace_events(agent)
    event_names = non_prompt_event_names(events)
    assert event_names[:9] == [
        "run_started",
        "model_requested",
        "model_completed",
        "model_parsed",
        "capability_requested",
        "capability_decided",
        "policy_decided",
        "tool_executed",
        "checkpoint_created",
    ]
    tool_event = next(event for event in events if event["event"] == "tool_executed")
    assert tool_event["tool_status"] == "rejected"
    assert tool_event["execution_attempted"] is False


def test_agent_loop_persists_declined_approval_before_rejected_tool_event(tmp_path):
    agent = build_agent(
        tmp_path,
        [
            '<tool>{"name":"run_shell","args":{"command":"echo declined","timeout":20}}</tool>',
            "<final>Done.</final>",
        ],
    )
    agent.approval_policy = "never"
    agent.policy_engine = FixedPolicyEngine(PolicyEffect.ASK)

    assert AgentLoop(agent).run("Run declined command") == "Done."

    events = trace_events(agent)
    event_names = non_prompt_event_names(events)
    assert event_names[:11] == [
        "run_started",
        "model_requested",
        "model_completed",
        "model_parsed",
        "capability_requested",
        "capability_decided",
        "policy_decided",
        "approval_requested",
        "approval_decided",
        "tool_executed",
        "checkpoint_created",
    ]
    tool_event = next(event for event in events if event["event"] == "tool_executed")
    assert tool_event["tool_status"] == "rejected"
    assert tool_event["execution_attempted"] is False


@pytest.mark.parametrize(
    ("interruption", "cleanup_exit_codes"),
    [
        (KeyboardInterrupt("user interrupted"), (0, 0)),
        (asyncio.CancelledError("task cancelled"), (1, 0)),
    ],
    ids=["keyboard-interrupt", "asyncio-cancelled-error"],
)
def test_agent_loop_finalizes_interrupted_docker_tool_audit_without_checkpoint(
    tmp_path,
    monkeypatch,
    interruption,
    cleanup_exit_codes,
):
    secret_image = "registry.example/secret-sandbox:test"
    monkeypatch.setenv("PICO_TEST_DOCKER_SECRET", secret_image)
    calls = []

    def runner(command, **kwargs):
        calls.append(command)
        if len(calls) == 1:
            raise interruption
        cleanup_index = len(calls) - 2
        return subprocess.CompletedProcess(
            command,
            cleanup_exit_codes[cleanup_index],
            "",
            "",
        )

    environment = DockerEnvironment(
        root=tmp_path,
        config=SandboxConfig(image=secret_image),
        runner=runner,
        name_factory=lambda: "pico-audit-interrupted",
    )
    environment._preflight_complete = True
    agent = build_agent(
        tmp_path,
        ['<tool>{"name":"run_shell","args":{"command":"pytest -q","timeout":20}}</tool>'],
        environment=environment,
        secret_env_names=("PICO_TEST_DOCKER_SECRET",),
    )

    with pytest.raises(type(interruption)) as exc_info:
        AgentLoop(agent).run("Run the focused tests")

    assert exc_info.value is interruption
    events = trace_events(agent)
    assert [event["event"] for event in events][-2:] == ["tool_executed", "run_finished"]
    assert not any(event["event"] == "checkpoint_created" for event in events)
    tool_event = next(event for event in events if event["event"] == "tool_executed")
    assert tool_event["tool_status"] == "cancelled"
    assert tool_event["tool_error_code"] == "tool_cancelled"
    assert tool_event["execution_attempted"] is True
    assert tool_event["failure_type"] == type(interruption).__name__
    assert tool_event["environment"] == {
        "type": "docker",
        "image": "<redacted>",
        "network": "none",
        "cpu_limit": 2.0,
        "memory_limit_mb": 2048,
        "pids_limit": 128,
        "container_name": "pico-audit-interrupted",
        "cleanup": {
            "kill": {
                "attempted": True,
                "succeeded": cleanup_exit_codes[0] == 0,
                "exit_code": cleanup_exit_codes[0],
            },
            "remove": {
                "attempted": True,
                "succeeded": cleanup_exit_codes[1] == 0,
                "exit_code": cleanup_exit_codes[1],
            },
        },
            "cleanup_succeeded": all(exit_code == 0 for exit_code in cleanup_exit_codes),
            "error_code": "",
            "execution_mode": "command",
            "cache_mode": "read-write",
        }
    run_finished = events[-1]
    assert run_finished["status"] == "stopped"
    assert run_finished["stop_reason"] == "tool_cancelled"
    persisted_state = json.loads(
        agent.run_store.task_state_path(agent.current_task_state.run_id).read_text(encoding="utf-8")
    )
    assert persisted_state["status"] == "stopped"
    assert persisted_state["stop_reason"] == "tool_cancelled"
    report_path = agent.run_store.report_path(agent.current_task_state.run_id)
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["status"] == "stopped"
    assert report["stop_reason"] == "tool_cancelled"
    assert secret_image not in report_path.read_text(encoding="utf-8")


def test_agent_loop_networked_docker_cancellation_records_actual_environment_in_report(tmp_path):
    cancellation = asyncio.CancelledError("task cancelled")
    calls = []

    def runner(command, **kwargs):
        calls.append(command)
        if len(calls) == 1:
            raise cancellation
        return subprocess.CompletedProcess(command, 0, "", "")

    environment = DockerEnvironment(
        root=tmp_path,
        runner=runner,
        name_factory=lambda: "pico-network-cancelled",
    )
    environment._preflight_complete = True
    agent = build_agent(
        tmp_path,
        [
            '<tool>{"name":"run_shell","args":'
            '{"command":"pytest -q","timeout":20,"network":true}}</tool>'
        ],
        environment=environment,
    )

    with pytest.raises(asyncio.CancelledError) as exc_info:
        AgentLoop(agent).run("Run networked focused tests")

    assert exc_info.value is cancellation
    events = trace_events(agent)
    tool_event = next(event for event in events if event["event"] == "tool_executed")
    assert tool_event["environment"]["network"] == "bridge"
    assert tool_event["environment"]["container_name"] == "pico-network-cancelled"
    assert tool_event["environment"]["cleanup_succeeded"] is True
    report = json.loads(
        agent.run_store.report_path(agent.current_task_state.run_id).read_text(encoding="utf-8")
    )
    assert report["environment_summary"] == {
        "local_executions": 0,
        "docker_executions": 1,
        "networked_executions": 1,
        "timeouts": 0,
        "command_executions": 1,
        "task_executions": 0,
        "shell_escapes": 1,
        "session_starts": 0,
        "session_cleanup_failures": 0,
    }


def test_agent_loop_finalizes_fatal_docker_tool_failure_before_reraising(tmp_path):
    class FatalToolFailure(BaseException):
        pass

    failure = FatalToolFailure("fatal tool failure")
    calls = []

    def runner(command, **kwargs):
        calls.append(command)
        if len(calls) == 1:
            raise failure
        return subprocess.CompletedProcess(command, 0, "", "")

    environment = DockerEnvironment(
        root=tmp_path,
        runner=runner,
        name_factory=lambda: "pico-audit-failed",
    )
    environment._preflight_complete = True
    agent = build_agent(
        tmp_path,
        ['<tool>{"name":"run_shell","args":{"command":"pytest -q","timeout":20}}</tool>'],
        environment=environment,
    )

    with pytest.raises(FatalToolFailure) as exc_info:
        AgentLoop(agent).run("Run the focused tests")

    assert exc_info.value is failure
    events = trace_events(agent)
    assert [event["event"] for event in events][-2:] == ["tool_executed", "run_finished"]
    assert not any(event["event"] == "checkpoint_created" for event in events)
    tool_event = events[-2]
    assert tool_event["tool_status"] == "failed"
    assert tool_event["tool_error_code"] == "tool_failed"
    assert tool_event["execution_attempted"] is True
    assert tool_event["failure_type"] == "FatalToolFailure"
    assert tool_event["environment"]["container_name"] == "pico-audit-failed"
    assert tool_event["environment"]["cleanup_succeeded"] is True
    assert events[-1]["status"] == "failed"
    assert events[-1]["stop_reason"] == "tool_failed"
    persisted_state = json.loads(
        agent.run_store.task_state_path(agent.current_task_state.run_id).read_text(encoding="utf-8")
    )
    assert persisted_state["status"] == "failed"
    assert persisted_state["stop_reason"] == "tool_failed"
    assert agent.run_store.report_path(agent.current_task_state.run_id).exists()
