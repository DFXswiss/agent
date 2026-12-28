"""U-RUN-github the required parts of a pull request text (owner decision of 2026-12-14, ADR-702 amendment): the rule
CONTRIBUTING.md states, judged as a whole on plain text (`text_rules.pull_request`), one test per rule part, the
Markdown-only case and the release exemption."""

from __future__ import annotations

from pathlib import Path

import pytest

from agent_runner.github import pull_text, text_rules
from agent_runner.github.text_rules import Rule

ROOT = Path(__file__).resolve().parents[4]
RULE = text_rules.repo_rule((ROOT / "CONTRIBUTING.md").read_text("utf-8"), "CONTRIBUTING.md of o/r at develop")
TITLE = "01a27446 - Hub refuses pull request texts that break the rule"
SUMMARY = "EN:\nThe hub refuses texts that break the rule.\n\nDE:\nDer Hub lehnt solche Texte ab.\n\n"
IMPACT_LINES = (
    "- Running processes: runner and hub refuse such texts from deploy on.\n"
    "- Customers and partners: a session gets the refusal with the fix.\n"
    "- Data changes: none - no table or row changes.\n"
    "- Deploy concerns: none - any order of hub and runners works.\n"
    "- Who has to act after the merge: nobody - no manual step.\n"
)
DEPENDS_LINES = (
    "- Companion PRs: none - this change ships alone.\n"
    "- PRs touching the same files or functions: none - no open change touches them.\n"
    "- Merge order: any.\n"
)
IMPACT = "## Production impact\n\n" + IMPACT_LINES + "\n"
DEPENDS = "## Depends on\n\n" + DEPENDS_LINES + "\n"
DETAILS = "<details>\n<summary>Details</summary>\n\nEverything else. More of it. And more.\n\n</details>\n"
GOOD = SUMMARY + IMPACT + DEPENDS + DETAILS


def codes(
    title: str, body: str, *, markdown_only: bool = False, release: bool = False, rule: Rule | None = None
) -> list[str]:
    found = text_rules.pull_request(
        title, body, rule or RULE or text_rules.TEAM, markdown_only=markdown_only, release=release
    )
    return [item.code for item in found]


def test_this_repository_requires_the_title_prefix_and_the_sections() -> None:
    assert RULE is not None
    assert (RULE.en, RULE.de, RULE.both, RULE.title_prefix, RULE.sections) == (4, 4, True, True, True)
    assert codes(TITLE, GOOD) == []


@pytest.mark.parametrize(
    "title",
    [
        "Hub refuses pull request texts",
        "01A27446 - upper case",
        "01a2744 - seven characters",
        "01a27446 -missing space",
        "01a27446 - ",
        "01a27446: colon",
    ],
)
def test_a_title_without_the_session_prefix_is_refused(title: str) -> None:
    assert codes(title, GOOD) == ["title_prefix"]


def test_the_english_summary_holds_at_most_four_sentences() -> None:
    five = "EN:\nOne. Two. Three. Four. Five.\n\n"
    german = "DE:\nEins.\n\n"
    assert codes(TITLE, five + german + IMPACT + DEPENDS + DETAILS) == ["summary_too_long"]
    four = "EN:\nOne. Two. Three. Four.\n\n"
    assert codes(TITLE, four + german + IMPACT + DEPENDS + DETAILS) == []
    unlabeled = "The hub refuses texts.\n\n"
    assert codes(TITLE, unlabeled + IMPACT + DEPENDS + DETAILS) == ["summary_labels"]


@pytest.mark.parametrize("markdown_only", [False, True])
def test_a_text_without_the_german_block_is_refused_but_holds_no_merge(markdown_only: bool) -> None:
    """ADR-702, amendment of 2026-12-26: the block is required in every text, and its absence alone holds no merge."""
    rest = "Production impact: none - docs only\n" if markdown_only else IMPACT + DEPENDS + DETAILS

    def judged(body: str) -> list[text_rules.Broken]:
        return text_rules.pull_request(TITLE, body, RULE or text_rules.TEAM, markdown_only=markdown_only, release=False)

    (missing,) = judged("EN:\nOne.\n\n" + rest)
    assert (missing.code, missing.holds) == ("summary_missing", False)
    assert "**DE:** <the same in German>" in missing.text
    # so does the English block, also in a text without any label
    for body in ("One.\n\n", "**DE:** Eins.\n\n"):
        (missing,) = judged(body + rest)
        assert (missing.code, missing.holds) == ("summary_labels", False), body
        assert "**EN:** <summary>" in missing.text
    # so do a label without its text and a text without any summary: the block is missing as well
    for body in ("EN:\n\nDE:\nEins.\n\n", "EN:\nOne.\n\nDE:\n\n", ""):
        assert [(item.code, item.holds) for item in judged(body + rest)] == [("summary_missing", False)], body
    # an empty text holds the merge as before, and names the missing block beside it
    assert [item.holds for item in judged("")] == [True, False]
    # a text that reports review results is held for that, and names a missing or empty block beside it
    reports = "EN:\nReview 1: no defects.\n\n"
    for body, named in ((reports, 1), (reports + "DE:\n\n", 1), (reports + "DE:\nEins.\n\n", 0)):
        expected = [("review_unmarked", True), *[("summary_missing", False)] * named]
        assert [(item.code, item.holds) for item in judged(body + rest)] == expected, body
    # so does a text whose labels are misplaced
    for body, named in (
        ("Early.\n\nEN:\nOne.\n\n", 1),
        ("Early.\n\nEN:\nOne.\n\nDE:\n\n", 1),
        ("DE:\n\nEN:\n\n", 2),
        ("Early.\n\nEN:\nOne.\n\nDE:\nEins.\n\n", 0),
    ):
        expected = [("summary_labels", True), *[("summary_missing", False)] * named]
        assert [(item.code, item.holds) for item in judged(body + rest)] == expected, body
    (_, missing) = judged("Review 1: no defects.\n\nEN:\nOne.\n\nDE:\n\n" + rest)
    assert (missing.code, missing.holds) == ("summary_missing", False)


@pytest.mark.parametrize("markdown_only", [False, True])
def test_a_block_without_a_word_is_missing(markdown_only: bool) -> None:
    """ADR-702, amendment of 2026-12-26: a label with nothing a person reads under it is an empty block."""
    rest = "Production impact: none - docs only\n" if markdown_only else IMPACT + DEPENDS + DETAILS

    def judged(body: str) -> list[tuple[str, bool]]:
        rule = RULE or text_rules.TEAM
        found = text_rules.pull_request(TITLE, body, rule, markdown_only=markdown_only, release=False)
        return [(item.code, item.holds) for item in found]

    missing = ("summary_missing", False)
    for empty in ("<span></span>", "---", "&nbsp;", "&#160;", "...", "TODO", "<!-- German -->", "`---`", "`TODO`"):
        assert judged(f"EN:\nOne.\n\nDE:\n{empty}\n\n" + rest) == [missing], empty
        assert judged(f"**EN:** {empty}\n\n**DE:** Eins.\n\n" + rest) == [missing], empty
        assert judged(f"Early.\n\nEN: One.\nDE: {empty}\n\n" + rest) == [("summary_labels", True), missing], empty
    # the marks a line starts with and the address of a link or an image are no words; the text of a link is
    marks = ("- TODO", "* TBD", "1. n/a", "- [ ] TODO", "> TODO", "- 1. > TODO", "-", "- # TODO")
    quotes = (">TODO", ">> TODO", ">- TODO")
    links = ("[](https://example.com)", "- [](https://example.com/a_(b))", "![](a.png)", "[![](a.png)](b)", "[TODO](b)")
    deep = ("[](https://example.com/a(b(c)))", '[](b "A title")', "[](<b c>)", r"[](a\(b)", "[TODO]( b )")
    titled = ('[](<a b> "A title")', r'[](a "say \"Hi\"")', r"[](a(b(c)) 'it\'s')")
    escaped = (r"[](a (one \) two))", r"[](<a \> b>)", r"[\]](b)")
    nested = ("[[]](https://example.com)", '[![](a.png "A title")](b "Another title")')
    bound = ("[](" + "a(" * 32 + ")" * 33, "[](a\u00a0b)")  # as deep as an address may nest; a no-break space
    tagged = ('[<span title="]"></span>](b)', "[<b></b>](<a b>)", "[](<https://example.com>)", r"\\[](b)")
    unopened = ("](<>)", "](<a b>)", '[](<> "A title")', "[](<https://example.com/(>)")
    for empty in (*marks, *quotes, *links, *deep, *titled, *escaped, *nested, *bound, *tagged, *unopened):
        assert judged(f"EN:\nOne.\n\nDE:\n{empty}\n\n" + rest) == [missing], empty
    words = ("- Eins.", "1. Eins", "> Eins", "[Eins](b)", "- [ ] Eins", "<https://example.com>", "3.5 Eins", "#1")
    unlinked = (">Eins", "[](Leere Felder gehen jetzt.)", "[](a(b)", "(Eins)", "[Eins](b(c(d)))", '[[Eins]](b "c d")')
    literal = (r"\[](Wort)", "`[](a(b(c)))`", "```\n[](a(b(c)))\n```", "~~~\n![](Wort)\n~~~", "\n    [](Wort)")
    for german in (*words, *unlinked, *literal, "](<https://example.com>)", "[](" + "a(" * 33 + ")" * 34):
        assert judged(f"EN:\nOne.\n\nDE:\n{german}\n\n" + rest) == [], german
    assert judged("**EN:** One.\n\n**DE: **\n\n" + rest) == [missing]
    # a code block counts with the words in it, not with its fences
    for block in ("```\n```", "~~~text\n\n---\n~~~", "\n    ---"):
        assert judged(f"EN:\nOne.\n\nDE:\n{block}\n\n" + rest) == [missing], block
        above = judged(f"EN:\nOne.\n\nDE:\n{block}\n\n<details>\n")
        assert above[:2] == [("details_unclosed", True), missing], block
    assert judged("EN:\nOne.\n\nDE:\n```\n<Eins>\n```\n\n" + rest) == []
    # words below a closed <details> belong to no block
    assert judged("EN:\nOne.\n\nDE:\n\n<details>\nMore.\n</details>\n\nA footer.\n\n" + rest) == [missing]
    # an unclosed <details> holds the merge, and a missing or empty block above it is named beside it
    unclosed = ("details_unclosed", True)
    for german, named in (("", 1), ("DE:\n\n", 1), ("DE:\n<details>\n", 1), ("DE:\nEins.\n\n", 0)):
        assert judged(f"EN:\nOne.\n\n{german}{rest}\n<details>\n") == [unclosed, *[missing] * named], german
    # the blocks count below a closed <details> and above a </details> without a partner, and words in inline code too
    both = "EN:\nOne.\n\nDE:\n`git push` hilft.\n\n"
    assert judged(both + rest) == []
    assert judged("<details>\nMore.\n</details>\n\n" + both + rest + "\n<details>\n") == [unclosed]
    assert judged(both + "</details>\n\n" + rest) == [unclosed]


@pytest.mark.parametrize(
    "body",
    [
        "",
        "One sentence.",
        "## Summary\n\nOne. Two. Three. Four. Five.\n\n## Test plan\n\nSix.\n",
        "One.\n\n## Production impact\n\nNone.\n\n## Release Checklist\n\n- [ ] Check.\n",
        "EN:\nOne.\n",
        "EN:\nReview 1: no defects.\n\nDE:\nEins.\n",
    ],
)
def test_a_repository_that_requires_only_the_summary_holds_no_merge_for_a_text(body: str) -> None:
    """ADR-702, amendment of 2026-12-26: a text from before the rule is refused as a new one, and no merge waits."""
    contributing = (
        "Visible summary: at most four sentences of English, then at most four sentences of German, labeled `EN:` /"
        " `DE:` on their own lines.\nRequired summary: both `EN:` and `DE:`, in every pull request.\n"
    )
    rule = text_rules.repo_rule(contributing, "here")
    assert rule is not None
    found = text_rules.pull_request("A title", body, rule, markdown_only=False, release=False)
    assert found
    assert [item.code for item in found if item.holds] == []


@pytest.mark.parametrize(
    "summary",
    [
        "**EN:** One.\n\n**DE:** Eins.\n\n",
        "**EN**: One.\n\n**DE**: Eins.\n\n",
        "__EN:__ One.\n\n__DE:__ Eins.\n\n",
        "EN: One.\n\nDE: Eins.\n\n",
        "**EN:**\nOne.\n\n**DE:**\nEins.\n\n",
        "EN:\nOne.\n\n**DE:** Eins.\n\n",
        "**EN:** One. Two.\nThree. Four.\n\n**DE:** Eins. Zwei.\nDrei. Vier.\n\n",
    ],
)
def test_a_label_may_be_in_bold_with_its_text_behind_it(summary: str) -> None:
    assert codes(TITLE, summary + IMPACT + DEPENDS + DETAILS) == []


@pytest.mark.parametrize(
    ("summary", "found"),
    [
        ("**EN:** One.\n\n**DE:** Eins. Zwei. Drei. Vier. Fünf.\n\n", ["summary_too_long"]),
        ("**DE:** Eins.\n\n**EN:** One.\n\n", ["summary_labels"]),
        ("**EN:** One.\n\n**EN:** Two.\n\n**DE:** Eins.\n\n", ["summary_labels"]),
        ("**EN:** One.\n\n**DE:**\n\n", ["summary_missing"]),
    ],
)
def test_a_bold_label_keeps_the_rules_of_a_plain_one(summary: str, found: list[str]) -> None:
    assert codes(TITLE, summary + IMPACT + DEPENDS + DETAILS) == found


def test_a_bold_german_block_after_a_section_is_a_misplaced_label() -> None:
    assert "summary_labels" in codes(TITLE, "**EN:** One.\n\n" + IMPACT + "**DE:** Eins.\n\n" + DEPENDS + DETAILS)


def test_the_german_summary_holds_at_most_four_sentences() -> None:
    english = "EN:\nOne.\n\n"
    five = english + "DE:\nEins. Zwei. Drei. Vier. Fünf.\n\n"
    assert codes(TITLE, five + IMPACT + DEPENDS + DETAILS) == ["summary_too_long"]
    first = "DE:\nEins.\n\nEN:\nOne.\n\n"
    assert codes(TITLE, first + IMPACT + DEPENDS + DETAILS) == ["summary_labels"]


@pytest.mark.parametrize(
    ("body", "missing"),
    [
        (SUMMARY + DEPENDS + DETAILS, "Production impact"),
        (SUMMARY + IMPACT + DETAILS, "Depends on"),
        (SUMMARY + DETAILS, "Production impact"),
    ],
)
def test_each_missing_section_is_refused(body: str, missing: str) -> None:
    found = text_rules.pull_request(TITLE, body, RULE or text_rules.TEAM, markdown_only=False, release=False)
    assert {item.code for item in found} == {"section_missing"}
    assert any(f"The section {missing} is not visible" in item.text for item in found)


def test_an_empty_section_is_missing() -> None:
    found = text_rules.pull_request(
        TITLE,
        SUMMARY + IMPACT + "## Depends on\n\n" + DETAILS,
        RULE or text_rules.TEAM,
        markdown_only=False,
        release=False,
    )
    assert [item.code for item in found] == ["section_missing"]
    assert "The section Depends on is empty" in found[0].text


def test_a_section_inside_details_is_not_visible() -> None:
    hidden = SUMMARY + IMPACT + "<details>\n<summary>Details</summary>\n\n" + DEPENDS + "</details>\n"
    assert codes(TITLE, hidden) == ["section_missing"]


def test_the_accepted_headings() -> None:
    for depends in (
        "## Depends on / conflicts with\n\n" + DEPENDS_LINES + "\n",
        "**Depends on**\n\n" + DEPENDS_LINES + "\n",
        "Depends on:\n" + DEPENDS_LINES + "\n",
    ):
        assert codes(TITLE, SUMMARY + "Production impact:\n" + IMPACT_LINES + "\n" + depends + DETAILS) == []


def test_a_repeated_section_is_refused() -> None:
    again = "## Production impact\n\nMore.\n\n"
    assert codes(TITLE, SUMMARY + IMPACT + DEPENDS + again + DETAILS) == ["section_repeated"]


def test_a_too_long_section_is_refused() -> None:
    long = "## Production impact\n\n" + IMPACT_LINES + "".join(f"- Line {n}.\n" for n in range(2)) + "\n"
    assert codes(TITLE, SUMMARY + long + DEPENDS + DETAILS) == ["section_too_long"]


def test_details_must_be_closed_and_other_text_after_the_sections_belongs_in_them() -> None:
    assert codes(TITLE, SUMMARY + IMPACT + DEPENDS + "<details>\nOpen.") == ["details_unclosed"]
    assert codes(TITLE, GOOD + "\n## Notes\n\nMore.\n") == ["section_unknown"]


def test_a_markdown_only_pull_request_shows_the_docs_only_impact() -> None:
    docs = SUMMARY + "Production impact: none — docs only\n\n" + DETAILS
    assert codes(TITLE, docs, markdown_only=True) == []
    for dash in ("-", "\u2013", "\u2014"):  # a hyphen, an en dash and an em dash
        line = f"Production impact: none {dash} docs only\n\n"
        assert codes(TITLE, SUMMARY + line + DEPENDS + DETAILS, markdown_only=True) == []
    assert codes(TITLE, GOOD, markdown_only=True) == ["docs_only_impact"]
    assert codes(TITLE, SUMMARY + DETAILS, markdown_only=True) == ["docs_only_impact"]
    # a pull request that changes more than Markdown files must not claim it
    assert codes(TITLE, SUMMARY + "Production impact: none - docs only\n\n" + DEPENDS + DETAILS) == ["docs_only_impact"]


def test_the_release_pull_requests_of_the_release_automation_are_exempt() -> None:
    assert codes("Release: develop -> staging", "## Automatic Release PR\n\nText.", release=True) == []
    bot = {"type": "Bot", "login": "github-actions[bot]"}
    own = {"full_name": "o/r"}
    pull = {"head": {"ref": "develop", "repo": own}, "base": {"ref": "staging"}, "user": bot}
    assert pull_text.release_of(pull, "o/r")
    assert pull_text.release_of({**pull, "head": {"ref": "staging", "repo": own}, "base": {"ref": "main"}}, "o/r")
    assert not pull_text.release_of({**pull, "user": {"type": "User"}}, "o/r")  # a person's or session's
    assert not pull_text.release_of({**pull, "head": {"ref": "develop", "repo": {"full_name": "x/r"}}}, "o/r")
    assert not pull_text.release_of({**pull, "base": {"ref": "main"}}, "o/r")  # develop -> main is no release pair
    assert not pull_text.release_of({**pull, "head": {"ref": "feature", "repo": own}}, "o/r")


def test_the_template_names_the_sections_this_rule_requires() -> None:
    template = (ROOT / ".github" / "PULL_REQUEST_TEMPLATE.md").read_text("utf-8")
    assert "\n## Production impact\n" in template
    assert "\n## Depends on / conflicts with\n" in template
    assert RULE is not None
    assert [name for name, _lines in RULE.lines] == ["Production impact", "Depends on"]


def test_a_repository_without_the_lines_requires_neither() -> None:
    plain = Rule(en=4, de=4, labels=True, source="here")
    assert codes("A title", SUMMARY + DETAILS, rule=plain) == []
    assert codes("A title", SUMMARY + DETAILS, rule=text_rules.TEAM) == ["summary_too_long"]


def test_a_pull_request_text_without_anything_is_refused() -> None:
    assert codes(TITLE, "") == ["summary_missing", "summary_missing"]  # the empty text and its missing block
    assert codes("Hub", "  ") == ["title_prefix", "summary_missing", "summary_missing"]


def test_the_merge_message_names_the_codes_and_the_fix() -> None:
    found = text_rules.pull_request(
        "Hub", SUMMARY + DETAILS, RULE or text_rules.TEAM, markdown_only=False, release=False
    )
    text = pull_text.merge_message(found)
    assert text.startswith("comment_rules=section_missing,title_prefix: The title or text of the pull request breaks")
    assert "github.update_pull_request" in text
    assert text.isascii()


def test_a_pull_request_with_500_or_more_files_has_its_own_docs_only_wording() -> None:
    """Review 2 of #1142: such a pull request is not Markdown-only by its count (CONTRIBUTING.md), and the refusal of a
    docs-only impact says so instead of claiming files other than Markdown."""
    docs = SUMMARY + "Production impact: none - docs only\n\n" + DEPENDS + DETAILS
    found = text_rules.pull_request(TITLE, docs, RULE or text_rules.TEAM, markdown_only=False, release=False, many=True)
    assert [item.code for item in found] == ["docs_only_impact"]
    assert "changes 500 or more files" in found[0].text
    assert "changes files other than Markdown" not in found[0].text
    assert text_rules.MANY_FILES == pull_text.CEILING
