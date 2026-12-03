"""Migration numbers in the branch keeper (HOT-54, `agent_runner.github.keeper_migrations`): the check of a branch's own
migrations against a moved base, the renumbering that keeps their order, hub and runner at once, names that also name
another migration, references updated only in the branch's own lines, renamed migrations that keep their bytes, and
the note of the notice. The keeper's rounds against the GitHub double are in `test_keeper.py`."""

from __future__ import annotations

import asyncio
import base64
import json
from pathlib import Path
from typing import Any

import pytest

from agent_runner.github import gitobj, merge_base
from agent_runner.github import keeper_migrations as km
from agent_runner.github.migration_numbers import IDS_PATH, SERIES_PATH, Change, Finding, Series

RUNNER = Series("runner", "db/runner")
HUB = Series("hub", "db/hub")
SERIES = (RUNNER, HUB)
MODE = "100644"


def entry(text: str) -> tuple[str, str]:
    return (MODE, gitobj.blob_sha(text.encode()))


ORIGIN = {"db/runner/0001_a.sql": entry("a"), "db/hub/0001_h.sql": entry("h"), "docs/x.md": entry("x")}
BASE = {**ORIGIN, "db/runner/0002_theirs.sql": entry("theirs")}


def branch(**files: str) -> dict[str, tuple[str, str]]:
    """The merge base plus new files of the branch (`db__runner__0002_x_sql` stands for `db/runner/0002_x.sql`)."""
    added = {name.replace("__", "/").removesuffix("_sql") + ".sql": entry(text) for name, text in files.items()}
    return {**ORIGIN, **added}


def test_own_changes_and_the_listing_of_the_base() -> None:
    head = {"db/runner/0002_mine.sql": entry("mine"), "docs/x.md": entry("y"), "db/hub/0001_h.sql": entry("h")}
    assert km.own_changes(ORIGIN, head) == [
        Change("db/runner/0001_a.sql", "removed"),
        Change("db/runner/0002_mine.sql", "added"),
        Change("docs/x.md", "modified"),
    ]
    deeper = {**BASE, "db/runner/old/0009_x.sql": entry("o")}
    assert km.listing(SERIES, deeper) == {"runner": ["0001_a.sql", "0002_theirs.sql"], "hub": ["0001_h.sql"]}


def test_a_taken_number_renumbers_the_branchs_migrations_in_their_order() -> None:
    """Develop took 0002; the branch's 0002_create and the free 0003_alter both move, CREATE still before ALTER."""
    head = branch(db__runner__0002_create_sql="CREATE", db__runner__0003_alter_sql="ALTER")
    plan = km.check(SERIES, ORIGIN, head, BASE)
    assert plan.renames == (
        ("db/runner/0002_create.sql", "db/runner/0003_create.sql"),
        ("db/runner/0003_alter.sql", "db/runner/0004_alter.sql"),
    )
    assert plan.held == ()
    merged = km.note(plan, "develop", merged=True, edited=["docs/x.md"], done=plan.renames)
    assert merged == (
        "Migration numbers: develop took the numbers of new migrations of this branch, so the platform renumbered them"
        " in the merge commit, in their order: db/runner/0002_create.sql -> db/runner/0003_create.sql,"
        " db/runner/0003_alter.sql -> db/runner/0004_alter.sql. References to the old names were updated in the"
        " branch's own files: docs/x.md."
    )
    told = km.note(plan, "develop", merged=False)
    assert told.startswith("Migration numbers: the new migrations of this branch do not fit develop: ")
    assert "develop: to keep their order, rename also db/runner/0003_alter.sql -> db/runner/0004_alter.sql;" in told
    assert "runner 0002_create.sql: 0002 is taken on develop; rename it to 0003_create.sql" in told
    assert told.endswith("never change a migration or a reference to a migration or an ADR that is on develop.")
    # a merge without renames done (the renames could not be applied) tells what to rename
    assert km.note(plan, "develop", merged=True, done=[]) == told


def test_a_gap_a_duplicate_and_a_number_already_right() -> None:
    gap = km.check(SERIES, ORIGIN, branch(db__runner__0002_mine_sql="m", db__runner__0007_next_sql="n"), BASE)
    assert gap.renames == (
        ("db/runner/0002_mine.sql", "db/runner/0003_mine.sql"),
        ("db/runner/0007_next.sql", "db/runner/0004_next.sql"),
    )
    assert "0007 leaves a gap after the last number on main; rename it to 0004_next.sql" in km.note(
        gap, "main", merged=False
    )
    twice = km.check(SERIES, ORIGIN, branch(db__runner__0003_dup_sql="1", db__runner__0003_ok_sql="2"), BASE)
    assert twice.renames == (("db/runner/0003_ok.sql", "db/runner/0004_ok.sql"),)  # 0003_dup is right already
    assert "0003 is used twice in this branch; rename it to 0004_ok.sql" in km.note(twice, "main", merged=False)
    fine = km.check(SERIES, ORIGIN, branch(db__runner__0003_ok_sql="ok"), BASE)
    assert (fine.renames, km.note(fine, "main", merged=True)) == ((), "")


def test_hub_and_runner_at_once_are_numbered_apart() -> None:
    head = branch(db__runner__0002_quota_sql="r", db__hub__0002_audit_sql="h")
    plan = km.check(SERIES, ORIGIN, head, BASE)
    assert plan.renames == (("db/runner/0002_quota.sql", "db/runner/0003_quota.sql"),)  # hub 0002 is free
    assert plan.assessment.free == {"runner": 3, "hub": 2}


def test_a_name_that_also_names_another_migration_holds_every_rename() -> None:
    same_old = km.check(SERIES, ORIGIN, branch(db__runner__0002_quota_sql="r", db__hub__0002_quota_sql="h"), BASE)
    assert (same_old.renames, same_old.held) == ((), ("0002_quota",))
    assert same_old.proposed == (("db/runner/0002_quota.sql", "db/runner/0003_quota.sql"),)
    told = km.note(same_old, "develop", merged=True, done=[])
    assert "develop: the platform renamed nothing because 0002_quota also names another migration" in told
    assert (
        "runner 0002_quota.sql: 0002 is taken on develop; give it the number 0003 and a name no other migration has"
        in told
    )
    by_hand = km.note(same_old, "develop", merged=False)
    assert "0002_quota also names another migration, so check every reference to it:" in by_hand
    assert "renamed nothing" not in by_hand
    hub = {**BASE, "db/hub/0003_quota.sql": entry("h3")}
    same_new = km.check(SERIES, ORIGIN, branch(db__runner__0002_quota_sql="r"), hub)
    assert same_new.held == ("0003_quota",)


def test_two_renames_that_share_an_old_or_a_new_name_are_held() -> None:
    """Hub and runner both move a migration of the same old name, or two migrations would end on the same name: a
    reference could not be told apart, so nothing is renamed."""
    taken = {**BASE, "db/runner/0003_t2.sql": entry("t2"), "db/hub/0002_x.sql": entry("x")}
    both_move = km.check(SERIES, ORIGIN, branch(db__runner__0002_quota_sql="r", db__hub__0002_quota_sql="h"), taken)
    assert (both_move.renames, both_move.held) == ((), ("0002_quota",))
    assert both_move.proposed == (
        ("db/runner/0002_quota.sql", "db/runner/0004_quota.sql"),
        ("db/hub/0002_quota.sql", "db/hub/0003_quota.sql"),
    )
    hub = {**taken, "db/hub/0003_y.sql": entry("y")}
    same_new = km.check(SERIES, ORIGIN, branch(db__runner__0002_q_sql="r", db__hub__0009_q_sql="h"), hub)
    assert (same_new.renames, same_new.held) == ((), ("0004_q",))
    # a migration renamed only to keep the order names its number, not a name another migration has
    clash = {
        **BASE,
        "db/hub/0002_b.sql": entry("b"),
        "db/hub/0003_c.sql": entry("c"),
        "db/hub/0004_more.sql": entry("m"),
    }
    order = km.check(SERIES, ORIGIN, branch(db__runner__0002_create_sql="c", db__runner__0003_more_sql="m"), clash)
    assert order.held == ("0004_more",)
    told = km.note(order, "main", merged=False)
    assert "rename also db/runner/0003_more.sql -> the number 0004 and a name no other migration has;" in told
    assert "runner 0002_create.sql: 0002 is taken on main; rename it to 0003_create.sql" in told


def test_what_no_rename_fixes_is_only_named() -> None:
    head = {**branch(db__runner__0002_mine_sql="mine"), "db/runner/0001_a.sql": entry("edited")}
    head["db/runner/Bad.sql"] = entry("bad")
    plan = km.check(SERIES, ORIGIN, head, BASE)
    assert plan.renames == (("db/runner/0002_mine.sql", "db/runner/0003_mine.sql"),)
    merged = km.note(plan, "main", merged=True, done=plan.renames)
    assert "References" not in merged
    assert "Still to fix: runner 0001_a.sql: it is on main already and must not change" in merged
    assert "runner Bad.sql: the name is not NNNN_<name>.sql; give it the number 0004" in merged
    assert Finding("runner", "changed", "0001_a.sql") in plan.assessment.findings
    # a file the base has is never moved
    same = km.check(SERIES, ORIGIN, {**ORIGIN, "db/runner/0002_theirs.sql": entry("mine")}, BASE)
    assert same.renames == ()


def store_of(tmp_path: Path, *texts: bytes) -> merge_base.Store:
    tmp_path.mkdir(parents=True, exist_ok=True)
    store = merge_base.Store(tmp_path / "blobs")
    for text in texts:
        store.put(text)
    return store


def test_apply_changes_only_the_branchs_own_lines(tmp_path: Path) -> None:
    migration = b"-- 0002_mine: the quota table\nCREATE TABLE mine ();\n"
    texts = {
        "db/runner/0002_mine.sql": migration,
        "docs/mine.md": b"see 0002_mine, not 0002_mine_v2 or x0002_mine\n",
        "docs/both.md": b"base line names 0002_mine\nmy line names 0002_mine\n",
        "docs/unknown.md": b"0002_mine\n",
        "docs/same.md": b"0002_mine of the base\n",
        "docs/binary.bin": b"0002_mine\x00",
        "docs/zero.bin": b"nothing\x00",
        "docs/missing.md": b"0002_mine, not in the store\n",
        "docs/plain.md": b"nothing\n",
        "docs/eol.md": b"base line 0002_mine\nmy line 0002_mine\n",
        "db/hub/0002_after.sql": b"-- runs after 0002_mine\n",
    }
    base_both = b"base line names 0002_mine\n"
    base_eol = b"base line 0002_mine"  # no final line ending: the merge added a line after it
    store = store_of(
        tmp_path, base_both, base_eol, *(text for path, text in texts.items() if path != "docs/missing.md")
    )
    result = {path: (MODE, gitobj.blob_sha(text)) for path, text in texts.items()}
    result["link"] = ("120000", gitobj.blob_sha(b"0002_mine"))
    base = {
        **BASE,
        "docs/both.md": (MODE, gitobj.blob_sha(base_both)),
        "docs/eol.md": (MODE, gitobj.blob_sha(base_eol)),
        "docs/unknown.md": entry("not in the store"),
        "docs/same.md": result["docs/same.md"],
    }
    plan = km.check(SERIES, ORIGIN, {**ORIGIN, "db/runner/0002_mine.sql": result["db/runner/0002_mine.sql"]}, BASE)
    out, edited, done, left = km.apply(plan, result, base, store)
    assert done == [("db/runner/0002_mine.sql", "db/runner/0003_mine.sql")]
    # the renamed migration keeps its bytes, its header too, so its checksum stays
    assert out["db/runner/0003_mine.sql"] == result["db/runner/0002_mine.sql"]
    assert "db/runner/0002_mine.sql" not in out
    assert edited == ["docs/both.md", "docs/eol.md", "docs/mine.md"]
    assert store.read(out["docs/mine.md"][1]) == b"see 0003_mine, not 0002_mine_v2 or x0002_mine\n"
    assert store.read(out["docs/both.md"][1]) == b"base line names 0002_mine\nmy line names 0003_mine\n"
    assert store.read(out["docs/eol.md"][1]) == b"base line 0002_mine\nmy line 0003_mine\n"  # the base's line stays
    kept_paths = ("docs/unknown.md", "docs/same.md", "docs/binary.bin", "docs/missing.md", "docs/plain.md", "link")
    for kept in (*kept_paths, "docs/zero.bin", "db/hub/0002_after.sql"):  # a new migration keeps its bytes too
        assert out[kept] == result[kept]
    # what still names the old name because it was left alone is named
    assert left == ["db/hub/0002_after.sql", "docs/binary.bin", "docs/both.md", "docs/eol.md", "docs/unknown.md"]
    told = km.note(plan, "main", merged=True, edited=edited, done=done, left=left)
    assert "These files of the branch were left alone and may still name an old name (a line main has too" in told
    assert "its version on main was not read): db/hub/0002_after.sql, docs/binary.bin, docs/both.md" in told
    assert km.base_versions(plan, result, base) == {
        gitobj.blob_sha(base_both),
        gitobj.blob_sha(base_eol),
        entry("not in the store")[1],
    }
    assert km.base_versions(km.Plan(plan.assessment), result, base) == set()


def test_renames_happen_together_and_never_onto_a_path(tmp_path: Path) -> None:
    store = store_of(tmp_path)
    result = {
        "db/runner/0002_a.sql": entry("2"),
        "db/runner/0003_a.sql": entry("3"),
        "db/hub/0002_a.sql": entry("h"),
        "docs/p.md": entry("p"),
    }
    pairs = (("db/runner/0002_a.sql", "db/runner/0003_a.sql"), ("db/runner/0003_a.sql", "db/runner/0004_a.sql"))
    chain = km.Plan(km.check(SERIES, ORIGIN, ORIGIN, BASE).assessment, pairs)
    out, _edited, done, _left = km.apply(chain, result, {}, store)
    assert (out["db/runner/0003_a.sql"], out["db/runner/0004_a.sql"]) == (entry("2"), entry("3"))
    assert len(done) == 2
    for renames in (
        (("db/runner/nope.sql", "db/runner/0003_x.sql"),),  # the source is gone
        (("db/runner/0002_a.sql", "docs/p.md"),),  # the target exists
        (("db/runner/0002_a.sql", "db/runner/0009_x.sql"), ("db/runner/0003_a.sql", "db/runner/0009_x.sql")),
        # one old name in two series, or one new name in two series: a reference could not be told apart
        (("db/runner/0002_a.sql", "db/runner/0005_a.sql"), ("db/hub/0002_a.sql", "db/hub/0006_a.sql")),
        (("db/runner/0003_a.sql", "db/runner/0009_x.sql"), ("db/hub/0002_a.sql", "db/hub/0009_x.sql")),
    ):
        assert km.apply(km.Plan(chain.assessment, renames), result, {}, store) == (result, [], [], [])


def test_a_large_file_is_left_alone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    big = b"0002_mine " * 4
    store = store_of(tmp_path, big)
    result = {"db/runner/0002_mine.sql": entry("m"), "docs/big.md": (MODE, gitobj.blob_sha(big))}
    monkeypatch.setattr(km, "TEXT_MAX", 10)
    plan = km.check(SERIES, ORIGIN, {**ORIGIN, **result}, BASE)
    out, edited, _done, left = km.apply(plan, result, {}, store)
    assert (edited, out["docs/big.md"], left) == ([], result["docs/big.md"], ["docs/big.md"])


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


# -- series with IDs (ADR-504 section 6) -----------------------------------------------------------------------------

ID = 20261203101530
IDS = frozenset({"runner", "hub"})
ID_BASE = {**BASE, f"db/runner/{ID}_theirs.sql": entry("theirs id"), f"db/hub/{ID + 5}_hub.sql": entry("hub id")}


def test_numbered_migrations_of_a_branch_get_ids_in_their_order(tmp_path: Path) -> None:
    head = branch(
        db__runner__0002_create_sql="CREATE",
        db__runner__0003_alter_sql="ALTER",
        db__hub__0002_h2_sql="H",
    )
    plan = km.check(SERIES, ORIGIN, head, ID_BASE, ids=IDS)
    assert plan.renames == (
        ("db/runner/0002_create.sql", f"db/runner/{ID + 6}_create.sql"),
        ("db/runner/0003_alter.sql", f"db/runner/{ID + 7}_alter.sql"),
        ("db/hub/0002_h2.sql", f"db/hub/{ID + 8}_h2.sql"),
    )
    assert (plan.held, plan.unrewritten) == ((), ())
    told = km.note(plan, "develop", merged=False)
    assert (
        "runner 0002_create.sql: it has no ID; convert it with scripts/new_migration.py --convert;"
        f" rename it to {ID + 6}_create.sql"
    ) in told
    texts = {"db/runner/0002_create.sql": b"CREATE", "docs/mine.md": b"after 0002_create\n"}
    store = store_of(tmp_path, *texts.values())
    result = {
        **{path: (MODE, gitobj.blob_sha(text)) for path, text in texts.items()},
        "db/runner/0003_alter.sql": entry("ALTER"),
    }
    out, edited, done, _left = km.apply(plan, result, {}, store)
    assert out[f"db/runner/{ID + 6}_create.sql"] == result["db/runner/0002_create.sql"]  # the bytes stay
    assert store.read(out["docs/mine.md"][1]) == f"after {ID + 6}_create\n".encode()
    assert edited == ["docs/mine.md"]
    merged = km.note(plan, "develop", merged=True, edited=edited, done=done)
    assert merged.startswith(
        "Migration numbers: the new migrations of this branch need IDs that no other migration has (ADR-504), so the"
        f" platform gave them IDs in the merge commit, in their order: db/runner/0002_create.sql -> db/runner/{ID + 6}"
    )


def test_an_id_used_twice_is_restamped_with_the_later_ones_and_others_stay() -> None:
    head = {
        **ORIGIN,
        f"db/runner/{ID - 10}_early.sql": entry("early"),  # before the duplicate: stays
        f"db/runner/{ID}_mine.sql": entry("mine"),  # the base has this ID
        f"db/runner/{ID + 20}_later.sql": entry("later"),
        f"db/hub/{ID + 30}_hub_ok.sql": entry("hub"),
    }
    plan = km.check(SERIES, ORIGIN, head, ID_BASE, ids=IDS)
    assert plan.renames == (
        (f"db/runner/{ID}_mine.sql", f"db/runner/{ID + 31}_mine.sql"),
        (f"db/runner/{ID + 20}_later.sql", f"db/runner/{ID + 32}_later.sql"),
    )
    told = km.note(plan, "develop", merged=False)
    assert f"runner {ID}_mine.sql: its ID is used on develop or by another new migration" in told
    # a file that does not fit by name is only named, with the tool to create it and no ID of the note's own
    odd = km.check(SERIES, ORIGIN, {**ORIGIN, "db/hub/Bad.sql": entry("b")}, ID_BASE, ids=IDS)
    assert odd.renames == ()
    told = km.note(odd, "develop", merged=False)
    assert "hub Bad.sql: the name is not <id>_<name>.sql; create it with scripts/new_migration.py." in told
    # the finding requires is named with its reason; without IDs the old reason texts stay
    finding = Finding("hub", "requires", f"{ID}_x.sql")
    assert "a -- requires: line is malformed" in km._finding(finding, "develop", {}, set(), IDS)
    assert km._finding(Finding("hub", "requires", "0002_x.sql"), "develop", {}, set(), frozenset()).startswith(
        "hub 0002_x.sql: a -- requires: line"
    )


def test_a_restamp_moves_the_requirements_and_ids_start_from_the_clock(tmp_path: Path) -> None:
    """The later migration requires the restamped one: the merge commit names the new stem, as `--restamp` does."""
    mine = b"-- 20261203101530_mine: the table\nCREATE TABLE mine ();\n"
    later = f"-- requires: {ID}_mine\n-- requires: 0001_a\nALTER TABLE mine ADD x int;\n".encode()
    other = f"-- requires: {ID}_mine\n".encode()  # a new migration of the branch that is not renamed
    texts = {
        f"db/runner/{ID}_mine.sql": mine,
        f"db/runner/{ID + 20}_later.sql": later,
        f"db/hub/{ID + 40}_other.sql": other,
        "docs/m.md": f"see {ID}_mine\n".encode(),
    }
    head = {**ORIGIN, **{path: (MODE, gitobj.blob_sha(text)) for path, text in texts.items()}}
    wall = 1_800_000_000.0  # 2027-01-15 08:00:00 UTC: later than every ID, so the IDs start there
    plan = km.check(SERIES, ORIGIN, head, ID_BASE, ids=IDS, wall=wall)
    assert plan.renames == (
        (f"db/runner/{ID}_mine.sql", "db/runner/20270115080000_mine.sql"),
        (f"db/runner/{ID + 20}_later.sql", "db/runner/20270115080001_later.sql"),
    )
    assert plan.restamped == ("db/runner/20270115080000_mine.sql", "db/runner/20270115080001_later.sql")
    store = store_of(tmp_path, *texts.values())
    out, edited, done, left = km.apply(plan, {path: head[path] for path in texts}, {}, store)
    assert len(done) == 2
    assert store.read(out["db/runner/20270115080001_later.sql"][1]) == (
        b"-- requires: 20270115080000_mine\n-- requires: 0001_a\nALTER TABLE mine ADD x int;\n"
    )
    assert store.read(out[f"db/hub/{ID + 40}_other.sql"][1]) == b"-- requires: 20270115080000_mine\n"
    # the restamped file's own header comment keeps its old stem, as with the tool; it is no requirement
    assert out["db/runner/20270115080000_mine.sql"] == head[f"db/runner/{ID}_mine.sql"]
    assert edited == [f"db/hub/{ID + 40}_other.sql", "db/runner/20270115080001_later.sql", "docs/m.md"]
    assert left == []
    # a requirement on an old name whose references are left to the session is named
    shared = km.Plan(
        plan.assessment, plan.renames, dirs=plan.dirs, unrewritten=(f"{ID}_mine",), restamped=plan.restamped
    )
    _out, _edited, _done, named = km.apply(shared, {path: head[path] for path in texts}, {}, store)
    assert named == [f"db/hub/{ID + 40}_other.sql", "db/runner/20270115080001_later.sql"]


def test_a_held_numbered_rename_holds_the_ids_too_and_mixed_renames_are_told_apart() -> None:
    """Runner numbered, hub with IDs: the runner's rename would take `0003_quota`, a name the hub has, so it is held,
    and the hub's conversion waits with it; the notice names both."""
    base = {**BASE, "db/hub/0002_h2.sql": entry("h2"), "db/hub/0003_quota.sql": entry("q")}
    head = branch(db__runner__0002_quota_sql="r", db__hub__0004_new_sql="n")
    plan = km.check(SERIES, ORIGIN, head, base, ids=frozenset({"hub"}))
    assert (plan.renames, plan.held) == ((), ("0003_quota",))
    assert plan.proposed == (
        ("db/runner/0002_quota.sql", "db/runner/0003_quota.sql"),
        ("db/hub/0004_new.sql", "db/hub/10000000000000_new.sql"),
    )
    told = km.note(plan, "develop", merged=True)
    assert "the platform renamed nothing because 0003_quota also names another migration" in told
    assert "gave them IDs" not in told
    done = [("db/runner/0002_quota.sql", "db/runner/0003_quota.sql"), ("db/hub/0004_new.sql", f"db/hub/{ID}_new.sql")]
    assert km._done(done, "develop") == (
        "develop took the numbers of new migrations of this branch, so the platform renumbered them in the merge"
        " commit, in their order: db/runner/0002_quota.sql -> db/runner/0003_quota.sql. The new migrations of this"
        " branch need IDs that no other migration has (ADR-504), so the platform gave them IDs in the merge commit, in"
        f" their order: db/hub/0004_new.sql -> db/hub/{ID}_new.sql."
    )


def test_an_old_name_that_names_another_migration_is_renamed_and_its_references_are_left(tmp_path: Path) -> None:
    """Hub and runner both add `0002_quota`: both get IDs, references to the shared old name are the session's."""
    head = branch(db__runner__0002_quota_sql="r", db__hub__0002_quota_sql="h")
    plan = km.check(SERIES, ORIGIN, head, ID_BASE, ids=IDS)
    assert [new for _old, new in plan.renames] == [f"db/runner/{ID + 6}_quota.sql", f"db/hub/{ID + 7}_quota.sql"]
    assert (plan.held, plan.unrewritten) == ((), ("0002_quota",))
    texts = {"db/runner/0002_quota.sql": b"r", "db/hub/0002_quota.sql": b"h", "docs/q.md": b"0002_quota\n"}
    store = store_of(tmp_path, *texts.values())
    result = {path: (MODE, gitobj.blob_sha(text)) for path, text in texts.items()}
    out, edited, done, left = km.apply(plan, result, {}, store)
    assert (out["docs/q.md"], edited, left, len(done)) == (result["docs/q.md"], [], [], 2)
    merged = km.note(plan, "develop", merged=True, done=done)
    assert "References to 0002_quota were left alone because that name also names another migration" in merged


def test_the_declaration_of_ids_of_the_base_tree() -> None:
    raw = b'{"series": ["runner"]}'
    base = {IDS_PATH: (MODE, gitobj.blob_sha(raw))}
    client: Any = Blobs(raw)
    assert asyncio.run(km.declared_ids(client, "o/r", base, SERIES)) == frozenset({"runner"})
    assert asyncio.run(km.declared_ids(client, "o/r", {}, SERIES)) == frozenset()
    assert asyncio.run(km.declared_ids(client, "o/r", base, ())) == frozenset()
    wrong = b'{"series": ["web"]}'  # names a series the base does not declare
    broken: Any = Blobs(wrong)
    assert asyncio.run(km.declared_ids(broken, "o/r", {IDS_PATH: (MODE, gitobj.blob_sha(wrong))}, SERIES)) == set()


def test_long_lists_are_cut() -> None:
    names = [f"f{n}" for n in range(km.NAMED_MAX + 2)]
    assert km._named(names).endswith("f19 and 2 more")
    head = {**ORIGIN, **{f"db/runner/Bad{n:02d}.sql": entry(f"b{n}") for n in range(km.NAMED_MAX + 2)}}
    told = km.note(km.check(SERIES, ORIGIN, head, BASE), "main", merged=False)
    assert "runner Bad19.sql: the name is not NNNN_<name>.sql" in told
    assert "Bad20.sql" not in told
    assert "; and 2 more. Rename only" in told
