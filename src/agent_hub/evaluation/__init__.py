"""E-93 evaluation: periodic full evaluation of all open pull requests (KONZEPT E-93 point 5).

Reads real DB evidence from hub.core_pull, hub.core_review, hub.core_check, hub.core_repo,
and hub.core_pull_facts — all populated by the central synchronizer. Never calls GitHub.

Constants and pure functions (Blocker, _decision_status, blockers_dict) are importable
without the full hub stack. DB-dependent functions import heavy modules lazily.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

EVALUATION_INTERVAL_SECONDS = 60.0
MAX_PER_PASS = 5
STARVATION_CANDIDATES = 108
STARVATION_STALE_SECONDS = 600


@dataclass
class Blocker:
    code: str
    detail: str = ""


def blockers_dict(blockers: Sequence[Blocker]) -> list[dict[str, str]]:
    return [{"code": b.code, "detail": b.detail} for b in blockers]


def _decision_status(blockers: Sequence[Blocker]) -> str:
    return "merge_allowed" if not blockers else "blocked"


async def evaluation_pass() -> int:
    """One pass of the periodic full evaluation (E-93 point 5).

    Reads real DB evidence from the central sync's tables. Never calls GitHub.
    Returns the number of pull requests assessed.
    """
    import logging
    from datetime import UTC, datetime

    from psycopg.types.json import Jsonb

    from agent_hub.crypto.ids import uuid7
    from agent_hub.db.pool import transaction
    from agent_hub.features import E93_AGENT_DB_AUTHORITY  
    LOG = logging.getLogger("agent_hub.evaluation")
    if not E93_AGENT_DB_AUTHORITY:
        return 0

    now = datetime.now(tz=UTC)
    rule_version = "20261219205754_e93_agent_db_authority"
    total_assessed = 0

    async with transaction() as cur:  # type: ignore[call-arg,attr-defined]
        await cur.execute(
            """SELECT id, org_id, full_name FROM hub.core_repo
               WHERE unlisted_at IS NULL AND reader = 'ok' ORDER BY listed_at"""
        )
        repos = await cur.fetchall()
        if not repos:
            return 0

        for repo_row in repos:
            repo_id = repo_row["id"]
            org_id = repo_row["org_id"]

            await cur.execute(
                """SELECT p.number, p.head_sha, p.draft, p.state, p.class, p.merge_ready,
                          s.passes_since_change, s.last_assessed_at, s.starved
                   FROM hub.core_pull p
                   LEFT JOIN hub.core_pull_starvation s
                     ON s.repo_id = p.repo_id AND s.number = p.number
                   WHERE p.repo_id = %s AND p.state = 'open'
                   ORDER BY s.last_assessed_at ASC NULLS FIRST
                   LIMIT %s""",
                (repo_id, MAX_PER_PASS),
            )
            candidates = await cur.fetchall()
            assessed_this_pass = 0

            for candidate in candidates:
                number = candidate["number"]
                head_sha = candidate["head_sha"]

                await cur.execute(
                    """SELECT status, head_sha, rule_version, blockers, assessed_at, current
                       FROM hub.core_pull_decision WHERE repo_id = %s AND number = %s""",
                    (repo_id, number),
                )
                old = await cur.fetchone()
                status_before = old["status"] if old else "unassessed"
                blockers_before = list(old.get("blockers") or []) if old else []

                blockers = await _build_blockers_from_db(cur, repo_id, number, head_sha, org_id)
                status_after = _decision_status(blockers)
                blockers_after = blockers_dict(blockers)

                await cur.execute(
                    """INSERT INTO hub.core_pull_decision
                         (repo_id, number, org_id, head_sha, status, rule_version, blockers,
                          assessed_at, facts_read_at, current)
                       VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, true)
                       ON CONFLICT (repo_id, number) DO UPDATE SET
                         head_sha = EXCLUDED.head_sha, status = EXCLUDED.status,
                         rule_version = EXCLUDED.rule_version, blockers = EXCLUDED.blockers,
                         assessed_at = EXCLUDED.assessed_at, facts_read_at = EXCLUDED.facts_read_at,
                         current = true""",
                    (repo_id, number, org_id, head_sha, status_after, rule_version,
                     Jsonb(blockers_after), now, now),
                )

                await cur.execute(
                    """INSERT INTO hub.core_pull_evaluation
                         (id, org_id, repo_id, number, pass_at, head_sha,
                          status_before, status_after, blockers_before, blockers_after)
                       VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                    (uuid7(), org_id, repo_id, number, now, head_sha,
                     status_before, status_after, Jsonb(blockers_before), Jsonb(blockers_after)),
                )

                await cur.execute(
                    """INSERT INTO hub.core_pull_starvation
                         (repo_id, number, org_id, passes_since_change, last_assessed_at, starved)
                       VALUES (%s, %s, %s, 0, %s, false)
                       ON CONFLICT (repo_id, number) DO UPDATE SET
                         passes_since_change = 0, last_assessed_at = EXCLUDED.last_assessed_at,
                         starved = false, starved_since = NULL""",
                    (repo_id, number, org_id, now),
                )
                assessed_this_pass += 1

            await cur.execute(
                """INSERT INTO hub.core_repo_evaluation
                     (repo_id, org_id, last_pass_at, candidates, assessed, complete)
                   VALUES (%s, %s, %s, %s, %s, %s)
                   ON CONFLICT (repo_id) DO UPDATE SET
                     last_pass_at = EXCLUDED.last_pass_at, candidates = EXCLUDED.candidates,
                     assessed = EXCLUDED.assessed, complete = EXCLUDED.complete""",
                (repo_id, org_id, now, len(candidates), assessed_this_pass,
                 assessed_this_pass >= len(candidates)),
            )
            total_assessed += assessed_this_pass

    LOG.info("evaluation pass done: %d assessed across %d repos", total_assessed, len(repos))
    return total_assessed


async def evaluate_single(repo_id_uuid: Any, number: int) -> str:
    """Evaluate a single pull request immediately (event-driven, E-93 point 5)."""
    from datetime import UTC, datetime

    from psycopg.types.json import Jsonb

    from agent_hub.crypto.ids import uuid7
    from agent_hub.db.pool import transaction  
    now = datetime.now(tz=UTC)
    rule_version = "20261219205754_e93_agent_db_authority"

    async with transaction() as cur:  # type: ignore[call-arg,attr-defined]
        import uuid as _uuid
        repo_id = repo_id_uuid if isinstance(repo_id_uuid, _uuid.UUID) else _uuid.UUID(str(repo_id_uuid))
        await cur.execute(
            "SELECT org_id, head_sha FROM hub.core_pull WHERE repo_id = %s AND number = %s",
            (repo_id, number),
        )
        pull = await cur.fetchone()
        if pull is None:
            return "unknown"
        org_id = pull["org_id"]
        head_sha = pull["head_sha"]
        blockers = await _build_blockers_from_db(cur, repo_id, number, head_sha, org_id)
        status_after = _decision_status(blockers)
        blockers_after = blockers_dict(blockers)
        await cur.execute(
            """INSERT INTO hub.core_pull_decision
                 (repo_id, number, org_id, head_sha, status, rule_version, blockers,
                  assessed_at, facts_read_at, current)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, true)
               ON CONFLICT (repo_id, number) DO UPDATE SET
                 head_sha = EXCLUDED.head_sha, status = EXCLUDED.status,
                 rule_version = EXCLUDED.rule_version, blockers = EXCLUDED.blockers,
                 assessed_at = EXCLUDED.assessed_at, facts_read_at = EXCLUDED.facts_read_at,
                 current = true""",
            (repo_id, number, org_id, head_sha, status_after, rule_version,
             Jsonb(blockers_after), now, now),
        )
    return status_after


async def _build_blockers_from_db(cur: Any, repo_id_uuid: Any, number: int, head_sha: str, org_id_uuid: Any) -> list[Blocker]:
    """Build blockers from real DB evidence (Agent DB only, no GitHub).

    Reads hub.core_pull, hub.core_review, hub.core_check — all populated by the central sync.
    """
    blockers: list[Blocker] = []

    await cur.execute(
        """SELECT draft, mergeable, mergeable_current, ci, class, merge_ready,
                  review1_result, review1_on_head, review2_result, review2_on_head,
                  state, merged_at, mergeable_pending_since
           FROM hub.core_pull
           WHERE repo_id = %s AND number = %s""",
        (repo_id_uuid, number),
    )
    pull = await cur.fetchone()
    if pull is None:
        return [Blocker("unknown", "pull request not found in Agent DB")]
    if pull["state"] != "open":
        return [Blocker("closed", f"pull request is {pull['state']}")]
    if pull["draft"] and not pull["merge_ready"]:
        blockers.append(Blocker("draft", "pull request is a draft"))
    if pull["mergeable"] == "conflict" and pull["mergeable_current"]:
        blockers.append(Blocker("conflict", "merge conflict with base branch"))
    if pull["mergeable_pending_since"] is not None:
        blockers.append(Blocker("mergeable_pending", "mergeability being computed by GitHub; synced state pending"))

    # Review 1: from hub.core_review (synced by central sync)
    if not pull["review1_on_head"] or pull["review1_result"] != "no_defect":
        await cur.execute(
            """SELECT COUNT(*) as n FROM hub.core_review
               WHERE repo_id = %s AND number = %s AND run = 1
                 AND head_sha = %s AND result = 'no_defect'""",
            (repo_id_uuid, number, head_sha),
        )
        r1 = await cur.fetchone()
        if r1 and r1["n"] > 0:
            pass
        elif pull["review1_result"] == "defects":
            blockers.append(Blocker("review1", "Review 1 has defects"))
        elif pull["review1_result"] == "invalid":
            blockers.append(Blocker("review1", "Review 1 is invalid"))
        else:
            blockers.append(Blocker("review1", "Review 1 missing for this head"))

    # Review 2: from hub.core_review
    if not pull["review2_on_head"] or pull["review2_result"] != "no_defect":
        await cur.execute(
            """SELECT COUNT(*) as n FROM hub.core_review
               WHERE repo_id = %s AND number = %s AND run = 2
                 AND head_sha = %s AND result = 'no_defect' AND defects = 0""",
            (repo_id_uuid, number, head_sha),
        )
        r2 = await cur.fetchone()
        if r2 and r2["n"] > 0:
            pass
        elif pull["review2_result"] == "defects":
            blockers.append(Blocker("review2", "Review 2 has defects"))
        elif pull["review2_result"] == "invalid":
            blockers.append(Blocker("review2", "Review 2 is invalid"))
        else:
            blockers.append(Blocker("review2", "Review 2 missing for this head"))

    # CI: from hub.core_check
    await cur.execute(
        """SELECT status, conclusion FROM hub.core_check
           WHERE repo_id = %s AND head_sha = %s AND kind = 'check_run'""",
        (repo_id_uuid, head_sha),
    )
    checks = await cur.fetchall()
    if checks:
        failed = any(c["conclusion"] in ("failure", "timed_out", "cancelled") for c in checks
                     if c["conclusion"] is not None)
        pending = any(c["status"] in ("queued", "in_progress") or
                      (c["conclusion"] is None and c["status"] != "completed")
                      for c in checks)
        if failed:
            blockers.append(Blocker("checks", "one or more required checks failed"))
        elif pending:
            blockers.append(Blocker("checks", "checks still pending; not all green"))
    elif pull["ci"] in ("none", "pending"):
        blockers.append(Blocker("checks", "no check runs completed; CI not yet started"))
    elif pull["ci"] == "failure":
        blockers.append(Blocker("checks", "CI reported failure"))

    # Class
    if pull["class"] not in ("merge_ready", "release", "superseded") and not pull["merge_ready"]:
        blockers.append(Blocker("class", f"not eligible for auto-merge (class: {pull['class']})"))

    return blockers
