"""U-HUB-central (ADR-538 sections 1, 2 and 5, step P3): the operator's secrets sealed to the central executors - the
hub stores only root-signed items for valid central executors, keeps every version, hands each executor only its own
entries of the newest versions, and the operator's command seals to exactly the executors the verified log certifies.
The hub opens nothing."""

from __future__ import annotations

import argparse
import io
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from agent_hub.central import secretformat, secrets
from agent_hub.crypto.encoding import b64u_encode
from agent_hub.crypto.errors import CryptoError
from agent_hub.errors import HubError
from agent_hub.log.platform import verify_platform_log
from agent_hub.platform import cli
from agent_runner.relay import secrets as executor_secrets
from tests.platform.hub.conftest import root_private_key
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.orgs.support import Actor

from .test_central import certificate, features, post, root_public

SECRET_ID = "01a269d0-0000-7000-8000-0000000000a1"
NOW = datetime(2026, 12, 12, 12, 0, tzinfo=UTC)


@pytest.fixture
def two(desk: Desk) -> tuple[Actor, Actor]:
    first, _ = desk.fleet.platform_device()
    second, _ = desk.fleet.platform_device()
    return first, second


def sealed_for(
    device: Actor, *, version: int = 1, secret: str = "PLATFORMKEY", root: Ed25519PrivateKey | None = None
) -> dict[str, Any]:
    fields = {
        "created_at": "2026-12-12T12:00:00.000Z",
        "device": device.id,
        "id": SECRET_ID,
        "kind": "platform_model_key",
        "name": "platform",
        "version": version,
    }
    kem = X25519PrivateKey.generate().public_key().public_bytes_raw()
    return secretformat.seal(root or root_private_key(), fields, kem, {"secret": secret})


def store(desk: Desk, items: list[dict[str, Any]]) -> list[str]:
    with desk.hub.pool.connection() as connection, connection.transaction():
        answer = secrets.store_items(connection, root_public(), items, NOW)
    return [entry["result"] for entry in answer["results"]]


def test_the_hub_stores_only_items_for_valid_central_executors(desk: Desk, two: tuple[Actor, Actor]) -> None:
    executor, runner = two
    assert store(desk, [sealed_for(executor)]) == [secrets.NOT_CENTRAL]
    post(desk, certificate(desk, executor))
    first = sealed_for(executor)
    assert store(desk, [first, sealed_for(runner)]) == [secrets.STORED, secrets.NOT_CENTRAL]
    assert store(desk, [first]) == [secrets.KEPT]
    assert store(desk, [sealed_for(executor)]) == [secrets.CONFLICT]  # another item of the same version
    assert store(desk, [sealed_for(executor, version=2)]) == [secrets.STORED]
    assert store(desk, [sealed_for(executor, version=1)]) == [secrets.STALE]
    with pytest.raises(HubError) as raised:
        store(desk, [sealed_for(executor, version=3, root=Ed25519PrivateKey.generate())])
    assert raised.value.code == "params_invalid"
    with desk.hub.pool.connection() as connection:
        assert secrets.listing(connection) == {
            "secrets": [
                {
                    "id": SECRET_ID,
                    "kind": "platform_model_key",
                    "name": "platform",
                    "version": 2,
                    "devices": [executor.id],
                }
            ]
        }
        rows = connection.execute("SELECT count(*) FROM hub.central_secret").fetchone()
    assert rows is not None
    assert rows[0] == 2


def test_each_executor_gets_its_own_newest_entries(desk: Desk, two: tuple[Actor, Actor]) -> None:
    executor, runner = two
    post(desk, certificate(desk, executor))
    item = sealed_for(executor, version=1)
    newer = sealed_for(executor, version=2)
    store(desk, [item, newer])
    with desk.hub.pool.connection() as connection:
        assert secrets.for_device(connection, UUID(executor.id), root_public()) == {"secrets": []}  # no feature yet
    features(desk, executor, "central.secrets")
    response = desk.client(executor).get("/v1/device/central-secrets")
    assert response.status_code == 200, response.text
    assert response.json() == {"secrets": [newer]}
    # a runner device gets nothing, also when it announces the feature
    features(desk, runner, "central.secrets")
    assert desk.client(runner).get("/v1/device/central-secrets").json() == {"secrets": []}


def test_the_routes_of_the_operator(desk: Desk, two: tuple[Actor, Actor], published: Any) -> None:
    executor, _runner = two
    post(desk, certificate(desk, executor))
    answer = desk.hub.root.post("/v1/platform/central-secrets", json={"items": [sealed_for(executor)]})
    assert answer.status_code == 200, answer.text
    assert answer.json()["results"][0]["result"] == "stored"
    told = {str(found.audience.id) for found in published.items() if found.frame == "reconcile"}
    assert executor.id in told
    listing = desk.hub.root.get("/v1/platform/central-secrets").json()
    assert [entry["version"] for entry in listing["secrets"]] == [1]


def test_the_format_refuses_what_it_does_not_know() -> None:
    root = root_private_key()
    kem = X25519PrivateKey.generate().public_key().public_bytes_raw()
    good = {
        "created_at": "2026-12-12T12:00:00.000Z",
        "device": SECRET_ID,
        "id": SECRET_ID,
        "kind": "platform_model_key",
        "name": "platform",
        "version": 1,
    }
    for fields in (
        {**good, "extra": 1},
        {**good, "kind": "x"},
        {**good, "name": "other"},
        {**good, "kind": "operator_subscription", "name": "bad name"},
        {**good, "version": True},
        {**good, "id": "x"},
        {**good, "created_at": "now"},
    ):
        with pytest.raises(CryptoError):
            secretformat.seal(root, fields, kem, {"secret": "K"})
    item = secretformat.seal(root, good, kem, {"secret": "K"})
    for broken in ("x", {**item, "extra": 1}, {**item, "sealed": 5}):
        with pytest.raises(CryptoError):
            secretformat.verify(root_public(), broken)


@pytest.fixture
def operator_of(desk: Desk) -> Any:
    def make(certificates: list[Any], known: list[dict[str, Any]], log: Any) -> Any:
        posted: list[Any] = []

        def request(method: str, target: str, body: Any = None) -> Any:
            if (method, target) == ("GET", "/v1/platform/central"):
                return {"certificates": certificates, "valid": []}
            if (method, target) == ("GET", "/v1/platform/central-secrets"):
                return {"secrets": known}
            assert (method, target) == ("POST", "/v1/platform/central-secrets")
            posted.append(body)
            return {
                "results": [
                    {"id": i["id"], "device": i["device"], "version": i["version"], "result": "stored"}
                    for i in body["items"]
                ]
            }

        return SimpleNamespace(
            key=root_private_key(), clock=lambda: NOW, snapshot=lambda: (log, []), request=request, posted=posted
        )

    return make


def args(**over: Any) -> argparse.Namespace:
    values = {"kind": "platform-key", "file": None, "remove": False, "name": None, "owner": None}
    values.update(over)
    return argparse.Namespace(**values)


def test_the_operator_seals_to_the_certified_central_executors(
    desk: Desk, two: tuple[Actor, Actor], operator_of: Any, tmp_path: Path
) -> None:
    executor, runner = two
    log = verify_platform_log(desk.fleet.platform.entries, b64u_encode(root_public()))
    secret_file = tmp_path / "key"
    secret_file.write_text("PLATFORMKEY\n")
    good = certificate(desk, executor)
    forged = certificate(desk, runner, root=Ed25519PrivateKey.generate())
    early = certificate(desk, runner, seq=0)  # signed by the root, but before the log certified the device
    operator = operator_of([good, forged, early], [], log)
    out = io.StringIO()
    cli.put_secret(operator, args(file=str(secret_file)), out)
    [body] = operator.posted
    assert [entry["device"] for entry in body["items"]] == [executor.id]
    assert "PLATFORMKEY" not in out.getvalue()
    assert "PLATFORMKEY" not in str(body)
    # a renewal takes the next version of the same secret
    renewed = operator_of(
        [good],
        [{"id": body["items"][0]["id"], "kind": "platform_model_key", "name": "platform", "version": 1, "devices": []}],
        log,
    )
    cli.put_secret(renewed, args(file=str(secret_file)), io.StringIO())
    assert renewed.posted[0]["items"][0]["version"] == 2


def test_the_operator_imports_a_pool_token_and_removes_it(
    desk: Desk, two: tuple[Actor, Actor], operator_of: Any, tmp_path: Path
) -> None:
    executor, _runner = two
    log = verify_platform_log(desk.fleet.platform.entries, b64u_encode(root_public()))
    token = tmp_path / "a.token"
    token.write_text("POOLTOKEN")
    owner = "01a269d0-0000-7000-8000-000000000006"
    operator = operator_of([certificate(desk, executor)], [], log)
    out = io.StringIO()
    cli.central_command(
        operator, args(platform_command="secret", kind="pool", name="a", owner=owner, file=str(token)), out
    )
    [item] = operator.posted[0]["items"]
    assert (item["kind"], item["name"], item["device"]) == ("operator_subscription", "a", executor.id)
    assert f"secret operator_subscription a version 1: {executor.id}:stored" in out.getvalue()
    removing = operator_of([certificate(desk, executor)], [], log)
    cli.put_secret(removing, args(kind="pool", name="a", owner=owner, remove=True), io.StringIO())
    assert removing.posted[0]["items"][0]["kind"] == "operator_subscription"
    with pytest.raises(cli.Refused):  # no central executor the verified log certifies
        cli.put_secret(operator_of([], [], log), args(kind="management-key", file=str(token)), io.StringIO())


def test_the_operator_command_refuses(operator_of: Any, tmp_path: Path) -> None:
    with pytest.raises(cli.UsageError):
        cli.put_secret(operator_of([], [], None), args(kind="pool", file="x"), io.StringIO())
    with pytest.raises(cli.UsageError):
        cli.put_secret(operator_of([], [], None), args(), io.StringIO())
    with pytest.raises(cli.Refused):
        cli.put_secret(operator_of([], [], None), args(remove=True), io.StringIO())  # no log
    with pytest.raises(cli.Refused):
        cli.secret_value(tmp_path / "missing")
    bad = tmp_path / "bad"
    bad.write_text("two words")
    with pytest.raises(cli.Refused):
        cli.secret_value(bad)


def test_an_executor_opens_what_the_command_sealed() -> None:
    kem = X25519PrivateKey.generate()
    device = "01a269d0-0000-7000-8000-000000000004"
    fields = {
        "created_at": "2026-12-12T12:00:00.000Z",
        "device": device,
        "id": SECRET_ID,
        "kind": "operator_subscription",
        "name": "pool-a",
        "version": 1,
    }
    owner = "01a269d0-0000-7000-8000-000000000006"
    item = secretformat.seal(
        root_private_key(), fields, kem.public_key().public_bytes_raw(), {"secret": "T", "owner": owner}
    )
    opened = executor_secrets.verify_open(root_public(), device, kem, item)
    assert (opened.value, opened.owner, opened.name) == ("T", owner, "pool-a")
