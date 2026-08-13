"""Immutable roots and identities owned by one Pico run."""

from dataclasses import dataclass
from pathlib import Path


WORKSPACE_MODES = frozenset({"auto", "direct", "staged"})
WORKSPACE_BACKENDS = frozenset({"auto", "direct", "snapshot", "git-worktree"})


@dataclass(frozen=True)
class RunContext:
    run_id: str
    project_root: Path
    execution_root: Path
    artifact_root: Path
    workspace_mode: str
    workspace_backend: str
    baseline_id: str
    policy_fingerprint: str

    def __post_init__(self):
        if not str(self.run_id).strip():
            raise ValueError("run_id must not be empty")
        for field_name in ("project_root", "execution_root", "artifact_root"):
            value = Path(getattr(self, field_name))
            if not value.is_absolute():
                raise ValueError(f"{field_name} must be absolute")
            object.__setattr__(self, field_name, value.resolve())
        if self.workspace_mode not in WORKSPACE_MODES:
            raise ValueError("workspace_mode must be auto, direct, or staged")
        if self.workspace_backend not in WORKSPACE_BACKENDS:
            raise ValueError(
                "workspace_backend must be auto, direct, snapshot, or git-worktree"
            )

    def to_dict(self):
        return {
            "run_id": self.run_id,
            "project_root": str(self.project_root),
            "execution_root": str(self.execution_root),
            "artifact_root": str(self.artifact_root),
            "workspace_mode": self.workspace_mode,
            "workspace_backend": self.workspace_backend,
            "baseline_id": self.baseline_id,
            "policy_fingerprint": self.policy_fingerprint,
        }

    @classmethod
    def from_dict(cls, data):
        return cls(
            run_id=str(data["run_id"]),
            project_root=Path(data["project_root"]),
            execution_root=Path(data["execution_root"]),
            artifact_root=Path(data["artifact_root"]),
            workspace_mode=str(data["workspace_mode"]),
            workspace_backend=str(data["workspace_backend"]),
            baseline_id=str(data.get("baseline_id", "")),
            policy_fingerprint=str(data.get("policy_fingerprint", "")),
        )
