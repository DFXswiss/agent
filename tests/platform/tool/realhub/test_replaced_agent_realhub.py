"""Records of an earlier agent against the real hub (ADR-082 sections 9.5 and 9.14, ADR-432; the incident of
2026-12-02): an agent writes further records (a subscription, a mailbox, a GitHub account), and two new pairings on the
same computer (or one on another computer) add further agents next to it, and

- the pairing guard refuses the second `pair` until it is asked for on purpose, with a reason that is kept;
- a new pairing revokes nobody at the hub (ADR-432): every agent stays active, so nothing is orphaned, no rotation of
  `CK` is owed and the newest agent writes the next version of what an earlier one wrote;
- the records of an agent that was revoked are never re-signed.

Records an agent replaced before ADR-432 wrote (the repair by `credentials rotate --force` and the automatic steps) are
covered by `tests/platform/tool/test_resign.py`: the hub refuses an agent entry that replaces another one today.

Every write and every rotation is checked by the hub's own code on PostgreSQL; the tool verifies the logs itself."""

from __future__ import annotations

import dataclasses
import json
from datetime import UTC, datetime
from typing import Any

import pytest

from agent_platform import credentials, mailboxes, subaddresses, subscriptions
from agent_platform.account import Account
from agent_platform.errors import PlatformError
from agent_platform.hub import segment
from agent_platform.state import Home
from agent_runner.crypto.credential import new_header, seal_credential
from agent_runner.crypto.encoding import body_json, format_time
from agent_runner.crypto.ids import uuid7
from tests.platform.hub.subscriptions.outcome_support import seen
from tests.platform.tool.conftest import make_tool

from .support import STEP_CONFIRMATION_OFF, Person, RealHub, pair, person, run_ok

GITHUB = {
    "token": "ghp_example",
    "login": "example-bot",
    "user_id": 7,
    "scopes": ["repo"],
    "created_at": "2026-11-24T08:00:00.000Z",
    "source": "token",
}
MAILBOX = {"imap_host": "imap.example.com", "imap_port": 993, "imap_user": "bot@example.com", "imap_password": "pw"}


def account_of(who: Person) -> Account:
    return Account.open(Home.from_env(who.tool.env))


def github_identity(account: Account, login: str) -> str:
    """A personal GitHub account record written by the account's actor (version 1 under the newest `CK`)."""
    record_id = uuid7()
    epoch, key = account.cred_key()
    fields = new_header(
        id=record_id,
        owner=account.user_id,
        kind="github",
        version=1,
        epoch=epoch,
        author=account.actor,
        ts=format_time(datetime.now(UTC)),
    )
    record = seal_credential(key, fields, body_json({**GITHUB, "login": login}), account.signer.sig)
    put = {"owner_id": account.user_id, "record": record, "expected_version": 0}
    account.call("PUT", f"/v1/github-identities/{segment(record_id)}", put)
    return record_id


def one_subscription(account: Account, note: str) -> str:
    """A subscription "Team" of the account's user, as a logout leaves it (no token), written by the account's actor
    with its address sealed for the owner (version 1 under the newest `CK`; ADR-1892 section 6e). It does not serve the
    user's own sessions."""
    record_id, email = uuid7(), "team@example.com"
    epoch, key = account.cred_key()
    named = subaddresses.address_fields(
        account,
        subaddresses.SealedFor(record_id, account.user_id, epoch, key),
        email,
        further=subaddresses.own_orgs(account),
    )
    body = {"email": email, "kind": "oauth_login", "name": "Team", "note": note, "own_sessions": False}
    subscriptions._seal_put(account, record_id, 0, body, {epoch: key}, named=named)
    return record_id


def write_records(real: RealHub, who: Person) -> dict[str, str]:
    """What the person's current agent writes: a subscription ("measure only"), a primary and a further
    mailbox and a primary and a further GitHub account; the IDs of the further ones."""
    account = account_of(who)
    try:
        sub = one_subscription(account, "measure only")
        mailboxes.create(account, {**MAILBOX, "email": "first@example.com", "name": "first"})
        mailbox = mailboxes.create(account, {**MAILBOX, "email": "second@example.com", "name": "second"})["mailbox_id"]
        github_identity(account, "example-primary")
        identity = github_identity(account, "example-further")
    finally:
        account.close()
    seen(real.harness)  # no device measures the subscription here, and only a record with an outcome is listed
    return {"subscription": sub, "mailbox": mailbox, "github": identity}


def entries(document: dict[str, Any], key: str) -> dict[str, dict[str, Any]]:
    return {item["id"]: item for item in document[key]}


def identities(who: Person) -> dict[str, dict[str, Any]]:
    return {item["id"]: item for item in run_ok(who.tool, "github", "accounts")["identities"]}


def test_a_new_pairing_on_the_same_computer_orphans_nothing(real: RealHub) -> None:
    carol = person(real, "Carol")
    pair(real, carol)
    first = carol.agent_id
    ids = write_records(real, carol)
    # the second `pair` on this computer is refused: nothing reaches the hub, the agent stays
    refused = carol.tool.run("pair", "--hub", real.origin, "--name", "Claude Code")[1]
    assert (refused["error"], refused["agent_id"]) == ("already_paired", first)
    assert {row["agent_id"]: row["state"] for row in run_ok(carol.tool, "agents", "list")["agents"]} == {
        first: "active"
    }
    # on purpose, twice within a minute as on 2026-12-02: generation 1 by 2, 2 by 3
    pair(real, carol, "--replace", "--reason", "the state directory was emptied")
    second = carol.agent_id
    pair(real, carol, "--replace", "--reason", "paired again")
    third = carol.agent_id
    journal = [json.loads(line) for line in (carol.tool.home / "replacements.jsonl").read_text().splitlines()]
    assert [(line["replaced"], line["agent_id"], line["reason"]) for line in journal] == [
        (first, second, "the state directory was emptied"),
        (second, third, "paired again"),
    ]
    # every agent stays active at the hub (ADR-432): only the local state of this computer was replaced
    agents = {row["agent_id"]: row["state"] for row in run_ok(carol.tool, "agents", "list")["agents"]}
    assert agents == {first: "active", second: "active", third: "active"}
    real.fleet.platform.ensure_root()  # a rotation would read the platform log (decertified devices)
    # what the first agent wrote verifies for the third, nothing is owed and nothing is re-signed
    assert {item["status"] for item in run_ok(carol.tool, "credentials", "list")["credentials"]} == {"verified"}
    assert "upkeep" not in run_ok(carol.tool, "status")
    assert run_ok(carol.tool, "credentials", "rotate")["status"] == "not_owed"
    listed = entries(run_ok(carol.tool, "subscriptions", "list"), "subscriptions")[ids["subscription"]]
    assert (listed["name"], listed["note"], listed["use"]) == ("Team", "measure only", {"pool": False, "orgs": []})
    # the newest agent writes the next version
    assert run_ok(carol.tool, "subscriptions", "note", "--id", ids["subscription"], "--note", "reviews")["version"] == 2
    assert {item["status"] for item in run_ok(carol.tool, "mailbox", "list")["mailboxes"]} == {"verified"}
    assert identities(carol)[ids["github"]]["status"] == "verified"


def test_a_replacement_from_another_computer_orphans_nothing_either(real: RealHub) -> None:
    """The new pairing on a second computer (ADR-082 section 9.14, decision B "never orphan"; ADR-432): the first agent
    stays active next to it, so what it wrote verifies on the second computer, nothing is owed and nothing is
    re-signed."""
    gus = person(real, "Gus")
    pair(real, gus)
    first = gus.agent_id
    ids = write_records(real, gus)
    moved = dataclasses.replace(gus, tool=make_tool(real.root / "gus-second"))
    pair(real, moved)  # nothing is paired on the second computer: no --replace needed
    agents = {row["agent_id"]: row["state"] for row in run_ok(moved.tool, "agents", "list")["agents"]}
    assert agents == {first: "active", moved.agent_id: "active"}
    real.fleet.platform.ensure_root()
    assert "upkeep" not in run_ok(moved.tool, "status")
    assert not (moved.tool.home / "replacements.jsonl").exists()  # nothing was replaced on this computer
    repaired = run_ok(moved.tool, "credentials", "rotate")
    assert repaired["status"] == "not_owed"
    assert not {"subscriptions_resealed", "mailboxes_resealed"} & set(repaired)
    listed = entries(run_ok(moved.tool, "subscriptions", "list"), "subscriptions")[ids["subscription"]]
    assert (listed["status"], listed["name"]) == ("not_logged_in", "Team")
    assert entries(run_ok(moved.tool, "mailbox", "list"), "mailboxes")[ids["mailbox"]]["status"] == "verified"
    assert identities(moved)[ids["github"]]["status"] == "verified"


@pytest.mark.parametrize("switches", [STEP_CONFIRMATION_OFF], ids=["step-confirmation-off"])  # not the confirmation
def test_further_records_of_a_revoked_agent_are_never_re_signed(real: RealHub) -> None:
    """A revocation, not a replacement: the further records the agent wrote stay unverifiable, with no repair named.
    The primary records follow the rotation's rule of ADR-082 section 9.5, which section 9.14 leaves as it is: they are
    re-signed like those of every former agent of the user."""
    erin = person(real, "Erin")
    pair(real, erin)
    revoked = erin.agent_id
    ids = write_records(real, erin)
    # the agent leaves every log itself
    assert run_ok(erin.tool, "agents", "revoke", "--id", revoked)["this_agent_revoked"] is True
    pair(real, erin)  # nothing is paired here any more: no --replace needed
    # nothing is written over a primary record the disconnected agent wrote: the rotation re-signs it (section 9.5)
    account = account_of(erin)
    try:
        with pytest.raises(PlatformError) as caught:
            credentials.put_record(account, "mailbox", {"unused": True})
        assert (caught.value.code, caught.value.fields) == ("hub_refused", {"reason": "author_not_writer"})
    finally:
        account.close()
    real.fleet.platform.ensure_root()
    rotated = run_ok(erin.tool, "status")["upkeep"]["credentials"]
    assert (rotated["status"], rotated["records"]) == ("rotated", 2)  # the primary mailbox and GitHub account
    assert not {"subscriptions_resealed", "mailboxes_resealed", "github_resealed"} & set(rotated)
    forced = run_ok(erin.tool, "credentials", "rotate", "--force")
    assert not {"subscriptions_resealed", "mailboxes_resealed", "github_resealed"} & set(forced)
    assert {item["status"] for item in run_ok(erin.tool, "credentials", "list")["credentials"]} == {"verified"}
    listed = entries(run_ok(erin.tool, "subscriptions", "list"), "subscriptions")[ids["subscription"]]
    assert (listed["status"], listed["code"]) == ("unverifiable", "author_not_writer")
    assert "next" not in listed
    mailbox = entries(run_ok(erin.tool, "mailbox", "list"), "mailboxes")[ids["mailbox"]]
    assert (mailbox["status"], "next" in mailbox) == ("unverifiable", False)
    github = identities(erin)[ids["github"]]
    assert (github["status"], "next" in github) == ("unverifiable", False)
