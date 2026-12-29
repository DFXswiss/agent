"""The central executor's pass of the image builds (ADR-538 section 4c; `agent_runner.central.buildrun`): the feature,
the GitHub reads with the narrowed installation token, the registry of a rule and the reports."""

from __future__ import annotations

import asyncio
import functools
import json
import threading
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
from agent_runner.central import archive, buildrun, builds, buildseams, credsocket, operations, role
from agent_runner.credentials import cache
from agent_runner.crypto.centralsecrets import buildrule
from agent_runner.crypto.encoding import b64u_encode
from agent_runner.crypto.errors import CryptoError
from agent_runner.errors import RunnerError
from agent_runner.github import quota
from agent_runner.github.client import ATTRIBUTE, GitHubSettings
from agent_runner.reconcile.engine import Run
from agent_runner.relay import secrets, tasks
from agent_runner.sync import ws
from agent_runner.sync.http import HubTransportError

from . import test_builds, test_credsocket
from .test_archive import tls_material

REPO, HEAD = "example-org/api", "a" * 40
RULE = {"repo": REPO, "branch": "release/1", "image": "example-org/api", "tag": "beta", "app": "example-builds"}


def daemon(context: Any) -> Any:
    """`context` with the daemon's GitHub settings, whose meter the reads of a build count into (ADR-2032 S0)."""
    settings = GitHubSettings(
        api_url="https://api.github.com",
        web_url="https://github.com",
        client_id=None,
        wall=lambda: 0.0,
        sleep=asyncio.sleep,
    )
    setattr(context, ATTRIBUTE, settings)
    return context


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


def test_the_archive_channel_is_ready_only_when_provisioned(tmp_path: Path) -> None:
    """Fail closed until the operator provisions it (D-538-6): the address, the listen address and TLS that loads."""

    assert buildseams.channel_ready(None) is False
    ready = {"archive_url": "https://archive.example", "archive_listen": ("127.0.0.1", 0), "archive_tls": tmp_path}
    assert buildseams.channel_ready(SimpleNamespace(config=SimpleNamespace(**ready))) is False  # no TLS material
    tls_material(tmp_path)
    assert buildseams.channel_ready(SimpleNamespace(config=SimpleNamespace(**ready))) is True
    for missing in ("archive_url", "archive_listen"):
        assert buildseams.channel_ready(SimpleNamespace(config=SimpleNamespace(**{**ready, missing: None}))) is False


def test_the_channel_settings() -> None:
    def raw(**values: str) -> Any:
        return lambda name: values.get(name, "")

    assert config._archive_channel(raw(), "platform") == {"archive_listen": None, "archive_tls": None}
    found = config._archive_channel(
        raw(ARCHIVE_URL="https://a.example", ARCHIVE_LISTEN="127.0.0.1:8443", ARCHIVE_TLS="/etc/archive"), "platform"
    )
    assert found == {"archive_listen": ("127.0.0.1", 8443), "archive_tls": Path("/etc/archive")}
    for values, kind in (
        ({"ARCHIVE_LISTEN": "127.0.0.1:8443"}, "platform"),
        ({"ARCHIVE_LISTEN": "127.0.0.1:8443", "ARCHIVE_TLS": "/etc/archive"}, "platform"),
        ({"ARCHIVE_URL": "https://a.example", "ARCHIVE_LISTEN": "x", "ARCHIVE_TLS": "/etc/archive"}, "platform"),
        ({"ARCHIVE_URL": "https://a.example", "ARCHIVE_LISTEN": "h:99999", "ARCHIVE_TLS": "/etc/archive"}, None),
        ({"ARCHIVE_URL": "https://a.example", "ARCHIVE_LISTEN": "h:1", "ARCHIVE_TLS": "/etc/archive"}, "org"),
    ):
        with pytest.raises(RunnerError, match="ARCHIVE_LISTEN"):
            config._archive_channel(raw(**values), kind)
    with pytest.raises(RunnerError, match="ARCHIVE_TLS"):
        config._archive_channel(raw(ARCHIVE_URL="https://a.example", ARCHIVE_LISTEN="h:1", ARCHIVE_TLS="rel"), None)


def test_the_setting_of_the_credentials_socket() -> None:
    def raw(value: str) -> Any:
        return lambda name: value if name == "BUILD_CREDENTIALS_SOCKET" else ""

    assert config._credentials_socket(raw(""), None) is None  # unset by default: external rules are refused
    assert config._credentials_socket(raw("/run/dfx-secrets/builds.sock"), None) == Path("/run/dfx-secrets/builds.sock")
    for value, kind in (("relative.sock", None), ("/run/x.sock", "org")):
        with pytest.raises(RunnerError, match="BUILD_CREDENTIALS_SOCKET"):
            config._credentials_socket(raw(value), kind)


EXTERNAL_RULE = {
    **RULE,
    "kind": "external",
    "registry": "registry.test",
    "credentials": dict(test_credsocket.NAMES),
}


def test_an_external_rule_takes_its_credentials_from_the_socket_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`socket_access` builds the step's calls from the socket's values; the central records refuse an external rule,
    so nothing falls back to them, also while the executor holds records of the same App and registry."""
    asked: list[str] = []

    def record(context: Any, kind: str, name: str, build: str) -> dict[str, Any]:
        asked.append(kind)
        return {}

    monkeypatch.setattr(buildseams, "record", record)
    with test_credsocket.served(test_credsocket.answer()) as path:
        context = daemon(SimpleNamespace(config=SimpleNamespace(home=tmp_path, build_credentials_socket=path)))
        steps = buildrun.steps_of(context, buildrun.state_of(context), "b1")
        assert steps.credentials is not None
        access = steps.credentials(EXTERNAL_RULE)
    assert isinstance(access.reads, buildrun.AppReads)
    assert access.reads.app_id == 7
    assert access.reads.key == test_credsocket.pem(test_credsocket.APP).strip().encode()
    assert (access.registry.host, access.registry.token_host) == ("registry.test", "auth.registry.test")  # type: ignore[attr-defined]
    assert access.registry.credential() == ("example-org", "dckr_pat_example")  # type: ignore[attr-defined]
    assert access.key.public_key().public_numbers() == test_credsocket.SIGNING.public_key().public_numbers()
    for central in (steps.reads, steps.registry):
        with pytest.raises(builds.Refused, match=credsocket.UNAVAILABLE):
            central(EXTERNAL_RULE)
    assert asked == []  # no central record was read for it
    unset = SimpleNamespace(config=SimpleNamespace(home=tmp_path, build_credentials_socket=None))
    with pytest.raises(builds.Refused, match=credsocket.UNAVAILABLE):
        buildrun.socket_access(unset, EXTERNAL_RULE)
    with pytest.raises(builds.Refused, match=credsocket.UNAVAILABLE):
        buildrun.socket_access(SimpleNamespace(config=SimpleNamespace()), EXTERNAL_RULE)


def test_the_feature_needs_the_channel_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    """No setting turns the builds on or off (the hub's switch `central_builds` does): the archive channel decides."""
    context = SimpleNamespace(config=SimpleNamespace())
    assert not buildrun.configured(context)
    assert builds.FEATURE not in ws.features(SimpleNamespace(config=None))
    monkeypatch.setattr(buildseams, "channel_ready", lambda context: True)
    assert buildrun.configured(context)
    monkeypatch.setattr(buildrun, "configured", lambda context: True)
    assert builds.FEATURE in ws.features(SimpleNamespace(config=None))
    assert builds.SOCKET_FEATURE not in ws.features(SimpleNamespace(config=None))  # no socket set


def test_the_socket_feature_needs_the_builds_and_a_safe_socket(monkeypatch: pytest.MonkeyPatch) -> None:
    """`central.builds.socket` is the hub's only signal to give an external rule to an executor: announced only while
    the archive channel is set up and the socket passes the safety checks, never for a missing or open socket."""
    with test_credsocket.served(test_credsocket.answer()) as path:
        context = SimpleNamespace(config=SimpleNamespace(build_credentials_socket=path))
        monkeypatch.setattr(buildrun, "configured", lambda context: False)
        assert not buildrun.socket_ready(context)
        monkeypatch.setattr(buildrun, "configured", lambda context: True)
        assert buildrun.socket_ready(context)
        assert builds.SOCKET_FEATURE in ws.features(context)
        path.chmod(0o666)
        assert not buildrun.socket_ready(context)  # open to others: not announced
        assert builds.SOCKET_FEATURE not in ws.features(context)
    assert not buildrun.socket_ready(context)  # gone
    assert not buildrun.socket_ready(SimpleNamespace(config=SimpleNamespace(build_credentials_socket=None)))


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
    reads = buildrun.AppReads(
        app_id=12345, key=KEY, transport=httpx.MockTransport(github.handle), meter=quota.Meter(), live={}
    )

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
    reads = buildrun.AppReads(
        app_id=12345, key=KEY, transport=httpx.MockTransport(github.handle), meter=quota.Meter(), live={}
    )
    assert asyncio.run(reads.head(REPO, "release/1")) is None
    with pytest.raises(builds.Refused, match="server_error"):
        asyncio.run(reads.tarball(REPO, HEAD, tmp_path / "head", 1024))
    github.answers[f"/repos/{REPO}/branches/release%2F1"] = httpx.Response(403, json={"message": "no"})
    with pytest.raises(builds.Refused, match="forbidden"):
        asyncio.run(reads.head(REPO, "release/1"))
    github.answers[f"/repos/{REPO}/installation"] = httpx.Response(200, json={"id": "seven"})
    fresh = buildrun.AppReads(
        app_id=12345, key=KEY, transport=httpx.MockTransport(github.handle), meter=quota.Meter(), live={}
    )
    with pytest.raises(builds.Refused, match="invalid_response"):
        asyncio.run(fresh.compare(REPO, HEAD, "b" * 40))


def test_the_reads_of_a_recipe_file() -> None:
    github = GitHub()
    path = f"/repos/{REPO}/contents/images/lnurl/build.conf"
    github.answers[path] = httpx.Response(200, json={"type": "file", "encoding": "base64", "content": "UkVQTz0x\n"})
    reads = buildrun.AppReads(
        app_id=12345, key=KEY, transport=httpx.MockTransport(github.handle), meter=quota.Meter(), live={}
    )
    assert asyncio.run(reads.contents(REPO, HEAD, "images/lnurl/build.conf")) == b"REPO=1"
    github.answers[path] = httpx.Response(200, json={"type": "dir"})
    assert asyncio.run(reads.contents(REPO, HEAD, "images/lnurl/build.conf")) is None
    github.answers[path] = httpx.Response(200, json={"type": "file", "encoding": "base64", "content": "!"})
    assert asyncio.run(reads.contents(REPO, HEAD, "images/lnurl/build.conf")) is None
    assert asyncio.run(reads.contents(REPO, HEAD, "images/lnurl/Dockerfile")) is None  # not found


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
    context = SimpleNamespace(config=SimpleNamespace(home=tmp_path))
    monkeypatch.setattr(buildrun, "configured", lambda found: True)
    monkeypatch.setattr(role, "acting", lambda found, desired: True)
    monkeypatch.setattr(cache, "_sync", lambda found: SimpleNamespace(client=hub))
    return context


def test_the_pass_reports_each_attempt_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    hub = Hub(failing=1)
    context = _context(tmp_path, monkeypatch, hub)
    outcomes = iter([("build", None), (builds.WAITING, None), (builds.UNREACHABLE, None)])  # one per step carried out

    async def run(self: builds.Steps, order: Mapping[str, Any]) -> tuple[str, str | None]:
        return next(outcomes)

    monkeypatch.setattr(builds.Steps, "run", run)
    judge = {"build_id": "b1", "state": "judge", "step": "judge", "attempt": 0}
    desired = {"central": {"builds": [judge, {"build_id": "b2", "state": "placing", "step": None, "attempt": 0}]}}
    (tmp_path / buildrun.SPOOL).mkdir()
    (tmp_path / buildrun.SPOOL / "gone.head").write_bytes(b"x")
    _step(context, desired)  # the hub was not reached
    assert hub.posted == []
    assert not (tmp_path / buildrun.SPOOL / "gone.head").exists()
    _step(context, desired)
    _step(context, desired)  # reported once
    assert hub.posted == [{"build_id": "b1", "step": "judge", "outcome": "build", "reason": None}]
    publish = {"build_id": "b1", "state": "publish", "step": "publish", "attempt": 0}
    _step(context, {"central": {"builds": [publish]}})
    retry = {**judge, "attempt": 1}
    _step(context, {"central": {"builds": [retry]}})
    assert hub.posted[-1] == {"build_id": "b1", "step": "judge", "outcome": "unreachable", "reason": None}
    assert len(hub.posted) == 2  # the waiting step reported nothing


def _publishing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, hub: Hub
) -> tuple[Any, test_builds.Registry, Path]:
    """An executor of a root-signed branch rule whose steps run for real against the doubles of GitHub and the registry:
    its context, the registry and its spool."""
    context = _context(tmp_path, monkeypatch, hub)
    context.config.platform_root_key = _root_context().config.platform_root_key
    registry = test_builds.Registry()
    monkeypatch.setattr(
        buildrun, "records_of", lambda found, build: (lambda rule: test_builds.Reads(), lambda rule: registry)
    )
    spool = tmp_path / buildrun.SPOOL
    spool.mkdir()
    return context, registry, spool


def test_an_upload_whose_archives_the_spool_dropped_ends_instead_of_waiting_forever(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A hub of #4027 with the switch off ordered nothing, so the executor dropped the archives of a build in `upload`;
    ordered again, neither the executor nor the device has its file. The build ends, so its rule builds the next head."""
    hub = Hub()
    context, registry, spool = _publishing(tmp_path, monkeypatch, hub)
    fetch = {**_judge(test_builds.BUILD_ID, 0), "state": "fetch", "step": "fetch", "placement": 0}
    _step(context, {"central": {"builds": [fetch]}})
    assert [path.name for path in spool.iterdir()] == [f"{test_builds.BUILD_ID}.head"]
    upload = {**fetch, "state": "upload", "step": "publish", "placement": 1}
    _step(context, {"central": {"builds": [upload]}})
    assert _reported(hub) == [("fetched", None)]  # the device uploads: the step waits
    _step(context, {"central": {"builds": []}})
    assert list(spool.iterdir()) == []
    for _ in range(2):
        _step(context, {"central": {"builds": [upload]}})
    assert _reported(hub) == [("fetched", None), ("error", "image_missing")]
    assert registry.calls == []


def test_a_publication_whose_report_failed_is_reported_again_and_not_published_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The hub misses the report twice: the image is pushed once, and its success is what the hub gets, although the
    archive is gone by then, for which the step carried out again would report `image_missing`."""
    hub = Hub(failing=2)
    context, registry, spool = _publishing(tmp_path, monkeypatch, hub)
    size, sha = test_builds._image(spool)
    order = {**_judge(test_builds.BUILD_ID, 0), "state": "publish", "step": "publish", "placement": 1}
    desired = {"central": {"builds": [{**order, "size": size, "sha256": sha}]}}
    _step(context, desired)
    builds.Spool(spool).image(test_builds.BUILD_ID).unlink()
    _step(context, desired)
    assert (hub.failing, hub.posted) == (0, [])
    for _ in range(2):
        _step(context, desired)
    assert _reported(hub) == [("published", None)]
    assert registry.calls == [("publish", HEAD, "beta", True)]
    assert buildrun.state_of(context).pending == {}


def test_the_executor_forgets_the_reports_of_builds_no_longer_ordered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hub = Hub()
    context, _registry, _spool = _publishing(tmp_path, monkeypatch, hub)
    taken, missed = _judge("b1", 0), _judge("b2", 0)
    _step(context, {"central": {"builds": [taken]}})
    hub.failing = 1
    _step(context, {"central": {"builds": [taken, missed]}})
    kept = buildrun.state_of(context)
    assert (kept.reported, set(kept.pending)) == ({buildrun.reported_as(taken)}, {buildrun.reported_as(missed)})
    _step(context, {"central": {"builds": [{**taken, "state": "building", "step": None}]}})
    assert (kept.reported, kept.pending) == ({buildrun.reported_as(taken)}, {})  # `b1` is still ordered, `b2` ended
    _step(context, {"central": {"builds": []}})
    assert kept.reported == set()
    assert _reported(hub) == [("build", None)]


def test_the_executor_reports_the_upload_and_then_the_publication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The hub orders one step, `publish`, in the states `upload` and `publish` with the same attempt: each is carried
    out and reported once by one daemon, and again for another placement of the build."""
    hub = Hub()
    context, registry, spool = _publishing(tmp_path, monkeypatch, hub)
    order = {**_judge(test_builds.BUILD_ID, 0), "state": "upload", "step": "publish", "placement": 1}
    builds.Spool(spool).head(test_builds.BUILD_ID).write_bytes(b"head")
    _step(context, {"central": {"builds": [order]}})
    assert hub.posted == []  # the device still uploads
    size, sha = test_builds._image(spool)
    order.update({"size": size, "sha256": sha})
    for _ in range(2):
        _step(context, {"central": {"builds": [order]}})
    assert _reported(hub) == [("received", None)]
    for _ in range(2):
        _step(context, {"central": {"builds": [{**order, "state": "publish"}]}})
    assert _reported(hub) == [("received", None), ("published", None)]
    assert registry.calls == [("publish", HEAD, "beta", True)]
    _step(context, {"central": {"builds": [{**order, "placement": 2}]}})  # lost, built again and uploaded again
    assert _reported(hub)[2:] == [("received", None)]


def test_the_report_of_an_external_image_names_its_digest_and_tag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Also when the first report of it failed: the next pass sends the same digest and signs nothing again."""
    hub = Hub(failing=1)
    context = _context(tmp_path, monkeypatch, hub)
    digest = "sha256:" + "d" * 64
    signed: list[str] = []

    async def run(self: builds.Steps, order: Mapping[str, Any]) -> tuple[str, str | None]:
        signed.append(str(order["build_id"]))
        self.images[str(order["build_id"])] = (digest, "0.28.3-a2732768-r1")
        return "published", None

    monkeypatch.setattr(builds.Steps, "run", run)
    order = {"build_id": "b1", "state": "publish", "step": "publish", "attempt": 0}
    for _ in range(3):
        _step(context, {"central": {"builds": [order]}})
    assert signed == ["b1"]
    assert hub.posted == [
        {
            "build_id": "b1",
            "step": "publish",
            "outcome": "published",
            "reason": None,
            "digest": digest,
            "tag": "0.28.3-a2732768-r1",
        }
    ]
    assert buildrun.state_of(context).images == {}


def test_the_pass_serves_the_channel_with_its_orders(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:

    tls_material(tmp_path / "tls")
    hub = Hub()
    context = _context(tmp_path, monkeypatch, hub)
    context.config.archive_listen, context.config.archive_tls = ("127.0.0.1", 0), tmp_path / "tls"
    context.config.platform_root_key = _root_context().config.platform_root_key
    device = SimpleNamespace(device_id="01a27e33-0000-7000-8000-0000000000e1")
    keys = SimpleNamespace(signing_key=Ed25519PrivateKey.generate, kem_key=X25519PrivateKey.generate)
    context.identity = SimpleNamespace(device=device, keys=keys)
    lines: list[str] = []
    context.log = SimpleNamespace(write=lines.append, flush=lambda: None)
    known = operations.DeviceKeys(b"k" * 32, b"s" * 32)
    monkeypatch.setattr(buildrun, "device_keys", lambda found: lambda name: known if name == "dev" else None)
    order = {"build_id": "b1", "state": "building", "step": None, "attempt": 0, "placement": 1}
    _step(context, {"central": {"builds": [order]}})
    kept = buildrun.state_of(context)
    try:
        assert isinstance(kept.channel, archive.Channel)
        assert kept.channel.orders == [order]
        assert kept.channel.devices("dev") == archive.Keys(b"k" * 32, b"s" * 32)
        assert kept.channel.devices("other") is None
        assert lines == [f"runner.central archive_listening port={kept.server.port}\n"]  # type: ignore[union-attr]
        _step(context, {"central": {"builds": []}})
        assert kept.channel.orders == []
        assert len(lines) == 1
    finally:
        assert kept.server is not None
        kept.server.stop()


def test_the_pass_needs_a_desired_state_the_channel_and_the_role(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hub = Hub()
    context = SimpleNamespace(config=SimpleNamespace(home=tmp_path))
    _step(context, None)
    _step(context, {"central": {}})
    assert hub.posted == []


def test_the_pass_serves_and_keeps_the_spool_off_the_loop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`serve` takes the channel's lock, which an upload thread holds while it cuts or renames a partial file of up to
    64 GiB, and `keep_spool` the disk: both run in a thread, never on the runner's loop (Review 1 of #3292)."""
    context = _context(tmp_path, monkeypatch, Hub())
    loop_thread = threading.current_thread()
    ran: list[tuple[str, threading.Thread]] = []

    def served(found: Any, kept: buildrun.State, orders: list[Mapping[str, Any]]) -> None:
        ran.append(("serve", threading.current_thread()))

    def kept_spool(found: Any, ordered: list[str]) -> None:
        ran.append(("keep", threading.current_thread()))

    monkeypatch.setattr(buildrun, "serve", served)
    monkeypatch.setattr(buildrun, "keep_spool", kept_spool)
    _step(context, {"central": {"builds": []}})
    assert [name for name, _thread in ran] == ["serve", "keep"]
    assert all(thread is not loop_thread for _name, thread in ran)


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
    context = daemon(SimpleNamespace(config=SimpleNamespace(home=tmp_path)))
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
    context = daemon(_context(tmp_path, monkeypatch, hub))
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


def test_a_device_with_a_ci_area_builds_central_images(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-538 section 4c point 3: the device announces `ci.central_build` with its CI area (its end of the archive
    channel is built, D-538-6); the hub places a build only for a root-signed rule and a provisioned executor."""
    context = daemon(SimpleNamespace(config=SimpleNamespace(home=tmp_path)))
    monkeypatch.setattr(ws, "_ci_area", lambda home: False)
    assert ws.CENTRAL_BUILD not in ws.features(context)
    monkeypatch.setattr(ws, "_ci_area", lambda home: True)
    found = ws.features(context)
    assert ws.CI_CHECKS in found
    assert ws.CENTRAL_BUILD in found
    assert builds.FEATURE not in found  # the executor's feature needs the setting and the channel
