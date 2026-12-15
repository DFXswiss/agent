"""The merge gate of agent CI for auto-merge (ADR-1316 P5): copies of the gate part of
`agent_runner.github.merge._decide` with the functions it calls (`Status`, `app_runs_of` and `statuses_of` as
`app_run_of` and `status_of`, `required_checks` as `required_checks_of`, `ran_of`, `green_of`, `earlier_of`,
`own_states`, `failed_earlier`, `AGGREGATE` and the sentences `GATE`, `GATE_UNDEFINED`, `GATE_NO_APP`) and of the
reading of `.agent/ci.json` it needs (`agent_runner.ci.definition`: `version_of`, `version_in`, `parse` as
`definition_of`, which reads the contexts of the checks and whether each is heavy), the device's words kept, compared
with them by `tests/platform/hub/automerge/rules/test_gate_parity.py`.

The gate judges a head of a repository agent CI gates (spec 16 section 18.1 step 7): the check runs and statuses of the
head as `merge.checks_of` reads them (`runs` `{name, status, conclusion}`, `statuses` `{context, state}`), every status
of the head with its creator and every check run of it as such a status, newest first (`found`), the account whose
statuses count (`login`, None while the controller named none) and the definition on the base branch (`raw`, None when
the base has none). `refusal` answers the sentence `github.merge` refuses with, None when the gate lets the head merge.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from agent_hub import vm_size
from agent_hub.automerge.rules.checks import checks_state

PATH = ".agent/ci.json"
MAX_CHECKS = 20
MAX_BYTES = 65536
NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,39}")
CWD = re.compile(r"[A-Za-z0-9._/-]{1,255}")
COMMAND_MAX = 4096
TIMEOUT_DEFAULT, TIMEOUT_MIN, TIMEOUT_MAX = 3600, 60, 21600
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
    " app that posts them yet; try again shortly or ask the operator."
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
    if not isinstance(timeout, int) or isinstance(timeout, bool) or not TIMEOUT_MIN <= timeout <= TIMEOUT_MAX:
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


def app_runs_of(items: list[Mapping[str, Any]]) -> tuple[Status, ...]:
    """Every check run of a head as a status, newest first (`merge.app_runs_of`)."""
    return tuple(app_run_of(item) for item in sorted(items, key=newest_first))


def _newest(statuses: tuple[Status, ...], login: str, keep: Any = None) -> dict[str, Status]:
    newest: dict[str, Status] = {}
    for status in statuses:
        if status.creator == login and (keep is None or keep(status)):
            newest.setdefault(status.context, status)
    return newest


def ran_of(statuses: tuple[Status, ...], login: str, version: str) -> frozenset[str]:
    """The contexts `login` posted any status for under `version` (`merge.ran_of`)."""
    return frozenset(
        status.context for status in statuses if status.creator == login and version_in(status.description) == version
    )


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


def failed_earlier(statuses: tuple[Status, ...], login: str, version: str) -> frozenset[str]:
    """The contexts whose newest result of `login` is `failure` under another definition (`merge.failed_earlier`)."""
    newest = _newest(statuses, login, lambda status: status.state in ("success", "failure"))
    return frozenset(
        context
        for context, status in newest.items()
        if status.state == "failure" and version_in(status.description) not in (None, version)
    )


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
    failed = heavy & failed_earlier(found, login, version)
    required = (defined - heavy) | (heavy & ran_of(found, login, version)) | failed
    earlier = earlier_of(found, login, version) - failed
    own = defined | {AGGREGATE}
    state = checks_state(
        [run for run in runs if run["name"] not in earlier],
        [status for status in statuses if status["context"] not in earlier and status["context"] not in own]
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
