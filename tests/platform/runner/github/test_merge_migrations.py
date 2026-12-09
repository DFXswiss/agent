"""U-RUN-github (ADR-855): `github.merge` refuses a merge that would leave the base's migration series with a number
twice, a gap or another finding of `migration_numbers.assess` - read at the merge from the current tip of the base, in
the pre-check and again right before the merge call, whether or not any CI ran. Through the operation pipeline against
the GitHub double, a mock transport for GitHub's failures, and the message of `migration_numbers.merge_refusal`."""

from __future__ import annotations

import base64
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

from agent_doubles.github.repos import Review
from agent_runner.github import merge
from agent_runner.github.client import GitHubOptions
from agent_runner.github.migration_numbers import (
    MERGE_FIX,
    MERGE_MESSAGE_MAX,
    Change,
    Released,
    Series,
    assess,
    merge_refusal,
)
from agent_runner.operations import records
from agent_runner.operations.extensions import OperationFailed

from .conftest import REPO
from .run10_kit import R10, MockDouble, known_user, refused, run10
from .test_merge_base import advance, repo, world

DECLARATION = json.dumps({"series": [{"name": "hub", "dir": "db"}]})
MINE = "db/0002_mine.sql"
HUB = (Series("hub", "db"),)
IDS = (Series("hub", "db", ids=True),)
ID = 20261209120000


def merge_params(github: Any) -> dict[str, Any]:
    return {"repo": REPO, "number": 1, "head_sha": str(repo(github).refs["refs/heads/feature"])}


def declaring(github: Any, *more: str) -> None:
    """`main` declares the series `hub` in `db` with `0001_a.sql` (and `more` migrations) after `feature` branched."""
    advance(github, "main", {".agent/migrations.json": DECLARATION, "db/0001_a.sql": "x", **dict.fromkeys(more, "y")})


def message(op: records.Operation) -> str:
    assert op.answer is not None
    text: str = op.answer["error"]["message"]
    return text


# --- the message ---------------------------------------------------------------------------------------------------


def refusal(changes: list[Change], base: list[str], series: tuple[Series, ...] = HUB, **kw: Any) -> str | None:
    return merge_refusal(assess(series, {"hub": base}, changes, **kw), "develop")


def test_nothing_blocks() -> None:
    assert refusal([Change("db/0002_b.sql", "added")], ["0001_a.sql"]) is None
    assert refusal([], ["0001_a.sql"]) is None


@pytest.mark.parametrize(
    ("changes", "named"),
    [
        # the incident of 2026-12-09: the base took the number since the branch was made
        (
            ["0002_github_delivery_sealed.sql"],
            "hub 0002 is taken on develop; rename 0002_github_delivery_sealed.sql to",
        ),
        (["0003_b.sql", "0003_c.sql"], "hub 0003 is used twice; rename 0003_c.sql to 0004_c.sql"),
        (["0005_b.sql"], "hub 0005 leaves a gap; rename 0005_b.sql to 0003_b.sql"),
        (["bad.sql"], "hub bad.sql is not NNNN_<name>.sql; the next free number is 0003"),
    ],
)
def test_each_finding_names_the_number_to_take(changes: list[str], named: str) -> None:
    found = refusal([Change(f"db/{name}", "added") for name in changes], ["0001_a.sql", "0002_b.sql"])
    assert found is not None
    assert found.startswith("This merge would break the migration series of develop: hub ")
    assert named in found
    assert found.endswith(f". {MERGE_FIX}")
    if "taken" in named:
        assert "to 0003_github_delivery_sealed.sql" in found


def test_a_changed_base_migration_names_no_number() -> None:
    found = refusal([Change("db/0001_a.sql", "modified")], ["0001_a.sql"])
    named = "hub changes 0001_a.sql, already on develop"
    assert found == f"This merge would break the migration series of develop: {named}. {MERGE_FIX}"


def test_a_repair_names_its_text() -> None:
    renamed = Change("db/0003_b.sql", "renamed", "db/0002_b.sql", changes=0)
    found = refusal([renamed], ["0001_a.sql", "0002_a.sql", "0002_b.sql"], released={"hub": Released()})
    assert found is not None
    assert "hub renames 0002_b.sql: repair of a duplicate: the review decides which files are unreleased" in found


def test_id_series() -> None:
    taken = refusal([Change(f"db/{ID}_b.sql", "added")], [f"{ID}_a.sql"], IDS)
    assert taken is not None
    assert f"hub ID {ID} is not unique; rename {ID}_b.sql to {ID + 1}_b.sql" in taken
    missing = refusal(
        [Change(f"db/{ID + 5}_b.sql", "added")], [f"{ID}_a.sql"], IDS, requires={f"db/{ID + 5}_b.sql": None}
    )
    assert missing is not None
    assert f"hub {ID + 5}_b.sql requires a migration that is missing or not older." in missing


def test_at_most_three_findings_and_the_bounds_of_a_message() -> None:
    names = [f"{number:04d}_n.sql" for number in range(7, 12)]
    found = refusal([Change(f"db/{name}", "added") for name in names], ["0001_a.sql"])
    assert found is not None
    assert found.count("leaves a gap") == 3
    assert " (+2 more). " in found
    long = [Change(f"db/{chr(228)}{'x' * 230}{index}.sql", "added") for index in range(3)]
    clipped = refusal(long, ["0001_a.sql"])
    assert clipped is not None
    assert len(clipped) == MERGE_MESSAGE_MAX
    assert clipped.isascii()
    assert clipped.isprintable()
    assert "?xxx" in clipped  # a character that is not ASCII
    assert clipped.endswith(f".... {MERGE_FIX}")  # the findings are cut, the way to fix them stays


# --- through the pipeline against the GitHub double -----------------------------------------------------------------


def test_a_free_number_merges(store_dsn: str, start_github: Any, tmp_path: Path) -> None:
    github = start_github(world=world(**{MINE: "CREATE TABLE mine ();\n"}))
    declaring(github)

    async def body(r: R10) -> None:
        await r.ok.settings([REPO], protected=[])
        op = await r.run(await r.session(), "github.merge", merge_params(github))
        assert op.state == "succeeded", op.answer
        assert repo(github).pulls[1].state == "closed"

    run10(store_dsn, github, tmp_path, body)


def test_a_taken_number_is_refused_before_the_merge(store_dsn: str, start_github: Any, tmp_path: Path) -> None:
    """The base took `0002` since the branch was made (another merge, no CI): refused in the pre-check with the number
    to take; once the branch renumbered its migration, the merge goes through."""
    github = start_github(world=world(**{MINE: "CREATE TABLE mine ();\n"}))
    declaring(github, "db/0002_other.sql")

    async def body(r: R10) -> None:
        await r.ok.settings([REPO], protected=[])
        sid = await r.session()
        op = await r.run(sid, "github.merge", merge_params(github))
        assert refused(op) == "merge_outdated"
        assert "hub 0002 is taken on main; rename 0002_mine.sql to 0003_mine.sql" in message(op)
        assert repo(github).pulls[1].state == "open"
        advance(github, "feature", {MINE: None, "db/0003_mine.sql": "CREATE TABLE mine ();\n"})
        again = await r.run(sid, "github.merge", merge_params(github), key="renumbered")
        assert again.state == "succeeded", again.answer
        assert repo(github).pulls[1].state == "closed"

    run10(store_dsn, github, tmp_path, body)


def test_a_gap_is_refused(store_dsn: str, start_github: Any, tmp_path: Path) -> None:
    github = start_github(world=world(**{"db/0004_mine.sql": "CREATE TABLE mine ();\n"}))
    declaring(github)

    async def body(r: R10) -> None:
        await r.ok.settings([REPO], protected=[])
        op = await r.run(await r.session(), "github.merge", merge_params(github))
        assert refused(op) == "merge_outdated"
        assert "hub 0004 leaves a gap; rename 0004_mine.sql to 0002_mine.sql" in message(op)

    run10(store_dsn, github, tmp_path, body)


def test_the_base_moves_between_the_pre_check_and_the_merge(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another merge takes `0002` after the pre-check passed: the executor reads the base again right before the merge
    call and refuses; nothing is merged."""
    github = start_github(world=world(**{MINE: "CREATE TABLE mine ();\n"}))
    declaring(github)
    real = merge._decide

    async def racing(client: Any, **kw: Any) -> str:
        if kw["failure"] is OperationFailed:
            advance(github, "main", {"db/0002_other.sql": "z"})
        return await real(client, **kw)

    monkeypatch.setattr(merge, "_decide", racing)

    async def body(r: R10) -> None:
        await r.ok.settings([REPO], protected=[])
        op = await r.run(await r.session(), "github.merge", merge_params(github))
        assert op.state == "failed", op.answer
        assert op.answer is not None
        assert op.answer["error"]["code"] == "merge_outdated"
        assert "rename 0002_mine.sql to 0003_mine.sql" in message(op)
        assert repo(github).pulls[1].state == "open"

    run10(store_dsn, github, tmp_path, body)


def test_the_gates_already_read_the_pull_request(store_dsn: str, start_github: Any, tmp_path: Path) -> None:
    """With a gate that reads the pull request (GitHub approvals) the check reads its files with the gates' client."""
    github = start_github(world=world(**{MINE: "CREATE TABLE mine ();\n"}))
    declaring(github, "db/0002_other.sql")
    head = str(repo(github).refs["refs/heads/feature"])
    repo(github).reviews.append(Review(901, 1, "other-user", "APPROVED", head, "", 1_800_000_000))

    async def body(r: R10) -> None:
        await r.ok.settings([REPO], protected=[], merge_criteria={"github_approvals": 1})
        op = await r.run(await r.session(), "github.merge", merge_params(github))
        assert refused(op) == "merge_outdated"
        assert "rename 0002_mine.sql to 0003_mine.sql" in message(op)

    run10(store_dsn, github, tmp_path, body)


@pytest.mark.parametrize("declaration", ["not json", None])
def test_no_check_without_a_fitting_declaration(
    store_dsn: str, start_github: Any, tmp_path: Path, declaration: str | None
) -> None:
    """A declaration that does not fit (the static check of the base reports it; refusing would refuse its fix too) or
    a pull request that touches no migration directory: nothing is checked, the merge goes through."""
    extra = {MINE: "x"} if declaration else {}
    github = start_github(world=world(**extra))
    advance(github, "main", {".agent/migrations.json": declaration or DECLARATION, "db/0002_other.sql": "y"})

    async def body(r: R10) -> None:
        await r.ok.settings([REPO], protected=[])
        op = await r.run(await r.session(), "github.merge", merge_params(github))
        assert op.state == "succeeded", op.answer

    run10(store_dsn, github, tmp_path, body)


# --- GitHub fails while the check reads --------------------------------------------------------------------------

HEAD = "a" * 40
PULL = {"state": "open", "merged": False, "draft": False, "head": {"sha": HEAD}, "base": {"ref": "main"}}


def handler(files: tuple[int, Any]) -> Callable[[httpx.Request], httpx.Response]:
    content = base64.b64encode(DECLARATION.encode()).decode()

    def handle(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/contents/.agent/migrations.json"):
            return httpx.Response(200, json={"encoding": "base64", "content": content})
        if path.endswith("/pulls/1/files"):
            return httpx.Response(files[0], json=files[1])
        if path.endswith("/pulls/1"):
            return httpx.Response(200, json=PULL)
        if path.endswith(f"/repos/{REPO}"):
            return httpx.Response(200, json={"full_name": REPO, "default_branch": "main", "private": True})
        return httpx.Response(404, json={})

    return handle


@pytest.mark.parametrize("files", [(500, {}), (404, {}), (200, {"x": 1})])
def test_github_fails_while_the_check_reads(store_dsn: str, tmp_path: Path, files: tuple[int, Any]) -> None:
    """The pull request's files cannot be read (GitHub fails, does not find them or answers no list): the merge is
    refused, never let through unchecked."""

    async def body(r: R10) -> None:
        await r.ok.settings([REPO], protected=[])
        r.ok.env.context.github_options = GitHubOptions(transport=known_user(handler(files)))
        op = await r.run(await r.session(), "github.merge", {"repo": REPO, "number": 1, "head_sha": HEAD})
        if files[0] >= 500:
            op = await r.ok.gave_up(op)  # GitHub failed: held first (HOT-52)
        assert refused(op) == "upstream_error"

    run10(store_dsn, MockDouble(), tmp_path, body)
