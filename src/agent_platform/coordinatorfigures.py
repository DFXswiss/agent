"""The figures of the pull request process of named tasks, with the working mode `coordinator` or without it
(docs/platform/coordinator-figures.md): `wg coordinator-figures --wg <wg> --task <task> ... --since <time>
[--until <time>] [--compare]`.

The tool reads only the hub's own answer (`POST /v1/workgroups/{wg}/coordinator-figures`, members of the workgroup). The
hub computes it in the background; the tool asks the same question again until it is there, at most `WAIT_S`. A question
still `computing` then is answered as such: the same command with the `until` of that answer shows the result later.

The answer names the period, when the figures were computed, the figures of all tasks together, those per task, the
single findings and the hub's load. With `--compare`, `compare` holds each figure of the tasks with the mode beside the
same figure of those without it, null for a side without a task.
"""

from __future__ import annotations

import argparse
import time
from collections.abc import Callable
from typing import Any

from agent_platform.account import Account, unverified
from agent_platform.commands import Context, Tree
from agent_platform.errors import PlatformError
from agent_platform.hub import segment
from agent_platform.optimize import iso, now, parse_time
from agent_runner.crypto.ids import is_uuid7

KEYS = frozenset({"state", "asked_at", "computed_at", "figures"})
FIGURES = frozenset({"tasks", "all", "mode", "no_mode", "items", "items_left_out", "hub"})
TASKS = 50
"""The tasks of one question."""
WAIT_S = 120
POLL_S = 2.0
SLEEP: Callable[[float], None] = time.sleep
CLOCK: Callable[[], float] = time.monotonic
"""The wait and the clock (tests replace them)."""


def _answer(answer: object) -> dict[str, Any]:
    """The hub's answer in the form the tool reads, else `response_invalid`."""
    if not isinstance(answer, dict) or set(answer) != KEYS:
        raise unverified("response_invalid")
    figures = answer["figures"]
    known = isinstance(figures, dict) and set(figures) == FIGURES
    if answer["state"] not in {"computing", "failed"} and not (answer["state"] == "computed" and known):
        raise unverified("response_invalid")
    return answer


def compared(figures: dict[str, Any]) -> dict[str, Any]:
    """Each figure with the mode beside the one without it."""
    sides = {side: None if figures[side] is None else figures[side]["figures"] for side in ("mode", "no_mode")}
    return {
        name: {side: None if found is None else found[name] for side, found in sides.items()}
        for name in figures["all"]["figures"]
    }


def coordinator_figures(
    account: Account, wg: str, tasks: list[str], period: tuple[str, str], *, compare: bool
) -> dict[str, Any]:
    """The figures of `tasks` in `period` (module docstring)."""
    if not is_uuid7(wg):
        raise PlatformError("invalid_argument", reason="wg")
    if not 1 <= len(tasks) <= TASKS or not all(is_uuid7(task) for task in tasks):
        raise PlatformError("invalid_argument", reason="task")
    question = {"tasks": tasks, "since": period[0], "until": period[1]}
    target = f"/v1/workgroups/{segment(wg)}/coordinator-figures"
    ends = CLOCK() + WAIT_S
    answer = _answer(account.call("POST", target, question))
    while answer["state"] == "computing" and CLOCK() < ends:
        SLEEP(POLL_S)
        answer = _answer(account.call("POST", target, question))
    shown = {"wg_id": wg, "since": period[0], "until": period[1], "state": answer["state"]}
    if answer["state"] != "computed":
        return shown
    figures = answer["figures"]
    return {
        **shown,
        "computed_at": answer["computed_at"],
        **({"compare": compared(figures)} if compare else {}),
        **{name: figures[name] for name in ("all", "tasks", "items", "items_left_out", "hub")},
    }


def _wg(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    since, until = parse_time(args.since), now() if args.until is None else parse_time(args.until)
    if not since < until:
        raise PlatformError("invalid_argument", reason="period_invalid")
    return coordinator_figures(account, args.wg, args.task, (iso(since), iso(until)), compare=args.compare)


def register(tree: Tree) -> None:
    group = tree.group("wg", "workgroups")
    sub = tree.command(
        group,
        "coordinator-figures",
        _wg,
        "how the pull requests of named tasks went, with the working mode coordinator or without it: times, waits"
        " without a reason, lost, doubled and skipped steps, jobs, prompts, the hub's load",
        example="agent-platform wg coordinator-figures --wg <wg_id> --task <task_id> --since <time> --compare",
        words="kennzahlen zahlen auswertung vergleich versuch wartezeiten koordinator modus figures metrics compare"
        " trial waits coordinator mode",
        then="agent-platform pr list --wg <wg_id>",
    )
    sub.add_argument("--wg", required=True)
    sub.add_argument("--task", action="append", required=True, help="a task of the workgroup; once per task")
    sub.add_argument("--since", required=True, help="the start, ISO-8601 with a time zone")
    sub.add_argument("--until", help="the end, ISO-8601 with a time zone (default now)")
    sub.add_argument("--compare", action="store_true", help="the tasks with the mode beside those without it")
    sub.add_argument("--json", action="store_true", help="accepted; the answer is always one JSON object")
