#!/usr/bin/env python3
"""A repeatable trial of the coordinator (the hub leads pull requests) without production.

It runs the hub's own jobs against a real PostgreSQL (`AGENT_HUB_TEST_POSTGRES`) and a stand-in of GitHub, with many
simulated tasks, sessions and pull requests in virtual time (`tests/platform/trial`), and says pass or fail against
named limits. It is started by hand in a test VM only, after `scripts/coordinator_trial_setup.sh`; no workflow, make
target or list of test runs starts it.

    python scripts/coordinator_trial.py --profile fast --tasks 5 --pulls 10 --seed 1 --out trial.json

`--serial` runs one pass after another, so one seed gives exactly one order; otherwise the passes due together run at
once, and one seed gives the same plans and durations. `--shards N` splits the tasks over N processes, each with a hub
and a database of its own: that shows more pull requests in less time, not the load of all of them on one hub.
`--without` lets the sessions lead themselves (`tests/platform/trial/selfled.py`), for the comparison only. `--beside`
says that other trials run on the same machine: the times are shown and not judged, as those of shards never are.
`--until` is the end all trials of one set share; a trial it cuts fails, like one that its own `--minutes` cut.

The result is one JSON file and a table, with `--report` also a text of at most `REPORT_BYTES`.
"""

from __future__ import annotations

import argparse
import json
import math
import multiprocessing
import sys
import time
from collections.abc import Callable
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]

from agent_hub.jobs.runner import job_workers  # noqa: E402
from tests.platform.trial import disturbances, figures, invariants, selfled  # noqa: E402
from tests.platform.trial.actors import Crew, Times, Work  # noqa: E402
from tests.platform.trial.clock import VirtualClock  # noqa: E402
from tests.platform.trial.driver import Driver  # noqa: E402
from tests.platform.trial.github import OUTSIDE, GitHub, base_tree  # noqa: E402
from tests.platform.trial.process import HubProcess  # noqa: E402

OBSERVED = 25 * 60.0
"""The virtual seconds a trial goes on after its last pull request ended, so that a write the hub does once more is
still judged: many passes of the jobs that write to GitHub (at most 60 s apart), one of the slowest job that looks at
pull requests (`prflow.parity`, 900 s), and a delivery that comes late (at most 20 minutes,
`disturbances.LATE_WEBHOOK`)."""
HISTORIES = 6
"""How many histories of pull requests the table shows: first those that broke a limit."""
REPORT_BYTES, REPORT_BYTES_ALL, FEW = 1_900, 3_800, 10
"""The most bytes of the short report of a trial with at most `FEW` effects to show, and of one with more (`report`): so
the reports of all trials of the set `proof` fit into the last 60 KiB of its output."""


def author(tree: dict[str, str]) -> str:
    """The author of the simulated pull requests: one the repository's guard counts records of."""
    return str(json.loads(tree[".github/pr-guard.json"])["one_review_authors"][0])


def watch(
    driver: Driver, seconds: float, cut: Callable[[], bool], ended: Callable[[], bool]
) -> tuple[float, int, bool]:
    """Run the trial, at most `seconds`, until its last pull request `ended`, and for `OBSERVED` more: the virtual
    seconds nobody observed, the events due in them that did not run, and whether the real time `cut` it. A trial that
    was observed to its end was not cut, however late it is by the time its figures are made."""
    driver.run(seconds, lambda: cut() or ended())
    unobserved, pending = driver.observe(OBSERVED, cut) if ended() else (OBSERVED, 0)
    return unobserved, pending, (unobserved > 0 or pending > 0) and cut()


def real_end(options: argparse.Namespace, ready: float) -> float:
    """When the real time cuts a trial that was `ready` then, on the clock of `time.perf_counter`: after `--minutes`, and
    never later than `--until`, however late it began."""
    own: float = ready + options.minutes * 60
    if options.until is None:
        return own
    shared: float = time.perf_counter() + options.until - time.time()
    return min(own, shared)


def trial(options: argparse.Namespace) -> tuple[dict[str, Any], list[Work]]:
    """One trial: its result and its pull requests."""
    clock = VirtualClock()
    tree = base_tree(ROOT)
    driver = Driver(clock, 1 if options.serial else job_workers())
    outside = (OUTSIDE,) if "outside" in disturbances.PROFILES[options.profile] else ()
    github = GitHub(clock, tree, outside)
    process = HubProcess(clock, github, driver, leads=not options.without)
    began = time.perf_counter()
    try:
        process.open()
        ready = time.perf_counter()
        crew = (selfled.SelfLed if options.without else Crew)(
            options.seed, driver, github, process, times=Times(), author=author(tree)
        )
        crew.begin(disturbances.plans(options.profile, options.tasks, options.pulls))
        disturbances.begin(options.profile, crew)
        process.start_jobs()
        driver.every(crew.times.sample, "sample", crew.sample, crew.times.sample)
        limit = real_end(options, ready)

        def cut() -> bool:
            return time.perf_counter() > limit

        def ended() -> bool:
            return bool(crew.planned) and all(work.ended is not None for work in crew.planned)

        unobserved, pending, stopped = watch(driver, options.hours * 3600, cut, ended)
        real = time.perf_counter() - ready
        disturbances.end(crew)
        found = figures.result(driver, process, crew)
        found["unobserved_seconds"], found["unobserved_events"] = unobserved, pending
        found["cut_by_real_time"] = stopped
        broken = invariants.broken(found, crew.planned, crew.repo, beside=options.beside)
        criteria = invariants.criteria(found, crew.planned, crew.repo, beside=options.beside)
        if options.without:
            found["simplified"] += list(selfled.ASSUMED)
        found |= {
            "seed": options.seed,
            "profile": options.profile,
            "scale": figures.scale(options.profile, disturbances.PROFILES[options.profile], options.tasks, 1),
            "times_judged": not options.beside,
            "not_reached": list(disturbances.NOT_REACHED),
            "led_by": "the sessions" if options.without else "the hub",
            "tasks": options.tasks,
            "job_threads": driver.workers,
            "setup_seconds": round(ready - began, 1),
            "real_seconds": round(real, 1),
            "real_seconds_per_pull": round(real / max(1, len(crew.planned)), 2),
            "verdict": "fail" if broken else "pass",
            "broken": broken,
            "criteria": [str(one) for one in criteria],
            "first_cause": invariants.first_cause(found, crew.planned, broken),
            "histories": {work.name: work.history for work in crew.planned},
            "open_states": _open(crew, process),
        }
        return found, crew.planned
    finally:
        process.close()


def _open(crew: Crew, process: HubProcess) -> dict[str, Any]:
    """What the hub holds of the pull requests that did not end, for the search of the cause."""
    found: dict[str, Any] = {}
    for work in crew.planned:
        if not work.open:
            continue
        state = next((one for one in crew.states(work.task) if one.number == work.number), None)
        pull = process.rows("SELECT row_to_json(p) FROM hub.core_pull p WHERE number = %s", work.number)
        facts = process.rows("SELECT row_to_json(f) FROM hub.core_pull_facts f WHERE number = %s", work.number)
        found[work.name] = {
            "hold": process.hold(work.task, work.number),
            "state": None if state is None else state.json(crew.driver.clock()),
            "pull": pull[0][0] if pull else None,
            "facts": facts[0][0] if facts else None,
        }
    return found


def split(options: argparse.Namespace) -> list[argparse.Namespace]:
    """The options of each shard. Shards that run at once share the cores and the database server, so none of their
    times is judged (`--beside`), whatever the machine has: a slow call would say nothing about the hub."""
    size, more = divmod(options.tasks, options.shards)
    sizes = [found for place in range(options.shards) if (found := size + (place < more))]
    beside = options.beside or len(sizes) > 1
    return [
        argparse.Namespace(**{**vars(options), "tasks": tasks, "seed": options.seed + 1000 * place, "beside": beside})
        for place, tasks in enumerate(sizes)
    ]


def shards(options: argparse.Namespace) -> dict[str, Any]:
    """The tasks split over processes; the times and the waits of all pull requests together, the rest per shard."""
    each = split(options)
    with ProcessPoolExecutor(len(each), mp_context=multiprocessing.get_context("spawn")) as pool:
        results = list(pool.map(trial, each))
    works = [work for _found, own in results for work in own]
    parts = [found for found, _own in results]
    real = max(part["real_seconds"] for part in parts)
    return {
        **{name: getattr(options, name) for name in ("seed", "profile", "tasks")},
        "scale": figures.scale(options.profile, disturbances.PROFILES[options.profile], options.tasks, len(parts)),
        "led_by": parts[0]["led_by"],
        "pulls": {"planned": len(works)},
        "minutes": figures.times(works),
        "waits_minutes": figures.waits(works),
        "real_seconds": real,
        "real_seconds_per_pull": round(real / max(1, len(works)), 2),
        "verdict": "fail" if any(part["broken"] for part in parts) else "pass",
        "broken": [f"seed {part['seed']}: {line}" for part in parts for line in part["broken"]],
        "shards": parts,
    }


def table(found: dict[str, Any]) -> str:
    """The short text of a result."""
    if "shards" in found:
        head = (
            f"all shards profile={found['profile']} seed={found['seed']} tasks={found['tasks']} pulls={found['pulls']}"
            f"\nverdict: {found['verdict']}   {found['real_seconds']} s, {found['real_seconds_per_pull']} s per pull"
            f" request\n  scale: {found['scale']}\n  waits (minutes): {found['waits_minutes']}"
        )
        times = "\n".join(f"  {name}: {value}" for name, value in found["minutes"].items())
        return "\n\n".join([*(table(part) for part in found["shards"]), f"{head}\n{times}"])
    load = found["load"]
    lines = [
        f"trial profile={found['profile']} seed={found['seed']} tasks={found['tasks']} pulls={found['pulls']}"
        f" led by {found['led_by']}, {found['job_threads']} job threads",
        f"verdict: {found['verdict']}   virtual {found['virtual_hours']} h in {found['real_seconds']} s,"
        f" {found['real_seconds_per_pull']} s per pull request, setup {found['setup_seconds']} s,"
        f" cut by real time: {found['cut_by_real_time']}, restarts {found['restarts']}"
        f" ({found['deaths_inside_a_pass']} inside a pass)",
        f"  scale: {found['scale']}",
        *(f"  {name}: {value}" for name, value in found["minutes"].items()),
        f"  waits (minutes): {found['waits_minutes']}",
        f"  longest unnamed: {found['longest_unnamed_minutes']} min; longest wait for work the hub names and nobody"
        f" does: {found['longest_named_but_idle_minutes']} min; longest wait for ended checks:"
        f" {found['longest_ended_checks_minutes']} min; in parallel: {found['in_parallel']}",
        f"  effects of the disturbances: {found['effects']}",
        f"  jobs: {found['jobs']}; refused: {found['refused']}; other notices: {found['other_notices']}",
        f"  jobs given again: {found['jobs_given_again'][:12]}",
        f"  per pull request: {found['main_turns_per_pull']} turns of the main session,"
        f" {found['sessions_per_pull']} sessions, {load['github_requests_per_pull']} requests to GitHub",
        f"  writes: {found['writes']}; outside the core repositories: {found['writes_outside'][:6]};"
        f" refused by GitHub once: {found['refused_writes'][:6]}",
        f"  routes (ms{'' if found['times_judged'] else ', beside other trials and not judged'}): {load['routes_ms']}",
        f"  routes not timed, no actor calls them: {', '.join(load['routes_not_timed'])}",
        f"  slowest jobs (ms): {dict(list(load['job_pass_ms'].items())[:6])}; at once: {load['passes_at_once']}",
        f"  longest statements (ms): {load['longest_statements_ms'][:4]}",
        *(f"  {line}" for line in figures.whereabouts(load)),
        *(f"  slow statement (ms): {line}" for line in load["slow_statements_each"][:10]),
        f"  audit lock held (ms): {load['audit_lock_held_ms']}, longest by {load['audit_lock_longest_ms']}",
        f"broken limits: {len(found['broken'])}",
        *(f"  {line[:300]}" for line in found["broken"][:40]),
    ]
    lines += [f"error: {line[-1500:]}" for line in found["errors"][:6]]
    lines += [f"logged {one['count']}x: {one['first'][:300]}" for one in list(found["logged"].values())[:20]]
    named = [name for name in found["histories"] if any(f" {name} " in f" {line} " for line in found["broken"])]
    for name in (named or list(found["histories"])[:1])[:HISTORIES]:
        lines.append(f"{name}: " + "; ".join(found["histories"][name][-30:]))
    for name, held in list(found["open_states"].items())[:2]:
        lines.append(f"open {name}: {json.dumps(held, default=str)[:3000]}")
    return "\n".join(lines)


def report(found: dict[str, Any]) -> str:
    """The proof of one trial in few bytes: the verdict, on a failure the first cause and the broken limits, how often
    each disturbance had its effect, every criterion with its value and its bound, and then, as far as there is room,
    the end of the history of the pull request the first cause or a broken limit names. The whole text has at most
    `REPORT_BYTES`."""
    if "shards" in found:
        return "\n".join(report(part) for part in found["shards"])
    broken, cause = found["broken"], found["first_cause"]
    effects = [f"{effect} {found['effects'].get(effect, 0)}x" for effect in found["expected"]]
    lines = [
        f"verdict: {found['verdict']}; {found['pulls']['published']} of {found['pulls']['planned']} pull requests"
        f" published, {found['virtual_hours']} h virtual in {found['real_seconds']} s"
        f"{', CUT BY REAL TIME' if found['cut_by_real_time'] else ''}"
    ]
    if broken:
        lines += [f"first cause: {str(cause)[:250]}", f"broken lines: {len(broken)}"]
        lines += [f"  {line[:100]}" for line in broken[:2]]
    lines.append(f"disturbances: {'; '.join(effects) or 'none'}")
    lines.append(f"criteria: {'; '.join(one[:120] for one in found['criteria'])}")
    lines += [line[:200] for line in figures.whereabouts(found["load"])]
    named = [name for line in (cause, *broken) for name in found["histories"] if f" {name} " in f" {line} "]
    size = REPORT_BYTES if len(effects) <= FEW else REPORT_BYTES_ALL
    if broken and named:
        room = size - len("\n".join(lines).encode()) - len(named[0]) - 20
        if room > 0:
            lines.append(f"{named[0]} at last: {'; '.join(found['histories'][named[0]])[-room:]}")
    return "\n".join(lines).encode()[:size].decode(errors="ignore")


def size(text: str) -> int:
    """A number of tasks, pull requests or shards: at least one, since a trial of nothing passes and shows nothing."""
    found = int(text)
    if found < 1:
        raise argparse.ArgumentTypeError(f"{text} is not at least 1")
    return found


def span(text: str) -> float:
    """A time a trial may take: more than none, and one that ends."""
    found = float(text)
    if not 0 < found < math.inf:
        raise argparse.ArgumentTypeError(f"{text} is no time above 0")
    return found


def arguments() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n", 1)[0])
    parser.add_argument("--profile", choices=sorted(disturbances.PROFILES), default="fast")
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--tasks", type=size, default=5)
    parser.add_argument("--pulls", type=size, default=10, help="pull requests per task")
    parser.add_argument("--hours", type=span, default=24, help="the end in virtual time")
    parser.add_argument("--minutes", type=span, default=60, help="the end in real time")
    parser.add_argument("--until", type=span, help="the latest end, in seconds since 1970, for trials of one set")
    parser.add_argument("--serial", action="store_true", help="one pass after another")
    parser.add_argument("--shards", type=size, default=1, help="the processes the tasks are split over")
    parser.add_argument("--without", action="store_true", help="the sessions lead themselves, for the comparison")
    parser.add_argument("--beside", action="store_true", help="others run on the machine: show its times, judge none")
    parser.add_argument("--out", type=Path, help="the file of the JSON result")
    parser.add_argument("--report", type=Path, help="the file of the short report")
    return parser


def main() -> int:
    options = arguments().parse_args()
    found = shards(options) if options.shards > 1 else trial(options)[0]
    if options.out is not None:
        options.out.write_text(json.dumps(found, indent=1, default=str) + "\n", encoding="utf-8")
    if options.report is not None:
        options.report.write_text(report(found) + "\n", encoding="utf-8")
    print(table(found))
    return 0 if found["verdict"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())
