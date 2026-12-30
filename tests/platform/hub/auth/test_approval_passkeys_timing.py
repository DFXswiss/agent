"""U-HUB-passkeys (approval, timing, ADR-1191, ADR-849 section 5): every call this pull request adds or changes answers
within the maximum in the hub's process, on a real PostgreSQL, at a volume above production's: 100,000 sign-in passkeys
and 100,000 approval passkeys of other users, 100,000 used ceremonies, and for the measured user 19 active approval
passkeys (one below `PER_USER`) besides those the measured calls add. The list is also measured at its limit: with 160
active sign-in passkeys of the measured user: the largest page of 100 with the oldest key named by `first`, and the page
after it, which reads both kinds (ADR-849 section 5 as amended on 2026-12-26). Each of the two reads and checks its own
rows only, so a page of 100 is the most work a request can ask for; the sign-in passkeys are removed again before the
other routes.

Measured: the four routes of the approval passkeys; `POST /v1/passkeys/register/finish` on each path of its changed
`_insert_passkey` (a further passkey, a first registration through an invitation, the passkey of a recovery); and
`DELETE /v1/me/registration`, whose release (`jobs.USER_ROWS`) now deletes approval passkeys (three per withdrawn
registration); since #1680, which stores their new ceremony in the commit of the proof, also
`POST /v1/passkeys/register/begin` with `add` and `POST /v1/recovery/finish` with a valid proof of the measured user.

Each call is measured as ADR-1191 section 2 says, by a timer around the hub app's whole ASGI stack (`Timer`, as in
`tests/platform/hub/autofix/test_autofix_timing.py`): from the hand-over of the request to the app to the hand-over of
the answer's last byte, so the signature and rights check, the worker thread, the read log and audit, every statement
and the encoding are inside; the test client's own work is not. The bound is the rule's own (ADR-1191 section 1): every
one of the `CALLS` measured calls of each route, its slowest, stays below the maximum. The 99th percentile and the
median are printed only as an aid for reports. `WARM` calls of each route first, then a full collection of the garbage
of the seeding (`gc.collect`), the same timer for every call. The figures leave those first calls out, the bound does
not: every request since the timer is in place stays below it (`Timer.over`), also what a call needs beforehand.

What a call needs beforehand - the fresh proof of a sign-in passkey (`POST /v1/me/recovery/begin` and its assertion),
the begin of a registration and the authenticator's `create`, or an approval passkey to retire - is made before each
call and outside its figure (`Bench.resets`); the figure then is of exactly the one measured request. The registrations
lift `PER_USER`, so the quota read covers every approval passkey the measured user gained (up to 240, more than the 20
production allows)."""

from __future__ import annotations

import gc
import secrets
import statistics
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

import psycopg
import pytest
from cryptography.hazmat.primitives.asymmetric import ec

from agent_core.signing import b64url_decode, b64url_encode
from agent_hub.auth import approval_passkeys, recovery
from agent_hub.crypto.recovery import recovery_id, sign_proof
from agent_hub.http import limits, maximum
from tests.platform.hub.auth.authenticator import Account, FakeBrowser, point_of, seed_invite
from tests.platform.hub.auth.test_passkeys_manage import assertion, proof_begin
from tests.platform.hub.conftest import HubDatabase, SignedClient
from tests.platform.hub.quiet import quiet

CALLS = 200
WARM = 20
BOUND_SECONDS = maximum.DEFAULT_SECONDS
"""ADR-1191 section 1, for every single call."""
OTHERS = 100_000
ACTIVE = 19
SIGN_IN = 159
"""The further sign-in passkeys of the measured user while the list is measured."""
BASE = "/v1/me/approval-passkeys"
LIST = "GET /v1/me/approval-passkeys"
LATER = "GET /v1/me/approval-passkeys (a later page)"
VOLUME = """
INSERT INTO hub.passkey (credential_id, user_id, public_key, sign_count, transports, created_at, last_used_at)
SELECT decode(md5('p' || i) || md5('q' || i), 'hex'), gen_random_uuid(),
  '\\x04'::bytea || decode(repeat('ab', 64), 'hex'), 0, '{}', %(now)s, %(now)s FROM generate_series(1, %(others)s) AS i;
INSERT INTO hub.approval_passkey (credential_id, user_id, public_key, sign_count, created_at)
SELECT decode(md5('a' || i) || md5('b' || i), 'hex'), gen_random_uuid(),
  '\\x04'::bytea || decode(repeat('cd', 64), 'hex'), 0, %(now)s FROM generate_series(1, %(others)s) AS i;
INSERT INTO hub.ceremony (id, kind, challenge, created_at, expires_at, used_at)
SELECT gen_random_uuid(), 'login', decode(md5('c' || i) || md5('d' || i), 'hex'), %(now)s,
  %(now)s + interval '300 seconds', %(now)s FROM generate_series(1, %(others)s) AS i;
INSERT INTO hub.approval_passkey (credential_id, user_id, public_key, sign_count, created_at)
SELECT decode(md5('m' || i) || md5('n' || i), 'hex'), %(user)s, %(point)s, 0,
  %(now)s FROM generate_series(1, %(active)s) AS i;
ANALYZE hub.passkey, hub.approval_passkey, hub.ceremony
"""
SEEDED = ("hub.passkey", "hub.approval_passkey", "hub.ceremony")
"""The tables `VOLUME` fills, quieted before the first timed call (`tests/platform/hub/quiet.py`, CONTRIBUTING "Tests
marked `timing`"), so the server's checkpoint and autovacuum of the 300,000 seeded rows cannot fall into a measured call
(run 50103289851 had single calls of 120 to 297 ms where the same routes' median was 7 ms; the seed is one possible
cause, `docs/platform/hub-call-inventory.md` P5)."""
POINT = b"\x04" + bytes.fromhex("ab" * 64)
NO_CONTRACT = {"contract": False}
"""The measured registrations add a key per call, so `excludeCredentials` grows beyond what the contracts allow in
production: above the 20 approval passkeys of `PER_USER` (lifted) and above the 64 sign-in passkeys of a begin."""


class Timer:
    """An ASGI wrapper around the app's whole stack: the duration of every HTTP request from its hand-over to the app
    to the hand-over of its last body byte (ADR-1191 section 2), or to the app's end when no last byte was sent."""

    def __init__(self, app: Any) -> None:
        self.app = app
        self.seen: list[float] = []
        self.asked: list[str] = []
        """The method and path of every request of `seen`."""

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        started, ended = time.perf_counter(), None

        async def timed(message: Any) -> None:
            nonlocal ended
            await send(message)
            if message["type"] == "http.response.body" and not message.get("more_body", False):
                ended = time.perf_counter()

        try:
            await self.app(scope, receive, timed)
        finally:
            self.seen.append((ended or time.perf_counter()) - started)
            self.asked.append(f"{scope['method']} {scope['path']}")

    def over(self) -> list[str]:
        """Every request since the timer is in place that took the bound or longer, with its place, its path and its
        milliseconds: also the first ones, the `WARM` ones and those a call needs beforehand (ADR-1191 section 1: every
        single request)."""
        return [
            f"request {place} {asked}: {seconds * 1000:.1f} ms"
            for place, (asked, seconds) in enumerate(zip(self.asked, self.seen, strict=True), 1)
            if seconds >= BOUND_SECONDS
        ]


@dataclass
class Bench:
    """The seeded hub with the timer in place, the calls of each route and what each call needs beforehand."""

    timer: Timer
    routes: dict[str, Callable[[], Any]] = field(default_factory=dict)
    resets: dict[str, Callable[[], Any]] = field(default_factory=dict)

    def measure(self, name: str, calls: int = CALLS, warm: int = WARM) -> list[float]:
        """The durations of `calls` calls of a route in seconds, after `warm` calls left out of them (`Timer.over` holds
        them to the bound) and a full collection of the garbage left before the loop (module docstring)."""
        call, reset = self.routes[name], self.resets.get(name, lambda: None)
        for _ in range(warm):
            reset()
            call()
        gc.collect()
        found = []
        for _ in range(calls):
            reset()
            before = len(self.timer.seen)
            call()
            assert len(self.timer.seen) == before + 1, name
            found.append(self.timer.seen[-1])
        return found


def ok(response: Any) -> Any:
    assert response.status_code == 200, response.text
    return response.json()


@dataclass
class Scene:
    """The measured user and its client, and what the reset of a route made for its one measured call; the methods
    named `*_reset` run before a call, outside the timer, the others are the measured calls."""

    browser: FakeBrowser
    owner: psycopg.Connection[Any]
    account: Account
    client: SignedClient
    started: dict[str, Any] = field(default_factory=dict)
    credential: dict[str, Any] = field(default_factory=dict)
    retire: str = ""
    body: dict[str, Any] = field(default_factory=dict)
    withdrawer: Any = None

    def proof(self) -> dict[str, str]:
        """A fresh assertion of the measured user's sign-in passkey (`POST /v1/me/recovery/begin`)."""
        return assertion(self.browser, self.account.credential_id, proof_begin(self.client))

    def insert_approval(self, user_id: str) -> bytes:
        """An approval passkey of `user_id` through the owner's connection, outside the hub."""
        raw = secrets.token_bytes(32)
        self.owner.execute(
            "INSERT INTO hub.approval_passkey (credential_id, user_id, public_key, sign_count, created_at)"
            " VALUES (%s, %s, %s, 0, %s)",
            (raw, user_id, POINT, self.browser.hub.clock()),
        )
        return raw

    def many_sign_in_keys(self) -> str:
        """`SIGN_IN` further active sign-in passkeys of the measured user, each with a point of P-256 of its own; the
        credential ID of the one used longest ago."""
        now, raw = self.browser.hub.clock(), b""
        for n in range(SIGN_IN):
            point, raw = point_of(ec.generate_private_key(ec.SECP256R1())), secrets.token_bytes(32)
            self.owner.execute(
                "INSERT INTO hub.passkey (credential_id, user_id, public_key, created_at, last_used_at)"
                " VALUES (%s, %s, %s, %s, %s)",
                (raw, self.account.user_id, point, now, now - timedelta(minutes=n)),
            )
        return b64url_encode(raw)

    def begin_reset(self) -> None:
        self.started = {"assertion": self.proof()}

    def begin(self) -> Any:
        body = {"assertion": self.started["assertion"]}
        return ok(self.client.post(f"{BASE}/register/begin", json=body, extensions=NO_CONTRACT))

    def add_begin(self) -> Any:
        """`POST /v1/passkeys/register/begin {add: true, assertion}`: a further sign-in passkey's ceremony."""
        body = {"add": True, "assertion": self.started["assertion"]}
        return ok(self.client.post("/v1/passkeys/register/begin", json=body, extensions=NO_CONTRACT))

    def proof_reset(self) -> None:
        """The measured user's recovery begun (`POST /v1/recovery/begin`), up to the finish body with its proof."""
        hub = self.browser.hub
        hub.clock.advance(1)
        found = recovery_id(self.account.recovery_code)
        started = ok(hub.anon.post("/v1/recovery/begin", json={"recovery_id": found}))
        challenge = b64url_decode(started["challenge"]) or b""
        signed = sign_proof(self.account.identity.sig, started["user_id"], challenge)
        self.body = {"user_id": started["user_id"], "challenge": started["challenge"], "proof": signed}

    def proof_finish(self) -> Any:
        # the measured user's further passkeys grow `excludeCredentials` beyond the contract (`NO_CONTRACT`)
        return ok(self.browser.hub.anon.post("/v1/recovery/finish", json=self.body, extensions=NO_CONTRACT))

    def approval_reset(self) -> None:
        body = {"assertion": self.proof()}
        self.started = ok(self.client.post(f"{BASE}/register/begin", json=body, extensions=NO_CONTRACT))
        self.credential = self.browser.authenticator.create(self.started["options"])

    def sign_in_reset(self) -> None:
        body = {"add": True, "assertion": self.proof()}
        self.started = ok(self.client.post("/v1/passkeys/register/begin", json=body, extensions=NO_CONTRACT))
        self.credential = self.browser.authenticator.create(self.started["options"])

    def finish(self, path: str) -> Callable[[], Any]:
        def call() -> Any:
            body = {"ceremony_id": self.started["ceremony_id"], "credential": self.credential}
            return ok(self.client.post(path, json=body))

        return call

    def retire_reset(self) -> None:
        self.retire = b64url_encode(self.insert_approval(self.account.user_id))

    def retire_call(self) -> Any:
        return ok(self.client.delete(f"{BASE}/{self.retire}"))

    def first_reset(self) -> None:
        """A first registration through a fresh invitation, up to the finish body (the measured call)."""
        begun = ok(self.browser.register_begin(seed_invite(self.browser.hub)))
        credential = self.browser.authenticator.create(begun["options"])
        self.body = self.browser.registration_body(begun, credential)[0]

    def recovery_reset(self) -> None:
        """A fresh user, its recovery up to the new passkey's finish body (the measured call)."""
        hub = self.browser.hub
        user = self.browser.register(seed_invite(hub))
        hub.clock.advance(60)  # the recovery happens after the registration wrote the recovery slot
        started = ok(hub.anon.post("/v1/recovery/begin", json={"recovery_id": recovery_id(user.recovery_code)}))
        challenge = b64url_decode(started["challenge"]) or b""
        signed = sign_proof(user.identity.sig, started["user_id"], challenge)
        body = {"user_id": started["user_id"], "challenge": started["challenge"], "proof": signed}
        finished = ok(hub.anon.post("/v1/recovery/finish", json=body))
        credential = self.browser.authenticator.create(finished["options"])
        self.body = {"ceremony_id": finished["ceremony_id"], "credential": credential}

    def anon_finish(self) -> Any:
        return ok(self.browser.hub.anon.post("/v1/passkeys/register/finish", json=self.body))

    def withdraw_reset(self) -> None:
        """A fresh unaccepted registration with three approval passkeys, signed in (`DELETE /v1/me/registration`)."""
        user = self.browser.register(seed_invite(self.browser.hub))
        for _ in range(3):
            self.insert_approval(user.user_id)
        self.withdrawer = self.browser.client(self.browser.login(user))

    def withdraw(self) -> Any:
        return ok(self.withdrawer.delete("/v1/me/registration"))


def prepare(
    browser: FakeBrowser, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch, database: HubDatabase
) -> tuple[Bench, Scene]:
    """Seed the volume, quiet the server after it (`SEEDED`), sign the measured user in and put the timer around the
    app (module docstring)."""
    for kind in limits.PER_MINUTE:  # the test measures the routes, not the rate limits of one client
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)
    hub = browser.hub
    # the test client has one source address; its recoveries are measured, not the limit per source
    monkeypatch.setattr(hub.app.state, "recovery_limit", recovery.SourceLimit(limit=10_000_000), raising=False)
    monkeypatch.setattr(recovery, "PER_RECOVERY_ID", 10_000_000)  # the measured user's recoveries, 220 in a day
    account = browser.register(seed_invite(hub))
    client = browser.client(browser.login(account))
    # the measured user's own keys are points of P-256: the list offers no other
    point = point_of(ec.generate_private_key(ec.SECP256R1()))
    values = {"now": hub.clock(), "others": OTHERS, "active": ACTIVE, "user": account.user_id, "point": point}
    for statement in VOLUME.split(";"):
        if statement.strip():
            owner.execute(statement, values if "%(" in statement else None)
    quiet(database, *SEEDED)
    timer = Timer(hub.app.middleware_stack)  # before the first request at this volume
    monkeypatch.setattr(hub.app, "middleware_stack", timer)
    assert len(ok(client.get(BASE))["approval_passkeys"]) == ACTIVE
    scene = Scene(browser, owner, account, client)
    bench = Bench(timer)
    bench.routes = {
        "POST /v1/me/approval-passkeys/register/begin": scene.begin,
        "POST /v1/me/approval-passkeys/register/finish": scene.finish(f"{BASE}/register/finish"),
        "DELETE /v1/me/approval-passkeys/{credential_id}": scene.retire_call,
        "POST /v1/passkeys/register/finish (further passkey)": scene.finish("/v1/passkeys/register/finish"),
        "POST /v1/passkeys/register/finish (first registration)": scene.anon_finish,
        "DELETE /v1/me/registration": scene.withdraw,
        # #1680: the new ceremony in the commit of the proof
        "POST /v1/passkeys/register/begin (add)": scene.add_begin,
        "POST /v1/recovery/finish": scene.proof_finish,
        # last: each reset advances the clock by a minute
        "POST /v1/passkeys/register/finish (recovery)": scene.anon_finish,
    }
    bench.resets = {
        "POST /v1/me/approval-passkeys/register/begin": scene.begin_reset,
        "POST /v1/me/approval-passkeys/register/finish": scene.approval_reset,
        "DELETE /v1/me/approval-passkeys/{credential_id}": scene.retire_reset,
        "POST /v1/passkeys/register/finish (further passkey)": scene.sign_in_reset,
        "POST /v1/passkeys/register/finish (first registration)": scene.first_reset,
        "DELETE /v1/me/registration": scene.withdraw_reset,
        "POST /v1/passkeys/register/begin (add)": scene.begin_reset,
        "POST /v1/recovery/finish": scene.proof_reset,
        "POST /v1/passkeys/register/finish (recovery)": scene.recovery_reset,
    }
    return bench, scene


def figures(durations: list[float]) -> tuple[float, float, float]:
    """`(max, p99, median)` in milliseconds."""
    ordered = sorted(durations)
    p99 = statistics.quantiles(ordered, n=100)[98]
    return ordered[-1] * 1000, p99 * 1000, statistics.median(ordered) * 1000


@pytest.mark.timing
def test_every_route_of_the_approval_passkeys_stays_below_the_maximum(
    browser: FakeBrowser, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch, migrated_db: HubDatabase
) -> None:
    bench, scene = prepare(browser, owner, monkeypatch, migrated_db)
    # the list first, with the measured user's 19 active approval passkeys and `SIGN_IN` further sign-in passkeys; the
    # registrations lift the quota after it
    oldest = scene.many_sign_in_keys()
    page = f"{BASE}?first={oldest}"
    answer = ok(scene.client.get(page))
    assert (len(answer["sign_in_passkeys"]), answer["sign_in_unusable"]) == (approval_passkeys.PAGE_MAX, 0)
    assert answer["sign_in_passkeys"][0]["credential_id"] == oldest
    later = f"{page}&after={answer['next_after']}"
    rest = ok(scene.client.get(later))
    assert (len(rest["sign_in_passkeys"]), len(rest["approval_passkeys"])) == (SIGN_IN + 1 - 100, ACTIVE)
    bench.routes[LIST] = lambda: ok(scene.client.get(page))
    bench.routes[LATER] = lambda: ok(scene.client.get(later))
    measured = {name: bench.measure(name) for name in (LIST, LATER)}
    # the other routes are measured as before: with the one passkey the measured user signed in with and those the
    # calls add
    owner.execute(
        "UPDATE hub.passkey SET removed_at = %s WHERE user_id = %s AND credential_id <> %s",
        (browser.hub.clock(), scene.account.user_id, scene.account.credential_id),
    )
    monkeypatch.setattr(approval_passkeys, "PER_USER", 1_000_000)
    for name in bench.routes:
        if name not in measured:
            measured[name] = bench.measure(name)
    for name, durations in measured.items():
        print("ms max/p99/median", name, [round(value, 1) for value in figures(durations)])
    over = {
        name: [round(value * 1000, 1) for value in durations if value >= BOUND_SECONDS]
        for name, durations in measured.items()
    }
    assert not any(over.values()), {name: found for name, found in over.items() if found}
    assert not bench.timer.over()  # also the first calls and what the measured ones needed beforehand
