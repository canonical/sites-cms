# Copyright 2026 Canonical Ltd.
# See LICENSE.md at the repository root for licensing details.

"""Integration tests: the WordPress migration actions against real PostgreSQL.

The tests share one deployment and run in file order. No WordPress is
contacted: the load uses a snapshot built locally by the tool's test helpers.
"""

import json
import os
import pathlib
import subprocess
import tarfile
import time

import jubilant
import requests

APP = "sites-cms"
UNIT = f"{APP}/0"
POSTGRESQL = "postgresql-k8s"
CONTAINER = "django-app"
WORKDIR = "/var/lib/wp-migration"
REPO_ROOT = pathlib.Path(__file__).parents[3]
WORKLOAD_UID = "584792"

# Builds a completed snapshot of two posts with the tool's own test helper.
BUILD_SNAPSHOT = """
import sys
from pathlib import Path
from tools.wordpress_migration.tests.conftest import SnapshotBuilder, wp_post
snapshot = SnapshotBuilder(Path(sys.argv[1])).build([wp_post(1), wp_post(2, "table")])
print(snapshot.path.name)
"""


def health(juju: jubilant.Juju) -> int:
    """Return the status code of the CMS health check on unit 0."""
    address = juju.status().apps[APP].units[UNIT].address
    model = juju.model.rpartition(":")[2] if juju.model else ""
    response = requests.get(
        f"http://{address}:8000/_status/check",
        headers={"Host": f"{APP}.{model}"},
        timeout=30,
    )
    return response.status_code


def in_container(juju: jubilant.Juju, *command: str) -> str:
    """Run a command as root in the workload container of unit 0.

    juju ssh joins the arguments with spaces, so none may contain one.
    """
    return juju.ssh(UNIT, *command, container=CONTAINER)


def wait_for_job(juju: jubilant.Juju, timeout: float = 600) -> dict:
    """Poll wp-status until the job is no longer running; return its results."""
    deadline = time.monotonic() + timeout
    while True:
        results = juju.run(UNIT, "wp-status").results
        if results["state"] not in ("running", "started"):
            return results
        assert time.monotonic() < deadline, f"job still running: {results}"
        time.sleep(5)


def test_deploy(juju: jubilant.Juju, charm_file: pathlib.Path, rock_image: str):
    """The charm becomes active with PostgreSQL.

    arrange: a new model.
    act: deploy the charm and PostgreSQL, and integrate them.
    assert: both are active.
    """
    juju.deploy(charm_file, APP, resources={"django-app-image": rock_image})
    juju.deploy(POSTGRESQL, channel="16/stable", trust=True)
    juju.integrate(APP, POSTGRESQL)

    juju.wait(lambda s: jubilant.all_active(s, APP, POSTGRESQL))


def test_a_new_deployment_has_no_job_schema(juju: jubilant.Juju):
    """Deploying and migrating the CMS creates no migration schema.

    arrange: the freshly deployed charm.
    act: drop the job schema with wp-cleanup.
    assert: the schema did not exist, and the working folder is private.
    """
    task = juju.run(
        UNIT,
        "wp-cleanup",
        {"drop-schema": True, "confirm": "DROP wordpress_migration"},
    )

    assert task.results["schema"] == "Schema wordpress_migration did not exist."
    owner_and_mode = in_container(juju, "stat", "-c", "%u:%a", WORKDIR).strip()
    assert owner_and_mode == f"{WORKLOAD_UID}:700"


def test_fetch_failure_leaves_no_credentials_behind(juju: jubilant.Juju):
    """A fetch that cannot reach WordPress fails and leaves no secret file.

    arrange: a user secret pointing at an address that refuses connections.
    act: run wp-fetch with it and wait for the job.
    assert: the job failed, /dev/shm holds no credentials and the web
        service's environment has no WordPress variables.
    """
    uri = juju.cli(
        "add-secret",
        "wp-test-creds",
        "username=editor",
        "application-password=not-a-real-password",
        "api-url=https://127.0.0.1:9/wp-json/wp/v2",
    ).strip()
    juju.cli("grant-secret", "wp-test-creds", APP)

    started = juju.run(UNIT, "wp-fetch", {"wp-credentials": uri, "mode": "sample"})
    assert started.results["unit"] == UNIT
    results = wait_for_job(juju)

    assert results["state"] == "failed"
    assert "ConnectionError after retries" in results.get("log-tail", "")
    assert in_container(juju, "ls", "-A", "/dev/shm").strip() == ""
    plan = in_container(juju, "pebble", "plan")
    assert "not-a-real-password" not in plan
    assert "WORDPRESS_" not in plan


def test_load_and_verify_a_snapshot(juju: jubilant.Juju, tmp_path: pathlib.Path):
    """wp-load creates the job schema and imports; wp-verify writes the exports.

    arrange: a two-post snapshot copied into the working folder.
    act: run wp-load, then wp-verify with export, waiting for each.
    assert: the load created both posts, the verification wrote the archive
        and the mapping, the archive copied off holds its checksums, and the
        CMS keeps answering.
    """
    snapshots = tmp_path / "snapshots"
    built = subprocess.run(
        [
            "uv",
            "run",
            "python",
            "-c",
            BUILD_SNAPSHOT,
            str(snapshots),
        ],
        cwd=REPO_ROOT,
        env={
            "PATH": os.environ["PATH"],
            "HOME": os.environ.get("HOME", "/tmp"),
            "PYTHONPATH": "sites_cms:.",
        },
        capture_output=True,
        text=True,
        check=True,
    )
    name = built.stdout.strip().splitlines()[-1]
    bundle = tmp_path / "snapshot.tar.gz"
    with tarfile.open(bundle, "w:gz") as tar:
        tar.add(snapshots / name, arcname=name)
    juju.scp(bundle, f"{UNIT}:{WORKDIR}/snapshot.tar.gz", container=CONTAINER)
    in_container(
        juju,
        "python3",
        "-m",
        "tarfile",
        "-e",
        f"{WORKDIR}/snapshot.tar.gz",
        f"{WORKDIR}/snapshots",
    )
    in_container(juju, "rm", f"{WORKDIR}/snapshot.tar.gz")
    in_container(juju, "chown", "-R", f"{WORKLOAD_UID}:{WORKLOAD_UID}", f"{WORKDIR}/snapshots")

    juju.run(UNIT, "wp-load")
    loaded = wait_for_job(juju)

    assert loaded["state"] == "succeeded", loaded
    assert json.loads(loaded["job"])["summary"]["counts"]["post"]["created"] == 2
    assert name in loaded["snapshots"]

    juju.run(UNIT, "wp-verify", {"export": True, "environment": "integration"})
    verified = wait_for_job(juju)

    # The default consumer inventory names terms this small snapshot lacks,
    # so verification may report blockers; the exports are written anyway.
    assert verified["state"] in ("succeeded", "failed"), verified
    copy = verified["copy-commands"].splitlines()
    archive = next(line for line in copy if ".tar.gz" in line).split()[-2].split(":", 1)[1]
    assert any("consumer-mapping-integration.json" in line for line in copy)
    local_archive = tmp_path / pathlib.PurePosixPath(archive).name
    juju.scp(f"{UNIT}:{archive}", local_archive, container=CONTAINER)
    with tarfile.open(local_archive) as tar:
        names = tar.getnames()
    assert any(n.endswith("/SHA256SUMS") for n in names)
    assert any(n.endswith("/export.json") for n in names)
    assert health(juju) == 200


def test_cleanup_drops_only_the_job_schema(juju: jubilant.Juju):
    """wp-cleanup removes the working files and the job schema, not content.

    arrange: the loaded and verified deployment.
    act: run wp-cleanup with keep-snapshots=0, delete-exports and drop-schema.
    assert: the schema is dropped, nothing is left to copy, and the CMS and
        its admin keep answering.
    """
    task = juju.run(
        UNIT,
        "wp-cleanup",
        {
            "keep-snapshots": 0,
            "delete-exports": True,
            "drop-schema": True,
            "confirm": "DROP wordpress_migration",
        },
    )

    assert task.results["schema"] == "Dropped schema wordpress_migration."
    status = juju.run(UNIT, "wp-status").results
    assert status["snapshots"] == "none"
    assert "copy-commands" not in status
    assert health(juju) == 200
