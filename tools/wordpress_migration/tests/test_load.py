from datetime import UTC, datetime
from unittest import mock
from urllib.parse import quote

import psycopg
import pytest
from django.contrib.auth import get_user_model
from django.core.files.storage import default_storage
from django.core.management import call_command
from django.db import connection
from wagtail.models import Revision

from assets.models import CmsDocument, CmsImage
from blog.models import Author, BlogPage, Category, Group, Tag
from tools.wordpress_migration import load as load_module
from tools.wordpress_migration.load import load
from tools.wordpress_migration.store import LOCK_KEY, Store, StoreError
from tools.wordpress_migration.tests.conftest import (
    UPLOADS,
    png_bytes,
    terms,
    wp_post,
)

RACK = f"{UPLOADS}/2024/01/rack.png"


def run(snapshot, store, **kwargs):
    return load(snapshot, store, connection, **kwargs)


def page(store, wp_id):
    return BlogPage.objects.get(pk=store.get("post", wp_id).target_pk)


def latest(store, wp_id):
    return page(store, wp_id).get_latest_revision_as_object()


def items(report, kind="post"):
    return {
        (i["id"], i["outcome"]): i["reason"]
        for i in report.items
        if i["kind"] == kind
    }


# Categories, groups and tags -----------------------------------------------


def test_only_placement_categories_are_imported(snapshots, store):
    run(snapshots.build([]), store)
    assert set(Category.objects.values_list("slug", flat=True)) == {
        "ubuntu-tech-blog",
        "canonical-blog",
        "cn-blog",
        "jp-blog",
        "announcements",
    }
    webinars = store.get("category", 1187)
    assert (webinars.outcome, webinars.reason) == (
        "raw_only",
        "not a placement category",
    )
    assert (
        webinars.target_pk is None and webinars.payload["slug"] == "webinars"
    )


def test_a_placement_number_with_another_slug_is_not_used(snapshots, store):
    source = terms()
    source["categories"][0]["slug"] = "ubuntu-blog-renamed"
    report = run(snapshots.build([wp_post(1)], source), store)
    assert store.get("category", 4877).outcome == "failed"
    assert not Category.objects.filter(slug="ubuntu-blog-renamed").exists()
    assert "placement category 4877 unresolved" in items(report)[(1, "held")]


def test_a_seeded_category_is_matched_not_duplicated(snapshots, store):
    seeded = Category.objects.create(
        name="Ubuntu tech blog", slug="ubuntu-tech-blog"
    )
    run(snapshots.build([]), store)
    assert store.get("category", 4877).target_pk == seeded.pk
    assert Category.objects.filter(slug="ubuntu-tech-blog").count() == 1


def test_a_seeded_term_with_other_content_is_not_overwritten(snapshots, store):
    Tag.objects.create(name="Metal", slug="maas")
    run(snapshots.build([]), store)
    record = store.get("tag", 1304)
    assert record.outcome == "conflicted" and record.target_pk is None
    assert Tag.objects.get(slug="maas").name == "Metal"


def test_topics_and_old_categories_stay_in_the_archive(snapshots, store):
    source = {
        **terms(),
        "topics": [{"id": 1477, "name": "Cloud", "slug": "c"}],
    }
    run(snapshots.build([wp_post(1, categories=[4877, 1187])], source), store)
    assert store.get("topic", 1477).outcome == "raw_only"
    assert store.get("post", 1).payload["categories"] == [4877, 1187]
    assert [c.slug for c in latest(store, 1).categories.all()] == [
        "ubuntu-tech-blog"
    ]


def test_groups_keep_slugs_and_nesting(snapshots, store):
    source = terms()
    source["groups"] += [
        {"id": 50, "name": "Networking", "slug": "networking", "parent": 0},
        {"id": 51, "name": "Networking", "slug": "networking-2", "parent": 0},
    ]
    run(snapshots.build([], source), store)
    kubeflow = Group.objects.get(slug="kubeflow")
    assert kubeflow.parent.slug == "ai"
    assert set(
        Group.objects.filter(name="Networking").values_list("slug", flat=True)
    ) == {"networking", "networking-2"}


def test_broken_parent_chains_are_reported_and_others_load(snapshots, store):
    source = terms()
    source["groups"] += [
        {"id": 60, "name": "Orphan", "slug": "orphan", "parent": 9999},
        {"id": 61, "name": "Loop A", "slug": "loop-a", "parent": 62},
        {"id": 62, "name": "Loop B", "slug": "loop-b", "parent": 61},
    ]
    run(snapshots.build([], source), store)
    assert Group.objects.get(slug="orphan").parent is None
    assert store.get("group", 60).outstanding == [
        "parent group 9999 is missing"
    ]
    for wp_id in (61, 62):
        assert "loop" in store.get("group", wp_id).outstanding[0]
    assert Group.objects.get(slug="loop-a").parent is None
    assert Group.objects.get(slug="kubeflow").parent.slug == "ai"


def test_repeat_term_loads_change_nothing(snapshots, store):
    run(snapshots.build([]), store)
    count = Group.objects.count() + Tag.objects.count()
    report = run(snapshots.build([]), store)
    assert Group.objects.count() + Tag.objects.count() == count
    for kind in ("tag", "group"):
        assert set(report.counts[kind]) == {"unchanged"}


# Media and authors ----------------------------------------------------------


def test_one_image_serves_every_post_with_its_own_alt_text(
    snapshots, store, rack_png
):
    posts = [
        wp_post(
            1,
            featured_media=500,
            content={
                "rendered": f'<img class="wp-image-500" src="{RACK}" alt="">'
            },
        ),
        wp_post(
            2,
            content={
                "rendered": f'<figure><img class="wp-image-500 size-full" '
                f'src="{RACK}" alt="Racks"><figcaption>Caption</figcaption>'
                "</figure>"
            },
        ),
    ]
    run(snapshots.build(posts, media_files={500: rack_png}), store)
    image = CmsImage.objects.get()
    assert image.description == "A rack of servers"
    assert latest(store, 1).featured_image == image
    first = latest(store, 1).body[0].value.source
    second = latest(store, 2).body[0].value.source
    assert f'id="{image.pk}"' in first and 'alt=""' in first
    assert 'alt="Racks"' in second and "<p>Caption</p>" in second


def test_a_document_link_points_at_the_cms_copy(snapshots, store):
    body = f'<p><a href="{UPLOADS}/2024/01/paper.pdf">Read</a></p>'
    posts = [wp_post(1, content={"rendered": body})]
    run(snapshots.build(posts, media_files={501: b"%PDF-1.4"}), store)
    document = CmsDocument.objects.get()
    assert document.file.url in latest(store, 1).body[0].value.source


def test_a_missing_file_leaves_the_image_unset_and_retries(
    snapshots, store, rack_png
):
    post = wp_post(1, featured_media=500)
    missing = [{"kind": "media", "id": 500, "url": RACK, "reason": "HTTP 404"}]
    report = run(snapshots.build([post], missing_files=missing), store)
    assert latest(store, 1).featured_image is None
    assert "featured image 500 unresolved" in items(report)[(1, "outstanding")]
    assert store.get("media", 500).outstanding == [
        "file unavailable: HTTP 404"
    ]

    run(snapshots.build([post], media_files={500: rack_png}), store)
    assert latest(store, 1).featured_image == CmsImage.objects.get()
    assert store.get("post", 1).is_applied


def test_a_crash_between_storage_and_commit_leaves_no_duplicate(
    snapshots, store, rack_png, monkeypatch
):
    snapshot = snapshots.build(
        [wp_post(1, featured_media=500)], media_files={500: rack_png}
    )
    original = CmsImage.save
    calls = []

    def crash_once(self, *args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("database went away")
        return original(self, *args, **kwargs)

    monkeypatch.setattr(CmsImage, "save", crash_once)
    run(snapshot, store)
    assert store.get("media", 500).outcome == "failed"
    run(snapshot, store)
    image = CmsImage.objects.get()
    stored = default_storage.listdir("original_images")[1]
    assert [name for name in stored if name.startswith("wp-500-")] == [
        image.file.name.split("/")[-1]
    ]


def test_bylines_only_for_authors_of_imported_posts(snapshots, store):
    run(snapshots.build([wp_post(1)]), store)
    author = Author.objects.get()
    assert (author.slug, author.job_title, author.photo) == (
        "jane-doe",
        "Product manager",
        None,
    )
    assert store.get("user", 217).outcome == "raw_only"


def test_bylines_link_accounts_and_stay_distinct(snapshots, store):
    user = get_user_model().objects.create(
        username="jane", email="jane.doe@canonical.com"
    )
    source = terms()
    source["users"].append({**source["users"][1], "id": 301, "slug": "jane2"})
    run(snapshots.build([wp_post(1), wp_post(2, author=301)], source), store)
    authors = Author.objects.all()
    assert sorted(a.slug for a in authors) == ["jane-doe", "jane2"]
    assert {a.user for a in authors} == {user}
    assert page(store, 1).owner == user


def test_an_unrelated_byline_slug_is_not_taken_over(snapshots, store):
    Author.objects.create(name="Someone else", slug="jane-doe")
    run(snapshots.build([wp_post(1)]), store)
    assert latest(store, 1).author.slug == "wp-300"


def test_authors_found_in_a_later_load_are_added(snapshots, store):
    run(snapshots.build([wp_post(1)]), store)
    run(snapshots.build([wp_post(1), wp_post(2, author=217)]), store)
    assert latest(store, 2).author.slug == "canonical"


def test_author_photo_goes_to_the_image_library(snapshots, store):
    snapshot = snapshots.build(
        [wp_post(1)],
        sections={
            "author_photos": {300: ("files/authors/300/photo", png_bytes())}
        },
    )
    run(snapshot, store)
    assert Author.objects.get().photo.title == "Photo of Jane Doe"


# Posts ---------------------------------------------------------------------


def test_announcements_do_not_make_a_post_featured(snapshots, store):
    posts = [
        wp_post(1, categories=[4878, 4881, 1187]),
        wp_post(2, sticky=True),
    ]
    run(snapshots.build(posts), store)
    first = latest(store, 1)
    assert sorted(c.slug for c in first.categories.all()) == [
        "announcements",
        "canonical-blog",
    ]
    assert not first.featured and latest(store, 2).featured


def test_backdated_published_post_keeps_its_dates(snapshots, store):
    run(snapshots.build([wp_post(1)]), store)
    post = page(store, 1)
    assert post.live
    assert post.publish_date == datetime(2021, 3, 3, 10, tzinfo=UTC)
    assert post.first_published_at == datetime(2021, 3, 3, 10, tzinfo=UTC)
    assert post.last_published_at == datetime(2023, 5, 5, 10, tzinfo=UTC)
    assert post.excerpt == "Hello world"
    assert post.seo_title == "Post 1 - Ubuntu"


def test_scheduled_post_goes_live_at_its_time(snapshots, store):
    future = wp_post(1, status="future", date_gmt="2030-01-01T00:00:00")
    run(snapshots.build([future]), store)
    post = page(store, 1)
    assert not post.live
    revision = post.revisions.get()
    assert revision.approved_go_live_at == datetime(2030, 1, 1, tzinfo=UTC)
    later = datetime(2030, 1, 2, tzinfo=UTC)
    with mock.patch("django.utils.timezone.now", return_value=later):
        call_command("publish_scheduled", verbosity=0)
    assert page(store, 1).live


@pytest.mark.parametrize("status", ["pending", "trash", "fwpzapped"])
def test_raw_only_statuses_create_no_page(snapshots, store, status):
    run(snapshots.build([wp_post(1, status=status)]), store)
    record = store.get("post", 1)
    assert record.target_pk is None
    assert record.reason == f"status {status} is not imported"
    assert not BlogPage.objects.exists()


def test_unknown_status_is_raw_only_and_reported(snapshots, store):
    report = run(snapshots.build([wp_post(1, status="archived")]), store)
    assert store.get("post", 1).outcome == "raw_only"
    assert "unknown status archived" in items(report)[(1, "warning")]


def test_pending_post_later_published_is_imported(snapshots, store):
    run(snapshots.build([wp_post(1, "pending")]), store)
    published = wp_post(1, modified_gmt="2026-11-29T00:00:00", slug="hello")
    run(snapshots.build([published]), store)
    assert page(store, 1).live


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("%e4%b8%ad%e6%96%87", "中文"),
        ("%E6%97%A5%E6%9C%AC", "日本"),
        ("ubuntu-24-04", "ubuntu-24-04"),
        ("中文-2", "中文-2"),
    ],
)
def test_valid_slugs_are_kept(snapshots, store, source, expected):
    report = run(snapshots.build([wp_post(1, slug=source)]), store)
    post = page(store, 1)
    assert post.slug == expected
    assert quote(post.slug).lower() == source.lower() or source == expected
    assert report.slug_changes == []


@pytest.mark.parametrize(
    "source",
    ["%e4%b8", "%25e4%25b8%25ad", "a/b", "x" * 300],
    ids=["malformed", "double-encoded", "slash", "overlong"],
)
def test_unusable_slugs_fall_back(snapshots, store, source):
    report = run(snapshots.build([wp_post(7, slug=source)]), store)
    assert page(store, 7).slug == "wp-7"
    assert report.slug_changes[0]["new_slug"] == "wp-7"


def test_draft_without_slug_uses_its_title_and_duplicates_fall_back(
    snapshots, store
):
    drafts = [wp_post(i, "draft-without-slug") for i in (1, 2, 3)]
    report = run(snapshots.build(drafts), store)
    assert [latest(store, i).slug for i in (1, 2, 3)] == [
        "ubuntu-on-big-iron",
        "wp-2",
        "wp-3",
    ]
    duplicates = [
        i for i in report.items if "possible duplicate" in i["reason"]
    ]
    assert [i["id"] for i in duplicates] == [2, 3]


def test_an_occupied_fallback_gets_a_stable_suffix(snapshots, store):
    run(snapshots.build([wp_post(9, slug="wp-7")]), store)
    snapshot = snapshots.build([wp_post(9, slug="wp-7"), wp_post(7, slug="%")])
    run(snapshot, store)
    assert page(store, 7).slug == "wp-7-2"
    run(
        snapshots.build([wp_post(7, slug="%", modified_gmt="2026-11-29")]),
        store,
    )
    assert page(store, 7).slug == "wp-7-2"


def test_identical_replay_creates_nothing(snapshots, store, rack_png):
    posts = [wp_post(1, featured_media=500), wp_post(2, "table")]
    run(snapshots.build(posts, media_files={500: rack_png}), store)
    revisions, files = Revision.objects.count(), CmsImage.objects.count()
    report = run(snapshots.build(posts, media_files={500: rack_png}), store)
    assert report.counts["post"] == {"unchanged": 2}
    assert (Revision.objects.count(), CmsImage.objects.count()) == (
        revisions,
        files,
    )


def test_an_older_source_is_ignored_even_when_forced(snapshots, store):
    newer = wp_post(
        1, modified_gmt="2026-11-24T00:00:00", title={"raw": "New"}
    )
    older = wp_post(
        1, modified_gmt="2026-11-19T00:00:00", title={"raw": "Old"}
    )
    run(snapshots.build([newer]), store)
    run(snapshots.build([older]), store, force=True)
    assert latest(store, 1).title == "New"


def test_editor_changes_win_until_forced(snapshots, store):
    run(snapshots.build([wp_post(1)]), store)
    edited = latest(store, 1)
    edited.title = "Edited in the CMS"
    edited.save_revision()
    newer = wp_post(1, modified_gmt="2026-11-29T00:00:00", title={"raw": "WP"})
    report = run(snapshots.build([newer]), store)
    record = store.get("post", 1)
    assert latest(store, 1).title == "Edited in the CMS"
    assert record.outcome == "conflicted" and not record.is_applied
    assert report.counts["post"] == {"conflicted": 1}

    run(snapshots.build([newer]), store, force=True)
    assert latest(store, 1).title == "WP" and store.get("post", 1).is_applied


def test_a_failed_post_is_retried_without_a_source_change(
    snapshots, store, monkeypatch
):
    snapshot = snapshots.build([wp_post(1)])

    def broken(html, resolver=None):
        raise ValueError("converter bug")

    monkeypatch.setattr(load_module, "convert", broken)
    report = run(snapshot, store)
    assert items(report)[(1, "failed")] == "ValueError: converter bug"
    monkeypatch.undo()
    assert run(snapshot, store).counts["post"] == {"created": 1}


def test_a_page_deleted_in_the_cms_is_not_recreated(snapshots, store):
    run(snapshots.build([wp_post(1)]), store)
    page(store, 1).delete()
    newer = wp_post(1, modified_gmt="2026-11-29T00:00:00")
    run(snapshots.build([newer]), store)
    assert store.get("post", 1).outcome == "missing_target"
    assert not BlogPage.objects.exists()


def test_one_broken_post_does_not_stop_the_others(
    snapshots, store, monkeypatch
):
    original = load_module.convert

    def picky(html, resolver=None):
        if "broken" in html:
            raise ValueError("cannot convert")
        return original(html, resolver)

    monkeypatch.setattr(load_module, "convert", picky)
    posts = [
        wp_post(1),
        wp_post(2, content={"rendered": "broken"}),
        wp_post(3),
    ]
    report = run(snapshots.build(posts), store)
    assert report.counts["post"] == {"created": 2, "failed": 1}
    assert [i["id"] for i in report.blockers] == [2]


def test_a_second_writer_is_refused(snapshots, store):
    snapshot = snapshots.build([wp_post(1)])
    params = connection.get_connection_params()
    with psycopg.connect(**params, autocommit=True) as other:
        other.execute("SELECT pg_advisory_lock(%s)", [LOCK_KEY])
        with pytest.raises(StoreError):
            run(snapshot, store)
    assert not BlogPage.objects.exists()


def test_dry_run_writes_nothing(snapshots, no_job_schema, rack_png):
    posts = [wp_post(1, featured_media=500), wp_post(2, categories=[])]
    snapshot = snapshots.build(posts, media_files={500: rack_png})
    store = Store(connection, dry_run=True)
    files_before = default_storage.listdir("")
    report = run(snapshot, store, dry_run=True)
    assert report.counts["post"] == {"created": 2, "held": 1}
    assert report.counts["media"]["created"] == 1
    assert not BlogPage.objects.exists() and not CmsImage.objects.exists()
    assert not Revision.objects.exists() and not Tag.objects.exists()
    assert default_storage.listdir("") == files_before
    assert Store(connection, dry_run=True).provisioned is False


def test_site_placement_and_term_order_survive(snapshots, store):
    post = wp_post(1, group=[4894, 2100], tags=[11, 1304, 10])
    run(snapshots.build([post]), store)
    revision = latest(store, 1)
    assert [link.group.slug for link in revision.group_links.all()] == [
        "cloud-and-infrastructure",
        "canonical-announcements",
    ]
    assert [link.tag.slug for link in revision.tag_links.all()] == [
        "juju",
        "maas",
        "kubernetes",
    ]
    stored = page(store, 1).tag_links.order_by("sort_order")
    assert [link.tag.slug for link in stored] == ["juju", "maas", "kubernetes"]
    assert [link.sort_order for link in stored] == [0, 1, 2]


def test_unassigned_draft_and_empty_term_lists(snapshots, store):
    posts = [wp_post(1, categories=[1175]), wp_post(2)]
    report = run(snapshots.build(posts), store)
    assert not page(store, 1).live
    assert "no placement category" in items(report)[(1, "held")]
    assert page(store, 2).live
    assert list(latest(store, 2).categories.all())


def test_missing_terms_are_reported_and_a_missing_first_group_holds(
    snapshots, store
):
    posts = [
        wp_post(1, tags=[1304, 777]),
        wp_post(2, group=[9999, 2100]),
    ]
    report = run(snapshots.build(posts), store)
    assert page(store, 1).live
    assert [t.tag.slug for t in latest(store, 1).tag_links.all()] == ["maas"]
    assert "tag 777 unresolved" in items(report)[(1, "outstanding")]
    assert not page(store, 2).live
    assert "first group 9999 unresolved" in items(report)[(2, "held")]


def test_bylines_absent_or_unresolved(snapshots, store):
    posts = [wp_post(1, author=0), wp_post(2, author=999)]
    report = run(snapshots.build(posts), store)
    assert latest(store, 1).author is None and page(store, 1).owner is None
    assert "no byline in WordPress" in items(report)[(1, "warning")]
    assert "author 999 unresolved" in items(report)[(2, "outstanding")]


def test_a_repaired_byline_fills_in_but_never_overwrites_edits(
    snapshots, store
):
    source = terms()
    run(
        snapshots.build([wp_post(2, author=999), wp_post(3, author=999)]),
        store,
    )
    edited = latest(store, 3)
    edited.title = "Edited"
    edited.save_revision()
    source["users"].append({**source["users"][0], "id": 999, "slug": "late"})
    snapshot = snapshots.build(
        [wp_post(2, author=999), wp_post(3, author=999)], source
    )
    run(snapshot, store)
    assert latest(store, 2).author.slug == "late"
    assert latest(store, 3).title == "Edited"
    assert latest(store, 3).author is None


@pytest.mark.parametrize(
    ("post", "hold"),
    [
        (wp_post(1, password="secret"), "password protected"),
        (wp_post(1, title={"raw": "  "}), "blank title"),
        (
            wp_post(1, date_gmt=None, modified_gmt="0000-00-00T00:00:00"),
            "no usable publish or modified date",
        ),
        (
            wp_post(1, status="future", date_gmt="2026-01-01T00:00:00"),
            "schedule elapsed or invalid",
        ),
    ],
    ids=["protected", "blank-title", "no-dates", "elapsed-schedule"],
)
def test_publication_holds(snapshots, store, post, hold):
    report = run(snapshots.build([post]), store)
    held = page(store, 1)
    assert not held.live
    assert not held.revisions.exclude(approved_go_live_at=None).exists()
    assert hold in items(report)[(1, "held")]
    if hold == "blank title":
        assert held.title == "Untitled (WP 1)"


def test_year_0001_falls_back_to_the_modified_date(snapshots, store):
    report = run(snapshots.build([wp_post(1, "year-0001")]), store)
    assert page(store, 1).publish_date == datetime(2026, 8, 31, 9, tzinfo=UTC)
    assert "publish date unusable" in items(report)[(1, "warning")]


@pytest.mark.parametrize("status", ["trash", "private"])
def test_withdrawal_takes_an_edited_page_offline(snapshots, store, status):
    run(snapshots.build([wp_post(1)]), store)
    edited = latest(store, 1)
    edited.title = "Editor draft"
    editor_revision = edited.save_revision()
    newer = wp_post(1, status=status, modified_gmt="2026-11-29T00:00:00")
    run(snapshots.build([newer]), store)
    post = page(store, 1)
    assert not post.live
    assert not post.revisions.exclude(approved_go_live_at=None).exists()
    assert post.latest_revision_id == editor_revision.pk
    assert store.get("post", 1).payload["status"] == status


def test_a_scheduled_page_that_is_trashed_is_unscheduled(snapshots, store):
    run(
        snapshots.build([wp_post(1, status="future", date_gmt="2030-01-01")]),
        store,
    )
    trashed = wp_post(1, status="trash", modified_gmt="2026-11-29T00:00:00")
    run(snapshots.build([trashed]), store)
    post = page(store, 1)
    assert not post.revisions.exclude(approved_go_live_at=None).exists()
    assert store.get("post", 1).outcome == "withdrawn"


def test_absence_from_a_snapshot_withdraws_nothing(snapshots, store):
    run(snapshots.build([wp_post(1)]), store)
    run(snapshots.build([wp_post(2)]), store)
    assert page(store, 1).live


def test_load_report_lists_outcomes_without_private_values(
    snapshots, store, tmp_path, monkeypatch
):
    import json

    from tools.wordpress_migration import cli

    run(snapshots.build([wp_post(1), wp_post(3)]), store)
    edited = latest(store, 3)
    edited.title = "Edited"
    edited.save_revision()
    original = load_module.convert

    def picky(html, resolver=None):
        if "broken" in html:
            raise ValueError("cannot convert")
        return original(html, resolver)

    monkeypatch.setattr(load_module, "convert", picky)
    newer = "2026-11-29T00:00:00"
    snapshot = snapshots.build(
        [
            wp_post(1),
            wp_post(2, "pending", title={"raw": "Secret pending title"}),
            wp_post(3, modified_gmt=newer, title={"raw": "Changed in WP"}),
            wp_post(4, content={"rendered": "broken"}, password="hunter2"),
        ]
    )
    path = tmp_path / "report.json"
    code = cli.main(
        ["load", "--snapshot", str(snapshot.path), "--report", str(path)]
    )
    report = json.loads(path.read_text())
    assert code == 1
    assert report["counts"]["post"] == {
        "unchanged": 1,
        "raw_only": 1,
        "conflicted": 1,
        "failed": 1,
    }
    outcomes = {
        (i["id"], i["outcome"]): i["severity"]
        for i in report["items"]
        if i["kind"] == "post"
    }
    assert outcomes == {
        (2, "raw_only"): "info",
        (3, "conflicted"): "warning",
        (4, "failed"): "blocker",
    }
    text = path.read_text()
    for private in ("Secret pending", "hunter2", "jane.doe@canonical.com"):
        assert private not in text
