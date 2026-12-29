"""U-HUB-usage (token use per hour, SUB-HOURS, ADR-896): `GET /v1/me/subscriptions/usage/hours` answers per hour of a
span the tokens the usage overview shows - every use of the caller's own subscriptions, the use of the caller's
workspace subscriptions by the sessions of the caller's organizations, and the caller's own use of other owners'
subscriptions, nothing else -, split by category (`workspace` and `view` of the course "net free", and `other`) and by
the provider of the subscription, for a subscription of every kind alike (`KINDS`), every hour of the span also without
use, its sum equal to the overview's for the same span, hours that begin at the viewer's minute after the full UTC hour,
and refuses a malformed span."""

from __future__ import annotations

import secrets
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlencode
from uuid import UUID

import pytest
from psycopg.types.json import Jsonb

from agent_hub.credentials.records import SUBSCRIPTION
from agent_hub.crypto.encoding import format_time
from agent_hub.errors import HubError
from agent_hub.subscriptions import hours
from agent_hub.subscriptions import verdict as verdict_rule
from agent_hub.subscriptions.shared import Shared
from agent_hub.subscriptions.store import KIND_FAMILIES, provider_of
from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.subscriptions.outcome_support import seen
from tests.platform.hub.tasks.support import audit_rows
from tests.platform.hub.usage.support import Meter

KINDS = (SUBSCRIPTION, *KIND_FAMILIES)
"""Every kind of subscription record: a further one is tested as soon as the hub maps it to its provider."""
DAY = datetime(2026, 11, 21, tzinfo=UTC)  # the day of the fixed clock (2026-11-21T12:00:00.123Z)


def _at(hour: int, minute: int = 0) -> datetime:
    return DAY + timedelta(hours=hour, minutes=minute)


def _record(
    meter: Meter, owner: Actor, kind: str = SUBSCRIPTION, *, org: str | None = None, primary: bool | None = None
) -> str:
    """A subscription of `owner`, or held by the organization `org`. Without `primary` a record of a further program is
    the primary one of its kind and one of the first program a further one."""
    record = new_id()
    meter.execute(
        "INSERT INTO hub.credential (id, owner_id, owner_kind, kind, version, epoch, header_text, ct, sig, updated_at,"
        " created_at, is_primary) VALUES (%s, %s, %s, %s, 1, 1, 'h', %s, %s, %s, %s, %s)",
        record,
        org or owner.id,
        "org" if org else "user",
        kind,
        secrets.token_bytes(32),
        secrets.token_bytes(64),
        meter.hub.clock(),
        meter.hub.clock(),
        kind != SUBSCRIPTION if primary is None else primary,
    )
    seen(meter.hub)
    return record


def _release(meter: Meter, record: str, owner: Actor, orgs: list[str]) -> None:
    """The use mirror of a further record (ADR-090 section 3): its sessions may run in `orgs`."""
    meter.execute(
        "INSERT INTO hub.subscription_use (credential_id, owner_id, pool, orgs, set_at) VALUES (%s, %s, false, %s, %s)",
        record,
        owner.id,
        Jsonb(orgs),
        meter.hub.clock(),
    )


def _use(
    meter: Meter,
    record: str,
    *,
    owner: Actor | str,
    person: Actor,
    slot: datetime,
    tokens: int,
    org: str | None = None,
) -> None:
    """A row of `hub.subscription_usage` (as `agent_hub.subscriptions.outbox` writes it) whose four token counts add
    up to `tokens`, of a session of `org` (default the scene's); `owner` a person or the ID of an organization."""
    meter.execute(
        "INSERT INTO hub.subscription_usage (credential_id, owner_id, user_id, org_id, session_id, slot, requests,"
        " input_tokens, output_tokens, cache_read_tokens, cache_write_tokens)"
        " VALUES (%s, %s, %s, %s, %s, %s, 1, %s, %s, %s, %s)",
        record,
        owner if isinstance(owner, str) else owner.id,
        person.id,
        org or meter.desk.org,
        new_id(),
        slot,
        tokens - 3,
        1,
        1,
        1,
    )


def _get(actor: Actor, path: str, **query: str) -> Any:
    response = actor.browser.get(f"{path}?{urlencode(query)}")
    assert response.status_code == 200, response.text
    return response.json()


def _hours(actor: Actor, **query: str) -> list[tuple[str, int]]:
    answer = _get(actor, "/v1/me/subscriptions/usage/hours", **query)
    return [(item["start"], item["tokens"]) for item in answer["hours"]]


def _lines(actor: Actor, **query: str) -> list[tuple[str, str, list[int]]]:
    """The category, the provider and the tokens of every line."""
    answer = _get(actor, "/v1/me/subscriptions/usage/hours", **query)
    # every line has one value per hour, and the hours are their sums
    assert all(len(line["tokens"]) == len(answer["hours"]) for line in answer["lines"])
    sums = [sum(line["tokens"][index] for line in answer["lines"]) for index in range(len(answer["hours"]))]
    assert sums == [item["tokens"] for item in answer["hours"]]
    return [(line["category"], line["provider"], line["tokens"]) for line in answer["lines"]]


def _course(actor: Actor) -> list[tuple[str, str]]:
    """The categories and providers of the summary's sections: the lines of the course "net free" the page draws."""
    response = actor.browser.get("/v1/me/subscriptions/summary")
    assert response.status_code == 200, response.text
    sections = response.json()["general"]["sections"]
    return [(section["category"], group["provider"]) for section in sections for group in section["groups"]]


def _overview(actor: Actor, since: datetime, until: datetime) -> int:
    """The tokens the usage overview shows for the span: the totals of the own and the workspace's subscriptions and
    the caller's row on the others."""
    answer = _get(
        actor,
        "/v1/me/subscriptions/usage",
        period="range",
        since=format_time(since),
        until=format_time(until),
    )
    found = 0
    for entry in answer["subscriptions"]:
        if entry["own"] or entry["workspace"]:
            found += entry["total"]["tokens"]
        else:
            assert entry["total"] is None
            found += sum(person["tokens"] for person in entry["people"])
    return found


@pytest.fixture(params=KINDS)
def scene(meter: Meter, request: pytest.FixtureRequest) -> dict[str, Any]:
    """For each kind of subscription: the writer's used by the writer and the reader, the reader's used by both, a
    stranger's used only by the stranger; and a row before and after the span of the tests."""
    writer, reader, stranger = meter.scene.writer, meter.scene.reader, meter.scene.stranger
    mine, theirs, other = (_record(meter, owner, request.param) for owner in (writer, reader, stranger))
    for record, owner, person, slot, tokens in (
        (mine, writer, writer, _at(7, 55), 5000),  # before the span
        (mine, writer, writer, _at(9, 5), 1000),
        (mine, writer, writer, _at(9, 5), 100),  # another session in the same slot
        (mine, writer, reader, _at(9, 55), 200),  # everybody's use of an own subscription counts
        (theirs, reader, writer, _at(10, 10), 7),  # the writer's own use of another owner's subscription
        (theirs, reader, reader, _at(10, 15), 9),  # not the writer's: another owner, another person
        (other, stranger, stranger, _at(10, 20), 13),  # neither the writer's subscription nor use
        (mine, writer, writer, _at(11, 25), 50),
        (mine, writer, writer, _at(11, 30), 70),
        (mine, writer, writer, _at(12, 0), 4),  # the slot that holds now
    ):
        _use(meter, record, owner=owner, person=person, slot=slot, tokens=tokens)
    meter.sum_hours()
    records = {"mine": mine, "theirs": theirs}
    return {"writer": writer, "reader": reader, "stranger": stranger, "provider": provider_of(request.param), **records}


def test_every_hour_of_the_span_with_the_tokens_the_overview_counts(meter: Meter, scene: dict[str, Any]) -> None:
    writer, provider = scene["writer"], scene["provider"]
    since, until = _at(8), _at(12)
    answer = _get(writer, "/v1/me/subscriptions/usage/hours", since=format_time(since), until=format_time(until))
    assert (answer["since"], answer["until"], answer["minute"]) == (format_time(since), format_time(until), 0)
    # the hour without use is listed with 0, the reader's own use of the reader's subscription and the stranger's
    # use are not the writer's
    assert [(item["start"], item["tokens"]) for item in answer["hours"]] == [
        (format_time(_at(8)), 0),
        (format_time(_at(9)), 1300),
        (format_time(_at(10)), 7),
        (format_time(_at(11)), 120),
    ]
    assert sum(item["tokens"] for item in answer["hours"]) == _overview(writer, since, until) == 1427
    assert audit_rows(meter.desk, "read.me.subscriptions.usage.hours")
    # the writer's record is the primary one of a further program or does not verify by the hub's own verdict (a header
    # and signature of no writer): in "DFX Workspace", as the summary puts it; the own use of the reader's record, which
    # the page does not list, is a line of its own
    assert _lines(writer, since=format_time(since), until=format_time(until)) == [
        ("workspace", provider, [0, 1300, 0, 120]),
        ("other", provider, [0, 0, 7, 0]),
    ]
    assert _course(writer) == [("workspace", provider)]


def test_the_reader_sees_the_own_subscription_and_the_own_use_of_others(meter: Meter, scene: dict[str, Any]) -> None:
    reader, provider = scene["reader"], scene["provider"]
    since, until = _at(8), _at(12)
    found = _hours(reader, since=format_time(since), until=format_time(until))
    # the reader's use of the writer's subscription, the writer's and the reader's use of the reader's own
    assert found == [
        (format_time(_at(8)), 0),
        (format_time(_at(9)), 200),
        (format_time(_at(10)), 16),
        (format_time(_at(11)), 0),
    ]
    assert sum(tokens for _start, tokens in found) == _overview(reader, since, until)
    assert _lines(reader, since=format_time(since), until=format_time(until)) == [
        ("workspace", provider, [0, 0, 16, 0]),
        ("other", provider, [0, 200, 0, 0]),
    ]
    # an hour in which nothing of the stranger's counts (the stranger's own use is later): 0, and no line but the
    # stranger's own record's
    assert _hours(scene["stranger"], since=format_time(_at(9)), until=format_time(_at(10))) == [
        (format_time(_at(9)), 0)
    ]
    assert _lines(scene["stranger"], since=format_time(_at(9)), until=format_time(_at(10))) == [
        ("workspace", provider, [0])
    ]


def test_the_use_of_a_removed_subscription_goes_with_it(meter: Meter, scene: dict[str, Any]) -> None:
    """A subscription of either kind takes its rows of use with it (`ON DELETE CASCADE`), the caller's own as well as
    another owner's: no line without a provider stays behind."""
    writer, provider = scene["writer"], scene["provider"]
    span = {"since": format_time(_at(8)), "until": format_time(_at(12))}
    meter.execute("DELETE FROM hub.credential WHERE id = %s", scene["mine"])
    assert _lines(writer, **span) == [("other", provider, [0, 0, 7, 0])]
    meter.execute("DELETE FROM hub.credential WHERE id = %s", scene["theirs"])
    assert _lines(writer, **span) == []


def test_the_workspace_counts_the_use_of_its_organizations(meter: Meter, monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-896: a subscription of the caller's workspace counts with the use of every session of the caller's
    organizations, in the line `workspace`; the use by another organization's sessions is not the caller's to see. An
    own record that verifies and that no session may use is "view only"; one that does not verify counts in
    `workspace`, as the summary puts it (`summary._records`)."""
    writer, reader, stranger = meter.scene.writer, meter.scene.reader, meter.scene.stranger
    desk, elsewhere = meter.desk.org, new_id()
    shared = _record(meter, reader)  # the reader's, released to the scene's organization
    _release(meter, shared, reader, [desk])
    released = _record(meter, writer)  # the writer's own, released: "DFX Workspace"
    _release(meter, released, writer, [desk])
    measured = _record(meter, writer)  # the writer's own, used by no session ("view only" once it verifies)
    for record, owner, person, slot, tokens, org in (
        (shared, reader, reader, _at(9, 5), 100, desk),  # the reader's use in the scene's organization
        (shared, reader, writer, _at(9, 10), 10, desk),  # the writer's own use
        (shared, reader, stranger, _at(9, 15), 1000, elsewhere),  # another organization's session: hidden
        (released, writer, stranger, _at(10, 0), 3, elsewhere),  # an own record: every use counts
        (measured, writer, reader, _at(11, 0), 5, desk),
    ):
        _use(meter, record, owner=owner, person=person, slot=slot, tokens=tokens, org=org)
    meter.sum_hours()
    since, until = format_time(_at(9)), format_time(_at(12))
    # the test records do not verify: every own record is in "DFX Workspace", as in the summary
    assert _lines(writer, since=since, until=until) == [("workspace", "claude", [110, 3, 5])]
    assert _course(writer) == [("workspace", "claude")]
    # the writer's unreleased record verifies (the hub's verdict, here given): "view only", as in the summary
    real = verdict_rule.verdicts

    def verified(
        connection: Any, owner: UUID, identities: Any, platform: Any, *, check: bool = True
    ) -> dict[UUID, str]:
        found = real(connection, owner, identities, platform, check=check)
        return {**found, UUID(measured): verdict_rule.VERIFIED} if UUID(measured) in found else found

    monkeypatch.setattr(verdict_rule, "verdicts", verified)
    assert _lines(writer, since=since, until=until) == [
        ("workspace", "claude", [110, 3, 0]),
        ("view", "claude", [0, 0, 5]),
    ]
    assert _course(writer) == [("workspace", "claude"), ("view", "claude")]
    monkeypatch.undo()
    assert _overview(writer, _at(9), _at(12)) == 118
    # the owner of the shared record sees all of its use; the writer's released record is in the reader's workspace,
    # but only another organization used it; the writer's other record is not the reader's to see but the reader used it
    assert _lines(reader, since=since, until=until) == [
        ("workspace", "claude", [1110, 0, 0]),
        ("other", "claude", [0, 0, 5]),
    ]
    assert _overview(reader, _at(9), _at(12)) == 1115
    # the admin of the organization used nothing: the workspace's use all the same
    assert _lines(meter.scene.admin, since=since, until=until) == [("workspace", "claude", [110, 0, 0])]
    assert _overview(meter.scene.admin, _at(9), _at(12)) == 110


@pytest.mark.parametrize("kind", KINDS)
def test_a_persons_further_record_counts_by_its_release(
    meter: Meter, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """ADR-1882, amendment of 2026-12-27: a person's further record of either program is in "DFX Workspace" while its
    use releases it and "view only" while it does not, in the lines of the hours as in the summary; one that does not
    verify is in "DFX Workspace" without a release as well."""
    writer, desk, provider = meter.scene.writer, meter.desk.org, provider_of(kind)
    released = _record(meter, writer, kind, primary=False)
    _release(meter, released, writer, [desk])
    kept = _record(meter, writer, kind, primary=False)
    _use(meter, released, owner=writer, person=writer, slot=_at(9, 5), tokens=30)
    _use(meter, kept, owner=writer, person=writer, slot=_at(10, 5), tokens=50)
    meter.sum_hours()
    span = {"since": format_time(_at(9)), "until": format_time(_at(11))}
    # the test records do not verify: both are in "DFX Workspace", also the one no use releases
    assert _lines(writer, **span) == [("workspace", provider, [30, 50])]
    assert _course(writer) == [("workspace", provider)]
    # both records verify (the hub's verdict, here given), so that only the release tells them apart
    real = verdict_rule.verdicts

    def verified(
        connection: Any, owner: UUID, identities: Any, platform: Any, *, check: bool = True
    ) -> dict[UUID, str]:
        return dict.fromkeys(real(connection, owner, identities, platform, check=check), verdict_rule.VERIFIED)

    monkeypatch.setattr(verdict_rule, "verdicts", verified)
    assert _lines(writer, **span) == [("workspace", provider, [30, 0]), ("view", provider, [0, 50])]
    assert _course(writer) == [("workspace", provider), ("view", provider)]
    # without its release the first one is only to look at as well
    meter.execute("DELETE FROM hub.subscription_use WHERE credential_id = %s", released)
    assert _lines(writer, **span) == [("view", provider, [30, 50])]
    assert _course(writer) == [("view", provider)]


def test_each_provider_has_a_line_of_its_own_in_a_category(meter: Meter) -> None:
    """Subscriptions of both kinds side by side: own ones, the organization's (a member's released to it and the one it
    holds) and other people's. No line mixes two providers, the order is that of the course, and the hours still add up
    to the overview's totals."""
    writer, reader, stranger = meter.scene.writer, meter.scene.reader, meter.scene.stranger
    desk, elsewhere, further = meter.desk.org, new_id(), "openai_subscription"
    own, own_further = _record(meter, writer), _record(meter, writer, further)
    released, held = _record(meter, reader), _record(meter, reader, further, org=desk)
    _release(meter, released, reader, [desk])
    theirs, theirs_further = _record(meter, stranger), _record(meter, stranger, further)
    for record, owner, person, slot, tokens, org in (
        (own, writer, writer, _at(9, 0), 100, desk),
        (own_further, writer, writer, _at(9, 0), 200, desk),
        (own_further, writer, reader, _at(10, 0), 20, elsewhere),  # an own subscription: every use counts
        (released, reader, reader, _at(10, 5), 1000, desk),
        (held, desk, reader, _at(10, 5), 2000, desk),
        (held, desk, writer, _at(11, 5), 4000, elsewhere),  # the caller's own use counts in any organization
        (held, desk, stranger, _at(11, 10), 8000, elsewhere),  # another organization's session: hidden
        (theirs, stranger, writer, _at(11, 15), 10, desk),
        (theirs_further, stranger, writer, _at(11, 20), 30, desk),
        (theirs_further, stranger, stranger, _at(11, 20), 70, desk),  # neither the writer's subscription nor use
    ):
        _use(meter, record, owner=owner, person=person, slot=slot, tokens=tokens, org=org)
    meter.sum_hours()
    span = {"since": format_time(_at(9)), "until": format_time(_at(12))}
    assert _lines(writer, **span) == [
        ("workspace", "claude", [100, 1000, 0]),
        ("workspace", "openai", [200, 2020, 4000]),
        ("other", "claude", [0, 0, 10]),
        ("other", "openai", [0, 0, 30]),
    ]
    assert _course(writer) == [("workspace", "claude"), ("workspace", "openai")]
    assert _overview(writer, _at(9), _at(12)) == 7360
    assert _get(writer, "/v1/me/subscriptions/usage/hours", **span)["prepared"] is True


def test_the_lines_are_ordered_by_category_and_provider() -> None:
    lines = [hours.line_of(name, kind) for name in reversed(hours.CATEGORIES) for kind in reversed(KINDS)]
    providers = sorted(provider_of(kind) for kind in KINDS)
    found = hours.ordered([*lines, *lines])
    assert [(name, provider) for _line, name, provider in found] == [
        (name, provider) for name in hours.CATEGORIES for provider in providers
    ]


@pytest.mark.parametrize("kind", KINDS)
def test_the_workspace_organizations_of_a_subscription(kind: str) -> None:
    """The caller's organizations whose sessions may use a subscription of another owner: named by its use or reached
    through the operator's pool, each once, sorted."""
    record, owner = UUID(new_id()), UUID(new_id())
    assert Shared(record, owner, kind, True, ("b", "a"), ("c", "a")).workspace() == ["a", "b", "c"]
    assert Shared(record, owner, kind, False, ("b",)).workspace() == ["b"]
    assert Shared(record, owner, kind, True, (), ("c",)).workspace() == ["c"]


def test_the_span_starts_with_the_hour_that_holds_since_and_ends_before_until(
    meter: Meter, scene: dict[str, Any]
) -> None:
    writer = scene["writer"]
    # `since` within an hour: the whole hour counts (its start is the answer's `since`); `until` within an hour: only
    # the slots before it
    answer = _get(
        writer, "/v1/me/subscriptions/usage/hours", since=format_time(_at(9, 40)), until=format_time(_at(11, 30))
    )
    assert answer["since"] == format_time(_at(9))
    assert [(item["start"], item["tokens"]) for item in answer["hours"]] == [
        (format_time(_at(9)), 1300),
        (format_time(_at(10)), 7),
        (format_time(_at(11)), 50),
    ]
    assert sum(item["tokens"] for item in answer["hours"]) == _overview(writer, _at(9), _at(11, 30))
    # `until` defaults to now: the hour that holds now is listed with the slots before it
    now = meter.hub.clock()
    answer = _get(writer, "/v1/me/subscriptions/usage/hours", since=format_time(_at(11)))
    assert answer["until"] == format_time(now)
    assert [(item["start"], item["tokens"]) for item in answer["hours"]] == [
        (format_time(_at(11)), 120),
        (format_time(_at(12)), 4),
    ]


def test_the_hours_begin_at_the_minute_of_the_viewer(meter: Meter, scene: dict[str, Any]) -> None:
    writer = scene["writer"]
    # a zone at UTC+05:30: its hours begin half past the full UTC hour
    answer = _get(
        writer,
        "/v1/me/subscriptions/usage/hours",
        since=format_time(_at(9, 10)),
        until=format_time(_at(11, 30)),
        minute="30",
    )
    assert (answer["since"], answer["minute"]) == (format_time(_at(8, 30)), 30)
    assert [(item["start"], item["tokens"]) for item in answer["hours"]] == [
        (format_time(_at(8, 30)), 1100),
        (format_time(_at(9, 30)), 207),
        (format_time(_at(10, 30)), 50),
    ]
    assert sum(item["tokens"] for item in answer["hours"]) == _overview(writer, _at(8, 30), _at(11, 30))


def test_the_start_of_an_hour() -> None:
    assert hours.hour_of(datetime(2026, 12, 1, 13, 37, 42, 5, tzinfo=UTC), 0) == datetime(2026, 12, 1, 13, tzinfo=UTC)
    assert hours.hour_of(datetime(2026, 12, 1, 13, 37, tzinfo=UTC), 45) == datetime(2026, 12, 1, 12, 45, tzinfo=UTC)
    assert hours.hour_of(datetime(2026, 12, 1, 13, 45, tzinfo=UTC), 45) == datetime(2026, 12, 1, 13, 45, tzinfo=UTC)


@pytest.mark.parametrize(
    ("since", "until", "minute", "pointer"),
    [
        (None, None, None, "/since"),
        ("2026-11-21T10:00:00.000Z", "2026-11-21T09:00:00.000Z", None, "/since"),
        ("2026-01-01T00:00:00.000Z", "2026-11-01T00:00:00.000Z", None, "/since"),
        ("2026-11-21T10:00:00.000Z", None, "7", "/minute"),
        ("2026-11-21T10:00:00.000Z", None, "05", "/minute"),
        ("2026-11-21T10:00:00.000Z", None, "60", "/minute"),
        ("2026-11-21T10:00:00.000Z", None, "", "/minute"),
    ],
)
def test_a_malformed_span_is_refused(since: str | None, until: str | None, minute: str | None, pointer: str) -> None:
    """The query the contract refuses (the test client checks requests against it) is refused by the hub too."""
    with pytest.raises(HubError) as refused:
        hours.checked(since, until, minute, datetime(2026, 11, 21, 12, tzinfo=UTC))
    assert refused.value.code == "request_invalid"
    assert refused.value.detail == {"pointers": [pointer]}


def test_a_span_without_an_end_reaches_to_the_time_its_figures_are_read() -> None:
    """SUB-HOURS-ORDER: the work begins after the request; a named end stays where the request put it."""
    now = datetime(2026, 11, 21, 12, tzinfo=UTC)
    later = now + timedelta(minutes=7)
    since = format_time(now - timedelta(hours=2))
    opened = hours.checked(since, None, None, now)
    assert (opened.until, opened.now) == (now, now)
    assert opened.begun(later) == hours.checked(since, None, None, later)
    closed = hours.checked(since, format_time(now), None, now).begun(later)
    assert (closed.until, closed.now) == (now, later)


def test_the_longest_span_stays_within_the_contract() -> None:
    now = datetime(2026, 11, 21, 12, tzinfo=UTC)
    query = hours.checked(format_time(now - timedelta(days=92)), None, "55", now)
    assert query.since == datetime(2026, 8, 21, 11, 55, tzinfo=UTC)
    assert query.minute == 55
    # every hour that begins before the end: 92 days and the part of an hour before `since`
    assert -(-(query.until - query.since) // hours.HOUR) == 92 * 24 + 1 <= 2210
    # and one more when the hour changes before the figures are read
    begun = query.begun(now + timedelta(hours=1))
    assert -(-(begun.until - begun.since) // hours.HOUR) == 2210
    # but never another one, however long the work waited: with whole hours the longest span begins one hour earlier
    late = now + timedelta(minutes=59, seconds=59)
    query = hours.checked(format_time(late - timedelta(days=92)), None, "0", late)
    begun = query.begun(late + timedelta(minutes=61))
    assert (begun.since, begun.until) == (query.since, query.since + timedelta(hours=2210))
