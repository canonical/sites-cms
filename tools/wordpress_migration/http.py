"""HTTP access to WordPress.

`ApiClient` sends credentials, and only to the configured API origin.
`Downloader` fetches public files from approved hosts without credentials.
"""

import hashlib
import logging
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urljoin, urlsplit, urlunsplit

import requests

log = logging.getLogger(__name__)

RETRY_STATUSES = {429, 500, 502, 503, 504}
# The upload host was seen answering 404 for files it serves a moment
# later, so a file's 404 is retried too.
DOWNLOAD_RETRY_STATUSES = RETRY_STATUSES | {404}
MAX_REDIRECTS = 3
MAX_RETRY_AFTER = 60

# (host, path prefix) pairs files may be downloaded from.
APPROVED_DOWNLOADS = [
    ("admin.insights.ubuntu.com", "/wp-content/uploads/"),
    ("insights.ubuntu.com", "/wp-content/uploads/"),
    ("blog.ubuntu.com", "/wp-content/uploads/"),
    ("ubuntu.com", "/wp-content/uploads/"),
    ("secure.gravatar.com", "/avatar/"),
    ("gravatar.com", "/avatar/"),
]
MAX_DOWNLOAD_BYTES = 50 * 1024 * 1024


class FetchError(Exception):
    pass


def redact_url(url):
    """The URL without its query or credentials, safe for reports."""
    parts = urlsplit(url)
    host = parts.hostname or ""
    if parts.port:
        host = f"{host}:{parts.port}"
    return urlunsplit((parts.scheme, host, parts.path, "", ""))


def same_origin(url, origin):
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}" == origin


class ApiClient:
    def __init__(
        self,
        config,
        session=None,
        timeout=(10, 120),
        retries=4,
        backoff=2.0,
        sleep=time.sleep,
    ):
        self.base = config.api_url
        self.origin = config.origin
        self.session = session or requests.Session()
        self.session.auth = (config.username, config.password)
        self.timeout = timeout
        self.retries = retries
        self.backoff = backoff
        self.sleep = sleep

    def get(self, path, params=None):
        """GET a path under the API. Returns (json, headers, status)."""
        url = f"{self.base}/{path.lstrip('/')}"
        for attempt in range(self.retries + 1):
            try:
                response = self._get_following_origin(url, params)
            except (requests.Timeout, requests.ConnectionError) as error:
                failure = type(error).__name__
                wait = self.backoff * 2**attempt
            else:
                if response.status_code not in RETRY_STATUSES:
                    return self._result(response, path)
                failure = f"HTTP {response.status_code}"
                wait = self._retry_after(response, attempt)
            if attempt == self.retries:
                raise FetchError(f"{path}: {failure} after retries")
            log.warning("%s: %s, retrying in %ss", path, failure, wait)
            self.sleep(wait)

    def _get_following_origin(self, url, params):
        for _ in range(MAX_REDIRECTS + 1):
            response = self.session.get(
                url, params=params, timeout=self.timeout, allow_redirects=False
            )
            if not response.is_redirect:
                return response
            target = urljoin(url, response.headers.get("Location", ""))
            if not same_origin(target, self.origin):
                raise FetchError(
                    "Refused a redirect away from the WordPress API to "
                    + redact_url(target)
                )
            url, params = target, None
        raise FetchError(f"Too many redirects from {redact_url(url)}")

    def _retry_after(self, response, attempt):
        header = response.headers.get("Retry-After", "")
        if header.isdigit():
            return min(int(header), MAX_RETRY_AFTER)
        return self.backoff * 2**attempt

    def _result(self, response, path):
        if response.status_code == 404:
            return None, response.headers, 404
        if response.status_code >= 400:
            raise FetchError(f"{path}: HTTP {response.status_code}")
        return response.json(), response.headers, response.status_code


@dataclass
class Download:
    url: str
    ok: bool
    sha256: str = ""
    size: int = 0
    reason: str = ""


def is_approved(url, approved=APPROVED_DOWNLOADS):
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.username or parts.password:
        return False
    return any(
        parts.hostname == host and parts.path.startswith(prefix)
        for host, prefix in approved
    )


def upgrade_scheme(url):
    """Old posts link uploads over http; the same hosts serve https."""
    if url.startswith("http://"):
        return "https://" + url[len("http://") :]
    return url


class Downloader:
    """Fetches approved public files. Never sends WordPress credentials."""

    def __init__(
        self,
        session=None,
        approved=APPROVED_DOWNLOADS,
        timeout=(10, 120),
        max_bytes=MAX_DOWNLOAD_BYTES,
        retries=4,
        sleep=time.sleep,
    ):
        self.session = session or requests.Session()
        self.session.auth = None
        self.approved = approved
        self.timeout = timeout
        self.max_bytes = max_bytes
        self.retries = retries
        self.sleep = sleep

    def download(self, url, destination, missing_is_final=False):
        """Stream `url` to `destination`, written atomically.

        `missing_is_final` stops a 404 being retried, for hosts that use
        it to mean "nothing here".
        """
        url = upgrade_scheme(url)
        shown = redact_url(url)
        if not is_approved(url, self.approved):
            return Download(shown, False, reason="not an approved location")
        for attempt in range(self.retries + 1):
            try:
                result = self._attempt(url, shown, Path(destination))
            except (requests.Timeout, requests.ConnectionError) as error:
                result = Download(shown, False, reason=type(error).__name__)
            if result.ok or not self._retryable(result, missing_is_final):
                return result
            if attempt < self.retries:
                self.sleep(2**attempt)
        return result

    def _retryable(self, result, missing_is_final):
        if result.reason == "HTTP 404" and missing_is_final:
            return False
        if result.reason.startswith("HTTP "):
            return int(result.reason[5:]) in DOWNLOAD_RETRY_STATUSES
        return result.reason in ("Timeout", "ConnectionError")

    def _attempt(self, url, shown, destination):
        for _ in range(MAX_REDIRECTS + 1):
            response = self.session.get(
                url,
                timeout=self.timeout,
                allow_redirects=False,
                stream=True,
            )
            if not response.is_redirect:
                break
            url = upgrade_scheme(
                urljoin(url, response.headers.get("Location", ""))
            )
            if not is_approved(url, self.approved):
                return Download(
                    shown, False, reason="redirect to an unapproved location"
                )
        else:
            return Download(shown, False, reason="too many redirects")

        if response.status_code in (401, 403):
            return Download(shown, False, reason="restricted file")
        if response.status_code != 200:
            return Download(
                shown, False, reason=f"HTTP {response.status_code}"
            )
        return self._save(response, shown, destination)

    def _save(self, response, shown, destination):
        destination.parent.mkdir(parents=True, exist_ok=True)
        partial = destination.with_name(destination.name + ".part")
        digest = hashlib.sha256()
        size = 0
        with partial.open("wb") as out:
            for chunk in response.iter_content(64 * 1024):
                size += len(chunk)
                if size > self.max_bytes:
                    out.close()
                    partial.unlink()
                    return Download(shown, False, reason="file too large")
                digest.update(chunk)
                out.write(chunk)
        partial.replace(destination)
        return Download(shown, True, sha256=digest.hexdigest(), size=size)
