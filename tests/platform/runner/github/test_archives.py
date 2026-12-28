"""U-RUN-github: the plain tar of a commit (`agent_runner.github.archives`, ADR-370 addendum of 2026-12-26): from one
fetch over the Git protocol, the same tar as from GitHub's archive, every content under the ID the commit names, and
GitHub's tarball only where the protocol does not give the commit."""

from __future__ import annotations

import asyncio
import io
import shutil
import subprocess
import tarfile
from pathlib import Path
from typing import Any

import httpx
import pytest

from agent_doubles.github import gitpack
from agent_doubles.github.objects import TreeEntry
from agent_runner.github import archives, gitdata, gitobj, gitsend, objects, tarsafe
from agent_runner.github.client import GitHubClient, GitHubError

from .test_gitdata import Served

Member = tuple[bytes, int, bytes | None]


def members(tar: Path) -> dict[str, Member]:
    """Every member of a plain tar by its path: the type, the permission bits and a file's content."""
    found: dict[str, Member] = {}
    with tarfile.open(tar) as archive:
        for item in archive:
            reader = archive.extractfile(item) if item.isreg() else None
            found[item.name] = (item.type, item.mode, None if reader is None else reader.read())
    return found


def plain(served: Served, sha: str, tmp_path: Path) -> tuple[archives.Archive, bool]:
    """`archives.plain` of `sha`; whether its listing is kept afterwards."""

    async def main(github: GitHubClient) -> tuple[archives.Archive, bool]:
        found = await archives.plain(github, "o/r", sha, tmp_path / "x.tar")
        return found, await gitdata.kept(github, "o/r", sha) is not None

    return served.ask(main)


def files(served: Served) -> str:
    """A commit with an executable, a content at two paths, a link, a submodule, protected names and an empty file."""
    store = served.store
    one, empty = store.put_blob(b"one\n"), store.put_blob(b"")
    inner = store.put_tree([TreeEntry("x.py", gitobj.FILE_MODE, one), TreeEntry("empty", gitobj.FILE_MODE, empty)])
    entries = [
        TreeEntry(".claude", gitobj.TREE_MODE, inner),
        TreeEntry("AGENTS.md", gitobj.FILE_MODE, one),
        TreeEntry("dir", gitobj.TREE_MODE, inner),
        TreeEntry("link", gitobj.LINK_MODE, one),
        TreeEntry("run", gitobj.EXEC_MODE, one),
    ]
    return served.commit(tree=store.put_tree(entries))


@pytest.mark.parametrize("fmt", [gitobj.SHA1, gitobj.SHA256])
def test_the_files_of_a_commit_come_with_one_fetch(tmp_path: Path, fmt: str) -> None:
    served = Served(fmt)
    sha = files(served)
    found, kept = plain(served, sha, tmp_path)
    assert members(found.path) == {
        "dir": (tarfile.DIRTYPE, 0o700, None),
        "dir/x.py": (tarfile.REGTYPE, 0o600, b"one\n"),
        "dir/empty": (tarfile.REGTYPE, 0o600, b""),
        "run": (tarfile.REGTYPE, 0o700, b"one\n"),
    }
    assert found.stats == tarsafe.Stats(files=3, dirs=1, bytes=8, skipped=5)  # `.claude` with its two files
    assert (kept, served.rest, len(served.sent)) == (True, [], 1)
    assert sorted(path.name for path in tmp_path.iterdir()) == ["x.tar"]


def test_a_commit_without_files_is_an_empty_tar(tmp_path: Path) -> None:
    served = Served()
    found, _kept = plain(served, served.commit(tree=served.store.put_tree([])), tmp_path)
    assert members(found.path) == {}


def tarball(content: bytes) -> bytes:
    """GitHub's archive of a repository with the one file `a`."""
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w:gz") as archive:
        info = tarfile.TarInfo("o-r-1/a")
        info.size = len(content)
        archive.addfile(info, io.BytesIO(content))
    return raw.getvalue()


def pack_of(served: Served, sha: str, *, blobs_first: bool = False, without: str = "") -> bytes:
    """The pack of `sha` with its blobs before its trees, or without the objects of one kind."""
    kinds = {"commit": 0, "tree": 1, "blob": 2}
    found = [(kind, name) for name, kind in gitpack.reachable(served.store, [sha]) if kind != without]
    found.sort(key=lambda item: kinds[item[0]], reverse=blobs_first)
    return gitsend.pack([(kind, gitpack._payload(served.store, name, kind)) for kind, name in found])


def test_the_order_of_a_pack_does_not_matter(tmp_path: Path) -> None:
    served = Served()
    sha = files(served)
    first, _kept = plain(served, sha, tmp_path)
    expected = members(first.path)
    raw = gitpack.answer(pack_of(served, sha, blobs_first=True))
    served.raw = lambda _body: raw
    found, _kept = plain(served, sha, tmp_path)
    assert members(found.path) == expected
    assert served.rest == []


@pytest.mark.parametrize("case", ["refused", "no pack", "blob", "tree", "commit", "too large", "bomb"])
def test_what_the_protocol_does_not_give_comes_as_github_s_tarball(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    served = Served(rest=lambda _path: httpx.Response(200, content=tarball(b"from the archive\n")))
    sha = files(served)
    raw = {"refused": gitpack.error("upload-pack: not our ref"), "no pack": b"0000"}.get(case)
    if case in {"blob", "tree", "commit"}:
        raw = gitpack.answer(pack_of(served, sha, without=case))
    if case == "too large":
        raw = gitpack.answer(gitsend.pack([("blob", bytes(1 << 20))])) + bytes(1 << 15)
        monkeypatch.setattr(archives, "ARCHIVE_LIMIT", 1 << 15)
    if case == "bomb":
        monkeypatch.setattr(archives, "UNPACKED_LIMIT", 100)
    served.raw = lambda _body: raw
    found, kept = plain(served, sha, tmp_path)
    assert members(found.path) == {"a": (tarfile.REGTYPE, 0o600, b"from the archive\n")}
    assert (kept, served.rest) == (False, [f"/repos/o/r/tarball/{sha}"])


def test_too_much_content_or_an_unsafe_path_is_left_to_github_s_archive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """GitHub leaves the files with `export-ignore` out of its archive, so that one may pass where the commit does not;
    `tarsafe.repack` judges it by the same limits."""
    served = Served()
    odd = served.store.put_tree([TreeEntry("a\\b", gitobj.FILE_MODE, served.store.put_blob(b"x"))])
    large, unsafe = files(served), served.commit(tree=odd)
    with pytest.raises(GitHubError):
        plain(served, unsafe, tmp_path)
    monkeypatch.setattr(archives, "CONTENT_LIMITS", tarsafe.Limits(max_bytes=7, max_entries=100))
    with pytest.raises(GitHubError):
        plain(served, large, tmp_path)
    assert served.rest == [f"/repos/o/r/tarball/{unsafe}", f"/repos/o/r/tarball/{large}"]


@pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
def test_the_tar_is_the_one_of_github_s_archive(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Against the real `git`: the pack of `git upload-pack`, deltas included, gives the tar `tarsafe.repack` makes of
    `git archive`, which GitHub's tarball is - with a submodule, whose directory is empty in both."""

    def git(*args: str, data: bytes | None = None, **env: Any) -> bytes:
        done = subprocess.run(["git", *args], cwd=repo, input=data, check=True, capture_output=True, **env)
        return bytes(done.stdout)

    repo = tmp_path / "r"
    repo.mkdir()
    git("init", "-q", "-b", "main", ".")
    for index in range(40):
        path = repo / f"d{index % 5}" / f"e{index}" / f"f{index}.txt"
        path.parent.mkdir(parents=True)
        path.write_text("".join(f"line {number}\n" for number in range(200 + index)))
    (repo / "run.sh").write_text("echo\n")
    (repo / "run.sh").chmod(0o755)
    (repo / "CLAUDE.md").write_text("x\n")
    (repo / "link").symlink_to("run.sh")
    git("add", "-A")
    git("update-index", "--add", "--cacheinfo", f"160000,{'a' * 40},vendor")
    git("-c", "user.name=A", "-c", "user.email=a@example.com", "commit", "-q", "-m", "m")
    git("repack", "-adq")
    sha = git("rev-parse", "HEAD").decode().strip()
    archive = tmp_path / "a.tar.gz"
    git("archive", "--format=tar.gz", "--prefix=top/", "-o", str(archive), "HEAD")
    with archive.open("rb") as source, (tmp_path / "b.tar").open("wb") as target:
        stats = tarsafe.repack(source, target, limits=archives.CONTENT_LIMITS)
    served = Served()
    monkeypatch.setenv("GIT_PROTOCOL", "version=2")
    served.raw = lambda body: git("upload-pack", "--stateless-rpc", ".", data=body)
    found, _kept = plain(served, sha, tmp_path)
    assert served.rest == []
    assert members(found.path) == members(tmp_path / "b.tar")
    assert found.stats == stats


def test_a_content_under_another_name_is_not_taken(tmp_path: Path) -> None:
    """A pack that holds another content in place of one the commit names does not make the tar."""
    served = Served(rest=lambda _path: httpx.Response(404, json={}))
    sha = files(served)
    kept = [(kind, name) for name, kind in gitpack.reachable(served.store, [sha])]
    objects_of = [(kind, gitpack._payload(served.store, name, kind)) for kind, name in kept]
    forged = gitsend.pack([(kind, b"two\n" if data == b"one\n" else data) for kind, data in objects_of])
    served.raw = lambda _body: gitpack.answer(forged)
    with pytest.raises(Exception, match="not_found"):
        plain(served, sha, tmp_path)


def test_the_work_is_done_outside_the_event_loop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    served = Served()
    sha = files(served)
    real = archives._laid

    def laid(*args: Any) -> Any:
        with pytest.raises(RuntimeError):
            asyncio.get_running_loop()
        return real(*args)

    monkeypatch.setattr(archives, "_laid", laid)
    plain(served, sha, tmp_path)
    assert objects.CONTENT_LIMIT <= archives.UNPACKED_LIMIT
