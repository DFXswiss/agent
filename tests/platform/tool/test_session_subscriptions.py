"""Which subscription served each session, with every detail (ADR-103 section 5; the owner's bug of 2026-12-04),
against the hub double: `session show` and `task usage` name the subscriptions that served each session (an own record
as `subscriptions list` names it, another person's by its label, one that does not verify with its code), the one in
use now or `none` with the access, and the tokens no subscription holds; `subscriptions usage` lists per person every
session with the title of each task the user reads, and narrows to one session or task."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from agent_platform import subaddresses, subscriptions
from agent_runner.crypto.ids import uuid7

from .conftest import Tool
from .fakes.consumption import consumption, empty
from .fakes.onelist import FORMS
from .fakes.sessions import add_session
from .fakes.sessions import state_of as sessions_of
from .fakes.subscriptions import add, second, state_of
from .hubfake import HubFake, Json, User
from .seeding import default_wg, new_task
from .test_admit import team
from .test_orgsubs import _jwt
from .test_subscriptions import _sealed_for, _shared_row, body, reading, sealed

CONTRACTS = Path(__file__).resolve().parents[3] / "contracts"
SPAN = {"first_at": "2026-12-04T10:00:00.000Z", "last_at": "2026-12-04T10:05:00.000Z"}
FIGURES = {"requests": 2, "input_tokens": 10, "output_tokens": 5, "cache_read_tokens": 80, "cache_write_tokens": 5}


def _served(record: str, owner: str, share: float, *, primary: bool = False, provider: str = "claude") -> Json:
    named = {"subscription_id": record, "owner_id": owner, "primary": primary, "provider": provider}
    return {**named, **SPAN, **FIGURES, "tokens": 100, "token_share": share}


def _block(access: str | None, current: Json | None, *served: Json, unattributed: int = 0) -> Json:
    return {"access": access, "current": current, "served": list(served), "unattributed_tokens": unattributed}


def _now(entry: Json) -> Json:
    return {key: entry[key] for key in ("subscription_id", "owner_id", "primary", "provider")}


def test_session_show_names_the_subscriptions_that_served_it(tool: Tool, hub: HubFake, account: User) -> None:
    own = add(hub, account.id, sealed(hub, account, body(name="Team")), reading(40.0))
    stranger = add(hub, account.id, sealed(hub, account, body(), author=uuid7()))
    colleague = uuid7()
    task = new_task(tool, default_wg(hub, account))
    session = add_session(hub, task)
    theirs = {**_served(uuid7(), colleague, 0.25, provider="openai"), "address": {"sealed": None, "missing": "owner"}}
    mine = _served(own, account.id, 0.5)
    odd = _served(stranger, account.id, 0.25)
    sessions_of(hub).served[session] = _block("subscription", _now(theirs), theirs, mine, odd, unattributed=40)
    code, shown = tool.run("session", "show", "--session", session)
    assert code == 0, shown
    found = shown["subscriptions"]
    assert (found["access"], found["unattributed_tokens"]) == ("subscription", 40)
    # another owner's further subscription: by its label and the title of the address the hub returns with the entry,
    # never by its owner (ADR-703, owner order of 2026-12-23: none stored here, so the title says so with its ID); the
    # one in use now takes the address of its served entry
    label = f"shared-{theirs['subscription_id'][-8:]}"
    now = {key: value for key, value in _now(theirs).items() if key not in ("owner_id", "primary")}
    title = subaddresses.missing("owner", theirs["subscription_id"])
    assert found["now"] == {**now, "own": False, "name": None, "label": label, **title}
    assert "address" not in found["served"][0]
    first, second, third = found["served"]
    # each names its provider as the hub does, also another owner's
    assert [item["provider"] for item in (found["now"], first, second, third)] == ["openai"] * 2 + ["claude"] * 2
    assert (first["own"], first["name"], first["tokens"], first["first_at"]) == (False, None, 100, SPAN["first_at"])
    assert (second["own"], second["name"], second["token_share"]) == (True, "Team", 0.5)
    assert (third["name"], third["status"], third["code"]) == (None, "unverifiable", "author_not_writer")
    assert "token" not in str(found).replace("tokens", "").replace("token_share", "")
    # a session on an API key: `none` with the access, the subscription it ran on before still listed
    sessions_of(hub).served[session] = _block("api_key", None, mine)
    moved = tool.run("session", "show", "--session", session)[1]["subscriptions"]
    assert (moved["now"], moved["access"], moved["served"][0]["name"]) == ("none", "api_key", "Team")
    # a hub that names no provider yet: null, never a guess
    nameless = {key: value for key, value in mine.items() if key != "provider"}
    current = {key: value for key, value in _now(mine).items() if key != "provider"}
    sessions_of(hub).served[session] = _block("subscription", current, nameless)
    unnamed = tool.run("session", "show", "--session", session)[1]["subscriptions"]
    assert (unnamed["now"]["provider"], unnamed["served"][0]["provider"]) == (None, None)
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
        _block("subscription", {**_now(mine), "provider": 7}),
        _block("subscription", None, {**mine, "provider": None}),
        _block(7, None),  # type: ignore[arg-type]
        _block("subscription", None, unattributed=-1),
        _block("subscription", None, "x"),  # type: ignore[arg-type]
        *(_block("subscription", None, {**mine, name: value}) for name, value in MALFORMED),
    ):
        sessions_of(hub).served[session] = broken
        assert tool.run("session", "show", "--session", session)[1]["reason"] == "response_invalid", broken


def test_the_one_in_use_now_takes_the_address_of_the_entry_of_its_owner(
    tool: Tool, hub: HubFake, account: User
) -> None:
    """A record that was transferred during the session has one entry per owner at the use."""
    record = uuid7()
    session = add_session(hub, new_task(tool, default_wg(hub, account)))
    now = {**_served(record, uuid7(), 0.5), "address": {"sealed": None, "missing": "owner"}}
    before = {**_served(record, uuid7(), 0.5), "address": {"sealed": None, "missing": "absent"}}
    sessions_of(hub).served[session] = _block("subscription", _now(now), now, before)
    code, shown = tool.run("session", "show", "--session", session)
    assert code == 0, shown
    found = shown["subscriptions"]
    titles = [subaddresses.missing(reason, record)["title"] for reason in ("owner", "absent")]
    assert titles[0] != titles[1]
    assert [item["title"] for item in found["served"]] == titles
    assert found["now"]["title"] == titles[0]


@pytest.mark.parametrize("provider", ["claude", "openai"])
def test_a_served_subscription_the_user_gave_away_is_a_shared_one_named_by_the_address_its_entry_carries(
    tool: Tool, hub: HubFake, account: User, provider: str
) -> None:
    """The user held it at the use and holds another one of the same program now, which stays the user's own: `own`
    false with the label and no owner, as every shared one, and as title the address the hub returns with the entry, or
    why there is none; "no longer in your list" only for an entry of an older hub that carries neither."""
    acme = team(tool, "Acme")
    if provider == "openai":
        kept = second(hub, account, PROGRAM_LOGINS["decodable"][0])
    else:
        kept = add(hub, account.id, sealed(hub, account, body(name="Team")), reading(40.0))
    session = add_session(hub, new_task(tool, default_wg(hub, account)))
    org = sessions_of(hub).rows[session]["org_id"]
    given, unstored, broken, silent, colleagues, outside = gone = [uuid7() for _ in range(6)]
    entries = [_served(record, account.id, 0.1, provider=provider) for record in (*gone, kept)]
    entries[0]["address"] = _sealed_for(tool, acme, given, "given@example.com")
    # the reason by the present holder: the session's organization, a member of it, somebody outside
    entries[1]["address"] = {"sealed": None, "missing": "admins"}
    entries[4]["address"] = {"sealed": None, "missing": "owner"}
    entries[5]["address"] = {"sealed": None, "missing": "outside"}
    entries[2]["address"] = _sealed_for(tool, acme, uuid7(), "given@example.com")  # sealed for another record
    sessions_of(hub).served[session] = _block("subscription", _now(entries[0]), *entries)
    code, shown = tool.run("session", "show", "--session", session)
    assert code == 0, shown
    found = shown["subscriptions"]
    *away, mine = found["served"]
    assert [item["title"] for item in away] == [
        "given@example.com",
        # an admin's step names the organization that holds it now, never the user who held it at the use
        subaddresses.missing("admins", unstored, org=org)["title"],
        subaddresses.missing("unopened", broken)["title"],
        subaddresses.missing("gone", silent)["title"],
        subaddresses.missing("owner", colleagues)["title"],
        subaddresses.missing("outside", outside)["title"],
    ]
    assert account.id not in json.dumps([item["title"] for item in away])
    for item, record in zip((found["now"], *away), (given, *gone), strict=True):
        assert (item["own"], item["name"], item["label"]) == (False, None, f"shared-{record[-8:]}")
        assert (item["subscription_id"], item["provider"]) == (record, provider)
        assert "owner_id" not in item
        assert "email_text" not in item
    assert found["now"]["title"] == "given@example.com"
    assert "sealed" not in found["served"][0]
    assert (mine["own"], mine["owner_id"], "label" in mine) == (True, account.id, False)


def _both_views(tool: Tool, hub: HubFake, account: User, make: Callable[[str], Json]) -> tuple[str, list[Json]]:
    """The organization of a new session that the entry `make(organization)` served, and the entry as `session show`
    (in use now, and served) and `task usage` (the same) show it."""
    task = new_task(tool, default_wg(hub, account))
    session = add_session(hub, task)
    org = str(sessions_of(hub).rows[session]["org_id"])
    entry = make(org)
    block = _block("subscription", _now(entry), entry)
    sessions_of(hub).served[session] = block
    consumption(hub).answers[task] = {**empty(task), "sessions": [_session_row(session, block)]}
    code, shown = tool.run("session", "show", "--session", session)
    assert code == 0, shown
    code, usage = tool.run("task", "usage", "--task", task)
    assert code == 0, usage
    found = [shown["subscriptions"], usage["sessions"][0]["subscriptions"]]
    return org, [item for view in found for item in (view["now"], *view["served"])]


@pytest.mark.parametrize("case", [("admins", False), ("admins", True), ("admins_login", False), ("admins_login", True)])
@pytest.mark.parametrize("provider", ["claude", "openai"])
def test_a_served_subscription_the_sessions_organization_holds_names_the_step_of_its_admins(
    tool: Tool, hub: HubFake, account: User, provider: str, case: tuple[str, bool]
) -> None:
    """The hub names these reasons only for a record the session's organization holds now, whoever held it at the use
    (`owner_id`; the second value of `case`: somebody else did): the command in the title names the session's
    organization, never the holder at the use."""
    record, former = uuid7(), uuid7()
    reason, moved = case

    def entry(org: str) -> Json:
        served = _served(record, former if moved else org, 0.5, provider=provider)
        return {**served, "address": {"sealed": None, "missing": reason}}

    org, items = _both_views(tool, hub, account, entry)
    assert len(items) == 4
    for item in items:
        assert (item["own"], item["provider"], item["label"]) == (False, provider, f"shared-{record[-8:]}")
        assert "owner_id" not in item
        assert item["title"] == subaddresses.missing(reason, record, org=org)["title"]
        assert f"--org {org}`" in item["title"]
        assert former not in json.dumps(item)


@pytest.mark.parametrize("held", ["person", "organization"])
@pytest.mark.parametrize("provider", ["claude", "openai"])
def test_a_served_address_that_does_not_open_never_names_a_person_as_the_organization(
    tool: Tool, hub: HubFake, account: User, provider: str, held: str
) -> None:
    """Review 1 of #3606: `--org` with the ID of the person who held it is no command and shows an owner the tool hides;
    the organization stands there only when it held the subscription itself."""
    record, person = uuid7(), uuid7()

    def entry(org: str) -> Json:
        served = _served(record, person if held == "person" else org, 0.5, provider=provider)
        return {**served, "address": _sealed_for(tool, org, uuid7(), "seat@example.com")}  # for another record

    org, items = _both_views(tool, hub, account, entry)
    named = None if held == "person" else org
    assert len(items) == 4
    for item in items:
        assert item["title"] == subaddresses.missing("unopened", record, org=named)["title"]
        assert ("--org <org_id>`" in item["title"]) == (held == "person")
        assert person not in json.dumps(item)
        assert "owner_id" not in item


@pytest.mark.parametrize("address", ["none", "stored", "missing"])
@pytest.mark.parametrize("provider", ["claude", "openai"])
def test_a_served_login_the_hub_marks_for_a_form_without_an_id_stays_the_own_one(
    tool: Tool, hub: HubFake, account: User, provider: str, address: str
) -> None:
    """`primary` is true only for the record a form without an ID means, and only while the owner at the use holds it,
    so it is the user's own one although the list does not hold it; its title is the address its entry carries, and
    without one that the list does not hold it."""
    record = uuid7()

    def entry(org: str) -> Json:
        served = _served(record, account.id, 0.5, primary=True, provider=provider)
        carried = {
            "none": {},
            "stored": {"address": _sealed_for(tool, org, record, "mine@example.com")},
            "missing": {"address": {"sealed": None, "missing": "owner"}},
        }
        return {**served, **carried[address]}

    titles = {
        "none": subaddresses.missing("gone", record)["title"],
        "stored": "mine@example.com",
        "missing": subaddresses.missing("owner", record)["title"],
    }
    _org, items = _both_views(tool, hub, account, entry)
    assert len(items) == 4
    for item in items:
        assert (item["own"], item["owner_id"], "label" in item) == (True, account.id, False)
        assert item["title"] == titles[address]


@pytest.mark.parametrize("workspace", [True, False])
@pytest.mark.parametrize("provider", ["claude", "openai"])
def test_usage_names_a_subscription_the_user_gave_away_as_the_shared_one_it_is_now(
    tool: Tool, hub: HubFake, account: User, provider: str, workspace: bool
) -> None:
    """The hub names the owner at the use, here the user, and says `own` false: the subscription is named by its row
    among the shared ones; one that is not shared with the user has no row."""
    acme, record = team(tool, "Acme"), uuid7()
    address = _sealed_for(tool, acme, record, "given@example.com")
    row = _shared_row(record, None, pool=False, org=acme, owner=acme, address=address, provider=provider)
    state_of(hub).shared = [row] if workspace else []
    entry = {**_entry(record, account.id, _person(account.id)), "own": False, "workspace": workspace}
    state_of(hub).usage = {"period": "week", "subscriptions": [{**entry, "provider": provider}]}
    code, found = tool.run("subscriptions", "usage", "--period", "week")
    assert code == 0, found
    [shown] = found["subscriptions"]
    assert (shown["own"], shown["provider"], shown["label"]) == (False, provider, f"shared-{record[-8:]}")
    # as every other shared one: by its address and label, never by an owner
    assert "owner_id" not in shown
    assert shown["title"] == ("given@example.com" if workspace else subaddresses.missing("gone", record)["title"])


def test_an_own_record_is_named_with_its_address_or_without_one(tool: Tool, hub: HubFake, account: User) -> None:
    """The owner's order of 2026-12-15: an own record names the address of its account, in the served subscriptions
    and in the line of the decision, word for word as the page (`fullName`, `emailText`). One that names none shows no
    placeholder (owner's instruction of 2026-12-16: "e-mail unknown" beside an expired login read as a lost account),
    and never the address of another of the user's records; one without a name is named by its address once; one that
    does not verify says nothing of it."""
    named = add(hub, account.id, sealed(hub, account, body(name="Team", email=None)), reading(40.0))
    unnamed = add(hub, account.id, sealed(hub, account, body()), reading(30.0))
    stranger = add(hub, account.id, sealed(hub, account, body(), author=uuid7()))
    session = add_session(hub, new_task(tool, default_wg(hub, account)))

    def show(chosen: str, *served: Json) -> Any:
        decision = _decision(_candidate(40.0, subscription_id=chosen))
        sessions_of(hub).served[session] = {**_block("subscription", None, *served), "decision": decision}
        code, found = tool.run("session", "show", "--session", session)
        assert code == 0, found
        return found["subscriptions"]

    found = show(named, _served(named, account.id, 0.5), _served(stranger, account.id, 0.5))
    # no placeholder, and not the address `team@example.com` of the user's other record `unnamed`: that it names no
    # address with its ID and the repair, its name beside it (owner order of 2026-12-23)
    missing = subaddresses.missing("none", named)["title"]
    assert found["decision"]["text"].startswith(f"Runs on {missing} (Team) \N{EN DASH} 40% free")
    assert "unknown" not in found["decision"]["text"]
    assert "team@example.com" not in found["decision"]["text"]
    first, second = found["served"]
    assert (first["name"], first["email"], first["email_text"]) == ("Team", None, None)
    # one that does not verify says nothing of its address
    assert "email" not in second
    assert "email_text" not in second
    found = show(unnamed)
    assert found["decision"]["text"].startswith("Runs on team@example.com \N{EN DASH} 40% free")
    found = show(stranger)
    chosen = found["decision"]["chosen"]
    assert (chosen["email"], chosen["email_text"]) == (None, None)


def test_email_text() -> None:
    assert subscriptions.email_text({}) is None
    assert subscriptions.email_text({"status": "unverifiable", "email": "a@example.com"}) is None
    # no address: nothing, no placeholder - also for a login that expired or needs a new login
    for status in ("logged_in", "not_logged_in", "login_needed"):
        assert subscriptions.email_text({"status": status, "email": None}) is None, status
    assert not hasattr(subscriptions, "EMAIL_UNKNOWN_TEXT")
    assert subscriptions.email_text({"status": "logged_in", "email": "a@example.com"}) == "a@example.com"
    # an expired login keeps the address of its own record
    for status in ("not_logged_in", "login_needed"):
        assert subscriptions.email_text({"status": status, "email": "a@example.com"}) == "a@example.com", status
    assert subscriptions.TITLE_DETAIL.format(title="a@example.com", detail="Team") == "a@example.com (Team)"


def _candidate(free: float | None = None, **more: Any) -> Json:
    """A subscription of a decision as the hub sends it (`session_access_candidate`)."""
    return {
        "source": "shared",
        "eligible": True,
        "reason": None,
        "free_percent": free,
        "measured_at": None if free is None else "2026-12-04T09:55:00.000Z",
        "placements": 0,
        "rank": free,
        "until": None,
        **more,
    }


def _decision(chosen: Json | None, *candidates: Json, **more: Any) -> Json:
    return {
        "seq": 2,
        "trigger": "reading",
        "decided_at": "2026-12-04T10:00:00.000Z",
        "applied": True,
        "kind": "subscription",
        "source": None if chosen is None else chosen["source"],
        "wait": None,
        "reason": None,
        "chosen": chosen,
        "most_free": chosen is not None,
        "in_flight": False,
        "candidates": list(candidates),
        **more,
    }


def test_session_show_says_why_the_session_runs_on_its_subscription(tool: Tool, hub: HubFake, account: User) -> None:
    """ADR-818 section 8: `subscriptions.decision` of `session show` - the chosen subscription named as `subscriptions
    list` names it, with the figure "net free" as `subscriptions summary` writes it, and the other candidates."""
    own = add(hub, account.id, sealed(hub, account, body(name="Team")), reading(40.0))
    task = new_task(tool, default_wg(hub, account))
    session = add_session(hub, task)
    theirs = uuid7()

    def shown(decision: Json | None) -> Any:
        sessions_of(hub).served[session] = {**_block("subscription", None), "decision": decision}
        code, found = tool.run("session", "show", "--session", session)
        assert code == 0, found
        return found["subscriptions"]["decision"]

    used_up = _candidate(0, source="file", label="max-02", eligible=False, reason="used_up",
                         until="2026-12-04T14:05:00.000Z")  # fmt: skip
    found = shown(
        _decision(
            _candidate(72.46, source="file", label="max-01", placements=1, rank=62.46),
            _candidate(40.0, subscription_id=own),
            _candidate(12.0, subscription_id=theirs),
            _candidate(),  # one the reader may not see by name
            used_up,
        )
    )
    assert (found["seq"], found["trigger"], found["decided_at"], found["applied"]) == (
        2,
        "reading",
        "2026-12-04T10:00:00.000Z",
        True,
    )
    assert (found["kind"], found["source"], found["wait"], found["reason"], found["most_free"]) == (
        "subscription",
        "file",
        None,
        None,
        True,
    )
    # the figure as `subscriptions summary` writes it, and the hub's number beside it: nothing is computed here
    chosen = found["chosen"]
    assert (chosen["label"], chosen["net_free"], chosen["net_free_percent"]) == ("max-01", "72.5%", 72.46)
    assert (chosen["placements"], chosen["rank"], chosen["own"], chosen["name"]) == (1, 62.46, False, None)
    assert "free_percent" not in chosen
    # the line is the page's, word for word (`test_session_decision_text.py` holds every branch to the page)
    assert found["text"] == "Runs on max-01 \N{EN DASH} 72.5% free, the most of the subscriptions it may use."
    mine, shared, hidden, full = found["candidates"]
    # an own record by its name, another owner's by its label, a hidden one by nothing
    assert (mine["own"], mine["name"], mine["label"], mine["net_free"]) == (True, "Team", None, "40%")
    assert (shared["own"], shared["name"], shared["label"]) == (False, None, f"shared-{theirs[-8:]}")
    assert (hidden["own"], hidden["name"], hidden["label"], hidden["net_free"]) == (False, None, None, None)
    assert (full["label"], full["eligible"], full["reason"], full["until"], full["net_free"]) == (
        "max-02",
        False,
        "used_up",
        "2026-12-04T14:05:00.000Z",
        "0%",
    )
    assert "owner_id" not in str(found)
    # a kept subscription that is not the freest any more, one without a reading, and one without a name
    kept = shown(_decision(_candidate(12.0, subscription_id=theirs), most_free=False))
    # one the reader's list does not hold: that fact with its ID (owner order of 2026-12-23), never a label as a name
    gone = subaddresses.missing("gone", theirs)["title"]
    assert kept["text"] == (
        f"Runs on {gone} \N{EN DASH} 12% free. It keeps the subscription it runs on while that stays usable."
    )
    unread = shown(_decision(_candidate(subscription_id=own), most_free=False))
    # an own record by its address with its name in brackets, as the page (`fullName`)
    assert unread["text"] == "Runs on team@example.com (Team) \N{EN DASH} its quota has not been read yet."
    assert (unread["chosen"]["email"], unread["chosen"]["email_text"]) == ("team@example.com", "team@example.com")
    unnamed = shown(_decision(_candidate(55.0)))
    assert unnamed["text"] == (
        "Runs on a subscription of the organization \N{EN DASH} 55% free, the most of the subscriptions it may use."
    )
    # the other kinds of access, a wait and no access at all
    wait = {"until": "2026-12-04T14:05:00.000Z", "dfx_choice": True}
    texts = {
        "platform": "Runs on DFX platform access.",
        "api_key": "Runs on the owner's own API key.",
        "subscription": "Runs on the owner's own subscription.",
    }
    for kind, text in texts.items():
        assert shown(_decision(None, kind=kind))["text"] == text
    waiting = shown(_decision(None, kind=None, wait=wait, reason="model_quota_exhausted"))
    # no access: the text of the error catalog for the hub's reason, as the page says it; then the wait, with the
    # choice of DFX access when the hub offers it
    assert waiting["text"] == (
        "Every model access this session may use is used up for now. Waits for model quota until"
        " 2026-12-04T14:05:00.000Z; DFX access could serve it with your consent."
    )
    assert (waiting["chosen"], waiting["candidates"], waiting["wait"]) == (None, [], wait)
    # an order no runner carries out says so, as the page does - after the wait when there is one
    unapplied = "The device of this session does not carry out the hub's choice yet."
    assert shown(_decision(None, kind="platform", applied=False))["text"] == f"Runs on DFX platform access. {unapplied}"
    old = shown(_decision(None, kind=None, wait=wait, reason="model_quota_exhausted", applied=False))
    assert old["text"] == f"{waiting['text']} {unapplied}"
    unavailable = shown(_decision(None, kind=None, reason="model_access_unavailable"))
    assert unavailable["text"] == "No usable model access is configured for this task."
    # without a reason, or with one the error catalog does not know: the page's own sentence
    for reason in (None, "something_new"):
        assert shown(_decision(None, kind=None, reason=reason))["text"] == (
            "No model access: no subscription was eligible."
        )
    # a session the hub never decided for
    assert shown(None) is None
    broken: Any
    for broken in (
        [],
        {},
        _decision(None, seq=-1),
        _decision(None, trigger=None),
        _decision(None, decided_at=7),
        _decision(None, applied="yes"),
        _decision(None, most_free=None),
        _decision(None, in_flight="yes"),
        _decision(None, kind=7),
        _decision(None, reason=7),
        _decision(None, wait="soon"),
        _decision(None, wait={"dfx_choice": True}),
        _decision(None, candidates="none"),
        {**_decision(None), "chosen": "max-01"},
        _decision(None, "x"),  # type: ignore[arg-type]
        *(_decision(None, {**_candidate(1.0), name: value}) for name, value in MALFORMED_CANDIDATE),
    ):
        sessions_of(hub).served[session] = {**_block("subscription", None), "decision": broken}
        assert tool.run("session", "show", "--session", session)[1]["reason"] == "response_invalid", broken


def test_session_show_names_the_provider_of_every_subscription_of_a_decision(
    tool: Tool, hub: HubFake, account: User
) -> None:
    """ADR-1882 as amended on 2026-12-27: each names its provider as the hub does, also one without a name; null where
    the hub names none (an older one, a record that is gone), never a guess."""
    session = add_session(hub, new_task(tool, default_wg(hub, account)))
    decision = _decision(
        _candidate(72.0, subscription_id=uuid7(), provider="openai"),
        _candidate(40.0, source="file", label="max-01", provider="claude"),
        _candidate(provider="openai"),
        _candidate(12.0, subscription_id=uuid7(), provider=None),
        _candidate(source="file", label="max-02"),
    )
    sessions_of(hub).served[session] = {**_block("subscription", None), "decision": decision}
    code, found = tool.run("session", "show", "--session", session)
    assert code == 0, found
    shown = found["subscriptions"]["decision"]
    assert shown["chosen"]["provider"] == "openai"
    assert [item["provider"] for item in shown["candidates"]] == ["claude", "openai", None, None]


def test_session_show_lists_the_owners_own_subscription_as_a_candidate_without_a_name(
    tool: Tool, hub: HubFake, account: User
) -> None:
    """ADR-818 amendments 2026-12-16: a decision lists the session owner's own subscription as a candidate of source
    `own`, without a name - excluded as refused or needing a login, or eligible when it competed with the
    organization's subscriptions and lost. The tool shows it like a candidate the reader may not see by name, and the
    hub's answer of the contract fixture `subscriptions-decision-own-refused.json` is no malformed one."""
    task = new_task(tool, default_wg(hub, account))
    session = add_session(hub, task)
    fixture = CONTRACTS / "fixtures/api/session-get.response/valid/subscriptions-decision-own-refused.json"
    decision = json.loads(fixture.read_text(encoding="utf-8"))["subscriptions"]["decision"]
    sessions_of(hub).served[session] = {**_block("subscription", None), "decision": decision}
    code, found = tool.run("session", "show", "--session", session)
    assert code == 0, found
    refused = found["subscriptions"]["decision"]["candidates"][0]
    assert (refused["source"], refused["eligible"], refused["reason"]) == ("own", False, "token")
    assert (refused["own"], refused["name"], refused["label"], refused["net_free"]) == (False, None, None, None)
    # eligible, with its figure, when it competed and lost
    competed = _candidate(32.5, source="own")
    sessions_of(hub).served[session] = {
        **_block("subscription", None),
        "decision": _decision(_candidate(36.0, source="file", label="max-01"), competed),
    }
    code, found = tool.run("session", "show", "--session", session)
    assert code == 0, found
    [shown] = found["subscriptions"]["decision"]["candidates"]
    assert (shown["source"], shown["eligible"], shown["name"], shown["label"], shown["net_free"]) == (
        "own",
        True,
        None,
        None,
        "32.5%",
    )


def test_session_show_says_why_a_session_waits_and_when_starts_in_flight_decided(
    tool: Tool, hub: HubFake, account: User
) -> None:
    """ADR-818 sections 4 and 8, with the shapes the hub sends (`agent_hub.models.explain`, `test_explain.py`). A
    session that waits on a subscription does not run on it: the chosen one is not eligible and carries its reason,
    the order has a wait and `most_free` is false - the line says why it waits. When the starts in flight decided
    (`in_flight`: 75 % free chosen, 80 % free with one placement ranked behind it), the line says so and does not
    call the chosen one the freest."""
    session = add_session(hub, new_task(tool, default_wg(hub, account)))

    def text(decision: Json) -> str:
        sessions_of(hub).served[session] = {**_block("subscription", None), "decision": decision}
        code, found = tool.run("session", "show", "--session", session)
        assert code == 0, found
        shown = found["subscriptions"]["decision"]
        assert (shown["most_free"], shown["in_flight"]) == (decision["most_free"], decision["in_flight"])
        return str(shown["text"])

    wait = {"until": "2026-12-04T14:05:00.000Z", "dfx_choice": False}
    until = " Waits for model quota until 2026-12-04T14:05:00.000Z."
    used_up = _candidate(0, source="file", label="max-02", eligible=False, reason="used_up", until=wait["until"])
    plain = text(_decision(used_up, wait=wait, most_free=False))
    assert plain == f"The subscription it waits on, max-02, is used up.{until}"
    assert "Runs on" not in plain
    refusing = {**used_up, "reason": "refuses_model", "free_percent": 40.0, "rank": 40.0}
    assert text(_decision(refusing, wait=wait, most_free=False)) == (
        f"The subscription it waits on, max-02, does not cover its model right now.{until}"
    )
    assert text(_decision({**used_up, "reason": "blocked"}, wait=wait, most_free=False)) == (
        f"The subscription it waits on, max-02, cannot be used right now.{until}"
    )
    behind = _candidate(80.0, subscription_id=uuid7(), placements=1, rank=70.0)
    flight = text(_decision(_candidate(75.0, source="file", label="max-01"), behind, in_flight=True))
    assert flight == (
        "Runs on max-01 \N{EN DASH} 75% free. Another subscription it may use had more free quota; the sessions"
        " started on that one since its reading were counted against it."
    )
    assert "the most" not in flight


MALFORMED_CANDIDATE: tuple[tuple[str, object], ...] = (
    ("source", "pool"),
    ("provider", 7),
    ("subscription_id", 7),
    ("label", 7),
    ("reason", 7),
    ("measured_at", 7),
    ("until", 7),
    ("eligible", "yes"),
    ("free_percent", "half"),
    ("free_percent", True),
    ("rank", "first"),
    ("placements", -1),
)
"""One malformed field each of a subscription of a decision."""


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
    # only subscriptions of other people, each with its address as the hub names it: no own record is opened
    state_of(hub).raw_list = {"subscriptions": "broken"}  # `subscriptions list` would fail on it
    foreign = {**_served(uuid7(), uuid7(), 1.0), "address": {"sealed": None, "missing": "owner"}}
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
    # a task the user reads with the link of its page (`agent_platform.weblinks`), the others without
    links = [row["url"] for row in mine["by_session"]]
    assert links == [f"{hub.origin}/o/{ORG}/t/{task}", None, None]
    # a person without a list of sessions: null, and the answer says how to get it (ADR-103 section 8)
    assert (mine["by_session_truncated"], theirs["by_session"]) == (True, None)
    assert "--subscription" in found["by_session"]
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


def test_usage_of_one_subscription_also_from_an_older_hub(tool: Tool, hub: HubFake, account: User) -> None:
    """ADR-103 section 8: `--subscription` asks the hub for that one; a hub that does not know the parameter is asked
    once more without it, and the entry is taken from its full answer."""
    own = add(hub, account.id, sealed(hub, account, body(name="Team")), reading(40.0))
    other, session = uuid7(), uuid7()
    entries = [_entry(own, account.id, _person(account.id, _use(session, None, None)))]
    state_of(hub).usage = {"period": "week", "subscriptions": entries, "people": [{"user_id": account.id}]}
    argv = ("subscriptions", "usage", "--period", "week", "--subscription", own)
    code, found = tool.run(*argv)
    assert code == 0, found
    assert state_of(hub).usage_queries == [{"period": "week", "subscription": own}]
    assert [row["session_id"] for row in found["subscriptions"][0]["people"][0]["by_session"]] == [session]
    assert ("by_session" in found, len(found["people"])) == (False, 1)
    # an older hub: every subscription in its answer, whose people count all of them
    every = [*entries, _entry(other, account.id, _person(account.id))]
    state_of(hub).usage = {"period": "week", "subscriptions": every, "people": [{"user_id": account.id}]}
    state_of(hub).usage_queries.clear()
    state_of(hub).usage_knows_subscription = False
    code, older = tool.run(*argv)
    assert code == 0, older
    assert state_of(hub).usage_queries == [{"period": "week", "subscription": own}, {"period": "week"}]
    assert [entry["subscription_id"] for entry in older["subscriptions"]] == [own]
    assert older["subscriptions"] == found["subscriptions"]
    assert (older["people"], older["people_total"]) == ([], None)
    assert tool.run("subscriptions", "usage", "--subscription", "nope")[1]["error"] == "invalid_argument"


PROGRAM_LOGINS: dict[str, tuple[Json, str | None]] = {
    "undecodable": ({"token": "pasted-token", "email": "seat@example.com"}, "token_unreadable"),
    "decodable": ({"token": _jwt({"email": "seat@example.com"}), "email": "former@example.com"}, None),
    "logged_out": ({"relogin": "logged_out", "email": "seat@example.com"}, None),
}
"""The user's own login of the second program by case, and the reason its answers name for a stored address."""


def _own_program(hub: HubFake, account: User, case: str, form: str) -> tuple[str, str | None]:
    """The user holds the login `case` of the second program at a hub of `form`: its ID, and the reason of
    `PROGRAM_LOGINS`."""
    state_of(hub).older = form == "older-hub"
    login, reason = PROGRAM_LOGINS[case]
    return second(hub, account, login), reason


@pytest.mark.parametrize("form", FORMS)
@pytest.mark.parametrize("case", PROGRAM_LOGINS)
def test_usage_names_the_reason_of_a_stored_address(
    tool: Tool, hub: HubFake, account: User, case: str, form: str
) -> None:
    """Review 1 of #3011: the answer of `subscriptions usage` itself carries `address_fallback`, for no other row."""
    program, reason = _own_program(hub, account, case, form)
    own = add(hub, account.id, sealed(hub, account, body(name="Team")), reading(40.0))
    entries = [_entry(record, account.id, _person(account.id)) for record in (program, own)]
    state_of(hub).usage = {"period": "week", "subscriptions": entries}
    code, found = tool.run("subscriptions", "usage", "--period", "week")
    assert code == 0, found
    login, other = found["subscriptions"]
    assert (login["title"], login.get("address_fallback")) == ("seat@example.com", reason)
    assert ("address_fallback" in login) == (reason is not None)
    assert (other["title"], "address_fallback" in other) == ("team@example.com", False)
    assert "pasted-token" not in json.dumps(found)


@pytest.mark.parametrize("form", FORMS)
@pytest.mark.parametrize("case", PROGRAM_LOGINS)
def test_the_decision_names_the_reason_of_a_stored_address(
    tool: Tool, hub: HubFake, account: User, case: str, form: str
) -> None:
    """Review 1 of #3011: the chosen subscription, the candidates and the line of the decision of `session show` name
    the reason as `now` and `served` of the same answer do."""
    program, reason = _own_program(hub, account, case, form)
    own = add(hub, account.id, sealed(hub, account, body()), reading(40.0))
    session = add_session(hub, new_task(tool, default_wg(hub, account)))
    served = _served(program, account.id, 1.0)

    def shown(decision: Json) -> Any:
        sessions_of(hub).served[session] = {**_block("subscription", _now(served), served), "decision": decision}
        code, found = tool.run("session", "show", "--session", session)
        assert code == 0, found
        assert "pasted-token" not in json.dumps(found)
        return found["subscriptions"]

    found = shown(_decision(_candidate(40.0, subscription_id=program), _candidate(12.0, subscription_id=own)))
    decision = found["decision"]
    for row in (found["now"], found["served"][0], decision["chosen"]):
        assert (row["title"], row.get("address_fallback")) == ("seat@example.com", reason)
        assert ("address_fallback" in row) == (reason is not None)
    [other] = decision["candidates"]
    assert (other["title"], "address_fallback" in other) == ("team@example.com", False)
    name = "seat@example.com" + ("" if reason is None else " [address_fallback: token_unreadable]")
    assert decision["text"] == f"Runs on {name} \N{EN DASH} 40% free, the most of the subscriptions it may use."
    # as a candidate that was not chosen; the line names the other one and no reason
    decision = shown(_decision(_candidate(40.0, subscription_id=own), _candidate(12.0, subscription_id=program)))[
        "decision"
    ]
    [candidate] = decision["candidates"]
    assert (candidate["title"], candidate.get("address_fallback")) == ("seat@example.com", reason)
    assert "address_fallback" not in decision["text"]
    # a session that waits on it, by the sentence of the wait
    waited = _candidate(0, subscription_id=program, eligible=False, reason="used_up")
    wait = {"until": "2026-12-04T14:05:00.000Z", "dfx_choice": False}
    text = shown(_decision(waited, wait=wait, most_free=False))["decision"]["text"]
    assert text.startswith(f"The subscription it waits on, {name}, is used up.")


def test_session_show_names_a_further_subscription_of_another_owner_by_its_label(
    tool: Tool, hub: HubFake, account: User
) -> None:
    """ADR-703: another owner's further subscription that served a session is named by its label as `subscriptions
    list` names the shared ones, never by its owner (no `owner_id`), also one the list does not hold (no longer shared);
    the one the hub marks `primary` for older clients is no exception; the list is not read for them."""
    task = new_task(tool, default_wg(hub, account))
    session = add_session(hub, task)
    pooled, owner = uuid7(), uuid7()
    state_of(hub).raw_list = {"subscriptions": "broken"}  # `subscriptions list` would fail on it
    unstored = {"sealed": None, "missing": "owner"}
    shared = {**_served(pooled, owner, 0.5), "address": unstored}
    marked = {**_served(uuid7(), owner, 0.5, primary=True), "address": unstored}
    sessions_of(hub).served[session] = _block("subscription", _now(shared), shared, marked)
    code, shown = tool.run("session", "show", "--session", session)
    assert code == 0, shown
    found = shown["subscriptions"]
    label = f"shared-{pooled[-8:]}"
    # its title: the address the hub returns with the entry, here none - that fact with its ID and who stores it
    # (owner order of 2026-12-23), never the owner's name
    title = subaddresses.missing("owner", pooled)
    assert found["now"] == {
        "subscription_id": pooled,
        "provider": "claude",
        "own": False,
        "name": None,
        "label": label,
        **title,
    }
    first, second = found["served"]
    assert (first["label"], "owner_id" in first, first["title"]) == (label, False, title["title"])
    assert (second["label"], second["address_missing"]) == (f"shared-{marked['subscription_id'][-8:]}", "owner")
    assert not {"owner_id", "primary"} & set(second)
