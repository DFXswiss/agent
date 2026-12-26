"""U-RUN-github the lines of the sections of a pull request text (owner decision of 2026-12-14 on #1184, ADR-702 second
amendment): every line of the pull request template, named in CONTRIBUTING.md, is answered - one test per rule of a
line, #1184's prose sections refused, a fully answered text accepted, the Markdown-only case and the template itself
left unedited refused."""

from __future__ import annotations

from pathlib import Path

import pytest

from agent_runner.github import text_rules
from agent_runner.github.text_rules import Rule

ROOT = Path(__file__).resolve().parents[4]
CONTRIBUTING = (ROOT / "CONTRIBUTING.md").read_text("utf-8")
TEMPLATE = (ROOT / ".github" / "PULL_REQUEST_TEMPLATE.md").read_text("utf-8")
_RULE = text_rules.repo_rule(CONTRIBUTING, "CONTRIBUTING.md of o/r at develop")
assert _RULE is not None
RULE: Rule = _RULE
TITLE = "01a27549 - Every line of the template is answered"
GERMAN = "**DE:** Der Hub weist einen Text ab, der eine Zeile der Vorlage offen lässt.\n\n"
SUMMARY = (
    "**EN:** The hub refuses a pull request text whose sections leave a line of the template unanswered.\n\n" + GERMAN
)
DETAILS = "<details>\n<summary>Details</summary>\n\nEverything else.\n\n</details>\n"
IMPACT_LINES = (
    "Running processes",
    "Customers and partners",
    "Data changes",
    "Deploy concerns",
    "Who has to act after the merge",
)
DEPENDS_LINES = ("Companion PRs", "PRs touching the same files or functions", "Merge order")
ANSWERS = {
    "Running processes": "the comment gate refuses a text whose sections leave a line unanswered.",
    "Customers and partners": "a session gets the refusal with every line it must still answer.",
    "Data changes": "none - no table changes its rows, only the check of a column widens.",
    "Deploy concerns": "the hub before the runners, as for every new code of the watch.",
    "Who has to act after the merge": "nobody - the hub and the runners apply it themselves.",
    "Companion PRs": "none - this change ships alone and needs no other pull request.",
    "PRs touching the same files or functions": "#1145 touches the same gate module near the same place.",
    "Merge order": "any - neither pull request needs the other first.",
}


def section(heading: str, names: tuple[str, ...], answers: dict[str, str]) -> str:
    return f"## {heading}\n\n" + "".join(f"- {name}: {answers[name]}\n" for name in names) + "\n"


def text(answers: dict[str, str] | None = None) -> str:
    given = {**ANSWERS, **(answers or {})}
    impact = section("Production impact", IMPACT_LINES, given)
    return SUMMARY + impact + section("Depends on / conflicts with", DEPENDS_LINES, given) + DETAILS


GOOD = text()


def broken(body: str, *, markdown_only: bool = False, rule: Rule = RULE) -> list[text_rules.Broken]:
    return text_rules.pull_request(TITLE, body, rule, markdown_only=markdown_only, release=False)


def codes(body: str, *, markdown_only: bool = False, rule: Rule = RULE) -> list[str]:
    return [item.code for item in broken(body, markdown_only=markdown_only, rule=rule)]


def test_contributing_md_names_the_lines_of_the_template() -> None:
    assert RULE.lines == (("Production impact", IMPACT_LINES), ("Depends on", DEPENDS_LINES))
    # the template shows the same lines, each as a list item with its placeholder comment
    for name in IMPACT_LINES + DEPENDS_LINES:
        assert f"\n- {name}: <!--" in TEMPLATE


def test_a_fully_answered_text_is_accepted() -> None:
    assert codes(GOOD) == []
    bold = GOOD.replace("- Running processes:", "* **Running processes:**").replace("- Merge order:", "+ merge ORDER:")
    assert codes(bold) == []
    # further lines may follow the required ones within the section's limit
    assert codes(GOOD.replace("- Merge order:", "- A note of its own.\n- Merge order:")) == []


def test_the_template_left_unedited_is_refused() -> None:
    found = broken(TEMPLATE)
    # neither the English nor the German block has a text
    assert [item.code for item in found] == ["summary_missing", "summary_missing", "section_line_empty"]
    assert "Nothing outside <details> summarises the text" in found[0].text
    assert "The DE: label has no text under it" in found[1].text
    empty = found[2].text
    for name in IMPACT_LINES:
        assert f"Production impact / {name}" in empty
    for name in DEPENDS_LINES:
        assert f"Depends on / {name}" in empty


def test_the_template_filled_in_is_accepted() -> None:
    filled = TEMPLATE
    for label, sentence in (("**EN:** ", "The hub refuses unanswered lines."), ("**DE:** ", "Der Hub weist sie ab.")):
        start = filled.index(label + "<!--") + len(label)
        filled = filled[:start] + sentence + filled[filled.index("-->", start) + 3 :]
    for name, answer in ANSWERS.items():
        start = filled.index(f"- {name}: <!--")
        end = filled.index("-->", start) + 3
        filled = filled[:start] + f"- {name}: {answer}" + filled[end:]
    assert codes(filled) == []


def test_a_missing_line_is_refused_and_named() -> None:
    without = GOOD.replace("- Data changes: " + ANSWERS["Data changes"] + "\n", "")
    found = broken(without)
    assert [item.code for item in found] == ["section_line_missing"]
    assert found[0].text.startswith("These lines are not shown in their section: Production impact / Data changes;")
    assert "`- <name>: <answer>`" in found[0].text
    assert "CONTRIBUTING.md of o/r at develop" in found[0].text


@pytest.mark.parametrize(
    "line",
    [
        "Running processes: written as a paragraph, not as a list item.",  # no list item
        "- Running processes - a dash instead of the colon.",
        "- `Running processes`: the name as code.",
    ],
)
def test_a_line_that_is_no_list_item_of_its_name_is_missing(line: str) -> None:
    body = GOOD.replace("- Running processes: " + ANSWERS["Running processes"], line)
    assert codes(body) == ["section_line_missing"]


def test_a_line_in_the_other_section_is_missing_from_its_own() -> None:
    moved = GOOD.replace("- Merge order: " + ANSWERS["Merge order"] + "\n", "")
    moved = moved.replace("## Depends on", "- Merge order: after #1145.\n\n## Depends on")
    found = broken(moved)
    assert [item.code for item in found] == ["section_line_missing"]
    assert "Depends on / Merge order" in found[0].text


def test_a_repeated_line_is_refused_and_named() -> None:
    twice = GOOD.replace("- Merge order:", "- Merge order: first.\n- Merge order:")
    found = broken(twice)
    assert [item.code for item in found] == ["section_line_repeated"]
    assert found[0].text.startswith("These lines are shown more than once in their section: Depends on / Merge order;")


@pytest.mark.parametrize(
    "answer",
    [
        "",
        " ",
        "<!-- which processes change -->",
        "-",
        "...",
        "?",
        "TODO",
        "tbd.",
        "TBA",
        "n/a",
        "N/A.",
        "na",
        "<x>",
        "<br>",
        "<b></b>",
    ],
)
def test_a_line_without_an_answer_is_refused(answer: str) -> None:
    found = broken(text({"Deploy concerns": answer}))
    assert [item.code for item in found] == ["section_line_empty"]
    assert "Production impact / Deploy concerns" in found[0].text


@pytest.mark.parametrize(
    "answer",
    [
        "none",
        "none.",
        "None",
        "none - hub only",
        "**none**",
        "none (no reason)",
        "no",
        "No.",
        "nothing",
        "nobody.",
        "Nobody - hub only",
        "nein",
        "kein",
        "keine",
        "nichts.",
        # Review 2 of #1196: behind punctuation or emphasis, inside inline code, and further negatives
        "(none)",
        "_none_",
        "- none",
        '"none"',
        "[none]",
        "~none~",
        "- none.",
        "`none`",
        "`none.`",
        "not applicable",
        "Not needed.",
        "nope",
        "keiner",
        "not applicable - hub only",
    ],
)
def test_none_without_a_reason_is_refused(answer: str) -> None:
    found = broken(text({"Companion PRs": answer, "Data changes": answer}))
    assert [item.code for item in found] == ["section_line_none_reason"]
    assert found[0].text.startswith(
        "These lines answer `none`, `no`, `nobody` or the like without a reason of at least 3 words: Production impact"
        " / Data changes; Depends on / Companion PRs; write `none - <the reason>`"
    )


@pytest.mark.parametrize(
    "answer",
    [
        "none - no process reads it",
        "None: the hub alone changes.",
        "none of the runners change",
        "no migration and no changed column",
        "nobody - the hub applies it",
        "keine - der Hub allein ändert sich",
        "notable rows change in the table",  # a word that only starts with `no` is no negative
        "(none - the hub alone changes)",
        "not applicable - this change ships alone",
        "`none` - no table changes its rows",
        "nothing in `hub.task` changes",
    ],
)
def test_none_with_a_reason_of_three_words_is_accepted(answer: str) -> None:
    assert codes(text({"Data changes": answer})) == []


def test_an_answer_that_is_only_inline_code_is_judged_on_its_text() -> None:
    """Review 2 of #1196: `without_code` makes inline code the word `code`; an answer that is only inline code is read
    with its text (`` `none` `` needs a reason, `` `#1145` `` answers)."""
    assert codes(text({"Merge order": "`#1145` `first`"})) == []
    assert codes(text({"Merge order": "`none`"})) == ["section_line_none_reason"]
    # a tag inside inline code is text: an answer that is only such code answers, `<x>` outside code does not
    assert codes(text({"Merge order": "`<details>`"})) == []
    assert codes(text({"Merge order": "`<!-- x -->` `<br>`"})) == []


def test_a_tag_in_inline_code_elsewhere_does_not_hide_an_inline_none() -> None:
    """Review 1 of #1196 at 963c1897: the second reading escapes the tags of inline code, so a tag in code anywhere in
    the text neither makes it fail nor shifts its lines, and `` `none` `` stays refused."""
    inline_none = text({"Data changes": "`none`"})
    in_details = inline_none.replace("Everything else.", "The gate keeps `<details>` as text.")
    assert in_details != inline_none
    assert codes(in_details) == ["section_line_none_reason"]
    summary = text({"Data changes": "`none`", "Running processes": "the hub keeps `<summary>` labels."})
    assert codes(summary) == ["section_line_none_reason"]
    broken_line = text({"Data changes": "`none`", "Running processes": "the gate reads `a<br>b` as one line."})
    assert codes(broken_line) == ["section_line_none_reason"]


def test_without_code_escapes_the_tags_of_inline_code_on_request() -> None:
    body = "A `<details>` and `<!-- c -->` here.\n```\n<details>\n```"
    assert text_rules.without_code(body, inline=False) == body.replace("```\n<details>\n```", "code\ncode\ncode")
    lt = text_rules.CODE_LT
    assert text_rules.without_code(body, inline=False, escaped=True) == (
        f"A `{lt}details>` and `{lt}!-- c -->` here.\ncode\ncode\ncode"
    )
    assert text_rules.visible(body, inline=False) is not None


def test_an_autolink_is_an_answer() -> None:
    """Review 2 of #1196: an autolink is a link GitHub shows, not a tag."""
    assert codes(text({"Merge order": "<https://github.com/o/r/pull/12>"})) == []
    assert codes(text({"Companion PRs": "<https://github.com/o/r/pull/12>", "Merge order": "<a@b.example>"})) == []
    assert codes(text({"Merge order": "\n  - <https://github.com/o/r/pull/12>"})) == []


def test_only_the_label_item_of_a_required_line_counts_nothing() -> None:
    """Review 2 of #1196: every other item that ends in a colon counts toward the section's limit."""
    extra = "".join(f"- Note {n}:\n" for n in range(20))
    assert codes(GOOD.replace("- Merge order:", extra + "- Merge order:")) == ["section_too_long"]
    one = GOOD.replace("- Merge order:", "- Note:\n- Merge order:")
    assert codes(one) == []  # three lines and one label: four of six
    many = GOOD.replace("- Merge order:", "- Note:\n- More:\n- Last:\n- Merge order:")
    assert codes(many) == []  # six of six
    over = GOOD.replace("- Merge order:", "- Note:\n- More:\n- Last:\n- Over:\n- Merge order:")
    assert codes(over) == ["section_too_long"]


def test_the_answer_may_follow_as_the_items_sub_item_or_continuation() -> None:
    """Review 1 of #1196: a line whose answer follows its colon as a sub-item or an indented continuation line is
    answered, and its label line counts no line of the section's limit."""
    answer = ANSWERS["Running processes"]
    sub = GOOD.replace(f"- Running processes: {answer}", f"- Running processes:\n  - {answer}")
    assert codes(sub) == []
    continued = GOOD.replace(f"- Running processes: {answer}", f"- Running processes:\n  {answer}")
    assert codes(continued) == []
    every = text({name: f"\n  - {value}" for name, value in ANSWERS.items()})
    assert codes(every) == []  # eight labels and eight sub-items: the sections stay within their limit
    # the continuation ends at the next item of the same level: an empty label stays empty
    assert codes(text({"Running processes": "", "Customers and partners": "\n  - TODO"})) == ["section_line_empty"]
    # a sub-item answers with the same rules as an answer after the colon
    nobody = GOOD.replace(f"- Running processes: {answer}", "- Running processes:\n  - nobody.")
    assert codes(nobody) == ["section_line_none_reason"]


def test_the_name_may_be_in_underscore_emphasis() -> None:
    """Review 1 of #1196: `- _Running processes_: ...` names the line."""
    answer = ANSWERS["Running processes"]
    assert codes(GOOD.replace(f"- Running processes: {answer}", f"- _Running processes_: {answer}")) == []
    assert codes(GOOD.replace(f"- Running processes: {answer}", f"- _Running processes:_ {answer}")) == []


def test_each_refusal_names_every_line_it_concerns() -> None:
    body = text({"Running processes": "", "Merge order": "none"}).replace(
        "- Companion PRs: " + ANSWERS["Companion PRs"] + "\n", ""
    )
    found = broken(body)
    assert [item.code for item in found] == [
        "section_line_empty",
        "section_line_missing",
        "section_line_none_reason",
    ]
    message = text_rules.message(found)
    assert message.startswith("comment_rules=section_line_missing,section_line_empty,section_line_none_reason: ")
    assert "Depends on / Companion PRs" in message
    assert "Production impact / Running processes" in message
    assert "Depends on / Merge order" in message


# #1184 as the owner found it: both headings, free prose in the sections (the sentences of its text without the lines)
PROSE_1184 = (
    "EN:\nA `401`/`403` of a subscription record of the organization whose record was written within 60 s before the"
    " refusal or after it no longer blocks the record for everybody.\n\n"
    + GERMAN
    + "## Production impact\n\n"
    "The hub judges `access_observation` items differently for subscription records of the organization only.\n"
    "No migration and no changed column; hub only, no feature switch.\n\n"
    "## Depends on / conflicts with\n\n"
    "#1183 fixes the second way a healthy subscription gets blocked; each works without the other.\n\n"
    "<details>\n<summary>Details</summary>\n\n### The defect\n\nThe details.\n\n</details>\n"
)
# #1184's text as it stands on GitHub now, every line answered; its bare `nobody.` got a reason here, as the widened
# rule of bare negatives asks (Review 1 of #1196)
TEXT_1184 = (
    "EN:\nA `401`/`403` of a subscription record of the organization whose record was written within 60 s before the"
    " refusal or after it no longer blocks the record for everybody; it is kept as an observation with effect `none`,"
    " as the own subscription already does.\n\n" + GERMAN + "## Production impact\n"
    "- Running processes: the hub judges `access_observation` items differently for subscription records of the"
    " organization only - a refusal right after a record write makes no `blocked` limit and no new decision; running"
    " sessions keep their order.\n"
    "- Customers and partners: a subscription of the organization is no longer taken away from every session by a"
    " refusal that may still have carried the token its renewal revoked; token files, own subscriptions, DFX keys,"
    " `429` and `model_not_in_plan` are judged as before.\n"
    "- Data changes: no migration and no changed column; such an observation is stored in `hub.access_observation` with"
    " effect `none` instead of `blocked`, and no `hub.access_limit` row is written for it; existing rows stay as they"
    " are.\n"
    "- Deploy concerns: hub only, no feature switch, no change of a device, the guest or the protocol; blocks that"
    " exist at the deploy are not lifted by it and end with the next version of their record.\n"
    "- Who has to act after the merge: nobody - the hub applies the change by itself.\n\n"
    "## Depends on / conflicts with\n"
    "- Companion PRs: #1183 (the gateway's own refusal is no observation of the provider's access) fixes the second way"
    " a healthy subscription gets blocked; each works without the other.\n"
    "- PRs touching the same files or functions: #1183 adds a line to the same `access_observation` entry of"
    " `docs/platform/spec/03-api.md`; #1143 concerns how blocked subscriptions are shown, and its file list was not"
    " compared with this change.\n"
    "- Merge order: none - this change is merged and needs no other pull request; #1183 takes develop in if GitHub"
    " reports a conflict in `03-api.md`.\n\n"
    "<details>\n<summary>Details</summary>\n\n### The defect\n\nThe details.\n\n</details>\n"
)


def test_the_prose_sections_of_1184_are_refused_with_every_line() -> None:
    title = "01a2750b - A refusal right after a renewal does not block a subscription of the organization"
    found = text_rules.pull_request(title, PROSE_1184, RULE, markdown_only=False, release=False)
    assert [item.code for item in found] == ["section_line_missing"]
    for name in IMPACT_LINES:
        assert f"Production impact / {name}" in found[0].text
    for name in DEPENDS_LINES:
        assert f"Depends on / {name}" in found[0].text
    assert text_rules.pull_request(title, TEXT_1184, RULE, markdown_only=False, release=False) == []


def test_a_missing_or_empty_section_is_section_missing_alone() -> None:
    impact = section("Production impact", IMPACT_LINES, ANSWERS)
    assert codes(SUMMARY + impact + DETAILS) == ["section_missing"]
    assert codes(SUMMARY + impact + "## Depends on\n\n" + DETAILS) == ["section_missing"]
    found = broken(SUMMARY + DETAILS)
    assert "add `## Production impact` with its lines Running processes, Customers and partners" in found[0].text


def test_the_lines_fit_the_limit_of_a_section() -> None:
    # five lines and one more sentence fit; a second answer of two sentences does not
    one = text({"Running processes": "the gate refuses. It names each line."})
    assert codes(one) == []
    two = text(
        {"Running processes": "the gate refuses. It names each line.", "Data changes": "the rows stay. All of them."}
    )
    assert codes(two) == ["section_too_long"]


def test_a_markdown_only_pull_request_answers_only_the_lines_of_a_depends_on_it_shows() -> None:
    docs = SUMMARY + "Production impact: none - docs only\n\n"
    assert codes(docs + DETAILS, markdown_only=True) == []
    answered = section("Depends on", DEPENDS_LINES, ANSWERS)
    assert codes(docs + answered + DETAILS, markdown_only=True) == []
    prose = docs + "## Depends on\n\nNothing else.\n\n" + DETAILS
    found = broken(prose, markdown_only=True)
    assert [item.code for item in found] == ["section_line_missing"]
    assert "Production impact /" not in found[0].text
    assert "Depends on / Companion PRs" in found[0].text
    # the full sections in a Markdown-only pull request still need the docs-only line
    assert codes(GOOD, markdown_only=True) == ["docs_only_impact"]


def test_a_repository_that_names_no_lines_requires_none() -> None:
    without = CONTRIBUTING.replace("Lines of `", "Lines for `")
    rule = text_rules.repo_rule(without, "here")
    assert rule is not None
    assert (rule.sections, rule.lines) == (True, ())
    assert codes(PROSE_1184, rule=rule) == []
    # a rule without the sections reads no lines either
    plain = text_rules.repo_rule(
        without.replace("Required sections:", "Sections:").replace("Lines for", "Lines of"), "x"
    )
    assert plain is not None
    assert (plain.sections, plain.lines) == (False, ())


def test_the_lines_of_contributing_md_are_read_strictly() -> None:
    assert text_rules.lines_of("Lines of `Depends on`: `A`, `B`.\nLines of `Depends on`: `B`, `C`, ` `, `A`.\n") == (
        ("Depends on", ("A", "B", "C")),
    )
    assert text_rules.lines_of("Lines of `Depends on`: ` `.\n") == ()
    assert text_rules.lines_of("Lines of `Notes`: `A`.\nLines of `Depends on`: `A` and `B`.\n") == ()
    assert text_rules.lines_of("Lines of `Production impact`: `A`, `B`.  \n") == (("Production impact", ("A", "B")),)


def test_the_release_pull_requests_stay_exempt() -> None:
    assert text_rules.pull_request("Release", TEMPLATE, RULE, markdown_only=False, release=True) == []
