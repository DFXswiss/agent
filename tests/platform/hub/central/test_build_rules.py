"""U-HUB-central (ADR-538 section 4c point 1, step P4, question Q3): the build rules of the image builds are
root-signed records the hub stores in clear (rule E-88) - the format and its one check of a rule
(`agent_hub.central.buildrule`, copied to the runner for the central executor), the hub's store with its refusals
across the rules (`agent_hub.central.build_rules`, real PostgreSQL), and the operator's command `build-rule`."""

from __future__ import annotations

import argparse
import io
from datetime import UTC, datetime
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from agent_hub import vm_size
from agent_hub.central import build_rules, buildrule
from agent_hub.crypto.errors import CryptoError
from agent_hub.errors import HubError
from agent_hub.platform import cli
from agent_runner import vm_size as runner_sizes
from agent_runner.crypto.centralsecrets import buildrule as executor_rule
from tests.platform.hub.conftest import root_private_key
from tests.platform.hub.credentials.support import Desk

from .test_central import root_public

NOW = datetime(2026, 12, 16, 10, 0, tzinfo=UTC)
RULE_ID = "01a27e33-0000-7000-8000-0000000000d1"
OTHER_ID = "01a27e33-0000-7000-8000-0000000000d2"
TASK_ID = "01a27e33-0000-7000-8000-0000000000e1"
SIZES = vm_size.ALL_SIZES
RULE = {
    "task": TASK_ID,
    "repo": "example-org/example-api",
    "branch": "develop",
    "app": "example-builds",
    "registry": "registry-1.docker.io",
    "image": "example-org/example-api",
    "tag": "beta",
    "cpus": 4,
    "timeout_seconds": 3600,
    "max_bytes": 8 * 1024**3,
}
OPTIONS = {
    **RULE,
    "image": "example-org/example-server",
    "context": "deploy/server",
    "dockerfile": "Dockerfile",
    "version_file": "build.conf",
    "version_key": "IMAGE",
    "paths": ["deploy/server"],
}
"""A rule with every optional field (ADR-865 section 7)."""
BUILD_CONF = (
    "# The source of the image (comment lines are skipped).\n"
    "REPO=https://github.com/example/server.git\n"
    "TAG=0.28.3\n"
    "COMMIT=a273276885f94cdc52366b9c85993648cd1d7445\n"
    "IMAGE=example/server:0.28.3-a2732768\n"
)
"""A version file of the form the rule's `version_file` reads: one `KEY=value` per line."""


def fields(rule: dict[str, Any] | None = RULE, **over: Any) -> dict[str, Any]:
    """The fields of a version of the rule; `rule` None is its removal (`removed`)."""
    found = {"created_at": "2026-12-16T10:00:00.000Z", "id": RULE_ID, "label": "api-beta", "removed": rule is None}
    found.update({"rule": rule, "version": 1})
    found.update(over)
    return found


def signed(rule: dict[str, Any] | None = RULE, **over: Any) -> dict[str, Any]:
    return buildrule.sign(root_private_key(), fields(rule, **over))


# -- the format ------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({}, None),
        ({"branch": "feature/main"}, None),
        ({"branch": "ahead"}, None),
        ({"tag": "stg"}, None),
        ({"cpus": 16}, None),  # a size of the operator's class M5
        ({"timeout_seconds": 60, "max_bytes": 1024**2}, None),
        ({"branch": "main"}, buildrule.BRANCH_PRODUCTION),
        ({"branch": "Master"}, buildrule.BRANCH_PRODUCTION),
        ({"branch": "HEAD"}, buildrule.BRANCH_PRODUCTION),
        ({"branch": "orig_head"}, buildrule.BRANCH_PRODUCTION),
        ({"branch": "refs/heads/develop"}, buildrule.BRANCH_PRODUCTION),
        ({"branch": "Heads/develop"}, buildrule.BRANCH_PRODUCTION),
        ({"branch": "tags/v1"}, buildrule.BRANCH_PRODUCTION),
        ({"branch": "remotes/origin/develop"}, buildrule.BRANCH_PRODUCTION),
        ({"branch": "dev elop"}, buildrule.RULE_INVALID),
        ({"branch": "a..b"}, buildrule.RULE_INVALID),
        ({"branch": "develop.lock"}, buildrule.RULE_INVALID),
        ({"branch": "develop."}, buildrule.RULE_INVALID),
        ({"branch": 5}, buildrule.RULE_INVALID),
        ({"tag": "latest"}, buildrule.TAG_RESERVED),
        ({"tag": "LATEST"}, buildrule.TAG_RESERVED),
        ({"tag": "a" * 40}, buildrule.TAG_RESERVED),
        ({"tag": "A" * 64}, buildrule.TAG_RESERVED),
        ({"tag": ".beta"}, buildrule.RULE_INVALID),
        ({"tag": None}, buildrule.RULE_INVALID),
        ({"repo": "no-slash"}, buildrule.RULE_INVALID),
        ({"repo": "example-org/.."}, buildrule.RULE_INVALID),
        ({"repo": 5}, buildrule.RULE_INVALID),
        ({"image": "Example/Api"}, buildrule.RULE_INVALID),
        ({"image": "a/" + "b" * 254}, buildrule.RULE_INVALID),
        ({"app": "bad slug"}, buildrule.RULE_INVALID),
        ({"registry": "localhost"}, buildrule.RULE_INVALID),
        ({"registry": "a" * 60 + ".example"}, buildrule.RULE_INVALID),  # a host, but no name of a record
        ({"timeout_seconds": 59}, buildrule.RULE_INVALID),
        ({"timeout_seconds": True}, buildrule.RULE_INVALID),
        ({"max_bytes": 64 * 1024**3 + 1}, buildrule.RULE_INVALID),
        ({"cpus": 3}, buildrule.SIZE_INVALID),
        ({"cpus": True}, buildrule.SIZE_INVALID),
        ({"cpus": "4"}, buildrule.SIZE_INVALID),
        ({"task": "not-a-task"}, buildrule.RULE_INVALID),
        ({"task": None}, buildrule.RULE_INVALID),
        # the optional fields (ADR-865 section 7)
        (OPTIONS, None),
        ({"context": "deploy/server"}, None),
        ({"dockerfile": "images/Dockerfile.arm"}, None),
        ({"context": ".github", "dockerfile": ".docker/Dockerfile"}, None),  # a dot may lead a segment
        ({"version_file": "build.conf", "version_key": "IMAGE"}, None),
        ({"paths": ["deploy/server", "shared"]}, None),
        ({"paths": [f"p{index}" for index in range(buildrule.MAX_PATHS)]}, None),
        ({"context": "/" + "/".join(["a"] * 3)}, buildrule.RULE_INVALID),  # absolute
        ({"context": "/srv/server"}, buildrule.RULE_INVALID),
        ({"context": ".."}, buildrule.RULE_INVALID),
        ({"context": "."}, buildrule.RULE_INVALID),  # the root is the absent field
        ({"context": "deploy/../.."}, buildrule.RULE_INVALID),
        ({"context": "deploy/./server"}, buildrule.RULE_INVALID),
        ({"context": "deploy//server"}, buildrule.RULE_INVALID),
        ({"context": "deploy/server/"}, buildrule.RULE_INVALID),
        ({"context": "deploy\\..\\.."}, buildrule.RULE_INVALID),
        ({"context": "deploy server"}, buildrule.RULE_INVALID),
        ({"context": "deploy/$(id)"}, buildrule.RULE_INVALID),
        ({"context": ""}, buildrule.RULE_INVALID),
        ({"context": "-"}, buildrule.RULE_INVALID),  # a segment that starts with `-` reads as an option
        ({"context": "--push"}, buildrule.RULE_INVALID),
        ({"context": "deploy/-server"}, buildrule.RULE_INVALID),
        ({"dockerfile": "-f"}, buildrule.RULE_INVALID),
        ({"paths": ["-x"]}, buildrule.RULE_INVALID),
        ({"context": "deploy/my-server"}, None),  # `-` inside a segment stays
        ({"context": "/".join(["a"] * (buildrule.MAX_SEGMENTS + 1))}, buildrule.RULE_INVALID),
        ({"context": "a" * 100 + "/" + "b" * 100 + "/" + "c" * 60}, buildrule.RULE_INVALID),  # above MAX_PATH
        ({"context": 5}, buildrule.RULE_INVALID),
        ({"context": None}, buildrule.RULE_INVALID),
        ({"dockerfile": "../Dockerfile"}, buildrule.RULE_INVALID),
        ({"dockerfile": "/etc/passwd"}, buildrule.RULE_INVALID),
        ({"version_file": "build.conf"}, buildrule.RULE_INVALID),  # both or neither
        ({"version_key": "IMAGE"}, buildrule.RULE_INVALID),
        ({"version_file": "../build.conf", "version_key": "IMAGE"}, buildrule.RULE_INVALID),
        ({"version_file": "build.conf", "version_key": "IMAGE TAG"}, buildrule.RULE_INVALID),
        ({"version_file": "build.conf", "version_key": "1IMAGE"}, buildrule.RULE_INVALID),
        ({"paths": []}, buildrule.RULE_INVALID),
        ({"paths": "deploy"}, buildrule.RULE_INVALID),
        ({"paths": ["deploy", "deploy"]}, buildrule.RULE_INVALID),
        ({"paths": ["deploy/../.."]}, buildrule.RULE_INVALID),
        ({"paths": ["/deploy"]}, buildrule.RULE_INVALID),
        ({"paths": [5]}, buildrule.RULE_INVALID),
        ({"paths": [f"p{index}" for index in range(buildrule.MAX_PATHS + 1)]}, buildrule.RULE_INVALID),
        ({**OPTIONS, "branch": "main"}, buildrule.BRANCH_PRODUCTION),  # the other checks stay
    ],
)
def test_a_rule_is_checked_by_one_rule_on_both_sides(change: dict[str, Any], code: str | None) -> None:
    assert buildrule.rule_refusal({**RULE, **change}, SIZES) == code
    assert executor_rule.rule_refusal({**RULE, **change}, runner_sizes.ALL_SIZES) == code  # the executor's copy


def test_a_rule_of_another_form_is_invalid() -> None:
    assert buildrule.rule_refusal("x", SIZES) == buildrule.RULE_INVALID
    assert buildrule.rule_refusal({**RULE, "extra": 1}, SIZES) == buildrule.RULE_INVALID
    assert buildrule.rule_refusal({**OPTIONS, "extra": 1}, SIZES) == buildrule.RULE_INVALID
    missing = {name: value for name, value in OPTIONS.items() if name != "tag"}
    assert buildrule.rule_refusal(missing, SIZES) == buildrule.RULE_INVALID  # no field of today may go


def test_a_rule_without_the_optional_fields_is_the_rule_of_today() -> None:
    """ADR-865 section 7: the optional fields are absent, never defaulted into a rule, so a rule of today keeps its
    fields, its signature and its check, and the vector's rule of today still verifies."""
    assert set(RULE) == buildrule.RULE_NAMES
    assert not set(RULE) & buildrule.OPTIONAL_NAMES
    item = signed()
    assert set(item["rule"]) == buildrule.RULE_NAMES
    assert buildrule.verify(root_public(), item) == executor_rule.verify(root_public(), item) == item


@pytest.mark.parametrize(
    ("text", "key", "tag"),
    [
        (BUILD_CONF, "IMAGE", "0.28.3-a2732768"),  # the tag of an image reference
        (BUILD_CONF, "TAG", "0.28.3"),
        ("VERSION=1.2.3\n", "VERSION", "1.2.3"),
        ("VERSION=1.2.3\r\n", "VERSION", "1.2.3"),  # a file written on Windows
        ("# VERSION=0.0.1\nVERSION=1.2.3\n", "VERSION", "1.2.3"),  # a comment is no line of the key
        ("IMAGE=registry.example:5000/example/server:1.2.3\n", "IMAGE", "1.2.3"),  # the last colon
        (BUILD_CONF, "COMMIT", None),  # a value of the form of a commit SHA is no tag
        (BUILD_CONF, "REPO", None),  # the tag of `https://...` is no tag
        (BUILD_CONF, "MISSING", None),
        ("VERSION=1\nVERSION=2\n", "VERSION", None),  # exactly one line
        ("VERSION=\n", "VERSION", None),
        ("VERSION=latest\n", "VERSION", None),
        ("VERSION=Latest\n", "VERSION", None),
        ('VERSION="1.2.3"\n', "VERSION", None),  # taken as written, no quotes
        ("VERSION=1.2.3 # note\n", "VERSION", None),
        ("VERSION=$(id)\n", "VERSION", None),
        ("IMAGE=example/server@sha256:" + "a" * 64 + "\n", "IMAGE", None),  # a digest is no tag
        (" VERSION=1.2.3\n", "VERSION", None),  # the key starts the line
        ("VERSION=.1\n", "VERSION", None),
        ("VERSION=" + "1" * 129 + "\n", "VERSION", None),
    ],
)
def test_the_version_tag_of_a_version_file(text: str, key: str, tag: str | None) -> None:
    assert buildrule.version_tag(text, key) == tag
    assert executor_rule.version_tag(text, key) == tag  # the executor reads it with its copy


def test_the_conflicts_across_the_rules() -> None:
    staging = {**RULE, "branch": "staging", "tag": "stg"}
    assert buildrule.conflict(staging, [RULE]) is None  # another tag of the same image and repository
    assert buildrule.conflict({**staging, "tag": "beta"}, [RULE]) == buildrule.CONFLICT  # image and tag once
    assert buildrule.conflict({**staging, "repo": "example-org/other"}, [RULE]) == buildrule.CONFLICT
    assert buildrule.conflict({**staging, "repo": "Example-Org/Example-Api"}, [RULE]) is None  # GitHub's case
    assert buildrule.conflict({**RULE, "image": "example-org/web"}, [RULE]) == buildrule.CONFLICT  # the branch once
    web = {**RULE, "image": "example-org/web", "branch": "web"}
    assert buildrule.conflict(web, [RULE]) is None
    assert buildrule.conflict({**RULE, "repo": "example-org/web", "image": "example-org/web"}, [RULE]) is None
    assert buildrule.conflict(RULE, []) is None


def test_the_signature_and_the_form_of_an_item() -> None:
    item = signed()
    assert buildrule.verify(root_public(), item) == item
    assert executor_rule.verify(root_public(), item) == item  # the executor verifies with its copy
    removed = signed(None, version=2)
    assert (buildrule.verify(root_public(), removed)["removed"], removed["rule"]) == (True, None)
    with pytest.raises(CryptoError) as refused:
        buildrule.verify(root_public(), {**item, "rule": {**RULE, "tag": "stg"}})  # the hub cannot change a rule
    assert refused.value.code == "signature_invalid"
    with pytest.raises(CryptoError):
        buildrule.verify(Ed25519PrivateKey.generate().public_key().public_bytes_raw(), item)
    for broken in ("x", {**item, "extra": 1}, {**item, "sig": 5}):
        with pytest.raises(CryptoError) as refused:
            buildrule.verify(root_public(), broken)
        assert refused.value.code == "header_invalid"
    for over in (
        {"label": "bad label"},
        {"version": 0},
        {"version": True},
        {"id": "x"},
        {"created_at": "now"},
        {"rule": "x"},
        {"removed": True},  # a removal holds no rule
        {"rule": None},  # a rule in force holds one
        {"removed": "no"},
    ):
        with pytest.raises(CryptoError):
            buildrule.sign(root_private_key(), {**fields(), **over})
    with pytest.raises(CryptoError):
        buildrule.sign(root_private_key(), {**fields(), "extra": 1})


# -- the hub ---------------------------------------------------------------------------------------------------------


def _task(desk: Desk) -> None:
    """The repository's fixed task the rules name (`TASK_ID`)."""
    with desk.hub.pool.connection() as connection, connection.transaction():
        connection.execute(
            "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)"
            " VALUES (%s, %s, %s, %s, 'idle', %s, %s, %s) ON CONFLICT (id) DO NOTHING",
            (TASK_ID, OTHER_ID, OTHER_ID, OTHER_ID, NOW, NOW, NOW),
        )


def _store(desk: Desk, item: dict[str, Any]) -> dict[str, Any]:
    _task(desk)
    with desk.hub.pool.connection() as connection, connection.transaction():
        return build_rules.store(connection, root_public(), item, NOW)


def test_the_hub_stores_rules_and_refuses_what_does_not_fit(desk: Desk) -> None:
    first = signed()
    assert _store(desk, first) == {"id": RULE_ID, "version": 1, "result": "stored"}
    assert _store(desk, first)["result"] == "kept"
    assert _store(desk, signed({**RULE, "tag": "beta2"}))["result"] == "conflict"  # another item of version 1
    other = {**RULE, "branch": "staging", "tag": "stg"}
    for rule, label, reason in (
        ({**RULE, "branch": "staging"}, "api-stg", buildrule.CONFLICT),  # the same image and tag
        ({**other, "repo": "example-org/other"}, "api-stg", buildrule.CONFLICT),  # the image of another repository
        ({**other, "branch": "develop", "image": "example-org/web"}, "api-stg", buildrule.CONFLICT),  # branch once
        (other, "api-beta", build_rules.LABEL_TAKEN),  # the label of a rule in force
        ({**other, "branch": "main"}, "api-stg", buildrule.BRANCH_PRODUCTION),
        ({**other, "tag": "latest"}, "api-stg", buildrule.TAG_RESERVED),
        ({**other, "cpus": 3}, "api-stg", buildrule.SIZE_INVALID),
        ({**other, "task": OTHER_ID}, "api-stg", build_rules.TASK_UNKNOWN),  # a task the hub does not know
    ):
        answer = _store(desk, signed(rule, id=OTHER_ID, label=label))
        assert (answer["result"], answer.get("reason")) == ("refused", reason)
    # above every version the label was stored at: still another ID's label
    answer = _store(desk, signed(other, id=OTHER_ID, label="api-beta", version=2))
    assert (answer["result"], answer.get("reason")) == ("refused", build_rules.LABEL_TAKEN)
    assert _store(desk, signed(other, id=OTHER_ID, label="api-stg"))["result"] == "stored"
    # a newer version of the first rule; an older one is stale; the removal frees its image and tag, while its label
    # stays with its ID
    assert _store(desk, signed({**RULE, "cpus": 8}, version=2))["result"] == "stored"
    assert _store(desk, signed({**RULE, "cpus": 2}, version=1))["result"] == "conflict"
    assert _store(desk, signed(None, version=3))["result"] == "stored"
    assert _store(desk, signed(version=2))["result"] == "conflict"
    assert _store(desk, signed(None, id=OTHER_ID, label="api-stg", version=1))["result"] == "conflict"
    third = "01a27e33-0000-7000-8000-0000000000d3"
    release = {**RULE, "branch": "release"}
    # a label belongs to one ID for good, also after its rule was removed, and a rule keeps its label
    for item, reason in (
        (signed(release, id=third, label="api-beta"), build_rules.LABEL_TAKEN),  # removed at version 3
        (signed(release, id=third, label="api-beta", version=4), build_rules.LABEL_TAKEN),  # above every version
        (signed(None, id=third, label="api-stg"), build_rules.LABEL_TAKEN),  # a removal under another ID
        (signed(other, id=OTHER_ID, label="api-renamed", version=2), build_rules.LABEL_CHANGED),
    ):
        answer = _store(desk, item)
        assert (answer["result"], answer.get("reason")) == ("refused", reason)
    # the removed rule comes back under its own ID
    assert _store(desk, signed(release, label="api-beta", version=4))["result"] == "stored"
    with pytest.raises(HubError) as refused:
        _store(desk, {**signed(), "label": "forged"})  # the root did not sign it
    assert refused.value.code == "params_invalid"
    with desk.hub.pool.connection() as connection:
        listing = build_rules.listing(connection)["rules"]
        rows = connection.execute("SELECT count(*) FROM hub.build_rule").fetchone()
    assert [(item["label"], item["version"], item["removed"]) for item in listing] == [
        ("api-beta", 4, False),
        ("api-stg", 1, False),
    ]
    assert all(buildrule.verify(root_public(), item) == item for item in listing)  # anyone checks the root's signature
    assert rows is not None
    assert rows[0] == 5  # every version kept (E-66)


def test_the_hub_stores_a_rule_with_the_optional_fields_and_refuses_an_unsafe_path(desk: Desk) -> None:
    """ADR-865 section 7: the hub stores the optional fields as the root signed them and lists them unchanged; a path
    that leaves the repository is refused like every field out of form."""
    for rule in (
        {**OPTIONS, "context": "/srv/server"},
        {**OPTIONS, "dockerfile": "../../Dockerfile"},
        {**OPTIONS, "paths": ["deploy/.."]},
        {**OPTIONS, "version_key": None},
    ):
        answer = _store(desk, signed(rule))
        assert (answer["result"], answer.get("reason")) == ("refused", buildrule.RULE_INVALID)
    assert _store(desk, signed(OPTIONS))["result"] == "stored"
    with desk.hub.pool.connection() as connection:
        [item] = build_rules.listing(connection)["rules"]
    assert item["rule"] == OPTIONS
    assert buildrule.verify(root_public(), item) == item


def test_a_version_below_the_newest_is_stale(desk: Desk) -> None:
    assert _store(desk, signed(version=2))["result"] == "stored"
    assert _store(desk, signed(version=1))["result"] == "stale"
    # the same fields signed again: a new version, so the hub judges the current head again (ADR-538 section 4c)
    assert _store(desk, signed(version=3, created_at="2026-12-16T11:00:00.000Z"))["result"] == "stored"


def test_the_routes_of_the_operator(desk: Desk) -> None:
    _task(desk)
    answer = desk.hub.root.post("/v1/platform/build-rules", json={"item": signed()})
    assert answer.status_code == 200, answer.text
    assert answer.json() == {"id": RULE_ID, "version": 1, "result": "stored"}
    refused = desk.hub.root.post(
        "/v1/platform/build-rules", json={"item": signed({**RULE, "branch": "main"}, version=2)}
    )
    assert refused.json()["reason"] == buildrule.BRANCH_PRODUCTION
    removed = desk.hub.root.post("/v1/platform/build-rules", json={"item": signed(None, version=2)})
    assert removed.json()["result"] == "stored"
    listing = desk.hub.root.get("/v1/platform/build-rules").json()
    assert [item["version"] for item in listing["rules"]] == [2]


# -- the operator's command ------------------------------------------------------------------------------------------


class Operator:
    """The operator's side of the hub: the listing it is given and what it posts, answered by the hub's store."""

    def __init__(self, desk: Desk) -> None:
        self.desk, self.key, self.hidden = desk, root_private_key(), False
        self.posted: list[Any] = []

    def clock(self) -> datetime:
        return NOW

    def request(self, method: str, target: str, body: Any = None) -> Any:
        assert target == "/v1/platform/build-rules"
        if method == "GET":
            if self.hidden:  # another operator's rule stored after this listing
                return {"rules": []}
            with self.desk.hub.pool.connection() as connection:
                return build_rules.listing(connection)
        self.posted.append(body)
        return _store(self.desk, body["item"])


def rule_args(**over: Any) -> argparse.Namespace:
    values: dict[str, Any] = {"label": "api-beta", "remove": False, **RULE}
    values.update(over)
    return argparse.Namespace(**values)


def test_the_operator_signs_a_rule_and_removes_it(desk: Desk) -> None:
    operator = Operator(desk)
    out = io.StringIO()
    cli.central_command(operator, argparse.Namespace(platform_command="build-rule", **vars(rule_args())), out)  # type: ignore[arg-type]
    assert out.getvalue() == "build-rule api-beta version 1: stored\n"
    [body] = operator.posted
    assert buildrule.verify(root_public(), body["item"])["rule"] == RULE
    defaults = rule_args(label="api-stg", branch="staging", tag="stg", timeout_seconds=None, max_bytes=None)
    cli.put_build_rule(operator, defaults, io.StringIO())  # type: ignore[arg-type]
    assert operator.posted[1]["item"]["rule"]["timeout_seconds"] == buildrule.TIMEOUT_DEFAULT
    assert operator.posted[1]["item"]["rule"]["max_bytes"] == buildrule.MAX_BYTES_DEFAULT
    removing = rule_args(remove=True, **dict.fromkeys(RULE))
    cli.put_build_rule(operator, removing, out)  # type: ignore[arg-type]
    assert (operator.posted[2]["item"]["removed"], operator.posted[2]["item"]["rule"]) == (True, None)
    assert operator.posted[2]["item"]["version"] == 2  # renewed under the rule's ID
    assert operator.posted[2]["item"]["id"] == operator.posted[0]["item"]["id"]
    # the removed rule comes back under its own ID (the hub gives the label to no other ID), and ends again
    cli.put_build_rule(operator, rule_args(branch="release"), out)  # type: ignore[arg-type]
    assert (operator.posted[3]["item"]["id"], operator.posted[3]["item"]["version"]) == (body["item"]["id"], 3)
    cli.put_build_rule(operator, rule_args(remove=True, **dict.fromkeys(RULE)), out)  # type: ignore[arg-type]
    assert (operator.posted[4]["item"]["id"], operator.posted[4]["item"]["version"]) == (body["item"]["id"], 4)
    assert out.getvalue().splitlines()[-2:] == [
        "build-rule api-beta version 3: stored",
        "build-rule api-beta version 4: stored",
    ]


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"branch": "main"}, buildrule.BRANCH_PRODUCTION),
        ({"branch": "refs/heads/develop"}, buildrule.BRANCH_PRODUCTION),
        ({"tag": "latest"}, buildrule.TAG_RESERVED),
        ({"tag": "f" * 40}, buildrule.TAG_RESERVED),
        ({"cpus": 3}, buildrule.SIZE_INVALID),
        ({"image": "Example/Api"}, buildrule.RULE_INVALID),
        ({"label": "api-stg", "branch": "staging"}, buildrule.CONFLICT),  # the image and tag of api-beta
        ({"label": "bad label"}, "name_invalid"),
    ],
)
def test_the_operator_refuses_a_rule_before_it_signs(desk: Desk, change: dict[str, Any], code: str) -> None:
    operator = Operator(desk)
    cli.put_build_rule(operator, rule_args(), io.StringIO())  # type: ignore[arg-type]
    with pytest.raises(cli.Refused) as refused:
        cli.put_build_rule(operator, rule_args(**change), io.StringIO())  # type: ignore[arg-type]
    assert refused.value.code == code
    assert len(operator.posted) == 1  # nothing signed, nothing sent


def test_the_operator_hears_the_hubs_refusal(desk: Desk) -> None:
    """A rule the hub refuses although the command took it (another operator stored a conflicting rule between the
    command's listing and its post) ends the command refused with the hub's reason."""
    operator = Operator(desk)
    cli.put_build_rule(operator, rule_args(), io.StringIO())  # type: ignore[arg-type]
    operator.hidden = True
    out = io.StringIO()
    with pytest.raises(cli.Refused) as refused:
        cli.put_build_rule(operator, rule_args(label="api-stg", branch="staging"), out)  # type: ignore[arg-type]
    assert refused.value.code == buildrule.CONFLICT
    assert out.getvalue() == f"build-rule api-stg version 1: refused ({buildrule.CONFLICT})\n"


def test_the_operator_command_refuses_what_does_not_fit(desk: Desk) -> None:
    operator = Operator(desk)
    for given in (rule_args(tag=None), rule_args(remove=True)):  # every option, and none with --remove
        with pytest.raises(cli.UsageError):
            cli.put_build_rule(operator, given, io.StringIO())  # type: ignore[arg-type]
    assert operator.posted == []


def test_the_operator_signs_the_optional_fields_only_when_given(desk: Desk) -> None:
    """ADR-865 section 7: `--context`, `--dockerfile`, `--version-file`, `--version-key` and `--path` (repeated) sign
    the optional fields; a rule without them carries none of them, so it is the rule of today."""
    operator = Operator(desk)
    cli.put_build_rule(operator, rule_args(), io.StringIO())  # type: ignore[arg-type]
    assert set(operator.posted[0]["item"]["rule"]) == buildrule.RULE_NAMES
    given = {name: OPTIONS[name] for name in ("context", "dockerfile", "version_file", "version_key")}
    args = rule_args(label="server-beta", image=OPTIONS["image"], branch="server", path=["deploy/server"], **given)
    cli.put_build_rule(operator, args, io.StringIO())  # type: ignore[arg-type]
    rule = buildrule.verify(root_public(), operator.posted[1]["item"])["rule"]
    assert rule == {**OPTIONS, "branch": "server"}


@pytest.mark.parametrize(
    "change",
    [
        {"context": "/srv/server"},
        {"context": "deploy/../.."},
        {"dockerfile": "../Dockerfile"},
        {"version_file": "build.conf"},  # without --version-key
        {"version_key": "IMAGE"},  # without --version-file
        {"path": ["../outside"]},
        {"path": ["deploy", "deploy"]},
    ],
)
def test_the_operator_refuses_an_unsafe_optional_field_before_it_signs(desk: Desk, change: dict[str, Any]) -> None:
    operator = Operator(desk)
    with pytest.raises(cli.Refused) as refused:
        cli.put_build_rule(operator, rule_args(**change), io.StringIO())  # type: ignore[arg-type]
    assert refused.value.code == buildrule.RULE_INVALID
    assert operator.posted == []


def test_a_removal_takes_no_optional_field(desk: Desk) -> None:
    operator = Operator(desk)
    for change in ({"context": "deploy"}, {"path": ["deploy"]}):
        with pytest.raises(cli.UsageError):
            cli.put_build_rule(operator, rule_args(remove=True, **dict.fromkeys(RULE), **change), io.StringIO())  # type: ignore[arg-type]
    assert operator.posted == []


def test_the_command_line_takes_the_optional_fields() -> None:
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command")
    cli.register(commands)
    base = ["platform", "build-rule", "--key-file", "k", "--hub", "h", "--label", "x"]
    options = ["--context", "deploy/server", "--dockerfile", "Dockerfile", "--version-file", "build.conf"]
    parsed = parser.parse_args(
        [*base, *options, "--version-key", "IMAGE", "--path", "deploy/server", "--path", "shared"]
    )
    assert (parsed.context, parsed.dockerfile, parsed.version_file, parsed.version_key) == (
        "deploy/server",
        "Dockerfile",
        "build.conf",
        "IMAGE",
    )
    assert parsed.path == ["deploy/server", "shared"]
    parsed = parser.parse_args(base)
    assert (parsed.context, parsed.dockerfile, parsed.version_file, parsed.version_key, parsed.path) == (None,) * 5


def test_the_command_line_takes_the_options() -> None:
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command")
    cli.register(commands)
    flags = [part for name, value in RULE.items() for part in (f"--{name.replace('_', '-')}", str(value))]
    parsed = parser.parse_args(["platform", "build-rule", "--key-file", "k", "--hub", "h", "--label", "x", *flags])
    assert {name: getattr(parsed, name) for name in RULE} == RULE
    parsed = parser.parse_args(["platform", "build-rule", "--key-file", "k", "--hub", "h", "--label", "x", "--remove"])
    assert (parsed.remove, parsed.repo, parsed.timeout_seconds) == (True, None, None)
