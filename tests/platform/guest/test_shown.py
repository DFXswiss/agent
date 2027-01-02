"""U-GST-shown: the path a session's program sees its session directory under (``agent_guest.shown``; ADR-072
amendment of 2027-01-02, ADR-5806 step 5), and the PreToolUse policy of a session whose program names its workspace by
another text than the directory has on disk."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from agent_guest import shown
from agent_guest.policy import Policy

OWN = "01a1ee56-5e00-7003-8f1b-340691d99f03"
ROOT = "01a1ee56-5e00-7003-8f1b-340691d99fa0"
OTHER = "01a1ee56-5e00-7003-8f1b-340691d99fb0"


@pytest.mark.parametrize(
    ("cwd", "found"),
    [
        (f"/srv/sessions/{ROOT}/work", ROOT),
        (f"/srv/sessions/{ROOT}/work/", None),
        (f"/srv/sessions/{ROOT}/home", None),
        (f"/srv/sessions/{ROOT}", None),
        (f"/srv/elsewhere/{ROOT}/work", None),
        (f"/srv/sessions/sub/{ROOT}/work", None),
        ("/srv/sessions/not-a-session/work", None),
        (f"/srv/sessions/{ROOT.upper()}/work", None),
        (f"/srv/sessions/{ROOT}x/work", None),
        ("/work", None),
        ("work", None),
    ],
)
def test_the_root_a_work_directory_names(cwd: str, found: str | None) -> None:
    assert shown.root_of(cwd, "/srv/sessions") == found


def test_the_record_of_a_session_directory(tmp_path: Path) -> None:
    base = tmp_path / OWN
    base.mkdir()
    assert shown.read_root(str(base)) is None
    assert shown.base(str(base)) == str(base)
    assert shown.work(f"{base}/work") == f"{base}/work"
    shown.write_root(str(base), ROOT)
    record = base / shown.ROOT_FILE
    assert record.read_text() == f"{ROOT}\n"
    assert record.stat().st_mode & 0o777 == 0o600
    assert shown.read_root(str(base)) == ROOT
    assert shown.base(str(base)) == str(tmp_path / ROOT)
    assert shown.work(f"{base}/work") == str(tmp_path / ROOT / "work")
    with pytest.raises(FileExistsError):
        shown.write_root(str(base), OTHER)  # a record is never written over
    assert shown.read_root(str(base)) == ROOT


@pytest.mark.parametrize(
    "content", [b"", b"\n", b"not a session\n", ROOT.encode() + b"\n\n", b" " + ROOT.encode(), b"\xff" * 40, b"x" * 200]
)
def test_a_record_that_names_no_session_is_no_record(tmp_path: Path, content: bytes) -> None:
    (tmp_path / shown.ROOT_FILE).write_bytes(content)
    assert shown.read_root(str(tmp_path)) is None
    assert shown.base(str(tmp_path)) == str(tmp_path)


def test_a_record_is_never_read_through_a_link_and_a_directory_is_none(tmp_path: Path) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.write_text(f"{ROOT}\n")
    linked = tmp_path / "linked"
    linked.mkdir()
    os.symlink(elsewhere, linked / shown.ROOT_FILE)
    assert shown.read_root(str(linked)) is None
    held = tmp_path / "held"
    (held / shown.ROOT_FILE).mkdir(parents=True)
    assert shown.read_root(str(held)) is None
    assert shown.read_root(str(tmp_path / "missing")) is None


def test_a_path_below_the_shown_directory_is_the_same_place_on_disk() -> None:
    seen, disk = f"/srv/sessions/{ROOT}", f"/srv/sessions/{OWN}"
    assert shown.on_disk(seen, seen, disk) == disk
    assert shown.on_disk(f"{seen}/work/a.txt", seen, disk) == f"{disk}/work/a.txt"
    assert shown.on_disk(f"{disk}/work/a.txt", seen, disk) == f"{disk}/work/a.txt"
    # only the text decides: a sibling with the same beginning, another session and a relative path are left alone
    for path in (f"{seen}x/work", f"/srv/sessions/{OTHER}/work/a.txt", "/etc/passwd", "work/a.txt", ""):
        assert shown.on_disk(path, seen, disk) == path
    assert shown.on_disk(f"{disk}/work", disk, disk) == f"{disk}/work"
    assert shown.on_disk("/anything", "", "") == "/anything"


def test_a_programs_path_as_the_control_process_finds_it(tmp_path: Path) -> None:
    base = tmp_path / OWN
    (base / "work").mkdir(parents=True)
    work = f"{base}/work"
    assert shown.disk_path(work, f"{tmp_path}/{ROOT}/work/a.txt") == f"{tmp_path}/{ROOT}/work/a.txt"  # no record
    shown.write_root(str(base), ROOT)
    assert shown.disk_path(work, f"{tmp_path}/{ROOT}/work/a.txt") == f"{work}/a.txt"
    assert shown.disk_path(work, f"{work}/a.txt") == f"{work}/a.txt"
    assert shown.disk_path(work, f"{tmp_path}/{OTHER}/work/a.txt") == f"{tmp_path}/{OTHER}/work/a.txt"


def test_a_path_on_disk_as_the_program_names_it(tmp_path: Path) -> None:
    """The inverse of ``disk_path``, for the records of the journal."""
    base = tmp_path / OWN
    (base / "work").mkdir(parents=True)
    work, seen = f"{base}/work", f"{tmp_path}/{ROOT}"
    assert shown.seen_path(work, f"{work}/a.txt") == f"{work}/a.txt"  # no record: one name
    shown.write_root(str(base), ROOT)
    assert shown.seen_path(work, str(base)) == seen
    for place in ("work", "work/a.txt", "home/.claude/settings.json"):
        assert shown.seen_path(work, f"{base}/{place}") == f"{seen}/{place}"
        assert shown.disk_path(work, shown.seen_path(work, f"{base}/{place}")) == f"{base}/{place}"
    for other in (f"{seen}/work/a.txt", f"{base}x/work", f"{tmp_path}/{OTHER}/work/a.txt", "/etc/passwd", "a.txt"):
        assert shown.seen_path(work, other) == other


class Tree:
    """A restored session ``OWN`` on disk whose program names its directory ``ROOT``; the session ``ROOT`` itself and
    a third one exist on the same disk."""

    def __init__(self, root: Path) -> None:
        self.work = root / OWN / "work"
        self.seen = root / ROOT / "work"
        self.other = root / OTHER / "work"
        self.harness = root / "harness" / f"{OWN}.md"
        for directory in (self.work / "sub", self.work / ".git", self.seen, self.other, self.harness.parent):
            directory.mkdir(parents=True)
        (self.work / "a.txt").write_text("own")
        (self.work / "sub" / "file.txt").write_text("own")
        (self.seen / "a.txt").write_text("of the session the name belongs to")
        (self.seen / "only-there.txt").write_text("of the session the name belongs to")
        (self.other / "a.txt").write_text("foreign")
        self.harness.write_text("rules")
        os.symlink(f"{self.seen}/sub", self.work / "to-sub")  # as the program writes a link: with the shown name
        os.symlink(f"{self.other}/a.txt", self.work / "to-other")
        os.symlink(f"{root / ROOT}/home/secret", self.work / "to-home")

    def policy(self, writes: bool = True) -> Policy:
        return Policy(str(self.work), str(self.harness), writes=writes, shown=str(self.seen))


@pytest.fixture
def tree(tmp_path: Path) -> Tree:
    return Tree(tmp_path.resolve())


def test_the_policy_judges_the_place_a_restored_programs_path_means(tree: Tree) -> None:
    """Inside the unit the shown name is the session's own directory, never the directory of the session the name
    belongs to: every rule is applied to the place on disk the program's path means."""
    rules = tree.policy()
    read = rules.evaluate("Read", {"file_path": f"{tree.seen}/a.txt"})
    assert (read.decision, read.rule, read.path) == ("allow", 7, f"{tree.work}/a.txt")
    # a file only the session of that name holds does not exist for this session: judged as a missing file of its own
    assert rules.evaluate("Read", {"file_path": f"{tree.seen}/only-there.txt"}).decision == "allow"
    assert rules.evaluate("Write", {"file_path": f"{tree.seen}/sub/new.txt", "content": "x"}).decision == "allow"
    assert rules.evaluate("Grep", {"pattern": "x", "path": str(tree.seen)}).decision == "allow"
    # the directory on disk stays a name of the same place (it is bound into the unit as well), and so do relative paths
    assert rules.evaluate("Read", {"file_path": f"{tree.work}/a.txt"}).decision == "allow"
    assert rules.evaluate("Read", {"file_path": "a.txt"}).path == f"{tree.work}/a.txt"
    # the rules themselves are the same
    protected = rules.evaluate("Write", {"file_path": f"{tree.seen}/.git/config"})
    assert (protected.decision, protected.rule) == ("deny", 5)
    assert rules.evaluate("Write", {"file_path": str(tree.seen)}).decision == "deny"  # the workspace itself
    home = rules.evaluate("Read", {"file_path": f"{tree.seen.parent}/home/.claude/settings.json"})
    assert (home.decision, home.rule) == ("deny", 6)
    foreign = rules.evaluate("Read", {"file_path": f"{tree.other}/a.txt"})
    assert (foreign.decision, foreign.rule) == ("deny", 6)
    assert rules.evaluate("Read", {"file_path": str(tree.harness)}).decision == "allow"
    assert tree.policy(writes=False).evaluate("Write", {"file_path": f"{tree.seen}/new.txt"}).decision == "deny"


def test_a_link_the_restored_program_wrote_is_followed_as_its_unit_follows_it(tree: Tree) -> None:
    rules = tree.policy()
    inside = rules.evaluate("Read", {"file_path": f"{tree.seen}/to-sub/file.txt"})
    assert (inside.decision, inside.path) == ("allow", f"{tree.work}/sub/file.txt")
    assert rules.evaluate("Read", {"file_path": f"{tree.work}/to-sub/file.txt"}).decision == "allow"
    assert rules.evaluate("Read", {"file_path": f"{tree.seen}/to-other"}).decision == "deny"
    assert rules.evaluate("Read", {"file_path": f"{tree.seen}/to-home"}).decision == "deny"  # own home, not workspace


def test_a_path_that_climbs_to_the_shown_directory_is_the_sessions_own(tree: Tree) -> None:
    """The unit has the session's own directory at the shown name whichever way a path comes there."""
    rules = tree.policy()
    os.symlink(f"../../{ROOT}/work/sub", tree.work / "climbs")
    os.symlink(f"../../{ROOT}/home/secret", tree.work / "climbs-home")
    for path in (
        f"{tree.work}/../../{ROOT}/work/sub/file.txt",
        f"{tree.seen}/../../{ROOT}/work/sub/file.txt",
        f"../../{ROOT}/work/sub/file.txt",
        f"{tree.work}/climbs/file.txt",
        f"{tree.seen}/climbs/file.txt",
        "climbs/file.txt",
    ):
        for tool in ("Read", "Write"):
            found = rules.evaluate(tool, {"file_path": path})
            assert (found.decision, found.path) == ("allow", f"{tree.work}/sub/file.txt"), (tool, path)
    home = rules.evaluate("Read", {"file_path": "climbs-home"})
    assert (home.decision, home.path) == ("deny", f"{tree.work.parent}/home/secret")
    for near in (f"{tree.seen}x/a.txt", f"{tree.seen.parent}x/work/a.txt", f"../../{OTHER}/work/a.txt"):
        assert rules.evaluate("Read", {"file_path": near}).decision == "deny"


def test_nothing_in_the_directory_of_the_session_the_name_belongs_to_decides(tree: Tree) -> None:
    """That session may live on the same disk and plant links: a path through its name never meets them, and the record
    of a refusal names the place that was judged."""
    rules = tree.policy()
    os.symlink(tree.work / "a.txt", tree.seen / "back")  # relays into the session and out of it
    os.symlink(tree.other / "a.txt", tree.seen / "out")
    os.symlink(tree.harness, tree.seen / "a-harness")
    os.symlink(tree.other, tree.seen / "sub")
    for name in ("back", "out", "a-harness"):
        os.symlink(f"../../{ROOT}/work/{name}", tree.work / f"via-{name}")
        for path in (f"via-{name}", f"{tree.seen}/{name}", f"../../{ROOT}/work/{name}"):
            found = rules.evaluate("Read", {"file_path": path})
            assert (found.decision, found.path) == ("allow", f"{tree.work}/{name}"), path  # a missing file of its own
    os.symlink(f"../../{ROOT}/work/sub/file.txt", tree.work / "via-sub")
    assert rules.evaluate("Read", {"file_path": "via-sub"}).path == f"{tree.work}/sub/file.txt"
    # relays out of the workspace by the session's own links: refused, and journaled as the place they lead to
    os.symlink(f"../../{ROOT}/work/to-other", tree.work / "via-own-link")
    refused = rules.evaluate("Read", {"file_path": "via-own-link"})
    assert (refused.decision, refused.path) == ("deny", f"{tree.other}/a.txt")
    shown.write_root(str(tree.work.parent), ROOT)
    for path in ("via-own-link", f"{tree.seen.parent}/back", "to-home"):
        judged = rules.evaluate("Read", {"file_path": path})
        assert judged.decision == "deny"
        assert judged.path is not None
        assert not judged.path.startswith(f"{tree.seen.parent}/")  # so the shown name in a record is its own directory
        assert shown.disk_path(str(tree.work), shown.seen_path(str(tree.work), judged.path)) == judged.path


def test_without_the_shown_name_its_paths_are_another_sessions(tree: Tree) -> None:
    """A mapping that was forgotten is a refusal: the shown name is then the directory of the session it belongs to."""
    plain = Policy(str(tree.work), str(tree.harness))
    denied = plain.evaluate("Read", {"file_path": f"{tree.seen}/a.txt"})
    assert (denied.decision, denied.rule) == ("deny", 6)
    assert plain.evaluate("Write", {"file_path": f"{tree.seen}/new.txt"}).decision == "deny"
    assert plain.evaluate("Read", {"file_path": f"{tree.work}/to-sub/file.txt"}).decision == "deny"
    assert plain.evaluate("Read", {"file_path": f"{tree.work}/a.txt"}).decision == "allow"
