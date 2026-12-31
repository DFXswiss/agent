"""A save of the workgroup settings by a paired agent and the publication of its merge constraints against the real hub
(ADR-1316 D-7): the hub takes the constraints of an event the person's agent signed, for every command that saves, and
`wg settings publish` repairs a save whose publication was lost, without another settings event."""

from __future__ import annotations

from typing import Any

import pytest

from agent_platform import wgsettings
from agent_platform.account import Account
from agent_platform.errors import PlatformError

from .support import RealHub, pair, person, run_ok


def test_a_connected_agent_publishes_what_it_saves(real: RealHub, monkeypatch: pytest.MonkeyPatch) -> None:
    ada = person(real, "Ada")
    pair(real, ada)
    org = str(
        run_ok(ada.tool, "org", "create", "--session-vm-cpus", "4", "--name", "Acme", "--display-name", "Ada")["org_id"]
    )
    wg = str(run_ok(ada.tool, "wg", "create", "--session-vm-cpus", "4", "--org", org, "--name", "Research")["wg_id"])
    path = f"/v1/workgroups/{wg}/merge-constraints"

    def kept() -> dict[str, Any]:
        answer: dict[str, Any] = run_ok(ada.tool, "api", "GET", path)["answer"]
        return answer

    for command in (
        ("repos", "allow", "--repo", "acme/app", "--repo", "acme/lib"),
        ("repos", "disallow", "--repo", "acme/lib"),
        ("wg", "settings", "--merge-checks-green", "true"),
    ):
        saved = run_ok(ada.tool, *command, "--wg", wg)
        assert saved["merge_constraints"] == {"state": "current", "scope_seq": saved["seq"], "newest_seq": saved["seq"]}
        row = kept()["constraints"]
        assert (row["scope_seq"], row["current"], row["disputed"]) == (saved["seq"], True, False)
    # every publication of the next save is lost: the command fails and names the stored event
    real_call = Account.call

    def lost(self: Account, method: str, target: str, body: object | None = None) -> dict[str, Any]:
        if (method, target) == ("PUT", path):
            raise PlatformError("hub_unreachable")
        return real_call(self, method, target, body)

    with monkeypatch.context() as patched:
        patched.setattr(wgsettings, "SLEEP", lambda _seconds: None)
        patched.setattr(Account, "call", lost)
        code, failed = ada.tool.run("repos", "allow", "--wg", wg, "--repo", "acme/new")
    assert (code, failed["error"], failed["reason"]) == (1, "constraints_unpublished", "hub_unreachable")
    assert run_ok(ada.tool, "wg", "settings", "--wg", wg)["merge_constraints"]["state"] == "stale"
    again = run_ok(ada.tool, "wg", "settings", "publish", "--wg", wg)
    assert (again["seq"], again["event_id"]) == (failed["seq"], failed["event_id"])
    after = kept()
    assert (after["newest_seq"], after["constraints"]["current"]) == (failed["seq"], True)
    assert after["constraints"]["merge_criteria"]["checks_green"] is True
