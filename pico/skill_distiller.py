"""Skill distillation 与 dual feedback（batch7 改进·自进化 harness 知识积累层）。

对齐 2026 Trace2Skill / SkillWeaver / RetroAgent：
- Trace2Skill：从任务轨迹中蒸馏可迁移的 agent skill。
- RetroAgent：retrospective dual intrinsic feedback——不仅从失败中学习，
  还主动分析成功轨迹的共同模式（positive reflection）。

前几批建立了组件化（batch4）、质量保障（batch5）、参数优化（batch6）的能力，
本批建立"从执行历史中自动积累结构化知识"的能力：把成功轨迹里高效的工具调用
序列提炼成可复用的 skill template，并对成功/失败轨迹做双重反馈分析。

设计约束（严格遵守 pico 现有哲学，只增不改）：
- 纯数据 + 纯函数，零外部依赖、零 embedding、零向量检索——全部用规则式
  序列分析 + 频率统计，守住 PDF 05 "保持记忆可解释" 的底线。
- 读取的是标准 trace event（event=="tool_executed"，字段 name/args/tool_status），
  与 agent_loop.emit_trace 现有埋点完全对齐。
- 与 batch3 E4 的 task-experiences topic 呼应：蒸馏出的 skill 可回写该通道复用。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .workspace import now


SKILL_SCHEMA_VERSION = "pico-skill-v1"


@dataclass
class SkillTemplate:
    """从轨迹中提炼的结构化 skill。"""

    skill_id: str
    name: str
    source_run_id: str
    source_task_category: str
    step_sequence: list = field(default_factory=list)
    preconditions: list = field(default_factory=list)
    success_indicators: list = field(default_factory=list)
    transferable_to: list = field(default_factory=list)
    confidence: float = 0.0
    usage_count: int = 0
    created_at: str = ""

    def to_dict(self) -> dict:
        return {
            "schema_version": SKILL_SCHEMA_VERSION,
            "skill_id": self.skill_id,
            "name": self.name,
            "source_run_id": self.source_run_id,
            "source_task_category": self.source_task_category,
            "step_sequence": list(self.step_sequence),
            "preconditions": list(self.preconditions),
            "success_indicators": list(self.success_indicators),
            "transferable_to": list(self.transferable_to),
            "confidence": self.confidence,
            "usage_count": self.usage_count,
            "created_at": self.created_at,
        }

    def to_recipe_line(self) -> str:
        """渲染成一条可写入 task-experiences 的 Recipe 文本，供跨任务复用。"""
        tools = " -> ".join(step.get("tool", "") for step in self.step_sequence)
        return f"Recipe: [{self.source_task_category}] {tools}".strip()


@dataclass
class DualFeedbackReport:
    """双重反馈分析报告。"""

    analyzed_at: str
    total_traces: int
    success_patterns: list = field(default_factory=list)
    failure_patterns: list = field(default_factory=list)
    skills_distilled: list = field(default_factory=list)
    experience_reuse_rate: float = 0.0

    def to_dict(self) -> dict:
        return {
            "analyzed_at": self.analyzed_at,
            "total_traces": self.total_traces,
            "success_patterns": list(self.success_patterns),
            "failure_patterns": list(self.failure_patterns),
            "skills_distilled": [s.to_dict() if hasattr(s, "to_dict") else s for s in self.skills_distilled],
            "experience_reuse_rate": self.experience_reuse_rate,
        }


# --- trace 序列提取（对齐 agent_loop.emit_trace 的字段） ---


def _extract_tool_sequence(events):
    """从一个 run 的 trace events 里提取工具调用序列。

    只看 event=="tool_executed"；每步取 name / args 的 keys / tool_status。
    """
    sequence = []
    for event in events or []:
        if not isinstance(event, dict):
            continue
        if event.get("event") != "tool_executed":
            continue
        args = event.get("args", {})
        args_keys = sorted(args.keys()) if isinstance(args, dict) else []
        sequence.append(
            {
                "tool": str(event.get("name", "")),
                "args_keys": args_keys,
                "status": str(event.get("tool_status", "") or "ok"),
            }
        )
    return sequence


def _run_status(run):
    return str(run.get("status", ""))


def _run_category(run):
    return str(run.get("task_category", "") or run.get("category", "") or "general")


def _is_single_shot_success(sequence):
    """一次性成功：所有工具调用 status 为 ok，且没有重复的 (tool, args_keys)。"""
    if not sequence:
        return False
    if not all(s["status"] == "ok" for s in sequence):
        return False
    signatures = {(s["tool"], tuple(s["args_keys"])) for s in sequence}
    return len(signatures) == len(sequence)


def _is_iterative_success(sequence):
    """迭代成功：出现过非 ok，但最终收敛（存在从非 ok 到 ok 的转折）。"""
    if not sequence:
        return False
    has_failure = any(s["status"] != "ok" for s in sequence)
    return has_failure and _find_turning_point(sequence) is not None


def _find_turning_point(sequence):
    """找到第一次从非 ok 变为 ok 的步骤索引，找不到返回 None。"""
    for i in range(1, len(sequence)):
        if sequence[i - 1]["status"] != "ok" and sequence[i]["status"] == "ok":
            return i
    return None


def _infer_purpose(tool, args_keys):
    mapping = {
        "read_file": "read a target file",
        "list_files": "explore the directory",
        "search": "locate a symbol or pattern",
        "run_shell": "run a command or test",
        "write_file": "create a file",
        "patch_file": "modify a file",
        "delegate": "spawn a sub-task",
    }
    return mapping.get(tool, f"use {tool}")


def _distill_single_shot_skill(run, sequence):
    category = _run_category(run)
    run_id = str(run.get("run_id", ""))
    steps = [
        {
            "tool": s["tool"],
            "args_pattern": {k: "*" for k in s["args_keys"]},
            "purpose": _infer_purpose(s["tool"], s["args_keys"]),
        }
        for s in sequence
    ]
    return SkillTemplate(
        skill_id=f"skill_{run_id[:8]}",
        name=f"{category}_{len(sequence)}step",
        source_run_id=run_id,
        source_task_category=category,
        step_sequence=steps,
        preconditions=[f"needs {len(sequence)} tool calls"],
        success_indicators=["all tools return ok"],
        transferable_to=[category],
        confidence=min(0.9, 0.5 + 0.1 * len(sequence)),
        created_at=now(),
    )


def _distill_iterative_skill(run, sequence, turning_point):
    category = _run_category(run)
    run_id = str(run.get("run_id", ""))
    post = sequence[turning_point:]
    steps = [
        {
            "tool": s["tool"],
            "args_pattern": {k: "*" for k in s["args_keys"]},
            "purpose": _infer_purpose(s["tool"], s["args_keys"]),
        }
        for s in post
    ]
    prior_tool = sequence[turning_point - 1]["tool"]
    return SkillTemplate(
        skill_id=f"skill_{run_id[:8]}_iter",
        name=f"{category}_recovery_{len(post)}step",
        source_run_id=run_id,
        source_task_category=category,
        step_sequence=steps,
        preconditions=[f"after a failing {prior_tool}"],
        success_indicators=["recovered to ok after a failure"],
        transferable_to=[category],
        confidence=min(0.8, 0.4 + 0.1 * len(post)),
        created_at=now(),
    )


def distill_skills_from_traces(run_artifacts, min_confidence=0.6):
    """从成功的任务轨迹中自动提炼 skill template。

    run_artifacts：list[dict]，每个至少含 status / run_id / task_category（或
    category）/ trace_events（list of trace event dict）。
    只对 status=="done" 的成功 run 提炼；一次性成功和迭代成功走不同路径。
    """
    skills = []
    for run in run_artifacts or []:
        if _run_status(run) != "done":
            continue
        sequence = _extract_tool_sequence(run.get("trace_events", []))
        if not sequence:
            continue
        if _is_single_shot_success(sequence):
            skill = _distill_single_shot_skill(run, sequence)
        elif _is_iterative_success(sequence):
            turning = _find_turning_point(sequence)
            skill = _distill_iterative_skill(run, sequence, turning)
        else:
            continue
        if skill.confidence >= min_confidence:
            skills.append(skill)
    return skills


def _extract_common_patterns(runs, min_freq):
    """从一组 run 中提取共同的工具调用模式（相邻工具对 + 单工具出现率）。"""
    if not runs:
        return []
    pattern_counts = {}
    for run in runs:
        seq = _extract_tool_sequence(run.get("trace_events", []))
        for i in range(len(seq) - 1):
            pair = f"{seq[i]['tool']} -> {seq[i + 1]['tool']}"
            pattern_counts[pair] = pattern_counts.get(pair, 0) + 1
        for tool in {s["tool"] for s in seq}:
            key = f"uses_{tool}"
            pattern_counts[key] = pattern_counts.get(key, 0) + 1
    total = len(runs)
    patterns = []
    for pattern, count in sorted(pattern_counts.items(), key=lambda kv: (-kv[1], kv[0])):
        freq = count / total
        if freq >= min_freq:
            patterns.append({"pattern": pattern, "frequency": round(freq, 2), "count": count})
    return patterns


def analyze_dual_feedback(run_artifacts, min_pattern_frequency=0.3, min_confidence=0.6):
    """对成功和失败轨迹做双重反馈分析（RetroAgent 式）。"""
    runs = list(run_artifacts or [])
    successful = [r for r in runs if _run_status(r) == "done"]
    failed = [r for r in runs if _run_status(r) != "done"]

    success_patterns = _extract_common_patterns(successful, min_pattern_frequency)
    failure_patterns = _extract_common_patterns(failed, min_pattern_frequency)

    reuse_rate = compute_experience_reuse_rate(runs)

    return DualFeedbackReport(
        analyzed_at=now(),
        total_traces=len(runs),
        success_patterns=success_patterns,
        failure_patterns=failure_patterns,
        skills_distilled=distill_skills_from_traces(runs, min_confidence=min_confidence),
        experience_reuse_rate=reuse_rate,
    )


_EXPERIENCE_TOPICS = ("task-experiences", "distilled-skills")


def compute_experience_reuse_rate(run_artifacts):
    """经验跨任务复用率。

    分母：所有 run 里沉淀到 task-experiences / distilled-skills 的 durable 条目数。
    分子：后续 run 的 prompt_metadata.relevant_memory.selected_sources 里，
    命中这些经验通道的次数。取不到时返回 0.0，永不抛错。
    """
    total = 0
    reused = 0
    for run in run_artifacts or []:
        for promo in run.get("durable_promotions", []) or []:
            text = str(promo)
            if any(topic in text for topic in _EXPERIENCE_TOPICS):
                total += 1
        relevant = ((run.get("prompt_metadata") or {}).get("relevant_memory") or {})
        for source in relevant.get("selected_sources", []) or []:
            text = str(source)
            if any(topic in text for topic in _EXPERIENCE_TOPICS):
                reused += 1
    if total == 0:
        return 0.0
    return round(reused / total, 4)
