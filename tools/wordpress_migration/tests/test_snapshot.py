import json

import pytest

from tools.wordpress_migration.snapshot import (
    SnapshotError,
    SnapshotWriter,
    digest,
    latest_snapshot,
    open_snapshot,
    redact,
)
from tools.wordpress_migration.tests.conftest import wp_post


def test_passwords_become_a_protection_flag():
    post = redact(wp_post(1, password="hunter2"))
    assert "password" not in post
    assert post["password_protected"] is True
    assert redact(wp_post(2))["password_protected"] is False


def test_digest_ignores_key_order():
    assert digest({"a": 1, "b": [1, 2]}) == digest({"b": [1, 2], "a": 1})


def test_a_snapshot_is_visible_only_once_complete(snapshots):
    snapshot = snapshots.build([wp_post(1), wp_post(2)])
    assert snapshot.post_ids == [1, 2]
    assert latest_snapshot(snapshots.root) == snapshot.path
    assert not (snapshots.root / ".staging").exists()


def test_an_interrupted_fetch_cannot_be_loaded(tmp_path):
    writer = SnapshotWriter(tmp_path)
    writer.write_json("posts/1.json", wp_post(1))
    with pytest.raises(SnapshotError, match="incomplete"):
        open_snapshot(writer.staging)
    with pytest.raises(SnapshotError, match="No completed"):
        latest_snapshot(tmp_path)


@pytest.mark.parametrize(
    "damage",
    [
        lambda path: (path / "posts/1.json").write_text("{}"),
        lambda path: (path / "posts/1.json").unlink(),
        lambda path: (path / "posts/9.json").write_text("{}"),
        lambda path: (path / "manifest.json").write_text("{not json"),
    ],
    ids=["changed", "missing", "unexpected", "corrupt-manifest"],
)
def test_damaged_snapshots_are_rejected(snapshots, damage):
    snapshot = snapshots.build([wp_post(1)])
    damage(snapshot.path)
    with pytest.raises(SnapshotError):
        open_snapshot(snapshot.path)


def test_a_completed_snapshot_is_never_replaced(snapshots):
    snapshot = snapshots.build([wp_post(1)])
    writer = SnapshotWriter(snapshots.root)
    with pytest.raises(SnapshotError, match="already exists"):
        writer.finalize(
            json.loads((snapshot.path / "manifest.json").read_text()),
            snapshot.id,
        )


def test_resume_reuses_only_verified_files(tmp_path):
    writer = SnapshotWriter(tmp_path)
    target = writer.path("files/media/5/a.png")
    target.parent.mkdir(parents=True)
    target.write_bytes(b"good")
    from tools.wordpress_migration.snapshot import file_sha256

    writer.record_file(
        "media:5:v1", "files/media/5/a.png", file_sha256(target)
    )
    writer._lock.close()

    resumed = SnapshotWriter(tmp_path)
    assert resumed.reuse("media:5:v1", "files/media/5/a.png")
    target.write_bytes(b"half")
    assert not resumed.reuse("media:5:v1", "files/media/5/a.png")
    assert not resumed.reuse("media:5:v2", "files/media/5/a.png")


def test_only_one_fetch_at_a_time(tmp_path):
    first = SnapshotWriter(tmp_path)
    assert first.staging.exists()
    with pytest.raises(SnapshotError, match="Another fetch"):
        SnapshotWriter(tmp_path)


def test_a_snapshot_without_groups_is_rejected(snapshots):
    from tools.wordpress_migration.tests.conftest import terms

    source = terms()
    del source["groups"]
    with pytest.raises(SnapshotError, match="groups.json is missing"):
        snapshots.build([wp_post(1)], source)
