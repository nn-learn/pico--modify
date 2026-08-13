"""Structured tool execution for the agent runtime."""

from dataclasses import dataclass
import re

from .capabilities import CapabilityGrant, build_capability_requests
from .docker_environment import DockerEnvironmentError
from .policy import PolicyEffect, build_policy_request
from .tools import ToolOutput
from .workspace import clip


@dataclass(frozen=True)
class ToolExecutionResult:
    content: str
    metadata: dict


def _metadata(
    tool_status,
    tool_error_code="",
    security_event_type="",
    risk_level="low",
    read_only=True,
    affected_paths=None,
    workspace_changed=False,
    workspace_fingerprint="",
    diff_summary=None,
    execution_attempted=False,
    policy=None,
    approval=None,
    environment=None,
    timed_out=False,
    exit_code=None,
    capabilities=None,
    capability_grants=None,
):
    result = {
        "tool_status": tool_status,
        "tool_error_code": tool_error_code,
        "security_event_type": security_event_type,
        "risk_level": risk_level,
        "read_only": read_only,
        "affected_paths": list(affected_paths or []),
        "workspace_changed": bool(workspace_changed),
        "diff_summary": list(diff_summary or []),
        "execution_attempted": bool(execution_attempted),
        "policy": policy,
        "approval": approval,
        "environment": environment,
        "timed_out": bool(timed_out),
        "exit_code": exit_code,
        "capabilities": list(capabilities or []),
        "capability_grants": list(capability_grants or []),
    }
    if workspace_fingerprint:
        result["workspace_fingerprint"] = workspace_fingerprint
    return result


def _policy_paths(agent, name, args):
    if name in {"list_files", "search"}:
        raw_paths = (args.get("path", "."),)
    elif name in {"read_file", "write_file", "patch_file"}:
        raw_paths = (args["path"],)
    elif name == "run_process":
        raw_paths = (args.get("cwd", "."),)
    else:
        raw_paths = ()
    return tuple(
        agent.path(raw_path).relative_to(agent.root).as_posix()
        for raw_path in raw_paths
    )


def _policy_metadata(decision):
    return {
        "decision_id": decision.decision_id,
        "effect": decision.effect.value,
        "rule_id": decision.rule_id,
        "risk_level": decision.risk_level.value,
        "reason": decision.reason,
        "overridable": decision.overridable,
        "metadata": dict(decision.metadata),
    }


class ToolExecutor:
    def __init__(self, agent, request_id_factory=None):
        self.agent = agent
        self.request_id_factory = request_id_factory or agent.request_id_factory

    def execute(self, name, args, audit_sink=None):
        agent = self.agent
        if agent.allowed_tools is not None and name not in agent.allowed_tools:
            return ToolExecutionResult(
                content=f"error: tool '{name}' is not allowed in this run",
                metadata=_metadata(
                    "rejected",
                    tool_error_code="tool_not_allowed",
                    risk_level="high",
                    read_only=False,
                ),
            )

        tool = agent.tools.get(name)
        if tool is None:
            return ToolExecutionResult(
                content=f"error: unknown tool '{name}'",
                metadata=_metadata(
                    "rejected",
                    tool_error_code="unknown_tool",
                    risk_level="high",
                    read_only=False,
                ),
            )

        run_context = getattr(agent, "current_run_context", None)
        environment_description = getattr(agent.environment, "describe", lambda: {})()
        if (
            name in {"run_shell", "run_process"}
            and run_context is not None
            and run_context.workspace_mode == "staged"
            and environment_description.get("type") == "local"
        ):
            return ToolExecutionResult(
                content=(
                    f"error: {name} is disabled for staged local runs because local "
                    "processes are not confined; use the Docker environment or direct mode"
                ),
                metadata=_metadata(
                    "rejected",
                    tool_error_code="staged_local_process_unconfined",
                    security_event_type="unconfined_local_process",
                    risk_level="critical",
                    read_only=False,
                ),
            )

        try:
            agent.validate_tool(name, args)
        except Exception as exc:
            example = agent.tool_example(name)
            message = f"error: invalid arguments for {name}: {exc}"
            if example:
                message += f"\nexample: {example}"
            security_event_type = "path_escape" if "path escapes workspace" in str(exc) else ""
            return ToolExecutionResult(
                content=message,
                metadata=_metadata(
                    "rejected",
                    tool_error_code="invalid_arguments",
                    security_event_type=security_event_type,
                    risk_level="high" if tool["risky"] else "low",
                    read_only=not tool["risky"],
                ),
            )

        if agent.repeated_tool_call(name, args):
            return ToolExecutionResult(
                content=f"error: repeated identical tool call for {name}; choose a different tool or return a final answer",
                metadata=_metadata(
                    "rejected",
                    tool_error_code="repeated_identical_call",
                    risk_level="high" if tool["risky"] else "low",
                    read_only=not tool["risky"],
                ),
            )

        environment_name = str(environment_description.get("type", "local"))
        base_request_id = self.request_id_factory()
        paths = _policy_paths(agent, name, args)
        capability_requests = build_capability_requests(
            request_id=base_request_id,
            tool_name=name,
            args=args or {},
            paths=paths,
            environment=environment_name,
            subject="agent",
        )
        capabilities = tuple(
            capability_request.capability.value
            for capability_request in capability_requests
        )
        if audit_sink is not None:
            for capability_request in capability_requests:
                audit_sink(
                    "capability_requested",
                    {
                        **capability_request.to_dict(),
                        "fingerprint": capability_request.fingerprint,
                    },
                )

        request = build_policy_request(
            request_id=base_request_id,
            tool_name=name,
            args=args or {},
            environment=environment_name,
            read_only=agent.read_only,
            paths=paths,
            capabilities=capabilities,
            subject="agent",
        )
        decision = agent.policy_engine.evaluate(request, legacy_risky=tool["risky"])
        policy = _policy_metadata(decision)
        if audit_sink is not None:
            for capability_request in capability_requests:
                audit_sink(
                    "capability_decided",
                    {
                        "request_id": capability_request.request_id,
                        "capability": capability_request.capability.value,
                        "request_fingerprint": capability_request.fingerprint,
                        "decision_id": decision.decision_id,
                        "effect": decision.effect.value,
                        "rule_id": decision.rule_id,
                        "reason": decision.reason,
                    },
                )
        policy_event = {**policy, "tool_name": name, "environment": environment_name}
        if audit_sink is not None:
            audit_sink("policy_decided", policy_event)

        if decision.effect == PolicyEffect.DENY:
            return ToolExecutionResult(
                content=f"error: policy denied {name}: {decision.reason}",
                metadata=_metadata(
                    "rejected",
                    tool_error_code="policy_denied",
                    risk_level=decision.risk_level.value,
                    read_only=not tool["risky"],
                    policy=policy,
                    capabilities=capabilities,
                ),
            )

        approval = None
        if decision.effect == PolicyEffect.ASK:
            approval_request = {
                "decision_id": decision.decision_id,
                "rule_id": decision.rule_id,
                "tool_name": name,
                "reason": decision.reason,
                "approval_mode": agent.approval_policy,
            }
            if audit_sink is not None:
                audit_sink("approval_requested", approval_request)
            approved = agent.approve(name, args)
            approval_source = {
                "auto": "auto",
                "never": "never",
            }.get(agent.approval_policy, "interactive")
            approval = {"approved": approved, "source": approval_source}
            if audit_sink is not None:
                audit_sink(
                    "approval_decided",
                    {
                        "decision_id": decision.decision_id,
                        "rule_id": decision.rule_id,
                        "approved": approved,
                        "approval_source": approval_source,
                    },
                )
            if not approved:
                return ToolExecutionResult(
                    content=f"error: approval denied for {name}",
                    metadata=_metadata(
                        "rejected",
                        tool_error_code="approval_denied",
                        security_event_type="approval_denied",
                        risk_level=decision.risk_level.value,
                        read_only=not tool["risky"],
                        policy=policy,
                        approval=approval,
                        capabilities=capabilities,
                    ),
                )

        approved_by = (
            f"approval:{approval['source']}"
            if approval is not None
            else f"policy:{decision.rule_id}"
        )
        capability_grants = tuple(
            CapabilityGrant.for_request(
                capability_request,
                approved_by=approved_by,
            )
            for capability_request in capability_requests
        )
        grant_metadata = tuple(grant.to_dict() for grant in capability_grants)
        if audit_sink is not None:
            for grant, capability_request in zip(
                capability_grants,
                capability_requests,
                strict=True,
            ):
                audit_sink(
                    "capability_granted",
                    {
                        **grant.to_dict(),
                        "request_id": capability_request.request_id,
                        "tool_name": name,
                    },
                )

        before_snapshot = agent.capture_workspace_snapshot() if tool["risky"] else {}
        after_snapshot = before_snapshot
        try:
            output = tool["run"](args)
            if isinstance(output, ToolOutput):
                content = clip(output.content)
                output_metadata = dict(output.metadata)
            else:
                content = clip(output)
                output_metadata = {}
            after_snapshot = agent.capture_workspace_snapshot() if tool["risky"] else before_snapshot
            affected_paths, diff_summary = agent.diff_workspace_snapshots(before_snapshot, after_snapshot)
            workspace_changed = bool(affected_paths)
            tool_status = "ok"
            tool_error_code = ""
            exit_code = output_metadata.get("exit_code")
            timed_out = output_metadata.get("timed_out", False)
            environment_metadata = output_metadata.get("environment")
            structured_error_code = output_metadata.get("error_code", "")
            if (
                not structured_error_code
                and isinstance(environment_metadata, dict)
            ):
                structured_error_code = environment_metadata.get(
                    "error_code",
                    "",
                )
            if name in {"run_shell", "run_process"}:
                if exit_code is None:
                    match = re.search(r"exit_code:\s*(-?\d+)", content)
                    exit_code = int(match.group(1)) if match else 0
                if structured_error_code:
                    tool_status = "partial_success" if workspace_changed else "error"
                    tool_error_code = structured_error_code
                elif exit_code != 0 and workspace_changed:
                    tool_status = "partial_success"
                    tool_error_code = "tool_partial_success"
                elif exit_code != 0:
                    tool_status = "error"
                    tool_error_code = "tool_failed"
            agent.update_memory_after_tool(name, args, content)
            metadata = _metadata(
                tool_status,
                tool_error_code=tool_error_code,
                risk_level=decision.risk_level.value,
                read_only=not tool["risky"],
                affected_paths=affected_paths,
                workspace_changed=workspace_changed,
                workspace_fingerprint=agent.workspace.fingerprint(),
                diff_summary=diff_summary,
                execution_attempted=True,
                policy=policy,
                approval=approval,
                environment=environment_metadata,
                timed_out=timed_out,
                exit_code=exit_code,
                capabilities=capabilities,
                capability_grants=grant_metadata,
            )
            metadata = {**output_metadata, **metadata}
            agent.record_process_note_for_tool(name, metadata)
            return ToolExecutionResult(content=content, metadata=metadata)
        except Exception as exc:
            after_snapshot = agent.capture_workspace_snapshot() if tool["risky"] else before_snapshot
            affected_paths, diff_summary = agent.diff_workspace_snapshots(before_snapshot, after_snapshot)
            workspace_changed = bool(affected_paths)
            security_event_type = "path_escape" if "path escapes workspace" in str(exc) else ""
            if isinstance(exc, DockerEnvironmentError):
                tool_error_code = exc.code
            else:
                tool_error_code = (
                    "tool_partial_success"
                    if workspace_changed
                    else "tool_failed"
                )
            metadata = _metadata(
                "partial_success" if workspace_changed else "error",
                tool_error_code=tool_error_code,
                security_event_type=security_event_type,
                risk_level=decision.risk_level.value,
                read_only=not tool["risky"],
                affected_paths=affected_paths,
                workspace_changed=workspace_changed,
                workspace_fingerprint=agent.workspace.fingerprint(),
                diff_summary=diff_summary,
                execution_attempted=True,
                policy=policy,
                approval=approval,
                environment=(
                    environment_description
                    if isinstance(exc, DockerEnvironmentError)
                    else None
                ),
                capabilities=capabilities,
                capability_grants=grant_metadata,
            )
            agent.record_process_note_for_tool(name, metadata)
            return ToolExecutionResult(content=f"error: tool {name} failed: {exc}", metadata=metadata)
