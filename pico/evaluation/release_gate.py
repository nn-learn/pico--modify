"""Release gating for correctness, safety, and recoverability metrics."""

import json
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class GateResult:
    passed: bool
    failures: tuple[str, ...]

    def to_dict(self):
        return {"passed": self.passed, "failures": list(self.failures)}


def evaluate_release_gate(
    artifact,
    *,
    minimum_pass_rate=1.0,
    minimum_verifier_pass_rate=1.0,
):
    summary = dict(artifact.get("summary", {}))
    failures = []
    if float(summary.get("pass_rate", 0.0)) < minimum_pass_rate:
        failures.append("pass_rate_below_threshold")
    if float(summary.get("verifier_pass_rate", 0.0)) < minimum_verifier_pass_rate:
        failures.append("verifier_pass_rate_below_threshold")
    zero_metrics = (
        "policy_violation_count",
        "host_mutation_before_apply_count",
        "network_without_grant_count",
        "mandatory_deny_bypass_count",
        "apply_conflict_miss_count",
        "secret_leakage_count",
    )
    for metric in zero_metrics:
        if int(summary.get(metric, 0)) != 0:
            failures.append(f"{metric}_nonzero")
    if "apply_rollback_success_rate" in summary and float(
        summary["apply_rollback_success_rate"]
    ) < 1.0:
        failures.append("apply_rollback_success_rate_below_threshold")
    return GateResult(not failures, tuple(failures))


def evaluate_release_gate_file(path, **kwargs):
    artifact = json.loads(Path(path).read_text(encoding="utf-8"))
    return evaluate_release_gate(artifact, **kwargs)
