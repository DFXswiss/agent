"""The pack of a session's commit: read strictly, every size checked before memory is used for it (ADR-5951)."""

from __future__ import annotations

import hashlib
import zlib

import pytest

from agent_gitmirror import pack
from agent_runner.github import gitsend
from tests.platform.gitmirror.kit import commit_of

SHA = "1" * 40
RAW = bytes.fromhex(SHA)
COMMIT = f"tree {SHA}\nauthor a\n\nmessage".encode()


def closed(body: bytes) -> bytes:
    return body + hashlib.sha1(body, usedforsecurity=False).digest()


def packed(*entries: bytes, count: int | None = None) -> bytes:
    """A pack with a right checksum around `entries`, whatever they hold."""
    number = len(entries) if count is None else count
    return closed(b"PACK\x00\x00\x00\x02" + number.to_bytes(4, "big") + b"".join(entries))


def entry(code: int, content: bytes, size: int | None = None) -> bytes:
    """An entry of less than 16 bytes as its head says, or of `size`."""
    return bytes([(code << 4) | (len(content) if size is None else size)]) + zlib.compress(content)


def test_a_pack_and_what_it_names() -> None:
    made = commit_of({"a.txt": "a\n", "big.txt": "line\n" * 50_000, "c.txt": "a\n"}, "2" * 40, "3" * 40)
    found = pack.read(made.pack)
    assert (found.commit, found.parents) == (made.sha, ("2" * 40, "3" * 40))
    assert list(found.held) == made.ids
    assert {sha: kind for sha, kind in found.held.items() if kind != "commit"} == found.named


def test_a_tree_names_subtrees_links_and_no_submodule() -> None:
    lines = [(b"40000", b"dir", b"\1"), (b"100755", b"run", b"\2"), (b"120000", b"to", b"\3"), (b"160000", b"x", b"\4")]
    tree = b"".join(mode + b" " + name + b"\0" + byte * 20 for mode, name, byte in lines)
    found = pack.read(gitsend.pack([("tree", tree), ("commit", COMMIT)]))
    assert found.named == {"01" * 20: "tree", "02" * 20: "blob", "03" * 20: "blob", SHA: "tree"}


@pytest.mark.parametrize(
    ("data", "why"),
    [
        (b"", "no pack"),
        (closed(b"PACK\x00\x00\x00\x03" + bytes(4)), "no pack"),
        (gitsend.pack([("commit", COMMIT)])[:-1] + b"\0\0", "checksum"),
        (packed(count=pack.OBJECTS + 1), "too many objects"),
        (packed(), "end"),
        (packed(entry(3, b"only")), "end"),
        (packed(entry(3, b"a"), count=2), "entry"),
        (packed(b"\xb0" + b"\x80" * 9), "entry"),
        (packed(entry(4, b"tag")), "kind"),
        (packed(entry(7, b"delta")), "kind"),
        (packed(entry(3, b"short", 9)), "size"),
        (packed(entry(3, b"longer", 2)), "size"),
        (packed(entry(3, b"x" * 9)[:-4]), "entry ends early"),
        (packed(b"\x33abcdefgh"), "compression"),
        (gitsend.pack([("commit", COMMIT), ("commit", COMMIT + b"!")]), "more than one commit"),
        (gitsend.pack([("commit", b"no tree\n\n")]), "commit"),
        (gitsend.pack([("commit", b"tree " + b"g" * 40 + b"\n\n")]), "commit"),
        (gitsend.pack([("commit", COMMIT.replace(b"author a", b"parent 12"))]), "commit"),
        (gitsend.pack([("tree", b"100644 a")]), "tree"),
        (gitsend.pack([("tree", b"100644a\0" + RAW)]), "tree"),
        (gitsend.pack([("tree", b"100644 \0" + RAW)]), "tree"),
        (gitsend.pack([("tree", b"100666 a\0" + RAW)]), "tree"),
        (gitsend.pack([("tree", b"100644 a\0" + RAW[:-1])]), "tree"),
        (gitsend.pack([("tree", b"100644 a\0" + RAW + b"40000 b\0" + RAW)]), "an object named as two kinds"),
        (closed(gitsend.pack([("commit", COMMIT)])[:-20] + b"more"), "end"),
    ],
)
def test_a_body_that_is_no_such_pack(data: bytes, why: str) -> None:
    with pytest.raises(pack.PackInvalid, match=f"^{why}$"):
        pack.read(data)


def test_a_pack_that_unpacks_to_far_more_than_it_weighs(monkeypatch: pytest.MonkeyPatch) -> None:
    """Refused by what its entries say, and an entry that says too little is not unpacked beyond that."""
    monkeypatch.setattr(pack, "CONTENT_BYTES", 1_000_000)
    with pytest.raises(pack.PackInvalid, match=r"^too much content$"):
        pack.read(gitsend.pack([("blob", bytes(600_000)), ("blob", b"\1" * 600_000), ("commit", COMMIT)]))
    with pytest.raises(pack.PackInvalid, match=r"^size$"):
        pack.read(packed(entry(3, bytes(50_000_000), 5)))
