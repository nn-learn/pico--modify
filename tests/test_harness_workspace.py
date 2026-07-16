"""Batch4 改进：harness workspace 组件化的单元测试。

覆盖：
- export_workspace 导出七个组件，且不改动 agent 状态。
- 组件内容 round-trip（to_dict / from_dict）稳定。
- 序列化到目录 + 从目录加载 round-trip 一致。
- diff_workspaces 能正确识别变更组件。
- Pico.export_harness_workspace() 便捷方法可用。
- 零回归：不传 policy_rules 时 Pico 行为不变。
"""

from pathlib import Path

from pico import FakeModelClient, Pico, SessionStore, WorkspaceContext
from pico.harness_workspace import (
    COMPONENT_NAMES,
    HARNESS_SCHEMA_VERSION,
    HarnessComponent,
    HarnessWorkspace,
    diff_workspaces,
    export_workspace,
    export_workspace_to_dir,
    import_workspace_from_dir,
)
from pico.policy import default_policy_rules


def _build_agent(tmp_path, **kwargs):
    (tmp_path / "README.md").write_text("demo repo\n", encoding="utf-8")
    workspace = WorkspaceContext.build(tmp_path)
    session_store = SessionStore(tmp_path / ".pico" / "sessions")
    return Pico(
        model_client=FakeModelClient(["<final>ok</final>"]),
        workspace=workspace,
        session_store=session_store,
        approval_policy="auto",
        **kwargs,
    )


def test_export_workspace_has_seven_components(tmp_path):
    agent = _build_agent(tmp_path)
    workspace = export_workspace(agent)

    assert workspace.schema_version == HARNESS_SCHEMA_VERSION
    names = [comp.name for comp in workspace.components]
    assert names == list(COMPONENT_NAMES)
    assert len(workspace.components) == 7


def test_export_workspace_does_not_mutate_agent(tmp_path):
    agent = _build_agent(tmp_path)
    prefix_hash_before = agent.prefix_state.hash
    history_before = list(agent.session["history"])

    export_workspace(agent)

    assert agent.prefix_state.hash == prefix_hash_before
    assert agent.session["history"] == history_before


def test_trace_schema_component_is_not_editable(tmp_path):
    agent = _build_agent(tmp_path)
    workspace = export_workspace(agent)

    trace_comp = workspace.component("trace_schema")
    assert trace_comp is not None
    assert trace_comp.editable is False
    # 其余组件默认可编辑。
    assert workspace.component("middleware").editable is True


def test_component_round_trip_is_stable():
    comp = HarnessComponent(
        name="middleware",
        version="1.0.0",
        content_hash="abc",
        content={"total_budget": 12000},
    )
    restored = HarnessComponent.from_dict(comp.to_dict())
    assert restored == comp


def test_workspace_dir_round_trip(tmp_path):
    agent = _build_agent(tmp_path)
    workspace = export_workspace(agent)

    out_dir = tmp_path / "harness"
    export_workspace_to_dir(workspace, out_dir)

    assert (out_dir / "manifest.json").exists()
    for name in COMPONENT_NAMES:
        assert (out_dir / f"{name}.json").exists()

    loaded = import_workspace_from_dir(out_dir)
    assert [c.name for c in loaded.components] == list(COMPONENT_NAMES)
    for name in COMPONENT_NAMES:
        assert loaded.component(name).content_hash == workspace.component(name).content_hash


def test_diff_workspaces_detects_changed_component(tmp_path):
    agent = _build_agent(tmp_path)
    before = export_workspace(agent)

    after = HarnessWorkspace.from_dict(before.to_dict())
    # 人为篡改 middleware 组件的 content_hash 模拟一次演化。
    mw = after.component("middleware")
    mw.content_hash = "changed-hash"
    mw.version = "1.1.0"

    result = diff_workspaces(before, after)
    changed_names = [item["name"] for item in result["changed"]]
    assert changed_names == ["middleware"]
    assert result["changed"][0]["version_after"] == "1.1.0"
    assert result["added"] == []
    assert result["removed"] == []


def test_policy_component_prefers_explicit_policy_rules(tmp_path):
    policy = default_policy_rules()
    agent = _build_agent(tmp_path, policy_rules=policy)

    workspace = export_workspace(agent)
    policy_comp = workspace.component("policy")

    assert policy_comp.content == policy.to_dict()


def test_export_harness_workspace_method(tmp_path):
    agent = _build_agent(tmp_path)
    workspace = agent.export_harness_workspace()
    assert len(workspace.components) == 7


def test_agent_without_policy_rules_still_exports_policy_component(tmp_path):
    # 零回归验证：不传 policy_rules 时 policy 属性为 None，
    # 但 policy 组件仍能从现有审批字段拼出等价视图。
    agent = _build_agent(tmp_path)
    assert agent.policy_rules is None

    workspace = export_workspace(agent)
    policy_comp = workspace.component("policy")
    assert "global_approval_policy" in policy_comp.content
    assert policy_comp.content["global_approval_policy"] == "auto"
