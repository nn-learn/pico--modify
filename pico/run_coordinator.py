"""Top-level run orchestration and staged workspace activation."""

import time
from pathlib import Path

from .context_manager import ContextManager
from .docker_environment import DockerEnvironment
from .environment import LocalEnvironment
from .run_workspace import SnapshotCopyBackend, WorkspaceStageError
from .task_state import STATUS_FAILED
from .tool_executor import ToolExecutor
from .verification import load_verification_contract
from .verification_controller import VerificationController
from .workspace import WorkspaceContext


class RunCoordinator:
    def __init__(self, agent, loop_factory=None):
        self.agent = agent
        self.loop_factory = loop_factory

    def run(self, user_message):
        if self.loop_factory is None:
            from .agent_loop import AgentLoop

            loop_factory = AgentLoop
        else:
            loop_factory = self.loop_factory
        if self._resolved_workspace_mode() == "direct":
            result = None
            try:
                result = loop_factory(self.agent).run(user_message)
                return result
            finally:
                close = getattr(getattr(self.agent, "environment", None), "close", None)
                if close is not None:
                    cleanup = close()
                    task_state = getattr(self.agent, "current_task_state", None)
                    if cleanup is not None and task_state is not None:
                        self.agent.current_container_cleanup = cleanup
                        self.agent.emit_trace(
                            task_state,
                            "run_cleanup_completed",
                            cleanup.to_dict(),
                        )
                        self.agent.run_store.write_report(
                            task_state,
                            self.agent.redact_artifact(
                                self.agent.build_report(task_state)
                            ),
                        )
                task_state = getattr(self.agent, "current_task_state", None)
                if task_state is not None:
                    self._write_html_report(task_state)
        return self._run_staged(loop_factory, user_message)

    def _resolved_workspace_mode(self):
        workspace_mode = getattr(self.agent, "workspace_mode", "direct")
        if workspace_mode == "auto":
            return "direct" if getattr(self.agent, "read_only", False) else "staged"
        return workspace_mode

    def _backend(self):
        backend_name = self.agent.workspace_backend
        if backend_name in {"auto", "snapshot"}:
            return SnapshotCopyBackend(self.agent.project_root / ".pico" / "workspaces")
        raise WorkspaceStageError(
            "git-worktree backend is not available yet; use workspace_backend=snapshot"
        )

    def _run_staged(self, loop_factory, user_message):
        agent = self.agent
        loop = loop_factory(agent)
        task_state, run_started_at = loop.initialize_task(user_message)
        loop.emit_run_started(task_state, user_message)
        environment_type = agent.environment.describe().get("type", "local")
        verification_contract = load_verification_contract(
            agent.project_root,
            agent.verification_file,
            max_repair_rounds=agent.max_repair_rounds,
            environment_type=environment_type,
        )
        agent.current_verification_contract = verification_contract
        task_state.max_repair_rounds = verification_contract.max_repair_rounds
        agent.run_store.write_task_state(task_state)
        agent.run_store.write_verification_contract(
            task_state.run_id,
            verification_contract,
        )
        backend = self._backend()
        agent.emit_trace(
            task_state,
            "workspace_stage_started",
            {
                "workspace_mode": "staged",
                "workspace_backend": "snapshot",
                "project_root": str(agent.project_root),
            },
        )
        started_at = time.monotonic()
        try:
            policy = agent.policy_engine.describe()
            run_workspace = backend.stage(
                run_id=task_state.run_id,
                project_root=agent.project_root,
                artifact_root=agent.run_store.run_dir(task_state.run_id),
                policy_fingerprint=policy.get("project_policy_fingerprint", ""),
            )
        except BaseException as error:
            task_state.workspace_status = "stage_failed"
            task_state.stop("workspace_stage_failed", status=STATUS_FAILED)
            agent.run_store.write_task_state(task_state)
            agent.emit_trace(
                task_state,
                "workspace_stage_failed",
                {
                    "failure_type": type(error).__name__,
                    "message": agent.redact_text(str(error)),
                    "duration_ms": int((time.monotonic() - started_at) * 1000),
                },
            )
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

        agent.current_run_workspace = run_workspace
        agent.current_run_context = run_workspace.context
        task_state.workspace_status = "staged"
        agent.run_store.write_task_state(task_state)
        agent.emit_trace(
            task_state,
            "workspace_staged",
            {
                "workspace_mode": "staged",
                "workspace_backend": "snapshot",
                "baseline_id": run_workspace.baseline_id,
                "execution_root": str(run_workspace.execution_root),
                "duration_ms": int((time.monotonic() - started_at) * 1000),
            },
        )

        original_state = self._activate_execution_root(run_workspace.execution_root)

        def build_final_changeset(state):
            changeset = backend.build_changeset(run_workspace)
            agent.current_changeset = changeset
            state.changeset_id = changeset.changeset_id
            state.phase = "changes_ready"
            agent.run_store.write_task_state(state)
            agent.emit_trace(
                state,
                "changeset_created",
                {
                    "changeset_id": changeset.changeset_id,
                    "baseline_id": changeset.baseline_id,
                    "summary": changeset.summary(),
                    "patch_path": str(agent.run_store.patch_path(state.run_id)),
                },
            )
            return changeset

        def finalize_staged_run(state):
            changeset = build_final_changeset(state)
            controller = VerificationController(agent, verification_contract)
            verification = controller.verify(
                state,
                changeset,
                repair_round=state.repair_round,
            )
            while (
                verification.status == "failed"
                and state.repair_round < state.max_repair_rounds
            ):
                state.repair_round += 1
                state.phase = "repairing"
                agent.run_store.write_task_state(state)
                pass_id = f"repair-{state.repair_round}"
                failure_summary = agent.redact_text(verification.failure_summary())
                agent.emit_trace(
                    state,
                    "repair_started",
                    {
                        "pass_id": pass_id,
                        "repair_round": state.repair_round,
                        "failure_summary": failure_summary,
                    },
                )
                repair_prompt = (
                    "Runtime verification failed. Repair the staged workspace without "
                    "changing the verification contract.\n\n"
                    f"Original request:\n{state.user_request}\n\n"
                    f"Current ChangeSet summary:\n{changeset.summary()}\n\n"
                    f"Verifier failure summary:\n{failure_summary}"
                )
                repair_answer = loop.run(
                    repair_prompt,
                    task_state=state,
                    run_started_at=run_started_at,
                    emit_run_started=False,
                    finalize=False,
                    pass_kind="repair",
                    pass_id=pass_id,
                )
                agent.emit_trace(
                    state,
                    "repair_completed",
                    {
                        "pass_id": pass_id,
                        "repair_round": state.repair_round,
                        "final_answer": agent.redact_text(repair_answer),
                    },
                )
                changeset = build_final_changeset(state)
                verification = controller.verify(
                    state,
                    changeset,
                    repair_round=state.repair_round,
                )

            if verification.status == "passed":
                state.phase = "ready_for_review"
            else:
                state.phase = "review_blocked"
            agent.run_store.write_task_state(state)
            if verification.status == "passed" and agent.apply_changes == "auto":
                agent.apply_current_changes()
            close = getattr(agent.environment, "close", None)
            if close is not None:
                cleanup = close()
                if cleanup is not None:
                    agent.current_container_cleanup = cleanup
                    agent.emit_trace(
                        state,
                        "run_cleanup_completed",
                        cleanup.to_dict(),
                    )

        try:
            return loop.run(
                user_message,
                task_state=task_state,
                run_started_at=run_started_at,
                emit_run_started=False,
                before_finish=finalize_staged_run,
            )
        finally:
            close = getattr(agent.environment, "close", None)
            if close is not None:
                close()
            if getattr(agent, "current_task_state", None) is not None:
                self._write_html_report(agent.current_task_state)
            self._restore_execution_root(original_state)

    def _write_html_report(self, task_state):
        report_path = self.agent.run_store.report_path(task_state.run_id)
        if not report_path.is_file():
            return None
        from .report_html import write_report_html

        return write_report_html(
            self.agent.run_store,
            task_state.run_id,
            secret_env_names=self.agent.secret_env_names,
        )

    def _activate_execution_root(self, execution_root):
        agent = self.agent
        original_state = {
            "root": agent.root,
            "workspace": agent.workspace,
            "environment": agent.environment,
            "tools": agent.tools,
            "tool_executor": agent.tool_executor,
            "prefix_state": agent.prefix_state,
            "prefix": agent.prefix,
            "context_manager": agent.context_manager,
        }
        agent.root = Path(execution_root).resolve(strict=True)
        agent.workspace = WorkspaceContext.build(
            agent.root,
            repo_root_override=agent.root,
        )
        original_environment = original_state["environment"]
        if isinstance(original_environment, DockerEnvironment):
            def event_sink(event, payload):
                agent.emit_trace(agent.current_task_state, event, payload)

            agent.environment = DockerEnvironment(
                root=agent.root,
                config=original_environment.config,
                path_resolver=agent.path,
                shell_env_provider=agent.shell_env,
                execution_mode=agent.execution_mode,
                run_id=agent.current_task_state.run_id,
                cache_mode=agent.cache_mode,
                event_sink=event_sink,
            )
            agent.environment.preflight()
        elif isinstance(original_environment, LocalEnvironment):
            agent.environment = LocalEnvironment(
                root=agent.root,
                path_resolver=agent.path,
                shell_env_provider=agent.shell_env,
            )
        else:
            raise WorkspaceStageError(
                "staged workspace mode supports local and docker environments only"
            )
        agent.tools = agent._apply_tool_allowlist(agent.build_tools())
        agent.tool_executor = ToolExecutor(agent, request_id_factory=agent.request_id_factory)
        agent.prefix_state = agent.build_prefix()
        agent.prefix = agent.prefix_state.text
        agent.context_manager = ContextManager(agent)
        return original_state

    def _restore_execution_root(self, original_state):
        agent = self.agent
        for field, value in original_state.items():
            setattr(agent, field, value)
