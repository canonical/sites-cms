# Copyright 2026 Canonical Ltd.
# See LICENSE.md at the repository root for licensing details.

"""Unit tests for the WordPress migration actions."""

import dataclasses
import json
import pathlib
import re
from datetime import datetime
from unittest import mock

import ops
import pytest
from ops import testing

import migration
from charm import SitesCmsCharm

WORKDIR_TOOL = ("/bin/python3", "-m", "tools.wordpress_migration.workdir")
SNAPSHOT = "20261209T120000Z-full"


def snapshot_names(snapshots=()):
    """Return what `workdir snapshots` prints."""
    return json.dumps({"snapshots": list(snapshots)})


def summary(snapshots=(), log_tail=(), free_bytes=10**10):
    """Return what `workdir summary` prints."""
    return json.dumps(
        {
            "used-bytes": 1024,
            "free-bytes": free_bytes,
            "snapshots": list(snapshots),
            "fetch-in-progress": False,
            "reports": ["/var/lib/wp-migration/reports/load-1.json"],
            "exports": [],
            "log-tail": list(log_tail),
        }
    )


@pytest.fixture(name="shm")
def shm_fixture(tmp_path: pathlib.Path) -> pathlib.Path:
    """Return the folder standing in for the container's /dev/shm."""
    shm = tmp_path / "shm"
    shm.mkdir()
    return shm


@pytest.fixture(name="workdir")
def workdir_fixture(tmp_path: pathlib.Path) -> pathlib.Path:
    """Return the folder standing in for the container's /var/lib/wp-migration."""
    workdir = tmp_path / "wp-migration"
    workdir.mkdir(exist_ok=True)
    return workdir


def migration_state(
    ready_state: testing.State,
    shm: pathlib.Path,
    snapshots=(),
    running=False,
    has_job=False,
    extra_execs=(),
    secrets=(),
    free_bytes=10**10,
    with_summary=True,
) -> testing.State:
    """Return the ready state with the migration's container set up."""
    container = ready_state.get_container("django-app")
    execs = {
        *container.execs,
        testing.Exec([*WORKDIR_TOOL, "snapshots"], stdout=snapshot_names(snapshots)),
        *extra_execs,
    }
    if with_summary:
        execs.add(
            testing.Exec(
                [*WORKDIR_TOOL, "summary"],
                stdout=summary(snapshots, free_bytes=free_bytes),
            )
        )
    layers = dict(container.layers)
    statuses = dict(container.service_statuses)
    if running or has_job:
        layers["wordpress-migration"] = ops.pebble.Layer(
            {
                "services": {
                    "wordpress-migration": {
                        "override": "replace",
                        "command": "/bin/python3 -m tools.wordpress_migration.runner",
                        "startup": "disabled",
                    }
                }
            }
        )
        statuses["wordpress-migration"] = (
            ops.pebble.ServiceStatus.ACTIVE if running else ops.pebble.ServiceStatus.INACTIVE
        )
    # Mounts keep these folders' contents across the run; see the workdir fixture.
    workdir = shm.parent / "wp-migration"
    workdir.mkdir(exist_ok=True)
    mounts = {
        **container.mounts,
        "shm": testing.Mount(location="/dev/shm", source=shm),
        "workdir": testing.Mount(location="/var/lib/wp-migration", source=workdir),
    }
    container = dataclasses.replace(
        container, execs=execs, layers=layers, service_statuses=statuses, mounts=mounts
    )
    return dataclasses.replace(ready_state, containers={container}, secrets=set(secrets))


def write_latest(workdir: pathlib.Path, latest: dict) -> None:
    """Write jobs/latest.json into the working folder."""
    path = workdir / "jobs/latest.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(latest))


def migration_layer(state: testing.State) -> dict:
    """Return the migration service from the output plan."""
    plan = state.get_container("django-app").plan
    return plan.services["wordpress-migration"].to_dict()


def test_actions_run_only_on_unit_zero(charmcraft, tmp_path, ready_state, shm):
    """Another unit refuses migration actions and names unit 0.

    arrange: unit sites-cms/1.
    act: run wp-status.
    assert: the action fails and names sites-cms/0.
    """
    meta = dict(charmcraft)
    actions = meta.pop("actions")
    config = meta.pop("config")
    root = tmp_path / "charm-1"
    root.mkdir()
    context = testing.Context(
        SitesCmsCharm,
        meta=meta,
        actions=actions,
        config=config,
        charm_root=root,
        app_name="sites-cms",
        unit_id=1,
    )

    with pytest.raises(testing.ActionFailed) as failure:
        context.run(context.on.action("wp-status"), migration_state(ready_state, shm))

    assert failure.value.message.endswith("juju run sites-cms/0 wp-status")


def test_fetch_starts_a_background_job_without_exposing_credentials(
    context, ready_state, shm, workdir
):
    """wp-fetch starts the job service; the credentials stay out of the plan.

    arrange: a user secret holding WordPress credentials.
    act: run wp-fetch in ids mode with that secret.
    assert: the service runs the runner with the ids file, the plan and the
        django service hold no WordPress variables, and the credentials are in
        a 0600 file under /dev/shm only.
    """
    secret = testing.Secret(
        tracked_content={"username": "editor", "application-password": "s3cret pass"},
    )
    state = migration_state(ready_state, shm, secrets=[secret])

    out = context.run(
        context.on.action(
            "wp-fetch",
            params={"wp-credentials": secret.id, "mode": "ids", "ids": "12, 34"},
        ),
        state,
    )

    results = context.action_results
    assert results["state"] == "running"
    assert results["unit"] == "sites-cms/0"
    service = migration_layer(out)
    assert service["startup"] == "disabled"
    assert service["user"] == "_daemon_"
    assert "--ids-file" in service["command"]
    assert "--skip-unreachable-hosts" not in service["command"]
    plan_text = json.dumps(out.get_container("django-app").plan.to_dict())
    assert "s3cret" not in plan_text
    assert "WORDPRESS_" not in plan_text
    (secret_file,) = shm.iterdir()
    assert secret_file.read_text() == (
        "WORDPRESS_USERNAME=editor\nWORDPRESS_APPLICATION_PASSWORD=s3cret pass\n"
    )
    assert secret_file.stat().st_mode & 0o777 == 0o600
    job_id = results["job-id"]
    ids = workdir / f"jobs/{job_id}/ids.txt"
    assert ids.read_text() == "12\n34\n"


def test_fetch_needs_a_readable_secret(context, ready_state, shm):
    """wp-fetch fails before starting anything if the secret is missing.

    arrange: no secret in the model.
    act: run wp-fetch with an unknown secret URI.
    assert: the action fails and no job service exists.
    """
    with pytest.raises(testing.ActionFailed) as failure:
        context.run(
            context.on.action("wp-fetch", params={"wp-credentials": "secret:nope"}),
            migration_state(ready_state, shm),
        )
    assert "wp-credentials" in failure.value.message


def test_a_second_job_is_refused_while_one_runs(context, ready_state, shm, workdir):
    """Only one migration job runs at a time.

    arrange: the job service is running.
    act: run wp-load.
    assert: the action fails and says a job is running.
    """
    state = migration_state(ready_state, shm, snapshots=[SNAPSHOT], running=True)
    write_latest(workdir, {"job_id": "fetch-1", "state": "running"})

    with pytest.raises(testing.ActionFailed) as failure:
        context.run(context.on.action("wp-load"), state)

    assert "fetch-1 is still running" in failure.value.message


def test_load_without_a_snapshot_says_to_fetch(context, ready_state, shm):
    """wp-load refuses to start when the pod holds no snapshot.

    arrange: no completed snapshot in the working folder.
    act: run wp-load.
    assert: the action fails and points to wp-fetch.
    """
    with pytest.raises(testing.ActionFailed) as failure:
        context.run(context.on.action("wp-load"), migration_state(ready_state, shm))
    assert "Run wp-fetch first" in failure.value.message


def test_load_starts_with_report_and_dry_run(context, ready_state, shm):
    """wp-load runs the load of the newest snapshot with a report.

    arrange: one completed snapshot.
    act: run wp-load with dry-run.
    assert: the job command loads with --dry-run and writes a report.
    """
    out = context.run(
        context.on.action("wp-load", params={"dry-run": True}),
        migration_state(ready_state, shm, snapshots=[SNAPSHOT]),
    )

    command = migration_layer(out)["command"]
    assert " load " in command and "--dry-run" in command
    assert "--report /var/lib/wp-migration/reports/load-" in command
    environment = migration_layer(out)["environment"]
    assert environment["DJANGO_SETTINGS_MODULE"] == "sites_cms.settings.production"
    assert environment["POSTGRESQL_DB_CONNECT_STRING"]


def test_verify_export_needs_an_environment(context, ready_state, shm):
    """wp-verify with export requires an environment name.

    arrange: one completed snapshot.
    act: run wp-verify with export and no environment.
    assert: the action fails.
    """
    with pytest.raises(testing.ActionFailed) as failure:
        context.run(
            context.on.action("wp-verify", params={"export": True}),
            migration_state(ready_state, shm, snapshots=[SNAPSHOT]),
        )
    assert "environment" in failure.value.message


def test_verify_writes_exceptions_and_export_arguments(context, ready_state, shm, workdir):
    """wp-verify passes inline exceptions as a file and asks for the exports.

    arrange: one completed snapshot.
    act: run wp-verify with exceptions, export and environment.
    assert: the command has the exceptions file, export folder and mapping.
    """
    exceptions = {"post:42": {"owner": "editorial", "disposition": "x", "reason": "y"}}

    out = context.run(
        context.on.action(
            "wp-verify",
            params={
                "exceptions": json.dumps(exceptions),
                "export": True,
                "environment": "staging",
            },
        ),
        migration_state(ready_state, shm, snapshots=[SNAPSHOT]),
    )

    command = migration_layer(out)["command"]
    assert "--exceptions" in command
    assert "--mapping-out /var/lib/wp-migration/exports/consumer-mapping-staging.json" in (command)
    assert "--export-dir /var/lib/wp-migration/exports" in command
    job_id = context.action_results["job-id"]
    written = workdir / f"jobs/{job_id}/exceptions.json"
    assert json.loads(written.read_text()) == exceptions


def test_status_reports_an_interrupted_job(context, ready_state, shm, workdir):
    """A job recorded as running with no process is reported as interrupted.

    arrange: latest.json says running; the service is inactive.
    act: run wp-status.
    assert: state is interrupted and the copy command is listed.
    """
    state = migration_state(ready_state, shm, has_job=True)
    write_latest(workdir, {"job_id": "load-1", "state": "running", "log_path": "/x.log"})

    context.run(context.on.action("wp-status"), state)

    results = context.action_results
    assert results["state"] == "interrupted"
    assert "load-1" in results["job"]
    assert results["copy-commands"] == (
        "juju scp --container django-app sites-cms/0:/var/lib/wp-migration/reports/load-1.json ."
    )


def test_status_is_idle_on_a_new_pod(context, ready_state, shm):
    """A fresh pod has no job record.

    arrange: no latest.json.
    act: run wp-status.
    assert: state is idle and no snapshots are listed.
    """
    context.run(context.on.action("wp-status"), migration_state(ready_state, shm))

    assert context.action_results["state"] == "idle"
    assert context.action_results["snapshots"] == "none"


def test_stop_stops_the_running_job(context, ready_state, shm, workdir):
    """wp-stop stops the service and records the job as stopped.

    arrange: the job service is running, and a leftover secret file exists.
    act: run wp-stop.
    assert: the service is inactive, latest.json says stopped and the secret
        file is gone.
    """
    state = migration_state(ready_state, shm, running=True)
    write_latest(workdir, {"job_id": "fetch-1", "state": "running"})
    (shm / "wp-migration-fetch-1.env").write_text("WORDPRESS_USERNAME=x\n")

    out = context.run(context.on.action("wp-stop"), state)

    container = out.get_container("django-app")
    assert container.service_statuses["wordpress-migration"] == (ops.pebble.ServiceStatus.INACTIVE)
    latest = json.loads((workdir / "jobs/latest.json").read_text())
    assert latest["state"] == "stopped"
    assert not list(shm.iterdir())


def test_cleanup_drop_schema_needs_confirmation(context, ready_state, shm):
    """Dropping the job schema needs the exact confirmation text.

    arrange: the ready unit.
    act: run wp-cleanup with drop-schema and a wrong confirmation.
    assert: the action fails before running anything.
    """
    with pytest.raises(testing.ActionFailed) as failure:
        context.run(
            context.on.action("wp-cleanup", params={"drop-schema": True, "confirm": "yes"}),
            migration_state(ready_state, shm),
        )
    assert "DROP wordpress_migration" in failure.value.message


def test_cleanup_prunes_and_drops_schema(context, ready_state, shm):
    """wp-cleanup prunes snapshots and drops the schema through the tool.

    arrange: the tool's prune and drop-schema commands succeed.
    act: run wp-cleanup with keep-snapshots and a confirmed drop-schema.
    assert: the results report both.
    """
    prune = testing.Exec(
        [*WORKDIR_TOOL, "prune"],
        stdout=json.dumps({"deleted-snapshots": ["a"], "kept-snapshots": ["b"]}),
    )
    drop = testing.Exec(
        ["/bin/python3", "-m", "tools.wordpress_migration", "drop-schema"],
        stdout="Dropped schema wordpress_migration.\n",
    )

    context.run(
        context.on.action(
            "wp-cleanup",
            params={
                "keep-snapshots": 1,
                "drop-schema": True,
                "confirm": "DROP wordpress_migration",
            },
        ),
        migration_state(ready_state, shm, extra_execs=[prune, drop]),
    )

    results = context.action_results
    assert results["deleted-snapshots"] == "a"
    assert results["kept-snapshots"] == "b"
    assert results["schema"] == "Dropped schema wordpress_migration."


def test_fetch_can_opt_in_to_skipping_unreachable_hosts(context, ready_state, shm):
    """skip-unreachable-hosts and download-hosts reach the tool when given.

    arrange: a credentials secret.
    act: run wp-fetch with both parameters.
    assert: the job command has both options, with the hosts normalised.
    """
    secret = testing.Secret(
        tracked_content={"username": "editor", "application-password": "x"},
    )

    out = context.run(
        context.on.action(
            "wp-fetch",
            params={
                "wp-credentials": secret.id,
                "skip-unreachable-hosts": True,
                "download-hosts": "Admin.Insights.Ubuntu.com, secure.gravatar.com",
            },
        ),
        migration_state(ready_state, shm, secrets=[secret]),
    )

    command = migration_layer(out)["command"]
    assert "--skip-unreachable-hosts" in command
    assert "--download-hosts admin.insights.ubuntu.com,secure.gravatar.com" in command


def test_status_says_how_to_resume_an_interrupted_job(context, ready_state, shm, workdir):
    """An interrupted job gets a hint to run the action again.

    arrange: latest.json says running; the service is inactive; disk is fine.
    act: run wp-status.
    assert: the hint says to run the same action again.
    """
    write_latest(workdir, {"job_id": "load-1", "state": "running"})

    context.run(context.on.action("wp-status"), migration_state(ready_state, shm, has_job=True))

    assert "Run the same action again to resume" in context.action_results["hint"]


def test_status_blames_a_full_disk_for_an_interrupted_job(context, ready_state, shm, workdir):
    """With almost no free space, the hint names the disk.

    arrange: latest.json says running; the service is inactive; 100 MiB free.
    act: run wp-status.
    assert: the hint points at disk space and wp-cleanup.
    """
    write_latest(workdir, {"job_id": "fetch-1", "state": "running"})
    state = migration_state(ready_state, shm, has_job=True, free_bytes=100 * 1024**2)

    context.run(context.on.action("wp-status"), state)

    hint = context.action_results["hint"]
    assert "Only 100 MiB is free" in hint and "wp-cleanup" in hint


def test_status_has_no_hint_when_nothing_was_interrupted(context, ready_state, shm):
    """A fresh pod has nothing to resume.

    arrange: no job record.
    act: run wp-status.
    assert: there is no hint.
    """
    context.run(context.on.action("wp-status"), migration_state(ready_state, shm))

    assert "hint" not in context.action_results


def test_load_checks_snapshots_without_measuring_the_folder(context, ready_state, shm):
    """Starting a load only lists snapshot names.

    arrange: one snapshot; the `summary` command (which measures the folder) is
        not available, so calling it would fail the action.
    act: run wp-load.
    assert: the load starts.
    """
    state = migration_state(ready_state, shm, snapshots=[SNAPSHOT], with_summary=False)

    out = context.run(context.on.action("wp-load"), state)

    assert " load " in migration_layer(out)["command"]


def test_job_ids_differ_within_one_second():
    """Two jobs started in the same second get different IDs.

    arrange: the clock stands still.
    act: make two IDs.
    assert: they share a prefix and differ, and both have the documented shape.
    """

    class Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 14, 6, 0, 0, tzinfo=tz)

    with mock.patch.object(migration, "datetime", Frozen):
        first, second = migration.new_job_id("load"), migration.new_job_id("load")

    assert first != second
    for job_id in (first, second):
        assert re.fullmatch(r"load-20261214T060000Z-[0-9a-f]{4}", job_id)


def failed_start():
    """Return the Pebble error for a service that failed to start."""
    change = ops.pebble.Change.from_dict(
        {
            "id": "1",
            "kind": "start",
            "summary": "Start service",
            "status": "Error",
            "ready": True,
            "spawn-time": "2026-12-14T06:00:00.0Z",
            "err": "exited quickly",
        }
    )
    return ops.pebble.ChangeError("cannot start service", change)


def test_a_job_that_never_started_is_reported_as_a_failure(context, ready_state, shm, workdir):
    """If Pebble cannot start the job and nothing was recorded, the action fails.

    arrange: a credentials secret, and a Pebble that fails to start the job.
    act: run wp-fetch.
    assert: the action fails, and no credentials are left in /dev/shm.
    """
    secret = testing.Secret(
        tracked_content={"username": "editor", "application-password": "x"},
    )
    state = migration_state(ready_state, shm, secrets=[secret])

    with mock.patch.object(ops.Container, "start", side_effect=failed_start()):
        with pytest.raises(testing.ActionFailed) as failure:
            context.run(context.on.action("wp-fetch", params={"wp-credentials": secret.id}), state)

    assert "cannot start service" in failure.value.message
    assert not list(shm.iterdir())


def test_a_job_that_ended_at_once_reports_how_it_ended(context, ready_state, shm, workdir):
    """A quick failure the runner recorded is reported, not turned into an error.

    arrange: the runner has recorded this job as failed, and Pebble calls the
        start failed because the job ended within a second.
    act: run wp-load.
    assert: the action succeeds and reports the job's recorded state.
    """
    write_latest(workdir, {"job_id": "load-fixed", "state": "failed", "exit_code": 2})
    state = migration_state(ready_state, shm, snapshots=[SNAPSHOT], has_job=True)

    with (
        mock.patch.object(migration, "new_job_id", return_value="load-fixed"),
        mock.patch.object(ops.Container, "start", side_effect=failed_start()),
    ):
        context.run(context.on.action("wp-load"), state)

    assert context.action_results["job-id"] == "load-fixed"
    assert context.action_results["state"] == "failed"
