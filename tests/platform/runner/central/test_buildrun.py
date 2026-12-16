"""The central executor's pass of the image builds (ADR-538 section 4c; `agent_runner.central.buildrun`): the setting
and the feature, the GitHub reads with the narrowed installation token, the registry of a rule and the reports."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Mapping
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from agent_runner import config
from agent_runner.central import buildrun, builds, buildseams, role
from agent_runner.credentials import cache
from agent_runner.errors import RunnerError
from agent_runner.reconcile.engine import Run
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


def test_the_seams_give_nothing_before_the_other_pull_requests() -> None:
    with pytest.raises(buildseams.Missing):
        buildseams.verify({})
    with pytest.raises(buildseams.Missing):
        buildseams.record(None, "github_app", "example-builds")
    assert buildseams.channel_ready(None) is False
    assert buildseams.refusal(RULE) is None
    assert buildseams.conflict(RULE, [RULE]) is None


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
    records = {
        ("github_app", "example-builds"): {"secret": KEY.decode(), "app_id": 12345},
        ("registry_token", "registry-1.docker.io"): {"secret": "t", "username": "u", "token_host": "auth.docker.io"},
    }
    monkeypatch.setattr(buildseams, "record", lambda context, kind, name: records[(kind, name)])
    context = SimpleNamespace(config=SimpleNamespace(home=tmp_path))
    steps = buildrun.steps_of(context, buildrun.state_of(context))
    rule = {**RULE, "registry": "registry-1.docker.io"}
    reads = steps.reads(rule)
    assert isinstance(reads, buildrun.AppReads)
    assert reads.app_id == 12345
    registry = steps.registry(rule)
    assert registry.host == "registry-1.docker.io"  # type: ignore[attr-defined]
    assert buildrun.state_of(context) is buildrun.state_of(context)
