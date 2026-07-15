## Pico 完整改进设计方案(2026 版·与原文档逐项对齐)

> **设计原则**:严格贴合 `2-ln.pdf` 中每个模块**明确写下的**"当前边界 / 如果继续往下做优先补什么",在每一项之上融入 2026 前沿方法(harness engineering、context engineering、agentic memory、self-evolving)。所有改进**只做增量优化**,默认可关闭,不改动 pico 现有主链路和方法。
>
> 文档结构完全对齐 PDF 的模块划分(01–08 + 7.1 harness 改进 + 8 主流框架方向),每一节先引用 PDF 原文的改进意图,再补 2026 前沿映射,最后落到具体的贴合式实现。

---

### 全景对齐表

PDF 里在每个模块的末尾都写了"我会优先补三件事"或类似语句。下表把这些原文改进项、2026 前沿方法、以及本方案的落地改进,做一次全景对齐。

| PDF 模块 | PDF 原文列出的"优先补" | 2026 前沿方法 | 本方案对应改进 |
|---------|--------------------|-------------|--------------|
| 01 仓库上下文 | 补轻量目录摘要 / 扩文档白名单 / 补 Git diff 摘要 | 静态 + 动态混合上下文;`AGENTS.md`+ 目录地图(2026 OpenAI Codex 三支柱) | 改进 A1–A3 |
| 02 Runtime 主循环 | 细化失败类别 / 补显式阶段字段 / 补父子 run 关系 | PEV 循环、plan-alignment 门禁、LoopDetection 中间件 | 改进 B1–B3 |
| 03 工具治理 | 把风险模型做得更细(读/写/执行/网络分层) / 把 shell 边界做厚 / 工具结果结构化 | Ask First 三档边界、约束悖论(减工具提升成功率)、结构化工具返回 | 改进 C1–C3 |
| 04 Prompt 稳定前缀 & 缓存 | retention 做成策略项 / prefix 拆细 / cache 收益指标更直观 | provider-agnostic 缓存策略、prefix 分片、"long context ≠ memory" | 改进 D1–D3 |
| 05 结构化记忆 | 补任务状态字段(current_plan / open_questions / …) / 高价值结论进 memory / 保持可解释 | A-MEM 互联笔记、Reflexion 失败日志、ExpeL 经验复用、reflection grounding | 改进 E1–E4 |
| 06 上下文瘦身 | char → token-aware / 历史保留策略更细(区分失败事件、关键结果) / 诊断视图更清楚 | task-conditioned 压缩、summarization drift 命名风险、按事件类型差异化保留 | 改进 F1–F3 |
| 07 会话状态与恢复 | run artifact 加 schema version / session-run 关联更显式 / 更复杂的一致性检查 | 时间版本化(newest-wins)、workspace/runtime identity 校验 | 改进 G1–G3 |
| 08 评测框架 | benchmark 任务拉宽 / synthetic vs real 边界更清楚 / 补稳定性/方差视角 | 四层度量(effectiveness/quality/efficiency/governance)、rippable harness A/B | 改进 H1–H3 |
| **7.1 harness 改进(PDF 三步路线图)** | ①中间过程纳入评测 ②边界规则独立化 ③tracing 标准化 | LoopDetection 指标、Ask First 三档、GEPA trace-based 优化 | 三步全部对应下文 |

---

### 一、模块 01 — 代码仓库上下文

**PDF 原文改进项**:
- 还没有目录树视图 → **一,补轻量目录摘要**(受预算约束的目录视图:根目录前两层、测试目录、脚本目录、主要语言分布)
- 文档发现偏保守,只看 `AGENTS.md/README.md/pyproject.toml/package.json` → **二,扩文档白名单**(补 `Makefile/justfile/pytest.ini/tox.ini/Cargo.toml/go.mod`)
- Git 视角还比较轻,只有 `git status --short` → **三,补 Git diff 摘要**(改动文件数、增删行规模、改动集中目录)

**2026 前沿映射**:2026 harness 工程里的 OpenAI Codex 三支柱明确了"**静态上下文**(repo 文档、AGENTS.md)+ **动态上下文**(启动时的目录地图、logs、metrics)"这个组合。PDF 里三件事恰好完整命中这个模式——目录摘要=动态、扩白名单=静态、Git diff=动态。

**贴合式实现(改进 A1–A3)**:

**A1 · 轻量目录摘要**(对应 PDF"一"):在 `workspace.py` 的 `WorkspaceContext.build()` 里新增一个 `directory_map` 字段,规则式采集,不引入 tree/find 依赖:
- 只扫根目录前两层
- 保留 `tests/`、`scripts/`、`docs/`、`benchmarks/` 及类似目录的存在性 + 直接子项数
- 语言分布用扩展名统计(前 5 名),约束在 400 字符以内

**A2 · 扩文档白名单**(对应 PDF"二"):`DOC_NAMES` 从 4 个扩展到 10 个左右,把 PDF 明确点名的高价值入口都纳入:
```python
DOC_NAMES = (
    "AGENTS.md", "README.md", "pyproject.toml", "package.json",
    "Makefile", "justfile", "pytest.ini", "tox.ini",
    "Cargo.toml", "go.mod",
)
```
这个改动零风险,已有的白名单扫描、去重、`clip` 长度控制、fingerprint 全部复用。

**A3 · Git diff 摘要**(对应 PDF"三"):在 `WorkspaceContext.build()` 里追加一次 `git diff --shortstat` 采集,加进 `text()` 渲染:
```
- diff_summary: 3 files changed, 42 insertions(+), 7 deletions(-)
- diff_hotspots: pico/runtime.py, pico/tools.py
```
超时 5s、失败静默(pico 现有的 git 采集就是这个模式)。

**保持不变的方法**:仓库上下文仍然是"先给方向、不做知识库"的定位,fingerprint 机制、prefix 复用判断、`project_docs` 的 clip 长度约束**全部不动**。

---

### 二、模块 02 — Runtime 主循环与执行编排

**PDF 原文改进项**:
- 已经区分 final/retry/tool,已有 step limit / retry limit → **一,细化失败类别**(把模型空响应、解析失败、后端异常拆得更开)
- trace 是事件序列,可读性够用 → **二,补更显式的阶段字段**(为可视化和复杂评测准备)
- `delegate` 在主循环里仍是特殊工具 → **三,补父子 run 关系**

**2026 前沿映射**:
- **细化失败类别** ↔ 2026 PEV 循环强调"pre-execution gates"要能区分每一类失败原因,这正是"细化"的意义
- **显式阶段字段** ↔ LangChain 2026 harness 里的 `PhaseMarkerMiddleware` 思路,把"planning/executing/verifying"作为可查询状态
- **父子 run 关系** ↔ 2026 sub-agent 架构:子 agent 应该有独立 clean context,返回 1–2k token 摘要给父 agent(这正是 pico `spawn_delegate` 已经做的),但需要被显式建模而不是当"特殊工具"

**贴合式实现(改进 B1–B3)**:

**B1 · 细化失败类别**(对应 PDF"一"):`task_state.py` 现在已经有 8 种 `STOP_REASON_*`,直接扩充分类,不改控制流:
- 新增 `STOP_REASON_MODEL_EMPTY_RESPONSE`(模型返回空)
- 新增 `STOP_REASON_MODEL_PARSE_FAILED`(连续 N 轮 retry 后仍无法解析)
- `STOP_REASON_MODEL_ERROR` 拆成 `STOP_REASON_MODEL_HTTP_ERROR` / `STOP_REASON_MODEL_TIMEOUT`

`AgentLoop.run()` 现有的 `attempts >= max_attempts` 分支根据最近几次的解析 kind 判定具体类别,只改文本标签,不改停机条件。

**B2 · 显式阶段字段**(对应 PDF"二"):在 `emit_trace()` 现有 event 上,追加一个 `phase` 字段:
```
prompt_built    → phase="planning"
model_requested → phase="thinking"
model_parsed    → phase="deciding"
tool_executed   → phase="acting"
checkpoint_created → phase="checkpointing"
run_finished   → phase="finalizing"
```
纯观测,`metrics.py` 的 `aggregate_run_artifacts` 加一份 `phase_duration_ms` 分布统计。**这正是 2026 强调的可观测性,同时也是 PDF 7.1 第三步"tracing 标准化"的骨架**。

**B3 · 父子 run 关系**(对应 PDF"三"):在 `RunStore` 现有的 `report.json` 里加两个字段:
```json
{
  "parent_run_id": "run_...",
  "spawn_reason": "delegate:task-name"
}
```
`spawn_delegate` 已经在传 max_steps 和 depth,只需要把父 `task_state.run_id` 透传给子 `RunStore`。**delegate 仍然是工具,但工件层多一条链**,契合 PDF 说的"不改主循环、只补建模"。

**保持不变的方法**:主循环仍是单循环、无 planner、无 phase machine——PDF 明确说 "对一个本地 coding harness 来说,这个取舍是合理的",本方案严格守住这条。

---

### 三、模块 03 — 工具接入与调用

**PDF 原文改进项**:
- `risky` 还是布尔值 → **一,把风险模型做得更细**(读、写、执行、网络分层)
- 已有 root/timeout/allowlist env → **二,把 shell 边界做厚**(资源限制、更强沙箱)
- 大部分工具结果是文本 → **三,把工具结果结构化**(便于 trace 聚合和实验)

**2026 前沿映射**:
- **细分风险等级** ↔ Harness 2026 的 **Ask First 三档边界**(Always / Ask First / Never):布尔升级为 per-action 分层
- **shell 边界做厚** ↔ 2026 codex 用容器化/受限 shell,pico 定位是本地 harness,不做完整沙箱,但可以在现有 allowlist 上加"输出大小上限"和"路径写入白名单"
- **结构化工具结果** ↔ 2026 memory 综述强调"episodic memory 需要 metadata tagging",工具结果是 episodic memory 的直接来源

**贴合式实现(改进 C1–C3)**:

**C1 · 风险模型分层**(对应 PDF"一"):把 `BASE_TOOL_SPECS` 的 `risky: bool` 换成 `risk_class` 字符串,枚举五档:
```python
"read_file":  {"risk_class": "read",    ...}
"list_files": {"risk_class": "read",    ...}
"search":     {"risk_class": "read",    ...}
"write_file": {"risk_class": "write",   ...}
"patch_file": {"risk_class": "write",   ...}
"run_shell":  {"risk_class": "execute", ...}
"delegate":   {"risk_class": "spawn",   ...}
# 预留 "network" 未来给 fetch/http 类工具
```
**向后兼容**:在 `ToolExecutor` 里保留 `tool["risky"]` 作为派生属性(`risk_class in {"write","execute","spawn","network"}`),所有已有判定分支一行不改。

**C1+ · Ask First 三档边界**(2026 前沿加成):在改进 C1 基础上,给 `Pico.__init__` 加可选 `tool_approval_policy_map`:
```python
{
    "read":    "auto",
    "write":   "ask",
    "execute": "ask",
    "spawn":   "auto",
    "network": "ask",
}
```
不传就退回现在的全局 `approval_policy`。这正好补齐 2026 harness 明确要求的 "Ask First 中间层"——PDF 7.1 第二步"边界规则独立化"的最小落地形态。

**C2 · shell 边界做厚**(对应 PDF"二"):在 `tool_run_shell` 现有的 timeout + allowlist env 之上,加两条零依赖约束:
- **输出大小上限**:`subprocess.run` 的 stdout/stderr 都用 `clip` 到 20KB(现有 `MAX_TOOL_OUTPUT` 是 4KB,shell 单独放宽);超上限时 metadata 记 `truncated: true`。
- **写入路径白名单**(可选,默认关):`shell_write_paths` 参数,启用时 `strace`/`fs monitor` 太重,退而用 workspace snapshot diff 已有机制——`ToolExecutor` 已经对 risky 工具做前后 hash 对比,只需在改动路径不在白名单时标记为 `partial_success` + `security_event_type="shell_write_out_of_allowlist"`。

明确不做 OS 级沙箱(PDF 原话"作为一个实习/秋招项目,我没有扩展开")。

**C3 · 工具结果结构化**(对应 PDF"三"):所有工具 return 保持字符串(向后兼容 model),同时在 `ToolExecutionResult.metadata` 里补结构化字段:
- `read_file`:`{"file": "x.py", "start": 1, "end": 200, "line_count": 200}`
- `search`:`{"pattern": "...", "match_count": 12, "files_matched": ["a.py","b.py"]}`
- `run_shell`:`{"exit_code": 0, "stdout_bytes": 823, "stderr_bytes": 0, "truncated": false}`
- `write_file`/`patch_file`:`{"path": "...", "before_hash": "...", "after_hash": "..."}`

这直接对齐 2026 memory 综述的 "write path 需要 metadata tagging(timestamp、source、confidence)",也是后面改进 E4 经验沉淀的基础数据。

---

### 四、模块 04 — 提示词稳定前缀与缓存复用

**PDF 原文改进项**:
- `prompt_cache_retention` 固定 `"in_memory"` → **一,做成策略项**(不同场景不同策略)
- 规则/工具说明/工作区摘要合成一整块 → **二,把 prefix 再拆细一点**(看清是谁导致失效)
- 已有 `cached_tokens/cache_hit_rate/prefix_reuse_rate` → **三,cache 收益写得更直观**(节省成本)

另外 PDF 提到 **anthropic 那条链路没接 prompt cache 复用**,Ollama 也没接——这是隐藏的第四项改进。

**2026 前沿映射**:
- **retention 做成策略项** ↔ 2026 memory 综述提到 "retrieval-or-not gating"(Self-RAG),缓存也应该是"策略化的按场景开关"
- **prefix 拆细** ↔ 2026 harness "rippable" 原则要求每层护栏可度量、可拆除,拆细才能定位是哪块导致 cache miss
- **cache 收益直观化** ↔ 2026 明确 harness 需要 "可 A/B 化",没有直观收益指标就无法证明该保留

**贴合式实现(改进 D1–D4)**:

**D1 · retention 策略化**(对应 PDF"一"):`Pico.__init__` 加可选参数 `prompt_cache_policy`,值为函数或字典;`agent_loop.py` 已有 `prompt_cache_retention = "in_memory"`,改成查表:
```python
cache_policy = {
    "one_shot":         {"retention": None},          # 一次性任务不缓存
    "interactive":      {"retention": "in_memory"},   # 交互模式,现有行为
    "long_horizon":     {"retention": "session"},     # 长期任务(如果后端支持)
}
```
不传默认 `interactive`,行为与现在完全一致。

**D2 · prefix 拆细**(对应 PDF"二"):`PromptPrefix` 现在只有一个 `hash` 字段。改造为分片指纹:
```python
@dataclass
class PromptPrefix:
    text: str
    hash: str                      # 保持不变(向后兼容)
    workspace_fingerprint: str     # 已有
    tool_signature: str            # 已有
    # 新增分片指纹:
    rules_hash: str                # 系统规则 + 示例(几乎从不变)
    tools_hash: str                # tools 段
    workspace_hash: str            # workspace.text()
    built_at: str
```
每轮 `refresh_prefix` 现在只报 `workspace_changed / prefix_changed`,补一个 `changed_parts: ["workspace"]`。这样 `report.json` 能回答"是 workspace 变了导致 cache miss 还是 tools 变了"。

**D3 · cache 收益直观化**(对应 PDF"三"):`metrics.py` 的 `aggregate_run_artifacts` 加两个衍生指标:
- `estimated_input_token_saved = sum(cached_tokens)` 已经有
- **新增 `estimated_cost_saved_usd`** = `cached_tokens × provider_input_price × discount_ratio`(discount_ratio 从配置读,默认 OpenAI 的 0.5)
- **新增 `cache_hit_rate_by_prefix_part`**:结合 D2 的分片指纹,报告"workspace 变化触发的 miss 占比"

**D4 · 补 Anthropic / DeepSeek 的 cache 语义**(PDF 隐藏项):Anthropic 2024 之后已经支持 `prompt caching`(通过 `cache_control` 参数)。`AnthropicCompatibleModelClient.complete()` 里显式丢弃了 `prompt_cache_key`,改为:如果 `base_url` 命中 `anthropic.com` 或者 `right.codes/claude`,把 message content 拆成 `[{"type":"text","text":stable_prefix,"cache_control":{"type":"ephemeral"}}, {"type":"text","text":dynamic_part}]`。这个改动比较大,列为**第四批**可选。

---

### 五、模块 05 — 结构化会话记忆(重点章节)

**PDF 原文改进项**:
- 主要擅长文件级和局部事实 / 没有维护更高层计划状态 → **一,把任务状态字段补得更明确**(`current_plan / open_questions / confirmed_findings / blocked_on / next_action`)
- `episodic_notes` 跟 `read_file` 绑得较紧 → **二,把更多高价值结论沉淀进 memory**(测试结论、shell 关键报错、用户新追加偏好)
- 召回是轻量规则,不是语义检索 → **三,继续保持记忆可解释**(哪怕以后做复杂召回,也要让读者看懂为什么被召回)

**2026 前沿映射**(记忆是 pico 与 2026 前沿最有交集的模块):
- **任务状态字段** ↔ MemGPT 分层管理里的 "recall DB"、A-MEM 的结构化笔记属性 ——PDF 列的 5 个字段几乎就是 A-MEM/MemGPT 的最小闭环
- **高价值结论沉淀** ↔ **Reflexion**(失败日志)+ **ExpeL**(成功经验)——2026 明确证明这类经验以自然语言形式沉淀,不微调,就能持续改进
- **保持可解释** ↔ 2026 memory 综述强调 "reflection grounding"(每条反思必须引用具体 episodic 证据),不允许凭空生成

**贴合式实现(改进 E1–E4)**:

**E1 · 补任务计划状态字段**(对应 PDF"一"·**最重要**):在 `LayeredMemory` 现有的 `working` 层加一个新 sub-dict `plan_state`,完整落地 PDF 列的 5 个字段:
```python
default_memory_state()["working"]["plan_state"] = {
    "current_plan":      "",   # 一句话计划
    "open_questions":    [],   # 未解决问题
    "confirmed_findings":[],   # 已确认结论(带 source: file:line 或 tool:args)
    "blocked_on":        "",   # 当前卡点
    "next_action":       "",   # 下一步动作
}
```
写入方式**完全复用现有的 durable promotion 管线**——给 `DURABLE_MEMORY_LINE_PATTERNS` 加 5 条正则:
```python
("plan-state:current_plan",   re.compile(r"^Plan:\s*(.+)$")),
("plan-state:open_question",  re.compile(r"^Question:\s*(.+)$")),
("plan-state:finding",        re.compile(r"^Finding:\s*(.+)$")),
("plan-state:blocked_on",     re.compile(r"^Blocked:\s*(.+)$")),
("plan-state:next_action",    re.compile(r"^Next:\s*(.+)$")),
# 对应中文:计划:/ 疑问:/ 发现:/ 卡点:/ 下一步:
```
在 `promote_durable` 里给"plan-state:*" topic 走特殊分支——不写 durable topics 目录,而是回写到 `working.plan_state`(newest-wins,同 key 覆盖)。renderer(`render_memory_text`) 追加:
```
Memory:
- task: ...
- current_plan: 定位 test_foo 挂在哪里
- next_action: 读 tests/test_foo.py 前 40 行
- blocked_on: -
- open_questions: [1] pytest fixture 从哪来?
- confirmed_findings: [1] 缺失 mock 在 conftest.py L23 (source: tests/conftest.py:23)
```

**这一改进是最贴合 PDF 意图 + 最贴合 2026 前沿的一项**,而且完全复用 pico 现有的 promotion 管线,零新增子系统。

**E2 · 高价值结论沉淀**(对应 PDF"二"):现在 `update_memory_after_tool` 只对 `read_file/write_file/patch_file` 做记忆回写。扩展到:
- **shell 关键报错**:`run_shell` metadata 里 `exit_code != 0` 时,把 stderr 前 200 字符作为 `kind="tool_error"` 的 note 追加,tag 上 command 关键字。
- **测试结论**:如果 `run_shell` 的 command 包含 `pytest`/`go test`/`cargo test` 且失败,note 打 tag `test-failure`。
- **patch 成功记录**:`patch_file` 成功时,note 记 "patched {path}: {old_text[:40]} → {new_text[:40]}",tag `patch-success`,后续同一文件的读取可以召回"上次改了什么"。

这些全部复用现有 `append_note` 管线,只是补触发点。

**E3 · 保持可解释性(reflection grounding)**(对应 PDF"三"·2026 前沿加成):
现在 `retrieval_candidates` 只返回 note 文本。改造为返回**带溯源**的候选:每条 note 已经有 `source` 字段,但 durable notes 目前 source 是 topic slug。加一条硬规则:所有通过 `promote_durable_memory` 提升的 note,`source` 必须包含 `run_id:{run_id}`。这样 `Relevant memory` section 渲染成:
```
Relevant memory:
- current_plan: 修 test_foo 挂在 fixture 缺失 (source: run_20260714-*/patch_file @ tests/conftest.py:23)
```
读者(或下一轮的模型自己)一眼看到这条记忆来自哪次运行、哪个工具动作、哪个文件——**这正是 2026 memory 综述明确列出的 reflection grounding**。

**E4 · Reflexion/ExpeL 经验复用**(2026 新支柱·完全对齐 PDF 的"跨轮复用"意图):
pico 已有 `record_process_note_for_tool`——它会在 `partial_success/error/rejected` 时写 process note。这**天然就是 Reflexion 失败日志的雏形**。让它进一步升级:
- 给 `DURABLE_MEMORY_LINE_PATTERNS` 加两条:
  ```python
  ("task-experiences", re.compile(r"^Lesson:\s*(.+)$")),  # 失败教训
  ("task-experiences", re.compile(r"^Recipe:\s*(.+)$")),  # 成功配方
  ```
- 在 `DURABLE_TOPIC_DEFAULTS` 加对应 topic:
  ```python
  "task-experiences": {
      "title": "Task Experiences",
      "summary": "Cross-task lessons and recipes from prior runs.",
      "tags": ["lesson", "recipe"],
  }
  ```
- 当模型在 `<final>` 里写 `Lesson: patch_file 前必须先 read_file 确认 old_text 唯一` 或 `Recipe: 定位 pytest 失败先 grep 'fixture'`,pico 现有的 `extract_durable_promotions` → `promote_durable` 管线**自动完成沉淀**。
- 因为这些 lesson/recipe 来自真实执行后的 final answer,自带 `reflection grounding`(基于真实 episode),不是凭空生成——符合 2026 反强化误差的要求。

**保持不变的方法**:PDF 强调"哪怕以后做复杂召回,也要让读者看懂"——本方案零 embedding、零向量检索,全部用现有的 tag/token/正则机制,严格守住这条底线。

---

### 六、模块 06 — 上下文瘦身与输出管理

**PDF 原文改进项**:
- 还是 char 级预算 → **一,把预算从 char 往 token 再推进一步**(不同 provider 公平比较)
- 最近窗口固定 6 → **二,历史保留策略再做细**(区分失败事件、关键工具结果和普通历史)
- 已有 `budget_reductions/rendered_chars` → **三,诊断视图做清楚**(哪一层最常爆预算、哪一类最常被裁)

**2026 前沿映射**:
- **char → token** ↔ 2026 memory 综述明确 "prompt tokens" 是 efficiency 层的核心指标
- **区分失败/关键工具结果** ↔ 2026 anthropic 提出 "task-conditioned 压缩",并把 "summarization drift(静默丢掉罕见但关键的细节)" 正式命名为风险
- **诊断视图** ↔ 2026 rippable harness 的前提是每层都能被量化

**贴合式实现(改进 F1–F3)**:

**F1 · token-aware 预算**(对应 PDF"一"):默认继续用 char,但 `ContextManager.__init__` 加可选 `token_estimator` 参数(callable);未传时用 `len` 派生 char。这样后续接入 `tiktoken`(需要装依赖)或简单启发式(`len(text)/3.5`)都不改核心逻辑。**先加抽象,不强制切换**,守住 pico 零依赖底线。

**F2 · 按事件类型差异化保留**(对应 PDF"二"·同时对冲 summarization drift):`_compressed_history_entries` 现在对旧 tool 一视同仁摘要。加一层"事件重要性"打分:
- **失败事件**(现有 `record_process_note_for_tool` 触发的 status ∈ {error, partial_success}):强制保留完整,不参与压缩;类似"关键指针"锚在 history。
- **关键工具结果**(有 `affected_paths` 非空,即真正改动了工作区):放宽保留窗口到 recent+3。
- **旧的普通 read_file**(现有已去重):保持现行摘要替换逻辑。
- **旧的普通对话轮次**:引入改进 E1/E4 的 `Plan:/Lesson:/Recipe:` 正则优先保留决策行,而不是无差别 tail_clip。

**F3 · 诊断视图**(对应 PDF"三"):`prompt_metadata` 已经有 `budget_reductions`,加聚合:
```python
"budget_pressure_summary": {
    "most_frequent_overflow_section": "history",   # 最常爆的
    "most_frequently_reduced_section": "relevant_memory",  # 最常被裁的
    "average_overflow_chars": 342,
}
```
`metrics.py` 顺势加对应聚合。这直接支撑 PDF 7.1 第三步"tracing 标准化",也是 rippable 判断的依据。

---

### 七、模块 07 — 会话状态、运行工件与恢复

**PDF 原文改进项**:
- session 是单文件 JSON,run artifact 还没有 schema version → **一,给 run artifact 加 schema version**
- session 和 run 关联比较自然,没有单独索引 → **二,session-run 关联更显式**
- 现在 resume 只做 memory 失效和 workspace mismatch → **三,更复杂的一致性检查**

**2026 前沿映射**:
- **schema version** ↔ 2026 memory 综述强调 "temporal versioning"(newest-wins)、"contradiction detection"
- **关联更显式** ↔ 2026 sub-agent 建模、父子 run 关系(与改进 B3 呼应)
- **一致性检查** ↔ pico 已有 checkpoint 的 5 种状态(no/full-valid/partial-stale/workspace-mismatch/schema-mismatch),需要扩展的是更多维度

**贴合式实现(改进 G1–G3)**:

**G1 · schema version**(对应 PDF"一"):`RunStore.write_task_state / write_report / append_trace` 写入的每份 JSON 顶部加 `schema_version` 字段(初值 `"pico-run-v1"`)。`load_report` / `load_task_state` 读入时校验版本;未来演进给一个静默迁移函数。**零逻辑改动,只加字段**。

**G2 · session-run 关联索引**(对应 PDF"二"):新建 `.pico/index.jsonl`(追加式),每次 `RunStore.start_run` 追加一行:
```json
{"run_id": "run_...", "session_id": "20260714-...", "task_id": "task_...", "started_at": "...", "parent_run_id": ""}
```
`SessionStore.latest()` 顺带能查到"这个 session 最近一次 run 的 run_dir"。跨会话分析(如"过去 30 天所有 delegate 子 run 的失败率")成本大幅下降。

**G3 · 更复杂的一致性检查**(对应 PDF"三"):pico 现有的 `evaluate_resume_state` 检查 workspace_fingerprint、tool_signature 和文件 freshness。补三项:
- **memory schema 版本**:如果 `session["memory"]` 里存在旧格式字段(pre-plan_state),标记 `memory-schema-drift`(可自动升级)
- **provider drift**:恢复时的 `model_client.__class__.__name__` 与保存时不同(如换了 provider)——已经在 `RUNTIME_IDENTITY_KEYS` 里,但当前只报差异,不给建议;补 remediation 文案
- **contradiction detection**(2026 前沿加成):同一 `plan_state.confirmed_findings` 里出现主语相同(用 `_subject_key` 复用)但结论矛盾的条目,标记 `contradiction`,提示模型下轮 verify

---

### 八、模块 08 — 评测框架与实验方法

**PDF 原文改进项**:
- benchmark 任务还不算多,类型偏固定 → **一,把 benchmark 任务类型再拉宽**(更贴近真实仓库排查和修改)
- synthetic 和 real provider 结果口径 → **二,把边界继续讲清楚**
- 更多是均值和类别统计 → **三,把稳定性视角补进来**(方差、波动范围、重复性)

**2026 前沿映射**:
- **任务类型拉宽** ↔ 2026 Terminal Bench 2.0 / SWE-bench Verified 的多样化任务
- **synthetic vs real 边界** ↔ 2026 memory 综述明确 "long context ≠ memory"——synthetic FakeModel 无法测出真实模型的 context rot
- **稳定性视角** ↔ 2026 memory 综述四层度量中的 "efficiency + governance"

**贴合式实现(改进 H1–H3)**:

**H1 · benchmark 任务类型拉宽**(对应 PDF"一"):现有 14 个 scripted task 都是 `patch_file` + `verifier` 模式。补三类:
- **navigation 类**(2 个):给 `<final>` 类型的任务,verifier 检查最终答案是否包含某关键路径/函数名。测试 pico 的"仓库导航能力",直接受益于改进 A1(目录摘要)。
- **debug 类**(2 个):fixture 里塞一个明显 bug,任务是"找到 bug 并写在 final 里",verifier 检查 final 里的行号。测试的是搜索 + 阅读组合能力。
- **multi-step patch 类**(2 个):需要连续修改 2–3 个文件才 verifier 通过。测试 plan_state(改进 E1)的实际收益。

**H2 · synthetic vs real 边界报告**(对应 PDF"二"):`write_benchmark_core_report` 已经写了口径边界,再加一条明确表格:
```
Synthetic(FakeModelClient) 只能证明:harness 合同稳定、状态机行为正确
Real Provider 才能证明:面对真实 model context rot 时的收益
本报告的 X/Y/Z 指标属于 synthetic 层,不代表真实模型上的表现
```

**H3 · 稳定性视角**(对应 PDF"三"):`summarize_rows` 现在只做均值。加:
- 每个任务 N 次重复(`repetitions` 参数已有)后的 `std_dev`、`p50/p95`
- `stability_score` = `1 - std_dev/mean`
- 失败任务的 `failure_category` 分布方差

`metrics.py` 里 `run_provider_experiments` 顺势加多次采样后的稳定性对比,回答 PDF 说的 "为什么这次比上次更慢"。

---

### 九、7.1 harness 改进 —— 对应 PDF 的三步路线图

PDF 里明确列了 harness 改进的**三步**,这里给出每步的最终落地映射。

**第一步:把中间过程纳入评测**(PDF 原文·完全对齐 2026 主流方向)

PDF 原文:"评测的就不只是有没有做成,还包括是不是用一条靠谱的过程做成了"——把无效重复调用、失败后的重试策略、工具使用质量、路径选择合理性都做成可量化指标。

**落地**:
- `metrics.py` 加聚合指标(全部基于**现有 trace 事件**,不改主链路):
  - `redundant_tool_calls_per_run`(依托 pico 现有的 `repeated_tool_call` 检测)
  - `retry_burst_count`(连续 retry 次数,依托 B1 细化后的失败类别)
  - `tool_efficiency = successful_tool_calls / total_tool_calls`
  - `path_switch_count`(连续调用不同工具的次数,反映探索质量)
- 这些指标写进 `report.json`,`evaluation/evaluator.py` 的 pass 判定**不变**,只是多一层 "process quality" 报告
- 直接对应 2026 GEPA(trace-based prompt optimization)的输入需求——将来即使不做 GEPA,这些指标本身也已经能诊断问题

**第二步:边界规则独立化**(PDF 原文·完全对齐 2026 Ask First)

PDF 原文:"把这部分单独做成一套规则系统,明确管理哪些工具默认允许、哪些必须确认、哪些路径不能碰、哪些命令绝对不能跑、不同运行模式下允许的动作边界"

**落地**:新建 `pico/policy.py`,定义一个 `PolicyRules` dataclass(而不是散落在 `Pico.__init__` 的十几个参数里):
```python
@dataclass
class PolicyRules:
    approval_by_risk_class:  dict  # 改进 C1+ 落点
    write_path_denylist:     list  # e.g. [".git/", "**/.env"]
    shell_command_denylist:  list  # e.g. ["rm -rf", "curl.*|.*sh"]
    shell_command_asklist:   list  # e.g. ["pip install", "npm install"]
    allowed_tools:           list  # 复用现有 allowed_tools 机制
    run_mode: str = "default"      # "default" / "read_only" / "shadow"
```
`Pico.__init__(..., policy_rules=None)`;`validate_tool` / `approve` / `ToolExecutor.execute` 里的边界判定**改为查这个 dataclass**,而不是各处硬编码。CLI 补 `--policy path/to/policy.json` 加载。**这直接实现了 PDF 说的"变成一套清楚、可配置、也方便扩展的规则层"**。

**第三步:tracing 标准化**(PDF 原文·完全对齐 2026 可观测性)

PDF 原文:"关键节点进一步标准化,尽量都沉淀成结构化事件,同时把字段定义统一下来。好的 harness 不只是能跑起来,还应该能把自己为什么这样跑讲清楚。"

**落地**:新建 `pico/trace_schema.py`,定义所有 trace event 的 dataclass + `to_dict`:
```python
@dataclass
class TraceEvent:
    event:      str      # 枚举:run_started / prompt_built / model_requested / ...
    phase:      str      # 改进 B2 落点
    schema_version: str  # 改进 G1 落点
    created_at: str
    task_id:    str
    run_id:     str
    # 每类 event 各有独立子字段,通过 subclass 或 union 表达
```
`emit_trace()` 内部改为构造这些 dataclass 后 `to_dict`。**所有埋点通过一个地方生成,字段定义统一**,后续做可视化 dashboard 直接消费 schema。这也是 rippable harness 的前提。

---

### 十、8 主流 agent 框架改进方向 —— PDF 提到但未展开的部分

PDF 第 8 节标题在但内容尚在"预计更新中"。这里补一份对齐 2026 主流方向的、pico 视角的展望——**明确标注为"未来方向,非本方案落地范围"**:

- **skill library**(Voyager/SAGE):pico 的 durable memory 加上改进 E4 已经具备承载条件,可以从 lesson/recipe 升级到"可复用工具组合模板"。
- **loop detection middleware**(LangChain 2026):pico 的 `repeated_tool_call` 已是雏形,可以配合改进 F2 的失败事件保留,做成"最近 K 步相似度检测"。
- **entropy management agent**(Codex 2026):pico 定位是任务级 agent,不承担代码库长期维护。这条不适合直接引入,但 durable memory 的 `project-conventions` topic 已经是这个方向的轻量替代。
- **learned harness / self-editing agent code**(SICA):pico 的 harness 保持透明可读,不引入自编辑循环。这条不采纳。

---

### 十一、落地批次与验证方式

**第一批(零风险,直接增强)**:
- A1/A2/A3 仓库上下文三补
- B1 细化失败类别
- C3 结构化工具结果
- G1 schema version
- H1 补 6 个 benchmark 任务

**第二批(默认关闭,feature flag 保护)**:
- C1/C1+ risk_class + Ask First 三档
- E1 plan_state 计划字段
- E2 高价值结论沉淀
- F2 事件差异化保留
- G3 一致性检查扩展

**第三批(需实验验证)**:
- D1/D2/D3/D4 prompt cache 四补
- E3 reflection grounding
- E4 Lesson/Recipe 经验沉淀
- 7.1 三步 harness 独立化(policy.py + trace_schema.py)
- H3 稳定性视角

**验证方式**:每一批改进都必须能被现有 `metrics.py` 的 `run_provider_experiments` / `run_context_ablation_v2` / `run_memory_ablation_v2` / `run_recovery_ablation_v2` 度量出**明确的 delta**——这正是 pico 现有评测框架的强项,也是 2026 rippable harness 要求的前提。任何在数据上无法证明收益的改进,都应该保留 feature flag 让其可拆。

---

### 十二、贯穿全方案的四条纪律

**1. 严格贴合 PDF 原意**:每一项改进都可以直接引到 PDF 里"当前边界"或"如果继续往下做优先补什么"的某一句原文,不发明 PDF 里没写的方向。

**2. 只加不改**:所有 pico 现有方法与主链路一行不改,新能力全部通过可选参数 / feature_flags / 新增字段引入,不传参数时 pico 行为与现在逐字节一致。

**3. 零外部依赖 / 零 embedding**:所有改进用 pico 已有的 stdlib、正则、token 重叠、hash 机制实现,守住 PDF 里 "轻量、依赖更少、行为更可控" 的初衷。改进 F1 的 token_estimator 抽象也是"先加抽象,不强制切换"。

**4. 每一项都可度量、可拆除**(2026 rippable):新行为都写进 trace/report/prompt_metadata,让 `metrics.py` 能量化收益。没有数据证明的改进,随时能被拆掉。

---

### 参考来源

**PDF 原始文档**:
- `2-ln.pdf` — Pico 项目 8 模块设计文档 + 7.1 harness 改进路线图 + 8 主流 agent 框架改进方向

**2026 前沿方法**:
- [Harness Engineering Complete Guide for AI Agents (2026) — nxcode](https://www.nxcode.io/resources/news/harness-engineering-complete-guide-ai-agent-codex-2026)
- [Harness Engineering: What Every AI Engineer Needs to Know in 2026 — GoPubby](https://ai.gopubby.com/harness-engineering-what-every-ai-engineer-needs-to-know-in-2026-0ab649e5686a)
- [Memory for Autonomous LLM Agents: Mechanisms, Evaluation and Emerging Frontiers (arXiv 2603.07670, 2026)](https://arxiv.org/html/2603.07670v1)
- [Self-Improving AI Agents: The 2026 Guide — o-mega](https://o-mega.ai/articles/self-improving-ai-agents-the-2026-guide)
- [ICLR 2026 Workshop on Memory for LLM-Based Agentic Systems](https://iclr.cc/virtual/2026/workshop/10000792)
- [Awesome-Self-Evolving-Agents — XMUDeepLIT](https://github.com/XMUDeepLIT/Awesome-Self-Evolving-Agents)

**2025 基础方法**:
- [Effective context engineering for AI agents — Anthropic](https://www.anthropic.com/engineering/effective-context-engineering-for-ai-agents)
- [Harness Engineering for AI Coding Agents — Augment Code](https://www.augmentcode.com/guides/harness-engineering-ai-coding-agents)
- [A-MEM: Agentic Memory for LLM Agents (arXiv 2502.12110)](https://arxiv.org/pdf/2502.12110)
- [OpenHands: An Open Platform for AI Software Developers (ICLR 2025)](https://openreview.net/forum?id=OJd3ayDDoF)
