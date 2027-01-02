"""The metric `agent_auto_merge_total{result}` (ADR-695 section 10 point 6): every order and outcome of auto-merge,
every new waiting reason (`waiting`), every order to start the light checks of a head (`dispatched`) and every order to
mark a finished draft ready for review (`readied`) and every hub Ready that ended without the write (`not_ready`,
WP-29b), counted
after the commit of the report that decided it, as the log line
`metric agent_auto_merge_total result=<result>` and the process counter `COUNTS` (the hub has no Prometheus exposition;
the durable record is the audit row `pr.auto_merge`, as for `agent_hub.contexts.outbox`)."""

from __future__ import annotations

import logging
import math
import threading
from collections import Counter

LOG = logging.getLogger("agent_hub.automerge")
LAG_NAME = "agent_auto_merge_condition_seconds"
LAG_LATE_NAME = "agent_auto_merge_late_total"
LAG_BOUND_S = 30.0
"""The bound of the time from the last merge condition of a head to its merge by the hub (ADR-695, addendum of
2027-01-02: the hub merges in the moment the last condition is met): a merge later than this is counted late and
named in an error line (`agent_hub.automerge.mergelag`). Not a target of the paths but the mark of a defect: the
decision after a review record takes milliseconds, and what still lies between it and the write is GitHub's own
answer to the Ready and the merge."""
LAG_BUCKETS = (1.0, 5.0, 15.0, 30.0, 60.0, 120.0, 300.0, 900.0)
"""Upper bounds in seconds of the histogram; 30 is `LAG_BOUND_S`."""


class Lag:
    """The time from the last merge condition of a head to its merge by the hub, per merge of the hub's own orders
    (`agent_hub.automerge.mergelag.measure`): the histogram `agent_auto_merge_condition_seconds` and the counter
    `agent_auto_merge_late_total` of those later than `LAG_BOUND_S`. Cumulative since the start of the hub process,
    written by the job `storage.textfile`; the durable times are the rows themselves (`hub.merge_request.ended_at`,
    the review records and the checks of the head). Thread-safe."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._counts = [0] * (len(LAG_BUCKETS) + 1)
        self._sum = 0.0
        self._late = 0

    def merged(self, lag_s: float) -> bool:
        """One merge `lag_s` after its last condition; whether it is late."""
        lag = max(0.0, lag_s)
        slot = next((index for index, bound in enumerate(LAG_BUCKETS) if lag <= bound), len(LAG_BUCKETS))
        late = lag > LAG_BOUND_S
        with self._lock:
            self._counts[slot] += 1
            self._sum += lag
            self._late += int(late)
        return late

    def late(self) -> int:
        with self._lock:
            return self._late

    def lines(self) -> list[str]:
        """The histogram and the counter in the Prometheus text format."""
        with self._lock:
            counts, total, late = list(self._counts), self._sum, self._late
        lines = [
            f"# HELP {LAG_NAME} Seconds from the last merge condition of a head to its merge by the hub.",
            f"# TYPE {LAG_NAME} histogram",
        ]
        running = 0
        for bound, count in zip((*LAG_BUCKETS, math.inf), counts, strict=True):
            running += count
            label = "+Inf" if bound == math.inf else repr(bound)
            lines.append(f'{LAG_NAME}_bucket{{le="{label}"}} {running}')
        lines += [
            f"{LAG_NAME}_sum {round(total, 3)}",
            f"{LAG_NAME}_count {running}",
            f"# HELP {LAG_LATE_NAME} Merges of the hub more than 30 s after the last merge condition of their head.",
            f"# TYPE {LAG_LATE_NAME} counter",
            f"{LAG_LATE_NAME} {late}",
        ]
        return lines


LAG = Lag()
"""The figure in the hub process (`Lag`)."""
METRIC = "agent_auto_merge_total"
RESULTS = ("ordered", "merged", "refused", "outdated", "stopped", "waiting", "dispatched", "readied", "not_ready")
COUNTS: Counter[str] = Counter()
_lock = threading.Lock()


def count(result: str) -> None:
    """Count one event and write the metric line."""
    with _lock:
        COUNTS[result] += 1
    LOG.info("metric %s result=%s", METRIC, result)
