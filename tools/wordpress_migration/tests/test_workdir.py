import json

from tools.wordpress_migration import workdir


def make_snapshot(root, name, complete=True):
    folder = root / "snapshots" / name
    folder.mkdir(parents=True)
    if complete:
        (folder / "manifest.json").write_text("{}")
    (folder / "posts.json").write_text("x" * 10)
    return folder


def test_summary_lists_completed_snapshots_files_and_log_tail(tmp_path):
    make_snapshot(tmp_path, "20261201T000000Z-full")
    make_snapshot(tmp_path, "20261202T000000Z-since")
    (tmp_path / "snapshots" / ".staging").mkdir()
    (tmp_path / "reports").mkdir()
    (tmp_path / "reports" / "load-1.json").write_text("{}")
    log = tmp_path / "output.log"
    log.write_text("".join(f"line {i}\n" for i in range(30)))

    result = workdir.summary(tmp_path, log, tail=3)

    assert result["snapshots"] == [
        "20261201T000000Z-full",
        "20261202T000000Z-since",
    ]
    assert result["fetch-in-progress"] is True
    assert result["reports"] == [str(tmp_path / "reports" / "load-1.json")]
    assert result["exports"] == []
    assert result["log-tail"] == ["line 27", "line 28", "line 29"]
    assert result["used-bytes"] > 0 and result["free-bytes"] > 0


def test_incomplete_snapshot_is_not_listed(tmp_path):
    make_snapshot(tmp_path, "20261201T000000Z-full", complete=False)
    assert workdir.completed_snapshot_names(tmp_path) == []


def test_prune_keeps_newest_snapshots_and_leaves_staging(tmp_path):
    for day in (1, 2, 3):
        make_snapshot(tmp_path, f"2026120{day}T000000Z-since")
    staging = tmp_path / "snapshots" / ".staging"
    staging.mkdir()

    result = workdir.prune(tmp_path, keep=1)

    assert result == {
        "deleted-snapshots": [
            "20261201T000000Z-since",
            "20261202T000000Z-since",
        ],
        "kept-snapshots": ["20261203T000000Z-since"],
    }
    assert staging.is_dir()
    assert workdir.prune(tmp_path, keep=5)["deleted-snapshots"] == []


def test_clear_exports_removes_reports_and_exports_only(tmp_path):
    make_snapshot(tmp_path, "20261201T000000Z-full")
    (tmp_path / "reports").mkdir()
    (tmp_path / "reports" / "verify.json").write_text("{}")
    (tmp_path / "exports" / "wordpress-archive-x").mkdir(parents=True)
    (tmp_path / "exports" / "consumer-mapping-staging.json").write_text("{}")

    result = workdir.clear_exports(tmp_path)

    assert len(result["deleted-files"]) == 3
    assert not any((tmp_path / "reports").iterdir())
    assert not any((tmp_path / "exports").iterdir())
    assert workdir.completed_snapshot_names(tmp_path)


def test_main_prints_json(tmp_path, capsys):
    make_snapshot(tmp_path, "20261201T000000Z-full")
    assert workdir.main(["summary", "--root", str(tmp_path)]) == 0
    assert json.loads(capsys.readouterr().out)["snapshots"] == [
        "20261201T000000Z-full"
    ]


def test_snapshots_lists_names_without_measuring_the_folder(
    tmp_path, capsys, monkeypatch
):
    make_snapshot(tmp_path, "20261201T000000Z-full")
    make_snapshot(tmp_path, "20261202T000000Z-since")
    make_snapshot(tmp_path, "20261203T000000Z-full", complete=False)

    def measured(path):
        raise AssertionError("the folder was measured")

    monkeypatch.setattr(workdir, "folder_size", measured)

    assert workdir.main(["snapshots", "--root", str(tmp_path)]) == 0
    assert json.loads(capsys.readouterr().out) == {
        "snapshots": ["20261201T000000Z-full", "20261202T000000Z-since"]
    }
