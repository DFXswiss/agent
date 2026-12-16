"""The platform's CI checks of a task for `get_task` with `ci` (03-api.md section 8.1; ADR-080 clarification of
2026-12-16).

A session reads why a platform check of its task's pull requests failed - the same facts a person reads on the task's
tab CI: per run (one head as the CI controller followed it) each check's latest state, reason, exit code, duration,
test counts, job, log reference and, for a red check, the masked failure tail its `ci.check` event carries. Who may
read the task (`common.known_task`, ADR-089) reads its CI; the hub gives the events only to a device of the task's
workgroup (`GET /v1/device/tasks/{task}/ci`, `agent_hub.device.ci`), and this device opens them itself.

- `checks(call, scope, task_id, wg_id, check_id)`: the task's newest `ci.check` events from the hub, page by page
  newest first (`PAGE` events a page), each verified like a pulled event (`refetch.verified`: scope, header, log, the
  author's right) and opened with the workgroup key (`projection.open_body`); an event that does not verify or open,
  or whose body does not have the contract's form (`body_of`), is left out and counted (`unverified`). Without
  `check_id` the first page decides: its newest `RUNS_MAX` runs, newest first. With `check_id` (`ck-<12 hex>`, the log
  reference of a `ci.job` audit row) the pages are read until that check's run is found, at most `PAGES_MAX`; the
  answer is that run with that check alone, or no run.
- A run lists each check once, its newest event (by scope position) in the order the checks were first reported, at
  most `CHECKS_MAX` (the limit of `.agent/ci.json`); a body of another head than the run's first one is left out (a
  run is one head), as the web does (`web/src/core/ci/checks.ts`). `state` of a run is `failed` as soon as one check
  is red, `passed` when every check passed, else `running`.
- A hub that cannot be reached, or answers out of contract, refuses the read `unavailable`; a hub of an older version
  without the route (`404`) as well, never an empty list that would read as "no CI".
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any
from urllib.parse import quote, urlencode

from agent_runner.inbox.pull import parse_page
from agent_runner.orgs.book import book_for
from agent_runner.queries import common, projection, refetch
from agent_runner.queries.device_api import HUB_INVALID, HUB_UNAVAILABLE
from agent_runner.queries.rights import ReadScope
from agent_runner.reconcile.wire import ResponseInvalid
from agent_runner.sync.http import HubRefusal, HubTransportError
from agent_runner.sync.runtime import runtime

KIND = "ci.check"
PAGE = 50
PAGES_MAX = 10
RUNS_MAX = 5
CHECKS_MAX = 20
CHECK_ID_RE = re.compile(r"^ck-[0-9a-f]{12}$")
STATES = frozenset({"held", "queued", "running", "passed", "failed", "timed_out", "cancelled", "error", "superseded"})
OPEN = frozenset({"held", "queued", "running"})
FIELDS = (
    "check",
    "state",
    "reason",
    "check_id",
    "job_id",
    "queued_at",
    "started_at",
    "ended_at",
    "duration_ms",
    "exit_code",
    "summary",
    "log",
)
HEAD = ("repo", "number", "sha")
TAIL_MAX = 8192
_REPO_RE = re.compile(r"^[A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100}$")
_SHA_RE = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")


def _count(value: object, high: int, low: int = 0) -> bool:
    return type(value) is int and low <= value <= high


def body_of(body: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """The opened `ci.check` body when it has the contract's form in the fields this read passes on
    (`events/objects.json#/$defs/body_ci_check`; `tail` absent from an event of an older runner), else None."""
    if body is None or any(name not in body for name in (*HEAD, *FIELDS)):
        return None
    tail = body.get("tail")
    valid = (
        isinstance(body["repo"], str)
        and _REPO_RE.fullmatch(body["repo"]) is not None
        and _count(body["number"], 2**31 - 1, 1)
        and isinstance(body["sha"], str)
        and _SHA_RE.fullmatch(body["sha"]) is not None
        and isinstance(body["check"], str)
        and _NAME_RE.fullmatch(body["check"]) is not None
        and body["state"] in STATES
        and (
            body["check_id"] is None or (isinstance(body["check_id"], str) and CHECK_ID_RE.fullmatch(body["check_id"]))
        )
        and (body["exit_code"] is None or _count(body["exit_code"], 255))
        and (tail is None or (isinstance(tail, str) and 0 < len(tail) <= TAIL_MAX))
    )
    if not valid:
        return None
    return {**{name: body[name] for name in (*HEAD, *FIELDS)}, "tail": tail}


def _run_state(checks: list[dict[str, Any]]) -> str:
    if any(check["state"] not in OPEN and check["state"] != "passed" for check in checks):
        return "failed"
    return "passed" if checks and all(check["state"] == "passed" for check in checks) else "running"


async def _page(context: Any, task_id: str, before: int | None) -> tuple[list[Any], int | None]:
    sync = runtime(context)
    if sync is None:
        raise HUB_UNAVAILABLE
    query = {"limit": str(PAGE)} | ({} if before is None else {"before": str(before)})
    try:
        answer = await sync.client.request("GET", f"/v1/device/tasks/{quote(task_id)}/ci?{urlencode(query)}")
        items, _more = parse_page(answer)
        following = answer.get("next_before")
        if following is not None and (type(following) is not int or following < 1):
            raise ResponseInvalid("next_before")
    except (HubRefusal, HubTransportError, ResponseInvalid) as failed:
        context.log.write(f"runner.queries ci_failed task={task_id} error={type(failed).__name__}\n")
        context.log.flush()
        raise (HUB_INVALID if isinstance(failed, ResponseInvalid) else HUB_UNAVAILABLE) from None
    return items, following


def _runs(found: list[tuple[int, str, dict[str, Any]]]) -> list[dict[str, Any]]:
    """The runs of the opened events `(scope position, run, body)`, newest first (module docstring)."""
    runs: dict[str, dict[str, Any]] = {}
    for seq, run, body in sorted(found, key=lambda row: row[0]):
        known = runs.get(run)
        if known is None:
            known = runs[run] = {"head": body, "newest": seq, "checks": {}}
        if tuple(body[name] for name in HEAD) != tuple(known["head"][name] for name in HEAD):
            continue  # a run is one head
        if body["check"] in known["checks"] or len(known["checks"]) < CHECKS_MAX:
            known["checks"][body["check"]] = {name: value for name, value in body.items() if name not in HEAD}
            known["newest"] = seq
    ordered = sorted(runs.items(), key=lambda item: item[1]["newest"], reverse=True)
    return [
        {
            "run": run,
            **{name: value["head"][name] for name in HEAD},
            "queued_at": value["head"]["queued_at"],
            "state": _run_state(list(value["checks"].values())),
            "checks": list(value["checks"].values()),
        }
        for run, value in ordered
    ]


async def checks(call: Any, scope: ReadScope, task_id: str, wg_id: str, check_id: str | None) -> dict[str, Any]:
    """The `ci` of `get_task` (module docstring)."""
    book = book_for(call.context)
    found: list[tuple[int, str, dict[str, Any]]] = []
    unverified = 0
    before: int | None = None
    for _ in range(1 if check_id is None else PAGES_MAX):
        items, before = await _page(call.context, task_id, before)
        kept = [
            stored
            for item in items
            if (
                stored := refetch.verified(
                    book, item, org_id=scope.org_id, scope_id=wg_id, task_id=task_id, kinds=(KIND,)
                )
            )
            is not None
            and stored.ref is not None
        ]
        unverified += len(items) - len(kept)
        async with common.store(call.context) as (conn, key):
            for stored in kept:
                body = body_of(await projection.open_body(conn, key, stored))
                if body is None:
                    unverified += 1
                    continue
                found.append((stored.scope_seq, str(stored.ref), body))
        if check_id is not None and any(body["check_id"] == check_id for _seq, _run, body in found):
            break
        if before is None:
            break
    if check_id is not None:  # that check alone, also an earlier attempt of a check that ran again in its run
        found = [row for row in found if row[2]["check_id"] == check_id]
    return {"runs": _runs(found)[:RUNS_MAX], "unverified": unverified}
