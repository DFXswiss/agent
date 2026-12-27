"""U-RUN-github text rules (ADR-382): every rule and every reason of the comment gate on plain text, without GitHub -
the visible part, the team rule and a repository's `Visible summary:` rule, the kinds of text and the refusal."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from agent_cli.a38_review import REVIEW_BEGIN, REVIEW_END
from agent_cli.local_ci import BEGIN_MARK, END_MARK
from agent_runner.github import text_rules
from agent_runner.github.text_rules import TEAM, Rule, kind, message, repo_rule, shape, summary, visible

from .comment_texts import EN_DE_SUMMARY, FIRST_RUN, LONG_NOTE, ONE_SENTENCE, ROUNDS_COMMENT, SECOND_RUN, example

ROOT = Path(__file__).resolve().parents[4]
REPO_RULE = Rule(en=4, de=4, labels=True, source="CONTRIBUTING.md of o/r at develop")
HEAD = "b" * 40
REPORT_MARKS = f"{BEGIN_MARK}\n```json\n{{}}\n```\n{END_MARK}"


def codes(text: str, rule: Rule = TEAM) -> list[str]:
    return [item.code for item in summary(text, rule)]


GENERATED = (
    "EN:\nLocal CI report\nThe A38 report below records the checks, results and durations.\n\n"
    "DE:\nLokaler CI-Bericht\nDer A38-Bericht unten dokumentiert die Prüfungen, Ergebnisse und Laufzeiten.\n\n"
)
"""The visible part `agent a38 run` writes (`agent_cli.a38._write_report`)."""


def report(payload: object, visible_part: str = GENERATED) -> str:
    return (
        f"{visible_part}<details>\n<summary>Details</summary>\n\n"
        f"{BEGIN_MARK}\n```json\n{json.dumps(payload)}\n```\n{END_MARK}\n\n</details>\n"
    )


REPORT_PAYLOAD = {
    "schema": "dfx-local-ci/v1",
    "repo": "o/r",
    "head": HEAD,
    "private": False,
    "recorded_at": "2026-09-02T15:00:00Z",
    "required": ["test"],
    "runs": [
        {
            "id": "test",
            "name": "Test",
            "command": "pytest",
            "result": "pass",
            "exit_code": 0,
            "duration_s": 1.5,
            "timeout_s": 900,
        }
    ],
}


def test_the_rule_of_this_repository_is_read_from_its_contributing_md() -> None:
    text = (ROOT / "CONTRIBUTING.md").read_text("utf-8")
    # the owner's decision of 2026-12-14: the title prefix and the sections are required here (ADR-702 amendment)
    # and every line of the pull request template (ADR-702 second amendment of 2026-12-14)
    lines = (
        (
            "Production impact",
            (
                "Running processes",
                "Customers and partners",
                "Data changes",
                "Deploy concerns",
                "Who has to act after the merge",
            ),
        ),
        ("Depends on", ("Companion PRs", "PRs touching the same files or functions", "Merge order")),
    )
    assert repo_rule(text, "here") == Rule(
        en=4, de=4, labels=True, source="here", title_prefix=True, sections=True, lines=lines, both=True
    )


def test_both_blocks_are_required_only_with_the_line_beside_a_german_limit() -> None:
    """ADR-702, amendment of 2026-12-26: `Required summary:` alone states no rule, and without it `DE:` is optional."""
    limits = "Visible summary: at most 4 sentences of English, {}labeled `EN:` / `DE:` on their own lines.\n"
    german = limits.format("then at most 4 sentences of German, ")
    required = "Required summary: both `EN:` and `DE:`, in every pull request.\n"
    found = [repo_rule(text, "src") for text in (german + required, german, limits.format("") + required, required)]
    assert [None if rule is None else rule.both for rule in found] == [True, False, False, None]


@pytest.mark.parametrize(
    ("line", "found"),
    [
        ("Visible summary: at most two sentences of English, labeled `EN:` / `DE:` on their own lines.", (2, 0)),
        (
            "Visible summary: at most 3 sentences of English, then at most one sentence of German, labeled `EN:` /"
            " `DE:` on their own lines.",
            (3, 1),
        ),
        ("Visible summary: at most eleven sentences of English, labeled `EN:` / `DE:` on their own lines.", None),
        ("Visible summary: at most 0 sentences of English, labeled `EN:` / `DE:` on their own lines.", None),
        ("Visible summary: at most 11 sentences of English, labeled `EN:` / `DE:` on their own lines.", None),
        (
            "Visible summary: at most one sentence of English, then at most many sentences of German, labeled `EN:` /"
            " `DE:` on their own lines.",
            None,
        ),
        ("Keep the summary short.", None),
    ],
)
def test_a_repository_rule_needs_its_exact_line(line: str, found: tuple[int, int] | None) -> None:
    rule = repo_rule(f"# Contributing\n\n{line}\n", "src")
    assert (None if rule is None else (rule.en, rule.de)) == found


def test_the_example_comment_of_several_review_rounds_is_refused() -> None:
    assert len(ROUNDS_COMMENT.splitlines()) == 21
    assert text_rules.reports_review(ROUNDS_COMMENT) == {"first", "second"}
    broken = shape(ROUNDS_COMMENT, a38_review=False)
    assert [item.code for item in broken] == ["review_unmarked"]
    assert broken[0].text.startswith("This text reports review results and the guard says: review markers missing")
    assert "it names both review runs, and the guard says: review runs must be separate comments" in broken[0].text
    # the visible rule would refuse it as well
    assert codes(ROUNDS_COMMENT) == ["summary_too_long"]
    assert codes(ROUNDS_COMMENT, REPO_RULE) == ["summary_labels", "summary_too_long"]
    refusal = message(summary(ROUNDS_COMMENT, TEAM))
    # 16 non-blank lines of 21, each one sentence
    assert refusal.startswith("comment_rules=summary_too_long: 16 English sentences or lines are visible")
    assert "the team rule (one English sentence visible) allows 1" in refusal
    assert "<details><summary>Details</summary> ... </details>" in refusal


def test_one_sentence_needs_no_details_under_every_rule() -> None:
    assert codes(ONE_SENTENCE) == []
    assert codes(ONE_SENTENCE, REPO_RULE) == []
    assert codes("EN:\n" + ONE_SENTENCE) == []
    assert codes("Looks good to me") == []  # a sentence without its full stop is still one


def test_a_pull_request_text_carries_the_labels_of_the_repository_rule_also_for_one_sentence() -> None:
    assert [item.code for item in summary(ONE_SENTENCE, REPO_RULE, pull=True)] == ["summary_labels"]
    assert summary("EN:\n" + ONE_SENTENCE, REPO_RULE, pull=True) == []
    assert summary(ONE_SENTENCE, TEAM, pull=True) == []  # the team rule has no labels


def test_an_en_de_summary_with_details_follows_the_repository_rule() -> None:
    assert codes(EN_DE_SUMMARY, REPO_RULE) == []
    assert codes("EN:\n1. Adds A.\n2. Adds B.\n3. Adds C.", REPO_RULE) == []
    assert codes("**Done.** The retry now waits.") == ["summary_too_long"]
    # the team rule allows one English sentence and no German one
    assert codes(EN_DE_SUMMARY) == ["summary_too_long", "summary_too_long"]


def test_the_a38_examples_are_review_comments_with_their_own_format() -> None:
    for title in (FIRST_RUN, SECOND_RUN):
        text = example(title)
        for flagged in (True, False):
            assert kind(text, a38_review=flagged) == text_rules.REVIEW
            assert shape(text, a38_review=flagged) == []
            assert text_rules.exempt(text, a38_review=flagged)
        assert codes(text) != []  # the visible rule would refuse them: only their kind exempts them


def test_a_flag_makes_any_text_a_review_comment() -> None:
    assert kind(ONE_SENTENCE, a38_review=True) == text_rules.REVIEW
    assert kind(ONE_SENTENCE, a38_review=False) == text_rules.TEXT
    assert not text_rules.exempt(ONE_SENTENCE, a38_review=False)


def shown(text: str) -> list[str]:
    """The non-blank visible lines of `text`."""
    lines = visible(text)
    assert lines is not None
    return [line.strip() for line in lines.splitlines() if line.strip()]


def test_hidden_parts_are_not_visible() -> None:
    assert shown("A.\n<details>\nB.\n<details>\nC.\n</details>\nD.\n</details>\nE.") == ["A.", "E."]
    assert shown("A.<!-- B.\nC. -->") == ["A."]
    assert codes("One.\n<!-- a\nhidden\nnote -->\n<details>\n<summary>More</summary>\n\nTwo.\nThree.\n</details>") == []


def test_what_github_shows_unfolded_is_visible() -> None:
    # an open details block is shown expanded, also inside another open one; a closed one inside it stays hidden
    assert shown("A.\n<DETAILS open>\nB.\n</Details>") == ["A.", "B."]
    assert shown("A.\n<details class='x' open=''>\nB.\n<details>\nC.\n</details>\n</details>") == ["A.", "B."]
    assert shown("A.\n<details>\n<details open>\nB.\n</details>\n</details>") == ["A."]
    assert codes("Done.\n<details open>\nTwo.\nThree.\n</details>") == ["summary_too_long"]
    # a summary is always shown: a short label is no sentence, but sentences or a long text in it count
    assert shown("A.\n<details><summary>Details</summary>\nB.\n</details>") == ["A."]
    assert shown("A.\n<details><summary>Log. More.</summary>\nB.\n</details>") == ["A.", "Log. More."]
    assert codes("Done.\n<details><summary>S1. S2. S3.</summary>\nB.\n</details>") == ["summary_too_long"]
    assert codes("Done.\n<details><summary>" + "word " * 13 + "</summary>\n</details>") == ["summary_too_long"]
    assert codes("Done.\n<details><summary>" + "w" * 60 + "</summary>\n</details>") == []
    assert codes("Done.\n<details open><summary>Label</summary>\nMore.\n</details>") == ["summary_too_long"]
    assert shown("Done.\n<details open><summary>Label</summary>\nMore.\n</details>") == ["Done.", "More."]
    # only the summary of a shown block is shown, and a stray </summary> shows nothing
    assert shown("Done.\n<details>\n</summary>\nHidden.\n</details>") == ["Done."]
    assert shown("A.\n<details>\n<details><summary>Inner. Text.</summary>\n</details>\n</details>") == ["A."]
    # <br> and <p> break the line, and a sentence also ends before a tag
    assert shown("A.<br>B.<BR/>C.<p>D.</p>") == ["A.", "B.", "C.", "D."]
    assert codes("First.<br>Second.<br>Third.") == ["summary_too_long"]
    assert text_rules.sentences(["<b>One.</b><i>Two.</i>"]) == 2
    assert text_rules.sentences(["<b>Done.</b>"]) == 1


@pytest.mark.parametrize(
    ("text", "lines"),
    [
        ("Done.<details open>Two.</details>", ["Done.", "Two."]),
        ("One.<details>x</details>Two.", ["One.", "Two."]),
        ("Done.<details open><summary>Label</summary>More.</details>", ["Done.", "More."]),
        ("Done.<details><summary>Log. More.</summary>x</details>", ["Done.", "Log. More."]),
    ],
)
def test_a_details_or_summary_tag_ends_the_line_before_it(text: str, lines: list[str]) -> None:
    assert shown(text) == lines
    assert codes(text) == ["summary_too_long"]


@pytest.mark.parametrize(
    ("text", "lines"),
    [
        ("A.\n<details><summary>\nB. C.\n</details>", ["A.", "B. C."]),
        ("A.\n<details open><summary>\nB. C.\n</details>", ["A.", "B. C."]),
        ("A.\n<details><summary>B. C.\n<details>\nD.\n</details>\n</details>", ["A.", "B. C."]),
    ],
)
def test_an_unclosed_summary_ends_at_the_next_details_tag(text: str, lines: list[str]) -> None:
    assert shown(text) == lines
    assert codes(text) == ["summary_too_long"]


@pytest.mark.parametrize(
    "text",
    [
        "Summary.\n\\<details>\nA long visible log.\n\\</details>",
        "Summary.\n\\<!-- A long visible log. -->",
        "Summary.\n\\<details open>\nA long visible log.\n\\</details>",
    ],
)
def test_an_escaped_tag_is_text(text: str) -> None:
    assert any("A long visible log." in line for line in shown(text))
    assert codes(text) == ["summary_too_long"]


@pytest.mark.parametrize("text", ["One.\n<!-->\nTwo. Three.\n-->", "One.\n<!--->\nTwo. Three.\n-->"])
def test_an_empty_html_comment_hides_nothing(text: str) -> None:
    assert "Two. Three." in shown(text)
    assert codes(text) == ["summary_too_long"]


@pytest.mark.parametrize("text", ["One.\n<details>\nTwo.", "</details>\nOne.", "<details>\n</details>\n</details>"])
def test_an_unpaired_details_tag_is_refused(text: str) -> None:
    assert codes(text) == ["details_unclosed"]
    assert codes(text, REPO_RULE) == ["details_unclosed"]


@pytest.mark.parametrize(
    ("text", "rule"),
    [
        ("<details>\n<summary>All</summary>\nEverything.\n</details>", TEAM),
        ("  \n<!-- only a note -->\n", TEAM),
        ("EN:\n\nDE:\nNur Deutsch.", REPO_RULE),
        ("EN:\nOne.\n\nDE:", REPO_RULE),
    ],
)
def test_a_text_without_a_visible_summary_is_refused(text: str, rule: Rule) -> None:
    assert codes(text, rule) == ["summary_missing"]


@pytest.mark.parametrize(
    "text",
    [
        "EN: One sentence.",
        "EN: One.\nTwo.",
        "Intro.\nEN:\nOne.",
        "DE:\nEin Satz.",
        "EN:\nOne.\nEN:\nTwo.",
        "EN:\nOne.\nDE:\nEins.\nDE:\nZwei.",
        "EN:\nOne.\nDE: Eins.",
    ],
)
def test_misplaced_labels_are_refused(text: str) -> None:
    assert codes(text, REPO_RULE) == ["summary_labels"]


def test_a_repository_rule_needs_labels_for_more_than_one_sentence() -> None:
    assert codes("One. Two.", REPO_RULE) == ["summary_labels"]
    assert codes("One.\nTwo.\nThree.\nFour.\nFive.", REPO_RULE) == ["summary_labels", "summary_too_long"]
    # the team rule needs no label, only one sentence
    assert codes("One. Two.") == ["summary_too_long"]


@pytest.mark.parametrize(
    ("text", "counted"),
    [
        ("EN:\nOne. Two. Three. Four. Five.", [("English", 5)]),
        ("EN:\nOne.\n\nDE:\nEins. Zwei. Drei. Vier. Fünf.", [("German", 5)]),
        ("EN:\n# Heading\n- one\n- two\n- three\n- four", [("English", 5)]),
    ],
)
def test_too_many_visible_sentences_are_refused(text: str, counted: list[tuple[str, int]]) -> None:
    broken = summary(text, REPO_RULE)
    assert [item.code for item in broken] == ["summary_too_long"] * len(counted)
    for item, (language, count) in zip(broken, counted, strict=True):
        assert item.text.startswith(f"{count} {language} sentences or lines are visible")


@pytest.mark.parametrize(
    ("line", "count"),
    [
        ("One sentence.", 1),
        ("One. Two! Three?", 3),
        ("Version 1.2 of test.run is out.", 1),
        ("Wait... what?!", 2),
        ("No full stop", 1),
        ("Fixed the retry path, e.g. for timeouts.", 1),
        ("One path, i.e. the slow one, etc. and more.", 1),
        ("Model A vs. model B: no change.", 1),
        ("See no. 5 and Nr. 7 of the list.", 1),
        ("Behoben, z.B. die Wiederholung, bzw. der Abbruch, usw. und mehr.", 1),
        ("No. The other one.", 2),
        ("**Done.** The retry now waits 5 s.", 2),
        ("_Fixed._ Next.", 2),
        ('"Done." Next.', 2),
        ("(see below.) Next.", 2),
        ("1. Adds the gate.", 1),
        ("2) Fixes the count. Adds a test.", 2),
    ],
)
def test_sentences_end_at_a_mark_before_a_space(line: str, count: int) -> None:
    assert text_rules.sentences([line]) == count


def test_report_and_review_in_one_comment_are_refused_with_the_guard_reason() -> None:
    text = report(REPORT_PAYLOAD) + example(FIRST_RUN)
    for flagged in (True, False):
        broken = shape(text, a38_review=flagged)
        assert [item.code for item in broken] == ["review_mixed"]
        assert "local CI report and review record must be separate comments" in broken[0].text


@pytest.mark.parametrize(
    "text",
    [
        "EN:\nFirst review with Model A\nReady after 2 review passes.\nThe check works.",
        "EN:\nSecond review with Model B\nNo defects.",
        "DE:\nZweiter Review mit Model B\nKeine Mängel.",
        "Erster Review\nBereit nach 1 Review-Durchläufen.",
        "EN:\nFirst review with Model A 5.5\nNo defects.\n\nDE:\nErster Review mit Model A 5.5\nKeine Mängel.",
        "EN:\nSecond review with Model B 6\nNo defects.",
        "Erster Review mit Model A 4.7",
        "Lane `logic-a`:\nResult: pass",
        "Lane conformity-a: pass",
        "### First review with Model A",
        "**Second review with Model B 6**\nNo defects.",
        "**Lane `conformity-b`:**",
        # KONZEPT E-80: a line that starts with a review record's title, whatever follows it on the line
        "First review with Review session 01a26682 on head 2e9d149e: no defects (one defect on 355b50d4 fixed).",
        "Second review with the new prompt is running.",
        "Erster Review mit dem neuen Prompt läuft.",
        "Done.\n<details>\n<summary>First review with Model A on head abc</summary>\n\nNotes.\n</details>",
        "Done.\n<details>\n\nZweiter Review: keine Mängel\n</details>",
        "Zweiter Review mit Review session 01a2 auf Head abc: keine Mängel.",
    ],
)
def test_a_review_without_its_machine_block_is_refused_with_the_guard_reason(text: str) -> None:
    broken = shape(text, a38_review=False)
    assert [item.code for item in broken] == ["review_unmarked"]
    assert "review markers missing or duplicated" in broken[0].text


@pytest.mark.parametrize(
    ("text", "runs"),
    [
        ("Review 1 found no defects.", {"first"}),
        ("Second review: 2 findings.", {"second"}),
        ("Der zweite Review: keine Mängel.", {"second"}),
        ("First review approved.", {"first"}),
        ("Review run 2 passed.", {"second"}),
        ("All done.\n<details>\n\n- Review 1: no defects\n\n</details>", {"first"}),
        ("Review 1 and Review 2 found no defects.", {"first", "second"}),
        ("Review 1: no defects.\nReview 2: defects = 0", {"first", "second"}),
        ("- Review 2 (Model B): no defects after the rebase.", {"second"}),
        ("Review 1 (Model A) found 3 findings.", {"first"}),
        ("Review 2: no defects; fixed a typo in the docs.", {"second"}),
        ("Review 1 (Model A): 2 findings, fixed in the next commit.", {"first"}),
        ("After the fix, Review 1 and Review 2 found no defects.", {"first", "second"}),
        ("Review 1 " + chr(0x2014) + " no defects", {"first"}),
        ("Review 2 " + chr(0x2013) + " passed", {"second"}),
        ("Review 1 " + chr(0x2192) + " approved", {"first"}),
        ("Review #1: no defects", {"first"}),
        ("Review no. 2: 1 finding", {"second"}),
        ("Review 1 result: no defects", {"first"}),
        ("Review 2 (Model B) verdict - approved", {"second"}),
        ("**Review 1:** no defects", {"first"}),
        ("- **Review 2 (Model B)**: no defects", {"second"}),
        ("Review 1: **no defects**", {"first"}),
        ("## Review 2: approved", {"second"}),
        ("Review 1 and 2 found no defects.", {"first", "second"}),
        ("Reviews 1 and 2: no defects", {"first", "second"}),
        ("Review 1/2: no defects", {"first", "second"}),
        ("Review #1 & 2 approved", {"first", "second"}),
        ("Review 1 (Model A) + 2 (Model B): no defects", {"first", "second"}),
        ("Done.\n<details>\n\nReviews 1, 2: keine Mängel\n\n</details>", {"first", "second"}),
        ("Review 2 (Model 1, 4 runs): no defects", {"second"}),
        ("Review 1 (Model A, 2 runs): no defects", {"first"}),
    ],
)
def test_review_results_without_the_marker_are_refused_with_the_guard_reasons(text: str, runs: set[str]) -> None:
    assert text_rules.reports_review(text) == runs
    broken = shape(text, a38_review=False)
    assert [item.code for item in broken] == ["review_unmarked"]
    assert broken[0].text.startswith("This text reports review results and the guard says:")
    assert ("review runs must be separate comments" in broken[0].text) == (len(runs) > 1)


@pytest.mark.parametrize(
    "text",
    [
        "The second review with the new prompt is running.",
        "The first review of the draft is next.\n<details>\nReview notes.\n</details>",
        "First review of the draft is next.\n<details>\nReview notes.\n</details>",
        # KONZEPT E-80: words that only start like a title are no title
        "First review the migration, then deploy.",
        "Second review round fixes",
        "Erster Review-Fund behoben",
        "Zweiter Reviewer gesucht.",
        "First review, then merge.",
        "First review: check the migration first.",
        "Second review (optional) after the fix.",
        "A first reviewer is needed.",
        "Firstly, review the plan.",
        "The note `First review with Model A` is an example.",
        "Ready after the review.",
        "Fixed the 2 findings of the first review.",
        "Tests passed; the second review starts next.",
        "Ready for the second review now that CI passed.",
        "After the first review all tests passed.",
        "Requested the second review after the plan was approved.",
        "The note `Review 1: no defects` is an example.",
        "Please move the log into a `<details>` block.",
        "Review 1, 2 more commits to go.",
    ],
)
def test_a_progress_note_that_mentions_review_is_judged_as_text(text: str) -> None:
    assert kind(text, a38_review=False) == text_rules.TEXT
    assert shape(text, a38_review=False) == []
    assert codes(text) == []


def test_code_is_text_not_markup() -> None:
    assert visible("Use `<details>` here.") == "Use code here."
    fenced = "One.\n```html\n<details>\n<summary>x</summary>\n```\n~~~\n</details>\n~~~"
    assert visible(fenced) == "One.\n" + "\n".join(["code"] * 7)
    assert codes("One.\n```\n<details>\n```") == ["summary_too_long"]


@pytest.mark.parametrize(
    "text",
    [
        "EN:\nSummary.\n```\n<details>\nlog\n</details>",  # an unclosed fence runs to the end of the text
        "Summary.\n```\n<details>\nlog\n`````\n",  # a longer closing fence closes it
        "Summary.\n~~~\n<details>\n```\nlog\n</details>\n~~~",  # only the same character closes it
        "Summary.\n\n    <details>\n    log\n\n    </details>",  # an indented block after a blank line
    ],
)
def test_code_blocks_are_read_as_github_renders_them(text: str) -> None:
    shown = visible(text)
    assert shown is not None
    assert "<details>" not in shown
    assert "log" not in shown
    assert codes(text) == ["summary_too_long"]


def test_an_indented_line_inside_a_paragraph_is_text() -> None:
    assert text_rules.without_code("Summary.\n    <details>\n</details>") == "Summary.\n    <details>\n</details>"


def test_every_line_of_a_visible_code_block_counts() -> None:
    log = "```\n" + "\n".join(f"line {number}" for number in range(200)) + "\n```"
    assert codes(log) == ["summary_too_long"]
    assert "202 English sentences or lines are visible" in summary(log, TEAM)[0].text
    assert codes("EN:\nThe log follows.\n" + log, REPO_RULE) == ["summary_too_long"]
    # in <details> it is hidden like any other text
    assert codes(f"The log is attached.\n<details>\n\n{log}\n\n</details>") == []


def test_a_local_ci_report_keeps_its_own_format_check() -> None:
    good = report(REPORT_PAYLOAD)
    assert kind(good, a38_review=False) == text_rules.REPORT
    assert shape(good, a38_review=False) == []
    assert text_rules.exempt(good, a38_review=False)
    broken = shape(report({**REPORT_PAYLOAD, "schema": "dfx-local-ci/v9"}), a38_review=False)
    assert [item.code for item in broken] == ["local_ci_report_invalid"]
    assert broken[0].text.startswith("The local CI report does not parse (schema must be dfx-local-ci/v1 or")
    half = shape(f"Report follows.\n{END_MARK}", a38_review=False)
    assert [item.code for item in half] == ["local_ci_report_invalid"]


def test_a_local_ci_report_carries_no_review_results_and_keeps_its_visible_shape() -> None:
    # the guard reads only the report's block: what is around it is judged here
    rounds = shape(report(REPORT_PAYLOAD, ROUNDS_COMMENT + "\n" + GENERATED), a38_review=False)
    assert [item.code for item in rounds] == ["review_unmarked"]
    assert "review runs must be separate comments" in rounds[0].text
    extra = GENERATED.replace("durations.\n", "durations.\nAnd more.\n")
    longer = shape(report(REPORT_PAYLOAD, extra), a38_review=False)
    assert [item.code for item in longer] == ["summary_too_long"]
    assert "3 English sentences or lines are visible" in longer[0].text
    assert "the local CI report as `agent a38 run` writes it" in longer[0].text
    note = shape(report(REPORT_PAYLOAD, LONG_NOTE), a38_review=False)
    assert [item.code for item in note] == ["summary_labels", "summary_too_long"]


def test_each_refusal_names_where_its_rule_is_written_and_the_right_fix() -> None:
    (no_german,) = summary("EN:\nOne.\nDE:", REPO_RULE)
    assert no_german.code == "summary_missing"
    assert no_german.text.startswith("The DE: label has no text under it (CONTRIBUTING.md of o/r at develop)")
    (labels,) = summary(ONE_SENTENCE, REPO_RULE, pull=True)
    assert labels.text.startswith("The labels are wrong for CONTRIBUTING.md of o/r at develop:")
    (missing_en,) = summary("EN:\n\nDE:\nNur Deutsch.", REPO_RULE)
    assert "CONTRIBUTING.md of o/r at develop asks for a summary; start an EN: line and under it" in missing_en.text
    (missing,) = summary("<details>\nAll.\n</details>", TEAM)
    assert "the team rule (one English sentence visible) asks for a summary; start it with a" in missing.text
    assert "ADR-382" in text_rules.UNCLOSED.text
    assert "ADR-382" in text_rules.MISSING.text


def test_emphasis_and_headings_are_read_as_a_person_sees_them() -> None:
    assert text_rules.plain("### **First review** with _Model_ A") == "First review with _Model_ A"
    assert text_rules.plain("__Review 1:__ no defects") == "Review 1: no defects"
    assert text_rules.plain("snake_case_name stays") == "snake_case_name stays"


def test_the_refusal_names_every_code_once_in_order_in_printable_ascii() -> None:
    broken = summary("EN:\nÉin. Zwei.\n\nDE:\nEins.", TEAM)
    text = message([*broken, text_rules.UNCLOSED])
    assert text.startswith("comment_rules=details_unclosed,summary_too_long: 2 English")
    assert text.isascii()
    assert text.isprintable()
    long = message([text_rules.Broken("summary_missing", "x" * 2000)])
    assert len(long) == text_rules.MESSAGE_LIMIT
    assert long.endswith("...")
    assert set(text_rules.CODES) == {
        "details_unclosed",
        "summary_missing",
        "summary_too_long",
        "summary_labels",
        "section_unknown",
        "section_repeated",
        "section_too_long",
        "section_missing",
        "section_line_missing",
        "section_line_repeated",
        "section_line_empty",
        "section_line_none_reason",
        "docs_only_impact",
        "title_prefix",
        "review_mixed",
        "review_unmarked",
        "local_ci_report_invalid",
    }


def test_the_text_an_operation_leaves_is_judged() -> None:
    written = text_rules.written
    assert written("github.comment", {"body": "Text."}) == "Text."
    assert written("github.update_pull_request", {"body": ""}) == ""  # clears the text
    assert written("github.update_pull_request", {"title": "T"}) is None  # leaves the text as it is
    assert written("github.create_pull_request", {"title": "T"}) == ""  # a new pull request without a text
    assert codes("  \n") == ["summary_missing"]


@pytest.mark.parametrize(
    "text",
    [
        "EN:\nReview 1 and Review 2 found no defects.",
        "EN:\nThe gate is done.\n<details>\nReview 2: no defects.\n</details>",
        "EN:\nThe gate is done.\n\n" + "<!-- A38-REVIEW:v1 -->\n```json\n{}\n```\n<!-- /A38-REVIEW:v1 -->",
        # KONZEPT E-80: a review record's title, also as a pull request title
        "EN:\nThe gate is done.\n<details>\n\nFirst review with Review session 01a2 on head abc: none.\n</details>",
        "Zweiter Review mit Model B",
    ],
)
def test_a_pull_request_text_carries_no_review(text: str) -> None:
    broken = text_rules.pull_shape(text)
    assert [item.code for item in broken] == ["review_unmarked"]
    assert "post each review run as its own comment" in broken[0].text


@pytest.mark.parametrize(
    "text",
    [
        "EN:\nThe gate is done.\n\n" + REPORT_MARKS,
        "EN:\nThe gate is done.\n<details>\n\n<!-- /DFX-LOCAL-CI:v1 -->\n</details>",
    ],
)
def test_a_pull_request_text_carries_no_local_ci_report(text: str) -> None:
    # KONZEPT E-80: the guard reads the report only from a comment of the author
    broken = text_rules.pull_shape(text)
    assert [item.code for item in broken] == ["local_ci_report_invalid"]
    assert "A pull request text is no local CI report" in broken[0].text
    assert text_rules.pull_shape("EN:\nThe report block starts with `<!-- DFX-LOCAL-CI:v1 -->`.") == []


def test_a_pull_request_text_may_mention_reviews() -> None:
    assert text_rules.pull_shape(EN_DE_SUMMARY) == []
    assert text_rules.pull_shape("EN:\nThe second review is next.\nThe note `Review 1: no defects` is quoted.") == []
    # markers, titles and results inside code are quoted, not used
    assert text_rules.pull_shape("EN:\nThe parser reads the `A38-REVIEW:v1` block.") == []
    quoted = "EN:\nA review starts with its title.\n<details>\n\n```\nFirst review with Model A\n```\n\n</details>"
    assert text_rules.pull_shape(quoted) == []
    # in a comment a marker counts also inside code, as the guard reads it (KONZEPT E-80): no record passes as text
    assert kind("The `A38-REVIEW:v1` marker is quoted.", a38_review=False) == text_rules.REVIEW
    both = shape("`<!-- DFX-LOCAL-CI:v1 -->` and `<!-- A38-REVIEW:v1 -->` are quoted.", a38_review=False)
    assert [item.code for item in both] == ["review_mixed"]


def test_the_review_markers_are_the_guards() -> None:
    assert REVIEW_BEGIN in example(FIRST_RUN)
    assert REVIEW_END in example(SECOND_RUN)


# ADR-702: the visible sections `Production impact` and `Depends on` of a pull request text

SUMMARY = "EN:\nThe gate allows two sections.\n\nDE:\nDas Gate erlaubt zwei Abschnitte.\n\n"
IMPACT = (
    "## Production impact\n\n- Running processes: none, the gate only reads text.\n- Customers and partners: none.\n"
    "- Data changes: none.\n- Deploy concerns: the runner restarts.\n- Who has to act after the merge: nobody.\n\n"
)
DEPENDS = (
    "## Depends on / conflicts with\n\n- Companion PRs: example-org/example-repo#155.\n"
    "- PRs touching the same files or functions: none.\n- Merge order: any.\n\n"
)
DETAILS = "<details>\n<summary>Details</summary>\n\nThe full explanation. It has sentences. Many.\n\n</details>\n"


def pulled(text: str, rule: Rule = REPO_RULE) -> list[str]:
    return [item.code for item in summary(text, rule, pull=True)]


def bullets(count: int) -> str:
    return "".join(f"- Item {number}.\n" for number in range(count))


def test_a_pull_request_text_may_show_both_sections_after_its_summary_in_either_order() -> None:
    assert pulled(SUMMARY + IMPACT + DEPENDS + DETAILS) == []
    assert pulled(SUMMARY + DEPENDS + IMPACT + DETAILS) == []
    assert pulled("The gate allows two sections.\n\n" + IMPACT + DEPENDS + DETAILS, TEAM) == []
    # the headings as people write them: any heading level, emphasis, a colon, the short name, the text on the line
    assert pulled(SUMMARY + "**Production impact**\n- None.\n### depends on\n- None.\n") == []
    assert pulled(SUMMARY + "Production impact: none - docs only\n\nDepends on:\n- Nothing.\n" + DETAILS) == []
    # a closing `#` sequence and single-underscore emphasis are not shown either
    assert pulled("One.\n## Depends on ##\n- A.\n\n_Production impact_\n- B.\n", TEAM) == []
    (closing,) = summary("One.\n## Depends on\n- A.\n## Notes ##\n", TEAM, pull=True)
    assert closing.text.startswith("The heading Notes is visible after a section")
    # a `#` that ends a line that is no heading is text
    assert pulled("One.\nDepends on #\n- A.\n", TEAM) == ["summary_too_long"]
    # a list item never starts a section, whatever its bullet
    for bullet in ("-", "*", "+", "1."):
        assert pulled(f"One.\n{bullet} Production impact: none.\n", TEAM) == ["summary_too_long"], bullet
    assert pulled(SUMMARY + "## Depends on\n* Production impact: none.\n") == []
    # a line that continues a list item or a block quote is its text, not a section: the bound still holds
    wrapped = "One.\n## Production impact\n" + bullets(5) + "- Merge order: the deploy\n  depends on: #12.\n"
    assert pulled(wrapped, TEAM) == ["section_too_long"]
    assert pulled("One.\n## Production impact\n" + bullets(5) + "> A quote\nDepends on: #12.\n", TEAM) == [
        "section_too_long"
    ]
    # a `#` heading ends a list item and may start the next section
    assert pulled("One.\n## Production impact\n- A.\n## Depends on\n- B.\n", TEAM) == []
    # a line indented by four spaces or a tab below a paragraph line continues it: no section, no heading
    assert pulled("One.\n    ## Depends on\n- A.\n", TEAM) == ["summary_too_long"]
    assert pulled("One.\n## Depends on\nText.\n    ## Notes\n", TEAM) == []
    assert pulled("One.\n## Depends on\nText.\n\t## Notes\n", TEAM) == []
    # a comment has no sections: the same text is summary text there, as before
    assert codes(SUMMARY + IMPACT + DEPENDS + DETAILS, REPO_RULE) == ["summary_too_long"]
    assert codes("One.\n## Depends on\n- A.\n") == ["summary_too_long"]


def test_a_pull_request_text_may_leave_out_either_section() -> None:
    assert pulled(SUMMARY + IMPACT + DETAILS) == []
    assert pulled(SUMMARY + DEPENDS + DETAILS) == []
    assert pulled(SUMMARY + DETAILS) == []
    assert pulled("EN:\nOne.\nTwo.\nThree.\nFour.\nFive.\n" + IMPACT) == ["summary_too_long"]  # the summary rule stays


def test_every_other_visible_section_is_still_refused() -> None:
    (unknown,) = summary(SUMMARY + IMPACT + "## Notes\nA note.\n" + DETAILS, REPO_RULE, pull=True)
    assert unknown.code == "section_unknown"
    assert unknown.text.startswith("The heading Notes is visible after a section, but after the summary a pull")
    assert "only the sections Production impact and Depends on (ADR-702)" in unknown.text
    # before the first section a heading is summary text and counts as before
    assert pulled("EN:\n## Notes\nOne.\nTwo.\nThree.\n" + IMPACT) == []
    assert pulled("EN:\n## Notes\nOne.\nTwo.\nThree.\nFour.\n" + IMPACT) == ["summary_too_long"]
    # each section once; `Depends on / conflicts with` is the same section as `Depends on`
    assert pulled(SUMMARY + IMPACT + DEPENDS + "Production impact: none.\n") == ["section_repeated"]
    twice = SUMMARY + "## Depends on\n- A.\n## Depends on / conflicts with\n- B.\n"
    (repeated,) = summary(twice, REPO_RULE, pull=True)
    assert repeated.text.startswith("The section Depends on is visible more than once")
    # the labels belong to the summary before the sections, each refusal is named once
    assert pulled("EN:\nOne.\n## Depends on\n- A.\nDE:\nEins.\nDE:\nZwei.\n") == ["summary_labels"]
    (label,) = summary("EN:\nOne.\n## Depends on\n- A.\nDE:\nEins.\n", REPO_RULE, pull=True)
    assert label.text.startswith("An EN: or DE: label is visible after a section")
    assert label.text.endswith("move the label and its text above the first section.")
    # an unclosed <details> names the sections only for a pull request text
    (unclosed,) = summary("One.\n<details>\n", TEAM, pull=True)
    assert unclosed == text_rules.PULL_UNCLOSED
    assert "sections (ADR-702)" in unclosed.text
    assert "section" not in text_rules.UNCLOSED.text
    # a section is no summary, and the summary comes first
    (none,) = summary(IMPACT + DETAILS, TEAM, pull=True)
    assert none.code == "summary_missing"
    assert none.text.startswith("Nothing outside <details> summarises the text")
    (late,) = summary(IMPACT + DETAILS + "The summary.\n", TEAM, pull=True)
    assert late.code == "summary_missing"
    assert late.text.startswith("A section comes before the summary, but the team rule (one English sentence visible)")
    assert late.text.endswith("move the summary above the sections.")
    # a section ends where a closed <details> starts: visible text after it is summary text, as before
    assert pulled("One.\n" + IMPACT + DETAILS, TEAM) == []
    assert pulled("One.\n" + IMPACT + DETAILS + "Two.\n", TEAM) == ["summary_too_long"]
    assert pulled("One.\n" + IMPACT + DETAILS + "## Notes\n", TEAM) == ["section_unknown"]


def test_every_kind_of_heading_after_a_section_is_refused() -> None:
    one = "One.\n## Depends on\n- A.\n"
    # setext: an underline directly below a paragraph line makes it a heading
    assert pulled(one + "\nNotes\n-----\nN.\n", TEAM) == ["section_unknown"]
    assert pulled("One.\n## Depends on\nnothing.\n---\n", TEAM) == ["section_unknown"]
    (setext,) = summary(one + "\nTesting\n=====\n", TEAM, pull=True)
    assert setext.text.startswith("The line of - or = under Testing makes it a heading after a section")
    assert setext.text.endswith("put a blank line above the line of - or = or remove it.")
    # a list item or block quote that is empty or holds a heading or a rule is no paragraph to continue
    for opener in ("> ## Q", ">", "> ---", "- ## Q", "- * * *", "*"):
        assert pulled(f"{one}{opener}\nNotes\n===\n", TEAM) == ["section_unknown"], opener
        # but the line directly below such an item or quote is a thematic break or text, as before
        assert pulled(f"{one}{opener}\n---\n", TEAM) == [], opener
    # an indented paragraph after a blank line still belongs to such a list item, but not to such a quote
    for underline in ("---", "==="):
        assert pulled(f"{one}- ## Q\n\n  more\n{underline}\n", TEAM) == [], underline
        assert pulled(f"{one}> ## Q\n\n  more\n{underline}\n", TEAM) == ["section_unknown"], underline
    # an item or quote of inline code only, or of a line of `=`, is a paragraph the next lines continue
    for opener in ("- `src/x.py`", "> `x`", "> ==="):
        assert pulled(f"{one}{opener}\n---\n", TEAM) == [], opener
        assert pulled(f"{one}{opener}\nNotes\n===\n", TEAM) == [], opener
    # the empty quote line ends the quote, so the next line starts a section (else the summary has five lines)
    assert pulled("EN:\nOne.\nTwo.\n> q\n>\nDepends on: #1.\n") == []
    # only `1.` may start a list below a paragraph line: `10.` continues the paragraph, which `===` makes a heading
    assert pulled(one + "\nText here.\n10. z\n===\n", TEAM) == ["section_unknown"]
    assert pulled(one + "\nText here.\n1. z\n===\n", TEAM) == []
    assert pulled(one + "1. A.\n2. B.\n===\n", TEAM) == []  # a sibling item, not a paragraph line
    # HTML: <h1> to <h6>, named without its tags
    (html,) = summary(one + "<h2>Testing</h2>\n", TEAM, pull=True)
    assert html.text.startswith("The heading Testing is visible after a section")
    (split,) = summary(one + "<h2>\nTesting\n</h2>\n", TEAM, pull=True)
    assert split.text.startswith("The heading <hN> is visible after a section")
    # as the first section a split heading starts at its name line: `<h2>` is summary, `</h2>` section text
    assert pulled("EN:\nOne.\n<h2>\nProduction impact\n</h2>\n- A.\n") == []
    assert pulled("EN:\nOne.\n<h2>\nProduction impact\n</h2>\n- A.\n", TEAM) == ["summary_too_long"]
    # below code or a block quote a line of dashes is a thematic break, as GitHub renders it
    assert pulled(one + "```\nx\n```\n---\n", TEAM) == []
    assert pulled(one + "> A quote.\n---\n", TEAM) == []
    # below a blank line, a list item, a heading or another underline a line of dashes is a thematic break: a line
    assert pulled(one + "\n---\n", TEAM) == []
    assert pulled(one + "---\n", TEAM) == []  # below the list item `- A.`
    assert pulled(one + "\nText\n---\n---\n", TEAM) == ["section_unknown"]
    # a paragraph line that continues a list item or a block quote keeps it: a rule below is no heading
    assert pulled(one + "Notes\n-----\n", TEAM) == []  # `Notes` continues the list item `- A.`
    wrapped = "One.\n## Production impact\n- Running processes: none, the gate only\n  reads text.\n---\n"
    assert pulled(wrapped, TEAM) == []
    assert pulled("One.\n## Depends on\n> A quote\ncontinued.\n---\n", TEAM) == []
    # a list item's next paragraph after a blank line keeps the list: a rule below is no heading
    assert pulled(one + "\n  more text\n---\n", TEAM) == []
    assert pulled("One.\n## Depends on\n1. A.\n\n   more\n---\n", TEAM) == []
    assert pulled(one + "\nmore text\n---\n", TEAM) == ["section_unknown"]  # not indented: a paragraph of its own
    # a spaced thematic break is no list item: the paragraph below it may carry a setext heading
    for rule in ("- - -", "* * *", "_ _ _", "***"):
        for underline in ("---", "====="):
            text = f"{one}{rule}\nNotes\n{underline}\n"
            assert pulled(text, TEAM) == ["section_unknown"], text
    assert pulled(one + "- - -\n---\n", TEAM) == []  # a rule below a rule
    # indented by four spaces or a tab a line of dashes continues the paragraph above
    assert pulled("One.\n## Depends on\nText.\n    ---\n", TEAM) == []
    assert pulled("One.\n## Depends on\nText.\n\t---\n", TEAM) == []
    # a section's own paragraph heading may continue over lines; the underline below still belongs to it
    assert pulled("One.\nDepends on:\nnothing.\n---\n" + bullets(5), TEAM) == []
    assert pulled(one + "## Notes\n---\n", TEAM) == ["section_unknown"]
    assert pulled("One.\n## Depends on\n" + bullets(5) + "\n---\n---\n", TEAM) == ["section_too_long"]  # 5 + 2
    # the sections themselves may be written as setext or HTML headings
    assert pulled("One.\nProduction impact\n=================\n- A.\n<h3>Depends on</h3>\n- B.\n", TEAM) == []
    # below a section's own `#` or HTML heading a line of `-` or `=` is a thematic break or text: it counts
    for heading in ("## Depends on", "<h3>Depends on</h3>"):
        for line in ("---", "==="):
            text = f"One.\n{heading}\n{line}\n" + bullets(6)
            assert pulled(text, TEAM) == ["section_too_long"], text
    # below a paragraph line that starts the section it is that heading's underline and counts nothing
    assert pulled("One.\n**Depends on**\n---\n" + bullets(6), TEAM) == []
    # before the first section a heading is summary text, as before
    assert pulled("EN:\nNotes\n---\n" + IMPACT) == []


def test_each_section_shows_at_most_six_sentences_or_lines() -> None:
    assert text_rules.SECTION_LIMIT == 6
    assert pulled(SUMMARY + "## Production impact\n" + bullets(6)) == []
    assert pulled(SUMMARY + "Depends on:\n" + bullets(6)) == []  # a heading line without text counts nothing
    (long,) = summary(SUMMARY + "## Production impact\n" + bullets(7), REPO_RULE, pull=True)
    assert long.code == "section_too_long"
    assert long.text.startswith(
        "The section Production impact shows 7 sentences or lines outside <details>, but a section may show at most 6"
    )
    assert "<details><summary>Details</summary> ... </details>" in long.text
    # counted like the summary: every sentence, also the text on the heading line
    assert pulled(SUMMARY + "## Depends on\n- One. Two. Three.\n- Four. Five. Six. Seven.\n") == ["section_too_long"]
    inline = summary(SUMMARY + "Depends on: One. Two. Three. Four. Five. Six. Seven.\n", REPO_RULE, pull=True)
    assert inline[0].text.startswith("The section Depends on shows 7 sentences")
    both = SUMMARY + "## Production impact\n" + bullets(7) + "## Depends on\n" + bullets(8)
    assert pulled(both) == ["section_too_long", "section_too_long"]
    # the content of a <details open> is visible and counts; its short <summary> label does not
    opened = "One.\n## Depends on\n- A.\n<details open>\n<summary>More</summary>\n\nB.\nC.\nD.\nE.\nF.\n"
    assert pulled(opened + "</details>\n", TEAM) == []
    assert pulled(opened + "G.\n</details>\n", TEAM) == ["section_too_long"]
    # a closed <details> inside the open one hides its content but does not end the section
    nested = opened + "<details>\n<summary>Log</summary>\n\nHidden. Lines.\n</details>\n"
    assert pulled(nested + "</details>\n", TEAM) == []
    assert pulled(nested + "G.\n</details>\n", TEAM) == ["section_too_long"]


def test_visible_marks_where_a_closed_details_starts_when_asked() -> None:
    lines = [line for line in (visible("A.\n<details>\nB.\n</details>\nC.", hidden="|") or "").splitlines() if line]
    assert lines == ["A.", "|", "C."]
    assert "|" not in (visible("A.\n<details open>\nB.\n</details>", hidden="|") or "")
    assert (visible("<details>\n<details>\nx\n</details>\n</details>", hidden="|") or "").count("|") == 1
    assert "|" not in (visible("<details open>\n<details>\nB.\n</details>\nC.\n</details>", hidden="|") or "")
    assert "|" not in (visible("A.\n<details>\nB.\n</details>") or "")
