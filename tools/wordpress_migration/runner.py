"""Managed job runner for asynchronous Juju/Pebble migration actions.

Loads an optional temporary secret file (unlinking it immediately), runs
`python -m tools.wordpress_migration ...` with output streamed to a log file,
writes atomic `status.json` updates, and packages verified operator exports
into a single `.tar.gz` archive for `juju scp`.
"""

import argparse
import json
import os
import shutil
import signal
import subprocess
import sys
import tarfile
import traceback
from pathlib import Path

from tools.wordpress_migration.config import read_env_file
from tools.wordpress_migration.snapshot import iso, utc_now, write_atomically

ARCHIVE_PREFIX = "wordpress-archive-"
TOP_BLOCKERS_LIMIT = 10


def parser():
    root = argparse.ArgumentParser(
        prog="python -m tools.wordpress_migration.runner",
        description="Run a migration subcommand with status tracking.",
    )
    root.add_argument("--job-dir", type=Path, required=True)
    root.add_argument("--job-id", required=True)
    root.add_argument(
        "--command", choices=("fetch", "load", "verify"), required=True
    )
    root.add_argument("--unit", required=True)
    root.add_argument("--latest-status", type=Path)
    root.add_argument("--secret-file", type=Path)
    root.add_argument("--report-path", type=Path)
    root.add_argument("--export-dir", type=Path)
    root.add_argument("--mapping-path", type=Path)
    root.add_argument(
        "cli_args",
        nargs=argparse.REMAINDER,
        help="Arguments forwarded to tools.wordpress_migration (after --)",
    )
    return root


def consume_secret_file(path):
    """Read key=value pairs from `path` and unlink it immediately."""
    if path is None:
        return {}
    path = Path(path)
    try:
        if not path.exists():
            return {}
        return read_env_file(path)
    finally:
        try:
            path.unlink(missing_ok=True)
        except OSError as error:
            print(f"cannot remove {path}: {error}", file=sys.stderr)


def write_status(job_dir, status, latest_status=None):
    payload = json.dumps(status, indent=1, ensure_ascii=False).encode()
    write_atomically(Path(job_dir) / "status.json", payload)
    if latest_status is not None:
        write_atomically(Path(latest_status), payload)


# What `wp-status` needs if the full status cannot be written.
ESSENTIAL_STATUS = (
    "job_id",
    "command",
    "unit",
    "state",
    "started_at",
    "finished_at",
    "exit_code",
    "log_path",
    "error",
)


def save_status(args, status):
    """Record `status`, even on a full disk. False if nothing could be written.

    The atomic write needs room for a second copy. If it fails, rewrite the
    short status in place: truncating the old file frees the space it needs.
    """
    try:
        write_status(args.job_dir, status, args.latest_status)
        return True
    except OSError as error:
        print(f"cannot write the job status: {error}", file=sys.stderr)
    short = json.dumps({key: status.get(key) for key in ESSENTIAL_STATUS})
    target = args.latest_status or args.job_dir / "status.json"
    try:
        Path(target).write_text(short)
        return True
    except OSError as error:
        print(f"cannot write the short job status: {error}", file=sys.stderr)
        return False


def initial_status(args):
    return {
        "job_id": args.job_id,
        "command": args.command,
        "unit": args.unit,
        "state": "running",
        "started_at": iso(utc_now()),
        "finished_at": None,
        "exit_code": None,
        "log_path": str(args.job_dir / "output.log"),
        "report_path": str(args.report_path) if args.report_path else None,
        "export_archive_path": None,
        "mapping_path": None,
        "summary": None,
        "blockers_count": None,
        "top_blockers": [],
        "error": None,
    }


def record_crash(args, error):
    """The runner itself failed: say so, with the traceback in the job log."""
    detail = "".join(traceback.format_exception(error))
    print(detail, file=sys.stderr)
    try:
        with (args.job_dir / "output.log").open("a") as log:
            log.write(f"\nrunner error:\n{detail}")
    except OSError:
        pass
    status = {
        **initial_status(args),
        "state": "failed",
        "finished_at": iso(utc_now()),
        "exit_code": 2,
        "error": f"runner error: {error}",
    }
    save_status(args, status)


def summarise_report(command, report_path):
    """Extract compact summary and blocker preview from a JSON report."""
    if not report_path or not Path(report_path).exists():
        return None, None, []
    try:
        data = json.loads(Path(report_path).read_text())
    except (OSError, json.JSONDecodeError):
        return None, None, []
    items = data.get("items") or []
    blockers = [i for i in items if i.get("severity") == "blocker"]
    top = [
        {
            "kind": i.get("kind"),
            "id": i.get("id"),
            "reason": i.get("reason", ""),
        }
        for i in blockers[:TOP_BLOCKERS_LIMIT]
    ]
    if command == "load":
        summary = {
            "snapshot": data.get("snapshot"),
            "scope": data.get("scope"),
            "dry_run": data.get("dry_run"),
            "counts": data.get("counts", {}),
        }
    elif command == "verify":
        summary = {
            "snapshot": data.get("snapshot"),
            "scope": data.get("scope"),
            "passed": data.get("passed"),
            "severities": data.get("severities", {}),
            "outcomes": data.get("outcomes", {}),
        }
    else:
        summary = {}
    return summary, len(blockers), top


def existing_archives(export_dir):
    if not export_dir or not Path(export_dir).exists():
        return set()
    return {
        p.name
        for p in Path(export_dir).iterdir()
        if p.is_dir() and p.name.startswith(ARCHIVE_PREFIX)
    }


def package_new_archive(export_dir, before_names):
    """Pack the export written by this job into `<name>.tar.gz`."""
    if not export_dir or not Path(export_dir).exists():
        return None
    export_dir = Path(export_dir)
    candidates = sorted(
        p
        for p in export_dir.iterdir()
        if p.is_dir()
        and p.name.startswith(ARCHIVE_PREFIX)
        and p.name not in before_names
        and (p / "export.json").is_file()
        and (p / "SHA256SUMS").is_file()
    )
    if not candidates:
        return None
    archive_dir = candidates[-1]
    bundle = export_dir / f"{archive_dir.name}.tar.gz"
    partial = export_dir / f".{archive_dir.name}.tar.gz.part"
    try:
        with tarfile.open(partial, "w:gz") as tar:
            tar.add(archive_dir, arcname=archive_dir.name)
        os.chmod(partial, 0o600)
        partial.replace(bundle)
    finally:
        partial.unlink(missing_ok=True)
    shutil.rmtree(archive_dir, ignore_errors=True)
    return bundle


def run_job(args, executable=sys.executable):
    """Run the job. Whatever happens, leave a final state behind."""
    try:
        return _run_job(args, executable)
    except Exception as error:
        record_crash(args, error)
        return 2


def _run_job(args, executable):
    cli_args = list(args.cli_args)
    if cli_args and cli_args[0] == "--":
        cli_args = cli_args[1:]
    if not cli_args:
        raise ValueError("No tools.wordpress_migration arguments supplied")

    args.job_dir.mkdir(parents=True, exist_ok=True)
    log_path = args.job_dir / "output.log"
    before_archives = existing_archives(args.export_dir)

    status = initial_status(args)
    save_status(args, status)

    env = dict(os.environ)
    env["PYTHONUNBUFFERED"] = "1"
    env.update(consume_secret_file(args.secret_file))

    stopped = False
    child = None

    def handle_term(signum, frame):
        nonlocal stopped
        stopped = True
        if child is not None and child.poll() is None:
            child.terminate()

    previous_term = signal.signal(signal.SIGTERM, handle_term)
    previous_int = signal.signal(signal.SIGINT, handle_term)
    try:
        with log_path.open("wb") as log_file:
            child = subprocess.Popen(
                [executable, "-m", "tools.wordpress_migration", *cli_args],
                stdout=log_file,
                stderr=subprocess.STDOUT,
                env=env,
            )
            while True:
                try:
                    exit_code = child.wait(timeout=1.0)
                    break
                except subprocess.TimeoutExpired:
                    if stopped:
                        try:
                            exit_code = child.wait(timeout=15.0)
                        except subprocess.TimeoutExpired:
                            child.kill()
                            exit_code = child.wait()
                        break
    finally:
        signal.signal(signal.SIGTERM, previous_term)
        signal.signal(signal.SIGINT, previous_int)
        consume_secret_file(args.secret_file)

    archive_bundle = None
    if not stopped:
        try:
            archive_bundle = package_new_archive(
                args.export_dir, before_archives
            )
        except Exception as error:
            status["error"] = f"export packaging failed: {error}"
            exit_code = 2

    summary, blockers_count, top_blockers = summarise_report(
        args.command, args.report_path
    )
    mapping_exists = args.mapping_path and args.mapping_path.is_file()
    report_exists = args.report_path and args.report_path.is_file()
    status.update(
        {
            "state": (
                "stopped"
                if stopped
                else ("succeeded" if exit_code == 0 else "failed")
            ),
            "finished_at": iso(utc_now()),
            "exit_code": exit_code,
            "report_path": str(args.report_path) if report_exists else None,
            "export_archive_path": (
                str(archive_bundle) if archive_bundle else None
            ),
            "mapping_path": str(args.mapping_path) if mapping_exists else None,
            "summary": summary,
            "blockers_count": blockers_count,
            "top_blockers": top_blockers,
        }
    )
    save_status(args, status)
    return 0 if stopped else exit_code


def main(argv=None):
    args = parser().parse_args(argv)
    return run_job(args)


if __name__ == "__main__":
    raise SystemExit(main())
