"""The merge gate of agent CI for auto-merge (ADR-1316 P5): copies of the gate part of
`agent_runner.github.merge._decide` with the functions it calls (`Status`, `app_runs_of` and `statuses_of` as
`app_run_of` and `status_of`, `required_checks` as `required_checks_of`, `green_of`, `earlier_of`,
`own_states`, `AGGREGATE` and the sentences `GATE`, `GATE_UNDEFINED`, `GATE_NO_APP`) and of the
reading of `.agent/ci.json` it needs (`agent_runner.ci.definition`: `version_of`, `version_in`, `parse` as
`definition_of`, which reads the contexts of the checks and whether each is heavy), the device's words kept, compared
with them by `tests/platform/hub/automerge/rules/test_gate_parity.py`.

The gate judges a head of a repository agent CI gates (spec 16 section 18.1 step 7): the check runs and statuses of the
head as `merge.checks_of` reads them (`runs` `{name, status, conclusion}`, `statuses` `{context, state}`), every status
of the head with its creator and every check run of it as such a status, newest first (`found`), the account whose
statuses count (`login`, None while the controller named none) and the definition on the base branch (`raw`, None when
the base has none). `refusal` answers the sentence `github.merge` refuses with, None when the gate lets the head merge.

The backbone's calls (`agent_hub.automerge.rules.__init__`), each through its `read.GitHubRead`; a read that fails is
false, as the device's `automerge.gate_passes` and `light_passes` take it, except a `read.HOLDING` code, which is
re-raised:

- `light_passes(read, repo, number, head)`: the light-check rule of every merge (`rules.light`, the device's
  `checks_rule.refusal`) lets the head merge. With `named`, which the backbone gives for the repositories of
  `agent_hub.automerge.hubfacts.NAMED_LIGHT` (ADR-2869), a repository that requires no light workflow is held.
- `gate_passes(read, repo, number, head)`: agent CI's merge gate lets the head merge (`merge._decide` with the gate and
  none of the workgroup's rules). Which repositories the gate holds is a setting of the device's CI controller
  (`ci.tasks.gated`, spec 16 section 18.5, off by default) with the app account it names (`ci.tasks.checks_login`);
  without `gated` (and `login`) the gate holds nothing and the call is true, as the device answered for a repository
  it does not gate. Since WP-29a no device merges an auto-merge attempt, so the device's setting gates no such merge:
  the backbone calls it with `gated` and `login` for exactly the repositories the hub declares
  (`agent_hub.automerge.hubfacts.MERGE_GATE`), and without them for every other one. A head the gate holds then has
  `checks` `failure` in its kept facts, which the hub's merge executor assesses (`agent_hub.mergepolicy.engine`), so
  the executor refuses it.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any

from agent_hub import vm_size
from agent_hub.automerge.rules import guard_config
from agent_hub.automerge.rules.checks import (
    GATE_UNREAD,
    HUB_STATUSES,
    LIGHT_UNREAD,
    checks_state,
    github_id,
    without_job,
)
from agent_hub.automerge.rules.read import GitHubRead, is_holding
from agent_hub.dfx_app import display
from agent_hub.pulls.github_app import GitHubAppError

PATH = ".agent/ci.json"
MAX_CHECKS = 20
MAX_BYTES = 65536
NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,39}")
CWD = re.compile(r"[A-Za-z0-9._/-]{1,255}")
COMMAND_MAX = 4096
TIMEOUT_DEFAULT, TIMEOUT_MIN, TIMEOUT_MAX = 3600, 60, 5280
TIMEOUT_FORMER_MAX = 21600
"""The most a check could ask for before ADR-1849's limit `TIMEOUT_MAX`: a base branch may still name it, and the
controller runs such a check with `TIMEOUT_MAX` (`definition.TIMEOUT_FORMER_MAX`)."""
RESERVED = frozenset({"ci", "approval"})
LIGHT, HEAVY = "light", "heavy"
KINDS = (LIGHT, HEAVY)
KEYS = frozenset({"name", "command", "cpus", "size", "timeout_seconds", "cwd", "kind"})
STAMP = re.compile(r"\[([0-9a-f]{12})\] ")

AGGREGATE = "agent/ci"
"""The aggregate status of all checks of a head (`merge.AGGREGATE`): under the base's current digest it stands for every
required check."""
GATE = (
    "This repository's merges need green checks of agent CI on head_sha, and they are {state}; wait for the checks or"
    " fix them."
)
GATE_UNDEFINED = (
    "This repository's merges need green checks of agent CI, and its base branch defines none in a valid"
    " .agent/ci.json; define them there first."
)
GATE_NO_APP = (
    "This repository's merges need green checks of agent CI, and the CI controller of this device has not named the"
    " app that posts them yet (the operator names it); try again shortly, and while it stays so finish everything else"
    " and say in your answer that you did not merge it, and why."
)


class DefinitionError(Exception):
    """A definition that does not fit (`definition.DefinitionError`; the gate then knows no check)."""


@dataclass(frozen=True)
class Status:
    """One commit status with its creator (None: GitHub named none), `merge.Status`."""

    context: str
    state: str
    description: str
    creator: str | None


# -- the definition --------------------------------------------------------------------------------------------------


def version_of(raw: bytes | None) -> str:
    """A short digest of a definition document (None: the base has none)."""
    return hashlib.sha256(raw or b"").hexdigest()[:12]


def version_in(description: str) -> str | None:
    """The digest in front of a status description, None without one."""
    found = STAMP.match(description)
    return None if found is None else found.group(1)


def _cpus(data: Mapping[str, Any]) -> None:
    """The `cpus` of a check, or the former `size` alone, as the merge gate reads them (any class, `vm_class` None):
    `DefinitionError` for one that does not fit."""
    if "size" in data:
        size = data["size"]
        if "cpus" in data or not isinstance(size, str) or size not in vm_size.CLASSES[vm_size.SOLD].legacy_names:
            raise DefinitionError("size")
        return
    value = data.get("cpus")
    if value is None or isinstance(value, bool) or not isinstance(value, int) or value not in vm_size.ALL_SIZES:
        raise DefinitionError("cpus")


def _check(data: object) -> tuple[str, bool]:
    """`(context, heavy)` of one check of the definition (`definition._check`)."""
    if not isinstance(data, dict) or set(data) - KEYS:
        raise DefinitionError("check")
    name, command = data.get("name"), data.get("command")
    if not isinstance(name, str) or NAME.fullmatch(name) is None or name in RESERVED:
        raise DefinitionError("name")
    if not isinstance(command, str) or not 0 < len(command) <= COMMAND_MAX or "\x00" in command:
        raise DefinitionError("command")
    _cpus(data)
    timeout = data.get("timeout_seconds", TIMEOUT_DEFAULT)
    if not isinstance(timeout, int) or isinstance(timeout, bool) or not TIMEOUT_MIN <= timeout <= TIMEOUT_FORMER_MAX:
        raise DefinitionError("timeout_seconds")
    cwd = data.get("cwd", ".")
    if not isinstance(cwd, str) or CWD.fullmatch(cwd) is None or cwd.startswith("/") or ".." in cwd.split("/"):
        raise DefinitionError("cwd")
    kind = data.get("kind", HEAVY)
    if kind not in KINDS:
        raise DefinitionError("kind")
    return f"agent/{name}", kind != LIGHT


def definition_of(raw: bytes) -> tuple[tuple[str, bool], ...]:
    """The checks of the document `raw` as `(context, heavy)` (`definition.parse`); `DefinitionError` for a document
    that does not fit."""
    if len(raw) > MAX_BYTES:
        raise DefinitionError("")
    try:
        data: Any = json.loads(raw)
    except ValueError:
        raise DefinitionError("") from None
    checks = data.get("checks") if isinstance(data, dict) else None
    if not isinstance(checks, list) or not 0 < len(checks) <= MAX_CHECKS:
        raise DefinitionError("checks")
    found = tuple(_check(item) for item in checks)
    names = [context for context, _heavy in found]
    if len(set(names)) != len(names):
        raise DefinitionError("name")
    return found


def required_checks_of(raw: bytes | None) -> tuple[frozenset[str], frozenset[str], str]:
    """`(defined, heavy, digest)` of the definition on the base (`merge.required_checks`): empty for a base without one
    or with one that does not fit."""
    version = version_of(raw)
    if raw is None:
        return frozenset(), frozenset(), version
    try:
        checks = definition_of(raw)
    except DefinitionError:
        return frozenset(), frozenset(), version
    return (
        frozenset(context for context, _heavy in checks),
        frozenset(context for context, heavy in checks if heavy),
        version,
    )


# -- the statuses of a head ------------------------------------------------------------------------------------------


def status_of(data: Mapping[str, Any]) -> Status:
    """One item of `GET …/commits/{sha}/statuses` (`merge.statuses_of`)."""
    creator = data.get("creator")
    login = creator.get("login") if isinstance(creator, dict) else None
    return Status(
        str(data.get("context")),
        str(data.get("state")),
        str(data.get("description") or ""),
        login if isinstance(login, str) else None,
    )


def newest_first(run: Mapping[str, Any]) -> int:
    """The sort key of a check run, newest first (`merge._newest_first`)."""
    ident = run.get("id")
    return -ident if isinstance(ident, int) and not isinstance(ident, bool) else 0


def app_run_of(data: Mapping[str, Any]) -> Status:
    """One check run as a status (`merge.app_runs_of`): `success`, `pending`, `failure` or `error`, the digest of its
    `external_id` in front of the description, the creator the App's bot."""
    app_data = data.get("app")
    slug = app_data.get("slug") if isinstance(app_data, dict) else None
    external = data.get("external_id")
    conclusion = data.get("conclusion")
    if data.get("status") != "completed":
        state = "pending"
    else:
        state = {"success": "success", "failure": "failure", "timed_out": "failure"}.get(str(conclusion), "error")
    return Status(
        str(data.get("name")),
        state,
        f"[{external}] " if isinstance(external, str) and external else "",
        f"{slug}[bot]" if isinstance(slug, str) else None,
    )


def unplaced_of(items: list[Mapping[str, Any]]) -> tuple[Status, ...]:
    """The check runs of a head that did not pass and name no ID in form (`checks.github_id`), each without its digest,
    so it counts under every definition (the hub's own, no copy)."""
    found = [app_run_of(item) for item in sorted(items, key=newest_first) if github_id(item.get("id")) is None]
    return tuple(replace(status, description="") for status in found if status.state != "success")


def app_runs_of(items: list[Mapping[str, Any]]) -> tuple[Status, ...]:
    """Every check run of a head as a status, newest first (`merge.app_runs_of`). The first one of a name counts, so one
    that did not pass and names no ID in form stands in front (`unplaced_of`), where no other one hides it; one that
    passed without such an ID stands last and hides none (the hub's own, no copy)."""
    placed = [item for item in items if github_id(item.get("id")) is not None]
    passed = [app_run_of(item) for item in items if github_id(item.get("id")) is None]
    return (
        *unplaced_of(items),
        *(app_run_of(item) for item in sorted(placed, key=newest_first)),
        *(status for status in passed if status.state == "success"),
    )


def found_of(statuses: tuple[Status, ...], items: list[Mapping[str, Any]]) -> tuple[Status, ...]:
    """What `refusal` judges as `found`: the statuses of a head, then its check runs (`merge._decide`). A run that did
    not pass and has no place in the order stands in front of both, so no green status of its context hides it (the
    hub's own, no copy)."""
    return (*unplaced_of(items), *statuses, *app_runs_of(items))


def _newest(statuses: tuple[Status, ...], login: str, keep: Any = None) -> dict[str, Status]:
    newest: dict[str, Status] = {}
    for status in statuses:
        if status.creator == login and (keep is None or keep(status)):
            newest.setdefault(status.context, status)
    return newest


def green_of(statuses: tuple[Status, ...], login: str, version: str) -> frozenset[str]:
    """The contexts whose newest status of `login` is `success` under `version` (`merge.green_of`)."""
    return frozenset(
        context
        for context, status in _newest(statuses, login).items()
        if status.state == "success" and version_in(status.description) == version
    )


def earlier_of(statuses: tuple[Status, ...], login: str, version: str) -> frozenset[str]:
    """The contexts whose newest status of `login` is stamped with another definition (`merge.earlier_of`)."""
    return frozenset(
        context
        for context, status in _newest(statuses, login).items()
        if version_in(status.description) not in (None, version)
    )


def own_states(statuses: tuple[Status, ...], login: str, contexts: frozenset[str]) -> list[dict[str, Any]]:
    """The newest status of `login` on each of `contexts` (`merge.own_states`)."""
    newest = _newest(statuses, login, lambda status: status.context in contexts)
    return [{"context": context, "state": status.state} for context, status in sorted(newest.items())]


# -- the gate --------------------------------------------------------------------------------------------------------


def refusal(
    runs: list[dict[str, Any]],
    statuses: list[dict[str, Any]],
    found: tuple[Status, ...],
    login: str | None,
    raw: bytes | None,
) -> str | None:
    """The gate of `merge._decide` (module docstring): the sentence of its refusal, None when the head may merge."""
    if login is None:
        return GATE_NO_APP
    defined, heavy, version = required_checks_of(raw)
    required = defined - heavy
    earlier = earlier_of(found, login, version) | heavy
    if heavy and not required:
        earlier |= {AGGREGATE}  # it stands for no check that runs, so one left on the head is never posted anew
    own = defined | {AGGREGATE}
    state = checks_state(
        [run for run in runs if run["name"] not in earlier],
        [status for status in statuses if status["context"] not in earlier | own | HUB_STATUSES]
        + own_states(found, login, own - earlier),
    )
    if not defined:
        return GATE_UNDEFINED
    if state != "success" and not (state == "none" and not required):
        return GATE.format(state=state)
    green = green_of(found, login, version)
    missing = [] if AGGREGATE in green else sorted(required - green)
    if missing:
        return GATE.format(state=f"missing {', '.join(missing)}")
    return None


# -- the backbone's calls --------------------------------------------------------------------------------------------

CHECK_PAGES = 10
"""Pages of a head's check runs (`merge.CHECKS_SHOWN // PER_PAGE`); a longer list does not read."""
WORKFLOW_PAGES = 10
"""Pages of a head's workflow runs (`checks_rule.WORKFLOW_PAGES`)."""
NAME_LENGTH = 1024
WORD_RE = re.compile(r"^[a-z_]{1,32}$")
SHA_RE = re.compile(r"^(?:[0-9a-f]{64}|[0-9a-f]{40})$")
"""`ops.SHA_RE`: a full lower-case object ID."""
HEADS = "refs/heads/"
BRANCH_MAX = 200
BRANCH_FORBIDDEN_RE = re.compile(r"[\x00-\x1f\x7f ~^:?*\[\\]")
BRANCH_FORBIDDEN_SUBSTRINGS = ("..", "@{", "//", "/.")
BRANCH_FORBIDDEN_PREFIXES = ("-", "/", ".")
BRANCH_FORBIDDEN_SUFFIXES = ("/", ".", ".lock")
BRANCH_FORBIDDEN_COMPONENT_SUFFIXES = (".lock",)
BRANCH_FORBIDDEN_NAMES = ("@", "HEAD")


def _invalid() -> GitHubAppError:
    """An answer out of form, as the device's `ops.invalid` (`invalid_response`)."""
    return GitHubAppError("invalid_answer")


def _obj(value: object) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise _invalid()
    return value


def _text(value: object, pattern: re.Pattern[str]) -> str:
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise _invalid()
    return value


def branch_valid(value: object) -> bool:
    """`git check-ref-format --branch` rules on the normalised name (`operations.rules.branch_valid`)."""
    if not isinstance(value, str):
        return False
    name = value.removeprefix(HEADS)
    if not 1 <= len(name) <= BRANCH_MAX or BRANCH_FORBIDDEN_RE.search(name) or name in BRANCH_FORBIDDEN_NAMES:
        return False
    if any(part in name for part in BRANCH_FORBIDDEN_SUBSTRINGS):
        return False
    if name.startswith(BRANCH_FORBIDDEN_PREFIXES) or name.endswith(BRANCH_FORBIDDEN_SUFFIXES):
        return False
    return not any(component.endswith(BRANCH_FORBIDDEN_COMPONENT_SUFFIXES) for component in name.split("/"))


async def branches(read: GitHubRead, repo: str, pull: Mapping[str, Any]) -> tuple[str, str]:
    """The base branch and the repository's default branch (`automerge._branches`: the pull request names it, else
    `GET /repos/{r}`)."""
    base = _obj(pull.get("base"))
    base_ref, default = base.get("ref"), _obj(base.get("repo")).get("default_branch")
    if not branch_valid(default):
        default = _obj(await read.get(f"/repos/{repo}")).get("default_branch")
    if not branch_valid(base_ref) or not branch_valid(default):
        raise _invalid()
    return str(base_ref), str(default)


def labels(pull: Mapping[str, Any]) -> frozenset[str]:
    """The names of the pull request's labels (`automerge._labels`)."""
    found = pull.get("labels")
    if not isinstance(found, list):
        return frozenset()
    return frozenset(name for name in (_obj(label).get("name") for label in found) if isinstance(name, str))


async def head_runs(read: GitHubRead, repo: str, sha: str) -> list[Mapping[str, Any]]:
    """Every check run of `sha` as GitHub names it, read with `filter=all`."""
    items = await read.items(
        f"/repos/{repo}/commits/{sha}/check-runs", key="check_runs", params={"filter": "all"}, max_pages=CHECK_PAGES
    )
    return [_obj(item) for item in items]


async def head_statuses(read: GitHubRead, repo: str, sha: str) -> tuple[Status, ...]:
    """Every status of `sha` with its creator, newest first (`merge.statuses_of`)."""
    return tuple(status_of(_obj(item)) for item in await read.items(f"/repos/{repo}/commits/{sha}/statuses"))


async def checks_of(read: GitHubRead, repo: str, ref: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """The check runs and the combined statuses of `ref` as `merge.checks_of` reads them for the gate."""
    found = await read.items(f"/repos/{repo}/commits/{ref}/check-runs", key="check_runs", max_pages=CHECK_PAGES)
    combined = _obj(await read.get(f"/repos/{repo}/commits/{ref}/status", {"per_page": 100}))
    found_statuses = combined.get("statuses")
    if not isinstance(found_statuses, list):
        raise _invalid()
    runs = [
        {
            "name": str(_obj(run).get("name"))[:NAME_LENGTH] or "check",
            "status": _text(_obj(run).get("status"), WORD_RE),
            "conclusion": None if _obj(run).get("conclusion") is None else _text(_obj(run).get("conclusion"), WORD_RE),
        }
        for run in found
        if not display.is_display(_obj(run))  # it only shows a run and is no check of the head (ADR-3794)
    ]
    statuses = [
        {
            "context": str(_obj(item).get("context"))[:NAME_LENGTH] or "default",
            "state": _text(_obj(item).get("state"), WORD_RE),
        }
        for item in found_statuses
    ]
    _text(combined.get("sha"), SHA_RE)
    return runs, statuses


LIGHT_FAILED = "checks"
"""What `light_passes` adds to `proven`: a light check of the head ended without success."""
LIGHT_IDLE = "light_idle"
"""What it adds where no light check failed but a workflow whose only run had no job holds the head: no failure while
another list did not read, and one once the time of that doubt is over (`hubfacts.Doubt`)."""


async def light_passes(
    read: GitHubRead, repo: str, number: int, head: str, *, named: bool = False, judged: str | None = None,
    proven: set[str] | None = None,
) -> bool:  # fmt: skip
    """Whether the light-check rule of every merge lets the head merge (module docstring; `automerge.light_passes`).
    With `named` the repository must require a light workflow: one that requires none for this pull request is held
    instead of let through. `judged` is the path of a workflow whose control check the hub judged itself
    (`database_notice`, ADR-3826): while that workflow has no run on the head and the lifecycle names exactly the one
    check the judgement implements (`database_notice.stands_for`), the rule asks neither for it nor for its checks,
    since the hub's judgement stands in for them; a run of it that exists, or another or renamed job of it, decides as
    before. `proven` gets `LIGHT_FAILED` where a light check of the head failed (`light_failed`), which false alone does
    not say: it is the same for one that runs, is missing or did not read; `LIGHT_IDLE` where only a workflow whose run
    had no job (`checks.without_job`) fails it; `LIGHT_UNREAD` where GitHub did not answer. All are for the notice to
    the task alone."""
    from agent_hub.automerge.rules import database_notice, light  # noqa: PLC0415 - `light` imports `Status` here

    try:
        pull = _obj(await read.get(f"/repos/{repo}/pulls/{number}"))
        base_ref, default = await branches(read, repo, pull)
        try:
            config = await guard_config.trusted(read, repo, default)
        except ValueError:  # the guard's schema refuses the file: `light_unreadable` holds the merge
            return False
        found = light.light_of(config, base_ref, labels(pull))
        if named and not found.required:
            return False  # also with workflows only listed for approval: a head on which none of them ran would pass
        if not found.known():
            return True
        # a known file names a workflow: its checks come only from the workflows it requires (`checks_rule.refusal`
        # reads the runs for `required` or `ran`, which `known` makes true here)
        items = await read.items(
            f"/repos/{repo}/actions/runs", key="workflow_runs", params={"head_sha": head}, max_pages=WORKFLOW_PAGES
        )
        workflows = [light.workflow_run_of(_obj(item)) for item in items]
        unrun = judged is not None and all(run["path"] != judged for run in workflows)
        if unrun and database_notice.stands_for(config):
            found = light.light_of(database_notice.lifted(config, str(judged)), base_ref, labels(pull))
            if not found.known():
                return True
        runs = app_runs_of(await head_runs(read, repo, head)) if found.checks else ()
        bad = light.judge(found, workflows, runs)
        if proven is not None:
            # a run without a job checked nothing: it holds the head until a start brings a result and proves no failure
            worked = [run for run in workflows if not without_job(run)]
            if light.judge(found, worked, runs)["failure"]:
                proven.add(LIGHT_FAILED)
            elif bad["failure"]:
                proven.add(LIGHT_IDLE)
        return light.code_of(bad) is None
    except GitHubAppError as error:
        if is_holding(error):
            raise
        if proven is not None:
            proven.add(LIGHT_UNREAD)
        return False


async def gate_passes(
    read: GitHubRead, repo: str, number: int, head: str, *, gated: bool = False, login: str | None = None,
    proven: set[str] | None = None,
) -> bool:  # fmt: skip
    """Whether agent CI's merge gate lets the head merge (module docstring; `automerge.gate_passes`): true without
    `gated`; else the pull request open and no draft at exactly `head`, and `refusal` none. `proven` gets `GATE_UNREAD`
    where GitHub did not answer, for the notice to the task alone."""
    if not gated:
        return True
    try:
        pull = _obj(await read.get(f"/repos/{repo}/pulls/{number}"))
        found_head, base = _obj(pull.get("head")), _obj(pull.get("base"))
        is_open = pull.get("state") == "open" and pull.get("merged") is not True and pull.get("draft") is not True
        if not is_open or _text(found_head.get("sha"), SHA_RE) != head.lower():
            return False
        runs, statuses = await checks_of(read, repo, head)
        if login is None:
            return False
        text = await read.file(repo, PATH, str(base.get("ref")))
        raw = None if text is None else text.encode("utf-8")
        found = found_of(await head_statuses(read, repo, head), await head_runs(read, repo, head))
        return refusal(runs, statuses, found, login, raw) is None
    except GitHubAppError as error:
        if is_holding(error):
            raise
        if proven is not None:
            proven.add(GATE_UNREAD)
        return False
