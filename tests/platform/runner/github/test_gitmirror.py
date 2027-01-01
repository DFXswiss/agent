"""U-RUN-github (ADR-4717): `github.checkout`, `github.bundle` and `github.merge_base` read whole commits from the Git
mirror when the hub answered a ticket, and from GitHub whatever goes wrong with it - with the same files, the source and
the reason in the result, every attempt counted and logged, and the GitHub token never sent to the mirror."""

from __future__ import annotations

import asyncio
import socket
import subprocess
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

from agent_doubles.github import gitpack
from agent_guest.schema import SchemaSet
from agent_runner import lifecycle
from agent_runner.github import bundle, gitmirror, gitmirror_facts, gitsend, gitwhole, gitwire, merge_base, objects
from agent_runner.sessions.env import SessionEnv

from ..sync.fakehub import CONTRACTS
from .conftest import REPO, TOKEN, GitHub
from .mirror_kit import TICKET, FakeMirror, Reply, attempts, fake_mirror, hub_grants, lines, refusal
from .run10_kit import R10, no_fetch, run10, world
from .test_bundle import clone, git, needs_git, sha
from .test_merge_base import advance

SCHEMAS = SchemaSet(CONTRACTS)
UPLOAD = f"POST /{REPO}.git/git-upload-pack"
Files = dict[str, tuple[int, bytes]]


def store_of(github: GitHub) -> Any:
    found = github.double.world.repo("octo-org", "hello")
    assert found is not None
    return found.objects


def files(r: R10, sid: str) -> Files:
    root = r.guest.work(sid) / "repos" / "octo-org" / "hello"
    return {
        str(path.relative_to(root)): (path.stat().st_mode, path.read_bytes())
        for path in root.rglob("*")
        if path.is_file()
    }


def closed_port() -> int:
    """A port of the loopback interface nothing listens at."""
    with socket.socket() as found:
        found.bind(("127.0.0.1", 0))
        return int(found.getsockname()[1])


def packed(store: Any, wants: list[str], change: Callable[[str, bytes], bytes | None]) -> Reply:
    """An answer with a valid pack of `wants` whose objects `change` replaces by kind and content; None leaves one
    out."""
    made = [(kind, change(kind, gitpack._payload(store, name, kind))) for name, kind in gitpack.reachable(store, wants)]
    return Reply(body=gitpack.answer(gitsend.pack([(kind, data) for kind, data in made if data is not None])))


# -- github.checkout --------------------------------------------------------------------------------------------------


def test_a_checkout_reads_the_commit_from_the_mirror_and_not_from_github(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    github = start_github(world=world())

    async def body(r: R10) -> None:
        sid = await r.session()
        plain = await r.run(sid, "github.checkout", {"repo": REPO})  # a hub that says nothing of a mirror
        assert plain.result is not None
        assert (plain.result["source"], "mirror_fallback" in plain.result) == ("github", False)
        assert gitmirror_facts.DATA not in r.ok.hub.requests[-1]
        expected = files(r, sid)
        hub_grants(r, mirror.url)
        uploads = [line.lower() for line in r.journal()].count(UPLOAD.lower())
        op = await r.run(sid, "github.checkout", {"repo": "Octo-Org/Hello"})
        assert op.state == "succeeded", op.answer
        assert op.result == {**plain.result, "repo": "Octo-Org/Hello", "source": "mirror"}
        assert SCHEMAS.errors("ops/github.checkout.result.json", op.result) == []
        assert files(r, sid) == expected
        assert r.ok.hub.requests[-1][gitmirror_facts.DATA] == {"repo": "Octo-Org/Hello"}
        # the ref alone, under the name as the session spelled it: refs are always resolved at GitHub
        assert [line.lower() for line in r.journal()].count(UPLOAD.lower()) == uploads + 1
        ((path, headers, asked),) = mirror.asked
        assert path == "/octo-org/hello.git/git-upload-pack"
        assert (headers["authorization"], headers["git-protocol"]) == (f"Bearer {TICKET}", "version=2")
        assert gitpack.parse_fetch(asked) == [op.result["commit_sha"]]
        assert TOKEN not in str(headers)
        assert TOKEN.encode() not in asked
        assert attempts(r) == {("github.checkout", "hit"): 1}
        (line,) = lines(r)
        assert line.startswith(
            f"runner.github mirror operation_id={op.id} type=github.checkout repo=Octo-Org/Hello outcome=hit ms="
        )
        assert int(line.rpartition(" bytes=")[2]) > 0
        assert r.scratch() == []

    with fake_mirror(store_of(github)) as mirror:
        run10(store_dsn, github, tmp_path, body)


def forged(kind: str, content: bytes) -> bytes:
    return b"other\n" if (kind, content) == ("blob", b"hello\nworld\n") else content


def without_blob(kind: str, content: bytes) -> bytes | None:
    return None if (kind, content) == ("blob", b"hello\nworld\n") else content


def test_whatever_the_mirror_does_wrong_the_checkout_is_the_one_from_github(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    github = start_github(world=world())
    store, main = store_of(github), sha(github, "main")
    parent = store.commit(main).parents[0]  # its history lacks `main`
    whole = FakeMirror.served
    monkeypatch.setattr(gitmirror, "FIRST_BYTE_S", 2.0)  # room for a busy machine: only the two slow cases wait for it
    monkeypatch.setattr(gitmirror, "IDLE_S", 2.0)

    def shortened(mirror: FakeMirror, body: bytes) -> Reply:
        return Reply(body=whole(mirror, body).body[:-200])

    def broken_off(mirror: FakeMirror, body: bytes) -> Reply:
        return Reply(body=whole(mirror, body).body[:100], declared=5000)

    def drained(mirror: FakeMirror, body: bytes) -> Reply:
        return Reply(body=whole(mirror, body).body[:100], declared=5000, cut=True)

    cases: dict[str, tuple[Callable[[FakeMirror, bytes], Reply], str]] = {
        "the commit is missing": (lambda _m, _b: refusal(404, "commit_missing"), "miss"),
        "the ticket is refused": (lambda _m, _b: refusal(401, "ticket_expired"), "refused"),
        "the repository is refused": (lambda _m, _b: refusal(403, "ticket_repo"), "refused"),
        "busy": (lambda _m, _b: refusal(503, "busy"), "busy"),
        "another error": (lambda _m, _b: refusal(500, "internal"), "invalid"),
        "a redirect": (lambda m, _b: Reply(307, headers={"Location": f"{m.url}/elsewhere"}), "invalid"),
        "an error in the protocol": (lambda _m, _b: Reply(body=gitpack.error("not our ref")), "invalid"),
        "a shortened pack": (shortened, "invalid"),
        "a connection that breaks off": (broken_off, "invalid"),
        "another commit": (lambda _m, _b: packed(store, [parent], lambda _k, data: data), "invalid"),
        "another content": (lambda _m, _b: packed(store, [main], forged), "invalid"),
        "a missing content": (lambda _m, _b: packed(store, [main], without_blob), "invalid"),
        "no answer in time": (lambda _m, _b: Reply(held=True), "slow"),
        "an answer that stops": (drained, "slow"),
    }

    async def body(r: R10) -> None:
        sid = await r.session()
        plain = await r.run(sid, "github.checkout", {"repo": REPO})
        assert plain.result is not None
        expected, counted = files(r, sid), dict[str, int]()
        for name, (reply, outcome) in cases.items():
            hub_grants(r, mirror.url)
            mirror.asked.clear()
            mirror.reply = lambda asked, reply=reply: reply(mirror, asked)  # type: ignore[misc]
            uploads = r.journal().count(UPLOAD)
            op = await r.run(sid, "github.checkout", {"repo": REPO})
            assert op.state == "succeeded", (name, op.answer)
            assert op.result == {**plain.result, "source": "github", "mirror_fallback": outcome}, name
            assert SCHEMAS.errors("ops/github.checkout.result.json", op.result) == [], name
            assert files(r, sid) == expected, name
            assert (len(mirror.asked), r.journal().count(UPLOAD)) == (1, uploads + 2), name  # the ref and the commit
            counted[outcome] = counted.get(outcome, 0) + 1
            assert attempts(r) == {("github.checkout", key): count for key, count in counted.items()}, name
            assert f" outcome={outcome} " in lines(r)[-1], name
            assert r.scratch() == [], name
        hub_grants(r, f"http://127.0.0.1:{closed_port()}")
        op = await r.run(sid, "github.checkout", {"repo": REPO})
        assert op.result == {**plain.result, "source": "github", "mirror_fallback": "unreachable"}
        assert files(r, sid) == expected
        assert lines(r)[-1].endswith(" bytes=0 cause=ConnectError")

    with fake_mirror(store) as mirror:
        run10(store_dsn, github, tmp_path, body)


# -- github.bundle ----------------------------------------------------------------------------------------------------


@needs_git
def test_a_bundle_of_the_mirror_is_the_repository_once_every_object_is_verified(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    github = start_github(world=world())
    head, base = sha(github, "feature"), sha(github, "main")

    async def body(r: R10) -> None:
        sid = await r.session()
        hub_grants(r, mirror.url)
        op = await r.run(sid, "github.bundle", {"repo": REPO, "ref": "feature", "base": "main"})
        assert op.state == "succeeded", op.answer
        assert op.result is not None
        assert SCHEMAS.errors("ops/github.bundle.result.json", op.result) == []
        assert (op.result["source"], op.result["head_sha"], op.result["base_sha"]) == ("mirror", head, base)
        assert r.journal().count(UPLOAD) == 2  # the two refs
        assert attempts(r) == {("github.bundle", "hit"): 1}
        repo = clone(r, sid, tmp_path / "clone")
        assert (git(repo, "rev-parse", "HEAD"), git(repo, "status", "--porcelain")) == (head, "")
        git(repo, "fsck", "--strict", "--no-progress")
        assert r.scratch() == []

    with fake_mirror(store_of(github)) as mirror:
        run10(store_dsn, github, tmp_path, body)


@needs_git
def test_a_bundle_the_mirror_does_not_give_whole_comes_from_github(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    github = start_github(world=world())
    store, head, base = store_of(github), sha(github, "feature"), sha(github, "main")
    cases = {
        "a missing content": (lambda _b: packed(store, [head, base], without_blob), "invalid"),
        "a missing head": (lambda _b: packed(store, [base], lambda _k, data: data), "invalid"),
        "a commit without its parents": (
            lambda _b: Reply(body=gitpack.answer(gitpack.pack(store, [head, base], gitpack.Limits(depth=1)))),
            "invalid",
        ),
        "the commit is missing": (lambda _b: refusal(404, "commit_missing"), "miss"),
    }

    async def body(r: R10) -> None:
        sid = await r.session()
        params = {"repo": REPO, "ref": "feature", "base": "main"}
        hub_grants(r, mirror.url)
        for number, (name, (reply, outcome)) in enumerate(cases.items()):
            mirror.reply = reply
            op = await r.run(sid, "github.bundle", params)
            assert op.state == "succeeded", (name, op.answer)
            assert op.result is not None
            assert (op.result["source"], op.result["mirror_fallback"]) == ("github", outcome), name
            assert SCHEMAS.errors("ops/github.bundle.result.json", op.result) == [], name
            repo = clone(r, sid, tmp_path / f"clone-{number}")
            assert git(repo, "rev-parse", "HEAD") == head, name
            assert git(repo, "rev-parse", "--verify", f"{base}^{{commit}}") == base, name
            assert r.scratch() == [], name
        mirror.reply = mirror.served

        def late(_path: Path, _wants: list[str]) -> None:
            raise TimeoutError

        monkeypatch.setattr(gitwhole, "check_apart", late)
        op = await r.run(sid, "github.bundle", params)
        assert op.result is not None
        assert (op.state, op.result["mirror_fallback"]) == ("succeeded", "slow")
        assert lines(r)[-1].endswith(" cause=verification")

    with fake_mirror(store) as mirror:
        run10(store_dsn, github, tmp_path, body)


def test_a_bundle_beyond_the_checks_at_once_comes_from_github(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With every place for a check taken the bundle waits for none; with one free again it is the mirror's."""
    github = start_github(world=world())
    slots = threading.BoundedSemaphore(gitwhole.CHECKS)
    monkeypatch.setattr(gitwhole, "_slots", slots)

    async def body(r: R10) -> None:
        sid = await r.session()
        params = {"repo": REPO, "ref": "feature", "base": "main"}
        hub_grants(r, mirror.url)
        for _ in range(gitwhole.CHECKS):
            assert slots.acquire(blocking=False)
        op = await r.run(sid, "github.bundle", params)
        assert op.state == "succeeded", op.answer
        assert op.result is not None
        assert (op.result["source"], op.result["mirror_fallback"]) == ("github", "busy")
        assert SCHEMAS.errors("ops/github.bundle.result.json", op.result) == []
        assert attempts(r) == {("github.bundle", "busy"): 1}
        assert lines(r)[-1].endswith(" cause=verification")
        assert r.scratch() == []
        slots.release()
        op = await r.run(sid, "github.bundle", params)
        assert op.result is not None
        assert op.result["source"] == "mirror"
        assert slots.acquire(blocking=False)  # the check gave its place back

    with fake_mirror(store_of(github)) as mirror:
        run10(store_dsn, github, tmp_path, body)


# -- github.merge_base ------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("case", ["whole", "the commit is missing", "another commit", "a missing content"])
def test_a_merge_reads_its_whole_commits_from_the_mirror(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    github = start_github(world=world())
    store, former = store_of(github), sha(github, "main")  # the history of `former` lacks `base`
    base = advance(github, "main", {"docs/new.md": "new\n", "docs/other.md": "other\n"})
    monkeypatch.setattr(merge_base, "BLOB_READS_CHEAP", 0)
    monkeypatch.setattr(objects, "fetch", no_fetch)  # as if more were missing than one fetch of contents brings
    wrong: dict[str, tuple[Callable[[bytes], Reply], str]] = {
        "the commit is missing": (lambda _b: refusal(404, "commit_missing"), "miss"),
        "another commit": (lambda _b: packed(store, [former], lambda _k, data: data), "invalid"),
        "a missing content": (
            lambda _b: packed(store, [base], lambda _k, data: None if data == b"new\n" else data),
            "invalid",
        ),
    }

    async def body(r: R10) -> None:
        sid = await r.session()
        assert (await r.run(sid, "github.checkout", {"repo": REPO, "ref": "feature"})).state == "succeeded"
        hub_grants(r, mirror.url)
        outcome = "hit"
        if case in wrong:
            mirror.reply, outcome = wrong[case]
        op = await r.run(sid, "github.merge_base", {"repo": REPO, "number": 1})
        assert op.state == "succeeded", op.answer
        assert op.result is not None
        assert SCHEMAS.errors("ops/github.merge_base.result.json", op.result) == []
        assert op.result["conflicts"] == []
        expected = {"source": "github", "mirror_fallback": outcome} if case in wrong else {"source": "mirror"}
        assert {key: op.result[key] for key in ("source", "mirror_fallback") if key in op.result} == expected
        assert [gitpack.parse_fetch(asked) for _path, _headers, asked in mirror.asked] == [[base]]
        assert files(r, sid)["docs/new.md"][1] == b"new\n"
        assert attempts(r) == {("github.merge_base", outcome): 1}
        assert r.scratch() == []

    with fake_mirror(store) as mirror:
        run10(store_dsn, github, tmp_path, body)


def test_a_merge_that_reads_no_whole_commit_names_no_source(store_dsn: str, start_github: Any, tmp_path: Path) -> None:
    github = start_github(world=world())
    advance(github, "main", {"docs/new.md": "new\n"})

    async def body(r: R10) -> None:
        sid = await r.session()
        assert (await r.run(sid, "github.checkout", {"repo": REPO, "ref": "feature"})).state == "succeeded"
        hub_grants(r, mirror.url)
        op = await r.run(sid, "github.merge_base", {"repo": REPO, "number": 1})
        assert op.state == "succeeded", op.answer
        assert op.result is not None
        assert "source" not in op.result
        assert (mirror.asked, attempts(r)) == ([], {})

    with fake_mirror(store_of(github)) as mirror:
        run10(store_dsn, github, tmp_path, body)


# -- every operation in the daemon's own context ----------------------------------------------------------------------


def daemon_context(r: R10) -> None:
    """Puts the daemon's own context class in place of the rig's stand-in, with everything the rig keeps on it."""
    held = r.ok.env.context
    real = lifecycle.DaemonContext(held.config, held.identity, held.host, held.dsn, held.pool, held.log)
    vars(real).update(vars(held))
    r.ok.env.context = r.ok.pipeline.env.context = real


@pytest.mark.parametrize("configured", [False, True])
def test_every_operation_runs_in_the_context_of_the_daemon(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, configured: bool
) -> None:
    """The three operations from the session's request to their result, over the real classes of the daemon's context
    and of the session environment: what `gitmirror.reads` takes from them exists, with a mirror and without one."""
    github = start_github(world=world())
    advance(github, "main", {"docs/new.md": "new\n", "docs/other.md": "other\n"})
    monkeypatch.setattr(merge_base, "BLOB_READS_CHEAP", 0)
    monkeypatch.setattr(objects, "fetch", no_fetch)
    requests: list[tuple[str, dict[str, Any]]] = [
        ("github.checkout", {"repo": REPO, "ref": "feature"}),
        ("github.bundle", {"repo": REPO, "ref": "feature", "base": "main"}),
        ("github.merge_base", {"repo": REPO, "number": 1}),
    ]

    async def body(r: R10) -> None:
        daemon_context(r)
        assert isinstance(r.ok.pipeline.env, SessionEnv)
        sid = await r.session()
        if configured:
            hub_grants(r, mirror.url)
        for op_type, params in requests:
            op = await r.run(sid, op_type, params)
            assert op.state == "succeeded", (op_type, op.answer)
            assert op.result is not None
            assert op.result["source"] == ("mirror" if configured else "github"), op_type
            assert "mirror_fallback" not in op.result, op_type
        assert attempts(r) == ({(op_type, "hit"): 1 for op_type, _params in requests} if configured else {})
        assert len(mirror.asked) == (len(requests) if configured else 0)

    with fake_mirror(store_of(github)) as mirror:
        run10(store_dsn, github, tmp_path, body)


# -- one operation's reads --------------------------------------------------------------------------------------------


class Kept:
    """The log lines and counts of `Reads` outside an operation."""

    def __init__(self, url: str, *, secure: bool = False) -> None:
        self.lines: list[str] = []
        self.counts: list[str] = []
        self.reads = gitmirror.Reads(
            "op",
            "github.checkout",
            self.lines.append,
            lambda _label, outcome: self.counts.append(outcome),
            {"url": url, "ticket": TICKET},
            secure=secure,
        )

    def read(self, tmp_path: Path, *, limit: int = 1 << 20) -> str | None:
        path = tmp_path / "answer"
        found = asyncio.run(self.reads.read("o/r", b"body", path, path.read_text, limit=limit))
        assert not path.exists()
        return found


def test_after_one_failure_an_operation_asks_the_mirror_no_more(tmp_path: Path) -> None:
    with fake_mirror(None) as mirror:
        mirror.reply = lambda _body: Reply(body=b"first")
        kept = Kept(mirror.url)
        assert kept.reads.result() == {}
        assert kept.read(tmp_path) == "first"
        assert kept.reads.result() == {"source": "mirror"}
        mirror.reply = lambda _body: refusal(503, "busy")
        assert kept.read(tmp_path) is None
        assert kept.read(tmp_path) is None
        assert kept.reads.result() == {"source": "github", "mirror_fallback": "busy"}
        assert (kept.counts, len(mirror.asked)) == (["hit", "busy"], 2)


def test_a_device_reached_with_tls_asks_no_mirror_without_it(tmp_path: Path) -> None:
    with fake_mirror(None) as mirror:
        kept = Kept(mirror.url, secure=True)
        assert kept.read(tmp_path) is None
        assert kept.reads.result() == {"source": "github", "mirror_fallback": "invalid"}
        before, _, after = kept.lines[0].partition(" ms=")  # the time is measured: any number of milliseconds
        assert before.endswith(" outcome=invalid")
        assert after.partition(" ")[0].isdigit()
        assert after.partition(" ")[2] == "bytes=0 cause=no_tls"
        assert mirror.asked == []


def test_an_answer_beyond_the_limit_or_one_the_caller_does_not_take_is_invalid(tmp_path: Path) -> None:
    with fake_mirror(None) as mirror:
        mirror.reply = lambda _body: Reply(body=bytes(100))
        large = Kept(mirror.url)
        assert large.read(tmp_path, limit=99) is None
        assert large.lines[0].endswith(" bytes=100 cause=TooLarge")
        mirror.reply = lambda _body: Reply(body=b"\xff")
        odd = Kept(mirror.url)
        assert odd.read(tmp_path) is None
        assert odd.lines[0].endswith(" bytes=1 cause=UnicodeDecodeError")
        assert (large.counts, odd.counts) == (["invalid"], ["invalid"])


def test_a_mirror_that_drips_is_slow_in_the_end(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gitmirror, "TOTAL_S", 0.2)
    with fake_mirror(None) as mirror:
        mirror.reply = lambda _body: Reply(body=b"x", declared=2, cut=True)
        kept = Kept(mirror.url)
        assert kept.read(tmp_path) is None
        assert (kept.counts, kept.reads.failed) == (["slow"], "slow")


@pytest.mark.parametrize(
    ("raised", "outcome"),
    [
        (httpx.ConnectTimeout("x"), "unreachable"),
        (httpx.ConnectError("x"), "unreachable"),
        (httpx.ReadTimeout("x"), "slow"),
        (httpx.RemoteProtocolError("x"), "invalid"),
    ],
)
def test_every_error_of_the_request_has_one_outcome(raised: Exception, outcome: str) -> None:
    def answer(_request: httpx.Request) -> httpx.Response:
        raise raised

    async def write(_chunk: bytes) -> None:
        raise AssertionError("nothing to write")

    with pytest.raises(gitmirror.MirrorFailed) as failed:
        asyncio.run(
            gitmirror.fetch("https://mirror.example", TICKET, "O/R", b"", write, transport=httpx.MockTransport(answer))
        )
    assert (failed.value.outcome, failed.value.cause) == (outcome, type(raised).__name__)
    assert outcome in gitmirror.FAILURES


# -- the whole pack ---------------------------------------------------------------------------------------------------


@needs_git
def test_the_bundle_of_the_mirror_is_verified_in_a_process_of_its_own(tmp_path: Path) -> None:
    """Against the real `git`: a history with deltas and a submodule passes; a commit it does not hold does not."""

    def run(*args: str, data: bytes | None = None) -> bytes:
        return subprocess.run(["git", "-C", str(tmp_path), *args], input=data, check=True, capture_output=True).stdout

    run("init", "-q", "-b", "main")
    commits = []
    for index in range(3):
        (tmp_path / "large.txt").write_text("".join(f"line {number * (index + 1)}\n" for number in range(2000)))
        run("add", "large.txt")
        run("update-index", "--add", "--cacheinfo", f"160000,{'a' * 40},vendor")
        run("-c", "user.name=A", "-c", "user.email=a@example.com", "commit", "-q", "-m", str(index))
        commits.append(run("rev-parse", "HEAD").decode().strip())
    history = run("pack-objects", "--revs", "--stdout", "--delta-base-offset", data=b"main\n")
    held = tmp_path / "history.pack"
    held.write_bytes(history)
    gitwhole.check_apart(held, commits)
    with pytest.raises(gitwire.WireInvalid, match="lacks an object"):
        gitwhole.check_apart(held, ["b" * 40])
    target, answer = tmp_path / "import.tar", tmp_path / "answer"
    answer.write_bytes(gitpack.answer(history))
    number, size = bundle.build_checked(answer, commits[-1:], bundle.refs(commits[-1], None), target)
    assert number == int.from_bytes(history[8:12], "big")
    assert size > len(history)
    assert not answer.exists()
    assert not answer.with_suffix(".pack").exists()
