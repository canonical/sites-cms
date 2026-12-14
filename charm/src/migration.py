# Copyright 2026 Canonical Ltd.
# See LICENSE.md at the repository root for licensing details.

"""Juju actions that run the WordPress migration tool in the workload container.

fetch, load and verify run as a Pebble service, so an action returns at once and a
run of many hours never holds the unit's hook lock. Everything the job writes lives
in WORKDIR on the container's own filesystem, which is lost when the pod is
recreated. See docs/runbooks/wordpress-blog-migration.md.
"""

import json
import logging
import re
import secrets
import shlex
import typing
from datetime import UTC, datetime
from pathlib import PurePosixPath

import ops

logger = logging.getLogger(__name__)

WORKDIR = PurePosixPath("/var/lib/wp-migration")
SNAPSHOTS = WORKDIR / "snapshots"
JOBS = WORKDIR / "jobs"
REPORTS = WORKDIR / "reports"
EXPORTS = WORKDIR / "exports"
LATEST_STATUS = JOBS / "latest.json"
# A RAM-backed tmpfs, so WordPress credentials never reach a disk.
SECRETS_DIR = PurePosixPath("/dev/shm")
SECRET_PREFIX = "wp-migration-"

SERVICE = "wordpress-migration"
WORKLOAD_USER = "_daemon_"
PYTHON = "/bin/python3"
TOOL_ENVIRONMENT = {
    "PYTHONPATH": "/django/app:/django",
    "DJANGO_SETTINGS_MODULE": "sites_cms.settings.production",
}
DROP_CONFIRMATION = "DROP wordpress_migration"
# Below this, an interrupted job most likely ran out of disk space.
LOW_DISK_BYTES = 2 * 1024**3

SNAPSHOT_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
ENVIRONMENT_NAME = re.compile(r"^[a-z0-9][a-z0-9-]*$")
SECRET_KEYS = {
    "username": "WORDPRESS_USERNAME",
    "application-password": "WORDPRESS_APPLICATION_PASSWORD",
    "api-url": "WORDPRESS_API_URL",
}


class ActionInputError(Exception):
    """An action parameter or precondition the operator must fix."""


class WordPressMigration(ops.Object):
    """The wp-* actions, run only on unit 0 of the application."""

    def __init__(self, charm: ops.CharmBase, container_name: str):
        """Observe the wp-* actions.

        Args:
            charm: the charm the actions belong to; must provide is_ready() and
                _gen_environment(), as paas-charm's charms do.
            container_name: the workload container.
        """
        super().__init__(charm, "wordpress-migration")
        self.charm = charm
        self.container_name = container_name
        observe = charm.framework.observe
        observe(charm.on.wp_fetch_action, self._on_fetch)
        observe(charm.on.wp_load_action, self._on_load)
        observe(charm.on.wp_verify_action, self._on_verify)
        observe(charm.on.wp_status_action, self._on_status)
        observe(charm.on.wp_stop_action, self._on_stop)
        observe(charm.on.wp_cleanup_action, self._on_cleanup)

    @property
    def container(self) -> ops.Container:
        """The workload container."""
        return self.charm.unit.get_container(self.container_name)

    @property
    def target_unit(self) -> str:
        """The only unit that runs migration actions."""
        return f"{self.charm.app.name}/0"

    # Action handlers --------------------------------------------------------

    def _on_fetch(self, event: ops.ActionEvent) -> None:
        self._run(event, self._fetch, needs_database=False)

    def _on_load(self, event: ops.ActionEvent) -> None:
        self._run(event, self._load, needs_database=True)

    def _on_verify(self, event: ops.ActionEvent) -> None:
        self._run(event, self._verify, needs_database=True)

    def _on_status(self, event: ops.ActionEvent) -> None:
        self._run(event, self._status, needs_database=False)

    def _on_stop(self, event: ops.ActionEvent) -> None:
        self._run(event, self._stop, needs_database=False)

    def _on_cleanup(self, event: ops.ActionEvent) -> None:
        needs_database = bool(event.params.get("drop-schema"))
        self._run(event, self._cleanup, needs_database=needs_database)

    def _run(
        self,
        event: ops.ActionEvent,
        handler: typing.Callable[[ops.ActionEvent], dict],
        needs_database: bool,
    ) -> None:
        """Check the preconditions every action shares, then run `handler`."""
        if self.charm.unit.name != self.target_unit:
            event.fail(
                f"Migration actions run only on {self.target_unit}, where the "
                f"working files are. Run: juju run {self.target_unit} {_action_name(event)}"
            )
            return
        if not self.container.can_connect():
            event.fail("The workload container is not ready yet; try again shortly.")
            return
        if needs_database and not self.charm.is_ready():  # type: ignore[attr-defined]
            event.fail("The CMS is not ready: it needs its PostgreSQL integration.")
            return
        try:
            self._make_workdir()
            if not self._job_running():
                self._remove_leftover_secrets()
            results = handler(event)
        except ActionInputError as error:
            event.fail(str(error))
            return
        except (ops.pebble.ExecError, ops.pebble.ChangeError) as error:
            logger.exception("migration action failed")
            event.fail(f"The command failed in the workload container: {error}")
            return
        event.set_results({"unit": self.charm.unit.name, **results})

    def _fetch(self, event: ops.ActionEvent) -> dict:
        params = event.params
        job_id, job_dir = self._new_job("fetch")
        args = ["fetch", "--out", str(SNAPSHOTS)]
        mode = params.get("mode", "full")
        if mode == "sample":
            args.append("--sample")
        elif mode == "since":
            args += ["--since", _since_value(params.get("since"))]
        elif mode == "ids":
            ids_file = job_dir / "ids.txt"
            self._push(ids_file, "\n".join(_post_ids(params.get("ids"))) + "\n")
            args += ["--ids-file", str(ids_file)]
        if params.get("download-hosts"):
            args += ["--download-hosts", _download_hosts(params["download-hosts"])]
        if params.get("skip-unreachable-hosts", False):
            args.append("--skip-unreachable-hosts")
        secret = self._read_credentials(params.get("wp-credentials"))
        return self._launch(job_id, job_dir, "fetch", args, secret=secret)

    def _load(self, event: ops.ActionEvent) -> dict:
        params = event.params
        snapshot_args = self._snapshot_args(params.get("snapshot", "latest"))
        job_id, job_dir = self._new_job("load")
        report = REPORTS / f"{job_id}.json"
        args = ["load", "--out", str(SNAPSHOTS), "--report", str(report), *snapshot_args]
        if params.get("dry-run"):
            args.append("--dry-run")
        if params.get("force"):
            args.append("--force")
        return self._launch(job_id, job_dir, "load", args, report=report)

    def _verify(self, event: ops.ActionEvent) -> dict:
        params = event.params
        snapshot_args = self._snapshot_args(params.get("snapshot", "latest"))
        secret = None
        if params.get("against-wordpress"):
            secret = self._read_credentials(params.get("wp-credentials"))
        exceptions = _exceptions(params.get("exceptions"))
        mapping = None
        if params.get("export"):
            environment = params.get("environment") or ""
            if not ENVIRONMENT_NAME.match(environment):
                raise ActionInputError(
                    "export needs environment, a lowercase name such as staging."
                )
            mapping = EXPORTS / f"consumer-mapping-{environment}.json"

        job_id, job_dir = self._new_job("verify")
        report = REPORTS / f"{job_id}.json"
        args = ["verify", "--out", str(SNAPSHOTS), "--report", str(report), *snapshot_args]
        if secret:
            args.append("--against-wordpress")
        if exceptions is not None:
            exceptions_file = job_dir / "exceptions.json"
            self._push(exceptions_file, json.dumps(exceptions))
            args += ["--exceptions", str(exceptions_file)]
        if mapping:
            args += [
                "--export-dir",
                str(EXPORTS),
                "--mapping-out",
                str(mapping),
                "--environment",
                params["environment"],
            ]
        return self._launch(
            job_id,
            job_dir,
            "verify",
            args,
            secret=secret,
            report=report,
            export_dir=EXPORTS if mapping else None,
            mapping=mapping,
        )

    def _status(self, event: ops.ActionEvent) -> dict:
        latest = self._latest_status()
        log = latest.get("log_path") if latest else None
        tail = int(event.params.get("tail-lines", 20))
        args = ["summary", "--root", str(WORKDIR), "--tail", str(tail)]
        if log:
            args += ["--log", log]
        workdir = self._workdir_command(args)
        state = self._state(latest)
        results: dict[str, typing.Any] = {
            "state": state,
            "used-bytes": str(workdir["used-bytes"]),
            "free-bytes": str(workdir["free-bytes"]),
            "snapshots": ", ".join(workdir["snapshots"]) or "none",
            "fetch-in-progress": str(workdir["fetch-in-progress"]).lower(),
        }
        if state == "interrupted":
            results["hint"] = _interrupted_hint(workdir["free-bytes"])
        if latest:
            results["job"] = _job_summary(latest)
        if workdir["log-tail"]:
            results["log-tail"] = "\n".join(workdir["log-tail"])
        copy = self._copy_commands(workdir["reports"] + workdir["exports"])
        if copy:
            results["copy-commands"] = copy
        return results

    def _stop(self, _: ops.ActionEvent) -> dict:
        latest = self._latest_status()
        if not self._job_running():
            return {"state": self._state(latest), "message": "No job is running."}
        self.container.stop(SERVICE)
        self._remove_leftover_secrets()
        latest = self._latest_status()
        if latest and latest.get("state") == "running":
            # The runner was killed before it could record the stop itself.
            latest.update({"state": "stopped", "finished_at": _now()})
            self._push(LATEST_STATUS, json.dumps(latest, indent=1))
        return {"state": "stopped", "job-id": (latest or {}).get("job_id", "")}

    def _cleanup(self, event: ops.ActionEvent) -> dict:
        params = event.params
        keep = params.get("keep-snapshots")
        delete_exports = params.get("delete-exports", False)
        drop_schema = params.get("drop-schema", False)
        if keep is None and not delete_exports and not drop_schema:
            raise ActionInputError(
                "Nothing to do: give keep-snapshots, delete-exports=true or drop-schema=true."
            )
        if drop_schema and params.get("confirm") != DROP_CONFIRMATION:
            raise ActionInputError(f'drop-schema needs confirm="{DROP_CONFIRMATION}".')
        if self._job_running():
            raise ActionInputError("A migration job is running; stop it or wait first.")

        results: dict[str, str] = {}
        if keep is not None:
            pruned = self._workdir_command(
                ["prune", "--root", str(WORKDIR), "--keep", str(int(keep))]
            )
            results["deleted-snapshots"] = ", ".join(pruned["deleted-snapshots"]) or "none"
            results["kept-snapshots"] = ", ".join(pruned["kept-snapshots"]) or "none"
        if delete_exports:
            cleared = self._workdir_command(["clear-exports", "--root", str(WORKDIR)])
            results["deleted-files"] = str(len(cleared["deleted-files"]))
        if drop_schema:
            output = self._exec_tool(
                ["drop-schema", "--confirm", DROP_CONFIRMATION],
                environment=self._job_environment(),
            )
            results["schema"] = output.strip()
        return results

    # Jobs ---------------------------------------------------------------------

    def _new_job(self, command: str) -> tuple[str, PurePosixPath]:
        if self._job_running():
            latest = self._latest_status() or {}
            raise ActionInputError(
                f"Job {latest.get('job_id', 'unknown')} is still running. "
                "Check it with wp-status, or stop it with wp-stop."
            )
        job_id = new_job_id(command)
        job_dir = JOBS / job_id
        self._make_dir(job_dir)
        return job_id, job_dir

    def _launch(
        self,
        job_id: str,
        job_dir: PurePosixPath,
        command: str,
        tool_args: list[str],
        secret: dict[str, str] | None = None,
        report: PurePosixPath | None = None,
        export_dir: PurePosixPath | None = None,
        mapping: PurePosixPath | None = None,
    ) -> dict:
        """Start the runner as the migration Pebble service."""
        runner = [
            PYTHON,
            "-m",
            "tools.wordpress_migration.runner",
            "--job-dir",
            str(job_dir),
            "--job-id",
            job_id,
            "--command",
            command,
            "--unit",
            self.charm.unit.name,
            "--latest-status",
            str(LATEST_STATUS),
        ]
        if secret:
            secret_file = SECRETS_DIR / f"{SECRET_PREFIX}{job_id}.env"
            content = "".join(f"{key}={value}\n" for key, value in secret.items())
            self._push(secret_file, content, permissions=0o600)
            runner += ["--secret-file", str(secret_file)]
        if report:
            runner += ["--report-path", str(report)]
        if export_dir:
            runner += ["--export-dir", str(export_dir)]
        if mapping:
            runner += ["--mapping-path", str(mapping)]
        runner += ["--", *tool_args]

        layer: ops.pebble.LayerDict = {
            "summary": "WordPress migration job",
            "services": {
                SERVICE: {
                    "override": "replace",
                    "summary": f"WordPress migration {job_id}",
                    "command": shlex.join(runner),
                    "startup": "disabled",
                    "user": WORKLOAD_USER,
                    "group": WORKLOAD_USER,
                    "working-dir": str(WORKDIR),
                    "environment": self._job_environment(),
                    "on-success": "ignore",
                    "on-failure": "ignore",
                    "kill-delay": "30s",
                }
            },
        }
        self.container.add_layer(SERVICE, layer, combine=True)
        try:
            self.container.start(SERVICE)
        except ops.pebble.ChangeError:
            self._remove_leftover_secrets()
            # Pebble reports a job that ends within a second as a failed start.
            # That is fine when the runner recorded how it ended. Otherwise the
            # job never ran, and the action must say so.
            if not self._job_has_finished(job_id):
                raise
            logger.info("migration job %s exited straight away", job_id)
        latest = self._latest_status()
        if self._job_running():
            state = "running"
        elif latest and latest.get("job_id") == job_id:
            state = latest.get("state", "unknown")
        else:
            state = "started"
        return {
            "job-id": job_id,
            "state": state,
            "log": str(job_dir / "output.log"),
            "next": f"juju run {self.charm.unit.name} wp-status",
        }

    def _job_has_finished(self, job_id: str) -> bool:
        latest = self._latest_status()
        return bool(latest and latest.get("job_id") == job_id and latest.get("state") != "running")

    def _job_environment(self) -> dict[str, str]:
        environment = dict(self.charm._gen_environment())  # type: ignore[attr-defined]
        environment.update(TOOL_ENVIRONMENT)
        return environment

    def _job_running(self) -> bool:
        try:
            return self.container.get_service(SERVICE).is_running()
        except ops.ModelError:
            return False

    def _latest_status(self) -> dict | None:
        if not self.container.exists(LATEST_STATUS):
            return None
        try:
            return json.loads(self.container.pull(LATEST_STATUS).read())
        except json.JSONDecodeError:
            return None

    def _state(self, latest: dict | None) -> str:
        if self._job_running():
            return "running"
        if not latest:
            return "idle"
        if latest.get("state") == "running":
            # The record says running but no process exists: the container
            # restarted or the runner was killed.
            return "interrupted"
        return latest.get("state", "unknown")

    def _snapshot_args(self, snapshot: str) -> list[str]:
        """Check a completed snapshot exists; return the tool's arguments for it."""
        if snapshot == "latest":
            if not self._completed_snapshots():
                raise ActionInputError(
                    "No completed snapshot on this unit. Run wp-fetch first; "
                    "snapshots are lost when the pod is recreated."
                )
            return []
        if not SNAPSHOT_NAME.match(snapshot):
            raise ActionInputError(f"Not a snapshot name: {snapshot!r}.")
        if snapshot not in self._completed_snapshots():
            raise ActionInputError(
                f"Snapshot {snapshot} is not on this unit. wp-status lists the snapshots."
            )
        return ["--snapshot", str(SNAPSHOTS / snapshot)]

    def _completed_snapshots(self) -> list[str]:
        return self._workdir_command(["snapshots", "--root", str(WORKDIR)])["snapshots"]

    def _copy_commands(self, paths: list[str]) -> str:
        unit = self.charm.unit.name
        return "\n".join(
            f"juju scp --container {self.container_name} {unit}:{path} ." for path in paths
        )

    # Workload helpers -------------------------------------------------------

    def _read_credentials(self, uri: str | None) -> dict[str, str]:
        if not uri:
            raise ActionInputError("wp-credentials is required: a Juju secret URI.")
        try:
            content = self.charm.model.get_secret(id=uri).get_content(refresh=True)
        except (ops.SecretNotFoundError, ops.ModelError) as error:
            raise ActionInputError(
                "Cannot read the wp-credentials secret. Check the URI and run: "
                f"juju grant-secret <secret> {self.charm.app.name}"
            ) from error
        missing = [key for key in ("username", "application-password") if not content.get(key)]
        if missing:
            raise ActionInputError(f"The wp-credentials secret has no {', '.join(missing)}.")
        values = {}
        for key, variable in SECRET_KEYS.items():
            value = content.get(key)
            if value:
                if "\n" in value:
                    raise ActionInputError(f"The secret's {key} must be a single line.")
                values[variable] = value
        return values

    def _workdir_command(self, args: list[str]) -> dict:
        output = self._exec(
            [PYTHON, "-m", "tools.wordpress_migration.workdir", *args],
            environment=TOOL_ENVIRONMENT,
        )
        return json.loads(output)

    def _exec_tool(self, args: list[str], environment: dict[str, str]) -> str:
        return self._exec([PYTHON, "-m", "tools.wordpress_migration", *args], environment)

    def _exec(self, command: list[str], environment: dict[str, str]) -> str:
        process = self.container.exec(
            command,
            environment=environment,
            user=WORKLOAD_USER,
            group=WORKLOAD_USER,
            working_dir=str(WORKDIR),
        )
        stdout, _ = process.wait_output()
        return stdout

    def _make_workdir(self) -> None:
        for folder in (WORKDIR, SNAPSHOTS, JOBS, REPORTS, EXPORTS):
            self._make_dir(folder)

    def _make_dir(self, path: PurePosixPath) -> None:
        self.container.make_dir(
            path,
            make_parents=True,
            permissions=0o700,
            user=WORKLOAD_USER,
            group=WORKLOAD_USER,
        )

    def _push(self, path: PurePosixPath, content: str, permissions: int = 0o600) -> None:
        self.container.push(
            path,
            content,
            permissions=permissions,
            user=WORKLOAD_USER,
            group=WORKLOAD_USER,
        )

    def _remove_leftover_secrets(self) -> None:
        for info in self.container.list_files(SECRETS_DIR, pattern=f"{SECRET_PREFIX}*"):
            self.container.remove_path(info.path)


# Parameter checks -------------------------------------------------------------


def new_job_id(command: str) -> str:
    """Return a job ID that stays unique when two jobs start in one second."""
    return f"{command}-{datetime.now(UTC):%Y%m%dT%H%M%SZ}-{secrets.token_hex(2)}"


def _action_name(event: ops.ActionEvent) -> str:
    """Return the name an operator types: wp_status_action becomes wp-status."""
    return event.handle.kind.removesuffix("_action").replace("_", "-")


def _since_value(value: str | None) -> str:
    if not value:
        raise ActionInputError('mode=since needs since: an ISO date or "last".')
    if value == "last":
        return value
    try:
        datetime.fromisoformat(value)
    except ValueError as error:
        raise ActionInputError(f"since is not an ISO date: {value!r}.") from error
    return value


def _post_ids(value: str | None) -> list[str]:
    ids = [part for part in re.split(r"[\s,]+", value or "") if part]
    if not ids:
        raise ActionInputError("mode=ids needs ids: post IDs separated by commas.")
    bad = [part for part in ids if not part.isdigit()]
    if bad:
        raise ActionInputError(f"Not post IDs: {', '.join(bad[:5])}.")
    return ids


def _download_hosts(value: str) -> str:
    hosts = [host.strip().lower() for host in value.split(",") if host.strip()]
    if not hosts or not all(re.fullmatch(r"[a-z0-9.-]+", host) for host in hosts):
        raise ActionInputError("download-hosts must be comma-separated host names.")
    return ",".join(hosts)


def _exceptions(value: str | None) -> dict | None:
    if not value:
        return None
    try:
        exceptions = json.loads(value)
    except json.JSONDecodeError as error:
        raise ActionInputError(f"exceptions is not valid JSON: {error}.") from error
    if not isinstance(exceptions, dict):
        raise ActionInputError('exceptions must be a JSON object such as {"post:42": {...}}.')
    return exceptions


def _interrupted_hint(free_bytes: int) -> str:
    if free_bytes < LOW_DISK_BYTES:
        return (
            f"Only {free_bytes // 1024**2} MiB is free in the working folder, so the job "
            "most likely ran out of disk space. Free space with wp-cleanup, then run the "
            "same action again."
        )
    return (
        "The job's process ended without recording a result: the container restarted "
        "or the job was killed. Run the same action again to resume."
    )


def _job_summary(latest: dict) -> str:
    keys = (
        "job_id",
        "command",
        "state",
        "started_at",
        "finished_at",
        "exit_code",
        "blockers_count",
        "summary",
        "top_blockers",
        "error",
    )
    return json.dumps({key: latest.get(key) for key in keys}, indent=1)


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
