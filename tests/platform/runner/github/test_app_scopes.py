"""U-RUN-github (ADR-681 section 2): every reading and writing `github.*` type of a company account's GitHub App through
the operation pipeline against the GitHub double, whose installation tokens hold exactly the permissions they were
minted with and are refused every route they lack (`READ_PERMISSIONS`, `INSTALLATION_WRITES`): each type succeeds
with its pre-check and executor on a token of exactly its row of the permission table (`test_app.SCOPES`), and no
token holds more. The App's installation grants every permission here, so nothing is narrowed by the installation.

The merge types, the branch writes, the commit, the pull request and the comment of the App have their own tests
(`test_app_pipeline.py`, `test_app_refs.py`); together with this one every type of the table runs against the double.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from agent_runner.github import app

from .conftest import REPO
from .run10_kit import R10, run10
from .test_app import SCOPES
from .test_app_pipeline import Kit, app_world, minted

GRANTED = {"checks": "read", "statuses": "read"}
"""Granted on top of the double's default installation permissions (contents, issues, pull requests write)."""


def test_every_type_runs_on_a_token_of_exactly_its_permissions(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    github = start_github(world=app_world(GRANTED))
    ran: list[dict[str, str]] = []

    async def body(r: R10) -> None:
        kit = Kit(r)
        company = await kit.company()
        sid = await kit.started()

        async def run(op_type: str, params: dict[str, Any], *, brief: bool = False) -> dict[str, Any]:
            op = await r.run(sid, op_type, {**params, "github_identity": company})
            assert op.state == "succeeded", (op_type, op.answer)
            ran.append({**SCOPES[op_type], **(app.CHECKS if brief else {})})
            assert op.result is not None
            result: dict[str, Any] = op.result
            return result

        await run("github.get_pull_request", {"repo": REPO, "number": 1})
        assert "checks" in await run("github.get_pull_request", {"repo": REPO, "number": 1, "brief": True}, brief=True)
        await run("github.list_pull_requests", {"repo": REPO})
        await run("github.list_reviews", {"repo": REPO, "number": 1})
        await run("github.list_commits", {"repo": REPO, "number": 1})
        await run("github.get_checks", {"repo": REPO, "ref": "feature"})
        await run("github.checkout", {"repo": REPO})
        await run("github.bundle", {"repo": REPO, "ref": "feature", "base": "main"})
        await run("github.list_issues", {"repo": REPO})
        created = await run("github.create_issue", {"repo": REPO, "title": "A bug"})
        await run("github.get_issue", {"repo": REPO, "number": created["number"]})
        await run("github.update_issue", {"repo": REPO, "number": created["number"], "state": "closed"})
        # the labels of a pull request: `PATCH /issues/{n}` with `pull_requests: write` (no `issues: write`)
        await run("github.update_pull_request", {"repo": REPO, "number": 1, "title": "Change", "labels": ["ready"]})

    run10(store_dsn, github, tmp_path, body)
    bodies = [body["permissions"] for body in minted(github)]
    # every type reads with the repository's read token: each read permission the installation grants, nothing written
    names = ("checks", "contents", "issues", "metadata", "pull_requests", "statuses")  # what the installation grants
    reader = dict.fromkeys(names, "read")
    assert reader == app.narrowed(app.READER, {**dict.fromkeys(names, "write"), **GRANTED, "metadata": "read"})
    assert reader in bodies
    assert all(found in bodies for found in ran)  # every type got exactly its row
    assert all(found in ran or found == reader for found in bodies)  # and no token holds more than one of the rows
