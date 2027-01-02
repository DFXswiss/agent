"""U-HUB-subscriptions (PR-3381, ADR-1882 as amended on 2026-12-27): the one list of the subscriptions of both providers
(`agent_hub.subscriptions.onelist`), through the real hub, for a person (`GET /v1/me/subscriptions?list=one`) and for an
organization (`GET /v1/orgs/{org}/subscriptions?list=one`): every subscription once, with the same fields whatever its
provider, newest change first; the KAS login in a field of its own and every sealed record in one array. Without `list`
both answers are the ones of before, which the tests of the lists (`test_records.py`, `test_org_program_manage.py`) pin
and `_before` compares field by field. The routes by ID serve a person's record of either provider."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest
from psycopg.types.json import Jsonb

from agent_hub.credentials.records import SUBSCRIPTION
from agent_hub.crypto.encoding import format_time
from agent_hub.errors import HubError
from agent_hub.features import MULTI_AGENT, ORG_PROGRAM_SUBSCRIPTIONS
from agent_hub.models import limits
from agent_hub.subscriptions import onelist
from tests.platform.hub.agents.test_own_identity_areas import admin_agent
from tests.platform.hub.credentials.test_device import PROGRAM_LOGIN
from tests.platform.hub.github.support import Studio
from tests.platform.hub.subscriptions import test_org_kas as kas
from tests.platform.hub.subscriptions import test_org_owned as first_program
from tests.platform.hub.subscriptions import test_records as own_records
from tests.platform.hub.subscriptions import test_use as uses
from tests.platform.hub.subscriptions.outcome_support import seen
from tests.platform.hub.subscriptions.test_org_program_manage import (
    UNCHECKED,
    _created,
    _limit,
    _list,
    _need,
    _primary,
    _reading,
    _refused,
    _studio,
    _without,
)
from tests.platform.hub.subscriptions.test_org_program_subscription import KIND, _own
from tests.platform.hub.usage.support import window
from tests.platform.hub.walking import refused, walk

FIRST = SUBSCRIPTION
FIELDS = {
    "id", "kind", "provider", "owner_id", "primary", "version", "epoch", "created_at", "updated_at", "use", "reading",
    "failure", "state", "fable_state", "duplicate", "need", "limits", "login_ends_at",
}  # fmt: skip
"""The fields of every row, whatever its provider."""
NOBODY = {"pool": False, "orgs": []}
Json = dict[str, Any]


def _mine(person: Any, query: str = "?list=one") -> Json:
    answer = person.browser.get(f"/v1/me/subscriptions{query}")
    assert answer.status_code == 200, answer.text
    return dict(answer.json())


def _aged(studio: Studio, *newest_first: str) -> None:
    """The last changes of the records an hour apart, the first one the newest."""
    for hours, record_id in enumerate(newest_first):
        studio.execute(
            "UPDATE hub.credential SET updated_at = %s WHERE id = %s",
            studio.hub.clock() - timedelta(hours=hours),
            record_id,
        )


def _before(rows: list[Json], known: list[Json], *, but: tuple[str, ...] = ()) -> None:
    """Every row of the answer of before is in the one list with the same values (`but`: the fields null there)."""
    one = {row["id"]: row for row in rows}
    for old in known:
        assert {name: one[old["id"]][name] for name in old if name not in (*but, "record")} == {
            name: value for name, value in old.items() if name not in (*but, "record")
        }


# --- the parts -----------------------------------------------------------------------------------------------------


def test_the_form_is_asked_for_with_one_value() -> None:
    assert (onelist.asked(None), onelist.asked("one")) == (False, True)
    for value in ("", "two", "ONE"):
        with pytest.raises(HubError) as refused:
            onelist.asked(value)
        assert (refused.value.code, refused.value.detail) == ("request_invalid", {"pointers": ["/list"]})


@pytest.mark.parametrize(
    "path", ["/v1/me/subscriptions", "/v1/me/subscriptions/summary", "/v1/orgs/{org}/subscriptions"]
)
def test_every_route_refuses_another_value_with_its_pointer(desk: Any, path: str) -> None:
    url = f"{path.format(org=desk.scene.org)}?list=two"
    _refused(desk.scene.admin.browser.get(url, extensions=UNCHECKED), 400, "request_invalid", "/list")


def test_a_page_of_the_one_list_names_its_wrong_parameter(desk: Any) -> None:
    """The one list has one part; what chooses and orders its rows goes with a page alone, as in the form of before."""
    mine, org = "/v1/me/subscriptions", f"/v1/orgs/{desk.scene.org}/subscriptions"
    for path, asked, pointer in (
        (org, {"part": "program_records"}, "/part"),
        (org, {"sort": "attention"}, "/sort"),
        (org, {"limit": "10", "sort": "created"}, "/sort"),
        (org, {"limit": "0"}, "/limit"),
        (org, {"before": "WzAsMSwyXQ"}, "/before"),
        (mine, {"need": "1"}, "/need"),
        (mine, {"limit": "10", "sort": "waiting"}, "/sort"),
        (mine, {"part": "subscriptions", "before": "x"}, "/before"),
    ):
        assert refused(desk.scene.admin.browser, path, list="one", **asked) == [pointer], asked


AT = datetime(2026, 12, 27, 12, tzinfo=UTC)


def _held(kind: str, *, ago: int = 0, until: int | None = None, **more: Any) -> limits.Limit:
    return limits.Limit(
        key="key",
        kind=kind,
        at=AT - timedelta(minutes=ago),
        until=None if until is None else AT + timedelta(minutes=until),
        model=more.get("model"),
        device=uuid4(),
        session=more.get("session"),
    )


def test_the_limits_of_a_row_are_the_ones_that_hold_for_the_subscription() -> None:
    """Newest first; of several of one kind and model the one that ends last, one without a known end last of all; a
    refusal of one session alone is none of the subscription."""
    found = [
        _held(limits.EXHAUSTED, ago=5, until=60),
        _held(limits.EXHAUSTED, ago=4, until=30),
        _held(limits.BLOCKED, ago=3),
        _held(limits.BLOCKED, ago=2, until=600),
        _held(limits.REFUSED_MODEL, ago=9, model="one"),
        _held(limits.REFUSED_MODEL, ago=1, until=5, model="two"),
        _held(limits.RUNNER_REFUSED, session=uuid4()),
    ]

    def after(minutes: int) -> str:
        return format_time(AT + timedelta(minutes=minutes))

    assert onelist._limits(found) == [
        {"kind": limits.REFUSED_MODEL, "at": after(-1), "until": after(5), "model": "two"},
        {"kind": limits.BLOCKED, "at": after(-3), "until": None, "model": None},
        {"kind": limits.EXHAUSTED, "at": after(-5), "until": after(60), "model": None},
        {"kind": limits.REFUSED_MODEL, "at": after(-9), "until": None, "model": "one"},
    ]
    assert onelist._limits([]) == []


def test_a_row_names_at_most_the_newest_limits() -> None:
    found = [_held(limits.REFUSED_MODEL, ago=ago, model=f"model-{ago}") for ago in range(onelist.MAX_LIMITS + 5)]
    assert [item["model"] for item in onelist._limits(found)] == [f"model-{ago}" for ago in range(onelist.MAX_LIMITS)]


def test_a_record_without_a_row_is_left_out() -> None:
    """A record the rows do not name - one no list shows yet (`outcomes.pending`) - is no half row."""
    connection: Any = SimpleNamespace(execute=lambda *_: SimpleNamespace(fetchall=list))
    identity: Any = SimpleNamespace(id=uuid4(), updated_at=AT)
    assert onelist.rows(connection, uuid4(), onelist.Read([identity], {}, [])) == []


# --- a person ------------------------------------------------------------------------------------------------------


def test_a_person_reads_the_subscriptions_of_both_providers_in_one_shape(desk: Any) -> None:
    """The primary record of each provider and a further one of the first, each a row of the same fields; without
    `list` the first provider's alone, field by field as in the one list."""
    studio = _studio(desk)
    writer = studio.scene.writer
    legacy = studio.desk.record(writer, FIRST)
    assert studio.desk.put(writer, legacy, 0).status_code == 200
    primary, second = str(legacy["header"]["id"]), _own(studio, writer)
    further = uses._put(studio.desk, writer, FIRST, pool=False, orgs=[studio.org])
    seen(studio.hub)  # a record is listed once its measurement has an outcome (ADR-1892 section 6d)
    _aged(studio, second, further, primary)
    answer = _mine(writer)
    rows = answer["subscriptions"]
    assert [set(row) for row in rows] == [FIELDS] * 3
    assert [(row["id"], row["kind"], row["provider"], row["primary"]) for row in rows] == [
        (second, KIND, "openai", True),
        (further, FIRST, "claude", False),
        (primary, FIRST, "claude", True),
    ]
    assert [row["owner_id"] for row in rows] == [writer.id] * 3
    assert [row["use"] for row in rows] == [NOBODY, {"pool": False, "orgs": [studio.org]}, NOBODY]
    # what the hub cannot say of the second provider is null in the same field
    assert rows[0]["fable_state"] is None
    assert [row["duplicate"] for row in rows] == [False, False, False]
    assert [row["limits"] for row in rows] == [[], [], []]
    old = _mine(writer, "")
    assert [row["id"] for row in old["subscriptions"]] == [further, primary]
    _before(rows, old["subscriptions"])
    assert {name: value for name, value in answer.items() if name != "subscriptions"} == {
        name: value for name, value in old.items() if name != "subscriptions"
    }
    # the brief form of the shared ones goes with it
    assert _mine(writer, "?list=one&shared=brief")["subscriptions"] == rows


@pytest.mark.parametrize("kind", [FIRST, KIND])
def test_a_persons_subscription_shows_its_reading_need_and_limits(desk: Any, kind: str) -> None:
    """A login the provider refused looks the same for both providers: its reading, not usable, the need of a login and
    the limit that says why; only the week of the first provider's one model is its own."""
    studio = _studio(desk)
    writer = studio.scene.writer
    record_id = _own(studio, writer) if kind == KIND else str(own_records._created(studio.desk, writer)["header"]["id"])
    now = studio.hub.clock()
    windows = [window("five_hour", 25, format_time(now + timedelta(hours=2)))]
    studio.execute(
        "INSERT INTO hub.subscription_quota (credential_id, owner_id, windows, unreadable, fetched_at, device_id)"
        " VALUES (%s, %s, %s, false, %s, %s)",
        record_id, writer.id, Jsonb(windows), now - timedelta(minutes=5), studio.scene.device.id,
    )  # fmt: skip
    [row] = _mine(writer)["subscriptions"]
    assert (row["id"], row["kind"], set(row)) == (record_id, kind, FIELDS)
    assert (row["reading"]["windows"], row["state"]["usable"], row["need"]) == (windows, True, None)
    assert row["fable_state"] == (None if kind == KIND else row["state"])
    # the end of the login comes near: the login still works, and the block by the provider below goes before it
    assert row["login_ends_at"] is None
    studio.execute("UPDATE hub.credential SET login_ends_at = %s WHERE id = %s", now + timedelta(days=3), record_id)
    studio.execute(
        "INSERT INTO hub.subscription_need (credential_id, owner_id, cause, blocker, since, fetched_at, device_id)"
        " VALUES (%s, %s, 'login_ending', 'manual', %s, %s, %s)",
        record_id, writer.id, now, now, studio.scene.device.id,
    )  # fmt: skip
    [row] = _mine(writer)["subscriptions"]
    assert (row["need"]["cause"], row["state"]["usable"]) == ("login_ending", True)
    assert row["login_ends_at"] == format_time(now + timedelta(days=3))
    _limit(studio, limits.own_key(writer.id, "openai") if kind == KIND else record_id, limits.BLOCKED, minutes=3)
    [row] = _mine(writer)["subscriptions"]
    since = format_time(now - timedelta(minutes=3))
    assert row["state"]["usable"] is False
    assert row["need"] == {"cause": "provider_refused", "blocker": "manual", "since": since}
    assert row["limits"] == [{"kind": limits.BLOCKED, "at": since, "until": None, "model": None}]


def _asks(studio: Studio, owner_id: str, record_id: str, blocker: str | None) -> None:
    """The record needs a login since now; `blocker` None: the platform makes it itself."""
    now = studio.hub.clock()
    studio.execute(
        "INSERT INTO hub.subscription_need (credential_id, owner_id, cause, blocker, since, fetched_at, device_id)"
        " VALUES (%s, %s, 'token_refused', %s, %s, %s, %s)",
        record_id, owner_id, blocker, now, now, studio.scene.device.id,
    )  # fmt: skip


def _unfinished(studio: Studio, owner_id: str, record_id: str) -> None:
    """The login of the record never completed (`agent_hub.subscriptions.unfinished`): no list shows it."""
    now = studio.hub.clock()
    studio.execute(
        "INSERT INTO hub.subscription_need (credential_id, owner_id, cause, record_version, since, fetched_at,"
        " device_id) VALUES (%s, %s, 'login_incomplete', 1, %s, %s, %s)",
        record_id, owner_id, now, now, studio.scene.device.id,
    )  # fmt: skip


def test_a_person_reads_the_one_list_page_by_page(desk: Any) -> None:
    """The pages hold the rows of the whole list, of both providers, once and in its order; `sort=attention` puts what
    waits for a person first, then what the platform settles by itself, and names how many wait (`waiting_total`). A
    record without an outcome of its first measurement and one whose login never completed are on no page and in no
    number; beside `waiting_total` stand their IDs (`unlisted`)."""
    studio = _studio(desk)
    writer, path = studio.scene.writer, "/v1/me/subscriptions"
    second = _own(studio, writer)
    first, settled, waiting, broken = (uses._put(studio.desk, writer, FIRST, pool=False, orgs=[]) for _ in range(4))
    seen(studio.hub)  # as above: without an outcome no page holds or counts it
    _aged(studio, second, first, settled, waiting)
    _unfinished(studio, writer.id, broken)
    late = uses._put(studio.desk, writer, FIRST, pool=False, orgs=[])
    _asks(studio, writer.id, settled, None)
    _asks(studio, writer.id, waiting, "manual")
    whole = {row["id"]: row for row in _mine(writer)["subscriptions"]}
    assert list(whole) == [second, first, settled, waiting]
    pages = {"list": "one", "part": "subscriptions"}
    for limit in (1, 3, 4):
        assert walk(writer.browser, path, "subscriptions", limit=limit, **pages) == (list(whole.values()), {4})
        found = walk(writer.browser, path, "subscriptions", limit=limit, sort="attention", **pages)
        assert found == ([whole[key] for key in (waiting, settled, second, first)], {4})
    page = _mine(writer, "?list=one&part=subscriptions&sort=attention&limit=1")
    names = {"part", "subscriptions", "next_before", "total", "waiting_total", "unlisted", "own_addresses"}
    assert set(page) == names
    assert (page["total"], page["waiting_total"], page["unlisted"]) == (4, 1, sorted([broken, late]))
    assert {item["id"] for item in page["own_addresses"]} <= {waiting}
    # the number counts every row, so an order without it and a filter name none
    assert not {"waiting_total", "unlisted"} & set(_mine(writer, "?list=one&part=subscriptions&limit=1"))
    needy = _mine(writer, "?list=one&part=subscriptions&need=1&sort=attention")
    assert ([row["id"] for row in needy["subscriptions"]], needy["total"]) == ([waiting, settled], 2)
    assert not {"waiting_total", "unlisted"} & set(needy)
    openai = _mine(writer, "?list=one&part=subscriptions&provider=openai")
    assert ([row["id"] for row in openai["subscriptions"]], openai["total"]) == ([second], 1)
    short = _mine(writer, "?list=one&limit=2&sort=attention")
    assert ([row["id"] for row in short["subscriptions"]], short["subscriptions_total"]) == ([waiting, settled], 4)
    assert (short["waiting_total"], short["unlisted"]) == (1, sorted([broken, late]))
    # once it has an outcome the list counts it, although it is not among the first rows
    seen(studio.hub)
    after = _mine(writer, "?list=one&part=subscriptions&sort=attention&limit=2")
    assert [row["id"] for row in after["subscriptions"]] == [waiting, settled]
    assert (after["total"], after["unlisted"]) == (5, [broken])


def test_a_record_that_leaves_the_list_between_two_reads_has_no_row(desk: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """The records of a page are chosen before their rows are read; one that is not listed any more by then is left out
    of the page instead of failing the request."""
    studio = _studio(desk)
    writer = studio.scene.writer
    kept, gone = (uses._put(studio.desk, writer, FIRST, pool=False, orgs=[]) for _ in range(2))
    seen(studio.hub)
    _unfinished(studio, writer.id, gone)
    monkeypatch.setattr("agent_hub.subscriptions.store.listed", lambda _connection, records: list(records))
    for query in ("", "&sort=attention"):
        page = _mine(writer, f"?list=one&part=subscriptions{query}")
        assert [row["id"] for row in page["subscriptions"]] == [kept], query


def test_a_person_without_a_subscription_reads_an_empty_list(desk: Any) -> None:
    writer = desk.scene.writer
    assert _mine(writer) == _mine(writer, "") == {"subscriptions": [], "shared": [], "own_addresses": []}


def test_without_the_second_program_the_list_names_the_first_ones_alone(desk: Any) -> None:
    """`multi_agent` off: a person's record of the second provider is unknown to the list and to a read by ID, as an
    organization's is to that read, and can still be removed."""
    studio = _studio(desk)
    writer = studio.scene.writer
    first, second = str(own_records._created(studio.desk, writer)["header"]["id"]), _own(studio, writer)
    path = f"/v1/subscriptions/{second}"
    with _without(desk, MULTI_AGENT):
        assert [row["id"] for row in _mine(writer)["subscriptions"]] == [first]
        assert writer.browser.get(path).status_code == 404
        assert writer.browser.get(f"{path}/limits").status_code == 404
    assert {row["id"] for row in _mine(writer)["subscriptions"]} == {first, second}
    with _without(desk, MULTI_AGENT):
        assert writer.browser.delete(path).json() == {"kind": KIND}
    assert [row["id"] for row in _mine(writer)["subscriptions"]] == [first]


@pytest.mark.parametrize("kind", [FIRST, KIND])
@pytest.mark.parametrize("primary", [True, False])
def test_the_routes_by_id_serve_a_persons_record_of_either_provider(desk: Any, kind: str, primary: bool) -> None:
    """Read, history of its limits and removal by ID, for the primary record of both providers and for a further one;
    unknown to everybody else."""
    studio = _studio(desk)
    writer, reader = studio.scene.writer, studio.scene.reader
    record = studio.desk.record(writer, kind, body=PROGRAM_LOGIN if kind == KIND else None)
    record_id = str(record["header"]["id"])
    stored = writer.browser.put(f"/v1/me/credentials/{kind}", json={"record": record, "expected_version": 0})
    assert stored.status_code == 200, stored.text
    if not primary:
        studio.execute("UPDATE hub.credential SET is_primary = false WHERE id = %s", record_id)
    path = f"/v1/subscriptions/{record_id}"
    assert reader.browser.get(path).status_code == 404
    assert reader.browser.get(f"{path}/limits").status_code == 404
    assert reader.browser.delete(path).status_code == 404
    assert writer.browser.get(path).json() == {"owner_id": writer.id, "primary": primary, "record": record}
    family = limits.own_key(writer.id, "openai") if kind == KIND else limits.own_key(writer.id)
    made = _limit(studio, family if primary else record_id, limits.EXHAUSTED, minutes=2, until=timedelta(hours=1))
    assert [item["id"] for item in writer.browser.get(f"{path}/limits").json()["limits"]] == [made]
    seen(studio.hub)
    [row] = _mine(writer)["subscriptions"]
    assert [item["kind"] for item in row["limits"]] == [limits.EXHAUSTED]
    assert writer.browser.delete(path).json() == {"kind": kind}
    assert writer.browser.get(path).status_code == 404
    assert writer.browser.get(f"/v1/me/credentials/{kind}").status_code == 404
    assert _mine(writer)["subscriptions"] == []


# --- an organization -----------------------------------------------------------------------------------------------


def test_an_organization_reads_the_subscriptions_of_both_providers_in_one_shape(desk: Any) -> None:
    """The records of both providers in one list, newest change first; the KAS login apart; the sealed records in one
    array, by ID. Without `list` the two lists of before, field by field with the same values."""
    studio = _studio(desk)
    first = first_program._created(studio)
    further, primary = _created(studio), _primary(studio)
    login = kas._stored(studio)
    _aged(studio, further, first, primary)
    _reading(studio, primary, 40)
    _reading(studio, further, 100)
    _need(studio, first, "manual")
    _limit(studio, further, limits.EXHAUSTED, minutes=2, until=timedelta(hours=1))
    _limit(studio, limits.own_key(studio.org, "openai"), limits.BLOCKED, minutes=3)
    found = _list(studio, query="?list=one")
    rows = found["subscriptions"]
    assert set(found) == {"subscriptions", "kas", "rotation_due", "owner_requests", "unchecked"}
    assert [set(row) for row in rows] == [FIELDS] * 3
    assert [(row["id"], row["kind"], row["provider"], row["primary"]) for row in rows] == [
        (further, KIND, "openai", False),
        (first, FIRST, "claude", False),
        (primary, KIND, "openai", True),
    ]
    assert [row["owner_id"] for row in rows] == [studio.org] * 3
    # a record of the second provider without a named use serves its organization; the first one's is measured only
    own = {"pool": False, "orgs": [studio.org]}
    assert [row["use"] for row in rows] == [own, NOBODY, own]
    assert [row["fable_state"] for row in rows if row["kind"] == KIND] == [None, None]
    assert [row["duplicate"] for row in rows] == [False, False, False]
    assert [[item["kind"] for item in row["limits"]] for row in rows] == [[limits.EXHAUSTED], [], [limits.BLOCKED]]
    assert [row["need"] and row["need"]["cause"] for row in rows] == [None, "token_refused", "provider_refused"]
    assert (found["kas"]["kind"], found["kas"]["record"]["header"]["id"]) == (kas.KAS, login)
    sealed = _list(studio, query="?records=sealed&list=one")
    assert [item["id"] for item in sealed["records"]] == sorted([first, further, primary])
    assert all(item["record"]["header"]["id"] == item["id"] for item in sealed["records"])
    assert {item["id"] for item in sealed["addresses"]} == {first, further, primary}
    # the form of before
    old = _list(studio, query="?records=sealed")
    assert [row["id"] for row in old["subscriptions"]] == [first]
    assert [row.get("id") for row in old["program_records"]] == [primary, further, None]
    assert not any(name in row for row in old["program_records"] for name in ("fable_state", "duplicate", "limits"))
    assert [item["id"] for item in old["records"]] == [first]
    _before(rows, [*old["subscriptions"], *old["program_records"][:-1]])
    records = {item["id"]: item["record"] for item in sealed["records"]}
    assert {row["id"]: row["record"] for row in old["program_records"][:-1]} == {
        primary: records[primary],
        further: records[further],
    }
    for name in ("rotation_due", "owner_requests", "addresses", "unchecked"):
        assert sealed[name] == old[name]


def test_an_organization_reads_the_one_list_page_by_page(desk: Any) -> None:
    """The first rows with the numbers of all, the sealed records and addresses of those rows alone, and what the page
    needs of the others: whether the primary record of the second provider is held and how many wait for an admin. A
    record whose login never completed and one without an outcome are on no page and in no number, only in `unlisted`.
    Only an admin reads it."""
    studio = _studio(desk)
    admin, path = studio.scene.admin, f"/v1/orgs/{studio.org}/subscriptions"
    first, further, primary = first_program._created(studio), _created(studio), _primary(studio)
    broken, login = first_program._created(studio), kas._stored(studio)
    _unfinished(studio, studio.org, broken)
    _aged(studio, further, first, primary)
    _need(studio, first, "manual")
    whole = _list(studio, query="?records=sealed&list=one")
    rows = {row["id"]: row for row in whole["subscriptions"]}
    records = {item["id"]: item for item in whole["records"]}
    found = _list(studio, query="?records=sealed&list=one&sort=attention&limit=1")
    assert found["subscriptions"] == [rows[first]]
    assert (found["subscriptions_total"], found["waiting_total"], found["primary_held"]) == (3, 1, True)
    assert found["unlisted"] == [broken]
    assert found["records"] == [records[first]]
    assert {item["id"] for item in found["addresses"]} == {first}
    assert found["kas"]["record"]["header"]["id"] == login
    assert (found["rotation_due"], found["owner_requests"]["count"]) == (
        whole["rotation_due"],
        whole["owner_requests"]["count"],
    )
    pages = {"list": "one", "part": "subscriptions", "records": "sealed"}
    listed = [rows[key] for key in (further, first, primary)]
    assert walk(admin.browser, path, "subscriptions", limit=2, **pages) == (listed, {3})
    ordered = [rows[key] for key in (first, further, primary)]
    assert walk(admin.browser, path, "subscriptions", limit=2, sort="attention", **pages) == (ordered, {3})
    page = _list(studio, query="?records=sealed&list=one&part=subscriptions&limit=2")
    assert page["records"] == [records[key] for key in sorted([further, first])]
    assert set(page) == {"part", "subscriptions", "next_before", "total", "records", "addresses"}
    assert studio.scene.reader.browser.get(f"{path}?list=one&limit=1").status_code == 404
    # a new login the measurement has not reached yet (read without `_list`, which gives every record its outcome)
    late = _created(studio)
    assert walk(admin.browser, path, "subscriptions", limit=2, sort="attention", **pages) == (ordered, {3})
    new = admin.browser.get(f"{path}?records=sealed&list=one&sort=attention&limit=10").json()
    assert [row["id"] for row in new["subscriptions"]] == [first, further, primary]
    assert (new["subscriptions_total"], new["unlisted"]) == (3, sorted([broken, late]))
    listed_now = _list(studio, query="?list=one&sort=attention&limit=1")
    assert (listed_now["subscriptions_total"], listed_now["unlisted"]) == (4, [broken])


def test_an_organization_without_a_primary_login_says_so(desk: Any) -> None:
    studio = _studio(desk)
    first_program._created(studio)
    _created(studio)
    found = _list(studio, query="?list=one&limit=10")
    assert (found["primary_held"], found["subscriptions_total"], len(found["subscriptions"])) == (False, 2, 2)
    assert "waiting_total" not in found


def test_an_organization_without_a_subscription_reads_an_empty_list(desk: Any) -> None:
    """Nothing beside the KAS login, which an admin's agent paired to a session never gets."""
    studio = _studio(desk)
    assert (_list(studio, query="?list=one")["subscriptions"], _list(studio, query="?list=one")["kas"]) == ([], None)
    login = kas._stored(studio)
    found = _list(studio, query="?records=sealed&list=one")
    assert (found["subscriptions"], found["records"], found["kas"]["record"]["header"]["id"]) == ([], [], login)
    session = kas._in_session(studio, admin_agent(desk).actor)
    assert _list(studio, session, "?list=one")["kas"] is None


def test_the_switches_leave_the_list_of_the_organization_whole(desk: Any) -> None:
    """`org_program_subscriptions` guards a creation alone and `multi_agent` a login: the stored records stay listed."""
    studio = _studio(desk)
    held = {_primary(studio), _created(studio), first_program._created(studio)}
    with _without(desk, MULTI_AGENT, ORG_PROGRAM_SUBSCRIPTIONS):
        assert {row["id"] for row in _list(studio, query="?list=one")["subscriptions"]} == held


def test_the_sealed_records_come_by_id() -> None:
    ids = [uuid4(), uuid4(), uuid4()]
    found: list[Any] = [SimpleNamespace(id=item, header_text="{}", ct=bytes(4), sig=bytes(4)) for item in ids]
    assert [UUID(item["id"]) for item in onelist.sealed(found)] == sorted(ids)
