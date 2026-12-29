"""`task ci-log`: the full log of a platform CI check, page by page (ADR-889, amendment of 2026-12-29).

The hub stores no log; the device that ran the check keeps its masked output (the last 16 MiB, for 14 days) and seals a
page for the reader, which the hub only hands on (`GET /v1/workgroups/{wg}/ci-logs/{job}`, `agent_hub.cilogs`).

- `--job` is the check (`ck-<12 hex>`, looked up in the task's `ci.check` events as `task ci --job` does) or its job
  (`j-<12 hex>`). Who may read the task reads the log: the signed header of a page names the check's task, and a page of
  another task is refused (`agent_runner.ci.logpage`).
- `--offset` is the byte to begin at (`next_offset` of the page before); `--all` reads every page from there to the end.
- The answer waits up to `WAIT_S` for the device. `state` is `ready`, `not_kept` (no device keeps this log: it is
  too old, the check wrote nothing, its task was wiped) or `no_answer` (a device that may keep it is offline).
"""

from __future__ import annotations

import time
from typing import Any, cast
from urllib.parse import urlencode

from agent_platform import taskci
from agent_platform.account import Account, unverified
from agent_platform.commands import Context, Tree
from agent_platform.errors import PlatformError
from agent_platform.hub import segment
from agent_platform.orgs import find_org
from agent_platform.reader import excluded
from agent_platform.tasks import task_answer
from agent_runner.ci import logpage

STATES = frozenset({"asked", "ready", "not_kept", "no_answer"})
WAIT_S = 70.0
STEP_S = 1.0
WORDS = "ci log volltext ganzes protokoll ausgabe full whole complete output lines page seiten check rot failed"


def _job(account: Account, task: str, job: str) -> str:
    """The job of the check named by `--job` (module docstring)."""
    if taskci.JOB_ID.fullmatch(job) is not None:
        return job
    if taskci.CHECK_ID.fullmatch(job) is None:
        raise PlatformError("invalid_argument", reason="job_invalid")
    runs = taskci.task_ci(account, task, job=job)["runs"]
    found = [check["job_id"] for run in runs for check in run["checks"] if check["check_id"] == job]
    if not found or found[0] is None:
        raise PlatformError("invalid_argument", reason="job_unknown")
    return str(found[0])


def _page(account: Account, org: str, wg: str, task: str, job: str, *, offset: int) -> dict[str, Any]:
    """One page, or `{state}` without one (module docstring)."""
    target = f"/v1/workgroups/{segment(wg)}/ci-logs/{segment(job)}?{urlencode({'offset': offset})}"
    until = time.monotonic() + WAIT_S
    while True:
        answer = account.call("GET", target)
        state = answer.get("state")
        if state not in STATES:
            raise unverified("response_invalid")
        if state != "asked" or time.monotonic() >= until:
            break
        time.sleep(STEP_S)
    if state != "ready":
        return {"state": "no_answer" if state == "asked" else state}
    sealed = answer.get("sealed")
    try:
        header = logpage.header_of(sealed, org=org, wg=wg, task=task, read=str(answer.get("id")))
        log = account.org_log(org)
        if cast(int, header["lh"]) > log.head.seq:  # signed after the log this computer holds: read the log again
            account.forget(org)
            log = account.org_log(org)
        key = account.keys(org).get(("wg", wg, cast(int, header["epoch"])))
        body = logpage.open_page(log, key, sealed, header, excluded=excluded(account, log), job=job, offset=offset)
    except logpage.Unverified:
        raise unverified("response_invalid") from None
    return {"state": "ready", **body}


def task_ci_log(account: Account, task: str, *, job: str, offset: int = 0, every: bool = False) -> dict[str, Any]:
    """`task ci-log` (module docstring)."""
    if offset < 0:
        raise PlatformError("invalid_argument", reason="offset")
    wg = str(cast(dict[str, Any], task_answer(account, task)["task"])["wg_id"])
    org, named = find_org(account, wg), _job(account, task, job)
    found = _page(account, org, wg, task, named, offset=offset)
    while every and found["state"] == "ready" and found["next_offset"] is not None:
        more = _page(account, org, wg, task, named, offset=found["next_offset"])
        if more["state"] != "ready":
            break  # the pages read so far, with the offset to go on at
        found = {**found, "next_offset": more["next_offset"], "text": found["text"] + more["text"]}
    return {"task_id": task, "job_id": named, **found}


def _log(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return task_ci_log(account, args.task, job=args.job, offset=args.offset, every=args.all)


def register(tree: Tree) -> None:
    sub = tree.command(
        tree.group("task", "tasks (sealed and opened on this computer)"),
        "ci-log",
        _log,
        "the full log of one platform CI check, page by page, from the device that ran it (masked; its last 16 MiB)",
        example="agent-platform task ci-log --task <task_id> --job <check_id>",
        words=WORDS,
        then="agent-platform task ci-log --task <task_id> --job <check_id> --offset <next_offset>",
    )
    sub.add_argument("--task", required=True)
    sub.add_argument("--job", required=True, help="the check (ck-<12 hex>) or its job (j-<12 hex>), of `task ci`")
    sub.add_argument("--offset", type=int, default=0, help="the byte to begin at (next_offset of the page before)")
    sub.add_argument("--all", action="store_true", help="every page from the offset to the end of the log")
