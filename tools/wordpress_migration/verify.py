"""Check a load against its snapshot, and write the handoff exports."""

import json
import shutil
from collections import Counter
from pathlib import Path

from django.conf import settings
from django.db import connection as default_connection

from assets.models import CmsDocument, CmsImage
from blog.models import Author, BlogPage, Category, Group, Tag
from tools.wordpress_migration import rules
from tools.wordpress_migration.fetch import (
    POST_STATUSES,
    TAXONOMY_FIELDS,
    fetch_collection,
)
from tools.wordpress_migration.load import SOURCE_FILES, label
from tools.wordpress_migration.snapshot import (
    file_sha256,
    iso,
    utc_now,
    write_atomically,
)
from tools.wordpress_migration.store import SCHEMA_VERSION, schema_version

INVENTORY = Path(__file__).with_name("consumer_inventory.json")
EXPORT_FORMAT = 1
MODELS = {
    label(model): model
    for model in (Category, Tag, Group, Author, BlogPage, CmsImage)
}
MODELS[label(CmsDocument)] = CmsDocument
# Kinds whose legacy numbers websites may use, and the CMS models they map
# to. Posts are left out: their IDs would reveal non-public posts.
MAPPED_KINDS = ("category", "tag", "group", "user")
WP_ROUTES = {
    "category": "categories",
    "tag": "tags",
    "group": "group",
    "user": "users",
    "media": "media",
}


class VerifyReport:
    def __init__(self, snapshot):
        self.snapshot = snapshot
        self.verified_at = utc_now()
        self.items = []
        self.outcomes = Counter()

    def add(self, kind, wp_id, severity, check, reason, waivable=True):
        self.items.append(
            {
                "kind": kind,
                "id": wp_id,
                "severity": severity,
                "check": check,
                "reason": reason,
                "waivable": waivable,
            }
        )

    def apply_exceptions(self, exceptions):
        """Downgrade documented blockers. A visibility leak stays."""
        for item in self.items:
            key = f"{item['kind']}:{item['id']}"
            if item["severity"] == "blocker" and key in exceptions:
                if item["waivable"]:
                    item["severity"] = "excepted"
                    item["exception"] = exceptions[key]

    @property
    def blockers(self):
        return [i for i in self.items if i["severity"] == "blocker"]

    def as_dict(self):
        severities = Counter(item["severity"] for item in self.items)
        return {
            "snapshot": self.snapshot.id,
            "scope": self.snapshot.mode,
            "verified_at": iso(self.verified_at),
            "outcomes": dict(self.outcomes),
            "severities": dict(severities),
            "passed": not self.blockers,
            "items": self.items,
        }


def target_of(record):
    if record is None or record.target_pk is None:
        return None
    model = MODELS.get(record.target_model)
    return model.objects.filter(pk=record.target_pk).first() if model else None


class Verifier:
    def __init__(self, snapshot, store):
        self.snapshot = snapshot
        self.store = store
        self.report = VerifyReport(snapshot)

    def run(self, inventory=None, against=None):
        if schema_version(self.store.connection) is None:
            self.report.add(
                "job", 0, "blocker", "schema", "no load has been run here"
            )
            return self.report
        self.check_coverage()
        self.check_terms()
        for wp_id in self.snapshot.post_ids:
            self.check_post(self.store.get("post", wp_id))
        if inventory is not None:
            self.check_inventory(inventory)
        if against is not None:
            self.compare_with_wordpress(against)
        return self.report

    def check_coverage(self):
        expected = [("post", wp_id) for wp_id in self.snapshot.post_ids]
        for kind, name in SOURCE_FILES.items():
            expected.extend(
                (kind, item["id"]) for item in self.snapshot.terms(name)
            )
        for kind, wp_id in expected:
            record = self.store.get(kind, wp_id)
            if record is None:
                self.report.add(
                    kind, wp_id, "blocker", "coverage", "not loaded"
                )
                continue
            self.report.outcomes[f"{kind}:{record.outcome}"] += 1
            if kind in ("post", "media") and not all(
                key in record.payload for key in TAXONOMY_FIELDS
            ):
                self.report.add(
                    kind,
                    wp_id,
                    "blocker",
                    "source",
                    "archived without its groups and topics; fetch again",
                )
            if record.outcome == "failed":
                self.report.add(
                    kind, wp_id, "blocker", "application", record.reason
                )
            elif record.outcome == "conflicted":
                self.report.add(
                    kind, wp_id, "warning", "editor conflict", record.reason
                )
            if record.source_conflict:
                self.report.add(
                    kind,
                    wp_id,
                    "warning",
                    "source conflict",
                    "two versions with the same time differ",
                )

    def check_terms(self):
        for kind, model in (("category", Category), ("tag", Tag)):
            for record in self.store.all(kind):
                if record.target_pk is None:
                    continue
                self.check_term(record, model)
        groups = self.store.all("group")
        for record in groups:
            if record.target_pk is None:
                continue
            target = self.check_term(record, Group)
            if target is None or record.outstanding:
                continue
            parent_id = record.payload.get("parent") or 0
            parent = target_of(self.store.get("group", parent_id))
            expected = parent.pk if parent else None
            if target.parent_id != expected:
                self.report.add(
                    "group",
                    record.wp_id,
                    "warning",
                    "parent",
                    f"parent is {target.parent_id}, expected {expected}",
                )

    def check_term(self, record, model):
        target = target_of(record)
        if target is None:
            self.report.add(
                record.kind,
                record.wp_id,
                "warning",
                "target",
                "CMS term missing",
            )
            return None
        expected = record.state.get("slug")
        if record.kind == "category":
            expected = rules.PLACEMENTS.get(record.wp_id)
        if expected and target.slug != expected:
            self.report.add(
                record.kind,
                record.wp_id,
                "blocker",
                "slug",
                f"slug is {target.slug}, expected {expected}",
            )
        return target

    def expected_terms(self, kind, ids):
        found = []
        for wp_id in ids:
            target = target_of(self.store.get(kind, wp_id))
            if target is not None:
                found.append(target.pk)
        return found

    def check_post(self, record):
        if record is None:
            return
        payload = record.payload
        status = payload.get("status")
        if record.target_pk is None:
            if status in rules.EDITABLE:
                self.report.add(
                    "post", record.wp_id, "blocker", "coverage", "not imported"
                )
            return
        page = BlogPage.objects.filter(pk=record.target_pk).first()
        if page is None:
            severity = "blocker" if status == "publish" else "warning"
            self.report.add(
                "post",
                record.wp_id,
                severity,
                "target",
                "imported page was deleted in the CMS",
            )
            return
        self.check_visibility(record, page)
        if page.latest_revision_id != record.imported_revision_id:
            self.report.add(
                "post",
                record.wp_id,
                "info",
                "edited",
                "edited in the CMS; editor's version not compared",
            )
            return
        if status not in rules.EDITABLE:
            return
        self.check_content(record, page.get_latest_revision_as_object(), page)

    def check_visibility(self, record, page):
        holds = record.state.get("holds", [])
        if record.payload.get("status") in rules.EDITABLE:
            expected = rules.visibility(record.payload, holds)
        else:
            expected = "draft"
        scheduled = page.revisions.exclude(approved_go_live_at=None).exists()
        actual = "live" if page.live else "draft"
        if scheduled and not page.live:
            actual = "scheduled"
        if expected == actual:
            return
        edited = page.latest_revision_id != record.imported_revision_id
        leak = actual != "draft" and expected == "draft"
        if leak and edited and not rules.withdrawn(record.payload):
            # Held for review, then fixed and published by an editor.
            self.report.add(
                "post",
                record.wp_id,
                "info",
                "visibility",
                "held at import, published by an editor",
            )
        elif leak:
            self.report.add(
                "post",
                record.wp_id,
                "blocker",
                "visibility",
                f"is {actual} but must not be public",
                waivable=False,
            )
        elif not edited:
            self.report.add(
                "post",
                record.wp_id,
                "blocker",
                "visibility",
                f"is {actual}, expected {expected}",
            )

    def check_content(self, record, revision, page):
        payload = record.payload
        live = page.live
        problems = []
        expected = sorted(
            rules.PLACEMENTS[c] for c in rules.placements(payload)
        )
        actual = sorted(c.slug for c in revision.categories.all())
        if expected != actual:
            problems.append(f"placements are {actual}, expected {expected}")
        groups = self.expected_terms("group", payload.get("group") or [])
        actual_groups = [link.group_id for link in revision.group_links.all()]
        if groups != actual_groups:
            problems.append(f"groups {actual_groups}, expected {groups}")
        tags = self.expected_terms("tag", payload.get("tags") or [])
        actual_tags = [link.tag_id for link in revision.tag_links.all()]
        if tags != actual_tags:
            problems.append(f"tags {actual_tags}, expected {tags}")
        author = target_of(self.store.get("user", payload.get("author") or 0))
        if author is not None and revision.author_id != author.pk:
            problems.append("byline differs from the source author")
        image = target_of(
            self.store.get("media", payload.get("featured_media") or 0)
        )
        if image is not None and revision.featured_image_id != image.pk:
            problems.append("featured image differs")
        for problem in problems:
            self.report.add(
                "post",
                record.wp_id,
                "blocker" if live else "warning",
                "content",
                problem,
            )
        media = [o for o in record.outstanding if "file" in o or "image" in o]
        if media and live:
            self.report.add(
                "post",
                record.wp_id,
                "blocker",
                "media",
                "live article still relies on WordPress media: "
                + "; ".join(media),
            )
        elif record.outstanding:
            self.report.add(
                "post",
                record.wp_id,
                "warning",
                "outstanding",
                "; ".join(record.outstanding),
            )

    def check_inventory(self, inventory):
        loaded_users = {
            r.wp_id for r in self.store.all("user") if r.target_pk is not None
        }
        for entry in inventory["references"]:
            kind, wp_id = entry["kind"], entry["id"]
            record = self.store.get(kind, wp_id)
            target = target_of(record)
            if entry["status"] in ("obsolete", "wrong_kind"):
                severity = "warning" if target is not None else "info"
                self.report.add(
                    kind,
                    wp_id,
                    severity,
                    "inventory",
                    f"known {entry['status']} reference: {entry['note']}",
                )
                continue
            if kind == "user" and self.snapshot.mode != "full":
                if wp_id not in loaded_users:
                    self.report.add(
                        kind,
                        wp_id,
                        "info",
                        "inventory",
                        "untested: no post by this author in the scope",
                    )
                    continue
            if target is None:
                self.report.add(
                    kind,
                    wp_id,
                    "blocker",
                    "inventory",
                    "active reference has no CMS target",
                )
            elif target.slug != entry["slug"]:
                self.report.add(
                    kind,
                    wp_id,
                    "blocker",
                    "inventory",
                    f"resolves to slug {target.slug}, expected "
                    f"{entry['slug']}",
                )

    def compare_with_wordpress(self, client):
        """Report IDs missing on either side. Nothing is deleted."""
        if self.snapshot.mode != "full":
            raise ValueError("--against-wordpress needs a full snapshot")
        live = {
            "post": {
                p["id"]
                for p in fetch_collection(
                    client,
                    "posts",
                    {"status": POST_STATUSES, "_fields": "id"},
                )
            }
        }
        for kind, route in WP_ROUTES.items():
            items = fetch_collection(client, route, {"_fields": "id"}) or []
            live[kind] = {item["id"] for item in items}
        for kind, ids in live.items():
            archived = {r.wp_id for r in self.store.all(kind)}
            for wp_id in sorted(archived - ids):
                self.report.add(
                    kind,
                    wp_id,
                    "warning",
                    "wordpress",
                    "missing from WordPress; nothing was deleted here",
                )
            for wp_id in sorted(ids - archived):
                self.report.add(
                    kind,
                    wp_id,
                    "blocker",
                    "wordpress",
                    "in WordPress but not archived",
                )


def load_inventory(path=INVENTORY):
    return json.loads(Path(path).read_text())


def target_identity():
    db = default_connection.settings_dict
    return {
        "database": db.get("NAME"),
        "host": db.get("HOST") or "local socket",
        "cms": settings.WAGTAILADMIN_BASE_URL,
    }


def export_record(record):
    target = target_of(record)
    return {
        "kind": record.kind,
        "wp_id": record.wp_id,
        "status": record.status,
        "title": record.title,
        "source_time": iso(record.source_time),
        "snapshot_id": record.snapshot_id,
        "outcome": record.outcome,
        "reason": record.reason,
        "outstanding": record.outstanding,
        "target_model": record.target_model,
        "target_pk": record.target_pk,
        "target_exists_at_verification": target is not None,
        "target_slug": getattr(target, "slug", None),
        "applied": record.applied_digest == record.payload_digest,
        "imported_revision_id": record.imported_revision_id,
        "payload": record.payload,
    }


def write_export(store, report, export_dir):
    """A restricted, checksummed bundle, readable without this tool.

    Built beside its final name and renamed into place only when it
    checks out, so an interrupted export leaves earlier ones intact.
    """
    export_dir = Path(export_dir)
    export_dir.mkdir(parents=True, exist_ok=True)
    name = f"wordpress-archive-{report.verified_at:%Y%m%dT%H%M%SZ}"
    final = export_dir / name
    staging = export_dir / f".partial-{name}"
    shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir(mode=0o700)
    index, counts = [], Counter()
    for record in store.all():
        relpath = f"records/{record.kind}/{record.wp_id}.json"
        data = export_record(record)
        write_atomically(
            staging / relpath,
            json.dumps(data, indent=1, ensure_ascii=False).encode(),
        )
        entry = {k: v for k, v in data.items() if k != "payload"}
        index.append({**entry, "file": relpath})
        counts[record.kind] += 1
    files = {
        "index.json": index,
        "report.json": report.as_dict(),
    }
    for relpath, data in files.items():
        write_atomically(
            staging / relpath,
            json.dumps(data, indent=1, ensure_ascii=False).encode(),
        )
    sums = {
        path.relative_to(staging).as_posix(): file_sha256(path)
        for path in sorted(staging.rglob("*"))
        if path.is_file()
    }
    write_atomically(
        staging / "SHA256SUMS",
        "".join(f"{sha}  {path}\n" for path, sha in sums.items()).encode(),
    )
    meta = {
        "format": EXPORT_FORMAT,
        "snapshot": report.snapshot.id,
        "target": target_identity(),
        "verified_at": iso(report.verified_at),
        "schema_version": SCHEMA_VERSION,
        "counts": dict(counts),
        "sha256sums": file_sha256(staging / "SHA256SUMS"),
        "passed": not report.blockers,
    }
    check_export(staging, meta)
    write_atomically(
        staging / "export.json", json.dumps(meta, indent=1).encode()
    )
    staging.rename(final)
    return final


def check_export(folder, meta):
    lines = (folder / "SHA256SUMS").read_text().splitlines()
    for line in lines:
        sha, relpath = line.split("  ", 1)
        if file_sha256(folder / relpath) != sha:
            raise RuntimeError(f"export checksum mismatch: {relpath}")
    index = json.loads((folder / "index.json").read_text())
    if Counter(entry["kind"] for entry in index) != Counter(meta["counts"]):
        raise RuntimeError("export counts do not match its index")


def consumer_mapping(store, environment, report):
    """Legacy IDs to CMS objects, with nothing private in it."""
    references = []
    for kind in MAPPED_KINDS:
        for record in store.all(kind):
            target = target_of(record)
            if target is None:
                continue
            references.append(
                {
                    "kind": kind,
                    "wp_id": record.wp_id,
                    "slug": target.slug,
                    "cms_model": record.target_model,
                    "cms_id": target.pk,
                }
            )
    return {
        "format": EXPORT_FORMAT,
        "environment": environment,
        "snapshot": report.snapshot.id,
        "verified_at": iso(report.verified_at),
        "passed": not report.blockers,
        "references": references,
    }


def write_mapping(path, mapping):
    write_atomically(
        Path(path),
        json.dumps(mapping, indent=1, ensure_ascii=False).encode(),
    )
