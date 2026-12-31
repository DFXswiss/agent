"""U-RUN-github (ADR-4717): whether a pack holds everything its wanted commits reach (`agent_runner.github.gitwhole`),
read object by object under the IDs the contents have."""

from __future__ import annotations

import pytest

from agent_doubles.github import gitpack
from agent_doubles.github.objects import TreeEntry
from agent_runner.github import gitobj, gitsend, gitwhole, gitwire

from .test_gitdata import Served

Objects = list[tuple[str, bytes]]


def history(fmt: str = gitobj.SHA1) -> tuple[Served, list[str]]:
    """Two commits with a subtree, an executable, a link and a submodule."""
    served = Served(fmt)
    store = served.store
    one = store.put_blob(b"one\n")
    inner = store.put_tree([TreeEntry("x.py", gitobj.FILE_MODE, one)])
    entries = [
        TreeEntry("dir", gitobj.TREE_MODE, inner),
        TreeEntry("link", gitobj.LINK_MODE, store.put_blob(b"dir/x.py")),
        TreeEntry("run", gitobj.EXEC_MODE, one),
    ]
    first = served.commit()
    return served, [first, served.commit(first, tree=store.put_tree(entries))]


def objects(served: Served, wants: list[str]) -> Objects:
    found = gitpack.reachable(served.store, wants)
    return [(kind, gitpack._payload(served.store, name, kind)) for name, kind in found]


def pack(items: Objects, fmt: str = gitobj.SHA1) -> memoryview:
    return memoryview(gitsend.pack(items, fmt))


@pytest.mark.parametrize("fmt", [gitobj.SHA1, gitobj.SHA256])
def test_a_whole_history_passes_in_any_order(fmt: str) -> None:
    served, commits = history(fmt)
    items = objects(served, commits)
    gitwhole.check(pack(items, fmt), commits)
    gitwhole.check(pack(items[::-1], fmt), commits[-1:])


def test_every_object_the_commits_reach_must_be_there() -> None:
    served, commits = history()
    items = objects(served, commits)
    for missing in range(len(items)):
        with pytest.raises(gitwire.WireInvalid, match="lacks an object"):
            gitwhole.check(pack(items[:missing] + items[missing + 1 :]), commits[-1:])


def test_an_object_counts_only_as_the_kind_it_is_named_as() -> None:
    """A tree entry that names a commit as a file, and a wanted ID that is a tree."""
    served, commits = history()
    items = objects(served, commits)
    entry = [(gitobj.FILE_MODE, "a", commits[0])]
    tree = gitobj.tree_content(entry, gitobj.SHA1)
    commit = b"tree %s\nauthor A <a@example.com> 0 +0000\n" % gitobj.object_sha("tree", tree).encode()
    odd = gitobj.object_sha("commit", commit)
    with pytest.raises(gitwire.WireInvalid, match="lacks an object"):
        gitwhole.check(pack([*items, ("tree", tree), ("commit", commit)]), [odd])
    with pytest.raises(gitwire.WireInvalid, match="lacks an object"):
        gitwhole.check(pack(items), [served.tree])


def test_a_submodule_and_a_mode_git_no_longer_writes_are_taken() -> None:
    served = Served()
    one = served.store.put_blob(b"one\n")
    oid = bytes.fromhex(one)
    tree = b"100664 a\0" + oid + b"040000 d\0" + bytes.fromhex(served.tree) + b"160000 vendor\0" + b"\xaa" * 20
    commit = b"tree %s\nauthor A <a@example.com> 0 +0000\n\nm\n" % gitobj.object_sha("tree", tree).encode()
    known: Objects = [("blob", b"one\n"), ("tree", gitpack._payload(served.store, served.tree, "tree"))]
    gitwhole.check(
        pack([*known, ("tree", tree), ("commit", commit), ("tag", b"object x\n")]),
        [gitobj.object_sha("commit", commit)],
    )


@pytest.mark.parametrize(
    ("item", "reason"),
    [
        (("commit", b"no tree\n"), "names no tree"),
        (("tree", b"100644 a\0short"), "malformed"),
        (("tree", b"100644\0" + bytes(20)), "malformed"),
        (("tree", b"100644 " * 150_000), "malformed"),
    ],
    ids=["commit", "short", "nameless", "endless"],
)
def test_a_malformed_commit_or_tree_is_refused(item: tuple[str, bytes], reason: str) -> None:
    """The last tree has no end of a name: searched for from each of its entries it would take many minutes."""
    with pytest.raises(gitwire.WireInvalid, match=reason):
        gitwhole.check(pack([item]), ["a" * 40])


def test_a_check_ends_at_its_bounds() -> None:
    served, commits = history()
    found = pack(objects(served, commits))
    with pytest.raises(gitwire.WireInvalid, match="too large"):
        gitwhole.check(found, commits, limit=10)
    with pytest.raises(TimeoutError):
        gitwhole.check(found, commits, seconds=-1.0)


def test_one_object_has_a_bound_of_its_own(monkeypatch: pytest.MonkeyPatch) -> None:
    found = pack([("blob", bytes(100))])
    monkeypatch.setattr(gitwire, "OBJECT_BYTES", 100)
    assert len(list(gitwire.entries(found, limit=1 << 20))) == 1
    monkeypatch.setattr(gitwire, "OBJECT_BYTES", 99)
    with pytest.raises(gitwire.WireInvalid, match="too large"):
        list(gitwire.entries(found, limit=1 << 20))
