"""U-HUB-central (ADR-538 section 4c, amendment of #1632): the external image rules - their format and checks on both
sides (`agent_hub.central.buildrule` and its runner copy), the hub's store and route, the operator's commands
`build-rule --kind external` and `secret --kind image-signing`, and the listing of the published digests."""

from __future__ import annotations

import argparse
import io
from typing import Any

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa

from agent_hub import vm_size
from agent_hub.central import buildrule, secretformat
from agent_hub.platform import cli
from agent_runner.crypto.centralsecrets import buildrule as executor_rule
from agent_runner.crypto.centralsecrets import secretformat as executor_format
from tests.platform.hub.credentials.support import Desk

from .test_build_rules import OTHER_ID, RULE, TASK_ID, Operator, _store, _task, signed

SIZES = vm_size.ALL_SIZES
SOURCE = "https://github.com/example-vendor/example-sdk.git"
EXTERNAL: dict[str, Any] = {
    "kind": "external",
    "task": TASK_ID,
    "repo": "example-org/recipes",
    "branch": "develop",
    "path": "infrastructure/images/lnurl",
    "sources": [SOURCE],
    "app": "example-builds",
    "registry": "registry-1.docker.io",
    "image": "example-org/example-lnurl",
    "fail_on": "critical",
    "signing": "images",
    "cpus": 4,
    "timeout_seconds": 3600,
    "max_bytes": 8 * 1024**3,
}


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({}, None),
        ({"fail_on": "high", "sources": [SOURCE, "https://gitlab.example.org/group/sub/project"]}, None),
        ({"kind": "branch"}, buildrule.RULE_INVALID),  # a branch rule names no kind
        ({"tag": "beta"}, buildrule.RULE_INVALID),  # an external rule writes no channel tag
        ({"path": "../etc"}, buildrule.RULE_INVALID),
        ({"path": "a/../b"}, buildrule.RULE_INVALID),
        ({"path": "/abs"}, buildrule.RULE_INVALID),
        ({"sources": []}, buildrule.RULE_INVALID),
        ({"sources": [SOURCE, SOURCE]}, buildrule.RULE_INVALID),
        ({"sources": "https://github.com/a/b"}, buildrule.RULE_INVALID),
        ({"sources": ["http://github.com/example-vendor/example-sdk.git"]}, buildrule.RULE_INVALID),
        ({"sources": ["https://user:pw@github.com/a/b"]}, buildrule.RULE_INVALID),
        ({"sources": ["https://github.com:8443/a/b"]}, buildrule.RULE_INVALID),
        ({"sources": ["https://github.com/a/b?x=1"]}, buildrule.RULE_INVALID),
        ({"sources": ["https://github.com/a/../b"]}, buildrule.RULE_INVALID),
        ({"sources": [f"https://github.com/a/b{i}" for i in range(17)]}, buildrule.RULE_INVALID),
        ({"fail_on": "none"}, buildrule.RULE_INVALID),
        ({"signing": "bad name"}, buildrule.RULE_INVALID),
        ({"branch": "main"}, buildrule.BRANCH_PRODUCTION),
        ({"cpus": 3}, buildrule.SIZE_INVALID),
    ],
)
def test_an_external_rule_is_checked_by_one_rule_on_both_sides(change: dict[str, Any], code: str | None) -> None:
    rule = {**EXTERNAL, **change}
    assert buildrule.rule_refusal(rule, SIZES) == code
    assert executor_rule.rule_refusal(rule, SIZES) == code
    without = {key: value for key, value in EXTERNAL.items() if key != "signing"}
    assert buildrule.rule_refusal(without, SIZES) == buildrule.RULE_INVALID


def test_the_kinds_of_rule() -> None:
    assert buildrule.kind_of(RULE) == "branch"
    assert buildrule.kind_of(EXTERNAL) == buildrule.EXTERNAL
    assert buildrule.kind_of({**RULE, "kind": "other"}) == "branch"


def test_the_conflicts_across_the_kinds() -> None:
    other_path = {**EXTERNAL, "path": "infrastructure/images/other", "image": "example-org/other"}
    assert buildrule.conflict(EXTERNAL, [other_path]) is None  # two recipes of one branch
    assert buildrule.conflict(EXTERNAL, [{**other_path, "path": EXTERNAL["path"]}]) == buildrule.CONFLICT
    assert buildrule.conflict(EXTERNAL, [{**other_path, "image": EXTERNAL["image"]}]) == buildrule.CONFLICT
    branch_of_recipes = {**RULE, "repo": EXTERNAL["repo"], "branch": "develop"}
    assert buildrule.conflict(EXTERNAL, [branch_of_recipes]) is None  # a branch rule of the same branch: another image
    assert buildrule.conflict(EXTERNAL, [{**branch_of_recipes, "image": EXTERNAL["image"]}]) == buildrule.CONFLICT
    assert buildrule.conflict(RULE, [{**EXTERNAL, "repo": RULE["repo"], "branch": RULE["branch"]}]) is None
    assert buildrule.conflict(RULE, [{**RULE, "tag": "stg", "branch": "staging"}]) is None  # same image, other tag
    assert buildrule.conflict(RULE, [{**RULE, "tag": "stg"}]) == buildrule.CONFLICT  # same branch
    assert executor_rule.conflict(EXTERNAL, [other_path]) is None


def test_the_hub_stores_an_external_rule_and_refuses_what_does_not_fit(desk: Desk) -> None:
    assert _store(desk, signed(EXTERNAL, label="lnurl"))["result"] == "stored"
    clash = {**EXTERNAL, "image": "example-org/web", "task": TASK_ID}
    answer = _store(desk, signed(clash, id=OTHER_ID, label="web"))
    assert (answer["result"], answer.get("reason")) == ("refused", buildrule.CONFLICT)  # the same recipe directory
    answer = _store(desk, signed({**EXTERNAL, "tag": "beta"}, id=OTHER_ID, label="web"))
    assert (answer["result"], answer.get("reason")) == ("refused", buildrule.RULE_INVALID)


def test_the_route_stores_exactly_the_signed_rule_and_lists_the_published(desk: Desk) -> None:
    _task(desk)
    branch = desk.hub.root.post("/v1/platform/build-rules", json={"item": signed()})
    assert branch.json()["result"] == "stored"  # a branch rule: no field the operator did not sign
    item = signed(EXTERNAL, id=OTHER_ID, label="lnurl")
    answer = desk.hub.root.post("/v1/platform/build-rules", json={"item": item})
    assert answer.status_code == 200, answer.text
    assert answer.json()["result"] == "stored"
    listing = desk.hub.root.get("/v1/platform/build-rules").json()
    assert {rule["label"]: rule["rule"] for rule in listing["rules"]} == {"api-beta": RULE, "lnurl": EXTERNAL}
    assert listing["published"] == []


# -- the operator's commands -----------------------------------------------------------------------------------------


def external_args(**over: Any) -> argparse.Namespace:
    values: dict[str, Any] = {
        "label": "lnurl",
        "remove": False,
        **{key: value for key, value in EXTERNAL.items() if key != "fail_on"},
        "fail_on": None,
        "tag": None,
    }
    values.update(over)
    return argparse.Namespace(**values)


def test_the_operator_signs_an_external_rule(desk: Desk) -> None:
    operator = Operator(desk)
    out = io.StringIO()
    cli.put_build_rule(operator, external_args(), out)  # type: ignore[arg-type]
    assert out.getvalue() == "build-rule lnurl version 1: stored\n"
    assert operator.posted[0]["item"]["rule"] == EXTERNAL  # fail_on defaults to critical
    cli.put_build_rule(operator, external_args(fail_on="high"), out)  # type: ignore[arg-type]
    assert operator.posted[1]["item"]["rule"]["fail_on"] == "high"


@pytest.mark.parametrize(
    ("args", "error"),
    [
        (external_args(tag="beta"), cli.UsageError),
        (external_args(sources=None), cli.UsageError),
        (external_args(path=None), cli.UsageError),
        (external_args(kind=None), cli.UsageError),  # a branch rule takes no --path, --source, --fail-on, --signing
        (external_args(remove=True, **{**dict.fromkeys(EXTERNAL), "kind": "external"}), cli.UsageError),
        (external_args(sources=["http://github.com/a/b"]), cli.Refused),
    ],
)
def test_the_operator_command_refuses_an_external_rule_out_of_form(
    desk: Desk, args: argparse.Namespace, error: type[Exception]
) -> None:
    operator = Operator(desk)
    with pytest.raises(error):
        cli.put_build_rule(operator, args, io.StringIO())  # type: ignore[arg-type]
    assert operator.posted == []


def test_the_command_line_takes_the_external_options() -> None:
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command")
    cli.register(commands)
    parsed = parser.parse_args(
        [
            "platform",
            "build-rule",
            "--key-file",
            "k",
            "--hub",
            "h",
            "--label",
            "lnurl",
            "--kind",
            "external",
            "--path",
            "p",
            "--source",
            SOURCE,
            "--source",
            "https://github.com/a/b",
            "--fail-on",
            "high",
            "--signing",
            "images",
        ]
    )
    assert (parsed.kind, parsed.path, parsed.sources, parsed.fail_on, parsed.signing) == (
        "external",
        "p",
        [SOURCE, "https://github.com/a/b"],
        "high",
        "images",
    )
    parsed = parser.parse_args(["platform", "central-builds", "--key-file", "k", "--hub", "h"])
    assert parsed.platform_command == "central-builds"


class Listing:
    def __init__(self, published: list[dict[str, Any]]) -> None:
        self.published = published

    def request(self, method: str, target: str, body: Any = None) -> Any:
        assert (method, target) == ("GET", "/v1/platform/build-rules")
        return {"rules": [], "published": self.published}


def test_the_operator_lists_the_digest_to_pin() -> None:
    image = {
        "label": "lnurl",
        "rule_id": OTHER_ID,
        "image": "example-org/example-lnurl",
        "head": "a" * 40,
        "digest": "sha256:" + "d" * 64,
        "tag": "0.28.3-a2732768-r1",
        "at": "2026-12-18T12:00:00.000Z",
    }
    out = io.StringIO()
    cli.central_command(Listing([image]), argparse.Namespace(platform_command="central-builds"), out)  # type: ignore[arg-type]
    assert out.getvalue() == (
        f"lnurl example-org/example-lnurl@sha256:{'d' * 64} tag 0.28.3-a2732768-r1 head {'a' * 40}"
        " at 2026-12-18T12:00:00.000Z\n"
    )
    out = io.StringIO()
    cli.show_published(Listing([]), out)  # type: ignore[arg-type]
    assert out.getvalue() == "no external image published\n"


# -- the signing key -------------------------------------------------------------------------------------------------


def pem(key: Any, form: Any = serialization.PrivateFormat.PKCS8) -> str:
    return str(key.private_bytes(serialization.Encoding.PEM, form, serialization.NoEncryption()).decode().strip())


P256 = ec.generate_private_key(ec.SECP256R1())


def test_the_signing_key_is_an_unencrypted_p256_key_in_pkcs8() -> None:
    assert secretformat.signing_key(pem(P256)) is not None
    assert secretformat.body_refusal(secretformat.IMAGE_SIGNING, {"secret": pem(P256), "recipients": 1}) is None
    assert executor_format.body_refusal(executor_format.IMAGE_SIGNING, {"secret": pem(P256), "recipients": 1}) is None
    assert secretformat.body_refusal(secretformat.IMAGE_SIGNING, {"secret": None, "recipients": 1}) is None  # a removal
    encrypted = (
        P256.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.BestAvailableEncryption(b"passphrase"),
        )
        .decode()
        .strip()
    )
    for refused in (
        pem(ec.generate_private_key(ec.SECP384R1())),
        pem(rsa.generate_private_key(public_exponent=65537, key_size=2048)),
        pem(P256, serialization.PrivateFormat.TraditionalOpenSSL),
        encrypted,
        pem(P256).replace(pem(P256).splitlines()[1], "A" * 64),  # the PKCS#8 lines of no key
        42,
    ):
        assert secretformat.signing_key(refused) is None
        body = {"secret": refused, "recipients": 1}
        assert secretformat.body_refusal(secretformat.IMAGE_SIGNING, body) == secretformat.BODY_INVALID
    assert (
        secretformat.body_refusal(secretformat.IMAGE_SIGNING, {"secret": pem(P256), "recipients": 1, "x": 1})
        == "body_invalid"
    )


def test_the_operator_reads_the_signing_key_only_from_a_file_or_standard_input(tmp_path: Any) -> None:
    (tmp_path / "key.pem").write_text(pem(P256) + "\n")
    assert cli.signing_key_value(str(tmp_path / "key.pem")) == pem(P256)
    (tmp_path / "rsa.pem").write_text(pem(rsa.generate_private_key(public_exponent=65537, key_size=2048)))
    (tmp_path / "big.pem").write_text("x" * (cli.MAX_SIGNING_KEY_BYTES + 1))
    for name in ("rsa.pem", "big.pem", "missing.pem"):
        with pytest.raises(cli.Refused):
            cli.signing_key_value(str(tmp_path / name))
    args = argparse.Namespace(remove=False, file=str(tmp_path / "key.pem"))
    assert cli.secret_body(secretformat.IMAGE_SIGNING, args) == {"secret": pem(P256), "recipients": 1}
    assert cli.SECRET_KINDS["image-signing"] == secretformat.IMAGE_SIGNING
    assert secretformat.IMAGE_SIGNING in cli.NAMED_KINDS


class Secrets:
    def __init__(self, secrets: list[dict[str, Any]]) -> None:
        self.secrets = secrets

    def request(self, method: str, target: str, body: Any = None) -> Any:
        assert (method, target) == ("GET", "/v1/platform/central-secrets")
        return {"secrets": self.secrets}


def test_the_operator_lists_the_secrets_and_their_recipients() -> None:
    """The read-only check before and after the release: every version with its recipients; a version of the builds
    for several recipients is marked, since no executor of this release takes it."""
    one, two = "01a27e33-0000-7000-8000-0000000000f1", "01a27e33-0000-7000-8000-0000000000f2"
    listed = [
        {"id": OTHER_ID, "kind": "registry_token", "name": "registry-1.docker.io", "version": 3, "devices": [one, two]},
        {"id": OTHER_ID, "kind": "image_signing", "name": "images", "version": 1, "devices": [one]},
        {"id": OTHER_ID, "kind": "platform_model_key", "name": "platform", "version": 2, "devices": [one, two]},
    ]
    out = io.StringIO()
    cli.central_command(Secrets(listed), argparse.Namespace(platform_command="central-secrets"), out)  # type: ignore[arg-type]
    assert out.getvalue().splitlines() == [
        f"registry_token registry-1.docker.io version 3 recipients {one} {two}"
        " - several recipients: store again for one",
        f"image_signing images version 1 recipients {one}",
        f"platform_model_key platform version 2 recipients {one} {two}",
    ]
    out = io.StringIO()
    cli.show_secrets(Secrets([]), out)  # type: ignore[arg-type]
    assert out.getvalue() == "no central secret\n"
