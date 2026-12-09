from pathlib import Path

import pytest
from wagtail.embeds import embeds
from wagtail.embeds.models import Embed

from assets.models import CmsRendition
from blog_api.tests.helpers import API, make_image

pytestmark = pytest.mark.django_db

VIDEO = "https://www.youtube.com/watch?v=abc"


def image_embed(image, image_format="fullwidth"):
    return (
        f'<embed embedtype="image" id="{image.pk}" '
        f'format="{image_format}" alt="A rack"/>'
    )


def body_of(client, slug):
    response = client.get(f"{API}/posts/{slug}/")
    assert response.status_code == 200, response.content
    return response.json()["body_html"]


def stored_files(settings):
    return sorted(Path(settings.MEDIA_ROOT).rglob("*"))


@pytest.fixture
def image():
    return make_image(size=(1600, 900))


@pytest.fixture(autouse=True)
def no_embed_provider_calls(monkeypatch):
    def fail(*args, **kwargs):
        raise AssertionError("an embed provider was called")

    monkeypatch.setattr(embeds, "get_finder_for_embed", fail)


def test_rich_text_image_has_an_absolute_src(client, make_post, image):
    make_post("Racks", body=[("rich_text", f"<p>{image_embed(image)}</p>")])

    html = body_of(client, "racks")

    rendition = CmsRendition.objects.get(image=image)
    assert rendition.filter_spec == "width-800"
    assert f'src="http://testserver{rendition.url}"' in html
    assert 'alt="A rack"' in html
    assert 'class="richtext-image full-width"' in html


def test_absolute_storage_urls_are_kept(client, make_post, image, settings):
    settings.MEDIA_URL = "https://assets.example.com/media/"
    make_post(
        "Racks",
        featured_image=image,
        body=[("rich_text", image_embed(image))],
    )

    response = client.get(f"{API}/posts/racks/").json()

    assert response["featured_image"]["url"].startswith(
        "https://assets.example.com/media/original_images/"
    )
    assert (
        'src="https://assets.example.com/media/images/'
        in (response["body_html"])
    )


def test_root_relative_links_become_absolute(client, make_post):
    make_post(
        "Links",
        body=[
            (
                "html",
                '<a href="/documents/1/spec.pdf">Spec</a>'
                "<img src='/media/logo.png'>"
                '<a href="//cdn.example.com/x.js">CDN</a>'
                '<a href="https://ubuntu.com/">Ubuntu</a>'
                '<a href="#top">Top</a>',
            )
        ],
    )

    assert body_of(client, "links") == (
        '<a href="http://testserver/documents/1/spec.pdf">Spec</a>'
        "<img src='http://testserver/media/logo.png'>"
        '<a href="//cdn.example.com/x.js">CDN</a>'
        '<a href="https://ubuntu.com/">Ubuntu</a>'
        '<a href="#top">Top</a>'
    )


def test_every_block_type_is_rendered_in_order(client, make_post):
    table = {
        "data": [["Release"], ["24.04"]],
        "first_row_is_table_header": True,
        "first_col_is_header": False,
        "table_caption": "",
    }
    make_post(
        "Blocks",
        body=[
            ("rich_text", "<p>Intro</p>"),
            ("table", table),
            ("html", "<div>Raw</div>"),
        ],
    )

    html = body_of(client, "blocks")

    assert html.startswith("<p>Intro</p>")
    assert "<table" in html and "24.04" in html
    assert html.endswith("<div>Raw</div>")


def test_publishing_makes_the_renditions(make_post, image):
    make_post(
        "Racks",
        body=[("rich_text", image_embed(image) + image_embed(image, "left"))],
    )

    assert sorted(
        CmsRendition.objects.filter(image=image).values_list(
            "filter_spec", flat=True
        )
    ) == ["width-500", "width-800"]


def test_reading_writes_nothing(client, make_post, image, settings):
    make_post("Racks", body=[("rich_text", image_embed(image))])
    renditions = list(CmsRendition.objects.values_list("pk", flat=True))
    files = stored_files(settings)

    body_of(client, "racks")
    client.get(f"{API}/posts/", {"include": "body"})

    assert list(CmsRendition.objects.values_list("pk", flat=True)) == (
        renditions
    )
    assert stored_files(settings) == files


def test_missing_rendition_uses_the_original(client, make_post, image):
    make_post("Racks", body=[("rich_text", image_embed(image))])
    CmsRendition.objects.all().delete()

    html = body_of(client, "racks")

    assert f'src="http://testserver{image.file.url}"' in html
    assert 'width="1600" height="900"' in html
    assert not CmsRendition.objects.exists()


def test_publishing_does_not_fetch_embeds(make_post):
    make_post(
        "Video",
        body=[("rich_text", f'<embed embedtype="media" url="{VIDEO}"/>')],
    )
    assert not Embed.objects.exists()


def test_missing_embed_is_a_link(client, make_post):
    make_post(
        "Video",
        body=[("rich_text", f'<embed embedtype="media" url="{VIDEO}"/>')],
    )

    assert body_of(client, "video") == f'<p><a href="{VIDEO}">{VIDEO}</a></p>'
    assert not Embed.objects.exists()


def test_stored_embed_is_rendered(client, make_post):
    Embed.objects.create(
        url=VIDEO,
        hash=embeds.get_embed_hash(VIDEO),
        type="video",
        html='<iframe src="https://www.youtube.com/embed/abc"></iframe>',
    )
    make_post(
        "Video",
        body=[("rich_text", f'<embed embedtype="media" url="{VIDEO}"/>')],
    )

    assert '<iframe src="https://www.youtube.com/embed/abc">' in body_of(
        client, "video"
    )
