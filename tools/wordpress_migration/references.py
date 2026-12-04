"""Finding the uploaded files a post body uses."""

import re
from urllib.parse import unquote, urlsplit

from bs4 import BeautifulSoup

UPLOADS = "/wp-content/uploads/"
UPLOAD_HOSTS = {
    "admin.insights.ubuntu.com",
    "insights.ubuntu.com",
    "blog.ubuntu.com",
    "ubuntu.com",
}
URL_ATTRIBUTES = ("src", "href", "data-src", "poster")
SRCSET_ATTRIBUTES = ("srcset", "data-srcset")
WP_IMAGE_CLASS = re.compile(r"^wp-image-(\d+)$")


def upload_key(url):
    """The path inside the uploads folder, or None for other URLs.

    The same file is linked from several hosts, so the host is ignored.
    """
    if not url:
        return None
    parts = urlsplit(url.strip())
    if parts.scheme not in ("http", "https", ""):
        return None
    if parts.hostname and parts.hostname not in UPLOAD_HOSTS:
        return None
    if not parts.hostname and not parts.path.startswith(UPLOADS):
        return None
    if UPLOADS not in parts.path:
        return None
    return unquote(parts.path.split(UPLOADS, 1)[1])


def srcset_urls(value):
    return [part.strip().split(" ")[0] for part in value.split(",") if part]


def element_urls(element):
    urls = [element[name] for name in URL_ATTRIBUTES if element.get(name)]
    for name in SRCSET_ATTRIBUTES:
        if element.get(name):
            urls.extend(srcset_urls(element[name]))
    return urls


def wp_image_id(element):
    for name in element.get("class") or []:
        match = WP_IMAGE_CLASS.match(name)
        if match:
            return int(match.group(1))
    return None


def body_references(html):
    """Return (media IDs from wp-image classes, upload URLs) in a body."""
    soup = BeautifulSoup(html or "", "html.parser")
    ids, urls = [], []
    for element in soup.find_all(True):
        image_id = wp_image_id(element)
        if image_id:
            ids.append(image_id)
        urls.extend(url for url in element_urls(element) if upload_key(url))
    return ids, urls


def size_urls(item):
    """URLs of an item's resized copies. PHP sends `[]` for none."""
    details = item.get("media_details")
    sizes = details.get("sizes") if isinstance(details, dict) else None
    if not isinstance(sizes, dict):
        return []
    return [size.get("source_url") for size in sizes.values()]


def media_url_index(media_items):
    """Map every upload key of each item and its sizes to its media ID."""
    index = {}
    for item in media_items:
        urls = [item.get("source_url")]
        urls.extend(size_urls(item))
        for url in urls:
            key = upload_key(url)
            if key:
                index.setdefault(key, item["id"])
    return index
