import pytest

from blog_api.tests.helpers import API

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize(
    "path, params, status",
    [
        ("posts/", {"limit": 21}, 400),
        ("posts/missing/", {}, 404),
        ("tags/missing/", {}, 404),
        ("posts/", {"after": "yesterday"}, 422),
        ("posts/", {"tags": "maas"}, 422),
    ],
)
def test_errors_are_problem_documents(client, blog, path, params, status):
    response = client.get(f"{API}/{path}", params)

    assert response.status_code == status
    assert response.headers["Content-Type"] == "application/problem+json"
    problem = response.json()
    assert problem["status"] == status
    assert problem["type"] == "about:blank"
    assert problem["title"]
    assert problem["detail"]


@pytest.mark.parametrize(
    "path",
    ["posts/", "posts/maas/", "posts/maas/related/", "sitemap/"],
)
def test_success_is_cacheable(client, blog, path):
    response = client.get(f"{API}/{path}")

    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "public, max-age=60"
    assert response.headers["ETag"]


def test_cache_time_comes_from_settings(client, blog, settings):
    settings.BLOG_API_CACHE_SECONDS = 300
    response = client.get(f"{API}/posts/")
    assert response.headers["Cache-Control"] == "public, max-age=300"


def test_errors_are_not_cached(client, blog):
    response = client.get(f"{API}/posts/missing/")
    assert "Cache-Control" not in response.headers
    assert "ETag" not in response.headers


def test_unchanged_response_is_not_modified(client, blog):
    etag = client.get(f"{API}/posts/").headers["ETag"]

    response = client.get(f"{API}/posts/", headers={"If-None-Match": etag})

    assert response.status_code == 304
    assert response.content == b""
    assert response.headers["ETag"] == etag
    assert response.headers["Cache-Control"] == "public, max-age=60"


def test_changed_response_has_a_new_etag(client, blog):
    etag = client.get(f"{API}/posts/").headers["ETag"]
    post = blog["maas"]
    post.title = "MAAS 4"
    post.save_revision().publish()

    response = client.get(f"{API}/posts/", headers={"If-None-Match": etag})

    assert response.status_code == 200
    assert response.headers["ETag"] != etag
