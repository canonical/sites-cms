import errno
import json
import os
import signal
import subprocess
import sys
import tarfile
import time
from pathlib import Path

from tools.wordpress_migration import runner


def make_archive(export_dir, name="wordpress-archive-20261209T120000Z"):
    folder = Path(export_dir) / name
    (folder / "records" / "post").mkdir(parents=True)
    (folder / "records" / "post" / "1.json").write_text('{"wp_id": 1}\n')
    (folder / "index.json").write_text("[]\n")
    (folder / "SHA256SUMS").write_text("deadbeef  index.json\n")
    (folder / "export.json").write_text('{"format": 1, "passed": true}\n')
    return folder


def test_consume_secret_file_reads_and_unlinks(tmp_path):
    secret_file = tmp_path / "job.env"
    secret_file.write_text(
        "WORDPRESS_USERNAME=editor\nWORDPRESS_APPLICATION_PASSWORD=pass123\n"
    )
    values = runner.consume_secret_file(secret_file)
    assert values == {
        "WORDPRESS_USERNAME": "editor",
        "WORDPRESS_APPLICATION_PASSWORD": "pass123",
    }
    assert not secret_file.exists()
    assert runner.consume_secret_file(secret_file) == {}


def test_package_new_archive_creates_tarball_and_removes_unpacked_dir(
    tmp_path,
):
    export_dir = tmp_path / "exports"
    old_dir = make_archive(export_dir, "wordpress-archive-20261208T000000Z")
    before = runner.existing_archives(export_dir)
    new_dir = make_archive(export_dir, "wordpress-archive-20261209T120000Z")

    bundle = runner.package_new_archive(export_dir, before)
    assert bundle == export_dir / "wordpress-archive-20261209T120000Z.tar.gz"
    assert bundle.is_file()
    assert not new_dir.exists()
    assert old_dir.exists()
    assert (bundle.stat().st_mode & 0o777) == 0o600
    with tarfile.open(bundle, "r:gz") as tar:
        names = tar.getnames()
    assert "wordpress-archive-20261209T120000Z/export.json" in names
    assert "wordpress-archive-20261209T120000Z/SHA256SUMS" in names


def test_runner_summarises_verify_report_and_packages_export(
    tmp_path, monkeypatch
):
    jobs = tmp_path / "jobs"
    latest = jobs / "latest.json"
    report = tmp_path / "reports" / "verify.json"
    export_dir = tmp_path / "exports"
    mapping = export_dir / "consumer-mapping-production.json"
    secret_file = tmp_path / "wp.env"
    secret_file.write_text(
        "WORDPRESS_USERNAME=alice\nWORDPRESS_APPLICATION_PASSWORD=secret-pw\n"
    )
    seen_env = {}
    real_popen = subprocess.Popen

    def fake_popen(cmd, stdout, stderr, env):
        seen_env["user"] = env.get("WORDPRESS_USERNAME")
        seen_env["pw"] = env.get("WORDPRESS_APPLICATION_PASSWORD")
        assert not secret_file.exists()
        stdout.write(b"Verified snapshot-1: {}\n")
        stdout.flush()
        report.parent.mkdir(parents=True, exist_ok=True)
        report.write_text(
            json.dumps(
                {
                    "snapshot": "20261209T120000Z-full",
                    "scope": "full",
                    "passed": True,
                    "severities": {"warning": 1},
                    "outcomes": {"applied": 10},
                    "items": [
                        {
                            "kind": "post",
                            "id": 1,
                            "severity": "warning",
                            "reason": "no author",
                        }
                    ],
                }
            )
        )
        make_archive(export_dir)
        mapping.write_text('{"format": 1, "environment": "production"}\n')
        return real_popen([sys.executable, "-c", "raise SystemExit(0)"])

    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    code = runner.main(
        [
            "--job-dir",
            str(jobs / "verify-1"),
            "--job-id",
            "verify-1",
            "--command",
            "verify",
            "--unit",
            "sites-cms/0",
            "--latest-status",
            str(latest),
            "--secret-file",
            str(secret_file),
            "--report-path",
            str(report),
            "--export-dir",
            str(export_dir),
            "--mapping-path",
            str(mapping),
            "--",
            "verify",
            "--against-wordpress",
        ]
    )
    assert code == 0
    assert seen_env == {"user": "alice", "pw": "secret-pw"}
    assert not secret_file.exists()
    status = json.loads(latest.read_text())
    assert status["state"] == "succeeded"
    assert status["exit_code"] == 0
    assert status["blockers_count"] == 0
    assert status["summary"]["passed"] is True
    assert status["mapping_path"] == str(mapping)
    assert status["export_archive_path"].endswith(".tar.gz")
    assert Path(status["export_archive_path"]).is_file()
    assert (
        "Verified snapshot-1" in (jobs / "verify-1" / "output.log").read_text()
    )


def test_runner_records_failure_and_deletes_secret_file(tmp_path):
    secret_file = tmp_path / "secret.env"
    secret_file.write_text(
        "WORDPRESS_USERNAME=u\nWORDPRESS_APPLICATION_PASSWORD=p\n"
    )
    job_dir = tmp_path / "jobs" / "fail-1"
    latest = tmp_path / "jobs" / "latest.json"
    code = runner.main(
        [
            "--job-dir",
            str(job_dir),
            "--job-id",
            "fail-1",
            "--command",
            "load",
            "--unit",
            "sites-cms/0",
            "--latest-status",
            str(latest),
            "--secret-file",
            str(secret_file),
            "--",
            "load",
            "--snapshot",
            str(tmp_path / "missing-snapshot"),
        ]
    )
    assert code == 2
    assert not secret_file.exists()
    status = json.loads(latest.read_text())
    assert status["state"] == "failed"
    assert status["exit_code"] == 2
    assert status["finished_at"] is not None
    assert "error:" in (job_dir / "output.log").read_text()


def test_runner_marks_stopped_on_sigterm(tmp_path):
    job_dir = tmp_path / "jobs" / "stop-1"
    latest = tmp_path / "jobs" / "latest.json"
    env = dict(os.environ)
    env["PYTHONPATH"] = f"sites_cms{os.pathsep}."
    proc = subprocess.Popen(
        [
            sys.executable,
            "-c",
            (
                "import subprocess, sys; "
                "from tools.wordpress_migration import runner; "
                "orig = subprocess.Popen; "
                "subprocess.Popen = lambda cmd, **kw: "
                "orig([sys.executable, '-c', 'import time; time.sleep(30)'], "
                "**kw); "
                "raise SystemExit(runner.main(["
                f"'--job-dir', {str(job_dir)!r}, "
                "'--job-id', 'stop-1', '--command', 'fetch', "
                "'--unit', 'sites-cms/0', "
                f"'--latest-status', {str(latest)!r}, "
                "'--', 'fetch']))"
            ),
        ],
        env=env,
    )
    deadline = time.monotonic() + 10
    while not latest.exists():
        assert time.monotonic() < deadline
        time.sleep(0.05)
    proc.send_signal(signal.SIGTERM)
    assert proc.wait(timeout=10) == 0
    status = json.loads(latest.read_text())
    assert status["state"] == "stopped"
    assert status["finished_at"] is not None


def failing_load(tmp_path, job):
    """Runner arguments for a load that fails at once (no such snapshot)."""
    return [
        "--job-dir",
        str(tmp_path / "jobs" / job),
        "--job-id",
        job,
        "--command",
        "load",
        "--unit",
        "sites-cms/0",
        "--latest-status",
        str(tmp_path / "jobs" / "latest.json"),
        "--",
        "load",
        "--snapshot",
        str(tmp_path / "missing-snapshot"),
    ]


def test_a_runner_crash_is_recorded_as_failed_not_left_running(
    tmp_path, monkeypatch
):
    def boom(path):
        raise RuntimeError("cannot read the credentials")

    monkeypatch.setattr(runner, "consume_secret_file", boom)

    code = runner.main(failing_load(tmp_path, "crash-1"))

    assert code == 2
    status = json.loads((tmp_path / "jobs" / "latest.json").read_text())
    assert status["state"] == "failed"
    assert status["exit_code"] == 2
    assert "cannot read the credentials" in status["error"]
    log = (tmp_path / "jobs" / "crash-1" / "output.log").read_text()
    assert "RuntimeError: cannot read the credentials" in log


def test_the_final_state_is_recorded_when_the_disk_is_full(
    tmp_path, monkeypatch
):
    real = runner.write_atomically
    writes = []

    def full_after_the_first_status(path, data):
        writes.append(path)
        if len(writes) > 2:  # status.json and latest.json were written
            raise OSError(errno.ENOSPC, "No space left on device")
        real(path, data)

    monkeypatch.setattr(
        runner, "write_atomically", full_after_the_first_status
    )

    code = runner.main(failing_load(tmp_path, "full-1"))

    assert code == 2
    status = json.loads((tmp_path / "jobs" / "latest.json").read_text())
    assert status["state"] == "failed"
    assert status["exit_code"] == 2
    assert status["finished_at"]
    assert status["job_id"] == "full-1"
