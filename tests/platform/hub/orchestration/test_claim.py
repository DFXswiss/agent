"""The claim on the passes and the watched tasks: one holder at a time among all orchestrators of a user."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from uuid import UUID

import pytest

from agent_hub.crypto.ids import uuid7
from agent_hub.errors import HubError
from agent_hub.orchestration import store
from agent_hub.orchestration.holder import HOSTED, Holder
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.orchestration.support import PATH, Caller, Crew, refusal


def test_one_orchestrator_holds_the_claim_and_everybody_sees_who(crew: Crew) -> None:
    assert crew.main.read()["claim"] is None
    until = crew.later(minutes=45)
    status, answer = crew.main.claim("take")
    assert (status, answer["claim"]["holder"], answer["claim"]["expires_at"]) == (200, crew.main.holder, until)
    for other in (crew.release, crew.away, crew.hosted):
        status, body = other.claim("take")
        assert refusal((status, body)) == (409, "claim_held", crew.main.holder)
        assert body["detail"]["until"] == until
        assert refusal(other.claim("renew")) == (409, "claim_held", crew.main.holder)
        assert refusal(other.claim("release")) == (409, "claim_held", crew.main.holder)
        seen = other.read()
        assert (seen["caller"], seen["claim"]["holder"], seen["claim"]["own"]) == (
            other.holder,
            crew.main.holder,
            False,
        )
    assert crew.main.read()["claim"]["own"] is True
    assert crew.person.read()["claim"]["holder"] == crew.main.holder
    assert crew.person.read()["caller"] is None


def test_a_renewal_keeps_the_start_and_an_expired_claim_goes_to_the_next(crew: Crew) -> None:
    _status, first = crew.main.claim("take", seconds=600)
    crew.hub.clock.advance(300)
    _status, renewed = crew.main.claim("renew", seconds=600)
    assert renewed["claim"]["since"] == first["claim"]["since"]
    assert renewed["claim"]["expires_at"] == crew.later(seconds=600)
    # a take by its own holder is a renewal as well
    assert crew.main.claim("take", seconds=600)[1]["claim"]["since"] == first["claim"]["since"]
    crew.hub.clock.advance(599)
    assert refusal(crew.hosted.claim("take"))[1] == "claim_held"
    crew.hub.clock.advance(1)
    assert crew.main.read()["claim"] is None
    assert refusal(crew.main.claim("renew")) == (409, "claim_not_held", None)
    status, taken = crew.hosted.claim("take")
    assert (status, taken["claim"]["holder"]) == (200, crew.hosted.holder)
    assert refusal(crew.main.claim("renew")) == (409, "claim_held", crew.hosted.holder)


def test_a_handover_and_a_release_let_the_next_one_run_at_once(crew: Crew) -> None:
    crew.main.claim("take")
    status, handed = crew.main.claim("handover", to={"name": "hosted"}, seconds=900)
    assert (status, handed["claim"]["holder"], handed["claim"]["way"]) == (200, crew.hosted.holder, "handed_over")
    assert handed["claim"]["own"] is False
    assert crew.hosted.claim("handover", to=crew.away.holder)[0] == 200
    assert crew.away.claim("release") == (200, {"claim": None})
    assert refusal(crew.away.claim("release")) == (409, "claim_not_held", None)
    assert crew.release.claim("take")[0] == 200
    steps = [(row["step"], row["holder"], row.get("to")) for row in crew.audited("orchestration.claim")]
    assert steps == [
        ("take", "orchestrator", None),
        ("handover", "orchestrator", "hosted"),
        ("handover", "hosted", "orchestrator"),
        ("release", "orchestrator", None),
        ("take", "release-lead", None),
    ]


def test_a_claim_goes_only_to_an_orchestrator_of_the_same_user(crew: Crew) -> None:
    crew.main.claim("take")
    assert crew.main.claim("handover", to={"agent_id": uuid7(), "name": "stranger"})[0] == 404
    for wrong in ({"name": "orchestrator"}, {"name": "hosted", "agent_id": crew.main.agent}):
        answer = crew.main.send("POST", f"{PATH}/claim", {"action": "handover", "to": wrong}, contract=False)
        assert answer[0] == 400
    assert crew.main.read()["claim"]["holder"] == crew.main.holder


def test_without_a_name_nothing_is_held_and_a_session_is_refused_everything(crew: Crew) -> None:
    task = crew.task()
    for caller in (crew.unnamed, crew.person):
        assert refusal(caller.claim("take")) == (409, "lead_name_missing", None)
        answer = caller.lead("set", {"task_id": task}, until=crew.later(hours=1))
        assert refusal(answer) == (409, "lead_name_missing", None)
    calls = (
        crew.session.send("GET", PATH),
        crew.session.claim("take"),
        crew.session.lead("set", {"task_id": task}, until=crew.later(hours=1)),
        crew.session.watch("add", task),
    )
    assert [(status, body["error"]) for status, body in calls] == [(403, "mode_needs_instruction")] * 4


@pytest.mark.parametrize("name", ["hosted", "Upper", "a" * 33, "-dash", "ümlaut"])
def test_a_name_of_another_form_is_refused(crew: Crew, name: str) -> None:
    caller = Caller(crew.main.client, None)
    response = caller.client.request("GET", PATH, headers={"Agent-Lead": name.encode()})
    assert (response.status_code, response.json()["error"]) == (400, "request_invalid")


def test_other_users_see_and_hold_their_own(crew: Crew) -> None:
    crew.main.claim("take")
    crew.main.watch("add", crew.task())
    other = Caller(crew.checkpoints.scene.admin.browser).read()
    assert (other["claim"], other["leads"], other["watched"]) == (None, [], [])


def test_two_concurrent_takes_give_exactly_one_holder(crew: Crew, migrated_db: HubDatabase) -> None:
    """Real connections, each take in a transaction of its own that the other one waits for."""
    user, now = UUID(crew.user), crew.hub.clock()
    holders = [Holder(UUID(str(crew.main.agent)), f"local-{n}") for n in range(7)] + [HOSTED]
    until = now + timedelta(minutes=45)
    for _round in range(5):
        barrier = Barrier(len(holders))

        def take(holder: Holder, barrier: Barrier = barrier) -> str:
            with migrated_db.connect(migrated_db.writer_role) as connection:
                barrier.wait(10)
                try:
                    store.take_claim(connection, user, holder, until, now)
                except HubError as error:
                    assert error.detail is not None
                    return str(error.detail["reason"])
                return "held"

        with ThreadPoolExecutor(len(holders)) as pool:
            answers = sorted(pool.map(take, holders))
        assert answers == ["claim_held"] * (len(holders) - 1) + ["held"]
        crew.checkpoints.outbox.desk.execute("UPDATE hub.orchestrator_claim SET ended_at = %s", now)


def test_the_watched_tasks_end_and_start_again(crew: Crew) -> None:
    first, second = crew.task(), crew.task()
    assert crew.main.watch("add", first) == (200, {"task_id": first, "watched": True, "changed": True})
    crew.hub.clock.advance(1)
    assert crew.hosted.watch("add", second)[1]["changed"] is True
    assert crew.main.watch("add", second)[1]["changed"] is False
    assert [item["task_id"] for item in crew.person.read()["watched"]] == [second, first]
    assert crew.unnamed.watch("remove", second)[1] == {"task_id": second, "watched": False, "changed": True}
    assert crew.main.watch("remove", second)[1]["changed"] is False
    assert [item["task_id"] for item in crew.main.read()["watched"]] == [first]
    assert crew.main.watch("add", uuid7())[0] == 404
    kept = crew.checkpoints.outbox.desk.rows("SELECT ended_at IS NULL FROM hub.orchestrator_watch ORDER BY since")
    assert [row[0] for row in kept] == [True, False]
