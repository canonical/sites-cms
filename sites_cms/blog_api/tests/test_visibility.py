from datetime import timedelta

import pytest
from django.core.management import call_command
from django.utils import timezone
from wagtail.models import APIToken, PageViewRestriction

from blog_api.tests.helpers import API, slugs

pytestmark = pytest.mark.django_db


@pytest.fixture
def hidden_posts(make_post):
    make_post("Draft", live=False)

    scheduled = make_post("Scheduled", live=False)
    scheduled.go_live_at = timezone.now() + timedelta(hours=1)
    scheduled.save_revision().publish()

    expired = make_post("Expired")
    expired.expire_at = timezone.now() - timedelta(minutes=1)
    expired.save_revision().publish()

    restricted = make_post("Restricted")
    PageViewRestriction.objects.create(
        page=restricted,
        restriction_type=PageViewRestriction.PASSWORD,
        password="secret",
    )

    make_post("Public")
    return ["draft", "scheduled", "expired", "restricted"]


@pytest.fixture
def token_client(client, admin_user):
    _, token = APIToken.create_token(user=admin_user, name="test")
    client.defaults["HTTP_AUTHORIZATION"] = f"Bearer {token}"
    return client


@pytest.fixture(params=["anonymous", "signed_in_admin", "api_token"])
def any_client(request):
    fixture = {
        "anonymous": "client",
        "signed_in_admin": "admin_client",
        "api_token": "token_client",
    }[request.param]
    return request.getfixturevalue(fixture)


def test_only_live_public_posts_are_listed(any_client, hidden_posts):
    assert slugs(any_client.get(f"{API}/posts/")) == ["public"]


@pytest.mark.parametrize(
    "slug", ["draft", "scheduled", "expired", "restricted"]
)
def test_hidden_post_is_not_found(any_client, hidden_posts, slug):
    assert any_client.get(f"{API}/posts/{slug}/").status_code == 404


def test_hidden_posts_are_not_in_the_sitemap(any_client, hidden_posts):
    assert slugs(any_client.get(f"{API}/sitemap/")) == ["public"]


def test_scheduled_post_appears_once_it_goes_live(client, make_post):
    post = make_post("Scheduled", live=False)
    post.go_live_at = timezone.now() + timedelta(minutes=1)
    post.save_revision().publish()
    assert slugs(client.get(f"{API}/posts/")) == []

    post.revisions.update(approved_go_live_at=timezone.now())
    call_command("publish_scheduled")

    assert slugs(client.get(f"{API}/posts/")) == ["scheduled"]
