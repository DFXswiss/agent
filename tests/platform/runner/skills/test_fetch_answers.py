"""U-RUN-skills: reading a skill set from GitHub (ADR-433 section 3, `agent_runner.skills.fetch`).

GitHub is a mock transport of the real client: the pin, the tree, the manifest and only the planned blobs are read;
a set is kept per commit and read back without a blob request; every answer outside its shape and every GitHub error
ends in its skill error, and a failure after the pin names the pinned commit. The owner's connection is opened by the
one place of personal connections (`credentials.acting.opened_for_start`), never a foreign copy of the operator's token.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from agent_runner.credentials import acting, cache
from agent_runner.credentials.cache import CredentialUnavailable
from agent_runner.github import operator, ops
from agent_runner.github.client import GitHubClient, GitHubError, RateGate
from agent_runner.skills import fetch, manifest
from agent_runner.skills.manifest import SkillError, SkillSet, Source
from agent_runner.sync.http import HubRefusal, HubTransportError

SHA = "c" * 40
SOURCE = Source("example-org/team-skills", "main", "skills.json")
SCOPE = ("org", "wg")
"""The organization and workgroup of the session that starts (the owner's release names the workgroup)."""
REPO = "/repos/example-org/team-skills"
SKILL_MD = b"---\nname: review-rules\ndescription: How we review.\n---\n\nRead the diff.\n"
FILES = {
    "skills.json": json.dumps({"version": 1, "skills": ["review-rules"]}).encode(),
    "review-rules/SKILL.md": SKILL_MD,
    "review-rules/notes/a.md": b"- tests\n",
    "hooks/pre.sh": b"#!/bin/sh\n",
}


def blob_sha(data: bytes) -> str:
    return hashlib.sha1(data, usedforsecurity=False).hexdigest()


def tree_of(files: dict[str, bytes]) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    dirs = sorted({"/".join(path.split("/")[:i]) for path in files for i in range(1, path.count("/") + 1)})
    entries += [{"path": d, "type": "tree", "mode": "040000", "sha": "d" * 40} for d in dirs]
    entries += [
        {"path": p, "type": "blob", "mode": "100644", "sha": blob_sha(data), "size": len(data)}
        for p, data in files.items()
    ]
    return entries


class Hub:
    """GitHub's answers for one repository, and the paths it was asked for."""

    def __init__(self, files: dict[str, bytes] | None = None) -> None:
        self.files = dict(FILES if files is None else files)
        self.tree: list[dict[str, Any]] = tree_of(self.files)
        self.truncated: object = False
        self.asked: list[str] = []
        self.answers: dict[str, httpx.Response] = {}

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.asked.append(path)
        if path in self.answers:
            return self.answers[path]
        if path == f"{REPO}/commits/main":
            return httpx.Response(200, json={"sha": SHA})
        if path == f"{REPO}/git/trees/{SHA}":
            return httpx.Response(200, json={"sha": SHA, "tree": self.tree, "truncated": self.truncated})
        for data in self.files.values():
            if path == f"{REPO}/git/blobs/{blob_sha(data)}":
                content = base64.b64encode(data).decode()
                return httpx.Response(200, json={"encoding": "base64", "content": content[:4] + "\n" + content[4:]})
        return httpx.Response(404, json={"message": "Not Found"})

    def blobs(self) -> int:
        return len([path for path in self.asked if "/git/blobs/" in path])


async def _sleep(_seconds: float) -> None:
    return None


@asynccontextmanager
async def client(hub: Hub) -> AsyncIterator[GitHubClient]:
    async with client_for(httpx.MockTransport(hub.handle)) as built:
        yield built


@asynccontextmanager
async def client_for(transport: httpx.MockTransport) -> AsyncIterator[GitHubClient]:
    built = GitHubClient(
        api_url="https://api.github.test",
        web_url="https://github.test",
        token="t",
        wall=lambda: 0.0,
        sleep=_sleep,
        gate=RateGate(),
        transport=transport,
    )
    async with built:
        yield built


def context(tmp_path: Path) -> Any:
    (tmp_path / "tmp").mkdir(exist_ok=True)
    return SimpleNamespace(config=SimpleNamespace(tmp_dir=str(tmp_path / "tmp")))


def serve(monkeypatch: pytest.MonkeyPatch, hub: Hub) -> None:
    @asynccontextmanager
    async def opened(_context: Any, _owner: str, _org: str, _wg: str) -> AsyncIterator[GitHubClient]:
        async with client(hub) as github:
            yield github

    monkeypatch.setattr(fetch, "owner_client", opened)


def load(tmp_path: Path, source: Source = SOURCE, timeout: float = fetch.LOAD_TIMEOUT_S) -> SkillSet:
    """One attempt (`delays=()`); the retries have their own tests."""
    return asyncio.run(fetch.load(context(tmp_path), "owner", source, timeout, scope=SCOPE, delays=()))


def failed(tmp_path: Path, source: Source = SOURCE, timeout: float = fetch.LOAD_TIMEOUT_S) -> fetch.Failed:
    with pytest.raises(fetch.Failed) as raised:
        load(tmp_path, source, timeout)
    return raised.value


def test_a_set_is_pinned_read_and_kept_per_commit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    hub = Hub()
    serve(monkeypatch, hub)
    found = load(tmp_path)
    assert found.sha == SHA
    assert found.names == ["review-rules"]
    assert [f.path for f in found.skills[0].files] == ["SKILL.md", "notes/a.md"]
    assert hub.blobs() == 3  # the manifest and the two files of the listed skill; never hooks/pre.sh
    kept = fetch.root(context(tmp_path)) / fetch.kept_name(SOURCE, SHA)
    assert kept.is_file()
    again = load(tmp_path)
    assert again == found
    assert hub.blobs() == 3  # the kept set: only the pin was asked again
    kept.write_text("damaged", encoding="utf-8")
    assert load(tmp_path) == found
    assert hub.blobs() == 6


@pytest.mark.parametrize("error", [OSError(28, "No space left on device"), FileNotFoundError("trimmed meanwhile")])
def test_a_set_that_cannot_be_kept_still_starts_the_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: OSError
) -> None:
    """Review 1 round 3 of #433: keeping is a cache; a full disk or a concurrent trim is a log line, not a failure."""
    hub = Hub()
    serve(monkeypatch, hub)

    def refuse(*_args: object) -> None:
        raise error

    monkeypatch.setattr(fetch, "_keep", refuse)
    lines: list[str] = []
    found = asyncio.run(fetch.load(context(tmp_path), "owner", SOURCE, scope=SCOPE, delays=(), note=lines.append))
    assert found.sha == SHA
    assert lines == [f"skills keep_failed sha={SHA} error={type(error).__name__}"]
    # without a note the failure is still no failure
    assert asyncio.run(fetch.load(context(tmp_path), "owner", SOURCE, scope=SCOPE, delays=())).sha == SHA


def test_a_failed_write_leaves_no_partial_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 1 round 8 of #433: `trim` counts only `*.json`, so a temporary file a failed write left would never be
    removed; `_keep` deletes it before the error goes on."""
    directory = tmp_path / "kept"

    class Full:
        def __enter__(self) -> Full:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def write(self, _text: str) -> int:
            raise OSError(28, "No space left on device")

    def full(handle: int, *_args: object, **_kwargs: object) -> Full:
        os.close(handle)
        return Full()

    monkeypatch.setattr(os, "fdopen", full)
    skill_set = SimpleNamespace(to_json=lambda: "{}")
    with pytest.raises(OSError, match="No space"):
        fetch._keep(directory, "set.json", skill_set)  # type: ignore[arg-type]
    assert list(directory.iterdir()) == []


def test_the_kept_name_ignores_the_case_of_the_repository() -> None:
    upper = Source("Example-Org/Team-Skills", "main", "skills.json")
    assert fetch.kept_name(upper, SHA) == fetch.kept_name(SOURCE, SHA)
    assert fetch.kept_name(SOURCE, SHA) != fetch.kept_name(Source(SOURCE.repo, "main", "other.json"), SHA)


@pytest.mark.parametrize(
    ("kind", "expected"),
    [
        ("unauthorized", "github_not_connected"),
        ("not_found", "source_not_found"),
        ("forbidden", "source_not_found"),
        ("conflict", "source_not_found"),
        ("gone", "source_not_found"),
        ("unprocessable", "source_not_found"),
        ("rate_limited", "source_unreachable"),
        ("unreachable", "source_unreachable"),
    ],
)
def test_github_errors(kind: str, expected: str) -> None:
    assert fetch.failure(GitHubError(kind)).code == expected


def answer(hub: Hub, path: str, body: object, status: int = 200) -> None:
    hub.answers[path] = httpx.Response(status, json=body)


@pytest.mark.parametrize(
    ("change", "expected", "pinned"),
    [
        (lambda hub: answer(hub, f"{REPO}/commits/main", {"message": "No commit"}, 422), "source_not_found", False),
        (lambda hub: answer(hub, f"{REPO}/commits/main", {"sha": "short"}), "source_unreachable", False),
        (lambda hub: answer(hub, f"{REPO}/commits/main", ["a list"]), "source_unreachable", False),
        (lambda hub: setattr(hub, "truncated", True), "tree_truncated", True),
        (lambda hub: setattr(hub, "tree", "not a list"), "source_unreachable", True),
        (lambda hub: setattr(hub, "tree", [*hub.tree, "x"]), "source_unreachable", True),
        (
            lambda hub: setattr(hub, "tree", [e for e in hub.tree if e["path"] != "skills.json"]),
            "source_not_found",
            True,
        ),
    ],
)
def test_answers_outside_their_shape(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: Callable[[Hub], None], expected: str, pinned: bool
) -> None:
    hub = Hub()
    change(hub)
    serve(monkeypatch, hub)
    failure = failed(tmp_path)
    assert (failure.code, failure.sha) == (expected, SHA if pinned else None)


def manifest_entry(hub: Hub, **values: object) -> None:
    hub.tree = [{**e, **values} if e["path"] == "skills.json" else e for e in hub.tree]


@pytest.mark.parametrize(
    ("values", "expected"),
    [
        ({"type": "tree"}, "source_not_found"),
        ({"mode": "120000"}, "symlink"),
        ({"size": "10"}, "source_unreachable"),
        ({"sha": None}, "source_unreachable"),
        ({"size": manifest.MAX_MANIFEST_BYTES + 1}, "size_exceeded"),
    ],
)
def test_the_manifest_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, values: dict[str, object], expected: str
) -> None:
    hub = Hub()
    manifest_entry(hub, **values)
    serve(monkeypatch, hub)
    assert failed(tmp_path).code == expected


@pytest.mark.parametrize(
    "body",
    [
        {"encoding": "utf-8", "content": "x"},
        {"encoding": "base64", "content": 7},
        {"encoding": "base64", "content": "!!!"},
        {"encoding": "base64", "content": base64.b64encode(b"other size").decode()},
    ],
)
def test_a_blob_outside_its_shape(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, body: dict[str, object]) -> None:
    hub = Hub()
    answer(hub, f"{REPO}/git/blobs/{blob_sha(SKILL_MD)}", body)
    serve(monkeypatch, hub)
    assert failed(tmp_path).code == "source_unreachable"


def test_a_skill_outside_the_rules_names_its_code(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    hub = Hub({**FILES, "review-rules/SKILL.md": b"---\nname: other\ndescription: d\n---\n"})
    serve(monkeypatch, hub)
    assert (failed(tmp_path).code, failed(tmp_path).sha) == ("skill_invalid", SHA)


def test_a_load_that_takes_too_long_is_unreachable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    @asynccontextmanager
    async def slow(_context: Any, _owner: str, _org: str, _wg: str) -> AsyncIterator[GitHubClient]:
        await asyncio.sleep(1)
        async with client(Hub()) as github:
            yield github

    monkeypatch.setattr(fetch, "owner_client", slow)
    failure = failed(tmp_path, timeout=0.01)
    assert (failure.code, failure.sha) == ("source_unreachable", None)


class SlowHub(Hub):
    """`Hub` whose every answer takes `delay`, counting the requests running at once."""

    def __init__(self, files: dict[str, bytes], delay: float) -> None:
        super().__init__(files)
        self.delay = delay
        self.blob_paths = {f"{REPO}/git/blobs/{blob_sha(data)}": data for data in self.files.values()}
        self.running = 0
        self.most = 0

    async def answer(self, request: httpx.Request) -> httpx.Response:
        self.running += 1
        self.most = max(self.most, self.running)
        try:
            await asyncio.sleep(self.delay if "/git/blobs/" in request.url.path else 0)
            data = self.blob_paths.get(request.url.path)
            if data is None:
                return self.handle(request)
            self.asked.append(request.url.path)
            return httpx.Response(200, json={"encoding": "base64", "content": base64.b64encode(data).decode()})
        finally:
            self.running -= 1


def serve_slow(monkeypatch: pytest.MonkeyPatch, hub: SlowHub) -> None:
    @asynccontextmanager
    async def opened(_context: Any, _owner: str, _org: str, _wg: str) -> AsyncIterator[GitHubClient]:
        async with client_for(httpx.MockTransport(hub.answer)) as github:
            yield github

    monkeypatch.setattr(fetch, "owner_client", opened)


def largest_set() -> dict[str, bytes]:
    """`MAX_SKILLS` skills of `MAX_FILES_PER_SKILL` files each."""
    names = [f"s{index:02d}" for index in range(manifest.MAX_SKILLS)]
    files = {"skills.json": json.dumps({"version": 1, "skills": names}).encode()}
    for name in names:
        files[f"{name}/SKILL.md"] = f"---\nname: {name}\ndescription: d\n---\n".encode()
        for index in range(manifest.MAX_FILES_PER_SKILL - 1):
            files[f"{name}/f{index:02d}.md"] = f"{name} {index}\n".encode()
    return files


def test_the_largest_set_is_read_in_parallel_within_one_attempt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 round 11 of #433: 4 096 blobs one after another would outlast every attempt, so a set within the
    limits failed every start; they are read `BLOB_PARALLEL` at once, and one attempt holds the largest set at about
    0.5 s per request."""
    blobs = manifest.MAX_SKILLS * manifest.MAX_FILES_PER_SKILL
    assert blobs / fetch.BLOB_PARALLEL * 0.5 <= fetch.LOAD_TIMEOUT_S
    hub = SlowHub(largest_set(), 0.001)
    serve_slow(monkeypatch, hub)
    found = load(tmp_path)
    assert len(found.names) == manifest.MAX_SKILLS
    assert {len(skill.files) for skill in found.skills} == {manifest.MAX_FILES_PER_SKILL}
    assert hub.blobs() == blobs + 1  # and the manifest
    assert hub.most == fetch.BLOB_PARALLEL


def test_a_stalled_request_ends_the_attempt(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A blob request that does not answer within `REQUEST_TIMEOUT_S` ends the attempt `source_unreachable`, with the
    pinned commit named, and the other reads are cancelled."""
    hub = SlowHub(FILES, 5.0)
    serve_slow(monkeypatch, hub)
    monkeypatch.setattr(fetch, "REQUEST_TIMEOUT_S", 0.05)
    failure = failed(tmp_path)
    assert (failure.code, failure.sha) == ("source_unreachable", SHA)
    assert hub.running == 0


@asynccontextmanager
async def raising(error: Exception | None) -> AsyncIterator[dict[str, Any]]:
    if error is not None:
        raise error
    yield {"token": "t"}


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (CredentialUnavailable("missing"), "github_not_connected"),
        (CredentialUnavailable("shared"), "github_not_connected"),
        (HubRefusal(403, "forbidden", {}), "github_not_connected"),
        (ops.NotConnected(), "github_not_connected"),
        (HubTransportError("hub_unreachable"), "source_unreachable"),
    ],
)
def test_the_owner_connection_fails_with_its_error(
    monkeypatch: pytest.MonkeyPatch, error: Exception, expected: str
) -> None:
    monkeypatch.setattr(acting, "opened_for_start", lambda *_args: raising(error))

    entered: list[bool] = []

    async def main() -> None:
        async with fetch.owner_client(SimpleNamespace(), "owner", *SCOPE):
            entered.append(True)

    with pytest.raises(SkillError) as raised:
        asyncio.run(main())
    assert raised.value.code == expected
    assert entered == []  # the connection fails before a client exists


def test_the_owner_connection_gives_a_client_of_the_owner(monkeypatch: pytest.MonkeyPatch) -> None:
    used: list[tuple[object, str]] = []

    @asynccontextmanager
    async def client_of(_context: Any, body: dict[str, Any], label: str) -> AsyncIterator[str]:
        used.append((body, label))
        yield "client"

    monkeypatch.setattr(acting, "opened_for_start", lambda *_args: raising(None))
    monkeypatch.setattr(ops, "client_of", client_of)

    async def main() -> object:
        async with fetch.owner_client(SimpleNamespace(), "owner", *SCOPE) as github:
            return github

    assert asyncio.run(main()) == "client"
    assert used == [({"token": "t"}, "owner")]


@pytest.mark.parametrize(
    ("body", "foreign", "writes", "expected"),
    [
        ({"token": "t", "use": {"wgs": ["wg"]}}, False, True, None),  # released to the session's workgroup
        ({"token": "t", "use": {"wgs": ["other"]}}, False, True, "not_released"),  # released elsewhere only
        ({"token": "t"}, False, True, "not_released"),  # never released
        ({"token": "t", "use": {"wgs": ["wg"]}}, False, False, "owner_left"),  # the owner no longer writes there
        ({"token": "t", "source": "operator"}, False, False, None),  # a copy of the operator's account: no release
        ({"token": "operator-copy", "use": {"wgs": ["wg"]}}, True, True, "shared"),  # a foreign copy never opens
    ],
)
def test_the_start_opens_the_owner_connection_only_where_released_and_never_a_foreign_copy(
    monkeypatch: pytest.MonkeyPatch, body: dict[str, Any], foreign: bool, writes: bool, expected: str | None
) -> None:
    """ADR-433 section 2 as amended by ADR-636 (KONZEPT E-71 point 1B): the start's read uses the owner's own connection
    through the one place of personal connections, only while the owner writes in the session's workgroup and released
    the connection to it."""
    opened: list[tuple[str, str]] = []
    asked: list[tuple[str, str, str]] = []

    @asynccontextmanager
    async def cached(_context: Any, owner: str, kind: str) -> AsyncIterator[dict[str, Any]]:
        opened.append((owner, kind))
        yield dict(body)

    async def owner_writes(_context: Any, org_id: str, wg_id: str, owner: str) -> bool:
        asked.append((org_id, wg_id, owner))
        return writes

    monkeypatch.setattr(cache, "opened", cached)
    monkeypatch.setattr(operator, "foreign_copy", lambda _context, _owner, token: foreign and bool(token))
    monkeypatch.setattr(acting, "_owner_writes_in", owner_writes)

    async def main() -> dict[str, Any]:
        async with acting.opened_for_start(SimpleNamespace(), "owner", *SCOPE) as found:
            return found

    if expected is None:
        assert asyncio.run(main()) == body
    else:
        with pytest.raises(CredentialUnavailable) as refused:
            asyncio.run(main())
        assert refused.value.reason == expected
    assert opened == [("owner", "github")]
    assert asked == ([] if foreign or body.get("source") == "operator" else [("org", "wg", "owner")])


@pytest.mark.parametrize(
    ("codes", "expected", "attempts"),
    [
        (["source_unreachable", "source_unreachable"], None, 3),  # a short outage: the third attempt reads the set
        (["source_unreachable"] * 3, "source_unreachable", 3),  # a lasting one fails after the last attempt
        (["source_unreachable", "source_not_found"], "source_not_found", 2),  # a lasting cause fails at once
        (["manifest_invalid"], "manifest_invalid", 1),
    ],
)
def test_only_an_unreachable_source_is_tried_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, codes: list[str], expected: str | None, attempts: int
) -> None:
    """Review 1 of #433: a GitHub outage is no admin's mistake, so the start tries again after `RETRY_DELAYS_S`."""
    hub = Hub()
    serve(monkeypatch, hub)
    calls: list[float] = []
    waits: list[float] = []
    real = fetch._attempt

    async def attempt(
        context: Any, owner: str, source: Source, timeout: float, note: fetch.Note, *, scope: tuple[str, str]
    ) -> SkillSet:
        calls.append(timeout)
        if len(calls) <= len(codes):
            raise fetch.Failed(codes[len(calls) - 1], None)
        return await real(context, owner, source, timeout, note, scope=scope)

    async def sleep(seconds: float) -> None:
        waits.append(seconds)

    monkeypatch.setattr(fetch, "_attempt", attempt)
    monkeypatch.setattr(asyncio, "sleep", sleep)

    async def main() -> SkillSet:
        return await fetch.load(context(tmp_path), "owner", SOURCE, scope=SCOPE)

    if expected is None:
        assert asyncio.run(main()).sha == SHA
    else:
        with pytest.raises(fetch.Failed) as raised:
            asyncio.run(main())
        assert raised.value.code == expected
    assert len(calls) == attempts
    assert waits == list(fetch.RETRY_DELAYS_S[: attempts - 1])


def test_a_failing_load_ends_before_the_watchdog_ends_the_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 round 12 of #433: attempts that each run out their time, with the waits between them, end within
    `TOTAL_TIMEOUT_S`; with the catch-up that stays below the watchdog's bound of the states a start amends in, so the
    start fails `skills_unavailable` (chat, audit, admins told), never `stalled`."""
    from agent_hub.failover.watchdog import MAX_SECONDS  # noqa: PLC0415
    from agent_runner.skills import session_request  # noqa: PLC0415

    worst = session_request.CATCH_UP_S + fetch.TOTAL_TIMEOUT_S
    assert worst < min(MAX_SECONDS["vm_ready"], MAX_SECONDS["agent_starting"])
    now = [0.0]
    calls: list[float] = []

    async def attempt(
        _context: Any, _owner: str, _source: Source, timeout: float, _note: fetch.Note, *, scope: tuple[str, str]
    ) -> SkillSet:
        assert scope == SCOPE
        calls.append(timeout)
        now[0] += timeout  # every attempt runs out its time
        raise fetch.Failed("source_unreachable", SHA)

    async def sleep(seconds: float) -> None:
        now[0] += seconds

    monkeypatch.setattr(fetch, "_attempt", attempt)
    monkeypatch.setattr(asyncio, "sleep", sleep)

    async def main() -> SkillSet:
        return await fetch.load(context(tmp_path), "owner", SOURCE, scope=SCOPE, clock=lambda: now[0])

    with pytest.raises(fetch.Failed) as raised:
        asyncio.run(main())
    assert raised.value.code == "source_unreachable"
    first_wait = fetch.RETRY_DELAYS_S[0]
    assert calls == [fetch.LOAD_TIMEOUT_S, fetch.TOTAL_TIMEOUT_S - fetch.LOAD_TIMEOUT_S - first_wait]
    assert now[0] <= fetch.TOTAL_TIMEOUT_S


def test_kept_sets_beyond_the_bound_are_removed_least_recently_used_first(tmp_path: Path) -> None:
    for index, name in enumerate(("old.json", "mid.json", "new.json")):
        path = tmp_path / name
        path.write_text("x" * 10, encoding="utf-8")
        os.utime(path, (1000 + index, 1000 + index))
    assert fetch.trim(tmp_path, 25) == 1
    assert sorted(p.name for p in tmp_path.iterdir()) == ["mid.json", "new.json"]
    assert fetch.trim(tmp_path, 100) == 0
    assert fetch.read(tmp_path / "missing.json") is None
