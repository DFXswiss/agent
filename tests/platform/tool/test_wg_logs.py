"""U-TOOL (ADR-775 section 3): `agent-platform wg logs` - an admin releases a workgroup for production logs, and its
readers see the release and the log queries of its sessions (the hub's `GET`/`PUT /v1/workgroups/{wg}/logs`)."""

from __future__ import annotations

from .conftest import Tool
from .hubfake import HubFake, User
from .seeding import default_wg

QUERY = {"operation_id": "x", "query": '{app="api"}', "outcome": "ok", "entries": 3}


def test_release_and_show(tool: Tool, hub: HubFake, account: User) -> None:
    wg = default_wg(hub, account)
    shown = tool.run("wg", "logs", "--wg", wg)[1]
    assert (shown["wg_id"], shown["released"], shown["queries"]) == (wg, False, [])
    on = tool.run("wg", "logs", "--wg", wg, "--on")[1]
    assert (on["wg_id"], on["released"], on["set_by"]) == (wg, True, account.id)
    hub.log_queries[wg] = [QUERY]
    shown = tool.run("wg", "logs", "--wg", wg)[1]
    assert (shown["released"], shown["configured"], shown["queries"]) == (True, True, [QUERY])
    off = tool.run("wg", "logs", "--wg", wg, "--off")[1]
    assert (off["released"], off["set_by"]) == (False, None)
    assert hub.logs_released == {}


def test_wrong_input_and_refusals(tool: Tool, hub: HubFake, account: User) -> None:
    wg = default_wg(hub, account)
    assert tool.run("wg", "logs", "--wg", "x")[1]["error"] == "invalid_argument"
    assert tool.run("wg", "logs", "--wg", wg, "--on", "--off")[0] != 0
    hub.logs_refusal = (403, {"error": "forbidden"})
    assert tool.run("wg", "logs", "--wg", wg, "--on")[1]["error"] == "hub_refused"
