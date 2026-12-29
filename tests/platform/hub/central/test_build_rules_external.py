"""U-HUB-central (ADR-538 section 4c, amendment of #1632): the external image rules - their format and checks on both
sides (`agent_hub.central.buildrule` and its runner copy), the hub's store and route, the operator's command
`build-rule --kind external` and the listing of the published digests. An external rule names where its credentials
are read - the secrets socket of the executor's own device - and no value: the central secrets stay as they were."""

from __future__ import annotations

import argparse
import io
from typing import Any

import pytest

from agent_hub import vm_size
from agent_hub.central import build_rules, buildrule, secretformat
from agent_hub.centralbuilds import store as builds
from agent_hub.platform import cli
from agent_runner.crypto.centralsecrets import buildrule as executor_rule
from agent_runner.crypto.centralsecrets import secretformat as executor_format
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.seeding import seeding

from .test_build_rules import OTHER_ID, RULE, RULE_ID, TASK_ID, Operator, _store, _task, signed
from .test_build_rules_timing import SEED_BUILDS, SEED_RULES

SIZES = vm_size.ALL_SIZES
SOURCE = "https://github.com/example-vendor/example-sdk.git"
CREDENTIALS: dict[str, Any] = {
    "source": "socket",
    "app_id": 123456,
    "token_host": "auth.docker.io",
    "registry_token": "REGISTRY_TOKEN",
    "registry_username": "REGISTRY_USERNAME",
    "signing_key": "IMAGE_SIGNING_KEY",
    "app_key": "BUILD_APP_KEY",
}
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
    "credentials": CREDENTIALS,
    "cpus": 4,
    "timeout_seconds": 3600,
    "max_bytes": 8 * 1024**3,
}


def creds(**change: Any) -> dict[str, Any]:
    return {**EXTERNAL, "credentials": {**CREDENTIALS, **change}}


@pytest.mark.parametrize(
    ("rule", "code"),
    [
        (EXTERNAL, None),
        ({**EXTERNAL, "fail_on": "high", "sources": [SOURCE, "https://gitlab.example.org/group/sub/project"]}, None),
        ({**EXTERNAL, "kind": "branch"}, buildrule.RULE_INVALID),  # a branch rule names no kind
        ({**EXTERNAL, "tag": "beta"}, buildrule.RULE_INVALID),  # an external rule writes no channel tag
        ({**EXTERNAL, "path": "../etc"}, buildrule.RULE_INVALID),
        ({**EXTERNAL, "path": "a/../b"}, buildrule.RULE_INVALID),
        ({**EXTERNAL, "path": "/abs"}, buildrule.RULE_INVALID),
        ({**EXTERNAL, "sources": []}, buildrule.RULE_INVALID),
        ({**EXTERNAL, "sources": [SOURCE, SOURCE]}, buildrule.RULE_INVALID),
        ({**EXTERNAL, "sources": "https://github.com/a/b"}, buildrule.RULE_INVALID),
        ({**EXTERNAL, "sources": ["http://github.com/example-vendor/example-sdk.git"]}, buildrule.RULE_INVALID),
        ({**EXTERNAL, "sources": ["https://user:pw@github.com/a/b"]}, buildrule.RULE_INVALID),
        ({**EXTERNAL, "sources": ["https://github.com:8443/a/b"]}, buildrule.RULE_INVALID),
        ({**EXTERNAL, "sources": ["https://github.com/a/b?x=1"]}, buildrule.RULE_INVALID),
        ({**EXTERNAL, "sources": ["https://github.com/a/../b"]}, buildrule.RULE_INVALID),
        ({**EXTERNAL, "sources": [f"https://github.com/a/b{i}" for i in range(17)]}, buildrule.RULE_INVALID),
        ({**EXTERNAL, "fail_on": "none"}, buildrule.RULE_INVALID),
        ({**EXTERNAL, "branch": "main"}, buildrule.BRANCH_PRODUCTION),
        ({**EXTERNAL, "cpus": 3}, buildrule.SIZE_INVALID),
        # where the credentials come from: the executor device's socket only, by four different names
        ({**EXTERNAL, "credentials": "socket"}, buildrule.RULE_INVALID),
        ({**EXTERNAL, "signing": "images"}, buildrule.RULE_INVALID),  # the former central record: no such field
        (creds(source="central"), buildrule.RULE_INVALID),  # never the hub's records
        (creds(source="vault"), buildrule.RULE_INVALID),
        (creds(app_id=0), buildrule.RULE_INVALID),
        (creds(app_id=True), buildrule.RULE_INVALID),
        (creds(app_id="1"), buildrule.RULE_INVALID),
        (creds(token_host="Auth.Docker.io"), buildrule.RULE_INVALID),
        (creds(registry_token="registry-token"), buildrule.RULE_INVALID),
        (creds(signing_key="1KEY"), buildrule.RULE_INVALID),
        (creds(app_key="A" * 65), buildrule.RULE_INVALID),
        (creds(app_key="REGISTRY_TOKEN"), buildrule.RULE_INVALID),  # one value under two uses
        (creds(value="SECRET"), buildrule.RULE_INVALID),  # a rule never holds a value
        ({**EXTERNAL, "credentials": {k: v for k, v in CREDENTIALS.items() if k != "app_key"}}, buildrule.RULE_INVALID),
    ],
)
def test_an_external_rule_is_checked_by_one_rule_on_both_sides(rule: dict[str, Any], code: str | None) -> None:
    assert buildrule.rule_refusal(rule, SIZES) == code
    assert executor_rule.rule_refusal(rule, SIZES) == code
    without = {key: value for key, value in EXTERNAL.items() if key != "credentials"}
    assert buildrule.rule_refusal(without, SIZES) == buildrule.RULE_INVALID


def test_the_kinds_of_rule() -> None:
    assert buildrule.kind_of(RULE) == "branch"
    assert buildrule.kind_of(EXTERNAL) == buildrule.EXTERNAL
    assert buildrule.kind_of({**RULE, "kind": "other"}) == "branch"


def test_the_central_secrets_are_those_of_develop() -> None:
    """The generic central secrets are untouched: no kind of the external rules, no recipient count in a body."""
    for module in (secretformat, executor_format):
        assert set(module.KINDS) == {
            "platform_model_key",
            "platform_management_key",
            "operator_subscription",
            "registry_token",
            "github_app",
        }
        assert "recipients" not in module.BODIES[module.REGISTRY_TOKEN] | module.BODIES[module.GITHUB_APP]
    assert "image-signing" not in cli.SECRET_KINDS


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
    answer = _store(desk, signed(creds(source="central"), id=OTHER_ID, label="web"))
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


def test_many_rules_and_builds_are_read_by_their_indexes(desk: Desk, migrated_db: HubDatabase) -> None:
    """The volume of the timing test in small numbers: 200 rules of 10 versions and 40 rules of 50 builds of 6 rows,
    every second one an external rule that published every fifth build. A new rule's label and ID are checked without
    reading every rule, and the published images are read by the index of their rows alone. The listing names each rule
    once and the newest image of each external rule."""
    _task(desk)
    with seeding(desk.hub.pool) as connection:
        connection.execute(SEED_RULES, {"task": TASK_ID, "labels": 200, "versions": 10})
        connection.execute(SEED_BUILDS, {"rules": 40, "builds": 50, "rows": 6, "every": 5})
    with migrated_db.admin() as admin:  # PostgreSQL skips the `ANALYZE` of a role that does not own the table
        admin.execute("ANALYZE hub.build_rule, hub.central_build")

        def plan(query: str, *params: object) -> str:
            return "\n".join(str(line) for (line,) in admin.execute("EXPLAIN " + query, params).fetchall())

        held, labels = plan(build_rules.HELD, "seeded-1", TASK_ID), plan(build_rules.LABELS, RULE_ID)
        published = plan(builds.PUBLISHED_ROWS, builds.PUBLISHED_LIMIT)
    for read in (held, labels, published):
        assert "Seq Scan" not in read, read
    assert "Index Cond: (label = 'seeded-1'::text)" in held, held
    assert f"Index Cond: (id = '{RULE_ID}'::uuid)" in labels, labels
    assert "central_build_published" in published, published  # its rows are those of the partial index: no key to name
    stored = desk.hub.root.post("/v1/platform/build-rules", json={"item": signed()})
    assert stored.status_code == 200, stored.text
    assert stored.json()["result"] == "stored"
    answer = desk.hub.root.get("/v1/platform/build-rules")
    assert answer.status_code == 200, answer.text
    listing = answer.json()
    versions = sorted((rule["label"], rule["version"]) for rule in listing["rules"])
    assert versions == sorted([("api-beta", 1), *((f"seeded-{n}", 10) for n in range(1, 201))])
    newest = {image["label"]: image["tag"] for image in listing["published"]}
    assert newest == {f"built-{n}": "0.28.50-a2732768-r1" for n in range(2, 41, 2)}
    assert len(listing["published"]) == len(newest)


# -- the operator's commands -----------------------------------------------------------------------------------------


def external_args(**over: Any) -> argparse.Namespace:
    values: dict[str, Any] = {
        "label": "lnurl",
        "remove": False,
        **{key: value for key, value in EXTERNAL.items() if key not in ("fail_on", "credentials")},
        "fail_on": None,
        "tag": None,
        "app_id": CREDENTIALS["app_id"],
        "token_host": CREDENTIALS["token_host"],
        "registry_token_name": None,
        "registry_username_name": None,
        "signing_key_name": None,
        "app_key_name": None,
    }
    values.update(over)
    return argparse.Namespace(**values)


def test_the_operator_signs_an_external_rule(desk: Desk) -> None:
    operator = Operator(desk)
    out = io.StringIO()
    cli.put_build_rule(operator, external_args(), out)  # type: ignore[arg-type]
    assert out.getvalue() == "build-rule lnurl version 1: stored\n"
    assert operator.posted[0]["item"]["rule"] == EXTERNAL  # fail_on critical and the socket's names by default
    cli.put_build_rule(operator, external_args(fail_on="high", signing_key_name="DFX_SIGNING"), out)  # type: ignore[arg-type]
    rule = operator.posted[1]["item"]["rule"]
    assert (rule["fail_on"], rule["credentials"]["signing_key"]) == ("high", "DFX_SIGNING")


@pytest.mark.parametrize(
    ("args", "error"),
    [
        (external_args(tag="beta"), cli.UsageError),
        (external_args(sources=None), cli.UsageError),
        (external_args(path=None), cli.UsageError),
        (external_args(app_id=None), cli.UsageError),
        (external_args(token_host=None), cli.UsageError),
        (external_args(kind=None), cli.UsageError),  # a branch rule takes no --path, --source or socket names
        (external_args(remove=True, **{**dict.fromkeys(EXTERNAL), "kind": "external"}), cli.UsageError),
        (external_args(sources=["http://github.com/a/b"]), cli.Refused),
        (external_args(app_key_name="REGISTRY_TOKEN"), cli.Refused),
        (external_args(registry_token_name="lower"), cli.Refused),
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
            "--app-id",
            "7",
            "--token-host",
            "auth.docker.io",
            "--app-key-name",
            "DFX_APP_KEY",
        ]
    )
    assert (parsed.kind, parsed.path, parsed.sources, parsed.fail_on, parsed.app_id, parsed.app_key_name) == (
        "external",
        "p",
        [SOURCE, "https://github.com/a/b"],
        "high",
        7,
        "DFX_APP_KEY",
    )
    parsed = parser.parse_args(["platform", "central-builds", "--key-file", "k", "--hub", "h"])
    assert parsed.platform_command == "central-builds"
    for gone in (["central-secrets"], ["secret", "--kind", "image-signing"]):  # removed with the hub-held key
        with pytest.raises(SystemExit):
            parser.parse_args(["platform", *gone, "--key-file", "k", "--hub", "h"])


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
