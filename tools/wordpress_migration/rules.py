"""Import rules shared by load and verify."""

import html
import re
from datetime import UTC, datetime
from urllib.parse import unquote

from bs4 import BeautifulSoup

# The only categories that place an article on a site: (ID, slug).
PLACEMENTS = {
    4877: "ubuntu-tech-blog",
    4878: "canonical-blog",
    4879: "cn-blog",
    4880: "jp-blog",
    4881: "announcements",
}
EDITABLE = {"publish", "future", "draft", "private"}
RAW_ONLY = {"pending", "fwpzapped", "trash"}
MAX_SLUG = 255
SLUG = re.compile(r"^[-\w]+\Z")
TRAILING_MORE = re.compile(r"\s*(\[(…|&hellip;|\.\.\.)\]|…)\s*$")


def parse_wp_date(value):
    """A GMT date from WordPress, or None if missing or a placeholder."""
    if not value or value.startswith(("0000", "0001")):
        return None
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return None
    return moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment


def title_of(payload):
    title = payload.get("title") or {}
    raw = title.get("raw")
    if raw is None:
        raw = html.unescape(title.get("rendered") or "")
    return raw.strip()


def term_name(payload):
    return html.unescape(payload.get("name") or "").strip()


def plain_excerpt(payload):
    rendered = (payload.get("excerpt") or {}).get("rendered") or ""
    text = BeautifulSoup(rendered, "html.parser").get_text(" ")
    text = re.sub(r"\s+", " ", text).strip()
    return TRAILING_MORE.sub("", text).strip()


def valid_slug(slug):
    return bool(slug) and len(slug) <= MAX_SLUG and bool(SLUG.match(slug))


def decode_slug(slug):
    """Decode percent-encoded UTF-8 once. None if that is not possible."""
    if "%" not in slug:
        return slug
    try:
        return unquote(slug, errors="strict")
    except UnicodeDecodeError:
        return None


def placements(payload):
    """Placement category IDs in source order."""
    return [c for c in payload.get("categories") or [] if c in PLACEMENTS]


def dates(payload):
    """(publish date, last modified, warnings, holds)."""
    warnings, holds = [], []
    published = parse_wp_date(payload.get("date_gmt"))
    modified = parse_wp_date(payload.get("modified_gmt"))
    if published is None:
        if modified is not None:
            published = modified
            if payload.get("status") in ("publish", "future"):
                warnings.append("publish date unusable; used modified date")
        else:
            holds.append("no usable publish or modified date")
    return published, modified or published, warnings, holds


def source_holds(payload, now):
    """Reasons from the source alone that keep an article off the site."""
    holds = []
    if not placements(payload):
        holds.append("no placement category")
    if not title_of(payload):
        holds.append("blank title")
    if payload.get("password_protected"):
        holds.append("password protected")
    published, _, _, date_holds = dates(payload)
    holds.extend(date_holds)
    if payload.get("status") == "future" and (
        published is None or published <= now
    ):
        holds.append("schedule elapsed or invalid")
    return holds


def withdrawn(payload):
    """A newer source like this must take an imported page offline."""
    return payload.get("status") not in (
        "publish",
        "future",
    ) or payload.get("password_protected")


def visibility(payload, holds):
    if holds or payload.get("status") not in ("publish", "future"):
        return "draft"
    return "live" if payload["status"] == "publish" else "scheduled"
