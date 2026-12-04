"""WordPress settings, read only by operations that contact WordPress."""

import os
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

DEFAULT_API_URL = "https://admin.insights.ubuntu.com/wp-json/wp/v2"
API_URL_VAR = "WORDPRESS_API_URL"
USERNAME_VAR = "WORDPRESS_USERNAME"
PASSWORD_VAR = "WORDPRESS_APPLICATION_PASSWORD"


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class WordPressConfig:
    api_url: str
    username: str
    password: str = field(repr=False)

    @property
    def origin(self):
        parts = urlsplit(self.api_url)
        return f"{parts.scheme}://{parts.netloc}"


def read_env_file(path):
    """Read `KEY=value` lines. Values are taken literally, unquoted."""
    values = {}
    for line in Path(path).read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip()
    return values


def wordpress_config(environ=None, env_file=None):
    """Return the settings, or raise naming every missing variable.

    The environment wins over the optional job-only file.
    """
    values = {}
    if env_file and Path(env_file).exists():
        values.update(read_env_file(env_file))
    environ = os.environ if environ is None else environ
    values.update({k: v.strip() for k, v in environ.items() if v.strip()})

    missing = [
        name for name in (USERNAME_VAR, PASSWORD_VAR) if not values.get(name)
    ]
    if missing:
        raise ConfigError(
            "Missing WordPress credentials: " + ", ".join(missing) + "."
        )
    api_url = values.get(API_URL_VAR) or DEFAULT_API_URL
    if urlsplit(api_url).scheme != "https":
        raise ConfigError(f"{API_URL_VAR} must start with https://")
    return WordPressConfig(
        api_url=api_url.rstrip("/"),
        username=values[USERNAME_VAR],
        password=values[PASSWORD_VAR],
    )
