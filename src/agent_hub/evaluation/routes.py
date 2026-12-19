"""E-93 evaluation routes: serve the Agent DB decisions and PR state through the Agent API.

Every route reads only the Agent DB; no GitHub access. Every request must answer
within 100 ms (ADR-1191); the tables are indexed for point reads.
"""

from __future__ import annotations

from aiohttp import web

from agent_hub.db.pool import transaction
from agent_hub.http.context import Session


async def _repo_id(cur, owner: str, name: str):
    """Resolve a repository full_name to its id."""
    await cur.execute(
        "SELECT id, org_id FROM hub.core_repo WHERE lower(full_name) = lower(%s) AND unlisted_at IS NULL",
        (f"{owner}/{name}",),
    )
    row = await cur.fetchone()
    if row is None:
        raise web.HTTPNotFound(text="repository not found in Agent DB")
    return row["id"], row["org_id"]


async def get_decision(request: web.Request) -> web.Response:
    """GET /v1/pulls/{owner}/{repo}/{number}/decision"""
    owner = request.match_info["owner"]; name = request.match_info["name"]
    try: number = int(request.match_info["number"])
    except ValueError: raise web.HTTPBadRequest(text="number must be an integer")

    async with transaction() as cur:
        repo_id, _ = await _repo_id(cur, owner, name)
        await cur.execute(
            """SELECT d.status, d.head_sha, d.rule_version, d.blockers, d.assessed_at,
                      d.current, d.facts_read_at,
                      p.title, p.draft, p.state, p.class, p.merge_ready, p.ci,
                      p.review1_result, p.review2_result,
                      s.passes_since_change, s.last_assessed_at, s.starved
               FROM hub.core_pull_decision d
               JOIN hub.core_pull p ON p.repo_id = d.repo_id AND p.number = d.number
               LEFT JOIN hub.core_pull_starvation s
                 ON s.repo_id = d.repo_id AND s.number = d.number
               WHERE d.repo_id = %s AND d.number = %s""",
            (repo_id, number),
        )
        row = await cur.fetchone()
    if row is None: raise web.HTTPNotFound(text="decision not found")
    return web.json_response({
        "status": row["status"], "head_sha": row["head_sha"],
        "rule_version": row["rule_version"], "blockers": row["blockers"],
        "assessed_at": row["assessed_at"].isoformat() if row["assessed_at"] else None,
        "current": row["current"],
        "facts_read_at": row["facts_read_at"].isoformat() if row["facts_read_at"] else None,
        "title": row["title"], "draft": row["draft"], "state": row["state"],
        "class": row["class"], "merge_ready": row["merge_ready"], "ci": row["ci"],
        "review1_result": row["review1_result"], "review2_result": row["review2_result"],
        "starvation": {
            "passes_since_change": row["passes_since_change"] or 0,
            "last_assessed_at": row["last_assessed_at"].isoformat() if row["last_assessed_at"] else None,
            "starved": row["starved"] or False,
        },
    })


async def get_pull_state(request: web.Request) -> web.Response:
    """GET /v1/pulls/{owner}/{repo}/{number} — full PR state from Agent DB.

    Serves all synced PR data that the CLI previously read from GitHub directly.
    No GitHub access. Replaces a38_guard.default_request() for PR reads.
    """
    owner = request.match_info["owner"]; name = request.match_info["name"]
    try: number = int(request.match_info["number"])
    except ValueError: raise web.HTTPBadRequest(text="number must be an integer")

    async with transaction() as cur:
        repo_id, _ = await _repo_id(cur, owner, name)
        await cur.execute(
            """SELECT p.number, p.title, p.author, p.draft, p.state, p.base, p.head,
                      p.head_sha, p.ci, p.class, p.merge_ready, p.review1_result,
                      p.review1_on_head, p.review1_head_sha, p.review2_result,
                      p.review2_on_head, p.review2_head_sha, p.mergeable,
                      p.mergeable_current, p.merged_at, p.merged_by,
                      p.created_at, p.updated_at, p.labels, p.comments
               FROM hub.core_pull p
               WHERE p.repo_id = %s AND p.number = %s""",
            (repo_id, number),
        )
        row = await cur.fetchone()
    if row is None: raise web.HTTPNotFound(text="pull request not found in Agent DB")
    return web.json_response({
        "number": row["number"], "title": row["title"], "author": row["author"],
        "draft": row["draft"], "state": row["state"], "base": row["base"],
        "head": row["head"], "head_sha": row["head_sha"], "ci": row["ci"],
        "class": row["class"], "merge_ready": row["merge_ready"],
        "review1_result": row["review1_result"], "review1_on_head": row["review1_on_head"],
        "review1_head_sha": row["review1_head_sha"],
        "review2_result": row["review2_result"], "review2_on_head": row["review2_on_head"],
        "review2_head_sha": row["review2_head_sha"],
        "mergeable": row["mergeable"], "mergeable_current": row["mergeable_current"],
        "merged_at": row["merged_at"].isoformat() if row["merged_at"] else None,
        "merged_by": row["merged_by"],
        "created_at": row["created_at"].isoformat() if row["created_at"] else None,
        "updated_at": row["updated_at"].isoformat() if row["updated_at"] else None,
        "labels": row["labels"], "comments": row["comments"],
    })


async def get_pull_reviews(request: web.Request) -> web.Response:
    """GET /v1/pulls/{owner}/{repo}/{number}/reviews — reviews from Agent DB."""
    owner = request.match_info["owner"]; name = request.match_info["name"]
    try: number = int(request.match_info["number"])
    except ValueError: raise web.HTTPBadRequest(text="number must be an integer")

    async with transaction() as cur:
        repo_id, _ = await _repo_id(cur, owner, name)
        await cur.execute(
            """SELECT run, head_sha, result, defects, author, at, comment_id
               FROM hub.core_review
               WHERE repo_id = %s AND number = %s
               ORDER BY at""",
            (repo_id, number),
        )
        rows = await cur.fetchall()
    return web.json_response([
        {
            "run": r["run"], "head_sha": r["head_sha"], "result": r["result"],
            "defects": r["defects"], "author": r["author"],
            "at": r["at"].isoformat() if r["at"] else None,
            "comment_id": r["comment_id"],
        }
        for r in rows
    ])


async def get_pull_checks(request: web.Request) -> web.Response:
    """GET /v1/pulls/{owner}/{repo}/commits/{sha}/checks — checks from Agent DB."""
    owner = request.match_info["owner"]; name = request.match_info["name"]
    head_sha = request.match_info["sha"]

    async with transaction() as cur:
        repo_id, _ = await _repo_id(cur, owner, name)
        await cur.execute(
            """SELECT kind, workflow, name, status, conclusion, github_id,
                      started_at, completed_at
               FROM hub.core_check
               WHERE repo_id = %s AND head_sha = %s
               ORDER BY name""",
            (repo_id, head_sha),
        )
        rows = await cur.fetchall()
    return web.json_response({
        "check_runs": [
            {
                "name": r["name"], "status": r["status"], "conclusion": r["conclusion"],
                "id": r["github_id"],
                "started_at": r["started_at"].isoformat() if r["started_at"] else None,
                "completed_at": r["completed_at"].isoformat() if r["completed_at"] else None,
            }
            for r in rows
        ],
        "total_count": len(rows),
    })


async def get_repo_evaluation(request: web.Request) -> web.Response:
    """GET /v1/pulls/{owner}/{repo}/evaluation"""
    owner = request.match_info["owner"]; name = request.match_info["name"]

    async with transaction() as cur:
        repo_id, _ = await _repo_id(cur, owner, name)
        await cur.execute(
            """SELECT e.last_pass_at, e.candidates, e.assessed, e.complete, e.stale_at
               FROM hub.core_repo_evaluation e
               WHERE e.repo_id = %s""",
            (repo_id,),
        )
        row = await cur.fetchone()
    if row is None: raise web.HTTPNotFound(text="repository evaluation not found")
    return web.json_response({
        "last_pass_at": row["last_pass_at"].isoformat() if row["last_pass_at"] else None,
        "candidates": row["candidates"], "assessed": row["assessed"],
        "complete": row["complete"],
        "stale_at": row["stale_at"].isoformat() if row["stale_at"] else None,
    })


async def list_blocked_pulls(request: web.Request) -> web.Response:
    """GET /v1/pulls/{owner}/{repo}/blocked"""
    owner = request.match_info["owner"]; name = request.match_info["name"]

    async with transaction() as cur:
        repo_id, _ = await _repo_id(cur, owner, name)
        await cur.execute(
            """SELECT d.number, d.status, d.head_sha, d.blockers, d.assessed_at,
                      p.title, p.draft, p.class
               FROM hub.core_pull_decision d
               JOIN hub.core_pull p ON p.repo_id = d.repo_id AND p.number = d.number
               WHERE d.repo_id = %s AND p.state = 'open' AND d.status = 'blocked'
               ORDER BY d.assessed_at""",
            (repo_id,),
        )
        rows = await cur.fetchall()
    return web.json_response([
        {
            "number": row["number"], "status": row["status"], "head_sha": row["head_sha"],
            "blockers": row["blockers"],
            "assessed_at": row["assessed_at"].isoformat() if row["assessed_at"] else None,
            "title": row["title"], "draft": row["draft"], "class": row["class"],
        }
        for row in rows
    ])