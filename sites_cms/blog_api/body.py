"""Post bodies as HTML, rendered without creating renditions or embeds.

Wagtail's own rich-text rendering makes a missing image rendition, and
fetches and stores a missing embed, the first time a body is shown. Reads
here use only what is stored: the original image when a rendition is
missing, a plain link when an embed is.

Renditions are made when a post is published (signals.py). Embeds are not
fetched then, so publishing, including the WordPress import, never calls
an embed provider. The editor stores an embed when it is inserted.
"""

import re
from functools import cache

from django.forms.utils import flatatt
from django.template.loader import render_to_string
from django.utils.html import format_html
from wagtail.embeds.embeds import get_embed_hash
from wagtail.embeds.models import Embed
from wagtail.embeds.rich_text import MediaEmbedHandler
from wagtail.images.formats import get_image_format
from wagtail.images.models import Filter
from wagtail.images.rich_text import ImageEmbedHandler
from wagtail.rich_text import features
from wagtail.rich_text.rewriters import (
    EmbedRewriter,
    LinkRewriter,
    MultiRuleRewriter,
)

# Root-relative src and href values, but not protocol-relative ones.
ROOT_RELATIVE_URL = re.compile(r"""\b(src|href)=(["'])(/(?!/)[^"']*)\2""")


class StoredRenditionImageHandler(ImageEmbedHandler):
    @classmethod
    def expand_db_attributes_many(cls, attrs_list):
        images = cls.get_many(attrs_list)
        return [
            image_html(image, attrs) if image else '<img alt="">'
            for attrs, image in zip(attrs_list, images, strict=True)
        ]


def image_html(image, attrs):
    image_format = get_image_format(attrs["format"])
    attributes = {"alt": attrs.get("alt", "")}
    if image_format.classname:
        attributes["class"] = image_format.classname
    spec = image.clean_filter_for_svg(Filter(image_format.filter_spec))
    try:
        return image.find_existing_rendition(spec).img_tag(attributes)
    except image.get_rendition_model().DoesNotExist:
        return format_html(
            '<img src="{}" width="{}" height="{}"{}>',
            image.file.url,
            image.width,
            image.height,
            flatatt(attributes),
        )


class StoredEmbedHandler(MediaEmbedHandler):
    @classmethod
    def expand_db_attributes_many(cls, attrs_list):
        urls = [attrs["url"] for attrs in attrs_list]
        hashes = {url: get_embed_hash(url) for url in urls}
        embeds = Embed.objects.in_bulk(hashes.values(), field_name="hash")
        return [embed_html(url, embeds.get(hashes[url])) for url in urls]


def embed_html(url, embed):
    if embed is None:
        return format_html('<p><a href="{0}">{0}</a></p>', url)
    return render_to_string(
        "wagtailembeds/embed_frontend.html", {"embed": embed}
    )


@cache
def read_only_rewriter():
    """Wagtail's front-end rich-text rewriter, with read-only embeds."""
    link_types = features.get_link_types()
    embed_types = {
        **features.get_embed_types(),
        "image": StoredRenditionImageHandler,
        "media": StoredEmbedHandler,
    }
    return MultiRuleRewriter(
        [
            LinkRewriter(
                bulk_rules={
                    name: handler.expand_db_attributes_many
                    for name, handler in link_types.items()
                }
            ),
            EmbedRewriter(
                bulk_rules={
                    name: handler.expand_db_attributes_many
                    for name, handler in embed_types.items()
                }
            ),
        ]
    )


def render_block(block):
    if block.block_type == "rich_text":
        return read_only_rewriter()(block.value.source)
    return str(block.render())


def render_body(post, request):
    """The body as HTML, block by block, with absolute file URLs."""
    html = "".join(render_block(block) for block in post.body)
    host = request.build_absolute_uri("/").rstrip("/")
    return ROOT_RELATIVE_URL.sub(rf"\1=\2{host}\3\2", html)


def make_renditions(post):
    """Make the rich-text image renditions the body uses."""
    # Renders only image embeds, the usual way. Other embeds are dropped.
    render_images = EmbedRewriter(
        bulk_rules={"image": ImageEmbedHandler.expand_db_attributes_many}
    )
    for block in post.body:
        if block.block_type == "rich_text":
            render_images(block.value.source)
