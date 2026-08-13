"""Conflict-aware application and rollback of persisted Pico ChangeSets."""

import hashlib
import json
import os
import shutil
import stat
import tempfile
from dataclasses import dataclass
from pathlib import Path

from .change_set import FileState, normalize_workspace_path
from .run_workspace import (
    WorkspaceStageError,
    load_changeset,
    load_run_workspace,
)
from .task_state import TaskState
from .trace_schema import normalize_trace_event
from .workspace import now


@dataclass(frozen=True)
class ApplyResult:
    run_id: str
    status: str
    applied_paths: tuple[str, ...] = ()
    conflicts: tuple[str, ...] = ()
    rollback_errors: tuple[str, ...] = ()

    def to_dict(self):
        return {
            "run_id": self.run_id,
            "status": self.status,
            "applied_paths": list(self.applied_paths),
            "conflicts": list(self.conflicts),
            "rollback_errors": list(self.rollback_errors),
        }


class ApplyConflictError(RuntimeError):
    def __init__(self, conflicts, result=None):
        self.conflicts = tuple(sorted(set(conflicts)))
        self.result = result
        super().__init__("apply conflict: " + ", ".join(self.conflicts))


class ApplyError(RuntimeError):
    def __init__(self, message, result):
        self.result = result
        super().__init__(message)


class VerificationGateError(RuntimeError):
    def __init__(self, run_id, status):
        self.run_id = str(run_id)
        self.status = str(status)
        super().__init__(
            f"verification gate blocked apply for {self.run_id}: {self.status}; "
            "rerun verification or use an explicit force override"
        )


def _digest_file(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return "sha256:" + digest.hexdigest()


def _is_reparse_point(file_stat):
    attributes = getattr(file_stat, "st_file_attributes", 0)
    flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    return bool(attributes & flag)


def _safe_path(root, relative_path):
    root = Path(root).resolve(strict=True)
    relative_path = normalize_workspace_path(relative_path)
    target = root.joinpath(*relative_path.split("/"))
    current = root
    for part in relative_path.split("/")[:-1]:
        current = current / part
        if not current.exists():
            continue
        current_stat = os.lstat(current)
        if stat.S_ISLNK(current_stat.st_mode) or _is_reparse_point(current_stat):
            raise ApplyConflictError((relative_path,))
        if not stat.S_ISDIR(current_stat.st_mode):
            raise ApplyConflictError((relative_path,))
    return target


def _state_at(root, relative_path):
    path = _safe_path(root, relative_path)
    if not os.path.lexists(path):
        return None
    path_stat = os.lstat(path)
    normalized_path = normalize_workspace_path(relative_path)
    if stat.S_ISLNK(path_stat.st_mode):
        target = os.readlink(path)
        digest = "sha256:" + hashlib.sha256(target.encode("utf-8")).hexdigest()
        return FileState(
            path=normalized_path,
            kind="symlink",
            digest=digest,
            size=len(target.encode("utf-8")),
            mode=stat.S_IMODE(path_stat.st_mode),
            link_target=target,
        )
    if _is_reparse_point(path_stat):
        raise ApplyConflictError((normalized_path,))
    if not stat.S_ISREG(path_stat.st_mode):
        raise ApplyConflictError((normalized_path,))
    return FileState(
        path=normalized_path,
        kind="file",
        digest=_digest_file(path),
        size=path_stat.st_size,
        mode=stat.S_IMODE(path_stat.st_mode),
    )


def _copy_state(source, target, state):
    target.parent.mkdir(parents=True, exist_ok=True)
    if state.kind == "file":
        shutil.copy2(source, target)
    elif state.kind == "symlink":
        os.symlink(state.link_target, target)
    else:
        raise OSError(f"unsupported apply entry kind: {state.kind}")


def _replace_from_source(source, target, state):
    target.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        dir=str(target.parent),
        prefix=f".{target.name}.pico-",
        suffix=".tmp",
    )
    os.close(descriptor)
    temporary = Path(temporary_name)
    temporary.unlink()
    try:
        _copy_state(source, temporary, state)
        if state.kind == "file":
            with temporary.open("r+b") as handle:
                os.fsync(handle.fileno())
        os.replace(temporary, target)
    finally:
        if os.path.lexists(temporary):
            temporary.unlink()


class ApplyService:
    def __init__(self, run_store, *, before_action=None, event_sink=None):
        self.run_store = run_store
        self.before_action = before_action
        self.event_sink = event_sink
        self._journal_sequence = 0
        self._active_run_id = ""

    def load(self, run_id):
        return load_run_workspace(self.run_store, run_id), load_changeset(
            self.run_store, run_id
        )

    def apply_run(self, run_id, *, force=False):
        self.validate_verification_gate(run_id, force=force)
        workspace, changeset = self.load(run_id)
        return self.apply(workspace, changeset)

    def validate_verification_gate(self, run_id, *, force=False):
        verification = self.run_store.load_verification(run_id)
        status = (
            str(verification.get("status", "not_run"))
            if verification is not None
            else "not_run"
        )
        if status != "passed" and not force:
            raise VerificationGateError(run_id, status)
        return status

    def apply(self, workspace, changeset):
        self._active_run_id = workspace.run_id
        self._validate_identity(workspace, changeset)
        conflicts = self._collect_conflicts(workspace, changeset)
        if conflicts:
            result = ApplyResult(
                workspace.run_id,
                "apply_conflict",
                conflicts=tuple(conflicts),
            )
            self._emit("apply_failed", {"reason": "conflict", **result.to_dict()})
            self._persist_result(result)
            raise ApplyConflictError(conflicts, result=result)

        journal_path = self.run_store.apply_journal_path(workspace.run_id)
        if journal_path.exists() and journal_path.stat().st_size:
            raise ApplyError(
                "apply journal already exists; refusing to replay this run",
                ApplyResult(workspace.run_id, "apply_failed"),
            )
        backup_root = self.run_store.run_dir(workspace.run_id) / "apply-backup"
        if backup_root.exists():
            raise ApplyError(
                "apply backup already exists; refusing to overwrite recovery data",
                ApplyResult(workspace.run_id, "apply_failed"),
            )
        backup_root.mkdir(parents=True, exist_ok=False)

        ordered_entries = sorted(
            changeset.entries,
            key=lambda entry: (entry.operation == "delete", entry.path),
        )
        plan = {
            "run_id": workspace.run_id,
            "changeset_id": changeset.changeset_id,
            "baseline_id": changeset.baseline_id,
            "created_at": now(),
            "entries": [
                {
                    "path": entry.path,
                    "operation": entry.operation,
                    "backup": entry.path if entry.before is not None else None,
                }
                for entry in ordered_entries
            ],
        }
        self.run_store.write_apply_plan(workspace.run_id, plan)
        try:
            for entry in ordered_entries:
                if entry.before is None:
                    continue
                source = _safe_path(workspace.project_root, entry.path)
                backup = _safe_path(backup_root, entry.path)
                _copy_state(source, backup, entry.before)
        except BaseException as error:
            shutil.rmtree(backup_root, ignore_errors=True)
            result = ApplyResult(workspace.run_id, "apply_failed")
            self._emit(
                "apply_failed",
                {"failure_type": type(error).__name__, **result.to_dict()},
            )
            self._persist_result(result)
            raise ApplyError(str(error), result) from error

        self._append_journal(workspace.run_id, "apply_started", changeset_id=changeset.changeset_id)
        self._emit("apply_started", {"changeset_id": changeset.changeset_id})

        applied = []
        try:
            for index, entry in enumerate(ordered_entries):
                current = _state_at(workspace.project_root, entry.path)
                if current != entry.before:
                    raise ApplyConflictError((entry.path,))
                staged = _state_at(workspace.execution_root, entry.path)
                if staged != entry.after:
                    raise ApplyConflictError((entry.path,))
                if self.before_action is not None:
                    self.before_action(entry, index)
                target = _safe_path(workspace.project_root, entry.path)
                if entry.operation in {"create", "modify"}:
                    source = _safe_path(workspace.execution_root, entry.path)
                    _replace_from_source(source, target, entry.after)
                else:
                    target.unlink()
                applied.append(entry)
                self._append_journal(
                    workspace.run_id,
                    "apply_action_completed",
                    path=entry.path,
                    operation=entry.operation,
                )
                self._emit(
                    "apply_action_completed",
                    {"path": entry.path, "operation": entry.operation},
                )
            final_conflicts = [
                entry.path
                for entry in ordered_entries
                if _state_at(workspace.project_root, entry.path) != entry.after
            ]
            if final_conflicts:
                raise ApplyConflictError(final_conflicts)
        except BaseException as error:
            rollback_errors = self._rollback(workspace, applied, backup_root)
            status = "rollback_failed" if rollback_errors else "rolled_back"
            result = ApplyResult(
                run_id=workspace.run_id,
                status=status,
                applied_paths=tuple(entry.path for entry in applied),
                conflicts=getattr(error, "conflicts", ()),
                rollback_errors=tuple(rollback_errors),
            )
            self._append_journal(
                workspace.run_id,
                "apply_failed",
                failure_type=type(error).__name__,
                rollback_status=status,
            )
            self._emit("apply_failed", result.to_dict())
            self._persist_result(result)
            raise ApplyError(str(error), result) from error

        result = ApplyResult(
            run_id=workspace.run_id,
            status="applied",
            applied_paths=tuple(entry.path for entry in ordered_entries),
        )
        self._append_journal(workspace.run_id, "apply_completed")
        self._emit("apply_completed", result.to_dict())
        self._persist_result(result)
        return result

    def discard_run(self, run_id):
        self._active_run_id = str(run_id)
        workspace, _ = self.load(run_id)
        workspace_home = workspace.storage_root.parent
        from .run_workspace import SnapshotCopyBackend

        SnapshotCopyBackend(workspace_home).discard(workspace)
        result = ApplyResult(run_id=str(run_id), status="discarded")
        self._emit("run_cleanup_completed", result.to_dict())
        self._persist_result(result)
        return result

    def _validate_identity(self, workspace, changeset):
        if workspace.run_id != changeset.run_id:
            raise WorkspaceStageError("workspace and ChangeSet run ids differ")
        if workspace.baseline_id != changeset.baseline_id:
            raise WorkspaceStageError("workspace and ChangeSet baselines differ")
        if workspace.artifact_root != self.run_store.run_dir(workspace.run_id).resolve():
            raise WorkspaceStageError("workspace artifact root is outside this RunStore")

    def _collect_conflicts(self, workspace, changeset):
        conflicts = []
        for entry in changeset.entries:
            try:
                current = _state_at(workspace.project_root, entry.path)
                staged = _state_at(workspace.execution_root, entry.path)
            except ApplyConflictError:
                conflicts.append(entry.path)
                continue
            if current != entry.before or staged != entry.after:
                conflicts.append(entry.path)
        return sorted(set(conflicts))

    def _rollback(self, workspace, applied, backup_root):
        errors = []
        self._append_journal(workspace.run_id, "rollback_started")
        self._emit("rollback_started", {"paths": [entry.path for entry in applied]})
        for entry in reversed(applied):
            try:
                target = _safe_path(workspace.project_root, entry.path)
                if entry.before is None:
                    if os.path.lexists(target):
                        target.unlink()
                else:
                    backup = _safe_path(backup_root, entry.path)
                    _replace_from_source(backup, target, entry.before)
                self._append_journal(
                    workspace.run_id,
                    "rollback_action_completed",
                    path=entry.path,
                    operation=entry.operation,
                )
            except BaseException as error:
                errors.append(f"{entry.path}: {type(error).__name__}: {error}")
        self._append_journal(
            workspace.run_id,
            "rollback_completed",
            succeeded=not errors,
            errors=errors,
        )
        self._emit("rollback_completed", {"succeeded": not errors, "errors": errors})
        return errors

    def _append_journal(self, run_id, event, **payload):
        self._journal_sequence += 1
        record = {
            "sequence": self._journal_sequence,
            "event": event,
            "created_at": now(),
            **payload,
        }
        path = self.run_store.apply_journal_path(run_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, sort_keys=True, ensure_ascii=True))
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())

    def _emit(self, event, payload):
        if self.event_sink is not None:
            self.event_sink(event, payload)
            return
        run_id = str(payload.get("run_id") or self._active_run_id)
        task_path = self.run_store.task_state_path(run_id)
        if not run_id or not task_path.exists():
            return
        task_state = TaskState.from_dict(
            json.loads(task_path.read_text(encoding="utf-8"))
        )
        trace = self.run_store.load_trace(task_state.run_id)
        sequence = max((int(item.get("sequence", 0)) for item in trace), default=0) + 1
        normalized = normalize_trace_event(
            event=event,
            payload=payload,
            run_id=task_state.run_id,
            task_id=task_state.task_id,
            sequence=sequence,
        )
        self.run_store.append_trace(task_state, normalized)

    def _persist_result(self, result):
        payload = result.to_dict()
        self.run_store.write_apply_result(result.run_id, payload)
        task_path = self.run_store.task_state_path(result.run_id)
        if not task_path.exists():
            return
        task_state = TaskState.from_dict(
            json.loads(task_path.read_text(encoding="utf-8"))
        )
        task_state.apply_status = result.status
        task_state.phase = result.status
        self.run_store.write_task_state(task_state)
        report_path = self.run_store.report_path(result.run_id)
        if report_path.exists():
            report = json.loads(report_path.read_text(encoding="utf-8"))
            report["apply"] = payload
            self.run_store.write_report(task_state, report)
