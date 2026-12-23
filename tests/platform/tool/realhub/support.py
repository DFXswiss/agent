"""The real hub for the agent tool (11-agent-access.md section 10): `agent_hub` on the test PostgreSQL, served by
uvicorn on a loopback port, with the hub suites' harness (`tests/platform/hub/conftest.py`) for what a person's
browser and the operator do.

The tool talks to the served app over real HTTP (`agent_platform.cli.run`); the harness app (its test client) plays
the browser and the operator on the same database and keys. The hub's public URL is `http://localhost:<port>` (the
hub wants a DNS name; the tool accepts plain `http` only for a loopback hub) and the server listens on both loopback
addresses, so the name resolves to it either way. The hub runs on the system clock: the tool signs with the real time.

What a browser does is done here as the web client does it:

- `person`: a registered identity with a browser session, its private organization and the credential key `CK_1`
  (the `cred` epoch as the registration stores it and the user's self-wrap, `POST /v1/wraps`);
- `pair` / `remote_pair`: the confirmation `POST /v1/me/agents` from the pairing-tagged sign-in session in the form
  of ADR-082 section 2 (`confirmation`): the certificate of the generation the hub names, the user's public keys
  sealed to the agent under `r`, per organization of the user an `agent_add` batch with the wraps of every epoch the
  browser holds (built from the logs and wraps the hub serves to the person's browser, `agent_platform.batch`), the
  `CK` wraps; then the loopback handover (`POST /agent-pairing` to the tool) or, for a remote pairing,
  `handover_ct` and the return code the page shows;
- `ring`: every scope key ever wrapped for a person (`GET /v1/wraps` of its tool), as that person could unwrap it.
"""

from __future__ import annotations

import contextlib
import dataclasses
import secrets
import socket
import threading
import time
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psycopg
import uvicorn
from psycopg_pool import ConnectionPool

from agent_core.record.connection import parse_connection_string
from agent_hub import features, signals
from agent_hub.app import create_app
from agent_hub.cli import HubServer
from agent_hub.config import load_config
from agent_hub.crypto import agent as agent_format
from agent_hub.crypto import wrap as wrap_format
from agent_hub.crypto.encoding import b64u_decode, b64u_encode
from agent_hub.crypto.errors import CryptoError
from agent_hub.crypto.event import open_event
from agent_hub.db.pool import open_pool
from agent_hub.features import Switches
from agent_hub.stream.publish import LIVE
from agent_hub.stream.service import service_of
from agent_platform.batch import build_batch
from agent_runner.crypto.encoding import format_time
from agent_runner.crypto.keys import Identity as RunnerIdentity
from agent_runner.crypto.log.platform import verify_platform_log
from agent_runner.crypto.log.verify import verify_log
from tests.platform.hub.agents.support import gesture_client
from tests.platform.hub.conftest import (
    FixedClock,
    HubDatabase,
    HubHarness,
    hub_environ,
    raw_public,
    root_private_key,
    start_hub,
)
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.orgs.support import Actor, World
from tests.platform.tool.conftest import PairRun, Tool, fragment, make_tool, opened_redirect, post_form

ROOT_KEY = b64u_encode(raw_public(root_private_key()))
Ring = dict[tuple[str, str, int], bytes]
STEP_CONFIRMATION_OFF = Switches(features.LOCAL, frozenset(features.FEATURES) - {features.STEP_CONFIRMATION})
"""Every feature on but `step_confirmation` (ADR-1750 gap G1): for a test whose subject is another step than the
person's confirmation, where the tool would wait for a decision nobody gives (`test_step_confirmation_realhub.py`
holds the confirmation itself)."""


class SystemClock(FixedClock):
    """The real time in milliseconds (the tool signs its requests with the real time)."""

    def __call__(self) -> datetime:
        now = datetime.now(UTC)
        return now.replace(microsecond=now.microsecond // 1000 * 1000)

    def advance(self, seconds: float) -> datetime:
        raise AssertionError("the real hub runs on the system clock")


def loopback_sockets() -> list[socket.socket]:
    """Listening sockets of one port on 127.0.0.1 and, where the system has it, on ::1."""
    first = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    first.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    first.bind(("127.0.0.1", 0))
    port = int(first.getsockname()[1])
    found = [first]
    with contextlib.suppress(OSError):
        second = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
        try:
            second.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
            second.bind(("::1", port))
        except OSError:
            second.close()
            raise
        found.append(second)
    for item in found:
        item.listen(64)
        item.setblocking(False)
    return found


@dataclass
class RealHub:
    """The served hub, the harness on the same database and the actors of one test."""

    harness: HubHarness
    origin: str
    root: Path
    world: World = field(init=False)
    fleet: Fleet = field(init=False)

    def __post_init__(self) -> None:
        self.world = World(self.harness)
        self.fleet = Fleet(self.world)


@contextlib.contextmanager
def real_hub(database: HubDatabase, root: Path, switches: Switches | None = None) -> Iterator[RealHub]:
    """The hub app served on both loopback addresses next to a harness app (browser, operator); `switches` replace the
    feature switches of its environment."""
    sockets = loopback_sockets()
    port = int(sockets[0].getsockname()[1])
    origin = f"http://localhost:{port}"
    config = load_config(hub_environ(database, AGENT_HUB_PUBLIC_URL=origin))
    if switches is not None:
        config = dataclasses.replace(config, features=switches)
    pool: ConnectionPool[psycopg.Connection[Any]] = open_pool(
        parse_connection_string(database.writer_url), min_size=1, max_size=8
    )
    clock = SystemClock()
    try:
        with contextlib.contextmanager(start_hub)(config, pool, clock) as harness:
            harness_service = service_of(harness.app)
            if harness_service is not None:
                LIVE.detach(harness_service)
            subscribers = dict(signals.subscribers())
            app = create_app(config, pool=pool, clock=clock, resolvers=harness.keys.resolvers(), run_jobs=False)
            signals.configure(subscribers)
            settings = uvicorn.Config(app, lifespan="on", log_level="warning", ws_ping_interval=None)
            server = HubServer(settings, app)
            thread = threading.Thread(target=lambda: server.run(sockets=sockets), daemon=True)
            thread.start()
            deadline = time.monotonic() + 20
            while not server.started and time.monotonic() < deadline and thread.is_alive():
                time.sleep(0.02)
            assert server.started, "the hub did not start"
            try:
                yield RealHub(harness, origin, root)
            finally:
                server.should_exit = True
                thread.join(20)
    finally:
        for item in sockets:
            item.close()
        pool.close()


# --- people and their computers ---


@dataclass
class Person:
    """A registered user and the tool on its own computer."""

    actor: Actor
    tool: Tool
    cred_key: bytes
    agent_id: str = ""
    """The person's agent once paired (it signs with its own key, ADR-082)."""
    agent_sig: bytes = b""

    @property
    def id(self) -> str:
        return self.actor.id


def person(real: RealHub, name: str) -> Person:
    """A registered user with its private organization (registered through a platform invitation), `CK_1` (epoch
    and self-wrap) and a computer of its own (not paired yet)."""
    actor = real.world.user()
    real.world.private_org(actor)
    key = secrets.token_bytes(32)
    with real.harness.pool.connection() as connection, connection.transaction():
        connection.execute(
            "INSERT INTO hub.scope_epoch (scope, scope_id, epoch, created_at) VALUES ('cred', %s, 1, %s)",
            (actor.id, real.harness.clock()),
        )
    fields: dict[str, Any] = {"scope": "cred", "scope_id": actor.id, "epoch": 1, "recipient": actor.id}
    sealed = wrap_format.wrap_key(actor.identity.kem_public(), **fields, key=key)
    signature = wrap_format.sign_wrap(actor.identity.sig, **fields, wrap=sealed)
    wrap = {"scope": "cred", "scope_id": actor.id, "epoch": 1, "recipient_id": actor.id, "wrap": sealed}
    answer = actor.browser.post("/v1/wraps", json={"wraps": [{**wrap, "sig": signature}]})
    assert answer.json() == {"stored": 1, "ignored": 0}, answer.text
    return Person(actor, make_tool(real.root / name.lower()), key)


def _pairing_keys(real: RealHub, pairing_id: str) -> tuple[bytes, bytes, dict[str, Any]]:
    """The agent keys of an open pairing as the page reads them (`GET /v1/agent-pairings/{id}`)."""
    answer = real.harness.anon.get(f"/v1/agent-pairings/{pairing_id}").json()
    return b64u_decode(answer["pub"]["kem"], 32), b64u_decode(answer["pub"]["sig"], 32), answer


def browser_ring(real: RealHub, who: Person) -> tuple[Ring, dict[int, bytes]]:
    """The scope keys and `CK` epochs of the person's browser: every wrap to the person, unwrapped."""
    scopes: Ring = {}
    cred: dict[int, bytes] = {}
    for item in who.actor.browser.get("/v1/wraps").json()["wraps"]:
        if item["recipient_id"] != who.id:
            continue
        slot = (str(item["scope"]), str(item["scope_id"]), int(item["epoch"]))
        key = wrap_format.unwrap_key(
            who.actor.identity.kem, scope=slot[0], scope_id=slot[1], epoch=slot[2], recipient=who.id, wrap=item["wrap"]
        )
        if slot[0] == "cred":
            cred[slot[2]] = key
        else:
            scopes[slot] = key
    return scopes, cred


def _batches(real: RealHub, who: Person, add: dict[str, object]) -> list[dict[str, Any]]:
    """One `agent_add` batch per organization of the person, as its browser builds it from the served logs."""
    answer = who.actor.browser.get("/v1/platform/log?limit=1000")
    entries = [item["entry"] for item in answer.json()["entries"]] if answer.status_code == 200 else []
    platform = verify_platform_log(entries, ROOT_KEY).state if entries else None
    held, _cred = browser_ring(real, who)
    batches = []
    for item in who.actor.browser.get("/v1/me").json()["orgs"]:
        org = str(item["org_id"])
        page = who.actor.browser.get(f"/v1/orgs/{org}/log?limit=1000").json()
        served = [entry["entry"] for entry in page["entries"]]
        log = verify_log(served, served[0]["body"]["pub"]["sig"], platform=platform)
        ring = {slot: key for slot, key in held.items() if slot[1] == org or slot[1] in log.state.workgroups}
        built = build_batch(
            log,
            org=org,
            author=who.id,
            identity=RunnerIdentity(who.actor.identity.kem, who.actor.identity.sig),
            fields=[add],
            ts=format_time(datetime.now(UTC)),
            held=ring,
            platform=platform,
            held_only=True,
        )
        batches.append({"org": org, "expected_seq": built.expected_seq, "entries": built.entries, "wraps": built.wraps})
    return batches


def confirmation(real: RealHub, who: Person, pairing_id: str, secret: bytes) -> dict[str, Any]:
    """The body of `POST /v1/me/agents` in the form of ADR-082 section 2 (module docstring)."""
    answer = who.actor.browser.get(f"/v1/agent-pairings/{pairing_id}").json()
    gen, pub = int(answer["gen"]), dict(answer["pub"])
    kem = b64u_decode(pub["kem"], 32)
    user = who.id
    cert = agent_format.sign_cert(who.actor.identity.sig, pairing_id, pub, user, gen)
    # added next to the person's other agents, as every client writes it since ADR-432
    add = {"type": "agent_add", "subject": pairing_id, "user": user, "pub": pub, "gen": gen, "cert": cert}
    add["alongside"] = True
    _held, cred = browser_ring(real, who)
    cred_wraps = []
    for epoch, key in sorted(cred.items()):
        fields: dict[str, Any] = {"scope": "cred", "scope_id": user, "epoch": epoch, "recipient": pairing_id}
        sealed = wrap_format.wrap_key(kem, **fields, key=key)
        signature = wrap_format.sign_wrap(who.actor.identity.sig, **fields, wrap=sealed)
        cred_wraps.append(
            {
                "scope": "cred",
                "scope_id": user,
                "epoch": epoch,
                "recipient_id": pairing_id,
                "wrap": sealed,
                "sig": signature,
            }
        )
    claim = agent_format.claim(secret, pairing_id, user)
    return {
        "pairing_id": pairing_id,
        "label_ct": agent_format.seal_label(
            who.actor.identity.kem_public(), pairing_id, user, {"name": "Claude Code", "host": "mac"}
        ),
        "claim_hash": b64u_encode(agent_format.claim_hash(claim)),
        "gen": gen,
        "cert": cert,
        "user_ct": agent_format.seal_user(
            kem, secret, pairing_id, user, user_pub=who.actor.identity.public(), cert=cert
        ),
        "batches": _batches(real, who, add),
        "cred_wraps": cred_wraps,
    }


def _confirm(real: RealHub, who: Person, pairing_id: str, body: dict[str, Any]) -> None:
    """The confirmation from the sign-in session the pairing tagged (the passkey gesture)."""
    session = gesture_client(real.harness, uuid.UUID(who.id), uuid.UUID(pairing_id))
    response = session.post("/v1/me/agents", json=body)
    assert response.json() == {"agent_id": pairing_id}, response.text


def pair(real: RealHub, who: Person, *extra: str) -> dict[str, Any]:
    """`pair` (with the options `extra`) on the person's computer, confirmed in its browser with the loopback
    handover."""
    seen = len(who.tool.opened())
    run = PairRun(threading.Thread(target=lambda: None))

    def target() -> None:
        code, document = who.tool.run("pair", "--hub", real.origin, "--name", "Claude Code", "--host", "mac", *extra)
        run.result.update(document, rc=code)

    run.thread = threading.Thread(target=target, daemon=True)
    run.thread.start()
    link = fragment(opened_redirect(who.tool, seen, 30)[1])
    pairing_id = link["p"]
    kem, sig, _answer = _pairing_keys(real, pairing_id)
    assert link["f"] == agent_format.fingerprint(kem, sig)  # the page shows the fingerprint of the hub's keys
    who.agent_id, who.agent_sig = pairing_id, sig
    secret = secrets.token_bytes(32)
    _confirm(real, who, pairing_id, confirmation(real, who, pairing_id, secret))
    handover = {"p": pairing_id, "r": b64u_encode(secret), "k": ROOT_KEY, "u": who.id}
    status, headers = post_form(int(link["c"]), handover)
    assert (status, headers["Location"]) == (303, f"{real.origin}/settings?agent=connected")
    result = run.join()
    assert result["ok"] is True, result
    return result


def confirm_remote(real: RealHub, who: Person, pairing_id: str, code: str) -> str:
    """The page of a remote pairing: the agent code the user types must be the one the page derives from the hub's
    pairing, then the confirmation with `handover_ct`; the return code the page shows."""
    kem, sig, answer = _pairing_keys(real, pairing_id)
    nonce = b64u_decode(answer["nonce"], agent_format.NONCE_BYTES)
    derived = agent_format.agent_code(pairing_id, agent_format.fingerprint(kem, sig), nonce, real.origin)
    assert agent_format.format_code(derived) == code
    secret = secrets.token_bytes(32)
    body = confirmation(real, who, pairing_id, secret)
    body["handover_ct"] = agent_format.seal_handover(kem, pairing_id, who.id, secret, ROOT_KEY)
    _confirm(real, who, pairing_id, body)
    return agent_format.format_code(agent_format.return_code(secret, pairing_id, who.id))


def online(real: RealHub, device: Actor) -> None:
    """The device holds its live channel: a presence row with a fresh heartbeat. The hub prefers only an online device
    for a sign-in (`GET /v1/me/devices?purpose=...`, 03-api.md section 4.1), and the tool sends its request to that
    one."""
    now = real.harness.clock()
    real.fleet.execute(
        "INSERT INTO hub.device_presence (device_id, hub_instance, connected_at, last_heartbeat_at)"
        " VALUES (%s, 'test', %s, %s) ON CONFLICT (device_id) DO UPDATE SET last_heartbeat_at = EXCLUDED"
        ".last_heartbeat_at, disconnected_at = NULL",
        device.id,
        now,
        now,
    )


def run_ok(tool: Tool, *argv: str, stdin: str = "") -> dict[str, Any]:
    code, document = tool.run(*argv, stdin=stdin)
    assert (code, document["ok"]) == (0, True), document
    return document


# --- keys a person holds ---


def ring(who: Person) -> Ring:
    """Every org and workgroup key wrapped for the person (what its browser reads, `GET /v1/wraps`), unwrapped with
    its identity."""
    found: Ring = {}
    for item in who.actor.browser.get("/v1/wraps").json()["wraps"]:
        if item["recipient_id"] != who.id or item["scope"] == "cred":
            continue
        slot = (str(item["scope"]), str(item["scope_id"]), int(item["epoch"]))
        found[slot] = wrap_format.unwrap_key(
            who.actor.identity.kem,
            scope=slot[0],
            scope_id=slot[1],
            epoch=slot[2],
            recipient=who.id,
            wrap=str(item["wrap"]),
        )
    return found


def opens(keys: Ring, event: dict[str, Any], author: Person) -> bool:
    """Whether any key of `keys` opens the event the person's agent wrote."""
    for key in keys.values():
        try:
            open_event(key, event, author.agent_sig)
        except CryptoError:
            continue
        return True
    return False


def stored_event(reader: Person, scope_id: str, scope_seq: int) -> dict[str, Any]:
    """The stored event at `scope_seq` of a scope, as the hub serves it to `reader`."""
    answer = run_ok(reader.tool, "api", "GET", f"/v1/scopes/{scope_id}/events?after={scope_seq - 1}&limit=1")
    item = answer["answer"]["events"][0]
    assert item["scope_seq"] == scope_seq
    event: dict[str, Any] = item["event"]
    return event
