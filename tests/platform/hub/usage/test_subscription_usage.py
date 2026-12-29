"""U-HUB-usage (who used how much, KOR-75, ADR-103): `usage` items with `subscription_id` add their tokens to
`hub.subscription_usage` per subscription, five-minute slot, person and session - only for a subscription that may
serve the session -, and `GET /v1/me/subscriptions/usage` answers per subscription the span, the measured window and
per person the tokens, sessions, share of the tokens and the estimated share of the quota (the owner sees everybody,
another person only their own row)."""

from __future__ import annotations

import secrets
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from psycopg.types.json import Jsonb

from agent_hub.crypto.encoding import format_time
from agent_hub.errors import HubError
from agent_hub.subscriptions import shared as shared_rule
from agent_hub.subscriptions import usage
from agent_hub.subscriptions.outbox import slot_of
from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.outbox.support import usage_body
from tests.platform.hub.subscriptions.outcome_support import seen
from tests.platform.hub.usage.support import Meter, window

COUNTS = {"input_tokens": 100, "output_tokens": 20, "cache_read_tokens": 1000, "cache_write_tokens": 30}
FIGURES = ("requests", "input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")


FIRST = "claude_subscription"
SECOND = "openai_subscription"
BOTH = {FIRST: "claude", SECOND: "openai"}
"""The kind of each program's subscription record and the provider every entry names for it."""


def _second(meter: Meter, owner: str, *, primary: bool = True, organization: bool = False, kind: str = SECOND) -> str:
    """A subscription, of the second agent program without `kind`, that `owner`, a person or an organization, holds."""
    record = new_id()
    meter.execute(
        "INSERT INTO hub.credential (id, owner_id, owner_kind, kind, version, epoch, header_text, ct, sig, updated_at,"
        " created_at, is_primary) VALUES (%s, %s, %s, %s, 1, 1, 'h', %s, %s, %s, %s, %s)",
        record,
        owner,
        "org" if organization else "user",
        kind,
        secrets.token_bytes(32),
        secrets.token_bytes(64),
        meter.hub.clock(),
        meter.hub.clock(),
        primary,
    )
    seen(meter.hub)
    return record


def _record(meter: Meter, owner: Actor, *, primary: bool, kind: str = "claude_subscription") -> str:
    record = new_id()
    meter.execute(
        "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at,"
        " created_at, is_primary) VALUES (%s, %s, %s, 1, 1, 'h', %s, %s, %s, %s, %s)",
        record,
        owner.id,
        kind,
        secrets.token_bytes(32),
        secrets.token_bytes(64),
        meter.hub.clock(),
        meter.hub.clock(),
        primary,
    )
    seen(meter.hub)
    return record


def _use(meter: Meter, record: str, owner: Actor, *, pool: bool = False, orgs: list[str] | None = None) -> None:
    meter.execute(
        "INSERT INTO hub.subscription_use (credential_id, owner_id, pool, orgs, set_at) VALUES (%s, %s, %s, %s, %s)",
        record,
        owner.id,
        pool,
        Jsonb(orgs or []),
        meter.hub.clock(),
    )


def _push(meter: Meter, session: str, subscription: str | None, **fields: Any) -> tuple[str, str | None]:
    body: dict[str, Any] = {**usage_body(session, requests=1, **COUNTS), **fields}
    if subscription is not None:
        body["subscription_id"] = subscription
    return meter.status("usage", body)


def _reading(meter: Meter, owner: Actor, subscription: str, *windows: Any) -> tuple[str, str | None]:
    body = {**meter.quota_body(owner.id, *windows), "subscription_id": subscription}
    return meter.status("quota", body, meter.low)


def _rows(meter: Meter) -> list[tuple[Any, ...]]:
    return meter.rows(
        "SELECT credential_id::text, owner_id::text, user_id::text, session_id::text, slot, requests, input_tokens,"
        " output_tokens, cache_read_tokens, cache_write_tokens FROM hub.subscription_usage ORDER BY user_id, slot"
    )


def _usage(actor: Actor, query: str) -> Any:
    response = actor.browser.get(f"/v1/me/subscriptions/usage?{query}")
    assert response.status_code == 200, response.text
    return response.json()


def _prompts(meter: Meter, task: str, *authors: Actor) -> None:
    scene = meter.scene
    scene.draft.add("grant", scene.admin, subject=scene.reader.id, wg=scene.wg, access="write")
    assert scene.draft.post(scene.admin).status_code == 200
    for author in authors:
        scene.append(author, scene.prompt(author, task))


def test_the_device_state_announces_the_usage_api(meter: Meter) -> None:
    assert meter.state(meter.low)["subscriptions"]["api"] >= 2


def test_the_slot_is_the_start_of_its_five_minutes() -> None:
    at = datetime(2026, 11, 26, 13, 37, 42, 123456, tzinfo=UTC)
    assert slot_of(at) == datetime(2026, 11, 26, 13, 35, tzinfo=UTC)


def test_usage_on_the_own_subscription_is_kept_per_person_slot_and_session(meter: Meter) -> None:
    writer, reader, stranger = meter.scene.writer, meter.scene.reader, meter.scene.stranger
    primary = _record(meter, writer, primary=True)
    task, session = meter.session("subscription")
    _prompts(meter, task, writer, reader)
    at = meter.time(-600)  # another slot than now
    assert _push(meter, session, primary, triggered_by=writer.id, at=at) == ("ok", None)
    assert _push(meter, session, primary, triggered_by=writer.id, at=at) == ("ok", None)  # the same slot: added
    assert _push(meter, session, primary, triggered_by=reader.id) == ("ok", None)
    # nobody named, and somebody who wrote no prompt of the task: the session's owner
    assert _push(meter, session, primary, triggered_by=None) == ("ok", None)
    assert _push(meter, session, primary, triggered_by=stranger.id) == ("ok", None)
    # a time after the receive time counts as the receive time
    assert _push(meter, session, primary, triggered_by=reader.id, at=meter.time(3600)) == ("ok", None)
    # no subscription named (an older runner, another access): nothing
    assert _push(meter, session, None, triggered_by=writer.id) == ("ok", None)
    now_slot = slot_of(meter.hub.clock())
    at_slot = slot_of(datetime.fromisoformat(at.replace("Z", "+00:00")))
    found = {(row[2], row[4]): row[5:] for row in _rows(meter)}
    assert {row[0] for row in _rows(meter)} == {primary}
    assert {row[1] for row in _rows(meter)} == {writer.id}
    assert {row[3] for row in _rows(meter)} == {session}
    assert found[(writer.id, at_slot)] == (2, 200, 40, 2000, 60)
    assert found[(writer.id, now_slot)] == (2, 200, 40, 2000, 60)
    assert found[(reader.id, now_slot)] == (2, 200, 40, 2000, 60)
    assert len(found) == 3
    # the rows go with their record
    meter.execute("DELETE FROM hub.credential WHERE id = %s", primary)
    assert _rows(meter) == []


def test_a_subscription_that_may_not_serve_the_session_records_nothing(meter: Meter) -> None:
    writer, reader = meter.scene.writer, meter.scene.reader
    _task, session = meter.session("subscription")
    theirs = _record(meter, reader, primary=True)  # another person's own subscription
    measured = _record(meter, writer, primary=False)  # measure only
    elsewhere = _record(meter, writer, primary=False)
    _use(meter, elsewhere, writer, orgs=[new_id()])
    for record in (theirs, measured, elsewhere, new_id()):
        assert _push(meter, session, record) == ("ok", None)
    assert _rows(meter) == []
    shared = _record(meter, reader, primary=False)
    _use(meter, shared, reader, orgs=[meter.desk.org])
    pooled = _record(meter, reader, primary=False)
    _use(meter, pooled, reader, pool=True)
    assert _push(meter, session, shared) == ("ok", None)
    assert _push(meter, session, pooled) == ("ok", None)
    assert sorted((row[0], row[1], row[2]) for row in _rows(meter)) == sorted(
        [(shared, reader.id, writer.id), (pooled, reader.id, writer.id)]
    )


def _access(meter: Meter, session: str) -> list[str]:
    return [row[0] for row in meter.rows("SELECT access FROM hub.token_usage WHERE session_id = %s", session)]


@pytest.mark.parametrize("primary", [True, False])
def test_the_use_of_an_organizations_second_program_subscription_is_attributed(meter: Meter, primary: bool) -> None:
    """The measured defect of 2026-12-27: sessions ran on the organization's subscription of the second program and
    every view of its use stayed empty (`requests` 0, no task), since only records of the first program were kept."""
    writer, org = meter.scene.writer, meter.desk.org
    record = _second(meter, org, primary=primary, organization=True)
    task, session = meter.session("subscription")
    assert _push(meter, session, record) == ("ok", None)
    assert [(row[0], row[1], row[2], row[3]) for row in _rows(meter)] == [(record, org, writer.id, session)]
    assert _access(meter, session) == ["shared"]
    tokens = sum(COUNTS.values())
    [entry] = _usage(writer, f"period=week&subscription={record}")["subscriptions"]
    assert (entry["subscription_id"], entry["owner_id"], entry["workspace"]) == (record, org, True)
    assert entry["provider"] == "openai"
    assert (entry["total"]["requests"], entry["total"]["tokens"], entry["total"]["sessions"]) == (1, tokens, 1)
    [person] = entry["people"]
    assert [row["session_id"] for row in person["by_session"]] == [session]
    [shared] = writer.browser.get("/v1/me/subscriptions").json()["shared"]
    assert shared["id"] == record
    assert [item["task_id"] for item in shared["tasks"]] == [task]
    assert (shared["mine"]["week"]["requests"], shared["mine"]["week"]["tokens"]) == (1, tokens)
    [served] = writer.browser.get(f"/v1/sessions/{session}").json()["subscriptions"]["served"]
    assert (served["subscription_id"], served["tokens"]) == (record, tokens)


def test_the_use_of_a_persons_second_program_subscription_is_attributed(meter: Meter) -> None:
    writer = meter.scene.writer
    first, second = _record(meter, writer, primary=True), _second(meter, writer.id)
    _task, session = meter.session("subscription")
    assert _push(meter, session, second) == ("ok", None)
    assert [(row[0], row[1]) for row in _rows(meter)] == [(second, writer.id)]
    assert _access(meter, session) == ["own_subscription"]
    resets = meter.time(3 * 86400)
    meter.execute(
        "INSERT INTO hub.subscription_quota (credential_id, owner_id, windows, unreadable, fetched_at, device_id)"
        " VALUES (%s, %s, %s, false, %s, %s)",
        second,
        writer.id,
        Jsonb([{"window": "seven_day", "used_percent": 40, "resets_at": resets, "severity": None}]),
        meter.hub.clock(),
        meter.low.id,
    )
    found = _usage(writer, "period=week")["subscriptions"]
    # the first program's record is listed without use, as before; the second's with its own measured window
    assert [(item["subscription_id"], item["own"], item["total"]["requests"]) for item in found] == [
        (first, True, 0),
        (second, True, 1),
    ]
    assert [item["provider"] for item in found] == ["claude", "openai"]
    assert found[0]["measured"] is None
    assert (found[1]["measured"]["used_percent"], found[1]["measured"]["resets_at"]) == (40, resets)
    assert [person["estimated_percent"] for person in found[1]["people"]] == [40.0]
    # a chosen span measures no window
    [_first, ranged] = _usage(writer, f"period=range&since={meter.time(-3600)}")["subscriptions"]
    assert (ranged["subscription_id"], ranged["measured"], ranged["total"]["requests"]) == (second, None, 1)
    hours = writer.browser.get(f"/v1/me/subscriptions/usage/hours?since={meter.time(-3600)}").json()
    assert [(line["category"], line["provider"], sum(line["tokens"])) for line in hours["lines"]] == [
        ("workspace", "claude", 0),
        ("workspace", "openai", sum(COUNTS.values())),
    ]


def test_a_second_program_subscription_of_somebody_else_records_nothing(meter: Meter) -> None:
    _task, session = meter.session("subscription")
    theirs = _second(meter, meter.scene.reader.id)
    elsewhere = _second(meter, new_id(), organization=True)
    for record in (theirs, elsewhere):
        assert _push(meter, session, record) == ("ok", None)
    assert _rows(meter) == []
    assert _access(meter, session) == ["unknown"]  # never the session's own access: another record served it


@pytest.mark.parametrize(("kind", "primary"), [(FIRST, False), (SECOND, False), (SECOND, True)])
def test_a_subscription_the_caller_used_before_leaving_its_organization_is_no_persons_own_one(
    meter: Meter, kind: str, primary: bool
) -> None:
    """The subscription is outside the caller's workspace now: the caller's own row alone, and no `primary`, which the
    clients read as a person's own subscription - for either program, also for the primary record an organization holds
    of the second one."""
    writer, org = meter.scene.writer, meter.desk.org
    record = _second(meter, org, primary=primary, organization=True, kind=kind)
    # the database wrote the mirror of the second program's record itself (`credential_org_use_insert`)
    meter.execute(
        "INSERT INTO hub.subscription_use (credential_id, owner_id, pool, orgs, set_at) VALUES (%s, %s, false, %s, %s)"
        " ON CONFLICT (credential_id) DO NOTHING",
        record,
        org,
        Jsonb([org]),
        meter.hub.clock(),
    )
    _task, session = meter.session("subscription")
    assert _push(meter, session, record) == ("ok", None)
    meter.execute(
        "UPDATE hub.org_member SET removed_seq = joined_seq + 1 WHERE org_id = %s AND principal_id = %s", org, writer.id
    )
    [entry] = _usage(writer, "period=week")["subscriptions"]
    assert (entry["subscription_id"], entry["primary"], entry["workspace"], entry["total"]) == (
        record,
        False,
        False,
        None,
    )
    assert entry["provider"] == BOTH[kind]


def _used_under(meter: Meter, record: str, *owners: str, person: Actor | None = None) -> None:
    """One use of `record` by the writer, or by `person`, of 10 tokens each, while each of `owners` held it, in slots of
    their own."""
    for index, owner in enumerate(owners):
        meter.execute(
            "INSERT INTO hub.subscription_usage (credential_id, owner_id, user_id, org_id, session_id, slot, requests,"
            " input_tokens, output_tokens, cache_read_tokens, cache_write_tokens)"
            " VALUES (%s, %s, %s, %s, %s, %s, 1, 10, 0, 0, 0)",
            record,
            owner,
            (person or meter.scene.writer).id,
            meter.desk.org,
            new_id(),
            slot_of(meter.hub.clock() - timedelta(minutes=10 * (index + 1))),
        )


@pytest.mark.parametrize("kind", BOTH)
def test_a_subscription_an_organization_held_at_the_use_is_no_persons_own_one(meter: Meter, kind: str) -> None:
    """A transfer keeps the owner of the use: the entry names the organization, so it is not `primary`, although the
    record is a person's own one now. Used under both, it is one entry, of the owner that holds it now."""
    reader, org = meter.scene.reader, meter.desk.org
    record = _record(meter, reader, primary=True, kind=kind)
    _used_under(meter, record, org)
    [entry] = _usage(meter.scene.writer, "period=week")["subscriptions"]
    assert (entry["subscription_id"], entry["owner_id"], entry["primary"]) == (record, org, False)
    assert entry["provider"] == BOTH[kind]
    again = _record(meter, meter.scene.admin, primary=True, kind=kind)
    _used_under(meter, again, meter.scene.admin.id, org, new_id())
    found = _usage(meter.scene.writer, "period=week")
    named = {entry["subscription_id"]: (entry["owner_id"], entry["primary"]) for entry in found["subscriptions"]}
    assert len(found["subscriptions"]) == 2
    assert named == {record: (org, False), again: (meter.scene.admin.id, True)}
    assert (found["people_total"]["requests"], found["people_total"]["tokens"]) == (4, 40)


@pytest.mark.parametrize("kind", BOTH)
def test_a_subscription_the_caller_took_back_is_listed_and_counted_once(meter: Meter, kind: str) -> None:
    """The caller used the subscription while the organization held it and holds it now: the own entry alone, with the
    use of both times, and its tokens once in `people`."""
    writer = meter.scene.writer
    record = _record(meter, writer, primary=True, kind=kind)
    _used_under(meter, record, writer.id, meter.desk.org)
    found = _usage(writer, "period=week")
    [entry] = found["subscriptions"]
    assert (entry["subscription_id"], entry["owner_id"], entry["own"], entry["primary"]) == (
        record,
        writer.id,
        True,
        True,
    )
    assert (entry["total"]["requests"], entry["total"]["tokens"]) == (2, 20)
    [person] = found["people"]
    assert (person["user_id"], person["requests"], person["tokens"]) == (writer.id, 2, 20)
    assert found["people_total"]["tokens"] == 20


@pytest.mark.parametrize("both", [False, True])
@pytest.mark.parametrize("kind", BOTH)
def test_a_subscription_the_caller_gave_away_keeps_the_own_use_alone(meter: Meter, kind: str, both: bool) -> None:
    """The caller held the subscription at the use, and an organization the caller is no member of holds it now: listed
    once with the caller's own row, also when the caller used it under both owners, and nothing of anybody else, since
    it is no own one any more. The hours of the page count the same tokens."""
    writer, reader, elsewhere = meter.scene.writer, meter.scene.reader, new_id()
    record = _second(meter, elsewhere, primary=False, organization=True, kind=kind)
    _used_under(meter, record, writer.id, *([elsewhere] if both else []))
    _used_under(meter, record, writer.id, elsewhere, person=reader)
    meter.sum_hours()
    tokens = 20 if both else 10
    found = _usage(writer, "period=week")
    [entry] = found["subscriptions"]
    assert (entry["subscription_id"], entry["owner_id"]) == (record, elsewhere if both else writer.id)
    assert (entry["own"], entry["workspace"], entry["primary"], entry["total"]) == (False, False, False, None)
    assert entry["provider"] == BOTH[kind]
    assert [(p["user_id"], p["tokens"], p["token_share"]) for p in entry["people"]] == [
        (writer.id, tokens, tokens / (tokens + 20))
    ]
    assert [(p["user_id"], p["tokens"]) for p in found["people"]] == [(writer.id, tokens)]
    assert (found["people_total"]["people"], found["people_total"]["tokens"]) == (1, tokens)
    # asked for alone: the caller's sessions only
    [asked] = _usage(writer, f"period=week&subscription={record}")["subscriptions"]
    [person] = asked["people"]
    assert (person["user_id"], len(person["by_session"]), asked["total"]) == (writer.id, tokens // 10, None)
    hours = writer.browser.get(f"/v1/me/subscriptions/usage/hours?since={meter.time(-3600)}").json()
    assert [(line["category"], line["provider"], sum(line["tokens"])) for line in hours["lines"]] == [
        ("other", BOTH[kind], tokens)
    ]


def _workspace(meter: Meter, kind: str) -> tuple[str, str]:
    """A subscription of the caller's workspace and the one that holds it: another person who released it for the first
    program, the organization for the second."""
    if kind == SECOND:
        return _second(meter, meter.desk.org, primary=False, organization=True), meter.desk.org
    record = _record(meter, meter.scene.reader, primary=False)
    _use(meter, record, meter.scene.reader, orgs=[meter.desk.org])
    return record, meter.scene.reader.id


def _resets_soon(meter: Meter, record: str, owner: str) -> str:
    """A reading of `record` whose five hours began 15 minutes ago: the first use of `_used_under` lies in them, the
    second before them, although it is less than five hours old. The start of that window."""
    resets = meter.hub.clock() + timedelta(hours=5, minutes=-15)
    meter.execute(
        "INSERT INTO hub.subscription_quota (credential_id, owner_id, windows, unreadable, fetched_at, device_id)"
        " VALUES (%s, %s, %s, false, %s, %s)",
        record,
        owner,
        Jsonb([window("five_hour", 40, format_time(resets))]),
        meter.hub.clock(),
        meter.low.id,
    )
    return format_time(resets - timedelta(hours=5))


@pytest.mark.parametrize("workspace", [False, True])
@pytest.mark.parametrize("kind", BOTH)
def test_the_owner_an_entry_names_held_the_subscription_inside_its_window(
    meter: Meter, kind: str, workspace: bool
) -> None:
    """The quota was reset between two uses under two owners. Only the use after the reset is reported, so its owner is
    named, although the present holder held the subscription at the use before; a chosen span with both names it."""
    writer, former = meter.scene.writer, new_id()
    if workspace:
        record, holder = _workspace(meter, kind)
    else:
        holder = new_id()
        record = _second(meter, holder, primary=False, organization=True, kind=kind)
    since = _resets_soon(meter, record, holder)
    _used_under(meter, record, former, holder)
    [entry] = _usage(writer, "period=five_hour")["subscriptions"]
    assert (entry["since"], entry["measured"]["used_percent"]) == (since, 40)
    assert (entry["subscription_id"], entry["owner_id"], entry["workspace"]) == (record, former, workspace)
    assert (entry["own"], entry["primary"], [person["tokens"] for person in entry["people"]]) == (False, False, [10])
    [both] = _usage(writer, f"period=range&since={meter.time(-3600)}")["subscriptions"]
    assert (both["owner_id"], [person["tokens"] for person in both["people"]]) == (holder, [20])


@pytest.mark.parametrize("kind", BOTH)
def test_a_workspace_subscription_names_the_earlier_holder_of_the_use_the_caller_sees(meter: Meter, kind: str) -> None:
    """All use of the caller's workspace happened under the earlier holder. That the present one held the subscription
    at a use of another organization's session, which the caller may not see, names nobody and shows nothing."""
    writer, reader, former = meter.scene.writer, meter.scene.reader, new_id()
    record, holder = _workspace(meter, kind)
    _used_under(meter, record, former, person=reader)
    [entry] = _usage(writer, "period=week")["subscriptions"]
    assert (entry["subscription_id"], entry["owner_id"], entry["workspace"]) == (record, former, True)
    assert (entry["own"], entry["primary"], entry["total"]["tokens"]) == (False, False, 10)
    _used_under(meter, record, holder, person=meter.scene.stranger)
    meter.execute("UPDATE hub.subscription_usage SET org_id = %s WHERE user_id = %s", new_id(), meter.scene.stranger.id)
    [entry] = _usage(writer, "period=week")["subscriptions"]
    assert (entry["owner_id"], entry["total"]["tokens"]) == (former, 10)
    assert [(p["user_id"], p["token_share"]) for p in entry["people"]] == [(reader.id, 0.5)]
    # used by the workspace under the present holder as well: that one
    _used_under(meter, record, holder)
    [entry] = _usage(writer, "period=week")["subscriptions"]
    assert (entry["owner_id"], entry["total"]["tokens"]) == (holder, 20)


@pytest.mark.parametrize("kind", BOTH)
def test_a_transfer_while_the_answer_is_read_lists_the_subscription_once(
    meter: Meter, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """The caller's subscription goes to the workspace after the caller's records were read and before the workspace's
    are: the answer is the one of before the transfer, and the next one that of after it."""
    writer, reader, org, real = meter.scene.writer, meter.scene.reader, meter.desk.org, shared_rule.usable_by
    record = _record(meter, writer, primary=kind == SECOND, kind=kind)
    _used_under(meter, record, writer.id)
    transfers: list[str] = []

    def usable_by(*args: Any, **kwargs: Any) -> Any:
        if not transfers:
            transfers.append(record)
            to, held = (org, "org") if kind == SECOND else (reader.id, "user")
            meter.execute(
                "UPDATE hub.credential SET owner_id = %s, owner_kind = %s, is_primary = false WHERE id = %s",
                to,
                held,
                record,
            )
            if kind == FIRST:
                _use(meter, record, reader, orgs=[org])
        return real(*args, **kwargs)

    monkeypatch.setattr(usage, "usable_by", usable_by)
    found = _usage(writer, "period=week")
    assert transfers == [record]
    [entry] = found["subscriptions"]
    assert (entry["subscription_id"], entry["own"], entry["workspace"]) == (record, True, False)
    assert found["people_total"]["tokens"] == 10
    found = _usage(writer, "period=week")
    [entry] = found["subscriptions"]
    assert (entry["subscription_id"], entry["own"], entry["workspace"]) == (record, False, True)
    # the only use happened while the caller held it
    assert (entry["owner_id"], entry["primary"], found["people_total"]["tokens"]) == (writer.id, False, 10)


def test_the_owner_sees_every_person_with_the_estimated_share(meter: Meter) -> None:
    writer, reader = meter.scene.writer, meter.scene.reader
    primary = _record(meter, writer, primary=True)
    resets = meter.time(3 * 3600)
    assert meter.quota(writer.id, window("five_hour", 40, resets), window("seven_day", 10)) == ("ok", None)
    task, session = meter.session("subscription")
    _prompts(meter, task, writer, reader)
    for _ in range(3):
        assert _push(meter, session, primary, triggered_by=writer.id) == ("ok", None)
    assert _push(meter, session, primary, triggered_by=reader.id) == ("ok", None)
    # before the running window began: not counted in it
    assert _push(meter, session, primary, triggered_by=reader.id, at=meter.time(-3 * 3600)) == ("ok", None)
    answer = _usage(writer, "period=five_hour")
    assert (answer["period"], "since" in answer) == ("five_hour", False)
    [entry] = answer["subscriptions"]
    assert (entry["subscription_id"], entry["owner_id"], entry["primary"], entry["own"]) == (
        primary,
        writer.id,
        True,
        True,
    )
    assert entry["provider"] == "claude"
    reset = datetime.fromisoformat(resets.replace("Z", "+00:00"))
    assert entry["since"] == format_time(reset - timedelta(hours=5))
    assert entry["until"] <= meter.time()
    assert (entry["measured"]["used_percent"], entry["measured"]["resets_at"]) == (40, resets)
    tokens = sum(COUNTS.values())
    assert entry["total"] == {
        "requests": 4,
        **{name: value * 4 for name, value in COUNTS.items()},
        "tokens": tokens * 4,
        "sessions": 1,
    }
    assert [(p["user_id"], p["tokens"], p["sessions"]) for p in entry["people"]] == [
        (writer.id, tokens * 3, 1),
        (reader.id, tokens, 1),
    ]
    assert [p["token_share"] for p in entry["people"]] == [0.75, 0.25]
    assert [p["estimated_percent"] for p in entry["people"]] == [30.0, 10.0]
    # the week has no reset in the reading: the last 7 days count, no share of the quota
    [week] = _usage(writer, "period=week")["subscriptions"]
    assert week["measured"] is None
    until = datetime.fromisoformat(week["until"].replace("Z", "+00:00"))
    assert week["since"] == format_time(until - timedelta(days=7))
    assert [p["estimated_percent"] for p in week["people"]] == [None, None]
    assert week["total"]["tokens"] == tokens * 5


def test_a_member_sees_the_whole_use_of_the_workspace(meter: Meter) -> None:
    """ADR-896: another owner's subscription the caller's sessions may use through the caller's organization is one of
    the caller's workspace: every person of the organization's use and the total, like the owner."""
    writer, reader = meter.scene.writer, meter.scene.reader
    shared = _record(meter, reader, primary=False)
    _use(meter, shared, reader, orgs=[meter.desk.org])
    # nobody used it yet: a subscription of the workspace is listed only once somebody used it
    assert _usage(writer, "period=week")["subscriptions"] == []
    task, session = meter.session("subscription")
    _prompts(meter, task, writer, reader)
    assert _push(meter, session, shared, triggered_by=writer.id) == ("ok", None)
    assert _push(meter, session, shared, triggered_by=reader.id) == ("ok", None)
    tokens = sum(COUNTS.values())
    [theirs] = _usage(writer, "period=week")["subscriptions"]
    assert (theirs["own"], theirs["workspace"], theirs["owner_id"]) == (False, True, reader.id)
    assert theirs["provider"] == "claude"
    assert theirs["total"] == {
        "requests": 2,
        **{name: value * 2 for name, value in COUNTS.items()},
        "tokens": tokens * 2,
        "sessions": 1,
    }
    assert sorted((p["user_id"], p["token_share"]) for p in theirs["people"]) == sorted(
        [(writer.id, 0.5), (reader.id, 0.5)]
    )
    # every person's sessions as well, when asked for this subscription
    [asked] = _usage(writer, f"period=week&subscription={shared}")["subscriptions"]
    assert {p["user_id"]: [row["session_id"] for row in p["by_session"]] for p in asked["people"]} == {
        writer.id: [session],
        reader.id: [session],
    }
    # the owner sees both people, as before
    [owned] = _usage(reader, "period=week")["subscriptions"]
    assert (owned["own"], owned["workspace"], {p["user_id"] for p in owned["people"]}) == (
        True,
        False,
        {writer.id, reader.id},
    )
    # a member who used none of it sees it all the same
    [seen] = _usage(meter.scene.admin, "period=week")["subscriptions"]
    assert (seen["workspace"], seen["total"], seen["people"]) == (True, theirs["total"], theirs["people"])


def test_an_answer_above_its_bound_is_logged_never_cut(
    meter: Meter, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The workspace may hold more subscriptions than the contract's bound (`MAX_ANSWER`): logged, never cut."""
    assert usage.MAX_ANSWER == 2 * 200 + 5000 + 1000  # the own ones of both programs, the shared ones, the used ones
    writer = meter.scene.writer
    _record(meter, writer, primary=True)
    _record(meter, writer, primary=False)
    monkeypatch.setattr(usage, "MAX_ANSWER", 1)
    with caplog.at_level("WARNING", logger="agent_hub.subscriptions"):
        assert len(_usage(writer, "period=week")["subscriptions"]) == 2
    assert f"subscriptions_usage_over_answer user={writer.id} count=2 bound=1" in caplog.text
    caplog.clear()
    monkeypatch.setattr(usage, "MAX_ANSWER", 2)
    with caplog.at_level("WARNING", logger="agent_hub.subscriptions"):
        assert len(_usage(writer, "period=week")["subscriptions"]) == 2
    assert "subscriptions_usage_over_answer" not in caplog.text


@pytest.mark.parametrize("kind", BOTH)
def test_the_use_of_another_organization_and_outside_the_workspace_stays_hidden(meter: Meter, kind: str) -> None:
    """The use of a workspace subscription by another organization's sessions is not the member's to see (ADR-896
    section 2); another owner's subscription outside the workspace keeps the caller's row only (ADR-103 section 3).
    The workspace has a subscription of the first program by its owner's release, one of the second by holding it."""
    writer, reader, admin = meter.scene.writer, meter.scene.reader, meter.scene.admin
    elsewhere = new_id()
    if kind == FIRST:
        holder = reader.id
        shared = _record(meter, reader, primary=False)
        _use(meter, shared, reader, orgs=[meter.desk.org])
    else:
        holder = meter.desk.org
        shared = _second(meter, holder, primary=False, organization=True)
    # the reader's own sessions only: no workspace subscription
    theirs = _record(meter, reader, primary=True, kind=kind)
    owners = {shared: holder, theirs: reader.id}
    now = meter.hub.clock()
    for record, person, org, tokens in (
        (shared, reader, meter.desk.org, 100),
        (shared, reader, elsewhere, 1000),  # the reader's use in another organization
        (shared, writer, elsewhere, 10),  # the writer's own use counts wherever it was
        (theirs, writer, meter.desk.org, 7),
        (theirs, reader, meter.desk.org, 9),
    ):
        meter.execute(
            "INSERT INTO hub.subscription_usage (credential_id, owner_id, user_id, org_id, session_id, slot, requests,"
            " input_tokens, output_tokens, cache_read_tokens, cache_write_tokens)"
            " VALUES (%s, %s, %s, %s, %s, %s, 1, %s, 0, 0, 0)",
            record,
            owners[record],
            person.id,
            org,
            new_id(),
            slot_of(now - timedelta(minutes=10)),
            tokens,
        )
    found = {entry["subscription_id"]: entry for entry in _usage(writer, "period=week")["subscriptions"]}
    assert {record: (entry["owner_id"], entry["provider"]) for record, entry in found.items()} == {
        shared: (holder, BOTH[kind]),
        theirs: (reader.id, BOTH[kind]),
    }
    entry = found[shared]
    assert (entry["workspace"], entry["total"]["tokens"]) == (True, 110)
    # the shares stay those of all tokens on the subscription
    assert sorted((p["user_id"], p["tokens"], p["token_share"]) for p in entry["people"]) == sorted(
        [(reader.id, 100, 100 / 1110), (writer.id, 10, 10 / 1110)]
    )
    outside = found[theirs]
    assert (outside["workspace"], outside["total"]) == (False, None)
    assert [(p["user_id"], p["tokens"]) for p in outside["people"]] == [(writer.id, 7)]
    # the admin used neither: the workspace's use of the scene's organization only
    [seen] = _usage(admin, "period=week")["subscriptions"]
    assert (seen["subscription_id"], seen["total"]["tokens"]) == (shared, 100)
    assert [p["user_id"] for p in seen["people"]] == [reader.id]


def test_a_record_the_caller_cannot_open_is_read_the_same_way_for_both_programs(meter: Meter) -> None:
    """ADR-1882 as amended on 2026-12-27: `provider` is the family of the record's kind, also of another owner's record
    outside the workspace (`FOREIGN`), which `GET /v1/subscriptions/{id}` answers the caller with `404`. The hub keeps
    no use of a record that may not serve the session (`outbox._UPSERT`), so the rows are written here. A person's own
    subscription of either program is named `primary`, one the owner released no more is not, and each has its own
    measured window: the first program's primary record the one kept with its owner, every other the one kept with the
    record."""
    writer, reader = meter.scene.writer, meter.scene.reader
    kept = [(FIRST, True), (FIRST, False), (SECOND, True), (SECOND, False)]
    records = {_record(meter, reader, primary=primary, kind=kind): (kind, primary) for kind, primary in kept}
    used = {record: 10.0 * (index + 1) for index, record in enumerate(records)}
    resets, now = meter.time(3 * 86400), meter.hub.clock()
    for record, (kind, primary) in records.items():
        if (kind, primary) == (FIRST, True):
            meter.execute(
                'INSERT INTO hub.quota_snapshot (owner_id, "window", used_percent, resets_at, fetched_at, device_id)'
                " VALUES (%s, 'seven_day', %s, %s, %s, %s)",
                reader.id,
                used[record],
                resets,
                now,
                meter.low.id,
            )
        else:
            meter.execute(
                "INSERT INTO hub.subscription_quota (credential_id, owner_id, windows, unreadable, fetched_at,"
                " device_id) VALUES (%s, %s, %s, false, %s, %s)",
                record,
                reader.id,
                Jsonb([window("seven_day", used[record], resets)]),
                now,
                meter.low.id,
            )
        meter.execute(
            "INSERT INTO hub.subscription_usage (credential_id, owner_id, user_id, org_id, session_id, slot, requests,"
            " input_tokens, output_tokens, cache_read_tokens, cache_write_tokens)"
            " VALUES (%s, %s, %s, %s, %s, %s, 1, 7, 0, 0, 0)",
            record,
            reader.id,
            writer.id,
            meter.desk.org,
            new_id(),
            slot_of(meter.hub.clock() - timedelta(minutes=10)),
        )
        assert writer.browser.get(f"/v1/subscriptions/{record}").status_code == 404
    listed = _usage(writer, "period=week")["subscriptions"]
    assert {entry["subscription_id"]: (entry["provider"], entry["primary"]) for entry in listed} == {
        record: (BOTH[kind], primary) for record, (kind, primary) in records.items()
    }
    assert [(entry["own"], entry["workspace"], entry["total"]) for entry in listed] == [(False, False, None)] * 4
    assert {entry["subscription_id"]: entry["measured"]["used_percent"] for entry in listed} == used
    # the caller alone used each of them: the estimated share is the whole measured use
    assert {entry["subscription_id"]: entry["people"][0]["estimated_percent"] for entry in listed} == used


def test_another_persons_window_counts_from_its_start(meter: Meter) -> None:
    """The running window of another person's subscription began after the caller's last use: not listed."""
    writer, reader = meter.scene.writer, meter.scene.reader
    meter.subscribe(reader)
    shared = _record(meter, reader, primary=False)
    _use(meter, shared, reader, orgs=[meter.desk.org])
    reading = window("five_hour", 12, meter.time(3600))  # began 4 hours ago
    assert _reading(meter, reader, shared, reading) == ("ok", None)
    _task, session = meter.session("subscription")
    assert _push(meter, session, shared, at=meter.time(-int(4.5 * 3600))) == ("ok", None)
    assert _usage(writer, "period=five_hour")["subscriptions"] == []
    assert len(_usage(writer, "period=week")["subscriptions"]) == 1


def test_a_chosen_range(meter: Meter) -> None:
    writer = meter.scene.writer
    primary = _record(meter, writer, primary=True)
    _task, session = meter.session("subscription")
    assert _push(meter, session, primary, at=meter.time(-2 * 86400)) == ("ok", None)
    since, until = meter.time(-3 * 86400), meter.time(-86400)
    answer = _usage(writer, f"period=range&since={since}&until={until}")
    assert (answer["since"], answer["until"]) == (since, until)
    [entry] = answer["subscriptions"]
    assert (entry["measured"], entry["total"]["requests"], entry["people"][0]["estimated_percent"]) == (None, 1, None)
    # nothing in a span without use; an own subscription is listed anyway
    [empty] = _usage(writer, f"period=range&since={until}")["subscriptions"]
    assert (empty["people"], empty["total"]["tokens"]) == ([], 0)


@pytest.mark.parametrize(
    ("period", "since", "until", "pointer"),
    [
        (None, None, None, "/period"),
        ("month", None, None, "/period"),
        ("five_hour", "2026-11-01T00:00:00.000Z", None, "/since"),
        ("week", None, "2026-11-01T00:00:00.000Z", "/until"),
        ("range", None, None, "/since"),
        ("range", "yesterday", None, "/since"),
        ("range", "2026-01-01T00:00:00.000Z", "2026-11-01T00:00:00.000Z", "/since"),
    ],
)
def test_malformed_periods_are_refused(period: str | None, since: str | None, until: str | None, pointer: str) -> None:
    """The query the contract refuses (the test client checks requests against it) is refused by the hub too."""
    with pytest.raises(HubError) as refused:
        usage.checked(period, since, until, datetime(2026, 11, 26, 12, tzinfo=UTC))
    assert refused.value.code == "request_invalid"
    assert refused.value.detail == {"pointers": [pointer]}


def test_the_window_follows_the_reading() -> None:
    now = datetime(2026, 11, 26, 12, tzinfo=UTC)
    later = format_time(now + timedelta(hours=1))
    reading = {
        "fetched_at": format_time(now),
        "unreadable": False,
        "windows": [
            {"window": "seven_day", "used_percent": 5.0, "resets_at": None},
            window("five_hour", 20, later),
        ],
    }
    found = usage.window_span("five_hour", reading, now)
    assert found.since == now - timedelta(hours=4)
    assert found.measured == {"used_percent": 20, "resets_at": later, "fetched_at": format_time(now)}
    assert usage.window_span("week", reading, now).measured is None  # no reset known
    gone = {**reading, "windows": [window("five_hour", 20, format_time(now - timedelta(minutes=1)))]}
    assert usage.window_span("five_hour", gone, now) == usage.Span(now - timedelta(hours=5), now, None)
    assert usage.window_span("five_hour", {**reading, "unreadable": True}, now).measured is None
    assert usage.window_span("five_hour", None, now).measured is None


def test_checked_periods() -> None:
    now = datetime(2026, 11, 26, 12, tzinfo=UTC)
    assert usage.checked("week", None, None, now) == ("week", None)
    found = usage.checked("range", format_time(now - timedelta(days=1)), None, now)
    assert found == ("range", usage.Span(now - timedelta(days=1), now, None))
    with pytest.raises(HubError):
        usage.checked(None, None, None, now)


def _row(meter: Meter, record: str, owner: Actor, *, user: str, session: str, tokens: int) -> None:
    """One row of use of `record` by `user` in `session` ten minutes ago in the scene's organization."""
    meter.execute(
        "INSERT INTO hub.subscription_usage (credential_id, owner_id, user_id, org_id, session_id, slot, requests,"
        " input_tokens, output_tokens, cache_read_tokens, cache_write_tokens) VALUES (%s, %s, %s, %s, %s, %s, 1, %s,"
        " 0, 0, 0)",
        record,
        owner.id,
        user,
        meter.desk.org,
        session,
        slot_of(meter.hub.clock() - timedelta(minutes=10)),
        tokens,
    )


def test_the_use_per_person_across_subscriptions(meter: Meter) -> None:
    """The owner's decision of 2026-12-11: one row per person - a person on two subscriptions (one of them of the
    workspace, shared with its owner), an agent as its own person - with the consumption in percent of one
    subscription's quota, the most consumed first, and the subscriptions only as the person's detail."""
    writer, reader = meter.scene.writer, meter.scene.reader
    meter.subscribe(reader)
    primary = _record(meter, writer, primary=True)
    shared = _record(meter, reader, primary=False)
    _use(meter, shared, reader, orgs=[meter.desk.org])
    assert meter.quota(writer.id, window("five_hour", 40, meter.time(3 * 3600))) == ("ok", None)
    assert _reading(meter, reader, shared, window("five_hour", 60, meter.time(2 * 3600))) == ("ok", None)
    agent, first, second = new_id(), new_id(), new_id()
    _row(meter, primary, writer, user=writer.id, session=first, tokens=300)
    _row(meter, primary, writer, user=agent, session=second, tokens=100)
    _row(meter, shared, reader, user=writer.id, session=first, tokens=100)  # the same session on the other one
    _row(meter, shared, reader, user=reader.id, session=first, tokens=100)  # and a second person in that session
    answer = _usage(writer, "period=five_hour")
    people = answer["people"]
    assert [p["user_id"] for p in people] == [writer.id, reader.id, agent]
    assert [p["quota_percent"] for p in people] == pytest.approx([60.0, 30.0, 10.0])
    assert [p["quota_share"] for p in people] == pytest.approx([0.6, 0.3, 0.1])
    assert [p["token_share"] for p in people] == pytest.approx([4 / 6, 1 / 6, 1 / 6])
    assert [(p["tokens"], p["input_tokens"], p["requests"], p["sessions"]) for p in people] == [
        (400, 400, 2, 1),
        (100, 100, 1, 1),
        (100, 100, 1, 1),
    ]
    # the detail: the subscriptions of a person, the largest estimated share first (a tie: the most tokens)
    assert people[0]["subscriptions"] == [
        {"subscription_id": key, "provider": "claude", "tokens": count, "token_share": share, "estimated_percent": 30.0}
        for key, count, share in ((primary, 300, 0.75), (shared, 100, 0.5))
    ]
    assert [s["subscription_id"] for s in people[2]["subscriptions"]] == [primary]
    total = answer["people_total"]
    assert total == {
        "people": 3,
        "requests": 4,
        "input_tokens": 600,
        "output_tokens": 0,
        "cache_read_tokens": 0,
        "cache_write_tokens": 0,
        "tokens": 600,
        # two sessions: the one of the writer and the reader on both subscriptions, and the agent's
        "sessions": 2,
        "quota_percent": pytest.approx(100.0),
    }
    # the week has no measured window: no consumption, the most tokens first, then the user ID
    week = _usage(writer, "period=week")
    assert [p["quota_percent"] for p in week["people"]] == [None, None, None]
    assert [p["quota_share"] for p in week["people"]] == [None, None, None]
    assert week["people"][0]["user_id"] == writer.id
    assert [p["user_id"] for p in week["people"][1:]] == sorted([reader.id, agent])
    assert week["people_total"]["quota_percent"] is None
    # a chosen span measures nothing either
    since = meter.time(-86400)
    assert _usage(writer, f"period=range&since={since}")["people_total"]["quota_percent"] is None
    # the filter of a session keeps only the people of its use and changes no figure
    narrowed = _usage(writer, f"period=five_hour&session={second}")
    assert [(p["user_id"], p["tokens"], p["quota_percent"]) for p in narrowed["people"]] == [
        (agent, 100, pytest.approx(10.0))
    ]
    # the reader owns the shared one and never used the writer's: both people of the shared one with equal figures (by
    # user ID), not the writer's agent
    seen = _usage(reader, "period=five_hour")
    assert [(p["user_id"], p["quota_percent"]) for p in seen["people"]] == [
        (user, pytest.approx(30.0)) for user in sorted([writer.id, reader.id])
    ]


def test_the_first_people_come_without_the_entries(meter: Meter, monkeypatch: pytest.MonkeyPatch) -> None:
    """`people`: the first people of the whole answer with its figures, at most `PERSON_SUBSCRIPTIONS` subscriptions of
    each with the number of all, and the entries only as their numbers (LISTS-ADMIN)."""
    writer, agent, session = meter.scene.writer, new_id(), new_id()
    primary, further = _record(meter, writer, primary=True), _record(meter, writer, primary=False)
    _record(meter, writer, primary=False)  # used by nobody
    _row(meter, primary, writer, user=writer.id, session=session, tokens=300)
    _row(meter, further, writer, user=writer.id, session=session, tokens=200)
    _row(meter, primary, writer, user=agent, session=session, tokens=100)
    whole = _usage(writer, "period=week")
    assert "subscriptions_total" not in whole
    assert "subscriptions_total" not in whole["people"][0]
    first = _usage(writer, "period=week&people=1")
    assert first == {
        "period": "week",
        "subscriptions": [],
        "subscriptions_total": 3,
        "subscriptions_unused": 1,
        "people": [{**whole["people"][0], "subscriptions_total": 2}],
        "people_total": whole["people_total"],
    }
    assert first["people_total"]["people"] == 2
    # more than one shows of each: the first ones, with the number of all
    monkeypatch.setattr(usage, "PERSON_SUBSCRIPTIONS", 1)
    [mine, other] = _usage(writer, "period=week&people=100")["people"]
    assert (mine["subscriptions"], mine["subscriptions_total"]) == (whole["people"][0]["subscriptions"][:1], 2)
    assert (other["user_id"], other["subscriptions_total"]) == (agent, 1)


def test_the_first_people_name_the_address_of_another_owners_subscription(meter: Meter) -> None:
    """No entry is there to name it, so a person's subscription of another owner carries the sealed address of its
    entry (ADR-1892 section 6e); an own one carries none, and the whole answer names it with the entry alone."""
    writer, reader, session = meter.scene.writer, meter.scene.reader, new_id()
    own, shared = _record(meter, writer, primary=True), _record(meter, reader, primary=False)
    _use(meter, shared, reader, orgs=[meter.desk.org])
    _row(meter, own, writer, user=writer.id, session=session, tokens=300)
    _row(meter, shared, reader, user=writer.id, session=session, tokens=100)
    whole = _usage(writer, "period=week")
    [address] = [entry["address"] for entry in whole["subscriptions"] if entry["subscription_id"] == shared]
    assert address["sealed"]["org_id"] == meter.desk.org
    assert not any("address" in use for use in whole["people"][0]["subscriptions"])
    [person] = _usage(writer, "period=week&people=1")["people"]
    uses = {use["subscription_id"]: use for use in person["subscriptions"]}
    assert uses[shared]["address"] == address
    assert "address" not in uses[own]


@pytest.mark.parametrize("people", ["0", "101", "01", "x", "", "\u0661"])
def test_a_number_of_people_that_does_not_fit_is_refused(people: str) -> None:
    with pytest.raises(HubError) as refused:
        usage.narrowed(None, None, None, None, people)
    assert (refused.value.code, refused.value.detail) == ("request_invalid", {"pointers": ["/people"]})


@pytest.mark.parametrize("name", ["session", "task", "subscription"])
def test_the_first_people_are_not_asked_beside_a_filter(name: str) -> None:
    with pytest.raises(HubError) as refused:
        usage.narrowed(**{"session": None, "task": None, name: new_id()}, people="10")
    assert (refused.value.code, refused.value.detail) == ("request_invalid", {"pointers": ["/people"]})
    assert usage.narrowed(None, None, people="100").first == 100


def test_the_filter_keeps_the_sessions_with_the_figures_of_the_same_subscriptions(meter: Meter) -> None:
    """With `session`, a person kept on one subscription and left out on another counts only the sessions of the
    subscription the person is kept on, like the tokens; a subscription the filter drops adds no session."""
    writer, reader = meter.scene.writer, meter.scene.reader
    primary = _record(meter, writer, primary=True)
    shared = _record(meter, reader, primary=False)
    _use(meter, shared, reader, orgs=[meter.desk.org])
    first, second = new_id(), new_id()
    _row(meter, primary, writer, user=writer.id, session=first, tokens=300)
    _row(meter, shared, reader, user=writer.id, session=second, tokens=100)
    _row(meter, shared, reader, user=reader.id, session=first, tokens=100)
    whole = _usage(writer, "period=week")
    assert {p["user_id"]: (p["tokens"], p["sessions"]) for p in whole["people"]} == {
        writer.id: (400, 2),
        reader.id: (100, 1),
    }
    assert whole["people_total"]["sessions"] == 2
    # the filter keeps the writer on the own subscription only and the reader on the shared one, where it leaves the
    # writer out: the writer's session on the shared one does not count
    narrowed = _usage(writer, f"period=week&session={first}")
    found = {p["user_id"]: p for p in narrowed["people"]}
    assert {user: (p["tokens"], p["sessions"]) for user, p in found.items()} == {
        writer.id: (300, 1),
        reader.id: (100, 1),
    }
    assert [s["subscription_id"] for s in found[writer.id]["subscriptions"]] == [primary]
    assert (narrowed["people_total"]["sessions"], narrowed["people_total"]["people"]) == (1, 2)
    # a session no subscription served: nobody
    empty = _usage(writer, f"period=week&session={new_id()}")
    assert (empty["people"], empty["people_total"]["sessions"]) == ([], 0)


def test_people_of_without_use_and_without_consumption() -> None:
    """Nobody: no person, zero sums, no consumption; a measured window at 0 %: a share of 0, never a division by 0."""
    people, total = usage.people_of([], {})
    assert people == []
    assert total == {
        "people": 0,
        **dict.fromkeys((*FIGURES, "tokens", "sessions"), 0),
        "quota_percent": None,
    }
    user = "0193000b-0000-7000-8000-00000000000b"
    person = {
        "user_id": user,
        **dict.fromkeys((*FIGURES, "tokens", "sessions"), 0),
        "token_share": 0.0,
        "estimated_percent": 0.0,
    }
    entry = {"subscription_id": "01930050-0000-7000-8000-000000000050", "provider": "openai", "people": [person]}
    [found], total = usage.people_of([entry], {user: {"s"}})
    assert (found["quota_percent"], found["quota_share"], found["token_share"], found["sessions"]) == (0.0, 0.0, 0.0, 1)
    assert (total["quota_percent"], total["sessions"]) == (0.0, 1)


def test_people_of_orders_the_unmeasured_last() -> None:
    """A person with a measured window comes before one without, even with fewer tokens; a person's subscription
    without a measured window comes after the measured ones; people of equal figures by user ID."""
    a, b = "0193000a-0000-7000-8000-00000000000a", "0193000b-0000-7000-8000-00000000000b"
    c, d = "0193000c-0000-7000-8000-00000000000c", "0193000d-0000-7000-8000-00000000000d"
    e = "0193000e-0000-7000-8000-00000000000e"
    s1, s2 = "01930051-0000-7000-8000-000000000051", "01930052-0000-7000-8000-000000000052"

    def person(user: str, tokens: int, estimated: float | None) -> dict[str, Any]:
        return {
            "user_id": user,
            **dict.fromkeys(FIGURES, 0),
            "tokens": tokens,
            "sessions": 1,
            "token_share": 1.0,
            "estimated_percent": estimated,
        }

    entries = [
        {
            "subscription_id": s2,
            "provider": "openai",
            "people": [person(a, 900, None), person(e, 900, None), person(d, 900, None), person(c, 9000, None)],
        },
        {"subscription_id": s1, "provider": "claude", "people": [person(b, 10, 5.0), person(a, 5, 1.0)]},
    ]
    people, total = usage.people_of(entries, {})
    # c, d and e used only the unmeasured subscription: after everybody measured, by tokens, then by user ID
    assert [p["user_id"] for p in people] == [b, a, c, d, e]
    assert [p["quota_percent"] for p in people] == [5.0, 1.0, None, None, None]
    assert [p["quota_share"] for p in people] == [5 / 6, 1 / 6, None, None, None]
    # each with the provider of its own entry
    assert [(s["subscription_id"], s["provider"]) for s in people[1]["subscriptions"]] == [
        (s1, "claude"),
        (s2, "openai"),
    ]
    assert [p["sessions"] for p in people] == [0] * 5
    assert total["quota_percent"] == 6.0


@pytest.mark.parametrize("kind", BOTH)
def test_an_entry_of_nobody(meter: Meter, kind: str) -> None:
    writer = meter.scene.writer
    record = _record(meter, writer, primary=kind == SECOND, kind=kind)
    now = meter.hub.clock()
    with meter.hub.pool.connection() as connection:
        [entry] = usage.subscription_usage(
            connection,
            [usage.Wanted(UUID(record), UUID(writer.id), False, kind, True)],
            [usage.Span(now - timedelta(hours=1), now, {"used_percent": 1.0, "resets_at": "", "fetched_at": ""})],
            caller=UUID(writer.id),
        )
        assert usage.subscription_usage(connection, [], [], caller=UUID(writer.id)) == []
    assert entry["provider"] == BOTH[kind]
    assert (entry["people"], entry["total"]) == ([], dict.fromkeys((*FIGURES, "tokens", "sessions"), 0))
