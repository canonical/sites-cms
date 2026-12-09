import logging

import pytest
import requests

from tools.wordpress_migration.http import (
    ApiClient,
    FetchError,
    redact_url,
)
from tools.wordpress_migration.tests.conftest import (
    API,
    CONFIG,
    UPLOADS,
    FakeResponse,
    FakeSession,
    page_of,
)


def test_retries_a_rate_limit_then_succeeds(wordpress, client):
    waits = []
    client.sleep = waits.append
    answers = [FakeResponse(429, headers={"Retry-After": "7"})]

    def tags(params):
        return (
            answers.pop() if answers else page_of(wordpress.terms["tags"], {})
        )

    wordpress.routes[f"{API}/tags"] = tags
    data, _, status = client.get("tags")
    assert status == 200 and {t["slug"] for t in data} >= {"maas"}
    assert waits == [7]


def test_gives_up_after_bounded_timeouts(wordpress):
    calls = []

    class Hanging(FakeSession):
        def get(self, url, params=None, **kwargs):
            calls.append(url)
            raise requests.Timeout()

    client = ApiClient(CONFIG, session=Hanging(wordpress), retries=2, sleep=id)
    with pytest.raises(FetchError, match="Timeout"):
        client.get("posts")
    assert len(calls) == 3


def test_refuses_a_redirect_away_from_the_api(wordpress, client):
    wordpress.routes[f"{API}/tags"] = lambda p: FakeResponse(
        302, headers={"Location": "https://evil.example/steal?token=1"}
    )
    with pytest.raises(FetchError) as error:
        client.get("tags")
    assert "evil.example" in str(error.value)
    assert "token" not in str(error.value)
    assert [url for url, _, _ in wordpress.requests] == [f"{API}/tags"]


def test_follows_a_redirect_on_the_same_origin(wordpress, client):
    wordpress.routes[f"{API}/old"] = lambda p: FakeResponse(
        301, headers={"Location": f"{API}/tags"}
    )
    data, _, _ = client.get("old")
    assert data


def test_credentials_never_appear_in_logs(wordpress, client, caplog):
    wordpress.routes[f"{API}/tags"] = lambda p: FakeResponse(503)
    caplog.set_level(logging.DEBUG)
    with pytest.raises(FetchError):
        client.get("tags")
    assert CONFIG.password not in caplog.text
    assert CONFIG.username not in caplog.text


def test_downloads_only_approved_files_without_credentials(
    wordpress, downloader, tmp_path
):
    url = f"{UPLOADS}/2024/01/rack.png"
    wordpress.files[url] = (200, b"png bytes")
    result = downloader.download(url, tmp_path / "rack.png")
    assert result.ok and (tmp_path / "rack.png").read_bytes() == b"png bytes"
    assert all(auth is None for _, _, auth in wordpress.requests)

    rejected = downloader.download("https://evil.example/x.png?k=1", tmp_path)
    assert not rejected.ok and rejected.url == "https://evil.example/x.png"


def test_old_http_upload_links_are_fetched_over_https(
    wordpress, downloader, tmp_path
):
    wordpress.files[f"{UPLOADS}/a.png"] = (200, b"a")
    http_url = f"{UPLOADS}/a.png".replace("https://", "http://")
    assert downloader.download(http_url, tmp_path / "a").ok


def test_redirects_are_checked_at_every_hop(wordpress, downloader, tmp_path):
    good = f"{UPLOADS}/moved.png"
    wordpress.files[good] = (200, b"moved")
    wordpress.routes[f"{UPLOADS}/old.png"] = lambda p: FakeResponse(
        301, headers={"Location": good}
    )
    wordpress.routes[f"{UPLOADS}/bad.png"] = lambda p: FakeResponse(
        302, headers={"Location": "https://cdn.evil.example/x.png"}
    )
    assert downloader.download(f"{UPLOADS}/old.png", tmp_path / "1").ok
    bad = downloader.download(f"{UPLOADS}/bad.png", tmp_path / "2")
    assert not bad.ok and "unapproved" in bad.reason


def test_restricted_and_failed_downloads_are_reported(
    wordpress, downloader, tmp_path
):
    wordpress.files[f"{UPLOADS}/private.pdf"] = (403, b"")
    restricted = downloader.download(f"{UPLOADS}/private.pdf", tmp_path / "p")
    missing = downloader.download(f"{UPLOADS}/gone.png", tmp_path / "g")
    assert restricted.reason == "restricted file"
    assert missing.reason == "HTTP 404"
    assert not (tmp_path / "p").exists()


def test_oversized_downloads_leave_nothing_behind(wordpress, tmp_path):
    from tools.wordpress_migration.http import Downloader

    wordpress.files[f"{UPLOADS}/big.bin"] = (200, b"x" * 100)
    small = Downloader(session=FakeSession(wordpress), max_bytes=10)
    result = small.download(f"{UPLOADS}/big.bin", tmp_path / "big")
    assert result.reason == "file too large"
    assert not list(tmp_path.iterdir())


def test_redact_url_drops_query_and_userinfo():
    assert (
        redact_url("https://u:p@host.example/a/b?token=1#x")
        == "https://host.example/a/b"
    )


def test_a_transient_404_is_retried(wordpress, downloader, tmp_path):
    answers = [FakeResponse(404)]

    def flaky(params):
        return answers.pop() if answers else FakeResponse(200, content=b"ok")

    wordpress.routes[f"{UPLOADS}/flaky.png"] = flaky
    assert downloader.download(f"{UPLOADS}/flaky.png", tmp_path / "f").ok
