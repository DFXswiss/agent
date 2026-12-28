"""U-HUB-usage (ADR-103 section 5, the owner's bug of 2026-12-04): which subscription served each session, with
every detail - `GET /v1/sessions/{session}` and every session row of `GET /v1/tasks/{task}/consumption` carry
`subscriptions` (the records that served the session with their figures, the one in use now or none with the access,
the tokens no subscription holds), and `GET /v1/me/subscriptions/usage` lists per person every session (`by_session`)
with the filters `session` and `task`. Through the real routes and a real PostgreSQL."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.crypto.encoding import b64u_encode, format_time
from agent_hub.errors import HubError
from agent_hub.subscriptions import addresses, sessions, usage
from agent_hub.subscriptions.outbox import SLOT, slot_of
from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.usage.support import Meter
from tests.platform.hub.usage.test_subscription_usage import BOTH, COUNTS, _prompts, _push, _record, _second, _use

TOKENS = sum(COUNTS.values())
"""The tokens of one pushed request (input + output + cache read + cache write)."""


def _get(actor: Actor, path: str) -> Any:
    response = actor.browser.get(path)
    assert response.status_code == 200, response.text
    return response.json()


def _slot(at: str) -> datetime:
    return slot_of(datetime.fromisoformat(at.replace("Z", "+00:00")))


def test_a_session_names_every_subscription_that_served_it(meter: Meter) -> None:
    writer, reader, stranger = meter.scene.writer, meter.scene.reader, meter.scene.stranger
    primary = _record(meter, writer, primary=True)
    shared = _record(meter, reader, primary=False)
    _use(meter, shared, reader, orgs=[meter.desk.org])
    task, session = meter.session("subscription")
    _prompts(meter, task, writer, reader)
    earlier = meter.time(-900)
    for _ in range(2):
        assert _push(meter, session, primary, at=earlier) == ("ok", None)
    assert _push(meter, session, shared) == ("ok", None)
    assert _push(meter, session, None) == ("ok", None)  # a request no subscription served
    # the reader's client stores the shared record's address sealed for the session's organization once more (ADR-1892
    # section 6c)
    epochs = "SELECT max(epoch) FROM hub.scope_epoch WHERE scope = 'org' AND scope_id = %s"
    [(epoch,)] = meter.rows(epochs, meter.desk.org)
    [(version, sig)] = meter.rows("SELECT version, sig FROM hub.credential WHERE id = %s", shared)
    stored = {"org_id": str(meter.desk.org), "epoch": epoch, "sealed": "A" * 496}
    body = {"version": version, "sig": b64u_encode(bytes(sig)), "addresses": [stored]}
    written = reader.browser.put(f"/v1/subscriptions/{shared}/addresses", json=body)
    assert (written.status_code, written.json()) == (200, {"written": 1, "unchanged": 0})
    answer = _get(writer, f"/v1/sessions/{session}")["subscriptions"]
    now = format_time(slot_of(meter.hub.clock()) + timedelta(minutes=5))
    assert answer["access"] == "subscription"
    assert answer["current"] == {
        "subscription_id": shared,
        "owner_id": reader.id,
        "primary": False,
        "provider": "claude",
    }
    assert answer["served"] == [
        {
            "subscription_id": shared,
            "owner_id": reader.id,
            "primary": False,
            "provider": "claude",
            "first_at": format_time(slot_of(meter.hub.clock())),
            "last_at": now,
            "requests": 1,
            **COUNTS,
            "tokens": TOKENS,
            "token_share": 0.25,
            "address": {"sealed": stored},
        },
        {
            "subscription_id": primary,
            "owner_id": writer.id,
            "primary": True,
            "provider": "claude",
            "first_at": format_time(_slot(earlier)),
            "last_at": format_time(_slot(earlier) + timedelta(minutes=5)),
            "requests": 2,
            **{name: value * 2 for name, value in COUNTS.items()},
            "tokens": TOKENS * 2,
            "token_share": 0.5,
            "address": {"sealed": {**stored, "epoch": 1}},
        },
    ]
    assert answer["unattributed_tokens"] == TOKENS
    # every reader of the task sees the same, the record IDs and figures only; nobody else reads the session
    assert _get(reader, f"/v1/sessions/{session}")["subscriptions"] == answer
    assert stranger.browser.get(f"/v1/sessions/{session}").status_code == 404
    # the task's consumption names the same per session, next to the per-model figures
    [row] = _get(writer, f"/v1/tasks/{task}/consumption")["sessions"]
    # (the decision of the model access is the session's alone, ADR-818 section 8: none here, none in the rows)
    assert answer["decision"] is None
    served = {key: value for key, value in answer.items() if key != "decision"}
    assert (row["session_id"], row["subscriptions"]) == (session, served)


def test_a_subscription_without_an_address_in_the_organization_is_no_entry_and_its_tokens_stay(meter: Meter) -> None:
    # ADR-1892 section 6e: no reader meets an entry without its address; its tokens are named as unattributed
    writer = meter.scene.writer
    primary = _record(meter, writer, primary=True)
    _task, session = meter.session("subscription")
    assert _push(meter, session, primary) == ("ok", None)
    before = _get(writer, f"/v1/sessions/{session}")["subscriptions"]
    assert [item["subscription_id"] for item in before["served"]] == [primary]
    with meter.hub.pool.connection() as connection, connection.transaction():
        addresses.clear(connection, UUID(primary), meter.hub.clock())
    after = _get(writer, f"/v1/sessions/{session}")["subscriptions"]
    assert after == {**before, "served": [], "current": None, "unattributed_tokens": TOKENS}


def test_every_subscription_that_served_a_session_names_its_provider(meter: Meter) -> None:
    """`provider` is the family of the record's kind (SUB-PROVIDER), also for a record of another owner, in the answer
    of the session and in the task's consumption; `current` names it as well. `primary` says the same for both programs:
    true for a person's own subscription, false for every one an organization holds, also for the organization's primary
    record of the second program, and for one the organization held at the use and a person holds now."""
    writer, reader, admin = meter.scene.writer, meter.scene.reader, meter.scene.admin
    task, session = meter.session("subscription")
    slot = slot_of(meter.hub.clock())
    first, second, org = "claude_subscription", "openai_subscription", meter.desk.org
    records = {
        _record(meter, reader, primary=True, kind=second): ("openai", True, reader.id),  # the latest use
        _record(meter, writer, primary=True, kind=first): ("claude", True, writer.id),
        _second(meter, org, primary=False, organization=True, kind=first): ("claude", False, org),
        _second(meter, org, primary=False, organization=True, kind=second): ("openai", False, org),
        _second(meter, org, primary=True, organization=True, kind=second): ("openai", False, org),
        # the admin's now, the organization's at the use
        _record(meter, admin, primary=True, kind=first): ("claude", False, org),
        _record(meter, admin, primary=True, kind=second): ("openai", False, org),
    }
    for index, (record, (_provider, _primary, owner)) in enumerate(records.items()):
        meter.execute(
            "INSERT INTO hub.subscription_usage (credential_id, owner_id, user_id, org_id, session_id, slot, requests,"
            " input_tokens, output_tokens, cache_read_tokens, cache_write_tokens) VALUES (%s, %s, %s, %s, %s, %s, 1,"
            " 10, 0, 0, 0)",
            record,
            owner,
            writer.id,
            org,
            session,
            slot - index * SLOT,
        )
    [row] = _get(writer, f"/v1/tasks/{task}/consumption")["sessions"]
    for found in (_get(writer, f"/v1/sessions/{session}")["subscriptions"], row["subscriptions"]):
        served = {item["subscription_id"]: item for item in found["served"]}
        assert {key: (item["provider"], item["primary"], item["owner_id"]) for key, item in served.items()} == records
        current = found["current"]
        assert (current["provider"], current["primary"], current["owner_id"]) == ("openai", True, reader.id)


HOLDERS = ("organization", "member", "other organization", "outsider")
"""Who holds a subscription: the session's organization, an active member of it, another organization, a person who is
no member."""
STATES = {"stored": "written", "cleared by a login": "login", "no address": "absent"}
"""The newest row of the address in the session's organization, by its reason; the use stored one before it
(`tests.platform.hub.subscription_addresses`)."""


@pytest.mark.parametrize("state", STATES)
@pytest.mark.parametrize("now", HOLDERS)
@pytest.mark.parametrize("then", ["organization", "member", "outsider"])
@pytest.mark.parametrize("kind", BOTH)
def test_a_served_subscription_is_named_by_its_stored_address_whoever_holds_it_now(
    meter: Meter, kind: str, then: str, now: str, state: str
) -> None:
    """Review 1 of #3606: a use keeps its owner (`then`) when the subscription changes hands, and the answer names the
    present holder (`now`) nowhere. An address stored before stays the session's organization's until a login clears
    it. Without a stored address the subscription is no entry, whoever holds it (ADR-1892 section 6e), so no reason
    can name that holder either. The same for both kinds, in the session and in the task's consumption."""
    writer, reader, org = meter.scene.writer, meter.scene.reader, str(meter.desk.org)
    holders = {
        "organization": org,
        "member": reader.id,
        "other organization": new_id(),
        "outsider": meter.scene.stranger.id,
    }
    of_org = "organization" in now
    # a person holds the second program's login only as the primary one (`credential_primary_check`)
    primary = kind == "openai_subscription" and not of_org
    record = _second(meter, holders[now], primary=primary, organization=of_org, kind=kind)
    task, session = meter.session("subscription")
    meter.execute(
        "INSERT INTO hub.subscription_usage (credential_id, owner_id, user_id, org_id, session_id, slot, requests,"
        " input_tokens, output_tokens, cache_read_tokens, cache_write_tokens) VALUES (%s, %s, %s, %s, %s, %s, 1,"
        " 10, 0, 0, 0)",
        record,
        holders[then],
        writer.id,
        org,
        session,
        slot_of(meter.hub.clock()),
    )
    sealed = "A" * 496 if state == "stored" else None
    meter.execute(
        "INSERT INTO hub.subscription_address (record_id, org_id, epoch, sealed, reason, author_id, written_at,"
        " record_version) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
        record,
        org,
        None if sealed is None else 1,
        sealed,
        STATES[state],
        None if sealed is None else writer.id,
        meter.hub.clock(),
        None if state == "cleared by a login" else 1,
    )
    address = {"sealed": {"org_id": org, "epoch": 1, "sealed": sealed}}
    entries = [] if sealed is None else [(holders[then], BOTH[kind], address)]
    [row] = _get(writer, f"/v1/tasks/{task}/consumption")["sessions"]
    for found in (_get(writer, f"/v1/sessions/{session}")["subscriptions"], row["subscriptions"]):
        assert [(item["owner_id"], item["provider"], item["address"]) for item in found["served"]] == entries
        if now not in (then, "organization"):  # the organization is the session's own, which its address names
            assert holders[now] not in str(found)


def test_a_session_on_another_access_runs_on_no_subscription_now(meter: Meter) -> None:
    writer = meter.scene.writer
    primary = _record(meter, writer, primary=True)
    task, session = meter.session("subscription")
    assert _push(meter, session, primary) == ("ok", None)
    meter.execute("UPDATE hub.session SET model_access = 'api_key' WHERE id = %s", session)
    found = _get(writer, f"/v1/sessions/{session}")["subscriptions"]
    assert (found["access"], found["current"], [item["subscription_id"] for item in found["served"]]) == (
        "api_key",
        None,
        [primary],
    )
    # a session that never reported usage: nothing served, nothing unattributed
    _task, idle = meter.session(None)
    assert _get(writer, f"/v1/sessions/{idle}")["subscriptions"] == {
        "access": None,
        "current": None,
        "served": [],
        "unattributed_tokens": 0,
        "decision": None,
    }
    # a removed record takes its rows along: its tokens count as unattributed
    meter.execute("DELETE FROM hub.credential WHERE id = %s", primary)
    gone = _get(writer, f"/v1/sessions/{session}")["subscriptions"]
    assert (gone["served"], gone["unattributed_tokens"]) == ([], TOKENS)
    rows = _get(writer, f"/v1/tasks/{task}/consumption")["sessions"]
    assert rows[0]["subscriptions"] == {key: value for key, value in gone.items() if key != "decision"}


def test_equal_uses_are_ordered_by_tokens_then_id(meter: Meter, monkeypatch: pytest.MonkeyPatch) -> None:
    """The latest use first, then most tokens, then the ID; a session without counted tokens has shares of 0."""
    writer = meter.scene.writer
    records = sorted(_record(meter, writer, primary=False) for _ in range(4))
    _task, session = meter.session("subscription")
    slot = slot_of(meter.hub.clock())
    uses = {records[0]: (slot, 10), records[1]: (slot, 10), records[2]: (slot, 20), records[3]: (slot - SLOT, 99)}
    for record, (at, tokens) in uses.items():
        meter.execute(
            "INSERT INTO hub.subscription_usage (credential_id, owner_id, user_id, org_id, session_id, slot, requests,"
            " input_tokens, output_tokens, cache_read_tokens, cache_write_tokens) VALUES (%s, %s, %s, %s, %s, %s, 1,"
            " %s, 0, 0, 0)",
            record,
            writer.id,
            writer.id,
            meter.desk.org,
            session,
            at,
            tokens,
        )
    with meter.hub.pool.connection() as connection:
        found = sessions.served_one(connection, UUID(session), ("subscription", 0, False))
        ended = sessions.served_one(connection, UUID(session), ("subscription", 0, True))
    # an ended session runs on no subscription now, whatever served it last
    assert (ended["current"], len(ended["served"])) == (None, 4)
    assert [item["subscription_id"] for item in found["served"]] == [records[2], records[0], records[1], records[3]]
    assert {item["token_share"] for item in found["served"]} == {0.0}
    assert (found["current"]["subscription_id"], found["unattributed_tokens"]) == (records[2], 0)
    # the guard of the contract's bound keeps the latest uses
    monkeypatch.setattr(sessions, "SERVED_MAX", 2)
    with meter.hub.pool.connection() as connection:
        cut = sessions.served_one(connection, UUID(session), ("subscription", 200, False))
    assert ([item["subscription_id"] for item in cut["served"]], cut["unattributed_tokens"]) == (
        records[2:3] + records[:1],
        61,
    )


KEY = "01930050-0000-7000-8000-000000000060"
OWNER = "01930050-0000-7000-8000-000000000061"


@pytest.mark.parametrize("kind", BOTH)
def test_the_usage_lists_every_session_per_person(meter: Meter, kind: str) -> None:
    writer, reader = meter.scene.writer, meter.scene.reader
    primary = _record(meter, writer, primary=True, kind=kind)
    first_task, first = meter.session("subscription")
    second_task, second = meter.session("subscription")
    _prompts(meter, first_task, writer, reader)
    assert _push(meter, first, primary, triggered_by=writer.id, at=meter.time(-900)) == ("ok", None)
    assert _push(meter, first, primary, triggered_by=reader.id) == ("ok", None)
    assert _push(meter, second, primary, triggered_by=writer.id) == ("ok", None)
    assert _push(meter, second, primary, triggered_by=writer.id) == ("ok", None)
    [entry] = _get(writer, f"/v1/me/subscriptions/usage?period=week&subscription={primary}")["subscriptions"]
    assert entry["provider"] == BOTH[kind]
    mine, theirs = entry["people"]
    assert (mine["user_id"], theirs["user_id"]) == (writer.id, reader.id)
    newest = format_time(slot_of(meter.hub.clock()) + timedelta(minutes=5))
    assert mine["by_session"] == [
        {
            "session_id": second,
            "task_id": second_task,
            "readable": True,
            "wg_id": meter.desk.wg,
            "org_id": meter.desk.org,
            "first_at": format_time(slot_of(meter.hub.clock())),
            "last_at": newest,
            "requests": 2,
            **{name: value * 2 for name, value in COUNTS.items()},
            "tokens": TOKENS * 2,
        },
        {
            "session_id": first,
            "task_id": first_task,
            "readable": True,
            "wg_id": meter.desk.wg,
            "org_id": meter.desk.org,
            "first_at": format_time(_slot(meter.time(-900))),
            "last_at": format_time(_slot(meter.time(-900)) + timedelta(minutes=5)),
            "requests": 1,
            **COUNTS,
            "tokens": TOKENS,
        },
    ]
    assert [row["session_id"] for row in theirs["by_session"]] == [first]
    assert "by_session_truncated" not in mine
    # only one session: the people and figures of the whole span stay, the breakdown keeps that session
    only = _get(writer, f"/v1/me/subscriptions/usage?period=week&session={first}")["subscriptions"]
    assert [[row["session_id"] for row in person["by_session"]] for person in only[0]["people"]] == [[first], [first]]
    assert only[0]["total"] == entry["total"]
    assert [person["token_share"] for person in only[0]["people"]] == [0.75, 0.25]
    # only one task: the person without use in it is left out
    task_only = _get(writer, f"/v1/me/subscriptions/usage?period=week&task={second_task}")["subscriptions"]
    assert [(person["user_id"], len(person["by_session"])) for person in task_only[0]["people"]] == [(writer.id, 1)]
    # a filter without any use: even the own subscription is left out
    assert _get(writer, f"/v1/me/subscriptions/usage?period=week&task={new_id()}")["subscriptions"] == []
    # without a filter an own subscription is listed also without any use in the span
    span = f"since={meter.time(-3 * 86400)}&until={meter.time(-2 * 86400)}"
    [unused] = _get(writer, f"/v1/me/subscriptions/usage?period=range&{span}")["subscriptions"]
    assert unused["people"] == []


def test_a_session_the_owner_does_not_read(meter: Meter) -> None:
    """The owner of a subscription sees the sessions of other organizations that used it, without their workgroup and
    title; a session row the hub no longer has keeps its figures."""
    writer, stranger = meter.scene.writer, meter.scene.stranger
    theirs = _record(meter, stranger, primary=False)
    _use(meter, theirs, stranger, orgs=[meter.desk.org])
    task, session = meter.session("subscription")
    assert _push(meter, session, theirs) == ("ok", None)
    unknown = new_id()
    meter.execute(
        "INSERT INTO hub.subscription_usage (credential_id, owner_id, user_id, org_id, session_id, slot, requests,"
        " input_tokens, output_tokens, cache_read_tokens, cache_write_tokens) VALUES (%s, %s, %s, %s, %s, %s, 1, 1,"
        " 0, 0, 0)",
        theirs,
        stranger.id,
        writer.id,
        meter.desk.org,
        unknown,
        slot_of(meter.hub.clock()),
    )
    [entry] = _get(stranger, f"/v1/me/subscriptions/usage?period=week&subscription={theirs}")["subscriptions"]
    [person] = entry["people"]
    found = {row["session_id"]: row for row in person["by_session"]}
    assert (found[session]["task_id"], found[session]["readable"], found[session]["wg_id"]) == (task, False, None)
    assert found[session]["org_id"] is None
    assert (found[unknown]["task_id"], found[unknown]["readable"], found[unknown]["wg_id"]) == (None, False, None)
    # the person who used it sees their own row with its sessions on the other person's subscription
    [foreign] = _get(writer, f"/v1/me/subscriptions/usage?period=week&subscription={theirs}")["subscriptions"]
    rows = {row["session_id"]: row for row in foreign["people"][0]["by_session"]}
    seen = (rows[session]["readable"], rows[session]["wg_id"], rows[unknown]["readable"])
    assert seen == (True, meter.desk.wg, False)
    assert _get(writer, f"/v1/me/subscriptions/usage?period=week&session={new_id()}")["subscriptions"] == []


def test_a_long_breakdown_is_cut(meter: Meter, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(usage, "BY_SESSION_MAX", 1)
    writer = meter.scene.writer
    primary = _record(meter, writer, primary=True)
    for _ in range(2):
        _task, session = meter.session("subscription")
        assert _push(meter, session, primary) == ("ok", None)
    asked = f"/v1/me/subscriptions/usage?period=week&subscription={primary}"
    [person] = _get(writer, asked)["subscriptions"][0]["people"]
    assert (len(person["by_session"]), person["by_session_truncated"], person["sessions"]) == (1, True, 2)


def test_a_page_asks_for_the_first_sessions_of_each_person(meter: Meter) -> None:
    """LISTS-SUBSCRIPTIONS: `by_session` lists at most that many, the latest use first; no figure changes."""
    writer = meter.scene.writer
    primary = _record(meter, writer, primary=True)
    for at in (-7200, -3600, -60):
        _task, session = meter.session("subscription")
        assert _push(meter, session, primary, at=meter.time(at)) == ("ok", None)
    asked = f"/v1/me/subscriptions/usage?period=week&subscription={primary}"
    [whole] = _get(writer, asked)["subscriptions"][0]["people"]
    [first] = _get(writer, f"{asked}&by_session=2")["subscriptions"][0]["people"]
    assert first["by_session"] == whole["by_session"][:2]
    assert (first["by_session_truncated"], first["sessions"], first["tokens"]) == (True, 3, whole["tokens"])
    [every] = _get(writer, f"{asked}&by_session=3")["subscriptions"][0]["people"]
    assert every == whole


@pytest.mark.parametrize("by_session", ["0", "01", "501", "1000", "-1", "x", ""])
def test_a_malformed_number_of_sessions_is_refused(by_session: str) -> None:
    with pytest.raises(HubError) as refused:
        usage.narrowed(None, None, "0190f000-0000-7000-8000-000000000001", by_session)
    assert (refused.value.code, refused.value.detail) == ("request_invalid", {"pointers": ["/by_session"]})


def test_a_number_of_sessions_needs_a_request_that_lists_them() -> None:
    with pytest.raises(HubError) as refused:
        usage.narrowed(None, None, None, "10")
    assert refused.value.detail == {"pointers": ["/by_session"]}


def test_the_sessions_are_listed_for_one_subscription_only(meter: Meter) -> None:
    """ADR-103 section 8: without `subscription`, `session` or `task` no session is listed; `subscription` keeps that
    entry alone, whose figures are those of the full answer, with the people over it - also from the sums per hour, and
    together with the filter of a session."""
    writer, reader = meter.scene.writer, meter.scene.reader
    primary, second = _record(meter, writer, primary=True), _record(meter, writer, primary=False)
    _use(meter, second, writer, orgs=[meter.desk.org])  # else a further record serves no session
    task, session = meter.session("subscription")
    _prompts(meter, task, writer, reader)
    for at in (-3 * 86400, -7200, -60):
        assert _push(meter, session, primary, triggered_by=reader.id, at=meter.time(at)) == ("ok", None)
    assert _push(meter, session, second, triggered_by=writer.id) == ("ok", None)
    whole = _get(writer, "/v1/me/subscriptions/usage?period=week")
    assert not [person for entry in whole["subscriptions"] for person in entry["people"] if "by_session" in person]
    entries = {entry["subscription_id"]: entry for entry in whole["subscriptions"]}
    for record, person, requests in ((primary, reader, 3), (second, writer, 1)):
        one = _get(writer, f"/v1/me/subscriptions/usage?period=week&subscription={record}")
        [entry] = one["subscriptions"]
        [row] = entry["people"][0].pop("by_session")
        assert (row["session_id"], row["requests"], entry["people"]) == (session, requests, entries[record]["people"])
        assert (entry["total"], entry["total"]["requests"]) == (entries[record]["total"], requests)
        assert [item["user_id"] for item in one["people"]] == [person.id]
        assert (one["people_total"]["requests"], one["people_total"]["sessions"]) == (requests, 1)
    both = f"/v1/me/subscriptions/usage?period=week&subscription={second}&session={session}"
    assert [entry["subscription_id"] for entry in _get(writer, both)["subscriptions"]] == [second]
    # one the caller does not see, or that does not exist, is no entry; an own one without use is listed as always
    for actor, record in ((meter.scene.stranger, primary), (writer, new_id())):
        answer = _get(actor, f"/v1/me/subscriptions/usage?period=week&subscription={record}")
        assert (answer["subscriptions"], answer["people"]) == ([], [])
    span = f"period=range&since={meter.time(-6 * 86400)}&until={meter.time(-5 * 86400)}"
    [unused] = _get(writer, f"/v1/me/subscriptions/usage?{span}&subscription={primary}")["subscriptions"]
    assert (unused["subscription_id"], unused["people"]) == (primary, [])


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("session", "x"),
        ("task", "not-a-uuid"),
        # forms `UUID()` reads but the contract's canonical form does not have
        ("session", "01930050-0000-7000-8000-00000000006A"),
        ("task", "{01930050-0000-7000-8000-000000000060}"),
        ("session", "urn:uuid:01930050-0000-7000-8000-000000000060"),
        ("task", "0193005000007000800000000000006a"),
        ("subscription", "x"),
    ],
)
def test_a_malformed_filter_is_refused(name: str, value: str) -> None:
    with pytest.raises(HubError) as refused:
        usage.narrowed(*(value if name == asked else None for asked in ("session", "task", "subscription")))
    assert (refused.value.code, refused.value.detail) == ("request_invalid", {"pointers": [f"/{name}"]})


@pytest.mark.parametrize(("days", "count"), [(0, 20), (7, 20), (8, 20), (16, 10), (92, 1), (400, 1)])
def test_a_statement_of_a_longer_span_reads_fewer_subscriptions(days: int, count: int) -> None:
    now = datetime(2026, 12, 27, tzinfo=UTC)
    spans = [usage.Span(now - timedelta(days=back), now, None) for back in (0, days)]
    assert (usage.at_once(spans), usage.at_once([])) == (count, usage.USES_AT_ONCE)


def test_the_filter_reads_both() -> None:
    assert not usage.narrowed(None, None).lists
    found = usage.narrowed(KEY, OWNER)
    assert (str(found.session), str(found.task), found.on, found.lists) == (KEY, OWNER, True, True)
    one = usage.narrowed(None, None, KEY)
    assert (str(one.subscription), one.on, one.lists) == (KEY, False, True)
