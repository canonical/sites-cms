"""Snapshot folders: written by fetch, read by load and verify.

A snapshot is built in a private staging folder and becomes visible under
its final name only once its manifest, written last, checks out.
"""

import fcntl
import hashlib
import json
import os
import shutil
from datetime import UTC, datetime
from pathlib import Path

FORMAT = 1
MANIFEST = "manifest.json"
STAGING = ".staging"
PROGRESS = "progress.json"
LOCK = "lock"
DEFAULT_ROOT = Path(".wordpress-snapshot")
TERM_FILES = ("categories", "tags", "groups", "topics", "users", "media")
REQUIRED_TERM_FILES = ("categories", "tags", "groups", "users", "media")
# Removed from every payload before it reaches the disk.
SECRET_KEYS = {"password", "application_passwords", "user_pass"}


class SnapshotError(Exception):
    pass


def canonical_json(data):
    return json.dumps(
        data, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode()


def digest(data):
    return hashlib.sha256(canonical_json(data)).hexdigest()


def file_sha256(path):
    sha = hashlib.sha256()
    with open(path, "rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            sha.update(chunk)
    return sha.hexdigest()


def utc_now():
    return datetime.now(UTC).replace(microsecond=0)


def iso(moment):
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def redact(payload):
    """Drop credentials; keep only the fact that a post has a password."""
    if isinstance(payload, list):
        return [redact(item) for item in payload]
    if not isinstance(payload, dict):
        return payload
    clean = {
        key: redact(value)
        for key, value in payload.items()
        if key not in SECRET_KEYS
    }
    if "password" in payload:
        clean["password_protected"] = bool(payload["password"])
    return clean


def write_atomically(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(path.name + ".part")
    partial.write_bytes(data)
    partial.replace(path)


class SnapshotWriter:
    """Builds one snapshot. Resumes downloads left in the staging folder."""

    def __init__(self, root=DEFAULT_ROOT):
        self.root = Path(root)
        self.staging = self.root / STAGING
        self.staging.mkdir(parents=True, exist_ok=True)
        os.chmod(self.root, 0o700)
        self._lock = open(self.staging / LOCK, "w")
        try:
            fcntl.flock(self._lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise SnapshotError(
                "Another fetch is using this folder."
            ) from error
        progress = self.staging / PROGRESS
        self.progress = (
            json.loads(progress.read_text()) if progress.exists() else {}
        )
        self.included = set()

    def write_json(self, relpath, data):
        write_atomically(
            self.staging / relpath,
            json.dumps(data, indent=1, ensure_ascii=False).encode(),
        )
        self.included.add(relpath)

    def path(self, relpath):
        return self.staging / relpath

    def reuse(self, key, relpath, previous=None):
        """True if a verified copy of `key` is now at `relpath`.

        Checks this staging folder first, then an earlier snapshot's
        entry `previous` as (path, sha256).
        """
        known = self.progress.get(key)
        target = self.staging / relpath
        if known and known["path"] == relpath and target.exists():
            if file_sha256(target) == known["sha256"]:
                self.included.add(relpath)
                return True
        if previous and Path(previous[0]).exists():
            if file_sha256(previous[0]) == previous[1]:
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(previous[0], target)
                self.record_file(key, relpath, previous[1])
                return True
        return False

    def record_file(self, key, relpath, sha256):
        self.progress[key] = {"path": relpath, "sha256": sha256}
        self.included.add(relpath)
        write_atomically(
            self.staging / PROGRESS, json.dumps(self.progress).encode()
        )

    def finalize(self, manifest, name):
        """Write the manifest last, check it, then publish the snapshot."""
        final = self.root / name
        if final.exists():
            raise SnapshotError(f"{final} already exists; not replacing it.")
        for path in sorted(self.staging.rglob("*"), reverse=True):
            relpath = path.relative_to(self.staging).as_posix()
            if path.is_file() and relpath not in self.included:
                if relpath not in (LOCK, PROGRESS):
                    path.unlink()
            elif path.is_dir() and not any(path.iterdir()):
                path.rmdir()
        manifest = {
            **manifest,
            "format": FORMAT,
            "id": name,
            "complete": True,
            "files": {
                relpath: file_sha256(self.staging / relpath)
                for relpath in sorted(self.included)
            },
        }
        write_atomically(
            self.staging / MANIFEST,
            json.dumps(manifest, indent=1, ensure_ascii=False).encode(),
        )
        open_snapshot(self.staging, allow_extra={LOCK, PROGRESS})
        (self.staging / PROGRESS).unlink(missing_ok=True)
        (self.staging / LOCK).unlink(missing_ok=True)
        self.staging.rename(final)
        self._lock.close()
        return final


class Snapshot:
    def __init__(self, path, manifest):
        self.path = Path(path)
        self.manifest = manifest

    @property
    def id(self):
        return self.manifest["id"]

    @property
    def mode(self):
        return self.manifest["scope"]["mode"]

    @property
    def observed_at(self):
        return parse_iso(self.manifest["window"]["until"])

    @property
    def post_ids(self):
        return list(self.manifest["posts"])

    def posts(self):
        for wp_id in self.post_ids:
            yield self.read(f"posts/{wp_id}.json")

    def read(self, relpath):
        return json.loads((self.path / relpath).read_text())

    def terms(self, name):
        relpath = f"{name}.json"
        if relpath not in self.manifest["files"]:
            return []
        return self.read(relpath)

    def _file(self, section, key):
        entry = self.manifest.get(section, {}).get(str(key))
        return self.path / entry["path"] if entry else None

    def media_file(self, media_id):
        return self._file("media_files", media_id)

    def upload_file(self, upload_key):
        return self._file("upload_files", upload_key)

    def author_photo(self, user_id):
        return self._file("author_photos", user_id)

    def file_sha256(self, section, key):
        entry = self.manifest.get(section, {}).get(str(key))
        return entry["sha256"] if entry else None


def open_snapshot(path, allow_extra=()):
    """Return the snapshot, or raise if it is incomplete or inconsistent."""
    path = Path(path)
    manifest_path = path / MANIFEST
    if not manifest_path.exists():
        raise SnapshotError(f"{path} has no manifest: it is incomplete.")
    try:
        manifest = json.loads(manifest_path.read_text())
    except json.JSONDecodeError as error:
        raise SnapshotError(f"{path}: the manifest is corrupt.") from error
    if manifest.get("format") != FORMAT or not manifest.get("complete"):
        raise SnapshotError(f"{path} is not a completed snapshot.")

    problems = []
    for relpath, expected in manifest["files"].items():
        file = path / relpath
        if not file.is_file():
            problems.append(f"missing {relpath}")
        elif file_sha256(file) != expected:
            problems.append(f"checksum mismatch in {relpath}")
    listed = set(manifest["files"]) | {MANIFEST, *allow_extra}
    for file in path.rglob("*"):
        relpath = file.relative_to(path).as_posix()
        if file.is_file() and relpath not in listed:
            problems.append(f"unexpected file {relpath}")
    post_files = {
        int(name[len("posts/") : -len(".json")])
        for name in manifest["files"]
        if name.startswith("posts/")
    }
    if post_files != set(manifest["posts"]):
        problems.append("post files do not match the manifest's post IDs")
    for name in REQUIRED_TERM_FILES:
        if f"{name}.json" not in manifest["files"]:
            problems.append(f"{name}.json is missing")
    if problems:
        shown = "; ".join(problems[:5])
        raise SnapshotError(f"{path} failed its integrity check: {shown}")
    return Snapshot(path, manifest)


def completed_snapshots(root=DEFAULT_ROOT):
    """Completed snapshot folders under `root`, oldest first."""
    found = []
    for child in Path(root).iterdir() if Path(root).exists() else []:
        manifest = child / MANIFEST
        if child.name.startswith(".") or not manifest.exists():
            continue
        try:
            data = json.loads(manifest.read_text())
        except json.JSONDecodeError:
            continue
        if data.get("complete"):
            found.append((data["completed_at"], child))
    return [path for _, path in sorted(found)]


def latest_snapshot(root=DEFAULT_ROOT):
    found = completed_snapshots(root)
    if not found:
        raise SnapshotError(f"No completed snapshot in {root}.")
    return found[-1]
