from datetime import UTC, datetime

import pytest

from blog_api.tests.helpers import API, slugs

pytestmark = pytest.mark.django_db


def listed(client, params):
    return slugs(client.get(f"{API}/posts/", params))


@pytest.mark.parametrize(
    "params, expected",
    [
        ({"category": "canonical-blog"}, ["maas", "maas-juju"]),
        (
            {"category": ["canonical-blog", "ubuntu-tech-blog"]},
            ["juju", "maas", "maas-juju"],
        ),
        ({"tag": "juju"}, ["juju", "maas-juju"]),
        ({"tag": ["juju", "maas"]}, ["juju", "maas", "maas-juju"]),
        ({"group": "ai"}, ["maas-juju"]),
        ({"tag_exclude": "hidden"}, ["maas", "maas-juju"]),
        ({"tag_exclude": ["hidden", "maas"]}, []),
        ({"author": "jane"}, ["maas-juju"]),
        ({"featured": "true"}, ["maas"]),
        ({"featured": "false"}, ["juju", "maas-juju"]),
        (
            {"category": "canonical-blog", "tag_exclude": "maas"},
            [],
        ),
        ({"category": "canonical-blog", "tag": "juju"}, ["maas-juju"]),
        ({"category": "ubuntu-tech-blog", "featured": "true"}, ["maas"]),
    ],
)
def test_filter(client, blog, params, expected):
    assert listed(client, params) == expected


def test_exclude_by_id(client, blog):
    params = {"exclude": [blog["maas"].pk, blog["juju"].pk]}
    assert listed(client, params) == ["maas-juju"]


def test_after_is_inclusive_and_before_exclusive_in_utc(client, make_post):
    for title, day, hour, minute in [
        ("End of the 1st", 1, 23, 59),
        ("Start of the 2nd", 2, 0, 0),
        ("End of the 2nd", 2, 23, 59),
        ("Start of the 3rd", 3, 0, 0),
    ]:
        make_post(
            title,
            publish_date=datetime(2026, 1, day, hour, minute, tzinfo=UTC),
        )

    params = {"after": "2026-01-02", "before": "2026-01-03"}

    assert listed(client, params) == ["end-of-the-2nd", "start-of-the-2nd"]


@pytest.mark.parametrize("name", ["category", "tag", "group", "author"])
def test_unknown_inclusion_slug_matches_nothing(client, blog, name):
    response = client.get(f"{API}/posts/", {name: "webinars"})
    assert response.status_code == 200
    assert response.json()["count"] == 0


def test_unknown_exclusion_slug_has_no_effect(client, blog):
    params = {"category": "canonical-blog", "tag_exclude": "langkr"}
    assert listed(client, params) == ["maas", "maas-juju"]


@pytest.mark.parametrize(
    "params, parameter",
    [
        ({"tags": "maas"}, "tags"),
        ({"after": "yesterday"}, "after"),
        ({"featured": "maybe"}, "featured"),
        ({"exclude": "abc"}, "exclude"),
        ({"include": "everything"}, "include"),
    ],
)
def test_bad_parameter_is_rejected(client, blog, params, parameter):
    response = client.get(f"{API}/posts/", params)

    assert response.status_code == 422
    assert response.headers["Content-Type"] == "application/problem+json"
    (error,) = response.json()["errors"]
    assert parameter in error["loc"]


@pytest.mark.parametrize(
    "path, params, parameter",
    [
        ("sitemap/", {"limit": 5}, "limit"),
        ("posts/maas/", {"author": "jane"}, "author"),
        ("posts/maas/", {"featured": "true"}, "featured"),
        ("posts/maas/related/", {"after": "2026-01-01"}, "after"),
        ("sitemap/", {"exclude": "1"}, "exclude"),
    ],
)
def test_parameter_of_another_operation_is_rejected(
    client, blog, path, params, parameter
):
    response = client.get(f"{API}/{path}", params)
    assert response.status_code == 422
    assert response.json()["errors"][0]["loc"] == ["query", parameter]


def test_accepted_parameters_match_the_documented_ones(client):
    """Each operation rejects exactly what its OpenAPI entry leaves out."""
    paths = client.get("/api/v3/openapi.json").json()["paths"]
    for path, methods in paths.items():
        if not path.startswith(API):
            continue
        documented = {
            parameter["name"]
            for parameter in methods["get"]["parameters"]
            if parameter["in"] == "query"
        }
        url = path.replace("{slug}", "any")
        for name in documented:
            response = client.get(url, {name: "1"})
            assert response.status_code != 422 or (
                response.json()["errors"][0]["type"] != "unknown_parameter"
            ), (path, name)
        response = client.get(url, {"undocumented": "1"})
        assert response.status_code == 422, path
