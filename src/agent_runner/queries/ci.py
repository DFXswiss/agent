"""The platform's CI checks of a task for `get_task` with `ci` (03-api.md section 8.1; ADR-080 clarification of
2026-12-16).

A session reads why a platform check of its task's pull requests failed - the same facts a person reads on the task's
tab CI: each state of each check, with reason, exit code, duration, test counts, job, log reference (`check_id`) and,
for a red check, the masked failure tail its `ci.check` event carries. Who may read the task (`common.known_task`,
ADR-089) reads its CI; the hub gives the events only to a device of the task's workgroup
(`GET /v1/device/tasks/{task}/ci`, `agent_hub.device.ci`), and this device opens them itself.

The device decides nothing here (KONZEPT E-76): it verifies and opens what the hub answers and passes it on in the
hub's order, newest first, one event per entry with its run (`ref`) and scope position. It groups nothing, ranks
nothing and derives no state of a run; the reader does that, as the tab CI does in the browser.

- `checks(call, scope, task_id, wg_id, check_id, run, before)`: one page of the task's newest `ci.check` events below
  `before` (`PAGE` a page), each verified like a pulled event (`refetch.verified`: scope, header, log, the author's
  right) and opened with the workgroup key (`projection.open_body`); an event that does not verify or open, or whose
  body does not have the contract's form (`body_of`), is left out and counted (`unverified`). `next_before` names the
  older ones. With `check_id` (`ck-<12 hex>`, the log reference of a `ci.job` audit row) only the events of that check
  are passed on, and the pages are read on until one of them is found, at most `PAGES_MAX`. With `run` (the `run` of an
  entry, ADR-889) the hub is asked for that run's events alone, and an event whose signed `ref` is another run is left
  out and counted: the signature decides, never the hub's filter.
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
PAGE = 20
PAGES_MAX = 10
CHECK_ID_RE = re.compile(r"^ck-[0-9a-f]{12}$")
STATES = frozenset({"held", "queued", "running", "passed", "failed", "timed_out", "cancelled", "error", "superseded"})
FIELDS = (
    "repo",
    "number",
    "sha",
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
TAIL_MAX = 8192
_REPO_RE = re.compile(r"^[A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100}$")
_SHA_RE = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")


def _count(value: object, high: int, low: int = 0) -> bool:
    return type(value) is int and low <= value <= high


def body_of(body: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """The opened `ci.check` body when it has the contract's form in the fields this read passes on
    (`events/objects.json#/$defs/body_ci_check`; `tail` absent from an event of an older runner or of a check without
    one: null), else None."""
    if body is None or any(name not in body for name in FIELDS):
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
    return {**{name: body[name] for name in FIELDS}, "tail": tail}


async def _page(context: Any, task_id: str, before: int | None, run: str | None = None) -> tuple[list[Any], int | None]:
    sync = runtime(context)
    if sync is None:
        raise HUB_UNAVAILABLE
    query = {"limit": str(PAGE)} | ({} if before is None else {"before": str(before)})
    query |= {} if run is None else {"ref": run}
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


async def checks(
    call: Any,
    scope: ReadScope,
    task_id: str,
    wg_id: str,
    *,
    check_id: str | None,
    before: int | None,
    run: str | None = None,
) -> dict[str, Any]:
    """The `ci` of `get_task` (module docstring): `{events, next_before, unverified}`."""
    book = book_for(call.context)
    found: list[dict[str, Any]] = []
    unverified = 0
    for _ in range(1 if check_id is None else PAGES_MAX):
        items, before = await _page(call.context, task_id, before, run)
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
            and (run is None or stored.ref == run)
        ]
        unverified += len(items) - len(kept)
        async with common.store(call.context) as (conn, key):
            for stored in sorted(kept, key=lambda row: row.scope_seq, reverse=True):  # the hub's order, newest first
                body = body_of(await projection.open_body(conn, key, stored))
                if body is None:
                    unverified += 1
                elif check_id is None or body["check_id"] == check_id:
                    found.append({"seq": stored.scope_seq, "run": stored.ref, **body})
        if found or before is None:
            break
    return {"events": found, "next_before": before, "unverified": unverified}
