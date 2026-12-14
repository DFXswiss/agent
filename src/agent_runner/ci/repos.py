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
  in) opens the task's tab "Details" (ADR-105). The page of one head's checks is that link with `?tab=ci&run=<run>`
  (`CiConfig.page`, ADR-691; `&` instead of `?` when the link has a query already).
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
- `reports` (optional, `REPORT_MODES`, default `statuses`; ADR-871 section 10): how those results reach GitHub:
  `statuses` as commit statuses, `check_runs` as GitHub check runs of the app (queued, in progress, completed with
  start and end, so GitHub shows the duration, and a details link to the head's page; needs the app's Checks write),
  `both` both of them - the transition, while a branch rule or the merge gate still reads the statuses.

- `builds` (optional, ADR-865, spec 16 section 18.8): build rules `{"branch", "image", "tag"}` of the repository: the
  controller builds every new head of `branch` and publishes it as `<image>:<40-hex head SHA>` and `<image>:<tag>`.
  `branch` as a release rule's (`branch_name`), each once per repository; `image` a Docker Hub repository (`IMAGE`, at
  most 255 characters); `tag` (`TAG`) never 40 hexadecimal digits (the commit tags); one image and tag once per
  repository, and an image named by the rules of one repository only. A rule on `main` or `master` (any case), or on a
  name that is not the plain branch name and may resolve to another branch (first segment `refs`, `heads`, `tags` or
  `remotes`, as in `refs/heads/main`; a symbolic ref such as `HEAD`; any case), is refused with the code
  `build_branch_production`: production is never built by this feature. `build_cpus` (the cores of the build's VM,
  one of the sizes of `vm_size`; required once the entry has build rules, no default: missing or out of range is
  `vm_size_invalid`; the key `build_size` of an older configuration is translated by `vm_size.from_old_name` with a
  warning), `build_max_bytes` (the bound of the image archive, default 8 GiB, `BUILD_MAX_BYTES_RANGE`) and
  `build_timeout_seconds` (default 3600, the bounds of a check's `timeout_seconds`) apply to every rule of the entry.
- `registries` (required when an entry has build rules): `{"<host>": {"credential_file": "<absolute path>",
  "token_host": "<host>"}}`, the registry of the images (`REGISTRY`, Docker Hub's API host): the file of the registry
  token (`agent-ci registry set`, never the token itself) and the host whose token service may answer the registry's
  `Bearer` challenge (`token_host`, default the host itself; Docker Hub's is `auth.docker.io`).
- `images` (optional, default `<spool>/../images`): the directory where the runner puts the image archive of a build.

`load` refuses a file that does not fit (`ConfigError` with the JSON pointer of the first problem, and a code for the
refusals that have one) and a repository named twice (GitHub names compare case-insensitively).
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from agent_runner import vm_size

SIZE_CODE = "vm_size_invalid"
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
DEFAULT_API = "https://api.github.com"
POLL_DEFAULT, POLL_MIN, POLL_MAX = 60, 15, 3600
IMAGE = re.compile(r"[a-z0-9]+(?:[._-][a-z0-9]+)*/[a-z0-9]+(?:[._-][a-z0-9]+)*")
"""A Docker Hub repository `<namespace>/<name>` of a build rule (at most `IMAGE_MAX` characters)."""
IMAGE_MAX = 255
TAG = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}")
COMMIT_TAG = re.compile(r"[0-9A-Fa-f]{40}")
"""A tag of 40 hexadecimal digits: the commit tags the controller writes, never a channel tag."""
PRODUCTION = frozenset({"main", "master"})
"""The branches of production, never built by a build rule (compared case-insensitively)."""
REF_FORMS = frozenset({"refs", "heads", "tags", "remotes"})
"""First segments of a name that resolves as a ref rather than as the plain branch name (Git resolves `heads/main` and
`refs/heads/main` to `main`, GitHub's branches endpoint `refs/heads/main`): never a build rule's branch (compared
case-insensitively)."""
SYMBOLIC = re.compile(r"(?:[a-z]+_)*head")
"""Symbolic refs (`HEAD`, `FETCH_HEAD`, `ORIG_HEAD`, ...; `HEAD` names the default branch, which is production):
never a build rule's branch (compared case-insensitively)."""
PRODUCTION_CODE = "build_branch_production"
REGISTRY = "registry-1.docker.io"
"""The registry of every build rule's image: Docker Hub's API host (ADR-865, Docker Hub only)."""
REGISTRY_TOKEN_HOST = "auth.docker.io"
"""The host of Docker Hub's token service, the realm of its `Bearer` challenge."""
HOST = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+")
BUILD_MAX_BYTES_DEFAULT = 8 * 1024**3
BUILD_MAX_BYTES_RANGE = (1024**2, 64 * 1024**3)
BUILD_TIMEOUT_DEFAULT, BUILD_TIMEOUT_MIN, BUILD_TIMEOUT_MAX = 3600, 60, 21600
"""The time limit of a build, within the bounds of a check's `timeout_seconds` (`definition.py`)."""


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


MISSING = "cores missing"
"""The reason of D2 for no cores."""


class CpusInvalid(Exception):
    """A VM size the CI refuses (D2): `message` is the fixed sentence of `vm_size`, then the short `reason`. The CI
    words neither the sentence nor the sizes itself: both come from `vm_size`, which reads the package catalogue
    `contracts/vm/packages.json`."""

    code = SIZE_CODE

    def __init__(self, message: str, reason: str) -> None:
        super().__init__(message)
        self.message = message
        self.reason = reason


def _refusal(error: Exception) -> CpusInvalid:
    """`vm_size`'s refusal as the CI's: its message, and its reason (the attribute, else the end of the message after
    the fixed sentence)."""
    message = str(getattr(error, "message", None) or error)
    reason = getattr(error, "reason", None)
    if not isinstance(reason, str):
        reason = message.removeprefix(_sentence()).strip()
    return CpusInvalid(message, reason)


def _sentence() -> str:
    """The fixed sentence of D2 as `vm_size` words it: its refusal of no cores without that reason."""
    try:
        vm_size.check(None)
    except Exception as error:
        if getattr(error, "code", None) != SIZE_CODE:
            raise
        return str(getattr(error, "message", None) or error).removesuffix(MISSING).rstrip()
    raise AssertionError("vm_size took no cores")  # pragma: no cover - D1: a request without cores is refused


def cpus_of(value: object) -> int:
    """`value` as the cores of a CI VM (D1): one of the sizes of `vm_size`; else `CpusInvalid`."""
    try:
        return vm_size.check(value)
    except Exception as error:
        if getattr(error, "code", None) != SIZE_CODE:
            raise
        raise _refusal(error) from None


def names_gone(name: object) -> CpusInvalid:
    """The refusal of a size name where the cores are asked for (D2, `size names are gone: <name>`; a value that is no
    text as JSON), with the fixed sentence of `vm_size`."""
    shown = name if isinstance(name, str) else json.dumps(name, default=str)
    reason = f"size names are gone: {shown}"
    return CpusInvalid(f"{_sentence()} {reason}", reason)


def old_cpus(name: object) -> int | None:
    """The cores of an old size name of a device file (D4, `vm_size.from_old_name`), None for any other value."""
    if not isinstance(name, str):
        return None
    try:
        return vm_size.from_old_name(name)
    except Exception as error:
        if getattr(error, "code", None) != SIZE_CODE and not isinstance(error, (KeyError, ValueError)):
            raise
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
class Build:
    """A build rule (module docstring, `builds`): every new head of `branch` becomes `<image>:<sha>` and `<image>:<tag>`
    at `registry`."""

    branch: str
    image: str
    tag: str
    registry: str = REGISTRY


@dataclass(frozen=True)
class Registry:
    """A registry of the build rules' images (module docstring, `registries`)."""

    host: str
    credential_file: Path
    token_host: str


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
    builds: tuple[Build, ...] = ()
    """Build rules (module docstring, ADR-865)."""
    build_cpus: int | None = None
    """The cores of a build's VM (module docstring); None only for an entry without build rules."""
    build_max_bytes: int = BUILD_MAX_BYTES_DEFAULT
    build_timeout_seconds: int = BUILD_TIMEOUT_DEFAULT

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
    registries: Mapping[str, Registry] = field(default_factory=dict)
    """The registries of the build rules' images by host (module docstring)."""
    images: Path | None = None
    """The directory of the image archives of builds (module docstring); None: `<spool>/../images`."""
    app_id: int | None = None
    """The App's numeric ID (`app.app_id`, written by `agent-ci setup`); None in an older configuration, then the
    controller learns it from `GET /app` (`AppGitHub.app_slug`)."""
    warnings: tuple[str, ...] = ()
    """What `parse` translated or ignored of an older configuration (the size names, module docstring); the controller
    logs each line at its start."""

    @property
    def image_dir(self) -> Path:
        """Where the runner puts the image archives of builds (`images`, else next to the spool)."""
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


def _build_cpus(data: Mapping[str, Any], pointer: str, needed: bool, warnings: list[str]) -> int | None:
    """`build_cpus` of an entry (module docstring): required with build rules; an older `build_size` is translated
    (D4) with a warning, any other value of it is `vm_size_invalid`."""
    if "build_cpus" in data:
        if "build_size" in data:
            raise ConfigError(f"{pointer}/build_size", SIZE_CODE, names_gone(data["build_size"]).message)
        try:
            return cpus_of(data["build_cpus"])
        except CpusInvalid as error:
            raise ConfigError(f"{pointer}/build_cpus", SIZE_CODE, error.message) from None
    if "build_size" in data:
        cpus = old_cpus(data["build_size"])
        if cpus is None:
            raise ConfigError(f"{pointer}/build_size", SIZE_CODE, names_gone(data["build_size"]).message)
        warnings.append(f"{pointer}/build_size {data['build_size']} read as build_cpus {cpus}; write build_cpus")
        return cpus
    if needed:
        missing = cpus_error(None)
        raise ConfigError(f"{pointer}/build_cpus", SIZE_CODE, missing.message)
    return None


def cpus_error(value: object) -> CpusInvalid:
    """The refusal `cpus_of` raises for `value` (which it refuses)."""
    try:
        cpus_of(value)
    except CpusInvalid as error:
        return error
    raise AssertionError("a refused value was taken")  # pragma: no cover - only called with refused values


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
    builds = builds_of(data.get("builds", []), f"{pointer}/builds")
    build_cpus = _build_cpus(data, pointer, bool(builds), warnings)
    max_bytes = _bounded(data, "build_max_bytes", BUILD_MAX_BYTES_DEFAULT, BUILD_MAX_BYTES_RANGE, pointer)
    timeout = _bounded(
        data, "build_timeout_seconds", BUILD_TIMEOUT_DEFAULT, (BUILD_TIMEOUT_MIN, BUILD_TIMEOUT_MAX), pointer
    )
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
        builds=builds,
        build_cpus=build_cpus,
        build_max_bytes=max_bytes,
        build_timeout_seconds=timeout,
    )


def _bounded(data: Mapping[str, Any], key: str, default: int, bounds: tuple[int, int], pointer: str) -> int:
    value = data.get(key, default)
    if not isinstance(value, int) or isinstance(value, bool) or not bounds[0] <= value <= bounds[1]:
        raise ConfigError(f"{pointer}/{key}")
    return value


def build_of(rule: object, pointer: str) -> Build:
    """One build rule (module docstring, `builds`); a rule on production, or on a name that is not the plain branch name
    (`REF_FORMS`, `SYMBOLIC`), is refused with `PRODUCTION_CODE`."""
    if not isinstance(rule, dict) or set(rule) != {"branch", "image", "tag"}:
        raise ConfigError(pointer)
    branch, image, tag = branch_name(rule["branch"]), rule["image"], rule["tag"]
    if branch is None:
        raise ConfigError(f"{pointer}/branch")
    folded = branch.casefold()
    if folded in PRODUCTION or folded.split("/")[0] in REF_FORMS or SYMBOLIC.fullmatch(folded) is not None:
        raise ConfigError(f"{pointer}/branch", PRODUCTION_CODE)
    if not isinstance(image, str) or len(image) > IMAGE_MAX or IMAGE.fullmatch(image) is None:
        raise ConfigError(f"{pointer}/image")
    if not isinstance(tag, str) or TAG.fullmatch(tag) is None or COMMIT_TAG.fullmatch(tag) is not None:
        raise ConfigError(f"{pointer}/tag")
    return Build(branch, image, tag)


def builds_of(data: object, pointer: str) -> tuple[Build, ...]:
    """The build rules of a repository (module docstring): each branch once, each image and tag once."""
    if not isinstance(data, list):
        raise ConfigError(pointer)
    found: list[Build] = []
    for index, rule in enumerate(data):
        build = build_of(rule, f"{pointer}/{index}")
        if any(other.branch == build.branch or (other.image, other.tag) == (build.image, build.tag) for other in found):
            raise ConfigError(f"{pointer}/{index}")
        found.append(build)
    return tuple(found)


def _registries(data: object) -> dict[str, Registry]:
    """`registries` (module docstring)."""
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ConfigError("/registries")
    found: dict[str, Registry] = {}
    for host, entry in data.items():
        pointer = f"/registries/{host}"
        if (
            HOST.fullmatch(host) is None
            or not isinstance(entry, dict)
            or not set(entry)
            <= {
                "credential_file",
                "token_host",
            }
        ):
            raise ConfigError(pointer)
        token_host = entry.get("token_host", host)
        if not isinstance(token_host, str) or HOST.fullmatch(token_host) is None:
            raise ConfigError(f"{pointer}/token_host")
        found[host] = Registry(host, _absolute(entry, "credential_file", pointer), token_host)
    return found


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


def _build_checks(repositories: tuple[Repository, ...], registries: Mapping[str, Registry]) -> None:
    """Across the repositories: an image is named by the rules of one repository only, and every rule's registry is
    configured (module docstring)."""
    owner: dict[str, str] = {}
    for index, entry in enumerate(repositories):
        for rule, build in enumerate(entry.builds):
            pointer = f"/repositories/{index}/builds/{rule}"
            if owner.setdefault(build.image, entry.key) != entry.key:
                raise ConfigError(f"{pointer}/image")
            if build.registry not in registries:
                raise ConfigError("/registries")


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
    registries = _registries(data.get("registries"))
    _build_checks(repositories, registries)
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
        registries=registries,
        images=images,
        app_id=app_id,
        warnings=tuple(warnings),
    )


def load(path: Path) -> CiConfig:
    """The configuration in `path` (module docstring)."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise ConfigError("") from None
    return parse(data)
