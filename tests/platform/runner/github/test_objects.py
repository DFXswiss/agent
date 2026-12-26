"""U-RUN-github: a Git object is asked for at most once (`agent_runner.github.objects`, ADR-370 addendum of
2026-12-26, rows R-079, R-081 and R-104 of the request inventory): the counted requests of merges and bundles over
commits the daemon knows, the fetch of blobs with its fallback, and the pack reader against packs of the real `git`."""

from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
import zlib
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import httpx
import pytest

from agent_doubles.github import gitpack
from agent_doubles.github.objects import SHA256, ObjectStore
from agent_runner.github import client as github_client
from agent_runner.github import gitobj, gitwire, hubpull, merge_base, objects, pulls, push
from agent_runner.github.client import GitHubClient, RateGate
from agent_runner.operations.extensions import OperationContext

from .conftest import REPO, TOKEN
from .run10_kit import R10, run10
from .test_merge_base import APP, advance, root_of, world

A, B = "a" * 40, "b" * 40
LIMIT = 1 << 20


def client(handle: Any) -> GitHubClient:
    async def no_sleep(_seconds: float) -> None:
        return None

    return GitHubClient(
        api_url="https://api.github.example",
        web_url="https://github.example",
        token=TOKEN,
        wall=lambda: 0.0,
        sleep=no_sleep,
        gate=RateGate(),
        transport=httpx.MockTransport(handle),
    )


def counted(r: R10, kind: str) -> dict[str, int]:
    """The requests of `kind` GitHub counted against the REST quota, by endpoint (a Git fetch is not one of them)."""
    calls = github_client.settings_for(r.ok.env.context).meter.calls
    return {
        endpoint: number
        for (caller, endpoint, outcome), number in calls.items()
        if caller == kind and outcome == "counted" and endpoint != "POST git-upload-pack"
    }


# -- the operations --------------------------------------------------------------------------------------------------


def test_a_second_merge_base_over_the_same_commits_costs_no_counted_request(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    github = start_github(world=world())
    advance(github, "main", {"docs/new.md": "new\n", APP: "x = 3\n"})
    repository: Any = github.double.world.repo("octo-org", "hello")
    # GitHub computes `mergeable` after the first read, and the answer that then has it is another one (a counted 200):
    # the pull request here is one GitHub has computed already, so every later read of it is an uncounted 304
    repository.read_mergeability(repository.pulls[1])

    async def body(r: R10) -> None:
        sid = await r.session()
        assert (await r.run(sid, "github.checkout", {"repo": REPO, "ref": "feature"})).state == "succeeded"
        first = await r.run(sid, "github.merge_base", {"repo": REPO, "number": 1})
        assert first.state == "succeeded", first.answer
        before = counted(r, "github.merge_base")
        assert not [endpoint for endpoint in before if "blobs" in endpoint]
        start = len(r.journal())
        second = await r.run(sid, "github.merge_base", {"repo": REPO, "number": 1})
        assert second.state == "succeeded", second.answer
        assert second.result == first.result
        assert counted(r, "github.merge_base") == before
        assert not [line for line in r.journal()[start:] if "/git/trees/" in line or "/compare/" in line]
        # the merge needs the base's `docs/new.md` and `src/app.py`: kept since the first one, in another session too
        other = await r.session()
        start = len(r.journal())
        third = await r.run(other, "github.merge_base", {"repo": REPO, "number": 1})
        assert third.state == "succeeded", third.answer
        assert not [line for line in r.journal()[start:] if "/tarball/" in line or "/git/blobs/" in line]
        assert counted(r, "github.merge_base") == before

    run10(store_dsn, github, tmp_path, body)


def test_one_file_changed_on_both_sides_brings_at_most_one_blob_per_side(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    github = start_github(world=world())
    advance(github, "main", {APP: "x = 3\n"})
    asked: list[list[str]] = []
    real = gitwire.fetch_request

    def request(wants: Any, **how: Any) -> bytes:
        if not how.get("filtered"):  # the commits and the trees come without blobs
            asked.append(list(wants))
        return real(wants, **how)

    monkeypatch.setattr(gitwire, "fetch_request", request)

    async def body(r: R10) -> None:
        sid = await r.session()
        assert (await r.run(sid, "github.checkout", {"repo": REPO, "ref": "feature"})).state == "succeeded"
        op = await r.run(sid, "github.merge_base", {"repo": REPO, "number": 1})
        assert op.state == "succeeded", op.answer
        # the head's version is in the workspace: only the base's and the common ancestor's are fetched
        base, ancestor = gitobj.blob_sha(b"x = 3\n"), gitobj.blob_sha(b"x = 1\n")
        assert asked == [sorted([base, ancestor])]
        assert not [line for line in r.journal() if "/git/blobs/" in line]
        assert "<<<<<<<" in (root_of(r, sid) / APP).read_text()

    run10(store_dsn, github, tmp_path, body)


def test_without_the_fetch_a_merge_reads_each_blob_over_rest(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    github = start_github(world=world())
    advance(github, "main", {APP: "x = 3\n"})

    async def refused(*args: Any) -> int:
        raise gitwire.FetchRefused("not our ref")

    monkeypatch.setattr(GitHubClient, "upload_pack", refused)

    async def body(r: R10) -> None:
        sid = await r.session()
        assert (await r.run(sid, "github.checkout", {"repo": REPO, "ref": "feature"})).state == "succeeded"
        op = await r.run(sid, "github.merge_base", {"repo": REPO, "number": 1})
        assert op.state == "succeeded", op.answer
        assert len([line for line in r.journal() if "/git/blobs/" in line]) == 2
        assert any("source=blobs" in line for line in r.ok.lines)

    run10(store_dsn, github, tmp_path, body)


def test_a_bundle_of_a_commit_github_named_resolves_nothing(store_dsn: str, start_github: Any, tmp_path: Path) -> None:
    github = start_github(world=world())

    async def body(r: R10) -> None:
        sid = await r.session()
        read = await r.run(sid, "github.get_pull_request", {"repo": REPO, "number": 1})
        assert read.result is not None, read.answer
        head = read.result["head"]["sha"]
        start = len(r.journal())
        op = await r.run(sid, "github.bundle", {"repo": REPO, "ref": head})
        assert op.state == "succeeded", op.answer
        assert op.result is not None
        assert op.result["head_sha"] == head
        assert not [line for line in r.journal()[start:] if "/commits/" in line]
        start = len(r.journal())
        gone = await r.run(sid, "github.bundle", {"repo": REPO, "ref": A})  # never named: GitHub is asked
        assert (gone.state, gone.error_code) == ("failed", "not_found")
        assert [line for line in r.journal()[start:] if "/commits/" in line]

    run10(store_dsn, github, tmp_path, body)


# -- commits ---------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("path", "data", "found"),
    [
        ("pulls/7", {"head": {"sha": A}, "base": {"sha": B}}, [A, B]),
        ("pulls", [{"head": {"sha": A}, "base": None}, "x"], [A]),
        ("git/ref/heads/main", {"object": {"type": "commit", "sha": A}}, [A]),
        ("git/refs/heads/a/b", {"object": {"type": "commit", "sha": A}}, [A]),
        ("git/refs", {"object": {"type": "tag", "sha": A}}, []),
        ("git/refs", {"object": None}, []),
        ("git/commits", {"sha": A}, [A]),
        (f"git/commits/{A}", {"sha": A}, [A]),
        ("commits/feature/x", {"sha": A}, [A]),
        ("commits/main", {"sha": A[:7]}, []),
        (f"commits/{A}/pulls", [{"head": {"sha": A}}], []),
        (
            "compare/a...b",
            {"base_commit": {"sha": A}, "merge_base_commit": {"sha": B}, "commits": [{"sha": B}]},
            [A, B, B],
        ),
        ("compare/a...b", {"commits": None}, []),
        ("commits/main", None, []),
        ("git/trees/x", {"sha": A}, []),
    ],
)
def test_the_commits_an_answer_names(path: str, data: object, found: list[str]) -> None:
    named = objects.commits_named(f"/repos/o/r/{path}", data)
    assert named == (("", []) if path == "git/trees/x" else ("o/r", found))


def test_a_commit_is_resolved_once() -> None:
    asked: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        if not request.url.path.endswith("/git-upload-pack"):
            asked.append(request.url.path)
        return httpx.Response(200, json={"sha": A})

    async def main() -> None:
        async with client(handle) as github:
            assert await objects.commit_sha(github, "o/r", "main") == A
            assert await objects.commit_sha(github, "O/R", A) == A
            assert asked == ["/repos/o/r/commits/main"]
            assert await objects.commit_sha(github, "o/other", A) == A  # another repository: asked
            assert len(asked) == 2
            github.saw_commit("o/r", B)
            github.saw_commit("o/r", None)
            github.saw_commit("o/r", "main")
            assert [github.knows_commit("o/r", ref) for ref in (B, "main")] == [True, False]

    asyncio.run(main())


def test_the_head_of_the_hub_s_brief_answer_is_known(monkeypatch: pytest.MonkeyPatch) -> None:
    async def brief(*args: Any) -> dict[str, Any]:
        return {"head": {"ref": "x", "sha": A}, "base": {"ref": "main", "sha": B}}

    monkeypatch.setattr(hubpull, "brief", brief)
    monkeypatch.setattr(pulls, "review2_of", lambda *args: {})
    ctx = cast(OperationContext, SimpleNamespace(session=SimpleNamespace(task_id=None)))

    async def main() -> bool:
        async with client(lambda _request: httpx.Response(500)) as github:
            await pulls._brief_read(ctx, github, "o/r", 1)
            return github.knows_commit("o/r", A)

    assert asyncio.run(main())


# -- the fetch -------------------------------------------------------------------------------------------------------


def answer_of(contents: list[bytes], object_format: str = gitobj.SHA1) -> tuple[bytes, list[str]]:
    store = ObjectStore(object_format)
    shas = [store.put_blob(content) for content in contents]
    return gitpack.answer(gitpack.pack(store, shas)), shas


@pytest.mark.parametrize("object_format", [gitobj.SHA1, SHA256])
def test_the_missing_blobs_come_with_one_fetch_and_are_kept(object_format: str) -> None:
    raw, shas = answer_of([b"one\n", b"two\n" * 2000], object_format)
    paths: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        paths.append(request.url.path)
        return httpx.Response(200, content=raw)

    async def main() -> None:
        async with client(handle) as github:
            assert await objects.fetch(github, "o/r", shas) == 2
            assert await objects.fetch(github, "o/r", shas) == 0
            assert await objects.fetch(github, "o/r", []) == 0
            assert await objects.fetch(github, "o/r", [A, "b" * 64]) == 0  # no request names two formats
            assert await merge_base.blob(github, "o/r", shas[0]) == b"one\n"
            assert await merge_base.blob(github, "o/r", shas[1]) == b"two\n" * 2000

    asyncio.run(main())
    assert paths == ["/o/r.git/git-upload-pack"]


def test_a_content_nobody_asked_for_is_not_kept() -> None:
    raw, _shas = answer_of([b"other\n"])

    async def main() -> None:
        async with client(lambda _request: httpx.Response(200, content=raw)) as github:
            assert await objects.fetch(github, "o/r", [A]) == 0
            assert not github.holds(objects.blob_path("o/r", A), {})

    asyncio.run(main())


@pytest.mark.parametrize(
    "answer",
    [
        httpx.Response(404, json={"message": "Not Found"}),
        httpx.Response(200, content=gitpack.error("upload-pack: not our ref")),
        httpx.Response(200, content=b"no pkt-line"),
        httpx.Response(200, content=answer_of([b"x" * 200])[0]),
    ],
    ids=["http", "refused", "invalid", "too large"],
)
def test_a_fetch_that_fails_brings_none(answer: httpx.Response, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(objects, "PACK_LIMIT", 20)

    async def main() -> int:
        async with client(lambda _request: answer) as github:
            return await objects.fetch(github, "o/r", [A])

    assert asyncio.run(main()) == 0


def test_a_pack_whose_objects_do_not_unpack_brings_none(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(objects, "CONTENT_LIMIT", 20)
    raw, _shas = answer_of([b"x" * 200])

    async def main() -> int:
        async with client(lambda _request: httpx.Response(200, content=raw)) as github:
            return await objects.fetch(github, "o/r", [A])

    assert asyncio.run(main()) == 0


# -- the pack reader -------------------------------------------------------------------------------------------------


def entry(kind: int, data: bytes, *, size: int | None = None, base: bytes = b"") -> bytes:
    """One entry of a pack: its type and size, the reference of a delta to its base, the compressed data."""
    left = len(data) if size is None else size
    head = bytearray([(kind << 4) | (left & 15)])
    left >>= 4
    while left:
        head[-1] |= 0x80
        head.append(left & 0x7F)
        left >>= 7
    return bytes(head) + base + zlib.compress(data)


def pack_of(*entries: bytes, number: int | None = None) -> bytes:
    count = len(entries) if number is None else number
    return b"PACK" + (2).to_bytes(4, "big") + count.to_bytes(4, "big") + b"".join(entries) + b"t" * 20


def delta(source: int, target: int, *steps: bytes) -> bytes:
    """A delta between objects of fewer than 128 bytes."""
    return bytes([source, target]) + b"".join(steps)


COPY5 = b"\x90\x05"
"""Copy 5 bytes from the start of the base."""


def test_a_delta_by_offset_and_by_id_is_applied() -> None:
    first = entry(3, b"hello world\n")
    by_offset = entry(6, delta(12, 8, COPY5, b"\x03 a\n"), base=bytes([len(first)]))
    by_id = entry(7, delta(12, 6, b"\x91\x06\x06"), base=bytes.fromhex(gitobj.blob_sha(b"hello world\n")))
    found = gitwire.blobs(pack_of(first, by_offset, by_id), limit=LIMIT)
    assert set(found.values()) == {b"hello world\n", b"hello a\n", b"world\n"}
    assert all(gitobj.blob_sha(content) == sha for sha, content in found.items())


@pytest.mark.parametrize("kept", [1, 14, 1 << 20])
def test_a_delta_whose_base_is_no_longer_kept_is_applied(monkeypatch: pytest.MonkeyPatch, kept: int) -> None:
    """A pack of any size is read with `BASES_BYTES` of its objects in memory: an older base is unpacked again, with
    the deltas that lead to it."""
    monkeypatch.setattr(gitwire, "BASES_BYTES", kept)
    contents = [b"hello world\n", b"hello a\n", b"hello b\n", b"other", b"hello c\n"]
    parts = [entry(3, contents[0])]
    parts.append(entry(6, delta(12, 8, COPY5, b"\x03 a\n"), base=bytes([len(parts[0])])))
    parts.append(entry(6, delta(8, 8, COPY5, b"\x03 b\n"), base=bytes([len(parts[1])])))
    parts.append(entry(3, contents[3]))
    parts.append(entry(6, delta(8, 8, COPY5, b"\x03 c\n"), base=bytes([len(parts[2]) + len(parts[3])])))
    parts.append(entry(6, delta(8, 8, COPY5, b"\x03 c\n"), base=bytes([sum(map(len, parts[2:]))])))
    found = [data for _sha, _kind, data in gitwire.entries(pack_of(*parts), limit=LIMIT)]
    assert found == [*contents, contents[4]]


def test_other_objects_of_a_pack_are_passed_over() -> None:
    assert gitwire.blobs(pack_of(entry(1, b"commit"), entry(3, b"x")), limit=LIMIT) == {gitobj.blob_sha(b"x"): b"x"}


FIRST = entry(3, b"hello world\n")
BACK = bytes([len(FIRST)])


@pytest.mark.parametrize(
    ("raw", "message"),
    [
        (pack_of(FIRST, number=2), "ends inside an object"),
        (pack_of(FIRST[:4]), "ends inside an object"),
        (pack_of(b"\x33not zlib"), "does not unpack"),
        (pack_of(entry(3, b"hello", size=4)), "another size"),
        (pack_of(entry(3, b"hello", size=6)), "another size"),
        (pack_of(FIRST, number=0), "data after the last object"),
        (pack_of(entry(3, b"x" * (LIMIT + 1))), "too large"),
        (pack_of(entry(5, b"x")), "unknown type"),
        (pack_of(entry(6, delta(1, 1), base=b"\x05")), "without its base"),
        (pack_of(entry(7, delta(1, 1), base=b"\x01" * 20)), "without its base"),
        (pack_of(FIRST, entry(6, delta(11, 5, COPY5), base=BACK)), "another base"),
        (pack_of(FIRST, entry(6, delta(12, 4, COPY5), base=BACK)), "outside its objects"),
        (pack_of(FIRST, entry(6, delta(12, 9, b"\x91\x08\x09"), base=BACK)), "outside its objects"),
        (pack_of(FIRST, entry(6, delta(12, 5, b"\x00"), base=BACK)), "outside its objects"),
        (pack_of(FIRST, entry(6, delta(12, 5, b"\x05ab"), base=BACK)), "outside its objects"),
        (pack_of(FIRST, entry(6, delta(12, 6, COPY5), base=BACK)), "of another size"),
        (pack_of(FIRST, entry(6, delta(12, 5, b"\x90"), base=BACK)), "ends early"),
    ],
)
def test_a_malformed_pack_is_refused(raw: bytes, message: str) -> None:
    with pytest.raises(gitwire.WireInvalid, match=message):
        gitwire.blobs(raw, limit=LIMIT)


@pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
def test_the_deltas_of_the_real_git_are_read(tmp_path: Path) -> None:
    """Large similar contents make real `git` write deltas, by offset (as `fetch_request` allows) and by ID."""

    def git(*args: str, data: bytes = b"") -> bytes:
        return subprocess.run(["git", "-C", str(tmp_path), *args], input=data, capture_output=True, check=True).stdout

    git("init", "-q")
    lines = [f"line {number} of a file of some length\n" for number in range(4000)]
    contents = []
    for change in range(6):
        lines[change * 500] = f"changed {change}\n"
        contents.append("".join(lines).encode())
    shas = [git("hash-object", "-w", "--stdin", data=content).decode().strip() for content in contents]
    for option in ("--delta-base-offset", "--no-reuse-delta"):
        packed = git("pack-objects", "--stdout", "-q", option, data="".join(f"{sha}\n" for sha in shas).encode())
        assert len(packed) < len(contents[0])  # deltas, not whole contents
        assert gitwire.blobs(packed, limit=1 << 24) == dict(zip(shas, contents, strict=True))


# -- the workflow files of a pushed commit ---------------------------------------------------------------------------


def listing(*entries: tuple[str, str], truncated: object = False) -> bytes:
    tree = [{"path": path, "sha": sha, "type": "blob", "mode": "100644"} for path, sha in entries]
    return json.dumps({"sha": A, "tree": tree, "truncated": truncated}).encode()


def test_the_workflow_files_of_a_kept_listing_need_no_request() -> None:
    """Row R-078 (`push._workflow_files`): the commit `github.commit` made is listed already."""
    asked: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.path)
        return httpx.Response(200, json=[{"name": "ci.yml", "sha": B}])

    async def main() -> None:
        async with client(handle) as github:
            tree = f"/repos/o/r/git/trees/{A}"
            below = [(f".github/workflows/{name}", sha) for name, sha in (("ci.yml", B), ("sub", A), ("sub/x", B))]
            kept = listing(("README.md", B), *below)
            await github.keep(tree, merge_base.LISTING_QUERY, kept)
            assert await push._workflow_files(github, "o/r", A) == frozenset({("ci.yml", B), ("sub", A)})
            assert asked == []
            for other in (listing(truncated=True), b"no json", b"[]", b'{"truncated":false}'):
                await github.keep(tree, merge_base.LISTING_QUERY, other)
                assert await push._workflow_files(github, "o/r", A) == frozenset({("ci.yml", B)})
            assert await push._workflow_files(github, "o/r", B) == frozenset({("ci.yml", B)})  # never listed
            assert await push._workflow_files(github, "o/r", "main") == frozenset({("ci.yml", B)})
            assert len(asked) == 3  # the directory of a full SHA is kept after its first read

    asyncio.run(main())


def made(parents: object, verified: object = True) -> bytes:
    """GitHub's answer to the creation of a commit, as `commit.keep_made` keeps it."""
    return json.dumps({"parents": parents, "verification": {"verified": verified, "reason": "valid"}}).encode()


def test_commits_the_daemon_made_need_no_comparison() -> None:
    """Row R-090 (`push._made`): the chain of first parents from the pushed commit back to the branch's tip."""
    asked: list[str] = []
    c = "c" * 40

    def handle(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.path)
        return httpx.Response(200, json={"status": "ahead", "commits": [], "files": []})

    async def main() -> None:
        async with client(handle) as github:

            async def keep(sha: str, raw: bytes) -> None:
                await github.keep(objects.commit_path("o/r", sha), {}, raw)

            assert await push._made(github, "o/r", A, B) is None  # not made here
            await keep(B, made([{"sha": A}]))
            await keep(c, made([{"sha": B}, {"sha": "d" * 40}]))  # a merge commit: its first parent is the branch
            ahead, listed = await push._fast_forward(github, "o/r", A, c)
            assert (ahead, sorted(listed), asked) == (True, [B, c], [])
            assert push.verification(listed[c]) == {"verified": True, "reason": "valid"}
            brought = await push.brought(github, "o/r", c, A, {B, c}, compared=listed)
            assert [item["sha"] for item in brought] == [c, B]
            assert await push._made(github, "o/r", "d" * 40, c) is None  # the chain ends at A, which was not made here
            for odd in (
                made([]),
                made(None),
                made([{"sha": A}], verified=False),
                made([{"sha": 1}]),
                made([{"sha": B}]),
            ):
                await keep(B, odd)
                assert await push._made(github, "o/r", A, B) is None
            assert asked == []
            assert (await push._fast_forward(github, "o/r", A, B))[0] is True
            assert asked == [f"/repos/o/r/compare/{A}...{B}"]

    asyncio.run(main())


@pytest.mark.parametrize(
    ("before", "after", "widens"),
    [
        ([("ci.yml", B)], [("ci.yml", B)], False),
        ([("ci.yml", B)], [("ci.yml", A)], True),
        ([("ci.yml", B)], [], True),
        ([("old.yml", B)], [("old.yml", B)], True),  # the default branch holds another file
        ([], [], False),
    ],
    ids=["unchanged", "changed", "removed", "beyond-default", "none"],
)
def test_the_listings_of_made_commits_tell_a_workflow_change(
    before: list[tuple[str, str]], after: list[tuple[str, str]], widens: bool
) -> None:
    """Row R-078 (`push.workflows_between`): only the default branch's directory is still asked."""
    asked: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.path)
        if "/compare/" in request.url.path:
            return httpx.Response(200, json={"files": []})
        return httpx.Response(200, json=[{"name": "ci.yml", "sha": B}])

    async def main() -> None:
        async with client(handle) as github:
            await github.keep(objects.commit_path("o/r", B), {}, made([{"sha": A}]))
            for sha, files in ((A, before), (B, after)):
                kept = listing(("README.md", B), *((f".github/workflows/{name}", blob) for name, blob in files))
                await github.keep(f"/repos/o/r/git/trees/{sha}", merge_base.LISTING_QUERY, kept)
            assert await push.workflows_between(github, "o/r", A, B, "main") is widens
            assert not [path for path in asked if "/compare/" in path]
            await github.keep(f"/repos/o/r/git/trees/{A}", merge_base.LISTING_QUERY, listing(truncated=True))
            await push.workflows_between(github, "o/r", A, B, "main")
            assert [path for path in asked if "/compare/" in path] == [f"/repos/o/r/compare/{A}...{B}"]

    asyncio.run(main())
