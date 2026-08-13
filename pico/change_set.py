"""Machine-readable final changes produced by a staged Pico run."""

import re
from dataclasses import dataclass
from pathlib import PurePosixPath


CONTROL_PLANE_NAMES = frozenset({".git", ".pico"})
FILE_KINDS = frozenset({"file", "symlink", "directory"})
CHANGE_OPERATIONS = frozenset({"create", "modify", "delete"})
_WINDOWS_DRIVE_PATTERN = re.compile(r"^[A-Za-z]:")


def normalize_workspace_path(raw_path):
    path = str(raw_path).replace("\\", "/").strip()
    if not path or path.startswith("/") or path.startswith("//"):
        raise ValueError("change path must be workspace-relative")
    if _WINDOWS_DRIVE_PATTERN.match(path):
        raise ValueError("change path must be workspace-relative")
    parts = PurePosixPath(path).parts
    if any(part in {"", ".", ".."} for part in parts):
        raise ValueError("change path must be normalized inside the workspace")
    if parts[0].lower() in CONTROL_PLANE_NAMES:
        raise ValueError("control-plane path cannot enter a ChangeSet")
    return "/".join(parts)


@dataclass(frozen=True)
class FileState:
    path: str
    kind: str
    digest: str | None
    size: int
    mode: int | None = None
    link_target: str | None = None

    def __post_init__(self):
        object.__setattr__(self, "path", normalize_workspace_path(self.path))
        if self.kind not in FILE_KINDS:
            raise ValueError("kind must be file, symlink, or directory")
        if type(self.size) is not int or self.size < 0:
            raise ValueError("size must be a non-negative integer")

    def to_dict(self):
        return {
            "path": self.path,
            "kind": self.kind,
            "digest": self.digest,
            "size": self.size,
            "mode": self.mode,
            "link_target": self.link_target,
        }

    @classmethod
    def from_dict(cls, data):
        return cls(
            path=data["path"],
            kind=data["kind"],
            digest=data.get("digest"),
            size=int(data.get("size", 0)),
            mode=data.get("mode"),
            link_target=data.get("link_target"),
        )


@dataclass(frozen=True)
class ChangeEntry:
    path: str
    operation: str
    before: FileState | None
    after: FileState | None

    def __post_init__(self):
        path = normalize_workspace_path(self.path)
        object.__setattr__(self, "path", path)
        if self.operation not in CHANGE_OPERATIONS:
            raise ValueError("operation must be create, modify, or delete")
        if self.before is not None and self.before.path != path:
            raise ValueError("before path must match change path")
        if self.after is not None and self.after.path != path:
            raise ValueError("after path must match change path")
        valid_shape = {
            "create": self.before is None and self.after is not None,
            "modify": self.before is not None and self.after is not None,
            "delete": self.before is not None and self.after is None,
        }[self.operation]
        if not valid_shape:
            raise ValueError(f"invalid before/after states for {self.operation}")

    def to_dict(self):
        return {
            "path": self.path,
            "operation": self.operation,
            "before": self.before.to_dict() if self.before is not None else None,
            "after": self.after.to_dict() if self.after is not None else None,
        }

    @classmethod
    def from_dict(cls, data):
        return cls(
            path=data["path"],
            operation=data["operation"],
            before=FileState.from_dict(data["before"]) if data.get("before") else None,
            after=FileState.from_dict(data["after"]) if data.get("after") else None,
        )


@dataclass(frozen=True)
class ChangeSet:
    changeset_id: str
    run_id: str
    baseline_id: str
    entries: tuple[ChangeEntry, ...]
    patch_path: str

    def __post_init__(self):
        if not self.changeset_id:
            raise ValueError("changeset_id must not be empty")
        if not self.run_id:
            raise ValueError("run_id must not be empty")
        entries = tuple(self.entries)
        paths = [entry.path for entry in entries]
        if len(paths) != len(set(path.lower() for path in paths)):
            raise ValueError("ChangeSet paths must be unique")
        object.__setattr__(self, "entries", entries)
        object.__setattr__(self, "patch_path", str(self.patch_path))

    def summary(self):
        counts = {"created": 0, "modified": 0, "deleted": 0}
        labels = {"create": "created", "modify": "modified", "delete": "deleted"}
        for entry in self.entries:
            counts[labels[entry.operation]] += 1
        counts["total"] = len(self.entries)
        return counts

    def to_dict(self):
        return {
            "changeset_id": self.changeset_id,
            "run_id": self.run_id,
            "baseline_id": self.baseline_id,
            "entries": [entry.to_dict() for entry in self.entries],
            "patch_path": self.patch_path,
            "summary": self.summary(),
        }

    @classmethod
    def from_dict(cls, data):
        return cls(
            changeset_id=data["changeset_id"],
            run_id=data["run_id"],
            baseline_id=data.get("baseline_id", ""),
            entries=tuple(ChangeEntry.from_dict(value) for value in data.get("entries", ())),
            patch_path=data.get("patch_path", ""),
        )
