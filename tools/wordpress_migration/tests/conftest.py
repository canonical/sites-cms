"""A fake WordPress, a snapshot builder and the job schema for tests.

No test touches the network: HTTP goes to `FakeWordPress`.
"""

import copy
import io
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from django.db import connection
from PIL import Image

from tools.wordpress_migration.config import WordPressConfig
from tools.wordpress_migration.http import ApiClient, Downloader
from tools.wordpress_migration.snapshot import (
    TERM_FILES,
    SnapshotWriter,
    file_sha256,
    iso,
    open_snapshot,
    redact,
)
from tools.wordpress_migration.store import SCHEMA, Store, provision

FIXTURES = Path(__file__).with_name("fixtures")
API = "https://admin.insights.ubuntu.com/wp-json/wp/v2"
UPLOADS = "https://admin.insights.ubuntu.com/wp-content/uploads"
CONFIG = WordPressConfig(API, "editor", "app-secret-1234")


def png_bytes(colour="red", size=(8, 6)):
    out = io.BytesIO()
    Image.new("RGB", size, colour).save(out, "PNG")
    return out.getvalue()


def terms():
    source = json.loads((FIXTURES / "terms.json").read_text())
    for item in source["media"]:
        item.setdefault("group", [])
        item.setdefault("topic", [])
    return source


def fixture(name):
    return json.loads((FIXTURES / "posts" / f"{name}.json").read_text())


def merge(base, extra):
    for key, value in extra.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            merge(base[key], value)
        else:
            base[key] = value
    return base


def wp_post(wp_id, *fixtures, **overrides):
    """A post as `context=edit` returns it, plus fixture overrides."""
    post = {
        "id": wp_id,
        "date_gmt": "2021-03-03T10:00:00",
        "modified_gmt": "2023-05-05T10:00:00",
        "slug": f"post-{wp_id}",
        "status": "publish",
        "type": "post",
        "link": f"https://admin.insights.ubuntu.com/2021/03/03/post-{wp_id}/",
        "password": "",
        "title": {"raw": f"Post {wp_id}", "rendered": f"Post {wp_id}"},
        "content": {
            "raw": "",
            "rendered": "<p>Hello <a href='https://ubuntu.com'>world</a>.</p>",
            "protected": False,
        },
        "excerpt": {"rendered": "<p>Hello world [&hellip;]</p>"},
        "author": 300,
        "featured_media": 0,
        "sticky": False,
        "categories": [4877],
        "tags": [],
        "group": [],
        "topic": [],
        "yoast_head_json": {
            "title": f"Post {wp_id} - Ubuntu",
            "description": "A summary",
        },
    }
    for name in fixtures:
        merge(post, fixture(name))
    return merge(post, overrides)


class FakeResponse:
    def __init__(self, status=200, data=None, headers=None, content=b""):
        self.status_code = status
        self._data = data
        self.headers = headers or {}
        self.content = content
        self.is_redirect = status in (301, 302, 307, 308)

    def json(self):
        return self._data

    def iter_content(self, size):
        for start in range(0, len(self.content), size):
            yield self.content[start : start + size]


class FakeSession:
    def __init__(self, wordpress):
        self.wordpress = wordpress
        self.auth = None

    def get(self, url, params=None, **kwargs):
        self.wordpress.requests.append((url, params, self.auth))
        return self.wordpress.answer(url, dict(params or {}))


def page_of(items, params):
    per_page = int(params.get("per_page", 10))
    page = int(params.get("page", 1))
    total = len(items)
    pages = max(1, -(-total // per_page))
    chunk = items[(page - 1) * per_page : page * per_page]
    fields = params.get("_fields")
    if fields:
        keep = fields.split(",")
        chunk = [{k: v for k, v in i.items() if k in keep} for i in chunk]
    headers = {"X-WP-Total": str(total), "X-WP-TotalPages": str(pages)}
    return FakeResponse(200, copy.deepcopy(chunk), headers)


def bare(value):
    return value.replace("Z", "").replace("+00:00", "")


class FakeWordPress:
    """Enough of the REST API and upload hosting for the tool."""

    def __init__(self):
        self.posts = {}
        self.terms = terms()
        self.files = {}
        self.requests = []
        self.routes = {}
        self.before_answer = None

    def add(self, *posts):
        for post in posts:
            self.posts[post["id"]] = post

    def answer(self, url, params):
        if self.before_answer:
            self.before_answer(url, params)
        if url in self.routes:
            return self.routes[url](params)
        if not url.startswith(API):
            status, content = self.files.get(url, (404, b""))
            return FakeResponse(status, content=content)
        route = url[len(API) + 1 :]
        if route == "posts":
            return self.list_posts(params)
        names = {"group": "groups", "topic": "topics"}
        name = names.get(route, route)
        if name not in self.terms:
            return FakeResponse(404, {"code": "rest_no_route"})
        items = sorted(self.terms[name], key=lambda i: i["id"])
        return page_of(items, params)

    def list_posts(self, params):
        statuses = params.get("status", "publish").split(",")
        posts = [p for p in self.posts.values() if p["status"] in statuses]
        if "include" in params:
            wanted = {int(i) for i in params["include"].split(",")}
            posts = [p for p in posts if p["id"] in wanted]
        if "modified_after" in params:
            after = bare(params["modified_after"])
            posts = [p for p in posts if p["modified_gmt"] > after]
        if "modified_before" in params:
            before = bare(params["modified_before"])
            posts = [p for p in posts if p["modified_gmt"] < before]
        if "categories" in params:
            wanted = {int(c) for c in params["categories"].split(",")}
            posts = [p for p in posts if wanted & set(p["categories"])]
        if "categories_exclude" in params:
            unwanted = {
                int(c) for c in params["categories_exclude"].split(",")
            }
            posts = [p for p in posts if not unwanted & set(p["categories"])]
        if params.get("sticky") == "true":
            posts = [p for p in posts if p["sticky"]]
        if "search" in params:
            posts = [
                p
                for p in posts
                if params["search"] in p["content"]["rendered"]
            ]
        if "author" in params:
            posts = [p for p in posts if p["author"] == int(params["author"])]
        if params.get("orderby") == "date":
            posts.sort(key=lambda p: (p["date_gmt"] or "", p["id"]))
            posts.reverse()
        else:
            posts.sort(key=lambda p: p["id"])
        return page_of(posts, params)


@pytest.fixture
def wordpress():
    return FakeWordPress()


@pytest.fixture
def client(wordpress):
    return ApiClient(CONFIG, session=FakeSession(wordpress), sleep=lambda s: 0)


@pytest.fixture
def downloader(wordpress):
    return Downloader(session=FakeSession(wordpress), sleep=lambda s: 0)


class SnapshotBuilder:
    """Writes completed snapshots directly, as fetch would."""

    def __init__(self, root):
        self.root = root
        self.until = datetime(2026, 11, 1, tzinfo=UTC)

    def build(
        self, posts, terms_=None, media_files=None, mode="full", **extra
    ):
        self.until += timedelta(days=1)
        source = terms() if terms_ is None else terms_
        writer = SnapshotWriter(self.root)
        for name in TERM_FILES:
            if name in source:
                writer.write_json(f"{name}.json", redact(source[name]))
        for post in posts:
            writer.write_json(f"posts/{post['id']}.json", redact(post))
        sections = {"media_files": {}, "upload_files": {}, "author_photos": {}}
        for media_id, content in (media_files or {}).items():
            relpath = f"files/media/{media_id}/file"
            writer.path(relpath).parent.mkdir(parents=True, exist_ok=True)
            writer.path(relpath).write_bytes(content)
            sha = file_sha256(writer.path(relpath))
            writer.record_file(f"media:{media_id}", relpath, sha)
            sections["media_files"][str(media_id)] = {
                "path": relpath,
                "sha256": sha,
                "modified_gmt": "2024-01-01T00:00:00",
            }
        for section, entries in extra.pop("sections", {}).items():
            for key, (relpath, content) in entries.items():
                writer.path(relpath).parent.mkdir(parents=True, exist_ok=True)
                writer.path(relpath).write_bytes(content)
                sha = file_sha256(writer.path(relpath))
                writer.record_file(f"{section}:{key}", relpath, sha)
                sections[section][str(key)] = {"path": relpath, "sha256": sha}
        manifest = {
            "api_url": API,
            "scope": {"mode": mode, "since": None, "ids": None},
            "window": {"from": None, "until": iso(self.until)},
            "started_at": iso(self.until),
            "completed_at": iso(self.until),
            "posts": sorted(p["id"] for p in posts),
            "not_found": [],
            "counts": {"posts": len(posts)},
            "unavailable": {},
            "missing_files": extra.pop("missing_files", []),
            **sections,
        }
        name = f"{self.until:%Y%m%dT%H%M%SZ}-{mode}"
        return open_snapshot(writer.finalize(manifest, name))


@pytest.fixture
def snapshots(tmp_path):
    return SnapshotBuilder(tmp_path / "snapshots")


@pytest.fixture
def no_job_schema(db):
    with connection.cursor() as cursor:
        cursor.execute(f"DROP SCHEMA IF EXISTS {SCHEMA} CASCADE")


@pytest.fixture
def store(no_job_schema):
    provision(connection)
    return Store(connection)


@pytest.fixture
def rack_png():
    return png_bytes()
