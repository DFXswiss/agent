"""HOT-62: a file's mode survives every way through the platform - GitHub's tree -> `github.checkout` -> the work VM
mirror (`workvm_sync` both ways, `agent_runner.workvm.sync` and the VM helper) -> `github.commit` -, through the
operation pipeline against the GitHub double, the real guest file code and the real VM helper on a temporary
directory standing in for the VM's `/workspace`."""

from __future__ import annotations

import hashlib
import importlib.machinery
import importlib.util
import io
import json
import stat
import tarfile
from pathlib import Path
from typing import Any

from agent_guest import files
from agent_runner.contexts import gittree
from agent_runner.github import gitobj, merge_base, merge_prep
from agent_runner.workvm import sync
from agent_runner.workvm.manager import below

from .conftest import REPO
from .run10_kit import R10, refused, run10, world
from .test_merge_base import advance
from .test_merge_base import files_of as merged_files
from .test_merge_base import world as pull_world

HELPER = Path(__file__).resolve().parents[4] / "images" / "workvm" / "files" / "usr" / "local" / "sbin" / "workvm-job"
DIR = "repos/octo-org/hello"
NEW_GUEST = "9.0.0"
"""A guest version from HOT-62 on (`guest_features.FILE_MODES`)."""
OLD_GUEST = "0.23.0"
"""The last guest version before HOT-62."""


def repo(github: Any) -> Any:
    return github.double.world.repo("octo-org", "hello")


def files_of(github: Any, commit_sha: str) -> dict[str, tuple[str, bytes]]:
    objects = repo(github).objects
    tree = objects.commit(commit_sha).tree
    return {path: (entry.mode, objects.blob(entry.sha)) for path, entry in objects.files(tree).items()}


def mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


async def guest_version(r: R10, version: str) -> None:
    async with r.ok.env.pool.connection() as conn:
        await conn.execute("UPDATE runner.golden SET guest_version = %s", (version,))


async def recorded(r: R10, sid: str) -> frozenset[str] | None:
    """The executable files of the directory's newest commit as a checkpoint sends them; None: not known."""
    async with r.ok.env.pool.connection() as conn:
        [tip] = await gittree.tips(conn, sid)
    return (tip.head or tip.base).executable


def load_helper(workspace: Path) -> Any:
    loader = importlib.machinery.SourceFileLoader("workvm_job_hot62", str(HELPER))
    spec = importlib.util.spec_from_loader("workvm_job_hot62", loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    helper: Any = module
    helper.WORKSPACE = str(workspace)
    return helper


class Vm:
    """The work VM's side of `workvm_sync` as the runner drives it (`WorkVms.push` and `_sync`), without SSH."""

    def __init__(self, r: R10, sid: str, root: Path) -> None:
        self.r, self.sid, self.root = r, sid, root
        self.workspace = root / "vm-workspace"
        self.workspace.mkdir()
        self.helper = load_helper(self.workspace)
        self.mirror: dict[str, str] | None = None

    def _export(self, name: str, directory: str = ".") -> Path:
        exported = files.export_tar(self.r.guest.session(self.sid), directory)
        target = self.root / name
        with target.open("wb") as out:
            for chunk in exported.stream:
                out.write(chunk)
        return target

    def to_vm(self) -> sync.PushPlan:
        exported = self._export("export.tar")
        plan = sync.plan_push(self.mirror, sync.read_export(exported))
        packed = self.root / "push.tar"
        sync.write_push_tar(exported, plan, packed, "")
        with packed.open("rb") as source:
            self.helper.apply(".", source, io.StringIO())
        self.mirror = plan.manifest
        return plan

    def from_vm(self, root: str) -> sync.MergeResult:
        packed = self.root / "vm.tar"
        with packed.open("wb") as out:
            self.helper.pack(root, out)
        workspace = self._export("ws.tar", root)
        merged = self.root / "merged.tar"
        pushed = None if self.mirror is None else below(self.mirror, root)  # as `WorkVms._sync`
        outcome = sync.merge_from_vm(workspace, packed, pushed, merged)
        with merged.open("rb") as body:
            files.import_tar(self.r.guest.session(self.sid), root, body, replace=True)
        return outcome


def test_a_100755_file_goes_through_checkout_vm_and_back_unchanged_and_a_new_script_is_committed_100755(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    github = start_github(world=world())
    main = repo(github).refs["refs/heads/main"]
    assert files_of(github, main)["run.sh"][0] == gitobj.EXEC_MODE

    async def body(r: R10) -> None:
        sid = await r.session()
        await guest_version(r, NEW_GUEST)
        op = await r.run(sid, "github.checkout", {"repo": REPO})
        assert op.state == "succeeded", op.answer
        assert op.checked is not None
        assert op.checked["data"]["modes"] is True
        root = r.guest.work(sid) / DIR
        assert (mode(root / "run.sh"), mode(root / "README.md")) == (0o700, 0o600)

        vm = Vm(r, sid, tmp_path)
        vm.to_vm()
        in_vm = vm.workspace / DIR
        assert (mode(in_vm / "run.sh"), mode(in_vm / "README.md")) == (0o755, 0o644)
        unchanged = vm.from_vm(DIR)
        assert (unchanged.files, unchanged.deleted) == (0, 0)
        assert (mode(root / "run.sh"), mode(root / "README.md")) == (0o700, 0o600)
        # unchanged and back: no difference against the branch
        same = await r.run(sid, "github.commit", {"repo": REPO, "branch": "work", "message": "Nothing."})
        assert refused(same) == "no_changes"

        # a new script made executable in the VM comes back executable and is committed 100755
        (in_vm / "bin").mkdir()
        (in_vm / "bin" / "tool.sh").write_text("#!/bin/sh\necho tool\n")
        (in_vm / "bin" / "tool.sh").chmod(0o755)
        back = vm.from_vm(DIR)
        assert back.files == 1
        assert mode(root / "bin" / "tool.sh") == 0o700
        made = await r.run(sid, "github.commit", {"repo": REPO, "branch": "work", "message": "Add a tool."})
        assert made.state == "succeeded", made.answer
        assert made.result is not None
        assert made.result["files_changed"] == 1
        after = files_of(github, made.result["commit_sha"])
        assert after["bin/tool.sh"] == (gitobj.EXEC_MODE, b"#!/bin/sh\necho tool\n")
        assert after["run.sh"][0] == gitobj.EXEC_MODE
        assert after["README.md"][0] == gitobj.FILE_MODE
        assert after["link"][0] == gitobj.LINK_MODE

    run10(store_dsn, github, tmp_path, body)


def test_chmod_in_the_workspace_sets_and_removes_the_execute_bit_and_a_mode_change_alone_is_committed(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    github = start_github(world=world())
    main = repo(github).refs["refs/heads/main"]
    before = files_of(github, main)

    async def body(r: R10) -> None:
        sid = await r.session()
        await guest_version(r, NEW_GUEST)
        op = await r.run(sid, "github.checkout", {"repo": REPO})
        assert op.state == "succeeded", op.answer
        executable = frozenset(path for path, (kind, _data) in before.items() if kind == gitobj.EXEC_MODE)
        assert "run.sh" in executable
        assert await recorded(r, sid) == executable
        root = r.guest.work(sid) / DIR
        (root / "run.sh").chmod(0o600)  # remove the execute bit
        (root / "README.md").chmod(0o700)  # set it
        (root / "new.sh").write_text("#!/bin/sh\n")
        (root / "new.sh").chmod(0o755)
        made = await r.run(sid, "github.commit", {"repo": REPO, "branch": "work", "message": "Modes."})
        assert made.state == "succeeded", made.answer
        assert made.result is not None
        assert made.result["files_changed"] == 3
        assert await recorded(r, sid) == (executable - {"run.sh"}) | {"README.md", "new.sh"}
        after = files_of(github, made.result["commit_sha"])
        assert after["run.sh"] == (gitobj.FILE_MODE, before["run.sh"][1])
        assert after["README.md"] == (gitobj.EXEC_MODE, before["README.md"][1])
        assert after["new.sh"] == (gitobj.EXEC_MODE, b"#!/bin/sh\n")
        assert {path: value for path, value in after.items() if path not in ("run.sh", "README.md", "new.sh")} == {
            path: value for path, value in before.items() if path not in ("run.sh", "README.md")
        }

    run10(store_dsn, github, tmp_path, body)


def test_a_directory_imported_before_hot62_keeps_the_parent_modes_of_existing_files(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    github = start_github(world=world())

    async def body(r: R10) -> None:
        sid = await r.session()
        await guest_version(r, OLD_GUEST)
        op = await r.run(sid, "github.checkout", {"repo": REPO})  # a guest before HOT-62
        assert op.state == "succeeded", op.answer
        assert op.checked is not None
        assert op.checked["data"]["modes"] is False
        root = r.guest.work(sid) / DIR
        (root / "run.sh").chmod(0o600)  # as such a guest imported it
        await guest_version(r, NEW_GUEST)  # the VM's guest now names modes, the directory still lacks them
        (root / "new.sh").write_text("#!/bin/sh\n")
        (root / "new.sh").chmod(0o700)
        made = await r.run(sid, "github.commit", {"repo": REPO, "branch": "work", "message": "Add."})
        assert made.state == "succeeded", made.answer
        assert made.result is not None
        assert made.result["files_changed"] == 1
        assert await recorded(r, sid) is None  # the directory does not hold git's modes: nothing to compare with
        after = files_of(github, made.result["commit_sha"])
        assert after["run.sh"][0] == gitobj.EXEC_MODE  # not taken from the directory
        assert after["new.sh"][0] == gitobj.EXEC_MODE  # a new file takes its workspace mode
        # a checkout with the new guest makes the directory's modes count
        pushed = await r.run(
            sid, "github.push", {"repo": REPO, "branch": "work", "commit_sha": made.result["commit_sha"]}
        )
        assert pushed.state == "succeeded", pushed.answer
        again = await r.run(sid, "github.checkout", {"repo": REPO, "ref": "work"})
        assert again.state == "succeeded", again.answer
        assert {"run.sh", "new.sh"} <= (await recorded(r, sid) or frozenset())
        (r.guest.work(sid) / DIR / "run.sh").chmod(0o600)
        moved = await r.run(sid, "github.commit", {"repo": REPO, "branch": "work", "message": "Not executable."})
        assert moved.state == "succeeded", moved.answer
        assert files_of(github, moved.result["commit_sha"])["run.sh"][0] == gitobj.FILE_MODE  # type: ignore[index]

    run10(store_dsn, github, tmp_path, body)


def test_an_old_work_image_without_modes_keeps_the_workspace_mode_of_its_files(tmp_path: Path) -> None:
    """A pack of a helper from before HOT-62 (no `executable`, every member `0644`): `run.sh`, executable in the
    workspace and edited in the VM, stays executable; `new.sh`, made in the VM, is not."""
    workspace = tmp_path / "ws.tar"
    data = {"run.sh": b"echo run\n", "new.sh": b"echo new\n", "README.md": b"hi\n"}
    vm = {**data, "run.sh": b"echo edited\n"}
    manifest = {
        "files": [
            {
                "path": "README.md",
                "size": 3,
                "sha256": hashlib.sha256(data["README.md"]).hexdigest(),
                "mode": "100644",
            },
            {"path": "run.sh", "size": 9, "sha256": hashlib.sha256(data["run.sh"]).hexdigest(), "mode": "100755"},
        ],
        "skipped": [],
    }
    raw = json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()
    with workspace.open("wb") as out:
        out.write(files.member_bytes(files.MANIFEST, raw))
        out.write(files.member_bytes("README.md", data["README.md"]))
        out.write(files.member_bytes("run.sh", data["run.sh"]))
        out.write(b"\0" * 1024)
    pack = tmp_path / "vm.tar"
    listing = json.dumps({"files": ["README.md", "new.sh", "run.sh"], "excluded": []}).encode()
    with pack.open("wb") as out:
        out.write(files.member_bytes(".workvm-pack.json", listing, 0o644))
        for name in ("README.md", "new.sh", "run.sh"):
            out.write(files.member_bytes(name, vm[name], 0o644))
        out.write(b"\0" * 1024)
    merged = tmp_path / "merged.tar"
    result = sync.merge_from_vm(workspace, pack, None, merged)
    assert result.files == 2
    with tarfile.open(merged) as archive:
        modes = {member.name: member.mode for member in archive.getmembers()}
    assert modes == {"README.md": 0o600, "new.sh": 0o600, "run.sh": 0o700}


def test_merge_base_keeps_the_merged_modes_and_a_chmod_not_committed_is_a_change(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    github = start_github(world=pull_world(**{"tool.sh": {"content": "echo tool\n", "mode": "100755"}}))
    advance(github, "main", {"other.txt": "other\n", "base.sh": {"content": "echo base\n", "mode": "100755"}})

    async def body(r: R10) -> None:
        sid = await r.session()
        await guest_version(r, NEW_GUEST)
        op = await r.run(sid, "github.checkout", {"repo": REPO, "ref": "feature"})
        assert op.state == "succeeded", op.answer
        root = r.guest.work(sid) / DIR
        assert mode(root / "tool.sh") == 0o700
        (root / "tool.sh").chmod(0o600)  # not committed
        dirty = await r.run(sid, "github.merge_base", {"repo": REPO, "number": 1})
        assert refused(dirty) == "workspace_dirty"
        assert "tool.sh" in dirty.answer["error"]["message"]  # type: ignore[index]
        (root / "tool.sh").chmod(0o700)
        merged = await r.run(sid, "github.merge_base", {"repo": REPO, "number": 1})
        assert merged.state == "succeeded", merged.answer
        assert merged.checked is not None
        assert merged.checked["data"]["modes"] is True
        assert (mode(root / "tool.sh"), mode(root / "base.sh"), mode(root / "other.txt")) == (0o700, 0o700, 0o600)
        made = await r.run(
            sid, "github.commit", {"repo": REPO, "branch": "feature", "message": "Merge.", "merge": True}
        )
        assert made.state == "succeeded", made.answer
        after = merged_files(github, made.result["commit_sha"])  # type: ignore[index]
        assert (after["tool.sh"][0], after["base.sh"][0], after["other.txt"][0]) == (
            gitobj.EXEC_MODE,
            gitobj.EXEC_MODE,
            gitobj.FILE_MODE,
        )

    run10(store_dsn, github, tmp_path, body)


def test_a_chmod_on_a_prepared_merge_is_a_change_as_well(store_dsn: str, start_github: Any, tmp_path: Path) -> None:
    """The workspace equals the remembered preparation, not the head: a `chmod` not committed is still a change (the
    remembered digest names the execute bits), so a second `github.merge_base` never replaces it silently."""
    github = start_github(world=pull_world(**{"tool.sh": {"content": "echo tool\n", "mode": "100755"}}))
    advance(github, "main", {"other.txt": "other\n"})

    async def body(r: R10) -> None:
        sid = await r.session()
        await guest_version(r, NEW_GUEST)
        assert (await r.run(sid, "github.checkout", {"repo": REPO, "ref": "feature"})).state == "succeeded"
        first = await r.run(sid, "github.merge_base", {"repo": REPO, "number": 1})
        assert first.state == "succeeded", first.answer
        root = r.guest.work(sid) / DIR
        (root / "tool.sh").chmod(0o600)  # not committed
        advance(github, "main", {"more.txt": "more\n"})
        dirty = await r.run(sid, "github.merge_base", {"repo": REPO, "number": 1})
        assert refused(dirty) == "workspace_dirty"
        assert "tool.sh" in dirty.answer["error"]["message"]  # type: ignore[index]
        assert mode(root / "tool.sh") == 0o600  # nothing replaced
        (root / "tool.sh").chmod(0o700)
        again = await r.run(sid, "github.merge_base", {"repo": REPO, "number": 1})
        assert again.state == "succeeded", again.answer
        assert (mode(root / "tool.sh"), (root / "more.txt").read_text()) == (0o700, "more\n")

    run10(store_dsn, github, tmp_path, body)


def test_a_chmod_after_the_branch_moved_is_a_change_as_well(store_dsn: str, start_github: Any, tmp_path: Path) -> None:
    """The workspace equals the remembered checkout, the head moved on: a `chmod` not committed is still refused."""
    github = start_github(world=pull_world(**{"tool.sh": {"content": "echo tool\n", "mode": "100755"}}))
    advance(github, "main", {"other.txt": "other\n"})

    async def body(r: R10) -> None:
        sid = await r.session()
        await guest_version(r, NEW_GUEST)
        assert (await r.run(sid, "github.checkout", {"repo": REPO, "ref": "feature"})).state == "succeeded"
        advance(github, "feature", {"pushed.txt": "pushed elsewhere\n"})
        root = r.guest.work(sid) / DIR
        (root / "tool.sh").chmod(0o600)  # not committed
        dirty = await r.run(sid, "github.merge_base", {"repo": REPO, "number": 1})
        assert refused(dirty) == "workspace_dirty"
        assert "tool.sh" in dirty.answer["error"]["message"]  # type: ignore[index]
        assert mode(root / "tool.sh") == 0o600
        (root / "tool.sh").chmod(0o700)  # as checked out: clean against the remembered checkout
        clean = await r.run(sid, "github.merge_base", {"repo": REPO, "number": 1})
        assert clean.state == "succeeded", clean.answer

    run10(store_dsn, github, tmp_path, body)


def test_a_committed_chmod_not_pushed_yet_asks_for_the_push(store_dsn: str, start_github: Any, tmp_path: Path) -> None:
    """Only a mode changed, committed but not pushed: the content equals the head, yet the refusal is the push one,
    not the one for changes that are not committed; once pushed the merge goes ahead."""
    github = start_github(world=pull_world(**{"tool.sh": {"content": "echo tool\n", "mode": "100755"}}))
    advance(github, "main", {"other.txt": "other\n"})

    async def body(r: R10) -> None:
        sid = await r.session()
        await guest_version(r, NEW_GUEST)
        assert (await r.run(sid, "github.checkout", {"repo": REPO, "ref": "feature"})).state == "succeeded"
        root = r.guest.work(sid) / DIR
        (root / "tool.sh").chmod(0o600)
        made = await r.run(sid, "github.commit", {"repo": REPO, "branch": "feature", "message": "Not executable."})
        assert made.state == "succeeded", made.answer
        assert made.result is not None
        unpushed = await r.run(sid, "github.merge_base", {"repo": REPO, "number": 1})
        assert refused(unpushed) == "workspace_dirty"
        assert unpushed.answer["error"]["message"] == merge_base.UNPUSHED  # type: ignore[index]
        pushed = await r.run(
            sid, "github.push", {"repo": REPO, "branch": "feature", "commit_sha": made.result["commit_sha"]}
        )
        assert pushed.state == "succeeded", pushed.answer
        merged = await r.run(sid, "github.merge_base", {"repo": REPO, "number": 1})
        assert merged.state == "succeeded", merged.answer
        assert (mode(root / "tool.sh"), (root / "other.txt").read_text()) == (0o600, "other\n")

    run10(store_dsn, github, tmp_path, body)


def test_the_digest_marks_executable_files() -> None:
    files = [("run.sh", "a" * 40), ("README.md", "b" * 40)]
    assert merge_prep.digest(files) == merge_prep.digest(files, executable=frozenset())
    assert merge_prep.digest(files, executable={"run.sh"}) != merge_prep.digest(files)
    assert merge_prep.digest(files, executable={"run.sh"}) == merge_prep.digest(
        list(reversed(files)), executable={"run.sh"}
    )


def test_mode_changes_and_executables_of_a_tree() -> None:
    head = {
        "run.sh": (gitobj.EXEC_MODE, "a" * 40),
        "README.md": (gitobj.FILE_MODE, "b" * 40),
        "link": (gitobj.LINK_MODE, "c" * 40),
        "CLAUDE.md": (gitobj.EXEC_MODE, "d" * 40),
    }
    assert merge_base.executables(head) == frozenset({"run.sh"})  # a protected name is never imported
    assert merge_base.mode_changes({"run.sh": "100755", "README.md": "100644"}, head) == []
    assert merge_base.mode_changes({"run.sh": "100644", "README.md": "100755", "new": "100755"}, head) == [
        "README.md",
        "run.sh",
    ]
    assert merge_base.mode_changes({"link": "100644"}, head) == []  # a link is never in the workspace as such
    # a guest before HOT-62 names no modes: no mode is a change
    assert merge_base.mode_changes({"run.sh": None, "README.md": None}, head) == []
