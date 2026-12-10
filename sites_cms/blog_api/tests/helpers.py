from datetime import UTC, datetime

from wagtail.images.tests.utils import get_test_image_file

from assets.models import CmsImage
from blog.models import BlogPageGroup, BlogPageTag

API = "/api/v3/blog"


def dated(day, hour=12):
    return datetime(2026, 1, day, hour, tzinfo=UTC)


# Assigning a list leaves sort_order unset, so the order would be lost.
def tagged(*tags):
    return [BlogPageTag(tag=tag, sort_order=i) for i, tag in enumerate(tags)]


def grouped(*groups):
    return [
        BlogPageGroup(group=group, sort_order=i)
        for i, group in enumerate(groups)
    ]


def make_image(title="Racks", alt="Racks", size=(1280, 720)):
    return CmsImage.objects.create(
        title=title, description=alt, file=get_test_image_file(size=size)
    )


def slugs(response):
    assert response.status_code == 200, response.content
    body = response.json()
    items = body["items"] if isinstance(body, dict) else body
    return [item["slug"] for item in items]
