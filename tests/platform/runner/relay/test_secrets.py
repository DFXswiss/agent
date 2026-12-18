"""U-RUN-relay (ADR-538 sections 2 and 5, 04-crypto.md section 4.15e): the operator's secrets at the central executor -
sealed by the operator's command (`agent_hub.central.secretformat`), opened here only when the root signed them for
this executor; the newest version counts; the pool's tokens become further subscriptions with `use: pool`; the issuer
and the spend take their keys from the secrets, and a runner device stops once the hub names `secrets`."""

from __future__ import annotations

import asyncio
import io
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from agent_hub.central import secretformat
from agent_runner.central import role
from agent_runner.crypto import hpke
from agent_runner.crypto.encoding import b64u_encode
from agent_runner.model import gateways
from agent_runner.relay import keys, secrets, tasks

ROOT = Ed25519PrivateKey.generate()
ROOT_PUBLIC = ROOT.public_key().public_bytes_raw()
DEVICE = "01a269d0-0000-7000-8000-000000000004"
OTHER = "01a269d0-0000-7000-8000-000000000009"
OWNER = "01a269d0-0000-7000-8000-000000000006"
IDS = {
    "platform_model_key": "01a269d0-0000-7000-8000-0000000000a1",
    "platform_management_key": "01a269d0-0000-7000-8000-0000000000a2",
    "operator_subscription": "01a269d0-0000-7000-8000-0000000000a3",
}


def item(
    kem: X25519PrivateKey,
    kind: str,
    secret: str | None,
    *,
    version: int = 1,
    name: str | None = None,
    device: str = DEVICE,
    root: Ed25519PrivateKey = ROOT,
    **body: Any,
) -> dict[str, Any]:
    fields = {
        "created_at": "2026-12-12T12:00:00.000Z",
        "device": device,
        "id": IDS[kind],
        "kind": kind,
        "name": name or secretformat.KINDS[kind] or "pool-a",
        "version": version,
    }
    return secretformat.seal(root, fields, kem.public_key().public_bytes_raw(), {"secret": secret, **body})


@pytest.fixture
def kem() -> X25519PrivateKey:
    return X25519PrivateKey.generate()


def held(kem: X25519PrivateKey, lines: list[str] | None = None) -> secrets.CentralSecrets:
    return secrets.CentralSecrets(ROOT_PUBLIC, DEVICE, kem, log=(lines if lines is not None else []).append)


def test_the_executor_opens_what_the_operator_sealed_for_it(kem: X25519PrivateKey) -> None:
    found = held(kem)
    found.take(
        [
            item(kem, "platform_model_key", "PLATFORMKEY"),
            item(kem, "platform_management_key", "MANAGEMENTKEY"),
            item(kem, "operator_subscription", "POOLTOKEN", owner=OWNER, expires_at="2027-01-01T00:00:00.000Z"),
        ]
    )
    assert (found.platform_key(), found.management_key()) == ("PLATFORMKEY", "MANAGEMENTKEY")
    [pool] = found.pool_tokens()
    assert (pool.name, pool.value, pool.owner, pool.expires_at) == (
        "pool-a",
        "POOLTOKEN",
        OWNER,
        "2027-01-01T00:00:00.000Z",
    )
    assert "POOLTOKEN" not in repr(pool)
    # the hub's verifier takes the same item
    assert secretformat.verify(ROOT_PUBLIC, item(kem, "platform_model_key", "X"))["kind"] == "platform_model_key"


def test_the_newest_version_counts_and_a_removed_secret_is_none(kem: X25519PrivateKey) -> None:
    found = held(kem)
    found.take([item(kem, "platform_model_key", "NEW", version=2), item(kem, "platform_model_key", "OLD", version=1)])
    assert found.platform_key() == "NEW"
    found.take([item(kem, "platform_model_key", None, version=3)])
    assert found.platform_key() is None
    assert held(kem).platform_key() is None
    assert held(kem).management_key() is None


@pytest.mark.parametrize(
    ("make", "reason"),
    [
        (lambda kem: item(kem, "platform_model_key", "K", root=Ed25519PrivateKey.generate()), secrets.SIGNATURE),
        (lambda kem: item(kem, "platform_model_key", "K", device=OTHER), secrets.RECIPIENT),
        (lambda kem: item(X25519PrivateKey.generate(), "platform_model_key", "K"), secrets.UNOPENED),
        (lambda kem: {**item(kem, "platform_model_key", "K"), "extra": 1}, secrets.INVALID),
        (lambda kem: {**item(kem, "platform_model_key", "K"), "name": "other"}, secrets.INVALID),
        (lambda kem: {**item(kem, "platform_model_key", "K"), "kind": "nope"}, secrets.INVALID),
        (lambda kem: {**item(kem, "platform_model_key", "K"), "version": 0}, secrets.INVALID),
        (lambda kem: {**item(kem, "platform_model_key", "K"), "id": "x"}, secrets.INVALID),
        (lambda kem: {**item(kem, "platform_model_key", "K"), "created_at": "now"}, secrets.INVALID),
        (lambda kem: {**item(kem, "platform_model_key", "K"), "sealed": 5}, secrets.INVALID),
        (lambda kem: item(kem, "operator_subscription", "T"), secrets.INVALID),
        (lambda kem: item(kem, "operator_subscription", "T", owner="x"), secrets.INVALID),
        (lambda kem: item(kem, "platform_model_key", "K", owner=OWNER), secrets.INVALID),
        (lambda kem: item(kem, "platform_model_key", "has space"), secrets.INVALID),
        (lambda kem: item(kem, "operator_subscription", "T", owner=OWNER, expires_at="soon"), secrets.INVALID),
        (lambda kem: "x", secrets.INVALID),
    ],
)
def test_an_item_not_for_this_executor_is_refused(kem: X25519PrivateKey, make: Any, reason: str) -> None:
    with pytest.raises(secrets.Refused) as refused:
        secrets.verify_open(ROOT_PUBLIC, DEVICE, kem, make(kem))
    assert refused.value.reason == reason


def test_a_body_out_of_form_is_refused(kem: X25519PrivateKey, monkeypatch: pytest.MonkeyPatch) -> None:
    for plaintext in (b"not json", b"[1]", b'{"other":1}'):
        monkeypatch.setattr(hpke, "open_", lambda *_args, text=plaintext, **_kw: text)
        with pytest.raises(secrets.Refused) as refused:
            secrets.verify_open(ROOT_PUBLIC, DEVICE, kem, item(kem, "platform_model_key", "K"))
        assert refused.value.reason == secrets.INVALID


def test_a_refused_item_is_logged_once(kem: X25519PrivateKey) -> None:
    lines: list[str] = []
    found = held(kem, lines)
    bad = item(kem, "platform_model_key", "K", device=OTHER)
    found.take([bad, bad, "x"])
    assert lines == [
        f"central_secret_refused id={IDS['platform_model_key']} reason=recipient",
        "central_secret_refused id=? reason=invalid",
    ]
    assert found.platform_key() is None


def test_the_pool_becomes_further_subscriptions_with_use_pool(kem: X25519PrivateKey) -> None:
    lines: list[str] = []
    found = held(kem, lines)
    found.take([item(kem, "operator_subscription", "POOLTOKEN", owner=OWNER, expires_at="2027-01-01T00:00:00.000Z")])
    written: list[tuple[str, str, dict[str, object]]] = []
    failing = [True]

    async def store(owner: str, record: str, fields: Any) -> int:
        if failing[0]:
            failing[0] = False
            raise OSError("hub")
        written.append((owner, record, dict(fields)))
        return 1

    async def main() -> None:
        assert await found.import_pool(store) == 0  # failed: tried again by the next pass
        assert await found.import_pool(store) == 1
        assert await found.import_pool(store) == 0  # the same version is written once
        found.take([item(kem, "operator_subscription", None, version=2, owner=OWNER)])
        assert await found.import_pool(store) == 1
        # a token without an end: the record carries none
        found.take([item(kem, "operator_subscription", "NEWTOKEN", version=3, owner=OWNER)])
        assert await found.import_pool(store) == 1

    asyncio.run(main())
    assert written == [
        (
            OWNER,
            IDS["operator_subscription"],
            {
                "name": "pool-a",
                "use": {"pool": True, "orgs": []},
                "token": "POOLTOKEN",
                "kind": "setup_token",
                "email": None,
                "expires_at": "2027-01-01T00:00:00.000Z",
            },
        ),
        (OWNER, IDS["operator_subscription"], {"name": "pool-a", "use": {"pool": False, "orgs": []}}),
        (
            OWNER,
            IDS["operator_subscription"],
            {
                "name": "pool-a",
                "use": {"pool": True, "orgs": []},
                "token": "NEWTOKEN",
                "kind": "setup_token",
                "email": None,
            },
        ),
    ]
    assert lines[0] == f"pool_import_failed id={IDS['operator_subscription']} error=OSError"
    assert all("POOLTOKEN" not in line and "NEWTOKEN" not in line for line in lines)


def test_refresh_reads_the_hubs_answer(kem: X25519PrivateKey) -> None:
    found = held(kem)

    class Hub:
        def __init__(self, answer: Any) -> None:
            self.answer = answer

        async def request(self, method: str, target: str, body: Any = None) -> Any:
            assert (method, target) == ("GET", secrets.TARGET)
            return self.answer

    asyncio.run(secrets.refresh(found, Hub({"secrets": [item(kem, "platform_model_key", "K")]})))
    assert found.platform_key() == "K"
    assert (found.asked, found.answered) == (1, 1)
    for answer in (None, {"secrets": "x"}):
        asyncio.run(secrets.refresh(found, Hub(answer)))
    assert found.platform_key() == "K"
    assert (found.asked, found.answered) == (3, 1)  # an answer out of form is no answer


def test_a_missing_record_is_settled_only_by_a_read_begun_after_the_build_missed_it(kem: X25519PrivateKey) -> None:
    found = held(kem)
    assert not found.settled("b1")  # no answer of the hub yet (a restart)
    found.take([])  # read 1, begun after b1 missed the record
    assert found.settled("b1")
    assert not found.settled("b2")  # read 1 is older than b2's order
    late = found.begin()  # read 2, begun before b3 misses the record and answered after it
    assert not found.settled("b3")
    found.take([], late)
    assert found.settled("b2")
    assert not found.settled("b3")  # read 2 was in flight when b3 missed the record
    found.take([])  # read 3
    assert found.settled("b3")
    found.take([], late)  # an older answer taken late moves nothing back
    assert (found.asked, found.answered) == (3, 3)
    found.keep(["b3"])
    assert set(found.needed) == {"b3"}


CERT_ROOT = Ed25519PrivateKey.from_private_bytes(bytes(range(40, 72)))


def keyed_context(tmp_path: Path, *, relay: bool, functions: list[str] | None = None, certified: bool = False) -> Any:
    """An installation whose role (`central.role.acting`, checked against a verified platform log in `test_tasks`)
    is `certified`."""
    key_file = tmp_path / "key"
    key_file.write_text("FILEKEY\n")
    key_file.chmod(0o600)
    context = SimpleNamespace(
        config=SimpleNamespace(
            relay_url="https://relay" if relay else None,
            relay_listen=("127.0.0.1", 1) if relay else None,
            platform_root_key=b64u_encode(CERT_ROOT.public_key().public_bytes_raw()),
        ),
        identity=SimpleNamespace(
            device=SimpleNamespace(device_id=DEVICE, kind="platform"),
            keys=SimpleNamespace(kem_key=X25519PrivateKey.generate),
        ),
        log=io.StringIO(),
    )
    context._desired = {} if functions is None else {"central": {"functions": functions}}
    context._certified = certified
    return context, key_file


def test_the_keys_of_the_issuer_and_the_spend(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        gateways, "running_service", lambda context: SimpleNamespace(env=SimpleNamespace(desired=context._desired))
    )
    monkeypatch.setattr(role, "acting", lambda context, _desired: bool(context._certified))
    # a runner device without a central executor: the files as before
    device, path = keyed_context(tmp_path, relay=False)
    assert keys.management_key(device, path) == "FILEKEY" == keys.spend_key(device, path)
    # once the hub names the secrets central: none, so the device stops issuing and measuring
    device, path = keyed_context(tmp_path, relay=False, functions=["secrets"])
    assert keys.management_key(device, path) is None
    assert keys.spend_key(device, path) is None
    # a plain runner with the relay's settings but no central certificate: the files as before, no secrets
    plain, path = keyed_context(tmp_path, relay=True)
    assert tasks.central_secrets(plain) is None
    assert keys.management_key(plain, path) == "FILEKEY" == keys.spend_key(plain, path)
    # the central executor: from its secrets, never from the file
    executor, path = keyed_context(tmp_path, relay=True, certified=True)
    held_secrets = tasks.central_secrets(executor)
    assert held_secrets is not None
    assert keys.management_key(executor, path) is None
    assert keys.spend_key(executor, path) is None
    managed = secrets.Opened("m", secrets.MANAGEMENT_KEY, "management", 1, "MANAGED")
    held_secrets.held[(secrets.MANAGEMENT_KEY, "management")] = managed
    held_secrets.held[(secrets.MODEL_KEY, "platform")] = secrets.Opened(
        "p", secrets.MODEL_KEY, "platform", 1, "PLATFORM"
    )
    assert (keys.management_key(executor, path), keys.spend_key(executor, path)) == ("MANAGED", "PLATFORM")
    values: tuple[Any, ...] = (None, {}, {"central": []}, {"central": {"functions": "secrets"}})
    for value in values:
        assert not keys.central(value)
    monkeypatch.setattr(gateways, "running_service", lambda context: None)
    assert keys._desired(device) is None


def test_the_image_signing_key_of_the_external_rules(kem: X25519PrivateKey) -> None:
    """ADR-538 section 4c, amendment of #1632: the executor opens the `image_signing` record the operator sealed, holds
    a removed one as removed, and refuses a body that is no P-256 key in PKCS#8 form."""

    IDS["image_signing"] = "01a269d0-0000-7000-8000-0000000000a7"
    pem = (
        ec.generate_private_key(ec.SECP256R1())
        .private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
        .decode()
        .strip()
    )
    lines: list[str] = []
    found = held(kem, lines)
    found.take([item(kem, "image_signing", pem, name="images", recipients=1)])
    opened = found.image_signing("images")
    assert opened is not None
    assert opened.value == pem
    assert pem not in repr(opened)
    assert found.image_signing("other") is None
    found.take([item(kem, "image_signing", None, name="images", version=2, recipients=1)])
    assert found.image_signing("images") is None
    found.take([item(kem, "image_signing", "not a key", name="bad", version=3, recipients=1)])
    assert found.image_signing("bad") is None
    assert any("reason=body_invalid" in line for line in lines)
