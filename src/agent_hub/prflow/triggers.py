"""The GitHub triggers that carry authority today, and what each one becomes in a migrated repository (ADR-1661 §2).

`TRIGGERS` is the inventory: every comment command, label, evidence marker, bot record, commit marker and event that
starts, permits or holds something in the pull request process of the core repositories today, with the place that
acts on it (`where`) and its role once the hub alone coordinates the repository (`migrated`):

- `ignored`: the input grants nothing any more. A comment command, a label that starts CI, a person's Ready click or
  a GitHub approval is no authority: the hub decides from its own facts, and an employee asks through the Agent.
- `evidence`: the input is a record the decision engine validates (poster, head, parser) before it counts. It never
  starts anything by itself: the hub reads it and plans.
- `hold`: the input only restricts. A hold any person can set (a label `waits-for:<login>`) keeps being honoured,
  since a restriction can never widen what is allowed.
- `hub`: the event only tells the hub to read again; the hub's reconciliation covers it when it is lost.

The rule behind the split: in a migrated repository a GitHub input may restrict, never grant
(`authority`). `tests/platform/hub/prflow/test_triggers.py` reads the `on` of every workflow of this repository as
YAML and fails on an event of a workflow that the `event:` trigger of that event does not name (a comment, a review,
a label, `pull_request`, `pull_request_target`, `repository_dispatch`, `workflow_run`, `workflow_dispatch`,
`schedule`), on a workflow an `event:` trigger names that the event does not start, and on a record marker of a
workflow or of `src/agent_cli` that `TRIGGERS` does not name.
The repositories that install the guard are covered by the same entries; their workflow files are not scanned here.

`classify_comment` and `classify_label` map one input to its trigger; they read a bounded prefix only and refuse
nothing: an unknown slash command is a command (`command:unknown`), so it is ignored like every other one.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

Kind = Literal["command", "label", "evidence", "bot_record", "commit_marker", "event"]
Migrated = Literal["ignored", "evidence", "hold", "hub"]

MAX_SCAN_CHARS = 65_536
"""GitHub's own limit of a comment body: a longer text is hostile and classified from its first part only."""


@dataclass(frozen=True)
class Trigger:
    """One GitHub input with authority today."""

    name: str
    kind: Kind
    where: tuple[str, ...]
    """The workflows (`.github/workflows/<file>`) and modules that act on it today; for an `event:` trigger every
    workflow of this repository that the event starts."""
    today: str
    migrated: Migrated
    acts_today: bool = True
    """It starts or permits something today (a record that only reports, a hold and a GitHub approval do not)."""


TRIGGERS: tuple[Trigger, ...] = (
    Trigger(
        "command:/agent-ci",
        "command",
        ("src/agent_runner/ci/github.py",),
        "a person with write access starts heavy checks of one head (ADR-889)",
        "ignored",
    ),
    Trigger(
        "command:unknown",
        "command",
        (),
        "nothing today; any other slash command a person or a bot types",
        "ignored",
        acts_today=False,
    ),
    Trigger(
        "label:ci",
        "label",
        (".github/workflows/ci-after-review-1.yml", "src/agent_runner/github/label_ci.py"),
        "a draft's light checks start after Review 1 (ADR-902, ADR-1145)",
        "ignored",
    ),
    Trigger(
        "label:waits-for",
        "label",
        ("src/agent_hub/openpulls/store.py", "src/agent_hub/notices/pull.py"),
        "the pull request waits for a named person (ADR-1517)",
        "hold",
        acts_today=False,
    ),
    Trigger(
        "evidence:A38-REVIEW:v1",
        "evidence",
        (".github/workflows/ci-after-review-1.yml", "src/agent_hub/pulls/a38_reviews.py", "src/agent_cli/a38_guard.py"),
        "Review 1 starts the CI gate; both reviews count for Ready and the merge",
        "evidence",
    ),
    Trigger(
        "evidence:DFX-LOCAL-CI:v1",
        "evidence",
        ("src/agent_cli/a38_guard.py", "src/agent_cli/local_ci.py"),
        "the author's local CI report of a private repository (ADR-655)",
        "evidence",
    ),
    Trigger(
        "evidence:A38-RELEASE-RECORD:v1",
        "evidence",
        (".github/workflows/platform-release-gate.yml",),
        "a release review record starts the release gate (ADR-1065)",
        "evidence",
    ),
    Trigger(
        "evidence:A38-VISUAL-REVIEW:v1",
        "evidence",
        ("src/agent_cli/a38_visual.py", "src/agent_hub/automerge/rules/visual_copy.py"),
        "the visual review of screenshot baselines (ADR-1525)",
        "evidence",
    ),
    Trigger(
        "bot:PR-GUARD:A38:v1",
        "bot_record",
        ("src/agent_cli/a38_guard.py",),
        "the guard's assessment comment",
        "ignored",
        acts_today=False,
    ),
    Trigger(
        "bot:PR-GUARD:LIFECYCLE:v1",
        "bot_record",
        ("src/agent_cli/a38_guard.py",),
        "the guard's Ready and draft transitions",
        "ignored",
        acts_today=False,
    ),
    Trigger(
        "bot:PR-GUARD:CI-AUTH:v1",
        "bot_record",
        ("src/agent_cli/a38_guard.py",),
        "the guard's authorization of held runs of a head; the hub approves a fork's held runs from its own facts"
        " (`ci_approve`) and never reads the record",
        "ignored",
    ),
    Trigger(
        "bot:PR-GUARD:APPROVAL:v1",
        "bot_record",
        ("src/agent_cli/a38_guard.py",),
        "the guard's request that a maintainer approve the current head of a large change",
        "ignored",
        acts_today=False,
    ),
    Trigger(
        "bot:PR-GUARD:CI-CANCEL:v1",
        "bot_record",
        ("src/agent_cli/pr_lifecycle.py",),
        "the guard's record of the runs it cancelled for a head",
        "ignored",
        acts_today=False,
    ),
    Trigger(
        "bot:PR-GUARD:CI-MANUAL:v1",
        "bot_record",
        ("src/agent_cli/pr_lifecycle.py",),
        "the guard's record of a heavy suite a person started by hand",
        "ignored",
        acts_today=False,
    ),
    Trigger(
        "bot:PR-GUARD:CI-RESULT:v1",
        "bot_record",
        ("src/agent_cli/pr_lifecycle.py",),
        "the guard's report of the CI result of a head",
        "ignored",
        acts_today=False,
    ),
    Trigger(
        "commit:skip-ci",
        "commit_marker",
        (),
        "`[skip ci]` and the trailer `skip-checks: true` start no push or pull request run",
        "ignored",
    ),
    Trigger(
        "event:ready_for_review",
        "event",
        ("src/agent_cli/a38_guard.py",),
        "a person's Ready click; the guard reads the actor for the write waiver",
        "ignored",
    ),
    Trigger(
        "event:pull_request_review",
        "event",
        (),
        "a GitHub approval; no rule reads it (ADR-1137 section 5), branch protection may",
        "ignored",
        acts_today=False,
    ),
    Trigger(
        "event:workflow_dispatch",
        "event",
        tuple(
            f".github/workflows/{name}"
            for name in (
                "agent-core-dev.yaml",
                "agent-core-prd.yaml",
                "auto-release-pr.yaml",
                "ci-after-review-1.yml",
                "due-tests.yml",
                "heavy-results.yml",
                "platform-guest-linux.yml",
                "platform-heavy-results-check.yml",
                "platform-hub-volume.yml",
                "platform-pr-check.yml",
                "platform-release-gate.yml",
                "platform-release-source.yml",
                "platform-runner.yml",
                "platform-static.yml",
                "platform-web-e2e.yml",
                "platform-web.yml",
                "test.yml",
            )
        ),
        "a person, the CI gate, the release automation or the CI controller starts a workflow by hand"
        " (ADR-902, ADR-1145, ADR-758)",
        "hub",
    ),
    Trigger(
        "event:workflow_run",
        "event",
        (".github/workflows/platform-release-gate.yml",),
        "a finished run reaches the guard and the release gate",
        "hub",
    ),
    Trigger(
        "event:issue_comment",
        "event",
        (".github/workflows/ci-after-review-1.yml", ".github/workflows/platform-release-gate.yml"),
        "a comment starts the CI gate after Review 1 (ADR-902) and the release gate on a release record (ADR-1065)",
        "hub",
    ),
    Trigger(
        "event:pull_request",
        "event",
        (
            "src/agent_hub/webhooks/routes.py",
            "src/agent_hub/pulls/handoff.py",
            ".github/workflows/ci-cancel.yml",
            ".github/workflows/platform-release-source.yml",
            ".github/workflows/platform-release-gate.yml",
        ),
        "opened, synchronize, edited, closed: the hub's reader and the event signal, the canceller of a closed pull"
        " request's runs, the release source check and the release gate",
        "hub",
    ),
    Trigger(
        "event:schedule",
        "event",
        ("src/agent_cli/a38_guard.py", ".github/workflows/platform-release-gate.yml"),
        "the guard's all-open reconciliation twice an hour, and the release gate's reconciliation",
        "hub",
    ),
)

BY_NAME = {trigger.name: trigger for trigger in TRIGGERS}

_COMMAND = re.compile(r"^[ \t]*/([a-z][a-z0-9_-]{0,31})(?=[ \t\r]|$)", re.MULTILINE)
_MARKER = re.compile(r"<!--[ \t]*((?:A38|DFX|PR-GUARD)[A-Z0-9:-]{0,40}:v[0-9]{1,3})\b")
_SKIP = re.compile(
    r"\[(?:skip ci|ci skip|no ci|skip actions|actions skip)\]|^skip-checks:[ \t]*true[ \t]*$",
    re.IGNORECASE | re.MULTILINE,
)


@dataclass(frozen=True)
class Classified:
    """What one input is: its trigger, or none for plain text."""

    trigger: Trigger | None
    truncated: bool = False


@dataclass(frozen=True)
class Authority:
    """What the input may do in its repository's current mode."""

    acts: bool
    """It starts or permits something by itself."""
    evidence: bool
    """It is a record the decision engine validates before it counts."""
    restricts: bool
    """It holds something back."""
    explanation: str


def classify_comment(body: str) -> Classified:
    """The trigger of a comment body: an evidence marker or bot record first, then a command at the start of a line.

    Only the first `MAX_SCAN_CHARS` are read; a longer body is `truncated`. A body with several markers is classified
    by the first one, as the parsers of `agent_hub.pulls.a38_reviews` read one record per comment.
    """
    text = body[:MAX_SCAN_CHARS]
    truncated = len(body) > MAX_SCAN_CHARS
    marker = _MARKER.search(text)
    if marker is not None:
        name = marker.group(1)
        trigger = BY_NAME.get(f"bot:{name}") or BY_NAME.get(f"evidence:{name}")
        if trigger is not None:
            return Classified(trigger, truncated)
    command = _COMMAND.search(text)
    if command is not None:
        return Classified(BY_NAME.get(f"command:/{command.group(1)}") or BY_NAME["command:unknown"], truncated)
    return Classified(None, truncated)


def classify_label(name: str) -> Classified:
    """The trigger of a label, compared as GitHub does (without case, surrounding whitespace ignored)."""
    label = name.strip().lower()
    if label == "ci":
        return Classified(BY_NAME["label:ci"])
    if label.startswith("waits-for:"):
        return Classified(BY_NAME["label:waits-for"])
    return Classified(None)


def has_skip_marker(message: str) -> bool:
    """A commit message that keeps GitHub from starting the push and pull request runs of its commit."""
    return _SKIP.search(message[:MAX_SCAN_CHARS]) is not None


def authority(classified: Classified, *, migrated: bool) -> Authority:
    """What the input may do: today's behaviour while the repository is not migrated, else the role of `migrated`.

    The rule of a migrated repository: an input may restrict, never grant. A truncated body never acts.
    """
    trigger = classified.trigger
    if trigger is None:
        return Authority(False, False, False, "no_trigger")
    if not migrated:
        acts = trigger.acts_today and not classified.truncated
        return Authority(acts, trigger.kind == "evidence", trigger.migrated == "hold", "github_today")
    if trigger.migrated == "evidence":
        return Authority(False, not classified.truncated, False, "evidence_validated_by_hub")
    if trigger.migrated == "hold":
        return Authority(False, False, True, "hold_honoured")
    if trigger.migrated == "hub":
        return Authority(False, False, False, "hub_reads_again")
    return Authority(False, False, False, "command_without_authority")
