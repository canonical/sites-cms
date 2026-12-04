"""Download posts, terms, users, media metadata and files to a snapshot."""

import hashlib
import logging
import re
from datetime import timedelta
from pathlib import PurePosixPath
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

from tools.wordpress_migration.http import FetchError, redact_url
from tools.wordpress_migration.references import (
    body_references,
    media_url_index,
    upload_key,
)
from tools.wordpress_migration.snapshot import (
    SnapshotWriter,
    completed_snapshots,
    iso,
    open_snapshot,
    parse_iso,
    redact,
    utc_now,
)

log = logging.getLogger(__name__)

# `status=any` leaves out trash and the FeedWordPress "retired" status.
POST_STATUSES = "publish,future,draft,pending,private,trash,fwpzapped"
PER_PAGE = 100
WINDOW_ATTEMPTS = 3
# Re-fetch this much before the last completed window to cover edits made
# while it was being fetched.
CATCH_UP_OVERLAP = timedelta(hours=1)
TERM_ROUTES = {
    "categories": "categories",
    "tags": "tags",
    "groups": "group",
    "topics": "topic",
    "users": "users",
    "media": "media",
}
OPTIONAL_TERMS = {"topics"}
# WordPress sometimes answers without its custom taxonomies (and the event
# fields registered alongside them), as if a plugin were not loaded. Every
# full post and media item has these keys, so their absence marks a bad
# response.
TAXONOMY_FIELDS = ("group", "topic")
REQUIRED_FIELDS = {"posts": TAXONOMY_FIELDS, "media": TAXONOMY_FIELDS}
RESPONSE_ATTEMPTS = 4
ROUTE_ATTEMPTS = 3
SAMPLE_SIZE = 500
PER_BUCKET = 20
SAMPLE_SCAN_PAGES = 3


class IncompleteFetch(FetchError):
    pass


def get_complete(client, route, params):
    """GET a page, retrying responses that lack the taxonomy fields."""
    required = () if "_fields" in params else REQUIRED_FIELDS.get(route, ())
    for _ in range(RESPONSE_ATTEMPTS):
        data, headers, status = client.get(route, params)
        if status == 404 or not required:
            return data, headers, status
        if all(key in item for item in data or [] for key in required):
            return data, headers, status
        log.warning("%s answered without %s; retrying", route, required)
    raise IncompleteFetch(f"{route} kept answering without {required}")


def fetch_collection(client, route, params=None, strict=True):
    """Every item of a route in ID order.

    `strict` checks the count against X-WP-Total, so a listing that
    shifted between pages is not mistaken for a complete one.
    """
    base = {
        "context": "edit",
        "per_page": PER_PAGE,
        "orderby": "id",
        "order": "asc",
        **(params or {}),
    }
    items, page, total_pages, total = [], 1, 1, None
    while page <= total_pages:
        data, headers, status = get_complete(
            client, route, {**base, "page": page}
        )
        if status == 404:
            return None
        if total is None:
            total = int(headers.get("X-WP-Total", len(data)))
            total_pages = int(headers.get("X-WP-TotalPages", 1))
        items.extend(data)
        page += 1
    unique = {item["id"]: item for item in items}
    if strict and len(unique) != total:
        raise IncompleteFetch(
            f"{route}: expected {total} items, got {len(unique)}"
        )
    return sorted(unique.values(), key=lambda item: item["id"])


def enumerate_posts(client, after=None, before=None, strict=True):
    """{id: modified_gmt} for posts in a modification window."""
    params = {"status": POST_STATUSES, "_fields": "id,modified_gmt"}
    if after:
        # modified_after is exclusive; the window starts on `after`.
        params["modified_after"] = iso(after - timedelta(seconds=1))
    if before:
        params["modified_before"] = iso(before)
    found = fetch_collection(client, "posts", params, strict) or []
    return {
        post["id"]: post["modified_gmt"]
        for post in found
        if not after or parse_iso(post["modified_gmt"] + "Z") >= after
    }


def fetch_posts_by_id(client, ids):
    posts = {}
    ids = sorted(ids)
    for start in range(0, len(ids), PER_PAGE):
        batch = ids[start : start + PER_PAGE]
        data, _, _ = get_complete(
            client,
            "posts",
            {
                "include": ",".join(map(str, batch)),
                "status": POST_STATUSES,
                "context": "edit",
                "per_page": PER_PAGE,
            },
        )
        posts.update({post["id"]: post for post in data or []})
    return posts


def fetch_window(client, after, until):
    """Posts modified in [after, until], reconciled by a second listing.

    IDs are listed in ID order, so a page boundary never depends on a
    timestamp. A post edited meanwhile leaves the window and is picked up
    by the next one; it is still accounted for here.
    """
    missing = set()
    for attempt in range(1, WINDOW_ATTEMPTS + 1):
        first = enumerate_posts(client, after, until, strict=False)
        posts = fetch_posts_by_id(client, first)
        try:
            second = enumerate_posts(client, after, until)
        except IncompleteFetch as error:
            log.warning("%s, attempt %d", error, attempt)
            continue
        missing = (set(first) | set(second)) - set(posts)
        if missing:
            posts.update(fetch_posts_by_id(client, missing))
            missing -= set(posts)
        if not missing:
            return posts
        log.warning(
            "Window %s to %s unstable (%d missing), attempt %d",
            after,
            until,
            len(missing),
            attempt,
        )
    raise IncompleteFetch(
        f"Window to {iso(until)} did not reconcile; missing "
        f"{sorted(missing)[:10]}"
    )


def safe_filename(url, fallback):
    name = PurePosixPath(urlsplit(url).path).name
    name = re.sub(r"[^A-Za-z0-9._-]", "_", name)[-80:]
    return name or fallback


def gravatar_url(url):
    """Ask Gravatar for a 404 instead of its default silhouette."""
    parts = urlsplit(url)
    query = dict(parse_qsl(parts.query))
    query.update({"d": "404", "s": "512"})
    return urlunsplit(parts._replace(query=urlencode(query)))


def author_photo_url(user, origin):
    if user.get("user_photo"):
        # Often a path on the WordPress host rather than a full URL.
        return urljoin(origin + "/", user["user_photo"])
    avatars = user.get("avatar_urls") or {}
    if not avatars:
        return None
    largest = max(avatars, key=lambda size: int(size))
    return gravatar_url(avatars[largest])


class Fetcher:
    def __init__(self, client, downloader, root, now=None):
        self.client = client
        self.downloader = downloader
        self.root = root
        self.now = now or utc_now()
        self.writer = SnapshotWriter(root)
        self.previous = self._previous_files()
        self.missing = []
        self.sections = {
            "media_files": {},
            "upload_files": {},
            "author_photos": {},
        }

    def fetch_terms(self, name, route):
        """A whole term route. Only topics may be missing.

        WordPress has answered 404 for routes it serves, so a 404 is
        retried, and is final only for the optional topics.
        """
        for _ in range(ROUTE_ATTEMPTS):
            items = fetch_collection(self.client, route)
            if items is not None:
                return items
        if name in OPTIONAL_TERMS:
            return None
        raise IncompleteFetch(f"/{route} returned 404; {name} are required")

    def _previous_files(self):
        """Files of the newest completed snapshot, keyed by source."""
        found = completed_snapshots(self.root)
        if not found:
            return {}
        try:
            previous = open_snapshot(found[-1])
        except Exception:  # noqa: BLE001 - only an optimisation
            return {}
        files = {}
        for media_id, entry in previous.manifest["media_files"].items():
            key = f"media:{media_id}:{entry['modified_gmt']}"
            files[key] = (previous.path / entry["path"], entry["sha256"])
        return files

    def run(self, mode, since=None, ids=None, sample=False):
        until = self.now
        unavailable = {}
        terms = {}
        for name, route in TERM_ROUTES.items():
            items = self.fetch_terms(name, route)
            if items is None:
                unavailable[name] = f"/{route} returned 404"
                continue
            terms[name] = [redact(item) for item in items]
            self.writer.write_json(f"{name}.json", terms[name])
            log.info("Fetched %d %s", len(items), name)

        sample_buckets = {}
        if sample:
            ids, sample_buckets = build_sample(self.client, terms)
        if ids is not None:
            posts = fetch_posts_by_id(self.client, ids)
            not_found = sorted(set(ids) - set(posts))
        else:
            posts = fetch_window(self.client, since, until)
            not_found = []
        for wp_id, post in posts.items():
            self.writer.write_json(f"posts/{wp_id}.json", redact(post))
        log.info("Fetched %d posts", len(posts))

        self.download_files(posts.values(), terms)
        if sample:
            self.writer.write_json("sample.json", sample_buckets)
            sample_ids = "".join(f"{wp_id}\n" for wp_id in ids).encode()
            self.writer.path("sample-ids.txt").write_bytes(sample_ids)
            self.writer.included.add("sample-ids.txt")

        manifest = {
            "api_url": self.client.base,
            "scope": {
                "mode": mode,
                "since": iso(since) if since else None,
                "ids": sorted(ids) if ids is not None else None,
            },
            "window": {
                "from": iso(since) if since else None,
                "until": iso(until),
            },
            "started_at": iso(self.now),
            "completed_at": iso(utc_now()),
            "posts": sorted(posts),
            "not_found": not_found,
            "counts": {
                "posts": len(posts),
                **{name: len(items) for name, items in terms.items()},
            },
            "unavailable": unavailable,
            "missing_files": self.missing,
            **self.sections,
        }
        name = f"{until.strftime('%Y%m%dT%H%M%SZ')}-{mode}"
        return self.writer.finalize(manifest, name)

    def download_files(self, posts, terms):
        media = {item["id"]: item for item in terms.get("media", [])}
        index = media_url_index(media.values())
        used_media, uploads = set(), {}
        for post in posts:
            if post.get("featured_media"):
                used_media.add(post["featured_media"])
            ids, urls = body_references(post["content"]["rendered"])
            used_media.update(ids)
            for url in urls:
                key = upload_key(url)
                if key in index:
                    used_media.add(index[key])
                else:
                    uploads.setdefault(key, url)

        log.info(
            "Downloading %d media files and %d other uploads",
            len(used_media),
            len(uploads),
        )
        for media_id in sorted(used_media):
            item = media.get(media_id)
            if item is None:
                self.missing.append(
                    {"kind": "media", "id": media_id, "reason": "not in media"}
                )
                continue
            self.media_file(item)
        for key, url in sorted(uploads.items()):
            self.upload_file(key, url)
        users = {user["id"]: user for user in terms.get("users", [])}
        for user_id in sorted({post.get("author") for post in posts}):
            if user_id in users:
                self.author_photo(users[user_id])

    def _get(self, key, url, relpath, previous=None, missing_is_final=False):
        if self.writer.reuse(key, relpath, previous):
            return self.writer.progress[key]["sha256"]
        result = self.downloader.download(
            url, self.writer.path(relpath), missing_is_final
        )
        if not result.ok:
            return result
        self.writer.record_file(key, relpath, result.sha256)
        return result.sha256

    def media_file(self, item):
        url = item.get("source_url") or ""
        key = f"media:{item['id']}:{item.get('modified_gmt')}"
        name = safe_filename(url, f"media-{item['id']}")
        relpath = f"files/media/{item['id']}/{name}"
        if item.get("status") == "private":
            return self._missing("media", item["id"], url, "restricted file")
        result = self._get(key, url, relpath, self.previous.get(key))
        if not isinstance(result, str):
            return self._missing("media", item["id"], url, result.reason)
        self.sections["media_files"][str(item["id"])] = {
            "path": relpath,
            "sha256": result,
            "modified_gmt": item.get("modified_gmt"),
        }

    def upload_file(self, key, url):
        folder = hashlib.sha256(key.encode()).hexdigest()[:16]
        relpath = f"files/uploads/{folder}/{safe_filename(url, 'file')}"
        result = self._get(f"upload:{key}", url, relpath)
        if not isinstance(result, str):
            return self._missing("upload", key, url, result.reason)
        self.sections["upload_files"][key] = {
            "path": relpath,
            "sha256": result,
            "url": redact_url(url),
        }

    def author_photo(self, user):
        url = author_photo_url(user, self.client.origin)
        if not url:
            return
        relpath = f"files/authors/{user['id']}/photo"
        url_hash = hashlib.sha256(url.encode()).hexdigest()[:16]
        result = self._get(
            f"author:{user['id']}:{url_hash}",
            url,
            relpath,
            missing_is_final=not user.get("user_photo"),
        )
        if not isinstance(result, str):
            # Gravatar's 404 means "no photo", which is not a problem.
            if result.reason != "HTTP 404" or user.get("user_photo"):
                self._missing("author", user["id"], url, result.reason)
            return
        self.sections["author_photos"][str(user["id"])] = {
            "path": relpath,
            "sha256": result,
        }

    def _missing(self, kind, source_id, url, reason):
        self.missing.append(
            {
                "kind": kind,
                "id": source_id,
                "url": redact_url(url) if url else "",
                "reason": reason,
            }
        )


# Sampling ------------------------------------------------------------------


def has(pattern):
    regex = re.compile(pattern, re.I)
    return lambda post: bool(regex.search(post["content"]["rendered"]))


def many_images(post):
    return len(re.findall(r"<img\b", post["content"]["rendered"])) >= 5


def both_sites(post):
    return {4877, 4878} <= set(post["categories"])


def sample_buckets(terms):
    """(name, query, predicate) per kind of post the sample must cover."""
    published = {"status": "publish"}
    canonical = next(
        (u["id"] for u in terms.get("users", []) if u["slug"] == "canonical"),
        None,
    )
    nested = {
        group["id"] for group in terms.get("groups", []) if group["parent"]
    }
    buckets = [
        ("both sites", {**published, "categories": "4877"}, both_sites),
        (
            "ubuntu.com only",
            {**published, "categories": "4877", "categories_exclude": "4878"},
            None,
        ),
        (
            "canonical.com only",
            {**published, "categories": "4878", "categories_exclude": "4877"},
            None,
        ),
        ("chinese", {**published, "categories": "4879"}, None),
        ("japanese", {**published, "categories": "4880"}, None),
        ("announcements", {**published, "categories": "4881"}, None),
        ("webinars", {**published, "categories": "1187"}, None),
        ("events", {**published, "categories": "1175"}, None),
        ("community", {**published, "categories": "4373"}, None),
        ("featured", {**published, "sticky": "true"}, None),
        ("retired", {"status": "fwpzapped"}, None),
        ("draft", {"status": "draft"}, None),
        ("private", {"status": "private"}, None),
        ("scheduled", {"status": "future"}, None),
        ("pending", {"status": "pending"}, None),
        ("trash", {"status": "trash"}, None),
        ("vanilla buttons", {**published, "search": "p-button"}, None),
        (
            "no featured image",
            published,
            lambda post: not post["featured_media"],
        ),
        ("many images", published, many_images),
        ("code", published, has(r"<(pre|code)\b")),
        ("tables", published, has(r"<table\b")),
        ("embeds", published, has(r"<iframe\b|wp-block-embed")),
        (
            "nested groups",
            published,
            lambda post: bool(nested & set(post.get("group") or [])),
        ),
        (
            "empty slugs",
            {"status": "draft,pending"},
            lambda post: not post["slug"],
        ),
    ]
    if canonical:
        buckets.append(("canonical author", {"author": canonical}, None))
    return buckets


def build_sample(client, terms):
    """About 500 post IDs covering every bucket, newest first."""
    chosen, buckets = [], {}
    fields = "id,slug,featured_media,group,categories,content"
    for name, query, predicate in sample_buckets(terms):
        found = []
        pages = SAMPLE_SCAN_PAGES if predicate else 1
        for page in range(1, pages + 1):
            data, _, status = client.get(
                "posts",
                {
                    "context": "edit",
                    "orderby": "date",
                    "order": "desc",
                    "per_page": PER_PAGE if predicate else PER_BUCKET,
                    "page": page,
                    "_fields": fields if predicate else "id",
                    "status": POST_STATUSES,
                    **query,
                },
            )
            if status == 404 or not data:
                break
            found.extend(
                post["id"] for post in data if not predicate or predicate(post)
            )
            if len(found) >= PER_BUCKET:
                break
        buckets[name] = found[:PER_BUCKET]
        chosen.extend(i for i in buckets[name] if i not in chosen)

    page = 1
    while len(chosen) < SAMPLE_SIZE:
        data, _, _ = client.get(
            "posts",
            {
                "status": "publish",
                "per_page": PER_PAGE,
                "page": page,
                "_fields": "id",
            },
        )
        if not data:
            break
        chosen.extend(p["id"] for p in data if p["id"] not in chosen)
        page += 1
    return chosen[:SAMPLE_SIZE], buckets


def read_ids_file(path):
    with open(path) as source:
        return [int(line) for line in source if line.strip()]


def since_last(root):
    """Start of the next catch-up window after the newest snapshot."""
    found = completed_snapshots(root)
    if not found:
        raise FetchError("No completed snapshot to continue from.")
    until = open_snapshot(found[-1]).observed_at
    return until - CATCH_UP_OVERLAP
