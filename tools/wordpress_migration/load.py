"""Load a completed snapshot into the CMS.

Every source object is archived first. Then placement categories, groups,
tags, used media, bylines and articles are created or updated. Each CMS
object commits together with its working record.
"""

import hashlib
import logging
from collections import Counter, defaultdict
from contextlib import nullcontext
from dataclasses import dataclass
from pathlib import Path

from django.conf import settings
from django.core.files import File
from django.core.files.storage import default_storage
from django.db import transaction
from django.utils.text import slugify

from assets.models import CmsDocument, CmsImage
from blog.models import (
    Author,
    BlogIndexPage,
    BlogPage,
    BlogPageGroup,
    BlogPageTag,
    Category,
    Group,
    Tag,
    get_blog_index,
)
from tools.wordpress_migration import rules
from tools.wordpress_migration.convert import convert
from tools.wordpress_migration.fetch import safe_filename
from tools.wordpress_migration.references import (
    body_references,
    media_url_index,
    upload_key,
)
from tools.wordpress_migration.snapshot import digest, iso, utc_now
from tools.wordpress_migration.store import single_writer

log = logging.getLogger(__name__)

TERM_MODELS = {"category": Category, "tag": Tag, "group": Group}
SOURCE_FILES = {
    "category": "categories",
    "tag": "tags",
    "group": "groups",
    "topic": "topics",
    "user": "users",
    "media": "media",
}
SEVERITY = {
    "failed": "blocker",
    "conflicted": "warning",
    "missing_target": "warning",
    "source_conflict": "warning",
    "held": "warning",
    "outstanding": "warning",
    "warning": "warning",
}
IMAGE_EXTENSIONS = {"jpg", "jpeg", "png", "gif", "webp", "avif"}
PLANNED = 0


def label(model):
    return model._meta.label


class Report:
    def __init__(self, snapshot, dry_run):
        self.snapshot = snapshot
        self.dry_run = dry_run
        self.started_at = utc_now()
        self.counts = defaultdict(Counter)
        self.items = []
        self.html_reasons = Counter()
        self.status_totals = Counter()
        self.slug_changes = []

    def add(self, kind, wp_id, outcome, reason="", count=True):
        if count:
            self.counts[kind][outcome] += 1
        if outcome != "unchanged":
            self.items.append(
                {
                    "kind": kind,
                    "id": wp_id,
                    "outcome": outcome,
                    "severity": SEVERITY.get(outcome, "info"),
                    "reason": reason,
                }
            )

    def warn(self, kind, wp_id, reason):
        self.add(kind, wp_id, "warning", reason, count=False)

    @property
    def blockers(self):
        return [i for i in self.items if i["severity"] == "blocker"]

    def as_dict(self):
        return {
            "snapshot": self.snapshot.id,
            "scope": self.snapshot.mode,
            "dry_run": self.dry_run,
            "started_at": iso(self.started_at),
            "finished_at": iso(utc_now()),
            "counts": {kind: dict(c) for kind, c in self.counts.items()},
            "status_totals": dict(self.status_totals),
            "html_reasons": dict(self.html_reasons.most_common()),
            "slug_changes": self.slug_changes,
            "items": self.items,
        }


@dataclass
class PostDraft:
    """What a load would write for one post, and what stops it."""

    fields: dict
    links: dict
    holds: list
    warnings: list
    outstanding: list
    published: object
    modified: object


@dataclass
class PostPlan:
    record: object
    action: str
    reason: str = ""
    page: object = None


class Resolver:
    """Finds CMS copies of uploads for the body converter."""

    def __init__(self, loader):
        self.loader = loader

    def _media_id(self, media_id, url):
        if media_id and media_id in self.loader.media:
            return media_id
        return self.loader.url_index.get(upload_key(url))

    def _target(self, media_id=None, url=None):
        media_id = self._media_id(media_id, url)
        if media_id:
            return self.loader.target_object("media", media_id)
        key = upload_key(url)
        return self.loader.upload_objects.get(key) if key else None

    def image(self, media_id=None, url=None):
        target = self._target(media_id, url)
        if isinstance(target, CmsImage):
            return target.pk, target.default_alt_text
        if target == PLANNED:
            return PLANNED, ""
        return None

    def file_url(self, url):
        target = self._target(url=url)
        if target == PLANNED:
            return url
        return target.file.url if target else None


class Loader:
    def __init__(self, snapshot, store, dry_run=False, force=False, now=None):
        self.snapshot = snapshot
        self.store = store
        self.dry_run = dry_run
        self.force = force
        self.now = now or utc_now()
        self.report = Report(snapshot, dry_run)
        self.media = {m["id"]: m for m in snapshot.terms("media")}
        self.url_index = media_url_index(self.media.values())
        self.planned = set()
        self.upload_objects = {}
        self.claimed_slugs = set()
        self.targets = {}

    # Plumbing ---------------------------------------------------------------

    def atomic(self):
        return nullcontext() if self.dry_run else transaction.atomic()

    def run_object(self, record, work, report=True):
        """Apply one object and save its record together; never raise."""
        try:
            with self.atomic():
                outcome, reason = work(record)
                record.outcome, record.reason = outcome, reason
                self.store.save(record)
        except Exception as error:  # noqa: BLE001 - reported per object
            log.exception("%s %s failed", record.kind, record.wp_id)
            self.targets.clear()
            reason = f"{type(error).__name__}: {error}"[:300]
            record = self.store.get(record.kind, record.wp_id)
            record.outcome, record.reason = "failed", reason
            with self.atomic():
                self.store.save(record)
            outcome = "failed"
        if report:
            self.report.add(record.kind, record.wp_id, outcome, reason)
        return outcome

    def target_object(self, kind, wp_id):
        """The CMS object a record points to, PLANNED, or None."""
        if (kind, wp_id) in self.planned:
            return PLANNED
        if (kind, wp_id) not in self.targets:
            self.targets[(kind, wp_id)] = self._find_target(kind, wp_id)
        return self.targets[(kind, wp_id)]

    def _find_target(self, kind, wp_id):
        record = self.store.get(kind, wp_id)
        if record is None or record.target_pk is None:
            return None
        models = {
            label(model): model
            for model in (Category, Tag, Group, Author, BlogPage)
        }
        models.update(
            {label(CmsImage): CmsImage, label(CmsDocument): CmsDocument}
        )
        model = models[record.target_model]
        return model.objects.filter(pk=record.target_pk).first()

    def link(self, record, obj, model):
        record.target_model = label(model)
        record.target_pk = obj.pk if obj is not None else None
        if obj is None:
            self.planned.add((record.kind, record.wp_id))
        else:
            self.targets[(record.kind, record.wp_id)] = obj

    def mark_applied(self, record, applied_state=None):
        record.applied_digest = record.payload_digest
        record.applied_time = record.source_time
        record.outstanding = []
        if applied_state is not None:
            applied = {**record.state.get("applied", {}), **applied_state}
            record.state = {**record.state, "applied": applied}

    def mark_raw(self, record, reason):
        """Record why an object has no CMS copy; write only on change."""
        self.report.counts[record.kind]["raw_only"] += 1
        if (record.outcome, record.reason) != ("raw_only", reason):
            record.outcome, record.reason = "raw_only", reason
            with self.atomic():
                self.store.save(record)

    def page_for_update(self, pk):
        pages = BlogPage.objects.all()
        if not self.dry_run:
            pages = pages.select_for_update()
        return pages.get(pk=pk)

    # Run --------------------------------------------------------------------

    def run(self):
        self.accept_all()
        self.load_categories()
        self.load_groups()
        self.load_tags()
        for record in self.records("topic"):
            self.mark_raw(record, "topics are kept as source records")
        plans = [self.plan_post(record) for record in self.records("post")]
        writing = [p for p in plans if p.action in ("create", "update")]
        self.load_media(writing)
        self.load_authors(writing)
        for plan in plans:
            self.load_post(plan)
        return self.report

    def records(self, kind):
        """Newest accepted records for the snapshot's objects of a kind."""
        if kind == "post":
            ids = self.snapshot.post_ids
        else:
            ids = [i["id"] for i in self.snapshot.terms(SOURCE_FILES[kind])]
        return [self.store.get(kind, wp_id) for wp_id in ids]

    def accept_all(self):
        observed = self.snapshot.observed_at
        sources = [("post", p) for p in self.snapshot.posts()]
        for kind, name in SOURCE_FILES.items():
            sources.extend((kind, item) for item in self.snapshot.terms(name))
        with self.atomic():
            for kind, payload in sources:
                when = observed
                if kind in ("post", "media"):
                    when = rules.parse_wp_date(payload.get("modified_gmt"))
                    when = when or observed
                    self.report.status_totals[
                        f"{kind}:{payload.get('status')}"
                    ] += 1
                acceptance = self.store.accept(
                    kind, payload, when, self.snapshot.id
                )
                if acceptance.verdict == "older":
                    self.report.add(
                        kind,
                        payload["id"],
                        "ignored_older",
                        "older than the archived source",
                        count=False,
                    )
                elif acceptance.verdict == "conflict":
                    self.report.add(
                        kind,
                        payload["id"],
                        "source_conflict",
                        "same version time, different content; kept the "
                        "archived one",
                    )

    # Terms ------------------------------------------------------------------

    def term_slug(self, record, model):
        slug = rules.decode_slug(record.payload.get("slug") or "")
        if slug and rules.valid_slug(slug):
            return slug
        self.report.warn(record.kind, record.wp_id, "unusable slug")
        return self.free_slug(model, f"wp-{record.wp_id}", record)

    def free_slug(self, model, base, record):
        candidate, suffix = base, 1
        while True:
            holder = model.objects.filter(slug=candidate).first()
            if holder is None or (
                record.target_pk == holder.pk
                and record.target_model == label(model)
            ):
                return candidate
            suffix += 1
            candidate = f"{base}-{suffix}"

    def term_fields(self, record, model):
        payload = record.payload
        fields = {
            "name": rules.term_name(payload),
            "slug": record.state.get("slug") or self.term_slug(record, model),
            "description": payload.get("description") or "",
        }
        record.state = {**record.state, "slug": fields["slug"]}
        return fields

    def apply_term(self, record, model):
        target = self.target_object(record.kind, record.wp_id)
        if record.target_pk is not None and target is None:
            return "missing_target", f"CMS {model.__name__} was deleted"
        if record.is_applied and target is not None:
            return "unchanged", ""
        fields = self.term_fields(record, model)
        if target is None:
            existing = model.objects.filter(slug=fields["slug"]).first()
            if existing is not None:
                return self.adopt_term(record, model, existing, fields)
            obj = None if self.dry_run else model.objects.create(**fields)
            self.link(record, obj, model)
            self.mark_applied(record, fields)
            return "created", ""
        return self.update_object(record, target, fields)

    def update_object(self, record, target, fields):
        """Apply newer source fields unless an editor changed them."""
        current = {name: getattr(target, name) for name in fields}
        applied = record.state.get("applied") or {}
        known = {name: applied.get(name, current[name]) for name in fields}
        if current != known and not self.force:
            return "conflicted", "edited in the CMS; source change not applied"
        if current != fields and not self.dry_run:
            for name, value in fields.items():
                setattr(target, name, value)
            target.save()
        self.mark_applied(record, fields)
        return ("updated" if current != fields else "unchanged"), ""

    def adopt_term(self, record, model, existing, fields):
        """Use a seeded term only if it is unambiguously the same one."""
        owner = self.store.owner_of(label(model), existing.pk)
        if owner is not None and owner.wp_id != record.wp_id:
            return "conflicted", (
                f"slug {fields['slug']} belongs to {owner.kind} {owner.wp_id}"
            )
        if existing.name.casefold() != fields["name"].casefold():
            return "conflicted", (
                f"existing CMS {model.__name__} with slug "
                f"{fields['slug']} has a different name"
            )
        if (
            existing.description
            and existing.description != (fields["description"])
        ):
            return "conflicted", "existing CMS description differs"
        if not self.dry_run:
            existing.description = fields["description"]
            existing.name = fields["name"]
            existing.save()
        self.link(record, existing, model)
        self.mark_applied(record, fields)
        return "linked", "matched an existing CMS term by slug"

    def load_categories(self):
        for record in self.records("category"):
            expected = rules.PLACEMENTS.get(record.wp_id)
            slug = record.payload.get("slug")
            if expected is None:
                self.run_object(
                    record,
                    lambda r: ("raw_only", "not a placement category"),
                )
            elif slug != expected:
                self.run_object(
                    record,
                    lambda r, s=slug, e=expected: (
                        "failed",
                        f"placement slug is {s}, expected {e}",
                    ),
                )
            else:
                self.run_object(record, lambda r: self.apply_term(r, Category))

    def load_tags(self):
        for record in self.records("tag"):
            self.run_object(record, lambda r: self.apply_term(r, Tag))

    def load_groups(self):
        records = self.records("group")
        outcomes = {}
        for record in records:
            outcomes[record.wp_id] = self.run_object(
                record, lambda r: self.apply_term(r, Group), report=False
            )
        by_id = {r.wp_id: r for r in records}
        for record in records:
            record = self.store.get("group", record.wp_id)
            first = outcomes[record.wp_id]
            if first in ("failed", "conflicted", "missing_target"):
                self.report.add("group", record.wp_id, first, record.reason)
                continue
            self.run_object(
                record,
                lambda r, f=first: self.apply_parent(r, by_id, f),
            )

    def apply_parent(self, record, by_id, first_outcome):
        parent_id = record.payload.get("parent") or 0
        problem = self.parent_problem(record.wp_id, by_id)
        outcome = first_outcome
        if problem:
            record.outstanding = [problem]
            record.applied_digest = None
            return outcome, problem
        target = self.target_object("group", record.wp_id)
        parent = self.target_object("group", parent_id) if parent_id else None
        if target in (None, PLANNED) or parent == PLANNED:
            return outcome, ""
        if parent_id and parent is None:
            record.outstanding = [f"parent group {parent_id} not in the CMS"]
            record.applied_digest = None
            return outcome, record.outstanding[0]
        applied = record.state.get("applied") or {}
        if "parent" in applied and target.parent_id != applied["parent"]:
            if not self.force:
                return "conflicted", "parent changed in the CMS"
        desired = parent.pk if parent else None
        if parent and self.makes_cycle(target, parent):
            record.outstanding = [f"parent {parent_id} would make a loop"]
            record.applied_digest = None
            return outcome, record.outstanding[0]
        if target.parent_id != desired:
            Group.objects.filter(pk=target.pk).update(parent=parent)
            if outcome == "unchanged":
                outcome = "updated"
        record.state["applied"] = {
            **(record.state.get("applied") or {}),
            "parent": desired,
        }
        return outcome, ""

    def parent_problem(self, wp_id, by_id):
        seen, current = {wp_id}, by_id[wp_id]
        while parent := current.payload.get("parent"):
            if parent in seen:
                return f"parent chain of group {wp_id} forms a loop"
            if parent not in by_id:
                return f"parent group {parent} is missing"
            seen.add(parent)
            current = by_id[parent]
        return None

    def makes_cycle(self, target, parent):
        seen, ancestor = set(), parent
        while ancestor is not None and ancestor.pk not in seen:
            if ancestor.pk == target.pk:
                return True
            seen.add(ancestor.pk)
            ancestor = ancestor.parent
        return False

    # Media ------------------------------------------------------------------

    def load_media(self, plans):
        used, uploads = set(), set()
        for plan in plans:
            payload = plan.record.payload
            if payload.get("featured_media"):
                used.add(payload["featured_media"])
            ids, urls = body_references(payload["content"]["rendered"])
            used.update(i for i in ids if i in self.media)
            for url in urls:
                key = upload_key(url)
                if key in self.url_index:
                    used.add(self.url_index[key])
                else:
                    uploads.add(key)
        for record in self.records("media"):
            if record.wp_id in used:
                self.run_object(record, self.apply_media)
            elif record.target_pk is None:
                self.mark_raw(record, "not used by an imported article")
        for key in sorted(uploads):
            self.load_upload(key)

    def apply_media(self, record):
        payload = record.payload
        target = self.target_object("media", record.wp_id)
        if record.target_pk is not None and target is None:
            return "missing_target", "CMS file was deleted"
        if record.is_applied and target is not None:
            return "unchanged", ""
        path = self.snapshot.media_file(record.wp_id)
        if path is None:
            reason = self.missing_reason("media", record.wp_id)
            record.outstanding = [f"file unavailable: {reason}"]
            return "outstanding", record.outstanding[0]
        sha = self.snapshot.file_sha256("media_files", record.wp_id)
        title = rules.title_of(payload) or path.name
        alt = payload.get("alt_text") or ""
        if len(alt) > 255:
            self.report.warn("media", record.wp_id, "alt text cut to 255")
        fields = {"title": title[:255], "description": alt[:255]}
        if target is None:
            obj, model = self.store_media(
                path, sha, f"wp-{record.wp_id}", fields, payload
            )
            if model is None:
                record.outstanding = [obj]
                return "outstanding", obj
            self.link(record, obj, model)
            self.mark_applied(record, {**fields, "sha256": sha})
            return "created", ""
        applied = record.state.get("applied") or {}
        if applied.get("sha256") != sha:
            return "conflicted", "file changed in WordPress; not replaced"
        current = {name: getattr(target, name, "") for name in fields}
        wanted = {k: v for k, v in fields.items() if hasattr(target, k)}
        known = {k: applied.get(k) for k in wanted}
        if {k: current[k] for k in wanted} != known and not self.force:
            return "conflicted", "edited in the CMS; source change not applied"
        if not self.dry_run:
            for name, value in wanted.items():
                setattr(target, name, value)
            target.save()
        self.mark_applied(record, {**fields, "sha256": sha})
        return "updated", ""

    def missing_reason(self, kind, source_id):
        for item in self.snapshot.manifest.get("missing_files", []):
            if item["kind"] == kind and str(item["id"]) == str(source_id):
                return item["reason"]
        return "not in the snapshot"

    def store_media(self, path, sha, prefix, fields, payload=None):
        """Create a CmsImage or CmsDocument. (obj, model) or (reason, None)."""
        source_name = Path((payload or {}).get("source_url") or path.name).name
        extension = source_name.rsplit(".", 1)[-1].lower()
        is_image = extension in IMAGE_EXTENSIONS and (
            payload is None or payload.get("media_type") == "image"
        )
        if is_image:
            model, folder = CmsImage, "original_images"
        elif extension in settings.WAGTAILDOCS_EXTENSIONS:
            model, folder = CmsDocument, "documents"
        else:
            return f"unsupported file type .{extension}", None
        if self.dry_run:
            return None, model
        name = self.save_file(path, folder, prefix, sha, source_name)
        obj = (
            model(file=name, **fields)
            if is_image
            else model(file=name, title=fields["title"])
        )
        if is_image:
            obj._set_image_file_metadata()
        else:
            obj._set_document_file_metadata()
        obj.save()
        return obj, model

    def save_file(self, path, folder, prefix, sha, source_name):
        """Store bytes under a name derived from their source and checksum.

        A retry after a crash finds the same name and reuses verified
        bytes, so there is no duplicate.
        """
        safe = safe_filename(source_name, "file")
        name = f"{folder}/{prefix}-{sha[:12]}-{safe}"
        if len(name) > 94:
            stem, dot, ext = safe.rpartition(".")
            keep = 94 - len(f"{folder}/{prefix}-{sha[:12]}-") - len(dot + ext)
            name = f"{folder}/{prefix}-{sha[:12]}-{stem[:keep]}{dot}{ext}"
        if default_storage.exists(name):
            with default_storage.open(name) as stored:
                if file_sha256_of(stored) == sha:
                    return name
            default_storage.delete(name)
        with open(path, "rb") as source:
            saved = default_storage.save(name, File(source))
        return saved

    def load_upload(self, key):
        path = self.snapshot.upload_file(key)
        existing = self.store.upload_target(key)
        if path is None:
            if existing is None:
                self.report.warn(
                    "upload",
                    key,
                    "file unavailable: " + self.missing_reason("upload", key),
                )
            return
        sha = self.snapshot.file_sha256("upload_files", key)
        if existing and existing[0] == sha:
            model = CmsImage if existing[1] == label(CmsImage) else CmsDocument
            obj = model.objects.filter(pk=existing[2]).first()
            if obj is not None:
                self.upload_objects[key] = obj
                return
        try:
            with self.atomic():
                folder_hash = sha[:8]
                obj, model = self.store_media(
                    path,
                    sha,
                    f"wp-upload-{folder_hash}",
                    {"title": Path(key).name[:255], "description": ""},
                )
                if model is None:
                    self.report.warn("upload", key, obj)
                    return
                if obj is None:
                    self.upload_objects[key] = PLANNED
                    return
                self.store.save_upload(key, sha, label(model), obj.pk)
                self.upload_objects[key] = obj
        except Exception as error:  # noqa: BLE001 - reported per file
            log.exception("upload %s failed", key)
            self.report.add("upload", key, "failed", type(error).__name__)

    # Authors ----------------------------------------------------------------

    def load_authors(self, plans):
        wanted = {p.record.payload.get("author") for p in plans} - {0, None}
        for record in self.records("user"):
            if record.wp_id in wanted:
                self.run_object(record, self.apply_author)
            elif record.target_pk is None:
                self.mark_raw(record, "did not write an imported article")

    def author_fields(self, record):
        payload = record.payload
        slug = record.state.get("slug")
        if not slug:
            slug = rules.decode_slug(payload.get("slug") or "")
            existing = (
                Author.objects.filter(slug=slug).first() if slug else None
            )
            reusable = existing is None or (
                self.store.owner_of(label(Author), existing.pk) is None
                and existing.name.casefold()
                == rules.term_name(payload).casefold()
            )
            if not (slug and rules.valid_slug(slug) and reusable):
                slug = self.free_slug(Author, f"wp-{record.wp_id}", record)
            record.state = {**record.state, "slug": slug}
        return {
            "name": rules.term_name(payload)
            or f"WordPress user {record.wp_id}",
            "slug": slug,
            "bio": payload.get("description") or "",
            "email": payload.get("email") or "",
            "job_title": (payload.get("user_job_title") or "").strip()[:255],
        }

    def author_photo(self, record):
        path = self.snapshot.author_photo(record.wp_id)
        if path is None:
            return None
        sha = self.snapshot.file_sha256("author_photos", record.wp_id)
        photo = record.state.get("photo") or {}
        if photo.get("sha256") == sha:
            image = CmsImage.objects.filter(pk=photo.get("pk")).first()
            if image is not None:
                return image
        extension = image_extension(path)
        if self.dry_run or extension is None:
            return None
        name = rules.term_name(record.payload) or f"user {record.wp_id}"
        image, _ = self.store_media(
            path,
            sha,
            f"wp-author-{record.wp_id}",
            {"title": f"Photo of {name}"[:255], "description": name[:255]},
            {"source_url": f"photo.{extension}", "media_type": "image"},
        )
        record.state = {
            **record.state,
            "photo": {"pk": image.pk, "sha256": sha},
        }
        return image

    def apply_author(self, record):
        target = self.target_object("user", record.wp_id)
        if record.target_pk is not None and target is None:
            return "missing_target", "CMS author was deleted"
        if record.is_applied and target is not None:
            return "unchanged", ""
        fields = self.author_fields(record)
        if target is not None:
            return self.update_object(record, target, fields)
        photo = self.author_photo(record)
        existing = Author.objects.filter(slug=fields["slug"]).first()
        if self.dry_run:
            self.link(record, None, Author)
        elif existing is not None:
            # A seeded byline: fill what it lacks, overwrite nothing.
            for name, value in fields.items():
                if not getattr(existing, name):
                    setattr(existing, name, value)
            existing.photo = existing.photo or photo
            existing.save()
            fields = {name: getattr(existing, name) for name in fields}
            self.link(record, existing, Author)
        else:
            self.link(
                record, Author.objects.create(photo=photo, **fields), Author
            )
        self.mark_applied(record, fields)
        return ("linked" if existing else "created"), ""

    # Posts ------------------------------------------------------------------

    def plan_post(self, record):
        payload = record.payload
        status = payload.get("status")
        if status not in rules.EDITABLE | rules.RAW_ONLY:
            self.report.warn("post", record.wp_id, f"unknown status {status}")
        if record.target_pk is None:
            if status not in rules.EDITABLE:
                return PostPlan(
                    record, "raw_only", f"status {status} is not imported"
                )
            return PostPlan(record, "create")
        page = BlogPage.objects.filter(pk=record.target_pk).first()
        if page is None:
            return PostPlan(
                record,
                "missing_target",
                "the imported page was deleted in the CMS; not recreated",
            )
        if record.is_applied:
            return PostPlan(record, "unchanged", page=page)
        if status not in rules.EDITABLE:
            return PostPlan(record, "withdraw", page=page)
        return PostPlan(record, "update", page=page)

    def load_post(self, plan):
        if plan.action in ("raw_only", "missing_target"):
            outcome = plan.action
            self.run_object(plan.record, lambda r: (outcome, plan.reason))
        elif plan.action == "unchanged":
            self.report.add("post", plan.record.wp_id, "unchanged")
        elif plan.action == "withdraw":
            self.run_object(plan.record, lambda r: self.withdraw(r, plan))
        else:
            self.run_object(plan.record, lambda r: self.write_post(r, plan))

    def withdraw(self, record, plan):
        page = self.page_for_update(plan.page.pk)
        if not self.dry_run:
            take_offline(page)
        self.mark_applied(record)
        return "withdrawn", f"status {record.payload.get('status')}"

    def draft_post(self, record):
        """Fields for the page, with holds, warnings and outstanding work."""
        payload = record.payload
        holds = rules.source_holds(payload, self.now)
        published, modified, warnings, _ = rules.dates(payload)
        outstanding = []

        categories = []
        for category_id in rules.placements(payload):
            target = self.target_object("category", category_id)
            if target is None:
                holds.append(f"placement category {category_id} unresolved")
            elif target != PLANNED:
                categories.append(target)

        groups = []
        for index, group_id in enumerate(payload.get("group") or []):
            target = self.target_object("group", group_id)
            if target is None:
                outstanding.append(f"group {group_id} unresolved")
                if index == 0:
                    holds.append(f"first group {group_id} unresolved")
            elif target != PLANNED:
                groups.append(target)
        tags = []
        for tag_id in payload.get("tags") or []:
            target = self.target_object("tag", tag_id)
            if target is None:
                outstanding.append(f"tag {tag_id} unresolved")
            elif target != PLANNED:
                tags.append(target)

        author = None
        user_id = payload.get("author") or 0
        if not user_id:
            warnings.append("no byline in WordPress")
        else:
            author = self.target_object("user", user_id)
            if author is None:
                outstanding.append(f"author {user_id} unresolved")
            elif author == PLANNED:
                author = None

        featured_image = None
        if payload.get("featured_media"):
            target = self.target_object("media", payload["featured_media"])
            if target is None or (
                target != PLANNED and not isinstance(target, CmsImage)
            ):
                outstanding.append(
                    f"featured image {payload['featured_media']} unresolved"
                )
            elif target != PLANNED:
                featured_image = target

        conversion = convert(payload["content"]["rendered"], Resolver(self))
        self.report.html_reasons.update(conversion.html_reasons)
        holds.extend(conversion.holds)
        outstanding.extend(
            f"file {item['key']} unresolved" for item in conversion.unresolved
        )
        yoast = payload.get("yoast_head_json") or {}
        title = rules.title_of(payload) or f"Untitled (WP {record.wp_id})"
        fields = {
            "title": title[:255],
            "excerpt": rules.plain_excerpt(payload),
            "body": conversion.blocks,
            "featured_image": featured_image,
            "author": author,
            "featured": bool(payload.get("sticky")),
            "seo_title": (yoast.get("title") or "")[:255],
            "search_description": yoast.get("description") or "",
        }
        if published is not None:
            fields["publish_date"] = published
        links = {
            "categories": categories,
            # Assigning a list leaves sort_order unset, which loses order.
            "group_links": [
                BlogPageGroup(group=g, sort_order=i)
                for i, g in enumerate(groups)
            ],
            "tag_links": [
                BlogPageTag(tag=t, sort_order=i) for i, t in enumerate(tags)
            ],
        }
        return PostDraft(
            fields, links, holds, warnings, outstanding, published, modified
        )

    def assign_slug(self, record, page):
        """Keep a valid source slug, else a stable `wp-<id>` fallback."""
        payload = record.payload
        source = payload.get("slug") or ""
        state = record.state
        if state.get("slug_source") == source and state.get("slug"):
            if self.slug_available(state["slug"], page):
                return state["slug"], []
        notes = []
        if source:
            candidate = rules.decode_slug(source)
        else:
            candidate = slugify(rules.title_of(payload), allow_unicode=True)
            candidate = candidate[: rules.MAX_SLUG]
        chosen = None
        if candidate and rules.valid_slug(candidate):
            if self.slug_available(candidate, page):
                chosen = candidate
            else:
                notes.append(f"possible duplicate: slug {candidate} is taken")
        else:
            notes.append("source slug unusable")
        if chosen is None:
            base, suffix = f"wp-{record.wp_id}", 1
            chosen = base
            while not self.slug_available(chosen, page):
                suffix += 1
                chosen = f"{base}-{suffix}"
        self.claimed_slugs.add(chosen)
        record.state = {**state, "slug": chosen, "slug_source": source}
        return chosen, notes

    def slug_available(self, slug, page):
        if slug in self.claimed_slugs and (page is None or page.slug != slug):
            return False
        siblings = BlogPage.objects.filter(slug=slug)
        index = BlogIndexPage.objects.first()
        if index is not None:
            siblings = siblings.child_of(index)
        if page is not None:
            siblings = siblings.exclude(pk=page.pk)
        return not siblings.exists()

    def write_post(self, record, plan):
        draft = self.draft_post(record)
        shown = rules.visibility(record.payload, draft.holds)
        written = content_digest(draft.fields, draft.links, shown)
        if plan.action == "update" and written == record.state.get("written"):
            # The page already holds what this version would write: a
            # change WordPress-side that is invisible here, or a retry
            # whose missing dependencies are still missing.
            self.mark_applied(record)
            record.outstanding = draft.outstanding
            self.report_outstanding(record, draft.outstanding)
            return "unchanged", ""
        for warning in draft.warnings:
            self.report.warn("post", record.wp_id, warning)
        if plan.action == "create":
            outcome = self.create_post(record, draft, shown)
        else:
            outcome = self.update_post(record, plan, draft, shown)
            if outcome[0] == "conflicted":
                return outcome
        if not self.dry_run and shown == "live":
            BlogPage.objects.filter(pk=record.target_pk).update(
                first_published_at=draft.published,
                last_published_at=draft.modified,
            )
        self.mark_applied(record)
        record.outstanding = draft.outstanding
        self.report_outstanding(record, draft.outstanding)
        if draft.holds:
            reason = "; ".join(draft.holds)
            self.report.add("post", record.wp_id, "held", reason, count=False)
            self.report.counts["post"]["held"] += 1
        record.state = {
            **record.state,
            "holds": draft.holds,
            "visibility": shown,
            "written": written,
        }
        return outcome

    def report_outstanding(self, record, outstanding):
        if outstanding:
            self.report.add(
                "post",
                record.wp_id,
                "outstanding",
                "; ".join(outstanding),
                count=False,
            )

    def note_slug(self, record, slug, notes):
        for note in notes:
            self.report.warn("post", record.wp_id, note)
        source = rules.decode_slug(record.payload.get("slug") or "")
        if record.payload.get("status") == "publish" and slug != source:
            self.report.slug_changes.append(
                {
                    "id": record.wp_id,
                    "old_slug": record.payload.get("slug") or "",
                    "new_slug": slug,
                    "old_link": record.payload.get("link") or "",
                }
            )

    def create_post(self, record, draft, shown):
        slug, notes = self.assign_slug(record, None)
        self.note_slug(record, slug, notes)
        if self.dry_run:
            self.link(record, None, BlogPage)
            return "created", ""
        author = draft.fields["author"]
        page = BlogPage(
            slug=slug,
            live=False,
            owner=author.user if author else None,
            **draft.fields,
            **draft.links,
        )
        if shown == "scheduled":
            page.go_live_at = draft.published
        get_blog_index().add_child(instance=page)
        revision = page.save_revision()
        if shown in ("live", "scheduled"):
            revision.publish()
        self.link(record, page, BlogPage)
        record.imported_revision_id = revision.pk
        return "created", ""

    def update_post(self, record, plan, draft, shown):
        page = self.page_for_update(plan.page.pk)
        edited = page.latest_revision_id != record.imported_revision_id
        if edited and not self.force:
            if rules.withdrawn(record.payload) and not self.dry_run:
                take_offline(page)
            return "conflicted", (
                "edited in the CMS; WordPress version not applied"
            )
        slug, notes = self.assign_slug(record, page)
        self.note_slug(record, slug, notes)
        if self.dry_run:
            return "updated", ""
        latest = page.get_latest_revision_as_object()
        author = draft.fields["author"]
        for name, value in {**draft.fields, **draft.links}.items():
            if name == "author" and value is None and latest.author_id:
                continue
            setattr(latest, name, value)
        latest.slug = slug
        if latest.owner_id is None and author:
            latest.owner = author.user
        scheduled = shown == "scheduled"
        latest.go_live_at = draft.published if scheduled else None
        revision = latest.save_revision()
        record.imported_revision_id = revision.pk
        if shown in ("live", "scheduled"):
            revision.publish()
        else:
            take_offline(BlogPage.objects.get(pk=page.pk))
        return "updated", ""


def take_offline(page):
    """No live copy and no pending publication. Content is untouched."""
    if page.live:
        page.unpublish()
    page.revisions.exclude(approved_go_live_at=None).update(
        approved_go_live_at=None
    )
    if page.go_live_at:
        BlogPage.objects.filter(pk=page.pk).update(go_live_at=None)


def content_digest(fields, links, shown):
    """What a load would write to a page, to skip identical retries."""
    simple = {
        name: getattr(value, "pk", value)
        for name, value in fields.items()
        if name != "body"
    }
    return digest(
        {
            **{k: str(v) for k, v in simple.items()},
            "body": [[kind, value] for kind, value in fields["body"]],
            "categories": [c.pk for c in links["categories"]],
            "groups": [link.group.pk for link in links["group_links"]],
            "tags": [link.tag.pk for link in links["tag_links"]],
            "shown": shown,
        }
    )


def image_extension(path):
    from PIL import Image, UnidentifiedImageError

    try:
        with Image.open(path) as image:
            found = (image.format or "").lower()
    except (UnidentifiedImageError, OSError):
        return None
    found = {"jpeg": "jpg"}.get(found, found)
    return found if found in IMAGE_EXTENSIONS else None


def file_sha256_of(stored):
    sha = hashlib.sha256()
    for chunk in stored.chunks():
        sha.update(chunk)
    return sha.hexdigest()


def load(snapshot, store, connection, dry_run=False, force=False, now=None):
    lock = nullcontext() if dry_run else single_writer(connection)
    with lock:
        loader = Loader(snapshot, store, dry_run=dry_run, force=force, now=now)
        return loader.run()
