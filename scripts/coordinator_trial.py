#!/usr/bin/env python3
"""A repeatable trial of the coordinator (the hub leads pull requests) without production.

It runs the hub's own jobs against a real PostgreSQL (`AGENT_HUB_TEST_POSTGRES`) and a stand-in of GitHub, with many
simulated tasks, sessions and pull requests in virtual time (`tests/platform/trial`), and says pass or fail against
named limits. It is started by hand in a test VM only, after `scripts/coordinator_trial_setup.sh`; no workflow, make
target or list of test runs starts it.

    python scripts/coordinator_trial.py --profile fast --tasks 5 --pulls 10 --seed 1 --out trial.json

The result is one JSON file and a short table. One seed gives one schedule of the actors' events.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]

from tests.platform.trial import disturbances, figures, invariants  # noqa: E402
from tests.platform.trial.actors import Crew, Times  # noqa: E402
from tests.platform.trial.clock import VirtualClock  # noqa: E402
from tests.platform.trial.driver import Driver  # noqa: E402
from tests.platform.trial.github import GitHub, base_tree  # noqa: E402
from tests.platform.trial.process import HubProcess  # noqa: E402

HISTORIES = 6
"""How many histories of pull requests the table shows: first those that broke a limit."""


def author(tree: dict[str, str]) -> str:
    """The author of the simulated pull requests: one the repository's guard counts records of."""
    return str(json.loads(tree[".github/pr-guard.json"])["one_review_authors"][0])


def trial(options: argparse.Namespace) -> dict[str, Any]:
    """One trial and its result."""
    clock = VirtualClock()
    tree = base_tree(ROOT)
    driver = Driver(clock)
    github = GitHub(clock, tree)
    process = HubProcess(clock, github, driver)
    began = time.perf_counter()
    try:
        process.open()
        ready = time.perf_counter()
        crew = Crew(options.seed, driver, github, process, times=Times(), author=author(tree))
        crew.begin(disturbances.plans(options.profile, options.tasks, options.pulls))
        disturbances.begin(options.profile, crew)
        process.start_jobs()
        driver.every(crew.times.sample, "sample", crew.sample, crew.times.sample)
        limit = ready + options.minutes * 60

        def done() -> bool:
            if time.perf_counter() > limit:
                return True
            return all(work.ended is not None for work in crew.planned)

        driver.run(options.hours * 3600, done)
        real = time.perf_counter() - ready
        found = figures.result(driver, process, crew)
        found["cut_by_real_time"] = time.perf_counter() > limit
        broken = invariants.broken(found, crew.planned, crew.repo)
        found |= {
            "seed": options.seed,
            "profile": options.profile,
            "tasks": options.tasks,
            "setup_seconds": round(ready - began, 1),
            "real_seconds": round(real, 1),
            "real_seconds_per_pull": round(real / max(1, len(crew.planned)), 2),
            "verdict": "fail" if broken else "pass",
            "broken": broken,
            "histories": {work.name: work.history for work in crew.planned},
            "open_states": _open(crew, process),
        }
        return found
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


def table(found: dict[str, Any]) -> str:
    """The short text of a result."""
    load = found["load"]
    lines = [
        f"trial profile={found['profile']} seed={found['seed']} tasks={found['tasks']} pulls={found['pulls']}",
        f"verdict: {found['verdict']}   virtual {found['virtual_hours']} h in {found['real_seconds']} s,"
        f" {found['real_seconds_per_pull']} s per pull request, setup {found['setup_seconds']} s,"
        f" cut by real time: {found['cut_by_real_time']}",
        *(f"  {name}: {value}" for name, value in found["minutes"].items()),
        f"  waits (minutes): {found['waits_minutes']}",
        f"  longest unnamed: {found['longest_unnamed_minutes']} min; most in parallel: {found['in_parallel']['most']}",
        f"  jobs: {found['jobs']}; refused: {found['jobs_refused']}; other notices: {found['other_notices']}",
        f"  per pull request: {found['main_turns_per_pull']} turns of the main session,"
        f" {found['sessions_per_pull']} sessions, {load['github_requests_per_pull']} requests to GitHub",
        f"  writes: {found['writes']}",
        f"  routes (ms): {load['routes_ms']}; the first call of each: {load['routes_first_ms']}",
        f"  slowest jobs (ms): {dict(list(load['job_pass_ms'].items())[:6])}",
        f"broken limits: {len(found['broken'])}",
        *(f"  {line[:300]}" for line in found["broken"][:40]),
    ]
    lines += [f"error: {line[-1500:]}" for line in found["errors"][:6]]
    lines += [f"logged {one['count']}x: {one['first'][:300]}" for one in list(found["logged"].values())[:20]]
    named = [name for name in found["histories"] if any(f" {name} " in f" {line} " for line in found["broken"])]
    for name in (named + [name for name in found["histories"] if name not in named])[:HISTORIES]:
        lines.append(f"{name}: " + "; ".join(found["histories"][name][-30:]))
    for name, held in list(found["open_states"].items())[:2]:
        lines.append(f"open {name}: {json.dumps(held, default=str)[:3000]}")
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n", 1)[0])
    parser.add_argument("--profile", choices=sorted(disturbances.PROFILES), default="fast")
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--tasks", type=int, default=5)
    parser.add_argument("--pulls", type=int, default=10, help="pull requests per task")
    parser.add_argument("--hours", type=float, default=24, help="the end in virtual time")
    parser.add_argument("--minutes", type=float, default=60, help="the end in real time")
    parser.add_argument("--out", type=Path, help="the file of the JSON result")
    options = parser.parse_args()
    found = trial(options)
    if options.out is not None:
        options.out.write_text(json.dumps(found, indent=1, default=str) + "\n", encoding="utf-8")
    print(table(found))
    return 0 if found["verdict"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())
