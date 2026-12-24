"""The local CI records of a head from the hub: the read of the A38 guard's report gate on this device while the records
decide (docs/platform/pull-request-records.md, "The local CI record"; hub side `agent_hub.records.device_local_ci`,
switch `records_decide`).

While the hub's switch `records_decide` is on, the local CI record alone counts for a pull request of a listed
coordinated core repository: the report's comment is not posted. The approval gate, which carries the guard's judgment
(`agent_runner.github.approval_gate`, ADR-871 section 7), then reads the records of the head here and the guard judges
them instead of a comment: in the shape of the author's report comments (`agent_cli.local_ci_gate.as_comments`), judged
by the guard's own selection and report gate. The hub decides which records exist and whether they decide; the device
judges them against the trusted job set as it judges a report (KONZEPT E-76).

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

Outside the contract (`BROKEN`) is every answer whose objects do not have exactly the contract's keys and types, whose
values leave their patterns, closed lists or bounds (at most `MAX_RUNS` records, at most `local_ci_record.MAX_JOBS` jobs
a record, exit codes, durations and time limits of an `integer`, a time that is no date, a digest that is no SHA-256),
that answers another head or another pull request than the asked one, or that names records of a pull request the hub
does not keep; such an answer is never an exception.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import datetime
from typing import Any
from urllib.parse import quote

from agent_cli import local_ci_gate
from agent_runner.github import review_records
from agent_runner.operations import local_ci_record, record_kinds
from agent_runner.sync.http import HubRefusal, HubTransportError
from agent_runner.sync.runtime import runtime

KIND = "local_ci"
"""The kind of record whose flag `limits.local_ci_decides` opens the read (`record_kinds.held`)."""
TARGET = "/v1/device/core-local-ci/{owner}/{name}/{number}?head={head}"
REASONS = frozenset({"switch", "not_core"})
"""The reasons of `records` false (`contracts/api/device-core-local-ci.response.json`)."""
COMMENTS_KEYS = frozenset({"records", "reason"})
RECORDS_KEYS = frozenset({"records", "head_sha", "pull", "local_ci"})
PULL_KEYS = frozenset({"number", "head_sha"})
RUN_KEYS = frozenset({"ran_at", "base_sha", "private", "omitted", "jobs"})
JOB_KEYS = frozenset({"id", "result", "exit_code", "duration_ms", "timeout_ms", "digest"})
"""The exact keys of each object of the answer (the contract's required keys, `additionalProperties` false)."""
MAX_RUNS = 20
"""The most records of an answer (the contract's `maxItems`, `agent_hub.records.device_local_ci.MAX_RUNS`)."""
SHA_RE = re.compile(r"^([0-9a-f]{40}|[0-9a-f]{64})$")
TIME_RE = review_records.TIME_RE
"""The contract's `time` (`contracts/common.json`), its fields in their ranges."""
JOB_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")
RESULTS = frozenset({"pass", "fail", "error", "timeout", "not_applicable"})
OMITTED = frozenset({"markdown", "readme", "guard_docs"})
UNREACHABLE = "the hub could not be reached for the local CI records of the head"
REFUSED = "the hub refused the read of the local CI records of the head ({code})"
BROKEN = "the hub answered the read of the local CI records of the head outside its contract"
NO_HUB = "the device has no connection to the hub for the local CI records of the head"
DECIDING: set[str] = set()
"""The repositories (lower case) for which the hub answered that the records decide (module docstring)."""


def _exactly(value: object, keys: frozenset[str]) -> Mapping[str, Any] | None:
    """`value` when it is an object with exactly the keys `keys`, else None."""
    return value if isinstance(value, Mapping) and set(value) == keys else None


def _whole(value: object, least: int, most: int) -> int | None:
    """`value` when it is an integer (not a boolean) from `least` to `most`, else None."""
    return value if type(value) is int and least <= value <= most else None


def _named(value: object, names: frozenset[str]) -> str | None:
    """`value` when it is a string of `names`, else None (never a membership test of a value that is no string)."""
    return value if isinstance(value, str) and value in names else None


def _job(value: object) -> local_ci_gate.Job | None:
    """One job of a record, or None outside the contract."""
    found = _exactly(value, JOB_KEYS)
    if found is None:
        return None
    ident, result, digest = found["id"], _named(found["result"], RESULTS), found["digest"]
    exit_code = _whole(found["exit_code"], -local_ci_record.EXIT_BOUND, local_ci_record.EXIT_BOUND - 1)
    duration = _whole(found["duration_ms"], 0, local_ci_record.MILLIS_MAX)
    timeout = _whole(found["timeout_ms"], 0, local_ci_record.MILLIS_MAX)
    if not isinstance(ident, str) or not JOB_RE.fullmatch(ident) or result is None:
        return None
    if exit_code is None or duration is None or timeout is None:
        return None
    if not isinstance(digest, str) or not DIGEST_RE.fullmatch(digest):
        return None
    return local_ci_gate.Job(ident, result, exit_code, duration, timeout, digest)


def _when(value: object) -> datetime | None:
    """The time of a record (`ran_at`, the contract's `time`) in UTC, or None outside the contract."""
    if not isinstance(value, str) or not TIME_RE.fullmatch(value):
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:  # a day the month does not have
        return None


def _record(value: object) -> local_ci_gate.Record | None:
    """One record of the answer, or None outside the contract."""
    found = _exactly(value, RUN_KEYS)
    if found is None:
        return None
    when, base, private, omitted, jobs = (found[key] for key in ("ran_at", "base_sha", "private", "omitted", "jobs"))
    ran_at = _when(when)
    if ran_at is None or not isinstance(base, str) or not SHA_RE.fullmatch(base) or type(private) is not bool:
        return None
    if omitted is not None and _named(omitted, OMITTED) is None:
        return None
    if not isinstance(jobs, list) or len(jobs) > local_ci_record.MAX_JOBS:
        return None
    parsed = [_job(job) for job in jobs]
    kept = tuple(job for job in parsed if job is not None)
    if len(kept) != len(parsed):
        return None
    return local_ci_gate.Record(ran_at, base, private, None if omitted is None else str(omitted), kept)


def _comments(answer: object) -> bool:
    """The answer is `records` false with a reason of the contract: the comments decide."""
    found = _exactly(answer, COMMENTS_KEYS)
    return found is not None and found["records"] is False and _named(found["reason"], REASONS) is not None


def _pull(value: object, number: int) -> bool:
    """The answer's pull request is the asked one (`number`) as the contract names it, or null."""
    if value is None:
        return True
    found = _exactly(value, PULL_KEYS)
    if found is None or _whole(found["number"], 1, review_records.NUMBER_MAX) != number:
        return False
    return isinstance(found["head_sha"], str) and SHA_RE.fullmatch(found["head_sha"]) is not None


def _parsed(answer: object, head: str, number: int) -> local_ci_gate.Records | None:
    """The answer `records` true for `head` of the pull request `number` as `Records`, None outside the contract, for
    another head or pull request, or with more than `MAX_RUNS` records; never an exception."""
    found = _exactly(answer, RECORDS_KEYS)
    if found is None or found["records"] is not True or found["head_sha"] != head or not _pull(found["pull"], number):
        return None
    runs = found["local_ci"]
    if not isinstance(runs, list) or len(runs) > MAX_RUNS or (found["pull"] is None and runs):
        return None  # a pull request the hub does not keep has no record
    parsed = [_record(run) for run in runs]
    kept = tuple(record for record in parsed if record is not None)
    return local_ci_gate.Records(records=kept) if len(kept) == len(parsed) else None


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
    if not owner or not name or not SHA_RE.fullmatch(head) or _whole(number, 1, review_records.NUMBER_MAX) is None:
        return _unread(repo, BROKEN)
    target = TARGET.format(owner=quote(owner), name=quote(name), number=number, head=head)
    return await _fetch(sync, repo, target, (number, head))


async def _fetch(sync: Any, repo: str, target: str, asked: tuple[int, str]) -> local_ci_gate.Records | None:
    """The records of `read` from the hub at `target` for `asked` (`(number, head)`): None while the hub says the
    comments decide, an unread answer for a refusal, an unreachable hub or a broken answer; it keeps whether the records
    decide for `repo` (`DECIDING`)."""
    try:
        answer = await sync.client.request("GET", target)
    except (HubTransportError, HubRefusal) as error:
        return _unread(repo, REFUSED.format(code=error.code) if isinstance(error, HubRefusal) else UNREACHABLE)
    if _comments(answer):
        DECIDING.discard(repo.lower())
        return None
    found = _parsed(answer, asked[1], asked[0])
    if found is None:
        return _unread(repo, BROKEN)
    DECIDING.add(repo.lower())
    return found
