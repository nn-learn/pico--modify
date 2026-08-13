from pico import FakeModelClient, Pico, SessionStore, WorkspaceContext
from pico.docker_environment import DockerEnvironmentError
from pico.policy import PolicyDecision, PolicyEffect, RiskLevel
from pico.tool_executor import ToolExecutor, ToolExecutionResult
from pico.tools import ToolOutput


def build_agent(tmp_path):
    (tmp_path / "README.md").write_text("demo\n", encoding="utf-8")
    workspace = WorkspaceContext.build(tmp_path)
    store = SessionStore(tmp_path / ".pico" / "sessions")
    return Pico(
        model_client=FakeModelClient([]),
        workspace=workspace,
        session_store=store,
        approval_policy="auto",
    )


class FixedPolicyEngine:
    def __init__(self, decision):
        self.decision = decision
        self.requests = []

    def evaluate(self, request, *, legacy_risky):
        self.requests.append((request, legacy_risky))
        return self.decision


def fixed_decision(effect, *, metadata=None):
    return PolicyDecision(
        decision_id=f"req-fixed:{effect.value}",
        effect=effect,
        rule_id=f"fixed.{effect.value}",
        risk_level=RiskLevel.HIGH if effect == PolicyEffect.ASK else RiskLevel.LOW,
        reason=f"fixed {effect.value}",
        overridable=effect == PolicyEffect.ASK,
        metadata=metadata or {},
    )


def test_tool_executor_returns_content_and_metadata_without_side_channel(tmp_path):
    agent = build_agent(tmp_path)

    result = ToolExecutor(agent).execute("read_file", {"path": "README.md", "start": 1, "end": 1})

    assert isinstance(result, ToolExecutionResult)
    assert "# README.md" in result.content
    assert result.metadata["tool_status"] == "ok"
    assert result.metadata["read_only"] is True
    assert result.metadata["workspace_changed"] is False


def test_tool_executor_audits_capabilities_and_issues_call_scoped_grant(tmp_path):
    agent = build_agent(tmp_path)
    events = []
    agent.policy_engine = FixedPolicyEngine(fixed_decision(PolicyEffect.ALLOW))

    result = agent.execute_tool(
        "read_file",
        {"path": "README.md", "start": 1, "end": 1},
        audit_sink=lambda event, payload: events.append((event, payload)),
    )

    assert [event for event, _ in events] == [
        "capability_requested",
        "capability_decided",
        "policy_decided",
        "capability_granted",
    ]
    assert events[0][1]["capability"] == "workspace.read"
    assert events[-1][1]["scope"] == "call"
    assert result.metadata["capabilities"] == ["workspace.read"]


def test_pico_run_tool_keeps_compatibility_metadata(tmp_path):
    agent = build_agent(tmp_path)

    content = agent.run_tool("read_file", {"path": "README.md", "start": 1, "end": 1})

    assert "# README.md" in content
    assert agent._last_tool_result_metadata["tool_status"] == "ok"


def test_deterministic_allow_executes_without_approval_events_and_preserves_metadata(tmp_path):
    agent = build_agent(tmp_path)
    agent.approval_policy = "auto"
    calls = []
    approvals = []
    events = []
    agent.policy_engine = FixedPolicyEngine(
        fixed_decision(PolicyEffect.ALLOW, metadata={"source": "builtin", "mandatory": True, "future": "kept"})
    )
    agent.approve = lambda name, args: approvals.append((name, args)) or True
    agent.tools["run_shell"]["run"] = lambda args: calls.append(args) or "executed"

    result = agent.execute_tool(
        "run_shell",
        {"command": "echo deterministic", "timeout": 20},
        audit_sink=lambda event, payload: events.append((event, payload)),
    )

    assert calls == [{"command": "echo deterministic", "timeout": 20}]
    assert approvals == []
    assert [event for event, _ in events] == [
        "capability_requested",
        "capability_decided",
        "policy_decided",
        "capability_granted",
    ]
    assert result.metadata["policy"]["metadata"] == {"source": "builtin", "mandatory": True, "future": "kept"}
    assert events[2][1]["metadata"] == {"source": "builtin", "mandatory": True, "future": "kept"}


def test_deterministic_hard_deny_never_approves_or_executes_under_auto(tmp_path):
    agent = build_agent(tmp_path)
    calls = []
    approvals = []
    agent.approval_policy = "auto"
    agent.policy_engine = FixedPolicyEngine(fixed_decision(PolicyEffect.DENY))
    agent.approve = lambda name, args: approvals.append((name, args)) or True
    agent.tools["run_shell"]["run"] = lambda args: calls.append(args) or "unexpected"

    result = agent.execute_tool("run_shell", {"command": "echo blocked", "timeout": 20})

    assert calls == []
    assert approvals == []
    assert result.metadata["tool_error_code"] == "policy_denied"
    assert result.metadata["execution_attempted"] is False


def test_deterministic_auto_ask_records_source_and_executes(tmp_path):
    agent = build_agent(tmp_path)
    agent.approval_policy = "auto"
    events = []
    calls = []
    agent.policy_engine = FixedPolicyEngine(fixed_decision(PolicyEffect.ASK))
    agent.tools["run_shell"]["run"] = lambda args: calls.append(args) or ToolOutput(
        "exit_code: 0\nstdout:\nok\nstderr:\n(empty)",
        {
            "exit_code": 0,
            "timed_out": False,
            "environment": {"type": "test"},
            "tool_status": "forged",
        },
    )

    result = agent.execute_tool(
        "run_shell",
        {"command": "echo approved", "timeout": 20},
        audit_sink=lambda event, payload: events.append((event, payload)),
    )

    assert [event for event, _ in events] == [
        "capability_requested",
        "capability_decided",
        "policy_decided",
        "approval_requested",
        "approval_decided",
        "capability_granted",
    ]
    assert events[-2][1]["approved"] is True
    assert events[-2][1]["approval_source"] == "auto"
    assert calls == [{"command": "echo approved", "timeout": 20}]
    assert result.metadata["execution_attempted"] is True
    assert result.metadata["environment"] == {"type": "test"}
    assert result.metadata["tool_status"] == "ok"


def test_deterministic_interactive_ask_records_source_and_executes(tmp_path):
    agent = build_agent(tmp_path)
    agent.approval_policy = "ask"
    events = []
    calls = []
    approvals = []
    agent.policy_engine = FixedPolicyEngine(fixed_decision(PolicyEffect.ASK))
    agent.approve = lambda name, args: approvals.append((name, args)) or True
    agent.tools["run_shell"]["run"] = lambda args: calls.append(args) or "interactive result"

    result = agent.execute_tool(
        "run_shell",
        {"command": "echo interactive", "timeout": 20},
        audit_sink=lambda event, payload: events.append((event, payload)),
    )

    assert [event for event, _ in events] == [
        "capability_requested",
        "capability_decided",
        "policy_decided",
        "approval_requested",
        "approval_decided",
        "capability_granted",
    ]
    assert approvals == [("run_shell", {"command": "echo interactive", "timeout": 20})]
    assert events[-2][1]["approved"] is True
    assert events[-2][1]["approval_source"] == "interactive"
    assert result.metadata["execution_attempted"] is True
    assert calls == [{"command": "echo interactive", "timeout": 20}]


def test_deterministic_never_ask_declines_without_execution(tmp_path):
    agent = build_agent(tmp_path)
    agent.approval_policy = "never"
    events = []
    calls = []
    agent.policy_engine = FixedPolicyEngine(fixed_decision(PolicyEffect.ASK))
    agent.tools["run_shell"]["run"] = lambda args: calls.append(args) or "unexpected"

    result = agent.execute_tool(
        "run_shell",
        {"command": "echo declined", "timeout": 20},
        audit_sink=lambda event, payload: events.append((event, payload)),
    )

    assert [event for event, _ in events] == [
        "capability_requested",
        "capability_decided",
        "policy_decided",
        "approval_requested",
        "approval_decided",
    ]
    assert events[-1][1]["approved"] is False
    assert events[-1][1]["approval_source"] == "never"
    assert calls == []
    assert result.metadata["tool_error_code"] == "approval_denied"
    assert result.metadata["execution_attempted"] is False


def test_prior_rejections_emit_no_policy_event(tmp_path):
    agent = build_agent(tmp_path)
    events = []

    def sink(event, payload):
        events.append((event, payload))

    agent.allowed_tools = {"read_file"}
    assert agent.execute_tool("run_shell", {"command": "echo hi", "timeout": 20}, audit_sink=sink).metadata[
        "tool_error_code"
    ] == "tool_not_allowed"
    agent.allowed_tools = None
    assert agent.execute_tool("run_shell", {"command": "", "timeout": 20}, audit_sink=sink).metadata[
        "tool_error_code"
    ] == "invalid_arguments"
    agent.repeated_tool_call = lambda name, args: True
    assert agent.execute_tool("read_file", {"path": "README.md"}, audit_sink=sink).metadata[
        "tool_error_code"
    ] == "repeated_identical_call"

    assert events == []


def test_policy_request_uses_validated_workspace_relative_paths(tmp_path):
    agent = build_agent(tmp_path)

    class RecordingPolicyEngine:
        def __init__(self):
            self.request = None

        def evaluate(self, request, *, legacy_risky):
            self.request = request
            return PolicyDecision(
                decision_id="req-path:allow",
                effect=PolicyEffect.ALLOW,
                rule_id="allow",
                risk_level=RiskLevel.LOW,
                reason="test",
                overridable=False,
                metadata={},
            )

    engine = RecordingPolicyEngine()
    agent.policy_engine = engine

    result = agent.execute_tool("read_file", {"path": "README.md", "start": 1, "end": 1})

    assert result.metadata["tool_status"] == "ok"
    assert engine.request.paths == ("README.md",)


def test_run_shell_preserves_structured_docker_failure_metadata(tmp_path):
    agent = build_agent(tmp_path)
    agent.policy_engine = FixedPolicyEngine(fixed_decision(PolicyEffect.ALLOW))
    cleanup = {
        "kill": {"attempted": True, "succeeded": False, "exit_code": 1},
        "remove": {"attempted": True, "succeeded": True, "exit_code": 0},
    }
    environment = {
        "type": "docker",
        "image": "pico-sandbox:local",
        "network": "none",
        "container_name": "pico-timeout",
        "cleanup": cleanup,
        "cleanup_succeeded": False,
        "error_code": "docker_timeout",
    }
    agent.tools["run_shell"]["run"] = lambda args: ToolOutput(
        "exit_code: 124\nstdout:\npartial\nstderr:\ntimed out",
        {
            "exit_code": 124,
            "timed_out": True,
            "error_code": "docker_timeout",
            "cleanup": cleanup,
            "cleanup_succeeded": False,
            "environment": environment,
        },
    )

    result = agent.execute_tool("run_shell", {"command": "sleep 60", "timeout": 5})

    assert result.metadata["tool_status"] == "error"
    assert result.metadata["tool_error_code"] == "docker_timeout"
    assert result.metadata["exit_code"] == 124
    assert result.metadata["timed_out"] is True
    assert result.metadata["cleanup"] == cleanup
    assert result.metadata["cleanup_succeeded"] is False
    assert result.metadata["environment"] == environment


def test_run_shell_reads_error_code_from_environment_metadata(tmp_path):
    agent = build_agent(tmp_path)
    agent.policy_engine = FixedPolicyEngine(fixed_decision(PolicyEffect.ALLOW))
    agent.tools["run_shell"]["run"] = lambda args: ToolOutput(
        "exit_code: 125\nstdout:\n(empty)\nstderr:\ndaemon unavailable",
        {
            "exit_code": 125,
            "timed_out": False,
            "environment": {
                "type": "docker",
                "error_code": "docker_execution_failed",
            },
        },
    )

    result = agent.execute_tool("run_shell", {"command": "pytest -q", "timeout": 20})

    assert result.metadata["tool_error_code"] == "docker_execution_failed"


def test_run_shell_preserves_raised_docker_environment_error_code(tmp_path):
    agent = build_agent(tmp_path)
    agent.policy_engine = FixedPolicyEngine(fixed_decision(PolicyEffect.ALLOW))

    def fail(_args):
        raise DockerEnvironmentError(
            "docker_execution_failed",
            "Docker CLI execution failed",
        )

    agent.tools["run_shell"]["run"] = fail

    result = agent.execute_tool("run_shell", {"command": "pytest -q", "timeout": 20})

    assert result.metadata["tool_status"] == "error"
    assert result.metadata["tool_error_code"] == "docker_execution_failed"
    assert result.metadata["execution_attempted"] is True
