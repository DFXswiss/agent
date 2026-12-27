"""U-RUN-github: what the runner sends over Git's smart HTTP protocol (`agent_runner.github.gitsend`, ADR-370 addendum
of 2026-12-26): the wire format against the real `git`, the temporary ref of a commit's content with its removal, the
way over REST when GitHub takes no push, and the counted requests of `github.commit`."""

from __future__ import annotations

import asyncio
import shutil
import subprocess
from contextlib import suppress
from pathlib import Path
from typing import Any

import httpx
import pytest

from agent_doubles.github import gitpack
from agent_doubles.github.objects import SHA256, Commit, ObjectStore, Signature, TreeEntry
from agent_runner.crypto import ids
from agent_runner.github import client as github_client
from agent_runner.github import commit, gitobj, gitsend, gitwire, merge_base, signing
from agent_runner.github.client import GitHubClient, GitHubError

from .conftest import REPO, GitHub
from .run10_kit import R10, no_pushes, run10, world
from .test_objects import client, counted

ZERO = "0" * 40
A, B, C, D = "a" * 40, "b" * 40, "c" * 40, "d" * 40
CAPS = b"report-status delete-refs ofs-delta object-format=sha1"


def pkt(text: bytes) -> bytes:
    return gitwire.pkt(text)


def offered(*refs: str, caps: bytes = CAPS) -> bytes:
    lines = [f"{A} {ref}".encode() for ref in refs] or [f"{ZERO} capabilities^{{}}".encode()]
    found = [pkt(lines[0] + b"\0" + caps + b"\n"), *(pkt(line + b"\n") for line in lines[1:])]
    return pkt(b"# service=git-receive-pack\n") + b"0000" + b"".join(found) + b"0000"


# -- the wire format -------------------------------------------------------------------------------------------------


def test_an_offer_is_read_in_pieces_up_to_the_name_asked_for() -> None:
    raw = offered(".have", "refs/agent/transfer/x", "refs/heads/main", "refs/tags/v1")
    found = gitsend.Offer("refs/heads/main")
    with suppress(gitsend._Enough):
        for start in range(0, len(raw), 7):
            found.feed(raw[start : start + 7])
        raise AssertionError("a later name ends the reading")
    found.close()
    assert found.refs == {".have": A, "refs/agent/transfer/x": A, "refs/heads/main": A}
    assert "object-format=sha1" in found.capabilities
    empty = gitsend.Offer("refs/heads/main")
    empty.feed(offered())
    empty.close()
    assert empty.refs == {"capabilities^{}": ZERO}


@pytest.mark.parametrize(
    "raw",
    [
        b"zzzz",
        b"0003",
        pkt(b"# service=git-upload-pack\n"),
        pkt(b"# service=git-receive-pack\n") + b"0000" + pkt(b"no line of a ref\n"),
        offered("refs/heads/main", caps=b"ofs-delta"),
        b"",
    ],
)
def test_an_offer_of_another_form_is_invalid(raw: bytes) -> None:
    found = gitsend.Offer("refs/zzz")

    def read() -> None:
        found.feed(raw)
        found.close()

    with pytest.raises(gitwire.WireInvalid):
        read()


def test_an_offer_or_a_report_without_end_is_given_up(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gitsend, "OFFER_LIMIT", 3)
    with pytest.raises(gitwire.WireInvalid):
        gitsend.Offer("refs/zzz").feed(b"0000")
    monkeypatch.setattr(gitsend, "REPORT_LIMIT", 3)
    offer = gitsend.Offer("x", capabilities=frozenset(CAPS.decode().split()))

    async def main() -> None:
        async with client(lambda _request: httpx.Response(200, content=b"0000")) as github:
            update = gitsend.Update("refs/heads/x", ZERO, A)
            await gitsend.send(github, "o/r", [update], [], offered=offer, fmt=gitobj.SHA1)

    with pytest.raises(gitwire.WireInvalid):
        asyncio.run(main())


def test_the_body_of_a_push() -> None:
    create, drop = gitsend.Update("refs/x/a", ZERO, A), gitsend.Update("refs/x/b", B, ZERO)
    both = gitsend.request([create, drop], CAPS.decode().split(), b"PACK", gitobj.SHA1)
    head = pkt(f"{ZERO} {A} refs/x/a\0report-status object-format=sha1".encode())
    assert both == head + pkt(f"{B} {ZERO} refs/x/b".encode()) + b"0000PACK"
    only = gitsend.request([drop], ["report-status"], b"PACK", gitobj.SHA1)
    assert only == pkt(f"{B} {ZERO} refs/x/b\0report-status".encode()) + b"0000"  # a push that only deletes has no pack


@pytest.mark.parametrize(
    ("lines", "reason"),
    [
        ([b"unpack ok\n", b"ok refs/x/a\n"], None),
        ([b"unpack index-pack failed\n", b"ng refs/x/a unpacker error\n"], "unpack index-pack failed"),
        ([b"unpack ok\n", b"ng refs/x/a hook declined\n"], "ng refs/x/a hook declined"),
        ([b"unpack ok\n"], "refs/x/a is not in the report"),
    ],
)
def test_the_report_of_a_push(lines: list[bytes], reason: str | None) -> None:
    raw = b"".join(pkt(line) for line in lines) + b"0000"
    updates = [gitsend.Update("refs/x/a", ZERO, A)]
    if reason is None:
        gitsend.report(raw, updates)
        return
    with pytest.raises(gitsend.Refused) as refused:
        gitsend.report(raw, updates)
    assert refused.value.reason == reason


@pytest.mark.parametrize("raw", [b"0000", pkt(b"ok refs/x/a\n") + b"0000", pkt(b"unpack ok\n"), b"0000x", b"0002"])
def test_a_report_of_another_form_is_invalid(raw: bytes) -> None:
    with pytest.raises(gitwire.WireInvalid):
        gitsend.report(raw, [])


def git(*args: str, cwd: Path, data: bytes | None = None, env: dict[str, str] | None = None) -> bytes:
    if shutil.which("git") is None:
        pytest.skip("no git")
    return subprocess.run(["git", *args], cwd=cwd, input=data, check=True, capture_output=True, env=env).stdout


@pytest.mark.parametrize("fmt", [gitobj.SHA1, SHA256])
def test_the_real_git_takes_a_push_and_its_end(tmp_path: Path, fmt: str) -> None:
    """The bytes of a push against `git receive-pack --stateless-rpc`, the program behind Git's smart HTTP."""
    git("init", "--bare", "-q", f"--object-format={fmt}", "r.git", cwd=tmp_path)
    content = b"x" * 5000
    blob = gitobj.blob_sha(content, fmt)
    trees = gitobj.tree_objects({"a/b.txt": (gitobj.FILE_MODE, blob)}, fmt)
    text = signing.commit_text(trees[""][0], [], gitsend.KEEPER, gitsend.KEEPER, gitsend.KEEPER_MESSAGE)
    commit_sha, ref = signing.object_id(text, fmt), gitsend.TRANSFER + ids.uuid7()
    sent = [("blob", content), *(("tree", data) for _sha, data in trees.values()), ("commit", text)]
    raw = git("receive-pack", "--stateless-rpc", "--advertise-refs", "r.git", cwd=tmp_path)
    offer = gitsend.Offer(gitsend.HEADS)
    offer.feed(pkt(b"# service=git-receive-pack\n") + b"0000" + raw)
    offer.close()
    create, drop = (
        gitsend.Update(ref, gitsend.zero(fmt), commit_sha),
        gitsend.Update(ref, commit_sha, gitsend.zero(fmt)),
    )
    body = gitsend.request([create], offer.capabilities, gitsend.pack(sent, fmt), fmt)
    gitsend.report(git("receive-pack", "--stateless-rpc", "r.git", cwd=tmp_path, data=body), [create])
    assert git("cat-file", "blob", f"{ref}:a/b.txt", cwd=tmp_path / "r.git") == content
    git("fsck", "--strict", cwd=tmp_path / "r.git")
    with pytest.raises(gitsend.Refused):  # the ref exists: a second creation is refused, never an overwrite
        gitsend.report(git("receive-pack", "--stateless-rpc", "r.git", cwd=tmp_path, data=body), [create])
    ended = gitsend.request([drop], offer.capabilities, b"", fmt)
    gitsend.report(git("receive-pack", "--stateless-rpc", "r.git", cwd=tmp_path, data=ended), [drop])
    assert git("for-each-ref", cwd=tmp_path / "r.git") == b""


def test_the_pack_of_a_push_is_read_back_by_the_double() -> None:
    store, sha = ObjectStore(), gitobj.blob_sha(b"one\n")
    tree = gitobj.tree_objects({"a": (gitobj.FILE_MODE, sha)})[""]
    text = signing.commit_text(tree[0], [], gitsend.KEEPER, gitsend.KEEPER, "x")
    raw = gitsend.pack([("commit", text), ("tree", tree[1]), ("blob", b"one\n")])
    assert set(gitpack.unpack(store, raw)) == {sha, tree[0], signing.object_id(text)}


# -- the temporary ref -----------------------------------------------------------------------------------------------


def repository(github: GitHub) -> Any:
    return github.double.world.repo("octo-org", "hello")


def sent_refs(github: GitHub) -> list[list[str]]:
    """The commands of every push the double took, in order."""
    entries = github.double.journal.records()
    return [entry["refs"] for entry in entries if "refs" in entry]


def test_a_commit_costs_one_counted_write_and_leaves_no_ref(store_dsn: str, start_github: Any, tmp_path: Path) -> None:
    github = start_github(world=world())
    found = repository(github)

    async def body(r: R10) -> None:
        sid = await r.session()
        assert (await r.run(sid, "github.checkout", {"repo": REPO})).state == "succeeded"
        root = r.guest.work(sid) / "repos" / "octo-org" / "hello"
        for index in range(40):
            (root / f"f{index}.bin").write_bytes(bytes([0, index]))  # over REST each one was a request of its own
        before = dict(found.refs)
        op = await r.run(sid, "github.commit", {"repo": REPO, "branch": "work", "message": "Forty files."})
        assert op.state == "succeeded", op.answer
        assert op.result is not None
        writes = {name: number for name, number in counted(r, "github.commit").items() if name.startswith("POST /")}
        assert writes == {"POST /repos/{r}/git/commits": 1}
        assert found.refs == before  # the temporary ref is gone, no branch moved
        made = found.objects.commit(op.result["commit_sha"])
        assert made.tree == op.result["tree_sha"]
        assert (
            len([path for path in found.objects.files(made.tree) if path.endswith(".bin") and path.startswith("f")])
            == 40
        )
        [create], [end] = sent_refs(github)
        assert create.split(" ")[1] == end.split(" ")[1]
        assert create.split(" ")[1].startswith("refs/agent/transfer/")

    run10(store_dsn, github, tmp_path, body)


@pytest.mark.parametrize("fault", ["commit", "push"])
def test_the_ref_is_gone_after_a_failure_as_well(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    """GitHub does not make the commit, or the push arrives and its answer is lost: the ref is deleted either way."""
    github = start_github(world=world())
    found = repository(github)
    real, calls = GitHubClient.receive_pack, 0

    async def lost(self: Any, *args: Any) -> int:
        nonlocal calls
        calls += 1
        done = await real(self, *args)
        if calls == 1:
            raise GitHubError("unreachable", retryable=True)
        return done

    async def body(r: R10) -> None:
        sid = await r.session()
        assert (await r.run(sid, "github.checkout", {"repo": REPO})).state == "succeeded"
        (r.guest.work(sid) / "repos" / "octo-org" / "hello" / "new.txt").write_text("new\n")
        before = dict(found.refs)
        if fault == "commit":
            github.faults({"route": "POST /repos/{owner}/{repo}/git/commits", "kind": "error", "times": 1})
        else:
            monkeypatch.setattr(GitHubClient, "receive_pack", lost)
        op = await r.run(sid, "github.commit", {"repo": REPO, "branch": "work", "message": "New."})
        assert (op.state, op.attempt) == ("succeeded", 2 if fault == "commit" else 1), op.answer
        assert found.refs == before
        way = "git" if fault == "commit" else "rest"
        assert any(f"commit_blobs operation_id={op.id} way={way} " in line for line in r.ok.lines)

    run10(store_dsn, github, tmp_path, body)


def test_a_tree_github_does_not_find_after_the_push_goes_over_rest(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    github = start_github(world=world())
    real, refusals = GitHubClient.request, 0

    async def unseen(self: Any, method: str, path: str, **options: Any) -> Any:
        nonlocal refusals
        if method == "POST" and path.endswith("/git/commits") and refusals == 0:
            refusals += 1
            raise GitHubError("unprocessable", status=422, message="Tree SHA does not exist")
        return await real(self, method, path, **options)

    monkeypatch.setattr(GitHubClient, "request", unseen)

    async def body(r: R10) -> None:
        sid = await r.session()
        assert (await r.run(sid, "github.checkout", {"repo": REPO})).state == "succeeded"
        (r.guest.work(sid) / "repos" / "octo-org" / "hello" / "new.txt").write_text("new\n")
        op = await r.run(sid, "github.commit", {"repo": REPO, "branch": "work", "message": "New."})
        assert op.state == "succeeded", op.answer
        assert any(f"commit_blobs operation_id={op.id} way=rest " in line for line in r.ok.lines)
        assert repository(github).refs.keys() == {f"refs/heads/{name}" for name in ("main", "feature", "topic")}

    run10(store_dsn, github, tmp_path, body)


def test_a_commit_goes_over_rest_when_github_takes_no_push(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    github = start_github(world=world())
    no_pushes(monkeypatch)

    async def body(r: R10) -> None:
        sid = await r.session()
        assert (await r.run(sid, "github.checkout", {"repo": REPO})).state == "succeeded"
        (r.guest.work(sid) / "repos" / "octo-org" / "hello" / "new.txt").write_text("new\n")
        op = await r.run(sid, "github.commit", {"repo": REPO, "branch": "work", "message": "New."})
        assert op.state == "succeeded", op.answer
        assert counted(r, "github.commit")["POST /repos/{r}/git/trees"] == 1
        assert github_client.settings_for(r.ok.env.context).meter.calls  # the refusal of the push left no trace

    run10(store_dsn, github, tmp_path, body)


def in_double(start_github: Any, body: Any) -> GitHub:
    """`body(client, repository)` with a client of the double."""
    github: GitHub = start_github(world=world())

    async def main() -> None:
        async def no_sleep(_seconds: float) -> None:
            return None

        async with GitHubClient(
            api_url=github.url,
            web_url=github.url,
            token="double-user-token",
            wall=github.clock,
            sleep=no_sleep,
            gate=github_client.RateGate(),
        ) as made:
            await body(made, repository(github))

    asyncio.run(main())
    return github


def test_a_ref_left_behind_is_deleted_once_it_is_stale(start_github: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """Only a ref this daemon has seen for `STALE_S` goes: the time in the name of another one is of another device,
    whose clock may be hours behind while its transfer runs."""
    now = [100.0]
    monkeypatch.setattr(gitsend, "clock", lambda: now[0])

    async def body(github: GitHubClient, found: Any) -> None:
        tip, wall = found.refs["refs/heads/main"], int(github.wall() * 1000)
        running, late = ids.uuid7(wall - 90_000_000), ids.uuid7(wall)
        found.refs |= {f"{gitsend.TRANSFER}{name}": tip for name in (running, "no-id")}
        tree = gitobj.tree_content([])
        named = gitobj.object_sha("tree", tree)

        async def transfer() -> set[str]:
            async with gitsend.held(github, REPO, named, [("tree", tree)], [tip]) as failed:
                assert failed is None
            return {ref.removeprefix(gitsend.TRANSFER) for ref in found.refs if ref.startswith(gitsend.TRANSFER)}

        assert await transfer() == {running, "no-id"}
        found.refs[gitsend.TRANSFER + late] = tip
        now[0] += gitsend.STALE_S - 1
        assert await transfer() == {running, late, "no-id"}
        now[0] += 1
        assert await transfer() == {late, "no-id"}
        del found.refs[gitsend.TRANSFER + late]
        assert await transfer() == {"no-id"}
        assert github.cache.transfers == {}  # what is gone is forgotten

    in_double(start_github, body)


def test_a_cancelled_push_leaves_no_ref_behind(start_github: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """The daemon stops while the push is out: GitHub took it, its answer is not awaited any more."""

    async def body(github: GitHubClient, found: Any) -> None:
        tree = gitobj.tree_content([])
        real, calls = GitHubClient.receive_pack, 0

        async def cancelled(self: Any, *args: Any) -> int:
            nonlocal calls
            calls += 1
            done = await real(self, *args)
            if calls == 1:
                assert [ref for ref in found.refs if ref.startswith(gitsend.TRANSFER)]
                raise asyncio.CancelledError
            return done

        monkeypatch.setattr(GitHubClient, "receive_pack", cancelled)
        with pytest.raises(asyncio.CancelledError):
            async with gitsend.held(github, REPO, gitobj.object_sha("tree", tree), [("tree", tree)], []):
                raise AssertionError("the push did not end")
        assert not [ref for ref in found.refs if ref.startswith(gitsend.TRANSFER)]

    in_double(start_github, body)


def test_a_removal_that_hangs_holds_up_nothing(start_github: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    async def body(github: GitHubClient, found: Any) -> None:
        tree = gitobj.tree_content([])
        async with gitsend.held(github, REPO, gitobj.object_sha("tree", tree), [("tree", tree)], []) as failed:
            assert failed is None

            async def hangs(*_args: Any) -> int:
                await asyncio.sleep(60)
                return 0

            monkeypatch.setattr(gitsend, "DROP_S", 0.01)
            monkeypatch.setattr(GitHubClient, "receive_pack", hangs)

    in_double(start_github, body)


def test_more_content_than_one_push_takes_is_not_sent(start_github: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    async def body(github: GitHubClient, found: Any) -> None:
        before = dict(found.refs)
        monkeypatch.setattr(gitsend, "CONTENT_LIMIT", 3)
        async with gitsend.held(github, REPO, A, [("blob", b"ab"), ("blob", b"cd")], []) as failed:
            assert failed == "too large"
            assert found.refs == before

    in_double(start_github, body)


def test_a_large_body_is_sent_in_pieces(start_github: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    async def body(github: GitHubClient, found: Any) -> None:
        monkeypatch.setattr(github_client, "GIT_PIECE_BYTES", 16)
        tree = gitobj.tree_content([])
        async with gitsend.held(github, REPO, gitobj.object_sha("tree", tree), [("tree", tree)], []) as failed:
            assert failed is None

    in_double(start_github, body)


def test_a_refused_push_and_a_failed_removal_raise_nothing(start_github: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    async def body(github: GitHubClient, found: Any) -> None:
        tree = gitobj.tree_content([])
        named = gitobj.object_sha("tree", tree)
        real = gitsend.report

        def refused(raw: bytes, updates: Any) -> None:
            real(raw, updates)
            raise gitsend.Refused("ng hook declined")

        with monkeypatch.context() as patched:
            patched.setattr(gitsend, "report", refused)
            async with gitsend.held(github, REPO, named, [("tree", tree)], []) as failed:
                assert failed == "ng hook declined"
        assert not [ref for ref in found.refs if ref.startswith(gitsend.TRANSFER)]

    in_double(start_github, body)


# -- what a commit sends ---------------------------------------------------------------------------------------------


def listing(files: dict[str, tuple[str, str]]) -> list[dict[str, str]]:
    trees = [(path, gitobj.LISTED_TREE_MODE, "tree", sha) for path, sha in gitobj.trees(files).items() if path]
    leaves = [(path, mode, "blob", sha) for path, (mode, sha) in files.items()]
    return [{"path": path, "mode": mode, "type": kind, "sha": sha} for path, mode, kind, sha in [*trees, *leaves]]


def test_only_the_trees_that_change_are_sent() -> None:
    before = {"a/x": (gitobj.FILE_MODE, A), "b/y": (gitobj.FILE_MODE, B)}
    after = {**before, "a/x": (gitobj.FILE_MODE, C)}
    entries = [{"path": "a/x", "mode": gitobj.FILE_MODE, "type": "blob", "sha": C}]
    made = gitobj.tree_objects(after)
    found = commit._new_trees(listing(before), entries, made[""][0])
    assert found is not None
    assert sorted(found) == sorted([made["a"][1], made[""][1]])
    assert commit._new_trees(listing(before), entries, A) is None  # another tree than the plan's
    assert commit._new_trees([{"path": "a"}], entries, A) is None  # no listing
    clash = [{"path": "a", "mode": gitobj.FILE_MODE, "type": "blob", "sha": C}]
    assert commit._new_trees(listing(before), clash, A) is None  # a file and a directory of one name


def test_without_the_parent_s_listing_nothing_is_sent(monkeypatch: pytest.MonkeyPatch) -> None:
    async def read(_sha: str) -> bytes:
        raise AssertionError("no content is read")

    async def main(answer: httpx.Response) -> Any:
        async with client(lambda _request: answer) as github:
            data = {"parent_sha": A, "tree_sha": B, "entries": []}
            return await commit._content(github, "o/r", data, read)

    assert asyncio.run(main(httpx.Response(404, json={}))) is None
    cut = {"sha": A, "tree": [], "truncated": True}
    assert asyncio.run(main(httpx.Response(200, json=cut))) is None


def test_more_content_than_one_push_takes_is_not_read_whole(monkeypatch: pytest.MonkeyPatch) -> None:
    """Three new files, of which two reach the limit: the third is not read, and the commit goes over REST."""
    before = {"y": (gitobj.FILE_MODE, D)}
    new = {"a": A, "b": B, "c": C}
    entries = [{"path": name, "mode": gitobj.FILE_MODE, "type": "blob", "sha": sha} for name, sha in new.items()]
    after = {**before, **{name: (gitobj.FILE_MODE, sha) for name, sha in new.items()}}
    monkeypatch.setattr(gitsend, "CONTENT_LIMIT", 5)
    asked: list[str] = []

    async def read(sha: str) -> bytes:
        asked.append(sha)
        return b"four"

    async def main() -> Any:
        tree = {"sha": gitobj.tree_objects(before)[""][0], "tree": listing(before), "truncated": False}
        async with client(lambda _request: httpx.Response(200, json=tree)) as github:
            data = {"parent_sha": D, "tree_sha": gitobj.tree_objects(after)[""][0], "entries": entries}
            return await commit._content(github, "o/r", data, read)

    assert asyncio.run(main()) is None
    assert asked == [A, B]


@pytest.mark.parametrize("pushes", [True, False], ids=["git", "rest"])
def test_a_commit_keeps_the_empty_directories_of_its_parent(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pushes: bool
) -> None:
    """A tree may hold an entry of an empty directory, which no workspace shows: a commit that changes something else
    keeps it, and so does the next one, which starts from the listing kept here."""
    github = start_github(world=world())
    found = repository(github)
    objects, tip = found.objects, found.refs["refs/heads/main"]
    empty = TreeEntry("void", gitobj.TREE_MODE, objects.put_tree([]))
    who = Signature("A", "a@example.com", 1)
    tree = objects.put_tree([*objects.tree(objects.commit(tip).tree), empty])
    found.refs["refs/heads/main"] = objects.put_commit(Commit(tree, (tip,), who, who, "m", None))

    async def body(r: R10) -> None:
        if not pushes:
            no_pushes(monkeypatch)
        sid = await r.session()
        assert (await r.run(sid, "github.checkout", {"repo": REPO})).state == "succeeded"
        root = r.guest.work(sid) / "repos" / "octo-org" / "hello"
        for index in range(2):
            (root / f"new{index}.txt").write_text("new\n")
            op = await r.run(sid, "github.commit", {"repo": REPO, "branch": "work", "message": f"{index}."})
            assert op.result is not None, op.answer
            made = op.result["commit_sha"]
            assert [path for path, item in objects.walk(objects.commit(made).tree) if item == empty] == ["void"]
            pushed = await r.run(sid, "github.push", {"repo": REPO, "branch": "work", "commit_sha": made})
            assert pushed.state == "succeeded", pushed.answer

    run10(store_dsn, github, tmp_path, body)


def test_the_hidden_blobs_of_a_merge_go_in_one_push(
    start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(github: GitHubClient, found: Any) -> None:
        store = merge_base.Store(tmp_path / "blobs")
        shas = [store.put(b"merged one\n"), store.put(b"merged two\n")]
        result = {f".claude/{index}.md": (gitobj.FILE_MODE, sha) for index, sha in enumerate(shas)}
        before = dict(found.refs)
        await merge_base._upload_hidden(github, REPO, result, ({}, {}), store, fmt=gitobj.SHA1)
        assert [found.objects.blob(sha) for sha in shas] == [b"merged one\n", b"merged two\n"]
        assert found.refs == before
        assert not [name for _kind, name, _outcome in github.meter.calls if "/git/blobs" in name]
        no_pushes(monkeypatch)
        other = store.put(b"merged three\n")
        result = {".claude/x.md": (gitobj.FILE_MODE, other)}
        await merge_base._upload_hidden(github, REPO, result, ({}, {}), store, fmt=gitobj.SHA1)
        assert found.objects.blob(other) == b"merged three\n"
        assert github.meter.calls[("other", "POST /repos/{r}/git/blobs", "counted")] == 1

    in_double(start_github, body)


# -- the double ------------------------------------------------------------------------------------------------------


def test_the_double_judges_each_command_of_a_push(start_github: Any) -> None:
    async def body(github: GitHubClient, found: Any) -> None:
        main = found.refs["refs/heads/main"]
        topic = found.refs["refs/heads/topic"]
        parent = found.objects.commit(main).parents[0]

        async def push(*updates: gitsend.Update) -> str:
            offer = await gitsend.offer(github, REPO, "refs/zzz")
            try:
                await gitsend.send(github, REPO, list(updates), [], offered=offer, fmt=gitobj.SHA1)
            except gitsend.Refused as refused:
                return refused.reason
            return "ok"

        assert "failed to update ref" in await push(gitsend.Update("refs/heads/main", ZERO, topic))
        assert "failed to update ref" in await push(gitsend.Update("refs/heads/main", topic, main))
        assert "non-fast-forward" in await push(gitsend.Update("refs/heads/main", main, parent))
        assert "missing necessary objects" in await push(gitsend.Update("refs/heads/main", main, A))
        assert await push(gitsend.Update("refs/heads/main", main, topic)) == "ok"
        assert await push(gitsend.Update("refs/heads/new", ZERO, topic)) == "ok"
        assert await push(gitsend.Update("refs/heads/new", topic, ZERO)) == "ok"
        assert (found.refs["refs/heads/main"], "refs/heads/new" in found.refs) == (topic, False)

    in_double(start_github, body)


def test_the_double_s_commit_of_a_push_is_the_one_that_was_sent() -> None:
    who = Signature("A B", "a@b.example", 7)
    signed = Commit(gitobj.EMPTY_TREE, (A,), who, who, "text\n\nmore\n", "-----BEGIN\nx\n-----END")
    assert gitpack._commit(signed.payload()) == signed
    entry = TreeEntry("name with space", gitobj.FILE_MODE, B)
    content = gitobj.tree_content([(entry.mode, entry.name, entry.sha)])
    assert gitpack._tree(content, 20) == [entry]
