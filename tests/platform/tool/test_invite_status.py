"""The inviter's invitation status in the agent tool (KOR-36, ADR-073, 03-api.md section 4.2): `org show` prints the
hub's `status` and `accepted_by` and computes none of its own. The shared fixture
`contracts/fixtures/api/org-invites-list.response/valid/statuses.json` is the same hub answer the hub test checks
against `status_of` and the web test renders: the tool prints the same statuses for it as the web client shows. The
one check the tool keeps is the zero-trust check against the verified log (`orgs.log_confirms`)."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

from agent_platform import orgs
from agent_platform.account import Account, Names
from agent_platform.state import Home
from agent_runner.crypto.ids import uuid7
from agent_runner.crypto.log.state import Invite, OrgState, Principal

from .conftest import Tool
from .hubfake import HubFake, User

FIXTURE = Path(__file__).resolve().parents[3] / "contracts/fixtures/api/org-invites-list.response/valid/statuses.json"
# what the web client shows for the fixture (web/tests/ui/invite-status-fixture.test.tsx), newest first
SHOWN = [
    ("AQEBAQEBAQEBAQEBAQEBAQ", "open"),
    ("AgICAgICAgICAgICAgICAg", "opened"),
    ("AwMDAwMDAwMDAwMDAwMDAw", "registered"),
    ("BAQEBAQEBAQEBAQEBAQEBA", "settled"),
    ("BQUFBQUFBQUFBQUFBQUFBQ", "accepted"),
]
SETTLED_BY = "0193000b-0000-7000-8000-00000000000b"
ACCEPTED_BY = "0193000c-0000-7000-8000-00000000000c"


def answer() -> dict[str, Any]:
    return cast(dict[str, Any], json.loads(FIXTURE.read_text()))


def log_of(rows: list[dict[str, Any]]) -> OrgState:
    """The verified log that goes with the hub's rows: every invitation at its `log_seq`, an accept (seq 100 + log_seq)
    that admitted `used_by`, an `invite_revoke` (seq 200 + log_seq), the settled account admitted directly."""
    invites: dict[str, Invite] = {}
    principals: dict[str, Principal] = {}
    for row in rows:
        seq = int(row["log_seq"])
        used = row["used_by"]
        invites[row["invite_id"]] = Invite(
            invite_id=row["invite_id"],
            pk_inv="pk",
            kind=row["kind"],
            role="member" if row["kind"] == "user" else None,
            wgs={},
            expires=row["expires_at"],
            seq=seq,
            revoked_seq=None if row["revoked_at"] is None else 200 + seq,
            accepted_seq=None if used is None else 100 + seq,
        )
        if used is not None:
            principals[used] = Principal(used, "user", "member", "k", "s", joined_seq=100 + seq)
        if row["status"] == "settled":
            principals[row["accepted_by"]] = Principal(row["accepted_by"], "user", "member", "k", "s", joined_seq=300)
    return stub(invites, principals)


def stub(invites: dict[str, Invite], principals: dict[str, Principal]) -> OrgState:
    """A verified log state with these invitations and principals (`member` as `OrgState.member`: active only)."""

    def member(principal: str) -> Principal | None:
        found = principals.get(principal)
        return found if found is not None and found.active else None

    return cast(OrgState, SimpleNamespace(invites=invites, principals=principals, member=member))


def states(tool: Tool, hub: HubFake, served: dict[str, Any], state: OrgState) -> list[dict[str, Any]]:
    org = uuid7()
    hub.hooks[("GET", f"/v1/orgs/{org}/invites")] = lambda body, request: (200, served)
    names = Names(invitations={SHOWN[0][0]: {"name": "Dora", "by": "x"}})
    return orgs.invite_states(Account.open(Home.from_env(tool.env)), org, state, names)


def test_the_tool_prints_the_hubs_status_of_the_shared_fixture(tool: Tool, hub: HubFake, account: User) -> None:
    served = answer()
    rows = states(tool, hub, served, log_of(served["invites"]))
    assert [(row["invite_id"], row["status"]) for row in rows] == SHOWN
    by_id = {row["invite_id"]: row for row in rows}
    assert (by_id[SHOWN[4][0]]["accepted_by"], by_id[SHOWN[4][0]]["registered_user"]) == (ACCEPTED_BY, None)
    assert (by_id[SHOWN[3][0]]["accepted_by"], by_id[SHOWN[3][0]]["registered_user"]) == (None, SETTLED_BY)
    assert by_id[SHOWN[1][0]]["opened_at"] == "2026-11-21T13:00:00.000Z"
    assert (by_id[SHOWN[0][0]]["name"], by_id[SHOWN[0][0]]["role"]) == ("Dora", "member")
    assert by_id[SHOWN[0][0]]["expires"] == "2026-11-24T12:00:00.000Z"


def test_rows_the_verified_log_does_not_confirm_are_left_out(tool: Tool, hub: HubFake, account: User) -> None:
    served = answer()
    state = log_of(served["invites"])
    rows = served["invites"]
    # a row the log does not know, a device invitation, a user row of the log's device invitation, a row without a
    # status (an older hub) and an entry that is no row
    forged = {**copy.deepcopy(rows[0]), "invite_id": "CgoKCgoKCgoKCgoKCgoKCg"}
    device = {**copy.deepcopy(rows[1]), "kind": "device"}
    other_kind = {**copy.deepcopy(rows[8]), "kind": "user"}
    no_status = {key: value for key, value in rows[2].items() if key != "status"}
    # `accepted` without the log's accept, or naming another member than the one the accept admitted
    not_accepted = {**copy.deepcopy(rows[0]), "status": "accepted", "accepted_by": ACCEPTED_BY}
    wrong_member = {**copy.deepcopy(rows[4]), "accepted_by": SETTLED_BY}
    # an open status of an invitation the log has revoked
    revoked_open = {**copy.deepcopy(rows[5]), "status": "open"}
    # `settled` by an account that is no member of the log, by nobody, by a device or by a removed member
    device_id, removed_id = uuid7(), uuid7()
    principals = {
        **state.principals,
        device_id: Principal(device_id, "device", "device", "k", "s", joined_seq=301),
        removed_id: Principal(removed_id, "user", "member", "k", "s", joined_seq=302, removed_seq=303),
    }
    with_others = stub(dict(state.invites), principals)
    settled = [{**copy.deepcopy(rows[3]), "accepted_by": by} for by in (uuid7(), None, device_id, removed_id)]
    for row in (forged, device, other_kind, no_status, not_accepted, wrong_member, revoked_open, "x", *settled):
        assert states(tool, hub, {"invites": [row]}, with_others) == [], row
    # the principal of the accept left and joined again: the log no longer names it at the accept's seq
    principals = {**state.principals, ACCEPTED_BY: Principal(ACCEPTED_BY, "user", "member", "k", "s", joined_seq=999)}
    rejoined = stub(dict(state.invites), principals)
    assert [row["status"] for row in states(tool, hub, {"invites": [rows[4]]}, rejoined)] == ["accepted"]
    # ... or nobody, but never one the log does not know
    nobody = {**copy.deepcopy(rows[4]), "accepted_by": None}
    assert [row["status"] for row in states(tool, hub, {"invites": [nobody]}, rejoined)] == ["accepted"]
    stranger = {**copy.deepcopy(rows[4]), "accepted_by": str(uuid7())}
    assert states(tool, hub, {"invites": [stranger]}, rejoined) == []
