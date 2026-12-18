"""U-HUB-central (ADR-538 section 4c point 1, step P4, question Q3): the central secrets of the image builds - the
registry token and the private key of the GitHub App are central secrets the operator seals to the central executors.
The operator's command reads a token or a key only from a file or standard input and refuses a body that does not fit
before it seals; the hub stores the two kinds like every central secret and opens none; the executor opens them and
refuses the same bodies."""

from __future__ import annotations

import argparse
import io
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from agent_hub.central import secretformat, secrets
from agent_hub.crypto.encoding import b64u_encode
from agent_hub.crypto.errors import CryptoError
from agent_hub.log.platform import verify_platform_log
from agent_hub.platform import cli
from agent_runner.relay import secrets as executor_secrets
from tests.platform.hub.conftest import root_private_key
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.orgs.support import Actor

from .test_central import certificate, features, post, root_public
from .test_secrets import operator_of  # noqa: F401 - the fixture of the operator's hub

NOW = datetime(2026, 12, 16, 10, 0, tzinfo=UTC)
DEVICE = "01a269d0-0000-7000-8000-000000000004"
SECRET_ID = "01a269d0-0000-7000-8000-0000000000b1"
REGISTRY = "registry-1.docker.io"
TOKEN = {"secret": "dckr_pat_example", "username": "example-org", "token_host": "auth.docker.io", "recipients": 1}
REMOVED = {"secret": None, "recipients": 1}
"""The removal of a secret of the image builds, sealed to its one recipient like every version."""


def _key() -> str:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    text = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL, serialization.NoEncryption()
    )
    return text.decode().strip()


PEM = _key()


def fields(kind: str, name: str, *, device: str = DEVICE, version: int = 1) -> dict[str, Any]:
    return {
        "created_at": "2026-12-16T10:00:00.000Z",
        "device": device,
        "id": SECRET_ID,
        "kind": kind,
        "name": name,
        "version": version,
    }


# -- the format ------------------------------------------------------------------------------------------------------


def test_the_bodies_of_the_two_kinds() -> None:
    refusal = secretformat.body_refusal
    app = {"secret": PEM, "app_id": 12345, "recipients": 1}
    assert refusal(secretformat.REGISTRY_TOKEN, TOKEN) is None
    assert refusal(secretformat.GITHUB_APP, app) is None
    for kind in (secretformat.REGISTRY_TOKEN, secretformat.GITHUB_APP):
        assert refusal(kind, REMOVED) is None  # removed
        assert refusal(kind, {"secret": None}) == secretformat.BODY_INVALID  # no recipients named
        assert refusal(kind, {**REMOVED, "app_id": 1}) == secretformat.BODY_INVALID
        assert refusal(kind, {"app_id": 1}) == secretformat.BODY_INVALID
    for kind, body in (
        (secretformat.REGISTRY_TOKEN, {**TOKEN, "secret": "two words"}),
        (secretformat.REGISTRY_TOKEN, {**TOKEN, "username": "bad name"}),
        (secretformat.REGISTRY_TOKEN, {**TOKEN, "token_host": "https://auth"}),
        (secretformat.REGISTRY_TOKEN, {**TOKEN, "extra": 1}),
        (secretformat.GITHUB_APP, {**app, "secret": "not a key"}),
        (secretformat.GITHUB_APP, {**app, "secret": PEM + "\n"}),  # not in the form `pem` gives
        (secretformat.GITHUB_APP, {**app, "app_id": 0}),
        (secretformat.GITHUB_APP, {**app, "app_id": True}),
        (secretformat.GITHUB_APP, {**app, "app_id": 2**53}),
        (secretformat.GITHUB_APP, "x"),
        ("platform_model_key", {"secret": "K"}),
        ("build_rule", {"rule": None}),  # no central secret: a root-signed record at the hub
    ):
        assert refusal(kind, body) == secretformat.BODY_INVALID, body


def test_a_key_in_pem_form() -> None:
    assert secretformat.pem(PEM) == PEM
    assert secretformat.pem("\r\n" + PEM.replace("\n", "\r\n") + "\n\n") == PEM  # line ends and blank space
    assert secretformat.pem("  " + PEM.replace("\n", " \n")) == PEM
    assert secretformat.pem("not a key") is None
    longer = PEM.split("\n")
    assert secretformat.pem("\n".join(longer[:1] + longer[1:-1] * 3 + longer[-1:])) is None  # more than 60 lines


def test_the_names_of_the_two_kinds() -> None:
    kem = X25519PrivateKey.generate().public_key().public_bytes_raw()
    root = root_private_key()
    for kind, name in ((secretformat.REGISTRY_TOKEN, REGISTRY), (secretformat.GITHUB_APP, "example-builds")):
        item = secretformat.seal(root, fields(kind, name), kem, REMOVED)
        assert secretformat.verify(root_public(), item)["name"] == name
    for kind, name in ((secretformat.REGISTRY_TOKEN, "not_a_host"), ("build_rule", "api-beta")):
        with pytest.raises(CryptoError):
            secretformat.seal(root, fields(kind, name), kem, REMOVED)


# -- the hub ---------------------------------------------------------------------------------------------------------


def test_the_hub_stores_the_two_kinds_and_hands_them_to_the_executor(desk: Desk) -> None:
    """The migration `20261216102453_central_build_records` widens the kinds of `hub.central_secret`, the route takes
    them, and the executor gets its own entries; the hub never opens one."""
    executor: Actor = desk.fleet.platform_device()[0]
    post(desk, certificate(desk, executor))
    features(desk, executor, "central.secrets")
    kem = X25519PrivateKey.generate().public_key().public_bytes_raw()
    root = root_private_key()
    items = [
        secretformat.seal(root, {**fields(kind, name, device=executor.id), "id": secret_id}, kem, body)
        for kind, name, secret_id, body in (
            (
                secretformat.GITHUB_APP,
                "example-builds",
                "01a269d0-0000-7000-8000-0000000000b2",
                {"secret": PEM, "app_id": 1, "recipients": 1},
            ),
            (secretformat.REGISTRY_TOKEN, REGISTRY, "01a269d0-0000-7000-8000-0000000000b3", TOKEN),
        )
    ]
    answer = desk.hub.root.post("/v1/platform/central-secrets", json={"items": items})
    assert answer.status_code == 200, answer.text
    assert [entry["result"] for entry in answer.json()["results"]] == ["stored"] * 2
    listing = desk.hub.root.get("/v1/platform/central-secrets").json()["secrets"]
    assert sorted((entry["kind"], entry["name"]) for entry in listing) == [
        ("github_app", "example-builds"),
        ("registry_token", REGISTRY),
    ]
    got = desk.client(executor).get("/v1/device/central-secrets").json()["secrets"]
    assert sorted(item["kind"] for item in got) == ["github_app", "registry_token"]
    assert "dckr_pat_example" not in str(listing)
    assert "dckr_pat_example" not in str(got)
    with desk.hub.pool.connection() as connection, connection.transaction():
        answer_kinds = secrets.store_items(connection, root_public(), items[:1], NOW)
    assert answer_kinds["results"][0]["result"] == secrets.KEPT


# -- the operator's command ------------------------------------------------------------------------------------------


def args(**over: Any) -> argparse.Namespace:
    values: dict[str, Any] = {"kind": "registry", "file": None, "remove": False, "name": None, "owner": None}
    values.update({name: None for names in cli.KIND_OPTIONS.values() for name in names})
    values.update(over)
    return argparse.Namespace(**values)


def _stdin(monkeypatch: pytest.MonkeyPatch, data: bytes) -> None:
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(data)))


def _opened(operator: Any, kem: X25519PrivateKey, device: str) -> executor_secrets.Opened:
    [item] = operator.posted[0]["items"]
    return executor_secrets.verify_open(root_public(), device, kem, item)


@pytest.fixture
def sealing(desk: Desk, operator_of: Any, monkeypatch: pytest.MonkeyPatch) -> Any:  # noqa: F811
    """An operator whose one central executor holds the X25519 key the test opens with."""
    executor: Actor = desk.fleet.platform_device()[0]
    log = verify_platform_log(desk.fleet.platform.entries, b64u_encode(root_public()))
    kem = X25519PrivateKey.generate()
    found = {executor.id: kem.public_key().public_bytes_raw()}
    monkeypatch.setattr(cli, "central_recipients", lambda _log, _certificates, _root: found)

    def make() -> tuple[Any, X25519PrivateKey, str]:
        return operator_of([certificate(desk, executor)], [], log), kem, executor.id

    return make


def test_the_operator_seals_a_registry_token_from_standard_input(sealing: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    operator, kem, device = sealing()
    _stdin(monkeypatch, b"dckr_pat_example\n")
    out = io.StringIO()
    over = {"username": "example-org", "token_host": "auth.docker.io"}
    cli.central_command(operator, args(platform_command="secret", name=REGISTRY, file="-", **over), out)
    opened = _opened(operator, kem, device)
    assert (opened.value, opened.username, opened.token_host) == ("dckr_pat_example", "example-org", "auth.docker.io")
    assert f"secret registry_token {REGISTRY} version 1: {device}:stored" in out.getvalue()
    assert "dckr_pat_example" not in out.getvalue()
    assert "dckr_pat_example" not in str(operator.posted)
    removing, _kem, _device = sealing()
    cli.put_secret(removing, args(name=REGISTRY, remove=True), io.StringIO())
    assert _opened(removing, kem, device).removed is True


def test_the_operator_seals_the_key_of_the_app_from_a_file_or_standard_input(
    sealing: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    key = tmp_path / "app.pem"
    key.write_text(PEM.replace("\n", "\r\n") + "\n")
    operator, kem, device = sealing()
    cli.put_secret(operator, args(kind="github-app", name="example-builds", file=str(key), app_id=12345), io.StringIO())
    opened = _opened(operator, kem, device)
    assert (opened.value, opened.app_id) == (PEM, 12345)
    from_stdin, _kem, _device = sealing()
    _stdin(monkeypatch, PEM.encode())
    cli.put_secret(from_stdin, args(kind="github-app", name="example-builds", file="-", app_id=7), io.StringIO())
    assert _opened(from_stdin, kem, device).app_id == 7


def test_the_operator_command_refuses_what_does_not_fit(
    sealing: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    operator, _kem, _device = sealing()
    usage = (
        args(file="-"),  # no --name
        args(kind="pool", name="a", file="x"),  # no --owner
        args(kind="platform-key", name="x", file="x"),  # no name for a fixed kind
        args(name=REGISTRY, file="-"),  # the account and the token host
        args(name=REGISTRY, remove=True, username="u"),  # nothing but the name with --remove
        args(kind="github-app", name="example-builds", file="-", username="u", app_id=1),  # an option of another kind
        args(name=REGISTRY, file="-", remove=True),  # exactly one of --file and --remove
        args(kind="github-app", name="example-builds", file="-"),  # the App's ID
    )
    for given in usage:
        with pytest.raises(cli.UsageError):
            cli.put_secret(operator, given, io.StringIO())
    with pytest.raises(cli.Refused) as refused:
        cli.put_secret(operator, args(name="not_a_host", remove=True), io.StringIO())
    assert refused.value.code == "name_invalid"
    with pytest.raises(cli.Refused) as refused:
        cli.put_secret(operator, args(kind="github-app", name="bad name", remove=True), io.StringIO())
    assert refused.value.code == "name_invalid"
    _stdin(monkeypatch, b"not a key")
    with pytest.raises(cli.Refused) as refused:
        cli.put_secret(operator, args(kind="github-app", name="example-builds", file="-", app_id=1), io.StringIO())
    assert refused.value.code == "secret_invalid"
    _stdin(monkeypatch, b"x" * (cli.MAX_KEY_BYTES + 1))
    with pytest.raises(cli.Refused):
        cli.key_value("-")
    _stdin(monkeypatch, b"two words")
    with pytest.raises(cli.Refused):
        cli.secret_value("-")
    # longer than the bound: refused whole, also when blank space at its end would make the rest fit
    for data in (b"x" * (cli.MAX_SECRET_BYTES + 1), b"x" * cli.MAX_SECRET_BYTES + b"\n"):
        _stdin(monkeypatch, data)
        with pytest.raises(cli.Refused) as refused:
            cli.secret_value("-")
        assert refused.value.code == "secret_invalid"
    _stdin(monkeypatch, b"x" * (cli.MAX_SECRET_BYTES - 1) + b"\n")
    assert cli.secret_value("-") == "x" * (cli.MAX_SECRET_BYTES - 1)  # at the bound, its line end included
    with pytest.raises(cli.Refused) as refused:
        cli.key_value(str(tmp_path / "missing"))
    assert refused.value.code == "secret_unreadable"
    _stdin(monkeypatch, b"dckr_pat_example")
    bad = args(name=REGISTRY, file="-", username="bad name", token_host="auth.docker.io")
    with pytest.raises(cli.Refused) as refused:  # the registry body is checked before it is sealed
        cli.put_secret(operator, bad, io.StringIO())
    assert refused.value.code == "body_invalid"
    assert operator.posted == []


def test_the_command_line_takes_the_options() -> None:
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command")
    cli.register(commands)
    base = ["platform", "secret", "--key-file", "k", "--hub", "h"]
    parsed = parser.parse_args([*base, "--kind", "github-app", "--name", "s", "--app-id", "7", "--file", "-"])
    assert (parsed.app_id, parsed.file) == (7, "-")
    parsed = parser.parse_args(
        [*base, "--kind", "registry", "--name", REGISTRY, "--username", "u", "--token-host", "t"]
    )
    assert (parsed.username, parsed.token_host) == ("u", "t")
    with pytest.raises(SystemExit):
        parser.parse_args([*base, "--kind", "build-rule", "--name", "x"])  # a build rule is no secret any more


# -- the executor ----------------------------------------------------------------------------------------------------


def _item(kem: X25519PrivateKey, kind: str, name: str, body: dict[str, Any], *, version: int = 1) -> dict[str, Any]:
    """One item of the executor; the ID follows from kind and name (the operator keeps one ID per kind and name)."""
    number = sum(ord(char) for char in kind + name)
    secret_id = f"01a269d0-0000-7000-8000-{number:012x}"
    return secretformat.seal(
        root_private_key(),
        {**fields(kind, name, version=version), "id": secret_id},
        kem.public_key().public_bytes_raw(),
        body,
    )


def test_the_executor_holds_the_secrets_of_the_builds() -> None:
    kem = X25519PrivateKey.generate()
    held = executor_secrets.CentralSecrets(root_public(), DEVICE, kem)
    held.take(
        [
            _item(kem, "registry_token", REGISTRY, TOKEN),
            _item(kem, "github_app", "example-builds", {"secret": PEM, "app_id": 12345, "recipients": 1}),
            _item(kem, "github_app", "removed-app", REMOVED),
        ]
    )
    registry = held.registry_token(REGISTRY)
    assert registry is not None
    assert (registry.value, registry.username, registry.token_host) == (
        TOKEN["secret"],
        TOKEN["username"],
        TOKEN["token_host"],
    )
    app = held.github_app("example-builds")
    assert app is not None
    assert (app.value, app.app_id) == (PEM, 12345)
    assert held.github_app("removed-app") is None
    assert held.github_app("unknown") is None
    assert held.registry_token("ghcr.io") is None
    assert "dckr_pat_example" not in repr(registry)
    held.take([_item(kem, "registry_token", REGISTRY, REMOVED, version=2)])  # a newer version removes it
    assert held.registry_token(REGISTRY) is None


def test_the_executor_refuses_a_body_or_name_that_does_not_fit() -> None:
    kem = X25519PrivateKey.generate()
    for kind, name, body in (
        ("registry_token", REGISTRY, {**TOKEN, "secret": "x y"}),
        ("github_app", "example-builds", {"secret": PEM, "recipients": 1}),
    ):
        with pytest.raises(executor_secrets.Refused) as refused:
            executor_secrets.verify_open(root_public(), DEVICE, kem, _item(kem, kind, name, body))
        assert refused.value.reason == "body_invalid"
    # a registry name that is no host: the copy of the format refuses the header the hub would refuse
    item = _item(kem, "registry_token", REGISTRY, REMOVED)
    with pytest.raises(executor_secrets.Refused) as refused:
        executor_secrets.verify_open(root_public(), DEVICE, kem, {**item, "name": "not_a_host"})
    assert refused.value.reason == executor_secrets.INVALID


# -- one recipient (the DFX credential policy, "Two classes of secrets") ---------------------------------------------


@pytest.mark.parametrize("recipients", [2, 0, True, "1", None])
def test_a_body_of_the_builds_names_exactly_one_recipient(recipients: Any) -> None:
    for kind, body in (
        (secretformat.REGISTRY_TOKEN, TOKEN),
        (secretformat.GITHUB_APP, {"secret": PEM, "app_id": 1, "recipients": 1}),
        (secretformat.REGISTRY_TOKEN, REMOVED),
    ):
        assert secretformat.body_refusal(kind, {**body, "recipients": recipients}) == secretformat.RECIPIENTS
        without = {key: value for key, value in body.items() if key != "recipients"}
        assert secretformat.body_refusal(kind, without) == secretformat.BODY_INVALID


def test_the_executor_takes_no_version_sealed_to_more_than_one_recipient() -> None:
    """Even an item the root signed and the hub stored: a body that names another number of recipients than one is a
    second copy of a renewable value, and the executor does not take it."""
    kem = X25519PrivateKey.generate()
    item = _item(kem, "registry_token", REGISTRY, {**TOKEN, "recipients": 2})
    with pytest.raises(executor_secrets.Refused) as refused:
        executor_secrets.verify_open(root_public(), DEVICE, kem, item)
    assert refused.value.reason == secretformat.RECIPIENTS
    held = executor_secrets.CentralSecrets(root_public(), DEVICE, kem)
    held.take([item])
    assert held.registry_token(REGISTRY) is None


def test_the_operator_seals_a_secret_of_the_builds_only_for_exactly_one_executor(
    desk: Desk,
    operator_of: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`agent-hub platform central` lists two valid executors: the command refuses before it seals, and posts nothing;
    a secret of another kind still goes to every executor (section 5 of ADR-538 is unchanged)."""
    first, second = desk.fleet.platform_device()[0], desk.fleet.platform_device()[0]
    log = verify_platform_log(desk.fleet.platform.entries, b64u_encode(root_public()))
    two = {
        first.id: X25519PrivateKey.generate().public_key().public_bytes_raw(),
        second.id: X25519PrivateKey.generate().public_key().public_bytes_raw(),
    }
    monkeypatch.setattr(cli, "central_recipients", lambda _log, _certificates, _root: two)
    operator = operator_of([certificate(desk, first), certificate(desk, second)], [], log)
    for kind, over in (
        ("registry", {"name": REGISTRY, "remove": True}),
        ("github-app", {"name": "example-builds", "remove": True}),
        ("image-signing", {"name": "images", "remove": True}),
    ):
        with pytest.raises(cli.Refused) as refused:
            cli.put_secret(operator, args(kind=kind, **over), io.StringIO())
        assert refused.value.code == cli.BUILD_SECRET_RECIPIENTS
    assert operator.posted == []
    _stdin(monkeypatch, b"sk-platform")
    cli.put_secret(operator, args(kind="platform-key", file="-"), io.StringIO())
    assert len(operator.posted[0]["items"]) == 2


def test_the_hub_stores_no_second_recipient_of_a_version_of_the_builds(desk: Desk) -> None:
    first: Actor = desk.fleet.platform_device()[0]
    second: Actor = desk.fleet.platform_device()[0]
    for executor in (first, second):
        post(desk, certificate(desk, executor))
    kem = X25519PrivateKey.generate().public_key().public_bytes_raw()
    root = root_private_key()

    def sealed(kind: str, name: str, device: str, body: dict[str, Any]) -> dict[str, Any]:
        return secretformat.seal(root, fields(kind, name, device=device), kem, body)

    both = [sealed(secretformat.REGISTRY_TOKEN, REGISTRY, device, TOKEN) for device in (first.id, second.id)]
    with desk.hub.pool.connection() as connection, connection.transaction():
        answer = secrets.store_items(connection, root_public(), both, NOW)
    assert [entry["result"] for entry in answer["results"]] == [secrets.RECIPIENTS] * 2  # one request, two devices
    with desk.hub.pool.connection() as connection, connection.transaction():
        stored = secrets.store_items(connection, root_public(), both[:1], NOW)
        again = secrets.store_items(connection, root_public(), both[1:], NOW)  # a later request, another device
    assert stored["results"][0]["result"] == secrets.STORED
    assert again["results"][0]["result"] == secrets.RECIPIENTS
    platform = [
        secretformat.seal(
            root,
            {**fields("platform_model_key", "platform", device=device), "id": "01a269d0-0000-7000-8000-0000000000c1"},
            kem,
            {"secret": "K"},
        )
        for device in (first.id, second.id)
    ]
    with desk.hub.pool.connection() as connection, connection.transaction():
        other = secrets.store_items(connection, root_public(), platform, NOW)
    assert [entry["result"] for entry in other["results"]] == [secrets.STORED] * 2  # not a kind of the builds
