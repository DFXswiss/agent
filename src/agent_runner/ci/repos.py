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
     "org_id": "<uuid>", "wg_id": "<uuid>", "task_id": "<uuid>", "session_id": "<uuid>",
     "releases": [{"head": "develop", "base": "main"}]}
  ]
}
```

- No GitHub Actions run anywhere (decision of 2026-11-30): the controller polls the open pull requests of each
  repository every `poll_seconds` (15-3600, default 60) and starts the checks of `.agent/ci.json` itself.
- `spool` is the directory where the controller puts the head archive of a pull request for the runner (group
  readable by the runner's account, nothing else); `task_url` is the optional link of a commit status, `{task_id}` is
  replaced by the task of the pull request; the plain task link `/o/<org id>/t/{task_id}` (the organization written
  in) opens the task's tab "Details" (ADR-105). The organization written in is its ID, its unique name or a former name
  (ADR-2813): once the hub named the organization behind it (`OrgName`, op `retry` of the runner's CI area), a link to a
  task of it carries the current name, or the ID while there is none, without a change of the configuration; else the
  address stays as it is written, which leads to the page for ever as well. The page of one head's checks is that link
  with `?tab=ci&run=<run>` (`CiConfig.page`, ADR-691; `&` instead of `?` when the link has a query already).
- `app.client_id` and `installation_id` are written by `agent-ci setup` (`setup.update_config`); until then they
  may be absent and the controller does not start (`ready`). `app.app_id` (the App's numeric ID, also written by
  `agent-ci setup`) is optional: the rate gate of the App's own JWT is keyed by it (`app:<app_id>`, the key the central
  executors use, ADR-1051); without it the controller learns it from `GET /app`.
- `org_id`, `wg_id`, `task_id` and `session_id` name the **fixed task of the repository** in the repository's
  workgroup (decision D-12, e.g. a task titled "CI example-org/example-repo"; `session_id` is its main session): it
  bears the checks of the release pull requests its `releases` name (whoever opened them) and carries the audit rows
  of pull requests that are not checked. The browser steps of `agent-ci setup` run only when the workgroup's settings
  name the same task in `fixed_tasks` (ADR-670).
- A VM size is the number of CPU cores (owner rule of 2026-12-14); the sizes, their RAM and disk and the old size names
  come only from `agent_runner.vm_size`, which reads the package catalogue `contracts/vm/packages.json`. Every check of
  `.agent/ci.json` names its own `cpus` (`definition.py`), so an entry names no size for its checks. The key `size` of
  an older configuration is ignored with a warning (`CiConfig.warnings`, logged at the start), so a device keeps
  running.
- `releases` (optional, extension of D-12 of 2026-12-06, spec 16 section 18.2): release rules `{"head", "base"}` of the
  repository. An open pull request whose head is a branch of the repository itself (GitHub's repository IDs of head and
  base are equal: no fork) with exactly that head and base branch is served whoever opened it, attributed to the fixed
  task, and its checks are not held for a Review 1 comment (`attribution.release_attribution`). Branch names are
  strict (`branch_name`), each rule once, head and base differ.
- `statuses` (optional, `STATUS_MODES`, default `both`): which commit statuses the repository's pull request heads get
  (`aggregate.py`): `checks` one per check (`agent/<name>`), `aggregate` only the aggregate of all checks (`agent/ci`),
  `both` both of them - the default of the transition, so that a branch rule requiring `agent/<name>` keeps working
  until it requires `agent/ci` instead and the repository is switched to `aggregate`.
- `reports` (optional, `REPORT_MODES`, default `statuses`; ADR-871 section 10, ADR-4550): how those results reach
  GitHub: `statuses` as commit statuses, on which a running check looks like a waiting one (`pending`), `check_runs` as
  GitHub check runs of the app (queued, in progress, completed with start and end, so GitHub shows the duration, and a
  details link to the head's page; needs the app's Checks write) - the target for every repository, set by hand once
  the hub reads check runs -, `both` both of them, for a branch rule that still requires the statuses; its `pending`
  status stands beside the running check run.

- The build rules of ADR-865 are root-signed records at the hub (ADR-538 section 4c, rules E-78 and E-88): the keys of
  an older configuration that named them - `builds`, `build_cpus`, `build_size`, `build_max_bytes` and
  `build_timeout_seconds` of an entry, `registries` at the top (`BUILD_KEYS`, `REGISTRY_KEY`) - are ignored without
  being read, and the configuration says so (`CiConfig.builds_ignored`): the controller starts with the warning
  `ci.build_rules_ignored` and builds nothing, so a device keeps running.
- `images` (optional, default `<spool>/../images`): the directory where the runner put the image archives of builds
  of an earlier version; the controller only sweeps what is left there (`Controller.sweep_spool`).

`load` refuses a file that does not fit (`ConfigError` with the JSON pointer of the first problem, and a code for the
refusals that have one) and a repository named twice (GitHub names compare case-insensitively).
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from agent_runner import vm_size

SIZE_CODE = vm_size.CODE
"""The code of every refused VM size (D2)."""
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
ORG_NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,38}[a-z0-9]")
"""The form of an organization's unique name (ADR-2813), so nothing else of the hub's answer gets into an address."""
NO_ORG_NAME = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
"""The form of a UUID, which no unique name has (`common.json#/$defs/org_unique_name`)."""
ORG_PAGE = re.compile(r"https://[^/?#]+/o/([^/?#]+)/")
"""The start of a `task_url` below the page of an organization, with the organization as it is written there."""
DEFAULT_API = "https://api.github.com"
POLL_DEFAULT, POLL_MIN, POLL_MAX = 60, 15, 3600
BUILD_KEYS = ("builds", "build_cpus", "build_size", "build_max_bytes", "build_timeout_seconds")
"""The keys of an entry of an older configuration that named build rules (module docstring): ignored."""
REGISTRY_KEY = "registries"
"""The top-level key of an older configuration that named the registries of its build rules: ignored."""


class ConfigError(Exception):
    def __init__(self, pointer: str, code: str | None = None, message: str | None = None) -> None:
        super().__init__(
            f"ci configuration invalid at {pointer}"
            + ("" if code is None else f" ({code})")
            + ("" if message is None else f": {message}")
        )
        self.pointer = pointer
        self.code = code
        self.message = message


CpusInvalid = vm_size.VmSizeInvalid
"""A VM size the CI refuses (D2): `vm_size`'s own error, with its `code`, `message` (the fixed sentence, then the
reason) and `reason`; the CI words neither the sentence nor the sizes itself."""


def cpus_of(value: object, vm_class: str | None = None) -> int:
    """`value` as the cores of a CI VM (D1): a size of the table of the device's class (any class for None); else
    `CpusInvalid`."""
    return vm_size.cpus(value, vm_class)


def names_gone(name: object) -> CpusInvalid:
    """The refusal of a size name where the cores are asked for (D2, `size names are gone: <name>`)."""
    return CpusInvalid(vm_size.name_gone(name))


def old_cpus(name: object, vm_class: str = vm_size.DEFAULT_CLASS) -> int | None:
    """The cores of an old size name in the device's class (D4, `vm_size.from_old_name`), None for any other value."""
    if not isinstance(name, str):
        return None
    try:
        return vm_size.from_old_name(name, vm_class)
    except CpusInvalid:
        return None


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
class OrgName:
    """The organization the hub named behind the address of `task_url` (ADR-2813) and its current unique name."""

    org_id: str
    unique_name: str | None

    @property
    def address(self) -> str:
        """What stands behind `/o/`: the name, or the ID while there is none."""
        return self.org_id if self.unique_name is None else self.unique_name


def org_name_of(value: object) -> OrgName | None:
    """`{org_id, unique_name}` as an `OrgName`, None for anything out of form."""
    if not isinstance(value, Mapping):
        return None
    org, name = value.get("org_id"), value.get("unique_name")
    if not isinstance(org, str) or UUID.fullmatch(org) is None:
        return None
    if name is not None and (not isinstance(name, str) or ORG_NAME.fullmatch(name) is None):
        return None
    if name is not None and NO_ORG_NAME.fullmatch(name) is not None:
        return None
    return OrgName(org, name)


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
    images: Path | None = None
    """The directory of the image archives an earlier version's builds left (module docstring); None:
    `<spool>/../images`."""
    app_id: int | None = None
    """The App's numeric ID (`app.app_id`, written by `agent-ci setup`); None in an older configuration, then the
    controller learns it from `GET /app` (`AppGitHub.app_slug`)."""
    warnings: tuple[str, ...] = ()
    """What `parse` translated or ignored of an older configuration (the size names, module docstring); the controller
    logs each line at its start."""
    builds_ignored: bool = False
    """The configuration names build rules or registries (`BUILD_KEYS`, `REGISTRY_KEY`), which it ignored: the
    controller starts with the warning `ci.build_rules_ignored` (module docstring)."""

    @property
    def image_dir(self) -> Path:
        """Where the runner put the image archives of builds of an earlier version (`images`, else next to the
        spool)."""
        return self.images if self.images is not None else self.spool.parent / "images"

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

    @property
    def org_segment(self) -> str | None:
        """The organization as `task_url` names it (an ID or a name, in lower case as the hub writes both), None for an
        address that is no page of an organization."""
        found = None if self.task_url is None else ORG_PAGE.match(self.task_url)
        return None if found is None else found[1].lower()

    def link(self, task_id: str, org_id: str | None = None, name: OrgName | None = None) -> str | None:
        """The link to a task of the organization `org_id`; the one place that builds it. `name` is the organization the
        hub named behind `org_segment`: when it is the task's, its current address takes the place of the configured
        one (ADR-2813), else the link stays as `task_url` writes it."""
        if self.task_url is None:
            return None
        template, found = self.task_url, ORG_PAGE.match(self.task_url)
        if found is not None and name is not None and name.org_id == org_id:
            template = template[: found.start(1)] + name.address + template[found.end(1) :]
        return template.replace("{task_id}", task_id)

    def page(self, task_id: str, run: str, org_id: str | None = None, name: OrgName | None = None) -> str | None:
        """The page of one head's checks on the task (ADR-691): the task's link (`link`) with the tab "CI" and the
        run."""
        link = self.link(task_id, org_id, name)
        if link is None:
            return None
        return f"{link}{'&' if '?' in link else '?'}tab=ci&run={run}"


def _text(data: Mapping[str, Any], key: str, pointer: str, pattern: re.Pattern[str] | None = None) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value or (pattern is not None and pattern.fullmatch(value) is None):
        raise ConfigError(f"{pointer}/{key}")
    return value


def _repository(data: object, pointer: str, warnings: list[str]) -> Repository:
    if not isinstance(data, dict):
        raise ConfigError(pointer)
    installation = data.get("installation_id")
    if installation is not None and (
        not isinstance(installation, int) or isinstance(installation, bool) or installation < 1
    ):
        raise ConfigError(f"{pointer}/installation_id")
    if "size" in data:  # the repository's default size of its checks is gone: each check names its cores
        warnings.append(f"{pointer}/size ignored: each check of .agent/ci.json names its cpus")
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


def _absolute(data: Mapping[str, Any], key: str, pointer: str = "") -> Path:
    value = _text(data, key, pointer)
    if not value.startswith("/") or "\x00" in value:
        raise ConfigError(f"{pointer}/{key}")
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
    warnings: list[str] = []
    repositories = tuple(_repository(entry, f"/repositories/{index}", warnings) for index, entry in enumerate(entries))
    for index, entry in enumerate(repositories):
        if any(other.key == entry.key for other in repositories[:index]):
            raise ConfigError(f"/repositories/{index}/repo")
    builds_ignored = bool(data.get(REGISTRY_KEY)) or any(
        isinstance(entry, dict) and any(entry.get(key) for key in BUILD_KEYS) for entry in entries
    )
    images = None if data.get("images") is None else _absolute(data, "images")
    client_id = app.get("client_id")
    if client_id is not None:
        client_id = _text(app, "client_id", "/app", CLIENT_ID)
    app_id = app.get("app_id")
    if app_id is not None and (not isinstance(app_id, int) or isinstance(app_id, bool) or app_id < 1):
        raise ConfigError("/app/app_id")
    return CiConfig(
        api_url=api_url.rstrip("/"),
        client_id=client_id,
        key_file=Path(_text(app, "key_file", "/app")),
        socket=_absolute(data, "socket"),
        spool=_absolute(data, "spool"),
        repositories=repositories,
        poll_seconds=poll,
        task_url=task_url,
        images=images,
        app_id=app_id,
        warnings=tuple(warnings),
        builds_ignored=builds_ignored,
    )


def load(path: Path) -> CiConfig:
    """The configuration in `path` (module docstring)."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise ConfigError("") from None
    return parse(data)
