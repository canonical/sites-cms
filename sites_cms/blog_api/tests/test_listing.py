from datetime import UTC, datetime, timedelta

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from blog.models import (
    Author,
    BlogPageGroup,
    BlogPageTag,
    Category,
    Group,
    Tag,
)
from blog_api.tests.helpers import (
    API,
    dated,
    grouped,
    make_image,
    slugs,
    tagged,
)

pytestmark = pytest.mark.django_db

SUMMARY_FIELDS = {
    "id",
    "slug",
    "title",
    "excerpt",
    "publish_date",
    "updated_at",
    "featured",
    "author",
    "featured_image",
    "categories",
    "groups",
    "tags",
}


@pytest.fixture
def thirty_posts(make_post):
    start = datetime(2026, 1, 1, tzinfo=UTC)
    return [
        make_post(f"Post {n}", publish_date=start - timedelta(days=n))
        for n in range(1, 31)
    ]


def test_second_page(client, thirty_posts):
    response = client.get(f"{API}/posts/", {"limit": 16, "offset": 16})

    assert response.json()["count"] == 30
    assert slugs(response) == [f"post-{n}" for n in range(17, 31)]


def test_default_page_is_twenty(client, thirty_posts):
    assert len(slugs(client.get(f"{API}/posts/"))) == 20


def test_offset_past_the_end(client, thirty_posts):
    body = client.get(f"{API}/posts/", {"offset": 40}).json()
    assert body == {"items": [], "count": 30}


def test_limit_above_twenty_is_a_bad_request(client, thirty_posts):
    response = client.get(f"{API}/posts/", {"limit": 21})

    assert response.status_code == 400
    assert response.headers["Content-Type"] == "application/problem+json"


def test_same_publish_date_is_ordered_by_newest_id(client, make_post):
    first = make_post("First", publish_date=dated(1))
    second = make_post("Second", publish_date=dated(1))
    assert second.pk > first.pk

    assert slugs(client.get(f"{API}/posts/")) == ["second", "first"]


def make_full_posts(make_post, count, start):
    category = Category.objects.get_or_create(name="Canonical blog")[0]
    groups = [Group.objects.get_or_create(name=n)[0] for n in ["AI", "IoT"]]
    tags = [Tag.objects.get_or_create(name=n)[0] for n in ["MAAS", "Juju"]]
    for n in range(start, start + count):
        author = Author.objects.create(name=f"Author {n}", photo=make_image())
        make_post(
            f"Post {n}",
            author=author,
            featured_image=make_image(),
            categories=[category],
            group_links=grouped(*groups),
            tag_links=tagged(*tags),
        )


def count_listing_queries(client, params):
    with CaptureQueriesContext(connection) as queries:
        response = client.get(f"{API}/posts/", params)
    assert response.status_code == 200
    return len(queries)


def test_query_count_does_not_grow_with_page_size(client, make_post):
    make_full_posts(make_post, 2, start=1)
    for_two = count_listing_queries(client, {"category": "canonical-blog"})

    make_full_posts(make_post, 18, start=3)
    for_twenty = count_listing_queries(client, {"category": "canonical-blog"})

    assert for_two == for_twenty


@pytest.fixture
def post(make_post):
    return make_post(
        "MAAS & <friends>",
        slug="maas-friends",
        excerpt="Racks & <servers>",
        publish_date=datetime(2026, 11, 3, 9, 30, tzinfo=UTC),
        group_links=grouped(
            Group.objects.create(name="Canonical announcements"),
            Group.objects.create(name="AI"),
        ),
        tag_links=tagged(
            Tag.objects.create(name="Kubeflow"),
            Tag.objects.create(name="AI"),
        ),
    )


def only_item(client, params=None):
    items = client.get(f"{API}/posts/", params or {}).json()["items"]
    assert len(items) == 1
    return items[0]


def test_summary_shape(client, post):
    item = only_item(client)

    assert set(item) == SUMMARY_FIELDS
    assert item["title"] == "MAAS & <friends>"
    assert item["excerpt"] == "Racks & <servers>"
    assert item["publish_date"] == "2026-11-03T09:30:00Z"
    assert item["updated_at"].endswith("Z")
    assert item["author"] is None
    assert item["featured_image"] is None


def test_terms_keep_the_editors_order(client, post):
    item = only_item(client)

    assert item["groups"] == [
        {"slug": "canonical-announcements", "name": "Canonical announcements"},
        {"slug": "ai", "name": "AI"},
    ]
    assert [tag["slug"] for tag in item["tags"]] == ["kubeflow", "ai"]


def test_reordered_terms_follow_the_editor_not_creation(client, post):
    BlogPageGroup.objects.filter(group__slug="ai").update(sort_order=-1)
    BlogPageTag.objects.filter(tag__slug="ai").update(sort_order=-1)

    item = only_item(client)

    assert [group["slug"] for group in item["groups"]] == [
        "ai",
        "canonical-announcements",
    ]
    assert [tag["slug"] for tag in item["tags"]] == ["ai", "kubeflow"]


def test_author_and_featured_image(client, make_post):
    author = Author.objects.create(
        name="Jane",
        email="jane@example.com",
        job_title="Engineer",
        bio="Builds clouds.",
        photo=make_image(title="Jane", alt="", size=(200, 200)),
    )
    make_post("Racks", author=author, featured_image=make_image())

    item = only_item(client)

    assert item["author"] == {
        "slug": "jane",
        "name": "Jane",
        "job_title": "Engineer",
        "bio": "Builds clouds.",
        "photo": {
            "url": item["author"]["photo"]["url"],
            "width": 200,
            "height": 200,
            "alt": "",
        },
    }
    image = item["featured_image"]
    assert image["url"].startswith("http://testserver/media/original_images/")
    assert (image["width"], image["height"], image["alt"]) == (
        1280,
        720,
        "Racks",
    )


def test_body_only_with_include_body(client, post):
    post.body = [("rich_text", "<p>Hello</p>")]
    post.save_revision().publish()

    assert "body_html" not in only_item(client)
    assert only_item(client, {"include": "body"})["body_html"] == (
        "<p>Hello</p>"
    )
