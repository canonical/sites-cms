"""Working records, kept in a job-owned PostgreSQL schema.

The schema lives in the target database so a CMS object and the marker
saying it was applied commit together on Django's connection. It is not
part of Django's migrations; `provision` creates it, explicitly.
"""

import json
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime

from tools.wordpress_migration.snapshot import digest

SCHEMA = "wordpress_migration"
SCHEMA_VERSION = 1
KINDS = ("post", "category", "tag", "group", "topic", "user", "media")
# pg_advisory_lock key: "wpmg" as an integer.
LOCK_KEY = 0x77706D67

DDL = f"""
CREATE SCHEMA IF NOT EXISTS {SCHEMA};
REVOKE ALL ON SCHEMA {SCHEMA} FROM PUBLIC;
CREATE TABLE IF NOT EXISTS {SCHEMA}.schema_version (
    version integer NOT NULL
);
CREATE TABLE IF NOT EXISTS {SCHEMA}.record (
    kind text NOT NULL,
    wp_id bigint NOT NULL,
    status text NOT NULL DEFAULT '',
    title text NOT NULL DEFAULT '',
    modified_gmt timestamptz,
    payload jsonb NOT NULL,
    payload_digest text NOT NULL,
    source_time timestamptz NOT NULL,
    snapshot_id text NOT NULL,
    target_model text,
    target_pk bigint,
    applied_digest text,
    applied_time timestamptz,
    imported_revision_id bigint,
    outcome text NOT NULL DEFAULT 'pending',
    reason text NOT NULL DEFAULT '',
    outstanding jsonb NOT NULL DEFAULT '[]',
    state jsonb NOT NULL DEFAULT '{{}}',
    source_conflict text NOT NULL DEFAULT '',
    updated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (kind, wp_id)
);
CREATE INDEX IF NOT EXISTS record_target
    ON {SCHEMA}.record (target_model, target_pk);
CREATE TABLE IF NOT EXISTS {SCHEMA}.upload (
    upload_key text PRIMARY KEY,
    sha256 text NOT NULL,
    target_model text NOT NULL,
    target_pk bigint NOT NULL
);
"""

COLUMNS = (
    "kind",
    "wp_id",
    "status",
    "title",
    "modified_gmt",
    "payload",
    "payload_digest",
    "source_time",
    "snapshot_id",
    "target_model",
    "target_pk",
    "applied_digest",
    "applied_time",
    "imported_revision_id",
    "outcome",
    "reason",
    "outstanding",
    "state",
    "source_conflict",
)
JSON_COLUMNS = {"payload", "outstanding", "state"}


class StoreError(Exception):
    pass


@dataclass
class Record:
    kind: str
    wp_id: int
    payload: dict
    payload_digest: str
    source_time: datetime
    snapshot_id: str
    status: str = ""
    title: str = ""
    modified_gmt: datetime | None = None
    target_model: str | None = None
    target_pk: int | None = None
    applied_digest: str | None = None
    applied_time: datetime | None = None
    imported_revision_id: int | None = None
    outcome: str = "pending"
    reason: str = ""
    outstanding: list = field(default_factory=list)
    state: dict = field(default_factory=dict)
    source_conflict: str = ""

    @property
    def is_applied(self):
        """The newest accepted source is in the CMS, with nothing left."""
        return (
            self.applied_digest == self.payload_digest and not self.outstanding
        )


def schema_version(connection):
    """The provisioned version, or None. Never creates anything."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT 1 FROM information_schema.tables "
            "WHERE table_schema = %s AND table_name = 'schema_version'",
            [SCHEMA],
        )
        if cursor.fetchone() is None:
            return None
        cursor.execute(f"SELECT max(version) FROM {SCHEMA}.schema_version")
        return cursor.fetchone()[0]


def provision(connection):
    """Create or check the schema. Safe to repeat."""
    version = schema_version(connection)
    if version is not None and version > SCHEMA_VERSION:
        raise StoreError(
            f"The job schema is version {version}; this tool knows "
            f"{SCHEMA_VERSION}. Use the matching code revision."
        )
    with connection.cursor() as cursor:
        cursor.execute(DDL)
        if version is None:
            cursor.execute(
                f"INSERT INTO {SCHEMA}.schema_version VALUES (%s)",
                [SCHEMA_VERSION],
            )
    return SCHEMA_VERSION


def drop_schema(connection):
    """Drop only the job-owned schema. Safe if already absent."""
    with single_writer(connection):
        existed = schema_version(connection) is not None
        with connection.cursor() as cursor:
            cursor.execute(f"DROP SCHEMA IF EXISTS {SCHEMA} CASCADE")
        return existed


@dataclass
class Acceptance:
    record: Record
    # new | newer | observed | unchanged | older | conflict
    verdict: str

    @property
    def accepted(self):
        return self.verdict in ("new", "newer", "observed")


def judge(existing, incoming_time, incoming_digest):
    """How an incoming source version relates to the newest accepted one.

    Times are a post's modification time, or for undated terms and users
    the completed snapshot's observation time.
    """
    if existing is None:
        return "new"
    if incoming_time < existing.source_time:
        return "older"
    same_payload = incoming_digest == existing.payload_digest
    if incoming_time == existing.source_time:
        return "unchanged" if same_payload else "conflict"
    return "observed" if same_payload else "newer"


class Store:
    """Reads and writes working records.

    In a dry run nothing is written: accepted records live in memory, and
    a missing schema reads as empty.
    """

    def __init__(self, connection, dry_run=False):
        self.connection = connection
        self.dry_run = dry_run
        self.provisioned = schema_version(connection) is not None
        if not dry_run and not self.provisioned:
            raise StoreError("The job schema is not provisioned.")
        self.overlay = {}

    def get(self, kind, wp_id):
        key = (kind, int(wp_id))
        if key in self.overlay:
            return self.overlay[key]
        if not self.provisioned:
            return None
        rows = self._select("WHERE kind = %s AND wp_id = %s", [kind, wp_id])
        return rows[0] if rows else None

    def all(self, kind=None):
        found = {}
        if self.provisioned:
            where, params = ("WHERE kind = %s", [kind]) if kind else ("", [])
            found = {(r.kind, r.wp_id): r for r in self._select(where, params)}
        for key, record in self.overlay.items():
            if isinstance(record, Record) and kind in (None, key[0]):
                found[key] = record
        return sorted(found.values(), key=lambda r: (r.kind, r.wp_id))

    def owner_of(self, target_model, target_pk):
        """The record already pointing at a CMS object, if any."""
        for record in self.overlay.values():
            if (
                isinstance(record, Record)
                and record.target_model == target_model
                and record.target_pk == target_pk
            ):
                return record
        if not self.provisioned:
            return None
        rows = self._select(
            "WHERE target_model = %s AND target_pk = %s",
            [target_model, target_pk],
        )
        return rows[0] if rows else None

    def accept(self, kind, payload, source_time, snapshot_id):
        """Archive a source version unless an equal or newer one exists."""
        existing = self.get(kind, payload["id"])
        payload_digest = digest(payload)
        verdict = judge(existing, source_time, payload_digest)
        if verdict in ("older", "unchanged"):
            return Acceptance(existing, verdict)
        if verdict == "conflict":
            existing.source_conflict = payload_digest
            self.save(existing)
            return Acceptance(existing, verdict)
        base = existing or Record(
            kind=kind,
            wp_id=payload["id"],
            payload=payload,
            payload_digest=payload_digest,
            source_time=source_time,
            snapshot_id=snapshot_id,
        )
        record = replace(
            base,
            payload=payload,
            payload_digest=payload_digest,
            source_time=source_time,
            snapshot_id=snapshot_id,
            status=source_status(kind, payload),
            title=source_title(kind, payload),
            modified_gmt=source_time if kind in ("post", "media") else None,
            source_conflict="",
        )
        self.save(record)
        return Acceptance(record, verdict)

    def save(self, record):
        if self.dry_run:
            self.overlay[(record.kind, record.wp_id)] = record
            return
        values = [
            json.dumps(getattr(record, column))
            if column in JSON_COLUMNS
            else getattr(record, column)
            for column in COLUMNS
        ]
        names = ", ".join(COLUMNS)
        marks = ", ".join(
            "%s::jsonb" if column in JSON_COLUMNS else "%s"
            for column in COLUMNS
        )
        updates = ", ".join(
            f"{column} = EXCLUDED.{column}" for column in COLUMNS[2:]
        )
        with self.connection.cursor() as cursor:
            cursor.execute(
                f"INSERT INTO {SCHEMA}.record ({names}) VALUES ({marks}) "
                f"ON CONFLICT (kind, wp_id) DO UPDATE SET {updates}, "
                "updated_at = now()",
                values,
            )

    def upload_target(self, upload_key):
        if self.dry_run and ("upload", upload_key) in self.overlay:
            return self.overlay[("upload", upload_key)]
        if not self.provisioned:
            return None
        with self.connection.cursor() as cursor:
            cursor.execute(
                f"SELECT sha256, target_model, target_pk FROM {SCHEMA}.upload "
                "WHERE upload_key = %s",
                [upload_key],
            )
            return cursor.fetchone()

    def save_upload(self, upload_key, sha256, target_model, target_pk):
        if self.dry_run:
            self.overlay[("upload", upload_key)] = (
                sha256,
                target_model,
                target_pk,
            )
            return
        with self.connection.cursor() as cursor:
            cursor.execute(
                f"INSERT INTO {SCHEMA}.upload VALUES (%s, %s, %s, %s) "
                "ON CONFLICT (upload_key) DO UPDATE SET "
                "sha256 = EXCLUDED.sha256, "
                "target_model = EXCLUDED.target_model, "
                "target_pk = EXCLUDED.target_pk",
                [upload_key, sha256, target_model, target_pk],
            )

    def _select(self, where, params):
        names = ", ".join(COLUMNS)
        with self.connection.cursor() as cursor:
            cursor.execute(
                f"SELECT {names} FROM {SCHEMA}.record {where} "
                "ORDER BY kind, wp_id",
                params,
            )
            rows = cursor.fetchall()
        records = []
        for row in rows:
            values = dict(zip(COLUMNS, row, strict=True))
            for column in JSON_COLUMNS:
                if isinstance(values[column], str):
                    values[column] = json.loads(values[column])
            records.append(Record(**values))
        return records


def source_status(kind, payload):
    if kind in ("post", "media"):
        return payload.get("status", "")
    return ""


def source_title(kind, payload):
    if kind in ("post", "media"):
        title = payload.get("title") or {}
        return title.get("raw") or title.get("rendered") or ""
    return payload.get("name", "")


@contextmanager
def single_writer(connection):
    """Hold the job's advisory lock for the duration of a load."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_try_advisory_lock(%s)", [LOCK_KEY])
        if not cursor.fetchone()[0]:
            raise StoreError("Another load is running against this database.")
    try:
        yield
    finally:
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_unlock(%s)", [LOCK_KEY])
