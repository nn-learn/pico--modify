import json

from pico.run_workspace import SnapshotCopyBackend


def test_snapshot_backend_stages_project_without_control_plane(tmp_path):
    project_root = tmp_path / "project"
    artifact_root = project_root / ".pico" / "runs" / "run_001"
    workspace_home = project_root / ".pico" / "workspaces"
    (project_root / "src").mkdir(parents=True)
    (project_root / "src" / "app.py").write_text("print('old')\n", encoding="utf-8")
    (project_root / ".GIT").mkdir()
    (project_root / ".GIT" / "config").write_text("secret", encoding="utf-8")
    (project_root / ".pico" / "policy.json").parent.mkdir(parents=True, exist_ok=True)
    (project_root / ".pico" / "policy.json").write_text("{}", encoding="utf-8")

    workspace = SnapshotCopyBackend(workspace_home).stage(
        run_id="run_001",
        project_root=project_root,
        artifact_root=artifact_root,
        policy_fingerprint="policy-fingerprint",
    )

    assert (workspace.execution_root / "src" / "app.py").read_text(encoding="utf-8") == "print('old')\n"
    assert not (workspace.execution_root / ".git").exists()
    assert not (workspace.execution_root / ".GIT").exists()
    assert not (workspace.execution_root / ".pico").exists()
    assert workspace.baseline_root.is_dir()
    baseline = json.loads((artifact_root / "baseline.json").read_text(encoding="utf-8"))
    assert baseline["baseline_id"] == workspace.baseline_id
    assert [entry["path"] for entry in baseline["entries"]] == ["src/app.py"]


def test_snapshot_backend_builds_final_changeset_without_touching_project(tmp_path):
    project_root = tmp_path / "project"
    artifact_root = project_root / ".pico" / "runs" / "run_002"
    workspace_home = project_root / ".pico" / "workspaces"
    project_root.mkdir()
    (project_root / "keep.txt").write_text("before\n", encoding="utf-8")
    (project_root / "delete.txt").write_text("delete\n", encoding="utf-8")
    backend = SnapshotCopyBackend(workspace_home)
    workspace = backend.stage(
        run_id="run_002",
        project_root=project_root,
        artifact_root=artifact_root,
        policy_fingerprint="policy-fingerprint",
    )

    (workspace.execution_root / "keep.txt").write_text("after\n", encoding="utf-8")
    (workspace.execution_root / "delete.txt").unlink()
    (workspace.execution_root / "created.txt").write_text("created\n", encoding="utf-8")
    changeset = backend.build_changeset(workspace)

    assert (project_root / "keep.txt").read_text(encoding="utf-8") == "before\n"
    assert (project_root / "delete.txt").exists()
    assert not (project_root / "created.txt").exists()
    assert [(entry.path, entry.operation) for entry in changeset.entries] == [
        ("created.txt", "create"),
        ("delete.txt", "delete"),
        ("keep.txt", "modify"),
    ]
    assert (artifact_root / "changeset.json").is_file()
    patch = (artifact_root / "patch.diff").read_text(encoding="utf-8")
    assert "+after" in patch
    assert "-before" in patch


def test_snapshot_backend_discard_is_idempotent(tmp_path):
    project_root = tmp_path / "project"
    project_root.mkdir()
    (project_root / "README.md").write_text("demo\n", encoding="utf-8")
    backend = SnapshotCopyBackend(project_root / ".pico" / "workspaces")
    workspace = backend.stage(
        run_id="run_003",
        project_root=project_root,
        artifact_root=project_root / ".pico" / "runs" / "run_003",
        policy_fingerprint="policy-fingerprint",
    )

    backend.discard(workspace)
    backend.discard(workspace)

    assert not workspace.storage_root.exists()
