# Pico Runtime Contracts v2

## 1. Objective

This iteration turns three implicit runtime behaviors into explicit contracts:

1. Model calls produce a normalized completion result.
2. Workspace tools operate through an execution environment boundary.
3. Run traces and artifacts carry versioned schemas.

The change is intentionally incremental. Existing providers still return text, existing `ToolContext` construction remains valid, and the default runtime still executes locally. The new boundaries make Docker isolation, policy enforcement, replay, and cost analysis possible without rewriting the agent loop.

## 2. Model Completion Contract

`pico.model_protocol.CompletionResult` is the runtime-facing result type:

```python
CompletionResult(
    text="<final>Done.</final>",
    input_tokens=120,
    output_tokens=16,
    cached_tokens=80,
    latency_ms=430,
    finish_reason="stop",
    request_id="req-123",
    metadata={"provider": "openai-compatible"},
)
```

`AgentLoop` accepts both this type and the legacy string return value. `normalize_completion()` converts either form into one result before parsing the model response.

Why this boundary matters:

- The control loop no longer depends on provider-specific metadata fields.
- Token, cache, latency, finish reason, and request identity can be recorded consistently.
- Providers can migrate independently instead of changing in one breaking release.
- Evaluation can compare quality, cost, and latency from the same contract.

## 3. Execution Environment Contract

`pico.environment.WorkspaceEnvironment` defines the workspace execution boundary:

- `resolve_path()` constrains paths to the workspace.
- `is_file()`, `is_dir()`, `iterdir()`, and `rglob()` own filesystem metadata and traversal.
- `which()` performs host-side capability discovery through inherited host execution, including when Docker mode is selected.
- `read_text()` and `write_text()` own file I/O.
- `execute()` owns trusted utility-process execution in the selected workspace implementation.
- `execute_shell()` owns user shell execution and accepts the per-call network capability.
- `shell_env()` owns the filtered child environment.
- `describe()` exposes non-secret runtime identity for reports.

`LocalEnvironment` preserves Pico's local behavior and remains the default. Docker execution is selected explicitly with `--environment docker`; there is no local fallback after a Docker preflight or execution failure. `ToolContext` creates a local environment automatically for backward compatibility, while `Pico(environment=...)` supports dependency injection. Delegated child agents inherit the same environment boundary and policy engine.

Persisted user requests, task state, checkpoints, runtime history, and tool-derived memory use redacted copies, so tool arguments and observations do not create a less-protected secret copy beside the trace and report. The original user request remains available only to the active prompt construction path.

Shell execution returns `ProcessResult` instead of leaking `subprocess.CompletedProcess` into tools:

```text
command -> policy/approval -> Environment -> ProcessResult -> tool observation -> trace
```

`DockerEnvironment` implements ephemeral `docker run` execution for `run_shell`. It mounts the workspace read-write at `/workspace`, masks the host `.venv` with an anonymous volume, defaults to `--network none`, drops Linux capabilities, disables privilege escalation, applies CPU/memory/PID/time limits, and runs the image's non-root user. Each command has a unique container name. Timeout returns exit code `124`, sets `timed_out=true` and `metadata.error_code="docker_timeout"`, then attempts `docker kill` and `docker rm -f`; cleanup outcomes remain in metadata. Direct file tools, host-side capability discovery such as `which`, and trusted search utility processes such as `rg` stay on inherited host execution. Only `run_shell` uses the selected shell environment.

The repository image contract is defined by `Dockerfile.sandbox` and `.dockerignore`. The base image is pinned to the approved immutable `uv` manifest digest, and sensitive or host-specific context such as `.env*`, `.pico`, `.git`, `.venv`, `.superpowers`, keys, caches, and build output is excluded. Pico does not build the image automatically.

### 3.1 Policy and Approval Contract

Every validated tool call is converted to a `PolicyRequest` before execution. Built-in hard denies cannot be overridden; project denies beat asks and allows; mandatory built-in asks such as `network=true` beat project allows; project asks beat project allows; and the existing `risky` flag remains the compatibility fallback. `read_only=True` denies writes and shell execution before project rules can weaken it.

An `ASK` decision is resolved through the configured `ask`, `auto`, or `never` approval mode. Policy and approval events are persisted before execution, and rejected calls still emit a compatible `tool_executed` event with `execution_attempted=false` and a stable error code. Docker network approval is scoped to one call only.

## 4. Trace Contract

Every runtime-emitted event uses `pico-trace-v1` and contains:

| Field | Purpose |
| --- | --- |
| `schema_version` | Reader compatibility and migrations |
| `event_id` | Stable identity inside a run |
| `sequence` | Monotonic event ordering |
| `run_id` / `task_id` | Correlation across artifacts |
| `event` | Concrete event name |
| `phase` | Lifecycle, context, model, tool, checkpoint, or runtime |
| `created_at` | Event timestamp |

The model lifecycle is now split into three events:

1. `model_requested`: request is about to be sent.
2. `model_completed`: provider call returned, with normalized usage and latency.
3. `model_parsed`: text was interpreted as a tool call, retry, or final answer.

This split prevents provider latency from being mixed with parser latency and provides a replay-friendly boundary.

## 5. Run Artifact Contract

`task_state.json`, direct `RunStore` trace events, and `report.json` receive the `pico-run-v1` schema marker. Canonical runtime trace events retain their more specific `pico-trace-v1` marker.

Readers should branch on `schema_version` before assuming fields. Writers use `setdefault`, so a more specific schema is never overwritten by the storage layer.

## 6. Compatibility Guarantees

- Provider clients may continue returning strings.
- Direct provider tests and external callers keep the existing `.complete()` contract.
- Existing `ToolContext(...)` calls need no `environment` argument.
- Existing tool text output remains unchanged.
- Existing run artifact fields remain available; schema fields are additive.
- The default `Pico(...)` constructor still uses local execution.

## 7. Windows Runtime Fixes

The environment boundary exposed three existing portability gaps that are now covered:

- `SYSTEMROOT` is preserved in the default safe shell allowlist because CPython and the Windows command processor require it.
- Python benchmark verifiers use the active interpreter rather than Windows Store aliases or shell-specific quoting.
- Benchmark verifiers receive the same filtered child environment, and their command/stdout/stderr fields are redacted before artifact persistence.
- `tzdata` is installed on Windows so `ZoneInfo("Asia/Shanghai")` works consistently.

## 8. Implementation Status and Next Steps

### Implemented and Unit-Verified: Docker Environment

Docker lifecycle code, CLI selection and preflight, resource validation, no-fallback behavior, timeout cleanup, metadata, and host `.venv` masking command construction are implemented and covered by Docker-free unit tests using controlled runners. The sandbox Dockerfile, build-context exclusions, and opt-in integration tests are present.

The image build, image utility inspection, and real Docker integration suite were not run in this implementation workspace because the Docker daemon prerequisite was unavailable. These daemon-dependent steps remain external verification, not evidence claimed by this document.

### Implemented and Unit-Verified: Policy Engine

Policy loading, precedence, mandatory rules, approval modes, audit ordering, secret redaction, and trace/report aggregation are implemented and covered by unit tests:

```text
tool request -> policy decision -> approval/audit -> environment action
```

Decision records include rule ID, risk level, effect, reason, stable decision ID, and whether approval can override the decision.

### P1: Replay

Build a replay reader for `pico-trace-v1`. The first version should reconstruct model/tool boundaries without re-executing side effects. A later version can compare a new policy or parser against an existing trace.

### P2: Cost-Aware Evaluation

Aggregate `CompletionResult` metadata into benchmark rows: total tokens, cached tokens, model latency, tool latency, estimated cost, and success-per-cost.

## 9. Local Verification

With a globally installed `uv`:

```powershell
uv sync --dev
uv run pytest -q
uv run ruff check pico tests
```

In this workspace, `uv` is also available without modifying the system PATH:

```powershell
.\.tools\uv.exe sync --dev
.\.tools\uv.exe run pico
```

Daemon-independent Task 9 validation uses:

```powershell
& .\.venv\Scripts\python.exe -m pytest tests\test_public_api_contract.py tests\test_pico.py tests\test_docker_integration.py -q -m "not docker_integration"
& .\.venv\Scripts\ruff.exe check pico tests scripts
```

When Docker and `pico-sandbox:local` are available, the opt-in integration suite is:

```powershell
& .\.venv\Scripts\python.exe -m pytest -q -m docker_integration tests\test_docker_integration.py
```
