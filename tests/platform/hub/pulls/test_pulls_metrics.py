"""The histogram `agent_hub_pulls_read_seconds` (ADR-1137 section 7, `agent_hub.pulls.metrics`) and its lines in the
hub's textfile."""

from __future__ import annotations

import pytest

from agent_hub.http import maximum
from agent_hub.pulls import metrics, store
from agent_hub.storage import textfile
from agent_hub.storage.sizes import Sizes


def test_reads_fall_into_their_buckets_cumulatively() -> None:
    histogram = metrics.Histogram("h", buckets=(0.01, 0.1), routes=("a", "b"))
    for seconds in (0.005, 0.01, 0.05, 3.0, -1.0):
        histogram.observe("a", seconds)
    assert histogram.lines() == [
        "# HELP h Duration of a read of the core pull requests (ADR-1137), by route.",
        "# TYPE h histogram",
        'h_bucket{route="a",le="0.01"} 3',
        'h_bucket{route="a",le="0.1"} 4',
        'h_bucket{route="a",le="+Inf"} 5',
        'h_sum{route="a"} 3.065',
        'h_count{route="a"} 5',
        'h_bucket{route="b",le="0.01"} 0',
        'h_bucket{route="b",le="0.1"} 0',
        'h_bucket{route="b",le="+Inf"} 0',
        'h_sum{route="b"} 0.0',
        'h_count{route="b"} 0',
    ]


def test_an_unknown_route_and_disordered_buckets_are_refused() -> None:
    with pytest.raises(ValueError, match="unknown route"):
        metrics.READ_SECONDS.observe("other", 0.1)
    for buckets in ((), (0.1, 0.01), (0.1, 0.1)):
        with pytest.raises(ValueError, match="ascending"):
            metrics.Histogram(buckets=buckets)


def test_the_process_histogram_has_every_route_and_the_bucket_of_the_default_maximum() -> None:
    assert metrics.READ_SECONDS.name == "agent_hub_pulls_read_seconds"
    assert metrics.READ_SECONDS.routes == (
        "summary",
        "pulls",
        "pull",
        "changes",
        "ignores",
        "open_counts",
        "open_list",
        "overview",
        "open_history",
        "open_all",
        "states",
        "records",
        "findings",
        "repairs",
        "github",
        "github_entries",
        "notes",
    )
    assert maximum.DEFAULT_SECONDS in metrics.READ_SECONDS.buckets  # the bound the alert compares the p95 with
    assert 0.1 in metrics.READ_SECONDS.buckets  # detail below the maximum


def test_failed_reads_are_counted_by_code() -> None:
    """ADR-1316 P5: `agent_hub_pulls_read_failures_total{code}`, every code of the reader's record with zero first, a
    code outside them as `invalid_answer` (as `store.set_read_failure` records it)."""
    counter = metrics.Failures()
    for code in ("rate_limited", "rate_limited", "unavailable", "something_else"):
        counter.count(code)
    lines = counter.lines()
    assert lines[:2] == [
        "# HELP agent_hub_pulls_read_failures_total Failed reads of the hub's pull reader (ADR-1316 P5), by code.",
        "# TYPE agent_hub_pulls_read_failures_total counter",
    ]
    assert 'agent_hub_pulls_read_failures_total{code="rate_limited"} 2' in lines
    assert 'agent_hub_pulls_read_failures_total{code="unavailable"} 1' in lines
    assert 'agent_hub_pulls_read_failures_total{code="invalid_answer"} 1' in lines
    assert 'agent_hub_pulls_read_failures_total{code="timeout"} 0' in lines
    assert len(lines) == 2 + len(metrics.FAILURE_CODES)


def test_the_counted_codes_are_the_recorded_ones() -> None:
    assert frozenset(metrics.FAILURE_CODES) == store.FAILURES


def test_the_textfile_carries_the_histogram() -> None:
    body = textfile.render(Sizes(database=1, tables=()), 0, 0.0, pulls_reads=["# TYPE x histogram", "x_count 1"])
    assert body.endswith("# TYPE x histogram\nx_count 1\n")
