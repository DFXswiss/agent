"""The stage of the parity guard: two fresh hubs with the same scene, on which the same steps are played once by the
person and once by the person's own agent with full access, and the comparison of what they got and what the hub keeps.

`staged(by, as_agent)` runs a hub of its own (database, pool, app) with the scene of the credentials suites and an agent
of the person `by` (the organization's admin or the writer of its workgroup). The agent is paired on both sides, so the
two hubs differ in nothing but the caller: `Stage.actor`, whose writing requests are recorded with their answers.

`plain(...)` takes out of an answer or a stored row what differs between any two runs - IDs, times, keys, sealed bytes -
and what names the author (`ATTRIBUTION`). Everything else has to be equal. A person's ID stays visible as the label of
that person, so an agent's ID where the person's belongs is a difference.
"""

from __future__ import annotations

import dataclasses
import json
import re
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from functools import cache
from typing import Any, Literal

import httpx

from agent_core.record.connection import parse_connection_string
from agent_hub.config import load_config
from agent_hub.db.pool import open_pool
from tests.platform.hub import subscription_addresses
from tests.platform.hub.agents import route_parity_table as table
from tests.platform.hub.agents.conftest import clean_state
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
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.github.support import Studio
from tests.platform.hub.orgs.support import Actor, World
from tests.platform.hub.subscriptions.test_org_kas import _member_agent

Json = dict[str, Any]
Role = Literal["admin", "writer"]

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
    "task": frozenset({"opener_id"}),
    "vault_item": frozenset({"created_by", "policy_set_by", "revoked_by", "updated_by"}),
}
"""The same for columns of single tables. A column is named here only when nothing but the shown author follows from it
(the costs of a task opened by an agent are its person's, `agent_hub.costs.attribution`), so any other table whose
`created_by` holds the agent is a difference: rules may ask such a column for the person."""
VOLATILE = frozenset({"count_xid", "nonce", "rank", "rank_last", "xact"})
"""Fields that differ between two runs of one caller: random values, transaction IDs, places derived from an ID."""
OWN_TABLES = frozenset(
    {"agent", "audit_count", "audit_count_closed", "audit_prefix_count", "browser_session", "passkey", "request_nonce"}
)
"""Tables about the sign-in itself (when a key was used last, its nonces) and counts of audit rows by who acted."""
TOLD = "agent.account_change"
"""The notice that tells a person of a change their agent made (spec 11): only an agent's act has one."""

UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
TIME = re.compile(r"\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d(\.\d+)?(Z|[+-]\d\d(:?\d\d)?)?")
SEALED = re.compile(r"(\\x[0-9a-f]*|[A-Za-z0-9_+/=-]{22,})")
WORDS = re.compile(r"[a-z_-]+")


def plain(value: Any, names: Mapping[str, str]) -> Any:
    """`value` without what differs between two runs and without its author (module docstring)."""
    if isinstance(value, dict):
        # the header of a device request names its signer as `user`
        signer = {"user"} if "enc_alg" in value else set()
        return {
            text(key, names): plain(item, names)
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
    found = UUID.sub(lambda match: names.get(match.group(0), "<id>"), value)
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


class Recording(SignedClient):
    """A client that keeps its writing requests and their answers."""

    def __init__(self, client: SignedClient) -> None:
        super().__init__(client.base, client.auth)
        self.calls: list[Call] = []

    def request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        response = super().request(method, url, **kwargs)
        if method in table.WRITING:
            body = response.json() if response.content else None
            self.calls.append(Call(route_of(method, url.partition("?")[0]), response.status_code, body))
        return response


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
    names: dict[str, str] = field(default_factory=dict)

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
        authors = AUTHOR_COLUMNS.get(about, frozenset())
        names = {**self.names, self.agent.id: "<person>"} if about in own else self.names
        kept = {key: value for key, value in row.items() if key not in authors}
        if about != table_name and isinstance(row.get("old_values"), dict):
            kept["old_values"] = {key: value for key, value in row["old_values"].items() if key not in authors}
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
                kept = [shown for (row,) in rows if (shown := self._row(name, row, own)) is not None]
                if kept:
                    found[str(name)] = sorted(kept)
        return found


@contextmanager
def fresh_hub() -> Iterator[tuple[HubDatabase, HubHarness]]:
    """A running hub on a database of its own, built as the fixtures `hub_config`, `hub_pool` and `hub` build one."""
    with clean_state(), own_database(empty=False) as database:
        copy_template(database, migrated_template(database.admin_params))
        with database.connect(database.owner_role, autocommit=True) as connection:
            connection.execute(subscription_addresses.FIXTURES)
        pool = open_pool(parse_connection_string(database.writer_url), min_size=1, max_size=4)
        try:
            with contextmanager(start_hub)(load_config(hub_environ(database)), pool, FixedClock()) as hub:
                yield database, hub
        finally:
            pool.close()


@contextmanager
def staged(by: Role, *, as_agent: bool) -> Iterator[Stage]:
    """The stage with the person `by`, played by the person or by the person's agent."""
    with fresh_hub() as (database, hub):
        desk = Desk.build(World(hub))
        scene = desk.scene
        person: Actor = getattr(scene, by)
        agent = _member_agent(desk, person)
        caller = agent if as_agent else person
        client = Recording(caller.browser)
        actor = dataclasses.replace(caller, client=client)
        names = {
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
        yield Stage(database, desk, person, agent, actor, client, Studio(desk), names)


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
