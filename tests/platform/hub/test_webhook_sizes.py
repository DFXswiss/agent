"""U-HUB-webhook-sizes (ADR-2032 package S0, W4 of ADR-1937): the bytes of the stored deliveries per event.

`monitoring/test_github_webhooks.py` checks that the webhook route counts a stored delivery and not a replay; the
number of stored deliveries per event is the existing `agent_hub_github_deliveries_total`.
"""

from __future__ import annotations

from agent_hub.webhooks.sizes import BYTES_NAME, OTHER, Sizes


def test_the_counter_adds_bytes_per_event_and_writes_them() -> None:
    sizes = Sizes()
    assert sizes.of("push") == 0
    sizes.stored("push", 2048)
    sizes.stored("push", 100)
    sizes.stored("check_run", 7)
    sizes.stored("ping", -1)  # never below zero
    assert sizes.of("push") == 2148
    assert sizes.of("ping") == 0
    assert sizes.lines() == [
        f"# HELP {BYTES_NAME} Bytes of the GitHub deliveries the hub stored, by event (ADR-2032 S0, ADR-1937 W4).",
        f"# TYPE {BYTES_NAME} counter",
        f'{BYTES_NAME}{{event="check_run"}} 7',
        f'{BYTES_NAME}{{event="ping"}} 0',
        f'{BYTES_NAME}{{event="push"}} 2148',
    ]


def test_beyond_its_bound_a_new_event_counts_as_other() -> None:
    sizes = Sizes(max_events=1)
    sizes.stored("push", 10)
    sizes.stored("star", 3)
    sizes.stored("push", 1)
    assert (sizes.of("push"), sizes.of(OTHER), sizes.of("star")) == (11, 3, 0)
