import pytest
import requests

from tools.wordpress_migration.convert import convert, round_trip, signature
from tools.wordpress_migration.references import upload_key
from tools.wordpress_migration.tests.conftest import UPLOADS, fixture

RACK = f"{UPLOADS}/2024/01/rack.png"


class Resolver:
    """Media 500 is CMS image 42; rack.png is its file."""

    def image(self, media_id=None, url=None):
        if media_id == 500 or upload_key(url) == "2024/01/rack.png":
            return 42, "Library alt"
        return None

    def file_url(self, url):
        key = upload_key(url)
        if key and key.startswith("2024/01/rack"):
            return "/media/original_images/rack.png"
        return None


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("conversion used the network")

    monkeypatch.setattr(requests.Session, "request", refuse)


def blocks(html):
    return convert(html, Resolver()).blocks


def only(html):
    result = convert(html, Resolver())
    assert not result.holds, result.holds
    assert len(result.blocks) == 1, result.blocks
    return result.blocks[0]


def test_plain_article_is_rich_text_only():
    result = convert(
        '<h2 class="wp-block-heading">Why</h2>'
        "<p>Text with <strong>bold</strong>"
        ' and <a href="https://ubuntu.com">a link</a>.</p>'
        '<ul class="wp-block-list"><li>One</li><li>Two</li></ul>'
    )
    assert [kind for kind, _ in result.blocks] == ["rich_text"]
    assert not result.holds and not result.html_reasons
    assert 'class="' not in result.blocks[0][1]


@pytest.mark.parametrize(
    ("source", "stored"), [("h1", "h2"), ("h5", "h4"), ("h6", "h4")]
)
def test_heading_levels_map_to_the_enabled_ones(source, stored):
    kind, value = only(f"<{source}>Title</{source}>")
    assert (kind, value) == ("rich_text", f"<{stored}>Title</{stored}>")


def test_google_docs_spans_are_harmless():
    kind, value = only('<p><span style="font-weight: 400;">Plain</span></p>')
    assert (kind, value) == ("rich_text", "<p>Plain</p>")


def test_a_styled_span_goes_to_html():
    result = convert('<p><span style="color: red">Red</span></p>')
    assert result.blocks[0][0] == "html"
    assert result.html_reasons == {"style:span": 1}


@pytest.mark.parametrize(
    ("classes", "image_format"),
    [
        ("alignleft", "left"),
        ("alignright", "right"),
        ("alignnone size-full", "fullwidth"),
    ],
)
def test_supported_image_alignments(classes, image_format):
    kind, value = only(
        f'<p><img class="wp-image-500 {classes}" src="{RACK}" alt="Rack"></p>'
    )
    assert kind == "rich_text"
    assert value == (
        f'<embed embedtype="image" id="42" format="{image_format}" '
        'alt="Rack"/>'
    )


def test_empty_alt_is_kept_and_absent_alt_uses_the_library():
    empty = only(f'<img class="wp-image-500" src="{RACK}" alt="">')[1]
    absent = only(f'<img class="wp-image-500" src="{RACK}">')[1]
    assert 'alt=""' in empty
    assert 'alt="Library alt"' in absent


def test_a_simple_caption_follows_the_image_and_is_not_alt_text():
    kind, value = only(
        f'<figure class="wp-block-image size-large"><img class="wp-image-500"'
        f' src="{RACK}" alt="Rack"><figcaption class="wp-element-caption">'
        "Our servers</figcaption></figure>"
    )
    assert value.endswith("<p>Our servers</p>")
    assert 'alt="Rack"' in value


def test_classic_caption_wrapper_is_an_image():
    kind, value = only(
        f'<div id="attachment_500" class="wp-caption alignright">'
        f'<img class="wp-image-500" src="{RACK}" alt="Rack">'
        '<p class="wp-caption-text">Caption</p></div>'
    )
    assert 'format="right"' in value


@pytest.mark.parametrize(
    ("html", "reason"),
    [
        (
            f'<p><img class="wp-image-500 aligncenter" src="{RACK}"></p>',
            "image:centred",
        ),
        (
            f'<p><a href="https://ubuntu.com"><img class="wp-image-500" '
            f'src="{RACK}"></a></p>',
            "image:linked",
        ),
    ],
)
def test_centred_and_linked_images_stay_html_with_cms_urls(html, reason):
    result = convert(html, Resolver())
    kind, value = result.blocks[0]
    assert kind == "html" and result.html_reasons == {reason: 1}
    assert "/media/original_images/rack.png" in value
    assert "admin.insights" not in value


def test_supported_youtube_video_becomes_a_media_embed():
    kind, value = only(fixture("embed")["content"]["rendered"])
    assert value == (
        '<embed embedtype="media" '
        'url="https://www.youtube.com/watch?v=dQw4w9WgXcQ"/>'
    )


def test_video_with_player_options_stays_html():
    result = convert(
        '<iframe src="https://www.youtube.com/embed/dQw4w9WgXcQ?start=30">'
        "</iframe>"
    )
    assert result.blocks[0][0] == "html"
    assert result.html_reasons == {"embed:unsupported": 1}


def test_unknown_video_provider_is_held_and_not_put_in_the_page():
    result = convert(
        '<p>Watch:</p><iframe src="https://tracker.example/player"></iframe>'
    )
    assert result.holds == ["unsafe:iframe-provider"]
    assert "tracker.example" not in str(result.blocks)


@pytest.mark.parametrize(
    "html",
    [
        "<script>alert(1)</script>",
        '<p onclick="steal()">Hi</p>',
        '<a href="javascript:steal()">Hi</a>',
        "<form><input name=q></form>",
    ],
)
def test_unsafe_markup_is_held_outside_the_page(html):
    result = convert(html)
    assert result.holds and result.holds[0].startswith("unsafe:")
    assert all(kind != "html" for kind, _ in result.blocks)
    assert "steal" not in str(result.blocks) and "script" not in str(
        result.blocks
    )


def test_button_markup_stays_unchanged_in_html():
    result = convert(fixture("button")["content"]["rendered"])
    kinds = [kind for kind, _ in result.blocks]
    assert kinds == ["rich_text", "html"]
    assert result.blocks[1][1] == (
        '<p><a class="p-button--positive" '
        'href="https://ubuntu.com/download">Download Ubuntu</a></p>'
    )
    assert result.html_reasons == {"class:p-button--positive": 1}


def test_round_trip_detects_a_dropped_class():
    html = '<p><a class="p-button" href="https://ubuntu.com">Go</a></p>'
    assert 'class="p-button"' not in round_trip(html)


def test_round_trip_ignores_harmless_differences():
    html = "<p><strong>a</strong><br/>b <em>c</em></p><hr/>"
    assert signature(round_trip(html)) == signature(html)


def test_tables_keep_headers_captions_and_boundaries():
    result = convert(fixture("table")["content"]["rendered"])
    kinds = [kind for kind, _ in result.blocks]
    assert kinds == ["table", "html"]
    table = result.blocks[0][1]
    assert table == {
        "data": [["Release", "Status"], ["24.04", "Supported"]],
        "table_header_choice": "row",
        "first_row_is_table_header": True,
        "first_col_is_header": False,
        "table_caption": "Ubuntu releases",
    }
    assert '<a href="https://ubuntu.com">Ubuntu</a>' in result.blocks[1][1]
    assert result.html_reasons == {"table:formatted-cell": 1}


def test_column_headers_and_adjacent_tables_stay_separate():
    table = (
        "<table><tr><th>CPU</th><td>8</td></tr>"
        "<tr><th>RAM</th><td>16</td></tr></table>"
    )
    result = convert(table + table)
    assert [kind for kind, _ in result.blocks] == ["table", "table"]
    assert result.blocks[0][1]["table_header_choice"] == "column"
    assert result.blocks[0][1]["first_col_is_header"] is True


def test_merged_cells_stay_html():
    result = convert(
        '<table><tr><td colspan="2">Wide</td></tr><tr><td>a</td><td>b</td>'
        "</tr></table>"
    )
    assert result.blocks[0][0] == "html"
    assert result.html_reasons == {"table:merged-cells": 1}


def test_table_block_saves_and_renders(db):
    from wagtail.blocks import StreamBlock

    from blog.models import BODY_BLOCKS

    table = convert(fixture("table")["content"]["rendered"]).blocks[0][1]
    stream = StreamBlock(BODY_BLOCKS)
    value = stream.to_python([{"type": "table", "value": table}])
    stream.clean(value)
    html = stream.render(value)
    assert '<th scope="col"' in html and "<caption>Ubuntu releases" in html


def test_upload_links_point_at_the_cms_and_unknown_ones_are_listed():
    result = convert(
        f'<p><a href="{RACK}">Full size</a> and '
        f'<a href="{UPLOADS}/2019/01/gone.pdf">gone</a></p>',
        Resolver(),
    )
    kind, value = result.blocks[0]
    assert kind == "rich_text"
    assert 'href="/media/original_images/rack.png"' in value
    assert f'href="{UPLOADS}/2019/01/gone.pdf"' in value
    assert result.unresolved == [{"kind": "upload", "key": "2019/01/gone.pdf"}]


def test_unresolved_image_keeps_its_reference_and_alt_text():
    html = f'<p><img src="{UPLOADS}/2019/01/gone.png" alt="Diagram"></p>'
    result = convert(html, Resolver())
    assert result.blocks == [("html", html)]
    assert result.html_reasons == {"image:unresolved": 1}
    assert result.unresolved == [{"kind": "upload", "key": "2019/01/gone.png"}]


def test_srcset_of_a_mapped_image_collapses_to_the_cms_file():
    result = convert(
        f'<p><img class="wp-image-500 aligncenter" src="{RACK}" '
        f'srcset="{RACK} 1024w, {UPLOADS}/2024/01/rack-300x200.png 300w" '
        'sizes="100vw"></p>',
        Resolver(),
    )
    value = result.blocks[0][1]
    assert "srcset" not in value and "sizes" not in value


def test_preformatted_code_keeps_its_whitespace():
    code = "<pre>def f():\n    return 1\n</pre>"
    result = convert(code)
    assert result.blocks == [("html", code)] and not result.holds


def test_dropped_text_holds_the_article(monkeypatch):
    from tools.wordpress_migration import convert as module

    original = module.rich_html

    def lose_a_sentence(node, resolver, unresolved):
        return original(node, resolver, unresolved).replace(" Second.", "")

    monkeypatch.setattr(module, "rich_html", lose_a_sentence)
    result = convert("<p>First. Second.</p>")
    assert result.holds == ["text changed in conversion"]


def test_stray_inline_content_is_wrapped_in_a_paragraph():
    kind, value = only("Loose <strong>text</strong>\n")
    assert (kind, value) == (
        "rich_text",
        "<p>Loose <strong>text</strong>\n</p>",
    )


def test_line_breaks_in_rich_text_use_the_storage_format():
    kind, value = only("<p>One<br>Two</p>")
    assert (kind, value) == ("rich_text", "<p>One<br/>Two</p>")


def test_new_tab_links_are_rich_text_but_nofollow_is_kept():
    new_tab = only(
        '<p><a href="https://ubuntu.com" target="_blank" '
        'rel="noreferrer noopener">Ubuntu</a></p>'
    )
    assert new_tab == (
        "rich_text",
        '<p><a href="https://ubuntu.com">Ubuntu</a></p>',
    )
    result = convert('<p><a href="https://x.example" rel="nofollow">x</a></p>')
    assert result.html_reasons == {"attribute:a.rel": 1}


def test_escaped_markup_in_code_stays_escaped():
    code = "<pre>sudo pro attach &lt;token&gt; &lt;script&gt;</pre>"
    result = convert(code)
    assert result.blocks == [("html", code)] and not result.holds


def test_a_video_shown_as_a_link_becomes_an_embed_without_a_hold():
    result = convert(
        '<figure class="wp-block-embed is-provider-youtube"><div '
        'class="wp-block-embed__wrapper">\nhttps://www.youtube.com/watch?v='
        "dQw4w9WgXcQ\n</div></figure><p>After.</p>"
    )
    assert not result.holds
    assert 'embedtype="media"' in result.blocks[0][1]
