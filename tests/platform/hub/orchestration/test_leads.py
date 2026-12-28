"""The leads per task and per pull request: one lead at a time, ended by its holder, a handover, its expiry or the
user."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from typing import Any
from uuid import UUID

import pytest

from agent_hub.crypto.ids import uuid7
from agent_hub.errors import HubError
from agent_hub.orchestration import store
from agent_hub.orchestration.holder import HOSTED, Holder
from agent_hub.orchestration.store import Target
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.merging.support import pull
from tests.platform.hub.orchestration.support import PATH, Caller, Crew, refusal

PULL = {"repo": "DFXswiss/agent", "number": 7}


def led(caller: Caller, query: str = "") -> list[tuple[Any, Any, bool]]:
    return [(lead["target"], lead["holder"], lead["own"]) for lead in caller.read(query)["leads"]]


def test_a_task_has_one_lead_and_everybody_sees_it(crew: Crew) -> None:
    target, until = {"task_id": crew.task()}, crew.later(hours=24)
    status, answer = crew.release.lead("set", target, until=until)
    assert (status, answer["lead"]["holder"], answer["lead"]["until"]) == (200, crew.release.holder, until)
    for other in (crew.main, crew.away, crew.hosted):
        for call in (
            other.lead("set", target, until=until),
            other.lead("handover", target, to={"name": "hosted"}),
            other.lead("end", target),
        ):
            assert refusal(call) == (409, "led_by_other", crew.release.holder)
            assert call[1]["detail"]["until"] == until
        assert led(other) == [(target, crew.release.holder, False)]
    assert led(crew.release) == [(target, crew.release.holder, True)]
    assert led(crew.person) == [(target, crew.release.holder, False)]


def test_a_lead_ends_by_its_holder_by_a_handover_and_by_its_expiry(crew: Crew) -> None:
    target = {"task_id": crew.task()}
    crew.main.lead("set", target, until=crew.later(hours=2))
    since = crew.main.read()["leads"][0]["since"]
    crew.hub.clock.advance(60)
    # its holder sets a new end and keeps the start
    status, longer = crew.main.lead("set", target, until=crew.later(hours=3))
    assert (status, longer["lead"]["since"], longer["lead"]["until"]) == (200, since, crew.later(hours=3))
    # a handover keeps the end unless it names a new one
    status, handed = crew.main.lead("handover", target, to={"name": "hosted"})
    assert (status, handed["lead"]["holder"], handed["lead"]["until"]) == (
        200,
        crew.hosted.holder,
        longer["lead"]["until"],
    )
    assert handed["lead"]["way"] == "handed_over"
    assert refusal(crew.main.lead("end", target))[1] == "led_by_other"
    assert crew.hosted.lead("handover", target, to=crew.away.holder, until=crew.later(hours=1))[0] == 200
    assert crew.away.lead("end", target) == (200, {"lead": None})
    assert refusal(crew.away.lead("end", target)) == (409, "lead_not_held", None)
    assert led(crew.main) == []
    # expiry
    crew.main.lead("set", target, until=crew.later(hours=1))
    crew.hub.clock.advance(3599)
    assert refusal(crew.release.lead("set", target, until=crew.later(hours=1)))[1] == "led_by_other"
    crew.hub.clock.advance(1)
    assert led(crew.main) == []
    assert crew.release.lead("set", target, until=crew.later(hours=1))[0] == 200


def test_the_users_word_takes_a_lead_and_is_audited(crew: Crew) -> None:
    target = {"task_id": crew.task()}
    crew.main.lead("set", target, until=crew.later(hours=1))
    assert crew.hosted.lead("set", target, until=crew.later(hours=1), force=True)[0] == 200
    assert crew.person.lead("handover", target, to=crew.main.holder, force=True)[0] == 200
    assert refusal(crew.person.lead("end", target)) == (409, "lead_name_missing", None)
    assert crew.person.lead("end", target, force=True) == (200, {"lead": None})
    rows = crew.audited("orchestration.lead")
    assert [(row["step"], row["forced"], row.get("holder"), row.get("before"), row.get("to")) for row in rows] == [
        ("set", False, "orchestrator", None, None),
        ("set", True, "hosted", "orchestrator", None),
        ("handover", True, None, "hosted", "orchestrator"),
        ("end", True, None, "orchestrator", None),
    ]


def test_each_of_several_concurrent_takeovers_names_the_lead_it_replaced(crew: Crew) -> None:
    """The rows of the audit form one chain: only the first names no lead before it, every other the one it replaced."""
    callers, until = [crew.main, crew.release, crew.hosted], crew.later(hours=1)
    for number in range(1, 6):
        barrier = Barrier(len(callers))

        def take(caller: Caller, number: int = number, barrier: Barrier = barrier) -> int:
            barrier.wait(10)
            return caller.lead("set", {**PULL, "number": number}, until=until, force=True)[0]

        with ThreadPoolExecutor(len(callers)) as threads:
            assert list(threads.map(take, callers)) == [200] * len(callers)
        rows = crew.audited("orchestration.lead")[-len(callers) :]
        holders = [row["holder"] for row in rows]
        assert sorted(holders) == ["hosted", "orchestrator", "release-lead"]
        assert [(row["forced"], row.get("before")) for row in rows] == [
            (False, None),
            *((True, before) for before in holders[:-1]),
        ]


def test_the_lead_of_a_task_covers_its_pull_request_unless_that_has_its_own(crew: Crew) -> None:
    task = pull(crew.checkpoints, 7)
    query = "?repo=dfxswiss/agent&number=7"
    assert led(crew.main, query) == []
    crew.main.lead("set", {"task_id": task}, until=crew.later(hours=1))
    assert led(crew.release, query) == [({"task_id": task}, crew.main.holder, False)]
    crew.release.lead("set", PULL, until=crew.later(hours=1))
    lower = {"repo": "dfxswiss/agent", "number": 7}
    assert led(crew.release, query) == [(lower, crew.release.holder, True)]
    crew.release.lead("end", PULL)
    assert led(crew.release, query) == [({"task_id": task}, crew.main.holder, False)]


def test_a_lead_names_a_readable_task_and_an_end_within_two_weeks(crew: Crew) -> None:
    assert crew.main.lead("set", {"task_id": uuid7()}, until=crew.later(hours=1))[0] == 404
    target = {"task_id": crew.task()}
    for until in (crew.later(seconds=0), crew.later(days=14, seconds=1), "2026-02-30T00:00:00.000Z"):
        assert crew.main.lead("set", target, until=until) == (
            400,
            {"error": "request_invalid", "detail": {"pointers": ["/until"]}},
        )
    assert crew.main.lead("set", target, until=crew.later(days=14))[0] == 200


@pytest.mark.parametrize(
    "body",
    [
        {"action": "set", "target": {}},
        {"action": "set", "target": {"repo": "a/b"}, "until": "2026-12-27T00:00:00.000Z"},
        {"action": "set", "target": PULL},
        {"action": "end", "target": PULL, "until": "2026-12-27T00:00:00.000Z"},
        {"action": "handover", "target": PULL},
        {"action": "end", "target": PULL, "to": {"name": "hosted"}},
    ],
)
def test_a_body_of_another_shape_is_refused(crew: Crew, body: dict[str, Any]) -> None:
    status, answer = crew.main.send("POST", f"{PATH}/leads", body, contract=False)
    assert (status, answer["error"]) == (400, "request_invalid")


@pytest.mark.parametrize("query", ["?repo=dfxswiss/agent", "?number=7", "?repo=nothing&number=7", "?repo=a/b&number=0"])
def test_a_query_names_a_whole_pull_request(crew: Crew, query: str) -> None:
    assert crew.main.send("GET", PATH + query, contract=False)[0] == 400


def test_two_concurrent_leads_of_one_target_give_exactly_one_holder(crew: Crew, migrated_db: HubDatabase) -> None:
    user, now = UUID(crew.user), crew.hub.clock()
    holders = [Holder(UUID(str(crew.main.agent)), f"local-{n}") for n in range(5)] + [HOSTED]
    target = Target.pull("DFXswiss/agent", 7)
    for _round in range(5):
        barrier = Barrier(len(holders))

        def lead(holder: Holder, barrier: Barrier = barrier) -> str:
            with migrated_db.connect(migrated_db.writer_role) as connection:
                barrier.wait(10)
                try:
                    store.set_lead(connection, user, target, holder, now + timedelta(hours=1), now)
                except HubError as error:
                    return str((error.detail or {}).get("reason"))
                return "leads"

        with ThreadPoolExecutor(len(holders)) as threads:
            answers = list(threads.map(lead, holders))
        assert (answers.count("leads"), answers.count("led_by_other")) == (1, len(holders) - 1)
        crew.checkpoints.outbox.desk.execute("UPDATE hub.orchestrator_lead SET ended_at = %s", now)


def test_an_answer_lists_five_hundred_leads_and_watched_tasks_and_says_what_it_cut(crew: Crew) -> None:
    assert store.LIST_LIMIT == 500
    desk, now = crew.checkpoints.outbox.desk, crew.hub.clock()

    def add(first: int, last: int) -> None:
        """Leads and watched tasks `first` to `last`: each further lead ends later, each further task is older."""
        desk.execute(
            "INSERT INTO hub.orchestrator_lead (user_id, target, repo, number, holder_name, since, until, way)"
            " SELECT %s, 'own/repo#' || n, 'own/repo', n, 'hosted', %s::timestamptz,"
            " %s::timestamptz + make_interval(mins => n), 'set' FROM generate_series(%s::int, %s) n",
            crew.user,
            now,
            now,
            first,
            last,
        )
        desk.execute(
            "INSERT INTO hub.orchestrator_watch (user_id, task_id, since)"
            " SELECT %s, t.id, %s::timestamptz - make_interval(mins => t.n::int)"
            " FROM unnest(%s::uuid[]) WITH ORDINALITY AS t(id, n)",
            crew.user,
            now - timedelta(minutes=first),
            [uuid7() for _ in range(first, last + 1)],
        )

    add(1, 500)
    whole = crew.main.read()
    assert [lead["target"]["number"] for lead in whole["leads"]] == list(range(1, 501))
    assert (whole["leads_cut"], len(whole["watched"]), whole["watched_cut"]) == (False, 500, False)
    add(501, 501)
    assert crew.main.read() == {**whole, "leads_cut": True, "watched_cut": True}
