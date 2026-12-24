"""Texts of the comment gate's tests (ADR-382): the worked A38 comments of `examples/a38-review-comments.md`, read
from that file so the tests follow it, and a progress comment of the shape that was posted without the gate."""

from __future__ import annotations

import re
from pathlib import Path

EXAMPLES = Path(__file__).resolve().parents[4] / "examples" / "a38-review-comments.md"
PLACEHOLDER_HEAD = "0123456789abcdef0123456789abcdef01234567"
_SECTION = re.compile(r"^## (?P<title>.+?)\n.*?^````\n(?P<body>.*?)^````$", re.MULTILINE | re.DOTALL)


def example(title: str, head: str = PLACEHOLDER_HEAD) -> str:
    """The worked comment under the heading `title`, its placeholder head replaced by `head`."""
    found = {match.group("title"): match.group("body") for match in _SECTION.finditer(EXAMPLES.read_text("utf-8"))}
    return found[title].replace(PLACEHOLDER_HEAD, head)


FIRST_RUN = "First review, no defects"
SECOND_RUN = "Second review, no defects"
EXAMPLE_MODELS = {FIRST_RUN: "claude-opus-5-5", SECOND_RUN: "claude-fable-5-2"}
"""The model each worked review comment names (KONZEPT E-80: the model its review session ran with)."""
SECOND_COUNTED = "Second review, no defects, merge blockers counted"
BLOCKING_COUNTED = "Second review, defects that must be fixed, merge blockers counted"
"""The worked Review 2 comments of the switch `finding_classes` on (ADR-2294): `merge_blockers` in place of
`blocks_merge`; they name the model of `SECOND_RUN`."""
_NEUTRAL = (
    ("Claude Opus 5.5", "Model A 5.5"),
    ("Claude Fable 5.2", "Model B 5.2"),
    ("claude-opus-5-5", "model-a-5-5"),
    ("claude-fable-5-2", "model-b-5-2"),
    ("Anthropic", "Acme"),
)


def neutral(text: str) -> str:
    """`text` with the model names of the worked comments replaced by neutral ones: for the tests of the gate's
    structure, where the model of the record is not what is judged."""
    for name, other in _NEUTRAL:
        text = text.replace(name, other)
    return text


ROUNDS_COMMENT = """## Review status

Round 1
- Review 1 (Model A): 3 findings, fixed in the next commit.
- Review 2 (Model B): 2 findings, fixed in the next commit.

Round 2
- Review 1 (Model A): 1 finding about the retry path, fixed.
- Review 2 (Model B): no defects.

Round 3
- Review 1 (Model A): no defects.
- Review 2 (Model B): no defects.

Round 4
- Review 1 (Model A): no defects after the rebase.

Tests: 412 passed, coverage unchanged.
Lint: clean.
Head: 1111111111111111111111111111111111111111
Next: mark the pull request ready once CI is green.
"""
"""A progress comment of the shape the task names (21 lines, nothing folded, the results of both review runs of
several rounds in one comment): it breaks the visible rule and is no A38 review comment."""

LONG_NOTE = """## Status

- The gate is in place.
- The tests pass.
- Coverage is complete.
- The docs are updated.
- The branch is rebased.
"""
"""A progress note of six visible lines without a summary or `<details>`; it reports no review result."""

ONE_SENTENCE = "The branch is rebased onto develop and the tests pass."

EN_DE_SUMMARY = """EN:
The gate refuses a comment that breaks the visible rule.
It names the rule and the fix.

DE:
Die Prüfung weist einen Kommentar ab, der die Regel für den sichtbaren Teil verletzt.

<details>
<summary>Details</summary>

Everything else stays here, as long as it needs to be.

- a list
- of details

</details>
"""
