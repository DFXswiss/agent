"""U-RUN-contexts (git): a checkpoint holds no workspace - the hub stores no copies of code (rule E-67, ADR-072
addendum 2026-12-12): `strip` leaves every workspace member of an older guest's archive out, writes the reference of
the repositories and counts what git does not hold; a checkpoint sealed before (`git.json` v1) still expands from the
encrypted blob copies and never loses work for a missing blob (HOT-37, ADR-111 section 1)."""

from __future__ import annotations

import io
import json
import os
import tarfile
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import pytest

from agent_runner.contexts import archive, gitpart, restore
from agent_runner.contexts.gitpart import Blobs, Reference, Unsaved
from agent_runner.contexts.gittree import Base, decode, encode
from agent_runner.github import gitobj, tarsafe

from .kit import CONVERSATION, TURN, context_json
from .kit import archive as context_archive

LIMITS = archive.limits_for(64 * 1024 * 1024, 64 * 1024 * 1024)
REPO = "repos/example-org/example-repo"
COMMIT = "a" * 40
HEAD = "c" * 40
COMMITTED = {
    "README.md": b"# readme\n",
    "src/app.py": b"print('app')\n",
    "src/lib/util.py": b"def util():\n    return 1\n",
    ".gitignore": b"node_modules/\n*.log\n/build\n.env\n",
    "docs/big.bin": os.urandom(3 * gitpart.PIECE + 17),
}
REFERENCE = Reference(REPO, "example-org/example-repo", "main", COMMIT)


def base(files: dict[str, bytes] | None = None) -> Base:
    found = COMMITTED if files is None else files
    shas = {path: gitobj.blob_sha(data) for path, data in found.items()}
    return Base(REPO, "example-org/example-repo", COMMIT, "main", shas)


def tree(files: dict[str, bytes] | None = None) -> dict[str, dict[str, str]]:
    return {REPO: dict(base(files).files)}


def blobs(tmp_path: Path, limit: int = 1 << 30) -> Blobs:
    return Blobs(tmp_path / "blobs", gitpart.blob_key(b"k" * 32), limit)


def write(tmp_path: Path, name: str, work: dict[str, bytes], **overrides: Any) -> Path:
    path = tmp_path / name
    path.write_bytes(context_archive(work=work, **overrides))
    return path


def rewrite(data: bytes, change: Any) -> bytes:
    """The archive `data` with `change(member)` applied to every member (it may return extra members to add after)."""
    out = io.BytesIO()
    with (
        tarfile.open(fileobj=io.BytesIO(data)) as original,
        tarfile.open(fileobj=out, mode="w", format=tarfile.PAX_FORMAT) as written,
    ):
        for member in original.getmembers():
            extra = change(member) or []
            written.addfile(member, original.extractfile(member) if member.isfile() else None)
            for info, content in extra:
                written.addfile(info, None if content is None else io.BytesIO(content))
    return out.getvalue()


def no_work(data: bytes) -> bytes:
    """The archive `data` without its `work` members: the export of a guest with `CONTEXT-NO-WORKSPACE`, or of an
    older guest that left its workspace out."""
    out = io.BytesIO()
    with (
        tarfile.open(fileobj=io.BytesIO(data)) as original,
        tarfile.open(fileobj=out, mode="w", format=tarfile.PAX_FORMAT) as written,
    ):
        for member in original.getmembers():
            if member.name != "work" and not member.name.startswith("work/"):
                written.addfile(member, original.extractfile(member) if member.isfile() else None)
    return out.getvalue()


def members(path: Path) -> dict[str, bytes | None]:
    found: dict[str, bytes | None] = {}
    with path.open("rb") as source:
        for entry in tarsafe.entries(source, limits=LIMITS, links="symlinks"):
            found[entry.path] = None if entry.reader is None else gitpart._read(entry.reader, entry.size)
    return found


def files_of(path: Path) -> dict[str, bytes]:
    return {name: data for name, data in members(path).items() if data is not None and name.startswith("work/")}


def workspace(*dropped: str) -> dict[str, bytes]:
    """The workspace of the committed files, without `dropped` (paths in the repository)."""
    return {f"{REPO}/{path}": data for path, data in COMMITTED.items() if path not in dropped}


def context_of(path: Path) -> dict[str, Any]:
    found: dict[str, Any] = json.loads(members(path)["context.json"] or b"")
    return found


# --- strip ------------------------------------------------------------------------------------------------------------


def older_guest_workspace() -> dict[str, bytes]:
    """What an older guest exports: changes, new and ignored files, rebuildable directories, files outside the
    repository and a bundle of `github.bundle`."""
    work = workspace("README.md")
    work[f"{REPO}/src/app.py"] = b"print('changed')\n"
    work[f"{REPO}/new/file.txt"] = b"new\n"
    work[f"{REPO}/.env"] = b"TOKEN=local\n"
    work[f"{REPO}/node_modules/pkg/index.js"] = b"module\n"
    work[f"{REPO}/src/__pycache__/app.pyc"] = b"\0pyc"
    work["notes.txt"] = b"outside the repository\n"
    work["node_modules/outside.js"] = b"outside the repository\n"
    work["bundles/example-org/example-repo/git.bundle"] = b"PACK-bundle"
    return work


def test_strip_leaves_every_workspace_member_of_an_older_guest_out(tmp_path: Path) -> None:
    """ADR-072 addendum 2026-12-12: whatever an older guest exports - files, directories, links -, the archive that is
    sealed and uploaded holds no member below `work/` and no byte of a workspace file; it holds the conversation, the
    reference of the repositories and the paths and counts of what git does not hold."""
    work = older_guest_workspace()

    def links(member: tarfile.TarInfo) -> list[tuple[tarfile.TarInfo, bytes | None]]:
        if member.name != "work/notes.txt":
            return []
        folder = tarfile.TarInfo("work/empty")
        folder.type, folder.mode = tarfile.DIRTYPE, 0o755
        link = tarfile.TarInfo("work/latest")
        link.type, link.linkname = tarfile.SYMTYPE, "notes.txt"
        return [(folder, None), (link, None)]

    source = tmp_path / "older.tar"
    source.write_bytes(rewrite(context_archive(work=work, workspace_omitted=2), links))
    target = tmp_path / "stripped.tar"
    measured = gitpart.strip(source, target, [REFERENCE], tree(), LIMITS)
    found = members(target)
    assert not [path for path in found if path == "work" or path.startswith("work/")]
    assert list(found)[:2] == ["context.json", "git.json"]
    assert all(path.startswith("transcript") for path in list(found)[2:])
    raw = target.read_bytes()
    for data in [*work.values(), *COMMITTED.values()]:
        assert data not in raw
    assert json.loads(found["git.json"] or b"") == {
        "v": 2,
        "repos": [{"dir": REPO, "repo": "example-org/example-repo", "branch": "main", "commit": COMMIT, "head": None}],
    }
    head = context_of(target)
    assert head["workspace"] == "none"
    assert "workspace_omitted" not in head
    assert (head["workspace_files"], head["workspace_bytes"]) == (len(work), sum(map(len, work.values())))
    assert head["unsaved"] == {
        "changed": 3,
        "deleted": 1,
        "outside": 2,  # notes.txt and the link `latest` (a link counts like a file whose content is its target)
        "unread": 2,  # the entries the older guest left out (`workspace_omitted`)
        "paths": sorted(
            [f"{REPO}/src/app.py", f"{REPO}/new/file.txt", f"{REPO}/.env", f"{REPO}/README.md", "notes.txt", "latest"]
        ),
    }
    assert measured.unsaved == gitpart.parse_unsaved(head["unsaved"])
    assert (measured.workspace_files, measured.repos) == (len(work), 1)
    assert "stored_workspace_bytes=0" in measured.line()
    assert "unsaved=8" in measured.line()
    # the runner's check of the stripped archive: no workspace, the reference, git does not hold everything
    with target.open("rb") as handle:
        checked = archive.inspect(handle, LIMITS)
    assert (checked.workspace, checked.workspace_state, checked.git) == ("none", "git_unsaved", False)
    assert checked.references == (REFERENCE,)
    assert checked.unsaved is not None
    assert checked.unsaved.files == 8
    # the restore leaves the reference out before the guest's stage (it takes no other top-level member)
    assert (checked.referenced, checked.references) == (True, (REFERENCE,))
    unreferenced = tmp_path / "unreferenced.tar"
    gitpart.unreferenced(target, unreferenced, LIMITS)
    # and with an empty `work/`, so the guest replaces a workspace the sandbox still has (Review 2 at f6342778)
    assert list(members(unreferenced)) == [*(name for name in found if name != "git.json"), "work"]
    assert members(unreferenced)["context.json"] == found["context.json"]


def test_a_clean_pushed_workspace_is_held_by_git_and_an_unpushed_commit_is_named(tmp_path: Path) -> None:
    source = write(tmp_path, "clean.tar", workspace())
    target = tmp_path / "stripped.tar"
    reference = replace(REFERENCE, head=HEAD)
    measured = gitpart.strip(source, target, [reference], tree(), LIMITS)
    assert measured.unsaved == Unsaved()
    assert archive.git_state(measured.unsaved) == "git"
    [repo] = json.loads(members(target)["git.json"] or b"")["repos"]
    assert repo["head"] == HEAD
    with target.open("rb") as handle:
        assert archive.inspect(handle, LIMITS).workspace_state == "git"


def test_a_sha256_repository_is_compared_with_sha256_blobs(tmp_path: Path) -> None:
    files = {"a.txt": b"a\n"}
    long = {REPO: {"a.txt": gitobj.blob_sha(b"a\n", gitobj.SHA256)}}
    reference = Reference(REPO, "o/r", None, "b" * 64)
    measured = gitpart.strip(
        write(tmp_path, "w.tar", {f"{REPO}/a.txt": files["a.txt"]}), tmp_path / "s.tar", [reference], long, LIMITS
    )
    assert measured.unsaved == Unsaved()


def test_an_archive_of_a_guest_without_a_workspace_keeps_its_unsaved(tmp_path: Path) -> None:
    """A guest with `CONTEXT-NO-WORKSPACE` counted `unsaved` itself: `strip` keeps it and adds the reference."""
    unsaved = {"changed": 1, "deleted": 0, "outside": 0, "unread": 1, "paths": [f"{REPO}/x"]}
    source = tmp_path / "new.tar"
    data = context_archive(work={}, workspace="none", workspace_files=4, workspace_bytes=9, unsaved=unsaved)
    source.write_bytes(no_work(data))
    measured = gitpart.strip(source, tmp_path / "s.tar", [REFERENCE], tree(), LIMITS)
    assert measured.unsaved == Unsaved(1, 0, 0, (f"{REPO}/x",), 1)
    assert (measured.workspace_files, measured.workspace_bytes) == (4, 9)  # the guest's own counts
    assert "workspace_files=4 workspace_bytes=9" in measured.line()
    head = context_of(tmp_path / "s.tar")
    assert (head["workspace"], head["workspace_files"], head["unsaved"]) == ("none", 4, unsaved)
    # without the reference no git.json is written, and a guest that counted nothing leaves it unknown
    plain = tmp_path / "plain.tar"
    plain.write_bytes(no_work(context_archive(work={}, workspace="none", workspace_files=0, workspace_bytes=0)))
    nothing = gitpart.strip(plain, tmp_path / "p.tar", [], {}, LIMITS)
    assert nothing.unsaved is None
    assert "unsaved=unknown" in nothing.line()
    assert "git.json" not in members(tmp_path / "p.tar")


def test_an_older_guest_that_left_its_workspace_out_is_not_counted(tmp_path: Path) -> None:
    """An older guest's workspace over its limit (`omitted_too_large`) is not in its export: what git does not hold is
    unknown (`git_unsaved`); an empty one leaves nothing unsaved."""
    for state, expected in (("omitted_too_large", None), ("empty", Unsaved())):
        source = tmp_path / f"{state}.tar"
        data = context_archive(work={}, workspace=state, workspace_files=0, workspace_bytes=0)
        source.write_bytes(no_work(data))
        target = tmp_path / f"{state}-stripped.tar"
        measured = gitpart.strip(source, target, [], {}, LIMITS)
        assert measured.unsaved == expected
        head = context_of(target)
        assert head["workspace"] == "none"
        assert ("unsaved" in head) is (expected is not None)


def test_the_file_history_is_left_out(tmp_path: Path) -> None:
    """ADR-072 addendum 2026-12-08: an older guest's archive still carries Claude Code's file history; `strip` leaves
    it out, keeps the conversation, and counts what it left out."""
    history = [
        ("transcript/file-history", None),
        ("transcript/file-history/cid", None),
        ("transcript/file-history/cid/abc@v1", b"old content\n"),
        ("transcript/file-history/cid/abc@v2", b"newer\n"),
        ("transcript/file-history-notes", b"x"),
    ]
    source = tmp_path / "history.tar"
    source.write_bytes(context_archive(work=workspace(), extra=history))
    target = tmp_path / "stripped.tar"
    measured = gitpart.strip(source, target, [], {}, LIMITS)
    found = members(target)
    assert not any(path == gitpart.HISTORY or path.startswith(f"{gitpart.HISTORY}/") for path in found)
    assert "transcript/file-history-notes" in found  # a name that only starts like the file history is no part of it
    assert any(path.startswith("transcript/projects/") and path.endswith(".jsonl") for path in found)
    assert (measured.history_files, measured.history_bytes) == (2, len(b"old content\n") + len(b"newer\n"))
    assert "history_files=2 history_bytes=18" in measured.line()


def test_the_hubs_rule_takes_the_pictures_out_of_an_older_guests_conversation(tmp_path: Path) -> None:
    """ADR-072 addendum 2026-12-12 "a checkpoint holds no picture": an older guest (without `CHECKPOINT-EXCLUDE`)
    exports the pictures of its conversation; with the hub's rule `strip` replaces every picture of a conversation line
    by the rule's placeholder - only with the rule, and the rest stays byte for byte. Its workspace, pictures included,
    leaves with or without the rule (the addendum "a checkpoint holds no workspace")."""
    from agent_hub.contexts.device_state import EXCLUDE  # noqa: PLC0415

    rule = {key: list(value) if isinstance(value, list) else value for key, value in EXCLUDE.items()}
    picture = json.dumps(
        {"type": "user", "message": {"content": [{"type": "image", "source": {"data": "iVBORw0KGgo="}}]}}
    ).encode()
    conversation = TURN + picture + b"\n" + b'{"type":"assistant","note":"image"'
    work = {".browser/screenshots/a.png": b"\x89PNG", ".browser/downloads/photo.jpg": b"\xff\xd8"}
    source = tmp_path / "older.tar"
    source.write_bytes(context_archive(work=work, transcript=conversation))
    target = tmp_path / "older-stripped.tar"
    gitpart.strip(source, target, [], {}, LIMITS, exclude=rule)
    found = members(target)
    assert not any(path == "work" or path.startswith("work/") for path in found)
    cleaned = cast(bytes, found[CONVERSATION])
    assert cleaned.startswith(TURN)
    assert b"iVBORw0KGgo=" not in cleaned
    assert json.loads(cleaned.split(b"\n")[2])["message"]["content"] == [
        {"type": "text", "text": rule["image_placeholder"]}
    ]
    assert cleaned.endswith(b'{"type":"assistant","note":"image"')  # an incomplete last line as it is
    assert not list(tmp_path.glob("*.conversation"))  # the staged conversation is gone
    # without the rule the conversation stays byte for byte (a guest with the change cleaned it itself)
    gitpart.strip(source, tmp_path / "plain.tar", [], {}, LIMITS)
    plain = members(tmp_path / "plain.tar")
    assert plain[CONVERSATION] == conversation
    assert not any(path == "work" or path.startswith("work/") for path in plain)


def test_the_hubs_rule_takes_the_pictures_out_of_an_older_guests_other_transcript_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #1041: an older guest also exports the tool results Claude Code saved in the companion directory
    with their pictures; with the hub's rule `strip` writes them without - picture objects of a JSON file and data URLs
    become the placeholder (also across two pieces), a picture file and a file that names a picture above
    `COMPANION_CLEAN_MAX` leave, the rest stays byte for byte; without the rule nothing changes."""
    from agent_hub.contexts.device_state import EXCLUDE  # noqa: PLC0415

    monkeypatch.setattr(gitpart, "PIECE", 64)
    monkeypatch.setattr(gitpart, "COMPANION_CLEAN_MAX", 4096)
    rule = {key: list(value) if isinstance(value, list) else value for key, value in EXCLUDE.items()}
    placeholder = str(rule["image_placeholder"])
    png = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk"
    companion = CONVERSATION[: -len(".jsonl")]
    blocks = [{"type": "text", "text": "page"}, {"type": "image", "source": {"type": "base64", "data": png}}]
    written = {
        f"{companion}/tool-results/blocks.json": json.dumps(blocks).encode(),
        f"{companion}/tool-results/page.txt": b"x" * 100 + f"data:image/png;base64,{png} end".encode(),
        f"{companion}/tool-results/shot.PNG": b"\x89PNG",
        f"{companion}/tool-results/large.txt": b"y" * 5000 + f"data:image/png;base64,{png}".encode(),
        f"{companion}/tool-results/plain.txt": b"nothing to see\n",
    }
    extra: list[tuple[str, bytes | None]] = [(companion, None), (f"{companion}/tool-results", None)]
    extra += list(written.items())
    source = tmp_path / "older.tar"
    source.write_bytes(context_archive(work={}, extra=extra))
    gitpart.strip(source, tmp_path / "ruled.tar", [], {}, LIMITS, exclude=rule)
    found = members(tmp_path / "ruled.tar")
    assert not [path for path, data in found.items() if data and png.encode() in data]
    assert json.loads(cast(bytes, found[f"{companion}/tool-results/blocks.json"])) == [
        blocks[0],
        {"type": "text", "text": placeholder},
    ]
    assert found[f"{companion}/tool-results/page.txt"] == b"x" * 100 + f"{placeholder} end".encode()
    assert f"{companion}/tool-results/shot.PNG" not in found
    assert f"{companion}/tool-results/large.txt" not in found
    assert found[f"{companion}/tool-results/plain.txt"] == b"nothing to see\n"
    assert not list(tmp_path.glob("*.companion"))  # the staged copies are gone
    gitpart.strip(source, tmp_path / "plain.tar", [], {}, LIMITS)
    plain = members(tmp_path / "plain.tar")
    assert {path: plain[path] for path in written} == written


def test_kept_members() -> None:
    assert gitpart.kept("context.json")
    assert gitpart.kept("transcript/projects/x/y.jsonl")
    assert gitpart.kept("transcript/file-history-notes")
    for path in ("work", "work/a", "git.json", "transcript/file-history", "transcript/file-history/x"):
        assert not gitpart.kept(path)


def test_the_unsaved_count() -> None:
    """The rules of `UnsavedCount` (and of the guest's `Unsaved`): a tracked `node_modules` counts, an untracked one
    and one outside the repositories do not, nor does a bundle; a deleted path counts only in a directory the
    workspace has; at most `UNSAVED_PATHS` paths, sorted, the counts complete."""
    files = {"vendor/node_modules/a.js": gitobj.blob_sha(b"a"), "b.txt": gitobj.blob_sha(b"b")}
    count = gitpart.UnsavedCount({"r": files, "s": {"c.txt": gitobj.blob_sha(b"c")}})
    count.present("r")
    count.present("not-a-repository")
    count.file("r/vendor/node_modules/a.js", gitobj.blob_sha(b"changed"))
    count.file("r/vendor/node_modules/new.js", None)
    count.file("r/node_modules/x/y.js", None)
    count.file("node_modules/z.js", None)
    count.file("bundles/o/n/git.bundle", None)
    count.file("r/b.txt", gitobj.blob_sha(b"b"))
    for index in range(gitpart.UNSAVED_PATHS + 5):
        count.file(f"notes/{index:03d}.md", None)
    found = count.result()
    assert (found.changed, found.deleted, found.outside) == (2, 0, gitpart.UNSAVED_PATHS + 5)
    assert len(found.paths) == gitpart.UNSAVED_PATHS
    assert list(found.paths) == sorted(found.paths)
    assert count.owner("r/b.txt") == ("r", "b.txt")
    assert count.owner("rr/b.txt") is None
    gone = gitpart.UnsavedCount({"r": files})
    gone.present("r")
    assert gone.result() == Unsaved(0, 2, 0, ("r/b.txt", "r/vendor/node_modules/a.js"))


def test_a_tracked_link_of_an_older_guest_is_held_by_git(tmp_path: Path) -> None:
    """Review 1 of #1042: a link git tracks counts like a file whose content is its target - unchanged it is saved and
    never reported deleted, changed it is `changed`."""
    files = {"README.md": b"r\n", "latest": b"README.md", "moved": b"README.md"}
    links = []
    for name, target in (("latest", "README.md"), ("moved", "elsewhere.md")):
        link = tarfile.TarInfo(f"work/{REPO}/{name}")
        link.type, link.linkname = tarfile.SYMTYPE, target
        links.append(link)

    def change(member: tarfile.TarInfo) -> list[tuple[tarfile.TarInfo, bytes | None]]:
        return [(link, None) for link in links] if member.name == f"work/{REPO}/README.md" else []

    data = rewrite(context_archive(work={f"{REPO}/README.md": b"r\n"}), change)
    found, _files, _size = gitpart.unsaved_of(io.BytesIO(data), tree(files), {REPO: gitobj.SHA1}, LIMITS)
    assert found == Unsaved(changed=1, paths=(f"{REPO}/moved",))


def test_unsaved_of_reads_only_workspace_files(tmp_path: Path) -> None:
    folder = (f"work/{REPO}", None)  # the repository directory as a member: present, every path of it deleted
    alone = context_archive(work={}, extra=[folder])
    found, files, _size = gitpart.unsaved_of(io.BytesIO(alone), tree(), {REPO: gitobj.SHA1}, LIMITS)
    assert (files, found.deleted) == (0, len(COMMITTED))
    data = context_archive(work={f"{REPO}/README.md": COMMITTED["README.md"], "a": b"x"})
    found, files, size = gitpart.unsaved_of(io.BytesIO(data), tree(), {REPO: gitobj.SHA1}, LIMITS)
    assert (files, size) == (2, len(COMMITTED["README.md"]) + 1)
    assert (found.changed, found.outside, found.deleted) == (0, 1, len(COMMITTED) - 1)


@pytest.mark.parametrize(
    "broken",
    [
        b"[]",
        b'{"v": 2}',
        b'{"v": 2, "repos": {}}',
        b'{"v": 2, "repos": [1]}',
        b'{"v": 2, "repos": [{"dir": "d"}]}',
        b'{"v": 2, "repos": [{"dir": "../d", "repo": "r", "branch": null, "commit": "'
        + b"a" * 40
        + b'", "head": null}]}',
        b'{"v": 2, "repos": [{"dir": "d", "repo": "", "branch": null, "commit": "' + b"a" * 40 + b'", "head": null}]}',
        b'{"v": 2, "repos": [{"dir": "d", "repo": "r", "branch": 1, "commit": "' + b"a" * 40 + b'", "head": null}]}',
        b'{"v": 2, "repos": [{"dir": "d", "repo": "r", "branch": null, "commit": "x", "head": null}]}',
        b'{"v": 2, "repos": [{"dir": "d", "repo": "r", "branch": null, "commit": "' + b"a" * 40 + b'", "head": "y"}]}',
    ],
)
def test_a_broken_reference_is_refused(broken: bytes) -> None:
    with pytest.raises(ValueError, match=r"git\.json"):
        gitpart.parse_references(broken)
    with pytest.raises(archive.ArchiveInvalid, match="context_invalid"):
        archive.inspect(io.BytesIO(git_json(broken)), LIMITS)


def test_a_reference_round_trips_through_inspect() -> None:
    valid = json.dumps({"v": 2, "repos": [replace(REFERENCE, head=HEAD).json()]}).encode()
    assert gitpart.git_version(valid) == 2
    checked = archive.inspect(io.BytesIO(git_json(valid)), LIMITS)
    assert (checked.git, checked.references) == (False, (replace(REFERENCE, head=HEAD),))
    assert gitpart.read_git(io.BytesIO(git_json(valid)), LIMITS) is None  # nothing to expand


@pytest.mark.parametrize(
    "broken",
    [
        [],
        {"changed": 0, "deleted": 0, "outside": 0, "paths": []},
        {"changed": 0, "deleted": 0, "outside": 0, "unread": -1, "paths": []},
        {"changed": -1, "deleted": 0, "outside": 0, "unread": 0, "paths": []},
        {"changed": True, "deleted": 0, "outside": 0, "unread": 0, "paths": []},
        {"changed": 0, "deleted": 0, "outside": 0, "unread": 0, "paths": ["../x"]},
        {"changed": 0, "deleted": 0, "outside": 0, "unread": 0, "paths": ["x"] * (gitpart.UNSAVED_PATHS + 1)},
    ],
)
def test_a_broken_unsaved_is_refused(broken: Any) -> None:
    with pytest.raises(ValueError, match=r"unsaved|count"):
        gitpart.parse_unsaved(broken)
    raw = json.dumps(context_json(workspace="none", unsaved=broken)).encode()
    with pytest.raises(archive.ArchiveInvalid, match="context_invalid"):
        archive.parse_context(raw)


def test_unsaved_belongs_to_an_archive_without_workspace() -> None:
    empty = {"changed": 0, "deleted": 0, "outside": 0, "unread": 0, "paths": []}
    with pytest.raises(archive.ArchiveInvalid, match="context_invalid"):
        archive.parse_context(json.dumps(context_json(unsaved=empty)).encode())
    assert (
        archive.parse_context(json.dumps(context_json(workspace="none", unsaved=empty)).encode()).unsaved == Unsaved()
    )


# --- a checkpoint sealed before 2026-12-12 (git.json v1) --------------------------------------------------------------


def insert_second(data: bytes, info: tarfile.TarInfo, content: bytes | None) -> bytes:
    out = io.BytesIO()
    with (
        tarfile.open(fileobj=io.BytesIO(data)) as original,
        tarfile.open(fileobj=out, mode="w", format=tarfile.PAX_FORMAT) as written,
    ):
        for index, member in enumerate(original.getmembers()):
            if index == 1:
                written.addfile(info, None if content is None else io.BytesIO(content))
            written.addfile(member, original.extractfile(member) if member.isfile() else None)
    return out.getvalue()


def legacy(
    tmp_path: Path,
    store: Blobs,
    work: dict[str, bytes],
    *,
    dropped: tuple[str, ...] = (),
    extra: list[tuple[str, bytes | None]] | None = None,
) -> Path:
    """A checkpoint as the runner sealed it before 2026-12-12: `git.json` v1 and only the workspace files git did not
    hold; the committed blobs in the device's store."""
    found = base()
    inside = {path[len(REPO) + 1 :]: data for path, data in work.items() if path.startswith(f"{REPO}/")}
    kept = {
        path: data for path, data in work.items() if found.files.get(path[len(REPO) + 1 :]) != gitobj.blob_sha(data)
    }
    repo = {
        "dir": REPO,
        "repo": found.repo,
        "commit": COMMIT,
        "branch": "main",
        "files": dict(sorted(found.files.items())),
        "deleted": sorted(set(found.files) - set(inside)),
        "dropped": list(dropped),
    }
    for data in COMMITTED.values():
        store.put(gitobj.blob_sha(data), io.BytesIO(data), len(data))
    content = json.dumps({"v": 1, "repos": [repo]}).encode()
    info = tarfile.TarInfo("git.json")
    info.size = len(content)
    path = tmp_path / "legacy.tar"
    path.write_bytes(insert_second(context_archive(work=kept, extra=extra), info, content))
    return path


def legacy_with_change(tmp_path: Path, store: Blobs) -> tuple[Path, dict[str, bytes]]:
    work = workspace("README.md")
    work[f"{REPO}/src/app.py"] = b"changed\n"
    return legacy(tmp_path, store, work, dropped=("node_modules",)), work


def test_a_checkpoint_sealed_before_expands_to_its_workspace(tmp_path: Path) -> None:
    store = blobs(tmp_path)
    sealed, work = legacy_with_change(tmp_path, store)
    with sealed.open("rb") as handle:
        assert archive.inspect(handle, LIMITS).git is True
    full = tmp_path / "expanded.tar"
    expanded = gitpart.expand(sealed, full, store, LIMITS)
    assert expanded is not None
    assert expanded.pending == []
    assert expanded.dropped == [f"{REPO}/node_modules"]
    assert [item.commit for item in expanded.bases] == [COMMIT]
    assert expanded.git_files == 3
    assert files_of(full) == {f"work/{path}": data for path, data in work.items()}
    assert "git.json" not in members(full)
    with full.open("rb") as handle:
        assert archive.inspect(handle, LIMITS).git is False
    # an archive without git.json is complete as it is
    plain = write(tmp_path, "plain.tar", workspace())
    assert gitpart.expand(plain, tmp_path / "none.tar", store, LIMITS) is None


def test_a_link_of_a_checkpoint_sealed_before_comes_back_as_a_link(tmp_path: Path) -> None:
    store = blobs(tmp_path)
    sealed = legacy(tmp_path, store, workspace())
    link = tarfile.TarInfo(f"work/{REPO}/latest")
    link.type, link.linkname = tarfile.SYMTYPE, "README.md"
    data = sealed.read_bytes()
    out = io.BytesIO()
    with (
        tarfile.open(fileobj=io.BytesIO(data)) as original,
        tarfile.open(fileobj=out, mode="w", format=tarfile.PAX_FORMAT) as written,
    ):
        for member in original.getmembers():
            written.addfile(member, original.extractfile(member) if member.isfile() else None)
        written.addfile(link)
    sealed.write_bytes(out.getvalue())
    full = tmp_path / "expanded.tar"
    assert gitpart.expand(sealed, full, store, LIMITS) is not None
    with tarfile.open(full) as written:
        found = written.getmember(f"work/{REPO}/latest")
    assert (found.issym(), found.linkname) == (True, "README.md")


def test_a_directory_entry_after_its_files_is_written_once(tmp_path: Path) -> None:
    store = blobs(tmp_path)
    work = workspace()
    work[f"{REPO}/src/new.py"] = b"new\n"
    folder = tarfile.TarInfo(f"work/{REPO}/src")
    folder.type, folder.mode = tarfile.DIRTYPE, 0o755
    sealed = legacy(tmp_path, store, work, extra=[(folder.name, None)])
    full = tmp_path / "expanded.tar"
    assert gitpart.expand(sealed, full, store, LIMITS) is not None
    with tarfile.open(full) as written:
        names = written.getnames()
    assert names.count(f"work/{REPO}/src") == 1
    assert files_of(full)[f"work/{REPO}/src/new.py"] == b"new\n"


def assert_waits(expanded: gitpart.Expanded | None, full: Path) -> None:
    assert expanded is not None
    assert expanded.bases == []
    assert expanded.pending == [gitpart.Pending(REPO, "example-org/example-repo", COMMIT, "main")]
    restored = files_of(full)
    assert restored[f"work/{gitpart.PENDING}/{REPO}/src/app.py"] == b"changed\n"
    assert restored[f"work/{gitpart.PENDING}/{REPO}.deleted"] == b"README.md\n"
    assert not any(path.startswith(f"work/{REPO}/") for path in restored)
    assert expanded.dropped == [f"{REPO}/node_modules"]


def test_without_the_committed_files_on_the_device_the_changes_wait_aside(tmp_path: Path) -> None:
    sealed, _work = legacy_with_change(tmp_path, blobs(tmp_path))
    elsewhere = Blobs(tmp_path / "other", gitpart.blob_key(b"k" * 32), 1 << 30)  # another device
    full = tmp_path / "expanded.tar"
    assert_waits(gitpart.expand(sealed, full, elsewhere, LIMITS), full)


@pytest.mark.parametrize("damage", ["evicted", "truncated", "trailing", "tampered"])
def test_one_evicted_or_damaged_blob_leaves_its_repository_pending(tmp_path: Path, damage: str) -> None:
    """Review HOT-37 no. 2: a missing or broken copy never fails the restore - its repository waits aside."""
    store = blobs(tmp_path)
    sealed, _work = legacy_with_change(tmp_path, store)
    path = store.path(gitobj.blob_sha(COMMITTED["docs/big.bin"]))
    data = path.read_bytes()
    if damage == "evicted":
        path.unlink()
    elif damage == "truncated":
        path.write_bytes(data[:-5])
    elif damage == "trailing":
        path.write_bytes(data + b"\0")
    else:
        path.write_bytes(data[:20] + bytes([data[20] ^ 1]) + data[21:])
    full = tmp_path / "expanded.tar"
    assert_waits(gitpart.expand(sealed, full, store, LIMITS), full)


class _Trusting(Blobs):
    """A store whose check passes: the blob breaks between the check and the copy."""

    def verify(self, sha: str) -> bool:
        return True


@pytest.mark.parametrize("damage", ["deleted", "damaged"])
def test_a_blob_that_breaks_after_its_check_still_leaves_only_its_repository_pending(
    tmp_path: Path, damage: str
) -> None:
    store = blobs(tmp_path)
    sealed, _work = legacy_with_change(tmp_path, store)
    path = store.path(gitobj.blob_sha(COMMITTED["src/lib/util.py"]))
    if damage == "deleted":
        path.unlink()
    else:
        path.write_bytes(b"\0" * len(path.read_bytes()))
    trusting = _Trusting(store.root, gitpart.blob_key(b"k" * 32), 1 << 30)
    full = tmp_path / "expanded.tar"
    assert_waits(gitpart.expand(sealed, full, trusting, LIMITS), full)


def test_a_bundle_left_out_of_a_checkpoint_sealed_before_is_named(tmp_path: Path) -> None:
    """A checkpoint sealed before kept the directories of the bundles it left out; `inspect` names each one to fetch
    again with `github.bundle`."""
    tree_members: list[tuple[str, bytes | None]] = [
        ("work/bundles", None),
        ("work/bundles/example-org", None),
        ("work/bundles/example-org/example-repo", None),
        ("work/bundles/example-org/held", None),
        ("work/bundles/example-org/held/git.bundle", b"x"),
    ]
    data = context_archive(work={}, extra=tree_members)
    assert archive.inspect(io.BytesIO(data), LIMITS).bundles == ("bundles/example-org/example-repo",)
    assert gitpart.bundle_dir("work/bundles/o/n/git.bundle") == "bundles/o/n"
    for other in ("work/bundles/o/git.bundle", "work/x/o/n/git.bundle", "work/bundles/o/n/m/git.bundle"):
        assert gitpart.bundle_dir(other) is None
    # `strip` leaves every bundle out with the rest of the workspace
    source = tmp_path / "bundles.tar"
    source.write_bytes(data)
    gitpart.strip(source, tmp_path / "s.tar", [], {}, LIMITS)
    assert not [path for path in members(tmp_path / "s.tar") if path.startswith("work")]


def test_a_blob_whose_content_is_another_blob_is_not_used(tmp_path: Path) -> None:
    """The digest of the whole content is checked: a copy that opens but is another blob counts as missing."""
    store = blobs(tmp_path)
    first, second = b"one\n", b"two\n"
    store.put(gitobj.blob_sha(first), io.BytesIO(first), 4)
    store.put(gitobj.blob_sha(second), io.BytesIO(second), 4)
    # the sealed pieces of `second` under the name of `first` do not open (the AAD names the SHA) ...
    store.path(gitobj.blob_sha(first)).write_bytes(store.path(gitobj.blob_sha(second)).read_bytes())
    assert not store.verify(gitobj.blob_sha(first))
    assert store.verify(gitobj.blob_sha(second))


def test_a_short_a_long_and_a_foreign_blob_are_refused(tmp_path: Path, monkeypatch: Any) -> None:
    """`Blobs.pieces`: a copy shorter than its size, one with trailing data and one whose opened content is not the
    blob of its SHA are all `BlobMissing`."""
    store = blobs(tmp_path)
    data = b"content\n"
    sha = gitobj.blob_sha(data)
    store.put(sha, io.BytesIO(data), len(data))
    with pytest.raises(gitpart.BlobMissing):
        list(store.pieces(sha, len(data) + 10))  # short read
    path = store.path(sha)
    path.write_bytes(path.read_bytes() + b"\0")
    with pytest.raises(gitpart.BlobMissing):
        list(store.pieces(sha, len(data)))  # trailing data
    path.write_bytes(path.read_bytes()[:-1])
    assert b"".join(store.pieces(sha, len(data))) == data
    monkeypatch.setattr(store, "_aead", type("Aead", (), {"decrypt": lambda self, *args: b"CONTENT\n"})())
    with pytest.raises(gitpart.BlobMissing):
        list(store.pieces(sha, len(data)))  # another content than the SHA names


def test_a_blob_of_a_sha256_repository_is_checked_against_its_sha256_id(tmp_path: Path) -> None:
    store = blobs(tmp_path)
    data = b"hello\n"
    long = gitobj.blob_sha(data, gitobj.SHA256)
    store.put(long, io.BytesIO(data), len(data))
    assert (store.size(long), b"".join(store.pieces(long, len(data)))) == (len(data), data)
    assert store.verify(long)
    with pytest.raises(ValueError, match="blob content"):
        store.put(gitobj.blob_sha(b"x", gitobj.SHA256), io.BytesIO(b"y"), 1)
    with pytest.raises(ValueError, match="blob sha"):
        store.path("c" * 63)


def test_blobs_are_encrypted_checked_and_evicted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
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
    assert not store.verify(gitobj.blob_sha(b"absent"))
    empty = gitobj.blob_sha(b"")
    store.put(empty, io.BytesIO(b""), 0)
    assert (store.size(empty), b"".join(store.pieces(empty, 0))) == (0, b"")
    assert store.size("b" * 40) is None
    with pytest.raises(ValueError, match="blob sha"):
        store.path("not-a-sha")
    os.utime(store.path(sha), (1, 1))
    # review HOT-37 no. 2: nothing is evicted while a restore reads the store
    with store.in_use():
        assert store.evict() == 0
    assert store.has(sha)
    os.utime(store.path(sha), (1, 1))
    assert store.evict() == 1  # the least recently used one goes first (the lock file is no blob)
    assert not store.has(sha)
    assert store.has(empty)
    assert (store.root / gitpart.LOCK).is_file()
    assert Blobs(tmp_path / "nothing", b"k" * 32, 0).evict() == 0
    # within its limit the store is walked once, and again only after a blob was written (intern#800)
    walks: list[int] = []
    walk = store._evict

    def counted() -> int:
        walks.append(1)
        return walk()

    monkeypatch.setattr(store, "_evict", counted)
    assert [store.evict() for _ in range(3)] == [0, 0, 0]
    assert len(walks) == 0  # the walk above already found it within its limit
    data = b"written later"
    store.put(gitobj.blob_sha(data), io.BytesIO(data), len(data))
    store.evict()
    assert len(walks) == 1
    empty_store = Blobs(tmp_path / "empty", b"k" * 32, 0)
    empty_store.root.mkdir()
    assert empty_store.evict() == 0  # nothing stored: nothing to remove


def test_a_checked_blob_counts_as_used(tmp_path: Path) -> None:
    store = blobs(tmp_path, limit=0)
    data = b"used\n"
    sha = gitobj.blob_sha(data)
    store.put(sha, io.BytesIO(data), len(data))
    os.utime(store.path(sha), (1, 1))
    assert store.verify(sha)
    assert store.path(sha).stat().st_mtime > 1


def stat_mode(path: Path) -> int:
    return path.stat().st_mode & 0o777


def with_second_member(info: tarfile.TarInfo, content: bytes | None) -> bytes:
    return insert_second(context_archive(work={"notes.txt": b"x"}), info, content)


def git_json(content: bytes) -> bytes:
    info = tarfile.TarInfo("git.json")
    info.size = len(content)
    return with_second_member(info, content)


REPO_JSON = b'{"dir": "d", "repo": "r", "commit": "' + b"a" * 40 + b'", "branch": null, '


@pytest.mark.parametrize(
    "broken",
    [
        b"[]",
        b'{"v": 3, "repos": []}',
        b'{"v": 1, "repos": [1]}',
        b'{"v": 1, "repos": [{"dir": "../x", "repo": "r", "commit": "' + b"a" * 40 + b'", "branch": null,'
        b' "files": {}, "deleted": [], "dropped": []}]}',
        b'{"v": 1, "repos": [{"dir": "d", "repo": "r", "commit": "x", "branch": null, "files": {}, "deleted": [],'
        b' "dropped": []}]}',
        b'{"v": 1, "repos": [{"dir": "d", "repo": "r", "commit": "' + b"a" * 40 + b'", "branch": 1,'
        b' "files": {}, "deleted": [], "dropped": []}]}',
        b'{"v": 1, "repos": [' + REPO_JSON + b'"files": {".git/x": "' + b"b" * 40 + b'"}, "deleted": [],'
        b' "dropped": []}]}',
        b'{"v": 1, "repos": [' + REPO_JSON + b'"files": {"x": "nosha"}, "deleted": [], "dropped": []}]}',
        b'{"v": 1, "repos": [' + REPO_JSON + b'"files": {}, "deleted": ["gone"], "dropped": []}]}',
        b'{"v": 1, "repos": [' + REPO_JSON + b'"files": [], "deleted": [], "dropped": []}]}',
        b'{"v": 1, "repos": [' + REPO_JSON + b'"files": {}, "deleted": [], "dropped": ["../up"]}]}',
        b'{"v": 1, "repos": [' + REPO_JSON + b'"files": {}, "deleted": [], "dropped": {}}]}',
        b'{"v": 1, "repos": [' + REPO_JSON + b'"files": {}, "deleted": []}]}',
        b'{"v": 1, "repos": [{"dir": "restore-pending/x", "repo": "r", "commit": "' + b"a" * 40 + b'", "branch": null,'
        b' "files": {}, "deleted": [], "dropped": []}]}',
        b'{"v": 1, "repos": [{"dir": 1, "repo": "r", "commit": "' + b"a" * 40 + b'", "branch": null,'
        b' "files": {}, "deleted": [], "dropped": []}]}',
        b'{"v": 1, "repos": [' + REPO_JSON + b'"files": {"x": 1}, "deleted": [], "dropped": []}]}',
        b'{"v": 1, "repos": [' + REPO_JSON + b'"files": {"CLAUDE.md": "' + b"b" * 40 + b'"}, "deleted": [],'
        b' "dropped": []}]}',
    ],
)
def test_a_broken_git_reference_is_refused(broken: bytes) -> None:
    with pytest.raises(archive.ArchiveInvalid, match="context_invalid"):
        archive.inspect(io.BytesIO(git_json(broken)), LIMITS)


def test_a_git_reference_that_is_no_file_or_too_large_is_refused(monkeypatch: Any) -> None:
    folder = tarfile.TarInfo("git.json")
    folder.type = tarfile.DIRTYPE
    with pytest.raises(archive.ArchiveInvalid, match="context_invalid"):
        archive.inspect(io.BytesIO(with_second_member(folder, None)), LIMITS)
    valid = json.dumps({"v": 1, "repos": []}).encode()
    assert archive.inspect(io.BytesIO(git_json(valid)), LIMITS).git is True
    monkeypatch.setattr(archive, "GIT_JSON_MAX", len(valid) - 1)
    with pytest.raises(archive.ArchiveInvalid, match="context_invalid"):
        archive.inspect(io.BytesIO(git_json(valid)), LIMITS)


def test_read_git_of_archives_without_a_reference() -> None:
    lone = io.BytesIO()
    with tarfile.open(fileobj=lone, mode="w", format=tarfile.PAX_FORMAT) as written:
        info = tarfile.TarInfo("context.json")
        written.addfile(info, io.BytesIO(b""))
    lone.seek(0)
    assert gitpart.read_git(lone, LIMITS) is None  # one member only
    assert gitpart.read_git(io.BytesIO(context_archive(work={"a": b"b"})), LIMITS) is None


def restored(
    *pending: gitpart.Pending, dropped: tuple[str, ...] = (), bundles: tuple[str, ...] = ()
) -> restore.Restored:
    context = replace(archive.parse_context(json.dumps(context_json()).encode()), bundles=bundles)
    return restore.Restored(object_id="o", context=context, manifest={}, pending=tuple(pending), dropped=dropped)


def test_the_restore_note_names_what_to_check_out_and_what_to_build_again() -> None:
    assert restore.pending_text(restored()) == ""
    without_branch = restore.pending_text(restored(gitpart.Pending("d", "o/r", COMMIT, None)))
    assert f"d: github.checkout of o/r at {COMMIT}, then move your changes from {gitpart.PENDING}/d" in without_branch
    assert "(branch" not in without_branch
    with_branch = restore.pending_text(restored(gitpart.Pending("d", "o/r", COMMIT, "main")))
    assert f"at {COMMIT} (branch main)" in with_branch
    dropped = restore.pending_text(restored(dropped=(f"{REPO}/node_modules", f"{REPO}/.venv")))
    assert dropped == (
        " These dependency and cache directories were not kept and must be installed or built again: "
        f"{REPO}/node_modules, {REPO}/.venv."
    )
    assert restored(dropped=("x",)).pending == ()
    bundles = restore.pending_text(restored(bundles=("bundles/o/a", "bundles/o/b")))
    assert bundles == (
        " The checkpoint did not keep these git bundles; request github.bundle again before you clone one: "
        "bundles/o/a/git.bundle, bundles/o/b/git.bundle."
    )


def test_the_stored_tree_round_trips() -> None:
    files = {"b": "1" * 40, "a": "2" * 40}
    assert decode(encode(files)) == files
    with pytest.raises(ValueError, match="git tree"):
        decode(encode({"a": 1}))  # type: ignore[dict-item]


def test_the_references_file_of_a_restore_is_never_unsaved() -> None:
    """Review 1 of #1042 at 039410c8: the restore writes `REFERENCES_FILE` into the workspace (references only); the
    next checkpoint never counts it as a file outside repositories - it is no work of the session."""
    count = gitpart.UnsavedCount({})
    count.file(gitpart.REFERENCES_FILE, None)
    count.file(f"notes/{gitpart.REFERENCES_FILE}", None)  # the same name elsewhere is a file of the session
    assert count.result() == gitpart.Unsaved(outside=1, paths=(f"notes/{gitpart.REFERENCES_FILE}",))
