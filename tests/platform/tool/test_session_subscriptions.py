"""Which Claude subscription served each session, with every detail (ADR-103 section 5; the owner's bug of 2026-12-04),
against the hub double: `session show` and `task usage` name the subscriptions that served each session (an own record
as `subscriptions list` names it, another person's by its owner, one that does not verify with its code), the one in
use now or `none` with the access, and the tokens no subscription holds; `subscriptions usage` lists per person every
session with the title of each task the user reads, and narrows to one session or task."""

from __future__ import annotations

from typing import Any

from agent_runner.crypto.ids import uuid7

from .conftest import Tool
from .fakes.consumption import consumption, empty
from .fakes.sessions import add_session
from .fakes.sessions import state_of as sessions_of
from .fakes.subscriptions import add, state_of
from .hubfake import HubFake, Json, User
from .seeding import default_wg, new_task
from .test_subscriptions import body, reading, sealed

SPAN = {"first_at": "2026-12-04T10:00:00.000Z", "last_at": "2026-12-04T10:05:00.000Z"}
FIGURES = {"requests": 2, "input_tokens": 10, "output_tokens": 5, "cache_read_tokens": 80, "cache_write_tokens": 5}


def _served(record: str, owner: str, share: float, *, primary: bool = False) -> Json:
    return {"subscription_id": record, "owner_id": owner, "primary": primary, **SPAN, **FIGURES, "tokens": 100,
            "token_share": share}  # fmt: skip


def _block(access: str | None, current: Json | None, *served: Json, unattributed: int = 0) -> Json:
    return {"access": access, "current": current, "served": list(served), "unattributed_tokens": unattributed}


def _now(entry: Json) -> Json:
    return {key: entry[key] for key in ("subscription_id", "owner_id", "primary")}


def test_session_show_names_the_subscriptions_that_served_it(tool: Tool, hub: HubFake, account: User) -> None:
    own = add(hub, account.id, sealed(hub, account, body(name="Team")), reading(40.0))
    stranger = add(hub, account.id, sealed(hub, account, body(), author=uuid7()))
    colleague = uuid7()
    task = new_task(tool, default_wg(hub, account))
    session = add_session(hub, task)
    theirs = _served(uuid7(), colleague, 0.25)
    mine = _served(own, account.id, 0.5)
    odd = _served(stranger, account.id, 0.25)
    sessions_of(hub).served[session] = _block("subscription", _now(theirs), theirs, mine, odd, unattributed=40)
    code, shown = tool.run("session", "show", "--session", session)
    assert code == 0, shown
    found = shown["subscriptions"]
    assert (found["access"], found["unattributed_tokens"]) == ("subscription", 40)
    # another owner's further subscription: by its label, never by its owner (ADR-703)
    label = f"shared-{theirs['subscription_id'][-8:]}"
    now = {key: value for key, value in _now(theirs).items() if key != "owner_id"}
    assert found["now"] == {**now, "own": False, "name": None, "label": label}
    first, second, third = found["served"]
    assert (first["own"], first["name"], first["tokens"], first["first_at"]) == (False, None, 100, SPAN["first_at"])
    assert (second["own"], second["name"], second["token_share"]) == (True, "Team", 0.5)
    assert (third["name"], third["status"], third["code"]) == (None, "unverifiable", "author_not_writer")
    assert "token" not in str(found).replace("tokens", "").replace("token_share", "")
    # a session on an API key: `none` with the access, the subscription it ran on before still listed
    sessions_of(hub).served[session] = _block("api_key", None, mine)
    moved = tool.run("session", "show", "--session", session)[1]["subscriptions"]
    assert (moved["now"], moved["access"], moved["served"][0]["name"]) == ("none", "api_key", "Team")
    # an older hub sends none
    sessions_of(hub).served[session] = None
    assert tool.run("session", "show", "--session", session)[1]["subscriptions"] is None
    broken: Any
    for broken in (
        [],
        {"access": "subscription", "current": None},
        _block("subscription", None, {"subscription_id": own}),
        _block("subscription", {"owner_id": account.id}),
        _block("subscription", {"subscription_id": own}),
        _block("subscription", {"subscription_id": own, "owner_id": account.id}),
        _block(7, None),  # type: ignore[arg-type]
        _block("subscription", None, unattributed=-1),
        _block("subscription", None, "x"),  # type: ignore[arg-type]
        *(_block("subscription", None, {**mine, name: value}) for name, value in MALFORMED),
    ):
        sessions_of(hub).served[session] = broken
        assert tool.run("session", "show", "--session", session)[1]["reason"] == "response_invalid", broken


MALFORMED: tuple[tuple[str, object], ...] = (
    ("primary", "no"),
    ("requests", -1),
    ("input_tokens", 1.5),
    ("output_tokens", True),
    ("cache_read_tokens", None),
    ("cache_write_tokens", "3"),
    ("tokens", -100),
    ("first_at", "today"),
    ("last_at", 7),
    ("token_share", 1.5),
    ("token_share", -0.1),
    ("token_share", True),
    ("token_share", "half"),
)
"""One malformed field each of a served entry (the web refuses the same, `sessionSubscriptions`)."""


def _session_row(session: str, served: Json | None) -> Json:
    row: Json = {"session_id": session, "role": "main", "depth": 0, "tokens": 300}
    if served is not None:
        row["subscriptions"] = served
    return row


def test_task_usage_names_the_subscriptions_per_session(tool: Tool, hub: HubFake, account: User) -> None:
    own = add(hub, account.id, sealed(hub, account, body(name="Team")), reading(40.0))
    task = new_task(tool, default_wg(hub, account))
    main, child, old = uuid7(), uuid7(), uuid7()
    mine = _served(own, account.id, 1.0)
    rows = [
        _session_row(main, _block("subscription", _now(mine), mine)),
        _session_row(child, _block("platform", None, unattributed=300)),
        _session_row(old, None),  # an older hub
    ]
    consumption(hub).answers[task] = {**empty(task), "sessions": rows}
    code, usage = tool.run("task", "usage", "--task", task)
    assert code == 0, usage
    first, second, third = usage["sessions"]
    assert (first["subscriptions"]["now"]["name"], first["subscriptions"]["served"][0]["own"]) == ("Team", True)
    assert (second["subscriptions"]["now"], second["subscriptions"]["access"]) == ("none", "platform")
    assert second["subscriptions"]["unattributed_tokens"] == 300
    assert third["subscriptions"] is None
    # only subscriptions of other people: no own record is opened
    state_of(hub).raw_list = {"subscriptions": "broken"}  # `subscriptions list` would fail on it
    foreign = _served(uuid7(), uuid7(), 1.0)
    rows = [_session_row(main, _block("subscription", None, foreign))]
    consumption(hub).answers[task] = {**empty(task), "sessions": rows}
    assert tool.run("task", "usage", "--task", task)[1]["sessions"][0]["subscriptions"]["served"][0]["own"] is False
    for broken in ("x", ["x"]):
        consumption(hub).answers[task] = {**empty(task), "sessions": broken}
        assert tool.run("task", "usage", "--task", task)[1]["reason"] == "response_invalid"
    consumption(hub).answers[task] = {**empty(task), "sessions": [_session_row(main, {"served": "x"})]}
    assert tool.run("task", "usage", "--task", task)[1]["reason"] == "response_invalid"


def _use(session: str, task: str | None, wg: str | None) -> Json:
    return {"session_id": session, "task_id": task, "readable": wg is not None, "wg_id": wg,
            "org_id": None if wg is None else ORG, **SPAN, **FIGURES, "tokens": 100}  # fmt: skip


ORG = "01930001-0000-7000-8000-0000000000aa"


def _person(user: str, *rows: Json, cut: bool = False) -> Json:
    found: Json = {"user_id": user, **FIGURES, "tokens": 100 * len(rows), "sessions": len(rows), "token_share": 0.5,
                   "estimated_percent": None, "by_session": list(rows)}  # fmt: skip
    if cut:
        found["by_session_truncated"] = True
    return found


def _entry(record: str, owner: str, *people: Json) -> Json:
    return {"subscription_id": record, "owner_id": owner, "primary": False, "own": True,
            "since": "2026-12-04T05:00:00.000Z", "until": "2026-12-04T10:00:00.000Z", "measured": None,
            "total": None, "people": list(people)}  # fmt: skip


def test_usage_lists_every_session_with_its_title(tool: Tool, hub: HubFake, account: User) -> None:
    own = add(hub, account.id, sealed(hub, account, body(name="Team")), reading(40.0))
    wg = default_wg(hub, account)
    task = new_task(tool, wg, "Look into the quota")
    session, hidden, gone = uuid7(), uuid7(), uuid7()
    colleague = uuid7()
    rows = (_use(session, task, wg), _use(hidden, uuid7(), None), _use(gone, None, None))
    older: dict[str, Any] = {k: v for k, v in _person(colleague).items() if k != "by_session"}  # an older hub
    people = (_person(account.id, *rows, cut=True), older)
    state_of(hub).usage = {"period": "week", "subscriptions": [_entry(own, account.id, *people)]}
    code, found = tool.run("subscriptions", "usage", "--period", "week")
    assert code == 0, found
    [entry] = found["subscriptions"]
    mine, theirs = entry["people"]
    assert entry["name"] == "Team"
    titles = [(row["session_id"], row["title"]) for row in mine["by_session"]]
    assert [sid for sid, _title in titles] == [session, hidden, gone]
    assert "Look into the quota" in titles[0][1]
    assert (titles[1][1], titles[2][1]) == (None, None)
    assert (mine["by_session_truncated"], theirs["by_session"]) == (True, [])
    # narrowed to one session or one task: the hub gets the filter
    tool.run("subscriptions", "usage", "--period", "week", "--session", session)
    assert state_of(hub).usage_queries[-1] == {"period": "week", "session": session}
    tool.run("subscriptions", "usage", "--period", "week", "--task", task, "--session", session)
    assert state_of(hub).usage_queries[-1] == {"period": "week", "session": session, "task": task}
    assert tool.run("subscriptions", "usage", "--task", "nope")[1]["error"] == "invalid_argument"
    broken: Any
    for broken in (
        [{"session_id": session}],
        [{**_use(session, 7, None)}],  # type: ignore[arg-type]
        [{**_use(session, task, None), "wg_id": 7}],
        [{**_use(session, task, None), "org_id": 7}],
        [{**_use(session, task, None), "readable": "yes"}],
        *(
            [{**_use(session, task, wg), name: value}]
            for name, value in MALFORMED
            if name not in ("primary", "token_share")
        ),
        "x",
    ):
        person = {**_person(account.id), "by_session": broken}
        state_of(hub).usage = {"period": "week", "subscriptions": [_entry(own, account.id, person)]}
        assert tool.run("subscriptions", "usage", "--period", "week")[1]["reason"] == "response_invalid", broken


def test_session_show_names_a_further_subscription_of_another_owner_by_its_label(
    tool: Tool, hub: HubFake, account: User
) -> None:
    """ADR-703: another owner's further subscription that served a session is named by its label as `subscriptions
    list` names the shared ones, never by its owner (no `owner_id`), also one the list does not hold (cut by its bound,
    or no longer shared); another person's primary subscription keeps its owner; the list is not read for it."""
    task = new_task(tool, default_wg(hub, account))
    session = add_session(hub, task)
    pooled, owner = uuid7(), uuid7()
    state_of(hub).raw_list = {"subscriptions": "broken"}  # `subscriptions list` would fail on it
    shared = _served(pooled, owner, 0.5)
    primary = _served(uuid7(), owner, 0.5, primary=True)
    sessions_of(hub).served[session] = _block("subscription", _now(shared), shared, primary)
    code, shown = tool.run("session", "show", "--session", session)
    assert code == 0, shown
    found = shown["subscriptions"]
    label = f"shared-{pooled[-8:]}"
    assert found["now"] == {"subscription_id": pooled, "primary": False, "own": False, "name": None, "label": label}
    first, second = found["served"]
    assert (first["label"], "owner_id" in first) == (label, False)
    assert (second["owner_id"], "label" in second) == (owner, False)
