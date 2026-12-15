"""The histogram `agent_hub_pulls_read_seconds` (ADR-1137 section 7, `agent_hub.pulls.metrics`) and its lines in the
hub's textfile."""

from __future__ import annotations

import pytest

from agent_hub.pulls import metrics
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


def test_the_process_histogram_has_every_route_and_the_bound_of_100_ms() -> None:
    assert metrics.READ_SECONDS.name == "agent_hub_pulls_read_seconds"
    assert metrics.READ_SECONDS.routes == ("summary", "pulls", "pull", "changes", "ignores")
    assert 0.1 in metrics.READ_SECONDS.buckets


def test_the_textfile_carries_the_histogram() -> None:
    body = textfile.render(Sizes(database=1, tables=()), 0, 0.0, pulls_reads=["# TYPE x histogram", "x_count 1"])
    assert body.endswith("# TYPE x histogram\nx_count 1\n")
