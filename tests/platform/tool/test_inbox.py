"""`notifications list|read`, `quotas`, `monitoring` and `audit` against the hub double, with the web client's checks
of the answers."""

from __future__ import annotations

import json
from operator import itemgetter
from pathlib import Path
from typing import Any

import pytest

from agent_platform import inbox
from agent_runner.crypto.encoding import parse_time
from agent_runner.crypto.ids import uuid7

from .conftest import Tool
from .fakes.account_views import add_notification, add_rows, views
from .hubfake import HubFake, User, now_ms_text
from .seeding import private_org, reader

FIXTURES = Path(__file__).parents[3] / "contracts/fixtures/api"
OVERVIEW = FIXTURES / "monitoring-overview.response/valid/figures.json"
RANGE = FIXTURES / "monitoring-series.response/valid/range.json"


def _url(hub: HubFake, row: dict[str, Any]) -> str | None:
    """The link of the task a hub row names (`agent_platform.weblinks`), null for a row of no task."""
    org, task = row.get("org_id"), row.get("task_id")
    return f"{hub.origin}/o/{org}/t/{task}" if isinstance(org, str) and isinstance(task, str) else None


def test_notifications(tool: Tool, hub: HubFake, account: User) -> None:
    org = private_org(hub, account)
    first = add_notification(hub, account.id, org=org)
    second = add_notification(hub, account.id, org=org)
    agent = add_notification(hub, account.id, kind="agent.account_change", ref=f"agent_revoked:{uuid7()}:")
    add_notification(hub, uuid7(), org=org)
    code, listed = tool.run("notifications", "list")
    assert code == 0, listed
    assert [row["notification_id"] for row in listed["notifications"]] == [agent, second, first]
    assert (listed["unread"], listed["next_before"]) == (2, None)
    # the hub's detail and target, never the raw reference
    assert listed["notifications"][0]["detail"]["action"] == "agent_revoked"
    assert listed["notifications"][0]["target"] == {"kind": "settings"}
    assert all("ref" not in row for row in listed["notifications"])
    read = tool.run("notifications", "read", "--id", first)[1]
    assert (read["read"], read["unread"]) == (1, 1)
    unread = tool.run("notifications", "list", "--unread")[1]
    assert [row["notification_id"] for row in unread["notifications"]] == [agent, second]
    assert [r.query for r in hub.requests if r.path == "/v1/notifications"][-1]["unread"] == "1"
    read = tool.run("notifications", "read", "--all")[1]
    assert (read["read"], read["unread"]) == ("all", 0)
    assert [row["notification_id"] for row in tool.run("notifications", "list", "--unread")[1]["notifications"]] == [
        agent
    ]
    for argv in ((), ("--all", "--id", first), ("--id", "x")):
        assert tool.run("notifications", "read", *argv)[1]["error"] == "invalid_argument", argv
    assert tool.run("notifications", "read", "--id", uuid7())[1]["read"] == 1
    too_many = [arg for _ in range(inbox.READ_MAX + 1) for arg in ("--id", uuid7())]
    assert tool.run("notifications", "read", *too_many)[1]["error"] == "invalid_argument"
    # a read answer without a count (a hub of before E-58) prints none
    hub.hooks[("POST", "/v1/notifications/read")] = lambda body, request: (200, {"unread": True})
    read = tool.run("notifications", "read", "--all")[1]
    assert (read["read"], read["unread"]) == ("all", None)
    # paging and malformed rows (no target, a detail that is no object)
    good = {"notification_id": "n", "detail": None, "target": {"kind": "settings"}, "ref": "r"}
    hub.hooks[("GET", "/v1/notifications")] = lambda body, request: (
        200,
        {
            "notifications": [
                {"notification_id": 1},
                "x",
                {"notification_id": "a", "detail": None},
                {**good, "detail": "text"},
                good,
            ],
            "next_before": "n",
        },
    )
    paged = tool.run("notifications", "list", "--before", "c")[1]
    # a notification of no task: its link is null
    shown = {**{k: v for k, v in good.items() if k != "ref"}, "url": None}
    assert (paged["notifications"], paged["next_before"]) == ([shown], "n")
    assert [r.query for r in hub.requests if r.path == "/v1/notifications"][-1] == {
        "account": "1",
        "limit": "50",
        "before": "c",
    }
    hub.hooks[("GET", "/v1/notifications")] = lambda body, request: (200, {"notifications": None})
    assert tool.run("notifications", "list")[1]["reason"] == "response_invalid"


def test_notifications_print_the_hubs_detail_and_target(tool: Tool, hub: HubFake, account: User) -> None:
    """The shared fixture the hub test produces (`every-kind.json`): the tool prints every row as the hub sent it,
    without the reference, and the web client renders the same file (`web/tests/core/notifications/fixture.test.ts`)."""
    fixture = Path("contracts/fixtures/api/notifications-list.response/valid/every-kind.json")
    rows = json.loads(fixture.read_text(encoding="utf-8"))["notifications"]
    add_rows(hub, account.id, rows)
    listed = tool.run("notifications", "list")[1]
    assert listed["notifications"] == [
        {**{k: v for k, v in row.items() if k != "ref"}, "url": _url(hub, row)} for row in rows
    ]
    # a notification of a task names the link of its page (`agent_platform.weblinks`)
    assert any(row["url"] is not None for row in listed["notifications"])
    unread = tool.run("notifications", "list", "--unread")[1]["notifications"]
    assert [row["notification_id"] for row in unread] == [r["notification_id"] for r in rows if r["read_at"] is None]


def test_push_devices(tool: Tool, hub: HubFake, account: User) -> None:
    subscription = uuid7()
    row = {
        "subscription_id": subscription,
        "service": "apple",
        "created_at": "2026-12-02T12:00:00.000Z",
        "last_used_at": None,
        "endpoint_sha256": "0" * 64,
    }
    broken = [{**row, "service": "other"}, {**row, "created_at": "x"}, {**row, "last_used_at": "x"}, {"x": 1}, "x"]
    used = {**row, "last_used_at": "2026-12-02T13:00:00.000Z"}
    hub.hooks[("GET", "/v1/me/push-subscriptions")] = lambda body, request: (
        200,
        {"subscriptions": [row, used, *broken]},
    )
    code, listed = tool.run("notifications", "push-devices")
    assert code == 0, listed
    assert listed["subscriptions"] == [row, used]
    hub.hooks[("DELETE", f"/v1/me/push-subscriptions/{subscription}")] = lambda body, request: (200, {})
    assert tool.run("notifications", "push-remove", "--id", subscription)[1]["removed"] == subscription
    assert any(r.method == "DELETE" and r.path.endswith(subscription) for r in hub.requests)
    assert tool.run("notifications", "push-remove", "--id", "x")[1]["error"] == "invalid_argument"


def test_quotas(tool: Tool, hub: HubFake, account: User) -> None:
    # `subscriptions` is null from a hub of an older release, which names one subscription alone
    empty = {"ok": True, "available": False, "quotas": [], "unreadable_since": None, "subscriptions": None}
    assert tool.run("quotas")[1] == empty
    # the subscription refuses the read (a long-lived setup token, KOR-40); a malformed time is no such state
    views(hub).unreadable[account.id] = "2026-11-24T07:00:00.000Z"
    assert tool.run("quotas")[1]["unreadable_since"] == "2026-11-24T07:00:00.000Z"
    views(hub).unreadable[account.id] = "yesterday"
    assert tool.run("quotas")[1]["unreadable_since"] is None
    del views(hub).unreadable[account.id]
    older, newer = "2026-11-24T08:00:00.000Z", "2026-11-24T09:00:00.000Z"
    base = {"severity": "ok", "device_id": uuid7(), "resets_at": None}
    views(hub).quotas[account.id] = [
        {**base, "window": "weekly:opus", "used_percent": 10, "fetched_at": older},
        {**base, "window": "seven_day", "used_percent": 20.5, "fetched_at": older},
        {**base, "window": "five_hour", "used_percent": 30, "fetched_at": older, "resets_at": newer},
        {**base, "window": "five_hour", "used_percent": 40, "fetched_at": newer, "severity": None},
        {**base, "window": "five_hour", "used_percent": 1, "fetched_at": older},
        {**base, "window": "weekly:haiku", "used_percent": 5, "fetched_at": older},
        {**base, "window": "monthly", "used_percent": 1, "fetched_at": older},
        {**base, "window": "seven_day", "used_percent": -1, "fetched_at": newer},
        {**base, "window": "seven_day", "used_percent": True, "fetched_at": newer},
        {**base, "window": "seven_day", "used_percent": 1, "fetched_at": "never"},
        {**base, "window": "seven_day", "used_percent": 1, "fetched_at": newer, "resets_at": "soon"},
        {**base, "window": "seven_day", "used_percent": 1, "fetched_at": 5},
    ]
    code, shown = tool.run("quotas")
    assert code == 0, shown
    assert [(bar["window"], bar["used_percent"]) for bar in shown["quotas"]] == [
        ("five_hour", 40),
        ("seven_day", 20.5),
        ("weekly:haiku", 5),
        ("weekly:opus", 10),
    ]
    assert (shown["quotas"][0]["severity"], shown["quotas"][2]["model"], shown["quotas"][0]["model"]) == (
        None,
        "haiku",
        None,
    )
    assert (shown["available"], shown["subscriptions"]) == (True, None)


def test_quotas_name_every_own_subscription(tool: Tool, hub: HubFake, account: User) -> None:
    """ADR-1892 section 6i: both programs, each by its ID; a row without an ID or a provider is left out."""
    at, first, second = "2026-12-29T08:00:00.000Z", uuid7(), uuid7()
    row = {"window": "seven_day", "used_percent": 20, "resets_at": None, "severity": None, "fetched_at": at}
    nothing = {"windows": [], "unreadable": None, "limited": None}
    views(hub).subscriptions[account.id] = []
    shown = tool.run("quotas")[1]
    assert (shown["available"], shown["subscriptions"]) == (False, [])
    views(hub).subscriptions[account.id] = [
        {"subscription_id": first, "provider": "claude", **nothing, "unreadable": {"since": at}},
        {**nothing, "subscription_id": "x", "provider": "claude"},
        {**nothing, "subscription_id": uuid7()},
        "x",
        {
            "subscription_id": second,
            "provider": "openai",
            "windows": [row, {**row, "window": "monthly"}],
            "unreadable": None,
            "limited": {"at": at, "until": None, "readable": True},
        },
    ]
    code, shown = tool.run("quotas")
    assert code == 0, shown
    # the fields of before are empty (no first-program record is marked), and a figure is there all the same
    assert (shown["available"], shown["quotas"]) == (True, [])
    refused, measured = shown["subscriptions"]
    assert refused == {
        "subscription_id": first,
        "provider": "claude",
        "quotas": [],
        "unreadable_since": at,
        "limited": None,
    }
    assert (measured["subscription_id"], measured["provider"], measured["unreadable_since"]) == (second, "openai", None)
    assert [(bar["window"], bar["used_percent"]) for bar in measured["quotas"]] == [("seven_day", 20)]
    assert measured["limited"] == {"at": at, "until": None, "readable": True}


def test_monitoring(tool: Tool, hub: HubFake, account: User) -> None:
    org = private_org(hub, account)
    workvm = {"workvm_id": "wvm-0a1b2c3d", "device_id": "d", "session_id": "s", "task_id": "t", "wg_id": "w"}
    summary = {"capacity_low": 1, "memory_alarms": 2, "unassigned": 3}
    lists = {"devices": [{"device_id": "d"}, "x"], "vms": [], "sessions": [], "workvms": [workvm]}
    views(hub).overview[org] = {**lists, "summary": summary}
    code, shown = tool.run("monitoring", "--org", org)
    assert code == 0, shown
    assert (shown["devices"], shown["workvms"], shown["summary"]) == ([{"device_id": "d"}], [workvm], summary)
    # a hub of before KOR-29 sends no work VMs; a list that is no list, or an answer without the summary, is refused
    views(hub).overview[org] = {"devices": [], "vms": [], "sessions": [], "summary": summary}
    assert tool.run("monitoring", "--org", org)[1]["workvms"] == []
    views(hub).overview[org] = {"devices": [], "vms": [], "sessions": [], "workvms": "x", "summary": summary}
    assert tool.run("monitoring", "--org", org)[1]["reason"] == "response_invalid"
    views(hub).overview[org] = lists
    assert tool.run("monitoring", "--org", org)[1]["reason"] == "response_invalid"
    del views(hub).overview[org]
    assert tool.run("monitoring", "--org", org)[1]["workvms"] == []
    assert tool.run("monitoring", "--org", uuid7())[1]["hub_error"] == "not_found"
    views(hub).points = [
        ["2026-11-24T08:00:00.000Z", 0.5],
        ["2026-11-24T08:00:15.000Z", None],
        ["x"],
        [1, 2],
        ["t", "v"],
        # a time that is no ISO time: `parsePoints` of `monitoring/series.ts` leaves it out (`Date.parse` gives NaN)
        ["yesterday", 1],
        # elements after the value are ignored there: the point is kept as `[time, value]`
        ["2026-11-24T08:00:30.000Z", 0.25, "extra"],
    ]
    assert inbox.now_ms() > 1_700_000_000_000
    session = uuid7()
    series = tool.run(
        "monitoring", "--org", org, "--entity-kind", "session", "--entity-id", session, "--metric", "cpu_ratio"
    )[1]
    assert series["points"] == [
        ["2026-11-24T08:00:00.000Z", 0.5],
        ["2026-11-24T08:00:15.000Z", None],
        ["2026-11-24T08:00:30.000Z", 0.25],
    ]
    # the tool asks for the range and prints the window the hub answered
    assert views(hub).series_queries[-1] == {
        "entity_kind": "session",
        "entity_id": session,
        "metric": "cpu_ratio",
        "range": "1h",
    }
    assert (series["step"], series["rollup"]) == (15, False)
    assert (parse_time(series["to"]) - parse_time(series["from"])).total_seconds() == 3600
    week = ("--entity-kind", "session", "--entity-id", session, "--metric", "net_rx_rate", "--range", "7d")
    assert itemgetter("step", "rollup")(tool.run("monitoring", "--org", org, *week)[1]) == (1800, True)
    unknown = ("--entity-kind", "session", "--entity-id", session, "--metric", "cpu_ratio", "--range", "2h")
    assert tool.run("monitoring", "--org", org, *unknown)[1]["hub_error"] == "request_invalid"
    vm = tool.run(
        "monitoring", "--org", org, "--entity-kind", "vm", "--entity-id", "vm-0a1b2c3d", "--metric", "net_rx_bytes"
    )
    assert vm[1]["entity_id"] == "vm-0a1b2c3d"
    work = ("--entity-kind", "workvm", "--entity-id", "wvm-0a1b2c3d", "--metric", "mem_used_bytes")
    assert tool.run("monitoring", "--org", org, *work)[1]["entity_kind"] == "workvm"
    assert views(hub).series_queries[-1]["entity_id"] == "wvm-0a1b2c3d"
    # the memory inside a work VM is a series like the others (08-monitoring.md section 1.1)
    inside = ("--entity-kind", "workvm", "--entity-id", "wvm-0a1b2c3d", "--metric", "guest_mem_available_bytes")
    assert tool.run("monitoring", "--org", org, *inside)[1]["entity_kind"] == "workvm"
    assert views(hub).series_queries[-1]["metric"] == "guest_mem_available_bytes"
    for argv in (
        ("--entity-kind", "vm", "--entity-id", "vm-x", "--metric", "cpu_ratio"),
        ("--entity-kind", "workvm", "--entity-id", "vm-0a1b2c3d", "--metric", "cpu_ratio"),
        ("--entity-kind", "device", "--entity-id", "x", "--metric", "cpu_ratio"),
        ("--entity-kind", "device"),
    ):
        assert tool.run("monitoring", "--org", org, *argv)[1]["error"] == "invalid_argument", argv
    assert tool.run("monitoring", "--org", "x")[1]["error"] == "invalid_argument"
    hub.hooks[("GET", "/v1/monitoring/series")] = lambda body, request: (200, {"points": None})
    ninety = ("--entity-kind", "device", "--entity-id", uuid7(), "--metric", "cpu_ratio", "--range", "90d")
    assert tool.run("monitoring", "--org", org, *ninety)[1]["reason"] == "response_invalid"
    window = {"points": [], "from": "2026-11-24T08:00:00.000Z", "to": "2026-11-24T09:00:00.000Z", "step": 15}
    for broken in ({**window, "rollup": "no"}, {**window, "rollup": False, "step": "15"}, {**window, "from": "x"}):
        hub.hooks[("GET", "/v1/monitoring/series")] = answering(broken)
        assert tool.run("monitoring", "--org", org, *ninety)[1]["reason"] == "response_invalid", broken


def test_points_are_kept_as_the_web_client_keeps_them() -> None:
    """`rows_of_points` keeps exactly what `parsePoints` of `web/src/core/monitoring/series.ts` keeps: an ISO time and
    null or a finite number (`Number.isFinite`), the value of a longer list as its second element."""
    at = "2026-11-24T08:00:00.000Z"
    points = [
        [at, 1],
        [at, None],
        [at, 2.5, "extra"],
        [at, float("nan")],
        [at, float("inf")],
        [at, -float("inf")],
        [at, True],
        [at],
        [5, 1],
        ["yesterday", 1],
        "x",
    ]
    assert inbox.rows_of_points({"points": points}) == [[at, 1], [at, None], [at, 2.5]]


def answering(answer: dict[str, Any]) -> Any:
    """A hook of the hub double that answers `answer`."""
    return lambda body, request: (200, answer)


def test_monitoring_prints_the_figures_of_the_shared_fixtures(tool: Tool, hub: HubFake, account: User) -> None:
    """M6 (`contracts/fixtures/api/monitoring-overview.response/valid/figures.json` and
    `monitoring-series.response/valid/range.json`, which the hub tests produce and the web client renders): the tool
    prints the hub's figures as they came - capacity reasons and use, the load score of each device (ADR-819), network
    rates, the VM of each session, the summary, the window of a range and the rates of a counter - and computes none
    of them. The device at a CPU use of 100 % carries no capacity warning: the CPU is no reason of it any more."""
    org = private_org(hub, account)
    fixture = json.loads(OVERVIEW.read_text())
    views(hub).overview[org] = fixture
    shown = tool.run("monitoring", "--org", org)[1]
    assert shown["summary"] == fixture["summary"] == {"capacity_low": 0, "memory_alarms": 1, "unassigned": 2}
    assert shown["devices"] == fixture["devices"]
    assert (shown["devices"][0]["capacity_low"], shown["devices"][0]["capacity_reasons"]) == (False, [])
    assert shown["devices"][0]["load"] == {
        "score_pct": 100,
        "cpu_pct": 100,
        "memory_pct": 47,
        "measured_at": "2026-12-08T12:00:00.000Z",
        "fresh": True,
        "free": None,
        "free_binding": None,
        "free_shares": {"cpu": None, "memory": None, "disk": None},
    }
    assert all("cpu_use" not in device for device in shown["devices"])
    assert (shown["devices"][0]["latest"]["net_rx_rate"], shown["devices"][0]["latest"]["net_tx_rate"]) == (1000, 2000)
    assert [item["vm_id"] for item in shown["sessions"]] == ["vm-0a000071", None]
    # the hub's shares, its moment of staleness and the share of the context window, printed as they came
    latest = shown["devices"][0]["latest"]
    assert (latest["mem_share"], latest["disk_share"], latest["stale_at"]) == (0.25, 0.25, "2026-12-04T12:01:00.000Z")
    assert shown["vms"][0]["latest"]["guest_mem_available_share"] == 0.125
    assert [item["context_share"] for item in shown["sessions"]] == [0.0703125, None]
    answer = json.loads(RANGE.read_text())
    hub.hooks[("GET", "/v1/monitoring/series")] = lambda body, request: (200, answer)
    argv = ("--entity-kind", "device", "--entity-id", uuid7(), "--metric", "net_rx_rate")
    series = tool.run("monitoring", "--org", org, *argv)[1]
    assert {key: series[key] for key in ("from", "to", "step", "rollup", "points")} == answer
    assert [value for _, value in series["points"]] == [None, 1000, None, 500, None]


def test_monitoring_prints_the_device_capacity_charts(tool: Tool, hub: HubFake, account: User) -> None:
    """The two charts of the monitoring page (08-monitoring.md section 6.3, `web/src/core/monitoring/capacity.ts`): the
    tool prints the shared fixtures the hub tests produce as they came, asks for the chart's default range 24h, leaves
    out malformed points and refuses a malformed device, person, total or window as the web client does."""
    org = private_org(hub, account)
    capacity = json.loads((FIXTURES / "monitoring-capacity.response/valid/basic.json").read_text())
    usage = json.loads((FIXTURES / "monitoring-runner-usage.response/valid/basic.json").read_text())
    nothing = json.loads((FIXTURES / "monitoring-runner-usage.response/valid/nothing-measured.json").read_text())
    hub.hooks[("GET", "/v1/monitoring/capacity")] = answering(capacity)
    hub.hooks[("GET", "/v1/monitoring/runner-usage")] = answering(usage)
    code, shown = tool.run("monitoring", "--org", org, "--capacity")
    assert code == 0, shown
    # a device without a name hint prints it as null, like the web's `nameHint`
    devices = [{"name_hint": None, **device} for device in capacity["devices"]]
    assert shown == {"ok": True, "org_id": org, **capacity, "devices": devices}
    assert [r.query for r in hub.requests if r.path == "/v1/monitoring/capacity"][-1] == {"org": org, "range": "24h"}
    assert shown["device_points"] is True
    # more devices than the chart draws lines for: the hub leaves every device's points out and says so
    many = json.loads((FIXTURES / "monitoring-capacity.response/valid/without-device-points.json").read_text())
    hub.hooks[("GET", "/v1/monitoring/capacity")] = answering(many)
    shown = tool.run("monitoring", "--org", org, "--capacity")[1]
    assert shown == {"ok": True, "org_id": org, **many, "devices": [{"name_hint": None, **d} for d in many["devices"]]}
    assert shown["device_points"] is False
    assert all(d["points"] == [] for d in shown["devices"])
    hub.hooks[("GET", "/v1/monitoring/capacity")] = answering(capacity)
    shown = tool.run("monitoring", "--org", org, "--runner-usage", "--range", "7d")[1]
    assert shown == {"ok": True, "org_id": org, **usage}
    assert [r.query for r in hub.requests if r.path == "/v1/monitoring/runner-usage"][-1] == {"org": org, "range": "7d"}
    # a span the hub has not computed yet is printed as it came; a hub before the field counted the whole window
    pending = json.loads((FIXTURES / "monitoring-runner-usage.response/valid/pending.json").read_text())
    hub.hooks[("GET", "/v1/monitoring/runner-usage")] = answering(pending)
    assert tool.run("monitoring", "--org", org, "--runner-usage")[1] == {"ok": True, "org_id": org, **pending}
    older = {key: value for key, value in usage.items() if key != "pending"}
    hub.hooks[("GET", "/v1/monitoring/runner-usage")] = answering(older)
    assert tool.run("monitoring", "--org", org, "--runner-usage")[1]["pending"] is None
    hub.hooks[("GET", "/v1/monitoring/runner-usage")] = answering(nothing)
    assert tool.run("monitoring", "--org", org, "--runner-usage")[1]["total"]["core_seconds"] is None
    # without --range the chart's default range, as for the capacity
    usage_queries = [r.query for r in hub.requests if r.path == "/v1/monitoring/runner-usage"]
    assert usage_queries[-1] == {"org": org, "range": "24h"}
    # malformed points are left out; a malformed device, person, total or window refuses the answer
    gappy = {**capacity, "points": [*capacity["points"], ["x"], [1, 2]]}
    hub.hooks[("GET", "/v1/monitoring/capacity")] = answering(gappy)
    assert tool.run("monitoring", "--org", org, "--capacity")[1]["points"] == capacity["points"]
    device = capacity["devices"][0]
    for broken in (
        {**capacity, "devices": [{**device, "cpus": -1}]},
        # a device without `cpus` at all, which `parseDevice` refuses as well (`null` is the hub's "not known")
        {**capacity, "devices": [{k: v for k, v in device.items() if k != "cpus"}]},
        {**capacity, "devices": [{**device, "name_hint": 5}]},
        {**capacity, "devices": ["x"]},
        {**capacity, "devices": None},
        {**capacity, "devices_truncated": "no"},
        # `device_points`, a required boolean of the contract (contracts/changes/DEVICE-CAPACITY.md)
        {**capacity, "device_points": "yes"},
        {key: value for key, value in capacity.items() if key != "device_points"},
        {**capacity, "available": None},
        {**capacity, "step": True},
        # `total_missing`, null or an object (contracts/changes/DEVICE-CAPACITY.md)
        {**capacity, "total_missing": []},
        {**capacity, "total_missing": "no_cores"},
    ):
        hub.hooks[("GET", "/v1/monitoring/capacity")] = answering(broken)
        assert tool.run("monitoring", "--org", org, "--capacity")[1]["reason"] == "response_invalid", broken
    # why the total is missing, printed as it came; a hub of before the field sends none, which reads as null
    missing = json.loads((FIXTURES / "monitoring-capacity.response/valid/total-missing-all.json").read_text())
    hub.hooks[("GET", "/v1/monitoring/capacity")] = answering(missing)
    assert tool.run("monitoring", "--org", org, "--capacity")[1]["total_missing"] == missing["total_missing"]
    older = {key: value for key, value in capacity.items() if key != "total_missing"}
    hub.hooks[("GET", "/v1/monitoring/capacity")] = answering(older)
    assert tool.run("monitoring", "--org", org, "--capacity")[1]["total_missing"] is None
    person = usage["people"][0]
    for broken in (
        {**usage, "people": [{**person, "share": 1.5}]},
        {**usage, "people": [{**person, "sessions": -1}]},
        {**usage, "people": [{**person, "workvm_core_seconds": "x"}]},
        {**usage, "people": [{**person, "core_seconds": True}]},
        {**usage, "total": {**usage["total"], "people": None}},
        {**usage, "total": None},
        {**usage, "people": None},
        {**usage, "from": "x"},
        {**usage, "pending": "x"},
        {**usage, "pending": {"from": pending["pending"]["from"]}},
        {**usage, "pending": {"from": 1, "to": pending["pending"]["to"]}},
        {**usage, "pending": {"from": "x", "to": pending["pending"]["to"]}},
    ):
        hub.hooks[("GET", "/v1/monitoring/runner-usage")] = answering(broken)
        assert tool.run("monitoring", "--org", org, "--runner-usage")[1]["reason"] == "response_invalid", broken
    # one chart at a time, never with a series
    for argv in (
        ("--capacity", "--runner-usage"),
        ("--capacity", "--entity-kind", "vm", "--entity-id", "vm-0a1b2c3d", "--metric", "cpu_ratio"),
        ("--runner-usage", "--entity-kind", "session", "--entity-id", uuid7(), "--metric", "cpu_ratio"),
    ):
        assert tool.run("monitoring", "--org", org, *argv)[1]["error"] == "invalid_argument", argv
    assert tool.run("monitoring", "--org", "x", "--capacity")[1]["error"] == "invalid_argument"


def test_monitoring_prints_the_used_device_capacity_per_hour(tool: Tool, hub: HubFake, account: User) -> None:
    """The hourly charts of ADR-1291 (`web/src/core/monitoring/runner-hours.ts`): the tool prints the answer as it came,
    asks for the default range 24h, and refuses a malformed hour, line, rest or answer; one chart at a time."""
    org = private_org(hub, account)
    path = "/v1/monitoring/runner-hours"
    hours = json.loads((FIXTURES / "monitoring-runner-hours.response/valid/basic.json").read_text())
    pending = json.loads((FIXTURES / "monitoring-runner-hours.response/valid/back-fill-pending.json").read_text())
    hub.hooks[("GET", path)] = answering(hours)
    code, shown = tool.run("monitoring", "--org", org, "--runner-hours")
    assert code == 0, shown
    assert shown == {"ok": True, "org_id": org, **hours}
    assert [r.query for r in hub.requests if r.path == path][-1] == {"org": org, "range": "24h"}
    rest = {"count": 3, "total": 12.5, "core_seconds": [10.0, 2.5]}
    hub.hooks[("GET", path)] = answering({**hours, "people_rest": rest})
    assert tool.run("monitoring", "--org", org, "--runner-hours", "--range", "7d")[1]["people_rest"] == rest
    assert [r.query for r in hub.requests if r.path == path][-1] == {"org": org, "range": "7d"}
    hub.hooks[("GET", path)] = answering(pending)
    assert tool.run("monitoring", "--org", org, "--runner-hours")[1] == {"ok": True, "org_id": org, **pending}
    person, kind = hours["people"][0], hours["kinds"][0]
    for broken in (
        {**hours, "hours": [{"start": "x", "core_seconds": 1.0}]},
        {**hours, "hours": [{"start": hours["since"], "core_seconds": -1}]},
        {**hours, "hours": ["x"]},
        {**hours, "hours": None},
        {**hours, "people": None},
        {**hours, "people": [{**person, "total": None}]},
        {**hours, "people": [{**person, "user_id": ""}]},
        {**hours, "people": [{**person, "core_seconds": [1.0]}]},
        {**hours, "people": [{**person, "core_seconds": None}]},
        {**hours, "people": ["x"]},
        {**hours, "kinds": hours["kinds"][:2]},
        {**hours, "kinds": [*hours["kinds"][:2], "x"]},
        {**hours, "kinds": None},
        {**hours, "kinds": [{**kind, "total": "x"}, *hours["kinds"][1:]]},
        {**hours, "since": "x"},
        {**hours, "complete_from": "x"},
        {**hours, "total": -1},
        {**hours, "people_count": None},
        {key: value for key, value in hours.items() if key != "complete_from"},
        {key: value for key, value in hours.items() if key != "total"},
        {**hours, "people_rest": {**rest, "count": 1}},
        {**hours, "people_rest": "x"},
        {**hours, "people_rest": {**rest, "count": None}},
        {**hours, "people_rest": {**rest, "total": None}},
        {**hours, "people_rest": {**rest, "core_seconds": [1.0]}},
    ):
        hub.hooks[("GET", path)] = answering(broken)
        assert tool.run("monitoring", "--org", org, "--runner-hours")[1]["reason"] == "response_invalid", broken
    for argv in (
        ("--runner-hours", "--capacity"),
        ("--runner-hours", "--runner-usage"),
        ("--runner-hours", "--entity-kind", "session", "--entity-id", uuid7(), "--metric", "cpu_ratio"),
    ):
        assert tool.run("monitoring", "--org", org, *argv)[1]["error"] == "invalid_argument", argv


def audit_row(org: str | None, actor: str, **extra: Any) -> dict[str, Any]:
    row = {
        "seq": 1,
        "at": now_ms_text(),
        "actor_id": actor,
        "actor_kind": "user",
        "action": "log.grant",
        "result": "ok",
        "org_id": org,
        "wg_id": None,
        "task_id": None,
        "session_id": None,
        "device_id": None,
        "target_kind": None,
        "target_id": None,
        "detail": {"n": 1},
        "event_id": None,
    }
    return {**row, **extra}


def test_audit(tool: Tool, hub: HubFake, account: User, tmp_path: Path) -> None:
    other, bob, org, wg = reader(tool, hub, tmp_path)
    task = uuid7()
    rows = views(hub).audit
    rows += [
        audit_row(org, account.id),
        audit_row(org, account.id, action="operation.succeeded", task_id=task, wg_id=wg),
        audit_row(org, bob.id, action="task.close"),
        audit_row(None, account.id, action="auth.login"),
        audit_row(None, account.id, action="agent.claim", agent_id=next(iter(hub.agents))),
        audit_row(org, account.id, detail={"bad": [1]}),
    ]
    code, mine = tool.run("audit")
    assert code == 0, mine
    assert [row["action"] for row in mine["rows"]] == ["agent.claim", "auth.login"]
    shown = tool.run("audit", "--org", org)[1]
    assert [row["action"] for row in shown["rows"]] == ["task.close", "operation.succeeded", "log.grant"]
    filtered = tool.run("audit", "--org", org, "--action", "operation", "--task", task, "--wg", wg)[1]
    assert [row["action"] for row in filtered["rows"]] == ["operation.succeeded"]
    # a row of a task with the link of its page, a row of no task without (`agent_platform.weblinks`)
    assert {row["action"]: row["url"] for row in shown["rows"]} == {
        "task.close": None,
        "operation.succeeded": f"{hub.origin}/o/{org}/t/{task}",
        "log.grant": None,
    }
    by = tool.run("audit", "--org", org, "--actor", bob.id, "--before", "c")[1]
    assert [row["action"] for row in by["rows"]] == ["task.close"]
    # a member sees own rows and rows of readable workgroups only
    assert [row["action"] for row in other.run("audit", "--org", org)[1]["rows"]] == [
        "task.close",
        "operation.succeeded",
    ]
    verified = tool.run("audit", "--org", org, "--verify")[1]
    assert (verified["ok"], verified["head"]["seq"], verified["checkpoint"]) == (True, 6, None)
    assert verified["state"] == "intact"
    assert verified["verified"] == {"seq": 6, "hash": "0" * 64, "at": None}
    assert (verified["unverified"], verified["broken_seq"], verified["swept"]) == (0, None, None)
    # an older hub sends no stored verification: the tool names each field null
    hub.hooks[("GET", f"/v1/orgs/{org}/audit/verify")] = lambda body, request: (
        200,
        {"ok": True, "head": {"seq": 6, "hash": "0" * 64}, "checkpoint": None},
    )
    older = tool.run("audit", "--org", org, "--verify")[1]
    assert [older[name] for name in ("state", "verified", "unverified", "broken_seq", "swept")] == [None] * 5
    del hub.hooks[("GET", f"/v1/orgs/{org}/audit/verify")]
    assert other.run("audit", "--org", org, "--verify")[1]["hub_error"] == "not_found"
    for argv in (("--verify",), ("--action", "x"), ("--org", org, "--action", "Bad"), ("--org", org, "--wg", "x")):
        assert tool.run("audit", *argv)[1]["error"] == "invalid_argument", argv
    assert tool.run("audit", "--org", org, "--action", "a" * 97)[1]["error"] == "invalid_argument"
    hub.hooks[("GET", f"/v1/orgs/{org}/audit/verify")] = lambda body, request: (200, {"ok": "yes", "head": {}})
    assert tool.run("audit", "--org", org, "--verify")[1]["reason"] == "response_invalid"
    hub.hooks[("GET", "/v1/me/audit")] = lambda body, request: (200, {"rows": [{"seq": 1}], "next_before": "n"})
    assert tool.run("audit")[1] == {"ok": True, "org_id": None, "rows": [], "next_before": "n"}


def test_audit_asks_for_no_more_rows_than_the_limit_and_pages_on_without_a_gap(
    tool: Tool, hub: HubFake, account: User, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`--limit N` is the hub's page (1 to `AUDIT_PAGE`), so `next_before` goes on behind the last row shown, nothing is
    cut (`limited`) and only the main agents of the rows shown are named."""
    _other, _bob, org, wg = reader(tool, hub, tmp_path)
    path = f"/v1/orgs/{org}/audit"
    mains = [uuid7() for _ in range(5)]
    for number, main in enumerate(mains, 1):
        views(hub).audit.append(audit_row(org, main, actor_kind="main_agent", action=f"a.{'x' * number}", wg_id=wg))
        views(hub).agent_actors[main] = {
            "task_id": uuid7(),
            "number": number,
            "agent_path": None,
            "parent_session_id": None,
        }
    named: list[object] = []
    monkeypatch.setattr(inbox, "_main_text", lambda _account, _org, _wg, agent: named.append(agent["number"]))

    def sent() -> list[str]:
        return [request.query["limit"] for request in hub.requests if request.path == path]

    shown: list[str] = []
    before: tuple[str, ...] = ()
    pages = 0
    while pages < 5:
        code, page = tool.run("audit", "--org", org, "--limit", "2", *before)
        assert code == 0, page
        assert "limited" not in page
        shown += [row["actor_id"] for row in page["rows"]]
        pages += 1
        assert len(named) == len(shown)  # one read of names per main agent shown, none for the rows behind the page
        if page["next_before"] is None:
            break
        before = ("--before", page["next_before"])
    assert (pages, shown) == (3, mains[::-1])
    assert sent() == ["2", "2", "2"]
    # without the option, and above the bound, the page is `AUDIT_PAGE`; the account audit takes the option as well
    assert len(tool.run("audit", "--org", org)[1]["rows"]) == 5
    assert len(tool.run("audit", "--org", org, "--limit", "500")[1]["rows"]) == 5
    assert sent()[3:] == [str(inbox.AUDIT_PAGE)] * 2
    views(hub).audit += [audit_row(None, account.id, action="auth.login") for _ in range(2)]
    mine = tool.run("audit", "--limit", "1")[1]
    assert (len(mine["rows"]), mine["next_before"]) == (1, "1")
    # refused before the hub is asked
    asked = len(hub.requests)
    for argv in (("--limit", "0"), ("--limit=-1",), ("--org", org, "--verify", "--limit", "0")):
        assert tool.run("audit", *argv)[1]["error"] == "invalid_argument", argv
    assert not [request for request in hub.requests[asked:] if "/audit" in request.path]


def test_audit_keeps_the_cursor_of_a_page_with_fewer_rows_than_asked_for(
    tool: Tool, hub: HubFake, account: User
) -> None:
    """The hub may end a page early, even without a row, while more follow: its cursor is shown. A hub that sent more
    rows than asked for is cut as every list, without a cursor that would skip the rows left out."""
    row = audit_row(None, account.id, action="auth.login")
    pages: list[list[dict[str, Any]]] = [[], [row], [row, row, row]]
    hub.hooks[("GET", "/v1/me/audit")] = lambda body, request: (200, {"rows": pages.pop(0), "next_before": "n"})
    empty = tool.run("audit", "--limit", "2")[1]
    assert (empty["rows"], empty["next_before"], "limited" in empty) == ([], "n", False)
    short = tool.run("audit", "--limit", "2")[1]
    assert (len(short["rows"]), short["next_before"], "limited" in short) == (1, "n", False)
    long = tool.run("audit", "--limit", "2")[1]
    assert (len(long["rows"]), long["next_before"], long["limited"]) == (2, None, {"rows": 3})


def test_audit_time_window(tool: Tool, hub: HubFake, account: User, tmp_path: Path) -> None:
    """`--from`/`--to` go to the hub as header times; the hub applies them (rule E-58), the tool filters nothing."""
    _other, _bob, org, _wg = reader(tool, hub, tmp_path)
    views(hub).audit += [
        audit_row(org, account.id, action="a.early", at="2026-11-21T11:59:59.999Z"),
        audit_row(org, account.id, action="a.start", at="2026-11-21T12:00:00.000Z"),
        audit_row(org, account.id, action="a.end", at="2026-11-21T12:59:59.999Z"),
        audit_row(org, account.id, action="a.late", at="2026-11-21T13:00:00.000Z"),
        audit_row(None, account.id, action="auth.login", at="2026-11-21T12:30:00.000Z"),
    ]
    window = ("--from", "2026-11-21T13:00:00+01:00", "--to", "2026-11-21T12:59:59.999Z")
    code, shown = tool.run("audit", "--org", org, "--action", "a", *window)
    assert code == 0, shown
    assert [row["action"] for row in shown["rows"]] == ["a.end", "a.start"]
    sent = next(request for request in reversed(hub.requests) if request.path == f"/v1/orgs/{org}/audit")
    assert (sent.query["from"], sent.query["to"]) == ("2026-11-21T12:00:00.000Z", "2026-11-21T12:59:59.999Z")
    # the account audit takes the window without an org
    assert [row["action"] for row in tool.run("audit", "--from", "2026-11-21T12:00:00Z")[1]["rows"]] == ["auth.login"]
    assert tool.run("audit", "--to", "2026-11-21T12:00:00Z")[1]["rows"] == []
    for bad in ("yesterday", "2026-11-21T12:00:00", "0001-01-01T00:00:00+01:00"):
        assert tool.run("audit", "--org", org, "--from", bad)[1]["error"] == "invalid_argument", bad
    # a time whose UTC form lies outside the years 1-9999 is refused, not an error of the tool
    refused = tool.run("audit", "--org", org, "--to", "9999-12-31T23:59:59-01:00")[1]
    assert (refused["error"], refused.get("reason")) == ("invalid_argument", "time_invalid")
    # the last millisecond a time can name is a valid `to` that bounds nothing
    assert len(tool.run("audit", "--org", org, "--action", "a", "--to", "9999-12-31T23:59:59.999Z")[1]["rows"]) == 4
