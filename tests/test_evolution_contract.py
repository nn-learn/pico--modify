"""Batch5 改进：falsifiable contract 与 evolution trace 的单元测试。

覆盖：
- EvolutionContract round-trip（to_dict / from_dict）+ 自动补 id/created_at。
- evaluate_contracts 对"预期兑现"判定 verified。
- evaluate_contracts 对"预期未兑现"判定 refuted。
- 意外回归检测（baseline pass -> current fail 且不在 affected_tasks）。
- summarize_contract_outcomes 聚合正确。
- run_store.write_report 挂载 evolution_contracts（不传时不变）。
- aggregate_run_artifacts 的 per_category_metrics（不传 task_categories 时为空）。
"""

import json

from pico.evolution_contract import (
    ACTION_KEEP,
    ACTION_ROLLBACK,
    VERDICT_REFUTED,
    VERDICT_VERIFIED,
    ContractOutcome,
    EvolutionContract,
    evaluate_contracts,
    summarize_contract_outcomes,
)
from pico.run_store import RunStore
from pico.task_state import TaskState
from pico.evaluation.metrics import aggregate_run_artifacts


def test_contract_round_trip_and_auto_ids():
    contract = EvolutionContract(
        diagnosed_root_cause="history budget too small for navigation",
        target_component="middleware",
        component_version_before="1.0.0",
        component_version_after="1.1.0",
        predicted_benefits=[
            {"task_category": "navigation", "metric": "pass_rate", "expected_delta": "+0.1"}
        ],
    )
    assert contract.contract_id.startswith("contract_")
    assert contract.created_at

    restored = EvolutionContract.from_dict(contract.to_dict())
    assert restored.contract_id == contract.contract_id
    assert restored.target_component == "middleware"


def test_evaluate_contracts_verified():
    contract = EvolutionContract(
        target_component="middleware",
        predicted_benefits=[
            {"task_category": "navigation", "metric": "pass_rate", "expected_delta": "+0.1"}
        ],
    )
    baseline = {"per_category_metrics": {"navigation": {"pass_rate": 0.7}}}
    current = {"per_category_metrics": {"navigation": {"pass_rate": 0.85}}}

    outcomes = evaluate_contracts([contract], baseline, current)
    assert len(outcomes) == 1
    assert outcomes[0].overall_verdict == VERDICT_VERIFIED
    assert outcomes[0].recommended_action == ACTION_KEEP
    assert outcomes[0].benefit_verifications[0]["verified"] is True


def test_evaluate_contracts_refuted():
    contract = EvolutionContract(
        target_component="middleware",
        predicted_benefits=[
            {"task_category": "navigation", "metric": "pass_rate", "expected_delta": "+0.1"}
        ],
    )
    baseline = {"per_category_metrics": {"navigation": {"pass_rate": 0.7}}}
    # 实际不升反降 -> 预期未兑现。
    current = {"per_category_metrics": {"navigation": {"pass_rate": 0.65}}}

    outcomes = evaluate_contracts([contract], baseline, current)
    assert outcomes[0].overall_verdict == VERDICT_REFUTED
    assert outcomes[0].recommended_action == ACTION_ROLLBACK


def test_unexpected_regression_detected():
    contract = EvolutionContract(
        target_component="middleware",
        predicted_benefits=[
            {"task_category": "navigation", "metric": "pass_rate", "expected_delta": "+0.1"}
        ],
        affected_tasks=["task_nav_1"],
    )
    baseline = {"per_category_metrics": {"navigation": {"pass_rate": 0.7}}}
    current = {"per_category_metrics": {"navigation": {"pass_rate": 0.85}}}
    # task_debug_1 原本 pass，现在 fail，且不在 affected_tasks -> 意外回归。
    baseline_tasks = {"task_debug_1": "pass"}
    current_tasks = {"task_debug_1": "fail"}

    outcomes = evaluate_contracts([contract], baseline, current, baseline_tasks, current_tasks)
    assert outcomes[0].regression_detected is True
    # 收益虽兑现，但有意外回归 -> 不建议直接 keep。
    assert outcomes[0].recommended_action != ACTION_KEEP


def test_summarize_contract_outcomes():
    outcomes = [
        ContractOutcome("c1", "t", overall_verdict=VERDICT_VERIFIED, recommended_action=ACTION_KEEP),
        ContractOutcome("c2", "t", overall_verdict=VERDICT_REFUTED, recommended_action=ACTION_ROLLBACK,
                        regression_detected=True),
    ]
    summary = summarize_contract_outcomes(outcomes)
    assert summary["contract_count"] == 2
    assert summary["contract_verification_rate"] == 0.5
    assert summary["unexpected_regression_count"] == 1


def test_write_report_attaches_contracts(tmp_path):
    store = RunStore(tmp_path / ".pico" / "runs")
    state = TaskState.create(run_id="run_c1", task_id="task_c1", user_request="x")
    store.start_run(state)
    contract = EvolutionContract(target_component="middleware")

    store.write_report(state, {"stop_reason": "done"}, evolution_contracts=[contract])
    report = json.loads(store.report_path(state.run_id).read_text(encoding="utf-8"))
    assert "evolution_contracts" in report
    assert report["evolution_contracts"][0]["target_component"] == "middleware"


def test_write_report_without_contracts_unchanged(tmp_path):
    store = RunStore(tmp_path / ".pico" / "runs")
    state = TaskState.create(run_id="run_c2", task_id="task_c2", user_request="x")
    store.start_run(state)

    store.write_report(state, {"stop_reason": "done"})
    report = json.loads(store.report_path(state.run_id).read_text(encoding="utf-8"))
    assert "evolution_contracts" not in report


def test_aggregate_per_category_metrics(tmp_path):
    runs_root = tmp_path / "runs"
    runs_root.mkdir(parents=True)
    # 造两个 run：task_nav_1（done）和 task_debug_1（stuck）。
    for run_id, task_id, status in [
        ("run_1", "task_nav_1", "done"),
        ("run_2", "task_debug_1", "stuck"),
    ]:
        run_dir = runs_root / run_id
        run_dir.mkdir()
        (run_dir / "report.json").write_text(
            json.dumps(
                {
                    "task_id": task_id,
                    "status": status,
                    "tool_steps": 3,
                    "attempts": 4,
                    "prompt_metadata": {"prompt_chars": 100},
                }
            ),
            encoding="utf-8",
        )

    categories = {"navigation": ["task_nav_1"], "debug": ["task_debug_1"]}
    result = aggregate_run_artifacts(runs_root, task_categories=categories)
    assert result["per_category_metrics"]["navigation"]["pass_rate"] == 1.0
    assert result["per_category_metrics"]["debug"]["pass_rate"] == 0.0


def test_aggregate_without_categories_is_empty(tmp_path):
    runs_root = tmp_path / "runs"
    runs_root.mkdir(parents=True)
    result = aggregate_run_artifacts(runs_root)
    assert result["per_category_metrics"] == {}
