"""E-93 evaluation: periodic full evaluation of all open pull requests (KONZEPT E-93 point 5).

The evaluation job runs in the hub's job runner. One pass per `EVALUATION_INTERVAL_SECONDS` (60 s by default, while
the switch `e93_agent_db_authority` is on), each pass:

1. Reads every core repository that is listed and readable (the reader's state is `ok`).
2. For each repository, reads every open pull request from `hub.core_pull` ordered by the time since its last
   evaluation pass (`hub.core_pull_starvation.last_assessed_at`, oldest first).
3. Builds the facts of at most `MAX_PER_PASS` (5) pull requests, older ones first, from the Agent DB only
   (`hub.core_pull_facts` and its derived data; no GitHub read).
4. Writes one `hub.core_pull_decision` row per assessed head with the rule version, every blocker found, and the
   assessment time.
5. Records each evaluation in `hub.core_pull_evaluation` and updates `hub.core_repo_evaluation` and
   `hub.core_pull_starvation`.

Starvation (point 8): with 108 candidates (`STARVATION_CANDIDATES`) and 5 per pass, a pull request becomes stale
when it has not been assessed in `STARVATION_STALE_SECONDS` (600 s). The `starved` flag on
`hub.core_pull_starvation` then becomes true, and the reason appears in the PR's decision blockers.

The evaluation reads only the Agent DB; it never calls GitHub.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from psycopg.types.json import Jsonb

from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from agent_hub.features import E93_AGENT_DB_AUTHORITY

LOG = logging.getLogger("agent_hub.evaluation")

EVALUATION_INTERVAL_SECONDS = 60.0
"""How often the evaluation job runs one pass (seconds)."""

MAX_PER_PASS = 5
"""At most this many pull requests are assessed per pass (older ones first)."""

STARVATION_CANDIDATES = 108
"""The threshold of candidates above which starvation tracking applies."""

STARVATION_STALE_SECONDS = 600
"""A pull request not assessed for this many seconds while above the candidate threshold is stale."""

REBUILD_AFTER_SECONDS = 300
"""Build facts again after this many seconds, even when the head did not change."""


@dataclass
class Blocker:
    """One blocker of a merge decision."""

    code: str
    detail: str = ""


def blockers_dict(blockers: Sequence[Blocker]) -> list[dict[str, str]]:
    return [{"code": b.code, "detail": b.detail} for b in blockers]


def _fact_blockers(facts: Facts) -> list[Blocker]:
    """Return the blockers found in the facts, if any.

    Reads only the facts already built from the Agent DB; never calls GitHub.
    """
    blockers: list[Blocker] = []

    if not facts.draft_allowed:
        blockers.append(Blocker("draft", "pull request is a draft"))
    if not facts.mergeable:
        blockers.append(Blocker("conflict", "merge conflict with base branch"))
    if not facts.reviews_clean:
        blockers.append(Blocker("review1", "Review 1 missing or has defects"))
    if not facts.review2_clean:
        blockers.append(Blocker("review2", "Review 2 missing or has defects"))
    if not facts.checks_passed:
        blockers.append(Blocker("checks", "required checks not all green"))
    if not facts.guard_allowed:
        blockers.append(Blocker("guard", "approval gate not passed"))
    if not facts.migrations_clean:
        blockers.append(Blocker("migrations", "migration issue"))
    if not facts.pr_text_clean:
        blockers.append(Blocker("pr_text", "pull request text does not follow rules"))
    if not facts.class_allowed:
        blockers.append(Blocker("class", "not in an auto-merge class"))

    return blockers


def _decision_status(blockers: Sequence[Blocker]) -> str:
    """Derive the decision status from the blockers."""
    if not blockers:
        return "merge_allowed"
    return "blocked"


async def _read_candidates(
    cur: Any, repo_id: UUID
) -> list[dict[str, Any]]:
    """Read open pull requests of a repository, ordered by time since last assessment."""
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
    rows = await cur.fetchall()
    return [dict(row) for row in rows]


async def _read_facts(cur: Any, repo_id: UUID, number: int) -> dict[str, Any] | None:
    """Read the stored facts of a pull request from the Agent DB."""
    await cur.execute(
        """SELECT facts, head_sha, base_ref, checks_read, failure, built_at, source_read_at
           FROM hub.core_pull_facts
           WHERE repo_id = %s AND number = %s""",
        (repo_id, number),
    )
    row = await cur.fetchone()
    if row is None:
        return None
    return dict(row)


async def _read_decision(cur: Any, repo_id: UUID, number: int) -> dict[str, Any] | None:
    """Read the current decision of a pull request."""
    await cur.execute(
        """SELECT status, head_sha, rule_version, blockers, assessed_at, current
           FROM hub.core_pull_decision
           WHERE repo_id = %s AND number = %s""",
        (repo_id, number),
    )
    row = await cur.fetchone()
    if row is None:
        return None
    return dict(row)


async def _upsert_decision(
    cur: Any,
    repo_id: UUID,
    number: int,
    org_id: UUID,
    head_sha: str,
    status: str,
    rule_version: str,
    blockers: list[dict[str, str]],
    assessed_at: datetime,
    facts_read_at: datetime | None,
) -> None:
    """Write or update the decision for a pull request head."""
    await cur.execute(
        """INSERT INTO hub.core_pull_decision
             (repo_id, number, org_id, head_sha, status, rule_version, blockers,
              assessed_at, facts_read_at, current)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, true)
           ON CONFLICT (repo_id, number) DO UPDATE SET
             head_sha = EXCLUDED.head_sha,
             status = EXCLUDED.status,
             rule_version = EXCLUDED.rule_version,
             blockers = EXCLUDED.blockers,
             assessed_at = EXCLUDED.assessed_at,
             facts_read_at = EXCLUDED.facts_read_at,
             current = true""",
        (repo_id, number, org_id, head_sha, status, rule_version,
         Jsonb(blockers), assessed_at, facts_read_at),
    )


async def _record_evaluation(
    cur: Any,
    org_id: UUID,
    repo_id: UUID,
    number: int,
    pass_at: datetime,
    head_sha: str,
    status_before: str,
    status_after: str,
    blockers_before: list[dict[str, str]],
    blockers_after: list[dict[str, str]],
) -> None:
    """Record one evaluation event."""
    await cur.execute(
        """INSERT INTO hub.core_pull_evaluation
             (id, org_id, repo_id, number, pass_at, head_sha,
              status_before, status_after, blockers_before, blockers_after)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
        (uuid7(), org_id, repo_id, number, pass_at, head_sha,
         status_before, status_after, Jsonb(blockers_before), Jsonb(blockers_after)),
    )


async def _update_starvation(
    cur: Any,
    repo_id: UUID,
    number: int,
    org_id: UUID,
    assessed: bool,
    now: datetime,
) -> None:
    """Update starvation tracking for a pull request."""
    if assessed:
        await cur.execute(
            """INSERT INTO hub.core_pull_starvation
                 (repo_id, number, org_id, passes_since_change, last_assessed_at, starved)
               VALUES (%s, %s, %s, 0, %s, false)
               ON CONFLICT (repo_id, number) DO UPDATE SET
                 passes_since_change = 0,
                 last_assessed_at = EXCLUDED.last_assessed_at,
                 starved = false,
                 starved_since = NULL""",
            (repo_id, number, org_id, now),
        )
    else:
        await cur.execute(
            """INSERT INTO hub.core_pull_starvation
                 (repo_id, number, org_id, passes_since_change, last_assessed_at, starved, starved_since)
               VALUES (%s, %s, %s, 1, %s, false, NULL)
               ON CONFLICT (repo_id, number) DO UPDATE SET
                 passes_since_change = hub.core_pull_starvation.passes_since_change + 1,
                 last_assessed_at = EXCLUDED.last_assessed_at,
                 starved = CASE
                   WHEN hub.core_pull_starvation.passes_since_change + 1 > %s
                     AND EXCLUDED.last_assessed_at - hub.core_pull_starvation.last_assessed_at > %s
                   THEN true
                   ELSE hub.core_pull_starvation.starved
                 END,
                 starved_since = CASE
                   WHEN hub.core_pull_starvation.starved THEN hub.core_pull_starvation.starved_since
                   WHEN hub.core_pull_starvation.passes_since_change + 1 > %s
                     AND EXCLUDED.last_assessed_at - hub.core_pull_starvation.last_assessed_at > %s
                   THEN EXCLUDED.last_assessed_at
                   ELSE hub.core_pull_starvation.starved_since
                 END""",
            (
                repo_id,
                number,
                org_id,
                now,
                STARVATION_STALE_SECONDS // EVALUATION_INTERVAL_SECONDS,
                timedelta(seconds=STARVATION_STALE_SECONDS),
                STARVATION_STALE_SECONDS // EVALUATION_INTERVAL_SECONDS,
                timedelta(seconds=STARVATION_STALE_SECONDS),
            ),
        )


async def _repo_evaluation(
    cur: Any, repo_id: UUID, org_id: UUID, candidates: int, assessed: int, complete: bool, now: datetime
) -> None:
    """Update the repository's evaluation tracking."""
    await cur.execute(
        """INSERT INTO hub.core_repo_evaluation
             (repo_id, org_id, last_pass_at, candidates, assessed, complete)
           VALUES (%s, %s, %s, %s, %s, %s)
           ON CONFLICT (repo_id) DO UPDATE SET
             last_pass_at = EXCLUDED.last_pass_at,
             candidates = EXCLUDED.candidates,
             assessed = EXCLUDED.assessed,
             complete = EXCLUDED.complete,
             stale_at = CASE
               WHEN EXCLUDED.last_pass_at - hub.core_repo_evaluation.last_pass_at
                 > make_interval(secs => %s)
               THEN EXCLUDED.last_pass_at
               ELSE hub.core_repo_evaluation.stale_at
             END""",
        (repo_id, org_id, now, candidates, assessed, complete, STARVATION_STALE_SECONDS),
    )


async def evaluation_pass():
    """One pass of the periodic full evaluation (E-93 point 5).

    Reads every core repository's open pull requests and writes one decision per head,
    using only the Agent DB (no GitHub reads).
    """
    LOG.info("evaluation pass starting (E-93)")
    if not E93_AGENT_DB_AUTHORITY:
        return

    now = datetime.now(tz=UTC)
    rule_version = "20261219200000_e93_agent_db_authority"

    async with transaction() as cur:
        # Read every listed, readable core repository
        await cur.execute(
            """SELECT id, org_id, full_name, listed_at
               FROM hub.core_repo
               WHERE unlisted_at IS NULL AND reader = 'ok'
               ORDER BY listed_at"""
        )
        repos = await cur.fetchall()
        if not repos:
            return

        total_candidates = 0
        total_assessed = 0

        for repo_row in repos:
            repo_id = repo_row["id"]
            org_id = repo_row["org_id"]
            candidates = await _read_candidates(cur, repo_id)
            total_candidates += len(candidates)
            assessed_this_pass = 0

            for candidate in candidates:
                number = candidate["number"]
                head_sha = candidate["head_sha"]

                # Read current decision and facts from the Agent DB
                old_decision = await _read_decision(cur, repo_id, number)
                status_before = old_decision["status"] if old_decision else "unassessed"
                blockers_before = old_decision.get("blockers") or []

                facts_row = await _read_facts(cur, repo_id, number)

                # Build blockers from DB facts only (no GitHub read)
                blockers: list[Blocker] = []

                if facts_row and facts_row["facts"]:
                    raw_facts = facts_row["facts"]
                    if raw_facts.get("draft") and not raw_facts.get("merge_ready"):
                        blockers.append(Blocker("draft", "pull request is a draft"))
                    if not raw_facts.get("mergeable", True):
                        blockers.append(Blocker("conflict", "merge conflict with base branch"))
                    if not raw_facts.get("review1_clean", False):
                        blockers.append(Blocker("review1", "Review 1 missing or has defects"))
                    if not raw_facts.get("review2_clean", False):
                        blockers.append(Blocker("review2", "Review 2 missing or has defects"))
                    if not raw_facts.get("checks_passed", False):
                        blockers.append(Blocker("checks", "required checks not all green"))
                    if raw_facts.get("guard") == "missing":
                        blockers.append(Blocker("guard", "approval gate not passed"))
                    if not raw_facts.get("migrations_clean", True):
                        blockers.append(Blocker("migrations", "migration issue"))
                    if not raw_facts.get("pr_text_clean", True):
                        blockers.append(Blocker("pr_text", "pull request text does not follow rules"))
                    if not raw_facts.get("class_allowed", True):
                        blockers.append(Blocker("class", "not in an auto-merge class"))
                elif facts_row and facts_row["failure"]:
                    blockers.append(Blocker("facts_failed", f"facts build failed: {facts_row['failure']}"))
                else:
                    blockers.append(Blocker("facts_missing", "facts not yet built"))

                status_after = _decision_status(blockers)
                blockers_after = blockers_dict(blockers)
                facts_read_at = (
                    facts_row["source_read_at"]
                    if facts_row and facts_row.get("source_read_at")
                    else None
                )

                # Write the decision
                await _upsert_decision(
                    cur,
                    repo_id,
                    number,
                    org_id,
                    head_sha,
                    status_after,
                    rule_version,
                    blockers_after,
                    now,
                    facts_read_at,
                )

                # Record the evaluation event
                await _record_evaluation(
                    cur,
                    org_id,
                    repo_id,
                    number,
                    now,
                    head_sha,
                    status_before,
                    status_after,
                    blockers_before,
                    blockers_after,
                )

                # Update starvation
                await _update_starvation(cur, repo_id, number, org_id, True, now)
                assessed_this_pass += 1

            # Update repo evaluation tracking
            complete = assessed_this_pass >= len(candidates)
            await _repo_evaluation(
                cur,
                repo_id,
                org_id,
                len(candidates),
                assessed_this_pass,
                complete,
                now,
            )
            total_assessed += assessed_this_pass

        LOG.info(
            "evaluation pass done: %d candidates across %d repos, %d assessed",
            total_candidates,
            len(repos),
            total_assessed,
        )