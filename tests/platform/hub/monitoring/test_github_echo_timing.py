"""U-HUB-github-echo (timing, rule E-87, ADR-1191 sections 2 and 6, ADR-2032 S1b): the echo of the hub's own writes adds
no statement and no route, and its work in memory stays far within the bound at its largest size.

`test_the_relay_keeps_its_statements_and_the_echo_holds_its_bound`: the job `webhooks.relay` over `RELAYED` deliveries
of `issue_comment` at `STORED` stored deliveries, once with the switch `github_write_echo` off and once on with
`github_echo.MAX_OPEN` writes open (the echo's bound: every further write is dropped), each delivery the echo of one of
them. Asserted: the same statements per relayed delivery either way (the echo reads and writes nothing), every
statement of the relay within 100 ms, and every call of the echo within 100 ms at that size - each hand-over of a
delivery (`arrived`), each end of a pass (`judge`, which walks the open writes), each write of a client of an exit
(`sent`, `agent_hub.github_calls.counted`) and the textfile's lines (`lines`). The figures are printed for
`docs/platform/hub-call-inventory/F-PR2177.md`.

Each statement is timed by the hub's own figures (`agent_hub.http.timing.TIMINGS`), each call of the echo by the wall
clock around exactly that call; the bound holds for every single one."""

from __future__ import annotations

import gc
import time
from collections.abc import Callable
from typing import Any

import httpx
import psycopg
import pytest

from agent_doubles.github import webhooks as gh
from agent_hub import github_calls, github_echo
from agent_hub.github_echo import COMMENT, Write
from agent_hub.http import timing
from agent_hub.webhooks import relay
from tests.platform.hub.autofix.test_autofix_timing import BOUND_SECONDS, figures
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.monitoring.support import Watch
from tests.platform.hub.monitoring.test_fleet import admin
from tests.platform.hub.monitoring.test_github_echo_relay import answering
from tests.platform.hub.monitoring.test_github_webhooks import PATH, create, relayed, repo, secret_of
from tests.platform.hub.monitoring.test_github_webhooks_kinds_timing import (
    STORED_ROWS,
    measured,
    seed,
    shapes,
    within,
)
from tests.platform.hub.quiet import quiet

RELAYED = 100
"""Deliveries relayed per run, each its own delivery ID."""
WRITES = 200
"""Writes sent through a client of an exit at the bound."""


def deliver(watch: Watch, hook: dict[str, Any], numbers: range) -> None:
    for number in numbers:
        delivery = gh.deliver(
            "issue_comment", gh.issue_comment(repo(), number, "created", 0, comment_id=number), secret_of(hook)
        )
        answer = watch.hub.anon.post(PATH, content=delivery.body, headers=delivery.headers)
        assert answer.status_code == 200, answer.text


def timed(monkeypatch: pytest.MonkeyPatch, name: str, into: dict[str, list[float]]) -> None:
    """Every call of `github_echo.ECHO.<name>` timed by the wall clock into `into[name]`."""
    original: Callable[..., None] = getattr(github_echo.ECHO, name)
    spent = into.setdefault(name, [])

    def call(*args: Any) -> None:
        start = time.perf_counter()
        try:
            original(*args)
        finally:
            spent.append(time.perf_counter() - start)

    monkeypatch.setattr(github_echo.ECHO, name, call)


@pytest.mark.timing
def test_the_relay_keeps_its_statements_and_the_echo_holds_its_bound(
    watch: Watch, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    hook = create(admin(watch), "dfx-org", watch)
    seed(owner, STORED_ROWS, {"now": watch.hub.clock()})
    quiet(migrated_db, "hub.github_delivery_raw")
    found, _timer = measured(monkeypatch, watch)
    per_delivery: dict[str, float] = {}

    def run(name: str, numbers: range) -> None:
        deliver(watch, hook, numbers)
        start = shapes(found, "webhooks.relay")
        with timing.attributed("webhooks.relay"):
            assert relayed(watch) == RELAYED
        made = shapes(found, "webhooks.relay") - start
        per_delivery[name] = sum(made.values()) / RELAYED
        print("relay statements per delivery", name, per_delivery[name], {t: n / RELAYED for t, n in made.items()})

    with monkeypatch.context() as off:
        off.setattr(relay, "GITHUB_WRITE_ECHO", "no_such_feature")  # an unknown feature is off
        run("echo off", range(1, RELAYED + 1))
        assert github_echo.ECHO.lines() == []  # off
    relayed(watch)  # the switch as the test feature file has it: on
    assert github_echo.ECHO.on
    github_echo.ECHO.clock = watch.hub.clock
    sent_at = watch.hub.clock()
    for number in range(github_echo.MAX_OPEN):
        github_echo.ECHO.record("dfx_app", Write(COMMENT, "dfx-org/agent", (f"id:{number + 1}",)), sent_at)
    assert github_echo.ECHO.open_count() == github_echo.MAX_OPEN
    spent: dict[str, list[float]] = {}
    for name in ("arrived", "judge", "sent"):
        timed(monkeypatch, name, spent)
    watch.hub.clock.advance(5)
    gc.collect()
    run("echo on", range(1, RELAYED + 1))
    assert github_echo.ECHO.writes() == {("dfx_app", COMMENT, "echoed"): RELAYED}
    assert per_delivery["echo on"] == per_delivery["echo off"]  # the echo reads and writes nothing
    for _ in range(50):  # the end of a caught-up pass walks every open write for the overdue ones
        github_echo.ECHO.judge(watch.hub.clock(), True)
    # a client of an exit at the bound: each write is dropped there, after the whole of its classification
    with github_calls.counted(
        httpx.Client(base_url="https://api.github.test", transport=httpx.MockTransport(answering)),
        github_calls.DFX_APP,
        calls=github_calls.Calls(),
    ) as writer:
        for number in range(WRITES):
            writer.post(f"/repos/DFX-Org/Agent/issues/{number}/comments", json={"body": "x"})
    lines = []
    for _ in range(50):
        start = time.perf_counter()
        github_echo.ECHO.lines()
        lines.append(time.perf_counter() - start)
    spent["lines"] = lines
    assert github_echo.ECHO.dropped == WRITES - RELAYED  # the relayed echoes freed as many places
    for name, values in spent.items():
        print("echo ms max/p99/median", name, len(values), [round(value, 3) for value in figures(values)])
    assert (len(spent["arrived"]), len(spent["sent"]), len(spent["judge"])) == (RELAYED, WRITES, 51)
    over = {name: [round(v * 1000, 1) for v in values if v >= BOUND_SECONDS] for name, values in spent.items()}
    assert not any(over.values()), over
    within(found, "webhooks.relay", {})
    # leave the machine as quiet as `quiet` makes it before a measurement: the seeded deliveries vacuumed, no autovacuum
    # worker left running on them and their pages written back, so the next timing test in this process does not
    # measure next to the write-back of this one's seed
    quiet(migrated_db, "hub.github_delivery_raw")
