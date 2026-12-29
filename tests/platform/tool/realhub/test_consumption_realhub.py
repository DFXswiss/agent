"""What a task has consumed, with the agent tool on the real hub (ADR-477, agent parity): `task usage` gives the same
summary and breakdown as the web's tab (`GET /v1/tasks/{task}/consumption`), `task overview` and `task list` order by
a consumption figure with the figures in every row, and a person who does not read the task gets nothing."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from agent_hub.consumption import figures
from tests.platform.hub.orgs.support import new_id

from .support import RealHub, pair, person, run_ok


def _session(real: RealHub, task: str, *, tokens: int, minutes: int, parent: str | None = None) -> str:
    """A session of the task with usage counters (`tokens` input tokens), started `minutes` ago and ended now."""
    session, now = new_id(), real.harness.clock()
    with real.harness.pool.connection() as connection, connection.transaction():
        connection.execute(
            "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, parent_session_id, depth, state,"
            " created_at, ended_at, model_id) SELECT %s, id, org_id, wg_id, owner_id, %s, %s, 'stopped', %s, %s,"
            " 'claude-opus-5-5' FROM hub.task WHERE id = %s",
            (session, parent, 0 if parent is None else 1, now - timedelta(minutes=minutes), now, task),
        )
        connection.execute(
            "INSERT INTO hub.usage_counter (session_id, requests, input_tokens, cost_micro_usd, cost_basis,"
            " updated_at) VALUES (%s, 1, %s, %s, 'subscription_equivalent', %s)",
            (session, tokens, tokens * 10, now),
        )
    return session


def test_task_usage_and_the_orders_by_consumption(real: RealHub) -> None:
    ada = person(real, "Ada")
    pair(real, ada)
    org = str(
        run_ok(ada.tool, "org", "create", "--session-vm-cpus", "4", "--name", "Acme", "--display-name", "Ada")["org_id"]
    )
    wg = str(run_ok(ada.tool, "wg", "create", "--session-vm-cpus", "4", "--org", org, "--name", "Research")["wg_id"])
    big = str(run_ok(ada.tool, "task", "capture", "--wg", wg, "--title", "Big")["task_id"])
    small = str(run_ok(ada.tool, "task", "capture", "--wg", wg, "--title", "Small")["task_id"])
    main = _session(real, big, tokens=1000, minutes=30)
    child = _session(real, big, tokens=500, minutes=10, parent=main)
    _session(real, small, tokens=10, minutes=60)

    usage = run_ok(ada.tool, "task", "usage", "--task", big)
    total: dict[str, Any] = usage["total"]
    assert (total["sessions"], total["tokens"], total["value_micro_usd"], total["charged_micro_usd"]) == (
        2,
        1500,
        15_000,
        0,
    )
    assert total["value_bases"] == ["subscription_equivalent"]
    assert (total["cpu"], total["memory"], usage["measured_at"]) == (None, None, None)
    assert [(row["session_id"], row["role"]) for row in usage["sessions"]] == [(child, "subagent"), (main, "main")]
    assert total["tokens"] == sum(row["tokens"] for row in usage["sessions"])
    assert usage["models"][0]["model_id"] is None  # the counters were written without the per-model rows
    assert usage["runtime"]["sessions_ms"] == total["runtime_ms"] == 40 * 60_000

    # the lists read the figures the job `consumption.task_figures` keeps, which the tests' hub does not run
    with real.harness.pool.connection() as connection:
        now = real.harness.clock()
        figures.refresh(connection, figures.at_work(connection, now), now)

    def ids(*argv: str) -> list[str]:
        return [str(row["task_id"]) for row in run_ok(ada.tool, "task", *argv)["tasks"]]

    assert ids("overview", "--org", org, "--order", "tokens") == [big, small]
    assert ids("overview", "--org", org, "--order", "runtime") == [small, big]
    assert ids("list", "--wg", wg, "--order", "value") == [big, small]
    row = run_ok(ada.tool, "task", "overview", "--wg", wg, "--order", "tokens")["tasks"][0]
    assert row["consumption"] == {
        "tokens": 1500,
        "value": 15_000,
        "core_time": None,  # never measured: null, never 0
        "memory_peak": None,
        "runtime": 2_400_000,
        "equivalent": 15_000,
    }
    # the USD equivalent: the tokens' comparison value (no VM held: nothing reserved); the admin reads the price list
    assert total["equivalent"]["total_micro_usd"] == total["equivalent"]["tokens_micro_usd"] == 15_000
    assert ids("overview", "--org", org, "--order", "equivalent") == [big, small]
    prices = run_ok(ada.tool, "market-prices", "--org", org)
    assert {row["resource"] for row in prices["prices"]} >= {"vcpu", "memory"}

    bob = person(real, "Bob")
    pair(real, bob)
    code, refused = bob.tool.run("task", "usage", "--task", big)
    assert (code, refused.get("hub_error")) == (1, "not_found")
    code, refused = bob.tool.run("market-prices", "--org", org)
    assert (code, refused.get("hub_error")) == (1, "not_found")
