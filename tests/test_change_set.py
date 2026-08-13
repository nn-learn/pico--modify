from pico.change_set import ChangeEntry, ChangeSet, FileState


def test_change_set_round_trips_machine_readable_contract():
    before = FileState(path="src/app.py", kind="file", digest="sha256:old", size=3, mode=420)
    after = FileState(path="src/app.py", kind="file", digest="sha256:new", size=4, mode=420)
    changeset = ChangeSet(
        changeset_id="changeset_001",
        run_id="run_001",
        baseline_id="sha256:baseline",
        entries=(ChangeEntry(path="src/app.py", operation="modify", before=before, after=after),),
        patch_path="patch.diff",
    )

    restored = ChangeSet.from_dict(changeset.to_dict())

    assert restored == changeset
    assert restored.summary() == {"created": 0, "modified": 1, "deleted": 0, "total": 1}


def test_change_entry_rejects_control_plane_paths():
    try:
        ChangeEntry(
            path=".pico/policy.json",
            operation="modify",
            before=None,
            after=None,
        )
    except ValueError as error:
        assert "control-plane path" in str(error)
    else:
        raise AssertionError("control-plane path was accepted")
