import json

import pytest

from pico.apply_service import (
    ApplyConflictError,
    ApplyError,
    ApplyService,
    VerificationGateError,
)
from pico.cli import main
from pico.run_store import RunStore
from pico.run_workspace import SnapshotCopyBackend


def build_changeset(tmp_path, run_id="run_apply"):
    project_root = tmp_path / "project"
    project_root.mkdir()
    (project_root / "modify.txt").write_text("old\n", encoding="utf-8")
    (project_root / "delete.txt").write_text("delete\n", encoding="utf-8")
    run_store = RunStore(project_root / ".pico" / "runs")
    backend = SnapshotCopyBackend(project_root / ".pico" / "workspaces")
    workspace = backend.stage(
        run_id=run_id,
        project_root=project_root,
        artifact_root=run_store.run_dir(run_id),
        policy_fingerprint="policy",
    )
    (workspace.execution_root / "modify.txt").write_text("new\n", encoding="utf-8")
    (workspace.execution_root / "delete.txt").unlink()
    (workspace.execution_root / "create.txt").write_text("create\n", encoding="utf-8")
    changeset = backend.build_changeset(workspace)
    return project_root, run_store, workspace, changeset


def test_apply_service_applies_create_modify_delete_with_journal(tmp_path):
    project_root, run_store, workspace, changeset = build_changeset(tmp_path)
    service = ApplyService(run_store)

    result = service.apply(workspace, changeset)

    assert result.status == "applied"
    assert (project_root / "modify.txt").read_text(encoding="utf-8") == "new\n"
    assert not (project_root / "delete.txt").exists()
    assert (project_root / "create.txt").read_text(encoding="utf-8") == "create\n"
    journal = [
        json.loads(line)
        for line in run_store.apply_journal_path(workspace.run_id).read_text(encoding="utf-8").splitlines()
    ]
    assert journal[0]["event"] == "apply_started"
    assert journal[-1]["event"] == "apply_completed"
    assert {event.get("path") for event in journal if event["event"] == "apply_action_completed"} == {
        "create.txt",
        "delete.txt",
        "modify.txt",
    }


def test_apply_service_detects_same_path_concurrent_change_before_writing(tmp_path):
    project_root, run_store, workspace, changeset = build_changeset(tmp_path)
    (project_root / "modify.txt").write_text("user edit\n", encoding="utf-8")

    with pytest.raises(ApplyConflictError) as captured:
        ApplyService(run_store).apply(workspace, changeset)

    assert captured.value.conflicts == ("modify.txt",)
    assert (project_root / "modify.txt").read_text(encoding="utf-8") == "user edit\n"
    assert not (project_root / "create.txt").exists()
    assert (project_root / "delete.txt").exists()


def test_apply_service_rolls_back_prior_actions_when_later_action_fails(tmp_path):
    project_root, run_store, workspace, changeset = build_changeset(tmp_path)

    def fail_second_action(entry, index):
        if index == 1:
            raise OSError("injected failure")

    with pytest.raises(ApplyError) as captured:
        ApplyService(run_store, before_action=fail_second_action).apply(workspace, changeset)

    assert captured.value.result.status == "rolled_back"
    assert (project_root / "modify.txt").read_text(encoding="utf-8") == "old\n"
    assert (project_root / "delete.txt").read_text(encoding="utf-8") == "delete\n"
    assert not (project_root / "create.txt").exists()
    journal_text = run_store.apply_journal_path(workspace.run_id).read_text(encoding="utf-8")
    assert '"event": "rollback_completed"' in journal_text


def test_apply_service_restores_modified_file_during_rollback(tmp_path):
    project_root = tmp_path / "project"
    project_root.mkdir()
    (project_root / "a.txt").write_text("a-old\n", encoding="utf-8")
    (project_root / "b.txt").write_text("b-old\n", encoding="utf-8")
    run_store = RunStore(project_root / ".pico" / "runs")
    backend = SnapshotCopyBackend(project_root / ".pico" / "workspaces")
    workspace = backend.stage(
        run_id="run_rollback_modify",
        project_root=project_root,
        artifact_root=run_store.run_dir("run_rollback_modify"),
        policy_fingerprint="policy",
    )
    (workspace.execution_root / "a.txt").write_text("a-new\n", encoding="utf-8")
    (workspace.execution_root / "b.txt").write_text("b-new\n", encoding="utf-8")
    changeset = backend.build_changeset(workspace)

    def fail_second_action(entry, index):
        if index == 1:
            raise OSError("injected failure")

    with pytest.raises(ApplyError) as captured:
        ApplyService(run_store, before_action=fail_second_action).apply(workspace, changeset)

    assert captured.value.result.status == "rolled_back"
    assert (project_root / "a.txt").read_text(encoding="utf-8") == "a-old\n"
    assert (project_root / "b.txt").read_text(encoding="utf-8") == "b-old\n"


def test_apply_service_rejects_execution_workspace_tampering_after_changeset(tmp_path):
    project_root, run_store, workspace, changeset = build_changeset(tmp_path)
    (workspace.execution_root / "modify.txt").write_text("tampered\n", encoding="utf-8")

    with pytest.raises(ApplyConflictError) as captured:
        ApplyService(run_store).apply(workspace, changeset)

    assert captured.value.conflicts == ("modify.txt",)
    assert (project_root / "modify.txt").read_text(encoding="utf-8") == "old\n"


def test_cli_apply_loads_persisted_run_without_model_initialization(tmp_path, capsys):
    project_root, _, workspace, _ = build_changeset(tmp_path, run_id="run_cli")

    exit_code = main(
        ["apply", workspace.run_id, "--cwd", str(project_root), "--force"]
    )

    assert exit_code == 0
    assert (project_root / "modify.txt").read_text(encoding="utf-8") == "new\n"
    assert "applied" in capsys.readouterr().out.lower()


def test_persisted_apply_requires_passed_verification_or_force(tmp_path):
    project_root, run_store, workspace, _ = build_changeset(
        tmp_path,
        run_id="run_verification_gate",
    )

    with pytest.raises(VerificationGateError, match="not_run"):
        ApplyService(run_store).apply_run(workspace.run_id)

    assert (project_root / "modify.txt").read_text(encoding="utf-8") == "old\n"
