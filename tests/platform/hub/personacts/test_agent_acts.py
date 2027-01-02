"""U-HUB-personacts (ADR-4749, C1): the person's agent with full access - the locally connected one and the hosted
orchestrator - signs an act on GitHub with its own key, and the hub takes it like the person's.

Red on the old state: the hub took a request of the person's own key alone, so an agent waited for the person's browser.

Refused: an agent of an ordinary session, one that became a session's or was revoked between the order and the write,
another user's agent, a request signed by somebody else, one sent twice, the
merge of a release. Each ends without an act, without a write and without a notice."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

import pytest

from agent_hub.device.features import PERSON_ACT_AGENT
from tests.platform.hub.agents.route_parity_stage import Side, Stage, paired, session_agent, staged
from tests.platform.hub.agents.test_orchestrator import insert_session
from tests.platform.hub.contexts.support import error
from tests.platform.hub.personacts.support import ACCOUNT, NUMBER, Acts, reason
from tests.platform.hub.personacts.test_every_repository import OTHER, PULL, GitHub, Outside, into

SIDES: tuple[Side, ...] = ("local", "hosted")


class AgentActs(Acts):
    """The writer's acts, asked by their agent: the executor takes such a request."""

    def __init__(self, stage: Stage) -> None:
        super().__init__(stage.checkpoints, sealer=stage.desk)
        self.stage, self.agent = stage, stage.agent
        self.announce([*self.announced, PERSON_ACT_AGENT])

    def own(self, act: str = "merge", *over: str, **options: Any) -> tuple[int, Any]:
        """The agent asks for `act` with a request it signed itself, unless `options` say otherwise."""
        asked = {"actor": self.agent, "sealed": self.sealed(by=self.agent), "account_id": ACCOUNT, **options}
        return self.ask(act, *over, **asked)

    def count(self, table: str) -> int:
        [(found,)] = self.desk.rows(f"SELECT count(*) FROM hub.{table}")
        return int(found)

    def nothing(self) -> None:
        """No act, no device request and no notice of one was kept."""
        assert self.count("person_act") == 0
        assert self.desk.rows("SELECT count(*) FROM hub.device_request WHERE kind = 'github.person_act'") == [(0,)]
        assert self.notices() == []

    def notices(self) -> list[str]:
        found = self.desk.rows("SELECT ref FROM hub.notification WHERE ref LIKE 'agent_act:%%' ORDER BY id")
        return [str(ref) for (ref,) in found]


@contextmanager
def scene(side: Side) -> Iterator[AgentActs]:
    with staged("writer", side) as stage:
        yield AgentActs(stage)


@pytest.mark.parametrize("side", SIDES)
def test_an_agent_with_full_access_acts_and_the_person_is_told(side: Side) -> None:
    with scene(side) as acts:
        envelope = acts.sealed(by=acts.agent)
        status, answer = acts.own(sealed=envelope)
        assert (status, answer["act"]["state"], answer["act"]["person_id"]) == (200, "waiting", acts.writer.id), answer
        act, request = answer["act"]["id"], str(envelope["header"]["id"])
        assert acts.notices() == [f"agent_act:{acts.agent.id}:github_merge:{act}"]
        assert acts.may(request)[1]["state"] == "write"
        assert acts.may(request)[1]["reason"] == "written"  # one permission, never a second one
        assert acts.answer(request, "done") == (200, {})
        # every step is the act of the agent for its person, never a gesture of the person
        found = acts.desk.rows(
            "SELECT actor_id::text, agent_id::text, detail->>'event', detail->>'proof' FROM hub.audit"
            " WHERE action = 'pr.person_act' ORDER BY seq"
        )
        assert found == [(acts.writer.id, acts.agent.id, event, "agent_key") for event in ("ordered", "ended")]
        # the act is the person's own, as if they had signed it
        shown = acts.writer.browser.get(f"{acts.path}/{act}").json()["act"]
        assert (shown["state"], shown["person_id"]) == ("done", acts.writer.id)


def test_an_act_of_the_person_names_no_agent_and_tells_nobody() -> None:
    with scene("local") as acts:
        assert acts.ask("merge")[0] == 200
        rows = acts.desk.rows("SELECT agent_id, detail ? 'proof' FROM hub.audit WHERE action = 'pr.person_act'")
        assert (rows, acts.notices()) == ([(None, False)], [])


def test_a_session_keeps_every_refusal() -> None:
    """An ordinary session's agent and an orchestrator made from a session, each with a request of its own."""
    with scene("local") as acts:
        stage = acts.stage
        other = session_agent(stage.hub, stage.person, stage.private, stage.world.device("platform"))
        of_session = other.client(stage.hub)
        for sealed in (acts.sealed(by=acts.agent), acts.sealed()):
            assert error(
                of_session.post(
                    acts.path,
                    json={
                        "act": "close",
                        "repo": "DFXswiss/services",
                        "number": NUMBER,
                        "base": "develop",
                        "head_sha": "4" * 40,
                        "passed_over": [],
                        "account_id": ACCOUNT,
                        "request": sealed,
                    },
                )
            )[:2] == (403, {"error": "forbidden"})
        made_from_session(acts)
        assert acts.own()[0] == 403
        acts.nothing()


def made_from_session(acts: AgentActs) -> None:
    """The agent belongs to an ordinary session from now on; it stays active."""
    stage = acts.stage
    _task, session = insert_session(stage.hub, stage.private, stage.person, stage.world.device("platform"))
    paired(stage.hub, stage.agent.id, session)


def revoked(acts: AgentActs) -> None:
    sent = acts.writer.browser.delete(f"/v1/me/agents/{acts.agent.id}")
    assert sent.status_code == 200, sent.text


def removed(acts: AgentActs) -> None:
    """The person's account was disabled."""
    acts.desk.execute("UPDATE hub.principal SET disabled_at = now() WHERE id = %s", acts.writer.id)


@pytest.mark.parametrize("side", SIDES)
@pytest.mark.parametrize("change", [made_from_session, revoked, removed])
def test_an_agent_that_lost_its_access_after_the_order_writes_nothing(
    side: Side, change: Callable[[AgentActs], None]
) -> None:
    with scene(side) as acts:
        envelope = acts.sealed(by=acts.agent)
        assert acts.own(sealed=envelope)[0] == 200
        change(acts)
        status, answer = acts.may(str(envelope["header"]["id"]))
        assert (status, answer.get("reason")) == (200, "rights_lost") or status >= 400, answer
        assert answer.get("state") != "write"
        assert acts.desk.rows("SELECT written_at FROM hub.person_act") == [(None,)]


def test_the_device_is_never_told_that_its_own_key_is_revoked() -> None:
    """The refusal of the agent is an answer about the act: the executor would end its own work on `key_revoked`."""
    with scene("local") as acts:
        envelope = acts.sealed(by=acts.agent)
        assert acts.own(sealed=envelope)[0] == 200
        made_from_session(acts)
        assert acts.may(str(envelope["header"]["id"]))[1]["reason"] == "rights_lost"


@pytest.mark.parametrize("side", SIDES)
def test_the_permission_stands_while_the_agent_has_full_access(side: Side) -> None:
    """The executor's question directly before its write. Red before: the hub had no such answer, and the body with
    `permitted` was `400 request_invalid`."""
    with scene(side) as acts:
        envelope = acts.sealed(by=acts.agent)
        assert acts.own(sealed=envelope)[0] == 200
        request = str(envelope["header"]["id"])
        assert acts.may(request, permitted=True) == (200, _ended("not_permitted"))  # no permission was given yet
        first = acts.may(request)[1]
        assert first["state"] == "write"
        written = acts.desk.rows("SELECT written_at FROM hub.person_act")
        for _ in range(2):  # it stands as often as it is asked, and is no second permission
            assert acts.may(request, permitted=True) == (200, {**first, "node_id": None})
        assert acts.desk.rows("SELECT written_at FROM hub.person_act") == written
        assert acts.may(request)[1]["reason"] == "written"
        assert acts.answer(request, "done") == (200, {})


def _ended(reason: str) -> dict[str, Any]:
    return {"state": "ended", "reason": reason, "act": None, "node_id": None}


@pytest.mark.parametrize("change", [made_from_session, revoked, removed])
def test_an_agent_that_lost_its_access_after_the_permission_is_named_to_the_executor(
    change: Callable[[AgentActs], None],
) -> None:
    """Between the hub's permission and the write: the hub names the loss, or serves the request no more."""
    with scene("local") as acts:
        envelope = acts.sealed(by=acts.agent)
        assert acts.own(sealed=envelope)[0] == 200
        request = str(envelope["header"]["id"])
        assert acts.may(request)[1]["state"] == "write"
        change(acts)
        status, answer = acts.may(request, permitted=True)
        assert (status, answer.get("reason")) == (200, "rights_lost") or status >= 400, answer
        assert answer.get("state") != "write"


def test_the_identity_holding_agent_that_lost_its_access_after_the_permission_is_named() -> None:
    """The request is signed by the person, so only the hub knows whose agent gave the act."""
    with scene("local") as acts:
        holds_the_identity(acts)
        envelope = acts.sealed()
        assert acts.own(sealed=envelope)[0] == 200
        request = str(envelope["header"]["id"])
        assert acts.may(request)[1]["state"] == "write"
        made_from_session(acts)
        assert acts.may(request, permitted=True) == (200, _ended("rights_lost"))


def test_the_permission_of_the_persons_own_act_stands() -> None:
    with scene("local") as acts:
        request = acts.ordered()
        first = acts.may(request)[1]
        assert first["state"] == "write"
        assert acts.may(request, permitted=True) == (200, {**first, "node_id": None})


def test_a_revoked_agent_orders_nothing() -> None:
    with scene("local") as acts:
        envelope = acts.sealed(by=acts.agent)
        revoked(acts)
        assert acts.own(sealed=envelope)[1]["error"] == "key_revoked"
        acts.nothing()


def holds_the_identity(acts: AgentActs) -> None:
    """The agent holds its person's identity and no key of its own that signs for it (paired before ADR-082)."""
    acts.desk.execute(
        "UPDATE hub.agent SET own_identity = false, gen = NULL, cert = NULL, user_ct = NULL, bundle_ct = %s"
        " WHERE id = %s",
        b"b" * 140,
        acts.agent.id,
    )


def without_passkey(acts: AgentActs) -> None:
    acts.desk.execute("UPDATE hub.passkey SET removed_at = %s WHERE removed_at IS NULL", acts.hub.clock())


@pytest.mark.parametrize("side", SIDES)
def test_an_agent_that_holds_its_persons_identity_acts_without_a_passkey(side: Side) -> None:
    """Red before: such an agent could only ask for the act, which an account without a passkey never confirms
    (`human_only`). It signs with the identity it holds; the act and every audit row name the agent all the same."""
    with scene(side) as acts:
        holds_the_identity(acts)
        without_passkey(acts)
        envelope = acts.sealed()  # signed by the person's identity
        status, answer = acts.own(sealed=envelope)
        assert status == 200, answer
        request = str(envelope["header"]["id"])
        assert acts.notices() == [f"agent_act:{acts.agent.id}:github_merge:{answer['act']['id']}"]
        assert acts.may(request)[1]["state"] == "write"
        assert acts.answer(request, "done") == (200, {})
        found = acts.desk.rows(
            "SELECT actor_id::text, agent_id::text, detail->>'proof' FROM hub.audit WHERE action = 'pr.person_act'"
        )
        assert found == [(acts.writer.id, acts.agent.id, "agent_key")] * 2


@pytest.mark.parametrize("change", [made_from_session, revoked, removed])
def test_an_agent_with_the_persons_identity_that_lost_its_access_writes_nothing(
    change: Callable[[AgentActs], None],
) -> None:
    """The signature is the person's, so only the act itself says whose agent gave it."""
    with scene("local") as acts:
        holds_the_identity(acts)
        envelope = acts.sealed()
        assert acts.own(sealed=envelope)[0] == 200
        change(acts)
        assert acts.may(str(envelope["header"]["id"]))[1].get("state") != "write"
        assert acts.desk.rows("SELECT written_at FROM hub.person_act") == [(None,)]


class AgentOutside(AgentActs, Outside):
    """The same in a repository the hub keeps no facts of."""


@pytest.mark.parametrize("own_key", [True, False], ids=["its own key", "the person's identity"])
@pytest.mark.parametrize("side", SIDES)
@pytest.mark.parametrize("act", ["ready", "merge"])
def test_an_agent_acts_where_the_hub_keeps_no_facts_and_the_work_goes_to_main(
    act: str, side: Side, own_key: bool
) -> None:
    """The two refusals that held an agent up: `not_coordinated` for Ready without facts, and the release base for a
    merge into `main` where `main` is the working branch. Red before for the agent: `human_only` without a passkey."""
    found = into("main", "main") | ({"draft": True, "mergeable_state": "draft"} if act == "ready" else {})
    with staged("writer", side) as stage:
        acts = AgentOutside(stage)
        acts.seen(GitHub(found, branches=["main"]))
        if not own_key:
            holds_the_identity(acts)
        without_passkey(acts)
        envelope = acts.sealed(by=acts.agent if own_key else None)
        status, answer = acts.own(act, sealed=envelope, repo=OTHER, number=PULL, base="main")
        assert status == 200, answer
        written = acts.may(str(envelope["header"]["id"]))[1]
        assert (written["state"], written["act"]["base"]) == ("write", "main")
        assert acts.notices() == [f"agent_act:{acts.agent.id}:github_{act}:{answer['act']['id']}"]


def test_an_account_without_a_passkey_needs_none() -> None:
    with scene("local") as acts:
        without_passkey(acts)
        assert acts.own()[0] == 200


def test_an_executor_from_before_gets_no_such_request() -> None:
    with scene("local") as acts:
        acts.announce([*acts.announced])
        status, refused = acts.own()
        assert (status, refused["error"]) == (409, "peer_outdated")
        acts.nothing()
        assert acts.ask("merge")[0] == 200  # the person's own act goes on


def test_the_agent_names_the_account_and_it_is_the_persons_present_one() -> None:
    with scene("local") as acts:
        assert acts.own(account_id=None)[0] == 400
        assert reason(acts.own(account_id=303)) == (409, "conflict", "account_changed")
        acts.nothing()


def test_a_request_of_another_key_orders_nothing() -> None:
    """The person's own request sent by the agent, the agent's request signed by another person, and the agent's request
    sent by another user's agent or by the person."""
    with scene("local") as acts:
        stranger = acts.stage.scene.stranger
        forged = acts.sealer.request(acts.agent, acts.device, "github.person_act", signer=stranger)
        for sealed in (acts.sealed(), forged):
            assert acts.own(sealed=sealed)[0] in (401, 403)
        for actor in (stranger, acts.writer):
            assert acts.own(actor=actor)[0] in (401, 403, 404)
        acts.nothing()


def test_a_request_orders_one_act() -> None:
    with scene("local") as acts:
        envelope = acts.sealed(by=acts.agent)
        assert acts.own("close", sealed=envelope)[0] == 200
        status, refused = acts.own("merge", sealed=envelope)
        assert (status, refused["error"]) == (409, "id_conflict")
        assert acts.desk.rows("SELECT act, outcome FROM hub.person_act") == [("close", None)]
        assert len(acts.notices()) == 1


def test_a_release_keeps_its_own_way() -> None:
    with scene("local") as acts:
        refused = acts.own("merge", repo="DFXswiss/agent", base="main")
        assert reason(refused) == (403, "forbidden", "release_approval_required")
        acts.nothing()


def test_the_rights_of_the_agent_are_its_persons() -> None:
    """GitHub gives the person's account no right to merge: the agent has none either."""
    with scene("local") as acts:
        acts.desk.execute("UPDATE hub.github_right SET role = 'read'")
        assert reason(acts.own()) == reason(acts.ask("merge")) == (409, "conflict", "right_missing")
        acts.nothing()
