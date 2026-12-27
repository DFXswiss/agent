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
from agent_hub.subscriptions import usage
from agent_hub.subscriptions.outbox import slot_of
from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.outbox.support import usage_body
from tests.platform.hub.usage.support import Meter, window
from tests.platform.hub.walking import refused, walk

COUNTS = {"input_tokens": 100, "output_tokens": 20, "cache_read_tokens": 1000, "cache_write_tokens": 30}
FIGURES = ("requests", "input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")


def _record(meter: Meter, owner: Actor, *, primary: bool) -> str:
    record = new_id()
    meter.execute(
        "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at,"
        " created_at, is_primary) VALUES (%s, %s, 'claude_subscription', 1, 1, 'h', %s, %s, %s, %s, %s)",
        record,
        owner.id,
        secrets.token_bytes(32),
        secrets.token_bytes(64),
        meter.hub.clock(),
        meter.hub.clock(),
        primary,
    )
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
    assert theirs["total"] == {
        "requests": 2,
        **{name: value * 2 for name, value in COUNTS.items()},
        "tokens": tokens * 2,
        "sessions": 1,
    }
    assert sorted((p["user_id"], p["token_share"]) for p in theirs["people"]) == sorted(
        [(writer.id, 0.5), (reader.id, 0.5)]
    )
    # every person's sessions as well
    assert {p["user_id"]: [row["session_id"] for row in p["by_session"]] for p in theirs["people"]} == {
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
    assert usage.MAX_ANSWER == 200 + 5000 + 1000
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


def test_the_use_of_another_organization_and_outside_the_workspace_stays_hidden(meter: Meter) -> None:
    """The use of a workspace subscription by another organization's sessions is not the member's to see (ADR-896
    section 2); another owner's subscription outside the workspace keeps the caller's row only (ADR-103 section 3)."""
    writer, reader, admin = meter.scene.writer, meter.scene.reader, meter.scene.admin
    elsewhere = new_id()
    shared = _record(meter, reader, primary=False)
    _use(meter, shared, reader, orgs=[meter.desk.org])
    theirs = _record(meter, reader, primary=True)  # the reader's own sessions only: no workspace subscription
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
            reader.id,
            person.id,
            org,
            new_id(),
            slot_of(now - timedelta(minutes=10)),
            tokens,
        )
    found = {entry["subscription_id"]: entry for entry in _usage(writer, "period=week")["subscriptions"]}
    assert set(found) == {shared, theirs}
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
        {"subscription_id": primary, "tokens": 300, "token_share": 0.75, "estimated_percent": 30.0},
        {"subscription_id": shared, "tokens": 100, "token_share": 0.5, "estimated_percent": 30.0},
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
    people, total = usage.people_of([], {}, 0)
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
    entry = {"subscription_id": "01930050-0000-7000-8000-000000000050", "people": [person]}
    [found], total = usage.people_of([entry], {user: 1}, 1)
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
            "people": [person(a, 900, None), person(e, 900, None), person(d, 900, None), person(c, 9000, None)],
        },
        {"subscription_id": s1, "people": [person(b, 10, 5.0), person(a, 5, 1.0)]},
    ]
    people, total = usage.people_of(entries, {}, 0)
    # c, d and e used only the unmeasured subscription: after everybody measured, by tokens, then by user ID
    assert [p["user_id"] for p in people] == [b, a, c, d, e]
    assert [p["quota_percent"] for p in people] == [5.0, 1.0, None, None, None]
    assert [p["quota_share"] for p in people] == [5 / 6, 1 / 6, None, None, None]
    assert [s["subscription_id"] for s in people[1]["subscriptions"]] == [s1, s2]
    assert [p["sessions"] for p in people] == [0] * 5
    assert total["quota_percent"] == 6.0


def test_an_entry_of_nobody(meter: Meter) -> None:
    writer = meter.scene.writer
    record, owner = UUID(_record(meter, writer, primary=False)), UUID(writer.id)
    now = meter.hub.clock()
    span = usage.Span(now - timedelta(hours=1), now, {"used_percent": 1.0, "resets_at": "", "fetched_at": ""})
    item = usage.Listed((usage.OWN, 0, 0), record, owner, False, span)
    with meter.hub.pool.connection() as connection:
        [uses] = usage.uses_of(connection, [item], owner)
    entry = usage.entry_of(item, usage.counted_uses(uses), owner)
    assert (entry["people"], entry["total"]) == ([], dict.fromkeys((*FIGURES, "tokens", "sessions"), 0))


def _without_counts(entry: dict[str, Any]) -> dict[str, Any]:
    """An entry of a page as the whole answer names it."""
    people = [{key: value for key, value in person.items() if key != "by_session_count"} for person in entry["people"]]
    return {**{key: value for key, value in entry.items() if key != "people_count"}, "people": people}


def test_the_use_is_read_by_pages(meter: Meter, monkeypatch: pytest.MonkeyPatch) -> None:
    """The pages of the subscriptions and of the people hold what the whole answer holds; what a page cuts of an entry
    it counts, and every figure stays the one of everything."""
    writer, reader = meter.scene.writer, meter.scene.reader
    primary, further = _record(meter, writer, primary=True), _record(meter, writer, primary=False)
    _record(meter, writer, primary=False)  # listed without use
    _use(meter, further, writer, orgs=[meter.desk.org])
    task, session = meter.session("subscription")
    _prompts(meter, task, writer, reader)
    for record, person in ((primary, writer), (primary, reader), (further, reader)):
        assert _push(meter, session, record, triggered_by=person.id) == ("ok", None)
    browser, path = writer.browser, "/v1/me/subscriptions/usage"
    for narrow in ({}, {"task": task}):
        query = {"period": "week", **narrow}
        whole = _usage(writer, "&".join(f"{name}={value}" for name, value in query.items()))
        listed, people = whole["subscriptions"], whole["people"]
        assert (len(listed), len(people)) == (2 if narrow else 3, 2)
        for limit in (2, 3):
            rows, totals = walk(browser, path, "subscriptions", limit=limit, part="subscriptions", **query)
            assert ([_without_counts(row) for row in rows], totals) == (listed, {len(listed)})
        rows, totals = walk(browser, path, "people", limit=2, part="people", **query)
        assert totals == {2}
        assert [{key: row[key] for key in row if key != "subscriptions_count"} for row in rows] == people
        assert [row["subscriptions_count"] for row in rows] == [len(row["subscriptions"]) for row in people]
        cut = browser.get(path, params={**query, "limit": "1"}).json()
        assert (cut["subscriptions_total"], cut["people_total"]) == (len(listed), whole["people_total"])
        [entry] = cut["subscriptions"]
        assert (entry["people_count"], entry["total"]) == (len(listed[0]["people"]), listed[0]["total"])
        assert (entry["subscription_id"], len(entry["people"])) == (
            listed[0]["subscription_id"],
            min(1, entry["people_count"]),
        )
        [person_row] = cut["people"]
        assert (person_row["user_id"], len(person_row["subscriptions"])) == (people[0]["user_id"], 1)
    # whatever `limit` says, a page ends at `ROWS_MAX` subscriptions and a list inside a row at `NESTED_MAX`
    monkeypatch.setattr(usage, "ROWS_MAX", 1)
    monkeypatch.setattr(usage, "NESTED_MAX", 1)
    for narrow in ({}, {"task": task}):
        wide = browser.get(path, params={"period": "week", **narrow, "limit": "200"}).json()
        assert (len(wide["subscriptions"]), len(wide["people"])) == (1, 2)
        assert {len(person["subscriptions"]) for person in wide["people"]} == {1}
        assert {person["subscriptions_count"] for person in wide["people"]} == {1, 2}
        rows, totals = walk(browser, path, "subscriptions", limit=200, part="subscriptions", period="week", **narrow)
        assert (len(rows), totals) == (wide["subscriptions_total"], {wide["subscriptions_total"]})
        assert max(row["people_count"] for row in rows) == 2
        assert all(len(row["people"]) == min(1, row["people_count"]) for row in rows)
    assert refused(browser, path, period="week", part="hours") == ["/part"]
    assert refused(browser, path, period="week", before="x") == ["/before"]
    assert refused(browser, path, period="week", part="people", before="x") == ["/before"]


def test_the_people_and_the_sessions_of_one_subscription_are_read_by_pages(meter: Meter) -> None:
    """The use of one subscription per person, and every session of a person on it: what the caller sees in the whole
    answer and nothing more - the owner everything, a member the use by the shared organization, on another owner's own
    subscription the caller's sessions alone, and somebody else nothing."""
    writer, reader, stranger = meter.scene.writer, meter.scene.reader, meter.scene.stranger
    private, further = _record(meter, writer, primary=True), _record(meter, writer, primary=False)
    _use(meter, further, writer, orgs=[meter.desk.org])
    for _ in range(3):
        task, session = meter.session("subscription")
        _prompts(meter, task, writer, reader)
        for record in (private, further):
            for person in (writer, reader):
                assert _push(meter, session, record, triggered_by=person.id) == ("ok", None)
    path, week = "/v1/me/subscriptions/usage", {"period": "week"}

    def sessions(caller: Actor, record: str, person: Actor, limit: int = 2) -> list[dict[str, Any]]:
        about = {"part": "sessions", "subscription": record, "user": person.id}
        rows, totals = walk(caller.browser, path, "sessions", limit=limit, **week, **about)
        assert totals == {len(rows)}
        return rows

    for caller in (writer, reader):
        whole = {entry["subscription_id"]: entry for entry in _usage(caller, "period=week")["subscriptions"]}
        for record in (private, further):
            listed = {person["user_id"]: person["by_session"] for person in whole[record]["people"]}
            assert set(listed) == ({reader.id} if (caller, record) == (reader, private) else {writer.id, reader.id})
            for person in (writer, reader):
                for limit in (1, 2, 3):
                    assert sessions(caller, record, person, limit) == listed.get(person.id, [])
            for sort in ("share", "tokens"):
                about = {"part": "people", "subscription": record, "sort": sort}
                rows, totals = walk(caller.browser, path, "people", limit=1, **week, **about)
                assert totals == {len(listed)}
                assert {row["user_id"]: row["tokens"] for row in rows} == {
                    person["user_id"]: person["tokens"] for person in whole[record]["people"]
                }
                assert all([item["subscription_id"] for item in row["subscriptions"]] == [record] for row in rows)
    page = writer.browser.get(path, params={**week, "part": "people", "subscription": further, "limit": "1"}).json()
    assert (page["people_total"]["people"], page["people_total"]["sessions"]) == (2, 3)
    assert sessions(stranger, further, writer) == sessions(stranger, private, writer) == []
    assert sessions(writer, new_id(), writer) == []


def test_a_page_of_the_use_names_its_wrong_parameter(meter: Meter) -> None:
    browser, path, one = meter.scene.writer.browser, "/v1/me/subscriptions/usage", new_id()
    for asked, pointer in (
        ({"part": "sessions"}, "/subscription"),
        ({"part": "sessions", "subscription": one}, "/user"),
        ({"part": "sessions", "subscription": one, "user": one, "task": one}, "/task"),
        ({"part": "sessions", "subscription": one, "user": one, "session": one}, "/session"),
        ({"part": "sessions", "subscription": one, "user": one, "sort": "share"}, "/sort"),
        ({"part": "sessions", "subscription": one, "user": one, "before": "x"}, "/before"),
        ({"part": "subscriptions", "subscription": one}, "/subscription"),
        ({"part": "people", "user": one}, "/user"),
        ({"part": "people", "sort": "name"}, "/sort"),
        ({"part": "people", "subscription": "x"}, "/subscription"),
    ):
        assert refused(browser, path, period="week", **asked) == [pointer], asked
