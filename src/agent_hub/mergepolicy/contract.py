"""The contract of the merge assessment, `merge-assessment/v1` (ADR-1658, contracts/changes/ADR-1658.md).

Every word below is closed: a consumer that reads a word it does not know treats the head as not mergeable.

- **Profile** (`PROFILES`), the release path of a repository as its trusted state declares it (`profile`):
  `three_stage` (`develop` -> `staging` -> `main`), `two_stage` (`develop` -> `main`), `main_direct` (the default
  branch `main` and no `.github/pr-guard.json`: no staging, no CI, no A38 guard) and `undeclared` (anything else; fails
  closed).
- **Stage** (`STAGES`), what the pull request is on that path (`profile.stage_of`): `feature` (a feature branch into
  the integration branch), `release_staging` (`develop` into `staging`), `release_main` (`staging` into `main`, or
  `develop` into `main` on `two_stage`), `main_direct` (any branch into `main` of `main_direct`) and `unknown` (any
  other pair, also a fork's release branch).
- **Rule outcome** (`OUTCOMES`): `pass`, `fail`, `unknown` (the fact did not read: never a pass) and
  `not_applicable` (the stage asks no such rule).
- **Verdict** (`VERDICTS`): `merge` (every rule passes and the policy lets the hub merge unattended), `person` (every
  rule passes; a person's order through the Agent authorizes the merge), `wait` (a rule fails that this head can
  still meet), `blocked` (a rule fails that this head can never meet) and `unknown` (no fresh facts of the head).
- **Authorization** (`AUTHORIZATIONS`): `unattended` (an admin's pull request, `agent_hub.automerge.admins`, in a class
  of ADR-1276 or while the hub needs none, or a merge order of ADR-1433) or `person_order` (everything else - always for
  a release and for `main_direct`).
- **Executor**: always `hub` (the owner's mandate); the assessment never names a person or a session as executor.

The assessment is metadata only: flags, words, counts, the head SHA and the base; never a name of a person, a path, a
title or a text (KONZEPT E-67, ADR-1137 section 8 for the head in the clear).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

SCHEMA = "merge-assessment/v1"
PROFILES = ("three_stage", "two_stage", "main_direct", "undeclared")
STAGES = ("feature", "release_staging", "release_main", "main_direct", "unknown")
OUTCOMES = ("pass", "fail", "unknown", "not_applicable")
VERDICTS = ("merge", "person", "wait", "blocked", "unknown")
AUTHORIZATIONS = ("unattended", "person_order")
EXECUTOR = "hub"
ADR = "ADR-1658"
BY_A_PERSON = frozenset({"protected_path", "fork", "base_not_allowed", "rules_release"})
"""The rules that keep the hub from merging the head for good, and nobody else: a person merges it, or for
`rules_release` an admin of the repository releases exactly this head (ADR-4767)."""
OPEN_CODES = frozenset({"not_mergeable", "draft", "closed", "facts", "assessment_unavailable"})
"""The codes that say the hub waits for GitHub's state or for its own next pass, not for a condition of its own."""
OPEN_TO_A_PERSON = frozenset(
    {
        "waits_for",
        "earlier_open",
        "no_change_yet",
        "draft_hold",
        "checks",
        "migrations",
        "not_mergeable",
        "changes_requested",
        "pr_text",
    }
)
"""The rules beside the reviews that a person's merge waits for as well, whoever merges the head."""


@dataclass(frozen=True)
class Rule:
    """One rule of the assessment of a head: its `code` (a reason of `agent_hub.automerge.conditions.REASONS` where
    the rule is one of auto-merge's, else a code of `assess.RULES`), its `outcome` (`OUTCOMES`), where its fact comes
    from (`source`), the record that states it (`record`) and one sentence for a person (`explanation`)."""

    code: str
    outcome: str
    source: str
    record: str
    explanation: str

    def to_json(self) -> dict[str, str]:
        return {
            "code": self.code,
            "outcome": self.outcome,
            "source": self.source,
            "record": self.record,
            "explanation": self.explanation,
        }


@dataclass(frozen=True)
class Assessment:
    """The assessment of one head (module docstring). `first_failing` is the code of the first rule whose outcome is
    `fail` or `unknown` in the order of the stage, None when every rule passes or does not apply; `ready` and
    `dispatch` are the hub's wishes of ADR-695 section 10 (mark the draft ready, start the light checks) on these
    facts; `provenance` names the trusted inputs (`assess.Inputs`)."""

    repo: str
    number: int
    head_sha: str | None
    base_ref: str
    head_ref: str
    profile: str
    stage: str
    verdict: str
    authorization: str
    first_failing: str | None
    ready: bool
    dispatch: bool
    rules: tuple[Rule, ...]
    explanation: str
    provenance: Mapping[str, Any] = field(default_factory=dict)
    observations: tuple[str, ...] = ()
    """Findings that change no verdict but a person should see, in `assess.OBSERVATIONS` words (for example a guard
    pinned at another revision than the hub's copy that disagrees with the hub's count of the reviews)."""

    def rule(self, code: str) -> Rule | None:
        """The rule of `code`, None when the stage has none."""
        return next((rule for rule in self.rules if rule.code == code), None)

    def to_json(self) -> dict[str, Any]:
        """The assessment in the words of the contract (contracts/changes/ADR-1658.md), keys in a fixed order."""
        return {
            "schema": SCHEMA,
            "repo": self.repo,
            "number": self.number,
            "head_sha": self.head_sha,
            "base_ref": self.base_ref,
            "head_ref": self.head_ref,
            "profile": self.profile,
            "stage": self.stage,
            "verdict": self.verdict,
            "authorization": self.authorization,
            "executor": EXECUTOR,
            "first_failing": self.first_failing,
            "ready": self.ready,
            "dispatch": self.dispatch,
            "rules": [rule.to_json() for rule in self.rules],
            "observations": list(self.observations),
            "explanation": self.explanation,
            "provenance": dict(self.provenance),
        }
