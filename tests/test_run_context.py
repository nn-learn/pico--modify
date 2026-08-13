from pathlib import Path

import pytest

from pico.run_context import RunContext


def test_run_context_keeps_control_execution_and_artifact_roots_separate(tmp_path):
    project_root = tmp_path / "project"
    execution_root = tmp_path / "staged"
    artifact_root = project_root / ".pico" / "runs" / "run_001"
    for path in (project_root, execution_root, artifact_root):
        path.mkdir(parents=True, exist_ok=True)

    context = RunContext(
        run_id="run_001",
        project_root=project_root,
        execution_root=execution_root,
        artifact_root=artifact_root,
        workspace_mode="staged",
        workspace_backend="snapshot",
        baseline_id="sha256:baseline",
        policy_fingerprint="sha256:policy",
    )

    assert context.project_root == project_root.resolve()
    assert context.execution_root == execution_root.resolve()
    assert context.artifact_root == artifact_root.resolve()
    assert context.to_dict()["workspace_mode"] == "staged"


def test_run_context_rejects_relative_roots():
    with pytest.raises(ValueError, match="project_root must be absolute"):
        RunContext(
            run_id="run_001",
            project_root=Path("project"),
            execution_root=Path("staged"),
            artifact_root=Path("artifacts"),
            workspace_mode="direct",
            workspace_backend="direct",
            baseline_id="",
            policy_fingerprint="",
        )
