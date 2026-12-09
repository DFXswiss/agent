"""The configuration of the CI controller (spec 16 section 18): one JSON file, readable by the controller's account
only (it names the key file of the GitHub App, never the key itself).

```json
{
  "api_url": "https://api.github.com",
  "app": {"client_id": "Iv23...", "key_file": "/var/agent-ci/app.pem"},
  "socket": "/var/agent-ci/run/ci.sock",
  "spool": "/var/agent-ci/spool",
  "poll_seconds": 60,
  "task_url": "https://agent.dfx.swiss/o/<org id>/t/{task_id}",
  "repositories": [
    {"repo": "example-org/example-repo", "installation_id": 1,
     "org_id": "<uuid>", "wg_id": "<uuid>", "task_id": "<uuid>", "session_id": "<uuid>", "size": "standard",
     "releases": [{"head": "develop", "base": "main"}]}
  ]
}
```

- No GitHub Actions run anywhere (decision of 2026-11-30): the controller polls the open pull requests of each
  repository every `poll_seconds` (15-3600, default 60) and starts the checks of `.agent/ci.json` itself.
- `spool` is the directory where the controller puts the head archive of a pull request for the runner (group
  readable by the runner's account, nothing else); `task_url` is the optional link of a commit status, `{task_id}` is
  replaced by the task of the pull request; the plain task link `/o/<org id>/t/{task_id}` (the organization written
  in) opens the task's tab "Details" (ADR-105). The page of one head's checks is that link with `?tab=ci&run=<run>`
  (`CiConfig.page`, ADR-691; `&` instead of `?` when the link has a query already).
- `app.client_id` and `installation_id` are written by `agent-ci setup` (`setup.update_config`); until then they
  may be absent and the controller does not start (`ready`).
- `org_id`, `wg_id`, `task_id` and `session_id` name the **fixed task of the repository** in the repository's
  workgroup (decision D-12, e.g. a task titled "CI example-org/example-repo"; `session_id` is its main session): it
  bears the checks of the release pull requests its `releases` name (whoever opened them) and carries the audit rows
  of pull requests that are not checked. The browser steps of `agent-ci setup` run only when the workgroup's settings
  name the same task in `fixed_tasks` (ADR-670).
- `size` is the default work VM size of the repository's checks (`standard`, `large`, `xlarge`).
- `releases` (optional, extension of D-12 of 2026-12-06, spec 16 section 18.2): release rules `{"head", "base"}` of the
  repository. An open pull request whose head is a branch of the repository itself (GitHub's repository IDs of head and
  base are equal: no fork) with exactly that head and base branch is served whoever opened it, attributed to the fixed
  task, and its checks are not held for a Review 1 comment (`attribution.release_attribution`). Branch names are
  strict (`branch_name`), each rule once, head and base differ.
- `statuses` (optional, `STATUS_MODES`, default `both`): which commit statuses the repository's pull request heads get
  (`aggregate.py`): `checks` one per check (`agent/<name>`), `aggregate` only the aggregate of all checks (`agent/ci`),
  `both` both of them - the default of the transition, so that a branch rule requiring `agent/<name>` keeps working
  until it requires `agent/ci` instead and the repository is switched to `aggregate`.
- `reports` (optional, `REPORT_MODES`, default `statuses`; ADR-871 section 10): how those results reach GitHub:
  `statuses` as commit statuses, `check_runs` as GitHub check runs of the app (queued, in progress, completed with
  start and end, so GitHub shows the duration, and a details link to the head's page; needs the app's Checks write),
  `both` both of them - the transition, while a branch rule or the merge gate still reads the statuses.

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
STATUS_MODES = ("checks", "both", "aggregate")
STATUS_DEFAULT = "both"
REPORT_MODES = ("statuses", "check_runs", "both")
REPORT_DEFAULT = "statuses"
OWNER = re.compile(r"[A-Za-z0-9-]{1,39}")
NAME = re.compile(r"[A-Za-z0-9._-]{1,100}")
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}")
CLIENT_ID = re.compile(r"[A-Za-z0-9._-]{1,64}")
BRANCH = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}(/[A-Za-z0-9][A-Za-z0-9._-]{0,99}){0,9}")
"""A branch of a release rule: segments of letters, digits, `.`, `_` and `-` that start with a letter or digit."""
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


def branch_name(value: object) -> str | None:
    """`value` when it is a branch name a release rule takes (`BRANCH`, at most 100 characters, no `..`, not ending in
    `.` or `.lock`), else None."""
    if not isinstance(value, str) or len(value) > 100 or BRANCH.fullmatch(value) is None:
        return None
    if ".." in value or value.endswith((".", ".lock")):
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
    releases: tuple[tuple[str, str], ...] = ()
    """Release rules `(head branch, base branch)` (module docstring)."""
    statuses: str = STATUS_DEFAULT
    """Which commit statuses the heads get (`STATUS_MODES`, module docstring)."""
    reports: str = REPORT_DEFAULT
    """How the results reach GitHub (`REPORT_MODES`, module docstring)."""

    @property
    def as_statuses(self) -> bool:
        return self.reports != "check_runs"

    @property
    def as_check_runs(self) -> bool:
        return self.reports != "statuses"

    @property
    def per_check(self) -> bool:
        """The heads get one status per check (`agent/<name>`)."""
        return self.statuses != "aggregate"

    @property
    def aggregated(self) -> bool:
        """The heads get the aggregate of their checks (`agent/ci`)."""
        return self.statuses != "checks"

    @property
    def key(self) -> str:
        return self.repo.lower()

    def release(self, head_ref: str | None, base_ref: str, same_repository: bool) -> bool:
        """A pull request from the repository's own branch `head_ref` into `base_ref` that a release rule names."""
        return same_repository and head_ref is not None and (head_ref, base_ref) in self.releases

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

    def page(self, task_id: str, run: str) -> str | None:
        """The page of one head's checks on the task (ADR-691): the task's link with the tab "CI" and the run."""
        link = self.link(task_id)
        if link is None:
            return None
        return f"{link}{'&' if '?' in link else '?'}tab=ci&run={run}"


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
    releases = releases_of(data.get("releases", []), f"{pointer}/releases")
    statuses = data.get("statuses", STATUS_DEFAULT)
    if statuses not in STATUS_MODES:
        raise ConfigError(f"{pointer}/statuses")
    reports = data.get("reports", REPORT_DEFAULT)
    if reports not in REPORT_MODES:
        raise ConfigError(f"{pointer}/reports")
    return Repository(
        repo=repo,
        installation_id=installation,
        org_id=_text(data, "org_id", pointer, UUID),
        wg_id=_text(data, "wg_id", pointer, UUID),
        task_id=_text(data, "task_id", pointer, UUID),
        session_id=_text(data, "session_id", pointer, UUID),
        size=size,
        releases=releases,
        statuses=str(statuses),
        reports=str(reports),
    )


def releases_of(data: object, pointer: str) -> tuple[tuple[str, str], ...]:
    """The release rules of a repository (module docstring)."""
    if not isinstance(data, list):
        raise ConfigError(pointer)
    found: list[tuple[str, str]] = []
    for index, rule in enumerate(data):
        if not isinstance(rule, dict) or set(rule) != {"head", "base"}:
            raise ConfigError(f"{pointer}/{index}")
        head, base = branch_name(rule["head"]), branch_name(rule["base"])
        if head is None or base is None or head == base or (head, base) in found:
            raise ConfigError(f"{pointer}/{index}")
        found.append((head, base))
    return tuple(found)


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
