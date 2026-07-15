"""标准化的 trace 事件 schema（batch3 改进 7.1 第三步）。

PDF 7.1 第三步明确要求：把关键节点进一步标准化，尽量都沉淀成结构化事件，
同时把字段定义统一下来，这样查性能退化 / 研究某种策略为什么有效的成本都会降低。

设计约束：
- 纯数据 + 纯函数，零依赖，不改动 runtime 现有的 emit_trace 行为。
- 本模块只提供"事件契约 + 校验/规范化工具"，是否接入由上层决定。
  不接入时 pico 现有的 trace.jsonl 内容一字不变。
- 与 run_store 的 schema_version（batch1 G1）呼应：事件 schema 也带版本。
"""

TRACE_SCHEMA_VERSION = "pico-trace-v1"

# 已知事件类型（与 runtime.emit_trace 现有的 event 取值对齐）。
KNOWN_EVENTS = (
    "run_started",
    "prompt_built",
    "model_requested",
    "model_parsed",
    "tool_executed",
    "checkpoint_created",
    "runtime_identity_mismatch",
    "run_finished",
)

# 事件 -> 所属阶段（与 batch1 B2 的 phase 字段呼应）。
EVENT_PHASE = {
    "run_started": "starting",
    "prompt_built": "planning",
    "model_requested": "thinking",
    "model_parsed": "deciding",
    "tool_executed": "acting",
    "checkpoint_created": "checkpointing",
    "runtime_identity_mismatch": "diagnosing",
    "run_finished": "finalizing",
}


def phase_for_event(event):
    """给一个事件名返回它所属的标准阶段，未知事件归入 'other'。"""
    return EVENT_PHASE.get(str(event), "other")


def normalize_trace_event(payload):
    """把一条 trace event 规范化成带 schema_version + phase 的标准形态。

    - 不丢弃任何已有字段（只补，不删）。
    - 缺 schema_version 时补 TRACE_SCHEMA_VERSION。
    - 缺 phase 时按 event 推导补上。
    - 非 dict 入参原样返回，保证鲁棒。
    """
    if not isinstance(payload, dict):
        return payload
    normalized = dict(payload)
    normalized.setdefault("schema_version", TRACE_SCHEMA_VERSION)
    event = normalized.get("event", "")
    if "phase" not in normalized:
        normalized["phase"] = phase_for_event(event)
    return normalized


def is_known_event(event):
    return str(event) in KNOWN_EVENTS


def validate_trace_event(payload):
    """轻量校验：返回 (ok, problems)。不抛异常，供离线检查 trace 文件用。"""
    problems = []
    if not isinstance(payload, dict):
        return False, ["event payload must be a mapping"]
    event = str(payload.get("event", "")).strip()
    if not event:
        problems.append("missing event name")
    elif not is_known_event(event):
        problems.append(f"unknown event: {event}")
    if "created_at" not in payload:
        problems.append("missing created_at")
    return (len(problems) == 0), problems
