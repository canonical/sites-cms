import json
import subprocess

import pytest
from django.db import connection

from blog.models import BlogPage, Category, Tag
from tools.wordpress_migration import cli
from tools.wordpress_migration import verify as verify_module
from tools.wordpress_migration.load import load
from tools.wordpress_migration.tests.conftest import wp_post
from tools.wordpress_migration.verify import (
    Verifier,
    consumer_mapping,
    write_export,
)

MAAS_ONLY = {
    "references": [
        {"kind": "tag", "id": 1304, "slug": "maas", "status": "active"}
    ]
}


def run(snapshot, store):
    return load(snapshot, store, connection)


def verify(snapshot, store, inventory=None, against=None):
    return Verifier(snapshot, store).run(inventory, against)


def problems(report, severity="blocker"):
    return {
        (i["kind"], i["id"], i["check"])
        for i in report.items
        if i["severity"] == severity
    }


def page(store, wp_id):
    return BlogPage.objects.get(pk=store.get("post", wp_id).target_pk)


def test_a_clean_sample_passes_and_ignores_posts_outside_it(snapshots, store):
    run(
        snapshots.build([wp_post(1), wp_post(2), wp_post(3, "pending")]), store
    )
    sample = snapshots.build(
        [wp_post(1), wp_post(3, "pending")], mode="sample"
    )
    run(sample, store)
    report = verify(sample, store, MAAS_ONLY)
    assert report.blockers == []
    assert all(item["id"] != 2 for item in report.items)


def test_swapped_placements_fail_even_with_equal_totals(snapshots, store):
    snapshot = snapshots.build(
        [wp_post(1, categories=[4877]), wp_post(2, categories=[4878])]
    )
    run(snapshot, store)
    ubuntu = Category.objects.get(slug="ubuntu-tech-blog")
    canonical = Category.objects.get(slug="canonical-blog")
    for wp_id, wrong in ((1, canonical), (2, ubuntu)):
        # As if the loader had written the wrong placement.
        revision_object = page(store, wp_id).get_latest_revision_as_object()
        revision_object.categories = [wrong]
        revision = revision_object.save_revision()
        revision.publish()
        record = store.get("post", wp_id)
        record.imported_revision_id = revision.pk
        store.save(record)
    report = verify(snapshot, store, MAAS_ONLY)
    assert problems(report) == {("post", 1, "content"), ("post", 2, "content")}
    reasons = " ".join(i["reason"] for i in report.blockers)
    assert "expected ['ubuntu-tech-blog']" in reasons


def test_a_visibility_leak_cannot_be_waived(snapshots, store):
    snapshot = snapshots.build([wp_post(1, password="x")])
    run(snapshot, store)
    held = page(store, 1)
    held.save_revision().publish()
    report = verify(snapshot, store, MAAS_ONLY)
    report.apply_exceptions({"post:1": {"owner": "web", "reason": "ok"}})
    assert ("post", 1, "visibility") in problems(report)


def test_an_editor_may_publish_a_post_held_for_review(snapshots, store):
    snapshot = snapshots.build([wp_post(1, title={"raw": ""})])
    run(snapshot, store)
    held = page(store, 1).get_latest_revision_as_object()
    held.title = "Fixed by an editor"
    held.save_revision().publish()
    assert verify(snapshot, store, MAAS_ONLY).blockers == []


def test_documented_exceptions_downgrade_other_blockers(snapshots, store):
    snapshot = snapshots.build([wp_post(1)])
    run(snapshot, store)
    page(store, 1).delete()
    report = verify(snapshot, store, MAAS_ONLY)
    assert ("post", 1, "target") in problems(report)
    exception = {"owner": "editorial", "disposition": "deleted on purpose"}
    report.apply_exceptions({"post:1": exception})
    assert report.blockers == []


def test_full_comparison_reports_deletions_without_applying_them(
    snapshots, store, wordpress, client
):
    snapshot = snapshots.build([wp_post(1), wp_post(2)])
    run(snapshot, store)
    wordpress.add(wp_post(1), wp_post(3))
    report = verify(snapshot, store, MAAS_ONLY, against=client)
    assert ("post", 2, "wordpress") in problems(report, "warning")
    assert ("post", 3, "wordpress") in problems(report)
    assert page(store, 2).live


def test_live_comparison_needs_a_full_snapshot(snapshots, store, client):
    sample = snapshots.build([wp_post(1)], mode="sample")
    run(sample, store)
    with pytest.raises(ValueError, match="full snapshot"):
        verify(sample, store, MAAS_ONLY, against=client)


def test_consumer_inventory(snapshots, store):
    # Occupy low CMS numbers so the MAAS tag cannot be number 1304.
    Tag.objects.bulk_create(Tag(name=f"t{i}", slug=f"t{i}") for i in range(3))
    snapshot = snapshots.build([wp_post(1, tags=[1304])], mode="sample")
    run(snapshot, store)
    inventory = {
        "references": [
            {"kind": "tag", "id": 1304, "slug": "maas", "status": "active"},
            {"kind": "tag", "id": 10, "slug": "k8s", "status": "active"},
            {"kind": "tag", "id": 4905, "slug": "staging", "status": "active"},
            {
                "kind": "tag",
                "id": 3599,
                "slug": "",
                "status": "obsolete",
                "note": "deleted",
            },
            {
                "kind": "tag",
                "id": 1479,
                "slug": "",
                "status": "wrong_kind",
                "note": "a group",
            },
            {
                "kind": "user",
                "id": 217,
                "slug": "canonical",
                "status": "active",
            },
        ]
    }
    report = verify(snapshot, store, inventory)
    maas = Tag.objects.get(slug="maas")
    assert store.get("tag", 1304).target_pk == maas.pk != 1304
    assert problems(report) == {
        ("tag", 10, "inventory"),
        ("tag", 4905, "inventory"),
    }
    info = {
        i["id"]: i["reason"]
        for i in report.items
        if i["check"] == "inventory" and i["severity"] == "info"
    }
    assert info[3599].startswith("known obsolete")
    assert info[1479].startswith("known wrong_kind")
    assert info[217].startswith("untested")
    assert not Tag.objects.filter(slug__in=["", "k8s"]).exists()


def test_verify_exits_non_zero_on_blockers(snapshots, store, tmp_path):
    snapshot = snapshots.build([wp_post(1)])
    run(snapshot, store)
    page(store, 1).delete()
    inventory = tmp_path / "inventory.json"
    inventory.write_text(json.dumps(MAAS_ONLY))
    args = ["verify", "--snapshot", str(snapshot.path)]
    assert cli.main([*args, "--inventory", str(inventory)]) == 1


def test_operator_export_is_readable_with_standard_tools(
    snapshots, store, tmp_path
):
    snapshot = snapshots.build(
        [wp_post(1), wp_post(2, "pending"), wp_post(3, "retired")]
    )
    run(snapshot, store)
    page(store, 1).delete()
    report = verify(snapshot, store, MAAS_ONLY)
    folder = write_export(store, report, tmp_path / "exports")

    subprocess.run(
        ["sha256sum", "--quiet", "-c", "SHA256SUMS"], cwd=folder, check=True
    )
    index = json.loads((folder / "index.json").read_text())
    by_key = {(e["kind"], e["wp_id"]): e for e in index}
    assert by_key[("post", 2)]["reason"] == "status pending is not imported"
    assert by_key[("post", 1)]["target_exists_at_verification"] is False
    retired = json.loads((folder / by_key[("post", 3)]["file"]).read_text())
    assert retired["payload"]["event_start"] == "2016-05-01"
    meta = json.loads((folder / "export.json").read_text())
    assert meta["counts"]["post"] == 3 and meta["snapshot"] == snapshot.id


def test_an_interrupted_export_leaves_the_previous_one(
    snapshots, store, tmp_path, monkeypatch
):
    snapshot = snapshots.build([wp_post(1)])
    run(snapshot, store)
    exports = tmp_path / "exports"
    first = write_export(store, verify(snapshot, store), exports)

    def interrupted(folder, meta):
        raise KeyboardInterrupt

    monkeypatch.setattr(verify_module, "check_export", interrupted)
    later = verify(snapshot, store)
    later.verified_at = later.verified_at.replace(year=2030)
    with pytest.raises(KeyboardInterrupt):
        write_export(store, later, exports)
    complete = [p for p in exports.iterdir() if not p.name.startswith(".")]
    assert complete == [first]
    assert json.loads((first / "export.json").read_text())["counts"]


def test_consumer_mapping_resolves_legacy_ids_alone(
    snapshots, store, tmp_path
):
    Tag.objects.bulk_create(Tag(name=f"t{i}", slug=f"t{i}") for i in range(3))
    posts = [wp_post(1, tags=[1304]), wp_post(2, tags=[10]), wp_post(3)]
    snapshot = snapshots.build(posts)
    run(snapshot, store)
    mapping = consumer_mapping(store, "staging", verify(snapshot, store))
    text = json.dumps(mapping)
    for private in ("jane.doe@canonical.com", "payload", "password"):
        assert private not in text
    path = tmp_path / "mapping.json"
    path.write_text(text)

    # A consumer with only the mapping and CMS access:
    entries = json.loads(path.read_text())["references"]
    maas = next(e for e in entries if (e["kind"], e["wp_id"]) == ("tag", 1304))
    assert maas["slug"] == "maas" and maas["cms_id"] != 1304
    found = BlogPage.objects.live().filter(tag_links__tag_id=maas["cms_id"])
    assert list(found) == [page(store, 1)]


def test_a_degraded_archived_post_blocks_sign_off(snapshots, store):
    post = wp_post(1)
    del post["group"], post["topic"]
    snapshot = snapshots.build([post])
    run(snapshot, store)
    assert ("post", 1, "source") in problems(
        verify(snapshot, store, MAAS_ONLY)
    )
