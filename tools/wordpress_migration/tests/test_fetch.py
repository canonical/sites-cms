import json
from datetime import UTC, datetime

import pytest

from tools.wordpress_migration.fetch import (
    POST_STATUSES,
    Fetcher,
    IncompleteFetch,
    fetch_window,
    read_ids_file,
)
from tools.wordpress_migration.snapshot import completed_snapshots
from tools.wordpress_migration.tests.conftest import (
    API,
    CONFIG,
    UPLOADS,
    FakeResponse,
    png_bytes,
    wp_post,
)

NOW = datetime(2026, 12, 2, tzinfo=UTC)


def run(client, downloader, root, mode="full", **kwargs):
    return Fetcher(client, downloader, root, now=NOW).run(mode, **kwargs)


def test_every_status_is_listed_explicitly():
    for status in ("trash", "fwpzapped", "pending", "private", "future"):
        assert status in POST_STATUSES.split(",")


def test_full_fetch_holds_every_status(
    wordpress, client, downloader, tmp_path
):
    statuses = POST_STATUSES.split(",")
    wordpress.add(*(wp_post(i, status=s) for i, s in enumerate(statuses, 1)))
    path = run(client, downloader, tmp_path)
    manifest = json.loads((path / "manifest.json").read_text())
    assert manifest["posts"] == list(range(1, len(statuses) + 1))
    stored = {
        json.loads((path / f"posts/{i}.json").read_text())["status"]
        for i in manifest["posts"]
    }
    assert stored == set(statuses)


def test_101_posts_sharing_one_timestamp_are_all_fetched(wordpress, client):
    wordpress.add(
        *(wp_post(i, modified_gmt="2026-11-20T10:00:00") for i in range(101))
    )
    posts = fetch_window(client, None, NOW)
    assert sorted(posts) == list(range(101))


def test_an_edit_during_paging_is_still_accounted_for(wordpress, client):
    wordpress.add(*(wp_post(i) for i in range(1, 151)))
    edited = []

    def edit_once(url, params):
        if params.get("page") == 2 and not edited:
            # Post 5 is edited after the window's end: it leaves the
            # listing, shifting every later post up one place.
            wordpress.posts[5]["modified_gmt"] = "2026-12-03T00:00:00"
            edited.append(5)

    wordpress.before_answer = edit_once
    posts = fetch_window(client, None, NOW)
    assert set(posts) == set(range(1, 151))


def test_a_window_that_never_reconciles_fails(wordpress, client):
    wordpress.add(*(wp_post(i) for i in range(1, 5)))

    def posts(params):
        response = wordpress.list_posts(params)
        if "include" in params:
            # Listed, but never returned when asked for by ID.
            response._data = [p for p in response._data if p["id"] != 3]
        return response

    wordpress.routes[f"{API}/posts"] = posts
    with pytest.raises(IncompleteFetch, match=r"\[3\]"):
        fetch_window(client, None, NOW)


def test_failed_window_publishes_no_snapshot(
    wordpress, client, downloader, tmp_path
):
    wordpress.add(wp_post(1))
    wordpress.routes[f"{API}/posts"] = lambda params: FakeResponse(500)
    with pytest.raises(Exception, match="HTTP 500"):
        run(client, downloader, tmp_path, "since", since=NOW)
    assert completed_snapshots(tmp_path) == []


def test_since_includes_the_start_and_overlaps(wordpress, client):
    wordpress.add(
        wp_post(1, modified_gmt="2026-11-30T23:59:59"),
        wp_post(2, modified_gmt="2026-12-01T00:00:00"),
        wp_post(3, modified_gmt="2026-12-01T12:00:00"),
    )
    since = datetime(2026, 12, 1, tzinfo=UTC)
    assert sorted(fetch_window(client, since, NOW)) == [2, 3]


def test_terms_are_fetched_in_full_and_a_missing_topic_route_is_noted(
    wordpress, client, downloader, tmp_path
):
    wordpress.terms["tags"] = [
        {"id": i, "name": f"t{i}", "slug": f"t{i}"} for i in range(1, 251)
    ]
    path = run(client, downloader, tmp_path, "ids", ids=[])
    manifest = json.loads((path / "manifest.json").read_text())
    assert manifest["counts"]["tags"] == 250
    assert manifest["unavailable"] == {"topics": "/topic returned 404"}
    assert not (path / "topics.json").exists()


def test_used_files_are_downloaded_and_unused_ones_are_not(
    wordpress, client, downloader, tmp_path
):
    wordpress.files[f"{UPLOADS}/2024/01/rack.png"] = (200, png_bytes())
    wordpress.files[f"{UPLOADS}/2024/01/paper.pdf"] = (200, b"%PDF")
    wordpress.files[f"{UPLOADS}/2020/05/loose.png"] = (200, png_bytes("blue"))
    body = (
        f'<p><img srcset="{UPLOADS}/2024/01/rack-300x200.png 300w"></p>'
        f'<p><a href="{UPLOADS}/2020/05/loose.png">old</a></p>'
        f'<p><img src="{UPLOADS}/2019/01/gone.png"></p>'
    )
    wordpress.add(wp_post(1, content={"rendered": body}))
    path = run(client, downloader, tmp_path)
    manifest = json.loads((path / "manifest.json").read_text())
    assert list(manifest["media_files"]) == ["500"]
    assert list(manifest["upload_files"]) == ["2020/05/loose.png"]
    assert [m["id"] for m in manifest["missing_files"]] == ["2019/01/gone.png"]
    assert manifest["missing_files"][0]["reason"] == "HTTP 404"


def test_unchanged_files_are_reused_from_the_previous_snapshot(
    wordpress, client, downloader, tmp_path
):
    wordpress.files[f"{UPLOADS}/2024/01/rack.png"] = (200, png_bytes())
    wordpress.add(wp_post(1, featured_media=500))
    run(client, downloader, tmp_path)
    wordpress.requests.clear()
    Fetcher(client, downloader, tmp_path, now=NOW.replace(day=3)).run("full")
    assert not any("rack.png" in url for url, _, _ in wordpress.requests)


def test_snapshots_hold_no_credentials_or_post_passwords(
    wordpress, client, downloader, tmp_path, caplog
):
    wordpress.add(wp_post(1, password="hunter2"))
    path = run(client, downloader, tmp_path)
    everything = "".join(
        f.read_text(errors="ignore") for f in path.rglob("*") if f.is_file()
    )
    for secret in ("hunter2", CONFIG.password):
        assert secret not in everything
        assert secret not in caplog.text
    post = json.loads((path / "posts/1.json").read_text())
    assert post["password_protected"] is True


def test_sample_covers_the_buckets_and_can_be_repeated(
    wordpress, client, downloader, tmp_path
):
    wordpress.add(
        wp_post(1, categories=[4877, 4878]),
        wp_post(2, categories=[4879], slug="%e4%b8%ad%e6%96%87"),
        wp_post(3, categories=[4880]),
        wp_post(4, categories=[4881, 4878]),
        wp_post(5, categories=[1187, 4877]),
        wp_post(6, "retired"),
        wp_post(7, "draft-without-slug"),
        wp_post(8, "button"),
        wp_post(9, "table"),
        wp_post(10, "embed"),
        wp_post(11, "nested-group"),
        wp_post(12, "pending"),
        wp_post(13, author=217),
    )
    path = run(client, downloader, tmp_path, "sample", sample=True)
    buckets = json.loads((path / "sample.json").read_text())
    expected = {
        "both sites": 1,
        "chinese": 2,
        "japanese": 3,
        "announcements": 4,
        "webinars": 5,
        "retired": 6,
        "empty slugs": 7,
        "vanilla buttons": 8,
        "tables": 9,
        "embeds": 10,
        "nested groups": 11,
        "pending": 12,
        "canonical author": 13,
    }
    for bucket, wp_id in expected.items():
        assert wp_id in buckets[bucket], bucket
    ids = read_ids_file(path / "sample-ids.txt")
    assert sorted(ids) == list(range(1, 14))

    again = Fetcher(client, downloader, tmp_path, now=NOW.replace(day=3))
    repeat = again.run("ids", ids=ids)
    assert json.loads((repeat / "manifest.json").read_text())[
        "posts"
    ] == sorted(ids)


def test_author_photos_are_fetched_and_a_missing_gravatar_is_no_problem(
    wordpress, client, downloader, tmp_path
):
    photo = f"{UPLOADS}/2023/01/jane.png"
    wordpress.files[photo] = (200, png_bytes())
    users = wordpress.terms["users"]
    # WordPress often stores the photo as a path on its own host.
    users[1]["user_photo"] = "/wp-content/uploads/2023/01/jane.png"
    users[0]["avatar_urls"] = {
        "96": "https://secure.gravatar.com/avatar/abc?s=96&d=mm&r=g"
    }
    wordpress.add(wp_post(1, author=300), wp_post(2, author=217))
    path = run(client, downloader, tmp_path)
    manifest = json.loads((path / "manifest.json").read_text())
    assert list(manifest["author_photos"]) == ["300"]
    assert manifest["missing_files"] == []
    gravatar = [u for u, _, _ in wordpress.requests if "gravatar" in u]
    assert gravatar == [
        "https://secure.gravatar.com/avatar/abc?s=512&d=404&r=g"
    ]


def test_a_required_route_answering_404_fails_the_fetch(
    wordpress, client, downloader, tmp_path
):
    wordpress.routes[f"{API}/group"] = lambda params: FakeResponse(404)
    with pytest.raises(IncompleteFetch, match="groups are required"):
        run(client, downloader, tmp_path)
    assert completed_snapshots(tmp_path) == []


def test_a_transient_404_on_a_route_is_retried(
    wordpress, client, downloader, tmp_path
):
    answers = [FakeResponse(404)]
    original = wordpress.answer

    def flaky(url, params):
        if url == f"{API}/group" and answers:
            return answers.pop()
        return original(url, params)

    wordpress.answer = flaky
    path = run(client, downloader, tmp_path)
    assert json.loads((path / "manifest.json").read_text())["counts"]["groups"]


def test_a_page_without_the_custom_taxonomies_is_fetched_again(
    wordpress, client
):
    wordpress.add(*(wp_post(i) for i in range(1, 4)))
    degraded = [True]

    def posts(params):
        response = wordpress.list_posts(params)
        if "include" in params and degraded:
            degraded.pop()
            for post in response._data:
                del post["group"], post["topic"]
        return response

    wordpress.routes[f"{API}/posts"] = posts
    fetched = fetch_window(client, None, NOW)
    assert all("group" in post for post in fetched.values())


def test_persistently_degraded_answers_fail_the_fetch(wordpress, client):
    wordpress.add(wp_post(1))

    def posts(params):
        response = wordpress.list_posts(params)
        for post in response._data:
            post.pop("group", None)
        return response

    wordpress.routes[f"{API}/posts"] = posts
    with pytest.raises(IncompleteFetch, match="without"):
        fetch_window(client, None, NOW)


def test_fetch_with_restricted_download_hosts_skips_excluded_loose_uploads(
    wordpress, client, tmp_path
):
    from tools.wordpress_migration.http import Downloader, approved_downloads
    from tools.wordpress_migration.tests.conftest import FakeSession

    wordpress.files[f"{UPLOADS}/2024/01/rack.png"] = (200, png_bytes())
    body = (
        '<p><img src="https://ubuntu.com/wp-content/uploads/2024/01/rack.png"></p>'
        '<p><img src="https://ubuntu.com/wp-content/uploads/2018/01/loose.png"></p>'
    )
    wordpress.add(wp_post(1, content={"rendered": body}))
    dl = Downloader(
        session=FakeSession(wordpress),
        approved=approved_downloads(["admin.insights.ubuntu.com"]),
    )
    path = run(client, dl, tmp_path)
    manifest = json.loads((path / "manifest.json").read_text())
    assert list(manifest["media_files"]) == ["500"]
    assert manifest["upload_files"] == {}
    assert manifest["missing_files"] == [
        {
            "kind": "upload",
            "id": "2018/01/loose.png",
            "url": "https://ubuntu.com/wp-content/uploads/2018/01/loose.png",
            "reason": "host excluded",
        }
    ]
    assert not any("://ubuntu.com/" in u for u, _, _ in wordpress.requests)


def test_fetch_with_skip_unreachable_hosts_fast_skips_blocked_host(
    wordpress, client, tmp_path
):
    import requests

    from tools.wordpress_migration.http import Downloader
    from tools.wordpress_migration.tests.conftest import FakeSession

    calls = []

    class Blocked(FakeSession):
        def get(self, url, params=None, **kwargs):
            calls.append(url)
            if "blog.ubuntu.com" in url:
                raise requests.Timeout()
            return super().get(url, params=params, **kwargs)

    names = ["a", "b", "c", "d"]
    body = "".join(
        f'<p><img src="https://blog.ubuntu.com/wp-content/uploads/{n}.png"></p>'
        for n in names
    )
    wordpress.add(wp_post(1, content={"rendered": body}))
    dl = Downloader(
        session=Blocked(wordpress),
        retries=0,
        sleep=lambda _: None,
        skip_unreachable_hosts=True,
    )
    path = run(client, dl, tmp_path)
    manifest = json.loads((path / "manifest.json").read_text())
    reasons = {m["id"]: m["reason"] for m in manifest["missing_files"]}
    assert reasons == {
        "a.png": "Timeout",
        "b.png": "Timeout",
        "c.png": "Timeout",
        "d.png": "host unreachable",
    }
    assert len(calls) == 3
