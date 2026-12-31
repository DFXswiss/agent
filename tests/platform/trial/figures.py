"""The figures of a trial, from what its actors, its driver and the stand-in of GitHub kept."""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Iterable, Sequence
from typing import Any

from tests.platform.trial.actors import SIMPLIFIED, Crew, Work
from tests.platform.trial.driver import Driver
from tests.platform.trial.github import GitHub
from tests.platform.trial.process import HubProcess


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


def _last_change(work: Work) -> float | None:
    """The last push before the merge, the publication without one."""
    return work.pushed[-1][0] if work.pushed else work.published


def times(works: Sequence[Work]) -> dict[str, Any]:
    """The times of the pull requests in minutes."""
    merged = [work for work in works if (work.outcome or "").startswith("merged") and work.ended is not None]
    first = [(work, next((one[0] for one in work.reviewed if one[1] == 1), None)) for work in works]
    begun = [(work, work.started.get(1)) for work in works]
    return {
        "published_to_review1_begins": _minutes(at - (w.published or 0) for w, at in begun if at is not None),
        "published_to_review1_recorded": _minutes(at - (w.published or 0) for w, at in first if at is not None),
        "last_change_to_merge": _minutes((w.ended or 0) - (_last_change(w) or 0) for w in merged),
        "published_to_merge": _minutes((w.ended or 0) - (w.published or 0) for w in merged),
    }


def waits(works: Sequence[Work]) -> dict[str, float]:
    """The minutes all pull requests together spent per named reason, the longest first."""
    total: Counter[str] = Counter()
    for work in works:
        total.update(work.waits)
    return {reason: round(seconds / 60, 1) for reason, seconds in total.most_common()}


def doubled(github: GitHub) -> list[str]:
    """The writes GitHub took that changed nothing: each says what is there already."""
    return [f"{w.at:.0f}s {w.kind} {w.target} {w.detail[:90]}" for w in github.writes if not w.effect]


def load(driver: Driver, process: HubProcess, crew: Crew) -> dict[str, Any]:
    """What the hub's work cost in real time."""
    jobs = {
        name: {**(spread(s * 1000 for s in one.seconds) or {}), "failed": one.failed, "woken": one.woken}
        for name, one in driver.passes.items()
        if one.seconds
    }
    order = sorted(jobs, key=lambda name: -float(jobs[name].get("max", 0)))
    published = max(1, len(crew.works))
    requests = crew.github.requests
    return {
        "job_pass_ms": {name: jobs[name] for name in order},
        # the first call of a route in a fresh process loads what the later ones find: it stands apart
        "routes_ms": {name: spread(s * 1000 for s in taken[1:]) for name, taken in crew.routes.items()},
        "routes_first_ms": {name: round(taken[0] * 1000, 1) for name, taken in crew.routes.items()},
        "statements_over_100_ms": len(process.notes.slow),
        "slowest_statements": process.notes.slow[:10],
        "github_requests": sum(requests.values()),
        "github_unchanged": crew.github.unchanged,
        "github_requests_per_pull": round(sum(requests.values()) / published, 1),
        "github_requests_by_route": dict(requests.most_common(25)),
    }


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
        "in_parallel": {"most": max(crew.samples, default=0)},
        "jobs": dict(sum((work.orders for work in works), Counter())),
        "jobs_refused": dict(crew.refused),
        "other_notices": dict(crew.other_notices),
        "main_turns_per_pull": round(sum(task.turns for task in tasks) / count, 2),
        "sessions_per_pull": round(sum(task.helpers + task.sessions for task in tasks) / count, 2),
        "restarts": process.restarts,
        "writes": dict(Counter(write.kind for write in crew.github.writes)),
        "doubled_writes": doubled(crew.github),
        "unknown_routes": dict(Counter(crew.github.unknown)),
        "failures": dict(driver.failures),
        "errors": driver.errors,
        "logged": {key: {"count": n, "first": process.notes.first[key]} for key, n in process.notes.counts.items()},
        "load": load(driver, process, crew),
        "simplified": list(SIMPLIFIED),
    }
