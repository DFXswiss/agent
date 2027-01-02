"""The stage of the parity guard: fresh hubs with the same scene, on which the same steps are played once by the person
and once by each of the person's agents with full access, and the comparison of what they got and what the hub keeps.

`staged(by, side)` runs a hub of its own (database, pool, app) with the scene of the credentials suites, an agent of the
person `by` (the organization's admin or the writer of its workgroup), and the person's private organization with a task
and its main session. All of it is there on every side, so the hubs differ in nothing but the caller, `Stage.actor`,
whose writing requests are recorded with their answers: the person, the agent as the locally connected one, or the same
agent paired to that session as the hosted orchestrator.

With `others` every writing request of the caller is sent before by those who must not pass (`Others`): a revoked agent
of the person, another user's agent, and the agent of an ordinary session of the person.

`plain(...)` takes out of an answer or a stored row what differs between any two runs - IDs, times, keys, sealed bytes -
and what names the author (`ATTRIBUTION`). Everything else has to be equal. A person's ID stays visible as the label of
that person, so an agent's ID where the person's belongs is a difference.
"""

from __future__ import annotations

import dataclasses
import json
import re
import secrets
import uuid
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from functools import cache
from typing import Any, Literal

import httpx
import pytest

from agent_core.record.connection import parse_connection_string
from agent_hub.config import load_config
from agent_hub.db.pool import open_pool
from agent_hub.hostbridge import routes as hostbridge
from agent_hub.release import gate, trust
from tests.platform.hub import subscription_addresses
from tests.platform.hub.agents import route_parity_table as table
from tests.platform.hub.agents.conftest import clean_state
from tests.platform.hub.agents.route_parity_table import Role
from tests.platform.hub.agents.support import TestAgent, stored_agent
from tests.platform.hub.agents.test_orchestrator import execute, insert_session
from tests.platform.hub.conftest import (
    FixedClock,
    HubDatabase,
    HubHarness,
    SignedClient,
    copy_template,
    hub_environ,
    migrated_template,
    own_database,
    start_hub,
)
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.events.support import stored_org
from tests.platform.hub.github.support import Studio
from tests.platform.hub.orgs.support import Actor, OrgDraft, World
from tests.platform.hub.outbox.support import Outbox
from tests.platform.hub.subscriptions.test_org_kas import _member_agent
from tests.platform.hub.tasks.support import Desk as Tasks

Json = dict[str, Any]
Side = Literal["person", "local", "hosted"]
"""Who plays: the person, or one of the two agents with full access (`route_parity_table.AGENTS`)."""
PROFILE = '{"name": "orchestrator", "operations": [], "reads": "all"}'
"""The built-in profile of the hosted orchestrator's task (`agent_hub.agents.keys.resolve_agent`)."""

ATTRIBUTION = frozenset(
    {
        "agent",
        "agent_id",
        "author",
        "author_id",
        "author_kind",
        "by",
        "by_id",
        "via",
        "via_agent",
        "way",
        "wrapped_by",
        "wrapper_id",
        "wrapper_sig",
    }
)
"""The fields that say who wrote something, and through what (`way` of a working mode: the web or the tool, ADR-098):
they name the agent beside or in place of its person, as they should."""
AUTHOR_COLUMNS: Mapping[str, frozenset[str]] = {
    "community_epoch": frozenset({"created_by"}),
    "community_message": frozenset({"deleted_by"}),
    "rules_release": frozenset({"session_id"}),
    "task": frozenset({"opener_id"}),
    "vault_item": frozenset({"created_by", "policy_set_by", "revoked_by", "updated_by"}),
}
"""The same for columns of single tables. A column is named here only when nothing but the shown author follows from it
(the costs of a task opened by an agent are its person's, `agent_hub.costs.attribution`), so any other table whose
`created_by` holds the agent is a difference: rules may ask such a column for the person."""
AUTHOR_DETAILS: Mapping[str, frozenset[str]] = {
    "orchestration.lead": frozenset({"holder", "holder_agent"}),
    "orchestration.watch": frozenset({"holder", "holder_agent"}),
    "pr.rules_release": frozenset({"session_id"}),
    "credential.reveal": frozenset({"proof"}),
}
"""The same for the detail of single audit actions: the session of the orchestrator the act came through, which of
the person's orchestrators acted (`holder`, `agent_hub.orchestration.routes`; the person is none of them), and that an
agent proved the act with its own key (`proof`, ADR-4880), so the row is never read as the person's own."""
OWN_PROOF = "agent.proof"
"""The audit rows of an agent's own proof (`agent_hub.agents.proof`): only an agent's act has them, like `TOLD`."""
VOLATILE = frozenset({"count_xid", "nonce", "rank", "rank_last", "xact"})
"""Fields that differ between two runs of one caller: random values, transaction IDs, places derived from an ID."""
OWN_TABLES = frozenset(
    {
        "agent",
        "agent_proof",
        "audit_count",
        "audit_count_closed",
        "audit_prefix_count",
        "browser_session",
        "passkey",
        "request_nonce",
    }
)
"""Tables about the sign-in itself (when a key was used last, its nonces), the proofs of an agent's own key (ADR-4880:
the agent's answer where the person's request or passkey is the proof) and counts of audit rows by who acted."""
TOLD = "agent.account_change"
"""The notice that tells a person of a change their agent made (spec 11): only an agent's act has one."""

UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
TIME = re.compile(r"\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d(\.\d+)?(Z|[+-]\d\d(:?\d\d)?)?")
CLOCK = frozenset({"counted_at"})
"""Fields that hold a time of the database's clock as microseconds since 1970 (`agent_hub.push.store.counted`)."""
CLOCK_FROM, CLOCK_TO = 1_600_000_000_000_000, 4_000_000_000_000_000
"""The numbers such a field is read as a time for (September 2020 to October 2096): a zero, and a time in seconds,
milliseconds or nanoseconds, stays visible. Its mark is not the one of a time written as text, so the two differ."""
SEALED = re.compile(r"(\\x[0-9a-f]*|[A-Za-z0-9_+/=-]{22,})")
WORDS = re.compile(r"[a-z_-]+")
DRAWN = re.compile(
    r"SHA256:[A-Za-z0-9+/]{43}"
    r"|(?<=ssh-ed25519 )[A-Za-z0-9+/=]{22,}"
    r"|(?<=-----BEGIN SSH SIGNATURE-----\n)[A-Za-z0-9+/=\n]+(?=-----END SSH SIGNATURE-----)"
    r"|(?<=\nnonce )[0-9a-f]{32}"
)
"""What a run draws anew inside a longer text: the fingerprint and the body of an SSH key, an SSH signature, and the
nonce line of a release text."""


def plain(value: Any, names: Mapping[str, str]) -> Any:
    """`value` without what differs between two runs and without its author (module docstring)."""
    if isinstance(value, dict):
        # the header of a device request names its signer as `user`
        signer = {"user"} if "enc_alg" in value else set()
        return {
            text(key, names): "<microseconds>"
            if key in CLOCK and isinstance(item, int) and CLOCK_FROM <= item < CLOCK_TO
            else plain(item, names)
            for key, item in sorted(value.items())
            if key not in ATTRIBUTION and key not in VOLATILE and key not in signer
        }
    if isinstance(value, list):
        return [plain(item, names) for item in value]
    if isinstance(value, str):
        return text(value, names)
    return value


def text(value: str, names: Mapping[str, str]) -> Any:
    if value[:1] in ("{", "["):
        try:
            return plain(json.loads(value), names)
        except ValueError:
            pass
    found = DRAWN.sub("<sealed>", value)
    found = UUID.sub(lambda match: names.get(match.group(0), "<id>"), found)
    found = TIME.sub("<time>", found)
    if found == value and SEALED.fullmatch(value) and not WORDS.fullmatch(value):
        return "<sealed>"
    return found


@dataclass(frozen=True)
class Call:
    """One recorded writing request: its route, and the answer."""

    route: str
    status: int
    body: Any

    def told(self, names: Mapping[str, str]) -> tuple[str, int, Any]:
        return self.route, self.status, plain(self.body, names)


@cache
def _patterns() -> list[tuple[str, re.Pattern[str]]]:
    """Every registered writing route with the pattern of its paths; a route with fewer parameters comes first, so a
    fixed path is never taken for a parameter."""
    routes = sorted((route for route, _auth in table.registered()), key=lambda route: (route.count("{"), route))
    return [(route, re.compile("[^/]+".join(map(re.escape, re.split(r"\{[^}]*\}", route))))) for route in routes]


def route_of(method: str, path: str) -> str:
    wanted = f"{method} {path}"
    return next((route for route, pattern in _patterns() if pattern.fullmatch(wanted)), wanted)


@dataclass
class Others:
    """The callers that must not pass where the person and the person's agents do, and what they passed."""

    revoked: SignedClient
    another: SignedClient
    session: SignedClient
    session_refused: bool = False
    """Whether every request of the steps is one the agent of an ordinary session is refused."""
    passed: list[str] = field(default_factory=list)

    def send(self, method: str, url: str, kwargs: Mapping[str, Any]) -> None:
        """The request of the caller, sent by each of the others; who passes is kept in `passed`."""
        route = route_of(method, url.partition("?")[0])
        sent = {**kwargs, "extensions": {**(kwargs.get("extensions") or {}), "contract": False}}
        refused = self.revoked.request(method, url, **sent)
        if refused.status_code != 401 or refused.json().get("error") != "key_revoked":
            self.passed.append(f"{route}: {refused.status_code} for a revoked agent")
        tried = {} if route in table.OWN_ACCOUNT else {"another user's agent": self.another}
        if self.session_refused:
            tried["the agent of a session"] = self.session
        for who, client in tried.items():
            answer = client.request(method, url, **sent)
            if answer.status_code < 400:
                self.passed.append(f"{route}: {answer.status_code} for {who}")


class Recording(SignedClient):
    """A client that keeps its writing requests and their answers; `others` send each of them first."""

    def __init__(self, client: SignedClient, others: Others | None = None, calls: list[Call] | None = None) -> None:
        super().__init__(client.base, client.auth)
        self.calls: list[Call] = [] if calls is None else calls
        self.others = others

    def request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        if self.others is not None and method in table.WRITING:
            self.others.send(method, url, kwargs)
        response = super().request(method, url, **kwargs)
        if method in table.WRITING:
            body = response.json() if response.content else None
            self.calls.append(Call(route_of(method, url.partition("?")[0]), response.status_code, body))
        return response


def _without_own_proofs(rows: list[Any]) -> list[Any]:
    """The audit rows without those of an agent's own proof (`OWN_PROOF`), each row's place in the chain (`seq`)
    counted without them: the rows of the act itself then stand where the person's stand."""
    kept, place = [], 0
    for (row,) in sorted(rows, key=lambda found: int(found[0]["seq"])):
        if row.get("action") == OWN_PROOF:
            continue
        place += 1
        kept.append(({**row, "seq": place},))
    return kept


@dataclass
class Stage:
    """A running hub, its scene, the person and the one who acts (module docstring)."""

    database: HubDatabase
    desk: Desk
    person: Actor
    agent: Actor
    actor: Actor
    client: Recording
    studio: Studio
    private: OrgDraft
    """The person's private organization, in which the hosted orchestrator's session runs."""
    session: str
    """The main session of the private organization the hosted orchestrator is paired to."""
    names: dict[str, str] = field(default_factory=dict)

    @property
    def checkpoints(self) -> Checkpoints:
        """The scene as the suites of the merge requests, the releases and the persons' acts take it."""
        return Checkpoints(Outbox(Tasks(self.scene), self.desk.fleet))

    def also(self, client: SignedClient) -> Recording:
        """Another browser session of the person, recorded like the first."""
        return Recording(client, self.client.others, self.client.calls)

    @property
    def hub(self) -> HubHarness:
        return self.desk.hub

    @property
    def scene(self) -> Any:
        return self.desk.scene

    @property
    def world(self) -> World:
        return self.desk.world

    @property
    def as_agent(self) -> bool:
        return self.actor.kind == "agent"

    def answers(self) -> list[tuple[str, int, Any]]:
        return [call.told(self.names) for call in self.client.calls]

    def _row(self, table_name: str, row: Json, own: frozenset[str]) -> str | None:
        """One row, plain; None for what is about the sign-in itself or tells the person of an act of the agent."""
        about = str(row["table_name"]) if table_name == "row_history" else table_name
        if about in OWN_TABLES or (about == "notification" and row.get("kind") == TOLD):
            return None
        if about == "audit" and row.get("action") == OWN_PROOF:
            return None
        authors = AUTHOR_COLUMNS.get(about, frozenset())
        names = {**self.names, self.agent.id: "<person>"} if about in own else self.names
        kept = {key: value for key, value in row.items() if key not in authors}
        if about != table_name and isinstance(row.get("old_values"), dict):
            kept["old_values"] = {key: value for key, value in row["old_values"].items() if key not in authors}
        if about == "audit" and (through := AUTHOR_DETAILS.get(str(row.get("action")))):
            kept["detail"] = {key: value for key, value in row["detail"].items() if key not in through}
        return json.dumps(plain(kept, names), sort_keys=True)

    def state(self, own: frozenset[str] = frozenset()) -> dict[str, list[str]]:
        """Every row of every table of the hub, plain, in an order of its own: `{table: rows}`, empty tables left
        out. In the tables `own` the agent stands for itself by design, and its ID is read as the person's."""
        found = {}
        with self.database.connect(self.database.owner_role, autocommit=True) as connection:
            tables = connection.execute(
                "SELECT table_name FROM information_schema.tables WHERE table_schema = 'hub' AND table_type ="
                " 'BASE TABLE' ORDER BY table_name"
            ).fetchall()
            for (name,) in tables:
                if name in OWN_TABLES:
                    continue
                rows = connection.execute(f'SELECT row_to_json(t) FROM hub."{name}" t').fetchall()
                if name == "audit":
                    rows = _without_own_proofs(rows)
                kept = [shown for (row,) in rows if (shown := self._row(name, row, own)) is not None]
                if kept:
                    found[str(name)] = sorted(kept)
        return found


@contextmanager
def fresh_hub() -> Iterator[tuple[HubDatabase, HubHarness]]:
    """A running hub on a database of its own, built as the fixtures `hub_config`, `hub_pool` and `hub` build one. A
    long poll with nothing to tell is answered at once."""
    with clean_state(), pytest.MonkeyPatch.context() as patched, own_database(empty=False) as database:
        patched.setattr(hostbridge, "HOLD", 0.0)
        copy_template(database, migrated_template(database.admin_params))
        with database.connect(database.owner_role, autocommit=True) as connection:
            connection.execute(subscription_addresses.FIXTURES)
        pool = open_pool(parse_connection_string(database.writer_url), min_size=1, max_size=4)
        try:
            with contextmanager(start_hub)(load_config(hub_environ(database)), pool, FixedClock()) as hub:
                yield database, hub
        finally:
            pool.close()
            gate.forget()
            trust.install(None)


def paired(hub: HubHarness, agent_id: object, session: str) -> None:
    """The agent belongs to the session: the hosted orchestrator when the session's task has its profile, else the
    agent of an ordinary session."""
    execute(
        hub,
        "UPDATE hub.agent SET session_id = %s, device_id = (SELECT device_id FROM hub.session WHERE id = %s),"
        " device_sig = %s WHERE id = %s",
        *(session, session, secrets.token_bytes(64), str(agent_id)),
    )


def session_agent(hub: HubHarness, person: Actor, private: OrgDraft, device: Actor) -> TestAgent:
    """An agent of the person paired to an ordinary session of the person's own private organization."""
    _task, session = insert_session(hub, private, person, device)
    agent = stored_agent(hub, uuid.UUID(person.id))
    paired(hub, agent.agent_id, session)
    return agent


@contextmanager
def staged(by: Role, side: Side, *, others: bool = False) -> Iterator[Stage]:
    """The stage with the person `by`, played by the person or by one of the person's agents; `others`: with those who
    must not pass (module docstring)."""
    with fresh_hub() as (database, hub):
        desk = Desk.build(World(hub))
        scene = desk.scene
        person: Actor = getattr(scene, by)
        agent = _member_agent(desk, person)
        private, platform = stored_org(desk.world, person, private=True), desk.world.device("platform")
        task, session = insert_session(hub, private, person, platform)
        execute(hub, "UPDATE hub.task SET agent_profile = %s::jsonb WHERE id = %s", PROFILE, task)
        if side == "hosted":
            paired(hub, agent.id, session)
        kept_out = None
        if others:
            kept_out = Others(
                stored_agent(hub, uuid.UUID(person.id), state="revoked").client(hub),
                stored_agent(hub, uuid.UUID(scene.stranger.id)).client(hub),
                session_agent(hub, person, private, platform).client(hub),
            )
        caller = person if side == "person" else agent
        client = Recording(caller.browser, kept_out)
        actor = dataclasses.replace(caller, client=client)
        names = {
            private.id: "<private org>",
            private.default_wg: "<private wg>",
            scene.org: "<org>",
            scene.wg: "<wg>",
            scene.draft.default_wg: "<default wg>",
            person.id: "<person>",
            agent.id: "<agent>",
            **{
                other.id: f"<{label}>"
                for label, other in (
                    ("admin", scene.admin),
                    ("writer", scene.writer),
                    ("reader", scene.reader),
                    ("stranger", scene.stranger),
                    ("device", scene.device),
                    ("other device", scene.other_device),
                )
                if other.id != person.id
            },
        }
        yield Stage(database, desk, person, agent, actor, client, Studio(desk), private, session, names)


class Unequal(AssertionError):
    """The person's agent got another answer than the person, or the hub keeps something else after it."""


def compare_state(person: Mapping[str, list[str]], agent: Mapping[str, list[str]]) -> list[str]:
    """What the two hubs keep differently, one line per row."""
    found = []
    for name in sorted({*person, *agent}):
        left, right = list(person.get(name, [])), list(agent.get(name, []))
        for row in list(left):
            if row in right:
                left.remove(row)
                right.remove(row)
        found += [f"{name}: only after the person: {row}" for row in left]
        found += [f"{name}: only after the agent: {row}" for row in right]
    return found
