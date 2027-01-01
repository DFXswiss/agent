"""The settings of the Git mirror: the environment variables `AGENT_GITMIRROR_*`.

`load` reads them all or raises `SettingsError`, whose message names the setting and never its value. A name with the
prefix that is not listed here is refused, so a misspelt setting never passes unseen. An empty value counts as unset.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

PREFIX = "AGENT_GITMIRROR_"
NAMES = frozenset(
    {
        "HUB_KEY",
        "LISTEN",
        "TLS_DIR",
        "ROOT",
        "REPOS",
        "REPOS_FILE",
        "UPSTREAM",
        "RECONCILE_SECONDS",
        "MISS_FETCH_SECONDS",
        "MAX_SERVES",
        "MAINTENANCE_HOUR",
        "KEEP_DAYS",
        "METRICS_LISTEN",
        "GITHUB_APP_ID",
        "GITHUB_APP_INSTALLATION_ID",
        "GITHUB_APP_KEY_SOCKET",
        "GITHUB_API",
    }
)
APP_NAMES = ("GITHUB_APP_ID", "GITHUB_APP_INSTALLATION_ID", "GITHUB_APP_KEY_SOCKET")
OWNER = r"[A-Za-z0-9][A-Za-z0-9-]{0,38}"
NAME = r"[A-Za-z0-9._-]{1,100}"
REPO_RE = re.compile(rf"{OWNER}/{NAME}")
KEY_RE = re.compile(r"[0-9a-fA-F]{64}")
LISTEN_RE = re.compile(r"([A-Za-z0-9.-]{1,253}):([0-9]{1,5})")
NUMBER_RE = re.compile(r"[0-9]{1,18}")
LOOPBACK = frozenset({"127.0.0.1", "localhost"})
"""The hosts a plain `http` address may name (tests); everything else is read over `https`."""


class SettingsError(Exception):
    """A setting is missing, unknown or malformed; the message names it, never its value."""


@dataclass(frozen=True)
class App:
    """The GitHub App the mirror reads private repositories with (`apptoken`)."""

    app_id: int
    installation_id: int
    key_socket: Path
    api: str


@dataclass(frozen=True)
class Settings:
    hub_key: bytes
    root: Path
    repos: tuple[str, ...]
    """The covered repositories, `owner/name` in lower case, sorted."""
    configured: tuple[str, ...]
    """The same repositories in the same order, spelt as configured (the first spelling of each): GitHub is asked for
    a token by these names (`apptoken`)."""
    listen: tuple[str, int]
    metrics_listen: tuple[str, int]
    tls_dir: Path | None
    upstream: str
    reconcile_seconds: int
    miss_fetch_seconds: int
    max_serves: int
    maintenance_hour: int
    keep_days: int
    app: App | None

    @property
    def transport(self) -> str:
        """The one Git transport the upstream needs: `https`, `http` or `file`."""
        return self.upstream.partition(":")[0]


def valid_repo(name: str) -> bool:
    """Whether `name` is an `owner/name` a path may be built from."""
    if REPO_RE.fullmatch(name) is None:
        return False
    repo = name.partition("/")[2].lower()
    return ".." not in repo and repo != "." and not repo.endswith(".git")


def load(environ: Mapping[str, str]) -> Settings:
    """The settings in `environ` (module docstring)."""
    given = {key.removeprefix(PREFIX): value.strip() for key, value in environ.items() if key.startswith(PREFIX)}
    unknown = sorted(set(given) - NAMES)
    if unknown:
        raise SettingsError(f"unknown setting {PREFIX}{unknown[0]}")
    values = {key: value for key, value in given.items() if value}
    key = _required(values, "HUB_KEY")
    if KEY_RE.fullmatch(key) is None:
        raise _malformed("HUB_KEY")
    root = _path(values, "ROOT")
    if root is None:
        raise SettingsError(f"{PREFIX}ROOT is required")
    configured = _repos(values)
    return Settings(
        hub_key=bytes.fromhex(key),
        root=root,
        repos=tuple(repo.lower() for repo in configured),
        configured=configured,
        listen=_listen(values, "LISTEN", "127.0.0.1:8095"),
        metrics_listen=_listen(values, "METRICS_LISTEN", "127.0.0.1:9478"),
        tls_dir=_path(values, "TLS_DIR"),
        upstream=_address(values, "UPSTREAM", "https://github.com", files=True),
        reconcile_seconds=_number(values, "RECONCILE_SECONDS", 300, 30, 3600),
        miss_fetch_seconds=_number(values, "MISS_FETCH_SECONDS", 10, 1, 60),
        max_serves=_number(values, "MAX_SERVES", 16, 1, 1024),
        maintenance_hour=_number(values, "MAINTENANCE_HOUR", 3, 0, 23),
        keep_days=_number(values, "KEEP_DAYS", 14, 1, 3650),
        app=_app(values),
    )


def _malformed(name: str) -> SettingsError:
    return SettingsError(f"{PREFIX}{name} is malformed")


def _required(values: Mapping[str, str], name: str) -> str:
    if name not in values:
        raise SettingsError(f"{PREFIX}{name} is required")
    return values[name]


def _path(values: Mapping[str, str], name: str) -> Path | None:
    if name not in values:
        return None
    path = Path(values[name])
    if not path.is_absolute() or ".." in path.parts:
        raise _malformed(name)
    return path


def _number(values: Mapping[str, str], name: str, default: int, least: int, most: int) -> int:
    text = values.get(name, str(default))
    if NUMBER_RE.fullmatch(text) is None or not least <= int(text) <= most:
        raise SettingsError(f"{PREFIX}{name} must be a whole number from {least} to {most}")
    return int(text)


def _listen(values: Mapping[str, str], name: str, default: str) -> tuple[str, int]:
    match = LISTEN_RE.fullmatch(values.get(name, default))
    if match is None or int(match.group(2)) > 65535:
        raise _malformed(name)
    return match.group(1), int(match.group(2))


def _address(values: Mapping[str, str], name: str, default: str, *, files: bool = False) -> str:
    """An address without credentials, query or fragment: `https`, plain `http` on the loopback interface only and,
    with `files`, a `file` address of an absolute directory."""
    text = values.get(name, default).rstrip("/")
    try:
        parts = urlsplit(text)
        host, _port = parts.hostname, parts.port
    except ValueError:
        raise _malformed(name) from None
    plain = re.fullmatch(r"[!-~]+", text) is not None and not {"@", "?", "#", "\\"} & set(text)
    remote = bool(host) and (parts.scheme == "https" or (parts.scheme == "http" and host in LOOPBACK))
    local = files and parts.scheme == "file" and not parts.netloc and parts.path.startswith("/")
    if not plain or not (remote or local):
        raise _malformed(name)
    return text


def _repos(values: Mapping[str, str]) -> tuple[str, ...]:
    """The covered repositories as they are spelt, each once whatever its case, sorted by their lower case."""
    named = [("REPOS", item.strip()) for item in values.get("REPOS", "").split(",")]
    file = _path(values, "REPOS_FILE")
    if file is not None:
        try:
            lines = file.read_text("utf-8").splitlines()
        except (OSError, UnicodeDecodeError):
            raise SettingsError(f"{PREFIX}REPOS_FILE cannot be read") from None
        named += [("REPOS_FILE", line.partition("#")[0].strip()) for line in lines]
    found: dict[str, str] = {}
    for source, item in named:
        if not item:
            continue
        if not valid_repo(item):
            raise _malformed(source)
        found.setdefault(item.lower(), item)
    if not found:
        raise SettingsError(f"{PREFIX}REPOS or {PREFIX}REPOS_FILE must name at least one repository")
    return tuple(found[repo] for repo in sorted(found))


def _app(values: Mapping[str, str]) -> App | None:
    given = [name for name in APP_NAMES if name in values]
    if not given:
        if "GITHUB_API" in values:
            raise SettingsError(f"{PREFIX}GITHUB_API needs {PREFIX}{APP_NAMES[0]}")
        return None
    if len(given) != len(APP_NAMES):
        raise SettingsError(" and ".join(PREFIX + name for name in APP_NAMES) + " must be set together")
    socket = _path(values, "GITHUB_APP_KEY_SOCKET")
    assert socket is not None  # listed in `given`
    return App(
        app_id=_number(values, "GITHUB_APP_ID", 0, 1, 10**15),
        installation_id=_number(values, "GITHUB_APP_INSTALLATION_ID", 0, 1, 10**15),
        key_socket=socket,
        api=_address(values, "GITHUB_API", "https://api.github.com"),
    )
