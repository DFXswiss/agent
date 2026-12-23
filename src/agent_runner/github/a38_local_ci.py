"""The local CI records of a head from the hub: the read of the A38 guard's report gate on this device while the records
decide (docs/platform/pull-request-records.md, "The local CI record"; hub side `agent_hub.records.device_local_ci`,
switch `records_decide`).

While the hub's switch `records_decide` is on, the local CI record alone counts for a pull request of a listed
coordinated core repository: the report's comment is not posted. The approval gate, which carries the guard's judgment
(`agent_runner.github.approval_gate`, ADR-871 section 7), then reads the records of the head here and the guard judges
them instead of a comment (`agent_cli.local_ci_gate`). The hub decides which records exist and whether they decide; the
device judges them against the trusted job set (KONZEPT E-76).

`read(context, repo, number, head)`: `GET /v1/device/core-local-ci/{owner}/{name}/{number}?head=<sha>` (one hub call),
only while the newest device state names `limits.local_ci_decides` true (`record_kinds.held`), which the hub publishes
exactly while `pull_records`, `pull_records_local_ci` and `records_decide` are on.

- The flag off (also an older hub, or before the first device state): None without a hub call - the comments decide,
  as before, and the repositories of `DECIDING` are forgotten.
- `records` false (`switch`, `not_core`): None - the comments decide for that repository, as before.
- `records` true: `local_ci_gate.Records` with the records of the head, newest run first; none when the hub keeps no
  such pull request.
- A device without a hub connection, a hub out of reach, a refusal or an answer outside the contract: None while this
  device has never been told that the records decide for the repository - the comments decide, as before, so a hub
  that is not reached changes nothing while the switch is off; once the hub answered `records` true for the repository
  (`DECIDING`, kept for the life of the process), `Records` with `unread`, so no report counts and the gate holds
  (fail closed, visibly). A report comment is never posted while the records decide, so the comments the gate reads
  instead hold no report of a new head either.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import datetime
from typing import Any
from urllib.parse import quote

from agent_cli import local_ci_gate
from agent_runner.operations import record_kinds
from agent_runner.sync.http import HubRefusal, HubTransportError
from agent_runner.sync.runtime import runtime

KIND = "local_ci"
"""The kind of record whose flag `limits.local_ci_decides` opens the read (`record_kinds.held`)."""
TARGET = "/v1/device/core-local-ci/{owner}/{name}/{number}?head={head}"
REASONS = frozenset({"switch", "not_core"})
"""The reasons of `records` false (`contracts/api/device-core-local-ci.response.json`)."""
SHA_RE = re.compile(r"^([0-9a-f]{40}|[0-9a-f]{64})$")
TIME_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{3}Z$")
JOB_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
RESULTS = frozenset({"pass", "fail", "error", "timeout", "not_applicable"})
OMITTED = frozenset({"markdown", "readme", "guard_docs"})
UNREACHABLE = "the hub could not be reached for the local CI records of the head"
REFUSED = "the hub refused the read of the local CI records of the head ({code})"
BROKEN = "the hub answered the read of the local CI records of the head outside its contract"
NO_HUB = "the device has no connection to the hub for the local CI records of the head"
DECIDING: set[str] = set()
"""The repositories (lower case) for which the hub answered that the records decide (module docstring)."""


def _job(value: object) -> local_ci_gate.Job | None:
    """One job of a record, or None outside the contract."""
    if not isinstance(value, Mapping) or set(value) != {"id", "result", "exit_code", "duration_ms", "timeout_ms"}:
        return None
    ident, result = value["id"], value["result"]
    exit_code, duration, timeout = value["exit_code"], value["duration_ms"], value["timeout_ms"]
    if not isinstance(ident, str) or not JOB_RE.fullmatch(ident) or result not in RESULTS:
        return None
    if type(exit_code) is not int or type(duration) is not int or type(timeout) is not int:
        return None
    if duration < 0 or timeout < 0:
        return None
    return local_ci_gate.Job(ident, str(result), exit_code, duration, timeout)


def _record(value: object) -> local_ci_gate.Record | None:
    """One record of the answer, or None outside the contract."""
    if not isinstance(value, Mapping) or set(value) != {"ran_at", "base_sha", "private", "omitted", "jobs"}:
        return None
    ran_at, base, private, omitted, jobs = (value[key] for key in ("ran_at", "base_sha", "private", "omitted", "jobs"))
    if not isinstance(ran_at, str) or not TIME_RE.fullmatch(ran_at) or not isinstance(base, str):
        return None
    if not SHA_RE.fullmatch(base) or type(private) is not bool or (omitted is not None and omitted not in OMITTED):
        return None
    found = [_job(job) for job in jobs] if isinstance(jobs, list) else [None]
    if any(job is None for job in found):
        return None
    when = datetime.fromisoformat(ran_at)
    return local_ci_gate.Record(when, base, private, omitted, tuple(job for job in found if job is not None))


def _comments(answer: object) -> bool:
    """The answer is `records` false with a reason of the contract: the comments decide."""
    if not isinstance(answer, Mapping) or set(answer) != {"records", "reason"}:
        return False
    return answer["records"] is False and answer["reason"] in REASONS


def _parsed(answer: object, head: str) -> local_ci_gate.Records | None:
    """The answer `records` true as `Records`, None outside the contract."""
    if not isinstance(answer, Mapping):
        return None
    pull, runs = answer.get("pull"), answer.get("local_ci")
    if answer.get("records") is not True or answer.get("head_sha") != head or not isinstance(runs, list):
        return None
    if pull is not None and not (isinstance(pull, Mapping) and type(pull.get("number")) is int):
        return None
    found = [_record(run) for run in runs]
    if any(record is None for record in found):
        return None
    return local_ci_gate.Records(records=tuple(record for record in found if record is not None))


def _unread(repo: str, why: str) -> local_ci_gate.Records | None:
    """A read that failed (module docstring): None while the records never decided for `repo` here."""
    return local_ci_gate.Records(unread=why) if repo.lower() in DECIDING else None


async def read(context: Any, repo: str, number: int, head: str) -> local_ci_gate.Records | None:
    """The hub's local CI records of `head` of the pull request `number` of `repo` (module docstring); None when the
    comments decide; never raises."""
    if not record_kinds.held(KIND):
        DECIDING.clear()
        return None
    sync = runtime(context) if getattr(context, "identity", None) is not None else None
    owner, _, name = repo.partition("/")
    if sync is None:
        return _unread(repo, NO_HUB)
    if not owner or not name or not SHA_RE.fullmatch(head):
        return _unread(repo, BROKEN)
    target = TARGET.format(owner=quote(owner), name=quote(name), number=number, head=head)
    return await _fetch(sync, repo, target, head)


async def _fetch(sync: Any, repo: str, target: str, head: str) -> local_ci_gate.Records | None:
    """The records of `read` from the hub at `target`: None while the hub says the comments decide, an unread answer for
    a refusal, an unreachable hub or a broken answer; it keeps whether the records decide for `repo` (`DECIDING`)."""
    try:
        answer = await sync.client.request("GET", target)
    except (HubTransportError, HubRefusal) as error:
        return _unread(repo, REFUSED.format(code=error.code) if isinstance(error, HubRefusal) else UNREACHABLE)
    if _comments(answer):
        DECIDING.discard(repo.lower())
        return None
    found = _parsed(answer, head)
    if found is None:
        return _unread(repo, BROKEN)
    DECIDING.add(repo.lower())
    return found
