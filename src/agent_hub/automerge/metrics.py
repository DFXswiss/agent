"""The metric `agent_auto_merge_total{result}` (ADR-695 section 10 point 6): every order and outcome of auto-merge,
every new waiting reason (`waiting`), every order to start the light checks of a head (`dispatched`) and every order to
mark a finished draft ready for review (`readied`) and every hub Ready that ended without the write (`not_ready`,
WP-29b), counted
after the commit of the report that decided it, as the log line
`metric agent_auto_merge_total result=<result>` and the process counter `COUNTS` (the hub has no Prometheus exposition;
the durable record is the audit row `pr.auto_merge`, as for `agent_hub.contexts.outbox`)."""

from __future__ import annotations

import logging
import threading
from collections import Counter

LOG = logging.getLogger("agent_hub.automerge")
METRIC = "agent_auto_merge_total"
RESULTS = ("ordered", "merged", "refused", "outdated", "stopped", "waiting", "dispatched", "readied", "not_ready")
COUNTS: Counter[str] = Counter()
_lock = threading.Lock()


def count(result: str) -> None:
    """Count one event and write the metric line."""
    with _lock:
        COUNTS[result] += 1
    LOG.info("metric %s result=%s", METRIC, result)
