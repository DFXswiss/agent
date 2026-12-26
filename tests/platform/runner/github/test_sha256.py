"""U-RUN-github: SHA-256 repositories (`git init --object-format=sha256`; GitHub answers 64-digit object ids for them)
through the operation pipeline against the GitHub double seeded with `object_format: sha256` and the real guest file
code: checkout, create_branch (by name, full and short SHA), a signed commit whose blobs and trees the runner hashes
with SHA-256 (GitHub's tree equals the local one), push, a draft pull request, a bundle that `git clone` reads, a
merge preparation with its merge commit, and a rebase - exactly as on a SHA-1 repository, whose behaviour the other
suites keep."""

from __future__ import annotations

import asyncio
import base64
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_doubles.github import gitpack
from agent_guest.schema import SchemaSet
from agent_runner.github import bundle, commit, gitobj, gitwire, merge3, merge_base, rebase, signing
from agent_runner.github.client import GitHubError
from agent_runner.operations.extensions import OperationFailed
from agent_runner.subagents import guest_features

from ..sync.fakehub import CONTRACTS
from .conftest import REPO, TOKEN, GitHub
from .run10_kit import R10, refused, run10, world
from .test_bundle import clone, git, needs_git
from .test_merge_base import APP, advance
from .test_merge_base import world as merge_world
from .test_rebase_pipeline import FORK, READER, ok, reader_world
from .test_rebase_pipeline import advance as upstream

SCHEMAS = SchemaSet(CONTRACTS)
README = "README.md"


def sha256_world() -> dict[str, Any]:
    data = world()
    data["repositories"][0]["object_format"] = "sha256"
    return data


def repo(github: GitHub) -> Any:
    return github.double.world.repo("octo-org", "hello")


@needs_git
def test_checkout_branch_signed_commit_push_draft_pull_and_bundle_of_a_sha256_repository(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    github = start_github(world=sha256_world())
    main = repo(github).refs["refs/heads/main"]
    assert len(main) == 64

    async def body(r: R10) -> None:
        sid = await r.session()
        checkout = await r.run(sid, "github.checkout", {"repo": REPO})
        assert checkout.state == "succeeded", checkout.answer
        assert checkout.result is not None
        assert checkout.result["commit_sha"] == main
        assert SCHEMAS.errors("ops/github.checkout.result.json", checkout.result) == []
        root = r.guest.work(sid) / "repos" / "octo-org" / "hello"
        assert (root / README).read_text() == "hello\nworld\n"

        made = await r.run(sid, "github.create_branch", {"repo": REPO, "branch": "work", "from": "main"})
        assert made.state == "succeeded", made.answer
        assert made.result == {"branch": "work", "sha": main}
        by_sha = await r.run(sid, "github.create_branch", {"repo": REPO, "branch": "by-sha", "from": main})
        assert by_sha.result == {"branch": "by-sha", "sha": main}
        by_short = await r.run(sid, "github.create_branch", {"repo": REPO, "branch": "by-short", "from": main[:12]})
        assert by_short.result == {"branch": "by-short", "sha": main}

        (root / README).write_text("changed\n")
        (root / "new.txt").write_text("new\n")
        (root / "src" / "app.py").unlink()
        op = await r.run(sid, "github.commit", {"repo": REPO, "branch": "work", "message": "Change files."})
        assert op.state == "succeeded", op.answer
        assert op.result is not None
        assert SCHEMAS.errors("ops/github.commit.result.json", op.result) == []
        sha = op.result["commit_sha"]
        assert (len(sha), op.result["parent_sha"], op.result["files_changed"]) == (64, main, 3)
        signed_commit_of_sha256(github, sha)

        pushed = await r.run(sid, "github.push", {"repo": REPO, "branch": "work", "commit_sha": sha})
        assert pushed.state == "succeeded", pushed.answer
        assert pushed.result is not None
        assert SCHEMAS.errors("ops/github.push.result.json", pushed.result) == []
        assert repo(github).refs["refs/heads/work"] == sha

        pull = {"repo": REPO, "head": "work", "base": "main", "title": "Change", "body": "Changes it.", "draft": True}
        opened = await r.run(sid, "github.create_pull_request", pull)
        assert opened.state == "succeeded", opened.answer
        assert opened.result is not None
        assert repo(github).pulls[opened.result["number"]].draft is True

        await bundled_and_cloned(r, sid, tmp_path, head=sha, base=main)

    run10(store_dsn, github, tmp_path, body)


def signed_commit_of_sha256(github: GitHub, sha: str) -> None:
    """The commit `github.commit` made from the changed workspace: its files, a valid signature, and its ID is the
    SHA-256 of the object with its `gpgsig-sha256` header."""
    stored = repo(github).objects.commit(sha)
    files = repo(github).objects.files(stored.tree)
    assert repo(github).objects.blob(files[README].sha) == b"changed\n"
    assert files["new.txt"].sha == gitobj.blob_sha(b"new\n", gitobj.SHA256)
    assert "src/app.py" not in files
    verification = repo(github).verification(sha)
    assert (verification.verified, verification.reason) == (True, "valid")
    author = signing.Person(stored.author.name, stored.author.email, stored.author.time)
    committer = signing.Person(stored.committer.name, stored.committer.email, stored.committer.time)
    text = signing.commit_text(stored.tree, list(stored.parents), author, committer, stored.message)
    assert stored.signature is not None
    assert signing.signed_commit_id(text, stored.signature, gitobj.SHA256) == sha


async def bundled_and_cloned(r: R10, sid: str, tmp_path: Path, *, head: str, base: str) -> None:
    """`github.bundle` of the branch `work` and `main`; `git clone` makes a SHA-256 repository of it."""
    bundled = await r.run(sid, "github.bundle", {"repo": REPO, "ref": "work", "base": "main"})
    assert bundled.state == "succeeded", bundled.answer
    assert bundled.result is not None
    assert (bundled.result["head_sha"], bundled.result["base_sha"]) == (head, base)
    cloned = clone(r, sid, tmp_path / "clone")
    assert git(cloned, "rev-parse", "--show-object-format") == "sha256"
    assert git(cloned, "rev-parse", "HEAD") == head
    assert git(cloned, "rev-parse", "--verify", f"{base}^{{commit}}") == base
    assert git(cloned, "status", "--porcelain", "--untracked-files=all") == ""
    assert (cloned / README).read_text() == "changed\n"


def test_a_guest_without_the_change_gets_a_failed_answer_instead_of_sha256_ids(monkeypatch: pytest.MonkeyPatch) -> None:
    """`guest_features.without_sha256` and `answer_for`: a guest without the change `SHA256` (ADR-491) validates the
    `sha` fields against 40 digits; an answer that names a 64-digit ID in one of them becomes a failed answer it
    accepts, every other answer (40 digits, a 64-digit digest in another field, a failure) stays."""
    long, short = "c" * 64, "a" * 40
    checked = {"verified": True, "reason": "valid"}
    pushed = {
        "operation_id": "op",
        "status": "succeeded",
        "result": {"branch": "b", "sha": long, "commits": [{"sha": long, "verification": checked}]},
    }
    older = {
        "operation_id": "op",
        "status": "failed",
        "error": {"code": "upstream_error", "message": guest_features.OLDER_SHA256},
    }
    assert guest_features.without_sha256(pushed) == older
    nested = {"operation_id": "op", "status": "succeeded", "result": {"commits": 1, "written": [{"sha": long}]}}
    assert guest_features.without_sha256(nested) == older
    for kept in (
        {"operation_id": "op", "status": "succeeded", "result": {"branch": "b", "sha": short}},
        {"operation_id": "op", "status": "succeeded", "result": {"digest": long}},
        {"operation_id": "op", "status": "failed", "error": {"code": "not_found"}},
    ):
        assert guest_features.without_sha256(kept) == kept
    assert guest_features.SHA256.name == "SHA256-REPOS"
    changes: dict[str, list[str]] = {"vm-old": ["FIX-03", "HOT-52-waiting"], "vm-new": ["FIX-03", "SHA256-REPOS"]}

    async def current_guest(_db: Any, vm_id: str | None, version: Any = guest_features.CURRENT) -> bool:
        return vm_id is None or guest_features.supports(("0.32.0", changes[vm_id]), version)

    monkeypatch.setattr(guest_features, "current_guest", current_guest)
    nothing: Any = None
    assert asyncio.run(guest_features.answer_for(nothing, "vm-old", pushed)) == older
    assert asyncio.run(guest_features.answer_for(nothing, "vm-new", pushed))["result"] == pushed["result"]


class BlobAnswers:
    """A client whose every answer is the blob `content` (`GET /repos/{r}/git/blobs/{sha}`)."""

    def __init__(self, content: bytes) -> None:
        self.content = content

    async def request(self, method: str, path: str, **_: Any) -> Any:
        return SimpleNamespace(data={"encoding": "base64", "content": base64.b64encode(self.content).decode()})


def test_a_blob_answer_is_checked_in_the_format_of_its_id() -> None:
    good = gitobj.blob_sha(b"x\n", gitobj.SHA256)
    client: Any = BlobAnswers(b"x\n")
    assert asyncio.run(merge_base.blob(client, REPO, good)) == b"x\n"
    assert asyncio.run(merge_base.blob(client, REPO, gitobj.blob_sha(b"x\n"))) == b"x\n"
    for sha in (good[:63], gitobj.blob_sha(b"y\n", gitobj.SHA256), "X" * 64):
        with pytest.raises(GitHubError):
            asyncio.run(merge_base.blob(client, REPO, sha))


class TreeAnswers:
    """A client answering the listing of a commit's tree (`GET /git/trees/{commit}?recursive=1`, ADR-2032) with the
    tree `tree` it resolves to and its `entries`."""

    def __init__(self, tree: str, entries: list[dict[str, str]]) -> None:
        self.tree, self.entries = tree, entries

    async def request(self, method: str, path: str, **_: Any) -> Any:
        assert "/git/trees/" in path  # no read of the commit itself comes before the listing
        return SimpleNamespace(data={"sha": self.tree, "tree": self.entries, "truncated": False})


def test_a_listing_of_another_object_format_is_an_invalid_answer() -> None:
    """The tree and every entry of a commit's listing have the commit's format; anything else is GitHub's fault
    (`upstream_error`), never a conflict of the person's content."""
    head = "c" * 64
    blob = gitobj.blob_sha(b"x\n", gitobj.SHA256)
    good = [{"path": "a", "mode": "100644", "type": "blob", "sha": blob}]
    tree = gitobj.build_tree({"a": ("100644", blob)}, gitobj.SHA256)  # the tree the entries make (`listing_root`)
    client: Any = TreeAnswers(tree, good)
    assert asyncio.run(merge_base.tree_files(client, REPO, head)) == {"a": ("100644", blob)}
    assert asyncio.run(commit._parent_files(client, REPO, head)) == (tree, {"a": ("100644", blob)})
    for wrong in (TreeAnswers("d" * 40, good), TreeAnswers(tree, [{**good[0], "sha": gitobj.blob_sha(b"x\n")}])):
        with pytest.raises(GitHubError, match="invalid_response"):
            asyncio.run(merge_base.tree_files(cast(Any, wrong), REPO, head))
        with pytest.raises(GitHubError, match="invalid_response"):
            asyncio.run(commit._parent_files(cast(Any, wrong), REPO, head))
    # with the repository's format of the operation's anchor: a commit of the other format from a separate answer of
    # GitHub (a merge base, a replayed commit, a pull request's base) is refused before it is read
    sha256 = gitobj.SHA256
    assert asyncio.run(merge_base.tree_files(client, REPO, head, sha256)) == {"a": ("100644", blob)}
    assert asyncio.run(commit._parent_files(client, REPO, head, sha256)) == (tree, {"a": ("100644", blob)})
    with pytest.raises(GitHubError, match="invalid_response"):
        asyncio.run(merge_base.tree_files(client, REPO, "c" * 40, sha256))
    with pytest.raises(GitHubError, match="invalid_response"):
        asyncio.run(commit._parent_files(client, REPO, "c" * 40, sha256))
    # Review 2 of #2313: the parent's tree is the one its listed entries make, an explicit empty subtree included
    empty = {"path": "e", "mode": "040000", "type": "tree", "sha": gitobj.EMPTY_TREES[sha256]}
    kept = gitobj.tree_sha([("100644", "a", blob), (gitobj.TREE_MODE, "e", empty["sha"])], sha256)
    with_empty: Any = TreeAnswers(kept, [*good, empty])
    assert asyncio.run(commit._parent_files(with_empty, REPO, head)) == (kept, {"a": ("100644", blob)})
    with pytest.raises(GitHubError, match="invalid_response"):  # a tree of the same format the entries do not make
        asyncio.run(commit._parent_files(cast(Any, TreeAnswers(kept, good)), REPO, head))


class BlobStore:
    """A client that serves `contents` by blob ID and answers a created blob with `answer(content)`."""

    def __init__(self, contents: dict[str, bytes], answer: Callable[[bytes], str]) -> None:
        self.contents, self.answer = contents, answer

    def holds(self, *_: Any) -> bool:
        return True  # nothing to fetch: `request` gives every content

    async def request(self, method: str, path: str, body: Any = None, **_: Any) -> Any:
        if method == "POST":
            return SimpleNamespace(data={"sha": self.answer(base64.b64decode(body["content"]))})
        content = self.contents[path.rsplit("/", 1)[1]]
        return SimpleNamespace(data={"encoding": "base64", "content": base64.b64encode(content).decode()})


def test_a_replayed_text_merge_is_checked_in_the_repository_s_format() -> None:
    """`rebase._merged` names the merged text by its SHA-256 (the text goes inline into the tree, ADR-809); when GitHub
    refuses the text inline, it goes as a blob, and a 40-digit answer for it is `tree_mismatch`, whatever length GitHub
    chose - before any commit is written."""

    def blob256(data: bytes) -> str:
        return gitobj.blob_sha(data, gitobj.SHA256)

    base, ours, theirs = b"1\n2\n3\n4\n5\n", b"ONE\n2\n3\n4\n5\n", b"1\n2\n3\n4\nFIVE\n"
    contents = {blob256(text): text for text in (base, ours, theirs)}
    labels = merge3.Labels(head="main", base="work")

    def files(text: bytes) -> dict[str, tuple[str, str]]:
        return {"f": ("100644", blob256(text))}

    reads = rebase._Reads(cast(Any, BlobStore(contents, gitobj.blob_sha)), REPO)
    run = asyncio.run(rebase._merged(reads, labels, files(base), files(ours), files(theirs), fmt=gitobj.SHA256))
    result, conflicts, texts = run
    merged = b"ONE\n2\n3\n4\nFIVE\n"
    assert (result["f"][1], conflicts, texts) == (blob256(merged), [], {blob256(merged): merged})

    class InlineRefused(BlobStore):
        """GitHub refuses the tree with a text inline and stores the text's blob under a 40-digit SHA."""

        async def request(self, method: str, path: str, body: Any = None, **kw: Any) -> Any:
            if path.endswith("/git/trees"):
                raise GitHubError("unprocessable", status=422)
            return await super().request(method, path, body, **kw)

    entries = [{"path": "f", "mode": "100644", "type": "blob", "sha": blob256(merged)}]

    async def read(sha: str) -> bytes:
        return texts[sha]

    client = cast(Any, InlineRefused(contents, gitobj.blob_sha))
    with pytest.raises(OperationFailed) as failed:
        asyncio.run(commit.upload_tree(client, REPO, "t" * 64, entries, new=texts, read=read, tree_sha="u" * 64))
    assert failed.value.code == "tree_mismatch"


def test_a_bundle_of_a_head_and_a_base_of_two_formats_is_an_invalid_answer(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One repository has one object format: a base GitHub answers with 40 digits for a SHA-256 head is refused in the
    pre-check (`upstream_error`) before anything is fetched."""
    github = start_github(world=sha256_world())
    real = bundle._resolve

    async def resolve(client: Any, name: str, ref: str) -> str:
        return "a" * 40 if ref == "feature" else await real(client, name, ref)

    monkeypatch.setattr(bundle, "_resolve", resolve)

    async def body(r: R10) -> None:
        sid = await r.session()
        op = await r.run(sid, "github.bundle", {"repo": REPO, "ref": "main", "base": "feature"})
        assert refused(op) == "upstream_error"
        assert not any(line.endswith("git-upload-pack") for line in r.journal())

    run10(store_dsn, github, tmp_path, body)


def test_the_double_refuses_a_fetch_in_another_object_format(start_github: Any) -> None:
    """As git does: a SHA-1 fetch (or one that names no format) of a SHA-256 repository is refused."""
    github = start_github(world=sha256_world())
    main = repo(github).refs["refs/heads/main"]
    auth = base64.b64encode(f"x-access-token:{TOKEN}".encode()).decode()
    headers = {"Git-Protocol": "version=2", "Authorization": f"Basic {auth}"}
    path = f"/{REPO}.git/git-upload-pack"
    wants = gitwire.pkt(f"want {main}\n".encode()) + gitwire.pkt(b"done\n") + gitwire.FLUSH
    for named in (gitwire.pkt(b"object-format=sha1\n"), b""):
        body = gitwire.pkt(b"command=fetch\n") + named + gitwire.DELIM + wants
        answer = github.control.request("POST", path, body, headers)
        assert answer.status == 200
        assert answer.body == gitpack.error("upload-pack: mismatched object format")
    served = github.control.request("POST", path, gitwire.fetch_request([main]), headers)
    assert served.body.startswith(gitwire.pkt(b"packfile\n"))


def test_merge_base_merge_commit_and_push_of_a_sha256_repository(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    """`github.merge_base` - the guest takes the import of only the changes, its expected blobs in SHA-256, so a file
    the merge leaves alone is not written again - the merge commit with both parents and its push. The workspace holds
    the checkout of `main`, not the pull request's head: the workspace protection accepts it as the state the checkout
    remembered (its SHA-256 digest)."""
    data = merge_world()
    data["repositories"][0]["object_format"] = "sha256"
    github = start_github(world=data)
    head = repo(github).refs["refs/heads/feature"]
    tip = advance(github, "main", {APP: "x = 3\n", "docs/new.md": "new\n"})
    assert len(tip) == 64

    async def body(r: R10) -> None:
        sid = await r.session()
        checkout = await r.run(sid, "github.checkout", {"repo": REPO, "ref": "main"})
        assert checkout.state == "succeeded", checkout.answer
        untouched = (r.guest.work(sid) / "repos" / "octo-org" / "hello" / README).stat().st_ino
        op = await r.run(sid, "github.merge_base", {"repo": REPO, "number": 1})
        assert op.state == "succeeded", op.answer
        assert r.guest.changes == [(sid, "repos/octo-org/hello")]
        assert (r.guest.work(sid) / "repos" / "octo-org" / "hello" / README).stat().st_ino == untouched
        assert op.result is not None
        assert SCHEMAS.errors("ops/github.merge_base.result.json", op.result) == []
        assert (op.result["head_sha"], op.result["base_sha"]) == (head, tip)
        assert op.result["conflicts"] == [{"path": APP, "kind": "content"}]
        root = r.guest.work(sid) / "repos" / "octo-org" / "hello"
        assert (root / "docs" / "new.md").read_text() == "new\n"
        (root / APP).write_text("x = 4\n")
        params = {"repo": REPO, "branch": "feature", "message": "Merge main into feature.", "merge": True}
        merged = await r.run(sid, "github.commit", params)
        assert merged.state == "succeeded", merged.answer
        assert merged.result is not None
        merge = merged.result["commit_sha"]
        assert repo(github).objects.commit(merge).parents == (head, tip)
        pushed = await r.run(sid, "github.push", {"repo": REPO, "branch": "feature", "commit_sha": merge})
        assert pushed.state == "succeeded", pushed.answer
        assert repo(github).refs["refs/heads/feature"] == merge
        again = await r.run(sid, "github.merge_base", {"repo": REPO, "number": 1})
        assert again.result is not None
        assert again.result["up_to_date"] is True

    run10(store_dsn, github, tmp_path, body)


def test_rebase_of_an_own_fork_branch_of_a_sha256_repository(store_dsn: str, start_github: Any, tmp_path: Path) -> None:
    """`github.rebase` replays the task's commit onto the moved upstream: both changed different lines of the README,
    so the replay merges its text and checks GitHub's blob and tree against SHA-256 values of its own."""
    data = reader_world()
    data["repositories"][0]["object_format"] = "sha256"
    github = start_github(world=data)

    upstream(github, {README: "one\ntwo\nthree\nfour\nfive\n"})

    async def body(r: R10) -> None:
        sid = await r.session()
        made = await r.run(sid, "github.create_branch", {"repo": REPO, "branch": "work", "from": "main"})
        assert made.state == "succeeded", made.answer
        checkout = await r.run(sid, "github.checkout", {"repo": REPO})
        assert checkout.state == "succeeded", checkout.answer
        (r.guest.work(sid) / "repos" / "octo-org" / "hello" / README).write_text("ONE\ntwo\nthree\nfour\nfive\n")
        committed = ok(
            await r.run(sid, "github.commit", {"repo": REPO, "branch": "work", "message": "Change."}), "github.commit"
        )
        mine = committed["commit_sha"]
        ok(await r.run(sid, "github.push", {"repo": REPO, "branch": "work", "commit_sha": mine}), "github.push")
        tip = upstream(github, {README: "one\ntwo\nthree\nfour\nFIVE\n"})
        rebased = ok(
            await r.run(sid, "github.rebase", {"repo": FORK, "branch": "work", "onto": "main"}), "github.rebase"
        )
        assert (rebased["old_sha"], rebased["base_sha"], rebased["commits"]) == (mine, tip, 1)
        fork = github.double.world.repo("octo-user", "hello-mine")
        assert fork is not None
        assert len(rebased["new_sha"]) == 64
        assert fork.objects.commit(rebased["new_sha"]).parents == (tip,)
        assert fork.verification(rebased["new_sha"]).verified is True
        files = fork.objects.files(fork.objects.commit(rebased["new_sha"]).tree)
        assert fork.objects.blob(files[README].sha) == b"ONE\ntwo\nthree\nfour\nFIVE\n"

    run10(store_dsn, github, tmp_path, body, allowed=(REPO, FORK), token=READER)
