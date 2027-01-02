"""U-HUB-agents (ADR-5003 section 9): the agent that holds the identity of an account without a passkey states the full
access of the account's other agents (`agent_hub.agents.statement`, `orgs.routes.person_steps`).

The scene is the one of the credentials suites. Its writer has three agents with a key of their own in the
organization's log, none with a kind of access there: a local one, the hosted orchestrator, and one made from a session
of a task. A fourth agent holds the writer's identity, as the agent that registered or recovered the account does, and
the account has no passkey.

- the agent that holds the identity states full access for the local agent and for the hosted orchestrator, end to
  end: the entry is the user's, the step is the agent's own act, and the user is told;
- a session, a subagent, another user's agent, a revoked agent, an agent with full access and a key of its own, and the
  agent of an account with a passkey state nothing; neither does the same request sent again or changed on the way;
- an agent made from a session of a task, a revoked agent, another user's agent, the acting agent itself and the kind
  `session` are refused as what is stated;
- the batches of a confirmation take no such entry;
- the person's own browser session states it without a step, and only for an agent the same rule of the subject
  passes (ADR-4749 group C): a revoked agent, an agent made from a session of a task and another user's agent are
  refused there too.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_hub.agents import statement
from agent_hub.agents.notify import KIND
from agent_hub.audit.chain import WAIT_AUDIT_LOCK
from agent_hub.auth.keys import Principal
from agent_hub.errors import HubError
from agent_hub.stream.publish import MemoryPublisher
from tests.platform.hub.agents.own import add_batch, paired, submitted, user_uuid
from tests.platform.hub.agents.route_parity_stage import PROFILE, session_agent
from tests.platform.hub.agents.route_parity_stage import paired as in_session
from tests.platform.hub.agents.support import (
    TestAgent,
    gesture_client,
    handover,
    revoke_after_gate,
    rows,
    stored_agent,
)
from tests.platform.hub.agents.test_orchestrator import execute, insert_session
from tests.platform.hub.agents.test_steps import again
from tests.platform.hub.conftest import HubHarness, SignedClient
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.orgs.support import Actor, OrgDraft, World

FORBIDDEN = (403, "forbidden")
PROOFS = (
    "SELECT detail->>'act', actor_kind, actor_id::text, agent_id::text, detail->>'agent', detail->>'proof',"
    " detail->>'step', target_kind, target_id FROM hub.audit WHERE action = 'agent.proof' ORDER BY seq"
)
TOLD = "SELECT recipient_id::text, ref FROM hub.notification WHERE kind = %s ORDER BY ref"
STATED = "SELECT by_id::text FROM hub.membership_entry WHERE type = 'agent_access'"


def next_gen(hub: HubHarness, member: Actor) -> int:
    [(highest,)] = rows(hub, "SELECT max(gen) FROM hub.agent WHERE user_id = %s", member.id)
    return 1 if highest is None else int(highest) + 1


def connected(desk: Desk, member: Actor, access: str | None = None) -> Actor:
    """An agent of `member` with a key of its own: paired, confirmed by the member with the next generation, added to
    the organization's log with the member's `CK` wrapped to it, and claimed. Its certificate and its entry name
    `access`, if given. The confirmation signs in with a passkey of the member."""
    hub, draft = desk.hub, desk.scene.draft
    agent, gen = paired(hub), next_gen(hub, member)
    recipient = Actor(str(agent.agent_id), "agent", agent.identity)
    batch = add_batch(draft, member, agent, gen=gen, access=access)
    wraps = [desk.wrap(member, member, 1, recipient)]
    confirm = handover(agent, member.id, member.identity, gen=gen, access=access, batches=[batch], cred_wraps=wraps)
    response = gesture_client(hub, user_uuid(member), agent.agent_id).post("/v1/me/agents", json=confirm.body)
    assert response.status_code == 200, response.text
    submitted(draft)
    agent.user_id = user_uuid(member)
    assert agent.client(hub).post("/v1/agent/claim", json=confirm.claim_body).status_code == 200
    return Actor(recipient.id, "agent", agent.identity, agent.client(hub))


@dataclass
class Scene:
    """The writer of the scene, the agent that holds their identity and their three agents with a key of their own."""

    desk: Desk
    person: Actor
    holder: TestAgent
    local: Actor
    hosted: Actor
    made: Actor
    """An agent made from a session of a task: it acts as a session."""
    session: str
    """The session of the hosted orchestrator."""

    @property
    def hub(self) -> HubHarness:
        return self.desk.hub

    @property
    def draft(self) -> OrgDraft:
        return self.desk.scene.draft

    def without_passkey(self, person: Actor) -> None:
        execute(self.hub, "UPDATE hub.passkey SET removed_at = %s WHERE user_id = %s", self.hub.clock(), person.id)

    def connect(self, member: Actor, access: str | None = None) -> Actor:
        """A further agent of `member` with a key of its own in the organization's log, as `connected` makes one; the
        member's account has no passkey afterwards."""
        found = connected(self.desk, member, access)
        self.without_passkey(member)
        return found

    def state(self, subject: str, *, access: str = "full", client: SignedClient | None = None) -> tuple[int, Any]:
        """`agent_access` for `subject`, signed by the writer's identity and sent by `client` (default: the agent that
        holds the identity): the status and the error, or the answer."""
        self.draft.add("agent_access", self.person, subject=subject, access=access)
        response = self.draft.post(self.person, client=client or self.holder.client(self.hub))
        if response.status_code == 200:
            return 200, response.json()
        self.draft.drop_pending()
        return response.status_code, response.json()["error"]

    def kept(self) -> tuple[list[Any], list[Any], list[Any]]:
        """The statements in the log, the proofs and the notices of an agent's act."""
        hub = self.hub
        told = [row for row in rows(hub, TOLD, KIND) if row[1].startswith("agent_act:")]
        return rows(hub, STATED), rows(hub, PROOFS), told


@pytest.fixture
def scene(hub: HubHarness, published: MemoryPublisher) -> Scene:
    desk = Desk.build(World(hub))
    person = desk.scene.writer
    local, hosted, made = connected(desk, person), connected(desk, person), connected(desk, person)
    platform = desk.world.device("platform")
    task, session = insert_session(hub, desk.scene.draft, person, platform)
    execute(hub, "UPDATE hub.task SET agent_profile = %s::jsonb WHERE id = %s", PROFILE, task)
    in_session(hub, hosted.id, session)
    _task, ordinary = insert_session(hub, desk.scene.draft, person, platform)
    in_session(hub, made.id, ordinary)
    holder = stored_agent(hub, uuid.UUID(person.id))
    found = Scene(desk, person, holder, local, hosted, made, session)
    found.without_passkey(person)
    published.clear()
    return found


@pytest.mark.parametrize("kind", ["local", "hosted"])
def test_the_agent_that_holds_the_identity_states_full_access(scene: Scene, kind: str) -> None:
    hub, person, holder = scene.hub, scene.person.id, str(scene.holder.agent_id)
    subject: str = getattr(scene, kind).id
    status, answer = scene.state(subject)
    assert status == 200, answer
    assert answer["head"]["seq"] == scene.draft.submitted - 1
    stated, proofs, told = scene.kept()
    # the entry is the user's own, the step the act of the agent that made it, never a gesture of the person
    assert stated == [(person,)]
    assert proofs == [("agent_access", "user", person, holder, holder, "agent_key", "acted", "agent_step", subject)]
    assert told == [(person, f"agent_act:{holder}:agent_access:{subject}")]
    assert rows(hub, "SELECT proven_by, proven_agent FROM hub.step_confirmation") == []
    # the log names the kind from now on: the same statement again is refused by the log itself
    assert scene.state(subject) == (400, "log_agent")
    assert scene.kept() == (stated, proofs, told)


def test_several_agents_are_stated_in_one_batch_each_as_a_step_of_its_own(scene: Scene) -> None:
    holder = str(scene.holder.agent_id)
    for subject in (scene.local.id, scene.hosted.id):
        scene.draft.add("agent_access", scene.person, subject=subject, access="full")
    response = scene.draft.post(scene.person, client=scene.holder.client(scene.hub))
    assert response.status_code == 200, response.text
    _stated, proofs, told = scene.kept()
    subjects = sorted([scene.local.id, scene.hosted.id])
    assert [(row[0], row[3], row[8]) for row in proofs] == [("agent_access", holder, subject) for subject in subjects]
    assert [ref for _person, ref in told] == [f"agent_act:{holder}:agent_access:{subject}" for subject in subjects]


def refused_callers(scene: Scene) -> dict[str, tuple[SignedClient, tuple[int, str]]]:
    hub, person, draft = scene.hub, scene.person, scene.draft
    platform = scene.desk.world.device("platform")
    other = scene.desk.scene.admin
    scene.without_passkey(other)
    _task, child = insert_session(hub, draft, person, platform, parent=scene.session)
    subagent = stored_agent(hub, uuid.UUID(person.id))
    in_session(hub, subagent.agent_id, child)
    own_key = scene.connect(person, access="full")
    return {
        "a session": (session_agent(hub, person, draft, platform).client(hub), FORBIDDEN),
        "a subagent": (subagent.client(hub), FORBIDDEN),
        "another user's agent": (stored_agent(hub, uuid.UUID(other.id)).client(hub), FORBIDDEN),
        "a revoked agent": (stored_agent(hub, uuid.UUID(person.id), state="revoked").client(hub), (401, "key_revoked")),
        "an agent with full access and a key of its own": (own_key.browser, FORBIDDEN),
        "the hosted orchestrator": (scene.hosted.browser, FORBIDDEN),
    }


def test_nobody_else_states_it(scene: Scene) -> None:
    for who, (client, refusal) in refused_callers(scene).items():
        assert scene.state(scene.local.id, client=client) == refusal, who
    assert scene.kept() == ([], [], [])
    # the agent that holds the identity still does
    assert scene.state(scene.local.id)[0] == 200


def test_the_agent_of_an_account_with_a_passkey_states_nothing(scene: Scene) -> None:
    scene.hub.keys.session(uuid.UUID(scene.person.id))
    assert scene.state(scene.local.id) == FORBIDDEN
    assert scene.kept() == ([], [], [])


def test_an_agent_revoked_after_the_gate_states_nothing(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    revoked = revoke_after_gate(monkeypatch)
    assert scene.state(scene.local.id) == (401, "key_revoked")
    assert set(revoked) == {scene.holder.agent_id}
    assert scene.kept() == ([], [], [])


def test_the_request_holds_once_and_as_it_was_signed(scene: Scene) -> None:
    scene.draft.add("agent_access", scene.person, subject=scene.local.id, access="full")
    response = scene.draft.post(scene.person, client=scene.holder.client(scene.hub))
    assert response.status_code == 200, response.text
    kept = scene.kept()
    request = response.request
    assert again(scene.hub, request) == (401, "nonce_replayed")
    changed = request.content.replace(scene.local.id.encode(), scene.made.id.encode())
    assert changed != request.content
    assert again(scene.hub, request, content=changed) == (401, "signature_invalid")
    assert again(scene.hub, request, url=f"{request.url}?x=1") == (401, "signature_invalid")
    assert scene.kept() == kept


def test_only_an_active_agent_of_the_same_user_with_full_access_is_stated(scene: Scene) -> None:
    hub, person = scene.hub, scene.person
    revoked = scene.connect(person)
    foreign = connected(scene.desk, scene.desk.scene.admin)
    execute(hub, "UPDATE hub.agent SET state = 'revoked', revoked_at = %s WHERE id = %s", hub.clock(), revoked.id)
    refused = {
        "an agent made from a session of a task": scene.made.id,
        "a revoked agent": revoked.id,
        "another user's agent": foreign.id,
        "the acting agent itself": str(scene.holder.agent_id),
        "an agent the hub does not know": str(uuid.uuid4()),
    }
    for who, subject in refused.items():
        assert scene.state(subject) == FORBIDDEN, who
    # taking full access away stays with the person's own client
    assert scene.state(scene.local.id, access="session") == FORBIDDEN
    # one refused subject refuses the whole batch
    for subject in (scene.local.id, scene.made.id):
        scene.draft.add("agent_access", person, subject=subject, access="full")
    response = scene.draft.post(person, client=scene.holder.client(hub))
    scene.draft.drop_pending()
    assert (response.status_code, response.json()["error"]) == FORBIDDEN
    assert scene.kept() == ([], [], [])


def test_the_batches_of_a_confirmation_take_no_statement(scene: Scene) -> None:
    hub, person, draft = scene.hub, scene.person, scene.draft
    agent, gen = paired(hub), next_gen(hub, person)
    batch = add_batch(draft, person, agent, gen=gen)
    draft.add("agent_access", person, subject=scene.local.id, access="full")
    batch["entries"] = draft.pending()
    recipient = Actor(str(agent.agent_id), "agent", agent.identity)
    wraps = [scene.desk.wrap(person, person, 1, recipient)]
    confirm = handover(agent, person.id, person.identity, gen=gen, batches=[batch], cred_wraps=wraps)
    response = scene.holder.client(hub).post("/v1/me/agents", json=confirm.body)
    draft.drop_pending()
    assert (response.status_code, response.json()) == (
        400,
        {"error": "request_invalid", "detail": {"pointers": ["/batches/0/entries/1"]}},
    )
    assert scene.kept() == ([], [], [])


def test_the_subjects_of_a_batch_are_read_from_its_entries() -> None:
    first, second = str(uuid.uuid4()), str(uuid.uuid4())

    def entry(subject: object, access: object = "full") -> dict[str, Any]:
        return {"body": {"type": "agent_access", "subject": subject, "access": access}}

    others: list[Any] = [{}, {"body": None}, {"body": {"type": "role", "role": "admin"}}, None]
    found = statement.subjects([entry(second), *others, entry(first), entry(second)])
    assert found == sorted([uuid.UUID(first), uuid.UUID(second)])
    for wrong in (entry(first, "session"), entry(first, None), entry("all"), entry(None), entry([first])):
        with pytest.raises(HubError) as refused:
            statement.subjects([wrong])
        assert refused.value.code == "forbidden"
    many = [entry(str(uuid.uuid4())) for _ in range(statement.MAX_SUBJECTS + 1)]
    with pytest.raises(HubError) as refused:
        statement.subjects(many)
    assert refused.value.code == "request_invalid"
    assert len(statement.subjects(many[:-1])) == statement.MAX_SUBJECTS
    assert [statement.states(item) for item in ({"type": "agent_access"}, {"type": ["agent_access"]}, None)] == [
        True,
        False,
        False,
    ]
    # a browser session: an entry that states another kind is left to the log, one that names no agent is not
    assert statement.subjects([entry(first, "session"), entry(second)], other_kinds=True) == [uuid.UUID(second)]
    with pytest.raises(HubError) as refused:
        statement.subjects([entry("all")], other_kinds=True)
    assert refused.value.code == "forbidden"


# --- the person's own browser session (ADR-4749 group C): the same rule of the subject ------------------------------


def test_the_person_states_full_access_in_the_browser_without_a_step(scene: Scene) -> None:
    person = scene.person.id
    browser = scene.hub.browser(uuid.UUID(person))
    for subject in (scene.local.id, scene.hosted.id):
        status, answer = scene.state(subject, client=browser)
        assert status == 200, answer
    assert scene.kept() == ([(person,), (person,)], [], [])


def test_the_person_states_full_access_only_for_an_agent_the_hub_gives_it(scene: Scene) -> None:
    hub, person = scene.hub, scene.person
    revoked = connected(scene.desk, person)
    foreign = connected(scene.desk, scene.desk.scene.admin)
    execute(hub, "UPDATE hub.agent SET state = 'revoked', revoked_at = %s WHERE id = %s", hub.clock(), revoked.id)
    browser = hub.browser(uuid.UUID(person.id))
    refused = {
        "a revoked agent": revoked.id,
        "an agent made from a session of a task": scene.made.id,
        "another user's agent": foreign.id,
        "an agent the hub does not know": str(uuid.uuid4()),
    }
    for who, subject in refused.items():
        assert scene.state(subject, client=browser) == FORBIDDEN, who
    # one refused subject refuses the whole batch
    for subject in (scene.local.id, scene.made.id):
        scene.draft.add("agent_access", person, subject=subject, access="full")
    response = scene.draft.post(person, client=browser)
    scene.draft.drop_pending()
    assert (response.status_code, response.json()["error"]) == FORBIDDEN
    assert scene.kept() == ([], [], [])
    assert scene.state(scene.local.id, client=browser)[0] == 200


class Rows:
    """The hub's rows of agents as `statement` reads them, without a database: `(state, user, confirmed, kind)` by
    ID, and the statements asked."""

    def __init__(self, agents: dict[uuid.UUID, tuple[str, uuid.UUID, bool, str]]) -> None:
        self.agents, self.asked = agents, cast(list[str], [])

    def execute(self, query: str, params: tuple[Any, ...] = ()) -> SimpleNamespace:
        self.asked.append(query)
        row: tuple[Any, ...] | None = None
        if query == statement._SUBJECT:
            found = self.agents.get(params[0])
            row = None if found is None else found[:3]
        elif "FROM hub.agent a WHERE a.id" in query:
            found = self.agents.get(params[-1])
            row = None if found is None else (found[3],)
        return SimpleNamespace(fetchone=lambda: row)


def stated_in_the_browser(rows: Rows, user: uuid.UUID, subject: uuid.UUID, access: str = "full") -> str | None:
    """The refusal of `agent_access` for `subject` from a browser session of `user`, None when the hub takes it."""
    session = Principal(kind="session", key_id="s", principal_id=user, actor_kind="user")
    entry = {"body": {"type": "agent_access", "subject": str(subject), "access": access}}
    try:
        told = statement.taken(rows, session, [entry], datetime.now(UTC))  # type: ignore[arg-type]
    except HubError as error:
        return error.code
    assert told == []
    return None


def test_the_rule_of_the_subject_holds_for_a_browser_session_without_a_database() -> None:
    """The same cases as above, with rows given: a revoked agent, an agent made from a session of a task and another
    user's agent are refused, an active local agent of the user is taken."""
    user, other = uuid.uuid4(), uuid.uuid4()
    good, revoked, made, foreign, open_ = (uuid.uuid4() for _ in range(5))
    rows = Rows(
        {
            good: ("active", user, True, "full"),
            revoked: ("revoked", user, True, "full"),
            made: ("active", user, True, "session"),
            foreign: ("active", other, True, "full"),
            open_: ("active", user, False, "full"),
        }
    )
    assert stated_in_the_browser(rows, user, good) is None
    # the audit lock before the agent's row (`agents.fullaccess`, **Locks**)
    assert rows.asked[:2] == [WAIT_AUDIT_LOCK, statement._SUBJECT]
    refused = {"revoked": revoked, "made from a session": made, "foreign": foreign, "unconfirmed": open_}
    for who, subject in refused.items():
        assert stated_in_the_browser(rows, user, subject) == "forbidden", who
    assert stated_in_the_browser(rows, user, uuid.uuid4()) == "forbidden"
    # another kind is the log's to decide: no row is read for it
    rows.asked.clear()
    assert stated_in_the_browser(rows, user, revoked, "session") is None
    assert rows.asked == []
