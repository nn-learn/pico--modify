"""Batch7 改进：skill distillation 与 dual feedback 的单元测试。

覆盖：
- 一次性成功轨迹蒸馏出 single-shot skill。
- 迭代成功轨迹（有失败再恢复）蒸馏出 recovery skill。
- 失败 run 不产出 skill。
- analyze_dual_feedback 同时给出成功/失败模式。
- compute_experience_reuse_rate 计算正确。
- SkillTemplate round-trip + to_recipe_line。
- DURABLE_TOPIC_DEFAULTS 含 distilled-skills；runtime 正则能路由 Skill:。
"""

from pico.features.memory import DURABLE_TOPIC_DEFAULTS
from pico.runtime import DURABLE_MEMORY_LINE_PATTERNS
from pico.skill_distiller import (
    SkillTemplate,
    analyze_dual_feedback,
    compute_experience_reuse_rate,
    distill_skills_from_traces,
)


def _tool_event(name, args_keys, status="ok"):
    return {
        "event": "tool_executed",
        "name": name,
        "args": {k: "v" for k in args_keys},
        "tool_status": status,
    }


def _run(run_id, status, category, events, **extra):
    base = {
        "run_id": run_id,
        "status": status,
        "task_category": category,
        "trace_events": events,
    }
    base.update(extra)
    return base


def test_single_shot_success_distills_skill():
    run = _run(
        "run_abc12345",
        "done",
        "navigation",
        [
            _tool_event("list_files", ["path"]),
            _tool_event("read_file", ["path", "start", "end"]),
        ],
    )
    skills = distill_skills_from_traces([run])
    assert len(skills) == 1
    skill = skills[0]
    assert skill.source_task_category == "navigation"
    assert [s["tool"] for s in skill.step_sequence] == ["list_files", "read_file"]
    assert skill.confidence >= 0.6


def test_iterative_success_distills_recovery_skill():
    run = _run(
        "run_def67890",
        "done",
        "debug",
        [
            _tool_event("run_shell", ["command"], status="error"),
            _tool_event("read_file", ["path"], status="ok"),
            _tool_event("patch_file", ["path"], status="ok"),
        ],
    )
    skills = distill_skills_from_traces([run])
    assert len(skills) == 1
    skill = skills[0]
    assert skill.skill_id.endswith("_iter")
    # 转折点之后的步骤才进 recipe（read_file, patch_file）。
    assert [s["tool"] for s in skill.step_sequence] == ["read_file", "patch_file"]


def test_failed_run_produces_no_skill():
    run = _run(
        "run_fail0001",
        "stuck",
        "debug",
        [_tool_event("run_shell", ["command"], status="error")],
    )
    assert distill_skills_from_traces([run]) == []


def test_analyze_dual_feedback_reports_both_sides():
    success = _run(
        "run_s1",
        "done",
        "debug",
        [_tool_event("run_shell", ["command"]), _tool_event("patch_file", ["path"])],
    )
    failure = _run(
        "run_f1",
        "stuck",
        "debug",
        [_tool_event("read_file", ["path"]), _tool_event("read_file", ["path"], status="error")],
    )
    report = analyze_dual_feedback([success, failure], min_pattern_frequency=0.5)
    assert report.total_traces == 2
    assert any("run_shell" in p["pattern"] for p in report.success_patterns)
    assert report.failure_patterns  # 至少有一个失败模式


def test_compute_experience_reuse_rate():
    runs = [
        # 第一个 run 沉淀了两条经验。
        {
            "durable_promotions": ["task-experiences: lesson A", "distilled-skills: recipe B"],
            "prompt_metadata": {},
        },
        # 第二个 run 复用了其中一条。
        {
            "durable_promotions": [],
            "prompt_metadata": {
                "relevant_memory": {"selected_sources": ["task-experiences/topic"]}
            },
        },
    ]
    rate = compute_experience_reuse_rate(runs)
    # 分母 2 条沉淀，分子 1 次复用。
    assert rate == 0.5


def test_compute_experience_reuse_rate_zero_when_no_experience():
    assert compute_experience_reuse_rate([{"durable_promotions": [], "prompt_metadata": {}}]) == 0.0


def test_skill_template_round_trip_and_recipe():
    skill = SkillTemplate(
        skill_id="skill_x",
        name="navigation_2step",
        source_run_id="run_x",
        source_task_category="navigation",
        step_sequence=[{"tool": "list_files"}, {"tool": "read_file"}],
        confidence=0.7,
    )
    data = skill.to_dict()
    assert data["skill_id"] == "skill_x"
    assert "list_files -> read_file" in skill.to_recipe_line()


def test_distilled_skills_topic_registered():
    assert "distilled-skills" in DURABLE_TOPIC_DEFAULTS
    topics = [topic for topic, _ in DURABLE_MEMORY_LINE_PATTERNS]
    assert "distilled-skills" in topics


def test_skill_pattern_routes_to_distilled_topic():
    matched_topic = None
    for topic, pattern in DURABLE_MEMORY_LINE_PATTERNS:
        if pattern.match("Skill: list_files -> read_file"):
            matched_topic = topic
            break
    assert matched_topic == "distilled-skills"
