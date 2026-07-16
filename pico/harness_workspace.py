"""Harness workspace 组件化（batch4 改进·自进化 harness 第一步）。

对齐 2026 AHE（Agentic Harness Engineering）的 Component Observability 原则：
"every editable harness component has a file-level representation"。
只有把散落在各处的 harness 组成部分收敛成一份统一的、可序列化的组件清单，
后续的 evolve agent 才能"看到"自己能改什么、每个改动影响了什么。

设计约束（严格遵守 pico 现有哲学，只增不改）：
- 纯数据 + 纯函数，零外部依赖，不引入运行时状态。
- 本模块只提供"从现有 Pico 实例导出组件清单 / 序列化到目录 / 从目录加载"，
  是否接入由上层决定；不接入时 pico 现有行为完全不变。
- 与 batch3 的 policy.py / trace_schema.py / prompt_prefix.py 分片指纹呼应：
  policy、trace_schema 已经是独立组件，这里把其余五个组件也补上文件级表示。
- 严格贴合 PDF 7.1 第二步"边界规则独立化"的延伸——不仅规则要独立，
  所有 harness 组件都应有独立的、可复用、可审计、可版本化的表示。
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path

from .workspace import now


HARNESS_SCHEMA_VERSION = "pico-harness-v1"

# AHE 七个正交组件的规范名。顺序即导出顺序，保证目录内容稳定可 diff。
COMPONENT_NAMES = (
    "system_prompt",
    "tool_descriptions",
    "middleware",
    "policy",
    "skills",
    "sub_agent_configs",
    "trace_schema",
)


def _hash_json(payload) -> str:
    """对任意可 JSON 序列化的内容算稳定 SHA-256。"""
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, ensure_ascii=True).encode("utf-8")
    ).hexdigest()


@dataclass
class HarnessComponent:
    """一个可独立编辑的 harness 组件。

    字段对齐 AHE 的 component observability：每个组件都有名字、版本、
    内容指纹、内容本体，以及"谁在什么时候改的"这类溯源信息，
    保证 action space 是显式且可回滚的。
    """

    name: str
    version: str
    content_hash: str
    content: dict | str
    editable: bool = True
    last_modified_by: str = "default"  # "human" | "evolve_agent" | "default"
    last_modified_at: str = ""

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "version": self.version,
            "content_hash": self.content_hash,
            "editable": self.editable,
            "last_modified_by": self.last_modified_by,
            "last_modified_at": self.last_modified_at,
            "content": self.content,
        }

    @classmethod
    def from_dict(cls, data) -> "HarnessComponent":
        data = dict(data or {})
        return cls(
            name=str(data.get("name", "")),
            version=str(data.get("version", "")),
            content_hash=str(data.get("content_hash", "")),
            content=data.get("content", {}),
            editable=bool(data.get("editable", True)),
            last_modified_by=str(data.get("last_modified_by", "default")),
            last_modified_at=str(data.get("last_modified_at", "")),
        )


@dataclass
class HarnessWorkspace:
    """pico harness 的完整组件清单。"""

    schema_version: str = HARNESS_SCHEMA_VERSION
    components: list = field(default_factory=list)
    created_at: str = ""
    updated_at: str = ""

    def component(self, name):
        """按名字取组件，不存在返回 None。"""
        for comp in self.components:
            if comp.name == name:
                return comp
        return None

    def to_dict(self) -> dict:
        return {
            "schema_version": self.schema_version,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "components": [comp.to_dict() for comp in self.components],
        }

    @classmethod
    def from_dict(cls, data) -> "HarnessWorkspace":
        data = dict(data or {})
        return cls(
            schema_version=str(data.get("schema_version", HARNESS_SCHEMA_VERSION)),
            created_at=str(data.get("created_at", "")),
            updated_at=str(data.get("updated_at", "")),
            components=[HarnessComponent.from_dict(item) for item in data.get("components", [])],
        )


# --- 从 Pico 实例导出各组件（纯读取，不改动 agent 任何状态） ---


def _extract_system_prompt(agent) -> HarnessComponent:
    prefix = getattr(agent, "prefix_state", None)
    # batch3 prompt_prefix 已经有 rules_hash 子块指纹，直接复用作为 content_hash。
    rules_hash = getattr(prefix, "rules_hash", "") if prefix is not None else ""
    rules_text = getattr(prefix, "rules_text", "") if prefix is not None else ""
    content = {"rules_text": rules_text}
    return HarnessComponent(
        name="system_prompt",
        version="1.0.0",
        content_hash=rules_hash or _hash_json(content),
        content=content,
    )


def _extract_tool_descriptions(agent) -> HarnessComponent:
    prefix = getattr(agent, "prefix_state", None)
    tools_hash = getattr(prefix, "tools_hash", "") if prefix is not None else ""
    tools = getattr(agent, "tools", {}) or {}
    content = {
        "tools": [
            {
                "name": name,
                "schema": spec.get("schema", {}),
                "description": spec.get("description", ""),
                "risky": spec.get("risky", False),
                "risk_class": spec.get("risk_class", "read"),
            }
            for name, spec in tools.items()
        ]
    }
    return HarnessComponent(
        name="tool_descriptions",
        version="1.0.0",
        content_hash=tools_hash or _hash_json(content),
        content=content,
    )


def _extract_middleware(agent) -> HarnessComponent:
    cm = getattr(agent, "context_manager", None)
    content = {
        "total_budget": getattr(cm, "total_budget", None),
        "section_budgets": dict(getattr(cm, "section_budgets", {}) or {}),
        "section_floors": dict(getattr(cm, "section_floors", {}) or {}),
        "reduction_order": list(getattr(cm, "reduction_order", ()) or ()),
    }
    return HarnessComponent(
        name="middleware",
        version="1.0.0",
        content_hash=_hash_json(content),
        content=content,
    )


def _extract_policy(agent) -> HarnessComponent:
    # policy 组件优先复用 agent 上显式挂载的 PolicyRules（若上层通过 batch5/未来接入）。
    # 没有显式 policy 时，用 agent 现有的审批相关字段拼一份等价视图，保证组件永远存在。
    policy = getattr(agent, "policy_rules", None)
    if policy is not None and hasattr(policy, "to_dict"):
        content = policy.to_dict()
    else:
        content = {
            "approval_by_key": dict(getattr(agent, "tool_approval_overrides", {}) or {}),
            "allowed_tools": list(getattr(agent, "allowed_tools", None) or []),
            "run_mode": "read_only" if getattr(agent, "read_only", False) else "default",
            "global_approval_policy": getattr(agent, "approval_policy", "ask"),
        }
    return HarnessComponent(
        name="policy",
        version="1.0.0",
        content_hash=_hash_json(content),
        content=content,
    )


def _extract_skills(agent) -> HarnessComponent:
    # skills 组件来自 durable memory 的 topic 内容（batch3 E4 的 task-experiences 等）。
    # 读取失败时退回空内容，不影响导出流程。
    durable_topics = {}
    try:
        from .features.memory import DurableMemoryStore

        memory = getattr(agent, "memory", None)
        root = getattr(memory, "workspace_root", None)
        if root is not None:
            store = DurableMemoryStore(Path(root))
            for entry in store.load_index():
                topic = entry.get("topic", "")
                if not topic:
                    continue
                notes = store.load_topic_notes(topic)
                durable_topics[topic] = {
                    "title": entry.get("title", ""),
                    "notes": [note.get("text", "") for note in notes],
                }
    except Exception:
        durable_topics = {}
    content = {"durable_topics": durable_topics}
    return HarnessComponent(
        name="skills",
        version="1.0.0",
        content_hash=_hash_json(content),
        content=content,
    )


def _extract_sub_agent_configs(agent) -> HarnessComponent:
    content = {
        "max_steps": getattr(agent, "max_steps", None),
        "max_depth": getattr(agent, "max_depth", None),
        "max_new_tokens": getattr(agent, "max_new_tokens", None),
        "feature_flags": dict(getattr(agent, "feature_flags", {}) or {}),
        "prompt_cache_retention_policy": getattr(agent, "prompt_cache_retention_policy", None),
    }
    return HarnessComponent(
        name="sub_agent_configs",
        version="1.0.0",
        content_hash=_hash_json(content),
        content=content,
    )


def _extract_trace_schema(agent=None) -> HarnessComponent:
    from .trace_schema import EVENT_PHASE, KNOWN_EVENTS, TRACE_SCHEMA_VERSION

    content = {
        "known_events": list(KNOWN_EVENTS),
        "event_phase": dict(EVENT_PHASE),
    }
    return HarnessComponent(
        name="trace_schema",
        version=TRACE_SCHEMA_VERSION,
        content_hash=_hash_json(content),
        content=content,
        editable=False,  # trace schema 是契约层，不应被 evolve agent 随意修改。
    )


_EXTRACTORS = {
    "system_prompt": _extract_system_prompt,
    "tool_descriptions": _extract_tool_descriptions,
    "middleware": _extract_middleware,
    "policy": _extract_policy,
    "skills": _extract_skills,
    "sub_agent_configs": _extract_sub_agent_configs,
    "trace_schema": _extract_trace_schema,
}


def export_workspace(agent) -> HarnessWorkspace:
    """从现有 Pico 实例导出完整的 harness workspace（七个组件）。

    纯读取：不修改 agent 任何状态。任一组件提取异常都不会中断整体导出，
    异常组件会退化为一个空内容的占位组件，保证清单长度稳定为 7。
    """
    stamp = now()
    components = []
    for name in COMPONENT_NAMES:
        extractor = _EXTRACTORS[name]
        try:
            comp = extractor(agent)
        except Exception:
            comp = HarnessComponent(
                name=name,
                version="0.0.0",
                content_hash=_hash_json({}),
                content={},
            )
        comp.last_modified_at = comp.last_modified_at or stamp
        components.append(comp)
    return HarnessWorkspace(components=components, created_at=stamp, updated_at=stamp)


def export_workspace_to_dir(workspace: HarnessWorkspace, output_dir) -> Path:
    """把 harness workspace 导出为文件目录，每个组件一个 JSON 文件。

    额外写一份 manifest.json 记录 schema 版本与组件顺序，方便 diff / 审计。
    """
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    manifest = {
        "schema_version": workspace.schema_version,
        "created_at": workspace.created_at,
        "updated_at": workspace.updated_at,
        "components": [comp.name for comp in workspace.components],
    }
    (output_dir / "manifest.json").write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    for comp in workspace.components:
        path = output_dir / f"{comp.name}.json"
        path.write_text(
            json.dumps(comp.to_dict(), indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
    return output_dir


def import_workspace_from_dir(input_dir) -> HarnessWorkspace:
    """从文件目录加载 harness workspace。

    读取 manifest.json 决定组件顺序（缺失时按文件名排序）。
    """
    input_dir = Path(input_dir)
    manifest_path = input_dir / "manifest.json"
    order = None
    schema_version = HARNESS_SCHEMA_VERSION
    created_at = ""
    updated_at = ""
    if manifest_path.exists():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        order = list(manifest.get("components", []))
        schema_version = str(manifest.get("schema_version", HARNESS_SCHEMA_VERSION))
        created_at = str(manifest.get("created_at", ""))
        updated_at = str(manifest.get("updated_at", ""))

    component_files = {}
    for path in input_dir.glob("*.json"):
        if path.name == "manifest.json":
            continue
        data = json.loads(path.read_text(encoding="utf-8"))
        component_files[path.stem] = HarnessComponent.from_dict(data)

    if order:
        components = [component_files[name] for name in order if name in component_files]
        # 追加 manifest 未列出的额外组件，避免丢文件。
        components.extend(
            comp for name, comp in sorted(component_files.items()) if name not in order
        )
    else:
        components = [comp for _, comp in sorted(component_files.items())]

    return HarnessWorkspace(
        schema_version=schema_version,
        components=components,
        created_at=created_at,
        updated_at=updated_at,
    )


def diff_workspaces(before: HarnessWorkspace, after: HarnessWorkspace) -> dict:
    """对比两份 harness workspace，返回哪些组件的 content_hash 变了。

    供 batch5 的 evolution contract 引用：声明"这次改了哪个组件、版本从 X 到 Y"。
    """
    before_map = {c.name: c for c in before.components}
    after_map = {c.name: c for c in after.components}
    changed = []
    added = []
    removed = []
    for name, after_comp in after_map.items():
        before_comp = before_map.get(name)
        if before_comp is None:
            added.append(name)
        elif before_comp.content_hash != after_comp.content_hash:
            changed.append(
                {
                    "name": name,
                    "version_before": before_comp.version,
                    "version_after": after_comp.version,
                    "hash_before": before_comp.content_hash,
                    "hash_after": after_comp.content_hash,
                }
            )
    for name in before_map:
        if name not in after_map:
            removed.append(name)
    return {"changed": changed, "added": added, "removed": removed}
