"""Middleware 参数化（batch6 改进·自进化 harness 第三支柱）。

对齐 2026 AHE 的核心发现：middleware（context compression、loop detection、
critical-event 保留）才是 harness 性能增益的主要来源，而不是 system prompt 的
文字调整。要让 middleware 能被 evolve agent 优化，第一步是把它从散落的硬编码
常量收敛成一份可配置、可实验、可 A/B 的参数化组件。

设计约束（严格遵守 pico 现有哲学，只增不改）：
- 纯数据 dataclass，零外部依赖。默认值逐字节等于现有硬编码，
  不提供 middleware_config 时 pico 行为完全不变。
- ContextManager / AgentLoop 只在"字段存在"时读取配置，否则回退现状常量。
- 与 batch4 的 harness_workspace"middleware 组件"呼应：本配置就是该组件的可编辑本体。
- 严格贴合 PDF 7.1 第一步"把中间过程纳入评测"的延伸——中间过程不仅要被评测，
  还要能基于评测结果被调参和优化。
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field


MIDDLEWARE_SCHEMA_VERSION = "pico-middleware-v1"

# 与 context_manager 现有硬编码保持逐字节一致。
_DEFAULT_TOTAL_BUDGET = 12000
_DEFAULT_SECTION_BUDGETS = {
    "prefix": 3600,
    "memory": 1600,
    "relevant_memory": 1200,
    "history": 5200,
}
_DEFAULT_SECTION_FLOORS = {
    "prefix": 1200,
    "memory": 400,
    "relevant_memory": 300,
    "history": 1500,
}
_DEFAULT_REDUCTION_ORDER = ("relevant_memory", "history", "memory", "prefix")

# 合法的 max_attempts 公式（与 agent_loop 现有行为对齐）。
MAX_ATTEMPTS_FORMULAS = ("max_steps_3x", "max_steps_plus_4", "custom")


@dataclass
class CompressionConfig:
    """context compression 的可配置参数。默认值 == context_manager 现有常量。"""

    total_budget: int = _DEFAULT_TOTAL_BUDGET
    section_budgets: dict = field(default_factory=lambda: dict(_DEFAULT_SECTION_BUDGETS))
    section_floors: dict = field(default_factory=lambda: dict(_DEFAULT_SECTION_FLOORS))
    reduction_order: tuple = _DEFAULT_REDUCTION_ORDER
    # 最近窗口大小（context_manager._render_history_section 现为 6）。
    recent_window: int = 6
    # 关键事件保留预算（batch2 F2 现为 240）。
    critical_event_budget: int = 240
    # 旧非关键条目行数限制（context_manager 现为 60）。
    older_entry_line_limit: int = 60


@dataclass
class LoopDetectionConfig:
    """循环检测的可配置参数。默认值 == agent_loop 现有行为。"""

    # repeated_tool_call 检查最近几次调用（runtime.repeated_tool_call 现为 2）。
    check_window: int = 2
    # max_attempts 公式：默认与 agent_loop 的 max(max_steps*3, max_steps+4) 等价。
    max_attempts_formula: str = "max_steps_3x"
    max_attempts_custom: int = 0

    def __post_init__(self):
        if self.max_attempts_formula not in MAX_ATTEMPTS_FORMULAS:
            raise ValueError(
                f"max_attempts_formula must be one of {list(MAX_ATTEMPTS_FORMULAS)}"
            )

    def resolve_max_attempts(self, max_steps):
        """按公式解析出 max_attempts，供 agent_loop 调用。

        - max_steps_3x（默认）：max(max_steps*3, max_steps+4)，与现有逐字节一致。
        - max_steps_plus_4：max_steps + 4。
        - custom：固定值 max_attempts_custom（至少保证 >= max_steps+1，避免死循环）。
        """
        if self.max_attempts_formula == "custom":
            return max(int(self.max_attempts_custom), int(max_steps) + 1)
        if self.max_attempts_formula == "max_steps_plus_4":
            return int(max_steps) + 4
        return max(int(max_steps) * 3, int(max_steps) + 4)


@dataclass
class CriticalEventConfig:
    """关键事件检测的可配置规则。默认值 == _is_critical_tool_event 现有逻辑。"""

    detect_shell_failures: bool = True
    detect_error_prefix: bool = True
    detect_write_changes: bool = True
    # "error:" 前缀是否区分大小写（现有实现是不区分：content.strip().lower()）。
    error_prefix_case_sensitive: bool = False


@dataclass
class MiddlewareConfig:
    """harness middleware 的完整配置（batch4 middleware 组件的可编辑本体）。"""

    schema_version: str = MIDDLEWARE_SCHEMA_VERSION
    compression: CompressionConfig = field(default_factory=CompressionConfig)
    loop_detection: LoopDetectionConfig = field(default_factory=LoopDetectionConfig)
    critical_events: CriticalEventConfig = field(default_factory=CriticalEventConfig)
    enabled: bool = True

    def to_dict(self) -> dict:
        return {
            "schema_version": self.schema_version,
            "enabled": self.enabled,
            "compression": {
                "total_budget": self.compression.total_budget,
                "section_budgets": dict(self.compression.section_budgets),
                "section_floors": dict(self.compression.section_floors),
                "reduction_order": list(self.compression.reduction_order),
                "recent_window": self.compression.recent_window,
                "critical_event_budget": self.compression.critical_event_budget,
                "older_entry_line_limit": self.compression.older_entry_line_limit,
            },
            "loop_detection": asdict(self.loop_detection),
            "critical_events": asdict(self.critical_events),
        }

    @classmethod
    def from_dict(cls, data) -> "MiddlewareConfig":
        data = dict(data or {})
        comp = dict(data.get("compression", {}) or {})
        loop = dict(data.get("loop_detection", {}) or {})
        crit = dict(data.get("critical_events", {}) or {})
        compression = CompressionConfig(
            total_budget=int(comp.get("total_budget", _DEFAULT_TOTAL_BUDGET)),
            section_budgets=dict(comp.get("section_budgets", _DEFAULT_SECTION_BUDGETS)),
            section_floors=dict(comp.get("section_floors", _DEFAULT_SECTION_FLOORS)),
            reduction_order=tuple(comp.get("reduction_order", _DEFAULT_REDUCTION_ORDER)),
            recent_window=int(comp.get("recent_window", 6)),
            critical_event_budget=int(comp.get("critical_event_budget", 240)),
            older_entry_line_limit=int(comp.get("older_entry_line_limit", 60)),
        )
        loop_detection = LoopDetectionConfig(
            check_window=int(loop.get("check_window", 2)),
            max_attempts_formula=str(loop.get("max_attempts_formula", "max_steps_3x")),
            max_attempts_custom=int(loop.get("max_attempts_custom", 0)),
        )
        critical_events = CriticalEventConfig(
            detect_shell_failures=bool(crit.get("detect_shell_failures", True)),
            detect_error_prefix=bool(crit.get("detect_error_prefix", True)),
            detect_write_changes=bool(crit.get("detect_write_changes", True)),
            error_prefix_case_sensitive=bool(crit.get("error_prefix_case_sensitive", False)),
        )
        return cls(
            schema_version=str(data.get("schema_version", MIDDLEWARE_SCHEMA_VERSION)),
            compression=compression,
            loop_detection=loop_detection,
            critical_events=critical_events,
            enabled=bool(data.get("enabled", True)),
        )

    def config_hash(self) -> str:
        """稳定指纹，供 report/metrics 区分不同 middleware 配置的实验。"""
        return hashlib.sha256(
            json.dumps(self.to_dict(), sort_keys=True, ensure_ascii=True).encode("utf-8")
        ).hexdigest()


def default_middleware_config() -> MiddlewareConfig:
    """一份与现有硬编码逐字节等价的默认配置。"""
    return MiddlewareConfig()
