"""The agent tool's shared refusal of work management against the real hub (ADR-906 section 11, work package WM-01):
a paired agent calls a route the hub does not serve - the answer of a hub with work management switched off, and of
one that does not have the route yet - and ends with the sentence; a route the hub serves answers through the same
call, with the per-reader object of a hub that has the feature on."""

from __future__ import annotations

import pytest

from agent_platform import work
from agent_platform.account import Account
from agent_platform.errors import NEXT_FOR_REASON, PlatformError
from agent_platform.state import Home

from .support import RealHub, pair, person, run_ok


def test_the_refusal_and_a_served_route(real: RealHub) -> None:
    ada = person(real, "Ada")
    pair(real, ada)
    org = str(run_ok(ada.tool, "org", "create", "--name", "Acme", "--display-name", "Ada")["org_id"])
    wg = str(run_ok(ada.tool, "wg", "create", "--org", org, "--name", "Research")["wg_id"])
    task = str(run_ok(ada.tool, "task", "capture", "--wg", wg, "--title", "Plan the sprint")["task_id"])
    account = Account.open(Home.from_env(ada.tool.env))

    try:
        # the real hub is a local one: work management is on (`features.json`), and the two task answers carry
        # the reader
        assert real.harness.config.features.environment == "local"
        assert work.call(account, "GET", f"/v1/tasks/{task}")["reader"] == {"task_id": task}
        assert work.call(account, "GET", f"/v1/workgroups/{wg}/tasks")["readers"] == [{"task_id": task}]

        # a route of work management this hub does not serve: its `404` is the refusal with the sentence
        for method, path, body in (
            ("GET", f"/v1/orgs/{org}/boards", None),
            ("GET", f"/v1/orgs/{org}/boards?limit=10", None),
            ("GET", f"/v1/orgs/{org}/topics/{task}/timeline?from=2026-12-01&to=2026-12-31", None),
            ("POST", f"/v1/orgs/{org}/boards?dry_run=1", {"name": "x"}),
            ("GET", f"/v1/tasks/{task}/transitions", None),
            ("POST", "/v1/tasks/rank", {"task_ids": [task]}),
        ):
            with pytest.raises(PlatformError) as error:
                work.call(account, method, path, body)
            assert error.value.to_json() == {
                "ok": False,
                "error": "hub_refused",
                "reason": "work_management_off",
                "next": NEXT_FOR_REASON[("hub_refused", "work_management_off")],
            }
        # a route the hub serves still refuses a parameter it does not declare, and that refusal stays what it is
        with pytest.raises(PlatformError) as served:
            work.call(account, "GET", f"/v1/tasks/{task}?limit=1")
        assert (served.value.fields.get("hub_error"), served.value.fields.get("reason")) == ("request_invalid", None)
    finally:
        account.close()  # its hub client's loop and threads end with the test
    # the same answer through the tool's own command line: the hub's `404`, which `work.call` turns into the sentence
    code, refused = ada.tool.run("api", "GET", f"/v1/orgs/{org}/boards")
    assert (code, refused["error"], refused["hub_error"]) == (1, "hub_refused", "not_found")
    code, refused = ada.tool.run("api", "GET", f"/v1/orgs/{org}/boards?limit=10")
    assert (code, refused["error"], refused["hub_error"]) == (1, "hub_refused", "not_found")
