"""Falsifiable contract 与 evolution trace（batch5 改进·自进化 harness 第二支柱）。

对齐 2026 AHE 的 Decision Observability：
"every edit has a reason, an expected effect, and a later verification point"。
每次 harness 修改都必须是一个可证伪合同——声明触发它的失败证据、诊断出的根因、
修改的组件、预期改善与回归风险；下一轮评测再自动对比"预期 vs 实际"，
不符合预期的修改应被回滚。这是"可控的自演化"与"随机扰动"的分水岭。

设计约束（严格遵守 pico 现有哲学，只增不改）：
- 纯数据 dataclass + 纯函数，零外部依赖，不引入运行时状态。
- 不改 run_store 的 schema 版本常量，不改任何现有工件结构；
  合同以可选字段挂在 report 上，未提供时 report 内容一字不变。
- 与 batch4 的 harness_workspace.diff_workspaces 呼应：合同可引用变更的组件名。
- 严格贴合 PDF 7.1 第三步"tracing 标准化"的延伸——让 harness 不仅能讲清
  "为什么这样跑"，还能讲清"为什么改了自己、改了之后预期会怎样"。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field

from .workspace import now


CONTRACT_SCHEMA_VERSION = "pico-contract-v1"

# 合同判定的三态结论。
VERDICT_VERIFIED = "verified"
VERDICT_REFUTED = "refuted"
VERDICT_PARTIAL = "partial"

# 推荐动作。
ACTION_KEEP = "keep"
ACTION_ROLLBACK = "rollback"
ACTION_INVESTIGATE = "investigate"


@dataclass
class EvolutionContract:
    """一次 harness 修改的可证伪合同。"""

    contract_id: str = ""
    created_at: str = ""
    trigger_evidence: list = field(default_factory=list)
    diagnosed_root_cause: str = ""
    proposed_fix: str = ""
    target_component: str = ""
    component_version_before: str = ""
    component_version_after: str = ""
    predicted_benefits: list = field(default_factory=list)
    predicted_risks: list = field(default_factory=list)
    affected_tasks: list = field(default_factory=list)
    status: str = "pending"

    def __post_init__(self):
        if not self.contract_id:
            self.contract_id = "contract_" + uuid.uuid4().hex[:12]
        if not self.created_at:
            self.created_at = now()

    def to_dict(self) -> dict:
        return {
            "schema_version": CONTRACT_SCHEMA_VERSION,
            "contract_id": self.contract_id,
            "created_at": self.created_at,
            "trigger_evidence": list(self.trigger_evidence),
            "diagnosed_root_cause": self.diagnosed_root_cause,
            "proposed_fix": self.proposed_fix,
            "target_component": self.target_component,
            "component_version_before": self.component_version_before,
            "component_version_after": self.component_version_after,
            "predicted_benefits": list(self.predicted_benefits),
            "predicted_risks": list(self.predicted_risks),
            "affected_tasks": list(self.affected_tasks),
            "status": self.status,
        }

    @classmethod
    def from_dict(cls, data) -> "EvolutionContract":
        data = dict(data or {})
        return cls(
            contract_id=str(data.get("contract_id", "")),
            created_at=str(data.get("created_at", "")),
            trigger_evidence=list(data.get("trigger_evidence", [])),
            diagnosed_root_cause=str(data.get("diagnosed_root_cause", "")),
            proposed_fix=str(data.get("proposed_fix", "")),
            target_component=str(data.get("target_component", "")),
            component_version_before=str(data.get("component_version_before", "")),
            component_version_after=str(data.get("component_version_after", "")),
            predicted_benefits=list(data.get("predicted_benefits", [])),
            predicted_risks=list(data.get("predicted_risks", [])),
            affected_tasks=list(data.get("affected_tasks", [])),
            status=str(data.get("status", "pending")),
        )


@dataclass
class ContractOutcome:
    """合同验证结果。"""

    contract_id: str
    evaluated_at: str
    benefit_verifications: list = field(default_factory=list)
    risk_verifications: list = field(default_factory=list)
    overall_verdict: str = VERDICT_PARTIAL
    regression_detected: bool = False
    recommended_action: str = ACTION_INVESTIGATE

    def to_dict(self) -> dict:
        return {
            "contract_id": self.contract_id,
            "evaluated_at": self.evaluated_at,
            "benefit_verifications": list(self.benefit_verifications),
            "risk_verifications": list(self.risk_verifications),
            "overall_verdict": self.overall_verdict,
            "regression_detected": self.regression_detected,
            "recommended_action": self.recommended_action,
        }


def _parse_expected_delta(expected):
    """把 '+0.1' / '-0.05' / 0.1 之类的预期增量解析成 float。无法解析时返回 None。"""
    if expected is None:
        return None
    try:
        return float(str(expected).strip().lstrip("+"))
    except (TypeError, ValueError):
        return None


def _metric_value(artifacts, category, metric):
    """从 aggregate 结果里取指标值。

    优先从 per_category_metrics[category][metric] 取（batch5 新增），
    退回顶层 artifacts[metric]。取不到返回 None。
    """
    if category:
        per_cat = (artifacts or {}).get("per_category_metrics", {}) or {}
        cat_metrics = per_cat.get(category, {}) or {}
        if metric in cat_metrics:
            return cat_metrics.get(metric)
    if metric in (artifacts or {}):
        return artifacts.get(metric)
    return None


def _compute_metric_delta(metric, category, baseline_artifacts, current_artifacts):
    """计算某指标在 category 维度上的实际变化（current - baseline）。"""
    before = _metric_value(baseline_artifacts, category, metric)
    after = _metric_value(current_artifacts, category, metric)
    if before is None or after is None:
        return None
    try:
        return float(after) - float(before)
    except (TypeError, ValueError):
        return None


def _delta_matches_prediction(actual, expected_str, tolerance=0.05):
    """判断实际增量是否"兑现"了预期。

    规则：方向一致，且实际幅度不小于预期幅度的 (1 - tolerance) 倍。
    预期为 0 或无法解析时，只要方向不相反即视为兑现。
    """
    expected = _parse_expected_delta(expected_str)
    if actual is None:
        return False
    if expected is None or expected == 0:
        return True
    if (expected > 0 and actual <= 0) or (expected < 0 and actual >= 0):
        return False
    return abs(actual) >= abs(expected) * (1 - tolerance)


def evaluate_contracts(
    contracts,
    baseline_artifacts,
    current_artifacts,
    baseline_task_results=None,
    current_task_results=None,
    tolerance=0.05,
):
    """对比 baseline 和 current 的评测结果，验证每份 evolution contract。

    - baseline_artifacts / current_artifacts：aggregate_run_artifacts 的结果
      （最好带 per_category_metrics，见 metrics.aggregate_run_artifacts 的
      可选 task_categories 参数）。
    - baseline_task_results / current_task_results：{task_id: "pass"/"fail"}，
      用于检测未在合同里声明的意外回归。
    返回 list[ContractOutcome]。
    """
    baseline_task_results = baseline_task_results or {}
    current_task_results = current_task_results or {}
    outcomes = []

    for contract in contracts:
        if isinstance(contract, dict):
            contract = EvolutionContract.from_dict(contract)

        benefit_verifications = []
        for pred in contract.predicted_benefits:
            metric = pred.get("metric", "")
            category = pred.get("task_category", "")
            actual = _compute_metric_delta(metric, category, baseline_artifacts, current_artifacts)
            verified = _delta_matches_prediction(actual, pred.get("expected_delta"), tolerance)
            benefit_verifications.append(
                {
                    "task_category": category,
                    "metric": metric,
                    "expected_delta": pred.get("expected_delta"),
                    "actual_delta": None if actual is None else round(actual, 4),
                    "verified": verified,
                }
            )

        risk_verifications = []
        regression_detected = False
        for pred in contract.predicted_risks:
            metric = pred.get("metric", "")
            category = pred.get("task_category", "")
            actual = _compute_metric_delta(metric, category, baseline_artifacts, current_artifacts)
            materialized = _delta_matches_prediction(actual, pred.get("expected_delta"), tolerance)
            risk_verifications.append(
                {
                    "task_category": category,
                    "metric": metric,
                    "expected_delta": pred.get("expected_delta"),
                    "actual_delta": None if actual is None else round(actual, 4),
                    "materialized": materialized,
                    "severity": pred.get("severity", "medium"),
                }
            )
            if materialized and str(pred.get("severity", "")) == "high":
                regression_detected = True

        # 检测未预期的回归：baseline 通过、current 失败，且不在 affected_tasks 里。
        affected = set(contract.affected_tasks)
        for task_id, current_result in current_task_results.items():
            if (
                baseline_task_results.get(task_id) == "pass"
                and current_result == "fail"
                and task_id not in affected
            ):
                regression_detected = True

        verified_count = sum(1 for v in benefit_verifications if v["verified"])
        total = len(benefit_verifications)
        if total == 0:
            verdict = VERDICT_PARTIAL
        elif verified_count == total:
            verdict = VERDICT_VERIFIED
        elif verified_count == 0:
            verdict = VERDICT_REFUTED
        else:
            verdict = VERDICT_PARTIAL

        if verdict == VERDICT_VERIFIED and not regression_detected:
            action = ACTION_KEEP
        elif verdict == VERDICT_REFUTED:
            action = ACTION_ROLLBACK
        else:
            action = ACTION_INVESTIGATE

        outcomes.append(
            ContractOutcome(
                contract_id=contract.contract_id,
                evaluated_at=now(),
                benefit_verifications=benefit_verifications,
                risk_verifications=risk_verifications,
                overall_verdict=verdict,
                regression_detected=regression_detected,
                recommended_action=action,
            )
        )

    return outcomes


def summarize_contract_outcomes(outcomes):
    """把一组 ContractOutcome 聚合成整体的演化质量指标。"""
    if not outcomes:
        return {
            "contract_count": 0,
            "contract_verification_rate": 0.0,
            "unexpected_regression_count": 0,
            "verdict_counts": {},
            "action_counts": {},
        }
    verdict_counts = {}
    action_counts = {}
    verified = 0
    regressions = 0
    for outcome in outcomes:
        if isinstance(outcome, ContractOutcome):
            verdict = outcome.overall_verdict
            action = outcome.recommended_action
            regression = outcome.regression_detected
        else:
            verdict = outcome.get("overall_verdict", "")
            action = outcome.get("recommended_action", "")
            regression = outcome.get("regression_detected", False)
        verdict_counts[verdict] = verdict_counts.get(verdict, 0) + 1
        action_counts[action] = action_counts.get(action, 0) + 1
        if verdict == VERDICT_VERIFIED:
            verified += 1
        if regression:
            regressions += 1
    return {
        "contract_count": len(outcomes),
        "contract_verification_rate": round(verified / len(outcomes), 4),
        "unexpected_regression_count": regressions,
        "verdict_counts": verdict_counts,
        "action_counts": action_counts,
    }
