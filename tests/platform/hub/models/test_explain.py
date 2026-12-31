"""U-HUB-models (KONZEPT E-73, ADR-818 section 8): why a session runs on its subscription. `GET /v1/sessions/{session}`
carries the hub's newest decision in `subscriptions.decision` - the ordered access, the chosen subscription with the
figure the decision was made with (the figure "net free" of "My subscriptions"), the placements counted and its rank,
the trigger and the time, and every other candidate with its figure or the reason it was excluded. A reader sees a
subscription by name only where the pages show it; any other one is listed without a name. Through the real route,
the contract check of the test client and a real PostgreSQL."""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.models import access, explain
from agent_hub.models.access import SHARED
from agent_hub.orgs.logs import platform_state
from agent_hub.scheduler import settings
from agent_hub.subscription_kinds import BY_KIND
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import LATER, T0, _decide, _further, _session, _settings
from tests.platform.hub.models.test_quotas import _grant_operator_subscriptions
from tests.platform.hub.orgs.support import Actor
from tests.platform.kind_cases import each_kind

AT = T0 + timedelta(minutes=1)


@pytest.fixture(autouse=True)
def bound(keys: Keys) -> Iterator[None]:
    settings.bind(keys.hub.config)
    yield
    settings.unbind()


def _get(actor: Actor, session: str) -> Any:
    response = actor.browser.get(f"/v1/sessions/{session}")
    assert response.status_code == 200, response.text
    return response.json()["subscriptions"]


def _figure(actor: Actor, key: str) -> float:
    """The figure "net free" of a subscription as `GET /v1/me/subscriptions/summary` shows it to `actor`."""
    response = actor.browser.get("/v1/me/subscriptions/summary")
    assert response.status_code == 200, response.text
    [found] = [item for item in response.json()["general"]["subscriptions"] if item["key"] == key]
    return float(found["figure"]["free_percent"])


def _as(keys: Keys, session: str, reader: str) -> Any:
    """The decision as `reader` may see it (`explain.decision`), with the verified platform state."""
    hub = keys.hub
    with hub.pool.connection() as connection:
        platform = platform_state(connection, hub.config.platform_root_key)
        return explain.decision(connection, UUID(session), UUID(keys.org), UUID(reader), platform)


def _shared(record: str | None, free: float | None, **more: Any) -> dict[str, Any]:
    named = {} if record is None else {"subscription_id": record}
    return {
        "source": "shared",
        "provider": "claude",
        **named,
        "eligible": True,
        "reason": None,
        "free_percent": None if free is None else pytest.approx(free),
        "measured_at": None if free is None else format_time(T0),
        "placements": 0,
        "rank": None if free is None else pytest.approx(free),
        "until": None,
        **more,
    }


def test_a_session_says_why_it_runs_on_its_subscription(keys: Keys) -> None:
    scene = keys.bill.scene
    writer, reader = scene.writer, scene.reader
    low, high = _further(keys, writer.id, 60), _further(keys, writer.id, 10)
    never = _further(keys, writer.id)
    session = _session(keys)
    # a session the hub never decided for (one of a hub before ADR-818) has no decision, and the rest is as before
    undecided = _get(writer, session)
    assert undecided["decision"] is None
    assert undecided["served"] == []
    assert _decide(keys, session, AT, applied=True) is not None
    found = _get(writer, session)["decision"]
    assert found == {
        "seq": 1,
        "trigger": "start",
        "decided_at": format_time(AT),
        "applied": True,
        "kind": "subscription",
        "source": "shared",
        "wait": None,
        "reason": None,
        "chosen": _shared(high, 90.0),
        "most_free": True,
        "in_flight": False,  # it had the highest figure as well
        # the others in the order of the choice: by rank, then the one without a figure
        "candidates": [_shared(low, 40.0), _shared(never, None)],
    }
    # the figure of the decision is the figure "net free" people see on "My subscriptions", not a second one
    assert found["chosen"]["free_percent"] == pytest.approx(_figure(writer, high))
    assert found["candidates"][0]["free_percent"] == pytest.approx(_figure(writer, low))
    # another member of the organization reads the same: the list of "My subscriptions" shows them these records
    assert _get(reader, session)["decision"] == found
    # somebody the pages show none of them sees how many there were and why the chosen one won, without a name
    hidden = _as(keys, session, scene.stranger.id)
    assert hidden["chosen"] == _shared(None, 90.0)
    assert hidden["candidates"] == [_shared(None, 40.0), _shared(None, None)]
    assert "subscription_id" not in str(hidden)
    assert writer.id not in str(found)  # never an owner


def test_a_second_placement_counts_and_a_runner_that_does_not_obey_is_named(keys: Keys) -> None:
    writer = keys.bill.scene.writer
    first, second = _further(keys, writer.id, 20), _further(keys, writer.id, 25)  # 80 and 75 free
    placed = _session(keys)
    assert _decide(keys, placed, AT, applied=True) is not None
    session = _session(keys)
    assert _decide(keys, session, AT + timedelta(seconds=1), applied=False) is not None
    found = _get(writer, session)["decision"]
    # the first one carries a session, and the figures shown stay the true quota
    assert (found["applied"], found["chosen"]) == (False, _shared(second, 75.0))
    assert found["candidates"] == [_shared(first, 80.0, placements=1, rank=40.0)]
    assert found["in_flight"] is True  # the sessions on the freer subscription put it behind the chosen one
    assert found["most_free"] is False  # so nobody claims that the chosen one had the most
    # a freer subscription is released, and the runner of the second session starts to obey: the hub decides again,
    # the session keeps the subscription it runs on (it is moved only when its access must change, no running work is
    # interrupted) and the order is recorded because it counts as a placement now. The hub says that the kept one is
    # not the one with the highest figure, so no client has to compare the figures
    freer = _further(keys, writer.id, 5)
    assert _decide(keys, session, AT + timedelta(seconds=2), applied=True, again=True, trigger="runner") is not None
    kept = _get(writer, session)["decision"]
    assert (kept["seq"], kept["trigger"], kept["applied"]) == (2, "runner", True)
    assert (kept["chosen"]["subscription_id"], kept["most_free"]) == (second, False)
    assert kept["in_flight"] is False
    assert [item["subscription_id"] for item in kept["candidates"]] == [freer, first]


def test_candidates_of_one_rank_are_explained_in_the_order_of_the_choice(keys: Keys) -> None:
    """Two candidates of the same rank, 80 % with a session and 40 % without: the choice takes the one without a
    session - at an equal rank the fewer placements decide, then the key (`access.order_key`). The explanation orders
    the logged candidates with the same function: the chosen one is first and the hub says that the sessions counted
    decided it."""
    writer = keys.bill.scene.writer
    low, high = sorted([_further(keys, writer.id, 20), _further(keys, writer.id, 20)])
    session = _session(keys)
    assert _decide(keys, session, AT, applied=True) is not None
    for seq, (placed, free) in enumerate(((high, low), (low, high)), start=2):
        found = [access.Candidate(placed, SHARED, None, 80.0, T0, 1), access.Candidate(free, SHARED, None, 40.0, T0)]
        assert [item.rank for item in found] == [40.0, 40.0]
        chosen = access.choose(found)
        assert chosen is not None
        assert chosen.key == free  # the tie goes by the placements first, whatever the key
        keys.execute(
            "INSERT INTO hub.access_decision (id, session_id, seq, org_id, device_id, trigger, kind, source, chosen,"
            " wait, reason, candidates, applied, decided_at) VALUES (%s, %s, %s, %s, %s, 'timer', 'subscription',"
            " 'shared', %s, NULL, NULL, %s::jsonb, true, %s)",
            uuid7(),
            session,
            seq,
            keys.org,
            keys.device.id,
            chosen.key,
            json.dumps(access.log_of(found, chosen.key, SHARED, False)),
            AT,
        )
        shown = _get(writer, session)["decision"]
        assert (shown["seq"], shown["chosen"]["subscription_id"], shown["most_free"]) == (seq, free, False)
        assert [item["subscription_id"] for item in shown["candidates"]] == [placed]
        # the session on the freer one put it behind the chosen one
        assert shown["in_flight"] is True


def test_what_decided_is_read_as_the_decision_kept_it_and_never_derived(keys: Keys) -> None:
    """KONZEPT E-101: the request for a session reads what put the chosen subscription first from the log of the
    decision and derives nothing. A decision logged before the hub kept it - the chosen one with 70 % free first
    against one with 80 % free and a placement of the same rank - names neither `most_free` nor `in_flight`, whatever
    its figures would give; the same candidates with the kept value say exactly that value, also one the figures would
    not give."""
    writer = keys.bill.scene.writer
    chosen, freer = sorted([_further(keys, writer.id, 30), _further(keys, writer.id, 20)])
    session = _session(keys)
    assert _decide(keys, session, AT, applied=True) is not None
    old = [
        {
            "key": chosen,
            "source": "shared",
            "eligible": True,
            "reason": None,
            "free": 70.0,
            "measured_at": format_time(T0),
            "placements": 0,
            "rank": 70.0,
            "until": None,
        },
        {
            "key": freer,
            "source": "shared",
            "eligible": True,
            "reason": None,
            "free": 80.0,
            "measured_at": format_time(T0),
            "placements": 1,
            "rank": 70.0,
            "until": None,
        },
    ]
    logged = (
        "INSERT INTO hub.access_decision (id, session_id, seq, org_id, device_id, trigger, kind, source, chosen,"
        " wait, reason, candidates, applied, decided_at) VALUES (%s, %s, %s, %s, %s, 'timer', 'subscription',"
        " 'shared', %s, NULL, NULL, %s::jsonb, true, %s)"
    )
    keys.execute(logged, uuid7(), session, 2, keys.org, keys.device.id, chosen, json.dumps(old), AT)
    shown = _get(writer, session)["decision"]
    assert (shown["seq"], shown["chosen"]["subscription_id"], shown["chosen"]["rank"]) == (2, chosen, 70.0)
    assert (shown["most_free"], shown["in_flight"]) == (False, False)
    assert [(item["subscription_id"], item["rank"]) for item in shown["candidates"]] == [(freer, 70.0)]
    kept = {access.BY_SESSIONS: (False, True), access.BY_FREE: (True, False)}
    for seq, (factor, said) in enumerate(kept.items(), start=3):
        entries = [{**old[0], access.DECIDED: factor}, old[1]]
        keys.execute(logged, uuid7(), session, seq, keys.org, keys.device.id, chosen, json.dumps(entries), AT)
        shown = _get(writer, session)["decision"]
        assert (shown["seq"], shown["most_free"], shown["in_flight"]) == (seq, *said)
        assert access.DECIDED not in shown["chosen"]  # the kept value is no field of a candidate


def test_the_decision_says_what_put_the_chosen_subscription_first() -> None:
    """`access.decided_by`, said when the decision is made: the free quota, or the counted sessions when another
    eligible candidate had no less free quota and more sessions; nothing for an order that waits or names no
    subscription of the organization, for a chosen one that is excluded or has no figure, and for a session that keeps
    its subscription while another one ranks before it. `access.log_of` keeps it with the chosen candidate alone."""
    chosen = access.Candidate("a", SHARED, None, 70.0, T0)
    lower = access.Candidate("b", SHARED, None, 40.0, T0)
    busier = access.Candidate("c", SHARED, None, 80.0, T0, 1)
    higher = access.Candidate("d", SHARED, None, 90.0, T0)
    used = access.Candidate("e", SHARED, "used_up", 95.0, T0, 3)
    unread = access.Candidate("f", SHARED, None)
    assert access.decided_by([chosen, lower, used], "a", SHARED, False) == access.BY_FREE
    assert access.decided_by([chosen, lower, busier], "a", SHARED, False) == access.BY_SESSIONS
    assert access.decided_by([chosen, higher], "a", SHARED, False) is None  # kept while another ranks before it
    assert access.decided_by([chosen, lower], "a", SHARED, True) is None  # it waits
    assert access.decided_by([chosen, lower], "a", access.OWN, False) is None
    assert access.decided_by([chosen, lower], None, None, False) is None
    assert access.decided_by([used, lower], "e", SHARED, False) is None
    assert access.decided_by([unread], "f", SHARED, False) is None
    assert access.decided_by([lower], "a", SHARED, False) is None  # the log does not list it
    listed = access.log_of([lower, chosen, busier], "a", SHARED, False)
    assert [item.get(access.DECIDED) for item in listed] == [None, access.BY_SESSIONS, None]
    assert all(access.DECIDED not in item for item in access.log_of([chosen, higher], "a", SHARED, False))


def test_a_former_decision_on_a_token_file_names_it_for_the_members_of_a_granted_organization(keys: Keys) -> None:
    """A decision logged while the token files were subscriptions (before 2026-12-27) stays as it was made: its labels
    are named for the members of a granted organization, for nobody else."""
    scene = keys.bill.scene
    writer = scene.writer
    keys.bill.platform(keys.device)
    _grant_operator_subscriptions(keys)

    def logged(label: str, free: float | None, reason: str | None = None, until: str | None = None) -> dict[str, Any]:
        return {
            "key": f"operator:{label}",
            "source": "file",
            "eligible": reason is None,
            "reason": reason,
            "free": free,
            "measured_at": format_time(T0),
            "placements": 0,
            "rank": free,
            "until": until,
        }

    entries = [
        logged("max-01", 70.0),
        logged("max-02", 95.0, "blocked"),
        logged("max-03", 0.0, "used_up", format_time(LATER)),
    ]
    session = _session(keys)
    keys.execute(
        "INSERT INTO hub.access_decision (id, session_id, seq, org_id, device_id, trigger, kind, source, chosen,"
        " wait, reason, candidates, applied, decided_at) VALUES (%s, %s, 1, %s, %s, 'start', 'subscription', 'file',"
        " 'operator:max-01', NULL, NULL, %s::jsonb, true, %s)",
        uuid7(),
        session,
        keys.org,
        keys.device.id,
        json.dumps(entries),
        AT,
    )
    found = _get(writer, session)["decision"]
    assert (found["kind"], found["source"]) == ("subscription", "file")
    chosen = found["chosen"]
    assert (chosen["label"], chosen["eligible"], chosen["free_percent"]) == ("max-01", True, pytest.approx(70.0))
    assert "subscription_id" not in chosen
    # a token file is the first program's, whoever reads
    assert {item["provider"] for item in (chosen, *found["candidates"])} == {"claude"}
    # the excluded ones follow the eligible ones, each with its reason; a used-up one with its release
    excluded = {item["label"]: (item["eligible"], item["reason"], item["until"]) for item in found["candidates"]}
    assert excluded == {"max-02": (False, "blocked", None), "max-03": (False, "used_up", format_time(LATER))}
    # a reader outside the organization gets the figures without the labels
    hidden = _as(keys, session, scene.stranger.id)
    assert "label" not in hidden["chosen"]
    assert all("label" not in item for item in hidden["candidates"])
    assert [item["reason"] for item in hidden["candidates"]] == [item["reason"] for item in found["candidates"]]
    assert hidden["chosen"]["free_percent"] == chosen["free_percent"]


def test_a_session_without_an_access_names_the_reason(keys: Keys) -> None:
    writer = keys.bill.scene.writer
    _settings(keys, "subscription")  # the own subscription and the organization's: there is none
    session = _session(keys)
    _decide(keys, session, AT, applied=True)
    found = _get(writer, session)["decision"]
    assert (found["kind"], found["source"], found["chosen"], found["candidates"]) == (None, None, None, [])
    assert found["reason"] == "model_access_unavailable"
    assert (found["wait"], found["most_free"]) == (None, False)


def test_a_session_that_waits_on_a_used_up_subscription_does_not_run_on_the_most_free_one(keys: Keys) -> None:
    """A session that finds every subscription used up waits on the one with the earliest release. That one has a
    figure and no eligible candidate ranks before it - there is none -, but the session does not run on it: the hub
    never says it had the most free quota."""
    writer = keys.bill.scene.writer
    _settings(keys, "subscription")
    used = _further(keys, writer.id, 100)
    session = _session(keys)
    assert _decide(keys, session, AT, applied=True) is not None
    found = _get(writer, session)["decision"]
    assert (found["kind"], found["source"]) == ("subscription", "shared")
    assert found["wait"] == {"until": format_time(LATER), "dfx_choice": False}
    chosen = found["chosen"]
    assert (chosen["subscription_id"], chosen["eligible"], chosen["reason"]) == (used, False, "used_up")
    assert (chosen["free_percent"], chosen["until"]) == (pytest.approx(0.0), format_time(LATER))
    assert found["candidates"] == []
    assert found["most_free"] is False
    assert found["in_flight"] is False
    # the decision kept nothing that would say so: each of the two alone is enough, a chosen one that was not eligible
    # and an order with a wait (`test_the_decision_says_what_put_the_chosen_subscription_first`)
    [kept] = keys.rows("SELECT candidates FROM hub.access_decision WHERE session_id = %s AND seq = 1", session)
    assert [access.DECIDED in item for item in kept[0]] == [False]


def test_every_candidate_names_its_provider_and_a_record_that_is_gone_none(keys: Keys) -> None:
    """ADR-1882 as amended on 2026-12-27: the provider of a record a decision looked at follows its kind, also for a
    reader who gets no name; a record that no longer exists has none (null) and no name, also while a record of
    another kind has its ID."""
    scene = keys.bill.scene
    writer = scene.writer
    chosen, gone, reused = _further(keys, writer.id, 10), uuid7(), uuid7()
    keys.execute(
        "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at, created_at,"
        " is_primary) VALUES (%s, %s, 'github', 1, 1, 'h', %s, %s, now(), now(), false)",
        reused,
        writer.id,
        bytes(40),
        bytes(64),
    )
    session = _session(keys)
    assert _decide(keys, session, AT, applied=True) is not None
    others = [
        access.Candidate(gone, SHARED, None, 40.0, T0).as_json(),
        access.Candidate(reused, SHARED, None, 35.0, T0).as_json(),
        {**access.Candidate(uuid7(), SHARED, None, 30.0, T0).as_json(), "key": str(writer.id), "source": "own"},
    ]
    keys.execute(
        "INSERT INTO hub.access_decision (id, session_id, seq, org_id, device_id, trigger, kind, source, chosen, wait,"
        " reason, candidates, applied, decided_at) SELECT %s, session_id, 2, org_id, device_id, trigger, kind, source,"
        " chosen, wait, reason, candidates || %s::jsonb, applied, decided_at FROM hub.access_decision"
        " WHERE session_id = %s",
        uuid7(),
        json.dumps(others),
        session,
    )
    for found in (_get(writer, session)["decision"], _as(keys, session, scene.stranger.id)):
        assert found["chosen"]["provider"] == "claude"
        assert [(item["source"], item["provider"]) for item in found["candidates"]] == [
            ("shared", None),
            ("shared", None),
            ("own", "claude"),
        ]
        assert all("subscription_id" not in item for item in found["candidates"])
    assert _get(writer, session)["decision"]["chosen"]["subscription_id"] == chosen


@each_kind()
@pytest.mark.parametrize("pinned", ["task", "session"])
def test_an_own_subscription_is_named_by_the_provider_of_its_program(
    keys: Keys, subscription_kind: str, pinned: str
) -> None:
    """The own login a decision refused or ranked behind the chosen one has the provider of the program the session
    is pinned to, by its own combination before the task's."""
    entry, scene = BY_KIND[subscription_kind], keys.bill.scene
    _further(keys, scene.writer.id, 10)
    session = _session(keys)
    assert _decide(keys, session, AT, applied=True) is not None
    own = {**access.Candidate(uuid7(), SHARED, None, 30.0, T0).as_json(), "key": scene.writer.id, "source": "own"}
    keys.execute(
        "INSERT INTO hub.access_decision (id, session_id, seq, org_id, device_id, trigger, kind, source, chosen, wait,"
        " reason, candidates, applied, decided_at) SELECT %s, session_id, 2, org_id, device_id, trigger, kind, source,"
        " chosen, wait, reason, candidates || %s::jsonb, applied, decided_at FROM hub.access_decision"
        " WHERE session_id = %s",
        uuid7(),
        json.dumps([own]),
        session,
    )
    columns = "agent_program, provider_family, access_kind, created_at"
    if pinned == "task":
        target, place = "hub.task_combination (task_id, ", "task_id"
    else:
        target, place = "hub.session_combination (session_id, ", "id"
    keys.execute(
        f"INSERT INTO {target}{columns}) SELECT {place}, %s, %s, 'subscription', %s FROM hub.session WHERE id = %s",
        entry.program,
        entry.family,
        T0,
        session,
    )
    found = _get(scene.writer, session)["decision"]
    [shown] = [item for item in [found["chosen"], *found["candidates"]] if item["source"] == "own"]
    assert shown["provider"] == entry.family


def test_the_newest_decision_counts_and_a_kept_subscription_without_a_candidate_is_still_named(keys: Keys) -> None:
    """A decision whose log names no candidate for the subscription the session was placed on (it kept the one it
    ran on) still names it, by its key alone; the answer is always the newest decision of the session."""
    writer = keys.bill.scene.writer
    record = _further(keys, writer.id, 10)
    session = _session(keys)
    assert _decide(keys, session, AT, applied=True) is not None
    later = AT + timedelta(minutes=5)
    wait = {"until": format_time(LATER), "dfx_choice": True}
    for seq, source, key, waits in ((2, "shared", record, None), (3, "file", "operator:max-09", wait)):
        keys.execute(
            "INSERT INTO hub.access_decision (id, session_id, seq, org_id, device_id, trigger, kind, source, chosen,"
            " wait, reason, candidates, applied, decided_at) VALUES (%s, %s, %s, %s, %s, 'timer', 'subscription', %s,"
            " %s, %s::jsonb, NULL, '[]'::jsonb, true, %s)",
            uuid7(),
            session,
            seq,
            keys.org,
            keys.device.id,
            source,
            key,
            None if waits is None else json.dumps(waits),
            later,
        )
        found = _get(writer, session)["decision"]
        assert (found["seq"], found["trigger"], found["decided_at"]) == (seq, "timer", format_time(later))
        assert found["candidates"] == []
        assert found["wait"] == waits
        chosen = found["chosen"]
        assert (chosen["free_percent"], chosen["rank"], chosen["placements"]) == (None, None, 0)
        assert found["most_free"] is False  # no figure: nothing is claimed
        assert chosen["provider"] == "claude"
        if source == "shared":
            assert chosen["subscription_id"] == record
        else:
            # the organization is not granted the operator's subscriptions: the label is not shown
            assert "label" not in chosen
