"""The configuration of the CI controller (spec 16 section 18): one JSON file, readable by the controller's account
only (it names the key file of the GitHub App, never the key itself).

```json
{
  "api_url": "https://api.github.com",
  "app": {"client_id": "Iv23...", "key_file": "/var/agent-ci/app.pem"},
  "socket": "/var/run/agent-ci/ci.sock",
  "spool": "/var/agent-ci/spool",
  "poll_seconds": 60,
  "task_url": "https://agent.dfx.swiss/o/<org id>/t/{task_id}",
  "repositories": [
    {"repo": "example-org/example-repo", "installation_id": 1,
     "org_id": "<uuid>", "wg_id": "<uuid>", "task_id": "<uuid>", "session_id": "<uuid>", "size": "standard"}
  ]
}
```

- No GitHub Actions run anywhere (decision of 2026-11-30): the controller polls the open pull requests of each
  repository every `poll_seconds` (15-3600, default 60) and starts the checks of `.agent/ci.json` itself.
- `spool` is the directory where the controller puts the head archive of a pull request for the runner (group
  readable by the runner's account, nothing else); `task_url` is the optional link of a commit status, `{task_id}` is
  replaced by the task of the pull request; the plain task link `/o/<org id>/t/{task_id}` (the organization written
  in) opens the task's tab "Details" (ADR-105).
- `app.client_id` and `installation_id` are written by `agent-ci setup` (`setup.update_config`); until then they
  may be absent and the controller does not start (`ready`).
- `org_id`, `wg_id`, `task_id` and `session_id` name the **fixed task of the repository** in the repository's
  workgroup (decision D-12, e.g. a task titled "CI example-org/example-repo"; `session_id` is its main session): it
  opens the release pull request `develop` -> `main` and carries the audit rows of pull requests that are not checked.
  The browser steps of `agent-ci setup` run only when the workgroup's settings name the same task in `fixed_tasks`
  (ADR-670).
- `size` is the default work VM size of the repository's checks (`standard`, `large`, `xlarge`).

`load` refuses a file that does not fit (`ConfigError` with the JSON pointer of the first problem) and a repository
named twice (GitHub names compare case-insensitively).
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

SIZES = ("standard", "large", "xlarge")
OWNER = re.compile(r"[A-Za-z0-9-]{1,39}")
NAME = re.compile(r"[A-Za-z0-9._-]{1,100}")
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}")
CLIENT_ID = re.compile(r"[A-Za-z0-9._-]{1,64}")
DEFAULT_API = "https://api.github.com"
POLL_DEFAULT, POLL_MIN, POLL_MAX = 60, 15, 3600


class ConfigError(Exception):
    def __init__(self, pointer: str) -> None:
        super().__init__(f"ci configuration invalid at {pointer}")
        self.pointer = pointer


def repo_name(value: object) -> str | None:
    """`<owner>/<name>` when `value` is one, else None."""
    if not isinstance(value, str):
        return None
    owner, slash, name = value.partition("/")
    if not slash or OWNER.fullmatch(owner) is None or NAME.fullmatch(name) is None or name in (".", ".."):
        return None
    return value


@dataclass(frozen=True)
class Repository:
    repo: str
    installation_id: int | None
    org_id: str
    wg_id: str
    task_id: str
    session_id: str
    size: str = "standard"

    @property
    def key(self) -> str:
        return self.repo.lower()

    @property
    def owner(self) -> str:
        """The GitHub organisation of the repository."""
        return self.repo.split("/")[0]


@dataclass(frozen=True)
class CiConfig:
    api_url: str
    client_id: str | None
    key_file: Path
    socket: Path
    spool: Path
    repositories: tuple[Repository, ...]
    poll_seconds: int = POLL_DEFAULT
    task_url: str | None = None

    @property
    def ready(self) -> bool:
        """The app exists and is installed for every repository (`agent-ci setup` ran)."""
        return self.client_id is not None and all(entry.installation_id for entry in self.repositories)

    @property
    def organisations(self) -> list[str]:
        """The organisations of the repositories, in order, each once (the app is installed in each)."""
        found: list[str] = []
        for entry in self.repositories:
            if entry.owner.lower() not in [org.lower() for org in found]:
                found.append(entry.owner)
        return found

    def repository(self, full_name: str) -> Repository | None:
        """The entry of `<owner>/<repo>` (case-insensitive), None when the repository is not served."""
        return next((entry for entry in self.repositories if entry.key == full_name.lower()), None)

    def link(self, task_id: str) -> str | None:
        return None if self.task_url is None else self.task_url.replace("{task_id}", task_id)


def _text(data: Mapping[str, Any], key: str, pointer: str, pattern: re.Pattern[str] | None = None) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value or (pattern is not None and pattern.fullmatch(value) is None):
        raise ConfigError(f"{pointer}/{key}")
    return value


def _repository(data: object, pointer: str) -> Repository:
    if not isinstance(data, dict):
        raise ConfigError(pointer)
    installation = data.get("installation_id")
    if installation is not None and (
        not isinstance(installation, int) or isinstance(installation, bool) or installation < 1
    ):
        raise ConfigError(f"{pointer}/installation_id")
    size = data.get("size", "standard")
    if size not in SIZES:
        raise ConfigError(f"{pointer}/size")
    repo = repo_name(data.get("repo"))
    if repo is None:
        raise ConfigError(f"{pointer}/repo")
    return Repository(
        repo=repo,
        installation_id=installation,
        org_id=_text(data, "org_id", pointer, UUID),
        wg_id=_text(data, "wg_id", pointer, UUID),
        task_id=_text(data, "task_id", pointer, UUID),
        session_id=_text(data, "session_id", pointer, UUID),
        size=size,
    )


def _absolute(data: Mapping[str, Any], key: str) -> Path:
    value = _text(data, key, "")
    if not value.startswith("/"):
        raise ConfigError(f"/{key}")
    return Path(value)


def parse(data: object) -> CiConfig:
    """The configuration of a parsed JSON document (module docstring)."""
    if not isinstance(data, dict):
        raise ConfigError("")
    app = data.get("app")
    if not isinstance(app, dict):
        raise ConfigError("/app")
    api_url = data.get("api_url", DEFAULT_API)
    if not isinstance(api_url, str) or not api_url.startswith(("https://", "http://127.0.0.1:", "http://localhost:")):
        raise ConfigError("/api_url")
    poll = data.get("poll_seconds", POLL_DEFAULT)
    if not isinstance(poll, int) or isinstance(poll, bool) or not POLL_MIN <= poll <= POLL_MAX:
        raise ConfigError("/poll_seconds")
    task_url = data.get("task_url")
    if task_url is not None and (not isinstance(task_url, str) or not task_url.startswith("https://")):
        raise ConfigError("/task_url")
    entries = data.get("repositories")
    if not isinstance(entries, list) or not entries:
        raise ConfigError("/repositories")
    repositories = tuple(_repository(entry, f"/repositories/{index}") for index, entry in enumerate(entries))
    for index, entry in enumerate(repositories):
        if any(other.key == entry.key for other in repositories[:index]):
            raise ConfigError(f"/repositories/{index}/repo")
    client_id = app.get("client_id")
    if client_id is not None:
        client_id = _text(app, "client_id", "/app", CLIENT_ID)
    return CiConfig(
        api_url=api_url.rstrip("/"),
        client_id=client_id,
        key_file=Path(_text(app, "key_file", "/app")),
        socket=_absolute(data, "socket"),
        spool=_absolute(data, "spool"),
        repositories=repositories,
        poll_seconds=poll,
        task_url=task_url,
    )


def load(path: Path) -> CiConfig:
    """The configuration in `path` (module docstring)."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise ConfigError("") from None
    return parse(data)
