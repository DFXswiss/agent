"""ADR-695 section 4: the built-in protected paths (`agent_hub.automerge.store.PROTECTED_PATHS`) cover the whole gate,
matched as the hub matches them since ADR-1316 P5 (`agent_hub.automerge.rules.paths.matches`, the copy of the device's
matcher). Before P5 the device's own test held this (`tests/platform/runner/github/test_automerge.py`); the device reads
no facts any more, so the hub's matcher is the one that decides `protected`."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from agent_hub.automerge.rules import paths
from agent_hub.automerge.store import PROTECTED_PATHS

GATE = (
    ".github/workflows/ci.yml",
    ".github/pr-guard.json",
    ".github/auto-merge.json",
    ".github/a38.json",
    ".agent/ci.json",
    "src/agent_cli/a38_guard.py",
    "src/agent_cli/a38_review.py",
    "src/agent_cli/pr_guard_config.py",
    "src/agent_cli/pr_lifecycle.py",
    "src/agent_cli/readme_only.py",
    "src/agent_hub/automerge/store.py",
    "src/agent_hub/automerge/conditions.py",
    "src/agent_hub/automerge/hubfacts.py",
    "src/agent_hub/automerge/rules/paths.py",
    "src/agent_hub/mergepolicy/assess.py",
    "src/agent_hub/mergepolicy/contract.py",
    "src/agent_hub/mergepolicy/engine.py",
    "src/agent_hub/mergepolicy/inputs.py",
    "src/agent_hub/mergepolicy/profile.py",
    "src/agent_hub/mergepolicy/shadow.py",
    "src/agent_hub/contexts/watch.py",
    "src/agent_hub/db/migrations/20261211124936_auto_merge.sql",
    "src/agent_hub/db/migrations/20261212055535_auto_merge_restarted.sql",
    "src/agent_hub/db/migrations/20261214104512_auto_merge_classed.sql",
    "src/agent_hub/db/migrations/20261214182732_auto_merge_finished.sql",
    "src/agent_hub/db/migrations/20261216021500_auto_merge_class_reason.sql",
    "src/agent_hub/operations/releases.py",
    "src/agent_hub/operations/register.py",
    "src/agent_runner/github/automerge.py",
    "src/agent_runner/github/watch.py",
    "src/agent_runner/github/approval_policy.py",
    "src/agent_runner/github/approval-policy.json",
    "src/agent_runner/github/approval_gate.py",
    "src/agent_runner/github/merge.py",
    "src/agent_runner/github/merge_release.py",
    "src/agent_runner/github/review_rule.py",
    "src/agent_runner/crypto/prnotice.py",
    "src/agent_runner/reviews/criteria.py",
    "src/agent_runner/store/migrations/20261211125621_auto_merge_attempt.sql",
    "src/agent_platform/automerge.py",
    "docs/platform/adr/695-auto-merge-per-task-and-pull-request.md",
    "docs/platform/adr/1276-auto-merge-only-for-changes-that-alter-nothing-in-production.md",
    "docs/platform/adr/1658-one-merge-assessment-of-the-hub-compared-in-shadow.md",
    "docs/platform/adr/1688-the-merge-executor-decides-with-the-merge-assessment.md",
    "docs/pull-request-lifecycle.md",
    "contracts/changes/ADR-695.md",
    "contracts/changes/ADR-1276.md",
    "contracts/changes/ADR-1658.md",
    "contracts/changes/ADR-1688.md",
    "contracts/changes/MERGE-RELEASE-BASE.md",
    "contracts/modes/auto_merge.json",
    "contracts/api/workgroup-auto-merge.request.json",
    "contracts/api/workgroup-auto-merge.response.json",
    "contracts/api/workgroup-auto-merge-put.request.json",
    "contracts/api/workgroup-auto-merge-put.response.json",
    "contracts/api/workgroup-pr-link-auto-merge-put.request.json",
    "contracts/api/workgroup-pr-link-auto-merge-put.response.json",
    "contracts/audit/pr.auto_merge.json",
    "contracts/audit/pr.auto_merge_setting.json",
    "contracts/audit/workgroup.auto_merge.json",
    "contracts/audit/read.workgroup.auto_merge.json",
    "contracts/enums/auto-merge-reasons.json",
)
"""Every file of the gate (ADR-695 section 4, with the files of ADR-1276, of ADR-1316 P5 and of the merge assessment of
ADR-1658): each must match a built-in protected path."""


def test_the_built_in_protected_paths_cover_the_whole_gate() -> None:
    """Every file of the gate is protected and exists (a pattern that names a file that is gone protects nothing), and
    every pattern fits the contract (at most 64, printable, at most 200 characters)."""
    root = Path(__file__).resolve().parents[4]
    for path in GATE:
        assert paths.matches([path], PROTECTED_PATHS), path
        if "/workflows/" not in path:
            assert (root / path).is_file(), path
    assert 1 <= len(PROTECTED_PATHS) <= 64
    assert all(re.fullmatch(r"[ -~]{1,200}", pattern) for pattern in PROTECTED_PATHS)
    assert not paths.matches(["src/agent_hub/contexts/tasks.py", "contracts/api/workgroup.json"], PROTECTED_PATHS)


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("src/agent_runner/github/approval_gate.py", True),
        ("src/agent_cli/readme_only.py", True),
        ("src/app.py", False),
    ],
)
def test_a_change_to_a_judge_of_the_gate_is_protected(path: str, expected: bool) -> None:
    """The A38 judge of `agent/approval` (`approval_gate`) and the guard's reader of `markdown_only` (`readme_only`)
    are part of the gate: a pull request that changes either is protected with the hub's list."""
    assert paths.matches([path], PROTECTED_PATHS) is expected


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        (".github/CODEOWNERS", True),
        (".github/dependabot.yml", True),
        (".github/actions/setup/action.yml", True),
        (".github/scripts/check.sh", True),
        (".github/.hidden", True),
        (".github/workflows/a\nb.yml", True),
        (".github/a\nb/c.yml", True),
        ("docs/a\n.github/ci.yml", False),
        ("docs/.github.md", False),
        (".githubx/ci.yml", False),
    ],
)
def test_every_file_below_the_github_folder_is_protected(path: str, expected: bool) -> None:
    """The owner's rule of 2026-12-26: a pull request with a file below `.github/` waits for a person, in every
    repository the hub merges in, whichever file it is."""
    assert paths.matches([path], PROTECTED_PATHS) is expected
