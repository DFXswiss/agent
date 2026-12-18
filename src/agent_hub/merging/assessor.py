"""The executor's assessor over the hub's one merge assessment (ADR-1660 section 5, ADR-1658): whether exactly one
pull request at exactly one head may merge now.

- **The version** a request is pinned to (`version`) names the rules the hub decides with: the shipped approval policy
  of `automerge.rules.policy`, the assessment's contract `mergepolicy.contract.SCHEMA` and this assessor's own mapping
  (`policy.MAPPING`; `policy.rules_version`, which `policy.pin` also pins before the executor is wired). It is computed
  once, without a read, so a request route stays within ADR-1191; a new deployment with
  other rules changes it, and the executor then refuses an older request (`policy_changed`) instead of merging it under
  rules it was not asked under.
- **The assessment** (`assess`, in the executor's job, outside every request): the hub's own fresh facts of the head
  (`hub.core_pull_facts` with the freshness of `automerge.hubfacts.fresh`, the checks of the head and the merge commit
  as `hub.core_check` keeps them), the refs and the default branch the hub's reader keeps (ADR-1137), the trusted
  `.github/pr-guard.json` of the default branch read through the merge App (`github_writer.AppWriter.trusted_config`),
  the shipped approval policy and the hub's clock, given to `mergepolicy.assess.assess`.
- **The mapping**: a person's request (under a grant) passes on the verdict `merge` or `person` - the person ordered it
  through the Agent, which is what `person` asks for; a request of the hub's own paths passes only on `merge`
  (`unattended`: a class of ADR-1276 or a merge order of ADR-1433, `Conditions.merge_order` for `origin`
  `merge_order`). Every other verdict (`wait`, `blocked`, `unknown`) fails with its first failing rule as the reason.
  The head must be exactly the pinned one, and the method is the one the facts allow (`conditions.method_of`).
- **`criteria`** (ADR-1316 D-7): the workgroup's merge criteria, protected branches and separate duties live in the
  device-held workgroup settings, which the hub cannot read; the facts' `criteria` (true when no device checks it,
  `hubfacts.facts_of`) therefore stands only while the owner switched `merge_criteria_hub` on (`criteria_on_hub`),
  and fails the assessment on `merge_criteria` else.

Fail closed: no fresh facts, no default branch, a trusted configuration that does not load, `criteria` off or an
unknown stage never pass. A configuration GitHub does not answer raises the writer's `WriterError`, so the request
returns to the queue through its lease instead of being refused for good.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import datetime
from typing import Any, Protocol, cast
from uuid import UUID

import psycopg
from psycopg_pool import ConnectionPool

from agent_hub.automerge import hubfacts
from agent_hub.automerge.conditions import Conditions, method_of
from agent_hub.automerge.rules import policy as approval
from agent_hub.mergepolicy import assess as engine
from agent_hub.merging.github_writer import WriterError
from agent_hub.merging.policy import Assessment, Pinned, rules_version

__all__ = ["PolicyAssessor", "rules_version"]

Connection = psycopg.Connection[Any]
Pool = ConnectionPool[Connection]
PERSON_VERDICTS = frozenset({"merge", "person"})
HUB_VERDICTS = frozenset({"merge"})
_FACTS = (
    "SELECT r.id, p.number, p.head, p.base, p.head_sha, r.default_branch, f.head_sha, f.facts, f.failure, f.built_at,"
    " f.source_read_at, p.changed_at, r.reader, r.read_error, r.read_failure, f.checks_read,"
    " (SELECT COALESCE(jsonb_agg(jsonb_build_array(c.kind, c.name, c.status, c.conclusion)), '[]'::jsonb)"
    " FROM hub.core_check c WHERE c.repo_id = r.id AND c.kind IN ('check_run', 'status')"
    " AND (c.head_sha = p.head_sha OR c.head_sha = f.merge_sha))"
    " FROM hub.core_repo r JOIN hub.core_pull p ON p.repo_id = r.id AND p.number = %(number)s"
    " LEFT JOIN hub.core_pull_facts f ON f.repo_id = r.id AND f.number = p.number"
    " WHERE r.org_id = %(org)s AND r.full_name = %(repo)s AND r.unlisted_at IS NULL AND r.coordinated"
)
"""The hub's facts of one pull request of the organization's coordinated repository, with the reader's refs and default
branch and the checks of the head and the merge commit (as `hubfacts._KEPT_MANY` reads them for a link)."""


class ConfigReader(Protocol):
    def trusted_config(self, repo: str, default_branch: str) -> dict[str, Any]: ...


class PolicyAssessor:
    """The assessor of the executor (module docstring)."""

    def __init__(
        self, pool: Pool, clock: Callable[[], datetime], config: ConfigReader, *, criteria_on_hub: bool = False
    ) -> None:
        self._pool = pool
        self._clock = clock
        self._config = config
        self._criteria = criteria_on_hub
        self._version = rules_version()

    def version(self, connection: Any, org: str, repo: str, base: str) -> str | None:
        return self._version

    def _refused(self, request: Pinned, reason: str) -> Assessment:
        return Assessment(False, request.head_sha, self._version, None, (reason,))

    def assess(self, request: Pinned) -> Assessment:
        now = self._clock()
        with self._pool.connection() as connection:
            row = connection.execute(
                _FACTS, {"org": UUID(request.org), "repo": request.repo, "number": request.number}
            ).fetchone()
        if row is None:
            return self._refused(request, "pull_unknown")
        repo_id, number, head_ref, base_ref, pull_head, default_branch = row[:6]
        if not default_branch:
            return self._refused(request, "default_branch_unknown")
        kept = None
        fresh = hubfacts.fresh((pull_head, *row[6:15]), now)
        if fresh:
            checks = tuple((str(kind), str(name), str(state), conclusion) for kind, name, state, conclusion in row[16])
            kept = hubfacts.Kept(cast(UUID, repo_id), int(number), str(pull_head), dict(row[7]), bool(row[15]), checks)
        conditions = Conditions(merge_order=request.origin == "merge_order")
        facts = None if kept is None else hubfacts.facts_of(kept, conditions)
        if facts is not None and not self._criteria:
            facts = replace(facts, criteria=False)  # D-7 not decided for the hub (module docstring)
        try:
            config: dict[str, Any] | None = self._config.trusted_config(request.repo, str(default_branch))
        except WriterError:
            raise  # GitHub did not answer: the lease returns the request (module docstring)
        except Exception:  # a configuration that does not load: the stage stays unknown (fail closed)
            config = None
        verdict = engine.assess(
            engine.Inputs(
                repo=request.repo,
                number=request.number,
                head_ref=str(head_ref),
                base_ref=str(base_ref),
                default_branch=str(default_branch),
                config=config,
                policy=approval.load(),
                facts=facts,
                now=now,
                conditions=conditions,
                unread=None if fresh else "not_fresh",
            )
        )
        allowed = PERSON_VERDICTS if request.person else HUB_VERDICTS
        passes = (
            verdict.verdict in allowed
            and verdict.head_sha == request.head_sha
            and facts is not None
            and method_of(facts) is not None
        )
        reasons = () if passes else (verdict.first_failing or verdict.verdict,)
        return Assessment(
            passes,
            str(verdict.head_sha or ""),
            self._version,
            None if facts is None else method_of(facts),
            reasons,
        )
