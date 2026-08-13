"""Agent control loop extracted from the runtime facade."""

import asyncio
import time

from .checkpoint import CHECKPOINT_NONE_STATUS, CHECKPOINT_PARTIAL_STALE_STATUS, CHECKPOINT_WORKSPACE_MISMATCH_STATUS
from .model_protocol import normalize_completion
from .task_state import (
    STATUS_FAILED,
    STATUS_STOPPED,
    STOP_REASON_TOOL_CANCELLED,
    STOP_REASON_TOOL_FAILED,
    TaskState,
)
from .workspace import clip, now


def _interrupted_tool_environment(agent, exc):
    execution_metadata = getattr(exc, "docker_execution_metadata", None)
    if isinstance(execution_metadata, dict):
        environment = dict(execution_metadata)
    else:
        describe = getattr(agent.environment, "describe", lambda: {})
        described = describe()
        environment = dict(described) if isinstance(described, dict) else {}
    container_name = getattr(exc, "docker_container_name", None)
    cleanup = getattr(exc, "docker_cleanup", None)
    cleanup_succeeded = getattr(exc, "docker_cleanup_succeeded", None)
    if container_name is not None:
        environment["container_name"] = str(container_name)
    if isinstance(cleanup, dict):
        environment["cleanup"] = dict(cleanup)
    if type(cleanup_succeeded) is bool:
        environment["cleanup_succeeded"] = cleanup_succeeded
    return environment


class AgentLoop:
    def __init__(self, agent):
        self.agent = agent

    def initialize_task(self, user_message):
        agent = self.agent
        run_started_at = time.monotonic()
        persisted_user_message = agent.redact_text(user_message)
        agent.memory.set_task_summary(persisted_user_message)
        agent.record({"role": "user", "content": user_message, "created_at": now()})

        task_state = TaskState.create(
            run_id=agent.new_run_id(),
            task_id=agent.new_task_id(),
            user_request=persisted_user_message,
        )
        task_state.resume_status = agent.resume_state.get("status", CHECKPOINT_NONE_STATUS)
        task_state.max_repair_rounds = agent.max_repair_rounds
        agent.current_task_state = task_state
        agent.current_run_dir = agent.run_store.start_run(task_state)
        environment = getattr(agent, "environment", None)
        if hasattr(environment, "run_id"):
            environment.run_id = task_state.run_id
        if hasattr(environment, "event_sink"):
            environment.event_sink = (
                lambda event, payload: agent.emit_trace(task_state, event, payload)
            )
        return task_state, run_started_at

    def emit_run_started(self, task_state, user_message):
        agent = self.agent
        agent.emit_trace(
            task_state,
            "run_started",
            {
                "task_id": task_state.task_id,
                "user_request": clip(user_message, 300),
                "runtime_safety": agent.runtime_safety_metadata(),
            },
        )

    def run(
        self,
        user_message,
        *,
        task_state=None,
        run_started_at=None,
        emit_run_started=True,
        before_finish=None,
        finalize=True,
        pass_kind="initial",
        pass_id=None,
    ):
        agent = self.agent
        if task_state is None:
            task_state, run_started_at = self.initialize_task(user_message)
        elif run_started_at is None:
            run_started_at = time.monotonic()
        if emit_run_started:
            self.emit_run_started(task_state, user_message)
        pass_id = pass_id or f"{pass_kind}-{task_state.repair_round}"

        tool_steps = 0
        attempts = 0
        max_attempts = max(agent.max_steps * 3, agent.max_steps + 4)

        # 这是 agent 的主循环，可以按“感知 -> 决策 -> 行动 -> 记录”来理解：
        # 1. 感知：重新组 prompt，把当前状态整理给模型看
        # 2. 决策：让模型返回一个工具调用，或一个最终答案
        # 3. 行动：如果是工具调用，就执行工具
        # 4. 记录：把结果写回 history / task_state / trace / memory
        # 然后进入下一轮，直到停机条件满足
        while tool_steps < agent.max_steps and attempts < max_attempts:
            attempts += 1
            task_state.record_attempt()
            agent.run_store.write_task_state(task_state)
            prompt_started_at = time.monotonic()
            prompt, prompt_metadata = agent._build_prompt_and_metadata(user_message)
            agent.emit_trace(
                task_state,
                "prompt_built",
                {
                    "prompt_metadata": prompt_metadata,
                    "duration_ms": int((time.monotonic() - prompt_started_at) * 1000),
                },
            )
            if prompt_metadata.get("resume_status") == CHECKPOINT_PARTIAL_STALE_STATUS:
                checkpoint = agent.create_checkpoint(task_state, user_message, trigger="freshness_mismatch")
                agent.run_store.write_task_state(task_state)
                agent.emit_trace(
                    task_state,
                    "checkpoint_created",
                    {
                        "checkpoint_id": checkpoint["checkpoint_id"],
                        "trigger": "freshness_mismatch",
                    },
                )
            elif prompt_metadata.get("resume_status") == CHECKPOINT_WORKSPACE_MISMATCH_STATUS:
                agent.emit_trace(
                    task_state,
                    "runtime_identity_mismatch",
                    {
                        "fields": list(prompt_metadata.get("runtime_identity_mismatch_fields", [])),
                    },
                )
                checkpoint = agent.create_checkpoint(task_state, user_message, trigger="workspace_mismatch")
                agent.run_store.write_task_state(task_state)
                agent.emit_trace(
                    task_state,
                    "checkpoint_created",
                    {
                        "checkpoint_id": checkpoint["checkpoint_id"],
                        "trigger": "workspace_mismatch",
                    },
                )
            if prompt_metadata.get("budget_reductions"):
                checkpoint = agent.create_checkpoint(task_state, user_message, trigger="context_reduction")
                agent.run_store.write_task_state(task_state)
                agent.emit_trace(
                    task_state,
                    "checkpoint_created",
                    {
                        "checkpoint_id": checkpoint["checkpoint_id"],
                        "trigger": "context_reduction",
                    },
                )
            agent.emit_trace(
                task_state,
                "model_requested",
                {
                    "attempts": task_state.attempts,
                    "tool_steps": task_state.tool_steps,
                    "prompt_cache_key": prompt_metadata.get("prompt_cache_key"),
                    "pass_id": pass_id,
                    "pass_kind": pass_kind,
                },
            )
            prompt_cache_key = None
            prompt_cache_retention = None
            if getattr(agent.model_client, "supports_prompt_cache", False):
                # 只有后端明确支持时，才把稳定前缀的 hash 作为 cache key 发出去。
                prompt_cache_key = prompt_metadata.get("prompt_cache_key")
                prompt_cache_retention = "in_memory"
            model_started_at = time.monotonic()
            completion_value = agent.model_client.complete(
                prompt,
                agent.max_new_tokens,
                prompt_cache_key=prompt_cache_key,
                prompt_cache_retention=prompt_cache_retention,
            )
            model_duration_ms = int((time.monotonic() - model_started_at) * 1000)
            completion = normalize_completion(
                completion_value,
                metadata=getattr(agent.model_client, "last_completion_metadata", {}) or {},
                latency_ms=model_duration_ms,
            )
            raw = completion.text
            completion_metadata = completion.to_metadata()
            if completion_metadata:
                # 把后端返回的 usage/cache 统计并回 prompt_metadata，
                # 方便统一写入 report 和 trace。
                prompt_metadata.update(completion_metadata)
            agent.last_completion_metadata = completion_metadata
            agent.last_prompt_metadata = prompt_metadata
            agent.emit_trace(
                task_state,
                "model_completed",
                {
                    "completion_metadata": completion_metadata,
                    "duration_ms": completion.latency_ms,
                },
            )
            parse_started_at = time.monotonic()
            kind, payload = agent.parse(raw)
            agent.emit_trace(
                task_state,
                "model_parsed",
                {
                    "kind": kind,
                    "completion_metadata": completion_metadata,
                    "duration_ms": int((time.monotonic() - parse_started_at) * 1000),
                },
            )

            if kind == "tool":
                tool_steps += 1
                name = payload.get("name", "")
                args = payload.get("args", {})
                task_state.record_tool(name)
                tool_started_at = time.monotonic()

                def audit_sink(event, payload):
                    agent.emit_trace(task_state, event, payload)

                try:
                    tool_result = agent.execute_tool(name, args, audit_sink=audit_sink)
                except BaseException as exc:
                    cancelled = isinstance(exc, (asyncio.CancelledError, KeyboardInterrupt))
                    tool_status = "cancelled" if cancelled else "failed"
                    tool_error_code = "tool_cancelled" if cancelled else "tool_failed"
                    stop_reason = (
                        STOP_REASON_TOOL_CANCELLED
                        if cancelled
                        else STOP_REASON_TOOL_FAILED
                    )
                    task_state.stop(
                        stop_reason,
                        status=STATUS_STOPPED if cancelled else STATUS_FAILED,
                    )
                    agent.run_store.write_task_state(task_state)
                    agent.emit_trace(
                        task_state,
                        "tool_executed",
                        {
                            "name": name,
                            "args": args,
                            "result": "",
                            "duration_ms": int((time.monotonic() - tool_started_at) * 1000),
                            "tool_status": tool_status,
                            "tool_error_code": tool_error_code,
                            "execution_attempted": True,
                            "failure_type": type(exc).__name__,
                            "environment": _interrupted_tool_environment(agent, exc),
                            "timed_out": False,
                        },
                    )
                    if before_finish is not None:
                        before_finish(task_state)
                    if finalize:
                        agent.emit_trace(
                            task_state,
                            "run_finished",
                            {
                                "status": task_state.status,
                                "stop_reason": task_state.stop_reason,
                                "final_answer": task_state.final_answer,
                                "run_duration_ms": int((time.monotonic() - run_started_at) * 1000),
                            },
                        )
                        agent.run_store.write_report(
                            task_state,
                            agent.redact_artifact(agent.build_report(task_state)),
                        )
                    raise
                result = tool_result.content
                agent.record(
                    {
                        "role": "tool",
                        "name": name,
                        "args": args,
                        "content": result,
                        "created_at": now(),
                    }
                )
                agent.run_store.write_task_state(task_state)
                agent.emit_trace(
                    task_state,
                    "tool_executed",
                    {
                        "name": name,
                        "args": args,
                        "result": clip(result, 500),
                        "duration_ms": int((time.monotonic() - tool_started_at) * 1000),
                        **dict(tool_result.metadata or {}),
                    },
                )
                checkpoint = agent.create_checkpoint(task_state, user_message, trigger="tool_executed")
                agent.run_store.write_task_state(task_state)
                agent.emit_trace(
                    task_state,
                    "checkpoint_created",
                    {
                        "checkpoint_id": checkpoint["checkpoint_id"],
                        "trigger": "tool_executed",
                    },
                )
                continue

            if kind == "retry":
                agent.record({"role": "assistant", "content": payload, "created_at": now()})
                agent.run_store.write_task_state(task_state)
                continue

            final = (payload or raw).strip()
            persisted_final = agent.redact_text(final)
            agent.record({"role": "assistant", "content": final, "created_at": now()})
            task_state.finish_success(persisted_final)
            agent.promote_durable_memory(user_message, final)
            checkpoint = agent.create_checkpoint(task_state, user_message, trigger="run_finished")
            agent.run_store.write_task_state(task_state)
            agent.emit_trace(
                task_state,
                "checkpoint_created",
                {
                    "checkpoint_id": checkpoint["checkpoint_id"],
                    "trigger": "run_finished",
                },
            )
            if before_finish is not None:
                before_finish(task_state)
            final = task_state.final_answer or final
            if finalize:
                agent.emit_trace(
                    task_state,
                    "run_finished",
                    {
                        "status": task_state.status,
                        "stop_reason": task_state.stop_reason,
                        "final_answer": final,
                        "run_duration_ms": int((time.monotonic() - run_started_at) * 1000),
                    },
                )
                agent.run_store.write_report(task_state, agent.redact_artifact(agent.build_report(task_state)))
            return final

        if attempts >= max_attempts and tool_steps < agent.max_steps:
            final = "Stopped after too many malformed model responses without a valid tool call or final answer."
            task_state.stop_retry_limit(final)
        else:
            final = "Stopped after reaching the step limit without a final answer."
            task_state.stop_step_limit(final)
        agent.record({"role": "assistant", "content": final, "created_at": now()})
        agent.promote_durable_memory(user_message, final)
        agent.run_store.write_task_state(task_state)
        checkpoint = agent.create_checkpoint(task_state, user_message, trigger=task_state.stop_reason or "run_stopped")
        agent.emit_trace(
            task_state,
            "checkpoint_created",
            {
                "checkpoint_id": checkpoint["checkpoint_id"],
                "trigger": task_state.stop_reason or "run_stopped",
            },
        )
        if before_finish is not None:
            before_finish(task_state)
        final = task_state.final_answer or final
        if finalize:
            agent.emit_trace(
                task_state,
                "run_finished",
                {
                    "status": task_state.status,
                    "stop_reason": task_state.stop_reason,
                    "final_answer": final,
                    "run_duration_ms": int((time.monotonic() - run_started_at) * 1000),
                },
            )
            agent.run_store.write_report(task_state, agent.redact_artifact(agent.build_report(task_state)))
        return final
