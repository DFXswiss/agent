"""The central executor's pass of the image builds (ADR-538 section 4c; `agent_runner.central.buildrun`): the setting
and the feature, the GitHub reads with the narrowed installation token, the registry of a rule and the reports."""

from __future__ import annotations

import asyncio
import base64
import functools
import json
from collections.abc import Mapping
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from agent_runner import config
from agent_runner.central import buildrun, builds, buildseams, role
from agent_runner.credentials import cache
from agent_runner.crypto.centralsecrets import buildrule
from agent_runner.crypto.encoding import b64u_encode
from agent_runner.crypto.errors import CryptoError
from agent_runner.errors import RunnerError
from agent_runner.reconcile.engine import Run
from agent_runner.relay import secrets, tasks
from agent_runner.sync import ws
from agent_runner.sync.http import HubTransportError

REPO, HEAD = "example-org/api", "a" * 40
RULE = {"repo": REPO, "branch": "release/1", "image": "example-org/api", "tag": "beta", "app": "example-builds"}


def _key() -> bytes:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )


KEY = _key()


ROOT = Ed25519PrivateKey.generate()
FULL_RULE = {
    "task": "01a27e33-0000-7000-8000-0000000000e1",
    "repo": REPO,
    "branch": "release/1",
    "app": "example-builds",
    "registry": "registry-1.docker.io",
    "image": "example-org/api",
    "tag": "beta",
    "cpus": 4,
    "timeout_seconds": 3600,
    "max_bytes": 8 * 1024**3,
}
FIELDS = {
    "created_at": "2026-12-16T10:00:00.000Z",
    "id": "01a27e33-0000-7000-8000-0000000000d1",
    "label": "api-beta",
    "removed": False,
    "rule": FULL_RULE,
    "version": 1,
}


def _root_context(root: Ed25519PrivateKey = ROOT) -> Any:
    public = root.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return SimpleNamespace(config=SimpleNamespace(platform_root_key=b64u_encode(public)))


def test_a_rule_is_carried_out_only_when_the_root_signed_it() -> None:
    item = buildrule.sign(ROOT, FIELDS)
    assert buildseams.verify(_root_context(), item) == item
    with pytest.raises(CryptoError):
        buildseams.verify(_root_context(Ed25519PrivateKey.generate()), item)  # another root
    with pytest.raises(CryptoError):
        buildseams.verify(_root_context(), {**item, "version": 2})  # changed after the signature
    rules = builds.Rules(functools.partial(buildseams.verify, _root_context()), refusal=buildseams.refusal)
    assert rules.check(item)["rule"] == FULL_RULE
    with pytest.raises(builds.Refused, match=builds.RULE_INVALID):
        rules.check({**item, "sig": buildrule.sign(Ed25519PrivateKey.generate(), FIELDS)["sig"]})


def test_the_content_check_and_the_conflict_are_the_formats() -> None:
    assert buildseams.refusal(FULL_RULE) is None
    assert buildseams.refusal({**FULL_RULE, "branch": "main"}) == buildrule.BRANCH_PRODUCTION
    assert buildseams.refusal({**FULL_RULE, "cpus": 3}) == buildrule.SIZE_INVALID
    assert buildseams.refusal(RULE) == buildrule.RULE_INVALID
    assert buildseams.conflict(FULL_RULE, [FULL_RULE]) == buildrule.CONFLICT
    assert buildseams.conflict(FULL_RULE, [{**FULL_RULE, "branch": "staging", "tag": "stg"}]) is None


def test_the_records_come_from_the_executors_central_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    held = secrets.CentralSecrets(root_public=b"r" * 32, device="d", kem=X25519PrivateKey.generate())
    registry = secrets.Opened("i1", secrets.REGISTRY, "registry-1.docker.io", 1, "t", username="u", token_host="a.io")
    app = secrets.Opened("i2", secrets.APP, "example-builds", 2, "pem", app_id=12345)
    gone = secrets.Opened("i3", secrets.APP, "removed-app", 3, None)
    for opened in (registry, app, gone):
        held.held[(opened.kind, opened.name)] = opened
    monkeypatch.setattr(tasks, "central_secrets", lambda context: held)
    assert buildseams.record(None, secrets.REGISTRY, "registry-1.docker.io", "b1") == {
        "secret": "t",
        "username": "u",
        "token_host": "a.io",
    }
    assert buildseams.record(None, secrets.APP, "example-builds", "b1") == {"secret": "pem", "app_id": 12345}
    missing = ((secrets.APP, "removed-app"), (secrets.APP, "other"), (secrets.REGISTRY, "other.io"))
    for kind, name in missing:  # no answer of the hub read since the build missed it
        with pytest.raises(builds.Refused, match=builds.UNREACHABLE):
            buildseams.record(None, kind, name, "b1")
    held.take([])  # a read of the hub's answer after the build missed them
    for kind, name in missing:
        with pytest.raises(builds.Refused, match=buildseams.RECORD_MISSING):
            buildseams.record(None, kind, name, "b1")
    buildseams.keep(None, [])
    assert held.needed == {}
    monkeypatch.setattr(tasks, "central_secrets", lambda context: None)  # no central secrets on this installation
    with pytest.raises(builds.Refused, match=buildseams.RECORD_MISSING):
        buildseams.record(None, secrets.APP, "example-builds", "b1")
    buildseams.keep(None, [])


def test_the_archive_channel_is_not_built() -> None:
    assert buildseams.channel_ready(None) is False


def test_the_setting() -> None:
    def raw(value: str) -> Any:
        return lambda name: value if name == "CENTRAL_BUILDS" else ""

    assert config._central_builds(raw(""), "platform") is False
    assert config._central_builds(raw("on"), "platform") is True
    assert config._central_builds(raw("on"), None) is True  # before enrollment the kind is not known yet
    for value, kind in (("yes", "platform"), ("on", "org")):
        with pytest.raises(RunnerError, match="CENTRAL_BUILDS"):
            config._central_builds(raw(value), kind)


def test_the_feature_needs_the_setting_and_the_channel(monkeypatch: pytest.MonkeyPatch) -> None:
    context = SimpleNamespace(config=SimpleNamespace(central_builds=True))
    assert not buildrun.configured(context)
    monkeypatch.setattr(buildseams, "channel_ready", lambda context: True)
    assert buildrun.configured(context)
    assert not buildrun.configured(SimpleNamespace(config=SimpleNamespace(central_builds=False)))
    monkeypatch.setattr(buildrun, "configured", lambda context: True)
    assert builds.FEATURE in ws.features(SimpleNamespace(config=None))


class GitHub:
    """GitHub's answers for the reads of one rule."""

    def __init__(self) -> None:
        self.requests: list[tuple[str, str, Any]] = []
        self.answers: dict[str, httpx.Response] = {
            f"/repos/{REPO}/installation": httpx.Response(200, json={"id": 7}),
            "/app/installations/7/access_tokens": httpx.Response(
                201, json={"token": "ghs_narrow", "expires_at": "2099-01-01T00:00:00Z"}
            ),
            f"/repos/{REPO}/branches/release%2F1": httpx.Response(200, json={"commit": {"sha": HEAD}}),
            f"/repos/{REPO}/compare/{HEAD}...{'b' * 40}": httpx.Response(200, json={"status": "ahead"}),
            f"/repos/{REPO}/tarball/{HEAD}": httpx.Response(200, content=b"tarball"),
        }

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.raw_path.decode().split("?")[0]
        body = json.loads(request.content) if request.content else None
        self.requests.append((request.method, path, body))
        return self.answers.get(path, httpx.Response(404, json={"message": "Not Found"}))


def test_the_reads_take_a_token_narrowed_to_the_repository(tmp_path: Path) -> None:
    github = GitHub()
    reads = buildrun.AppReads(app_id=12345, key=KEY, transport=httpx.MockTransport(github.handle))

    async def every() -> tuple[Any, ...]:
        head = await reads.head(REPO, "release/1")
        status = await reads.compare(REPO, HEAD, "b" * 40)
        unknown = await reads.compare(REPO, HEAD, "c" * 40)
        written = await reads.tarball(REPO, HEAD, tmp_path / "head", 1024)
        return head, status, unknown, written

    assert asyncio.run(every()) == (HEAD, "ahead", None, 7)
    assert (tmp_path / "head").read_bytes() == b"tarball"
    minted = [body for method, path, body in github.requests if path.endswith("/access_tokens")]
    assert minted == [{"repositories": ["api"], "permissions": {"contents": "read"}}]  # once, narrowed


def test_the_changed_files_and_the_version_file_of_a_rule() -> None:
    """ADR-865 section 7: the comparison's changed files (renamed ones with their former path) for a rule's `paths`, and
    the version file at the head for its version tag, both with the same narrowed token."""
    github = GitHub()
    newer, cut = "b" * 40, "c" * 40
    files = [{"filename": "deploy/server/Dockerfile"}, {"filename": "web/b.ts", "previous_filename": "shared/b.ts"}]
    github.answers[f"/repos/{REPO}/compare/{HEAD}...{newer}"] = httpx.Response(
        200, json={"status": "ahead", "files": files}
    )
    many = [{"filename": f"f{index}"} for index in range(buildrun.COMPARE_FILES_CUT)]
    github.answers[f"/repos/{REPO}/compare/{HEAD}...{cut}"] = httpx.Response(
        200, json={"status": "ahead", "files": many}
    )
    conf = b"IMAGE=example/server:1.2.3\n"
    content = {"type": "file", "encoding": "base64", "size": len(conf), "content": base64.b64encode(conf).decode()}
    github.answers[f"/repos/{REPO}/contents/deploy/server/build.conf"] = httpx.Response(200, json=content)
    github.answers[f"/repos/{REPO}/contents/link.conf"] = httpx.Response(200, json={**content, "type": "symlink"})
    reads = buildrun.AppReads(app_id=12345, key=KEY, transport=httpx.MockTransport(github.handle))

    async def every() -> tuple[Any, ...]:
        return (
            await reads.changed(REPO, HEAD, newer),
            await reads.changed(REPO, HEAD, cut),  # GitHub's list may be cut
            await reads.changed(REPO, HEAD, "d" * 40),  # no commit of the repository
            await reads.file(REPO, HEAD, "deploy/server/build.conf", 1024),
            await reads.file(REPO, HEAD, "deploy/server/build.conf", 4),  # above the bound
            await reads.file(REPO, HEAD, "link.conf", 1024),  # no regular file
            await reads.file(REPO, HEAD, "missing.conf", 1024),
        )

    assert asyncio.run(every()) == (
        ("ahead", ["deploy/server/Dockerfile", "web/b.ts", "shared/b.ts"]),
        None,
        None,
        conf,
        None,
        None,
        None,
    )
    minted = [body for method, path, body in github.requests if path.endswith("/access_tokens")]
    assert minted == [{"repositories": ["api"], "permissions": {"contents": "read"}}]


@pytest.mark.parametrize(
    ("path", "answer"),
    [
        (f"/repos/{REPO}/compare/{HEAD}...{'e' * 40}", {"status": "ahead", "files": ["deploy/x"]}),  # no object
        (f"/repos/{REPO}/compare/{HEAD}...{'e' * 40}", {"status": "ahead", "files": [{"filename": 5}]}),
        (f"/repos/{REPO}/contents/build.conf", {"type": "file", "encoding": "base64", "size": 3, "content": "!!"}),
        (f"/repos/{REPO}/contents/build.conf", {"type": "file", "encoding": "base64", "size": 9, "content": "YWJj"}),
    ],
)
def test_a_comparison_or_a_file_out_of_form_reads_as_none(path: str, answer: dict[str, Any]) -> None:
    """A changed-file entry that is no object or has no text `filename`, content that is no base64, and content
    whose length differs from `size` give None, never a partial list or file."""
    github = GitHub()
    github.answers[path] = httpx.Response(200, json=answer)
    reads = buildrun.AppReads(app_id=12345, key=KEY, transport=httpx.MockTransport(github.handle))
    found = reads.changed(REPO, HEAD, "e" * 40) if "/compare/" in path else reads.file(REPO, HEAD, "build.conf", 1024)
    assert asyncio.run(found) is None


def test_the_failures_of_the_reads(tmp_path: Path) -> None:
    github = GitHub()
    github.answers[f"/repos/{REPO}/branches/release%2F1"] = httpx.Response(200, json={"commit": {}})
    github.answers[f"/repos/{REPO}/tarball/{HEAD}"] = httpx.Response(503, json={})
    reads = buildrun.AppReads(app_id=12345, key=KEY, transport=httpx.MockTransport(github.handle))
    assert asyncio.run(reads.head(REPO, "release/1")) is None
    with pytest.raises(builds.Refused, match="server_error"):
        asyncio.run(reads.tarball(REPO, HEAD, tmp_path / "head", 1024))
    github.answers[f"/repos/{REPO}/branches/release%2F1"] = httpx.Response(403, json={"message": "no"})
    with pytest.raises(builds.Refused, match="forbidden"):
        asyncio.run(reads.head(REPO, "release/1"))
    github.answers[f"/repos/{REPO}/installation"] = httpx.Response(200, json={"id": "seven"})
    fresh = buildrun.AppReads(app_id=12345, key=KEY, transport=httpx.MockTransport(github.handle))
    with pytest.raises(builds.Refused, match="invalid_response"):
        asyncio.run(fresh.compare(REPO, HEAD, "b" * 40))


def test_the_registry_of_a_rule() -> None:
    record = {"secret": "dckr_pat_example", "username": "example-org", "token_host": "auth.docker.io"}
    found = buildrun.registry_of(record, "registry-1.docker.io")
    assert (found.host, found.token_host, found.credential()) == (
        "registry-1.docker.io",
        "auth.docker.io",
        ("example-org", "dckr_pat_example"),
    )


def _step(context: Any, desired: Any) -> None:
    asyncio.run(buildrun.builds_step(cast(Run, SimpleNamespace(context=context, desired=desired))))


class Hub:
    def __init__(self, failing: int = 0) -> None:
        self.posted: list[Mapping[str, Any]] = []
        self.failing = failing

    async def request(self, method: str, target: str, body: Mapping[str, Any]) -> Mapping[str, Any]:
        if self.failing:
            self.failing -= 1
            raise HubTransportError("down")
        self.posted.append(body)
        return {"state": "fetch"}


def _context(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, hub: Hub) -> Any:
    context = SimpleNamespace(config=SimpleNamespace(central_builds=True, home=tmp_path))
    monkeypatch.setattr(buildrun, "configured", lambda found: True)
    monkeypatch.setattr(role, "acting", lambda found, desired: True)
    monkeypatch.setattr(cache, "_sync", lambda found: SimpleNamespace(client=hub))
    return context


def test_the_pass_reports_each_attempt_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    hub = Hub(failing=1)
    context = _context(tmp_path, monkeypatch, hub)
    outcomes = iter([("build", None), ("build", None), (builds.WAITING, None), (builds.UNREACHABLE, None)])

    async def run(self: builds.Steps, order: Mapping[str, Any]) -> tuple[str, str | None]:
        return next(outcomes)

    monkeypatch.setattr(builds.Steps, "run", run)
    judge = {"build_id": "b1", "step": "judge", "attempt": 0}
    desired = {"central": {"builds": [judge, {"build_id": "b2", "step": None, "attempt": 0}]}}
    (tmp_path / buildrun.SPOOL).mkdir()
    (tmp_path / buildrun.SPOOL / "gone.head").write_bytes(b"x")
    _step(context, desired)  # the hub was not reached
    assert hub.posted == []
    assert not (tmp_path / buildrun.SPOOL / "gone.head").exists()
    _step(context, desired)
    _step(context, desired)  # reported once
    assert hub.posted == [{"build_id": "b1", "step": "judge", "outcome": "build", "reason": None}]
    publish = {"build_id": "b1", "step": "publish", "attempt": 0}
    _step(context, {"central": {"builds": [publish]}})
    retry = {**judge, "attempt": 1}
    _step(context, {"central": {"builds": [retry]}})
    assert hub.posted[-1] == {"build_id": "b1", "step": "judge", "outcome": "unreachable", "reason": None}
    assert len(hub.posted) == 2  # the waiting step reported nothing


def test_the_pass_needs_a_desired_state_the_setting_and_the_role(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hub = Hub()
    context = SimpleNamespace(config=SimpleNamespace(central_builds=False, home=tmp_path))
    _step(context, None)
    _step(context, {"central": {}})
    assert hub.posted == []


def test_the_steps_of_an_executor_read_its_records(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    records: dict[tuple[str, str], Mapping[str, Any]] = {
        ("github_app", "example-builds"): {"secret": KEY.decode(), "app_id": 12345},
        ("registry_token", "registry-1.docker.io"): {"secret": "t", "username": "u", "token_host": "auth.docker.io"},
    }
    asked: list[str] = []

    def record(context: Any, kind: str, name: str, build: str) -> Mapping[str, Any]:
        asked.append(build)
        return records[(kind, name)]

    monkeypatch.setattr(buildseams, "record", record)
    context = SimpleNamespace(config=SimpleNamespace(home=tmp_path))
    steps = buildrun.steps_of(context, buildrun.state_of(context), "b1")
    rule = {**RULE, "registry": "registry-1.docker.io"}
    reads = steps.reads(rule)
    assert isinstance(reads, buildrun.AppReads)
    assert reads.app_id == 12345
    registry = steps.registry(rule)
    assert registry.host == "registry-1.docker.io"  # type: ignore[attr-defined]
    assert asked == ["b1", "b1"]  # the records are asked for the order's build
    assert buildrun.state_of(context) is buildrun.state_of(context)


def _executor(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, hub: Hub) -> tuple[Any, secrets.CentralSecrets]:
    """A central executor whose daemon just started: its central secrets hold no answer of the hub yet."""
    context = _context(tmp_path, monkeypatch, hub)
    context.config.platform_root_key = _root_context().config.platform_root_key
    fresh = secrets.CentralSecrets(root_public=b"r" * 32, device="d", kem=X25519PrivateKey.generate())
    monkeypatch.setattr(tasks, "central_secrets", lambda found: fresh)
    return context, fresh


def _judge(build: str, attempt: int) -> dict[str, Any]:
    return {
        "build_id": build,
        "rule": buildrule.sign(ROOT, FIELDS),
        "head": HEAD,
        "state": "judge",
        "step": "judge",
        "attempt": attempt,
    }


def _reported(hub: Hub) -> list[tuple[str, str | None]]:
    return [(body["outcome"], body["reason"]) for body in hub.posted]


class SecretsHub:
    """The hub's answer to the executor's read of its central secrets."""

    def __init__(self, failing: bool = False) -> None:
        self.failing = failing

    async def request(self, method: str, target: str, body: Any = None) -> Any:
        if self.failing:
            raise HubTransportError("down")
        return {"secrets": []}


def test_an_executor_restart_with_an_ordered_step_waits_for_the_hubs_answer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hub = Hub()
    context, held = _executor(tmp_path, monkeypatch, hub)
    _step(context, {"central": {"builds": [_judge("b1", 0)]}})  # the build pass runs before the relay's first read
    assert _reported(hub) == [(builds.UNREACHABLE, None)]
    with pytest.raises(HubTransportError):
        asyncio.run(secrets.refresh(held, SecretsHub(failing=True)))
    _step(context, {"central": {"builds": [_judge("b1", 1)]}})  # a failed read settles nothing
    assert _reported(hub)[-1] == (builds.UNREACHABLE, None)
    asyncio.run(secrets.refresh(held, SecretsHub()))  # an answer without the record
    _step(context, {"central": {"builds": [_judge("b1", 2)]}})
    assert _reported(hub)[-1] == ("error", buildseams.RECORD_MISSING)
    _step(context, {"central": {"builds": []}})
    assert held.needed == {}  # the build is no longer ordered


def test_a_record_stored_just_before_the_order_is_taken(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    hub = Hub()
    context, held = _executor(tmp_path, monkeypatch, hub)
    asyncio.run(secrets.refresh(held, SecretsHub()))  # read before the operator stored the record
    _step(context, {"central": {"builds": [_judge("b1", 0)]}})
    assert _reported(hub) == [(builds.UNREACHABLE, None)]  # the answer held is older than the order
    app = secrets.Opened("i2", secrets.APP, "example-builds", 1, KEY.decode(), app_id=12345)
    held.held[(app.kind, app.name)] = app  # the relay's next read brings the record
    asyncio.run(secrets.refresh(held, SecretsHub()))

    async def head(self: buildrun.AppReads, repo: str, branch: str) -> str | None:
        assert (self.app_id, repo, branch) == (12345, REPO, "release/1")
        return "b" * 40

    monkeypatch.setattr(buildrun.AppReads, "head", head)
    _step(context, {"central": {"builds": [_judge("b1", 1)]}})
    assert _reported(hub)[-1] == (builds.HEAD_MOVED, None)  # the record was taken and the head read with it
