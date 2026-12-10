import json
import subprocess
import sys
from pathlib import Path

import pytest
from django.conf import settings
from django.urls import get_resolver

from tools.wordpress_migration import cli
from tools.wordpress_migration.config import (
    DEFAULT_API_URL,
    ConfigError,
    wordpress_config,
)
from tools.wordpress_migration.tests.conftest import wp_post

REPO = Path(__file__).resolve().parents[3]


def test_module_help_runs_from_the_repo_root():
    result = subprocess.run(
        [sys.executable, "-m", "tools.wordpress_migration", "--help"],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=True,
    )
    for command in ("fetch", "load", "verify"):
        assert command in result.stdout


def test_the_cms_does_not_know_about_the_tool():
    assert not any("wordpress" in app for app in settings.INSTALLED_APPS)
    assert not any(
        "wordpress" in str(pattern.pattern)
        for pattern in get_resolver().url_patterns
    )
    for path in (REPO / "sites_cms").rglob("*.py"):
        assert "tools.wordpress_migration" not in path.read_text(), path
    assert not any("WORDPRESS" in name for name in dir(settings))


def test_default_api_url_and_credentials_from_the_environment():
    config = wordpress_config(
        {"WORDPRESS_USERNAME": "editor", "WORDPRESS_APPLICATION_PASSWORD": "x"}
    )
    assert config.api_url == DEFAULT_API_URL
    assert "x" not in repr(config)


def test_missing_credentials_are_named():
    with pytest.raises(ConfigError) as error:
        wordpress_config({"WORDPRESS_USERNAME": "editor"})
    assert "WORDPRESS_APPLICATION_PASSWORD" in str(error.value)
    assert "WORDPRESS_USERNAME" not in str(error.value)


def test_job_env_file_is_read_and_the_environment_wins(tmp_path):
    env_file = tmp_path / "job.env"
    env_file.write_text(
        "WORDPRESS_USERNAME=from-file\n"
        "WORDPRESS_APPLICATION_PASSWORD=abcd efgh\n"
    )
    config = wordpress_config({"WORDPRESS_USERNAME": "env"}, env_file)
    assert config.username == "env"
    assert config.password == "abcd efgh"


def test_fetch_without_credentials_stops_before_any_request(
    monkeypatch, tmp_path, capsys
):
    monkeypatch.delenv("WORDPRESS_USERNAME", raising=False)
    monkeypatch.delenv("WORDPRESS_APPLICATION_PASSWORD", raising=False)

    def no_network(*args, **kwargs):
        raise AssertionError("a request was made")

    monkeypatch.setattr("requests.Session.get", no_network)
    code = cli.main(
        ["fetch", "--out", str(tmp_path), "--env-file", str(tmp_path / "x")]
    )
    assert code == 2
    assert "WORDPRESS_USERNAME" in capsys.readouterr().err
    assert not any(tmp_path.iterdir())


def test_live_verification_needs_credentials(monkeypatch, snapshots, store):
    monkeypatch.delenv("WORDPRESS_USERNAME", raising=False)
    monkeypatch.delenv("WORDPRESS_APPLICATION_PASSWORD", raising=False)
    snapshot = snapshots.build([wp_post(1)])
    code = cli.main(
        [
            "verify",
            "--snapshot",
            str(snapshot.path),
            "--against-wordpress",
            "--env-file",
            "/nonexistent",
        ]
    )
    assert code == 2


def test_offline_load_and_verify_need_no_credentials(
    monkeypatch, snapshots, no_job_schema, tmp_path
):
    monkeypatch.delenv("WORDPRESS_USERNAME", raising=False)
    monkeypatch.delenv("WORDPRESS_APPLICATION_PASSWORD", raising=False)
    monkeypatch.setattr(
        "requests.Session.get",
        lambda *a, **k: pytest.fail("network used"),
    )
    snapshot = snapshots.build([wp_post(1)])
    report = tmp_path / "load.json"
    assert (
        cli.main(
            ["load", "--snapshot", str(snapshot.path), "--report", str(report)]
        )
        == 0
    )
    assert json.loads(report.read_text())["counts"]["post"]["created"] == 1
    inventory = tmp_path / "inventory.json"
    inventory.write_text(
        json.dumps(
            {
                "references": [
                    {
                        "kind": "tag",
                        "id": 1304,
                        "slug": "maas",
                        "status": "active",
                    }
                ]
            }
        )
    )
    args = ["verify", "--snapshot", str(snapshot.path)]
    assert cli.main([*args, "--inventory", str(inventory)]) == 0


def test_fetch_rejects_unknown_download_hosts_before_network(
    monkeypatch, tmp_path, capsys
):
    monkeypatch.setenv("WORDPRESS_USERNAME", "editor")
    monkeypatch.setenv("WORDPRESS_APPLICATION_PASSWORD", "secret")
    monkeypatch.setattr(
        "requests.Session.get",
        lambda *a, **k: pytest.fail("network used"),
    )
    code = cli.main(
        [
            "fetch",
            "--out",
            str(tmp_path),
            "--download-hosts",
            "unknown.example",
        ]
    )
    assert code == 2
    assert "unknown.example" in capsys.readouterr().err


def test_fetch_parser_accepts_download_hosts_and_skip_unreachable():
    args = cli.parser().parse_args(
        [
            "fetch",
            "--download-hosts",
            "admin.insights.ubuntu.com,secure.gravatar.com",
            "--skip-unreachable-hosts",
        ]
    )
    assert args.download_hosts == (
        "admin.insights.ubuntu.com,secure.gravatar.com"
    )
    assert args.skip_unreachable_hosts is True


def test_drop_schema_cli_requires_exact_confirmation(store, capsys):
    assert cli.main(["drop-schema", "--confirm", "wrong"]) == 2
    assert "DROP wordpress_migration" in capsys.readouterr().err
    assert (
        cli.main(["drop-schema", "--confirm", "DROP wordpress_migration"]) == 0
    )
    assert "Dropped schema wordpress_migration." in capsys.readouterr().out


def test_fetch_protects_the_api_host_and_reports_missing_files(
    monkeypatch, tmp_path, capsys
):
    seen = {}

    class FakeFetcher:
        def __init__(self, client, downloader, out):
            seen["protected"] = downloader.protected_hosts
            seen["skip"] = downloader.skip_unreachable_hosts
            self.out = out

        def run(self, mode, **kwargs):
            path = Path(self.out) / "snapshot"
            path.mkdir(parents=True)
            missing = [
                {"kind": "upload", "id": str(i), "reason": reason}
                for i, reason in enumerate(
                    ["host unreachable"] * 2 + ["HTTP 404"]
                )
            ]
            (path / "manifest.json").write_text(
                json.dumps({"missing_files": missing})
            )
            return path

    monkeypatch.setenv("WORDPRESS_USERNAME", "editor")
    monkeypatch.setenv("WORDPRESS_APPLICATION_PASSWORD", "secret")
    monkeypatch.setattr("tools.wordpress_migration.fetch.Fetcher", FakeFetcher)

    code = cli.main(
        ["fetch", "--out", str(tmp_path), "--skip-unreachable-hosts"]
    )

    assert code == 0
    assert seen == {
        "protected": {"admin.insights.ubuntu.com"},
        "skip": True,
    }
    assert (
        "Files not downloaded: 3 (2 host unreachable, 1 HTTP 404)"
        in capsys.readouterr().out
    )
