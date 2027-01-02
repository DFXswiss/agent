"""A stored review record starts the hub's decision on Ready and merge at once (ADR-695, addendum of 2027-01-02: the
hub merges in the moment the last merge condition is met; a later merge is a defect).

Before, nothing decided after a review record: its review row made the kept facts of the head stale, the reader read
the pull request at GitHub, a build kept new facts, and only that build's pass or a sweep decided
(`agent_hub.automerge.ownrecord` names the incident). Now the commit of the record is the event that decides:

- **Asked** (`ask`, by the signal `pulls.recorded` after the record's commit, `agent_hub.pulls.signals`): the pull
  request, with what the record's transaction saw of it (`ownrecord.Seen`), goes into a list in memory and the job
  `automerge.record_decide` (`JOB`, wakeable) begins its pass. No statement and no call in the request that recorded.
- **Decided** (`run`, the job): for each asked pull request the facts of the head are kept across the record where
  nothing else changed (`ownrecord.carry`, one short transaction), then one pass of the hub's own decision reads the
  asked pull requests by name and decides their links as every other pass does (`hubdecide.decide_finished` with
  `pulls`, patient for a lock): the same conditions, merge orders, settings, freeze and hand-over to the merge
  executor, whose pass it wakes. No request to GitHub lies between the record and the order. What does not merge now
  names why it waits (`hubdecide.name_waits`).
- **The sweep stays the safety net** (`hubdecide.sweep`, every `hubdecide.SWEEP_SECONDS`): a record whose pass failed
  is decided by it or by the build that follows the reader's read, as before this module. The figure of
  `agent_hub.automerge.metrics.LAG` shows every merge that followed its last condition later than its bound, by
  whichever path it came.

The list holds at most `ASKED_MAX` pull requests, the oldest dropped first (the sweep and the builds decide those);
a restart begins empty. One hub process decides (runbooks/hub-operation.md), so the signal and the job share it.
"""

from __future__ import annotations

import logging
import threading
from collections import OrderedDict
from typing import Any
from uuid import UUID

from agent_hub.automerge import hubdecide, ownrecord
from agent_hub.jobs import wake

LOG = logging.getLogger("agent_hub.automerge")
JOB = "automerge.record_decide"
"""The job of `run` (`agent_hub.automerge.jobs`), wakeable: `ask` begins its next pass at once."""
NET_SECONDS = 5.0
"""The period of the job beside its wake: it only repeats a pass that an error ended, and reads nothing while nothing
is asked."""
ASKED_MAX = 4096
"""The most pull requests that wait for the job (module docstring)."""
PER_PASS = hubdecide.SCAN_LIMIT
"""The most pull requests one pass takes: what one pass of the decision reads by name (`hubdecide.SCAN_LIMIT`)."""
Pull = hubdecide.Pull

_ASKED: OrderedDict[Pull, ownrecord.Seen | None] = OrderedDict()
_LOCK = threading.Lock()


def ask(repo: UUID, number: int, seen: ownrecord.Seen | None = None) -> None:
    """After the commit of a review record of the pull request: decide it now (module docstring, "Asked"). `seen`: what
    the record's transaction saw, None where nothing is to be carried (a record carried over to a new head). A second
    record of the pull request before the pass replaces the first: its `before` is the first one's time, so the facts
    could not take both in one step, and the build decides."""
    with _LOCK:
        _ASKED.pop((repo, number), None)
        _ASKED[(repo, number)] = seen
        while len(_ASKED) > ASKED_MAX:
            _ASKED.popitem(last=False)
    wake(JOB)


def _taken() -> list[tuple[Pull, ownrecord.Seen | None]]:
    with _LOCK:
        taken = [_ASKED.popitem(last=False) for _ in range(min(PER_PASS, len(_ASKED)))]
        more = bool(_ASKED)
    if more:
        wake(JOB)
    return taken


def _carried(context: Any, pull: Pull, seen: ownrecord.Seen) -> bool:
    """`ownrecord.carry` in a transaction of its own; an error is logged and leaves the facts to their build."""
    from agent_hub.db.pool import transaction  # noqa: PLC0415 - the hub's pool helper, as `hubdecide`

    try:
        with transaction(context.pool) as connection:
            return ownrecord.carry(connection, pull[0], pull[1], seen)
    except Exception:
        LOG.exception("automerge.record_decide carry of %s#%d failed", *pull)
        return False


def run(context: Any) -> int:
    """One pass of the job (module docstring, "Decided"): the attempts handed to the merge executor. An error of the
    decision is raised, so the job shows it; the sweep decides what it left."""
    taken = _taken()
    if not taken:
        return 0
    carried = sum(_carried(context, pull, seen) for pull, seen in taken if seen is not None)
    pulls = [pull for pull, _seen in taken]
    handed = hubdecide.decide_finished(context.pool, context.clock, pulls=pulls, patient=True)
    hubdecide.name_waits(context.pool, context.clock, pulls, patient=True, passed=True)
    LOG.info("automerge.record_decide asked=%d carried=%d handed=%d", len(pulls), carried, handed)
    return handed
