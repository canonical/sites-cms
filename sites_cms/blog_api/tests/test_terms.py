import pytest

from blog.models import Author, Category, Group, Tag
from blog_api.tests.helpers import API, make_image

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize(
    "model, path", [(Category, "categories"), (Tag, "tags")]
)
def test_term_by_slug(client, model, path):
    model.objects.create(name="Cloud", description="All about cloud")

    response = client.get(f"{API}/{path}/cloud/")

    assert response.json() == {
        "slug": "cloud",
        "name": "Cloud",
        "description": "All about cloud",
    }


def test_group_has_its_parents_slug(client):
    ai = Group.objects.create(name="AI")
    Group.objects.create(name="Kubeflow", parent=ai)

    assert client.get(f"{API}/groups/kubeflow/").json() == {
        "slug": "kubeflow",
        "name": "Kubeflow",
        "description": "",
        "parent": "ai",
    }
    assert client.get(f"{API}/groups/ai/").json()["parent"] is None


def test_author_never_shows_email_or_account(client, admin_user):
    Author.objects.create(
        name="Jane",
        email="jane@example.com",
        user=admin_user,
        job_title="Engineer",
        photo=make_image(title="Jane", alt="Jane", size=(100, 100)),
    )

    body = client.get(f"{API}/authors/jane/").json()

    assert set(body) == {"slug", "name", "job_title", "bio", "photo"}
    assert body["photo"]["alt"] == "Jane"
    assert "jane@example.com" not in str(body)


@pytest.mark.parametrize("path", ["categories", "groups", "tags", "authors"])
def test_unknown_slug_is_not_found(client, path):
    assert client.get(f"{API}/{path}/nobody/").status_code == 404
