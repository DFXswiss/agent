"""Which hook of the hub signed an App's webhook, and when (ADR-2032, amendment of 2026-12-31).

GitHub signs a webhook with one secret at a time, and nothing in GitHub's list says which. The hub knows it only of the
deliveries it accepted: the webhook route verified their HMAC with the secret of one of its hooks. So each compared page
of GitHub's list notes the deliveries it names accepted (`2XX`) that the hub holds with a verified signature, each with
GitHub's time and that hook (`ledger._accepted`). They are kept as runs: from the first to the last delivery one hook
verified with none of another hook between them. The runs lie on the ledger's row of the webhook
(`gh_hook_health.signing`), so every hub process and every restart knows the same.

`speaker` names the hook a missing delivery is judged by: the one whose run began before the delivery was sent and ended
after it. A delivery outside every run - before the first evidence, after the newest, or between two hooks - has none.
GitHub's times have whole seconds, so a delivery sent in the second a run begins or ends is outside it. This is an
inference: a secret that moved to another hook and back between two deliveries of one hook, with none accepted in
between, leaves no trace.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any
from uuid import UUID

MAX_RUNS = 50
"""Runs kept per webhook at most, the newest: each change of the secret makes one, of GitHub's three days."""


@dataclass(frozen=True)
class Run:
    """The hook `hook_id` verified the accepted deliveries GitHub sent from `first` to `last`, no other hook any."""

    hook_id: UUID
    first: datetime
    last: datetime


def _alone(runs: Sequence[Run], whole: Run) -> bool:
    """Whether no run of another hook meets the time of `whole`, its first and last second included."""
    return not any(run.hook_id != whole.hook_id and run.first <= whole.last and run.last >= whole.first for run in runs)


def _with(runs: Sequence[Run], point: Run) -> list[Run]:
    """`runs` with one more accepted delivery: it extends a run of its hook beside it, and a run of another hook around
    it is cut to its two ends, the only deliveries of it whose times are known. Of two hooks in one second nobody knows
    which came first, so neither has a run through it."""
    cut: list[Run] = []
    for run in runs:
        if run.hook_id != point.hook_id and run.first < run.last and run.first <= point.first <= run.last:
            cut += [replace(run, last=run.first), replace(run, first=run.last)]
        else:
            cut.append(run)
    cut = sorted([*cut, point], key=lambda item: (item.first, item.last, str(item.hook_id)))
    found: list[Run] = []
    for run in cut:
        if found and found[-1].hook_id == run.hook_id:
            whole = replace(found[-1], last=max(found[-1].last, run.last))
            if whole == found[-1] or _alone(cut, whole):
                found[-1] = whole
                continue
        found.append(run)
    return found


def merged(known: Sequence[Run], points: Iterable[tuple[datetime, UUID]], *, after: datetime) -> list[Run]:
    """`known` with the accepted deliveries `points` (GitHub's time, the hook that verified it), in any order and also
    ones noted before; without the runs that ended by `after`, at most the newest `MAX_RUNS`, oldest first."""
    runs = list(known)
    for at, hook_id in sorted(points):
        runs = _with(runs, Run(hook_id, at, at))
    return [run for run in runs if run.last > after][-MAX_RUNS:]


def speaker(runs: Sequence[Run], at: datetime | None) -> UUID | None:
    """The hook whose run surrounds a delivery GitHub sent at `at` (module docstring), None without one."""
    if at is None:
        return None
    return next((run.hook_id for run in runs if run.first < at < run.last), None)


def dumped(runs: Sequence[Run]) -> list[dict[str, str]]:
    """The runs as `gh_hook_health.signing` keeps them."""
    return [{"hook": str(run.hook_id), "first": run.first.isoformat(), "last": run.last.isoformat()} for run in runs]


def loaded(value: Iterable[dict[str, Any]]) -> list[Run]:
    """The runs of `dumped`."""
    return [
        Run(UUID(item["hook"]), datetime.fromisoformat(item["first"]), datetime.fromisoformat(item["last"]))
        for item in value
    ]
