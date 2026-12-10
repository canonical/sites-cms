import pytest

BLOG_OPERATIONS = {
    "/api/v3/blog/posts/": "blog_posts",
    "/api/v3/blog/posts/{slug}/": "blog_post",
    "/api/v3/blog/posts/{slug}/related/": "blog_related_posts",
    "/api/v3/blog/sitemap/": "blog_sitemap",
    "/api/v3/blog/categories/{slug}/": "blog_category",
    "/api/v3/blog/groups/{slug}/": "blog_group",
    "/api/v3/blog/tags/{slug}/": "blog_tag",
    "/api/v3/blog/authors/{slug}/": "blog_author",
}


@pytest.fixture
def openapi(client):
    response = client.get("/api/v3/openapi.json")
    assert response.status_code == 200
    return response.json()


def test_blog_operations_are_documented(openapi):
    blog_paths = {
        path: methods
        for path, methods in openapi["paths"].items()
        if path.startswith("/api/v3/blog/")
    }

    assert {
        path: methods["get"]["operationId"]
        for path, methods in blog_paths.items()
    } == BLOG_OPERATIONS
    assert all(set(methods) == {"get"} for methods in blog_paths.values())


@pytest.mark.django_db
def test_writes_are_not_allowed(client):
    response = client.post("/api/v3/blog/posts/")
    assert response.status_code == 405
