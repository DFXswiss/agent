"""KONZEPT E-108: `docs/a38.md`, "Rules documents", keeps the rule as the owner ordered it - the exact set of the rules
documents, the frame of `rules/`, the ban on mixed pull requests, and the release of each rules pull request by an admin
of the repository, with no general release - and every document that says who merges, what a review checks or what an
adopter keeps points to it."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
A38 = "docs/a38.md"
CHAPTER = "Rules documents"
SET = {"rules/", "CONTRIBUTING.md", "REVIEW.md", "AGENTS.md"}
"""The rules documents: every file below the one directory, and the three files."""
INDEX = "`rules/README.md`"


def read(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


def flat(text: str) -> str:
    return " ".join(text.split())


def chapter(title: str = CHAPTER) -> str:
    """The text of one chapter of the A38 method, up to the next chapter."""
    [found] = [part for part in read(A38).split("\n## ")[1:] if part.split("\n", 1)[0] == title]
    return found


def part(title: str) -> str:
    """One section of the chapter on one line."""
    [found] = [text for text in chapter().split("\n### ")[1:] if text.split("\n", 1)[0] == title]
    return flat(found)


def concept() -> str:
    """The entry E-108 of the concept on one line."""
    return flat(read("docs/platform/KONZEPT.md").split('<a id="e-108"></a>', 1)[1].split('<a id="', 1)[0])


def test_the_chapter_is_reachable_from_the_list_of_chapters() -> None:
    text = read(A38)
    listed = re.findall(r"^(\d+)\. \[([^\]]+)\]\(#([a-z0-9-]+)\)$", text.split("\n## ", 1)[0], re.MULTILINE)
    assert [int(number) for number, _, _ in listed] == list(range(1, len(listed) + 1))
    assert listed[-1] == ("11", CHAPTER, "rules-documents")
    titles = [found.split("\n", 1)[0] for found in text.split("\n## ")[1:]]
    assert titles[: len(listed)] == [title for _, title, _ in listed]
    [scope] = [line for line in text.splitlines() if line.startswith("A38 says how work is done:")]
    assert "rules documents" in scope


def test_the_set_of_rules_documents_is_exactly_the_ordered_one() -> None:
    files = part("Which files they are")
    [sentence] = re.findall(r"The rules documents of a repository are exactly these: .*?\.(?= No other)", files)
    assert set(re.findall(r"`([^`]+)`", sentence)) == SET
    assert "every file in the top-level directory `rules/`" in sentence
    assert "No other file is one, this document included." in files
    [named] = re.findall(r"The rules documents of a repository are exactly .*?`AGENTS\.md`\.", concept())
    assert set(re.findall(r"`([^`]+)`", named)) == SET


def test_the_frame_of_the_directory() -> None:
    files = part("Which files they are")
    assert "It lies at the top level and not in `docs/`, because it holds no documentation." in files
    assert f"{INDEX} is the index: it names the kinds of unit the repository has and lists every file." in files
    assert "`rules/<kind>/<address>.md` is the file of one unit, one file per unit." in files
    assert "follows the address under which the unit is known from outside, never the place of its code" in files
    assert "names in its head, in the line `Applies to:`, the path patterns of the code it holds for" in files
    assert "The kinds are a repository's own fact, and the frame is the same everywhere." in files
    for example in ("rules/pages/wallet.md", "rules/pages/wallet/send.md", "rules/endpoints/<route>.md"):
        assert f"| `{example}` |" in files
    assert "they move into `rules/` only on a separate order" in files


def test_no_mixed_pull_request() -> None:
    mixed = part("No mixed pull request")
    never = "A pull request never changes rules documents together with files that are no rules documents."
    assert f"**{never}**" in mixed
    assert "It may change several rules documents at once." in mixed
    assert "Adding, renaming and deleting a rules document are changes of it." in mixed
    assert "A change that needs both is two pull requests." in mixed
    assert never in concept()


def test_a_review_reports_a_mixed_pull_request_as_a_merge_blocker() -> None:
    rules = chapter("Pull request quality rules")
    assert "a pull request that changes one together with a file that is no rules document has a defect" in rules
    blocker = "a merge blocker with the harm `rule`, which no deviation lifts"
    assert f"mixes rules documents with files that are no rules documents: {blocker}" in rules
    assert "A missing release is no finding of a review" in rules


def test_every_rules_pull_request_needs_the_release_of_an_admin_of_the_repository() -> None:
    release = part("One release per rules pull request")
    needs = "needs the explicit release of an admin of the repository"
    assert f"**Every pull request that changes a rules document {needs}, for exactly that pull request.**" in release
    assert f"Every pull request that changes a rules document {needs} for exactly that pull request." in concept()
    assert "The release names the exact head." in release
    assert "Every later push ends it, also one that only takes the base branch in" in release
    assert "A release never counts for another pull request, another repository or another head." in release
    assert "It is bound to the base branch too: a pull request moved to another base needs a new one." in release
    assert "A head that comes back after another one needs a new release too." in release
    assert "The admin may give the release through an AI agent" in release
    assert "`agent-platform pr release-rules --repo <owner>/<name> --pr <n> --head <sha>`" in release
    assert "The hub accepts it only from a person with one of the two roles." in release
    assert "an active admin, on agent.dfx.swiss, of the organization the repository belongs to" in release
    assert "an organization that only lists it has no say" in release
    assert "a person whose own GitHub account is an admin of that repository" in release
    assert "`github.release_rules`" in release


def test_the_limits_of_the_enforcement_are_named() -> None:
    release = part("One release per rules pull request")
    assert "A release counts only while the person who gave it is an admin of the repository." in release
    assert "loses the role the release rests on before the merge, the release stops counting." in release
    enforced = part("What enforces it")
    assert "does not take up by itself a pull request that no open task links and that is no merge owner's" in enforced
    assert "There a person asks for the merge after the release, or an admin merges it themselves." in enforced


def test_there_is_no_general_release() -> None:
    release = part("One release per rules pull request")
    assert "**There is no general release.**" in release
    [closed] = re.findall(r"No setting, no grant, .*? covers a rules pull request\.", release)
    for name in ("of a task", "of a repository", "of a base", "of a period"):
        assert name in closed
    [others] = re.findall(r"Neither does the working mode .*?\.", release)
    for name in ("`auto_merge`", "merge grant", "merge order", "merge owner", "merge setting", "auto-merge class"):
        assert name in others
    assert "No setting, grant or release of a task, a repository, a base or a period covers" in concept()


def test_the_release_lifts_the_author_and_the_class_and_no_other_condition() -> None:
    release = part("One release per rules pull request")
    lifts = "lifts `not_admin` and `not_eligible`, as a merge order does, and nothing else"
    assert "without an auto-merge class and without a merge order" in release
    assert f"the release {lifts}: Review 1, Review 2 and the checks hold as for every pull request" in release
    assert f"it {lifts}: both reviews and the checks hold as for every pull request" in concept()
    assert "no review gives it" in release
    assert "It waives neither Review 1 nor Review 2" in chapter("Which reviews Ready and a merge need")
    enforced = part("What enforces it")
    assert "`rules_mixed`" in enforced
    assert "`rules_release`" in enforced
    assert "Neither the rule nor its enforcement has a feature switch, and a missing switch is no defect." in enforced


@pytest.mark.parametrize(
    "title",
    ["Ready and who merges", "Which reviews Ready and a merge need", "Review records", "Pull request quality rules"],
)
def test_every_chapter_on_the_merge_and_the_reviews_points_to_the_rule(title: str) -> None:
    assert "(#rules-documents)" in chapter(title)


@pytest.mark.parametrize("path", ["docs/a38-guard.md", "docs/pull-request-lifecycle.md", "docs/central-operation.md"])
def test_every_document_that_says_who_merges_points_to_the_rule(path: str) -> None:
    assert "(a38.md#rules-documents)" in read(path)


def test_the_adopter_keeps_the_index_of_its_rules() -> None:
    adopting = chapter("Adopting A38 in a repository")
    assert f"\n- Path: {INDEX}\n" in adopting
    step = flat(adopting.split("\n12. ", 1)[1].split("\n\n", 1)[0])
    assert f"Add {INDEX} with the kinds of unit of this repository, in a rules pull request of its own" in step
    assert "Move no existing requirement into `rules/`" in step
    assert "a ruleset or code owners of the repository, with a bypass for its admins" in step
    for path, start in (
        (A38, "An adopting repository owns only"),
        ("docs/a38-guard.md", "Adopters keep only"),
        ("docs/a38-guard.md", "The adopting repository's file checklist"),
        ("DESIGN.md", "An adopter keeps only"),
    ):
        [line] = [line for line in read(path).splitlines() if line.strip().startswith(start)]
        assert INDEX in line, path
