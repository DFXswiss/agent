"""E-93 evaluation routes: serve the Agent DB decisions through the Agent API.

Every route reads only the Agent DB; no GitHub access. Every request must answer
within 100 ms (ADR-1191); the evaluation tables are indexed for point reads.
"""

from __future__ import annotations

from datetime import UTC, datetime

from aiohttp import web

from agent_hub.db.pool import transaction
from agent_hub.http.context import Session


async def get_decision(request: web.Request) -> web.Response:
    """GET /v1/pulls/{owner}/{repo}/{number}/decision

    Return the current E-93 decision for a pull request from the Agent DB.
    """
    session: Session = request["session"]
    repo_owner = request.match_info["owner"]
    repo_name = request.match_info["name"]
    number_str = request.match_info["number"]

    try:
        number = int(number_str)
    except ValueError:
        raise web.HTTPBadRequest(text="number must be an integer")

    full_name = f"{repo_owner}/{repo_name}"

    async with transaction() as cur:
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
               JOIN hub.core_repo r ON r.id = d.repo_id
               WHERE r.full_name = %s AND d.number = %s
                 AND r.unlisted_at IS NULL""",
            (full_name, number),
        )
        row = await cur.fetchone()

    if row is None:
        raise web.HTTPNotFound(text="pull request not found")

    return web.json_response(
        {
            "status": row["status"],
            "head_sha": row["head_sha"],
            "rule_version": row["rule_version"],
            "blockers": row["blockers"],
            "assessed_at": row["assessed_at"].isoformat() if row["assessed_at"] else None,
            "current": row["current"],
            "facts_read_at": row["facts_read_at"].isoformat() if row["facts_read_at"] else None,
            "title": row["title"],
            "draft": row["draft"],
            "state": row["state"],
            "class": row["class"],
            "merge_ready": row["merge_ready"],
            "ci": row["ci"],
            "review1_result": row["review1_result"],
            "review2_result": row["review2_result"],
            "starvation": {
                "passes_since_change": row["passes_since_change"] or 0,
                "last_assessed_at": row["last_assessed_at"].isoformat() if row["last_assessed_at"] else None,
                "starved": row["starved"] or False,
            },
        }
    )


async def get_repo_evaluation(request: web.Request) -> web.Response:
    """GET /v1/pulls/{owner}/{repo}/evaluation

    Return the E-93 evaluation state of a repository.
    """
    repo_owner = request.match_info["owner"]
    repo_name = request.match_info["name"]
    full_name = f"{repo_owner}/{repo_name}"

    async with transaction() as cur:
        await cur.execute(
            """SELECT e.last_pass_at, e.candidates, e.assessed, e.complete, e.stale_at
               FROM hub.core_repo_evaluation e
               JOIN hub.core_repo r ON r.id = e.repo_id
               WHERE r.full_name = %s AND r.unlisted_at IS NULL""",
            (full_name,),
        )
        row = await cur.fetchone()

    if row is None:
        raise web.HTTPNotFound(text="repository evaluation not found")

    return web.json_response(
        {
            "last_pass_at": row["last_pass_at"].isoformat() if row["last_pass_at"] else None,
            "candidates": row["candidates"],
            "assessed": row["assessed"],
            "complete": row["complete"],
            "stale_at": row["stale_at"].isoformat() if row["stale_at"] else None,
        }
    )


async def list_blocked_pulls(request: web.Request) -> web.Response:
    """GET /v1/pulls/{owner}/{repo}/blocked

    List all open pull requests whose current decision is blocked, with their blockers.
    """
    repo_owner = request.match_info["owner"]
    repo_name = request.match_info["name"]
    full_name = f"{repo_owner}/{repo_name}"

    async with transaction() as cur:
        await cur.execute(
            """SELECT d.number, d.status, d.head_sha, d.blockers, d.assessed_at,
                      p.title, p.draft, p.class
               FROM hub.core_pull_decision d
               JOIN hub.core_pull p ON p.repo_id = d.repo_id AND p.number = d.number
               JOIN hub.core_repo r ON r.id = d.repo_id
               WHERE r.full_name = %s AND r.unlisted_at IS NULL
                 AND p.state = 'open' AND d.status = 'blocked'
               ORDER BY d.assessed_at""",
            (full_name,),
        )
        rows = await cur.fetchall()

    return web.json_response(
        [
            {
                "number": row["number"],
                "status": row["status"],
                "head_sha": row["head_sha"],
                "blockers": row["blockers"],
                "assessed_at": row["assessed_at"].isoformat() if row["assessed_at"] else None,
                "title": row["title"],
                "draft": row["draft"],
                "class": row["class"],
            }
            for row in rows
        ]
    )