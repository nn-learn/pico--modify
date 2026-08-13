"""Transactional staged workspaces and final ChangeSet construction."""

import difflib
import hashlib
import json
import os
import shutil
import stat
import tempfile
from dataclasses import dataclass
from pathlib import Path

from .change_set import ChangeEntry, ChangeSet, FileState
from .run_context import RunContext


MANIFEST_SCHEMA_VERSION = "pico-workspace-manifest-v1"
IGNORED_NAMES = frozenset(
    {
        ".git",
        ".pico",
        ".venv",
        "venv",
        "node_modules",
        "__pycache__",
        ".pytest_cache",
        ".ruff_cache",
        ".mypy_cache",
    }
)
MAX_TEXT_DIFF_BYTES = 1024 * 1024


class WorkspaceStageError(RuntimeError):
    pass


@dataclass(frozen=True)
class WorkspaceManifest:
    root: Path
    entries: tuple[FileState, ...]
    baseline_id: str

    def __post_init__(self):
        object.__setattr__(self, "root", Path(self.root).resolve())
        object.__setattr__(self, "entries", tuple(self.entries))

    def by_path(self):
        return {entry.path: entry for entry in self.entries}

    def to_dict(self):
        return {
            "schema_version": MANIFEST_SCHEMA_VERSION,
            "root": str(self.root),
            "baseline_id": self.baseline_id,
            "entries": [entry.to_dict() for entry in self.entries],
        }

    @classmethod
    def from_dict(cls, data, *, root=None):
        entries = tuple(FileState.from_dict(value) for value in data.get("entries", ()))
        expected_id = str(data.get("baseline_id", ""))
        actual_id = _manifest_id(entries)
        if expected_id != actual_id:
            raise WorkspaceStageError("persisted baseline manifest fingerprint mismatch")
        return cls(
            root=Path(root if root is not None else data["root"]),
            entries=entries,
            baseline_id=actual_id,
        )


@dataclass(frozen=True)
class RunWorkspace:
    context: RunContext
    storage_root: Path
    baseline_root: Path
    execution_root: Path
    baseline_manifest: WorkspaceManifest

    @property
    def run_id(self):
        return self.context.run_id

    @property
    def project_root(self):
        return self.context.project_root

    @property
    def artifact_root(self):
        return self.context.artifact_root

    @property
    def baseline_id(self):
        return self.context.baseline_id


def _digest_file(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return "sha256:" + digest.hexdigest()


def _manifest_id(entries):
    payload = [entry.to_dict() for entry in entries]
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return "sha256:" + hashlib.sha256(canonical).hexdigest()


def _is_reparse_point(file_stat):
    attributes = getattr(file_stat, "st_file_attributes", 0)
    flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    return bool(attributes & flag)


def scan_workspace(root, ignored_names=IGNORED_NAMES):
    root = Path(root).resolve(strict=True)
    if not root.is_dir():
        raise WorkspaceStageError(f"workspace is not a directory: {root}")
    entries = []
    seen_casefolded_paths = set()
    ignored_casefolded_names = {name.casefold() for name in ignored_names}

    def visit(directory):
        try:
            children = sorted(os.scandir(directory), key=lambda item: item.name.casefold())
        except OSError as error:
            raise WorkspaceStageError(f"unable to scan workspace directory: {directory}") from error
        for child in children:
            if child.name.casefold() in ignored_casefolded_names:
                continue
            child_path = Path(child.path)
            relative = child_path.relative_to(root).as_posix()
            folded = relative.casefold()
            if folded in seen_casefolded_paths:
                raise WorkspaceStageError(f"case-insensitive path collision: {relative}")
            seen_casefolded_paths.add(folded)
            try:
                child_stat = child.stat(follow_symlinks=False)
            except OSError as error:
                raise WorkspaceStageError(f"unable to stat workspace path: {relative}") from error

            if child.is_symlink():
                target = os.readlink(child_path)
                digest = "sha256:" + hashlib.sha256(target.encode("utf-8")).hexdigest()
                entries.append(
                    FileState(
                        path=relative,
                        kind="symlink",
                        digest=digest,
                        size=len(target.encode("utf-8")),
                        mode=stat.S_IMODE(child_stat.st_mode),
                        link_target=target,
                    )
                )
                continue
            if _is_reparse_point(child_stat):
                raise WorkspaceStageError(f"unsupported reparse point: {relative}")
            if child.is_dir(follow_symlinks=False):
                visit(child_path)
                continue
            if child.is_file(follow_symlinks=False):
                entries.append(
                    FileState(
                        path=relative,
                        kind="file",
                        digest=_digest_file(child_path),
                        size=child_stat.st_size,
                        mode=stat.S_IMODE(child_stat.st_mode),
                    )
                )
                continue
            raise WorkspaceStageError(f"unsupported workspace path type: {relative}")

    visit(root)
    entries.sort(key=lambda entry: entry.path)
    return WorkspaceManifest(root=root, entries=tuple(entries), baseline_id=_manifest_id(entries))


def _atomic_write_json(path, payload):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        "w",
        encoding="utf-8",
        delete=False,
        dir=str(path.parent),
        prefix=path.name + ".",
        suffix=".tmp",
    ) as handle:
        json.dump(payload, handle, indent=2, sort_keys=True)
        handle.write("\n")
        temporary_path = Path(handle.name)
    temporary_path.replace(path)


def _copy_manifest(source_root, target_root, manifest):
    source_root = Path(source_root)
    target_root = Path(target_root)
    target_root.mkdir(parents=True, exist_ok=False)
    for entry in manifest.entries:
        source = source_root / entry.path
        target = target_root / entry.path
        target.parent.mkdir(parents=True, exist_ok=True)
        if entry.kind == "file":
            shutil.copy2(source, target)
        elif entry.kind == "symlink":
            os.symlink(entry.link_target, target)
        else:
            raise WorkspaceStageError(f"unsupported manifest entry kind: {entry.kind}")


def _read_text_for_diff(path):
    path = Path(path)
    if not path.is_file() or path.stat().st_size > MAX_TEXT_DIFF_BYTES:
        return None
    content = path.read_bytes()
    if b"\x00" in content:
        return None
    try:
        return content.decode("utf-8").splitlines(keepends=True)
    except UnicodeDecodeError:
        return None


def _render_patch(workspace, entries):
    chunks = []
    for entry in entries:
        if entry.operation == "create":
            before_lines = []
            after_lines = _read_text_for_diff(workspace.execution_root / entry.path)
            from_file = "/dev/null"
            to_file = f"b/{entry.path}"
        elif entry.operation == "delete":
            before_lines = _read_text_for_diff(workspace.baseline_root / entry.path)
            after_lines = []
            from_file = f"a/{entry.path}"
            to_file = "/dev/null"
        else:
            before_lines = _read_text_for_diff(workspace.baseline_root / entry.path)
            after_lines = _read_text_for_diff(workspace.execution_root / entry.path)
            from_file = f"a/{entry.path}"
            to_file = f"b/{entry.path}"
        if before_lines is None or after_lines is None:
            chunks.append(
                f"Binary files {from_file} and {to_file} differ "
                f"({entry.operation}, {entry.path})\n"
            )
            continue
        chunks.extend(
            difflib.unified_diff(
                before_lines,
                after_lines,
                fromfile=from_file,
                tofile=to_file,
            )
        )
    return "".join(chunks)


class SnapshotCopyBackend:
    def __init__(self, workspace_home, ignored_names=IGNORED_NAMES):
        self.workspace_home = Path(workspace_home).resolve()
        self.ignored_names = frozenset(ignored_names)

    def stage(self, *, run_id, project_root, artifact_root, policy_fingerprint=""):
        project_root = Path(project_root).resolve(strict=True)
        artifact_root = Path(artifact_root).resolve()
        if not project_root.is_dir() or project_root.parent == project_root:
            raise WorkspaceStageError("project_root must be a non-root directory")
        storage_root = self.workspace_home / str(run_id)
        baseline_root = storage_root / "baseline"
        execution_root = storage_root / "workspace"
        if storage_root.exists():
            raise WorkspaceStageError(f"run workspace already exists: {storage_root}")
        artifact_root.mkdir(parents=True, exist_ok=True)
        storage_root.mkdir(parents=True, exist_ok=False)

        try:
            source_manifest = scan_workspace(project_root, self.ignored_names)
            _copy_manifest(project_root, baseline_root, source_manifest)
            source_after_copy = scan_workspace(project_root, self.ignored_names)
            if source_after_copy.baseline_id != source_manifest.baseline_id:
                raise WorkspaceStageError("project changed while the baseline was being staged")
            baseline_manifest = scan_workspace(baseline_root, self.ignored_names)
            if baseline_manifest.baseline_id != source_manifest.baseline_id:
                raise WorkspaceStageError("baseline copy does not match the project manifest")
            _copy_manifest(baseline_root, execution_root, baseline_manifest)
            execution_manifest = scan_workspace(execution_root, self.ignored_names)
            if execution_manifest.baseline_id != baseline_manifest.baseline_id:
                raise WorkspaceStageError("execution copy does not match the baseline manifest")
        except BaseException:
            self._remove_storage_root(storage_root)
            raise

        context = RunContext(
            run_id=str(run_id),
            project_root=project_root,
            execution_root=execution_root,
            artifact_root=artifact_root,
            workspace_mode="staged",
            workspace_backend="snapshot",
            baseline_id=baseline_manifest.baseline_id,
            policy_fingerprint=str(policy_fingerprint or ""),
        )
        workspace = RunWorkspace(
            context=context,
            storage_root=storage_root,
            baseline_root=baseline_root,
            execution_root=execution_root,
            baseline_manifest=baseline_manifest,
        )
        baseline_payload = baseline_manifest.to_dict()
        baseline_payload["root"] = str(project_root)
        _atomic_write_json(artifact_root / "baseline.json", baseline_payload)
        _atomic_write_json(artifact_root / "run_context.json", context.to_dict())
        return workspace

    def build_changeset(self, workspace):
        current_manifest = scan_workspace(workspace.execution_root, self.ignored_names)
        before_by_path = workspace.baseline_manifest.by_path()
        after_by_path = current_manifest.by_path()
        entries = []
        for path in sorted(set(before_by_path) | set(after_by_path)):
            before = before_by_path.get(path)
            after = after_by_path.get(path)
            if before == after:
                continue
            if before is None:
                operation = "create"
            elif after is None:
                operation = "delete"
            else:
                operation = "modify"
            entries.append(
                ChangeEntry(path=path, operation=operation, before=before, after=after)
            )
        payload = {
            "run_id": workspace.run_id,
            "baseline_id": workspace.baseline_id,
            "entries": [entry.to_dict() for entry in entries],
        }
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        changeset_id = "sha256:" + hashlib.sha256(canonical).hexdigest()
        patch_path = workspace.artifact_root / "patch.diff"
        patch_path.write_text(_render_patch(workspace, entries), encoding="utf-8")
        changeset = ChangeSet(
            changeset_id=changeset_id,
            run_id=workspace.run_id,
            baseline_id=workspace.baseline_id,
            entries=tuple(entries),
            patch_path=str(patch_path),
        )
        _atomic_write_json(workspace.artifact_root / "changeset.json", changeset.to_dict())
        return changeset

    def discard(self, workspace):
        self._remove_storage_root(workspace.storage_root)

    def _remove_storage_root(self, storage_root):
        storage_root = Path(storage_root).resolve()
        try:
            storage_root.relative_to(self.workspace_home)
        except ValueError as error:
            raise WorkspaceStageError("refusing to remove workspace outside workspace_home") from error
        if storage_root == self.workspace_home:
            raise WorkspaceStageError("refusing to remove workspace_home")
        if storage_root.exists():
            shutil.rmtree(storage_root)


def load_run_workspace(run_store, run_id):
    context_data = json.loads(run_store.run_context_path(run_id).read_text(encoding="utf-8"))
    context = RunContext.from_dict(context_data)
    if context.run_id != str(run_id):
        raise WorkspaceStageError("run context id does not match requested run")
    expected_artifact_root = run_store.run_dir(run_id).resolve()
    if context.artifact_root != expected_artifact_root:
        raise WorkspaceStageError("run context artifact root does not match RunStore")
    storage_root = context.execution_root.parent
    baseline_root = storage_root / "baseline"
    baseline_data = json.loads(run_store.baseline_path(run_id).read_text(encoding="utf-8"))
    baseline_manifest = WorkspaceManifest.from_dict(baseline_data, root=baseline_root)
    if baseline_manifest.baseline_id != context.baseline_id:
        raise WorkspaceStageError("run context baseline does not match persisted manifest")
    return RunWorkspace(
        context=context,
        storage_root=storage_root,
        baseline_root=baseline_root,
        execution_root=context.execution_root,
        baseline_manifest=baseline_manifest,
    )


def load_changeset(run_store, run_id):
    payload = json.loads(run_store.changeset_path(run_id).read_text(encoding="utf-8"))
    changeset = ChangeSet.from_dict(payload)
    if changeset.run_id != str(run_id):
        raise WorkspaceStageError("ChangeSet id does not match requested run")
    return changeset
