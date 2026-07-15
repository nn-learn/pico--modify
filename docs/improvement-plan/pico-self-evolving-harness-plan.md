## Pico 自进化 Harness 改进设计方案（Batch 4–7·2026 前沿对齐版）

> **本文档是 `pico-improvement-plan.md` 的续篇**。前三批（Batch 1–3）已实现并合入 `batch3-improvements` 分支，覆盖了感知层、控制层的基础设施。本方案在此基础上引入 2026 年下半年**自进化 Harness** 研究的核心范式，将 pico 从"健壮的手写 agent loop"推向"可以自主演化的 harness 系统"。
>
> **设计原则与续篇一致**:严格贴合 `2-ln.pdf` 7.1 节"harness 改进"三步路线图的延伸方向，融入 AHE（Agentic Harness Engineering）、Meta-Harness、Trace2Skill、RetroAgent 等 2026 前沿框架。所有改进**只做增量**，默认可关闭，不改动现有主链路。
>
> 每一节结构：**2026 前沿来源 → 当前 pico 的问题 → 具体修改内容 → 预期收益 → PDF 对齐点**。

---

### 全景对齐表

| 批次 | 2026 前沿来源 | 解决的核心问题 | 修改的文件（新增/改动） | PDF 对齐 |
|------|-------------|-------------|---------------------|---------|
| Batch 4 | AHE 七组件正交化 + Component Observability | harness 组件散落在代码里，无法被 agent 自主编辑 | `pico/harness_workspace.py`（新）+ `pico/policy.py` / `pico/trace_schema.py` / `pico/prompt_prefix.py`（小改） | 7.1 步骤 2 延伸 |
| Batch 5 | AHE Falsifiable Contracts + Decision Observability | 每次 harness 修改没有可证伪的预期，无法自动验证 | `pico/evolution_contract.py`（新）+ `pico/run_store.py` / `pico/evaluation/metrics.py`（小改） | 7.1 步骤 3 延伸 + 08 度量 |
| Batch 6 | AHE Middleware Evolution + HALO | middleware 策略硬编码，无法做 A/B 实验和参数演化 | `pico/middleware_config.py`（新）+ `pico/context_manager.py` / `pico/agent_loop.py`（小改） | 7.1 步骤 1 直接对应 |
| Batch 7 | Trace2Skill + SkillWeaver + RetroAgent | 经验沉淀是被动的，没有从轨迹中自动提炼 skill | `pico/skill_distiller.py`（新）+ `pico/features/memory.py`（小改） | 05 经验复用延伸 + 08 |

---

### 一、2026 自进化 Harness 研究综述

#### 1.1 AHE（Agentic Harness Engineering，Arxiv 2604.25850）

AHE 是 2026 年最重要的 harness 演化框架。它的核心发现是：**prompt-only 的自进化（只改 system prompt）不仅增益有限，还会引发回归**。真正的性能提升来自 structural additions——middleware 策略、tool guards、long-term memory 这些结构性组件的协同演化。

AHE 将 harness 拆解为七个正交组件：system prompts、tool descriptions、tool implementations、middleware、skills、sub-agent configurations、long-term memory。每个组件有独立的文件级表示，可以被 agent 独立编辑。框架使用三个 agent 角色共享同一 base model：Code Agent（执行任务）、Agent Debugger（分析 trace 并生成诊断报告）、Evolve Agent（读诊断报告并修改 harness 组件）。

AHE 还建立了三个可观测性支柱：Component Observability（每个可编辑组件有文件级表示）、Experience Observability（将百万 token 的原始轨迹蒸馏为分层的证据语料）、Decision Observability（每次编辑附带可证伪的预期，后续自动验证）。

#### 1.2 Meta-Harness & HALO

Meta-Harness 把 harness 的 instructions、routing logic、validation scripts 当作可执行代码，由一个 outer-loop proposer 来优化。它使用文件系统作为 harness workspace，agent 用标准的命令行工具导航目录、分析 trace、写 patch。HALO（Hierarchical Agent Loop Optimization）则用强化学习模型分析 telemetry trace，识别系统性错误，派遣 coding agent 重写环境配置。

两者的共同点是：**harness 不是静态的基础设施，而是一个可以被 agent 用与编写业务代码相同的方式来演化的活系统**。

#### 1.3 Trace2Skill / SkillWeaver / RetroAgent

这三个工作构成了"经验编译"方向：Trace2Skill 从轨迹中提炼可迁移的 agent skill（"Distill Trajectory-Local Lessons into Transferable Agent Skills"）；SkillWeaver 让 web agent 自主发现并打磨 skill（"Self-Improve by Discovering and Honing Skills"）；RetroAgent 通过 retrospective dual intrinsic feedback 实现演化——不仅从失败中学习，还主动分析成功的原因。

#### 1.4 Self-Evolving Agents Survey（XMUDeepLIT）

这个 2026 年的综述把 agent 自演化分为三个维度：Model-Centric（改模型权重或推理策略）、Environment-Centric（改外部知识、记忆、工具拓扑）、Co-Evolution（模型和环境同步演化）。本方案的所有改进都属于 Environment-Centric 维度——不改模型，只改模型的外围 harness。

---

### 二、pico 当前状态 vs 自进化 Harness 的差距分析

Batch 1–3 已经建立了自进化 harness 的**前提条件**：

**已具备的基础设施：**
- F2（`trace_schema.py`）标准化了 trace event 格式，具备 `normalize_trace_event` / `validate_trace_event` / `phase_for_event` 接口——这是 AHE experience observability 的基础。
- F1（`policy.py`）把策略规则独立为 `PolicyRules` dataclass，具备 `to_dict` / `from_dict` 序列化——这是 AHE component observability 的落点。
- E4（`task-experiences` topic）建立了 Lesson/Recipe 经验沉淀通道——这是 AHE long-term memory 组件的载体。
- E3（`last_durable_promotion_sources`）为每条持久化记忆记录了来源 run_id——这是 reflection grounding 的数据基础。
- D2（prefix 分片哈希 `rules_hash` / `tools_hash` / `workspace_hash`）为组件级变更检测提供了基础设施。
- H3（`summarize_stability`）提供了 mean/std/p50/p95/stability_score 的稳定性度量能力。

**还缺的核心环节：**

1. **没有 harness workspace 抽象层**。AHE 要求七个组件各有独立的文件级表示，agent 才能编辑。pico 的组件散落在 `policy.py`、`tools.py`、`tool_executor.py`、`context_manager.py`、`agent_loop.py`、`prompt_prefix.py` 各处，没有统一的"组件清单"。
2. **没有 falsifiable contract 机制**。每次 harness 改动没有声明"预期改善什么、可能回归什么"，无法在下一轮评测中自动验证。
3. **middleware 不可配置**。`context_manager.py` 的压缩预算（`DEFAULT_TOTAL_BUDGET=12000`、`DEFAULT_SECTION_BUDGETS`、`DEFAULT_SECTION_FLOORS`）和 `agent_loop.py` 的循环检测逻辑都是硬编码常量，无法做 A/B 实验。
4. **没有 skill distillation**。E4 只做了经验文本的被动存储，没有从成功/失败轨迹中自动提炼结构化的 skill template。
5. **没有 dual feedback**。`record_high_value_note_for_tool` 只捕获 shell 失败、测试失败、patch 成功三种信号，没有对成功轨迹做系统性分析。

---

### 三、Batch 4 — Harness Workspace 组件化

#### 3.1 2026 前沿来源

AHE 的 Component Observability 原则要求"every editable harness component has a file-level representation"。Meta-Harness 把 harness 的所有组成部分组织为一个文件系统目录，agent 用标准 CLI 工具导航和编辑。

#### 3.2 当前 pico 的问题

pico 的 harness 由以下组件构成，但散落在不同文件中：

| 组件 | 当前所在文件 | 问题 |
|------|------------|------|
| System prompt rules | `prompt_prefix.py` 的 `build_prompt_prefix()` 内嵌字符串 | 无法被外部编辑 |
| Tool descriptions | `tools.py` 的 `BASE_TOOL_SPECS` 常量 | 硬编码在代码里 |
| Tool implementations | `tool_executor.py` 的各 handler 函数 | 无法独立替换 |
| Middleware 策略 | `context_manager.py` 的常量 + `agent_loop.py` 的循环检测 | 参数硬编码 |
| Skills/Experiences | `features/memory.py` 的 `DURABLE_TOPIC_DEFAULTS` | 只有 topic 定义 |
| Sub-agent configs | `runtime.py` 的 `max_depth` / `max_steps` 参数 | 散落在构造函数 |
| Policy rules | `policy.py` 的 `PolicyRules` dataclass | ✅ 已独立 |
| Trace schema | `trace_schema.py` | ✅ 已独立 |

只有最后两个组件具备独立的文件级表示。AHE 要求全部七个都有。

#### 3.3 具体修改

**新增文件 `pico/harness_workspace.py`：**

```python
@dataclass
class HarnessComponent:
    """一个可独立编辑的 harness 组件。"""
    name: str                          # "system_prompt" | "tool_descriptions" | ...
    version: str                       # 语义化版本号
    content_hash: str                  # SHA-256 of content
    content: dict | str                # 组件内容（JSON 或纯文本）
    editable: bool = True              # 是否允许 evolve agent 修改
    last_modified_by: str = ""         # "human" | "evolve_agent" | "default"
    last_modified_at: str = ""         # ISO-8601

@dataclass
class HarnessWorkspace:
    """pico harness 的完整组件清单。"""
    schema_version: str = "pico-harness-v1"
    components: list[HarnessComponent] = field(default_factory=list)
    created_at: str = ""
    updated_at: str = ""
```

**七个组件的提取方式：**

```python
def export_workspace(agent: Pico) -> HarnessWorkspace:
    """从现有 Pico 实例导出完整的 harness workspace。"""
    components = []

    # 1. System prompt rules
    prefix = agent._prefix_state  # PromptPrefix dataclass
    components.append(HarnessComponent(
        name="system_prompt",
        version="1.0.0",
        content_hash=prefix.rules_hash,
        content={"rules_text": _extract_rules_text(prefix.text)},
    ))

    # 2. Tool descriptions
    components.append(HarnessComponent(
        name="tool_descriptions",
        version="1.0.0",
        content_hash=prefix.tools_hash,
        content={"tools": [
            {"name": name, "schema": spec.get("schema", {}),
             "description": spec.get("description", ""),
             "risk_class": spec.get("risk_class", "read")}
            for name, spec in agent.tools.items()
        ]},
    ))

    # 3. Middleware config（Batch 6 落点）
    cm = agent.context_manager
    components.append(HarnessComponent(
        name="middleware",
        version="1.0.0",
        content_hash=_hash_json({
            "total_budget": cm.total_budget,
            "section_budgets": cm.section_budgets,
            "section_floors": cm.section_floors,
            "reduction_order": cm.reduction_order,
        }),
        content={
            "total_budget": cm.total_budget,
            "section_budgets": cm.section_budgets,
            "section_floors": cm.section_floors,
            "reduction_order": cm.reduction_order,
        },
    ))

    # 4. Policy rules（已有 PolicyRules dataclass）
    policy = agent._policy_rules or default_policy_rules()
    components.append(HarnessComponent(
        name="policy",
        version="1.0.0",
        content_hash=_hash_json(policy.to_dict()),
        content=policy.to_dict(),
    ))

    # 5. Skills / Experiences
    memory = agent.memory
    durable_topics = {}
    if memory.workspace_root:
        store = DurableMemoryStore(Path(memory.workspace_root))
        for entry in store.load_index():
            notes = store.load_topic_notes(entry["topic"])
            durable_topics[entry["topic"]] = {
                "title": entry.get("title", ""),
                "notes": [n["text"] for n in notes],
            }
    components.append(HarnessComponent(
        name="skills",
        version="1.0.0",
        content_hash=_hash_json(durable_topics),
        content=durable_topics,
    ))

    # 6. Sub-agent configs
    components.append(HarnessComponent(
        name="sub_agent_configs",
        version="1.0.0",
        content_hash=_hash_json({
            "max_steps": agent.max_steps,
            "max_depth": agent.max_depth,
            "max_new_tokens": agent.max_new_tokens,
            "feature_flags": agent.feature_flags,
        }),
        content={
            "max_steps": agent.max_steps,
            "max_depth": agent.max_depth,
            "max_new_tokens": agent.max_new_tokens,
            "feature_flags": agent.feature_flags,
        },
    ))

    # 7. Trace schema
    components.append(HarnessComponent(
        name="trace_schema",
        version=TRACE_SCHEMA_VERSION,
        content_hash=_hash_json({
            "known_events": list(KNOWN_EVENTS),
            "event_phase": EVENT_PHASE,
        }),
        content={
            "known_events": list(KNOWN_EVENTS),
            "event_phase": EVENT_PHASE,
        },
        editable=False,  # trace schema 不应被 evolve agent 修改
    ))

    return HarnessWorkspace(components=components, ...)
```

**序列化接口：**

```python
def export_workspace_to_dir(workspace: HarnessWorkspace, output_dir: Path):
    """将 harness workspace 导出为文件目录，每个组件一个 JSON 文件。"""
    output_dir.mkdir(parents=True, exist_ok=True)
    for comp in workspace.components:
        path = output_dir / f"{comp.name}.json"
        path.write_text(json.dumps({
            "name": comp.name,
            "version": comp.version,
            "content_hash": comp.content_hash,
            "editable": comp.editable,
            "last_modified_by": comp.last_modified_by,
            "last_modified_at": comp.last_modified_at,
            "content": comp.content,
        }, indent=2, ensure_ascii=False))

def import_workspace_from_dir(input_dir: Path) -> HarnessWorkspace:
    """从文件目录加载 harness workspace。"""
    components = []
    for path in sorted(input_dir.glob("*.json")):
        data = json.loads(path.read_text())
        components.append(HarnessComponent(**data))
    return HarnessWorkspace(components=components, ...)
```

**对现有文件的小改动：**

`pico/prompt_prefix.py`：`PromptPrefix` dataclass 新增可选字段 `rules_text: str = ""`，`build_prompt_prefix()` 构造时把 rules 段的纯文本单独保存。这是为了让 `export_workspace` 能直接拿到 rules 原文而不需要反向解析。改动一行，不影响任何已有逻辑。

`pico/runtime.py`：`Pico.__init__` 新增可选参数 `harness_workspace_dir: Path | None = None`。如果提供，在初始化时调用 `import_workspace_from_dir()` 加载组件，并用组件内容覆盖默认值（如 `PolicyRules.from_dict()` 覆盖 `self._policy_rules`）。不提供时行为与现在完全一致。

#### 3.4 预期收益

**可度量指标：**
- `metrics.aggregate_run_artifacts` 新增 `harness_component_count`（= 7）和 `harness_component_versions` 字段，每次 run 记录当前的组件版本。
- 后续 batch5 的 evolution contract 可以声明"修改了 middleware 组件从 v1.0.0 到 v1.1.0"，与 `prefix_changed_parts`（batch3 已有）交叉验证。

**战略价值：**
这是自进化 harness 的**先决条件**。没有组件化的 workspace，evolve agent 无法"看到"自己能改什么、每个改动影响了什么。AHE 原文明确指出"component observability gives every editable harness component a file-level representation so that the action space remains explicit and easily reversible"。

#### 3.5 PDF 对齐

- **7.1 步骤 2"边界规则独立化"的延伸**：PDF 原文要求"把这部分单独做成一套规则系统"，batch3 的 `policy.py` 实现了 policy 部分，batch4 把同样的独立化思路扩展到全部七个组件。
- **08 评测框架**：组件版本化为评测提供了新的对比维度——"同一个 benchmark，middleware v1.0 和 v1.1 的表现差异"。

---

### 四、Batch 5 — Falsifiable Contract 与 Evolution Trace

#### 4.1 2026 前沿来源

AHE 的 Decision Observability 要求"every edit has a reason, an expected effect, and a later verification point"。每次 harness 修改必须是一个 falsifiable contract（可证伪合同），包含 failure evidence（触发修改的失败证据）、diagnosed root cause（诊断出的根因）、predicted impact（预期改善和回归风险）。下一轮评测自动验证这些预期，不成立的修改自动回滚。

Meta-Harness 用"counterfactual diagnosis across execution traces"来定位失败的确切原因，而不是靠整体评分猜测。

#### 4.2 当前 pico 的问题

pico 的 run artifact（`report.json` + `trace.jsonl`）记录了每次执行的完整轨迹，但没有机制来：
1. 声明"这次改了什么、预期改善什么"
2. 自动对比"预期 vs 实际"
3. 对不符合预期的改动做自动回滚

`aggregate_run_artifacts` 能产出 pass_rate、cache_hit_rate 等指标，但这些是**无差别的整体指标**——无法回答"改了 middleware 的 section_budgets 后，navigation 类任务变好了但 debug 类任务变差了"这种归因问题。

#### 4.3 具体修改

**新增文件 `pico/evolution_contract.py`：**

```python
@dataclass
class EvolutionContract:
    """一次 harness 修改的可证伪合同。"""
    contract_id: str                      # 唯一标识
    created_at: str                       # ISO-8601
    trigger_evidence: list[dict]          # 触发修改的失败证据
    # 每条 evidence: {"run_id": "...", "task_id": "...",
    #                 "failure_type": "...", "failure_detail": "..."}
    diagnosed_root_cause: str             # 诊断出的根因（自然语言）
    proposed_fix: str                     # 修改方案描述
    target_component: str                 # 修改的组件名（对应 HarnessComponent.name）
    component_version_before: str         # 修改前版本
    component_version_after: str          # 修改后版本
    predicted_benefits: list[dict]        # 预期改善
    # 每条: {"task_category": "navigation", "metric": "pass_rate",
    #        "expected_delta": "+0.1", "confidence": 0.7}
    predicted_risks: list[dict]           # 预期回归风险
    # 每条: {"task_category": "debug", "metric": "pass_rate",
    #        "expected_delta": "-0.05", "severity": "medium"}
    affected_tasks: list[str]             # 预期受影响的任务 ID
    status: str = "pending"               # pending | verified | refuted | partial

@dataclass
class ContractOutcome:
    """合同验证结果。"""
    contract_id: str
    evaluated_at: str                     # ISO-8601
    benefit_verifications: list[dict]     # 每个 predicted_benefit 的实际验证
    # 每条: {"task_category": "...", "metric": "...",
    #        "expected_delta": "+0.1", "actual_delta": "+0.08",
    #        "verified": True}
    risk_verifications: list[dict]        # 每个 predicted_risk 的实际验证
    overall_verdict: str                  # "verified" | "refuted" | "partial"
    regression_detected: bool             # 是否检测到未预期的回归
    recommended_action: str               # "keep" | "rollback" | "investigate"
```

**合同验证函数：**

```python
def evaluate_contracts(
    contracts: list[EvolutionContract],
    baseline_artifacts: dict,    # 修改前的 aggregate_run_artifacts 结果
    current_artifacts: dict,     # 修改后的 aggregate_run_artifacts 结果
    baseline_task_results: dict, # 修改前每个 task 的 {task_id: pass/fail}
    current_task_results: dict,  # 修改后每个 task 的 {task_id: pass/fail}
) -> list[ContractOutcome]:
    """对比 baseline 和 current 的评测结果，验证每份 evolution contract。"""
    outcomes = []
    for contract in contracts:
        benefit_verifications = []
        for pred in contract.predicted_benefits:
            actual_delta = _compute_metric_delta(
                pred["metric"], pred["task_category"],
                baseline_artifacts, current_artifacts,
                baseline_task_results, current_task_results,
            )
            verified = _delta_matches_prediction(
                actual_delta, pred["expected_delta"], tolerance=0.05
            )
            benefit_verifications.append({
                "task_category": pred["task_category"],
                "metric": pred["metric"],
                "expected_delta": pred["expected_delta"],
                "actual_delta": f"{actual_delta:+.3f}",
                "verified": verified,
            })

        risk_verifications = []
        regression_detected = False
        for pred in contract.predicted_risks:
            actual_delta = _compute_metric_delta(...)
            risk_materialized = _delta_matches_prediction(...)
            risk_verifications.append({...})
            if risk_materialized and pred.get("severity") == "high":
                regression_detected = True

        # 检查未预期的回归（未在 predicted_risks 中声明但实际发生的退化）
        for task_id, current_result in current_task_results.items():
            baseline_result = baseline_task_results.get(task_id)
            if baseline_result == "pass" and current_result == "fail":
                if task_id not in contract.affected_tasks:
                    regression_detected = True

        verified_count = sum(1 for v in benefit_verifications if v["verified"])
        if verified_count == len(benefit_verifications):
            verdict = "verified"
        elif verified_count == 0:
            verdict = "refuted"
        else:
            verdict = "partial"

        outcomes.append(ContractOutcome(
            contract_id=contract.contract_id,
            evaluated_at=datetime.utcnow().isoformat(),
            benefit_verifications=benefit_verifications,
            risk_verifications=risk_verifications,
            overall_verdict=verdict,
            regression_detected=regression_detected,
            recommended_action="keep" if verdict == "verified" and not regression_detected
                              else "rollback" if verdict == "refuted"
                              else "investigate",
        ))
    return outcomes
```

**对现有文件的小改动：**

`pico/run_store.py`：`RUN_ARTIFACT_SCHEMA_VERSION` 从 `"pico-run-v1"` 升级到 `"pico-run-v2"`。`write_report()` 接受可选的 `evolution_contracts: list[dict] | None = None` 参数，如果提供，写入 report 的 `evolution_contracts` 字段。不传时行为与 v1 完全一致。向后兼容：`load_report()` 读到 v1 时不报错，`evolution_contracts` 字段为 None。

`pico/evaluation/metrics.py`：`aggregate_run_artifacts` 新增可选参数 `task_categories: dict[str, list[str]] | None = None`（映射 `"navigation" -> ["task_001", "task_002"]`），如果提供，在现有指标基础上额外输出 `per_category_metrics`：
```python
"per_category_metrics": {
    "navigation": {"pass_rate": 1.0, "avg_tool_steps": 3.2, ...},
    "debug":      {"pass_rate": 0.8, "avg_tool_steps": 4.1, ...},
    "multi_step": {"pass_rate": 0.9, "avg_tool_steps": 5.5, ...},
}
```
这为 `evaluate_contracts` 提供了按类别对比的基础数据。不提供时行为不变。

#### 4.4 预期收益

**可度量指标：**
- `contract_verification_rate`：验证通过的合同占比。理想情况下 > 80%。
- `unexpected_regression_count`：未预期的回归次数。理想情况下趋近 0。
- `evolution_efficiency = verified_contracts / total_contracts`：演化效率，衡量 evolve agent 的诊断准确率。

**战略价值：**
这是自进化 harness 的**质量保障层**。没有 falsifiable contracts，agent 自主修改 harness 就是在"盲改"——你不知道每次改动是改善了还是退化了，更不知道改善是因为你预期的原因。AHE 原文强调"every edit into a falsifiable contract"是区分"可控的自演化"和"不可控的随机扰动"的关键。

这也直接回答了 PDF 8.2 关于"synthetic vs real 边界"的问题——contract 机制让你能精确声明"这个改动预期在 synthetic 层有效"还是"需要 real provider 验证"。

#### 4.5 PDF 对齐

- **7.1 步骤 3"tracing 标准化"的延伸**：PDF 原文说"好的 harness 不只是能跑起来，还应该能把自己为什么这样跑讲清楚"。contract 机制让 harness 不仅能讲清楚"为什么这样跑"，还能讲清楚"为什么改了自己、改了之后预期会怎样"。
- **08 评测框架"把稳定性视角补进来"**：contract 验证本质上是稳定性的一种形式——"改了之后不应该退化的部分有没有退化"。

---

### 五、Batch 6 — Middleware 参数化与 A/B 实验

#### 5.1 2026 前沿来源

AHE 的核心发现之一是：**middleware（context compression、loop detection、tool guards）是性能增益的主要来源**，而不是 system prompt 的文字调整。HALO 用强化学习分析 trace 后重写的也是 middleware 配置。Meta-Harness 把 middleware 当作可被 outer-loop proposer 优化的参数化组件。

Anthropic 2026 年 context engineering 指南明确把 context compression 策略列为"harness 应该提供可配置接口"的核心能力。

#### 5.2 当前 pico 的问题

`context_manager.py` 的策略参数全部硬编码：

```python
DEFAULT_TOTAL_BUDGET = 12000
DEFAULT_SECTION_BUDGETS = {"prefix": 3600, "memory": 1600, "relevant_memory": 1200, "history": 5200}
DEFAULT_SECTION_FLOORS = {"prefix": 1200, "memory": 400, "relevant_memory": 300, "history": 1500}
DEFAULT_REDUCTION_ORDER = ("relevant_memory", "history", "memory", "prefix")
```

`agent_loop.py` 的循环检测也是硬编码的：`repeated_tool_call`（定义在 `runtime.py`，在 agent_loop 中调用）检查最近 2 次调用是否相同，`max_attempts = max(agent.max_steps * 3, agent.max_steps + 4)` 是写死的公式。

`_is_critical_tool_event` 的判断逻辑（shell exit_code 非零、`content.strip().lower().startswith("error:")` 匹配错误前缀、write_file/patch_file 成功变更）也是硬编码在函数体里。

这些参数在不同任务类型下的最优值可能完全不同：navigation 任务可能需要更大的 history budget（需要保留更多探索路径），debug 任务可能需要更大的 relevant_memory budget（需要记住更多诊断结论），multi-step patch 任务可能需要更激进的 loop detection（防止在同一段代码上反复尝试）。

#### 5.3 具体修改

**新增文件 `pico/middleware_config.py`：**

```python
@dataclass
class CompressionConfig:
    """Context compression 的可配置参数。"""
    total_budget: int = 12000
    section_budgets: dict = field(default_factory=lambda: {
        "prefix": 3600, "memory": 1600, "relevant_memory": 1200, "history": 5200
    })
    section_floors: dict = field(default_factory=lambda: {
        "prefix": 1200, "memory": 400, "relevant_memory": 300, "history": 1500
    })
    reduction_order: tuple = ("relevant_memory", "history", "memory", "prefix")
    critical_event_budget: int = 240          # batch2 已有
    recent_window: int = 6                     # 最近窗口大小
    duplicate_read_collapse: bool = True       # 是否折叠重复 read
    file_summary_reuse: bool = True            # 是否复用 memory 中的文件摘要
    history_line_limit: int = 900              # 最近 history 条目行数限制
    older_entry_line_limit: int = 60           # 旧条目行数限制
    summarized_tool_line_limit: int = 1        # 被摘要的工具结果行数

@dataclass
class LoopDetectionConfig:
    """循环检测的可配置参数。"""
    check_window: int = 2                      # 检查最近几次调用（现为 2）
    similarity_threshold: float = 1.0          # 精确匹配（1.0）vs 模糊匹配（< 1.0）
    max_consecutive_repeats: int = 0           # 允许的最大连续重复（0=不允许）
    max_attempts_formula: str = "max_steps_3x" # "max_steps_3x" | "max_steps_plus_4" | "custom"
    max_attempts_custom: int = 0               # custom formula 时的固定值
    empty_response_tolerance: int = 0          # 允许的空响应次数（0=用现有计数逻辑）
    parse_failure_tolerance: int = 0           # 允许的解析失败次数

@dataclass
class CriticalEventConfig:
    """关键事件检测的可配置规则。"""
    detect_shell_failures: bool = True
    detect_error_prefix: bool = True
    detect_write_changes: bool = True
    error_prefix_case_sensitive: bool = False  # "error:" 是否区分大小写
    additional_patterns: list[dict] = field(default_factory=list)
    # 每条: {"name": "...", "condition": "content_starts_with", "value": "FATAL:"}

@dataclass
class MiddlewareConfig:
    """harness middleware 的完整配置。"""
    schema_version: str = "pico-middleware-v1"
    compression: CompressionConfig = field(default_factory=CompressionConfig)
    loop_detection: LoopDetectionConfig = field(default_factory=LoopDetectionConfig)
    critical_events: CriticalEventConfig = field(default_factory=CriticalEventConfig)
    enabled: bool = True  # 全局开关
```

**对现有文件的小改动：**

`pico/context_manager.py`：
- `ContextManager.__init__` 新增可选参数 `middleware_config: MiddlewareConfig | None = None`。
- 如果提供，从 config 中读取所有预算常量：`self.total_budget = config.compression.total_budget` 等。
- `_compressed_history_entries` 中的 `line_limit=900`（最近窗口）、`240`（旧关键事件）、`60`（旧非关键条目）改为从 config 读取。
- `_is_critical_tool_event` 中的三个判断条件改为从 config 读取：`config.critical_events.detect_shell_failures` 等。新增的 `additional_patterns` 按顺序检查。
- 不提供 middleware_config 时，所有值与现有硬编码完全一致。

```python
# 改动前（硬编码）
def _is_critical_tool_event(self, item) -> bool:
    content = item.get("content", "")
    if content.lower().startswith("error:"):
        return True
    ...

# 改动后（参数化）
def _is_critical_tool_event(self, item) -> bool:
    content = item.get("content", "")
    cfg = self._critical_event_config
    if cfg.detect_error_prefix:
        check = content.startswith if cfg.error_prefix_case_sensitive else content.lower().startswith
        if check("error:"):
            return True
    if cfg.detect_shell_failures and item.get("name") == "run_shell":
        ...
    if cfg.detect_write_changes and item.get("name") in {"write_file", "patch_file"}:
        ...
    for pattern in cfg.additional_patterns:
        if _match_pattern(pattern, item):
            return True
    return False
```

`pico/agent_loop.py`：
- `AgentLoop.__init__` 新增可选参数 `middleware_config: MiddlewareConfig | None = None`。
- `max_attempts` 计算改为从 config 读取：
```python
if config and config.loop_detection.max_attempts_formula == "custom":
    max_attempts = config.loop_detection.max_attempts_custom
elif config and config.loop_detection.max_attempts_formula == "max_steps_plus_4":
    max_attempts = agent.max_steps + 4
else:
    max_attempts = max(agent.max_steps * 3, agent.max_steps + 4)  # 现有默认
```
- `repeated_tool_call` 的 check_window 改为从 config 读取（默认 2，行为不变）。

`pico/runtime.py`：
- `Pico.__init__` 新增可选参数 `middleware_config: MiddlewareConfig | None = None`。
- 透传给 `ContextManager` 和 `AgentLoop`。
- `_build_prompt_and_metadata` 在 metadata 中新增 `middleware_config_hash` 字段。

**A/B 实验函数（在 `metrics.py` 中）：**

```python
def run_middleware_ablation(
    config_a: MiddlewareConfig,
    config_b: MiddlewareConfig,
    tasks: list[dict],              # benchmark task 列表
    repetitions: int = 3,
    run_store_root: Path | None = None,
) -> dict:
    """对比两组 middleware 配置在同一组任务上的表现。"""
    results = {"config_a": {}, "config_b": {}}
    for label, config in [("config_a", config_a), ("config_b", config_b)]:
        rows = []
        for task in tasks:
            for rep in range(repetitions):
                agent = _build_eval_agent(
                    task, middleware_config=config,
                    run_store_root=run_store_root,
                )
                result = _run_single_benchmark_task(agent, task)
                rows.append(result)
        results[label] = {
            "pass_rate": sum(1 for r in rows if r["passed"]) / len(rows),
            "avg_tool_steps": sum(r["tool_steps"] for r in rows) / len(rows),
            "avg_attempts": sum(r["attempts"] for r in rows) / len(rows),
            "avg_prompt_chars": sum(r["prompt_chars"] for r in rows) / len(rows),
            "stability": summarize_stability(rows),  # batch3 已有
            "rows": rows,
        }

    # 对比分析
    delta = {
        "pass_rate_delta": results["config_b"]["pass_rate"] - results["config_a"]["pass_rate"],
        "tool_steps_delta": results["config_b"]["avg_tool_steps"] - results["config_a"]["avg_tool_steps"],
        "prompt_chars_delta": results["config_b"]["avg_prompt_chars"] - results["config_a"]["avg_prompt_chars"],
        "stability_delta": results["config_b"]["stability"]["stability_score"]
                          - results["config_a"]["stability"]["stability_score"],
    }
    return {"config_a": results["config_a"], "config_b": results["config_b"], "delta": delta}
```

#### 5.4 预期收益

**可度量指标：**
- 通过 A/B 实验可以精确回答"把 history budget 从 5200 提高到 7000 对 navigation 类任务的 pass_rate 影响是多少"。
- `middleware_config_hash` 在 run artifact 中记录，使得不同 middleware 配置的实验可以被 `aggregate_run_artifacts` 区分和对比。

**战略价值：**
AHE 证明 middleware 是性能增益的主要来源。pico 的 middleware 参数化后，就具备了被 evolve agent 自动优化的条件——agent 可以读 trace 发现"history budget 经常爆"，然后把 budget 调高，跑 A/B 验证，如果通过就保留，不通过就回滚。这正是 PDF 7.1 步骤 1"把中间过程纳入评测"的终极形态——不仅评测中间过程，还能基于评测结果自动优化中间过程。

#### 5.5 PDF 对齐

- **7.1 步骤 1"把中间过程纳入评测"的直接对应**：PDF 原文说"评测的就不只是有没有做成，还包括是不是用一条靠谱的过程做成了"。middleware 参数化让"过程"变成了可配置、可实验、可优化的对象。
- **04 Prompt 稳定前缀 & 缓存"prefix 拆细"的延伸**：batch3 做了 prefix 分片哈希，batch6 做的是 compression 策略的分片参数化——两者合在一起，prefix 和 compression 都变成了可独立演化的组件。
- **06 上下文瘦身"历史保留策略再做细"**：PDF 原文说"区分失败事件、关键结果和普通历史"。batch2 的 `_is_critical_tool_event` 做了初步区分，batch6 把这个区分逻辑参数化，允许 evolve agent 调整哪些事件算"关键"。

---

### 六、Batch 7 — Skill Distillation 与 Dual Feedback

#### 6.1 2026 前沿来源

Trace2Skill（"Distill Trajectory-Local Lessons into Transferable Agent Skills"）从任务轨迹中自动提取可复用的 skill。SkillWeaver 让 agent 自主发现并打磨 skill。RetroAgent 通过 retrospective dual intrinsic feedback 实现演化——不仅记录失败教训（Reflexion），还主动分析成功原因（positive reflection）。

Self-Evolving Agents Survey 把经验复用细分为"Offline Experience Compilation"（离线编译）和"Lifelong Experience Evolution"（终身演化），核心思想是从执行轨迹中提炼结构化的、可跨任务迁移的知识。

#### 6.2 当前 pico 的问题

Batch 1–3 建立了经验沉淀的基础：
- E4（task-experiences topic）可以存储 Lesson/Recipe 文本
- E2（record_high_value_note_for_tool）自动捕获 shell 失败、测试失败、patch 成功
- E3（last_durable_promotion_sources）为每条记忆记录来源 run_id

但这些改进都是**被动的**——依赖模型在 `<final>` 里主动写 `Lesson:` 或 `Recipe:`。模型不写就没有。更重要的是：
1. 没有从轨迹中自动提炼**结构化的 skill template**（工具调用序列 + 关键参数 + 成功条件）
2. 没有对成功轨迹做系统性分析（dual feedback 的 positive 端）
3. 没有评估经验的跨任务复用率（不知道沉淀的经验有没有被用上）

#### 6.3 具体修改

**新增文件 `pico/skill_distiller.py`：**

```python
@dataclass
class SkillTemplate:
    """从轨迹中提炼的结构化 skill。"""
    skill_id: str                         # 唯一标识
    name: str                             # 人类可读名称
    source_run_id: str                    # 来源 run
    source_task_category: str             # 来源任务类别
    step_sequence: list[dict]             # 工具调用序列
    # 每条: {"tool": "read_file", "args_pattern": {"path": "*.py"},
    #        "purpose": "read target file"}
    preconditions: list[str]              # 前置条件（自然语言）
    success_indicators: list[str]         # 成功标志
    transferable_to: list[str]            # 可迁移的任务类别
    confidence: float                     # 置信度 (0-1)
    usage_count: int = 0                  # 被复用次数
    created_at: str = ""

@dataclass
class DualFeedbackReport:
    """双重反馈分析报告。"""
    analyzed_at: str
    total_traces: int
    success_patterns: list[dict]          # 成功轨迹的共同模式
    # 每条: {"pattern": "在 patch_file 之前先 run_shell 跑测试",
    #        "frequency": 0.85, "task_categories": ["debug", "multi_step"],
    #        "avg_steps_when_present": 3.2, "avg_steps_when_absent": 5.1}
    failure_patterns: list[dict]          # 失败轨迹的共同模式
    # 每条: {"pattern": "连续 3 次相同 read_file 调用",
    #        "frequency": 0.6, "task_categories": ["navigation"],
    #        "recommended_action": "增加 loop detection 灵敏度"}
    skills_distilled: list[SkillTemplate] # 提炼出的 skill
    experience_reuse_rate: float          # 经验跨任务复用率
```

**核心蒸馏函数：**

```python
def distill_skills_from_traces(
    run_artifacts: list[dict],        # 从 aggregate_run_artifacts 获取的 runs
    min_confidence: float = 0.6,
) -> list[SkillTemplate]:
    """从成功的任务轨迹中自动提炼 skill template。"""
    skills = []
    successful_runs = [r for r in run_artifacts if r.get("status") == "done"]

    for run in successful_runs:
        trace_events = run.get("trace_events", [])
        tool_sequence = _extract_tool_sequence(trace_events)

        # 一次性成功（single-shot）: 工具调用无 retry，直接成功
        if _is_single_shot_success(tool_sequence):
            skill = _distill_single_shot_skill(run, tool_sequence)
            if skill.confidence >= min_confidence:
                skills.append(skill)

        # 迭代成功（iterative）: 有 retry 但最终成功
        elif _is_iterative_success(tool_sequence):
            turning_point = _find_turning_point(tool_sequence)
            if turning_point:
                skill = _distill_iterative_skill(run, tool_sequence, turning_point)
                if skill.confidence >= min_confidence:
                    skills.append(skill)

    return skills

def _extract_tool_sequence(events: list[dict]) -> list[dict]:
    """从 trace events 中提取工具调用序列。"""
    return [
        {"tool": e.get("tool_name", ""),
         "args_keys": list(e.get("tool_args", {}).keys()),
         "status": e.get("status", ""),
         "phase": phase_for_event(e.get("event", ""))}
        for e in events
        if e.get("event") == "tool_executed"
    ]

def _is_single_shot_success(sequence: list[dict]) -> bool:
    """判断是否一次性成功：所有工具调用 status=ok，无重复调用。"""
    if not sequence:
        return False
    return all(s["status"] == "ok" for s in sequence) and \
           len(set((s["tool"], tuple(s["args_keys"])) for s in sequence)) == len(sequence)

def _find_turning_point(sequence: list[dict]) -> int | None:
    """找到从失败到成功的转折点索引。"""
    for i in range(1, len(sequence)):
        if sequence[i-1]["status"] != "ok" and sequence[i]["status"] == "ok":
            # 转折点是第一次从失败变为成功的步骤
            return i
    return None

def _distill_single_shot_skill(run, sequence) -> SkillTemplate:
    """从一次性成功轨迹提炼 skill。"""
    steps = []
    for s in sequence:
        steps.append({
            "tool": s["tool"],
            "args_pattern": {k: "*" for k in s["args_keys"]},
            "purpose": _infer_purpose(s["tool"], s["args_keys"]),
        })
    return SkillTemplate(
        skill_id=f"skill_{run['run_id'][:8]}",
        name=f"{_category_of(run)}_{len(sequence)}step",
        source_run_id=run["run_id"],
        source_task_category=_category_of(run),
        step_sequence=steps,
        preconditions=[f"need {len(sequence)} tool calls"],
        success_indicators=["all tools return ok"],
        transferable_to=[_category_of(run)],  # 初始只能迁移到同类任务
        confidence=min(0.9, 0.5 + 0.1 * len(sequence)),  # 步骤越多置信度越高
    )

def _distill_iterative_skill(run, sequence, turning_point) -> SkillTemplate:
    """从迭代成功轨迹提炼 skill，重点是转折点之后的步骤。"""
    # 只取转折点之后的步骤作为 skill template
    post_turning = sequence[turning_point:]
    steps = [{"tool": s["tool"],
              "args_pattern": {k: "*" for k in s["args_keys"]},
              "purpose": _infer_purpose(s["tool"], s["args_keys"])}
             for s in post_turning]
    # 前置条件包括转折点之前的关键发现
    preconditions = [_summarize_pre_failure(sequence[:turning_point])]
    return SkillTemplate(
        skill_id=f"skill_{run['run_id'][:8]}_iter",
        name=f"{_category_of(run)}_recovery_{len(post_turning)}step",
        source_run_id=run["run_id"],
        source_task_category=_category_of(run),
        step_sequence=steps,
        preconditions=preconditions,
        success_indicators=[f"recovery from {sequence[turning_point-1]['status']}"],
        transferable_to=[_category_of(run)],
        confidence=min(0.8, 0.4 + 0.1 * len(post_turning)),
    )
```

**双重反馈分析：**

```python
def analyze_dual_feedback(
    run_artifacts: list[dict],
    min_pattern_frequency: float = 0.3,
) -> DualFeedbackReport:
    """对成功和失败轨迹做双重反馈分析。"""
    successful = [r for r in run_artifacts if r.get("status") == "done"]
    failed = [r for r in run_artifacts if r.get("status") != "done"]

    # Positive feedback: 分析成功轨迹的共同模式
    success_patterns = _extract_common_patterns(successful, min_pattern_frequency)
    # Negative feedback: 分析失败轨迹的共同模式
    failure_patterns = _extract_common_patterns(failed, min_pattern_frequency)

    # 经验复用率
    all_durable_notes = _count_durable_notes(run_artifacts)
    reused_notes = _count_reused_notes(run_artifacts)
    reuse_rate = reused_notes / max(all_durable_notes, 1)

    return DualFeedbackReport(
        analyzed_at=datetime.utcnow().isoformat(),
        total_traces=len(run_artifacts),
        success_patterns=success_patterns,
        failure_patterns=failure_patterns,
        skills_distilled=distill_skills_from_traces(run_artifacts),
        experience_reuse_rate=reuse_rate,
    )

def _extract_common_patterns(runs: list[dict], min_freq: float) -> list[dict]:
    """从一组 run 中提取共同的工具调用模式。"""
    if not runs:
        return []

    # 统计各种模式的频率
    pattern_counts = {}
    for run in runs:
        trace = run.get("trace_events", [])
        seq = _extract_tool_sequence(trace)

        # 模式1: 相邻工具对
        for i in range(len(seq) - 1):
            pair = f"{seq[i]['tool']} -> {seq[i+1]['tool']}"
            pattern_counts[pair] = pattern_counts.get(pair, 0) + 1

        # 模式2: 特定工具在成功 run 中的出现率
        for s in seq:
            key = f"uses_{s['tool']}"
            pattern_counts[key] = pattern_counts.get(key, 0) + 1

    total = len(runs)
    patterns = []
    for pattern, count in sorted(pattern_counts.items(), key=lambda x: -x[1]):
        freq = count / total
        if freq >= min_freq:
            patterns.append({
                "pattern": pattern,
                "frequency": round(freq, 2),
                "count": count,
            })
    return patterns
```

**对现有文件的小改动：**

`pico/features/memory.py`：
- `DURABLE_TOPIC_DEFAULTS` 新增 `"distilled-skills"` topic：
```python
"distilled-skills": {
    "title": "Distilled Skills",
    "summary": "Auto-extracted skill templates from successful task traces.",
    "tags": ["skill", "template", "recipe"],
}
```
- `DURABLE_MEMORY_LINE_PATTERNS`（在 `runtime.py` 中）新增路由：
```python
("distilled-skills", re.compile(r"^Skill:\s*(.+)$")),
("distilled-skills", re.compile(r"^技能:\s*(.+)$")),
```

`pico/evaluation/metrics.py`：
- `aggregate_run_artifacts` 新增 `experience_reuse_rate` 指标：统计在所有 run 中，有多少条 durable note 被后续的 run 的 `retrieval_candidates` 选中过。这需要 trace 中记录 memory retrieval 事件（pico 已经在 trace 中记录了 `relevant_memory` 信息，在 `prompt_metadata` 里）。

```python
# 在 aggregate_run_artifacts 中新增
experience_notes_total = 0
experience_notes_reused = 0
for run in runs:
    report = _load_report(run_dir)
    durable = report.get("durable_promotions", [])
    for promo in durable:
        if "task-experiences" in str(promo) or "distilled-skills" in str(promo):
            experience_notes_total += 1
    # 检查后续 run 是否检索到了这些 note
    relevant = report.get("prompt_metadata", {}).get("relevant_memory", {})
    for note in relevant.get("selected_sources", []):
        if "task-experiences" in note or "distilled-skills" in note:
            experience_notes_reused += 1

result["experience_reuse_rate"] = (
    experience_notes_reused / max(experience_notes_total, 1)
)
```

#### 6.4 预期收益

**可度量指标：**
- `skills_distilled_count`：每次分析提炼出的 skill 数量。
- `experience_reuse_rate`：沉淀的经验被后续任务复用的比例。这是衡量经验系统有效性的核心指标。
- `skill_transfer_success_rate`：使用 distilled skill 的任务的 pass_rate vs 不使用的。
- `dual_feedback_coverage`：被分析的 trace 占总 trace 的比例。

**战略价值：**
这是自进化 harness 的**知识积累层**。前几个 batch 建立了组件化（batch4）、质量保障（batch5）、参数优化（batch6）的能力，batch7 建立了从执行历史中自动积累结构化知识的能力。

RetroAgent 的 dual feedback 思路让 pico 不再只从失败中学习——成功轨迹中同样蕴含了"什么工具调用序列是高效的"这个信号。`analyze_dual_feedback` 产出的 `success_patterns` 可以直接指导 evolve agent 的决策："如果在 debug 任务中先 run_shell 跑测试再 read_file 的 pass_rate 更高，那就把这个模式写进 system prompt 的建议里"。

#### 6.5 PDF 对齐

- **05 结构化记忆"经验复用"的延伸**：PDF 原文说"把更多高价值结论沉淀进 memory"。batch2 的 E2 做到了被动沉淀，batch7 做到了主动提炼。从"模型写了 Lesson 就存"升级到"从轨迹中自动发现 skill"。
- **08 评测框架"任务类型拉宽"+"稳定性视角"**：experience_reuse_rate 是一个跨任务维度的指标，回答"经验在多大程度上能跨任务迁移"。
- **7.1 步骤 1 的延伸**：skill distillation 让"中间过程"不仅被评测，还被编译为可复用的知识。

---

### 七、四批改进的整体演化闭环

四批改进构成一个完整的自进化循环：

```
         ┌─────────────────────────────────────────┐
         │                                         │
         ▼                                         │
   ┌──────────┐   trace    ┌──────────┐  contract  ┌──────────┐
   │  Code    │ ─────────▶ │ Experience│ ────────▶  │  Evolve  │
   │  Agent   │            │ Analysis  │            │  Agent   │
   └──────────┘            └──────────┘            └──────────┘
         ▲                                           │
         │         verified harness                  │
         │         components                        │
         └───────────────────────────────────────────┘
```

- **Batch 4**（组件化）让 Evolve Agent 知道"能改什么"——七个组件各有文件级表示。
- **Batch 5**（falsifiable contract）让 Evolve Agent 的每次修改都有可证伪的预期。
- **Batch 6**（middleware 参数化）让 Evolve Agent 能实际修改 middleware 配置并做 A/B 验证。
- **Batch 7**（skill distillation + dual feedback）让 Experience Analysis 能从轨迹中提炼结构化知识，不仅指导 Evolve Agent 改 harness，还能直接作为 skill 被 Code Agent 在下次执行时复用。

这正是 AHE 原文描述的闭环：instrument → execute → gather telemetry → analyze → evolve → validate → repeat。

---

### 八、落地优先级与依赖关系

```
Batch 4 (组件化) ─────┐
                       ├──▶ Batch 5 (falsifiable contract)
Batch 6 (middleware) ──┘         │
                                  ▼
                           Batch 7 (skill distillation)
```

- **Batch 4 和 Batch 6 可以并行**：它们修改的文件不重叠（batch4 改 prompt_prefix.py 和 runtime.py 的构造函数，batch6 改 context_manager.py 和 agent_loop.py）。
- **Batch 5 依赖 Batch 4**：contract 需要引用 HarnessComponent.name 和版本号。
- **Batch 5 依赖 Batch 6**：contract 需要 middleware_config_hash 来声明"改了哪个 middleware 参数"。
- **Batch 7 独立于 Batch 4/5/6**：skill distillation 只需要 trace 数据，可以独立实施。但如果有 batch5 的 per-category metrics，skill 的 transferable_to 评估会更精确。

**建议实施顺序：Batch 4 → Batch 6 → Batch 5 → Batch 7。**

---

### 九、贯穿全方案的四条纪律

与续篇一致：

**1. 严格贴合 PDF 原意**：每一项改进都从 PDF 7.1 的三步路线图或 05/06/08 的改进意图出发，不发明 PDF 里没写的方向。

**2. 只加不改**：所有 pico 现有方法与主链路一行不改。新能力全部通过可选参数 / 新增字段 / 新增文件引入。不提供 middleware_config 时 pico 行为与现在逐字节一致。

**3. 零外部依赖 / 零 embedding**：所有改进用 stdlib + 已有机制实现。skill distillation 用规则式匹配（工具序列分析、频率统计），不引入 embedding 或向量检索。

**4. 每一项都可度量、可拆除**（2026 rippable harness）：
- Batch 4 的收益通过 `harness_component_count` 和 `harness_component_versions` 度量
- Batch 5 的收益通过 `contract_verification_rate` 和 `unexpected_regression_count` 度量
- Batch 6 的收益通过 `run_middleware_ablation` 的 A/B delta 度量
- Batch 7 的收益通过 `experience_reuse_rate` 和 `skills_distilled_count` 度量

---

### 参考来源

**2026 自进化 Harness 核心论文与框架：**
- [Observability-Driven Automatic Evolution of Coding-Agent Harnesses (AHE, Arxiv 2604.25850)](https://arxiv.org/html/2604.25850v1)
- [Harness Engineering for Self-Improvement — Lilian Weng (2026-07)](https://lilianweng.github.io/posts/2026-07-04-harness/)
- [Agentic Harness Engineering: The Next Frontier After Harness Engineering](https://super-agentic.ai/resources/super-posts/agentic-harness-engineering-the-next-frontier-after-harness-engineering)
- [Meta-Harness: End-to-End Optimization of Model Harnesses](https://yoonholee.com/meta-harness/)
- [Self-Improving Agents: Telemetry and the Path to Self-Improving Software (Arize)](https://arize.com/blog/closing-the-loop-coding-agents-telemetry-and-the-path-to-self-improving-software/)
- [Self-Improving Agent Harness — Bassel Haidar](https://www.linkedin.com/pulse/self-improving-agent-harness-bassel-haidar-gvyce)
- [Awesome Self-Evolving Agents Survey (XMUDeepLIT)](https://github.com/XMUDeepLIT/Awesome-Self-Evolving-Agents)
- [Awesome Agent Harness (RUCAIBox)](https://github.com/RUCAIBox/awesome-agent-harness)

**2026 Skill Distillation 与 Experience Learning：**
- Trace2Skill: "Distill Trajectory-Local Lessons into Transferable Agent Skills"
- SkillWeaver: "Self-Improve by Discovering and Honing Skills"
- RetroAgent: "From Solving to Evolving via Retrospective Dual Intrinsic Feedback"
- Reflexion: Language Agents with Verbal Reinforcement Learning
- ExpeL: Experience Learning from Natural Language Instructions

**PDF 原始文档：**
- `2-ln.pdf` — Pico 项目 8 模块设计文档 + 7.1 harness 改进路线图

**本方案续篇：**
- `docs/improvement-plan/pico-improvement-plan.md` — Batch 1–3 完整改进方案
