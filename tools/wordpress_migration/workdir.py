"""The working folder used by the Juju migration actions.

    python -m tools.wordpress_migration.workdir snapshots --root DIR
    python -m tools.wordpress_migration.workdir summary --root DIR [--log F]
    python -m tools.wordpress_migration.workdir prune --root DIR --keep N
    python -m tools.wordpress_migration.workdir clear-exports --root DIR

Each command prints one JSON object, which the charm returns to operators.
"""

import argparse
import json
import shutil
import sys
from collections import deque
from pathlib import Path

from tools.wordpress_migration.snapshot import MANIFEST, STAGING

SNAPSHOTS = "snapshots"
REPORTS = "reports"
EXPORTS = "exports"


def completed_snapshot_names(root):
    """Names of completed snapshots, oldest first."""
    folder = Path(root) / SNAPSHOTS
    if not folder.is_dir():
        return []
    return sorted(
        path.name
        for path in folder.iterdir()
        if path.is_dir()
        and not path.name.startswith(".")
        and (path / MANIFEST).is_file()
    )


def folder_size(path):
    path = Path(path)
    if not path.exists():
        return 0
    return sum(f.stat().st_size for f in path.rglob("*") if f.is_file())


def log_tail(path, lines):
    if not path or lines <= 0 or not Path(path).is_file():
        return []
    with open(path, errors="replace") as log:
        return [line.rstrip("\n") for line in deque(log, maxlen=lines)]


def files_in(folder):
    folder = Path(folder)
    if not folder.is_dir():
        return []
    return sorted(str(p) for p in folder.iterdir() if p.is_file())


def summary(root, log=None, tail=20):
    root = Path(root)
    usage = shutil.disk_usage(root)
    return {
        "used-bytes": folder_size(root),
        "free-bytes": usage.free,
        "snapshots": completed_snapshot_names(root),
        "fetch-in-progress": (root / SNAPSHOTS / STAGING).is_dir(),
        "reports": files_in(root / REPORTS),
        "exports": files_in(root / EXPORTS),
        "log-tail": log_tail(log, tail),
    }


def prune(root, keep):
    """Delete all but the newest `keep` completed snapshots."""
    names = completed_snapshot_names(root)
    doomed = names[: max(len(names) - keep, 0)]
    for name in doomed:
        shutil.rmtree(Path(root) / SNAPSHOTS / name)
    return {
        "deleted-snapshots": doomed,
        "kept-snapshots": names[len(doomed) :],
    }


def clear_exports(root):
    deleted = []
    for name in (REPORTS, EXPORTS):
        folder = Path(root) / name
        if not folder.is_dir():
            continue
        for path in sorted(folder.iterdir()):
            deleted.append(str(path))
            if path.is_dir():
                shutil.rmtree(path)
            else:
                path.unlink()
    return {"deleted-files": deleted}


def parser():
    root = argparse.ArgumentParser(prog="python -m " + __spec__.name)
    commands = root.add_subparsers(dest="command", required=True)
    names = commands.add_parser(
        "snapshots", help="Only the names: cheap, unlike summary"
    )
    names.add_argument("--root", type=Path, required=True)
    show = commands.add_parser("summary")
    show.add_argument("--root", type=Path, required=True)
    show.add_argument("--log", type=Path)
    show.add_argument("--tail", type=int, default=20)
    trim = commands.add_parser("prune")
    trim.add_argument("--root", type=Path, required=True)
    trim.add_argument("--keep", type=int, required=True)
    clear = commands.add_parser("clear-exports")
    clear.add_argument("--root", type=Path, required=True)
    return root


def main(argv=None):
    args = parser().parse_args(argv)
    if args.command == "snapshots":
        result = {"snapshots": completed_snapshot_names(args.root)}
    elif args.command == "summary":
        result = summary(args.root, args.log, args.tail)
    elif args.command == "prune":
        if args.keep < 0:
            raise SystemExit("--keep must be 0 or more")
        result = prune(args.root, args.keep)
    else:
        result = clear_exports(args.root)
    json.dump(result, sys.stdout)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
