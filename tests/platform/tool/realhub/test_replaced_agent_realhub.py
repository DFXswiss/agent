"""Records of a replaced agent against the real hub (ADR-082 sections 9.5 and 9.14; the incident of 2026-12-02): an
agent writes further records (a subscription, a mailbox, a GitHub account), two new pairings on the same computer
replace it (generation 1 by 2, 2 by 3), and

- the pairing guard refuses the second `pair` until it is asked for on purpose, with a reason that is kept;
- the rotation of `CK` the replacement owes re-signs every record the replaced agent wrote, so nothing is orphaned and
  the successor writes the next version;
- records left behind by a rotation without that step (as before the fix) are `unverifiable` `author_not_writer`
  (no name, no use: never usable), every write over them is refused, and `credentials rotate --force` repairs them;
- the records of an agent that was revoked (not replaced) are never re-signed.

Every write and every rotation is checked by the hub's own code on PostgreSQL; the tool verifies the logs itself."""

from __future__ import annotations

import dataclasses
import json
from datetime import UTC, datetime
from typing import Any

import pytest

from agent_platform import credentials, credkey, mailboxes, subscriptions
from agent_platform.account import Account
from agent_platform.errors import PlatformError
from agent_platform.hub import segment
from agent_platform.resign import REPAIR
from agent_platform.state import Home
from agent_runner.crypto.credential import new_header, seal_credential
from agent_runner.crypto.encoding import body_json, format_time
from agent_runner.crypto.ids import uuid7
from tests.platform.tool.conftest import make_tool

from .support import Person, RealHub, pair, person, run_ok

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


def write_records(who: Person) -> dict[str, str]:
    """What the person's current agent writes: a further subscription ("measure only"), a primary and a further
    mailbox and a primary and a further GitHub account; the IDs of the further ones."""
    account = account_of(who)
    try:
        sub = uuid7()
        subscriptions._create(account, sub, {"name": "Team", "note": "measure only"})
        mailboxes.create(account, {**MAILBOX, "email": "first@example.com", "name": "first"})
        mailbox = mailboxes.create(account, {**MAILBOX, "email": "second@example.com", "name": "second"})["mailbox_id"]
        github_identity(account, "example-primary")
        identity = github_identity(account, "example-further")
    finally:
        account.close()
    return {"subscription": sub, "mailbox": mailbox, "github": identity}


def entries(document: dict[str, Any], key: str) -> dict[str, dict[str, Any]]:
    return {item["id"]: item for item in document[key]}


def identities(who: Person) -> dict[str, dict[str, Any]]:
    return {item["id"]: item for item in run_ok(who.tool, "github", "accounts")["identities"]}


def test_a_new_pairing_on_the_same_computer_orphans_nothing(real: RealHub) -> None:
    carol = person(real, "Carol")
    pair(real, carol)
    first = carol.agent_id
    ids = write_records(carol)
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
    real.fleet.platform.ensure_root()  # the rotation reads the platform log (decertified devices)
    # before any writing command: what the replaced agent wrote does not verify, and the repair is named
    before = run_ok(carol.tool, "credentials", "list")["credentials"]
    assert {(item["status"], item["code"], item["next"]) for item in before} == {
        ("unverifiable", "author_not_writer", REPAIR)
    }
    status = run_ok(carol.tool, "github", "status")
    assert (status["status"], status["code"], status["next"]) == ("unverifiable", "author_not_writer", REPAIR)
    # nothing is written over a primary record the replaced agent wrote (its kept fields would be lost)
    account = account_of(carol)
    try:
        with pytest.raises(PlatformError) as caught:
            credentials.put_record(account, "mailbox", {"unused": True})
        assert (caught.value.code, caught.value.fields) == ("hub_refused", {"reason": "author_not_writer"})
    finally:
        account.close()
    # the next writing command rotates `CK` and re-signs what the replaced agent wrote, the further records included
    rotated = run_ok(carol.tool, "status")["upkeep"]["credentials"]
    assert rotated["status"] == "rotated"
    assert (rotated["subscriptions_resealed"], rotated["mailboxes_resealed"], rotated["github_resealed"]) == (1, 1, 1)
    listed = entries(run_ok(carol.tool, "subscriptions", "list"), "subscriptions")[ids["subscription"]]
    assert (listed["name"], listed["note"], listed["use"]) == ("Team", "measure only", {"pool": False, "orgs": []})
    assert listed["status"] == "not_logged_in"
    # the successor writes the next version
    assert run_ok(carol.tool, "subscriptions", "note", "--id", ids["subscription"], "--note", "reviews")["version"] == 3
    assert {item["status"] for item in run_ok(carol.tool, "mailbox", "list")["mailboxes"]} == {"verified"}
    assert identities(carol)[ids["github"]]["status"] == "verified"
    assert {item["status"] for item in run_ok(carol.tool, "credentials", "list")["credentials"]} == {"verified"}


def test_records_left_behind_are_never_usable_and_the_rotation_repairs_them(
    real: RealHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    dora = person(real, "Dora")
    pair(real, dora)
    ids = write_records(dora)
    pair(real, dora, "--replace", "--reason", "new keychain")
    real.fleet.platform.ensure_root()
    # a rotation as before the fix: only the primary records follow
    monkeypatch.setattr(credkey, "FURTHER", ())
    assert run_ok(dora.tool, "status")["upkeep"]["credentials"]["status"] == "rotated"
    listed = entries(run_ok(dora.tool, "subscriptions", "list"), "subscriptions")[ids["subscription"]]
    # not verifiable: no name, no use, never usable - only what repairs it
    assert {key: listed[key] for key in ("status", "code", "next")} == {
        "status": "unverifiable",
        "code": "author_not_writer",
        "next": REPAIR,
    }
    assert not {"name", "use", "email", "note"} & set(listed)
    # every write over it is refused here, before anything reaches the hub
    code, refused = dora.tool.run("subscriptions", "note", "--id", ids["subscription"], "--note", "x")
    assert (code, refused["error"], refused["reason"]) == (1, "hub_refused", "author_not_writer")
    assert "credentials rotate --force" in refused["next"]
    mailbox = entries(run_ok(dora.tool, "mailbox", "list"), "mailboxes")[ids["mailbox"]]
    assert (mailbox["status"], mailbox["code"], mailbox["next"]) == ("unverifiable", "author_not_writer", REPAIR)
    github = identities(dora)[ids["github"]]
    assert (github["status"], github["code"], github["next"]) == ("unverifiable", "author_not_writer", REPAIR)
    # the primary records were re-signed by the rotation itself
    assert {item["status"] for item in run_ok(dora.tool, "credentials", "list")["credentials"]} == {"verified"}
    # the one-time repair, even while a record the rotation cannot open blocks the rotation itself
    monkeypatch.undo()
    monkeypatch.setattr(credkey, "_attempt", lambda *_args: {"status": "blocked", "kinds": ["anthropic_api_key"]})
    code, blocked = dora.tool.run("credentials", "rotate", "--force")
    assert (code, blocked["error"], blocked["kinds"]) == (1, "credentials_blocked", ["anthropic_api_key"])
    assert (blocked["subscriptions_resealed"], blocked["mailboxes_resealed"], blocked["github_resealed"]) == (1, 1, 1)
    monkeypatch.undo()
    listed = entries(run_ok(dora.tool, "subscriptions", "list"), "subscriptions")[ids["subscription"]]
    assert (listed["status"], listed["name"]) == ("not_logged_in", "Team")
    assert run_ok(dora.tool, "subscriptions", "note", "--id", ids["subscription"], "--note", "x")["version"] == 3
    assert entries(run_ok(dora.tool, "mailbox", "list"), "mailboxes")[ids["mailbox"]]["status"] == "verified"
    assert identities(dora)[ids["github"]]["status"] == "verified"
    # nothing is left to repair: a second run re-signs no subscription and no mailbox (the actor wrote them); the
    # further GitHub accounts follow every rotation under the new epoch anyway (`identities.rewrap_own`)
    again = run_ok(dora.tool, "credentials", "rotate", "--force")
    assert not {"subscriptions_resealed", "mailboxes_resealed"} & set(again)
    assert again["github_resealed"] == 1


def state_without(who: Person, key: str) -> None:
    path = who.tool.home / "state.json"
    state = json.loads(path.read_text())
    state.pop(key, None)
    path.write_text(json.dumps(state))


def test_the_records_follow_once_also_when_another_client_rotated_first(
    real: RealHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The browser rotates `CK` when it confirms a pairing; the tool's rotation is then no longer owed, and the
    further records of the replaced agent still follow once, in the checks around the next writing command."""
    finn = person(real, "Finn")
    pair(real, finn)
    replaced = finn.agent_id
    ids = write_records(finn)
    pair(real, finn, "--replace", "--reason", "new computer")
    real.fleet.platform.ensure_root()
    # another client's rotation: the primary records only, and nothing of this pairing's own bookkeeping
    monkeypatch.setattr(credkey, "FURTHER", ())
    assert run_ok(finn.tool, "credentials", "rotate")["status"] == "rotated"
    state_without(finn, "resigned_for")
    # a step that fails is reported and tried again by the next command
    failing = (("subscriptions", lambda account, resigner: (_ for _ in ()).throw(PlatformError("hub_unreachable"))),)
    monkeypatch.setattr(credkey, "FURTHER", failing)
    failed = run_ok(finn.tool, "status")["upkeep"]["resigned"]
    assert failed == {"agents": [replaced], "subscriptions_rewrap_error": "hub_unreachable"}
    monkeypatch.undo()
    resigned = run_ok(finn.tool, "status")["upkeep"]["resigned"]
    assert resigned == {
        "agents": [replaced],
        "github_resealed": 1,
        "subscriptions_resealed": 1,
        "mailboxes_resealed": 1,
    }
    assert "upkeep" not in run_ok(finn.tool, "status")  # handled once
    listed = entries(run_ok(finn.tool, "subscriptions", "list"), "subscriptions")[ids["subscription"]]
    assert (listed["status"], listed["name"]) == ("not_logged_in", "Team")
    assert entries(run_ok(finn.tool, "mailbox", "list"), "mailboxes")[ids["mailbox"]]["status"] == "verified"
    assert identities(finn)[ids["github"]]["status"] == "verified"


def test_a_replacement_from_another_computer_is_repaired_only_by_the_person(real: RealHub) -> None:
    """The new pairing on a second computer: the replaced agent's key stays on the first one, so the automatic steps
    leave its further records alone (only a pairing on this computer deleted the key it replaced); the person's own
    `credentials rotate` re-signs them, also when no rotation is owed any more."""
    gus = person(real, "Gus")
    pair(real, gus)
    replaced = gus.agent_id
    ids = write_records(gus)
    moved = dataclasses.replace(gus, tool=make_tool(real.root / "gus-second"))
    pair(real, moved)  # nothing is paired on the second computer: no --replace needed
    real.fleet.platform.ensure_root()
    upkeep = run_ok(moved.tool, "status")["upkeep"]
    assert upkeep["credentials"]["status"] == "rotated"
    assert not {"subscriptions_resealed", "mailboxes_resealed", "github_resealed"} & set(upkeep["credentials"])
    assert "resigned" not in upkeep
    listed = entries(run_ok(moved.tool, "subscriptions", "list"), "subscriptions")[ids["subscription"]]
    assert (listed["status"], listed["code"], listed["next"]) == ("unverifiable", "author_not_writer", REPAIR)
    repaired = run_ok(moved.tool, "credentials", "rotate")
    assert {key: value for key, value in repaired.items() if key != "lost_devices"} == {
        "ok": True,
        "status": "not_owed",
        "agents": [replaced],
        "github_resealed": 1,
        "subscriptions_resealed": 1,
        "mailboxes_resealed": 1,
    }
    listed = entries(run_ok(moved.tool, "subscriptions", "list"), "subscriptions")[ids["subscription"]]
    assert (listed["status"], listed["name"]) == ("not_logged_in", "Team")
    assert entries(run_ok(moved.tool, "mailbox", "list"), "mailboxes")[ids["mailbox"]]["status"] == "verified"
    assert identities(moved)[ids["github"]]["status"] == "verified"


def test_further_records_of_a_revoked_agent_are_never_re_signed(real: RealHub) -> None:
    """A revocation, not a replacement: the further records the agent wrote stay unverifiable, with no repair named.
    The primary records follow the rotation's rule of ADR-082 section 9.5, which section 9.14 leaves as it is: they are
    re-signed like those of every former agent of the user."""
    erin = person(real, "Erin")
    pair(real, erin)
    revoked = erin.agent_id
    ids = write_records(erin)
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
