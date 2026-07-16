"""Batch6 改进：middleware 参数化的单元测试。

覆盖：
- 默认配置逐字节等于现有硬编码（total_budget/section_budgets/floors/reduction_order）。
- MiddlewareConfig round-trip（to_dict / from_dict）稳定。
- LoopDetectionConfig.resolve_max_attempts 三种公式正确。
- ContextManager 在提供 middleware_config 时应用自定义预算。
- ContextManager 不提供 middleware_config 时行为不变（零回归）。
- CriticalEventConfig 开关能关闭某类关键事件检测。
- Pico 接入 middleware_config 后 metadata 报出 config_hash。
- repeated_tool_call 的 check_window 可配置。
"""

from pico import FakeModelClient, Pico, SessionStore, WorkspaceContext
from pico.context_manager import (
    DEFAULT_REDUCTION_ORDER,
    DEFAULT_SECTION_BUDGETS,
    DEFAULT_TOTAL_BUDGET,
    ContextManager,
)
from pico.middleware_config import (
    CompressionConfig,
    CriticalEventConfig,
    LoopDetectionConfig,
    MiddlewareConfig,
    default_middleware_config,
)


def _build_agent(tmp_path, outputs=None, **kwargs):
    (tmp_path / "README.md").write_text("demo repo\n", encoding="utf-8")
    workspace = WorkspaceContext.build(tmp_path)
    session_store = SessionStore(tmp_path / ".pico" / "sessions")
    return Pico(
        model_client=FakeModelClient(outputs or ["<final>ok</final>"]),
        workspace=workspace,
        session_store=session_store,
        approval_policy="auto",
        **kwargs,
    )


def test_default_config_matches_existing_constants():
    config = default_middleware_config()
    assert config.compression.total_budget == DEFAULT_TOTAL_BUDGET
    assert config.compression.section_budgets == DEFAULT_SECTION_BUDGETS
    assert tuple(config.compression.reduction_order) == DEFAULT_REDUCTION_ORDER
    assert config.compression.recent_window == 6
    assert config.compression.critical_event_budget == 240
    assert config.compression.older_entry_line_limit == 60


def test_config_round_trip_is_stable():
    config = MiddlewareConfig(
        compression=CompressionConfig(total_budget=9000, recent_window=4),
        loop_detection=LoopDetectionConfig(check_window=3, max_attempts_formula="max_steps_plus_4"),
        critical_events=CriticalEventConfig(detect_shell_failures=False),
    )
    restored = MiddlewareConfig.from_dict(config.to_dict())
    assert restored.to_dict() == config.to_dict()


def test_resolve_max_attempts_formulas():
    default_cfg = LoopDetectionConfig(max_attempts_formula="max_steps_3x")
    assert default_cfg.resolve_max_attempts(6) == max(6 * 3, 6 + 4)

    plus4 = LoopDetectionConfig(max_attempts_formula="max_steps_plus_4")
    assert plus4.resolve_max_attempts(6) == 10

    custom = LoopDetectionConfig(max_attempts_formula="custom", max_attempts_custom=99)
    assert custom.resolve_max_attempts(6) == 99
    # custom 值过小时至少保证 > max_steps，避免死循环。
    tiny = LoopDetectionConfig(max_attempts_formula="custom", max_attempts_custom=1)
    assert tiny.resolve_max_attempts(6) == 7


def test_invalid_formula_rejected():
    import pytest

    with pytest.raises(ValueError):
        LoopDetectionConfig(max_attempts_formula="nope")


def test_context_manager_honors_custom_budget(tmp_path):
    agent = _build_agent(tmp_path)
    config = MiddlewareConfig(compression=CompressionConfig(total_budget=7777))
    cm = ContextManager(agent, middleware_config=config)
    assert cm.total_budget == 7777


def test_context_manager_explicit_arg_wins_over_config(tmp_path):
    agent = _build_agent(tmp_path)
    config = MiddlewareConfig(compression=CompressionConfig(total_budget=7777))
    # 显式传入 total_budget 时，优先级高于 config。
    cm = ContextManager(agent, total_budget=5000, middleware_config=config)
    assert cm.total_budget == 5000


def test_context_manager_without_config_is_unchanged(tmp_path):
    agent = _build_agent(tmp_path)
    cm = ContextManager(agent)
    assert cm.total_budget == DEFAULT_TOTAL_BUDGET
    assert cm._middleware_config is None


def test_critical_event_detection_can_be_disabled(tmp_path):
    agent = _build_agent(tmp_path)
    shell_fail = {"role": "tool", "name": "run_shell", "args": {"command": "pytest"}, "content": "exit_code: 1\nboom"}

    cm_default = ContextManager(agent)
    assert cm_default._is_critical_tool_event(shell_fail) is True

    config = MiddlewareConfig(critical_events=CriticalEventConfig(detect_shell_failures=False))
    cm_off = ContextManager(agent, middleware_config=config)
    assert cm_off._is_critical_tool_event(shell_fail) is False


def test_pico_reports_middleware_config_hash(tmp_path):
    config = default_middleware_config()
    agent = _build_agent(tmp_path, middleware_config=config)
    _, metadata = agent._build_prompt_and_metadata("hello")
    assert metadata["middleware_config_hash"] == config.config_hash()


def test_pico_without_middleware_config_reports_empty_hash(tmp_path):
    agent = _build_agent(tmp_path)
    assert agent.middleware_config is None
    _, metadata = agent._build_prompt_and_metadata("hello")
    assert metadata["middleware_config_hash"] == ""


def test_repeated_tool_call_window_is_configurable(tmp_path):
    config = MiddlewareConfig(loop_detection=LoopDetectionConfig(check_window=3))
    agent = _build_agent(tmp_path, middleware_config=config)
    call = {"role": "tool", "name": "list_files", "args": {"path": "."}, "content": "x"}
    # 只有两次相同调用时，window=3 不应判定为重复。
    agent.session["history"] = [dict(call), dict(call)]
    assert agent.repeated_tool_call("list_files", {"path": "."}) is False
    # 三次相同调用达到窗口，判定为重复。
    agent.session["history"] = [dict(call), dict(call), dict(call)]
    assert agent.repeated_tool_call("list_files", {"path": "."}) is True
