"""Command line: fetch, load and verify.

    python -m tools.wordpress_migration fetch --sample
    python -m tools.wordpress_migration load --dry-run
    python -m tools.wordpress_migration verify --export-dir <private dir>
    python -m tools.wordpress_migration drop-schema --confirm <text>

`load` and `verify` start Django with DJANGO_SETTINGS_MODULE, so they need
the CMS package (`sites_cms/`) on PYTHONPATH. `fetch` does not use Django.
"""

import argparse
import json
import logging
import os
import sys
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

from tools.wordpress_migration.config import ConfigError, wordpress_config
from tools.wordpress_migration.http import FetchError
from tools.wordpress_migration.snapshot import (
    DEFAULT_ROOT,
    MANIFEST,
    SnapshotError,
    latest_snapshot,
    open_snapshot,
    write_atomically,
)
from tools.wordpress_migration.store import StoreError

log = logging.getLogger("tools.wordpress_migration")
DEFAULT_ENV_FILE = ".wordpress-migration.env"


def since_date(value):
    if value == "last":
        return value
    moment = datetime.fromisoformat(value)
    return moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment


def parser():
    root = argparse.ArgumentParser(
        prog="python -m tools.wordpress_migration",
        description="Move the WordPress blog into the CMS.",
    )
    root.add_argument("-v", "--verbose", action="store_true")
    commands = root.add_subparsers(dest="command", required=True)

    fetch = commands.add_parser(
        "fetch",
        help="Download from WordPress into a new snapshot folder",
        description="Needs WORDPRESS_USERNAME and "
        "WORDPRESS_APPLICATION_PASSWORD. Does not use the CMS database.",
    )
    scope = fetch.add_mutually_exclusive_group()
    scope.add_argument(
        "--sample", action="store_true", help="About 500 posts, every kind"
    )
    scope.add_argument("--ids-file", type=Path, help="Post IDs, one per line")
    scope.add_argument(
        "--since",
        type=since_date,
        metavar="DATE|last",
        help="Posts modified on or after a UTC date, or since the last "
        "completed snapshot",
    )
    fetch.add_argument("--out", type=Path, default=DEFAULT_ROOT)
    fetch.add_argument("--env-file", type=Path, default=DEFAULT_ENV_FILE)
    fetch.add_argument(
        "--download-hosts",
        help="Comma-separated approved upload/avatar hostnames to download "
        "from (default: all approved hosts)",
    )
    fetch.add_argument(
        "--skip-unreachable-hosts",
        action="store_true",
        help="Skip a host's remaining files after 3 in a row fail to "
        "connect or time out. Never skips the WordPress API's own host",
    )

    load = commands.add_parser(
        "load", help="Load a snapshot into the CMS database"
    )
    load.add_argument(
        "--snapshot", type=Path, help="Default: the newest completed one"
    )
    load.add_argument("--out", type=Path, default=DEFAULT_ROOT)
    load.add_argument(
        "--dry-run",
        action="store_true",
        help="Report what would change; write nothing",
    )
    load.add_argument(
        "--force",
        action="store_true",
        help="Apply the newest WordPress version over CMS edits",
    )
    load.add_argument("--report", type=Path, help="Write the report as JSON")

    verify = commands.add_parser(
        "verify", help="Check the CMS against a snapshot"
    )
    verify.add_argument("--snapshot", type=Path)
    verify.add_argument("--out", type=Path, default=DEFAULT_ROOT)
    verify.add_argument("--report", type=Path)
    verify.add_argument(
        "--against-wordpress",
        action="store_true",
        help="Also compare every ID with live WordPress (full snapshots)",
    )
    verify.add_argument("--env-file", type=Path, default=DEFAULT_ENV_FILE)
    verify.add_argument(
        "--inventory",
        type=Path,
        help="Consumer ID inventory. Default: the reviewed one in this tool",
    )
    verify.add_argument(
        "--exceptions",
        type=Path,
        help='JSON of documented exceptions: {"post:42": {"owner": ..., '
        '"disposition": ..., "reason": ...}}',
    )
    verify.add_argument(
        "--export-dir",
        type=Path,
        help="Write the restricted operator export under this folder",
    )
    verify.add_argument(
        "--mapping-out",
        type=Path,
        help="Write the consumer ID mapping to this file",
    )
    verify.add_argument(
        "--environment", help="Name of the target, e.g. production"
    )

    drop = commands.add_parser(
        "drop-schema",
        help="Drop only the wordpress_migration tracking schema",
    )
    drop.add_argument(
        "--confirm",
        required=True,
        help='Must equal "DROP wordpress_migration"',
    )
    return root


def snapshot_from(args):
    path = args.snapshot or latest_snapshot(args.out)
    return open_snapshot(path)


def api_client(env_file):
    from tools.wordpress_migration.http import ApiClient

    return ApiClient(wordpress_config(env_file=env_file))


def setup_django():
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "sites_cms.settings.dev")
    import django

    django.setup()


def write_report(path, data):
    if path:
        write_atomically(
            Path(path), json.dumps(data, indent=1, ensure_ascii=False).encode()
        )


def summarise(counts):
    for kind, outcomes in sorted(counts.items()):
        shown = ", ".join(f"{n} {o}" for o, n in sorted(outcomes.items()))
        print(f"  {kind}: {shown}")


def run_fetch(args):
    from tools.wordpress_migration.fetch import (
        Fetcher,
        read_ids_file,
        since_last,
    )
    from tools.wordpress_migration.http import Downloader, approved_downloads

    try:
        approved = approved_downloads(
            args.download_hosts.split(",")
            if args.download_hosts is not None
            else None
        )
    except ValueError as error:
        raise ConfigError(str(error)) from error
    client = api_client(args.env_file)
    since = since_last(args.out) if args.since == "last" else args.since
    ids = read_ids_file(args.ids_file) if args.ids_file else None
    mode = "sample" if args.sample else "ids" if ids else "full"
    if since:
        mode = "since"
    downloader = Downloader(
        approved=approved,
        skip_unreachable_hosts=args.skip_unreachable_hosts,
        protected_hosts={urlsplit(client.origin).hostname},
    )
    fetcher = Fetcher(client, downloader, args.out)
    path = fetcher.run(mode, since=since, ids=ids, sample=args.sample)
    print(f"Snapshot complete: {path}")
    print_missing_files(path)
    return 0


def print_missing_files(snapshot_path):
    """One line saying how many files were not downloaded, and why."""
    manifest = json.loads((Path(snapshot_path) / MANIFEST).read_text())
    missing = manifest.get("missing_files", [])
    if missing:
        reasons = Counter(item["reason"] for item in missing)
        shown = ", ".join(f"{n} {why}" for why, n in reasons.most_common())
        print(f"Files not downloaded: {len(missing)} ({shown})")


def run_load(args):
    snapshot = snapshot_from(args)
    setup_django()
    from django.db import connection

    from tools.wordpress_migration.load import load
    from tools.wordpress_migration.store import Store, provision

    if not args.dry_run:
        provision(connection)
    store = Store(connection, dry_run=args.dry_run)
    report = load(
        snapshot, store, connection, dry_run=args.dry_run, force=args.force
    )
    data = report.as_dict()
    write_report(args.report, data)
    print(f"{'Dry run of ' if args.dry_run else 'Loaded '}{snapshot.id}:")
    summarise(data["counts"])
    blockers = report.blockers
    if blockers:
        print(f"{len(blockers)} objects failed; see the report.")
    return 1 if blockers else 0


def run_verify(args):
    snapshot = snapshot_from(args)
    if args.mapping_out and not args.environment:
        raise ConfigError("--mapping-out needs --environment")
    client = api_client(args.env_file) if args.against_wordpress else None
    setup_django()
    from django.db import connection

    from tools.wordpress_migration.store import Store, schema_version
    from tools.wordpress_migration.verify import (
        INVENTORY,
        Verifier,
        consumer_mapping,
        load_inventory,
        write_export,
        write_mapping,
    )

    store = Store(connection, dry_run=True)
    inventory = load_inventory(args.inventory or INVENTORY)
    verifier = Verifier(snapshot, store)
    report = verifier.run(inventory=inventory, against=client)
    if args.exceptions:
        report.apply_exceptions(json.loads(args.exceptions.read_text()))
    write_report(args.report, report.as_dict())
    if args.export_dir and schema_version(connection) is not None:
        print(
            f"Operator export: {write_export(store, report, args.export_dir)}"
        )
    if args.mapping_out:
        write_mapping(
            args.mapping_out,
            consumer_mapping(store, args.environment, report),
        )
        print(f"Consumer mapping: {args.mapping_out}")
    severities = report.as_dict()["severities"]
    print(f"Verified {snapshot.id}: {severities}")
    if report.blockers:
        print(f"{len(report.blockers)} blockers; see the report.")
        return 1
    return 0


def run_drop_schema(args):
    expected = "DROP wordpress_migration"
    if args.confirm != expected:
        raise ConfigError(f'--confirm must be "{expected}"')
    setup_django()
    from django.db import connection

    from tools.wordpress_migration.store import drop_schema

    existed = drop_schema(connection)
    print(
        "Dropped schema wordpress_migration."
        if existed
        else "Schema wordpress_migration did not exist."
    )
    return 0


def main(argv=None):
    args = parser().parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    commands = {
        "fetch": run_fetch,
        "load": run_load,
        "verify": run_verify,
        "drop-schema": run_drop_schema,
    }
    try:
        return commands[args.command](args)
    except (ConfigError, SnapshotError, FetchError, StoreError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
