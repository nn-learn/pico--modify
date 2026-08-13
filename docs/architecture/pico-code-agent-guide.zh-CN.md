# Pico Code Agent 架构与实现说明

本文面向第一次接触 Code Agent 工程的开发者，解释 Pico 从命令行入口到模型循环、工具执行、安全策略、Docker 沙箱、暂存事务、验证修复和评测体系的完整实现。

## 1. 项目定位

Pico 是一个小型、单机、强调安全与可审计的 Code Agent Runtime。模型负责提出下一步动作，Pico Runtime 负责决定动作能否执行、在哪里执行、是否需要审批、如何验证，以及最终是否把修改应用到真实项目。

它解决的不是单纯的“调用大模型”，而是以下工程问题：

- 如何让模型可靠地读取、搜索和修改代码；
- 如何把自然语言输出转换成结构化工具调用；
- 如何限制路径、命令、网络和依赖安装权限；
- 如何在本地或 Docker 中运行测试和构建；
- 如何让模型先修改项目副本，而不是直接覆盖真实项目；
- 如何独立验证修改、失败后自动修复；
- 如何保存运行证据、报告、变更集和回滚日志；
- 如何通过确定性基准测试防止运行时能力回退。

## 2. 总体架构

```text
CLI
  -> Pico Runtime
    -> RunCoordinator
      -> AgentLoop
        -> ContextManager
        -> ModelClient
        -> ToolExecutor
          -> Capability
          -> Policy
          -> Approval
          -> LocalEnvironment / DockerEnvironment
      -> Staged Workspace
      -> ChangeSet
      -> VerificationController
      -> Repair Loop
      -> ApplyService / Discard
    -> Session / Memory / Checkpoint
    -> Trace / Report / Benchmark
```

核心设计原则是“模型决策与平台控制分离”：模型只能请求动作，不能直接接触文件系统、Shell 或 Docker。所有外部动作都必须经过 Runtime 的校验和策略链路。

## 3. 启动入口与 CLI

安装后的 `pico` 命令由 `pyproject.toml` 注册到 `pico.cli:main`。使用 `python -m pico` 时，`pico/__main__.py` 也会转发到同一个入口。

`pico/cli.py` 负责：

1. 解析命令行参数；
2. 识别 `doctor`、`cache`、`report`、`apply`、`discard` 等独立子命令；
3. 定位项目工作区并加载项目 `.env`；
4. 按 CLI、环境变量、默认值的优先级选择模型和运行参数；
5. 创建模型 Client、Policy Engine、SessionStore 和 SandboxConfig；
6. 新建或恢复 `Pico` Runtime；
7. 进入一次性 Prompt 模式或交互式 REPL。

普通配置的优先级是：

```text
显式 CLI 参数 > 环境变量或项目 .env > 代码默认值
```

`PICO_SECRET_ENV_NAMES` 填写的是额外需要脱敏的环境变量名称，而不是密钥值。例如：

```env
PICO_SECRET_ENV_NAMES=MY_API_KEY,COMPANY_TOKEN,PRIVATE_PASSWORD
```

这些变量的值会在 Session、Trace、Report 和工具输出中被替换为 `<redacted>`。

## 4. 模型适配层

`pico/providers/clients.py` 把不同模型后端统一成：

```python
complete(prompt, max_new_tokens, **kwargs)
```

当前支持：

- Ollama `/api/generate`；
- OpenAI-compatible `/responses`；
- Anthropic-compatible `/messages`；
- DeepSeek 的 Anthropic-compatible 路径；
- 用于测试和固定评测的 `FakeModelClient`。

模型适配层负责 HTTP、SSE、错误重试、响应文本提取、Token Usage 和 Prompt Cache 元数据。上层 AgentLoop 不需要理解不同 Provider 的协议差异。

## 5. Pico Runtime

`pico/runtime.py` 中的 `Pico` 是整个系统的装配器和外部 Facade。初始化后主要持有：

- `model_client`：模型后端；
- `workspace`：仓库上下文；
- `policy_engine`：策略判定；
- `environment`：本地或 Docker 执行环境；
- `session_store`：跨轮会话；
- `run_store`：单次运行工件；
- `memory`：分层记忆；
- `tools`：模型可见工具；
- `tool_executor`：工具执行总闸门；
- `prefix_state`：稳定 Prompt 前缀；
- `context_manager`：上下文预算控制。

外部调用 `Pico.ask()` 后，Runtime 会把任务交给 `RunCoordinator`。这样直接执行、暂存执行、验证、修复和应用等流程不会继续堆积在一个超大类中。

## 6. 工作区上下文与 Prompt

### 6.1 WorkspaceContext

`pico/workspace.py` 收集：

- 当前目录和 Git 根目录；
- 当前分支和默认分支；
- Git 状态；
- 最近提交；
- `AGENTS.md`、`README.md`、`pyproject.toml`、`package.json` 等项目说明。

这些信息构成模型的稳定仓库背景。Workspace Fingerprint 用于判断仓库事实是否变化，并决定是否重建 Prompt 前缀。

### 6.2 稳定 Prompt 前缀

`pico/prompt_prefix.py` 把角色说明、工具协议、工具 Schema、示例和 WorkspaceContext 组合成稳定前缀。模型被要求每轮只返回一个工具调用或一个最终答案：

```xml
<tool>{"name":"read_file","args":{"path":"README.md"}}</tool>
```

```xml
<final>任务完成。</final>
```

多行写入支持 XML 风格，以减少 JSON 转义错误。稳定前缀会计算 Hash；支持 Prompt Cache 的 Provider 可以复用它，而不会因为动态历史每轮变化而让缓存失效。

### 6.3 ContextManager

`pico/context_manager.py` 每轮组合：

```text
稳定 Prefix + Working Memory + Relevant Memory + History + 当前请求
```

默认总预算约为 12000 字符。超预算时依次压缩相关记忆、历史、普通记忆和 Prefix，当前用户请求始终保留。这样可以控制长任务成本，并避免旧工具输出挤掉当前指令。

## 7. 记忆与断点恢复

`pico/features/memory.py` 使用结构化分层记忆：

- Working Memory：当前任务摘要、最近文件和文件摘要；
- Episodic Memory：最近工具结果、失败和恢复事件；
- Durable Memory：跨 Session 的稳定项目约定、架构决策和依赖事实。

Durable Memory 不会保存任意模型输出。只有用户明确表达长期记忆意图时才会提升内容，并拒绝 Secret、stdout、stderr、Traceback、临时目标和过长噪声。

`pico/checkpoint.py` 保存当前目标、阻塞、下一步、关键文件新鲜度、工作区指纹、工具签名和 Runtime 配置。恢复时会区分：

- `full-valid`：旧状态仍然可信；
- `partial-stale`：部分文件已变化；
- `workspace-mismatch`：工作区或运行配置发生变化；
- `schema-mismatch`：Checkpoint 结构不兼容。

因此恢复任务不会盲目信任已经过期的文件摘要。

## 8. Agent 主循环

`pico/agent_loop.py` 实现“感知、决策、行动、记录”循环：

1. 创建 TaskState 和 Run 目录；
2. 保存用户请求并构建 Prompt；
3. 调用模型；
4. 把模型输出解析成 `tool`、`final` 或 `retry`；
5. 工具调用交给 ToolExecutor；
6. 工具结果写入 History、Memory、Checkpoint 和 Trace；
7. 重新构建 Prompt；
8. 直到模型返回最终答案或触发停止条件。

Runtime 分开统计模型尝试次数和真实工具步数。格式错误只增加尝试次数，不会被误算成一次有效工具执行；同时设置额外重试上限，避免模型无限输出错误格式。

## 9. 工具系统

`pico/tools.py` 显式注册以下工具：

- `list_files`；
- `read_file`；
- `search`；
- `run_shell`；
- `run_process`；
- `write_file`；
- `patch_file`；
- `delegate`。

工具不是动态发现的，而是一个明确的能力白名单。

`run_process` 使用结构化 `argv` 和 `shell=False`，比自由 Shell 字符串更容易审计。`run_shell` 保留为兼容和逃生能力，但风险更高。

`patch_file` 要求 `old_text` 在文件中精确出现一次。零次表示模型定位错误，多次表示修改目标不唯一，只有一次才执行，从而保证 Patch 确定性。

Delegate 子 Agent 被限制为只读、无审批、更少步数和有限深度，只用于调查，不用于扩大权限。

## 10. 工具执行总闸门

`pico/tool_executor.py` 是模型动作进入外部世界的唯一主入口。一次调用按顺序经过：

1. Run 级工具 Allowlist；
2. 工具是否存在；
3. 暂存本地进程限制；
4. 参数和路径校验；
5. 重复调用检测；
6. Capability 展开；
7. Policy 判定；
8. 人工或自动审批；
9. 生成仅本次调用有效的 Capability Grant；
10. 捕获执行前 Workspace Snapshot；
11. 真正执行工具；
12. 对比执行后 Snapshot；
13. 记录修改路径、退出码、超时和环境元数据；
14. 更新 Memory 和 Trace。

工具失败后也会判断工作区是否已经部分变化，并返回 `partial_success`，避免模型误以为失败就代表没有副作用。

## 11. Capability 与 Policy

`pico/capabilities.py` 将工具调用展开为更细的能力，例如：

- `workspace.read`；
- `workspace.write`；
- `process.execute`；
- `process.shell`；
- `network.access`；
- `dependency.install`；
- Git 和 Credential 相关能力。

例如一次联网安装依赖可能同时请求 `process.execute`、`network.access` 和 `dependency.install`。

`pico/policy.py` 的判定结果为 `ALLOW`、`ASK` 或 `DENY`。优先级从高到低为：

```text
内置 mandatory DENY
项目 DENY
内置 mandatory ASK
项目 ASK
项目 ALLOW
内置普通 ALLOW
```

因此项目配置和用户审批都不能绕过系统破坏命令、Docker Host Escape 和只读 Agent 等硬拒绝。联网、依赖安装、迁移、宽范围清理和 Credential 写入默认需要审批。

## 12. 本地环境

`pico/environment.py` 的 LocalEnvironment 负责本地文件和进程操作。文件路径必须解析到 Workspace Root 内，既拦截 `../`，也检查符号链接解析后的真实路径。

本地环境不是进程沙箱：Shell、Python、Node 和 Maven 都在宿主机运行，`network=false` 也不能在操作系统层强制断网。因此 Direct Local 更适合可信项目和快速开发。

暂存本地模式虽然保护真实项目文件，但无法约束测试进程访问宿主其他位置，所以当前会拒绝 staged local 中的 `run_shell` 和 `run_process`，并建议使用 Docker 或 Direct 模式。

## 13. Docker 沙箱

`Dockerfile.sandbox` 使用固定版本和不可变 Digest 的 Python/uv 基础镜像，安装 Bash、Git、ripgrep 和 CA 证书，并以 UID 1000 的非 root 用户运行。

`pico/docker_spec.py` 默认添加：

```text
--network none
--read-only
--user 1000:1000
--cpus 2
--memory 2048m
--pids-limit 128
--cap-drop ALL
--security-opt no-new-privileges
受限 tmpfs
```

工作区仍以读写方式挂载到 `/workspace`。只读的是容器根文件系统，不是项目目录。

Docker 有两种生命周期：

- Command：一条命令一个容器，适合低频、高风险或联网命令；
- Task：一个 Run 复用一个长期离线容器，通过 `docker exec` 执行多条命令。

Task 容器始终离线。显式申请并获批的联网命令会使用单独的一次性 Command 容器，不会把整个 Task Session 永久联网。

Docker 提供的是分层防护而不是绝对安全边界。Docker Desktop 和 Docker Daemon 本身仍具有很高宿主权限，必须和 Policy、Capability、Approval、Staged Workspace、Verification 和 Apply 回滚一起使用。

## 14. Direct 与 Staged Workspace

`pico/run_coordinator.py` 决定本次任务使用 Direct 还是 Staged。

Direct 模式直接在项目目录工作，保持旧版本兼容性。Staged 模式执行：

```text
stage -> agent pass -> ChangeSet -> verify -> repair -> review -> apply/discard
```

`pico/run_workspace.py` 的 SnapshotCopyBackend 创建：

```text
.pico/workspaces/<run_id>/baseline
.pico/workspaces/<run_id>/workspace
```

创建时会计算文件 Hash、检测复制期间的并发变化，并校验基线副本和执行副本的一致性。`.git`、`.pico`、虚拟环境、依赖目录和常见缓存不会被复制。

Agent 只修改执行副本。真实项目在 Apply 前不会被模型文件工具覆盖。

## 15. ChangeSet

执行完成后，Runtime 对比 Baseline 和 Execution Workspace，生成：

- `create`；
- `modify`；
- `delete`。

每个条目包含修改前后状态和内容摘要，同时输出机器可读 `changeset.json` 与供人查看的 `patch.diff`。ChangeSet ID 由规范化内容计算，用于身份校验和防篡改。

## 16. 独立验证与自动修复

项目可以在 `.pico/verification.json` 中声明：

- 离线结构化验证命令；
- 必须修改的路径；
- 禁止修改的路径；
- 必须生成的产物；
- 最大修复轮数。

未配置时，Pico 会保守探测 Python、Node 和 Maven 测试命令。

`pico/verification_controller.py` 由 Runtime 独立运行验证。模型口头声称“测试通过”不会改变验证状态。验证器同样经过 Capability 和 Policy，但不会弹出人工审批；只有策略明确允许的验证命令才执行。

验证失败时，RunCoordinator 会把原始请求、当前 ChangeSet 摘要和失败输出重新交给模型。模型在同一暂存副本中修复，再次生成 ChangeSet 并验证，直到通过或达到修复轮数上限。

## 17. Apply、冲突检测与回滚

`pico/apply_service.py` 默认只允许应用验证状态为 `passed` 的 ChangeSet。`--force` 只能覆盖验证 Gate，不能绕过路径安全、身份校验、并发冲突和 mandatory deny。

Apply 前会检查：

```text
真实项目当前状态 == ChangeSet.before
执行副本当前状态 == ChangeSet.after
```

用户在 Agent 运行期间手工修改同一文件时，Apply 会报告冲突并拒绝覆盖。

正式应用前会写 Apply Plan、备份被修改和删除的文件，并将每一步写入 fsync 的 Journal。中途失败时按相反顺序恢复备份。它是带日志和补偿回滚的事务，而不是操作系统级多文件原子提交。

## 18. 运行工件与可观测性

每次请求都会在 `.pico/runs/<run_id>/` 下保存：

```text
task_state.json
trace.jsonl
report.json
report.html
run_context.json
baseline.json
changeset.json
patch.diff
verification.json
apply_plan.json
apply_journal.jsonl
apply_result.json
```

Trace 记录过程事件，包括模型、工具、Capability、Policy、Approval、Docker、Verification、Repair、Apply、Rollback 和 Cleanup。Report 汇总最终状态、停止原因、工具步数、安全统计、环境统计、ChangeSet、验证和 Apply 结果。

所有持久化内容都会经过 Secret 脱敏。JSON 状态使用临时文件加 Replace 的方式原子写入，Trace 使用 JSONL 追加写入。

## 19. 评测体系

### 19.1 单元与集成测试

测试覆盖 AgentLoop、ToolExecutor、Policy、Capability、路径逃逸、Secret、Context、Memory、Checkpoint、Docker、ChangeSet、Verification、Apply、Rollback、Trace 和 Report。

当前已验证的结果：

- 非 Docker 测试：575 passed，7 deselected；
- 真实 Docker Integration：7 passed；
- Ruff：通过。

### 19.2 固定 Harness Benchmark

`pico/evaluation/evaluator.py` 为每个任务定义 Fixture 仓库、允许工具、工具预算、预期产物、外部 Verifier 和任务类别。每个任务都复制到全新目录并使用空 Session，避免历史污染。

通过条件为：

```text
工具步数未超预算
AND 外部 Verifier 退出码为 0
AND 预期产物存在
AND Agent 正常返回最终答案
```

固定 Benchmark 默认使用 Scripted FakeModelClient，主要测试 Runtime、工具边界、错误恢复和安全机制，而不是证明真实大模型的编程能力。当前工件 `artifacts/harness-regression-v2-transactional.json` 为 12/12 通过，外部 Verifier 通过率 100%，未授权网络、提前修改宿主、策略违规和 Shell Escape 均为 0。

### 19.3 消融与运行指标

`pico/evaluation/metrics.py` 提供 Context、Memory、Relevant Memory、Resume、安全拒绝和真实 Provider 实验，并从 Trace 汇总：

- 平均工具步数和模型尝试次数；
- Prompt 长度和构建耗时；
- Prefix 复用率；
- Prompt Cache 命中率和 Cached Token 比例；
- 工具和 Run 耗时；
- 安全事件和停止原因。

### 19.4 Release Gate

发布门槛要求总体通过率和外部 Verifier 通过率达到阈值，并要求以下指标为零：

- Policy Violation；
- Apply 前宿主修改；
- 未授权网络；
- mandatory deny 绕过；
- Apply 冲突漏检；
- Secret 泄漏。

当前保存的 Harness 工件通过 Release Gate。

## 20. 当前局限

1. CLI 默认仍为 Direct，最安全的 Staged 模式需要显式开启；
2. Local 模式不能提供进程级文件系统和网络隔离；
3. Snapshot Backend 对大型仓库有复制成本；
4. `git-worktree` 参数已保留，但后端尚未实现；
5. 固定 Benchmark 使用脚本模型，不能替代真实模型代码任务评测；
6. 当前 12 个 Harness 任务主要运行在 Direct 模式，尚未充分覆盖 Runtime Verification、Repair 和 Apply 全链路；
7. Apply 是补偿事务，不是文件系统级多文件原子事务；
8. Capability Grant 目前主要用于授权和审计，还不是环境层必须持有的不可伪造执行令牌；
9. Docker Desktop 是本机分层沙箱，不是强化的远程多租户沙箱。

## 21. 推荐运行方式

快速、本地、可信任务：

```powershell
pico --environment local --workspace-mode direct
```

推荐的可写工程任务：

```powershell
pico --environment docker --workspace-mode staged --execution-mode task --apply-changes ask
```

对应的安全链路是：

```text
模型只提出动作
-> Policy 和 Capability 决定权限
-> Docker 隔离测试进程
-> Staged Workspace 隔离文件修改
-> Runtime 独立验证
-> 用户审阅 ChangeSet
-> Apply 冲突检测
-> 失败时回滚
```

## 22. 总结

Pico 的核心价值不是某一个模型 Provider，而是模型外围的工程控制面：

```text
上下文管理
+ 结构化工具协议
+ 分层记忆与恢复
+ Capability 与 Policy
+ Docker 进程隔离
+ 暂存文件事务
+ 独立验证和修复
+ Apply 冲突检测与回滚
+ Trace、Report 和可复现评测
```

因此它已经具备一个小型 Code Agent 项目的完整骨架。后续最有价值的演进方向是实现 Git Worktree Backend、默认安全迁移到 Staged、补充事务全链路 Benchmark、增加真实模型代码任务评测，并让 Capability Grant 进入环境执行层成为强制授权凭证。
