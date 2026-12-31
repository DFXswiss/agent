"""The named limits of a trial: it passes when none is broken, and every breach names the pull request."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from typing import Any

from tests.platform.trial.actors import Work
from tests.platform.trial.github import BOT, JOBS, Repo

UNNAMED_MINUTES = 10
STATEMENT_MS = 100
ROUTE_MS = 500


def unreviewed(work: Work, repo: Repo) -> str | None:
    """Why the merged head should not have been merged by the hub: a review or a green check it lacks; None for none.

    A clean record counts for the head it names and for every later head that only took the base in."""
    pull = repo.pulls[work.number]
    if pull.merged_by != BOT:
        return None
    heads = {pull.head_sha}
    for at, why, sha in reversed(work.pushed):
        if sha in heads and why == "conflict":
            heads.add(repo.commits[sha].parents[0])
        elif at < 0:
            break
    for run in (1, 2):
        newest = next((one for one in reversed(work.reviewed) if one[1] == run), None)
        if newest is None:
            return f"no Review {run}"
        if newest[3] != "clean":
            return f"the newest Review {run} has findings"
        if newest[2] not in heads:
            return f"Review {run} is of another head"
    for file, names in JOBS.items():
        checks = {check.name: check for check in repo.newest_checks(pull.head_sha)}
        wanted = names[-1]
        if wanted not in checks or checks[wanted].conclusion != "success":
            return f"the check {wanted} of {file} is not green"
    return None


def broken(result: Mapping[str, Any], works: Sequence[Work], repo: Repo) -> list[str]:
    """Every broken limit as one line."""
    found = []
    for work in works:
        name = f"{work.name} #{work.number}"
        if work.published is None:
            found.append(f"never published: {work.name}")
        elif work.ended is None:
            found.append(f"never ends: {name}")
        elif (work.outcome or "").startswith("merged") and (why := unreviewed(work, repo)) is not None:
            found.append(f"merged without what it needs: {name}: {why}")
        if work.longest_unnamed > UNNAMED_MINUTES * 60:
            found.append(f"waits without a named reason: {name}: {work.longest_unnamed / 60:.0f} minutes")
        for (_run, _head), count in Counter((one[1], one[2]) for one in work.reviewed if one[3] == "clean").items():
            if count > 1:
                found.append(f"doubled step: {name}: a clean Review {_run} of one head was given {count} times")
        found += [f"doubled step: {name}: {line}" for line in work.doubled]
    found += [f"doubled write: {line}" for line in result["doubled_writes"]]
    found += [f"unknown route: {name}" for name in result["unknown_routes"]]
    found += [f"failed: {name} ({count} times)" for name, count in result["failures"].items()]
    load = result["load"]
    if load["statements_over_100_ms"]:
        found.append(f"{load['statements_over_100_ms']} statements over {STATEMENT_MS} ms")
    for route, taken in load["routes_ms"].items():
        if taken is not None and taken["max"] > ROUTE_MS:
            found.append(f"route over {ROUTE_MS} ms: {route}: {taken['max']} ms")
    return found
