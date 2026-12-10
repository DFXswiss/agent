"""U-RUN-github: HOT-52 stage 4 - `github.merge_base` imports only what the merge changes against the pre-check's export
(`merge_base.import_merged`, `files/import?changes=true`); an older guest, or a workspace that is no longer as exported,
gets the whole tree as before."""

from __future__ import annotations

import io
import json
import tarfile
from pathlib import Path
from typing import Any

from agent_runner.github import merge_base
from agent_runner.github.merge_base import Store

from .conftest import REPO
from .run10_kit import R10, run10
from .test_merge_base import APP, advance, root_of, world


def ready_workspace(r: R10, sid: str) -> Path:
    """The workspace equal to the head of pull request #1 (`README.md`, `src/app.py` = `x = 2`)."""
    root = root_of(r, sid)
    (root / "src").mkdir(parents=True)
    (root / "README.md").write_text("hello\nworld\n")
    (root / APP).write_text("x = 2\n")
    return root


def test_a_merge_imports_only_what_the_base_brought(store_dsn: str, start_github: Any, tmp_path: Path) -> None:
    github = start_github(world=world())
    advance(github, "main", {"docs/new.md": "new\n"})

    async def body(r: R10) -> None:
        sid = await r.session()
        root = ready_workspace(r, sid)
        untouched = (root / "README.md").stat().st_ino
        op = await r.run(sid, "github.merge_base", {"repo": REPO, "number": 1})
        assert op.state == "succeeded", op.answer
        assert r.guest.changes == [(sid, "repos/octo-org/hello")]
        assert (root / "docs" / "new.md").read_text() == "new\n"
        assert (root / APP).read_text() == "x = 2\n"
        assert (root / "README.md").stat().st_ino == untouched  # not written again
        assert op.answer is not None
        assert (op.answer["result"]["files"], op.answer["result"]["bytes"]) == (
            3,
            len("hello\nworld\n") + len("x = 2\n") + len("new\n"),
        )

    run10(store_dsn, github, tmp_path, body)


def test_a_guest_without_imports_of_changes_gets_the_whole_tree(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    github = start_github(world=world())
    advance(github, "main", {"docs/new.md": "new\n"})

    async def body(r: R10) -> None:
        r.guest.takes_changes = False
        sid = await r.session()
        root = ready_workspace(r, sid)
        op = await r.run(sid, "github.merge_base", {"repo": REPO, "number": 1})
        assert op.state == "succeeded", op.answer
        assert r.guest.changes == [(sid, "repos/octo-org/hello")]  # asked, refused, then the whole tree
        assert sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()) == [
            "README.md",
            "docs/new.md",
            APP,
        ]
        assert op.answer is not None
        assert (op.answer["result"]["files"], op.answer["result"]["bytes"]) == (
            3,
            len("hello\nworld\n") + len("x = 2\n") + len("new\n"),
        )

    run10(store_dsn, github, tmp_path, body)


def test_an_untracked_file_goes_with_an_import_of_changes_as_with_the_whole_tree(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    """`replace=true` always left only the merged tree; the import of changes deletes what the export held beyond it."""
    github = start_github(world=world())
    advance(github, "main", {"docs/new.md": "new\n"})

    async def body(r: R10) -> None:
        sid = await r.session()
        root = ready_workspace(r, sid)
        (root / "src" / "__pycache__").mkdir()
        (root / "src" / "__pycache__" / "app.cpython-312.pyc").write_bytes(b"\0compiled")
        op = await r.run(sid, "github.merge_base", {"repo": REPO, "number": 1})
        assert op.state == "succeeded", op.answer
        assert r.guest.changes == [(sid, "repos/octo-org/hello")]
        assert not (root / "src" / "__pycache__" / "app.cpython-312.pyc").exists()
        assert (root / "docs" / "new.md").read_text() == "new\n"

    run10(store_dsn, github, tmp_path, body)


def test_an_export_record_out_of_its_form_is_no_export(tmp_path: Path) -> None:
    """The executor reads the pre-check's `workspace.json` back; a record that is not `{files: {path: blob},
    executable: [path]}` is treated like a missing one, so the merge imports the whole tree."""
    merge_base.save_workspace(tmp_path, {"run.sh": "b" * 64}, {"run.sh": "100755"})
    assert merge_base.load_workspace(tmp_path) == merge_base.Workspace({"run.sh": "b" * 64}, frozenset({"run.sh"}))
    for data in (
        {"files": ["run.sh"], "executable": []},
        {"files": {"run.sh": 5}, "executable": []},
        {"files": {}, "executable": "run.sh"},
        {"files": {}, "executable": [5]},
    ):
        (tmp_path / merge_base.WORKSPACE).write_text(json.dumps(data), encoding="utf-8")
        assert merge_base.load_workspace(tmp_path) is None, data


def test_the_tar_of_changes_lists_what_the_workspace_holds(tmp_path: Path) -> None:
    store = Store(tmp_path / "blobs")
    same, old, new = store.put(b"same\n"), store.put(b"old\n"), store.put(b"new\n")
    packed = tmp_path / "changes.tar"
    before = merge_base.Workspace({"same.txt": same, "changed.txt": old, "gone.txt": old, "run.sh": same}, frozenset())
    after = {"same.txt": same, "changed.txt": new, "added.txt": new, "run.sh": same}
    count = merge_base.write_changes(packed, after, before, store, frozenset({"run.sh"}))
    assert count == 3  # the execute bit of run.sh alone is a change (HOT-62)
    with tarfile.open(packed) as archive:
        names = archive.getnames()
        listing = json.load(io.BytesIO(archive.extractfile(names[0]).read()))  # type: ignore[union-attr]
        modes = {member.name: member.mode for member in archive.getmembers()}
    assert names == [merge_base.CHANGES, "added.txt", "changed.txt", "run.sh"]
    assert (modes["run.sh"], modes["added.txt"]) == (0o700, 0o600)
    expect = {"added.txt": None, "changed.txt": old, "gone.txt": old, "run.sh": same}
    assert listing == {"expect": expect, "delete": ["gone.txt"]}
