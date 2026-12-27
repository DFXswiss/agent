"""The comment rules on the text a session posts to GitHub (ADR-382): pure functions, no GitHub.

`text_gate` reads the binding rule of the target repository and calls these functions before the operation is
registered. Every refusal names the broken rules as `CODES` and a sentence with the fix per rule.

**Visible part.** What GitHub shows unfolded (`visible`): everything but HTML comments and the content of a closed
`<details>`; the content of a `<details open>` is shown, and so is the `<summary>` of a shown `<details>`, which counts
unless it is a short label (`LABEL_LIMIT`); `<br>` and `<p>` break the line. Code - inline, fenced or indented, as
GitHub renders it (`without_code`) - is text, not markup, so a tag inside it is no tag, and every line of a visible
code block counts. Each non-blank visible line is counted as at least one sentence, and every `.`, `!` or `?` followed
by a space, a tag or the line end ends one, except after a common abbreviation or a list number (`_SENTENCE_END`,
`sentences`). A comment that is one sentence needs no `<details>`. A text with nothing visible - also an empty text
and a new pull request without one (`written`) - has no summary.

**Rules** (`Rule`): the team rule (`TEAM`: one English sentence visible, everything else in `<details>`) binds a
comment; a pull request text is bound by the rule its repository's `CONTRIBUTING.md` states for it in the line
`Visible summary: at most <n> sentences of English, then at most <m> sentences of German, labeled `EN:` / `DE:` on
their own lines.` (`repo_rule`), else by the team rule as well. A repository rule needs the labels `EN:` (first) and
optionally `DE:`, each on its own line, once, also for one sentence.

**Both summary blocks** (ADR-702, amendment of 2026-12-26; `Rule.both`): a repository whose `CONTRIBUTING.md` also
states the line `Required summary: both `EN:` and `DE:` ...` (`_BOTH_RULE`) requires the German block as well
(`summary_missing` without it, `_no_block`). There a label may also be in bold and have its text behind it on the same
line (`**EN:** text`, `_LABEL`), as well as alone on its line. A missing block - the German one, or the English one with
its label (`_no_english`) - refuses a new text and Ready, never a merge (`Broken.holds` false). Where the repository
requires only the summary (no line `Required sections:`), no broken rule of a text holds a merge (`pull_request`). A
label without words under it is a missing block as well (`_missing`, `_no_german`), and a text that is refused for
review results, misplaced labels or an unclosed `<details>` names its missing blocks beside that (`_unfilled`), so
Ready never passes without them.

**Sections of a pull request text** (ADR-702, `sections`): after its summary a pull request text may show the two
sections `Production impact` and `Depends on` (also headed `Depends on / conflicts with`), in either order, each once
and each at most `SECTION_LIMIT` sentences or lines, counted like the summary. A section starts at a line that is no
list item, does not continue a list item, a block quote or a paragraph (`_continues`), and reads, without heading
marks, emphasis and tags, as its name, optionally followed by `:` and text (`## Production impact`, `**Depends on**`,
`Production impact: none - docs only`); it ends at the next section or where a closed `<details>` outside any other
starts. After the first section no other heading may be visible - `#`, setext (judged by the block the line above
belongs to, `_block`) or HTML (`section_unknown`) - and no `EN:` / `DE:` label (`summary_labels`); other visible text
after a closed `<details>` belongs to the summary, as before. Before the first section everything is the summary, as
before; a section before the summary is refused (`summary_missing`). A comment has no sections.

**The page line** (PR-2279, ADR-702 amendment of 2026-12-23; `PAGE_LINE`, `unlinked`): while the hub's switch
`pull_page_link` is on (`page_line`, which the caller takes from the hub and never decides), the first line of a pull
request text that is exactly the address of the pull request's page on the platform
(`https://<host>/github/<owner>/<repo>/pull/<number>`, which the platform puts there) stands before the summary and
counts for no limit: the summary and the sections are judged on the rest of the text. Only the first line, and only
the address alone on it; a comment has no such line. With the switch off, or its state unknown, the line is judged as
any other, as before.

**Required parts** (owner decision of 2026-12-14, ADR-702 as amended; `pull_request`, `title_of`, `required`): a
repository whose `CONTRIBUTING.md` also states the line `Title: the first eight characters of the session id, then
` - `, then the title.` requires that title (`TITLE`: eight lower-case hexadecimal characters, ` - `, the title;
`title_prefix`), and one that states the line `Required sections: `Production impact` and `Depends on` ...` requires
the sections: a pull request that changes more than Markdown files shows both, each with text (`section_missing`, also
for a heading without text) and not the docs-only impact (`docs_only_impact`); a Markdown-only pull request (every
changed file ends with `.md`, `pull_text.markdown_only`) shows `Production impact: none - docs only` (`DOCS_ONLY`, also
with an en or em dash) and may show `Depends on` (`docs_only_impact` otherwise). A release pull request of the release
automation (`pull_text.release_of`) is exempt from every rule. A repository without these lines requires neither, as
before.

**Required lines** (owner decision of 2026-12-14 on #1184, ADR-702 second amendment; `lines_of`, `unanswered`): a
repository whose `CONTRIBUTING.md` also states the lines `Lines of `Production impact`: `<name>`, ...` and `Lines of
`Depends on`: `<name>`, ...` (`_LINES_RULE`, the names of its pull request template) requires each named line in its
section: a list item `- <name>: <answer>` (`-`, `*` or `+`; the name may be in bold or in `_..._`), shown exactly once
in that section (`section_line_missing`, `section_line_repeated`), with an answer after the colon on the same line -
or, when nothing follows the colon, the item's continuation: its indented sub-items or lazy lines up to the next item at
the same level (`_continuation`) - that is no placeholder - nothing, an HTML comment (the template's own), only
punctuation, `TODO`, `TBD`, `TBA` or `n/a`, while an autolink (`<https://...>`) is an answer (`section_line_empty`,
`_PLACEHOLDER`, `_AUTOLINK`) - and an answer that starts with a bare negative, also behind punctuation or emphasis
(`none`, `nope`, `no`, `nothing`, `nobody`, `not applicable`, `not needed`, `nein`, `kein`, `keine`, `keiner`,
`nichts`; `(none)`, `_none_`, `- none`; `_NONE`), gives its reason in at least `NONE_REASON` more words
(`section_line_none_reason`, `none - no process reads the table`); an answer that is only inline code is judged on its
text (`` `none` ``). A section that is missing or empty is `section_missing` alone. A Markdown-only pull request
needs no `Production impact` lines (its docs-only line stands for them), and a `Production impact` that is the
docs-only line is judged by `docs_only_impact` alone; a `Depends on` a Markdown-only pull request shows answers its
lines. Each refusal names every line it concerns, as `<section> / <name>`.

**Kinds of text** (`kind`, read from the raw text as the guard reads a comment: a marker inside code counts too,
KONZEPT E-80): an A38 review comment (the guard's marker `A38-REVIEW:v1`, or `a38_review: true`) is judged by the
guard's own parser when it is posted (`github.a38`), in every repository, adopter of A38 or not; an A38 local CI
report (the guard's `looks_like_report`: its markers or the name `DFX-LOCAL-CI`) by the existing parser of its block
(`agent_cli.local_ci.parse_comment`) and, because the guard reads only that block, by the visible shape `agent a38 run`
writes (`REPORT_RULE`), and when it is posted by the guard's report gate (`github.a38_report`); a text carrying both is
refused with the guard's reason. Without the review marker, a text - also a local CI report - that has the shape of an
A38 review comment (a line that starts with its title - `First review with`, `Second review with`, `Erster Review
mit`, `Zweiter Review mit` -, `titled`, KONZEPT E-80; its status line or lane lines) or that reports
a review result (`_REPORTED`: a result - `no defects`, `3 findings`, `approved`, `keine Mängel` - that belongs to the
review run(s) named right before it - `Review 1:`, `Review #2 (Model B) -`, `Review 1 result:`, `Review 1 and Review 2
found`, `Reviews 1 and 2:`, `Review 1/2:`, with a dash or an arrow as well -, also inside `<details>`; titles and
results inside code are quoted, not used, markers are not) is refused with the guard's reason for a missing marker,
and with the reason for both runs in one comment when it names both runs (`reports_review`); a result word elsewhere
in a sentence is no review result. A pull request text and its title never carry a review or a local CI report
(`pull_shape`: no marker, no review record's title, no report marker): the guard reads both only from a comment of
their own. Every other text follows the visible rule; the word "review" alone changes nothing.

**Linear time.** The runner judges a text on its single event loop, and a session or a pull request author writes the
text, so every rule here runs in time linear in the length of the text, with the verdicts of the plain patterns: no
pattern tries a run of characters again from every start inside it (`_PLACEHOLDER`, `_AUTOLINK`, `_SENTENCE_END`,
`_EMPHASIS`, `_ALSO`, `_CLOSING_HASHES`); where a pattern would scan the rest of the text again from many starts, it is
searched only up to the last character its matches end with (`_upto`, `_sub_tags`, `_uncommented`); and two patterns
are replaced by a scan of their own (`_inline_code` for inline code, `_reported` for `_REPORTED` with its asides);
`visible` counts the closed `<details>` around a tag instead of reading them all again at every tag; and a required
line's answer is read in its first list item alone (`_answers`), whose continuation is built once, never again for each
further or nested item that holds the line.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, replace
from typing import Any

from agent_cli.a38_review import looks_like_review, mixes_report_and_review
from agent_cli.local_ci import BEGIN_MARK, END_MARK, LocalCiError, parse_comment

CODES = (
    "details_unclosed",
    "summary_missing",
    "summary_labels",
    "summary_too_long",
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
)
"""Every reason of a refusal, in the order a refusal names them (ADR-382 section 4, ADR-702)."""

MESSAGE_LIMIT = 1024
CREATE_PULL = "github.create_pull_request"
REVIEW = "review"
REPORT = "report"
TEXT = "text"
EN = "EN:"
DE = "DE:"
NUMBERS = {
    word: value
    for value, word in enumerate(("one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten"), 1)
}
_COMMENT = re.compile(r"(?<!\\)<!--(?:-?>|.*?-->)", re.DOTALL)
"""An HTML comment as GitHub reads it: `<!-->` and `<!--->` end at once and hide nothing; an escaped `\\<!--` is
text (so is every escaped tag below). Every match ends with `-->`: searched only up to the last one (`_uncommented`)."""
_FENCE_OPEN = re.compile(r"^ {0,3}(`{3,}|~{3,})")
_FENCE_CLOSE = re.compile(r"^ {0,3}(`{3,}|~{3,})[ \t]*$")
_INDENTED = re.compile(r"^(?: {4}|\t)")
_TICKS = re.compile(r"`+")
"""A run of backticks: where an inline code span opens or closes (`_inline_code`)."""
_SINGLE_TICKS = re.compile(r"`[^`]*`")
"""An inline code span of a line whose every run of backticks is one backtick (`_inline_code`): from one to the next."""
_HEADING = re.compile(r"^#{1,6}[ \t]+")
_EMPHASIS = re.compile(r"\*+|(?<!\w)__+|(?<!_)__+(?!\w)")
"""Emphasis marks; the last branch starts only at the first `_` of a run (`(?<!_)`): from inside the run it finds
nothing the run's first `_` does not, and trying it there again from every `_` took quadratic time."""
_TAG = re.compile(r"(?<!\\)<(/?)(details|summary)\b([^>]*)>", re.IGNORECASE)
"""A `<details>` or `<summary>` tag; searched only up to the last `>` of a text (`_upto`)."""
_OPEN = re.compile(r"(?:^|\s)open(?:[\s=]|$)", re.IGNORECASE)
_BREAK = re.compile(r"(?<!\\)(?:<br\s*/?>|</?p\b[^>]*>)", re.IGNORECASE)
"""A tag that breaks the line; searched only up to the last `>` of a text (`_upto`)."""
LABEL_LIMIT = 60
"""The longest `<summary>` text that is a label, not a sentence: it is always visible, but a short label without the
end of a sentence (`Details`) is no part of the summary."""
_CLOSERS = re.escape("*_)]\"'" + chr(0x2019) + chr(0x201D))
"""What may close around the end of a sentence: emphasis, a bracket, a quote (also the typographic ones)."""
_SENTENCE_END = re.compile(
    r"(?<![.!?][.!?])(?<!\be\.g)(?<!\bi\.e)(?<!\betc)(?<!\bvs)(?<!\bz\.B)(?<!\bbzw)(?<!\busw)"
    rf"[.!?]+[{_CLOSERS}]*(?=\s|$|<)(?!(?<=\bn[or]\.)\s*\d)",
    re.IGNORECASE,
)
"""The end of a sentence: `.`, `!` or `?`, maybe closed by emphasis, a bracket or a quote, before a space, a tag or the
line end - not after `e.g.`, `i.e.`, `etc.`, `vs.`, `z.B.`, `bzw.`, `usw.`, nor `no.` / `nr.` before a number. It
starts at the first or second mark of a run (`(?<![.!?][.!?])`): every start in a run ends where the run does, the
abbreviations end in a letter, so from the third mark on it finds nothing the second does not, and trying it there
again from every mark took quadratic time."""
_LIST_MARK = re.compile(r"^\s*\d{1,9}[.)]\s+")
"""The marker of an ordered list item (`1.`, `2)`): no end of a sentence."""
_ANY_TAG = re.compile(r"<[^>]*>")
"""Any tag; searched only up to the last `>` of a text (`_upto`)."""
_LABELED = re.compile(r"^(EN|DE):")
_LABEL = re.compile(r"^(?:\*\*|__)?(EN|DE)(?::(?:\*\*|__)?|(?:\*\*|__):)[ \t]*(.*)$")
"""A label of a rule that requires both blocks (`Rule.both`), also in bold, and the text behind it on its line."""
SECTION_LIMIT = 6
"""The most sentences or lines one section of a pull request text may show (ADR-702): the longest section of the
template, `Production impact`, has five bullets of one sentence each; one more leaves room for a `none` with its
reason, and more belongs into `<details>` like a long summary. The required lines (module docstring "Required lines")
fit: five of `Production impact` and three of `Depends on`, each one sentence, with room for one more sentence or line;
the limit stays the same for both sections. A list item that is a required line of its section with nothing after its
colon (`- Running processes:`, `_labelled_item`) counts nothing: the sub-items that answer it count instead. Every
other list item that ends in a colon counts as before."""
PRODUCTION_IMPACT = "Production impact"
DEPENDS_ON = "Depends on"
_SECTION = re.compile(
    r"^(?:(?P<impact>production\s+impact)|(?P<depends>depends\s+on(?:\s*/\s*conflicts\s+with)?))"
    r"\s*(?::(?P<rest>.*))?$",
    re.IGNORECASE,
)
"""The line that starts a section, read without heading marks and emphasis: its name alone, or its name, `:` and the
section's text on the same line."""
_HIDDEN = "\x00hidden\x00"
"""The line `visible` puts where a closed `<details>` outside any other starts, so a section ends there."""
_START = "\x00start\x00"
"""The block (`_block`) of a section's first line when it is a paragraph line (`**Depends on**`,
`Depends on:`) and of the lines that continue it: a setext underline below it belongs to that heading.
Below a `#` or HTML heading such a line is a thematic break or text and counts as a line."""
_LIST = "\x00list\x00"
_CLOSED_ITEM = "\x00closed item\x00"
_CLOSED_QUOTE = "\x00closed quote\x00"
"""The blocks of a list item and of a block quote that is empty or holds a heading or a rule: the line directly
below it is no setext underline, and no later line continues it lazily; an indented paragraph after a blank line
still belongs to such a list item (`_carried`), not to such a quote."""
_CLOSED = (_CLOSED_ITEM, _CLOSED_QUOTE)
_QUOTE = "\x00quote\x00"
_CLOSING_HASHES = re.compile(r"(?<![ \t])[ \t]+#+[ \t]*$")
"""The optional closing sequence of a `#` heading (`## Depends on ##`), which GitHub does not show. It never starts
behind a space or tab: the first of the run finds the same sequence, and trying it from each took quadratic time."""
_UNDERSCORE = re.compile(r"^_(\S(?:.*\S)?)_$")
"""Single-underscore emphasis around a whole line (`_Depends on_`), which `plain` keeps."""
_UNDERLINE = re.compile(r"^(?:=+|-+)$")
"""A setext heading's underline below a paragraph line, else (after a blank line or a list item) a thematic break."""
_THEMATIC = re.compile(r"^([-*_])[ \t]*(?:\1[ \t]*){2,}$")
"""A thematic break (`---`, `* * *`, `_ _ _`): no list item, and it ends the paragraph above."""
_ITEM_TEXT = re.compile(r"^(?: {2,}|\t)")
"""The indent of a list item's next paragraph after a blank line (`- A.`, a blank line, `  more`)."""
_LIST_ITEM = re.compile(r"^(?:[-*+]|\d{1,9}[.)])(?:\s|$)")
_ORDERED = re.compile(r"^(\d{1,9})[.)]")
"""The number of an ordered list item: only `1.` may interrupt a paragraph."""
_HTML_HEADING = re.compile(r"^<h[1-6]\b", re.IGNORECASE)
_REPO_RULE = re.compile(
    r"^Visible summary: at most (?P<en>\w+) sentences? of English(?:, then at most (?P<de>\w+) sentences? of German)?,"
    r" labeled `EN:` / `DE:` on their own lines\.",
    re.MULTILINE,
)
_MODEL = r"[^\s.!?](?:[^!?]{0,78}[^\s.!?])?"
"""A model name in a title: dots inside (`Model A 5.5`), but no end of a sentence."""
_REVIEW_SHAPE = re.compile(
    rf"^(?:(?:First|Second) review(?: with {_MODEL})?|(?:Erster|Zweiter) Review(?: mit {_MODEL})?"
    r"|Ready after \d+ review passes\.|Bereit nach \d+ Review-Durchläufen\."
    r"|[*_\s]*Lane\s+`?(?:conformity|logic)-[ab]`?\s*:.*)$"
)
_NUMBERED = r"reviews?\s*(?:run\s*|#\s*|no\.\s*|nr\.\s*|-\s*)?"
_FIRST_RUN = rf"{_NUMBERED}1|first\s+review|erste[rn]?\s+review"
_SECOND_RUN = rf"{_NUMBERED}2|second\s+review|zweite[rn]?\s+review"
_RUN = re.compile(rf"\b(?:(?P<first>{_FIRST_RUN})|(?P<second>{_SECOND_RUN}))\b", re.IGNORECASE)
_ONE_RUN = rf"\b(?:{_FIRST_RUN}|{_SECOND_RUN})\b(?:\s*\([^)]*\))?"
_JOIN = r"\s*(?:,|and|und|/|&|\+)\s*"
_NUMBER_ONLY = r"[12]\b(?:\s*\([^)]*\))?"
"""A further run named by its number alone after a numbered one: `Review 1 and 2`, `Reviews 1/2`, `Review 1 & 2`."""
_ALSO = re.compile(rf"(?<!\s){_JOIN}([12])\b")
"""A further run's number after a join. It never starts behind a space (the look-behind): the first space of that run
of spaces finds the same join and number, and trying it again from every space took quadratic time."""
_RESULT = (
    r"(?:no\s+(?:defects?|findings?)|keine\s+(?:mängel|befunde)|\d+\s+(?:defects?|findings?|mängel|befunde)"
    r"|(?:defects?|findings?|mängel)\s*[:=]\s*\d+|approved|passed|bestanden)\b"
)
_ARROWS = re.escape("".join(map(chr, (0x2013, 0x2014, 0x2192, 0x21D2))))
"""En dash, em dash and two arrows: the separators people put between a run and its result."""
_LINK = (
    r"\s*(?:(?:results?|verdict|outcome|status|ergebnis)\s*)?"
    rf"(?:[:=#>|{_ARROWS}-]+\s*|(?:found|finds|reports?|reported|has|had|gave|gives|is|was|ergab|ergibt|meldet|hat)\s+)?"
)
_REPORTED = re.compile(rf"{_ONE_RUN}(?:{_JOIN}(?:{_ONE_RUN}|{_NUMBER_ONLY}))*{_LINK}{_RESULT}", re.IGNORECASE)
"""A result that belongs to the run(s) named right before it: `Review 1: no defects`, `Review 1 (Model A) found 3
findings`, `Review 1 and Review 2 found no defects`, `Reviews 1 and 2: no defects`, `First review approved`. Found
with `_reported`, never with a plain `finditer`."""
_RUN_AT = re.compile(rf"\b(?=({_FIRST_RUN}|{_SECOND_RUN})\b)", re.IGNORECASE)
"""Where `_REPORTED` can start: before a run's name, which group 1 captures (its end is where the aside may follow)."""
_RUN_NAME = re.compile(rf"\b(?:{_FIRST_RUN}|{_SECOND_RUN})\b", re.IGNORECASE)
"""A run's name in a chain of `_REPORTED`, without its aside."""
_NUMBER = re.compile(r"[12]\b")
"""A further run's number alone in a chain of `_REPORTED`, without its aside."""
_OPENS = re.compile(r"\s*\(")
"""The start of the aside after a run's name or number, which ends at the next `)`."""
_JOINED = re.compile(_JOIN, re.IGNORECASE)
_TAIL = re.compile(rf"{_LINK}{_RESULT}", re.IGNORECASE)
"""What ends a match of `_REPORTED` after its chain of runs: the link and the result."""
_PARENS = re.compile(r"[()]")
_REVIEW_WORD = re.compile("review", re.IGNORECASE)
"""What every run's name holds (`_FIRST_RUN`, `_SECOND_RUN`), in their case rules: a line without it reports no run."""
_ASIDE = re.compile(r"\([^)]*\)")
NAMED_REPORT = (
    "The text names DFX-LOCAL-CI, and the A38 guard reads every comment that does as a local CI report (KONZEPT E-80);"
    ' write "local CI report" instead of that name, or post the generated report.md unchanged.'
)
"""The refusal of a text that only names the report's marker (no marker line): what to write instead."""
GUARD_MIXED = "local CI report and review record must be separate comments"
"""The guard's reason for one comment with both marker pairs (`a38_review.check_comment`)."""
GUARD_NO_MARKER = "review markers missing or duplicated"
"""The guard's reason for a review comment without its machine block (`a38_review.parse_review_block`)."""
GUARD_BOTH_RUNS = "review runs must be separate comments"
"""The guard's reason for both review runs in one comment (`a38_review._validate_lanes`)."""


@dataclass(frozen=True)
class Rule:
    """A visible-summary rule: at most `en` English and `de` German sentences; `labels`: `EN:` / `DE:` required for
    more than one sentence; `source`: where it is written, for the refusal; `title_prefix`: the title starts with the
    first eight characters of the session id and ` - ` (the `Title:` line); `sections`: a pull request text shows the
    sections `Production impact` and `Depends on`, a Markdown-only one `Production impact: none - docs only` (the
    `Required sections:` line, module docstring "Required parts"); `lines`: the lines each section must answer, per
    section (the `Lines of` lines, module docstring "Required lines"); `both`: the German block is required as well (the
    `Required summary:` line, module docstring "Both summary blocks")."""

    en: int
    de: int
    labels: bool
    source: str
    title_prefix: bool = False
    sections: bool = False
    lines: tuple[tuple[str, tuple[str, ...]], ...] = ()
    both: bool = False


TEAM = Rule(en=1, de=0, labels=False, source="the team rule (one English sentence visible)")
REPORT_RULE = Rule(
    en=2, de=2, labels=True, source="the local CI report as `agent a38 run` writes it (a title and one sentence)"
)
"""The visible part of a local CI report (`agent_cli.a38._write_report`: `EN:`, title, sentence, `DE:`, title,
sentence; everything else in `<details>`)."""


@dataclass(frozen=True)
class Broken:
    """One broken rule: its code (`CODES`) and the sentence that names the rule and the fix; `holds`: it holds the merge
    of an existing pull request as well (false for a missing or empty summary block of `Rule.both`, and for every
    rule of a repository that requires only the summary, `pull_request`)."""

    code: str
    text: str
    holds: bool = True


def _number(word: str | None) -> int | None:
    if word is None:
        return 0
    value = int(word) if word.isdigit() else NUMBERS.get(word.lower())
    return value if value is not None and 1 <= value <= 10 else None


def repo_rule(contributing: str, source: str) -> Rule | None:
    """The rule the `Visible summary:` line of a `CONTRIBUTING.md` states, None when it states none; with its `Title:`
    and `Required sections:` lines (`_TITLE_RULE`, `_SECTIONS_RULE`) the title prefix and the sections are required, and
    with the sections the lines its `Lines of` lines name (`lines_of`)."""
    match = _REPO_RULE.search(contributing)
    if match is None:
        return None
    en, de = _number(match.group("en")), _number(match.group("de"))
    if not en or de is None:
        return None
    sections = _SECTIONS_RULE.search(contributing) is not None
    return Rule(
        en=en,
        de=de,
        labels=True,
        source=source,
        title_prefix=_TITLE_RULE.search(contributing) is not None,
        sections=sections,
        lines=lines_of(contributing) if sections else (),
        both=de > 0 and _BOTH_RULE.search(contributing) is not None,
    )


_BOTH_RULE = re.compile(r"^Required summary: both `EN:` and `DE:`", re.MULTILINE)
"""The line of a `CONTRIBUTING.md` that requires both summary blocks (module docstring "Both summary blocks")."""

_LINES_RULE = re.compile(
    r"^Lines of `(?P<section>Production impact|Depends on)`: (?P<names>`[^`\n]+`(?:, `[^`\n]+`)*)\.[ \t]*$",
    re.MULTILINE,
)
"""A line of a `CONTRIBUTING.md` that names the lines a section must answer (module docstring "Required lines"):
``Lines of `Depends on`: `Companion PRs`, `Merge order`.``"""
_NAME = re.compile(r"`([^`\n]+)`")


def lines_of(contributing: str) -> tuple[tuple[str, tuple[str, ...]], ...]:
    """The required lines per section that the `Lines of` lines of a `CONTRIBUTING.md` name (`_LINES_RULE`), in the
    order `PRODUCTION_IMPACT`, `DEPENDS_ON`; a section without such a line requires none, and a second line of the same
    section adds its names (each name once)."""
    found: dict[str, list[str]] = {}
    for match in _LINES_RULE.finditer(contributing):
        names = found.setdefault(match.group("section"), [])
        for name in _NAME.findall(match.group("names")):
            if name.strip() and name.strip() not in names:
                names.append(name.strip())
    return tuple((name, tuple(found[name])) for name in (PRODUCTION_IMPACT, DEPENDS_ON) if found.get(name))


_TITLE_RULE = re.compile(
    r"^Title: the first eight characters of the session id, then ` - `, then the title\.", re.MULTILINE
)
"""The line of a `CONTRIBUTING.md` that requires the title prefix (`TITLE`)."""
_SECTIONS_RULE = re.compile(r"^Required sections: `Production impact` and `Depends on`", re.MULTILINE)
"""The line of a `CONTRIBUTING.md` that requires the sections of a pull request text (module docstring)."""
TITLE = re.compile(r"^[0-9a-f]{8} - \S")
"""A title as the rule writes it: eight lower-case hexadecimal characters (the start of a session id), ` - `, the
title. Which session's id is not checked: a subagent may open the pull request of its main session's task."""
DOCS_ONLY = re.compile(r"^none\s*[-\u2013\u2014]+\s*docs\s+only\.?$", re.IGNORECASE)
"""The production impact of a Markdown-only pull request: `none - docs only` (also with an en or em dash)."""
PAGE_LINE = re.compile(
    r"^https?://[a-z0-9.-]{1,253}(?::[0-9]{1,5})?/github/"
    r"[A-Za-z0-9._-]{1,100}/[A-Za-z0-9._-]{1,100}/pull/[1-9][0-9]{0,9}$"
)
"""The address of a pull request's page on the platform (`https://<host>/github/<owner>/<repo>/pull/<number>`), which
the platform puts as the first line of a pull request text (PR-2279, ADR-702 amendment of 2026-12-23): as the first
line of a pull request text it stands before the summary and counts for no limit (`unlinked`)."""


def unlinked(body: str) -> str:
    """A pull request text without its first line when that line is exactly a page address (`PAGE_LINE`, up to a
    trailing carriage return, space or tab): the rules of the summary and the sections read the rest, so the line
    counts for no limit; any other text unchanged. Only the first line: an address further down is text as before."""
    line, _, rest = body.partition("\n")
    return rest if PAGE_LINE.fullmatch(line.rstrip(" \t\r")) else body


_RECORD_TITLE = re.compile(r"^(?:(?:First|Second) review\s+with\b|(?:Erster|Zweiter) Review\s+mit\b)")
"""The start of a review record's title as the guard reads it (`docs/a38.md`, "Review completion"; the prefixes of
`agent_cli.a38_review._review_titles`): `First review with <reviewer>`, `Second review with ...`, `Erster Review mit
...`, `Zweiter Review mit ...`, whatever follows the reviewer on the line (KONZEPT E-80). The words without `with` /
`mit` (`First review, then merge.`, `Second review round fixes`, `Erster Review-Fund`) are no title; a review result
after them is `_REPORTED`'s."""


def titled(body: str) -> bool:
    """True when a line of `body` outside code (also inside `<details>`, without emphasis, heading marks and tags,
    `<summary>First review ...`) starts with a review record's title (`_RECORD_TITLE`), whatever follows it: such a
    text claims to be a review run. Without the machine block it is refused with the guard's reason (`_unmarked`);
    with it, the guard's own parser judges it (`github.a38`)."""
    return any(_RECORD_TITLE.match(_text(line)) for line in without_code(body, inline=False).splitlines())


def kind(body: str, *, a38_review: bool) -> str:
    """`REVIEW`, `REPORT` or `TEXT` (module docstring), read as the guard reads a comment: from the raw text, a marker
    inside code included (`a38_review.looks_like_review`, `a38_guard.looks_like_report`, KONZEPT E-80), so no review
    record and no report reaches GitHub past the guard's check by sitting in a code block."""
    from agent_cli.a38_guard import looks_like_report  # noqa: PLC0415 - the guard's module is large

    if a38_review or looks_like_review(body):
        return REVIEW
    if looks_like_report(body):
        return REPORT
    return TEXT


CODE_LT = chr(0x2039)
"""A single left-pointing angle quotation mark: what `without_code(..., escaped=True)` writes for a `<` inside inline
code. No regex of this module reads it as the start of a tag or comment, so a tag in code cannot make `visible` fail or
break a line; unlike `\\<`, `_text` does not strip what follows it, so a tag in code stays an answer."""


def _upto(text: str, close: str) -> int:
    """Where `text` ends for a pattern whose every match ends with `close`: after its last `close`, 0 without one.
    Searched only up to there, the pattern finds the same matches, and it no longer scans the rest of the text again
    from every start that has no `close` after it (quadratic time)."""
    at = text.rfind(close)
    return at + len(close) if at >= 0 else 0


def _uncommented(text: str) -> str:
    """`text` without its HTML comments (`_COMMENT`), in linear time: every comment ends with `-->` (`<!-->` and
    `<!--->` too), so it is searched only up to the last `-->` (`_upto`)."""
    cut = _upto(text, "-->")
    return _COMMENT.sub("", text[:cut]) + text[cut:]


def _sub_tags(pattern: re.Pattern[str], replace: str, text: str) -> str:
    """`pattern.sub(replace, text)` for a pattern whose every match ends with `>` (`_ANY_TAG`, `_BREAK`), searched up to
    the last `>` of `text` (`_upto`). Every match also starts with `<`, so a text without one is returned at once."""
    if "<" not in text:
        return text
    cut = _upto(text, ">")
    return pattern.sub(replace, text[:cut]) + text[cut:]


def _escaped(span: str) -> str:
    """The text of code in which nothing is markup: no `<` starts a tag and no `](` makes a link (`_TARGET`)."""
    return span.replace("<", CODE_LT).replace("](", "] (")


def _code(span: str) -> str:
    return "code"


def _inline_code(line: str, replace: Callable[[str], str]) -> str:
    """`line` (no line break) with every inline code span replaced by `replace(span)`: the spans the pattern
    ``(`+)[^\\n]*?\\1`` replaces from left to right, found in linear time - the pattern itself tried every length of
    the opening run against the whole rest of the line (cubic time). A span starts at the first backtick from where
    the last one ended and opens with the longest part `k` of its run of `own` backticks that `k` later backticks
    close: inside the run itself when `2k <= own`, else the first later run of at least `k`, whose first `k` backticks
    end the span; a single backtick without any later one opens nothing. Most lines take a shortcut with the same
    spans: a line without a backtick has none, and in a line whose every run is one backtick each span is one backtick
    to the next (`_SINGLE_TICKS`)."""
    if "`" not in line:
        return line
    if "``" not in line:
        if replace is _code:  # the same word for every span
            return _SINGLE_TICKS.sub("code", line)
        return _SINGLE_TICKS.sub(lambda span: replace(span.group()), line)
    runs = [(found.start(), found.end()) for found in _TICKS.finditer(line)]
    longest = [0] * (len(runs) + 1)  # longest[r]: the longest run from runs[r] on
    for at in range(len(runs) - 1, -1, -1):
        longest[at] = max(longest[at + 1], runs[at][1] - runs[at][0])
    out: list[str] = []
    pos = at = 0
    while at < len(runs):
        start = max(runs[at][0], pos)
        own = runs[at][1] - start
        width = min(own, max(own // 2, longest[at + 1]))
        if not width:
            break
        if 2 * width <= own:
            end = start + 2 * width
        else:
            at += 1
            while runs[at][1] - runs[at][0] < width:
                at += 1
            end = runs[at][0] + width
        out.append(line[pos:start] + replace(line[start:end]))
        pos = end
        if pos == runs[at][1]:
            at += 1
    out.append(line[pos:])
    return "".join(out)


def without_code(body: str, *, inline: bool = True, escaped: bool = False, wordless: str = "code") -> str:
    """`body` with every line of a code block replaced by a line `code` and every inline code span by the word `code`:
    code is text, not markup, and a visible block counts with every line it shows. Code blocks as GitHub renders
    them: a fence of three or more backticks or tildes, closed by a fence of the same character at least as long or
    else open to the end of the text, and an indented block (four spaces or a tab) after a blank line. `inline` false
    keeps inline code: the lane lines of an A38 review comment quote their lane id that way; with `escaped` every `<`
    inside it becomes `CODE_LT`, so its text stays text (`visible`, `required`). `wordless`: the line put for a
    fence and for a line of a code block without a word (`_worded`), so an empty block reads as no text
    (`_unfilled`)."""
    out: list[str] = []
    fence: str | None = None
    indented = False
    blank = True
    for line in body.split("\n"):
        if fence is not None:
            closing = _FENCE_CLOSE.match(line)
            if closing and closing.group(1)[0] == fence[0] and len(closing.group(1)) >= len(fence):
                fence = None
                out.append(wordless)
            else:
                out.append(_code_line(line, wordless))
            continue
        opening = _FENCE_OPEN.match(line)
        if opening:
            fence = opening.group(1)
            out.append(wordless)
            blank = indented = False
            continue
        if not line.strip():
            out.append(line)
            blank = True
            continue
        indented = _INDENTED.match(line) is not None and (blank or indented)
        blank = False
        if indented:
            out.append(_code_line(line, wordless))
        elif inline:
            out.append(_inline_code(line, _code))
        else:
            out.append(_inline_code(line, _escaped) if escaped else line)
    return "\n".join(out)


def _code_line(line: str, wordless: str) -> str:
    """The line put for the line `line` of a code block (`without_code`)."""
    return "code" if wordless == "code" or _worded(_escaped(line)) else wordless


def plain(line: str) -> str:
    """A line as it reads without Markdown emphasis (`**`, `*`, `__`) and without a heading's `#` marks: what a person
    sees, so emphasis does not hide a review title or result. Every emphasis mark holds `*` or `__`: a line without
    either has none to remove."""
    text = _HEADING.sub("", line.strip())
    if "*" not in text and "__" not in text:
        return text.strip()
    return _EMPHASIS.sub("", text).strip()


def visible(body: str, *, hidden: str | None = None, inline: bool = True, wordless: str = "code") -> str | None:
    """What GitHub shows of `body` unfolded; None when a `<details>` tag has no partner. Hidden: HTML comments and the
    content of a closed `<details>`. Shown: everything else, the content of a `<details open>` and the `<summary>` of a
    shown `<details>` (as its own line, `_label`); `<details>`, `<summary>`, `<br>` and `<p>` break the line. Code is
    text (`without_code`), so a tag inside it is no tag. `hidden`: a line put where a closed `<details>` outside any
    other starts. `inline` false keeps the text of inline code with its tags escaped (`without_code`, `CODE_LT`), so the
    lines are those of the first reading (`required`: an answer that is only inline code). `wordless` as for
    `without_code`."""
    bare = without_code(body, inline=inline, escaped=not inline, wordless=wordless)
    text = _sub_tags(_BREAK, "\n", _uncommented(bare))
    kept: list[str] = []
    shown: list[bool] = []  # per enclosing <details>: True when it is open
    closed = 0  # how many of `shown` are False, so no tag scans the list again (module docstring "Linear time")
    start = 0
    label: int | None = None
    for match in _TAG.finditer(text, 0, _upto(text, ">")):
        closing, tag = bool(match.group(1)), match.group(2).lower()
        # the summary of a shown <details>: every <details> around the innermost one is open
        summary = tag == "summary" and bool(shown) and closed == (0 if shown[-1] else 1)
        # a summary ends at </summary>, or - as an HTML parser closes it - at the next <details> or </details>
        ends_label = label is not None and (tag == "details" or (summary and closing))
        if ends_label:
            kept.append(_label(text[label : match.start()]))
            label = None
        elif not closed:
            kept.append(text[start : match.start()] + "\n")  # a block tag ends the line before it
        if tag == "details":
            if closing and not shown:
                return None
            if closing:
                closed -= not shown.pop()
            else:
                opened = _OPEN.search(match.group(3)) is not None
                if hidden is not None and not opened and not shown:
                    kept.append(hidden + "\n")
                shown.append(opened)
                closed += not opened
        elif summary and not closing:
            label = match.end()
        start = match.end()
    if shown:
        return None
    kept.append(text[start:])
    return "".join(kept)


def _label(summary: str) -> str:
    """The visible line of a `<summary>`: none for a label (`LABEL_LIMIT`), else its text."""
    text = " ".join(summary.split())
    if len(text) <= LABEL_LIMIT and _SENTENCE_END.search(text) is None:
        return "\n"
    return f"\n{text}\n"


def sentences(lines: list[str]) -> int:
    """Sentences of the lines (module docstring)."""
    count = 0
    for line in lines:
        parts = _SENTENCE_END.split(_LIST_MARK.sub("", line))
        count += max(1, len([part for part in parts if _sub_tags(_ANY_TAG, "", part).strip()]))
    return count


def _too_long(count: int, limit: int, language: str, rule: Rule) -> Broken:
    return Broken(
        "summary_too_long",
        f"{count} {language} sentences or lines are visible outside <details>, but {rule.source} allows {limit}; keep"
        " the summary there and move everything else into <details><summary>Details</summary> ... </details>.",
    )


MISSING = Broken(
    "summary_missing",
    "The text is empty, but the comment rules (ADR-382) ask for a visible summary; write one English sentence, as an"
    " EN: block when the repository's CONTRIBUTING.md asks for labels.",
)
UNCLOSED = Broken(
    "details_unclosed",
    "A <details> tag has no partner, but the comment rules (ADR-382) hide everything but the summary in closed"
    " <details>; close every <details> with </details> and open every one.",
)
PULL_UNCLOSED = Broken(
    "details_unclosed",
    "A <details> tag has no partner, but the comment rules (ADR-382) hide everything but the summary and its sections"
    " (ADR-702) in closed <details>; close every <details> with </details> and open every one.",
)
"""`UNCLOSED` for a pull request text, which may also show its sections."""


def _missing(rule: Rule) -> Broken:
    start = "an EN: line and under it" if rule.labels else "it with"
    return Broken(
        "summary_missing",
        f"Nothing outside <details> summarises the text, but {rule.source} asks for a summary; start {start} a"
        " one-sentence English summary.",
        holds=not rule.both,
    )


def _no_german(rule: Rule) -> Broken:
    leave = "" if rule.both else " or leave the label out"
    return Broken(
        "summary_missing",
        f"The DE: label has no text under it ({rule.source}); write the German summary under it{leave}.",
        holds=not rule.both,
    )


def _no_block(rule: Rule) -> Broken:
    return Broken(
        "summary_missing",
        f"The summary has no German block, but {rule.source} asks for the same summary in English and in German; add"
        " `**DE:** <the same in German>` below the English block and above the first section.",
        holds=False,
    )


def _no_english(rule: Rule) -> Broken:
    return Broken(
        "summary_labels",
        f"The summary has no English block with its label EN:, but {rule.source} asks for the same summary in English"
        " and in German; start the text with `**EN:** <summary>`, then a blank line and"
        " `**DE:** <the same in German>`.",
        holds=False,
    )


def _labels(rule: Rule) -> Broken:
    if rule.both:
        return Broken(
            "summary_labels",
            f"The labels are wrong for {rule.source}: the text starts with `**EN:** <summary>`, then a blank line and"
            " `**DE:** <the same in German>`, each label once at the start of its line, with nothing visible before"
            " EN:.",
        )
    return Broken(
        "summary_labels",
        f"The labels are wrong for {rule.source}: EN: comes first and DE: may follow, each once and alone on its own"
        " line, with nothing visible before EN:.",
    )


_SECTIONS = f"after the summary a pull request text may show only the sections {PRODUCTION_IMPACT} and {DEPENDS_ON}"


def _unknown(heading: str) -> Broken:
    return Broken(
        "section_unknown",
        f"The heading {heading[:LABEL_LIMIT] or '<hN>'} is visible after a section, but {_SECTIONS} (ADR-702);"
        " move it and its text into <details><summary>Details</summary> ... </details>.",
    )


def _underlined(text: str) -> Broken:
    return Broken(
        "section_unknown",
        f"The line of - or = under {text[:LABEL_LIMIT]} makes it a heading after a section, but {_SECTIONS}"
        " (ADR-702); put a blank line above the line of - or = or remove it.",
    )


def _label_after_sections() -> Broken:
    return Broken(
        "summary_labels",
        f"An EN: or DE: label is visible after a section, but the labeled summary comes first and {_SECTIONS}"
        " (ADR-702); move the label and its text above the first section.",
    )


def _after_sections(rule: Rule) -> Broken:
    return Broken(
        "summary_missing",
        f"A section comes before the summary, but {rule.source} asks for the summary first and {_SECTIONS} (ADR-702);"
        " move the summary above the sections.",
    )


def _repeated(name: str) -> Broken:
    return Broken(
        "section_repeated",
        f"The section {name} is visible more than once, but {_SECTIONS}, each once (ADR-702); merge them into one.",
    )


def _section_too_long(name: str, count: int) -> Broken:
    return Broken(
        "section_too_long",
        f"The section {name} shows {count} sentences or lines outside <details>, but a section may show at most"
        f" {SECTION_LIMIT} (ADR-702); keep it short and move the rest into <details><summary>Details</summary> ..."
        " </details>.",
    )


def _labeled(lines: list[str], rule: Rule) -> list[Broken]:
    """The labeled summary: `EN:` first, then English, then `DE:` and German (optional unless `rule.both`)."""
    if rule.both and EN not in lines:
        return [_no_english(rule)]
    stray = any(_LABELED.match(line) for line in lines if line not in (EN, DE))
    if stray or lines[0] != EN or lines.count(EN) != 1 or lines.count(DE) > 1:
        return [_labels(rule)]
    split = lines.index(DE) if DE in lines else len(lines)
    english, german = lines[1:split], lines[split + 1 :]
    found: list[Broken] = []
    if not english:
        found.append(_missing(rule))
    if split < len(lines) and not german:
        found.append(_no_german(rule))
    if split == len(lines) and rule.both:
        found.append(_no_block(rule))
    if sentences(english) > rule.en:
        found.append(_too_long(sentences(english), rule.en, "English", rule))
    if sentences(german) > rule.de:
        found.append(_too_long(sentences(german), rule.de, "German", rule))
    return found


def _unfilled(body: str, rule: Rule) -> list[Broken]:
    """The blocks without words of the pull request text `body`, whose `<details>` are closed, under a rule that
    requires both (`rule.both`), wherever its labels stand: a block goes from its label to the next label, section or
    closed `<details>`, and a line of only tags, punctuation, spaces or a placeholder is no text (`_worded`), also
    inside inline code and a code block."""
    marked: list[str] = []
    _scan((visible(body, hidden=_HIDDEN, inline=False, wordless="") or "").splitlines(), rule, marked)
    labels: set[str] = set()
    filled: set[str] = set()
    current = ""
    for line in marked:
        if line == _HIDDEN:
            current = ""
            continue
        label = _LABEL.match(line)
        if label is not None:
            current = f"{label.group(1)}:"
            labels.add(current)
        if current and _worded(label.group(2) if label is not None else line):
            filled.add(current)
    found = [] if EN in filled else [_missing(rule)]
    if DE not in filled:
        found.append(_no_german(rule) if DE in labels else _no_block(rule))
    return found


def _worded(line: str) -> bool:
    """True when a person reads a word in `line`: more than tags, character references (`&nbsp;`), the backticks of
    inline code, the address of a link or an image, the marks the line starts with (`_MARKERS`) and an answer that is
    no answer (`_PLACEHOLDER`)."""
    text = _answer_text(_ANGLED.sub(_bare, line))  # the addresses in `<...>` first: they are no tags
    text = _TARGET.sub(r"\1\2", _TARGET.sub(r"\1\2", text))  # twice: an image may be the text of a link
    text = _REFERENCE.sub(" ", text).replace("`", "").strip()
    return _PLACEHOLDER.match(_MARKERS.sub("", text)) is None


def _bare(found: re.Match[str]) -> str:
    """The start of a link's parentheses `found` (`_ANGLED`) with an address that reads the same with a link around it
    and without: a dash, and behind it the address of an autolink, which a person reads when there is no link."""
    link = _AUTOLINK.fullmatch(found.group(1))
    return "](-" + (_ADDRESS_MARKS.sub("", link.group(1)) if link else "")


def _above_unclosed(body: str) -> str:
    """The text above the first `<details>` tag without a partner, for a text that has one (`visible` is None)."""
    text = _uncommented(without_code(body, inline=False, escaped=True, wordless=""))
    opened: list[int] = []
    for tag in _TAG.finditer(text, 0, _upto(text, ">")):
        if tag.group(2).lower() != "details":
            continue
        if not tag.group(1):
            opened.append(tag.start())
        elif opened:
            opened.pop()
        else:
            opened = [tag.start()]
            break
    return text[: opened[0]] if opened else text


def summary(body: str, rule: Rule, *, pull: bool = False, page_line: bool = False) -> list[Broken]:
    """The broken visible rules of `body` under `rule`, empty when it keeps them; `pull`: a pull request text, which
    needs the labels of a rule that has them also for one sentence and may show the sections (module docstring); with
    `page_line` (the switch `pull_page_link` is on) the first line of a pull request text that is exactly a page
    address counts for nothing (`unlinked`)."""
    body = unlinked(body) if pull and page_line else body
    shown = visible(body, hidden=_HIDDEN)
    if shown is None:
        blocks = _unfilled(_above_unclosed(body), rule) if pull and rule.both else []
        return [PULL_UNCLOSED if pull else UNCLOSED, *blocks]
    if pull:
        lines, found = sections(shown.splitlines(), rule)
        lines = _labels_apart(lines) if rule.both else lines
    else:
        every = [line.strip() for line in shown.splitlines()]
        lines, found = [line for line in every if line and line != _HIDDEN], []
    if not lines:
        return _once([*found, _missing(rule)])
    found = [*found, *_summary(lines, rule, pull=pull)]
    if pull and rule.both and all(item.holds for item in found):
        found += _unfilled(body, rule)  # no block is named missing yet
    return _once(found)


def _labels_apart(lines: list[str]) -> list[str]:
    """The summary lines with each label (`_LABEL`) plain and alone on its line and the text behind it on the next."""
    found: list[str] = []
    for line in lines:
        label = _LABEL.match(line)
        if label is None:
            found.append(line)
            continue
        found.append(f"{label.group(1)}:")
        found += [label.group(2)] if label.group(2) else []
    return found


def _summary(lines: list[str], rule: Rule, *, pull: bool) -> list[Broken]:
    """The broken rules of the summary lines (`summary`)."""
    if sentences(lines) == 1 and _LABELED.match(lines[0]) is None and not (pull and rule.labels):
        return []
    if EN in lines or DE in lines:
        return _labeled(lines, rule)
    if any(_LABELED.match(line) for line in lines):
        return [_labels(rule)]
    found = [_no_english(rule) if rule.both else _labels(rule)] if rule.labels else []
    if sentences(lines) > rule.en:
        found.append(_too_long(sentences(lines), rule.en, "English", rule))
    return found


def sections(lines: list[str], rule: Rule) -> tuple[list[str], list[Broken]]:
    """The non-blank stripped summary lines of a pull request text's visible `lines` (`_HIDDEN` where a closed
    `<details>` outside any other starts) and the broken rules of its sections (module docstring, ADR-702)."""
    summary_lines, found, _texts = _scan(lines, rule, [])
    return summary_lines, found


def _scan(lines: list[str], rule: Rule, marked: list[str]) -> tuple[list[str], list[Broken], dict[str, list[str]]]:
    """`sections`, and the visible lines of each section that is shown (the text after the `:` of its heading line
    first, when there is one). `marked` takes the summary lines with `_HIDDEN` where a section or a closed
    `<details>` ends a block of the summary (`_unfilled`)."""
    summary_lines: list[str] = []
    texts: dict[str, list[str]] = {}
    counted: dict[str, int] = {}
    found: list[Broken] = []
    current: str | None = None
    early = False
    above = ""  # the stripped line directly above; "" after a blank line and where a closed <details> starts
    block = ""  # the block the line above belongs to (`_block`)
    last = ""  # the block of the last non-blank line: a list item's next paragraph keeps its list
    for raw in lines:
        line = raw.strip()
        line_above, above = above, line
        block_above = _carried(raw, line_above, block, last)
        block = _block(line, block_above, line_above)
        if line == _HIDDEN:
            current, above, block, last = None, "", "", ""
            marked.append(_HIDDEN)
            continue
        if not line:
            continue
        last = block
        start = None if _continues(raw, line_above, block_above) else _SECTION.match(_text(line))
        if start is not None:
            name = PRODUCTION_IMPACT if start.group("impact") else DEPENDS_ON
            early = early or not (counted or summary_lines)
            if name in counted:
                found.append(_repeated(name))
            rest = (start.group("rest") or "").strip()
            counted[name] = counted.get(name, 0) + (sentences([rest]) if rest else 0)
            texts.setdefault(name, []).extend([rest] if rest else [])
            current = name
            marked.append(_HIDDEN)
            if not (_HEADING.match(line) or _HTML_HEADING.match(line)):
                block = _START
        elif block_above == _START and _UNDERLINE.match(line):
            continue  # the setext underline of the section's own paragraph heading
        elif counted and (_LABEL if rule.both else _LABELED).match(line):
            found.append(_label_after_sections())
        elif counted and _heading(raw, line_above, block_above):
            found.append(_underlined(_text(line_above)) if _UNDERLINE.match(line) else _unknown(_text(line)))
        elif current is not None:
            labelled = _labelled_item(line, dict(rule.lines).get(current, ()))
            counted[current] += 0 if labelled else sentences([line])
            texts[current].append(raw.rstrip())  # with its indent: a required line's answer may be its sub-item
        else:
            summary_lines.append(line)
            marked.append(line)
    if early and summary_lines:
        found.append(_after_sections(rule))
    found += [_section_too_long(name, count) for name, count in counted.items() if count > SECTION_LIMIT]
    return summary_lines, found, texts


def _text(line: str) -> str:
    """A line as a person reads it: without heading marks (also a closing `##`), emphasis and tags (`<h2>Notes</h2>`:
    `Notes`)."""
    text = _sub_tags(_ANY_TAG, "", plain(line)).strip()
    if _HEADING.match(line):
        text = _CLOSING_HASHES.sub("", text)
    return _UNDERSCORE.sub(r"\1", text).strip()


def _block(line: str, block: str, above: str = "") -> str:
    """The block a stripped visible `line` belongs to for the setext rule, given the `block` of the line
    above and that line (`above`): `_LIST` for a list item and `_QUOTE` for a block quote whose text is a
    paragraph, and the lines that continue it; the block above for another paragraph line (`_START`
    continues a section's own paragraph heading) and for an ordered item other than `1.` directly below a
    paragraph line, which continues that paragraph; "" for a blank line, a heading, a rule - also a spaced
    one, `- - -` - or code (`without_code` made every code line the word `code`); `_CLOSED_*` for an item or
    quote that is empty or holds a heading or a rule, which no line continues lazily, so the paragraph line
    after it gets ""."""
    if not line or line == "code" or _HEADING.match(line) or _HTML_HEADING.match(line):
        return ""
    if _UNDERLINE.match(line) or _THEMATIC.match(line):
        return ""
    item = _LIST_ITEM.match(line)
    if item:
        number = _ORDERED.match(line)
        if number and int(number.group(1)) != 1 and _paragraph(above) and block not in (_LIST, _QUOTE):
            return block
        return _LIST if _lazy(line[item.end() :]) else _CLOSED_ITEM
    if line.startswith(">"):
        return _QUOTE if _lazy(line[1:]) else _CLOSED_QUOTE
    return "" if block in _CLOSED else block


def _lazy(text: str) -> bool:
    """True when the text of a list item or block quote is a paragraph (also only inline code, which `without_code`
    made the word `code`, or a line of `=`), which the next line may continue."""
    text = text.strip()
    if not text or _HEADING.match(text) or _HTML_HEADING.match(text):
        return False
    return not _THEMATIC.match(text)


def _carried(raw: str, above: str, block: str, last: str) -> str:
    """The block of the line above the visible line `raw`: `_LIST` for a list item's next paragraph - indented,
    after a blank line `above`, when the last non-blank line belongs to a list item (`last`) - else `block`."""
    if raw.strip() and not above and last in (_LIST, _CLOSED_ITEM) and _ITEM_TEXT.match(raw):
        return _LIST
    return block


def _paragraph(line: str) -> bool:
    """True when the stripped visible `line` is a paragraph line: not blank, no code, heading or rule."""
    if not line or line == "code" or _HEADING.match(line) or _HTML_HEADING.match(line):
        return False
    return not (_UNDERLINE.match(line) or _THEMATIC.match(line))


def _continues(raw: str, above: str, block: str) -> bool:
    """True when the visible line `raw` cannot start a section: a list item, a line that continues a list item
    or a block quote (`block`) unless it is a `#` or HTML heading, which ends them, and a line indented by four
    spaces or a tab below a paragraph line `above`, which continues that paragraph."""
    line = raw.strip()
    if _LIST_ITEM.match(line) or (_INDENTED.match(raw) and _paragraph(above)):
        return True
    return block in (_LIST, _QUOTE) and not (_HEADING.match(line) or _HTML_HEADING.match(line))


def _heading(raw: str, above: str, block: str) -> bool:
    """True when the visible line `raw` is a heading: `#` marks, an HTML heading, or a setext underline
    directly below a paragraph line `above` that is not part of a list item or block quote (`block`). Below
    a blank line, a `#` or HTML heading, a rule, code, a list item or a block quote (also their continuation
    lines) a line of `-` is a thematic break and a line of `=` text; indented by four spaces or a tab below a
    paragraph line any line - also `#` marks - continues that paragraph."""
    line = raw.strip()
    if _INDENTED.match(raw) and _paragraph(above):
        return False
    if _HEADING.match(line) or _HTML_HEADING.match(line):
        return True
    if not _UNDERLINE.match(line) or _INDENTED.match(raw) or block in (_LIST, _QUOTE, *_CLOSED):
        return False
    return _paragraph(above)


def _once(found: list[Broken]) -> list[Broken]:
    """`found` without repeated refusals."""
    return list(dict.fromkeys(found))


def shape(body: str, *, a38_review: bool) -> list[Broken]:
    """The refusals that depend on the kind of the text alone (module docstring)."""
    if mixes_report_and_review(body):  # the raw text, as the guard reads it (KONZEPT E-80)
        return [Broken("review_mixed", f"The guard says: {GUARD_MIXED}; post the report and the review apart.")]
    found = kind(body, a38_review=a38_review)
    if found == REVIEW:
        return []
    if found == REPORT:
        try:
            parse_comment(body)
        except LocalCiError as error:
            if BEGIN_MARK not in body and END_MARK not in body:
                # only the name: the guard reads such a comment as a report too (`looks_like_report`, KONZEPT E-80)
                return [Broken("local_ci_report_invalid", NAMED_REPORT)]
            return [
                Broken(
                    "local_ci_report_invalid",
                    f"The local CI report does not parse ({error}); post the generated report.md unchanged.",
                )
            ]
    unmarked = _unmarked(body)
    if unmarked or found != REPORT:
        return unmarked
    # the guard reads only a report's block: its visible text keeps the shape `a38 run` writes
    return summary(body, REPORT_RULE)


def _unmarked(body: str) -> list[Broken]:
    """`review_unmarked` for a text with the shape of an A38 review comment or with review results (module
    docstring), empty otherwise."""
    runs = reports_review(body)
    shaped = any(_REVIEW_SHAPE.match(plain(line)) for line in without_code(body, inline=False).splitlines())
    if not shaped and not runs and not titled(body):
        return []
    what = "reports review results" if runs and not shaped else "has the shape of an A38 review comment"
    both = f"; it names both review runs, and the guard says: {GUARD_BOTH_RUNS}" if len(runs) > 1 else ""
    return [
        Broken(
            "review_unmarked",
            f"This text {what} and the guard says: {GUARD_NO_MARKER}{both}; post each review run as its own comment"
            " as docs/a38.md and examples/a38-review-comments.md define it, with a38_review: true.",
        )
    ]


def pull_shape(body: str) -> list[Broken]:
    """The refusals of a pull request text or title by its content: the guard reads a review and a local CI report only
    from a comment of its own, so a pull request text carries no review block, no review record's title (`titled`), no
    review results and no report marker (KONZEPT E-80); `text_gate.judge` applies it to a given title as well."""
    if looks_like_review(without_code(body)):
        return [
            Broken(
                "review_unmarked",
                "A pull request text is no review comment and the guard reads a review only from a comment of its"
                " own; post each review run as its own comment as docs/a38.md defines it, with a38_review: true.",
            )
        ]
    code_free = without_code(body)
    if BEGIN_MARK in code_free or END_MARK in code_free:
        return [
            Broken(
                "local_ci_report_invalid",
                "A pull request text is no local CI report and the guard reads the report only from a comment of the"
                " author's own (KONZEPT E-80); post the generated report.md unchanged as its own comment.",
            )
        ]
    return _unmarked(body)


def _asides(line: str) -> dict[int, int]:
    """Where the aside `\\([^)]*\\)` that starts at each `(` of `line` ends: after the next `)`; a `(` without a later
    `)` opens none. One pass from the end of the line."""
    ends: dict[int, int] = {}
    close = -1
    for paren in reversed([found.start() for found in _PARENS.finditer(line)]):
        if line[paren] == ")":
            close = paren + 1
        elif close >= 0:
            ends[paren] = close
    return ends


def _ways(line: str, end: int, asides: dict[int, int]) -> list[int]:
    """Where a run of a chain of `_REPORTED` may end when its name or number ends at `end`, in the order the pattern
    tries them: after its aside (`(?:\\s*\\([^)]*\\))?`) when one follows, else, or then, at `end`."""
    opened = _OPENS.match(line, end)
    if opened is not None and opened.end() - 1 in asides:
        return [asides[opened.end() - 1], end]
    return [end]


def _steps(line: str, at: int, asides: dict[int, int]) -> list[int]:
    """Where one more run of a chain of `_REPORTED` (a join, then a run's name or a number alone) may end from
    `at`, in the order the pattern tries them. A join's spaces are taken whole: a name or a number never starts with a
    space, so a shorter join leaves no run behind it."""
    joined = _JOINED.match(line, at)
    if joined is None:
        return []
    run = _RUN_NAME.match(line, joined.end()) or _NUMBER.match(line, joined.end())
    return [] if run is None else _ways(line, run.end(), asides)


def _rest(line: str, at: int, asides: dict[int, int], ends: dict[int, int | None]) -> int | None:
    """Where the rest of `_REPORTED` after its first run - further joined runs, then the link and the result - ends
    when it starts at `at`, as the pattern decides it: one more run first, in the order of `_steps`, else the link and
    the result at `at` (`_TAIL`); None when nothing matches. Each start is decided once (`ends`), without recursion."""
    stack = [at]
    while stack:
        here = stack[-1]
        if here in ends:
            stack.pop()
            continue
        nexts = _steps(line, here, asides)
        undecided = [step for step in nexts if step not in ends]
        if undecided:
            stack.extend(undecided)
            continue
        end = next((ends[step] for step in nexts if ends[step] is not None), None)
        if end is None:
            tail = _TAIL.match(line, here)
            end = None if tail is None else tail.end()
        ends[here] = end
        stack.pop()
    return ends[at]


def _reported(line: str) -> Iterator[tuple[int, int]]:
    """The spans of the matches of `_REPORTED` in `line`, exactly those its `finditer` yields, in linear time. The
    pattern itself scanned to the next `)` again from every aside (`review 1 (` repeated) and walked the rest of a chain
    of joined runs again from every run of it (quadratic time); here every aside's end is found in one pass
    (`_asides`) and the rest of the pattern is decided once per position (`_rest`), in the order the pattern tries its
    ways, so the first way that matches is the pattern's. The asides are found only in a line that names a run."""
    asides: dict[int, int] | None = None
    ends: dict[int, int | None] = {}
    end = 0
    for start in _RUN_AT.finditer(line):
        at = start.start()
        if at < end:
            continue
        if asides is None:
            asides = _asides(line)
        for way in _ways(line, start.end(1), asides):
            found = _rest(line, way, asides, ends)
            if found is not None:
                end = found
                yield at, found
                break


def reports_review(body: str) -> set[str]:
    """The review runs (`first`, `second`) that lines of `body` report a result of (module docstring)."""
    runs: set[str] = set()
    for line in without_code(body).splitlines():
        read = plain(line)
        if _REVIEW_WORD.search(read) is None:
            continue
        for start, end in _reported(read):
            reported = read[start:end]
            named = _RUN.finditer(reported)
            runs |= {name for match in named for name, text in match.groupdict().items() if text}
            numbers = _ALSO.finditer(_ASIDE.sub("", reported))
            runs |= {"first" if match.group(1) == "1" else "second" for match in numbers}
    return runs


def exempt(body: str, *, a38_review: bool) -> bool:
    """True for the kinds that have their own format check (an A38 review comment, a local CI report)."""
    return kind(body, a38_review=a38_review) != TEXT


def title_of(title: str, rule: Rule) -> list[Broken]:
    """`title_prefix` for a title without the prefix the rule requires (`TITLE`), empty otherwise."""
    if not rule.title_prefix or TITLE.match(title):
        return []
    return [
        Broken(
            "title_prefix",
            f"The title does not start with the first eight characters of the session id and ` - `, but {rule.source}"
            " asks for it; write the title as `<first eight characters of the session id> - <title>`.",
        )
    ]


def _section_missing(name: str, rule: Rule, *, empty: bool) -> Broken:
    what = "is empty" if empty else "is not visible"
    named = dict(rule.lines).get(name)
    fill = (
        f"its lines {', '.join(named)} from .github/PULL_REQUEST_TEMPLATE.md, each answered"
        if named
        else "at most six sentences or lines"
    )
    return Broken(
        "section_missing",
        f"The section {name} {what}, but {rule.source} requires the sections {PRODUCTION_IMPACT} and {DEPENDS_ON}"
        f" after the summary of every pull request that changes more than Markdown files; add `## {name}` with {fill}"
        " (`none` and its reason when there is nothing to say).",
    )


MANY_FILES = 500
"""The guard's ceiling of a file list it trusts (`agent_cli.readme_only.MAX_FILES`): a pull request with this many
changed files or more is not Markdown-only (CONTRIBUTING.md "Pull request text")."""


def _docs_only(rule: Rule, *, markdown_only: bool, many: bool = False) -> Broken:
    if many:
        text = (
            f"The production impact says `none - docs only`, but this pull request changes {MANY_FILES} or more files,"
            f" and {rule.source} counts such a pull request as not Markdown-only whatever its files are: it shows both"
            " sections; state its real production impact."
        )
    elif markdown_only:
        text = (
            f"This pull request changes only Markdown files, and {rule.source} asks it to show the line"
            " `Production impact: none - docs only`; write that line after the summary."
        )
    else:
        text = (
            f"The production impact says `none - docs only`, but this pull request changes files other than Markdown"
            f" ({rule.source}); state its real production impact."
        )
    return Broken("docs_only_impact", text)


def required(
    body: str, rule: Rule, *, markdown_only: bool, many: bool = False, page_line: bool = False
) -> list[Broken]:
    """The broken required parts of a pull request text's sections (module docstring, "Required parts"): a pull
    request that changes more than Markdown files shows both sections, each with text, and no `none - docs only`
    impact; a Markdown-only one shows `Production impact: none - docs only` (and may show `Depends on`). `many`: the
    pull request changes `MANY_FILES` or more files, so it is not Markdown-only (its own refusal of the docs-only
    impact)."""
    if not rule.sections:
        return []
    if page_line:
        body = unlinked(body)  # the first line that is exactly a page address counts for nothing (PR-2279)
    shown = visible(body, hidden=_HIDDEN)
    if shown is None:
        return []  # `details_unclosed` (`summary`)
    _lines, _found, texts = _scan(shown.splitlines(), rule, [])
    impact = texts.get(PRODUCTION_IMPACT)
    docs = impact is not None and len(impact) == 1 and DOCS_ONLY.match(_text(impact[0])) is not None
    # the lines of the shown sections; the docs-only line stands for the lines of `Production impact`, and a
    # Markdown-only pull request is judged there by `docs_only_impact` alone
    answered = {
        name: lines
        for name, lines in texts.items()
        if lines and not (name == PRODUCTION_IMPACT and (docs or markdown_only))
    }
    # the same sections with the text of inline code kept and its tags escaped (`CODE_LT`): an answer that is only
    # inline code is judged on its text, and a tag in code anywhere cannot make this reading fail or shift its lines
    coded = visible(body, hidden=_HIDDEN, inline=False)
    raw = _scan(coded.splitlines(), rule, [])[2] if coded is not None else {}
    if markdown_only:
        return [*([] if docs else [_docs_only(rule, markdown_only=True)]), *unanswered(answered, rule, raw)]
    found: list[Broken] = []
    for name in (PRODUCTION_IMPACT, DEPENDS_ON):
        if name not in texts or not texts[name]:
            found.append(_section_missing(name, rule, empty=name in texts))
    if docs:
        found.append(_docs_only(rule, markdown_only=False, many=many))
    return [*found, *unanswered(answered, rule, raw)]


_BULLET = re.compile(r"^[-*+][ \t]+")
"""The marker of a list item that may hold a required line (module docstring "Required lines")."""
_PLACEHOLDER = re.compile(r"^(?:todo|tbd|tba|n/?a)?[\W_]*$", re.IGNORECASE)
"""An answer that is no answer: nothing (also what is left of an HTML comment, the template's placeholder), only
punctuation (`-`, `...`, `?`), `TODO`, `TBD`, `TBA` or `n/a`. One run of punctuation, never two in a row, which split
a long run in every way before they failed (quadratic time)."""
_REFERENCE = re.compile(r"&(?:#[xX]?[0-9a-fA-F]{1,7}|[A-Za-z][A-Za-z0-9]{1,31});")
"""An HTML character reference (`&nbsp;`, `&#160;`): alone it is no word (`_worded`)."""
_PLAIN = r"(?:[^ \t()\\]|\\[()\\]?)*+"
"""The characters of an address without a bare parenthesis; possessive, so a long one is read once."""
_NESTED = 32
"""How deep the parentheses of an address may nest, the bound of GitHub's own Markdown."""
_ADDRESS = rf"{_PLAIN}(?:\(" * _NESTED + _PLAIN + rf"\){_PLAIN})*+" * _NESTED
"""An address with balanced parentheses and without a space (a no-break space is none), as Markdown reads it."""
_LINK_TEXT = r"((?:[^\[\]\\]|\\.|\[(?:[^\[\]\\]|\\.)*+\])*+)"
"""The text of a link or an image, also with a pair of brackets in it; a backslash takes the next character with it."""
_LINK_TITLE = r"""(?:"(?:[^"\\]|\\.)*+"|'(?:[^'\\]|\\.)*+'|\((?:[^()\\]|\\.)*+\))"""
"""The title of a link or an image, with escaped quotes in it."""
_LINK_END = rf"(?:\s++{_LINK_TITLE})?\s*+\)"
"""What follows the address of a link or an image."""
_ANGLED = re.compile(rf"\]\(\s*+(<(?:[^<>\\]|\\.)*+>)(?={_LINK_END})")
"""The start of a link's parentheses with an address in `<...>`, which may hold spaces and is no tag (`_worded`)."""
_ADDRESS_MARKS = re.compile(r"[()\\]")
"""The characters an address without `<...>` holds only in pairs or escaped (`_bare`)."""
_TARGET = re.compile(rf"(\\.)|!?\[{_LINK_TEXT}\]\(\s*+{_ADDRESS}{_LINK_END}")
"""A link or an image with its address and title, which nobody sees; its text is group 2 (`_worded`). Group 1 is an
escaped character, which stays: an escaped bracket starts no link, and no search starts again at each of many
(quadratic time). Other words in the parentheses (`[](Two words.)`) make no link, so a person reads them."""
_MARKERS = re.compile(r"^(?:(?:>|(?:[-+]|#{1,6}|\d{1,9}[.)]|\[[ xX]\])(?=\s|$))\s*)+")
"""The marks a line starts with: list items, block quotes (also without a space, `>Text`), headings and check boxes,
also nested (`_worded`)."""
_NONE = re.compile(
    r"^[\W_]*(?:none|nope|nothing|nobody|no|nein|keiner|keine?|nichts|not\s+applicable|not\s+needed)(?![^\W_])",
    re.IGNORECASE,
)
"""A bare negative at the start of an answer, also behind punctuation or emphasis (`(none)`, `_none_`, `- none`), which
needs its reason (`NONE_REASON`); it ends before any character that is no letter or digit (`_` included)."""
_WORD = re.compile(r"[^\W_]+")
NONE_REASON = 3
"""The fewest words of the reason after an answer's bare negative (`none - no process reads the table`)."""
_AUTOLINK = re.compile(r"<([A-Za-z][A-Za-z0-9.+-]{1,31}:[^\s<>]*|[^\s<>@]+@(?=[^\s<>@]*?[^\s<>@]\.[^\s<>@])[^\s<>@]+)>")
"""An autolink (`<https://github.com/o/r/pull/12>`, `<a@b.c>`): a link GitHub shows, no tag, so an answer keeps it. The
domain of a mail address is one run with a `.` neither first nor last, checked ahead (`(?=...)`) rather than split at
every `.` of the run before it fails (quadratic time)."""
_CODE_ONLY = re.compile(r"^code(?:\W+code)*\W*$")
"""An answer that `without_code` made only the word `code`: it is judged on its raw text (`_answers`)."""


def _answer_text(text: str) -> str:
    """A part of a visible line as a person reads it (`_text`), with the target of an autolink kept."""
    return _text(_AUTOLINK.sub(r"\1", text))


def _name_pattern(name: str) -> re.Pattern[str]:
    """A required line's name (also in bold or in `_..._`), its colon and the answer after it."""
    named = r"\s+".join(map(re.escape, name.split()))
    return re.compile(rf"^_?{named}_?\s*:_?(.*)$", re.IGNORECASE)


def _labelled_item(line: str, names: tuple[str, ...]) -> bool:
    """True for a stripped visible list item that is a required line of its section (`names`) with nothing after its
    colon: it counts no sentence of its section (`SECTION_LIMIT`), since its sub-items or continuation lines answer it
    and count instead. Every other item that ends in a colon counts as before."""
    if _LIST_ITEM.match(line) is None:
        return False
    text = _item_text(line)
    return any((found := _name_pattern(name).match(text)) and not found.group(1).strip() for name in names)


def _indent(raw: str) -> int:
    return len(raw.expandtabs(4)) - len(raw.expandtabs(4).lstrip())


def _item_text(raw: str) -> str:
    """A visible line as a person reads it, without its list marker, with the target of an autolink kept."""
    line = raw.strip()
    item = _LIST_ITEM.match(line)
    return _answer_text(line[item.end() :] if item else line)


def _continuation(lines: list[str], at: int) -> str:
    """The text of the list item `lines[at]`'s continuation: its indented sub-items and lazy lines, up to the next item
    at the same level or above (the answer of a required line whose colon has nothing after it)."""
    level = _indent(lines[at])
    found: list[str] = []
    for index in range(at + 1, len(lines)):  # by index: a slice of the rest would copy it for every item
        raw = lines[index]
        if _LIST_ITEM.match(raw.strip()) and _indent(raw) <= level:
            break
        found.append(_item_text(raw))
    return " ".join(part for part in found if part)


def _bulleted(raw: str) -> str | None:
    """The text of the list item `raw` after its marker (`_BULLET`) as `_name_pattern` reads it; None for any other
    line."""
    bullet = _BULLET.match(raw.strip())
    return _answer_text(raw.strip()[bullet.end() :]) if bullet else None


def _answer_at(lines: list[str], at: int, pattern: re.Pattern[str]) -> str | None:
    """The answer of the list item `lines[at]` when it is the line `pattern` names: the text after its colon, else
    the item's continuation (`_continuation`); None for any other line."""
    text = _bulleted(lines[at])
    matched = pattern.match(text) if text is not None else None
    if matched is None:
        return None
    answer = matched.group(1).strip()
    return answer if answer else _continuation(lines, at)


def _answers(lines: list[str], items: list[str | None], name: str, kept: list[str]) -> tuple[str | None, bool]:
    """The answer of the shown line `name` in the first list item of a section's `lines` that holds it (`_answer_at`;
    `items`: `_bulleted` of each line), None when no item holds it, and whether a further item holds it too. The name
    may be in bold or in `_..._`. An answer that is only inline code (`without_code` made it the word `code`) is read
    from the same line of `kept`, the section read with its inline code kept, without its backticks. `unanswered`
    judges the first answer alone and refuses a line shown more than once, so only the first item's answer is read and
    its continuation built: a further item is only matched, and many required items with nothing after their colon,
    nested or not, cost linear time."""
    pattern = _name_pattern(name)
    found: str | None = None
    for at, text in enumerate(items):
        matched = pattern.match(text) if text is not None else None
        if matched is None:
            continue
        if found is not None:
            return found, True
        answer = matched.group(1).strip() or _continuation(lines, at)  # as `_answer_at`
        if _CODE_ONLY.match(answer) and len(kept) == len(lines):
            # the raw line holds the same item; a raw line read otherwise (no answer there) keeps `code`
            answer = (_answer_at(kept, at, pattern) or answer).replace("`", "").strip()
        found = answer
    return found, False


def _bare_negative(answer: str) -> bool:
    """True for an answer that starts with a bare negative (`_NONE`) and gives fewer than `NONE_REASON` words after
    it."""
    negative = _NONE.match(answer)
    return negative is not None and len(_WORD.findall(answer[negative.end() :])) < NONE_REASON


def unanswered(texts: Mapping[str, list[str]], rule: Rule, raw: Mapping[str, list[str]] | None = None) -> list[Broken]:
    """The broken required lines of the shown sections `texts` (module docstring "Required lines"), one refusal per
    code that names every line it concerns; `raw`: the same sections read with their inline code kept (`_answers`)."""
    by_code: dict[str, list[str]] = {}
    for section, names in rule.lines:
        if section not in texts:
            continue  # a missing or empty section is `section_missing` alone
        lines = texts[section]
        items = [_bulleted(line) for line in lines]  # read once for every name of the section
        kept = (raw or {}).get(section, [])
        for name in names:
            answer, repeated = _answers(lines, items, name, kept)
            if answer is None:
                code = "section_line_missing"
            elif repeated:
                code = "section_line_repeated"
            elif _PLACEHOLDER.match(answer):
                code = "section_line_empty"
            elif _bare_negative(answer):
                code = "section_line_none_reason"
            else:
                continue
            by_code.setdefault(code, []).append(f"{section} / {name}")
    return [
        Broken(code, _LINE_TEXTS[code].format(lines="; ".join(named), source=rule.source))
        for code, named in by_code.items()
    ]


_LINE_FORM = (
    "; write each line of the pull request template (.github/PULL_REQUEST_TEMPLATE.md) as the list item `- <name>:"
    " <answer>` in its section, as {source} requires."
)
_LINE_TEXTS = {
    "section_line_missing": "These lines are not shown in their section: {lines}" + _LINE_FORM,
    "section_line_repeated": "These lines are shown more than once in their section: {lines}" + _LINE_FORM,
    "section_line_empty": (
        "These lines have no answer after the colon (nothing, the template's comment, `TODO` or the like): {lines}"
        + _LINE_FORM
    ),
    "section_line_none_reason": (
        f"These lines answer `none`, `no`, `nobody` or the like without a reason of at least {NONE_REASON} words:"
        " {lines}; write `none - <the reason>`, as {source} requires."
    ),
}
"""The sentence of each refusal of a required line (`unanswered`)."""


def pull_request(
    title: str,
    body: str,
    rule: Rule,
    *,
    markdown_only: bool,
    release: bool,
    many: bool = False,
    page_line: bool = False,
) -> list[Broken]:
    """Every broken rule of a pull request's title and text as a whole (CONTRIBUTING.md "Pull request text"): what the
    gate judges part by part on a create or update, the merge, auto-merge and the watch judge at once. A release pull
    request of the release automation is exempt (`pull_text.release_of`). Where the repository requires both summary
    blocks and no sections, nothing of it holds a merge (module docstring "Both summary blocks")."""
    if release:
        return []
    shaped = pull_shape(title) + pull_shape(body)
    found = title_of(title, rule)
    if shaped:
        # the text's content is judged alone, but a missing or empty summary block holds Ready beside it
        blocks = summary(body, rule, pull=True, page_line=page_line) if rule.both else []
        found = _once([*shaped, *(item for item in blocks if not item.holds)])
    elif not body.strip():
        found = _once([*found, MISSING, *([_no_block(rule)] if rule.both else [])])
    else:
        found = _once(
            [
                *found,
                *summary(body, rule, pull=True, page_line=page_line),
                *required(body, rule, markdown_only=markdown_only, many=many, page_line=page_line),
            ]
        )
    return [replace(item, holds=False) for item in found] if rule.both and not rule.sections else found


def message(broken: list[Broken], *, lead: str = "") -> str:
    """The refusal: `comment_rules=<codes>`, then `lead` and each sentence; printable ASCII, at most `MESSAGE_LIMIT`."""
    codes = sorted({item.code for item in broken}, key=CODES.index)
    text = f"comment_rules={','.join(codes)}: {lead}" + " ".join(item.text for item in broken)
    text = "".join(char if " " <= char <= "~" else "?" for char in text)
    return text if len(text) <= MESSAGE_LIMIT else text[: MESSAGE_LIMIT - 3] + "..."


def written(op_type: str, params: Mapping[str, Any]) -> str | None:
    """The text the operation leaves on GitHub: its `body`, or the empty text of a new pull request without one; None
    only for an update that does not touch the text (no `body`)."""
    body = params.get("body")
    if body is None:
        return "" if op_type == CREATE_PULL else None
    return str(body)
