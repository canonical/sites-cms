import logging

import pytest
import requests

from tools.wordpress_migration.http import (
    ApiClient,
    Downloader,
    FetchError,
    approved_downloads,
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


def test_approved_downloads_filters_and_rejects_unknown_hosts():
    filtered = approved_downloads(["admin.insights.ubuntu.com"])
    assert filtered == [("admin.insights.ubuntu.com", "/wp-content/uploads/")]
    with pytest.raises(ValueError, match="evil.example"):
        approved_downloads(["evil.example"])


def test_excluded_download_host_makes_no_network_request(wordpress, tmp_path):
    url = "https://ubuntu.com/wp-content/uploads/2020/05/loose.png"
    wordpress.files[url] = (200, b"img")
    dl = Downloader(
        session=FakeSession(wordpress),
        approved=approved_downloads(["admin.insights.ubuntu.com"]),
    )
    result = dl.download(url, tmp_path / "loose.png")
    assert not result.ok and result.reason == "host excluded"
    assert wordpress.requests == []


BLOG = "https://blog.ubuntu.com/wp-content/uploads"


class Unreachable(FakeSession):
    """A session whose hosts in `down` fail with `error`."""

    def __init__(self, wordpress, down, error=requests.ConnectionError):
        super().__init__(wordpress)
        self.down, self.error, self.calls = down, error, []

    def get(self, url, params=None, **kwargs):
        self.calls.append(url)
        if any(host in url for host in self.down):
            raise self.error("blocked")
        return super().get(url, params=params, **kwargs)


def skipping(session, **kwargs):
    return Downloader(
        session=session,
        retries=0,
        sleep=lambda _: None,
        skip_unreachable_hosts=True,
        **kwargs,
    )


def test_a_host_is_skipped_only_after_three_files_in_a_row_fail(
    wordpress, tmp_path
):
    good = f"{UPLOADS}/2024/01/ok.png"
    wordpress.files[good] = (200, b"ok")
    session = Unreachable(wordpress, ["blog.ubuntu.com"])
    dl = skipping(session)

    reasons = [
        dl.download(f"{BLOG}/{name}.png", tmp_path / name).reason
        for name in "abcd"
    ]

    assert reasons == [
        "ConnectionError",
        "ConnectionError",
        "ConnectionError",
        "host unreachable",
    ]
    assert dl.download(good, tmp_path / "ok.png").ok
    assert session.calls.count(f"{BLOG}/d.png") == 0


def test_one_timeout_does_not_condemn_a_healthy_host(wordpress, tmp_path):
    """A blip, or any answer from the host, restarts the count."""
    wordpress.files[f"{UPLOADS}/ok.png"] = (200, b"ok")
    flaky = {f"{UPLOADS}/{n}.png" for n in ("a", "b", "d", "e")}

    class Blips(FakeSession):
        def get(self, url, params=None, **kwargs):
            if url in flaky:
                raise requests.Timeout()
            return super().get(url, params=params, **kwargs)

    dl = skipping(Blips(wordpress))
    outcomes = [
        dl.download(f"{UPLOADS}/{name}.png", tmp_path / name)
        for name in ("a", "b", "ok", "d", "e")
    ]

    assert [o.ok for o in outcomes] == [False, False, True, False, False]
    assert "admin.insights.ubuntu.com" not in dl.unreachable_hosts


def test_a_404_counts_as_the_host_answering(wordpress, tmp_path):
    wordpress.files[f"{BLOG}/gone.png"] = (404, b"")

    class DownExceptGone(FakeSession):
        def get(self, url, params=None, **kwargs):
            if url.endswith("/gone.png"):
                return super().get(url, params=params, **kwargs)
            raise requests.ConnectionError("blocked")

    dl = skipping(DownExceptGone(wordpress), unreachable_after=2)

    dl.download(f"{BLOG}/a.png", tmp_path / "a")
    answered = dl.download(f"{BLOG}/gone.png", tmp_path / "gone")
    dl.download(f"{BLOG}/b.png", tmp_path / "b")

    assert answered.reason == "HTTP 404"
    assert dl.unreachable_hosts == set()


def test_the_wordpress_api_host_is_never_skipped(wordpress, tmp_path):
    host = "admin.insights.ubuntu.com"
    session = Unreachable(wordpress, [host])
    dl = skipping(session, protected_hosts={host})

    reasons = {
        dl.download(f"{UPLOADS}/{n}.png", tmp_path / n).reason for n in "abcde"
    }

    assert reasons == {"ConnectionError"}
    assert len(session.calls) == 5


def test_real_requests_timeouts_count_and_are_retried(wordpress, tmp_path):
    """A dropped connection raises ConnectTimeout, which is neither name."""
    session = Unreachable(
        wordpress, ["blog.ubuntu.com"], error=requests.ConnectTimeout
    )
    waits = []
    dl = Downloader(
        session=session,
        retries=2,
        sleep=waits.append,
        skip_unreachable_hosts=True,
    )

    result = dl.download(f"{BLOG}/a.png", tmp_path / "a")

    assert result.reason == "Timeout"
    assert len(session.calls) == 3 and waits == [1, 2]
