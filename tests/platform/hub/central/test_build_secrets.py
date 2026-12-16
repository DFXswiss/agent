"""U-HUB-central (ADR-538 section 4c point 1, step P4, question Q3): the central records of the image builds - the
registry token, the private key of the GitHub App and the build rules are central secrets the operator seals to the
central executors. The operator's command reads a token or a key only from a file or standard input, refuses a build
rule on production, with a reserved channel tag or with cores the catalogue does not offer before it seals; the hub
stores the three kinds like every central secret and opens none; the executor opens them and refuses the same rules."""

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

from agent_hub import vm_size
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
RULE_ID = "01a269d0-0000-7000-8000-0000000000b1"
REGISTRY = "registry-1.docker.io"
RULE = {
    "repo": "example-org/example-api",
    "branch": "develop",
    "app": "agent-ci",
    "registry": REGISTRY,
    "image": "example-org/example-api",
    "tag": "beta",
    "cpus": 4,
}
SIZES = vm_size.ALL_SIZES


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
        "id": RULE_ID,
        "kind": kind,
        "name": name,
        "version": version,
    }


# -- the format ------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({}, None),
        ({"branch": "feature/main"}, None),
        ({"branch": "ahead"}, None),
        ({"tag": "stg"}, None),
        ({"cpus": 16}, None),  # a size of the operator's class M5
        ({"branch": "main"}, secretformat.BRANCH_PRODUCTION),
        ({"branch": "Master"}, secretformat.BRANCH_PRODUCTION),
        ({"branch": "HEAD"}, secretformat.BRANCH_PRODUCTION),
        ({"branch": "orig_head"}, secretformat.BRANCH_PRODUCTION),
        ({"branch": "refs/heads/develop"}, secretformat.BRANCH_PRODUCTION),
        ({"branch": "Heads/develop"}, secretformat.BRANCH_PRODUCTION),
        ({"branch": "tags/v1"}, secretformat.BRANCH_PRODUCTION),
        ({"branch": "remotes/origin/develop"}, secretformat.BRANCH_PRODUCTION),
        ({"branch": "dev elop"}, secretformat.RULE_INVALID),
        ({"branch": "a..b"}, secretformat.RULE_INVALID),
        ({"branch": "develop.lock"}, secretformat.RULE_INVALID),
        ({"branch": "develop."}, secretformat.RULE_INVALID),
        ({"branch": 5}, secretformat.RULE_INVALID),
        ({"tag": "latest"}, secretformat.TAG_RESERVED),
        ({"tag": "LATEST"}, secretformat.TAG_RESERVED),
        ({"tag": "a" * 40}, secretformat.TAG_RESERVED),
        ({"tag": "A" * 64}, secretformat.TAG_RESERVED),
        ({"tag": ".beta"}, secretformat.RULE_INVALID),
        ({"tag": None}, secretformat.RULE_INVALID),
        ({"repo": "no-slash"}, secretformat.RULE_INVALID),
        ({"repo": "example-org/.."}, secretformat.RULE_INVALID),
        ({"repo": 5}, secretformat.RULE_INVALID),
        ({"image": "Example/Api"}, secretformat.RULE_INVALID),
        ({"image": "a/" + "b" * 254}, secretformat.RULE_INVALID),
        ({"app": "bad slug"}, secretformat.RULE_INVALID),
        ({"registry": "localhost"}, secretformat.RULE_INVALID),
        ({"registry": "a" * 60 + ".example"}, secretformat.RULE_INVALID),  # a host, but no name of a record
        ({"cpus": 3}, secretformat.SIZE_INVALID),
        ({"cpus": True}, secretformat.SIZE_INVALID),
        ({"cpus": "4"}, secretformat.SIZE_INVALID),
    ],
)
def test_a_build_rule_is_checked_by_one_rule(change: dict[str, Any], code: str | None) -> None:
    assert secretformat.rule_refusal({**RULE, **change}, SIZES) == code
    assert secretformat.build_body_refusal(secretformat.BUILD_RULE, {"rule": {**RULE, **change}}, SIZES) == code


def test_the_bodies_of_the_three_kinds() -> None:
    refusal = secretformat.build_body_refusal
    token = {"secret": "dckr_pat_example", "username": "example-org", "token_host": "auth.docker.io"}
    app = {"secret": PEM, "app_id": 12345}
    assert refusal(secretformat.REGISTRY_TOKEN, token, SIZES) is None
    assert refusal(secretformat.GITHUB_APP, app, SIZES) is None
    assert refusal(secretformat.BUILD_RULE, {"rule": None}, SIZES) is None  # removed
    for kind in (secretformat.REGISTRY_TOKEN, secretformat.GITHUB_APP):
        assert refusal(kind, {"secret": None}, SIZES) is None  # removed
        assert refusal(kind, {"secret": None, "app_id": 1}, SIZES) == secretformat.BODY_INVALID
        assert refusal(kind, {"app_id": 1}, SIZES) == secretformat.BODY_INVALID
    for kind, body in (
        (secretformat.REGISTRY_TOKEN, {**token, "secret": "two words"}),
        (secretformat.REGISTRY_TOKEN, {**token, "username": "bad name"}),
        (secretformat.REGISTRY_TOKEN, {**token, "token_host": "https://auth"}),
        (secretformat.REGISTRY_TOKEN, {**token, "extra": 1}),
        (secretformat.GITHUB_APP, {**app, "secret": "not a key"}),
        (secretformat.GITHUB_APP, {**app, "secret": PEM + "\n"}),  # not in the form `pem` gives
        (secretformat.GITHUB_APP, {**app, "app_id": 0}),
        (secretformat.GITHUB_APP, {**app, "app_id": True}),
        (secretformat.GITHUB_APP, {**app, "app_id": 2**53}),
        (secretformat.BUILD_RULE, {"rule": None, "extra": 1}),
        (secretformat.BUILD_RULE, "x"),
        ("platform_model_key", {"secret": "K"}),
    ):
        assert refusal(kind, body, SIZES) == secretformat.BODY_INVALID, body
    assert refusal(secretformat.BUILD_RULE, {"rule": "x"}, SIZES) == secretformat.RULE_INVALID


def test_a_key_in_pem_form() -> None:
    assert secretformat.pem(PEM) == PEM
    assert secretformat.pem("\r\n" + PEM.replace("\n", "\r\n") + "\n\n") == PEM  # line ends and blank space
    assert secretformat.pem("  " + PEM.replace("\n", " \n")) == PEM
    assert secretformat.pem("not a key") is None
    longer = PEM.split("\n")
    assert secretformat.pem("\n".join(longer[:1] + longer[1:-1] * 3 + longer[-1:])) is None  # more than 60 lines


def test_the_names_of_the_three_kinds() -> None:
    kem = X25519PrivateKey.generate().public_key().public_bytes_raw()
    root = root_private_key()
    for kind, name in (
        (secretformat.REGISTRY_TOKEN, REGISTRY),
        (secretformat.GITHUB_APP, "agent-ci"),
        (secretformat.BUILD_RULE, "api-beta"),
    ):
        item = secretformat.seal(root, fields(kind, name), kem, {"secret": None})
        assert secretformat.verify(root_public(), item)["name"] == name
    for kind, name in ((secretformat.REGISTRY_TOKEN, "not_a_host"), (secretformat.BUILD_RULE, "bad name")):
        with pytest.raises(CryptoError):
            secretformat.seal(root, fields(kind, name), kem, {"secret": None})


# -- the hub ---------------------------------------------------------------------------------------------------------


def test_the_hub_stores_the_three_kinds_and_hands_them_to_the_executor(desk: Desk) -> None:
    """The migration `20261216094507_central_secret_build_kinds` widens the kinds of `hub.central_secret`, the route
    takes them, and the executor gets its own entries; the hub never opens one."""
    executor: Actor = desk.fleet.platform_device()[0]
    post(desk, certificate(desk, executor))
    features(desk, executor, "central.secrets")
    kem = X25519PrivateKey.generate().public_key().public_bytes_raw()
    root = root_private_key()
    items = [
        secretformat.seal(
            root,
            {**fields(kind, name, device=executor.id), "id": secret_id},
            kem,
            body,
        )
        for kind, name, secret_id, body in (
            (secretformat.BUILD_RULE, "api-beta", "01a269d0-0000-7000-8000-0000000000b1", {"rule": RULE}),
            (secretformat.GITHUB_APP, "agent-ci", "01a269d0-0000-7000-8000-0000000000b2", {"secret": PEM, "app_id": 1}),
            (
                secretformat.REGISTRY_TOKEN,
                REGISTRY,
                "01a269d0-0000-7000-8000-0000000000b3",
                {"secret": "dckr_pat_example", "username": "example-org", "token_host": "auth.docker.io"},
            ),
        )
    ]
    answer = desk.hub.root.post("/v1/platform/central-secrets", json={"items": items})
    assert answer.status_code == 200, answer.text
    assert [entry["result"] for entry in answer.json()["results"]] == ["stored"] * 3
    listing = desk.hub.root.get("/v1/platform/central-secrets").json()["secrets"]
    assert sorted((entry["kind"], entry["name"]) for entry in listing) == [
        ("build_rule", "api-beta"),
        ("github_app", "agent-ci"),
        ("registry_token", REGISTRY),
    ]
    got = desk.client(executor).get("/v1/device/central-secrets").json()["secrets"]
    assert sorted(item["kind"] for item in got) == ["build_rule", "github_app", "registry_token"]
    assert "dckr_pat_example" not in str(listing)
    assert "dckr_pat_example" not in str(got)
    with desk.hub.pool.connection() as connection, connection.transaction():
        answer_kinds = secrets.store_items(connection, root_public(), items[:1], NOW)
    assert answer_kinds["results"][0]["result"] == secrets.KEPT


# -- the operator's command ------------------------------------------------------------------------------------------


def args(**over: Any) -> argparse.Namespace:
    values: dict[str, Any] = {"kind": "build-rule", "file": None, "remove": False, "name": None, "owner": None}
    values.update({name: None for names in cli.KIND_OPTIONS.values() for name in names})
    values.update(over)
    return argparse.Namespace(**values)


def rule_args(**over: Any) -> argparse.Namespace:
    return args(**{"name": "api-beta", **RULE, **over})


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


def test_the_operator_seals_a_build_rule_and_removes_it(sealing: Any) -> None:
    operator, kem, device = sealing()
    out = io.StringIO()
    cli.central_command(operator, args(platform_command="secret", **vars(rule_args())), out)
    opened = _opened(operator, kem, device)
    assert (opened.kind, opened.name, opened.rule, opened.value) == ("build_rule", "api-beta", RULE, None)
    assert f"secret build_rule api-beta version 1: {device}:stored" in out.getvalue()
    removing, _kem, _device = sealing()
    cli.put_secret(removing, args(name="api-beta", remove=True), io.StringIO())
    removed = _opened(removing, kem, device)
    assert (removed.rule, removed.removed) == (None, True)


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"branch": "main"}, "build_branch_production"),
        ({"branch": "refs/heads/develop"}, "build_branch_production"),
        ({"tag": "latest"}, "build_tag_reserved"),
        ({"tag": "f" * 40}, "build_tag_reserved"),
        ({"cpus": 3}, "vm_size_invalid"),
        ({"image": "Example/Api"}, "build_rule_invalid"),
    ],
)
def test_the_operator_refuses_a_rule_before_it_seals(sealing: Any, change: dict[str, Any], code: str) -> None:
    operator, _kem, _device = sealing()
    with pytest.raises(cli.Refused) as refused:
        cli.put_secret(operator, rule_args(**change), io.StringIO())
    assert refused.value.code == code
    assert operator.posted == []  # nothing sealed, nothing sent


def test_the_operator_seals_a_registry_token_from_standard_input(sealing: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    operator, kem, device = sealing()
    _stdin(monkeypatch, b"dckr_pat_example\n")
    out = io.StringIO()
    over = {"username": "example-org", "token_host": "auth.docker.io"}
    cli.put_secret(operator, args(kind="registry", name=REGISTRY, file="-", **over), out)
    opened = _opened(operator, kem, device)
    assert (opened.value, opened.username, opened.token_host) == ("dckr_pat_example", "example-org", "auth.docker.io")
    assert "dckr_pat_example" not in out.getvalue()
    assert "dckr_pat_example" not in str(operator.posted)


def test_the_operator_seals_the_key_of_the_app_from_a_file_or_standard_input(
    sealing: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    key = tmp_path / "app.pem"
    key.write_text(PEM.replace("\n", "\r\n") + "\n")
    operator, kem, device = sealing()
    cli.put_secret(operator, args(kind="github-app", name="agent-ci", file=str(key), app_id=12345), io.StringIO())
    opened = _opened(operator, kem, device)
    assert (opened.value, opened.app_id) == (PEM, 12345)
    from_stdin, _kem, _device = sealing()
    _stdin(monkeypatch, PEM.encode())
    cli.put_secret(from_stdin, args(kind="github-app", name="agent-ci", file="-", app_id=7), io.StringIO())
    assert _opened(from_stdin, kem, device).app_id == 7


def test_the_operator_command_refuses_what_does_not_fit(
    sealing: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    operator, _kem, _device = sealing()
    usage = (
        args(),  # no --name
        args(kind="pool", name="a", file="x"),  # no --owner
        args(kind="platform-key", name="x", file="x"),  # no name for a fixed kind
        rule_args(file="x"),  # a rule takes no file
        rule_args(tag=None),  # every option of a rule
        args(name="api-beta", remove=True, tag="beta"),  # nothing but the name with --remove
        rule_args(username="u"),  # an option of another kind
        args(kind="registry", name=REGISTRY, file="-"),  # the account and the token host
        args(kind="registry", name=REGISTRY, file="-", remove=True),  # exactly one of --file and --remove
        args(kind="github-app", name="agent-ci", file="-"),  # the App's ID
    )
    for given in usage:
        with pytest.raises(cli.UsageError):
            cli.put_secret(operator, given, io.StringIO())
    with pytest.raises(cli.Refused) as refused:
        cli.put_secret(operator, rule_args(name="bad name"), io.StringIO())
    assert refused.value.code == "name_invalid"
    with pytest.raises(cli.Refused) as refused:
        cli.put_secret(operator, args(kind="registry", name="not_a_host", remove=True), io.StringIO())
    assert refused.value.code == "name_invalid"
    _stdin(monkeypatch, b"not a key")
    with pytest.raises(cli.Refused) as refused:
        cli.put_secret(operator, args(kind="github-app", name="agent-ci", file="-", app_id=1), io.StringIO())
    assert refused.value.code == "secret_invalid"
    _stdin(monkeypatch, b"x" * (cli.MAX_KEY_BYTES + 1))
    with pytest.raises(cli.Refused):
        cli.key_value("-")
    _stdin(monkeypatch, b"two words")
    with pytest.raises(cli.Refused):
        cli.secret_value("-")
    with pytest.raises(cli.Refused) as refused:
        cli.key_value(str(tmp_path / "missing"))
    assert refused.value.code == "secret_unreadable"
    _stdin(monkeypatch, b"dckr_pat_example")
    bad = args(kind="registry", name=REGISTRY, file="-", username="bad name", token_host="auth.docker.io")
    with pytest.raises(cli.Refused) as refused:  # the registry body is checked before it is sealed
        cli.put_secret(operator, bad, io.StringIO())
    assert refused.value.code == "body_invalid"
    assert operator.posted == []


def test_the_command_line_takes_the_options() -> None:
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command")
    cli.register(commands)
    parsed = parser.parse_args(
        [
            "platform",
            "secret",
            "--key-file",
            "k",
            "--hub",
            "https://hub.example",
            "--kind",
            "build-rule",
            "--name",
            "api-beta",
            *[part for name, value in RULE.items() for part in (f"--{name}", str(value))],
        ]
    )
    assert {name: getattr(parsed, name) for name in RULE} == RULE
    parsed = parser.parse_args(
        ["platform", "secret", "--key-file", "k", "--hub", "h", "--kind", "github-app", "--name", "s", "--app-id", "7"]
    )
    assert (parsed.app_id, parsed.file) == (7, None)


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


def test_the_executor_holds_the_records_of_the_builds() -> None:
    kem = X25519PrivateKey.generate()
    logged: list[str] = []
    held = executor_secrets.CentralSecrets(root_public(), DEVICE, kem, logged.append)
    token = {"secret": "dckr_pat_example", "username": "example-org", "token_host": "auth.docker.io"}
    held.take(
        [
            _item(kem, "registry_token", REGISTRY, token),
            _item(kem, "github_app", "agent-ci", {"secret": PEM, "app_id": 12345}),
            _item(kem, "build_rule", "b-rule", {"rule": RULE}),
            _item(kem, "build_rule", "a-rule", {"rule": {**RULE, "branch": "staging", "tag": "stg"}}),
            _item(kem, "build_rule", "gone", {"rule": None}),
            _item(kem, "build_rule", "prod", {"rule": {**RULE, "branch": "main"}}),
            _item(kem, "build_rule", "latest", {"rule": {**RULE, "tag": "latest"}}),
            _item(kem, "build_rule", "size", {"rule": {**RULE, "cpus": 3}}),
            _item(kem, "github_app", "removed-app", {"secret": None}),
        ]
    )
    registry = held.registry_token(REGISTRY)
    assert registry is not None
    assert (registry.value, registry.username, registry.token_host) == (
        "dckr_pat_example",
        "example-org",
        "auth.docker.io",
    )
    app = held.github_app("agent-ci")
    assert app is not None
    assert (app.value, app.app_id) == (PEM, 12345)
    assert held.github_app("removed-app") is None
    assert held.github_app("unknown") is None
    assert held.registry_token("ghcr.io") is None
    assert [rule.name for rule in held.build_rules()] == ["b-rule", "a-rule"]  # as listed; removed and refused out
    assert held.build_rules()[0].rule == RULE
    assert sorted(line.split("reason=")[1] for line in logged) == [
        "build_branch_production",
        "build_tag_reserved",
        "vm_size_invalid",
    ]
    assert "dckr_pat_example" not in repr(registry)
    # a newer version removes a rule
    held.take([{**_item(kem, "build_rule", "b-rule", {"rule": None}, version=2)}])
    assert [rule.name for rule in held.build_rules()] == ["a-rule"]


def test_the_executor_refuses_a_body_or_name_that_does_not_fit() -> None:
    kem = X25519PrivateKey.generate()
    for kind, name, body, reason in (
        (
            "registry_token",
            REGISTRY,
            {"secret": "x y", "username": "u", "token_host": "auth.docker.io"},
            "body_invalid",
        ),
        ("github_app", "agent-ci", {"secret": PEM}, "body_invalid"),
        ("build_rule", "x", {"rule": "x"}, "build_rule_invalid"),
    ):
        with pytest.raises(executor_secrets.Refused) as refused:
            executor_secrets.verify_open(root_public(), DEVICE, kem, _item(kem, kind, name, body))
        assert refused.value.reason == reason
    # a registry name that is no host: the copy of the format refuses the header the hub would refuse
    item = _item(kem, "registry_token", REGISTRY, {"secret": None})
    with pytest.raises(executor_secrets.Refused) as refused:
        executor_secrets.verify_open(root_public(), DEVICE, kem, {**item, "name": "not_a_host"})
    assert refused.value.reason == executor_secrets.INVALID
