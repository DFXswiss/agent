"""U-RUN-contexts (git): a checkpoint keeps only what git does not hold - the reduction, the `.gitignore` rules, the
encrypted blob copies and the expansion on restore (HOT-37, ADR-111 section 1)."""

from __future__ import annotations

import io
import json
import os
import tarfile
from pathlib import Path

import pytest

from agent_runner.contexts import archive, gitpart
from agent_runner.contexts.gitpart import Blobs, ignored, parse_ignore
from agent_runner.contexts.gittree import Base, decode, encode
from agent_runner.github import gitobj, tarsafe

from .kit import archive as context_archive

LIMITS = archive.limits_for(64 * 1024 * 1024, 64 * 1024 * 1024)
REPO = "repos/example-org/example-repo"
COMMIT = "a" * 40
COMMITTED = {
    "README.md": b"# readme\n",
    "src/app.py": b"print('app')\n",
    "src/lib/util.py": b"def util():\n    return 1\n",
    ".gitignore": b"node_modules/\n*.log\n/build\n!keep.log\n",
    "docs/big.bin": os.urandom(3 * gitpart.PIECE + 17),
}


def base(files: dict[str, bytes] | None = None) -> Base:
    found = COMMITTED if files is None else files
    return Base(
        REPO, "example-org/example-repo", COMMIT, "main", {path: gitobj.blob_sha(data) for path, data in found.items()}
    )


def blobs(tmp_path: Path, limit: int = 1 << 30) -> Blobs:
    return Blobs(tmp_path / "blobs", gitpart.blob_key(b"k" * 32), limit)


def write(tmp_path: Path, name: str, work: dict[str, bytes]) -> Path:
    path = tmp_path / name
    path.write_bytes(context_archive(work=work))
    return path


def members(path: Path) -> dict[str, bytes | None]:
    found: dict[str, bytes | None] = {}
    with path.open("rb") as source:
        for entry in tarsafe.entries(source, limits=LIMITS, links="symlinks"):
            found[entry.path] = None if entry.reader is None else gitpart._read(entry.reader, entry.size)
    return found


def workspace(*dropped: str) -> dict[str, bytes]:
    """The workspace of the committed files, without `dropped` (paths in the repository)."""
    return {f"{REPO}/{path}": data for path, data in COMMITTED.items() if path not in dropped}


def test_a_clean_pushed_workspace_leaves_only_transcript_and_reference(tmp_path: Path) -> None:
    """HOT-37 acceptance: the checkpoint of a session whose workspace equals its pushed commit holds the transcript
    and the reference, no file of the repository."""
    source = write(tmp_path, "full.tar", workspace())
    target = tmp_path / "reduced.tar"
    store = blobs(tmp_path)
    measured = gitpart.reduce(source, target, [base()], store, LIMITS)
    found = members(target)
    assert [path for path in found if path.startswith("work/") and found[path] is not None] == []
    assert list(found)[:2] == ["context.json", "git.json"]
    reference = json.loads(found["git.json"] or b"")
    assert reference == {
        "v": 1,
        "repos": [
            {
                "dir": REPO,
                "repo": "example-org/example-repo",
                "commit": COMMIT,
                "branch": "main",
                "files": dict(sorted(base().files.items())),
                "deleted": [],
            }
        ],
    }
    assert (measured.git_files, measured.stored_files, measured.stored_bytes) == (5, 0, 0)
    assert measured.workspace_bytes == sum(map(len, COMMITTED.values()))
    assert "stored_bytes=0" in measured.line()
    # no content of a committed file is in the archive that is sealed and uploaded
    raw = target.read_bytes()
    for data in COMMITTED.values():
        assert data not in raw
    # the device keeps them, encrypted
    for data in COMMITTED.values():
        sha = gitobj.blob_sha(data)
        assert store.has(sha)
        assert data[:16] not in store.path(sha).read_bytes()


def test_only_changes_new_files_and_deletions_are_kept(tmp_path: Path) -> None:
    changed = b"print('changed')\n"
    work = workspace("README.md")
    work[f"{REPO}/src/app.py"] = changed
    work[f"{REPO}/new/file.txt"] = b"new\n"
    work[f"{REPO}/node_modules/pkg/index.js"] = b"module\n"
    work[f"{REPO}/debug.log"] = b"log\n"
    work[f"{REPO}/keep.log"] = b"kept\n"
    work[f"{REPO}/build/out.o"] = b"\0\1"
    work["notes.txt"] = b"outside the repository\n"
    source = write(tmp_path, "full.tar", work)
    target = tmp_path / "reduced.tar"
    measured = gitpart.reduce(source, target, [base()], blobs(tmp_path), LIMITS)
    files = {path: data for path, data in members(target).items() if data is not None and path.startswith("work/")}
    assert files == {
        f"work/{REPO}/src/app.py": changed,
        f"work/{REPO}/new/file.txt": b"new\n",
        f"work/{REPO}/keep.log": b"kept\n",
        "work/notes.txt": b"outside the repository\n",
    }
    reference = json.loads(members(target)["git.json"] or b"")
    assert reference["repos"][0]["deleted"] == ["README.md"]
    assert (measured.ignored_files, measured.git_files) == (3, 3)
    assert measured.stored_bytes == sum(map(len, files.values()))


def test_an_executable_file_and_a_workspace_without_known_commit_are_kept(tmp_path: Path) -> None:
    source = tmp_path / "full.tar"
    out = io.BytesIO()
    data = context_archive(work=workspace())
    with (
        tarfile.open(fileobj=io.BytesIO(data)) as original,
        tarfile.open(fileobj=out, mode="w", format=tarfile.PAX_FORMAT) as written,
    ):
        for member in original.getmembers():
            if member.name.endswith("src/app.py"):
                member.mode = 0o755
            written.addfile(member, original.extractfile(member) if member.isfile() else None)
    source.write_bytes(out.getvalue())
    target = tmp_path / "reduced.tar"
    gitpart.reduce(source, target, [base()], blobs(tmp_path), LIMITS)
    assert members(target)[f"work/{REPO}/src/app.py"] == COMMITTED["src/app.py"]
    # another directory than the known one stays whole
    other = Base("repos/other/repo", "other/repo", COMMIT, None, base().files)
    measured = gitpart.reduce(
        write(tmp_path, "w.tar", workspace()), tmp_path / "r2.tar", [other], blobs(tmp_path), LIMITS
    )
    assert (measured.git_files, measured.repos) == (0, 0)
    assert "git.json" not in members(tmp_path / "r2.tar")


def test_the_reduced_archive_passes_inspect_and_expands_to_the_workspace(tmp_path: Path) -> None:
    work = workspace("README.md")
    work[f"{REPO}/src/app.py"] = b"changed\n"
    source = write(tmp_path, "full.tar", work)
    reduced, full = tmp_path / "reduced.tar", tmp_path / "expanded.tar"
    store = blobs(tmp_path)
    gitpart.reduce(source, reduced, [base()], store, LIMITS)
    with reduced.open("rb") as handle:
        checked = archive.inspect(handle, LIMITS)
    assert checked.git is True
    with source.open("rb") as handle:
        assert archive.inspect(handle, LIMITS).git is False
    expanded = gitpart.expand(reduced, full, store, LIMITS)
    assert expanded is not None
    assert expanded.pending == []
    assert [item.commit for item in expanded.bases] == [COMMIT]
    assert expanded.git_files == 3
    restored = {path: data for path, data in members(full).items() if data is not None and path.startswith("work/")}
    assert restored == {f"work/{path}": data for path, data in work.items()}
    assert "git.json" not in members(full)
    with full.open("rb") as handle:
        assert archive.inspect(handle, LIMITS).git is False
    # an archive without git.json is complete as it is
    assert gitpart.expand(source, tmp_path / "none.tar", store, LIMITS) is None


def test_without_the_committed_files_on_the_device_the_changes_wait_aside(tmp_path: Path) -> None:
    work = workspace("README.md")
    work[f"{REPO}/src/app.py"] = b"changed\n"
    reduced, full = tmp_path / "reduced.tar", tmp_path / "expanded.tar"
    gitpart.reduce(write(tmp_path, "full.tar", work), reduced, [base()], blobs(tmp_path), LIMITS)
    elsewhere = Blobs(tmp_path / "other", gitpart.blob_key(b"k" * 32), 1 << 30)  # another device
    expanded = gitpart.expand(reduced, full, elsewhere, LIMITS)
    assert expanded is not None
    assert expanded.bases == []
    assert expanded.pending == [gitpart.Pending(REPO, "example-org/example-repo", COMMIT, "main")]
    restored = {path: data for path, data in members(full).items() if data is not None}
    assert restored[f"work/{gitpart.PENDING}/{REPO}/src/app.py"] == b"changed\n"
    assert restored[f"work/{gitpart.PENDING}/{REPO}.deleted"] == b"README.md\n"
    assert not any(path.startswith(f"work/{REPO}/") for path in restored)


def test_blobs_are_encrypted_checked_and_evicted(tmp_path: Path) -> None:
    store = blobs(tmp_path, limit=10 * 1024)
    data = os.urandom(2 * gitpart.PIECE + 5)
    sha = gitobj.blob_sha(data)
    store.put(sha, io.BytesIO(data), len(data))
    assert store.size(sha) == len(data)
    assert b"".join(store.pieces(sha, len(data))) == data
    assert stat_mode(store.root) == 0o700
    with pytest.raises(ValueError, match="blob content"):
        store.put(gitobj.blob_sha(b"x"), io.BytesIO(b"y"), 1)
    with pytest.raises(gitpart.BlobMissing):
        list(Blobs(store.root, gitpart.blob_key(b"z" * 32), 1).pieces(sha, len(data)))
    with pytest.raises(gitpart.BlobMissing):
        list(store.pieces(gitobj.blob_sha(b"absent"), 6))
    empty = gitobj.blob_sha(b"")
    store.put(empty, io.BytesIO(b""), 0)
    assert (store.size(empty), b"".join(store.pieces(empty, 0))) == (0, b"")
    assert store.size("b" * 40) is None
    with pytest.raises(ValueError, match="blob sha"):
        store.path("not-a-sha")
    os.utime(store.path(sha), (1, 1))
    assert store.evict() == 1  # the least recently used one goes first
    assert not store.has(sha)
    assert store.has(empty)
    assert Blobs(tmp_path / "nothing", b"k" * 32, 0).evict() == 0


def stat_mode(path: Path) -> int:
    return path.stat().st_mode & 0o777


@pytest.mark.parametrize(
    ("patterns", "path", "expected"),
    [
        ("*.log\n", "a/b/debug.log", True),
        ("*.log\n!keep.log\n", "keep.log", False),
        ("/build\n", "build/x.o", True),
        ("/build\n", "src/build/x.o", False),
        ("build/\n", "src/build/x.o", True),
        ("build/\n", "build", False),
        ("docs/**/*.md\n", "docs/a/b/c.md", True),
        ("**/tmp\n", "a/tmp/x", True),
        ("a/**\n", "a/b/c", True),
        ("# comment\n\n  \n", "x", False),
        ("node_modules/\n!node_modules/keep.js\n", "node_modules/keep.js", True),
        ("f[ab].txt\n", "fa.txt", True),
        ("f[!ab].txt\n", "fa.txt", False),
        ("\\#hash\n", "#hash", True),
        ("trailing\\ \n", "trailing ", True),
        ("[unclosed\n", "[unclosed", True),
        ("?.c\n", "x.c", True),
        ("/\n", "x", False),
    ],
)
def test_gitignore_rules(patterns: str, path: str, expected: bool) -> None:
    assert ignored(parse_ignore(patterns, ""), path) is expected


def test_nested_gitignore_files_decide_below_their_directory(tmp_path: Path) -> None:
    rules = gitpart._ordered({".gitignore": "*.tmp\n", "sub/.gitignore": "!keep.tmp\nlocal\n"})
    assert ignored(rules, "a.tmp")
    assert not ignored(rules, "sub/keep.tmp")
    assert ignored(rules, "sub/local")
    assert not ignored(rules, "local")


def test_a_tracked_file_in_an_ignored_directory_stays(tmp_path: Path) -> None:
    files = {"build/keep.txt": b"tracked\n", ".gitignore": b"build/\n"}
    work = {f"{REPO}/{path}": data for path, data in files.items()}
    work[f"{REPO}/build/keep.txt"] = b"changed but tracked\n"
    work[f"{REPO}/build/out.o"] = b"\0"
    reduced = tmp_path / "reduced.tar"
    measured = gitpart.reduce(write(tmp_path, "full.tar", work), reduced, [base(files)], blobs(tmp_path), LIMITS)
    found = members(reduced)
    assert found[f"work/{REPO}/build/keep.txt"] == b"changed but tracked\n"
    assert f"work/{REPO}/build/out.o" not in found
    assert measured.ignored_files == 1


@pytest.mark.parametrize(
    "broken",
    [
        b"[]",
        b'{"v": 2, "repos": []}',
        b'{"v": 1, "repos": [1]}',
        b'{"v": 1, "repos": [{"dir": "../x", "repo": "r", "commit": "' + b"a" * 40 + b'", "branch": null,'
        b' "files": {}, "deleted": []}]}',
        b'{"v": 1, "repos": [{"dir": "d", "repo": "r", "commit": "x", "branch": null, "files": {}, "deleted": []}]}',
        b'{"v": 1, "repos": [{"dir": "d", "repo": "r", "commit": "' + b"a" * 40 + b'", "branch": 1,'
        b' "files": {}, "deleted": []}]}',
        b'{"v": 1, "repos": [{"dir": "d", "repo": "r", "commit": "' + b"a" * 40 + b'", "branch": null,'
        b' "files": {".git/x": "' + b"b" * 40 + b'"}, "deleted": []}]}',
        b'{"v": 1, "repos": [{"dir": "d", "repo": "r", "commit": "' + b"a" * 40 + b'", "branch": null,'
        b' "files": {"x": "nosha"}, "deleted": []}]}',
        b'{"v": 1, "repos": [{"dir": "d", "repo": "r", "commit": "' + b"a" * 40 + b'", "branch": null,'
        b' "files": {}, "deleted": ["gone"]}]}',
        b'{"v": 1, "repos": [{"dir": "d", "repo": "r", "commit": "' + b"a" * 40 + b'", "branch": null,'
        b' "files": [], "deleted": []}]}',
    ],
)
def test_a_broken_git_reference_is_refused(tmp_path: Path, broken: bytes) -> None:
    data = context_archive(work={"notes.txt": b"x"})
    out = io.BytesIO()
    with (
        tarfile.open(fileobj=io.BytesIO(data)) as original,
        tarfile.open(fileobj=out, mode="w", format=tarfile.PAX_FORMAT) as written,
    ):
        for index, member in enumerate(original.getmembers()):
            if index == 1:
                info = tarfile.TarInfo("git.json")
                info.size = len(broken)
                written.addfile(info, io.BytesIO(broken))
            written.addfile(member, original.extractfile(member) if member.isfile() else None)
    with pytest.raises(archive.ArchiveInvalid, match="context_invalid"):
        archive.inspect(io.BytesIO(out.getvalue()), LIMITS)


def test_the_stored_tree_round_trips() -> None:
    files = {"b": "1" * 40, "a": "2" * 40}
    assert decode(encode(files)) == files
    with pytest.raises(ValueError, match="git tree"):
        decode(encode({"a": 1}))  # type: ignore[dict-item]
