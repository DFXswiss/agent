"""`task ci` of the agent tool (ADR-691; ADR-080 clarification of 2026-12-16; twin of `web/src/core/ci/checks.ts`).

The platform's own CI checks of a task's pull requests as the task's tab CI shows them, for a person's agent and the
orchestrator: per run (one head as the CI controller followed it) each check's newest state, reason, exit code,
duration, test counts, job and check ID (`check_id`, the log reference of a `ci.job` audit row) and, for a red check,
the masked failure tail of its `ci.check` event (`--log`, or `--job`). The hub stores no full log (ADR-080 addendum of
2026-12-12): the tail is the last 8 KiB of the output of the check's one step, kept by the owner's decision of
2026-12-16; `log` names the size of the whole output, which went with the check's VM.

- Who may read the task reads its CI: the events are the task's `ci.check` events of its workgroup scope, read through
  the same route as the chat (`GET /v1/scopes/{wg}/events` with `kinds=ci.check&task=`), opened with the user's keys
  and verified (`eventio.open_item`); one that does not verify is left out and counted (`unverified`), one whose key
  the user does not hold is counted as `locked`.
- `--limit` (default `LIMIT`) events are read from the newest (`reader.newest_events`), `next_before` names the older
  ones (`--before`). The newest runs come first, each check once in the order it was first reported, at most
  `CHECKS_MAX`; a body of another head than the run's first one is left out (a run is one head).
- `--job` names a check (`ck-<12 hex>`) or its job (`j-<12 hex>`): the pages are read until it is found, at most
  `JOB_PAGES` pages; the answer is that check alone with its tail, or no run.
- `--run` reads exactly the events of that run (`ref=` of the same route), however many newer ones the task has, at most
  `JOB_PAGES` pages; with `--job` the check is looked for in that run alone.
"""

from __future__ import annotations

import re
from typing import Any, cast

from agent_platform.account import Account
from agent_platform.errors import PlatformError
from agent_platform.eventio import open_item
from agent_platform.orgs import find_org
from agent_platform.reader import newest_events
from agent_platform.tasks import task_answer
from agent_platform.weblinks import task_url
from agent_runner.crypto.ids import is_uuid7
from agent_runner.crypto.log.state import WG

KIND = "ci.check"
LIMIT = 100
LIMIT_MAX = 1000
JOB_PAGES = 10
CHECKS_MAX = 20
CHECK_ID = re.compile(r"ck-[0-9a-f]{12}")
JOB_ID = re.compile(r"j-[0-9a-f]{12}")
HEAD = ("repo", "number", "sha")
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
OPEN = ("held", "queued", "running")


def _valid(body: object) -> bool:
    """A `ci.check` body with the fields this command shows (the hub never decrypts: the reader checks)."""
    if not isinstance(body, dict) or any(name not in body for name in (*HEAD, *FIELDS)):
        return False
    tail = body.get("tail")
    return (
        isinstance(body["repo"], str)
        and type(body["number"]) is int
        and isinstance(body["sha"], str)
        and isinstance(body["check"], str)
        and isinstance(body["state"], str)
        and (tail is None or isinstance(tail, str))
    )


def run_state(checks: list[dict[str, Any]]) -> str:
    """`failed` as soon as one check is red, `passed` when every check passed, else `running` (as the tab CI)."""
    if any(check["state"] not in OPEN and check["state"] != "passed" for check in checks):
        return "failed"
    return "passed" if checks and all(check["state"] == "passed" for check in checks) else "running"


def runs_of(events: list[dict[str, Any]], *, log: bool) -> list[dict[str, Any]]:
    """The runs of the opened events (ascending by scope position), newest first (module docstring); `tail` only with
    `log`."""
    runs: dict[str, dict[str, Any]] = {}
    for event in events:
        body, run = event["body"], str(event["ref"])
        known = runs.get(run)
        if known is None:
            known = runs[run] = {"head": body, "newest": event["seq"], "checks": {}}
        if tuple(body[name] for name in HEAD) != tuple(known["head"][name] for name in HEAD):
            continue
        if body["check"] in known["checks"] or len(known["checks"]) < CHECKS_MAX:
            shown = {name: body[name] for name in FIELDS}
            if log:
                shown["tail"] = body.get("tail")
            known["checks"][body["check"]] = shown
            known["newest"] = event["seq"]
    ordered = sorted(runs.items(), key=lambda item: item[1]["newest"], reverse=True)
    return [
        {
            "run": run,
            **{name: found["head"][name] for name in HEAD},
            "queued_at": found["head"].get("queued_at"),
            "state": run_state(list(found["checks"].values())),
            "checks": list(found["checks"].values()),
        }
        for run, found in ordered
    ]


def _opened(
    account: Account, org: str, wg: str, task: str, items: list[Any], *, run: str | None
) -> tuple[list[dict[str, Any]], int, int]:
    """The task's verified `ci.check` events with a valid body, and the numbers left out and locked.
    With `run` only that run's: the signed `ref` decides, never the hub's filter alone."""
    ring = account.keys(org)
    found: list[dict[str, Any]] = []
    left, locked = 0, 0
    for item in items:
        opened = open_item(account, org, (WG, wg), item, ring=ring)
        if (
            opened is None
            or opened["task"] != task
            or opened["kind"] != KIND
            or not is_uuid7(str(opened["ref"]))
            or (run is not None and opened["ref"] != run)
        ):
            left += 1
        elif opened.get("locked"):
            locked += 1
        elif not _valid(opened["body"]):
            left += 1
        else:
            found.append(opened)
    return found, left, locked


def _matches(job: str, body: dict[str, Any]) -> bool:
    return job in (body.get("check_id"), body.get("job_id"))


def task_ci(
    account: Account,
    task: str,
    *,
    job: str | None = None,
    run: str | None = None,
    log: bool = False,
    limit: int | None = None,
    before: int | None = None,
) -> dict[str, Any]:
    """`task ci` (module docstring)."""
    count = LIMIT if limit is None else limit
    if not 1 <= count <= LIMIT_MAX or (before is not None and before < 1):
        raise PlatformError("invalid_argument")
    if job is not None and CHECK_ID.fullmatch(job) is None and JOB_ID.fullmatch(job) is None:
        raise PlatformError("invalid_argument", reason="job_invalid")
    if run is not None and not is_uuid7(run):
        raise PlatformError("invalid_argument", reason="run_invalid")
    row = cast(dict[str, Any], task_answer(account, task)["task"])
    wg = str(row["wg_id"])
    org = find_org(account, wg)
    events: list[dict[str, Any]] = []
    left = locked = 0
    cursor = before
    query = {"kinds": KIND, "task": task} | ({} if run is None else {"ref": run})
    for _ in range(1 if job is None and run is None else JOB_PAGES):
        tail = newest_events(account, wg, query, count, cursor)
        found, more_left, more_locked = _opened(account, org, wg, task, tail.items, run=run)
        events = found + events
        left, locked, cursor = left + more_left, locked + more_locked, tail.next_before
        if cursor is None or (job is not None and any(_matches(job, event["body"]) for event in events)):
            break
    if job is not None:
        events = [event for event in events if _matches(job, event["body"])]
    runs = runs_of(events, log=log or job is not None)
    page = task_url(account, org, task)
    return {
        "task_id": task,
        "url": None if page is None else f"{page}?tab=ci",
        "runs": runs,
        "next_before": cursor,
        "unverified": left,
        "locked": locked,
    }
