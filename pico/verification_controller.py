"""Runtime-owned deterministic verification outside the model tool loop."""

import fnmatch
import time

from .capabilities import CapabilityGrant, build_capability_requests
from .change_set import normalize_workspace_path
from .policy import PolicyEffect, build_policy_request
from .verification import VerificationCommandResult, VerificationResult
from .workspace import clip


class VerificationController:
    def __init__(self, agent, contract):
        self.agent = agent
        self.contract = contract

    def verify(self, task_state, changeset, *, repair_round=0):
        agent = self.agent
        started_at = time.monotonic()
        task_state.phase = "verifying"
        task_state.verification_status = "running"
        agent.run_store.write_task_state(task_state)
        agent.emit_trace(
            task_state,
            "verification_started",
            {
                "source": self.contract.source,
                "repair_round": repair_round,
                "command_count": len(self.contract.commands),
            },
        )

        violations = self._structural_violations(changeset)
        command_results = []
        for command in self.contract.commands:
            result = self._execute_command(task_state, command)
            command_results.append(result)
            agent.emit_trace(
                task_state,
                "verification_command_completed",
                result.to_dict(),
            )

        has_checks = bool(
            self.contract.commands
            or self.contract.expected_paths
            or self.contract.forbidden_paths
            or self.contract.required_artifacts
        )
        required_results = [result for result in command_results if result.required]
        if not has_checks:
            status = "not_run"
        elif any(result.status == "error" for result in required_results):
            status = "error"
        elif violations or any(result.status == "failed" for result in required_results):
            status = "failed"
        else:
            status = "passed"
        result = VerificationResult(
            run_id=task_state.run_id,
            status=status,
            source=self.contract.source,
            repair_round=repair_round,
            command_results=tuple(command_results),
            violations=tuple(violations),
            duration_ms=int((time.monotonic() - started_at) * 1000),
        )
        task_state.verification_status = status
        task_state.phase = "ready_for_review" if status == "passed" else "review_blocked"
        agent.current_verification_result = result
        agent.run_store.write_task_state(task_state)
        agent.run_store.write_verification(task_state.run_id, self.contract, result)
        agent.emit_trace(
            task_state,
            "verification_completed",
            {
                "status": status,
                "repair_round": repair_round,
                "duration_ms": result.duration_ms,
                "violations": list(result.violations),
                "command_summary": {
                    state: sum(item.status == state for item in command_results)
                    for state in ("passed", "failed", "error")
                },
            },
        )
        return result

    def _execute_command(self, task_state, command):
        request = command.request
        if request.network:
            return self._command_error(command, "verification_network_forbidden")
        environment = self.agent.environment.describe().get("type", "local")
        request_id = self.agent.request_id_factory()
        capability_request = build_capability_requests(
            request_id=request_id,
            tool_name="run_process",
            args={"argv": list(request.argv), "network": False},
            paths=(request.cwd,),
            environment=environment,
            subject="verifier",
        )[0]
        self.agent.emit_trace(
            task_state,
            "capability_requested",
            {
                **capability_request.to_dict(),
                "fingerprint": capability_request.fingerprint,
            },
        )
        policy_request = build_policy_request(
            request_id=request_id,
            tool_name="run_process",
            args={"argv": list(request.argv), "network": False},
            environment=environment,
            read_only=False,
            paths=(request.cwd,),
            capabilities=(capability_request.capability.value,),
            subject="verifier",
        )
        decision = self.agent.policy_engine.evaluate(policy_request, legacy_risky=True)
        self.agent.emit_trace(
            task_state,
            "capability_decided",
            {
                "request_id": capability_request.request_id,
                "capability": capability_request.capability.value,
                "request_fingerprint": capability_request.fingerprint,
                "decision_id": decision.decision_id,
                "effect": decision.effect.value,
                "rule_id": decision.rule_id,
                "reason": decision.reason,
                "subject": "verifier",
            },
        )
        self.agent.emit_trace(
            task_state,
            "policy_decided",
            {
                "decision_id": decision.decision_id,
                "effect": decision.effect.value,
                "rule_id": decision.rule_id,
                "risk_level": decision.risk_level.value,
                "reason": decision.reason,
                "overridable": decision.overridable,
                "metadata": dict(decision.metadata),
                "tool_name": "run_process",
                "environment": environment,
                "subject": "verifier",
            },
        )
        if decision.effect != PolicyEffect.ALLOW:
            return self._command_error(command, "verification_policy_not_allowed")
        grant = CapabilityGrant.for_request(
            capability_request,
            approved_by=f"policy:{decision.rule_id}",
        )
        self.agent.emit_trace(
            task_state,
            "capability_granted",
            {
                **grant.to_dict(),
                "request_id": capability_request.request_id,
                "tool_name": "run_process",
                "subject": "verifier",
            },
        )
        try:
            process = self.agent.environment.execute_process(request)
        except Exception as error:
            return VerificationCommandResult(
                command_id=command.id,
                status="error",
                required=command.required,
                request=request,
                stderr=clip(self.agent.redact_text(str(error)), 4000),
                error_code=getattr(error, "code", "verification_execution_failed"),
            )
        return VerificationCommandResult(
            command_id=command.id,
            status="passed" if process.exit_code == 0 else "failed",
            required=command.required,
            request=request,
            exit_code=process.exit_code,
            stdout=clip(self.agent.redact_text(process.stdout), 4000),
            stderr=clip(self.agent.redact_text(process.stderr), 4000),
            duration_ms=process.duration_ms,
            timed_out=process.timed_out,
            error_code=str(process.metadata.get("error_code", "")),
        )

    @staticmethod
    def _command_error(command, error_code):
        return VerificationCommandResult(
            command_id=command.id,
            status="error",
            required=command.required,
            request=command.request,
            error_code=error_code,
        )

    def _structural_violations(self, changeset):
        changed_paths = tuple(entry.path for entry in changeset.entries)
        violations = []
        for pattern in self.contract.expected_paths:
            if not any(fnmatch.fnmatchcase(path, pattern) for path in changed_paths):
                violations.append(f"expected changed path not found: {pattern}")
        for pattern in self.contract.forbidden_paths:
            for path in changed_paths:
                if fnmatch.fnmatchcase(path, pattern):
                    violations.append(f"forbidden changed path: {path}")
        for raw_path in self.contract.required_artifacts:
            try:
                relative_path = normalize_workspace_path(raw_path)
                artifact = self.agent.root.joinpath(*relative_path.split("/"))
                if not artifact.exists():
                    violations.append(f"required artifact missing: {relative_path}")
            except (OSError, ValueError):
                violations.append(f"invalid required artifact path: {raw_path}")
        return violations
