"""The model-access records at the central executor (ADR-1027; ADR-538 sections 1 to 4): a record sealed to this
executor opens with its device key only, its check asks the provider (mocked HTTP) or reads the login's expiry, and a
login's result is sealed to the verified central executors and stored for the owner's `model.login`."""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from agent_runner.central import role
from agent_runner.central_models import checks, handlers, records
from agent_runner.crypto import central as central_cert
from agent_runner.crypto import central_credential as fmt
from agent_runner.crypto.encoding import b64u_encode
from agent_runner.crypto.ids import uuid7
from agent_runner.crypto.log.platform import CERTIFIED, DECERTIFIED
from agent_runner.sync.http import HubRefusal

NOW = datetime(2026, 12, 12, 12, 0, tzinfo=UTC)
OWNER = uuid7()
KEY = "sk-not-a-real-key"


@dataclass
class Keys:
    kem: X25519PrivateKey = field(default_factory=X25519PrivateKey.generate)
    sig: Ed25519PrivateKey = field(default_factory=Ed25519PrivateKey.generate)

    def kem_key(self) -> X25519PrivateKey:
        return self.kem

    def signing_key(self) -> Ed25519PrivateKey:
        return self.sig

    @property
    def kem_public(self) -> bytes:
        return self.kem.public_key().public_bytes_raw()


@dataclass
class Hub:
    """The hub's device routes of these records, in memory."""

    records: dict[str, dict[str, Any]] = field(default_factory=dict)
    puts: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    refuse: HubRefusal | None = None

    async def request(self, method: str, target: str, body: object | None = None) -> dict[str, object]:
        if self.refuse is not None:
            raise self.refuse
        kind = target.rsplit("/", 1)[1]
        if method == "GET":
            if kind not in self.records:
                raise HubRefusal(404, "not_found")
            return {"record": self.records[kind]}
        assert isinstance(body, dict)
        self.puts.append((target, body))
        self.records[kind] = body["record"]
        return {"version": body["record"]["header"]["version"]}


class Platform:
    """The verified platform log of the executor (`OrgBook.platform_state`)."""

    def __init__(self, devices: dict[str, tuple[int, bytes, str]]) -> None:
        self.devices = {device: seq for device, (seq, _kem, _status) in devices.items()}
        self.certifications = {seq: SimpleNamespace(kem=b64u_encode(kem)) for seq, kem, _status in devices.values()}
        self._status = {device: status for device, (_seq, _kem, status) in devices.items()}

    def status(self, device: str) -> str:
        return self._status[device]


@dataclass
class World:
    context: Any
    hub: Hub
    root: Ed25519PrivateKey
    owner: Ed25519PrivateKey
    keys: Keys
    device: str


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> World:
    root, owner, keys, device = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate(), Keys(), uuid7()
    hub = Hub()
    context = SimpleNamespace(
        config=SimpleNamespace(
            relay_url="https://relay.example/relay/v1",
            relay_listen="127.0.0.1:0",
            platform_root_key=b64u_encode(root.public_key().public_bytes_raw()),
            model_upstream_openai=None,
            model_upstream_google="https://google.example/",
        ),
        identity=SimpleNamespace(device=SimpleNamespace(device_id=device), keys=keys),
    )
    # the relay's settings and a central certificate that names this device (`central.role.current`)
    monkeypatch.setattr(role, "current", lambda found: found is context)
    monkeypatch.setattr(records, "runtime", lambda _context: SimpleNamespace(client=hub))
    platform = Platform({device: (5, keys.kem_public, CERTIFIED)})
    monkeypatch.setattr(records, "book_for", lambda _context: SimpleNamespace(platform_state=platform))

    def author(_context: Any, _book: Any, owner_id: str, author_id: str) -> bytes:
        if author_id == OWNER:
            return owner.public_key().public_bytes_raw()
        if author_id == device:
            return keys.sig.public_key().public_bytes_raw()
        raise KeyError(author_id)

    monkeypatch.setattr(records, "author_key", author)
    return World(context, hub, root, owner, keys, device)


def sealed(world: World, kind: str, body: dict[str, Any], *, to: dict[str, bytes] | None = None) -> dict[str, Any]:
    return fmt.seal(
        id=uuid7(),
        owner=OWNER,
        kind=kind,
        version=1,
        author=OWNER,
        ts="2026-12-12T12:00:00.000Z",
        recipients=to or {world.device: world.keys.kem_public},
        body=json.dumps(body).encode(),
        signer=world.owner,
    )


def run(coroutine: Any) -> Any:
    return asyncio.run(coroutine)


# -- records ---------------------------------------------------------------------------------------------------------


def test_the_central_role_is_the_relays(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """`records.central` is the relay's rule (`relay.tasks.configured` and `central.role.current`): a setting alone
    names no central executor, and neither does a certificate without the relay's settings."""
    assert records.central(world.context)
    without = SimpleNamespace(config=SimpleNamespace(central_executor=True), identity=world.context.identity)
    monkeypatch.setattr(role, "current", lambda _found: True)
    assert not records.central(without)  # no relay settings: never a central executor, whatever a setting says
    monkeypatch.setattr(role, "current", lambda _found: False)
    assert not records.central(world.context)  # no certificate names the device (any more)
    with pytest.raises(records.NotCentral):
        run(records.opened(world.context, OWNER, fmt.OPENAI_API_KEY))


def test_a_record_opens_with_this_executors_key_only(world: World) -> None:
    world.hub.records[fmt.OPENAI_API_KEY] = sealed(world, fmt.OPENAI_API_KEY, {"key": KEY})
    body = run(records.opened(world.context, OWNER, fmt.OPENAI_API_KEY))
    assert records.secret(fmt.OPENAI_API_KEY, body) == KEY
    # none stored, another kind or owner named, sealed to another executor, a foreign author, a body of no object
    with pytest.raises(records.Unavailable) as missing:
        run(records.opened(world.context, OWNER, fmt.GOOGLE_API_KEY))
    assert missing.value.reason == "missing"
    record = world.hub.records[fmt.OPENAI_API_KEY]
    for owner, kind, found in (
        (uuid7(), fmt.OPENAI_API_KEY, record),
        (OWNER, fmt.GOOGLE_API_KEY, record),
        (OWNER, fmt.OPENAI_API_KEY, sealed(world, fmt.OPENAI_API_KEY, {"key": KEY}, to={uuid7(): Keys().kem_public})),
        (OWNER, fmt.OPENAI_API_KEY, {"header": "x"}),
        (OWNER, fmt.OPENAI_API_KEY, {**record, "header": {**record["header"], "author": uuid7()}}),
    ):
        with pytest.raises(records.Unavailable) as invalid:
            records.open_record(world.context, owner, kind, found)
        assert invalid.value.reason == "invalid"
    for plain in (b"[1]", b"not json"):
        record = fmt.seal(
            id=uuid7(),
            owner=OWNER,
            kind=fmt.OPENAI_API_KEY,
            version=1,
            author=OWNER,
            ts="2026-12-12T12:00:00.000Z",
            recipients={world.device: world.keys.kem_public},
            body=plain,
            signer=world.owner,
        )
        with pytest.raises(records.Unavailable):
            records.open_record(world.context, OWNER, fmt.OPENAI_API_KEY, record)
    # another refusal of the hub propagates; without a live channel nothing is read
    world.hub.refuse = HubRefusal(403, "forbidden")
    with pytest.raises(HubRefusal):
        run(records.fetch(world.context, OWNER, fmt.OPENAI_API_KEY))


def test_without_a_live_channel_nothing_is_read(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(records, "runtime", lambda _context: None)
    with pytest.raises(records.Unavailable):
        run(records.fetch(world.context, OWNER, fmt.OPENAI_API_KEY))


def test_the_secret_and_the_expiry() -> None:
    assert records.secret(fmt.GOOGLE_SUBSCRIPTION, {"token": "t"}) == "t"
    assert records.secret(fmt.GOOGLE_API_KEY, {"token": "t"}) is None
    assert records.secret(fmt.GOOGLE_API_KEY, {"key": ""}) is None
    assert not records.expired({}, NOW)
    assert not records.expired({"expires_at": "2026-12-13T00:00:00.000Z"}, NOW)
    assert records.expired({"expires_at": "2026-12-12T11:00:00.000Z"}, NOW)
    assert records.expired({"expires_at": "soon"}, NOW)


def certificate(world: World, device: str, seq: int, root: Ed25519PrivateKey | None = None) -> dict[str, object]:
    return central_cert.make_certificate(root or world.root, device=device, seq=seq)


def test_the_executors_come_from_verified_certificates_and_the_platform_log(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    other, gone, unknown, early = uuid7(), uuid7(), uuid7(), uuid7()
    other_keys = Keys()
    platform = Platform(
        {
            world.device: (5, world.keys.kem_public, CERTIFIED),
            other: (6, other_keys.kem_public, CERTIFIED),
            gone: (7, Keys().kem_public, DECERTIFIED),
            early: (9, Keys().kem_public, CERTIFIED),
        }
    )
    monkeypatch.setattr(records, "book_for", lambda _context: SimpleNamespace(platform_state=platform))
    found = records.executors(
        world.context,
        [
            certificate(world, world.device, 8),
            certificate(world, other, 8),
            certificate(world, gone, 8),
            certificate(world, unknown, 8),
            certificate(world, early, 8),  # certified after the certificate's head
            certificate(world, other, 8, root=Ed25519PrivateKey.generate()),
        ],
    )
    assert found == {world.device: world.keys.kem_public, other: other_keys.kem_public}
    assert records.executors(world.context, "none") == {}
    monkeypatch.setattr(records, "book_for", lambda _context: SimpleNamespace(platform_state=None))
    assert records.executors(world.context, [certificate(world, world.device, 8)]) == {}


def test_a_login_result_is_sealed_to_the_executors_and_stored(world: World) -> None:
    certificates = [certificate(world, world.device, 8)]
    version = run(
        records.store(
            world.context,
            owner=OWNER,
            kind=fmt.OPENAI_SUBSCRIPTION,
            body={"token": "tok"},
            request_id="r1",
            certificates=certificates,
            now=NOW,
        )
    )
    assert version == 1
    (target, body) = world.hub.puts[0]
    assert target == f"/v1/device/model-credentials/{OWNER}/{fmt.OPENAI_SUBSCRIPTION}"
    assert (body["expected_version"], body["request_id"]) == (0, "r1")
    header = body["record"]["header"]
    assert (header["author"], header["ts"], fmt.recipients(header)) == (
        world.device,
        "2026-12-12T12:00:00.000Z",
        [world.device],
    )
    assert run(records.opened(world.context, OWNER, fmt.OPENAI_SUBSCRIPTION)) == {"token": "tok"}
    # a second login keeps the record's ID and takes the next version
    assert (
        run(
            records.store(
                world.context,
                owner=OWNER,
                kind=fmt.OPENAI_SUBSCRIPTION,
                body={"token": "t2"},
                request_id="r2",
                certificates=certificates,
            )
        )
        == 2
    )
    assert world.hub.puts[1][1]["record"]["header"]["id"] == header["id"]
    # no executor to seal to: nothing is written
    with pytest.raises(records.Unavailable):
        run(
            records.store(
                world.context, owner=OWNER, kind=fmt.OPENAI_SUBSCRIPTION, body={}, request_id="r3", certificates=[]
            )
        )


def test_storing_without_a_live_channel(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[int] = []

    def channel(_context: Any) -> Any:
        calls.append(1)
        return SimpleNamespace(client=world.hub) if len(calls) == 1 else None

    monkeypatch.setattr(records, "runtime", channel)
    with pytest.raises(records.Unavailable):
        run(
            records.store(
                world.context,
                owner=OWNER,
                kind=fmt.GOOGLE_SUBSCRIPTION,
                body={"token": "t"},
                request_id="r",
                certificates=[certificate(world, world.device, 8)],
            )
        )
    assert world.hub.puts == []


# -- checks ----------------------------------------------------------------------------------------------------------


def client_answering(status: int | None, seen: list[httpx.Request]) -> Any:
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if status is None:
            raise httpx.ConnectError("down", request=request)
        return httpx.Response(status, json={"data": []})

    return lambda **options: httpx.AsyncClient(transport=httpx.MockTransport(handler), **options)


@pytest.mark.parametrize(
    ("kind", "status", "outcome"),
    [
        (fmt.OPENAI_API_KEY, 200, True),
        (fmt.OPENAI_API_KEY, 401, False),
        (fmt.GOOGLE_API_KEY, 400, False),
        (fmt.GOOGLE_API_KEY, 403, False),
        (fmt.OPENAI_API_KEY, 500, "upstream_error"),
        (fmt.OPENAI_API_KEY, 400, "upstream_error"),
        (fmt.GOOGLE_API_KEY, None, "upstream_unreachable"),
    ],
)
def test_an_api_key_is_checked_by_the_provider(world: World, kind: str, status: int | None, outcome: object) -> None:
    world.hub.records[kind] = sealed(world, kind, {"key": KEY})
    seen: list[httpx.Request] = []
    work = checks.check(world.context, OWNER, kind, client=client_answering(status, seen))
    if isinstance(outcome, bool):
        assert run(work) is outcome
    else:
        with pytest.raises(checks.Failed) as failed:
            run(work)
        assert failed.value.code == outcome
    (request,) = seen
    if kind == fmt.OPENAI_API_KEY:
        assert str(request.url) == "https://api.openai.com/v1/models"
        assert request.headers["authorization"] == f"Bearer {KEY}"
    else:
        assert str(request.url) == "https://google.example/v1beta/models"
        assert request.headers["x-goog-api-key"] == KEY


def test_a_subscription_is_checked_by_its_expiry_without_a_provider(world: World) -> None:
    seen: list[httpx.Request] = []
    world.hub.records[fmt.GOOGLE_SUBSCRIPTION] = sealed(
        world, fmt.GOOGLE_SUBSCRIPTION, {"token": "t", "expires_at": "2026-12-12T13:00:00.000Z"}
    )
    client = client_answering(200, seen)
    assert run(checks.check(world.context, OWNER, fmt.GOOGLE_SUBSCRIPTION, client=client, now=lambda: NOW))
    late = lambda: NOW + timedelta(hours=2)  # noqa: E731
    assert not run(checks.check(world.context, OWNER, fmt.GOOGLE_SUBSCRIPTION, client=client, now=late))
    assert seen == []


def test_a_check_without_a_record_or_a_value(world: World) -> None:
    for body in (None, {"token": "only a token"}):
        if body is not None:
            world.hub.records[fmt.OPENAI_API_KEY] = sealed(world, fmt.OPENAI_API_KEY, body)
        with pytest.raises(checks.Failed) as failed:
            run(checks.check(world.context, OWNER, fmt.OPENAI_API_KEY))
        assert failed.value.code == "credential_missing"


# -- handlers --------------------------------------------------------------------------------------------------------


class Flow:
    def __init__(self, context: Any, body: dict[str, Any]) -> None:
        self.context = context
        self.id = "request-1"
        self.user = OWNER
        self.body = body
        self.answers: list[tuple[dict[str, object], bool]] = []

    def remaining(self) -> float:
        return 600.0

    async def respond(self, body: Any, *, final: bool = False) -> None:
        self.answers.append((dict(body), final))


def test_model_check_answers_the_verdict(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    async def verdict(_context: Any, _owner: str, kind: str) -> bool:
        if kind == fmt.GOOGLE_API_KEY:
            raise checks.Failed("credential_missing")
        return True

    monkeypatch.setattr(checks, "check", verdict)
    for body, answer in (
        ({"kind": fmt.OPENAI_API_KEY}, {"step": "done", "valid": True}),
        ({"kind": fmt.GOOGLE_API_KEY}, {"step": "failed", "code": "credential_missing"}),
        ({"kind": "anthropic_api_key"}, {"step": "failed", "code": "upstream_error"}),
        ({"kind": fmt.OPENAI_API_KEY, "x": 1}, {"step": "failed", "code": "upstream_error"}),
    ):
        flow = Flow(world.context, body)
        run(handlers.model_check(flow))
        assert flow.answers == [(answer, True)]


@dataclass
class Login:
    code: str | None = "ABCD-1234"
    result: Any = field(default_factory=lambda: {"token": "tok", "expires_at": "2026-12-13T00:00:00.000Z"})
    closed: bool = False

    async def authorize(self) -> tuple[str, str | None]:
        return "https://auth.example/device", self.code

    async def finish(self, seconds: float) -> dict[str, Any]:
        assert seconds == 600.0
        if isinstance(self.result, BaseException):
            raise self.result
        return dict(self.result)

    async def close(self) -> None:
        self.closed = True


class Logins:
    def __init__(self, login: Login) -> None:
        self.login = login
        self.kinds: list[str] = []

    async def start(self, kind: str) -> Login:
        self.kinds.append(kind)
        return self.login


def login_flow(world: World, login: Login, kind: str = fmt.OPENAI_SUBSCRIPTION) -> Flow:
    world.context.model_logins = Logins(login)
    world.context.central_certificates = [certificate(world, world.device, 8)]
    flow = Flow(world.context, {"kind": kind})
    run(handlers.model_login(flow))
    return flow


def test_model_login_stores_the_result_on_the_executor_only(world: World) -> None:
    login = Login()
    flow = login_flow(world, login)
    assert flow.answers == [
        ({"step": "authorize", "url": "https://auth.example/device", "user_code": "ABCD-1234"}, False),
        ({"step": "done"}, True),
    ]
    assert login.closed
    assert run(records.opened(world.context, OWNER, fmt.OPENAI_SUBSCRIPTION))["token"] == "tok"
    assert "tok" not in json.dumps(flow.answers)
    flow = login_flow(world, Login(code=None), fmt.GOOGLE_SUBSCRIPTION)
    assert flow.answers[0] == ({"step": "authorize", "url": "https://auth.example/device"}, False)


@pytest.mark.parametrize(
    ("result", "code"),
    [
        (TimeoutError(), "timeout"),
        (RuntimeError("the program failed"), "login_cli_failed"),
        ({"token": ""}, "token_invalid"),
    ],
)
def test_model_login_failures(world: World, result: Any, code: str) -> None:
    login = Login(result=result)
    flow = login_flow(world, login)
    assert flow.answers[-1] == ({"step": "failed", "code": code}, True)
    assert login.closed
    assert world.hub.puts == []


def test_model_login_that_cannot_store(world: World) -> None:
    world.hub.refuse = None
    login = Login()
    world.context.model_logins = Logins(login)
    world.context.central_certificates = []  # no executor verifies: nothing is sealed
    flow = Flow(world.context, {"kind": fmt.OPENAI_SUBSCRIPTION})
    run(handlers.model_login(flow))
    assert flow.answers[-1] == ({"step": "failed", "code": "upstream_error"}, True)
    world.context.central_certificates = [certificate(world, world.device, 8)]
    world.hub.refuse = HubRefusal(403, "forbidden")
    flow = Flow(world.context, {"kind": fmt.OPENAI_SUBSCRIPTION})
    run(handlers.model_login(flow))
    assert flow.answers[-1] == ({"step": "failed", "code": "upstream_error"}, True)


def test_model_login_needs_a_subscription_kind_and_the_login_vms(world: World) -> None:
    world.context.model_logins = Logins(Login())
    flow = Flow(world.context, {"kind": fmt.OPENAI_API_KEY})
    run(handlers.model_login(flow))
    assert flow.answers == [({"step": "failed", "code": "upstream_error"}, True)]
    world.context.model_logins = None
    flow = Flow(world.context, {"kind": fmt.OPENAI_SUBSCRIPTION})
    run(handlers.model_login(flow))
    assert flow.answers == [({"step": "failed", "code": "login_cli_failed"}, True)]
