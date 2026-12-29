"""PR-3381: the one list of the subscriptions of both providers as the agent tool reads it (`agent_platform.sublist`):
asked for with `list=one`, and mapped here from the answers of a hub before that form. The answers are the shared
contract fixtures, so an older hub's one is what such a hub really sent."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_platform import sublist, subscriptions
from agent_platform.errors import NEXT_FOR_REASON, PlatformError
from agent_platform.subaddresses import CLAUDE_KIND, PROGRAM_KIND

Json = dict[str, Any]
FIXTURES = Path(__file__).resolve().parents[3] / "contracts" / "fixtures" / "api"
USER = "0193000a-0000-7000-8000-00000000000a"
ORG = "0193000c-0000-7000-8000-00000000000c"
RECORD = "0193002d-0000-7000-8000-0000000000c1"
MINE = "/v1/me/subscriptions"
CREDENTIALS = "/v1/me/credentials"
OF_ORG = f"/v1/orgs/{ORG}/subscriptions"
SUMMARY = "/v1/me/subscriptions/summary"
BY_ID = f"/v1/subscriptions/{RECORD}"
LATER = "2026-12-21T18:00:00.000Z"
SHAPE = {
    *("id", "kind", "provider", "owner_id", "primary", "version", "epoch", "created_at", "updated_at"),
    *("use", "reading", "state", "fable_state", "duplicate", "need", "limits"),
}
"""The fields of every row, whatever its provider."""


def refused(code: str, detail: Json | None = None) -> PlatformError:
    error = PlatformError("hub_refused", hub_error=code)
    error.detail = detail or {}
    return error


OLDER = refused("request_invalid")
"""What a hub before the one list says to the unknown parameter."""
GONE = refused("not_found")


class Account:
    """The hub's answers by method and path; an exception is raised, a path it does not know fails the test."""

    def __init__(self, answers: dict[tuple[str, str], Any]) -> None:
        self.user_id = USER
        self.answers = answers
        self.calls: list[tuple[str, str]] = []
        self.bodies: list[Any] = []

    def call(self, method: str, path: str, body: Any = None) -> Json:
        self.calls.append((method, path))
        self.bodies.append(body)
        found = self.answers[(method, path)]
        if isinstance(found, Exception):
            raise found
        return cast(Json, json.loads(json.dumps(found)))


def at(answers: dict[tuple[str, str], Any]) -> Any:
    return Account(answers)


def fixture(name: str, case: str) -> Json:
    return cast(Json, json.loads((FIXTURES / name / "valid" / f"{case}.json").read_text(encoding="utf-8")))


def login(**header: Any) -> Json:
    named = {"id": RECORD, "owner": USER, "kind": PROGRAM_KIND, "version": 4, "epoch": 2}
    return {"header": {**named, "ts": "2026-12-21T12:00:00.000Z", **header}, "ct": "c", "sig": "s"}


def stored(changed: object, kind: str = PROGRAM_KIND) -> Json:
    """`GET /v1/me/credentials` with the time the hub stored the user's record of `kind`."""
    return {"credentials": [{"kind": kind, "version": 4, "epoch": 2, "updated_at": changed}]}


# --- which hub answers ---


def test_the_one_list_is_one_request_and_its_answer_is_taken_as_it_is() -> None:
    """The user's, an organization's with and without its sealed records, and the figures."""
    own, org = fixture("subscriptions-list.response", "one-list"), fixture("org-subscriptions.response", "one-list")
    account = at(
        {
            ("GET", f"{MINE}?list=one"): own,
            ("GET", f"{OF_ORG}?list=one"): org,
            ("GET", f"{OF_ORG}?records=sealed&list=one"): org,
            ("GET", f"{SUMMARY}?names=a%3Ab&list=one"): {"general": None},
        }
    )
    assert sublist.mine(account) == own
    assert sublist.of_org(account, ORG) == org
    assert sublist.of_org(account, ORG, sealed=True) == org
    assert sublist.summary(account, SUMMARY, {"names": "a:b"}) == {"general": None}
    assert len(account.calls) == 4
    for row in (*own["subscriptions"], *org["subscriptions"]):
        assert sublist.checked(row) is row
        assert set(row) >= SHAPE
    assert {row["kind"] for row in own["subscriptions"]} == {CLAUDE_KIND, PROGRAM_KIND}
    assert {row["kind"] for row in org["subscriptions"]} == {CLAUDE_KIND, PROGRAM_KIND}


@pytest.mark.parametrize(
    "error",
    [
        refused("request_invalid", {"pointers": ["/names"]}),  # a parameter the hub knows, with a wrong value
        refused("not_found"),
        refused("unavailable"),
        PlatformError("hub_unreachable"),
    ],
    ids=["named-pointer", "not-found", "unavailable", "unreachable"],
)
def test_only_the_refusal_of_an_unknown_parameter_is_asked_again(error: PlatformError) -> None:
    assert not sublist.older(error)
    account = at({("GET", f"{MINE}?list=one"): error})
    with pytest.raises(PlatformError) as passed:
        sublist.mine(account)
    assert passed.value is error
    assert len(account.calls) == 1


# --- the answers of a hub before the one list ---


def older(name: str, case: str, path: str, query: str = "") -> dict[tuple[str, str], Any]:
    """Both requests of a list at an older hub: the refused one, and the one without `list=one`."""
    first = f"{path}?{query}&list=one" if query else f"{path}?list=one"
    return {("GET", first): OLDER, ("GET", f"{path}?{query}" if query else path): fixture(name, case)}


@pytest.mark.parametrize("case", ["basic", "fable-state", "need"])
def test_the_users_list_of_an_older_hub_in_the_one_shape(case: str) -> None:
    """Every row gets every field, null where the hub names nothing; the own login of the second provider comes from the
    route of its kind and says what its header does."""
    answers = older("subscriptions-list.response", case, MINE)
    before = answers[("GET", MINE)]
    account = at({**answers, ("GET", sublist.SECOND_PATH): {"record": login()}, ("GET", CREDENTIALS): stored(LATER)})
    listed = sublist.mine(account)
    [second] = [row for row in listed["subscriptions"] if row["kind"] == PROGRAM_KIND]
    first = [row for row in listed["subscriptions"] if row["kind"] == CLAUDE_KIND]
    assert len(first) == len(before["subscriptions"])
    first.sort(key=lambda row: [given["id"] for given in before["subscriptions"]].index(row["id"]))
    for row, given in zip(first, before["subscriptions"], strict=True):
        assert set(row) >= SHAPE
        assert (row["kind"], row["provider"]) == (CLAUDE_KIND, "claude")
        assert {name: row[name] for name in given} == given
        assert sublist.checked(row) is row
    assert second == {
        **sublist.NOTHING,
        "id": RECORD,
        "kind": PROGRAM_KIND,
        "provider": "openai",
        "owner_id": USER,
        "primary": True,
        "version": 4,
        "epoch": 2,
        "created_at": "2026-12-21T12:00:00.000Z",
        "updated_at": LATER,
    }
    assert sublist.checked(second) is second
    # everything beside the list stays
    assert {k: v for k, v in listed.items() if k != "subscriptions"} == {
        k: v for k, v in before.items() if k != "subscriptions"
    }


def row_at(record_id: str, changed: str) -> Json:
    return {"id": record_id, "updated_at": changed}


NEWEST_FIRST = [("d", "12:00"), ("c", "11:00"), ("b", "11:00"), ("a", "10:00")]
"""Four records in the order of the one list: the newest change first, then the ID descending."""


@pytest.mark.parametrize("seconds", ["d", "c", "b", "a"])
def test_the_users_rows_of_both_providers_stand_newest_first_together(seconds: str) -> None:
    """An older hub names the login of the second provider apart, wherever it belongs in the one order."""
    times = {name: f"2026-12-21T{hour}:00.000Z" for name, hour in NEWEST_FIRST}
    first = [row_at(name, at_) for name, at_ in times.items() if name != seconds]
    answers = {
        ("GET", f"{MINE}?list=one"): OLDER,
        ("GET", MINE): {"subscriptions": first},
        ("GET", sublist.SECOND_PATH): {"record": login(id=seconds)},
        ("GET", CREDENTIALS): stored(times[seconds]),
    }
    rows = sublist.mine(at(answers))["subscriptions"]
    assert [row["id"] for row in rows] == list(times)
    assert [row["id"] for row in rows if row["kind"] == PROGRAM_KIND] == [seconds]


@pytest.mark.parametrize("sealed", [False, True])
def test_an_organizations_rows_of_both_providers_stand_newest_first_together(sealed: bool) -> None:
    """The older hub lists each provider apart and the primary login first."""
    times = {name: f"2026-12-21T{hour}:00.000Z" for name, hour in NEWEST_FIRST}
    seconds = [
        {"kind": PROGRAM_KIND, "record": login(id=name), "id": name, "primary": name == "a", "updated_at": times[name]}
        for name in ("a", "c")
    ]
    answer = {"subscriptions": [row_at(name, times[name]) for name in ("d", "b")], "program_records": seconds}
    path, more = (f"{OF_ORG}?records=sealed", "&") if sealed else (OF_ORG, "?")
    listed = sublist.of_org(at({("GET", f"{path}{more}list=one"): OLDER, ("GET", path): answer}), ORG, sealed=sealed)
    assert [row["id"] for row in listed["subscriptions"]] == ["d", "c", "b", "a"]


@pytest.mark.parametrize("owner", ["user", "org"])
@pytest.mark.parametrize("late", [CLAUDE_KIND, PROGRAM_KIND])
def test_a_record_stored_late_stands_by_the_hubs_time(late: str, owner: str) -> None:
    """Whichever provider's record was stored late, though it was signed first: the hub's time of the change orders the
    list, for the user and for an organization."""
    signed = {"late": "2026-12-21T09:00:00.000Z", "early": "2026-12-21T11:00:00.000Z"}
    changed = {"late": "2026-12-21T12:00:00.000Z", "early": "2026-12-21T11:00:00.000Z"}
    first, second = ("late", "early") if late == CLAUDE_KIND else ("early", "late")
    rows = [row_at(first, changed[first]), row_at("oldest", "2026-12-21T10:00:00.000Z")]
    record = login(id=second, ts=signed[second])
    if owner == "org":
        item = {"kind": PROGRAM_KIND, "record": record, "id": second, "updated_at": changed[second]}
        answer = {"subscriptions": rows, "program_records": [item]}
        listed = sublist.of_org(at({("GET", f"{OF_ORG}?list=one"): OLDER, ("GET", OF_ORG): answer}), ORG)
    else:
        own = {("GET", sublist.SECOND_PATH): {"record": record}, ("GET", CREDENTIALS): stored(changed[second])}
        listed = sublist.mine(at({("GET", f"{MINE}?list=one"): OLDER, ("GET", MINE): {"subscriptions": rows}, **own}))
    found = [(row["id"], row["updated_at"]) for row in listed["subscriptions"]]
    assert found[:2] == [("late", changed["late"]), ("early", changed["early"])]
    assert found[2][0] == "oldest"


@pytest.mark.parametrize(
    "named",
    [refused("unavailable"), {"credentials": "x"}, {"credentials": []}, stored(LATER, "github"), stored(None)],
    ids=["refused", "malformed", "none", "another-kind", "no-time"],
)
def test_without_the_hubs_time_a_login_stands_by_the_time_it_was_signed(named: Any) -> None:
    """The nearest time known; the list is never lost for it."""
    answers = {
        ("GET", f"{MINE}?list=one"): OLDER,
        ("GET", MINE): {"subscriptions": [row_at("a", "2026-12-21T13:00:00.000Z"), row_at("b", LATER[:11] + "11:00")]},
        ("GET", sublist.SECOND_PATH): {"record": login()},
        ("GET", CREDENTIALS): named,
    }
    rows = sublist.mine(at(answers))["subscriptions"]
    assert [row["id"] for row in rows] == ["a", RECORD, "b"]
    assert rows[1]["updated_at"] == login()["header"]["ts"]


NEED = {"cause": "provider_refused", "blocker": "manual", "since": "2026-12-21T12:00:00.000Z"}


@pytest.mark.parametrize("form", ["one-list", "older-hub"])
def test_a_list_with_200_records_of_each_provider_loses_none(form: str) -> None:
    """Every row of either provider stands in the one array, checked, in the one order and with its sealed record; an
    older hub answers the same in two arrays."""
    template = fixture("org-subscriptions.response", "one-list")["subscriptions"]
    given: dict[str, list[Json]] = {}
    for offset, kind in enumerate((CLAUDE_KIND, PROGRAM_KIND)):
        row = next(row for row in template if row["kind"] == kind)
        given[kind] = [
            {**row, "id": f"{n:03}-{kind}", "updated_at": f"2026-12-21T12:{n // 60:02}:{n % 60:02}.{offset}00Z"}
            for n in range(200)
        ]
    every = sorted([*given[CLAUDE_KIND], *given[PROGRAM_KIND]], key=lambda row: str(row["updated_at"]), reverse=True)
    path = f"{OF_ORG}?records=sealed"
    records = {
        kind: [{"id": row["id"], "record": login(id=row["id"], kind=kind)} for row in rows]
        for kind, rows in given.items()
    }
    if form == "one-list":
        both = [*records[CLAUDE_KIND], *records[PROGRAM_KIND]]
        answers: dict[tuple[str, str], Any] = {("GET", f"{path}&list=one"): {"subscriptions": every, "records": both}}
    else:
        seconds = [
            {**row, "record": item["record"]}
            for row, item in zip(given[PROGRAM_KIND], records[PROGRAM_KIND], strict=True)
        ]
        before = {"subscriptions": given[CLAUDE_KIND], "records": records[CLAUDE_KIND], "program_records": seconds}
        answers = {("GET", f"{path}&list=one"): OLDER, ("GET", path): before}
    listed = sublist.of_org(at(answers), ORG, sealed=True)
    assert [row["id"] for row in listed["subscriptions"]] == [row["id"] for row in every]
    assert [sublist.checked(row)["kind"] for row in listed["subscriptions"]] == [PROGRAM_KIND, CLAUDE_KIND] * 200
    assert set(sublist.records_by_id(listed)) == {row["id"] for row in every}


def figures_of(*rows: Json) -> Json:
    return {"general": {"subscriptions": list(rows)}, "fable": None}


@pytest.mark.parametrize(
    ("figures", "named"),
    [
        (figures_of({"key": RECORD, "source": "program", "program": {"need": NEED}}), {"need": NEED}),
        (figures_of({"key": RECORD, "source": "program", "program": {"need": None}}), {"need": None}),
        # another record's need is not its
        (figures_of({"key": ORG, "source": "program", "program": {"need": NEED}}), {"need": None}),
        (figures_of({"key": RECORD, "source": "record", "need": NEED}), {"need": None}),
        # figures that cannot be read are never "nothing needed"
        (refused("rate_limited"), {"need": None, sublist.UNREAD: "rate_limited"}),
        (PlatformError("hub_refused", reason="summary_waiting"), {"need": None, sublist.UNREAD: "summary_waiting"}),
        (PlatformError("hub_unreachable"), {"need": None, sublist.UNREAD: "hub_unreachable"}),
        ({"general": None}, {"need": None, sublist.UNREAD: "response_invalid"}),
    ],
    ids=["refused", "nothing", "another", "first", "rate-limited", "waiting", "unreachable", "malformed"],
)
def test_what_the_own_login_needs_comes_from_an_older_hubs_figures(figures: Any, named: Json) -> None:
    answers = older("subscriptions-list.response", "basic", MINE)
    own = {("GET", sublist.SECOND_PATH): {"record": login()}, ("GET", CREDENTIALS): stored(LATER)}
    account = at({**answers, **own, ("GET", SUMMARY): figures})
    listed = sublist.mine(account, lambda: account.call("GET", SUMMARY))["subscriptions"]
    [row] = [row for row in listed if row["kind"] == PROGRAM_KIND]
    assert {name: row[name] for name in ("need", sublist.UNREAD) if name in row} == named
    assert account.calls.count(("GET", SUMMARY)) == 1


def test_the_figures_are_read_for_that_case_alone() -> None:
    """Not at a hub that serves the one list, not without such a login, and not for a caller that shows no need."""

    def never() -> Json:
        raise AssertionError("the figures were read")

    listed = fixture("subscriptions-list.response", "one-list")
    assert sublist.mine(at({("GET", f"{MINE}?list=one"): listed}), never) == listed
    answers = older("subscriptions-list.response", "basic", MINE)
    sublist.mine(at({**answers, ("GET", sublist.SECOND_PATH): GONE}), never)
    own = {("GET", sublist.SECOND_PATH): {"record": login()}, ("GET", CREDENTIALS): stored(LATER)}
    sublist.mine(at({**answers, **own}))


def test_a_user_without_a_login_of_the_second_provider_and_a_refused_read_of_it() -> None:
    answers = older("subscriptions-list.response", "basic", MINE)
    account = at({**answers, ("GET", sublist.SECOND_PATH): GONE})
    assert {row["kind"] for row in sublist.mine(account)["subscriptions"]} == {CLAUDE_KIND}
    # a hub that cannot answer now is no user without the login
    account = at({**answers, ("GET", sublist.SECOND_PATH): refused("unavailable")})
    with pytest.raises(PlatformError) as passed:
        sublist.mine(account)
    assert passed.value.fields["hub_error"] == "unavailable"


@pytest.mark.parametrize(
    ("case", "seconds"),
    [("with-further-program-records", 2), ("with-program-records", 1), ("with-records", 0), ("basic", 0)],
)
def test_an_organizations_list_of_an_older_hub_in_the_one_shape(case: str, seconds: int) -> None:
    """The records of the second provider stand beside the others with every field, and their sealed records in the one
    `records`; what the older row names stays as it is."""
    answers = older("org-subscriptions.response", case, OF_ORG, "records=sealed")
    before = answers[("GET", f"{OF_ORG}?records=sealed")]
    listed = sublist.of_org(at(answers), ORG, sealed=True)
    assert "program_records" not in listed
    rows = listed["subscriptions"]
    ours = [row for row in rows if row["kind"] == PROGRAM_KIND]
    given = [item for item in before.get("program_records", []) if item["kind"] == PROGRAM_KIND]
    assert (len(ours), len(rows)) == (seconds, seconds + len(before["subscriptions"]))
    assert all(set(row) >= SHAPE and sublist.checked(row) is row for row in rows)
    given.sort(key=lambda item: [row["id"] for row in ours].index(item["record"]["header"]["id"]))
    for row, item in zip(ours, given, strict=True):
        named = {name: value for name, value in item.items() if name != "record"}
        assert ({name: row[name] for name in named}, "record" in row) == (named, False)
    sealed = sublist.records_by_id(listed)
    assert {row["id"]: sealed[row["id"]] for row in ours} == {
        item["record"]["header"]["id"]: item["record"] for item in given
    }
    # without the sealed records the answer names none
    plain = older("org-subscriptions.response", case, OF_ORG)
    if "records" not in before:
        assert "records" not in sublist.of_org(at(plain), ORG)


def test_the_kas_login_of_an_older_hub_is_no_subscription() -> None:
    """It stands among the records of the second provider there, and in a field of its own in the one form."""
    kas = {"kind": "kas", "record": login(kind="kas")}
    second = {"kind": PROGRAM_KIND, "record": login()}
    answer = {"subscriptions": [], "program_records": [kas, second], "rotation_due": True}
    answers = {("GET", f"{OF_ORG}?list=one"): OLDER, ("GET", OF_ORG): answer}
    listed = sublist.of_org(at(answers), ORG)
    assert (listed["kas"], listed["rotation_due"]) == (kas, True)
    assert [(row["id"], row["owner_id"], row["primary"]) for row in listed["subscriptions"]] == [(RECORD, ORG, True)]


@pytest.mark.parametrize("record", ["sealed", None, {"header": "sealed"}, {"header": {"id": 7}}])
def test_a_record_without_a_header_is_still_a_row(record: Any) -> None:
    """An older hub names a record by its header alone: one that has none is a row without a name, never one less."""
    answer = {"subscriptions": [], "program_records": [{"kind": PROGRAM_KIND, "record": record}]}
    path = f"{OF_ORG}?records=sealed"
    account = at({("GET", f"{path}&list=one"): OLDER, ("GET", path): answer})
    [row] = sublist.of_org(account, ORG, sealed=True)["subscriptions"]
    assert (row["id"], row["version"], row["provider"]) == (sublist.UNKNOWN_ID, None, "openai")
    with pytest.raises(PlatformError) as malformed:
        sublist.checked(row)
    assert malformed.value.fields["reason"] == "response_invalid"


@pytest.mark.parametrize("records", [None, "sealed", [7, "x"]])
def test_sealed_records_out_of_form_are_none(records: Any) -> None:
    assert sublist.records_by_id({"records": records}) == {}
    path = f"{OF_ORG}?records=sealed"
    account = at({("GET", f"{path}&list=one"): OLDER, ("GET", path): {"subscriptions": [], "records": records}})
    assert sublist.records_by_id(sublist.of_org(account, ORG, sealed=True)) == {}


def test_the_figures_of_an_older_hub_name_an_own_login_as_a_record() -> None:
    """The source says what the record is to the user, never its provider; everything else of the answer stays."""
    answers = older("subscriptions-summary.response", "second-program", SUMMARY, "names=a%3Ab")
    before = answers[("GET", f"{SUMMARY}?names=a%3Ab")]
    found = sublist.summary(at(answers), SUMMARY, {"names": "a:b"})
    changed = 0
    for name in ("general", "fable"):
        for row, given in zip(found[name]["subscriptions"], before[name]["subscriptions"], strict=True):
            if given["source"] == "program":
                changed += 1
                assert row == {k: v for k, v in {**given, "source": "record"}.items() if k != "program"}
            else:
                assert row == given
    assert changed > 0
    # answers without figures yet, or out of form, are passed on for the caller to refuse
    unfit: list[Json] = [
        {"general": None, "fable": 7},
        {"general": {"subscriptions": None}},
        {"general": {"subscriptions": [7]}},
    ]
    for answer in unfit:
        account = at({("GET", f"{SUMMARY}?list=one"): OLDER, ("GET", SUMMARY): answer})
        assert sublist.summary(account, SUMMARY, {}) == answer


# --- one subscription by its ID ---


def test_a_subscription_is_read_by_its_id() -> None:
    served = {"owner_id": USER, "primary": False, "record": login()}
    account = at({("GET", BY_ID): served})
    assert sublist.fetch(account, RECORD) == served
    account = at({("GET", BY_ID): refused("unavailable")})
    with pytest.raises(PlatformError):
        sublist.fetch(account, RECORD)


def test_an_older_hub_serves_the_own_login_of_the_second_provider_by_its_kind() -> None:
    account = at({("GET", BY_ID): GONE, ("GET", sublist.SECOND_PATH): {"record": login()}})
    assert sublist.fetch(account, RECORD) == {
        "owner_id": USER,
        "primary": True,
        "record": login(),
        sublist.BY_KIND: True,
    }
    # another login than the one asked for, none, and one out of form are no such record
    for answer in ({"record": login(id=ORG)}, {"record": None}, GONE):
        account = at({("GET", BY_ID): GONE, ("GET", sublist.SECOND_PATH): answer})
        assert sublist.fetch(account, RECORD) is None


@pytest.mark.parametrize("kind", [CLAUDE_KIND, PROGRAM_KIND])
def test_a_record_is_stored_by_its_id_and_the_own_primary_login_by_its_kind(kind: str) -> None:
    put = {"record": login(), "expected_version": 3}
    path = ("PUT", f"/v1/me/credentials/{kind}")
    account = at({("PUT", BY_ID): {"version": 4}, path: {"version": 5}})
    assert sublist.store(account, RECORD, put) == {"version": 4}
    assert sublist.store(account, RECORD, put, own_kind=kind) == {"version": 5}
    assert (account.calls, account.bodies) == ([("PUT", BY_ID), path], [put, put])


class Older(Account):
    """A hub before `same_login`: it does not know the field and points at the body."""

    def call(self, method: str, path: str, body: Any = None) -> Json:
        answer = super().call(method, path, body)
        if "same_login" in body:
            raise refused("request_invalid", {"pointers": [""]})
        return answer


def test_a_write_that_leaves_the_own_login_alone_says_so_where_the_hub_knows_it() -> None:
    put = {"record": login(), "expected_version": 3}
    said = {**put, "same_login": True}
    path = ("PUT", sublist.SECOND_PATH)
    account = at({path: {"version": 4}})
    assert sublist.store(account, RECORD, put, own_kind=PROGRAM_KIND, same_login=True) == {"version": 4}
    assert account.bodies == [said]
    older = cast(Any, Older({path: {"version": 4}}))
    assert sublist.store(older, RECORD, put, own_kind=PROGRAM_KIND, same_login=True) == {"version": 4}
    assert older.bodies == [said, put]
    # by its ID the same, for either provider; an older hub loses the newest field first, never the signature with it
    signed = {**put, "expected_sig": "a-b_c"}
    account = at({("PUT", BY_ID): {"version": 4}})
    sublist.store(account, RECORD, signed, same_login=True)
    assert account.bodies == [{**signed, "same_login": True}]
    older = cast(Any, Older({("PUT", BY_ID): {"version": 4}}))
    assert sublist.store(older, RECORD, signed, same_login=True) == {"version": 4}
    assert older.bodies == [{**signed, "same_login": True}, signed]
    # an address names an account, so the write is a login; and every other refusal stands
    named = {**put, "address": {"epoch": 1, "sealed": "x"}}
    account = at({("PUT", BY_ID): {"version": 4}})
    sublist.store(account, RECORD, named, same_login=True)
    assert account.bodies == [named]
    for error in (refused("version_conflict"), refused("request_invalid", {"pointers": ["/record/header/id"]})):
        account = at({path: error})
        with pytest.raises(PlatformError):
            sublist.store(account, RECORD, put, own_kind=PROGRAM_KIND, same_login=True)
        assert account.bodies == [said]


@pytest.mark.parametrize("kind", [CLAUDE_KIND, PROGRAM_KIND])
@pytest.mark.parametrize("by_id", [False, True], ids=["by its kind", "by its ID"])
def test_a_logout_says_so_where_the_hub_knows_it(kind: str, by_id: bool) -> None:
    """The hub takes every other new version for a login; one from before `logout` refuses the word and is asked once
    more without it, never without the signature."""
    put = {"record": login(), "expected_version": 3, "expected_sig": "a-b_c", "address": {"epoch": 1, "sealed": "x"}}
    path, own_kind = (("PUT", BY_ID), None) if by_id else (("PUT", f"/v1/me/credentials/{kind}"), kind)

    class Before(Account):
        def call(self, method: str, path: str, body: Any = None) -> Json:
            answer = super().call(method, path, body)
            if "logout" in body:
                raise refused("request_invalid", {"pointers": [""]})
            return answer

    account = at({path: {"version": 4}})
    assert sublist.store(account, RECORD, put, own_kind=own_kind, logout=True) == {"version": 4}
    assert account.bodies == [{**put, "logout": True}]
    before = cast(Any, Before({path: {"version": 4}}))
    assert sublist.store(before, RECORD, put, own_kind=own_kind, logout=True) == {"version": 4}
    assert before.bodies == [{**put, "logout": True}, put]
    # one that was logged out already keeps what it is
    kept = {"record": login(), "expected_version": 3}
    account = at({path: {"version": 4}})
    sublist.store(account, RECORD, kept, own_kind=own_kind, same_login=True, logout=True)
    assert account.bodies == [{**kept, "same_login": True}]


def test_a_logout_over_two_records_loses_the_newest_word_first() -> None:
    """The hub knows `compared` but not `logout`: the write by the ID goes on comparing both records."""
    put = {
        "record": login(),
        "expected_version": 3,
        "expected_sig": "a-b_c",
        "compared": {"id": RECORD, "version": 1, "sig": "d"},
    }

    class Before(Account):
        def call(self, method: str, path: str, body: Any = None) -> Json:
            answer = super().call(method, path, body)
            if "logout" in body:
                raise refused("request_invalid", {"pointers": [""]})
            return answer

    before = cast(Any, Before({("PUT", BY_ID): {"version": 4}}))
    assert sublist.store(before, RECORD, put, logout=True) == {"version": 4}
    assert before.bodies == [{**put, "logout": True}, put]


@pytest.mark.parametrize("own_kind", [None, CLAUDE_KIND, PROGRAM_KIND])
@pytest.mark.parametrize("unknown", [("compared", "expected_sig"), ("compared",)])
def test_a_write_over_one_state_alone_never_goes_without_the_signature(
    unknown: tuple[str, ...], own_kind: str | None
) -> None:
    """A hub that compares the signature but no other record still compares it; one that does not compare the signature
    either could replace another record of the same ID and version, so nothing is asked of it without, by the record's
    ID as by its kind."""
    signed = {"record": login(), "expected_version": 3, "expected_sig": "a-b_c"}
    put = {**signed, "compared": {"id": RECORD, "version": 1, "sig": "d"}}
    path = ("PUT", BY_ID if own_kind is None else f"/v1/me/credentials/{own_kind}")
    account = at({path: {"version": 4}})
    assert sublist.store(account, RECORD, put, own_kind=own_kind) == {"version": 4}
    assert account.bodies == [put]

    class Before(Account):
        def call(self, method: str, path: str, body: Any = None) -> Json:
            answer = super().call(method, path, body)
            if any(name in body for name in unknown):
                raise refused("request_invalid", {"pointers": [""]})
            return answer

    older = cast(Any, Before({path: {"version": 4}}))
    if "expected_sig" in unknown:
        with pytest.raises(PlatformError) as outdated:
            sublist.store(older, RECORD, put, own_kind=own_kind)
        assert outdated.value.fields == {"reason": sublist.SIGNATURE_OUTDATED}
        assert ("hub_refused", sublist.SIGNATURE_OUTDATED) in NEXT_FOR_REASON
    else:
        assert sublist.store(older, RECORD, put, own_kind=own_kind) == {"version": 4}
    assert older.bodies == [put, signed]


def test_a_removal_names_the_kind_the_hub_names() -> None:
    kind = PROGRAM_KIND
    assert sublist.discard(at({("DELETE", BY_ID): {"kind": kind}}), RECORD) == kind
    assert sublist.discard(at({("DELETE", BY_ID): {}}), RECORD) is None  # an older hub
    assert sublist.discard(at({("DELETE", BY_ID): GONE}), RECORD) is None
    with pytest.raises(PlatformError):
        sublist.discard(at({("DELETE", BY_ID): refused("forbidden")}), RECORD)


def test_a_removal_of_one_state_alone_names_its_version_and_signature() -> None:
    record = {"header": {"version": 3}, "sig": "a-b_c"}
    assert sublist.seen(record) == (3, "a-b_c")
    for malformed in (None, {}, {"header": {"version": 3}}, {"header": {"version": "3"}, "sig": "s"}):
        assert sublist.seen(malformed) is None
    path = ("DELETE", f"{BY_ID}?version=3&sig=a-b_c")
    account = at({path: {"kind": PROGRAM_KIND}})
    assert sublist.discard(account, RECORD, only=(3, "a-b_c")) == PROGRAM_KIND
    assert account.calls == [path]
    # with the record it was compared with, which a hub from before does not know
    both = ("DELETE", f"{path[1]}&compared_id=other&compared_version=1&compared_sig=d-e")
    asked: list[tuple[dict[tuple[str, str], Any], list[tuple[str, str]]]] = [
        ({both: {"kind": PROGRAM_KIND}}, [both]),
        ({both: OLDER, path: {}}, [both, path]),
    ]
    for answers, calls in asked:
        account = at(answers)
        sublist.discard(account, RECORD, only=(3, "a-b_c"), compared=("other", (1, "d-e")))
        assert account.calls == calls


def test_a_hub_that_removes_by_the_kind_alone_is_asked_for_no_removal() -> None:
    """`DELETE /v1/me/credentials/{kind}` of an older hub removes whatever login is there, also one that replaced the
    chosen one since it was read: the removal is refused and that route never called."""
    account = at({("DELETE", BY_ID): GONE})
    with pytest.raises(PlatformError) as passed:
        sublist.discard(account, RECORD, by_kind=True)
    assert (passed.value.code, passed.value.fields["reason"]) == ("hub_refused", sublist.REMOVAL_OUTDATED)
    assert ("hub_refused", sublist.REMOVAL_OUTDATED) in NEXT_FOR_REASON
    assert account.calls == [("DELETE", BY_ID)]


def test_the_kind_of_a_record_is_its_headers() -> None:
    assert sublist.kind_of({"record": login()}) == PROGRAM_KIND
    for record in (login(kind=CLAUDE_KIND), login(kind="github"), {"header": None}, None):
        assert sublist.kind_of({"record": record}) == CLAUDE_KIND
    for kind in (CLAUDE_KIND, PROGRAM_KIND, "further_subscription"):
        assert sublist.named_kind({"record": login(kind=kind)}) == kind
    assert [sublist.named_kind({"record": record}) for record in ({"header": None}, None)] == [None, None]


@pytest.mark.parametrize(
    ("kind", "page"),
    [
        (CLAUDE_KIND, subscriptions.REVOKE_AT),
        (PROGRAM_KIND, subscriptions.PROGRAM_REVOKE_AT),
        ("further_subscription", None),
    ],
)
def test_a_removal_names_the_page_of_its_provider_alone(kind: str, page: str | None) -> None:
    """At a hub that names no kind it is the record's; one this version does not know is never the first provider's."""
    answers = {
        ("GET", BY_ID): {"owner_id": USER, "primary": False, "record": login(kind=kind)},
        ("DELETE", BY_ID): {},
    }
    removed = subscriptions.remove(at(answers), SimpleNamespace(id=RECORD), cast(Any, None))
    assert (removed["status"], removed.get("revoke_at")) == ("removed", page)


@pytest.mark.parametrize("kind", [CLAUDE_KIND, PROGRAM_KIND])
@pytest.mark.parametrize(
    "broken",
    [
        {"id": 7},
        {"owner_id": None},
        {"created_at": None},
        {"updated_at": 7},
        {"kind": "kas"},
        {"provider": None},
        {"primary": None},
        {"version": "1"},
        {"epoch": None},
        {"reading": "x"},
        {"use": []},
    ],
    ids=lambda broken: next(iter(broken)),
)
def test_a_row_out_of_form_is_refused_for_either_provider(kind: str, broken: Json) -> None:
    rows = fixture("subscriptions-list.response", "one-list")["subscriptions"]
    row = next(row for row in rows if row["kind"] == kind)
    assert sublist.checked(row) is row
    with pytest.raises(PlatformError) as malformed:
        sublist.checked({**row, **broken})
    assert malformed.value.fields["reason"] == "response_invalid"
