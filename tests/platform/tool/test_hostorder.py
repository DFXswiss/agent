"""The gate of a person's laptop, set by the person's hosted orchestrator (ADR-5576).

The orchestrator signs an order with its own key (`hostorder.send`); the laptop verifies it against the person's own
certificate of that agent, applies it within its own bounds and names the agent in every entry (`hostorder.receive`).
An agent's `confirm off` ends after 480 minutes at the latest, the revocation removes exactly that agent's entries, and
the person's own settings stay as they are. Nobody else's order changes anything."""

from __future__ import annotations

import copy
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_platform import hostbridge, hostgate, hostorder, relay
from agent_platform.errors import PlatformError
from agent_platform.state import Home
from agent_runner.crypto import agent as agent_crypto
from agent_runner.crypto.encoding import format_time
from agent_runner.crypto.ids import uuid7
from agent_runner.crypto.keys import Identity

NOW = datetime(2027, 1, 2, 3, 0, 0, tzinfo=UTC)
TASK = "0193002d-0000-7000-8000-0000000000d6"
RELAY = {relay.RELAY_ENV: "/run/agent/relay.sock"}
LONGEST = timedelta(minutes=hostgate.MAX_PERMISSION_MINUTES)


class Person:
    """A person with the identity that certifies the person's agents."""

    def __init__(self) -> None:
        self.id = uuid7()
        self.identity = Identity.generate()

    def agent(self, home: Home, access: str = agent_crypto.ACCESS_FULL) -> Agent:
        return Agent(self, home, access)


class Agent:
    """An agent of a person as the tool holds it (`agent_platform.account.Account`), and its row of `GET
    /v1/me/agents` with the person's certificate for `access`."""

    def __init__(self, person: Person, home: Home, access: str) -> None:
        self.home = home
        self.user_id, self.agent_id = person.id, uuid7()
        self.agent = Identity.generate()
        self.user_pub = person.identity.public()
        self.listed: list[dict[str, Any]] = []
        self.calls: list[tuple[str, str, Any]] = []
        self.unreachable = False
        cert = agent_crypto.sign_cert(
            person.identity.sig,
            self.agent_id,
            self.agent.public(),
            person.id,
            1,
            version=agent_crypto.CERT_VERSION_ACCESS,
            access=access,
        )
        self.row = {"agent_id": self.agent_id, "state": "active", "pub": self.agent.public(), "cert": cert, "gen": 1}

    def call(self, method: str, path: str, body: object | None = None) -> dict[str, Any]:
        self.calls.append((method, path, body))
        if self.unreachable:
            raise PlatformError("hub_unreachable")
        if (method, path) == ("GET", "/v1/me/agents"):
            return {"agents": copy.deepcopy(self.listed)}
        return {"enabled": True, "seen_at": None, "online": True, "releases": []}


@pytest.fixture
def scene(tmp_path: Path) -> SimpleNamespace:
    """The person's laptop (its own agent), the person's hosted orchestrator, and who must not pass."""

    def home(name: str) -> Home:
        found = Home(tmp_path / name, "/nonexistent/security", keychain=False)
        found.ensure_dir()
        return found

    person, stranger = Person(), Person()
    laptop, orchestrator = person.agent(home("laptop")), person.agent(home("orchestrator"))
    laptop.listed = [laptop.row, orchestrator.row]
    return SimpleNamespace(
        person=person,
        laptop=laptop,
        orchestrator=orchestrator,
        second=person.agent(home("second")),
        session=person.agent(home("session"), agent_crypto.ACCESS_SESSION),
        stranger=stranger.agent(home("stranger")),
    )


def order(agent: Any, now: datetime = NOW, **fields: Any) -> dict[str, Any]:
    return hostorder.build(agent, fields, now)


def received(laptop: Any, *orders: Any, now: datetime = NOW) -> frozenset[str] | None:
    return hostorder.receive(laptop, {"enabled": True, "request": None, "gate": list(orders)}, now)


def test_the_orchestrator_switches_the_confirmation_off_for_480_minutes_at_most(scene: SimpleNamespace) -> None:
    laptop, orchestrator = scene.laptop, scene.orchestrator
    trusted = received(laptop, order(orchestrator, action="confirm", state="off"))
    assert trusted == frozenset({laptop.agent_id, orchestrator.agent_id})
    settings = hostgate.load(laptop.home)
    assert settings.confirm is True  # the person's own setting is not touched
    assert settings.agent_confirm == {
        "agent": orchestrator.agent_id,
        "granted": hostgate._time(NOW),
        "until": hostgate._time(NOW + LONGEST),
    }
    assert hostgate.asks(settings, NOW, trusted) is False
    assert hostgate.asks(settings, NOW + LONGEST - timedelta(seconds=1), trusted) is False
    assert hostgate.asks(settings, NOW + LONGEST, trusted) is True
    # a longer end in the file counts for nothing
    settings.agent_confirm["until"] = hostgate._time(NOW + LONGEST + timedelta(minutes=1))
    assert hostgate.asks(settings, NOW, trusted) is True
    # its `confirm on` ends it
    received(laptop, order(orchestrator, action="confirm", state="on"))
    assert hostgate.load(laptop.home).agent_confirm is None


def test_the_persons_own_confirm_off_has_no_end_and_no_order_changes_it(scene: SimpleNamespace) -> None:
    laptop = scene.laptop
    settings = hostgate.load(laptop.home)
    settings.confirm = False
    hostgate.save(laptop.home, settings)
    received(laptop, order(scene.orchestrator, action="confirm", state="on"))
    found = hostgate.load(laptop.home)
    assert (found.confirm, found.agent_confirm) == (False, None)
    assert hostgate.asks(found, NOW + timedelta(days=365)) is False


def test_a_permission_of_the_orchestrator_names_it_and_is_bounded(scene: SimpleNamespace) -> None:
    laptop, orchestrator = scene.laptop, scene.orchestrator
    allow = order(orchestrator, action="allow", task=TASK, category="shell", minutes=30)
    trusted = received(laptop, allow)
    [entry] = hostgate.load(laptop.home).permissions or []
    assert (entry["agent"], entry["task"], entry["category"]) == (orchestrator.agent_id, TASK, "shell")
    settings = hostgate.load(laptop.home)
    assert hostgate.permitted(settings, TASK, "host.exec", NOW, trusted) is True
    assert hostgate.permitted(settings, TASK, "host.exec", NOW + timedelta(minutes=30), trusted) is False
    # an order that names more than the laptop's bound sets nothing
    received(laptop, order(orchestrator, action="allow", task=TASK, category="files", minutes=481))
    assert [item["category"] for item in hostgate.load(laptop.home).permissions or []] == ["shell"]
    received(laptop, order(orchestrator, action="revoke", task=TASK))
    assert hostgate.load(laptop.home).permissions == []


def test_the_revocation_resets_exactly_the_entries_of_that_agent(scene: SimpleNamespace) -> None:
    laptop, orchestrator, second = scene.laptop, scene.orchestrator, scene.second
    laptop.listed = [laptop.row, orchestrator.row, second.row]
    other = "0193002d-0000-7000-8000-0000000000e1"
    received(
        laptop,
        order(orchestrator, action="confirm", state="off"),
        order(orchestrator, action="allow", task=TASK, category="shell", minutes=60),
        order(second, action="allow", task=other, category="files", minutes=60),
    )
    hostgate.permit(laptop.home, other, "browser", 60, NOW, agent=laptop.agent_id)
    assert len(hostgate.load(laptop.home).permissions or []) == 3
    # the person revokes the orchestrator: the hub no longer lists it as active
    laptop.listed = [laptop.row, {**orchestrator.row, "state": "revoked"}, second.row]
    trusted = received(laptop)
    assert trusted == frozenset({laptop.agent_id, second.agent_id})
    settings = hostgate.load(laptop.home)
    assert settings.agent_confirm is None
    assert sorted((item["agent"], item["category"]) for item in settings.permissions or []) == sorted(
        [(second.agent_id, "files"), (laptop.agent_id, "browser")]
    )
    assert hostgate.asks(settings, NOW, trusted) is True


def test_nobody_else_sets_the_gate(scene: SimpleNamespace) -> None:
    """A session's agent, another person's agent, a revoked agent, an altered, an ended and a repeated order."""
    laptop, orchestrator = scene.laptop, scene.orchestrator
    off: dict[str, Any] = {"action": "confirm", "state": "off"}
    laptop.listed = [laptop.row, orchestrator.row, scene.session.row, scene.stranger.row]
    altered = order(orchestrator, action="allow", task=TASK, category="shell", minutes=5)
    altered["order"]["minutes"] = 480
    for_another = order(orchestrator, **off)
    for_another["order"]["user"] = scene.stranger.user_id
    resigned = order(scene.stranger, **off)
    resigned["order"]["agent"] = orchestrator.agent_id  # another key under the orchestrator's name
    late = order(orchestrator, NOW - hostorder.LIFE - hostorder.SKEW - timedelta(seconds=1), **off)
    early = order(orchestrator, NOW + hostorder.SKEW + timedelta(seconds=1), **off)
    refused: list[Any] = [order(scene.session, **off), order(scene.stranger, **off), altered, for_another, resigned]
    refused += [late, early]
    refused += [{"order": None}, "text", {**order(orchestrator, **off), "sig": "x"}]
    received(laptop, *refused)
    assert hostgate.load(laptop.home).to_json() == {"confirm": True, "permissions": []}
    # a revoked agent: its order is signed well and still sets nothing
    laptop.listed = [laptop.row, {**orchestrator.row, "state": "revoked"}]
    received(laptop, order(orchestrator, **off))
    assert hostgate.load(laptop.home).agent_confirm is None
    # an order handed over again is applied once
    laptop.listed = [laptop.row, orchestrator.row]
    once = order(orchestrator, **off)
    received(laptop, once)
    received(laptop, order(orchestrator, action="confirm", state="on"))
    received(laptop, once)
    assert hostgate.load(laptop.home).agent_confirm is None


def test_a_certificate_the_hub_states_is_not_enough(scene: SimpleNamespace) -> None:
    """The laptop verifies the person's certificate itself: a row with another key, or with the certificate of an
    agent with the access of a session, names nobody who sets the gate."""
    laptop, orchestrator, session = scene.laptop, scene.orchestrator, scene.session
    forged = Identity.generate()
    laptop.listed = [{**orchestrator.row, "pub": forged.public()}, {**session.row, "cert": orchestrator.row["cert"]}]
    assert hostorder.agents(laptop) == {}
    laptop.listed = [orchestrator.row, {"agent_id": "x"}, "text", {**orchestrator.row, "cert": None}]
    assert list(hostorder.agents(laptop)) == [orchestrator.agent_id]


def test_with_the_persons_local_setting_no_order_is_taken(scene: SimpleNamespace) -> None:
    laptop, orchestrator = scene.laptop, scene.orchestrator
    assert hostgate.load(laptop.home).local_only is False  # off by default
    assert hostgate.set_local_only(laptop.home, True) == {"confirm": True, "permissions": [], "local_only": True}
    received(laptop, order(orchestrator, action="confirm", state="off"))
    assert hostgate.load(laptop.home).agent_confirm is None
    hostgate.set_local_only(laptop.home, False)
    received(laptop, order(orchestrator, action="confirm", state="off"))
    assert hostgate.load(laptop.home).agent_confirm is not None
    # the setting is the person's, on that computer: the command is refused in a session
    assert relay.refused_in_session(["host", "local", "off"]) is True
    context: Any = SimpleNamespace(environ={})
    assert hostbridge._local(laptop, SimpleNamespace(state="on"), context)["local_only"] is True


def test_a_hub_that_cannot_be_asked_resets_nothing_and_counts_no_agents_entry(scene: SimpleNamespace) -> None:
    laptop, orchestrator = scene.laptop, scene.orchestrator
    received(laptop, order(orchestrator, action="confirm", state="off"))
    before = hostgate.load(laptop.home).to_json()
    laptop.unreachable = True
    trusted = received(laptop)
    assert trusted == frozenset({laptop.agent_id})
    assert hostgate.load(laptop.home).to_json() == before  # nobody was refused and nothing was reset
    assert hostgate.asks(hostgate.load(laptop.home), NOW, trusted) is True
    laptop.unreachable = False
    assert hostgate.asks(hostgate.load(laptop.home), NOW, received(laptop)) is False


def test_a_gate_without_an_agents_entry_asks_nobody(scene: SimpleNamespace) -> None:
    laptop = scene.laptop
    assert received(laptop) is None
    hostgate.permit(laptop.home, TASK, "shell", 5, NOW, agent=laptop.agent_id)
    assert received(laptop) == frozenset({laptop.agent_id})
    assert laptop.calls == []


def test_the_commands_of_the_gate_in_the_orchestrators_session_send_an_order(
    scene: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """From the command to the laptop's gate: what `host confirm`, `host allow` and `host revoke` send in a session is
    what the laptop verifies and applies; nothing is set on the orchestrator's own computer."""
    laptop, orchestrator = scene.laptop, scene.orchestrator
    monkeypatch.setattr(hostbridge, "_now", lambda: NOW)
    context: Any = SimpleNamespace(environ=RELAY)
    allow = SimpleNamespace(task=TASK, category="files", minutes=20)
    too_long = SimpleNamespace(task=TASK, category="files", minutes=481)
    with relay.session_mode(RELAY):
        sent = [
            hostbridge._confirm(orchestrator, SimpleNamespace(state="off"), context),
            hostbridge._allow(orchestrator, allow, context),
        ]
        with pytest.raises(PlatformError) as refused:
            hostbridge._allow(orchestrator, too_long, context)
    assert refused.value.fields == {"reason": "minutes"}
    expires = format_time(NOW + hostorder.LIFE)
    assert [(found["sent"], found["online"], found["expires"]) for found in sent] == [(True, True, expires)] * 2
    messages = [body["gate"] for method, path, body in orchestrator.calls if (method, path) == ("PUT", "/v1/me/host")]
    assert len(messages) == 2
    assert not (orchestrator.home.path / hostgate.SETTINGS_FILE).exists()
    trusted = hostbridge.gate_orders(laptop, {"enabled": True, "request": None, "gate": messages})
    settings = hostgate.load(laptop.home)
    assert settings.agent_confirm is not None
    assert settings.agent_confirm["agent"] == orchestrator.agent_id
    assert hostgate.permitted(settings, TASK, "host.file", NOW, trusted) is True
    with relay.session_mode(RELAY):
        revoke = hostbridge._revoke(orchestrator, SimpleNamespace(task=None), context)
    assert revoke["order"]["action"] == "revoke"
    last = orchestrator.calls[-1][2]["gate"]
    hostbridge.gate_orders(laptop, {"enabled": True, "request": None, "gate": [last]})
    assert hostgate.load(laptop.home).permissions == []


def test_the_orchestrators_own_computer_takes_no_order(scene: SimpleNamespace) -> None:
    orchestrator = scene.orchestrator
    with relay.session_mode(RELAY):
        assert hostbridge.gate_orders(orchestrator, {"gate": [order(orchestrator, action="revoke")]}) is None
    assert orchestrator.calls == []


def test_the_gate_reads_what_it_wrote_and_refuses_a_damaged_file(scene: SimpleNamespace) -> None:
    home = scene.laptop.home
    hostgate.agent_confirm(home, scene.orchestrator.agent_id, True, 10, NOW)
    assert hostgate.agents_named(hostgate.load(home)) == {scene.orchestrator.agent_id}
    with pytest.raises(PlatformError):
        hostgate.agent_confirm(home, scene.orchestrator.agent_id, True, 481, NOW)
    for damaged in ('"agent_confirm": 1', '"local_only": 1'):
        text = '{"confirm": true, "permissions": [], ' + damaged + "}"
        (home.path / hostgate.SETTINGS_FILE).write_text(text, encoding="utf-8")
        with pytest.raises(PlatformError):
            hostgate.load(home)
