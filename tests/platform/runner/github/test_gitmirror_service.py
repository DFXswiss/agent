"""U-RUN-github (ADR-4717): the reads of whole commits end to end - the runner's operations, the hub's own tickets and
signal (`agent_hub.gitmirror`) and the running Git mirror (`agent_gitmirror`) in front of a local bare repository, which
holds what the GitHub double holds. Whatever the mirror does, the checkout is the commit GitHub names."""

from __future__ import annotations

import asyncio
import contextlib
import shlex
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID

import httpx
import pytest

from agent_core.signing import HubSigner
from agent_doubles.github import gitpack
from agent_gitmirror.service import Service
from agent_hub.config import GitMirror, HubConfig
from agent_hub.gitmirror import grant, signal, ticket
from agent_runner.github import (
    gitmirror,
    gitmirror_facts,
    gitmirror_sessions,
    gitobj,
    gitwire,
    merge_base,
    objects,
)
from tests.platform.gitmirror import kit
from tests.platform.gitmirror.kit import Bench, Upstream, until

from ..operations.kit import ORG, TASK, WG
from .conftest import REPO, GitHub
from .mirror_kit import attempts, lines
from .run10_kit import R10, no_fetch, run10, world
from .test_bundle import clone, git, needs_git, sha
from .test_commit_base import made, on
from .test_gitmirror import files, store_of
from .test_merge_base import advance, files_of

pytestmark = needs_git

SIGNER = HubSigner.from_seed_hex("hub-test", kit.SIGNING_KEY.hex())
DEVICE = UUID("01a2cb43-0000-7000-8000-0000000000d1")
FORK = "other-user/hello-fork"
HIDDEN = "octo-org/hidden"
"""A repository of the test world the session's account does not reach."""
Ticket = dict[str, Any]


def publish(github: GitHub, upstream: Upstream) -> None:
    """Give the upstream the refs of `REPO` at the GitHub double, the heads of its pull requests included."""
    path = upstream.path(REPO)
    if not path.exists():
        path.mkdir(parents=True)
        kit.git("init", "--bare", "-q", "-b", "main", cwd=path)
    with github.double.world.lock:
        found = github.double.world.repo("octo-org", "hello")
        assert found is not None
        heads = {f"refs/pull/{number}/head": found.head_of(pull) for number, pull in found.pulls.items()}
        refs = {name: head for name, head in {**found.refs, **heads}.items() if head is not None}
        data = gitpack.pack(found.objects, list(dict.fromkeys(refs.values())))
    kit.git("unpack-objects", "-q", cwd=path, data=data)
    for name in kit.git("for-each-ref", "--format=%(refname)", cwd=path).splitlines():
        if name not in refs:
            upstream.ref(name, None, repo=REPO)
    for name, head in refs.items():
        upstream.ref(name, head, repo=REPO)


@contextlib.contextmanager
def mirrored(github: GitHub, tmp_path: Path) -> Iterator[Bench]:
    """The running service in step with its upstream, which holds what GitHub holds now."""
    upstream = Upstream(tmp_path / "upstream")
    publish(github, upstream)
    service = Service(kit.settings(tmp_path / "mirror", f"file://{upstream.root}", REPOS=REPO))
    service.start()
    try:
        until(lambda: service.store.ready(REPO), "the first fetch")
        yield Bench(service, upstream)
    finally:
        service.stop()


def origin(bench: Bench) -> str:
    return f"http://127.0.0.1:{bench.service.main.server_port}"


def ticket_of(
    bench: Bench, body: dict[str, Any], *, repo: str = REPO, age: float = 0, signer: HubSigner = SIGNER
) -> Ticket:
    """What the hub answers to the registration `body`, signed `age` seconds ago."""
    return grant.answer(
        GitMirror(origin(bench), frozenset({repo})),
        signer,
        grant.GitMirrorFacts(repo=repo),
        {"state": "accepted"},
        device=DEVICE,
        kind="platform",
        operation=body["operation_id"],
        now=datetime.fromtimestamp(time.time() - age, UTC),
    )


def hub(r: R10, bench: Bench, **options: Any) -> None:
    """A hub that answers each registration that names a repository the ticket of `ticket_of`."""

    def decide(body: dict[str, Any]) -> dict[str, Any] | None:
        if gitmirror_facts.DATA not in body:
            return None
        return {"state": "accepted", **ticket_of(bench, body, **options)}

    r.ok.hub.decider = decide
    r.ok.pipeline.env.desired = {"limits": {"api": gitmirror_facts.HUB_API, gitmirror_facts.DATA: True}}


def changed(github: GitHub, bench: Bench) -> None:
    """GitHub changed: the upstream follows, and the hub's own signal makes the mirror fetch it."""
    publish(github, bench.upstream)
    mirror = GitMirror(origin(bench), frozenset({REPO}))
    config = cast(HubConfig, SimpleNamespace(git_mirror=mirror, signer=lambda: SIGNER))
    before, sender = bench.synced("signal", REPO), signal.Sender()

    async def send() -> None:
        async with httpx.AsyncClient(trust_env=False) as client:
            await sender._send(client, config, REPO)

    with ThreadPoolExecutor(1) as thread:  # as the sender's own thread; the caller's runs an event loop already
        thread.submit(asyncio.run, send()).result()
    assert sender.lines()[2].endswith('{outcome="sent"} 1')
    until(lambda: bench.synced("signal", REPO) > before, "the fetch after the signal")


async def checkout(r: R10, sid: str, github: GitHub, commit: str, ref: str | None = None) -> tuple[str, str | None]:
    """Check out `ref` (default: `commit`), which must give exactly `commit`; its source and its fallback."""
    op = await r.run(sid, "github.checkout", {"repo": REPO, "ref": ref or commit})
    assert op.state == "succeeded", op.answer
    assert op.result is not None
    assert op.result["commit_sha"] == commit
    expected = {path: data for path, (mode, data) in files_of(github, commit).items() if mode != "120000"}
    found = {path: data for path, (_mode, data) in files(r, sid).items() if path != "link"}
    assert found == expected
    assert r.scratch() == []
    return op.result["source"], op.result.get("mirror_fallback")


def requests(bench: Bench, result: str) -> float:
    return bench.service.metrics.value("gitmirror_requests_total", repo=REPO, result=result)


def asked(bench: Bench) -> dict[tuple[str, tuple[tuple[str, str], ...]], float]:
    """Every series of the mirror's counters of fetch requests and of refused tickets, whatever its labels."""
    metrics = bench.service.metrics
    names = ("gitmirror_requests_total", "gitmirror_tickets_refused_total")
    with metrics._lock:
        return {key: value for key, value in metrics._values.items() if key[0] in names}


def test_all_three_operations_read_from_the_running_mirror(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    github = start_github(world=world())
    base, head = advance(github, "main", {"docs/new.md": "new\n"}), sha(github, "feature")

    async def body(r: R10) -> None:
        sid = await r.session()
        hub(r, bench)
        assert await checkout(r, sid, github, head, "feature") == ("mirror", None)
        with monkeypatch.context() as patch:
            patch.setattr(merge_base, "BLOB_READS_CHEAP", 0)
            patch.setattr(objects, "fetch", no_fetch)  # as if more were missing than one fetch of contents brings
            merged = await r.run(sid, "github.merge_base", {"repo": REPO, "number": 1})
        assert merged.result is not None, merged.answer
        assert (merged.result["source"], merged.result["conflicts"]) == ("mirror", [])
        assert files(r, sid)["docs/new.md"][1] == b"new\n"
        op = await r.run(sid, "github.bundle", {"repo": REPO, "ref": "feature", "base": "main"})
        assert op.result is not None, op.answer
        assert (op.result["source"], op.result["base_sha"]) == ("mirror", base)
        repo = clone(r, sid, tmp_path / "clone")
        assert (git(repo, "rev-parse", "HEAD"), git(repo, "status", "--porcelain")) == (head, "")
        git(repo, "fsck", "--strict", "--no-progress")
        assert attempts(r) == {(f"github.{name}", "hit"): 1 for name in ("checkout", "merge_base", "bundle")}
        until(lambda: requests(bench, "hit") == 3, "the counted answers")

    with mirrored(github, tmp_path) as bench:
        run10(store_dsn, github, tmp_path, body)


def test_a_commit_the_mirror_lacks_is_fetched_by_it_or_read_from_github(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    github = start_github(world=world())

    async def body(r: R10) -> None:
        sid = await r.session()
        hub(r, bench)
        late = advance(github, "main", {"docs/late.md": "late\n"})
        publish(github, bench.upstream)  # and no signal
        assert await checkout(r, sid, github, late, "main") == ("mirror", None)
        until(lambda: requests(bench, "fetched") == 1, "the counted answer")
        newest = advance(github, "main", {"docs/newest.md": "newest\n"})  # GitHub alone has it
        assert await checkout(r, sid, github, newest, "main") == ("github", "miss")
        assert attempts(r) == {("github.checkout", "hit"): 1, ("github.checkout", "miss"): 1}

    with mirrored(github, tmp_path) as bench:
        run10(store_dsn, github, tmp_path, body)


def test_a_mirror_that_is_down_or_slow_costs_no_checkout(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    github = start_github(world=world())
    main, go_on = sha(github, "main"), threading.Event()

    def held(*_args: Any) -> str:
        go_on.wait(kit.WAIT_SECONDS)
        return "hit"

    async def body(r: R10) -> None:
        sid = await r.session()
        hub(r, bench)
        with monkeypatch.context() as patch:
            patch.setattr(gitmirror, "FIRST_BYTE_S", 0.5)
            patch.setattr(bench.service.store, "ensure", held)
            try:
                assert await checkout(r, sid, github, main) == ("github", "slow")
            finally:
                go_on.set()
        bench.service.main.stop()
        assert await checkout(r, sid, github, main) == ("github", "unreachable")
        assert attempts(r) == {("github.checkout", "slow"): 1, ("github.checkout", "unreachable"): 1}
        assert [line.partition(" outcome=")[2].split()[0] for line in lines(r)] == ["slow", "unreachable"]

    with mirrored(github, tmp_path) as bench:
        run10(store_dsn, github, tmp_path, body)


def test_a_wrong_answer_of_the_mirror_is_never_the_checkout(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The real `git upload-pack` behind a program that spoils its answer: cut short, with and without a clean end of
    the connection, and a whole pack of another commit."""
    github = start_github(world=world())
    main, feature = sha(github, "main"), sha(github, "feature")
    spoilt: list[Callable[[str], str]] = [
        lambda real: f"{real} | head -c 300; exit 3",
        lambda real: f"{real} | head -c 300; exit 0",
        lambda real: f"sed s/{main}/{feature}/ | {real}",
    ]

    async def body(r: R10) -> None:
        sid = await r.session()
        hub(r, bench)
        real = f'{shlex.join(bench.service.git.command)} "$@"'
        monkeypatch.setattr(bench.service.store, "ensure", lambda *_args: "hit")
        for number, spoil in enumerate(spoilt):
            program = tmp_path / f"git-{number}"
            program.write_text(f"#!/bin/sh\n{spoil(real)}\n", "utf-8")
            program.chmod(0o755)
            monkeypatch.setattr(bench.service.git, "command", [str(program)])
            assert await checkout(r, sid, github, main) == ("github", "invalid"), number
            assert attempts(r) == {("github.checkout", "invalid"): number + 1}
            assert int(lines(r)[-1].partition(" bytes=")[2].split()[0]) > 0, number

    with mirrored(github, tmp_path) as bench:
        run10(store_dsn, github, tmp_path, body)


def test_the_checkout_follows_a_forced_update_and_a_deleted_branch(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    """The refs come from GitHub. A commit no ref reaches any more is still in the mirror under its SHA."""
    github = start_github(world=world())
    left = advance(github, "main", {"docs/left.md": "left\n"})
    feature, topic = sha(github, "feature"), sha(github, "topic")

    async def body(r: R10) -> None:
        sid = await r.session()
        hub(r, bench)
        assert await checkout(r, sid, github, left, "main") == ("mirror", None)
        assert await checkout(r, sid, github, topic, "topic") == ("mirror", None)
        with github.double.world.lock:
            found = github.double.world.repo("octo-org", "hello")
            assert found is not None
            found.refs["refs/heads/main"] = feature  # not a descendant of `left`
            del found.refs["refs/heads/topic"]
        # before the mirror follows: it still holds the old refs, and the checkout is GitHub's all the same
        stale = bench.refs(REPO)
        assert (stale["refs/heads/main"], stale["refs/heads/topic"]) == (left, topic)
        assert await checkout(r, sid, github, feature, "main") == ("mirror", None)
        early = await r.run(sid, "github.checkout", {"repo": REPO, "ref": "topic"})
        assert (early.state, early.error_code) == ("failed", "not_found")
        changed(github, bench)
        refs = bench.refs(REPO)
        assert (refs["refs/heads/main"], "refs/heads/topic" in refs) == (feature, False)
        assert await checkout(r, sid, github, feature, "main") == ("mirror", None)
        gone = await r.run(sid, "github.checkout", {"repo": REPO, "ref": "topic"})
        assert (gone.state, gone.error_code) == ("failed", "not_found")
        for commit in (left, topic):
            assert await checkout(r, sid, github, commit) == ("mirror", None)

    with mirrored(github, tmp_path) as bench:
        run10(store_dsn, github, tmp_path, body)


def test_the_head_of_a_pull_request_from_a_fork_comes_from_the_mirror(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    data = world()
    branch = {"name": "fix", "from": "main", "commits": [{"files": {"src/app.py": "x = 3\n"}}]}
    data["repositories"].append({"full_name": FORK, "fork_of": REPO, "branches": [branch]})
    github = start_github(world=data)
    head = sha(github, "fix", FORK)

    async def body(r: R10) -> None:
        sid = await r.session()
        hub(r, bench)
        with github.double.world.lock:
            target, fork = (github.double.world.repo(*name.split("/")) for name in (REPO, FORK))
            assert target is not None
            pull = github.double.world.add_pull(
                target, title="Fix", body=None, head="fix", base="main", draft=True, user="other-user"
            )
            pull.source = fork
        changed(github, bench)
        assert bench.refs(REPO)[f"refs/pull/{pull.number}/head"] == head
        assert await checkout(r, sid, github, head) == ("mirror", None)

    with mirrored(github, tmp_path) as bench:
        run10(store_dsn, github, tmp_path, body)


def test_without_a_valid_ticket_the_mirror_gives_nothing(store_dsn: str, start_github: Any, tmp_path: Path) -> None:
    github = start_github(world=world())
    main = sha(github, "main")
    assert store_of(github).kind(main) == "commit"
    refused: dict[str, dict[str, Any]] = {
        "ticket_expired": {"age": 400},
        "ticket_repo": {"repo": "octo-org/second"},
        "ticket_invalid": {"signer": HubSigner.from_seed_hex("another", "09" * 32)},
    }

    async def body(r: R10) -> None:
        sid = await r.session()
        assert await checkout(r, sid, github, main) == ("github", None)  # a hub without a mirror: none is asked
        assert attempts(r) == {}
        assert bench.fetch([main], repo=REPO, signed=None).error == "ticket_missing"
        for number, (code, options) in enumerate(refused.items(), 1):
            hub(r, bench, **options)
            assert await checkout(r, sid, github, main) == ("github", "refused"), code
            assert attempts(r) == {("github.checkout", "refused"): number}
            assert bench.service.metrics.value("gitmirror_tickets_refused_total", reason=code) == 1, code
        hub(r, bench)
        assert await checkout(r, sid, github, main) == ("mirror", None)
        assert main in kit.objects(bench.fetch([main], repo=REPO, filtered=gitwire.COMMITS_ONLY))

    with mirrored(github, tmp_path) as bench:
        run10(store_dsn, github, tmp_path, body)


def session_hub(r: R10, bench: Bench) -> None:
    """A hub that answers both tickets of ADR-4717 and ADR-5951, the second for the session the registration names."""

    def decide(body: dict[str, Any]) -> dict[str, Any] | None:
        if gitmirror_facts.SESSION_DATA not in body:
            return None
        holder = {"org": ORG, "wg": body["wg_id"], "task": body["task_id"], "session": body["session_id"]}
        signed = grant.session_answer(
            GitMirror(origin(bench), frozenset({REPO})),
            SIGNER,
            grant.GitMirrorFacts(**body[gitmirror_facts.SESSION_DATA]),
            {"state": "accepted"},
            holder=holder,
            device=DEVICE,
            kind="platform",
            operation=body["operation_id"],
            operation_type=body["type"],
            now=datetime.now(UTC),
        )
        read = ticket_of(bench, body) if gitmirror_facts.DATA in body else {}
        return {"state": "accepted", **read, **signed}

    r.ok.hub.decider = decide
    r.ok.pipeline.env.desired = {"limits": {"api": gitmirror_facts.SESSION_API, gitmirror_facts.DATA: True}}


def own(bench: Bench, r: R10, sid: str, shas: list[str]) -> Any:
    """A read of the session's own git data, as the hub's ticket for it allows."""
    holder = {"org": ORG, "wg": WG, "task": TASK, "session": sid}
    signed = ticket.session(
        SIGNER, ticket.SESSION_READ, REPO, holder=holder, device=str(DEVICE), operation=str(DEVICE), now=time.time()
    )
    named = {"Git-Protocol": "version=2", "Content-Type": "application/x-git-upload-pack-request"}
    body = gitwire.fetch_request(shas, depth=1)
    return bench.post(f"/{REPO}.git/session/git-upload-pack", body, signed, named)


def test_a_commit_is_readable_from_the_mirror_before_it_is_pushed(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Rule E-112 point 5: the commit of a session is in the mirror as soon as it is made, with every object it
    brought, for this session alone; the route of the mirrored repository never has it. A later checkout of it by the
    session comes from there."""
    github = start_github(world=world())

    async def body(r: R10) -> None:
        sid, other = await r.session(1), await r.session(2)
        session_hub(r, bench)
        root = await on(r, sid, "feature")
        (root / "docs").mkdir(exist_ok=True)
        (root / "docs/new.md").write_text("new\n", "utf-8")
        result = await made(r, sid, "feature")
        commit = result["commit_sha"]
        assert result["session_mirror"] == {"behind": 0}
        assert commit not in bench.refs(REPO).values()
        assert bench.fetch([commit], repo=REPO).error == "commit_missing"
        found = kit.objects(own(bench, r, sid, [commit]))
        assert found[commit][0] == "commit"
        assert ("blob", b"new\n") in found.values()
        assert gitobj.object_sha("commit", found[commit][1]) == commit
        assert own(bench, r, other, [commit]).error == "commit_missing"
        assert await checkout(r, sid, github, commit) == ("mirror", None)
        assert [line.endswith(" from=session") for line in lines(r)[-2:]] == [False, True]
        waiting = gitmirror_sessions.directory(r.tmp)
        assert [path for path in waiting.rglob("*") if path.is_file()] == []
        pushed = await r.run(sid, "github.push", {"repo": REPO, "branch": "feature", "commit_sha": commit})
        assert pushed.result is not None, pushed.answer
        assert pushed.result["session_mirror"] == {"behind": 0}

    with mirrored(github, tmp_path) as bench:
        run10(store_dsn, github, tmp_path, body)


def test_a_mirror_that_is_down_fails_no_commit_and_gets_it_with_the_push(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    github = start_github(world=world())

    async def body(r: R10) -> None:
        sid = await r.session()
        session_hub(r, bench)
        root = await on(r, sid, "feature")
        commits = []
        with monkeypatch.context() as patch:
            patch.setattr(bench.service.store, "ready", lambda _repo: False)
            for number in (1, 2):
                (root / "README.md").write_text(f"{number}\n", "utf-8")
                result = await made(r, sid, "feature", **({} if number == 1 else {"message": "Again."}))
                assert result["session_mirror"] == {"behind": number, "reason": "busy"}
                commits.append(result["commit_sha"])
                if number == 1:
                    first = await r.run(
                        sid, "github.push", {"repo": REPO, "branch": "feature", "commit_sha": commits[0]}
                    )
                    assert first.result is not None, first.answer
                    assert first.result["session_mirror"] == {"behind": 1, "reason": "busy"}
        assert own(bench, r, sid, commits[:1]).error == "commit_missing"
        pushed = await r.run(sid, "github.push", {"repo": REPO, "branch": "feature", "commit_sha": commits[1]})
        assert pushed.result is not None, pushed.answer
        assert pushed.result["session_mirror"] == {"behind": 0}
        assert set(commits) <= set(kit.objects(own(bench, r, sid, commits)))

    with mirrored(github, tmp_path) as bench:
        run10(store_dsn, github, tmp_path, body)


def test_a_denied_checkout_asks_the_mirror_for_nothing(store_dsn: str, start_github: Any, tmp_path: Path) -> None:
    """A review of #4717: the check before execution decides on the session's own access at GitHub, also while the hub
    offers a mirror. A checkout GitHub denies the session ends there: the mirror is not asked, nothing is imported."""
    github = start_github(world=world())
    main = sha(github, "main")

    async def body(r: R10) -> None:
        sid = await r.session()
        hub(r, bench, repo=HIDDEN)  # the hub would even sign a ticket for it
        denied = await r.run(sid, "github.checkout", {"repo": HIDDEN})
        assert (denied.state, denied.held_reason) == ("received", "github_access")
        assert r.guest.imports == []
        assert attempts(r) == {}
        assert asked(bench) == {}  # whatever label the mirror would count an uncovered repository under
        hub(r, bench)
        assert await checkout(r, sid, github, main) == ("mirror", None)  # the mirror was on offer all the time
        until(lambda: requests(bench, "hit") == 1, "the counted answer")
        assert asked(bench) == {("gitmirror_requests_total", (("repo", REPO), ("result", "hit"))): 1}

    with mirrored(github, tmp_path) as bench:
        run10(store_dsn, github, tmp_path, body, allowed=(REPO, HIDDEN))
