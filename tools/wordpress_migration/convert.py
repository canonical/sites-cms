"""Converting WordPress's rendered HTML into the blog's three body blocks.

Each top-level node becomes rich text, a table or an HTML block. Rich text
is checked by a round trip through the editor's converter; anything that
changes meaning falls back to HTML. Unsafe markup is never put in a page.
"""

import copy
import re
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass, field
from functools import cache
from html import escape
from unittest import mock
from urllib.parse import parse_qsl, urlsplit

from bs4 import BeautifulSoup, Comment, NavigableString, Tag
from bs4.dammit import EntitySubstitution
from bs4.formatter import HTMLFormatter

from tools.wordpress_migration.references import (
    SRCSET_ATTRIBUTES,
    srcset_urls,
    upload_key,
    wp_image_id,
)

RICH_BLOCKS = {"p", "h1", "h2", "h3", "h4", "h5", "h6", "ul", "ol"}
RICH_BLOCKS |= {"blockquote", "hr"}
HEADINGS = {"h1": "h2", "h5": "h4", "h6": "h4"}
MARKS = {"strong": "b", "b": "b", "em": "i", "i": "i", "code": "code"}
MARKS |= {"sup": "sup", "sub": "sub"}
RICH_INLINE = set(MARKS) | {"a", "br", "span"}
RICH_CHILDREN = {
    "ul": {"li", "ul", "ol"},
    "ol": {"li", "ul", "ol"},
    "blockquote": {"p"},
}
# Markup that rich text drops without changing meaning. Tuned on the
# sample: see the report's HTML reasons.
HARMLESS_CLASSES = {
    "wp-block-heading",
    "wp-block-list",
    "wp-block-paragraph",
    "wp-block-quote",
    "wp-block-separator",
    "has-alpha-channel-opacity",
    "is-layout-flow",
    "wp-block-quote-is-layout-flow",
}
# WordPress's "open in new tab". Rich text cannot hold it, and dropping it
# leaves the link working. rel="nofollow" is meaningful and is kept.
HARMLESS_LINK_TARGETS = {"_blank"}
HARMLESS_REL = {"noopener", "noreferrer"}
HARMLESS_STYLES = {"font-weight:400"}
TABLE_CLASSES = {"wp-block-table", "has-fixed-layout"}
IMAGE_CLASSES = {"wp-block-image", "size-full", "size-large"}
IMAGE_CLASSES |= {"alignleft", "alignright", "alignnone", "wp-caption"}
IMAGE_CLASSES |= {"wp-caption-text", "wp-element-caption"}
ALIGNMENTS = {"alignleft": "left", "alignright": "right"}

SAFE_TAGS = RICH_BLOCKS | RICH_INLINE | {"li", "div", "figure"}
SAFE_TAGS |= {"figcaption", "img", "picture", "source", "table", "thead"}
SAFE_TAGS |= {"tbody", "tfoot", "tr", "td", "th", "caption", "col"}
SAFE_TAGS |= {"colgroup", "pre", "abbr", "cite", "del", "ins", "kbd"}
SAFE_TAGS |= {"mark", "q", "s", "samp", "small", "u", "var", "dl", "dt"}
SAFE_TAGS |= {"dd", "details", "summary", "time", "video", "audio"}
SAFE_TAGS |= {"track", "wbr", "center", "font", "strike", "big", "tt"}
SAFE_TAGS |= {"section", "article", "aside", "header", "footer", "iframe"}
URL_ATTRIBUTES = {"href", "src", "poster", "cite", "action", "formaction"}
SAFE_SCHEMES = {"", "http", "https", "mailto", "tel"}
IFRAME_HOSTS = {
    "www.youtube.com",
    "youtube.com",
    "www.youtube-nocookie.com",
    "youtube-nocookie.com",
    "player.vimeo.com",
}
YOUTUBE_HOSTS = {"www.youtube.com", "youtube.com", "www.youtube-nocookie.com"}
YOUTUBE_ID = re.compile(r"^/embed/([A-Za-z0-9_-]{11})$")
WHITESPACE = re.compile(r"\s+")


class SourceOrder(HTMLFormatter):
    """Write attributes in source order, and void elements as in HTML."""

    def attributes(self, tag):
        return list(tag.attrs.items())


AS_WRITTEN = SourceOrder(
    entity_substitution=EntitySubstitution.substitute_xml,
    void_element_close_prefix="",
)


def html_of(node):
    return node.decode(formatter=AS_WRITTEN)


@dataclass
class Conversion:
    blocks: list = field(default_factory=list)
    html_reasons: Counter = field(default_factory=Counter)
    holds: list = field(default_factory=list)
    unresolved: list = field(default_factory=list)
    # Visible source text an embed intentionally replaces.
    replaced_text: list = field(default_factory=list)


class NoResolver:
    """Resolves nothing. Used when only the shape of a body matters."""

    def image(self, media_id=None, url=None):
        return None

    def file_url(self, url):
        return None


class Fallback(Exception):
    """A node cannot be the block tried; the reason is counted."""


# Safety --------------------------------------------------------------------


def elements(node):
    if isinstance(node, Tag):
        yield node
        yield from node.find_all(True)


def unsafe_reason(node):
    for element in elements(node):
        if element.name not in SAFE_TAGS:
            return f"unsafe:{element.name}"
        for name, value in element.attrs.items():
            if name.startswith("on"):
                return "unsafe:event-attribute"
            values = value if isinstance(value, list) else [value]
            if name in URL_ATTRIBUTES and not all(map(safe_url, values)):
                return "unsafe:url"
            if name in SRCSET_ATTRIBUTES and not all(
                map(safe_url, srcset_urls(value))
            ):
                return "unsafe:url"
            if name == "style" and re.search(
                r"expression|javascript:|url\(|@import", value, re.I
            ):
                return "unsafe:style"
        if element.name == "iframe":
            if urlsplit(element.get("src", "")).hostname not in IFRAME_HOSTS:
                return "unsafe:iframe-provider"
    return None


def safe_url(url):
    return urlsplit(url.strip()).scheme.lower() in SAFE_SCHEMES


# Upload URLs ---------------------------------------------------------------


def rewrite_urls(node, resolver, unresolved):
    """Point upload URLs at the CMS copies. Unknown ones stay as they are."""
    for element in elements(node):
        for name in ("src", "href", "poster", "data-src"):
            url = element.get(name)
            if url and upload_key(url):
                new = resolver.file_url(url)
                if new:
                    element[name] = new
                else:
                    note_unresolved(unresolved, url)
        for name in SRCSET_ATTRIBUTES:
            if element.get(name):
                rewrite_srcset(element, name, resolver, unresolved)


def rewrite_srcset(element, name, resolver, unresolved):
    entries, changed = [], False
    for entry in element[name].split(","):
        url, _, size = entry.strip().partition(" ")
        new = resolver.file_url(url) if upload_key(url) else None
        if upload_key(url) and not new:
            note_unresolved(unresolved, url)
        changed |= bool(new)
        entries.append((new or url, size))
    if changed and len({url for url, _ in entries}) == 1:
        # Every size now points at the one CMS original.
        del element[name]
        element.attrs.pop("sizes", None)
    else:
        element[name] = ", ".join(f"{u} {s}".strip() for u, s in entries)


def note_unresolved(unresolved, url):
    key = upload_key(url)
    if not any(item["key"] == key for item in unresolved):
        unresolved.append({"kind": "upload", "key": key})


# Rich text -----------------------------------------------------------------


def classes(element):
    return set(element.get("class") or [])


def harmless_style(element):
    style = element.get("style", "").replace(" ", "").rstrip(";").lower()
    return not style or style in HARMLESS_STYLES


def rich_html(node, resolver, unresolved):
    """Rich text storage HTML for a node, or raise Fallback."""
    if node.name not in RICH_BLOCKS:
        raise Fallback(f"tag:{node.name}")
    allowed_children = RICH_CHILDREN.get(node.name, set()) | RICH_INLINE
    node = copy.copy(node)
    for element in list(elements(node)):
        if element is not node and element.name not in allowed_children:
            raise Fallback(f"tag:{element.name}")
        extra = classes(element) - HARMLESS_CLASSES
        if extra:
            raise Fallback(f"class:{sorted(extra)[0]}")
        if not harmless_style(element):
            raise Fallback(f"style:{element.name}")
        if element.name == "a":
            drop_harmless_link_attributes(element)
        allowed = {"href"} if element.name == "a" else set()
        other = set(element.attrs) - allowed - {"class", "style"}
        if other:
            raise Fallback(f"attribute:{element.name}.{sorted(other)[0]}")
        if element.name == "a" and not element.get("href"):
            raise Fallback("attribute:a.no-href")
        element.attrs.pop("class", None)
        element.attrs.pop("style", None)
        if element.name == "span":
            element.unwrap()
        elif element.name in HEADINGS:
            element.name = HEADINGS[element.name]
    quoted = [c for c in node.children if getattr(c, "name", None)]
    if (
        node.name == "blockquote"
        and len(quoted) == 1
        and quoted[0].name == "p"
    ):
        quoted[0].unwrap()
    rewrite_urls(node, resolver, unresolved)
    # Wagtail's storage format closes void elements: <br/>.
    return str(node)


def drop_harmless_link_attributes(link):
    if link.get("target") in HARMLESS_LINK_TARGETS:
        del link["target"]
    if set(link.get("rel") or []) <= HARMLESS_REL:
        link.attrs.pop("rel", None)


@cache
def editor_converter():
    from wagtail.admin.rich_text.converters.contentstate import (
        ContentstateConverter,
    )

    from blog.models import RICH_TEXT_FEATURES

    return ContentstateConverter(features=RICH_TEXT_FEATURES)


@contextmanager
def offline_editor():
    """The editor round trip without network, database or renditions."""
    from wagtail.admin.rich_text.converters.contentstate_models import Entity

    def image(self, name, attrs, state, contentstate):
        data = {k: attrs.get(k) for k in ("id", "alt", "format")}
        return Entity("IMAGE", "IMMUTABLE", {**data, "src": ""})

    def media(self, name, attrs, state, contentstate):
        return Entity("EMBED", "IMMUTABLE", {"url": attrs["url"]})

    with (
        mock.patch(
            "wagtail.images.rich_text.contentstate."
            "ImageElementHandler.create_entity",
            image,
        ),
        mock.patch(
            "wagtail.embeds.rich_text.contentstate."
            "MediaEmbedElementHandler.create_entity",
            media,
        ),
    ):
        yield


def round_trip(html):
    converter = editor_converter()
    with offline_editor():
        return converter.to_database_format(
            converter.from_database_format(html)
        )


def signature(html):
    """What a reader gets from rich text: text, marks, links and media."""
    tokens = []

    def walk(node, marks):
        for child in node.children:
            if isinstance(child, NavigableString):
                tokens.append(("text", str(child), marks))
            elif child.name == "br":
                tokens.append(("br",))
            elif child.name in MARKS:
                walk(child, marks | {MARKS[child.name]})
            elif child.name == "a":
                walk(child, marks | {("a", child.get("href"))})
            elif child.name == "embed":
                keys = ("embedtype", "id", "format", "url")
                attrs = tuple(child.get(key) for key in keys)
                tokens.append(("embed", attrs, child.get("alt") or ""))
            else:
                tokens.append(("open", child.name))
                walk(child, marks)
                tokens.append(("close", child.name))

    walk(BeautifulSoup(html, "html.parser"), frozenset())
    merged = []
    for token in tokens:
        if token[0] == "text" and merged and merged[-1][0] == "text":
            if merged[-1][2] == token[2]:
                merged[-1] = ("text", merged[-1][1] + token[1], token[2])
                continue
        merged.append(token)
    result = []
    for token in merged:
        if token[0] == "text":
            text = WHITESPACE.sub(" ", token[1]).strip()
            if text:
                result.append(("text", text, token[2]))
        elif token == ("close", "p") and result[-1:] == [("open", "p")]:
            # The editor wraps media in empty paragraphs; they show nothing.
            result.pop()
        else:
            result.append(token)
    return result


def checked_rich(html):
    try:
        converted = round_trip(html)
    except Exception as error:  # noqa: BLE001 - the editor cannot read it
        raise Fallback("round-trip-error") from error
    if signature(converted) != signature(html):
        raise Fallback("round-trip")
    return html


# Images and video ----------------------------------------------------------


def only_child(node, names):
    children = [
        child
        for child in node.children
        if not (isinstance(child, NavigableString) and not child.strip())
    ]
    if len(children) == 1 and getattr(children[0], "name", None) in names:
        return children[0]
    return None


def find_image(node):
    """(img, link, caption, wrapper classes) if a node is just an image."""
    wrapper, caption, inner = set(), None, node
    if node.name == "figure" or "wp-caption" in classes(node):
        inner = copy.copy(node)
        caption = inner.find("figcaption") or inner.find(
            class_="wp-caption-text"
        )
        if caption is not None:
            caption.extract()
        wrapper = classes(node)
    elif node.name not in ("p", "img"):
        return None
    if inner.name == "img":
        return inner, None, caption, wrapper
    child = only_child(inner, {"img", "a"})
    if child is None:
        return None
    if child.name == "img":
        return child, None, caption, wrapper
    image = only_child(child, {"img"})
    if image is None:
        return None
    return image, child, caption, wrapper


def image_block(found, resolver, node):
    img, link, caption, wrapper = found
    media_id = wp_image_id(img)
    ref = resolver.image(media_id=media_id, url=img.get("src"))
    if ref is None:
        # The HTML fallback keeps the original reference and records it.
        raise Fallback("image:unresolved")
    if link is not None:
        raise Fallback("image:linked")
    all_classes = classes(img) | wrapper
    alignment = [ALIGNMENTS[c] for c in all_classes if c in ALIGNMENTS]
    if "aligncenter" in all_classes:
        raise Fallback("image:centred")
    sizes = {c for c in all_classes if c.startswith("size-")}
    if sizes - IMAGE_CLASSES:
        raise Fallback("image:sized")
    other = {
        c
        for c in all_classes - IMAGE_CLASSES - {"aligncenter"}
        if not c.startswith(("wp-image-", "attachment_"))
    }
    if other:
        raise Fallback(f"image:class:{sorted(other)[0]}")
    if img.get("style") or (node.get("style") if node is not img else None):
        raise Fallback("image:style")
    caption_text = ""
    if caption is not None:
        if caption.find(True):
            raise Fallback("image:caption-markup")
        caption_text = caption.get_text().strip()
    image_format = alignment[0] if alignment else "fullwidth"
    alt = img.get("alt")
    if alt is None:
        alt = ref[1]
    html = (
        f'<embed embedtype="image" id="{ref[0]}" '
        f'format="{image_format}" alt="{escape(alt, quote=True)}"/>'
    )
    if caption_text:
        html += f"<p>{escape(caption_text, quote=False)}</p>"
    return html


def find_video(node):
    """(iframe or URL, caption) if a node is just a video embed."""
    caption = None
    inner = node
    if node.name == "figure" and "wp-block-embed" in classes(node):
        caption = node.find("figcaption")
        inner = node.find(class_="wp-block-embed__wrapper") or node
        text = inner.get_text().strip()
        if not inner.find("iframe") and text.startswith("https://"):
            return text, caption
    if inner.name == "iframe":
        return inner, caption
    iframe = only_child(inner, {"iframe"})
    return (iframe, caption) if iframe is not None else None


def youtube_watch_url(src):
    parts = urlsplit(src)
    if parts.hostname not in YOUTUBE_HOSTS:
        return None
    match = YOUTUBE_ID.match(parts.path)
    options = dict(parse_qsl(parts.query))
    if not match or options not in ({}, {"feature": "oembed"}):
        return None
    return f"https://www.youtube.com/watch?v={match.group(1)}"


def video_block(found):
    source, caption = found
    if isinstance(source, str):
        parts = urlsplit(source)
        youtube = parts.hostname in YOUTUBE_HOSTS | {"youtu.be"}
        url = source if youtube else None
    else:
        url = youtube_watch_url(source.get("src", ""))
    if url is None:
        raise Fallback("embed:unsupported")
    if caption is not None and caption.find(True):
        raise Fallback("embed:caption-markup")
    html = f'<embed embedtype="media" url="{escape(url, quote=True)}"/>'
    if caption is not None and caption.get_text().strip():
        html += f"<p>{escape(caption.get_text().strip(), quote=False)}</p>"
    return html


# Tables --------------------------------------------------------------------


def find_table(node):
    if node.name == "table":
        return node, node.find("caption"), set()
    if node.name == "figure":
        inner = copy.copy(node)
        caption = inner.find("figcaption")
        if caption is not None:
            caption.extract()
        table = only_child(inner, {"table"})
        if table is not None:
            return table, caption, classes(node)
    return None


def cell_text(cell):
    """Plain text with line breaks, or raise for any other markup."""
    if any(child.name != "br" for child in cell.find_all(True)):
        raise Fallback("table:formatted-cell")
    lines, line = [], ""
    for child in cell.children:
        if getattr(child, "name", None) == "br":
            lines.append(line)
            line = ""
        else:
            line += str(child)
    lines.append(line)
    return "\n".join(WHITESPACE.sub(" ", text).strip() for text in lines)


def table_block(found):
    table, caption, wrapper = found
    if (classes(table) | wrapper) - TABLE_CLASSES:
        raise Fallback("table:class")
    if table.find("table") or table.find("tfoot"):
        raise Fallback("table:complex")
    if len(table.find_all("thead")) > 1 or (
        table.thead and len(table.thead.find_all("tr")) > 1
    ):
        raise Fallback("table:complex-header")
    rows = []
    for tr in table.find_all("tr"):
        cells = tr.find_all(["td", "th"], recursive=False)
        for cell in cells:
            spans = (cell.get("colspan", "1"), cell.get("rowspan", "1"))
            if spans != ("1", "1"):
                raise Fallback("table:merged-cells")
            if set(cell.attrs) - {"scope", "class"} or cell.get("class"):
                raise Fallback("table:cell-attribute")
        rows.append(cells)
    if not rows or len({len(row) for row in rows}) != 1:
        raise Fallback("table:not-rectangular")

    def is_header(cell):
        return cell.name == "th"

    header_row = all(map(is_header, rows[0])) and len(rows) > 1
    body = rows[1:] if header_row else rows
    header_col = bool(body) and all(is_header(row[0]) for row in body)
    for row in body:
        start = 1 if header_col else 0
        if any(map(is_header, row[start:])):
            raise Fallback("table:complex-header")
    caption_text = ""
    if caption is not None:
        if caption.find(True):
            raise Fallback("table:caption-markup")
        caption_text = caption.get_text().strip()
    choice = {
        (True, True): "both",
        (True, False): "row",
        (False, True): "column",
        (False, False): "neither",
    }[(header_row, header_col)]
    data = [[cell_text(cell) for cell in row] for row in rows]
    return {
        "data": data,
        "table_header_choice": choice,
        "first_row_is_table_header": header_row,
        "first_col_is_header": header_col,
        "table_caption": caption_text,
    }


# Whole bodies --------------------------------------------------------------


def top_level_nodes(soup):
    """Top-level nodes, with stray inline content wrapped in paragraphs."""
    nodes, loose = [], []

    def flush():
        if any(not isinstance(n, NavigableString) or n.strip() for n in loose):
            paragraph = soup.new_tag("p")
            for part in loose:
                paragraph.append(copy.copy(part))
            nodes.append(paragraph)
        loose.clear()

    for child in list(soup.children):
        if isinstance(child, NavigableString) or child.name in RICH_INLINE:
            loose.append(child)
        else:
            flush()
            nodes.append(child)
    flush()
    return nodes


def visible_text(html):
    soup = BeautifulSoup(html, "html.parser")
    for element in soup.find_all(["script", "style"]):
        element.decompose()
    return WHITESPACE.sub("", soup.get_text())


def preformatted(html):
    soup = BeautifulSoup(html, "html.parser")
    return [pre.get_text() for pre in soup.find_all("pre")]


def blocks_text(blocks):
    parts = []
    for kind, value in blocks:
        if kind == "table":
            parts.extend(cell for row in value["data"] for cell in row)
            parts.append(value["table_caption"])
        else:
            parts.append(BeautifulSoup(value, "html.parser").get_text())
    return WHITESPACE.sub("", "".join(parts))


def convert_node(node, resolver, result):
    reason = unsafe_reason(node)
    if reason:
        result.holds.append(reason)
        result.html_reasons[reason] += 1
        notice = (
            "<p>[Not imported: this part of the WordPress post held markup "
            "that is not safe to show. The original is in the migration "
            "archive.]</p>"
        )
        return "rich_text", notice
    unresolved = result.unresolved
    try:
        found = find_image(node)
        if found:
            return "rich_text", checked_rich(
                image_block(found, resolver, node)
            )
        found = find_video(node)
        if found:
            html = checked_rich(video_block(found))
            if isinstance(found[0], str):
                result.replaced_text.append(found[0])
            return "rich_text", html
        found = find_table(node)
        if found:
            return "table", table_block(found)
        return "rich_text", checked_rich(rich_html(node, resolver, unresolved))
    except Fallback as fallback:
        result.html_reasons[str(fallback)] += 1
    node = copy.copy(node)
    rewrite_urls(node, resolver, unresolved)
    return "html", html_of(node)


def convert(html, resolver=None):
    resolver = resolver or NoResolver()
    soup = BeautifulSoup(html or "", "html.parser")
    for comment in soup.find_all(string=lambda s: isinstance(s, Comment)):
        comment.extract()
    result = Conversion()
    for node in top_level_nodes(soup):
        kind, value = convert_node(node, resolver, result)
        previous = result.blocks[-1] if result.blocks else None
        if previous and previous[0] == kind and kind != "table":
            result.blocks[-1] = (kind, previous[1] + value)
        else:
            result.blocks.append((kind, value))

    if not result.holds:
        expected = visible_text(str(soup))
        for text in result.replaced_text:
            expected = expected.replace(WHITESPACE.sub("", text), "", 1)
        if expected != blocks_text(result.blocks):
            result.holds.append("text changed in conversion")
        html_blocks = "".join(v for k, v in result.blocks if k == "html")
        if preformatted(str(soup)) != preformatted(html_blocks):
            result.holds.append("preformatted text changed in conversion")
    return result
