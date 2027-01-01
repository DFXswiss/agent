"""The figures of a trial, from what its actors, its driver and the stand-in of GitHub kept."""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from agent_hub.coordinator.machine import ASK
from agent_hub.http import timing
from tests.platform.trial.actors import SIMPLIFIED, Crew, Work
from tests.platform.trial.driver import Driver
from tests.platform.trial.github import GitHub, Write
from tests.platform.trial.invariants import CALL_MS, SHOWN, left, maximum, outside, unexplained
from tests.platform.trial.process import HubProcess
from tests.platform.trial.where import READER, Builds, Judged


def spread(values: Iterable[float], digits: int = 1) -> dict[str, float | int] | None:
    """Count, median, 90th percentile (nearest rank) and maximum; None without a value."""
    found = sorted(values)
    if not found:
        return None

    def rank(share: float) -> float:
        return round(found[max(0, math.ceil(share * len(found)) - 1)], digits)

    return {"count": len(found), "median": rank(0.5), "p90": rank(0.9), "max": round(found[-1], digits)}


def _minutes(values: Iterable[float]) -> dict[str, float | int] | None:
    return spread(value / 60 for value in values)


NO_FIX = ("conflict", "a person")
"""The pushes that repair nothing a review or a check found."""


def _last_fix(work: Work) -> float | None:
    """The last fix before the end; None for a pull request without one."""
    return next((at for at, why, _sha in reversed(work.pushed) if why not in NO_FIX), None)


def times(works: Sequence[Work]) -> dict[str, Any]:
    """The times of the pull requests in minutes."""
    merged = [work for work in works if (work.outcome or "").startswith("merged") and work.ended is not None]
    first = [(work, next((one[0] for one in work.reviewed if one[1] == 1), None)) for work in works]
    begun = [(work, work.started.get(1)) for work in works]
    fixed = [(work, _last_fix(work)) for work in merged]
    return {
        "published_to_review1_begins": _minutes(at - (w.published or 0) for w, at in begun if at is not None),
        "published_to_review1_recorded": _minutes(at - (w.published or 0) for w, at in first if at is not None),
        "last_fix_to_merge": _minutes((w.ended or 0) - at for w, at in fixed if at is not None),
        "published_to_merge": _minutes((w.ended or 0) - (w.published or 0) for w in merged),
    }


def waits(works: Sequence[Work]) -> dict[str, float]:
    """The minutes all pull requests together spent per named reason, the longest first."""
    total: dict[str, float] = {}
    for work in works:
        for reason, seconds in work.waits.items():
            total[reason] = total.get(reason, 0) + seconds
    return {reason: round(total[reason] / 60, 1) for reason in sorted(total, key=lambda one: -total[one])}


def repeated(works: Sequence[Work]) -> list[str]:
    """The jobs sessions got more than once for one head, with why the earlier deliveries came to nothing; one without a
    cause is a doubled step, and so is a question nobody worked on that came again too soon (`actors.Work.give`)."""
    found = []
    for work in works:
        jobs: dict[tuple[str, str | None, str], list[str | None]] = {}
        for one in work.given:
            left = "nobody worked on it" if one.kind == ASK and not one.worked else None
            jobs.setdefault((one.kind, one.reason, one.head), []).append(one.lost or left)
        for (kind, reason, head), lost in jobs.items():
            if len(lost) > 1:
                why = "; ".join(sorted({one or "no cause" for one in lost[:-1]}))
                name = kind if reason is None else f"{kind} ({reason})"
                found.append(f"{work.name} #{work.number}: {name} for {head[:8]} {len(lost)} times: {why}")
    return found


def _again(github: GitHub) -> list[Write]:
    """The writes that changed nothing since what they ask for was there already, or was refused before."""
    return [write for write in github.writes if not write.effect and write.refused is None]


def doubled(github: GitHub) -> list[str]:
    """The doubled writes, each with its time."""
    return [f"{w.at:.0f}s {w.kind} {w.target} {w.detail[:90]}" for w in _again(github)]


def forbidden(github: GitHub) -> list[str]:
    """The runs the hub itself started again though it may not (`GitHub.repeats`), each with its time."""
    return [f"{text} (at {at / 60:.0f}m)" for at, text in github.forbidden]


def refused(github: GitHub) -> list[str]:
    """The writes GitHub refused for a reason of its own, each once: they did nothing twice."""
    return [f"{w.at:.0f}s {w.kind} {w.target}: {w.refused}" for w in github.writes if w.refused is not None]


def untimed(process: HubProcess, timed: Iterable[str]) -> list[str]:
    """The routes for devices and for the working mode no actor of the trial called, so nothing is said of them."""
    found: set[str] = set()
    for route in process.hub.app.router.routes:
        path = str(getattr(route, "path", ""))
        if path.startswith("/v1/device/") or "/modes" in path or "coordinator" in path:
            found |= {f"{method} {path}" for method in getattr(route, "methods", None) or () if method != "HEAD"}
    return sorted(found - set(timed))


KINDS = ("BEGIN", "COMMIT", "RESET")
"""The commands that read and write no row of their own: one of them slow by the hub's timer and fast at the server
waited for its thread."""


def judged(name: str, one: timing.StatementFigures, slow: Sequence[Judged]) -> dict[str, Any]:
    """What `invariants.slow` judges of a statement: `server`, the longest of the `slow` ones of its name at the server,
    and `by_timer`, the longest by the hub's timer among those whose time at the server is unknown. One the trial did
    not see beside the hub's own count is unknown, and so is every one of a name with a lower maximum than `CALL_MS`,
    since only those above that are seen."""
    known = [found.server for found in slow if found.server is not None]
    unknown = [found.ms for found in slow if found.server is None]
    if len(slow) < max(one.over, 1) or maximum(name) < CALL_MS:
        unknown.append(one.largest * 1000)
    return {
        "largest": one.largest * 1000,
        "over": one.over,
        "count": one.count,
        "text": one.shape.text,
        "server": max(known, default=None),
        "server_over": sum(ms > maximum(name) for ms in known),
        "by_timer": max(unknown, default=0.0),
        "unknown": max(0, one.over - len(known)),
    }


def built(builds: Builds) -> dict[str, Any]:
    """The builds of the passes of the reader, and how many its longest pass had."""
    if not builds.passes:
        return {}
    return {
        "builds_per_pass": spread((count for _seconds, count in builds.passes), 0),
        "build_ms": spread(seconds * 1000 for seconds in builds.seconds),
        "longest_pass_builds": max(builds.passes)[1],
    }


def whereabouts(load: Mapping[str, Any]) -> list[str]:
    """Where the time of what was slow went, a line each for the statements, each slow call and the reader."""
    found = []
    if (slow := load.get("slow_statements")) is not None:
        kinds = ", ".join(f"{kind} {slow[kind]}" for kind in KINDS)
        found.append(
            f"longest statements: {slow['by_timer']} over {CALL_MS} ms by the hub's timer ({kinds}),"
            f" {slow['server']} at the server, {slow['unknown']} unknown there"
        )
    for route, taken in load["routes_ms"].items():
        if "db_ms" in taken:
            took = f"{taken['largest']:.1f} ms, {taken['db_ms']:.1f} ms of it in {taken['statements']} statements"
            found.append(f"longest call of {route}: {took}")
    reader = load["job_pass_ms"].get(READER, {})
    if "builds_per_pass" in reader:
        found.append(
            f"longest pass of {READER}: {reader['largest']:.0f} ms with {reader['longest_pass_builds']} builds;"
            f" builds per pass {reader['builds_per_pass']}, ms per build {reader['build_ms']}"
        )
    return found


def load(driver: Driver, process: HubProcess, crew: Crew) -> dict[str, Any]:
    """What the hub's work cost in real time; the calls by the hub's own measurement, each one from the first on. The
    figures are rounded to be read; `largest` is the maximum as it was measured, by which `invariants.slow` judges."""
    jobs: dict[str, dict[str, Any]] = {}
    for name, one in driver.passes.items():
        taken = spread(s * 1000 for s in one.seconds)
        if taken is not None:
            jobs[name] = {**taken, "interval": one.interval * 1000, "failed": one.failed, "woken": one.woken}
            jobs[name]["largest"] = max(one.seconds) * 1000
    if READER in jobs:
        jobs[READER] |= built(process.builds)
    order = sorted(jobs, key=lambda name: -jobs[name]["max"])
    published = max(1, len(crew.works))
    requests = crew.github.requests
    measured = timing.TIMINGS.snapshot()
    statements = measured.statements
    routes: dict[str, dict[str, float]] = {
        f"{one.method} {one.route}": {
            "count": one.count,
            "mean": round(one.seconds * 1000 / max(1, one.count), 1),
            "max": round(one.largest * 1000, 1),
            "largest": one.largest * 1000,
            "over": one.over,
        }
        for one in measured.routes
    }
    for name, call in process.calls.slowest.items():
        if name in routes and routes[name]["largest"] > maximum(name):
            routes[name] |= {"db_ms": call.database * 1000, "statements": call.statements}
    counted: Counter[str] = Counter()
    kinds: Counter[str] = Counter()
    for statement in statements:
        counted[statement.owner] += statement.count
        kinds[statement.shape.text.split(" ", 1)[0]] += statement.over
    for name in order:
        jobs[name]["statements_per_pass"] = round(counted[f"job {name}"] / jobs[name]["count"], 1)
    longest = sorted(statements, key=lambda one: -one.largest)[:8]
    names = {f"{one.owner} {one.shape.digest}": one for one in statements}
    slow = process.slow_statements()
    asked = {
        name: judged(name, one, [found for found in slow if found.name == name])
        for name, one in names.items()
        if one in longest or one.largest * 1000 > maximum(name)
    }
    held = process.audit_lock.seconds
    return {
        "job_pass_ms": {name: jobs[name] for name in order},
        "passes_at_once": driver.most_at_once,
        "longest_statements_ms": [f"{one.largest * 1000:.1f} {one.owner}: {one.shape.text}" for one in longest],
        "audit_lock_held_ms": spread(s * 1000 for taken in held.values() for s in taken),
        "audit_lock_longest_ms": dict(
            sorted(((name, round(max(taken) * 1000, 1)) for name, taken in held.items()), key=lambda one: -one[1])[:8]
        ),
        "routes_ms": routes,
        "routes_not_timed": untimed(process, routes),
        "statements_ms": asked,
        "slowest_statements": process.notes.slow[:10],
        "slow_statements": {
            "by_timer": sum(one.over for one in statements),
            "server": sum(one["server_over"] for one in asked.values()),
            "unknown": sum(one["unknown"] for one in asked.values()),
            **{kind: kinds[kind] for kind in KINDS},
        },
        "slow_statements_each": [str(one) for one in slow],
        "github_requests": sum(requests.values()),
        "github_unchanged": crew.github.unchanged,
        "github_over_budget": crew.github.over_budget,
        "github_requests_per_pull": round(sum(requests.values()) / published, 1),
        "github_requests_by_route": dict(requests.most_common(25)),
    }


def first_breaches(driver: Driver, process: HubProcess, crew: Crew) -> list[tuple[float, str]]:
    """The earliest breach of each kind that has a time of its own, for `invariants.first_cause`."""
    kinds = {
        "refused": left(crew.refusals, crew.explained),
        "logged error": left(process.notes.errors, crew.explained),
        "decision fails": [(at, f"{name}: {error}") for name, (at, error) in crew.failing.items()],
        "doubled write": [(w.at, f"{w.kind} {w.target}") for w in _again(crew.github)],
        "forbidden re-run": crew.github.forbidden,
        "wrong job": crew.wrong_jobs,
        "failed": driver.failed_at,
    }
    return [(at, f"{kind}: {text[:SHOWN]}") for kind, found in kinds.items() if found for at, text in [min(found)]]


def result(driver: Driver, process: HubProcess, crew: Crew) -> dict[str, Any]:
    """Everything a trial measured; the limits are judged by `invariants`."""
    works = crew.planned
    tasks = list(crew.tasks.values())
    count = max(1, len(crew.works))
    return {
        "virtual_hours": round(driver.clock.elapsed() / 3600, 2),
        "events": driver.events,
        "pulls": {
            "planned": len(works),
            "published": len(crew.works),
            "ended": dict(Counter(work.outcome or "open" for work in works)),
        },
        "minutes": times(works),
        "waits_minutes": waits(works),
        "longest_unnamed_minutes": round(max((work.longest_unnamed for work in works), default=0) / 60, 1),
        "longest_named_but_idle_minutes": round(max((work.longest_idle for work in works), default=0) / 60, 1),
        "longest_ended_checks_minutes": round(max((work.longest_missed for work in works), default=0) / 60, 1),
        "in_parallel": {
            "pull_requests_worked_on": max(crew.samples, default=0),
            "of_one_task": max((task.most_active for task in tasks), default=0),
            "reviews": max(crew.reviews, default=0),
            "reviews_of_one_task": max((task.most_reviews for task in tasks), default=0),
        },
        "jobs": dict(sum((work.orders for work in works), Counter())),
        "jobs_given_again": repeated(works),
        "refused": dict(Counter(text for _at, text in crew.refusals)),
        "unexplained": [
            *unexplained("refused", crew.refusals, crew.explained),
            *unexplained("logged error", process.notes.errors, crew.explained),
        ],
        "step_failed": [f"{name}: {error} (at {at / 60:.0f}m)" for name, (at, error) in crew.failing.items()],
        "first_breaches": first_breaches(driver, process, crew),
        "expected": dict(crew.expected),
        "effects": dict(crew.effects),
        "mixed_up": sorted(crew.mixed),
        "network": list(process.network),
        "other_notices": dict(crew.other_notices),
        "main_turns_per_pull": round(sum(task.turns for task in tasks) / count, 2),
        "sessions_per_pull": round(sum(task.helpers + task.sessions for task in tasks) / count, 2),
        "restarts": process.restarts,
        "deaths_inside_a_pass": driver.deaths,
        "writes_outside": [f"{w.kind} {w.target}" for w in crew.github.writes if outside(w.target)],
        "writes": dict(Counter(write.kind for write in crew.github.writes)),
        "doubled_writes": doubled(crew.github),
        "refused_writes": refused(crew.github),
        "forbidden_reruns": forbidden(crew.github),
        "wrong_jobs": [f"{text} (at {at / 60:.0f}m)" for at, text in crew.wrong_jobs],
        "unknown_routes": dict(Counter(crew.github.unknown)),
        "failures": dict(driver.failures),
        "errors": driver.errors,
        "logged": {key: {"count": n, "first": process.notes.first[key]} for key, n in process.notes.counts.items()},
        "load": load(driver, process, crew),
        "simplified": list(SIMPLIFIED),
    }


def scale(profile: str, disturbances: Sequence[str], tasks: int, hubs: int) -> str:
    """How many tasks one hub had with which disturbances, said beside every figure of a trial."""
    named = ", ".join(disturbances) or "no disturbance"
    if hubs == 1:
        return f"{tasks} tasks on one hub and one database with: {named} (profile {profile})"
    most = -(-tasks // hubs)
    return (
        f"{tasks} tasks split over {hubs} hubs, at most {most} on one, never all on one hub, with: {named}"
        f" (profile {profile})"
    )
