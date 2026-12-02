"""Migration numbers in the branch keeper (HOT-54, `agent_runner.github.keeper_migrations`): the check of a branch's own
migrations against a moved base, the renames that fix a taken, doubled or gapped number, the references updated in the
branch's own files only, and the note of the notice. The keeper's rounds against the GitHub double are in
`test_keeper.py`."""

from __future__ import annotations

import asyncio
import base64
import json
from pathlib import Path
from typing import Any

import pytest

from agent_runner.github import gitobj, merge_base
from agent_runner.github import keeper_migrations as km
from agent_runner.github.migration_numbers import SERIES_PATH, Change, Finding, Series

RUNNER = Series("runner", "db/runner")
HUB = Series("hub", "db/hub")
SERIES = (RUNNER, HUB)
MODE = "100644"


def entry(text: str) -> tuple[str, str]:
    return (MODE, gitobj.blob_sha(text.encode()))


ORIGIN = {"db/runner/0001_a.sql": entry("a"), "docs/x.md": entry("x")}
BASE = {**ORIGIN, "db/runner/0002_theirs.sql": entry("theirs"), "db/hub/0001_h.sql": entry("h")}


def test_own_changes_and_the_listing_of_the_base() -> None:
    head = {"db/runner/0002_mine.sql": entry("mine"), "docs/x.md": entry("y")}
    assert km.own_changes(ORIGIN, head) == [
        Change("db/runner/0001_a.sql", "removed"),
        Change("db/runner/0002_mine.sql", "added"),
        Change("docs/x.md", "modified"),
    ]
    deeper = {**BASE, "db/runner/old/0009_x.sql": entry("o")}
    assert km.listing(SERIES, deeper) == {"runner": ["0001_a.sql", "0002_theirs.sql"], "hub": ["0001_h.sql"]}


def test_a_taken_number_is_renamed_to_the_free_one() -> None:
    head = {**ORIGIN, "db/runner/0002_mine.sql": entry("mine"), "db/runner/0005_next.sql": entry("next")}
    plan = km.check(SERIES, ORIGIN, head, BASE)
    assert plan.renames == (
        ("db/runner/0002_mine.sql", "db/runner/0003_mine.sql"),
        ("db/runner/0005_next.sql", "db/runner/0004_next.sql"),
    )
    assert plan.left == ()
    assert km.note(plan, "develop", merged=True, edited=["docs/x.md"]) == (
        "Migration numbers: develop took the numbers of new migrations of this branch, so the platform renamed them in"
        " the merge commit: db/runner/0002_mine.sql -> db/runner/0003_mine.sql, db/runner/0005_next.sql ->"
        " db/runner/0004_next.sql. References to the old names were updated in the branch's own files: docs/x.md."
    )
    told = km.note(plan, "develop", merged=False)
    assert told.startswith("Migration numbers: the new migrations of this branch do not fit develop: ")
    assert "runner 0002_mine.sql: 0002 is taken on develop; rename it to 0003_mine.sql" in told
    assert (
        "runner 0005_next.sql: 0005 leaves a gap after the last number on develop; rename it to 0004_next.sql" in told
    )
    # a number that is already free stays; only the other one moves
    kept = km.check(
        SERIES, ORIGIN, {**ORIGIN, "db/runner/0002_mine.sql": entry("m"), "db/runner/0003_ok.sql": entry("k")}, BASE
    )
    assert kept.renames == (("db/runner/0002_mine.sql", "db/runner/0004_mine.sql"),)
    assert told.endswith("never change a migration or a reference to a migration or an ADR that is on develop.")


def test_what_no_rename_fixes_is_only_named() -> None:
    head = {
        **ORIGIN,
        "db/runner/0001_a.sql": entry("edited"),
        "db/runner/Bad.sql": entry("bad"),
        "db/runner/0002_mine.sql": entry("mine"),
    }
    plan = km.check(SERIES, ORIGIN, head, BASE)
    assert plan.renames == (("db/runner/0002_mine.sql", "db/runner/0003_mine.sql"),)
    assert plan.left == (
        Finding("runner", "changed", "0001_a.sql"),
        Finding("runner", "name", "Bad.sql", 4),
    )
    merged = km.note(plan, "main", merged=True)
    assert "renamed them in the merge commit: db/runner/0002_mine.sql -> db/runner/0003_mine.sql." in merged
    assert "References" not in merged
    assert "Still to fix: runner 0001_a.sql: it is on main already and must not change" in merged
    assert "runner Bad.sql: the name is not NNNN_<name>.sql; give it the number 0004" in merged
    duplicate = km.check(
        SERIES, ORIGIN, {**ORIGIN, "db/runner/0003_x.sql": entry("1"), "db/runner/0003_y.sql": entry("2")}, BASE
    )
    assert "0003 is used twice in this branch; rename it to 0004_y.sql" in km.note(duplicate, "main", merged=False)
    # a file the base has is never moved, and nothing to say when the migrations fit
    same = km.check(SERIES, ORIGIN, {**ORIGIN, "db/runner/0002_theirs.sql": entry("mine")}, BASE)
    assert same.renames == ()
    assert (
        km.note(km.check(SERIES, ORIGIN, {**ORIGIN, "db/runner/0003_ok.sql": entry("ok")}, BASE), "main", merged=True)
        == ""
    )


def test_apply_renames_and_updates_only_the_branchs_own_text_files(tmp_path: Path) -> None:
    store = merge_base.Store(tmp_path / "blobs")
    texts = {
        "db/runner/0002_mine.sql": "CREATE TABLE mine ();\n",
        "docs/mine.md": "see 0002_mine, not 0002_mine_v2 or x0002_mine\n",
        "docs/base.md": "0002_mine of the base\n",
        "docs/binary.bin": "0002_mine\x00",
        "docs/missing.md": "0002_mine\n",
        "docs/plain.md": "nothing\n",
    }
    for path, text in texts.items():
        if path != "docs/missing.md":
            store.put(text.encode())
    result = {path: entry(text) for path, text in texts.items()}
    result["link"] = ("120000", gitobj.blob_sha(b"0002_mine"))
    base = {"docs/base.md": result["docs/base.md"]}
    plan = km.check(SERIES, ORIGIN, {**ORIGIN, "db/runner/0002_mine.sql": result["db/runner/0002_mine.sql"]}, BASE)
    assert plan.renames == (("db/runner/0002_mine.sql", "db/runner/0003_mine.sql"),)
    out, edited = km.apply(plan, result, base, store)
    assert "db/runner/0002_mine.sql" not in out
    assert out["db/runner/0003_mine.sql"] == result["db/runner/0002_mine.sql"]  # the bytes and their checksum stay
    assert edited == ["docs/mine.md"]
    assert store.read(out["docs/mine.md"][1]) == b"see 0003_mine, not 0002_mine_v2 or x0002_mine\n"
    for kept in ("docs/base.md", "docs/binary.bin", "docs/missing.md", "docs/plain.md", "link"):
        assert out[kept] == result[kept]
    # a source that is gone, or a target that exists: nothing moves
    gone = km.Plan(plan.assessment, (("db/runner/nope.sql", "db/runner/0003_mine.sql"),))
    assert km.apply(gone, result, base, store) == (result, [])
    taken = km.Plan(plan.assessment, (("db/runner/0002_mine.sql", "docs/plain.md"),))
    assert km.apply(taken, result, base, store) == (result, [])


def test_a_large_file_is_left_alone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = merge_base.Store(tmp_path / "blobs")
    big = b"0002_mine " * 4
    store.put(big)
    result = {"db/runner/0002_mine.sql": entry("m"), "docs/big.md": (MODE, gitobj.blob_sha(big))}
    monkeypatch.setattr(km, "TEXT_MAX", 10)
    plan = km.check(SERIES, ORIGIN, {**ORIGIN, **result}, BASE)
    out, edited = km.apply(plan, result, {}, store)
    assert (edited, out["docs/big.md"]) == ([], result["docs/big.md"])


class Blobs:
    """`GET /git/blobs/{sha}` of `merge_base.blob` in memory."""

    def __init__(self, content: bytes) -> None:
        self.content = content

    async def request(self, method: str, path: str) -> Any:
        class Answer:
            def __init__(self, content: bytes) -> None:
                self.data = {"encoding": "base64", "content": base64.b64encode(content).decode()}

        return Answer(self.content)


def test_the_declaration_of_the_base_tree() -> None:
    declaration = json.dumps({"series": [{"name": "runner", "dir": "db/runner"}]}).encode()
    base = {SERIES_PATH: (MODE, gitobj.blob_sha(declaration))}
    client: Any = Blobs(declaration)
    assert asyncio.run(km.declared(client, "o/r", base)) == (RUNNER,)
    assert asyncio.run(km.declared(client, "o/r", {})) == ()
    broken = b"{}"
    other: Any = Blobs(broken)
    assert asyncio.run(km.declared(other, "o/r", {SERIES_PATH: (MODE, gitobj.blob_sha(broken))})) == ()


def test_long_lists_are_cut() -> None:
    names = [f"f{n}" for n in range(km.NAMED_MAX + 2)]
    assert km._named(names).endswith("f19 and 2 more")
