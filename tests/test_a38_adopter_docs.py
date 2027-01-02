"""Adopter checklist in docs/a38.md — no Agent runtime import."""

import re
from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.no_pg


def _a38_md() -> str:
    return (Path(__file__).resolve().parents[1] / "docs" / "a38.md").read_text(
        encoding="utf-8"
    )


def test_adopter_guide_is_the_checklist_not_a_second_engine() -> None:
    text = _a38_md()
    assert "## Adopting A38 in a repository" in text
    for path in (
        ".github/a38.json",
        ".github/pr-guard.json",
        ".github/workflows/a38-guard.yml",
        "docs/ci-runner-budget.md",
        "docs/ci-workflows.md",
    ):
        assert f"\n- Path: `{path}`\n" in text
    assert "examples/a38-guard.yml" in text
    assert "USES_REF_PIN_ME" in text
    assert "agent a38 policy --file .github/a38.json" in text
    assert "No special review text is required." in text
    assert "A38-POLICY-APPROVAL:v1" not in text
    lowered = text.lower()
    assert "yaml interpreter" in lowered or "step runner" in lowered
    assert "do not point `steps` at a helper that re-parses the workflow yaml" in lowered
    assert "copying this document" in lowered
    guard_md = (Path(__file__).resolve().parents[1] / "docs" / "a38-guard.md").read_text(
        encoding="utf-8"
    )
    assert "a38.md#adopting-a38-in-a-repository" in guard_md
    assert "A38-POLICY-APPROVAL:v1" not in guard_md
    assert "if the default branch is `main`, list `main` in `a38.enforce`" in lowered
    assert "`A38_ATTRIBUTION_PATTERNS`" in text
    assert "a38-guard.md#attribution-patterns" in text


def _quality_rules() -> dict[int, str]:
    """The numbered rules of docs/a38.md, "Pull request quality rules", by their number."""
    chapter = _a38_md().split("\n## Pull request quality rules\n", 1)[1].split("\n### ", 1)[0]
    parts = re.split(r"^(\d+)\. ", chapter, flags=re.MULTILINE)[1:]
    return {int(number): text for number, text in zip(parts[::2], parts[1::2], strict=True)}


def test_the_quality_rules_are_numbered_one_to_eight() -> None:
    assert list(_quality_rules()) == list(range(1, 9))


def test_the_workflow_table_rule_says_what_the_file_holds() -> None:
    """ADR-3816: one table with the time per branch, a total, two limits and one exemption."""
    rule = _quality_rules()[8]
    assert "is one table and, below it, one line" in rule
    assert "Every workflow file is named exactly once" in rule
    assert "every platform check of `.agent/ci.json`" in rule
    assert "adds, removes or renames a workflow or a platform check, or changes what starts one" in rule
    assert "`Workflow | PR | develop | staging | main`" in rule
    assert "The last row is `Total`" in rule
    assert "**No run takes longer than 3 minutes**" in rule
    assert "**The total of a column is at most 10 minutes.**" in rule
    assert "Only the jobs that carry out a deployment are exempt" in rule
    assert "There is no other exemption, no deviation with a reason and no switch." in rule
    assert "A time is a measurement, never an estimate; a script renews it from recorded runs, never a hand." in rule
    assert "](ci-workflows.md)" in rule


@pytest.mark.parametrize(
    ("number", "name"), [(7, "`docs/ci-runner-budget.md`"), (8, "`docs/ci-workflows.md`")], ids=["budget", "workflows"]
)
def test_a_required_ci_file_is_named_wherever_the_adopter_reads_the_rules(number: int, name: str) -> None:
    """ADR-3413 and ADR-3816: a quality rule asks for the file, the chapter on the checks names it beside the 10
    minutes, and every list of the files an adopter keeps holds it."""
    root = Path(__file__).resolve().parents[1]
    assert (root / name.strip("`")).is_file()
    chapters = {part.split("\n", 1)[0]: part for part in _a38_md().split("\n## ")}
    rule = _quality_rules()[number]
    assert name in rule
    assert "has an open deviation" in rule
    assert "updates the file in the same pull request" in rule
    budget = chapters["Start and budget of the checks"]
    assert "at most 10 runner minutes together" in budget
    assert name in budget
    assert f"rule {number} " in budget
    step = chapters["Adopting A38 in a repository"].split("\n7. ", 1)[1].split("\n8. ", 1)[0]
    assert f"Add {name}" in step
    [owned] = [line for line in _a38_md().splitlines() if line.startswith("An adopting repository owns only")]
    assert name in owned
    guard_md = (root / "docs" / "a38-guard.md").read_text(encoding="utf-8")
    for start in ("Adopters keep only", "The adopting repository's file checklist"):
        [line] = [line for line in guard_md.splitlines() if line.startswith(start)]
        assert name in line
    design = (root / "DESIGN.md").read_text(encoding="utf-8")
    [kept] = [line for line in design.splitlines() if line.strip().startswith("An adopter keeps only")]
    assert name in kept
    skill = (root / "src" / "agent_cli" / "skills" / "pr-review" / "SKILL.md").read_text(encoding="utf-8")
    assert name in skill


def test_guard_docs_describe_attribution_patterns_generically() -> None:
    root = Path(__file__).resolve().parents[1]
    guard_md = (root / "docs" / "a38-guard.md").read_text(encoding="utf-8")
    assert "\n## Attribution patterns\n" in guard_md
    assert "attribution_patterns: ${{ vars.A38_ATTRIBUTION_PATTERNS }}" in guard_md
    for key in ("tool_tokens", "session_headers", "noreply_emails"):
        assert f'"{key}"' in guard_md
    assert (
        "AI attribution patterns are not configured: "
        "set the dfx pr guard input attribution_patterns"
    ) in guard_md
    assert "AI attribution patterns are invalid: <detail>" in guard_md
    example = (root / "examples" / "a38-guard.yml").read_text(encoding="utf-8")
    assert "A38_ATTRIBUTION_PATTERNS" in example


RUN = (
    "github.event_name == 'workflow_dispatch'"
    " || (github.event_name == 'issue_comment' && (contains(github.event.comment.body, '<!-- A38-REVIEW:v1 -->')"
    " || contains(github.event.comment.body, '<!-- DFX-LOCAL-CI:v1 -->'))"
    " && ((github.event.comment.user.type != 'Bot'"
    " && contains(fromJSON('[\"OWNER\",\"MEMBER\",\"COLLABORATOR\",\"CONTRIBUTOR\"]'), "
    "github.event.comment.author_association))"
    " || (github.event.comment.user.type == 'Bot'"
    " && contains(fromJSON('[\"dfx-agent[bot]\"]'), github.event.comment.user.login))))"
    " || (github.event_name == 'workflow_run' && github.event.workflow_run.conclusion != 'cancelled'"
    " && github.event.workflow_run.conclusion != 'skipped'"
    " && ((github.event.workflow_run.event == 'pull_request'"
    " && github.event.workflow_run.conclusion == 'success'"
    " && github.event.workflow_run.head_repository.full_name == github.repository"
    " && (github.event.workflow_run.head_branch == 'develop' || github.event.workflow_run.head_branch == 'staging'))"
    " || github.event.workflow_run.event == 'workflow_dispatch'))"
)
"""The events of one pull request the guard's job runs for (ADR-902, No CI before Review 1): a manual run, an A38 review
or local-report comment of an accepted author or platform App, a completed run of a release pull request or of a
light run dispatched after Review 1."""
SWEEP = "(github.event_name == 'schedule' || (github.event_name == 'workflow_dispatch' && inputs.all_open))"
REPOSITORY_RUN = RUN.replace(
    "((github.event.workflow_run.event == 'pull_request'",
    "(((github.event.workflow_run.event == 'pull_request' || github.event.workflow_run.event == 'push')",
)
"""This repository's guard: the light checks of its release pull requests are the push runs of their heads (ADR-957),
so a successful push run of develop or staging is a release head's run as well; the example keeps `RUN`."""
RUNS = {"examples/a38-guard.yml": RUN, ".github/workflows/a38-guard.yml": REPOSITORY_RUN}


def test_example_guard_runs_its_job_only_for_trusted_review_comments_and_runs_after_review_1() -> None:
    """No CI before Review 1 (ADR-902): a comment starts a guard job only when it carries the review marker and its
    author is OWNER, MEMBER, COLLABORATOR or CONTRIBUTOR or the platform App dfx-agent[bot] - the guard's own marker
    comments and every other comment are set aside."""
    path = Path(__file__).resolve().parents[1] / "examples" / "a38-guard.yml"
    workflow = yaml.safe_load(path.read_text(encoding="utf-8"))
    guard = workflow["jobs"]["guard"]
    assert "concurrency" not in guard
    assert workflow["concurrency"]["cancel-in-progress"] is False
    condition = guard["if"]
    assert "contains(github.event.comment.body, '<!-- A38-REVIEW:v1 -->')" in condition
    assert "github.event.comment.author_association" in condition
    assert "github.event.workflow_run.event == 'push'" not in condition


@pytest.mark.parametrize("relative", ["examples/a38-guard.yml"])
def test_the_guard_keeps_one_group_per_pull_request(relative: str) -> None:
    path = Path(__file__).resolve().parents[1] / relative
    workflow = yaml.safe_load(path.read_text(encoding="utf-8"))
    group = workflow["concurrency"]["group"]
    assert workflow["concurrency"]["cancel-in-progress"] is False
    # every event of one pull request lands in one group, so at most one run waits per pull request: its comments, the
    # completions of its event signal and CI workflows, and a manual run for it (no pull_request_target event exists)
    assert "a38-pr-guard-pr-" in group
    keys = group.split("format('a38-pr-guard-pr-{0}-{1}', github.repository, ", 1)[1]
    assert keys.startswith(
        "github.event.issue.number || github.event.workflow_run.pull_requests[0].number || github.event.inputs.pr"
    )
    assert "head.sha" not in group
    # a fork's completed run names no number: its head repository and branch, stable across its heads, key the group
    assert "head_sha" not in group
    assert (
        "format('{0}:{1}', github.event.workflow_run.head_repository.full_name, github.event.workflow_run.head_branch)"
        in group
    )
    # a run with nothing to do (any other comment, a cancelled or skipped run, a push run other than a release head's)
    # gets a group of its own, so it never replaces a waiting run, and its job is skipped
    run = RUNS[relative]
    assert group.startswith(
        "${{ " + SWEEP + " && format('a38-pr-guard-sweep-{0}', github.repository) || (" + run + ") && "
    )
    assert group.endswith(" || format('a38-pr-guard-idle-{0}', github.run_id) }}")
    assert workflow["jobs"]["guard"]["if"] == "${{ github.event_name == 'schedule' || " + run + " }}"
