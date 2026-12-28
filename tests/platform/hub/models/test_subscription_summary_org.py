"""U-HUB-subscriptions (ADR-1148 section 1): the net free figure of an organization - `summary.org_rows` and
`summary.org_figure` - against a real PostgreSQL: the further subscriptions the one rule releases for the organization
(by name, and the operator's pool only for a granted organization and an owner with the verified role), never a member's
own subscription nor a leftover snapshot of a token file, and the subscriptions without a figure left out; equal to the
headline of a viewer who sees the same rows."""

from __future__ import annotations

from datetime import timedelta
from uuid import UUID

import pytest

from agent_hub.crypto.encoding import b64u_encode, format_time
from agent_hub.device.features import PROGRAM_PERSONAL, PROGRAM_RECORDS
from agent_hub.log.platform import PlatformState
from agent_hub.models import limits
from agent_hub.orgs.logs import platform_state
from agent_hub.subscriptions import summary
from agent_hub.subscriptions.summary import OrgFigure, Query, Row
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import LATER, T0, _file, _files, _further, _limit, _session, org_further
from tests.platform.hub.orgs.support import PlatformLog, insert_platform_entries, new_id
from tests.platform.hub.usage.support import window
from tests.platform.kind_cases import each_kind

UNREADABLE = "UPDATE hub.subscription_quota SET unreadable = true, windows = NULL WHERE credential_id = %s"
"""A reading the device could not take (an unreadable reading has no windows)."""


def _platform(keys: Keys, *, operators: tuple[str, ...], granted: bool) -> PlatformState | None:
    """The verified platform log: `operators` hold the platform role `operator`, the organization is granted the
    operator's subscriptions (or not); the hub's verified state of it."""
    log = PlatformLog()
    log.add("root", pub=b64u_encode(log.root.public_key().public_bytes_raw()))
    for user in operators:
        log.add("role_grant", subject=user, role="operator")
    log.add("org_operator_subscriptions", org=keys.org, granted=granted)
    insert_platform_entries(keys.hub.pool, log.entries, keys.hub.clock())
    with keys.hub.pool.connection() as connection:
        return platform_state(connection, keys.hub.config.platform_root_key)


def _rows(keys: Keys, platform: PlatformState | None) -> list[Row]:
    with keys.hub.pool.connection() as connection:
        return summary.org_rows(connection, UUID(keys.org), T0, platform)


def _figure(found: OrgFigure | None) -> tuple[float, str, int] | None:
    return None if found is None else (round(found.free_percent, 9), format_time(found.measured_at), found.accounts)


def _expected(free: float, accounts: int) -> tuple[float, str, int]:
    return (round(free, 9), format_time(T0), accounts)


def _own(keys: Keys, owner: str) -> str:
    """A further subscription of `owner` with a reading (10 free) that its owner released to nobody: no use mirror."""
    record = _further(keys, owner, 90)
    keys.execute("DELETE FROM hub.subscription_use WHERE credential_id = %s", record)
    return record


def _scene(keys: Keys, *, own: bool = True) -> dict[str, str]:
    """The subscriptions around the organization; the record IDs by role. The pool's record belongs to `admin`, the
    one released by name to `reader`; the writer's own records (`own`: a further one not released and the primary
    one with a use naming the organization) are never the organization's."""
    scene = keys.bill.scene
    writer, reader, admin = scene.writer.id, scene.reader.id, scene.admin.id
    later = format_time(LATER)
    found = {
        # 80 free in general; with Fable its week of Fable (10 free) binds: 8 free
        "named": _further(keys, reader, windows=[window("five_hour", 20, later), window("weekly:Fable", 90, later)]),
        "pooled": _further(keys, admin, 50, orgs=[], pool=True),
        "forged": _further(keys, reader, 0, forged=True),
        "unmeasured": _further(keys, reader),
        "unreadable": _further(keys, reader, 0),
        "elsewhere": _further(keys, reader, 0, orgs=[new_id()]),
    }
    keys.execute(UNREADABLE, found["unreadable"])
    if own:
        found["own"] = _own(keys, writer)
        found["primary"] = _further(keys, writer, 0)
        keys.execute("UPDATE hub.credential SET is_primary = true WHERE id = %s", found["primary"])
    device = keys.bill.platform(keys.device)
    # token files an earlier hub kept - 70 free, one the device cannot read, one never read: in no row of the tests
    _files(keys, device, _file("max-01", 30), _file("max-02", 10, readable=False), _file("max-03"))
    return found


RELEASED = ("named", "forged", "unmeasured", "unreadable")
"""The records the organization's sessions may use by name, whatever their figure."""


def _keys(rows: list[Row], found: dict[str, str]) -> set[str]:
    names = {record: name for name, record in found.items()}
    return {names.get(row.key, row.key) for row in rows}


def test_the_releases_by_name_and_pool_make_the_figure(keys: Keys) -> None:
    scene = keys.bill.scene
    found = _scene(keys, own=False)
    platform = _platform(keys, operators=(scene.admin.id, scene.writer.id), granted=True)
    rows = _rows(keys, platform)
    # the releases, once each; never another organization's release and never a token file
    assert len(rows) == len(RELEASED) + 1
    assert _keys(rows, found) == {*RELEASED, "pooled"}
    assert {row.source for row in rows} == {"shared"}
    # 80 (named) and 50 (pooled); unreadable, unmeasured, unverifiable and never read left out
    assert _figure(summary.org_figure(rows, T0, fable=False)) == _expected((80 + 50) / 2, 2)
    assert _figure(summary.org_figure(rows, T0, fable=True)) == _expected((80 * 10 / 100 + 50) / 2, 2)
    # a viewer who sees the same rows - an operator without own records - reads the same headline
    with keys.hub.pool.connection() as connection:
        inputs = summary.read(connection, UUID(scene.writer.id), Query(None), platform, T0)
    assert [row.key for row in inputs.rows] == [row.key for row in rows]
    answer = summary.compute(inputs, Query(None), T0)
    for name, fable in (("general", False), ("fable", True)):
        headline = answer[name]["sections"][0]["headline"]
        figure = summary.org_figure(rows, T0, fable=fable)
        assert figure is not None
        assert (figure.free_percent, format_time(figure.measured_at), figure.accounts) == (
            headline["free_percent"],
            headline["measured_at"],
            headline["accounts"],
        )
    # the time of its oldest reading
    keys.execute(
        "UPDATE hub.subscription_quota SET fetched_at = %s WHERE credential_id = %s",
        T0 - timedelta(minutes=7),
        found["pooled"],
    )
    older = summary.org_figure(_rows(keys, platform), T0, fable=False)
    assert older is not None
    assert older.measured_at == T0 - timedelta(minutes=7)


def test_the_pool_needs_the_owners_verified_role_and_no_own_record_counts(keys: Keys) -> None:
    found = _scene(keys)
    # granted, but the pool's owner holds no verified role: the pool does not count
    platform = _platform(keys, operators=(keys.bill.scene.writer.id,), granted=True)
    rows = _rows(keys, platform)
    assert _keys(rows, found) == set(RELEASED)
    assert _figure(summary.org_figure(rows, T0, fable=False)) == _expected(80, 1)


def test_without_the_grant_the_pool_does_not_count(keys: Keys) -> None:
    found = _scene(keys)
    platform = _platform(keys, operators=(keys.bill.scene.admin.id,), granted=False)
    assert _keys(_rows(keys, platform), found) == set(RELEASED)
    # without a verified platform state the same
    rows = _rows(keys, None)
    assert _keys(rows, found) == set(RELEASED)
    assert _figure(summary.org_figure(rows, T0, fable=False)) == _expected(80, 1)
    assert _figure(summary.org_figure(rows, T0, fable=True)) == _expected(8, 1)


def test_no_figure_without_a_subscription_that_has_one(keys: Keys) -> None:
    scene = keys.bill.scene
    assert _rows(keys, None) == []
    assert summary.org_figure([], T0, fable=False) is None
    # unverifiable, unmeasured, unreadable and the own records: rows without a figure, or none
    _further(keys, scene.reader.id, 0, forged=True)
    _further(keys, scene.reader.id)
    unreadable = _further(keys, scene.reader.id, 0)
    keys.execute(UNREADABLE, unreadable)
    _own(keys, scene.writer.id)
    rows = _rows(keys, None)
    assert len(rows) == 3
    assert summary.org_figure(rows, T0, fable=False) is None
    assert summary.org_figure(rows, T0, fable=True) is None


def test_with_devices_only_the_subscriptions_their_sessions_may_run_on_count(keys: Keys) -> None:
    """The urgency figure (`rule.org_figures`) counts only the further subscriptions whose owner's records a device of
    the sessions it may hold opens (`devices`): the incident of 2026-12-21, three subscriptions no task could use that
    raised the figure to 100 %. A week alone is measured, its 5-hour window whole, as for the decision."""
    scene = keys.bill.scene
    keys.bill.platform(keys.device)
    later = format_time(LATER)
    usable = _further(keys, scene.writer.id, 30)
    unopened = _further(keys, scene.reader.id, windows=[window("seven_day", 0, later)])
    # the device opens no record of the reader any more (`credentials.eligibility.eligible_owners`)
    keys.execute("UPDATE hub.org_member SET consented = false WHERE principal_id = %s", scene.reader.id)
    every = {row.key for row in _rows(keys, None)}
    assert {usable, unopened} <= every
    with keys.hub.pool.connection() as connection:
        rows = summary.org_rows(connection, UUID(keys.org), T0, None, [UUID(keys.device.id)])
        assert summary.org_rows(connection, UUID(keys.org), T0, None, []) == []
    assert [row.key for row in rows] == [usable]
    assert _figure(summary.org_figure(rows, T0, fable=False)) == _expected(70, 1)


def test_the_second_programs_subscriptions_make_the_figure_of_their_own_part(keys: Keys) -> None:
    """The subscriptions of the second program the organization holds make the figure of that program by the same rule
    (`org_figure` with `provider`): the unverifiable, unmeasured and unreadable ones have none, a further one counts
    while a device of the organization opens it, and with `devices` only what one of them opens; the figure of the
    first program counts none of them, and theirs none of the first program's."""
    scene = keys.bill.scene
    kind = "openai_subscription"
    named = _further(keys, scene.writer.id, 20)
    primary = org_further(keys, scene.admin, 30, kind, primary=True)
    further = org_further(keys, scene.admin, 10, kind)
    org_further(keys, scene.reader, 0, kind)  # a member who is no admin wrote it: unverifiable
    org_further(keys, scene.admin, None, kind)
    unreadable = org_further(keys, scene.admin, 0, kind)
    keys.execute(UNREADABLE, unreadable)

    def figures(rows: list[Row]) -> list[tuple[float, str, int] | None]:
        return [_figure(summary.org_figure(rows, T0, fable=False, provider=name)) for name in ("claude", "openai")]

    # no device opens a further record yet: the primary one alone
    rows = _rows(keys, None)
    assert {row.key for row in rows} == {named, primary}
    assert figures(rows) == [_expected(80, 1), _expected(70, 1)]
    keys.execute(
        "UPDATE hub.device SET features = array_append(features, %s) WHERE id = %s", PROGRAM_RECORDS, keys.device.id
    )
    assert figures(_rows(keys, None)) == [_expected(80, 1), _expected((70 + 90) / 2, 2)]
    with keys.hub.pool.connection() as connection:
        on_device, elsewhere = (
            summary.org_rows(connection, UUID(keys.org), T0, None, [UUID(device.id)])
            for device in (keys.device, keys.issuer)
        )
    assert {primary, further} <= {row.key for row in on_device}
    assert figures(on_device)[1] == _expected((70 + 90) / 2, 2)
    assert figures(elsewhere)[1] is None  # it holds no key of the organization
    # a device of the organization that keeps no further record by its ID runs only on the primary one
    keys.execute(
        "UPDATE hub.device SET features = array_remove(features, %s) WHERE id = %s", PROGRAM_RECORDS, keys.device.id
    )
    keys.execute(
        "UPDATE hub.device SET features = array_append(features, %s) WHERE id = %s", PROGRAM_RECORDS, keys.issuer.id
    )
    with keys.hub.pool.connection() as connection:
        rows = summary.org_rows(connection, UUID(keys.org), T0, None, [UUID(keys.device.id)])
    assert figures(rows)[1] == _expected(70, 1)


@pytest.mark.parametrize("hidden", ["no outcome", "unfinished", "no address"])
def test_a_subscription_no_list_shows_yet_is_in_no_figure(keys: Keys, hidden: str) -> None:
    """ADR-1892 sections 6d and 6e: a subscription of either program without an outcome of its measurement, with a login
    that never completed or without an address stored for the organization is in no list, so the figure of the
    organization does not count it either."""
    scene = keys.bill.scene
    keys.execute(
        "UPDATE hub.device SET features = array_append(features, %s) WHERE id = %s", PROGRAM_RECORDS, keys.device.id
    )
    shown = {
        _further(keys, scene.reader.id, 20),
        org_further(keys, scene.admin, 30, "openai_subscription", primary=True),
    }
    others = {scene.reader.id: _further(keys, scene.reader.id, 90)}
    others[keys.org] = org_further(keys, scene.admin, 90, "openai_subscription")

    def figures() -> list[tuple[float, str, int] | None]:
        rows = _rows(keys, None)
        return [_figure(summary.org_figure(rows, T0, fable=False, provider=name)) for name in ("claude", "openai")]

    assert {row.key for row in _rows(keys, None)} == {*shown, *others.values()}
    assert figures() == [_expected((80 + 10) / 2, 2), _expected((70 + 10) / 2, 2)]
    for owner, record in others.items():
        if hidden == "no outcome":
            keys.execute("DELETE FROM hub.subscription_quota WHERE credential_id = %s", record)
            keys.execute("DELETE FROM hub.subscription_failure WHERE credential_id = %s", record)
        elif hidden == "unfinished":
            keys.execute(
                "INSERT INTO hub.subscription_need (credential_id, owner_id, cause, record_version, since, fetched_at,"
                " device_id) VALUES (%s, %s, 'login_incomplete', 1, %s, %s, %s)",
                record,
                owner,
                T0,
                T0,
                keys.device.id,
            )
        else:  # a login with a new account ended the stored address
            keys.execute(
                "INSERT INTO hub.subscription_address (record_id, org_id, reason, written_at)"
                " VALUES (%s, %s, 'login', %s)",
                record,
                keys.org,
                T0,
            )
    assert {row.key for row in _rows(keys, None)} == shown
    assert figures() == [_expected(80, 1), _expected(70, 1)]


def test_the_figure_of_the_second_program_counts_only_what_a_session_can_get(keys: Keys) -> None:
    """A subscription of the second program whose use names nobody serves nobody, and one a member released, by name or
    through the operator's pool, is a row of the organization's figure once a device opens it (`Release.needs`), with
    `devices` only through one that does - of the pool alone a platform device."""
    scene = keys.bill.scene
    kind = "openai_subscription"
    primary = org_further(keys, scene.admin, 30, kind, primary=True)
    lent = _further(keys, scene.writer.id, 5, kind=kind)
    pooled = _further(keys, scene.writer.id, 5, orgs=[], pool=True, kind=kind)
    platform = _platform(keys, operators=(scene.writer.id,), granted=True)

    def on(device: str) -> set[str]:
        with keys.hub.pool.connection() as connection:
            return {row.key for row in summary.org_rows(connection, UUID(keys.org), T0, platform, [UUID(device)])}

    assert {row.key for row in _rows(keys, platform)} == {primary} == on(keys.device.id)
    announced = "UPDATE hub.device SET features = array_append(features, %s) WHERE id = %s"
    keys.execute(announced, PROGRAM_PERSONAL, keys.device.id)
    assert {row.key for row in _rows(keys, platform)} == {primary, lent, pooled}
    assert on(keys.device.id) == {primary, lent}
    keys.bill.platform(keys.device)
    assert on(keys.device.id) == {primary, lent, pooled}
    assert {row.key for row in _rows(keys, None)} == {primary, lent}
    keys.execute("DELETE FROM hub.subscription_use WHERE credential_id = %s", primary)  # an empty use is no row
    assert {row.key for row in _rows(keys, None)} == {lent}


@each_kind()
def test_the_figure_of_some_devices_counts_the_operators_pool_only_with_a_platform_device(
    keys: Keys, subscription_kind: str
) -> None:
    """`org_rows` with `devices`, for either program: the pool alone serves no session on another device, a use that
    names the organization as well does."""
    owner = keys.bill.scene.writer.id
    keys.execute("UPDATE hub.device SET features = array_append(features, %s)", PROGRAM_PERSONAL)
    pooled = _further(keys, owner, 5, orgs=[], pool=True, kind=subscription_kind)
    named = _further(keys, owner, 5, pool=True, kind=subscription_kind)
    platform = _platform(keys, operators=(owner,), granted=True)

    def on(*devices: str) -> set[str]:
        with keys.hub.pool.connection() as connection:
            asked = [UUID(device) for device in devices]
            return {row.key for row in summary.org_rows(connection, UUID(keys.org), T0, platform, asked)}

    assert on(keys.device.id, keys.issuer.id) == {named}
    keys.bill.platform(keys.issuer)
    assert (on(keys.device.id), on(keys.device.id, keys.issuer.id)) == ({named}, {named, pooled})


@pytest.mark.parametrize("family_key", [False, True])
def test_a_limit_of_the_primary_record_of_the_second_program_counts_under_both_keys(
    keys: Keys, family_key: bool
) -> None:
    """`limits.states_of`: the hub keeps a limit of the primary record under its ID or under the family's key of the
    organization; the figure counts either as it counts one of the first program's subscriptions."""
    first = _further(keys, keys.bill.scene.writer.id, 30)
    primary = org_further(keys, keys.bill.scene.admin, 30, "openai_subscription", primary=True)
    session = _session(keys)
    for key in (first, limits.own_key(UUID(keys.org), "openai") if family_key else primary):
        _limit(keys, key, "exhausted", session, until=LATER)
    rows = _rows(keys, None)
    figures = [_figure(summary.org_figure(rows, T0, fable=False, provider=name)) for name in ("claude", "openai")]
    assert figures == [_expected(0, 1)] * 2


def test_a_row_only_to_look_at_is_in_no_figure() -> None:
    """Only `workspace` makes the figure: a row of the category `view` is left out (no row of `org_rows` has it)."""

    def row(key: str, category: str) -> Row:
        reading = {
            "fetched_at": format_time(T0),
            "unreadable": False,
            "windows": [window("five_hour", 40, format_time(LATER))],
        }
        return Row(
            key=key,
            source="shared",
            category=category,
            verdict=summary.VERIFIED,
            reading=summary.reading_of(reading),
            usage=summary.usage_of({"usable": True, "binding": None, "release": None}),
            fable_usage=None,
        )

    counted, view = row("counted", summary.WORKSPACE), row("view", summary.VIEW)
    assert _figure(summary.org_figure([counted, view], T0, fable=False)) == _expected(60, 1)
    assert summary.org_figure([view], T0, fable=False) is None
