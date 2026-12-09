import pytest

from blog.models import Author, Category, Group, Tag
from blog_api.tests.helpers import dated, grouped, tagged


@pytest.fixture
def blog(make_post):
    """Three live posts in two categories, and a draft.

    | Post        | Date  | Categories          | Tags          |
    |-------------|-------|---------------------|---------------|
    | maas-juju   | 1 Jan | canonical           | maas, juju    |
    | maas        | 2 Jan | canonical, ubuntu   | maas          |
    | juju        | 3 Jan | ubuntu              | juju, hidden  |
    """
    canonical = Category.objects.create(name="Canonical blog")
    ubuntu = Category.objects.create(name="Ubuntu tech blog")
    maas, juju, hidden = (
        Tag.objects.create(name=name) for name in ["MAAS", "Juju", "Hidden"]
    )
    ai = Group.objects.create(name="AI")
    jane = Author.objects.create(name="Jane", email="jane@example.com")

    posts = {
        "maas-juju": make_post(
            "MAAS and Juju",
            slug="maas-juju",
            publish_date=dated(1),
            categories=[canonical],
            tag_links=tagged(maas, juju),
            group_links=grouped(ai),
            author=jane,
        ),
        "maas": make_post(
            "MAAS",
            publish_date=dated(2),
            categories=[canonical, ubuntu],
            tag_links=tagged(maas),
            featured=True,
        ),
        "juju": make_post(
            "Juju",
            publish_date=dated(3),
            categories=[ubuntu],
            tag_links=tagged(juju, hidden),
        ),
    }
    make_post("Draft", live=False, categories=[canonical])
    return posts
