from urllib.parse import quote

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from blog.models import BlogPage, Category, Tag
from blog_api.tests.helpers import API, dated, slugs, tagged

pytestmark = pytest.mark.django_db


def test_single_post(client, blog):
    post = blog["maas"]
    post.seo_title = "MAAS | Ubuntu"
    post.search_description = "About MAAS"
    post.save_revision().publish()

    body = client.get(f"{API}/posts/maas/").json()

    assert body["id"] == post.pk
    assert body["title"] == "MAAS"
    assert body["seo_title"] == "MAAS | Ubuntu"
    assert body["search_description"] == "About MAAS"
    assert body["body_html"] == ""


@pytest.mark.parametrize(
    "slug, params",
    [
        ("draft", {}),
        ("missing", {}),
        ("juju", {"category": "canonical-blog"}),
        ("juju", {"tag_exclude": "hidden"}),
    ],
)
def test_single_post_not_found(client, blog, slug, params):
    response = client.get(f"{API}/posts/{slug}/", params)
    assert response.status_code == 404


def test_single_post_within_scope(client, blog):
    params = {"category": "canonical-blog", "tag": "maas"}
    assert client.get(f"{API}/posts/maas/", params).status_code == 200


def test_non_ascii_slug(client, make_post):
    make_post("Ubuntu 日本語", slug="ubuntu-日本語")

    response = client.get(f"{API}/posts/{quote('ubuntu-日本語')}/")

    assert response.status_code == 200
    assert response.json()["slug"] == "ubuntu-日本語"


@pytest.fixture
def ranked(make_post):
    maas, juju, snap = (
        Tag.objects.create(name=name) for name in ["MAAS", "Juju", "Snap"]
    )
    canonical = Category.objects.create(name="Canonical blog")
    make_post(
        "A",
        publish_date=dated(1),
        categories=[canonical],
        tag_links=tagged(maas, juju),
    )
    make_post(
        "Two shared",
        publish_date=dated(2),
        categories=[canonical],
        tag_links=tagged(maas, juju, snap),
    )
    make_post(
        "One shared, newest",
        publish_date=dated(5),
        tag_links=tagged(juju),
    )
    make_post(
        "One shared, older",
        publish_date=dated(4),
        categories=[canonical],
        tag_links=tagged(maas),
    )
    make_post("Nothing shared", publish_date=dated(9), tag_links=tagged(snap))
    make_post("No tags", publish_date=dated(10))
    make_post("Draft shared", live=False, tag_links=tagged(maas, juju))


def related(client, slug, params=None):
    return slugs(client.get(f"{API}/posts/{slug}/related/", params or {}))


def test_related_ranked_by_shared_tags_then_newest(client, ranked):
    assert related(client, "a") == [
        "two-shared",
        "one-shared-newest",
        "one-shared-older",
    ]


def test_related_ties_are_ordered_by_newest_id(client, make_post):
    maas = Tag.objects.create(name="MAAS")
    make_post("A", publish_date=dated(1), tag_links=tagged(maas))
    make_post("B", publish_date=dated(2), tag_links=tagged(maas))
    make_post("C", publish_date=dated(2), tag_links=tagged(maas))

    assert related(client, "a") == ["c", "b"]


def test_related_respects_scope(client, ranked):
    params = {"category": "canonical-blog"}
    assert related(client, "a", params) == ["two-shared", "one-shared-older"]


def test_related_limit(client, ranked):
    assert related(client, "a", {"limit": 1}) == ["two-shared"]
    for limit in [0, 11]:
        response = client.get(f"{API}/posts/a/related/", {"limit": limit})
        assert response.status_code == 422


def test_post_without_tags_has_no_related_posts(client, ranked):
    assert related(client, "no-tags") == []


def test_post_is_never_related_to_itself(client, ranked):
    assert "two-shared" not in related(client, "two-shared")


def test_related_for_a_post_outside_the_scope(client, ranked):
    response = client.get(
        f"{API}/posts/one-shared-newest/related/",
        {"category": "canonical-blog"},
    )
    assert response.status_code == 404


def count_related_queries(client):
    with CaptureQueriesContext(connection) as queries:
        response = client.get(f"{API}/posts/a/related/", {"limit": 10})
    assert response.status_code == 200
    return len(queries)


def test_related_query_count_does_not_grow(client, ranked, make_post):
    for_three = count_related_queries(client)
    for n in range(7):
        make_post(f"More {n}", tag_links=tagged(Tag.objects.get(slug="maas")))

    assert count_related_queries(client) == for_three


def test_sitemap_lists_the_scope_newest_first(client, blog):
    response = client.get(f"{API}/sitemap/", {"category": "canonical-blog"})

    assert slugs(response) == ["maas", "maas-juju"]
    assert set(response.json()[0]) == {"slug", "updated_at"}


def test_sitemap_updated_at(client, blog):
    BlogPage.objects.filter(slug="maas").update(last_published_at=None)

    entries = {
        entry["slug"]: entry["updated_at"]
        for entry in client.get(f"{API}/sitemap/").json()
    }

    assert entries["maas"] == "2026-01-02T12:00:00Z"
    published = BlogPage.objects.get(slug="juju").last_published_at
    # Times are given to the millisecond.
    assert entries["juju"] == (
        published.isoformat(timespec="milliseconds").replace("+00:00", "Z")
    )


def count_sitemap_queries(client):
    with CaptureQueriesContext(connection) as queries:
        response = client.get(f"{API}/sitemap/")
    assert response.status_code == 200
    return len(queries)


def test_sitemap_query_count_does_not_grow(client, blog, make_post):
    for_three = count_sitemap_queries(client)
    for n in range(10):
        make_post(f"More {n}")

    assert count_sitemap_queries(client) == for_three
