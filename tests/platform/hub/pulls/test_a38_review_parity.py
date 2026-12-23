"""The hub's A38 review parser follows the A38 guard's (ADR-1137 section 5, `agent_hub.pulls.a38_reviews`).

Every comment of the shared fixture set `tests/platform/fixtures/a38_review_comments/` (written by its
`generate.py`) runs through the hub's copy and through `agent_cli.a38_review`, with the values the copy fixes (the
declared head as the head, `rules_bound` true, `markdown_only` false); the reasons and the answer must be equal. A
change of the guard's parser that changes one of these answers fails here until the copy follows.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from agent_cli import a38_review as guard
from agent_hub.pulls import a38_reviews as hub
from agent_hub.pulls.a38_reviews import Review
from agent_hub.pulls.store import blocks_merge_of

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "a38_review_comments"
BODIES = sorted(FIXTURES.glob("*.txt"))


def guard_reasons(body: str, *, classes: bool = False) -> list[str]:
    """The guard's reasons of a comment's declaration; `classes` is the switch `finding_classes` (ADR-2294)."""
    try:
        payload = guard.parse_review_block(body)
    except guard.ReviewError:
        head = ""
    else:
        declared = payload.get("head")
        head = declared if isinstance(declared, str) and guard._SHA.fullmatch(declared) else ""
    named = {"classes": True} if classes else {}
    return guard._declaration_reasons(body, head=head, markdown_only=False, rules_bound=True, **named)


def guard_answer(body: str, *, classes: bool = False) -> Review | None:
    """What the guard's functions answer for a comment, in the hub's terms."""
    if not guard.looks_like_review(body):
        return None
    run = 2 if guard._lane_ids_of(body) == set(guard.RUNS[1]) else 1
    try:
        payload = guard.parse_review_block(body)
    except guard.ReviewError:
        return Review(run, None, "invalid", None)
    head = guard._declared_sha(body)
    if guard.mixes_report_and_review(body) or guard_reasons(body, classes=classes):
        return Review(run, head, "invalid", None)
    defects = payload["defects"]
    # the model of a valid Review 2 is no answer of the guard: the hub reads it from the same block (`model_of`)
    model = hub.model_of(payload) if run == 2 else None
    return Review(run, head, "defects" if defects > 0 else "no_defect", defects, model)


def test_the_fixture_set_holds_every_kind_of_comment() -> None:
    answers = [hub.read_comment(path.read_text(encoding="utf-8")) for path in BODIES]
    assert len(BODIES) >= 150
    results = {(answer.run, answer.result) for answer in answers if answer is not None}
    assert results >= {(1, "no_defect"), (1, "invalid"), (2, "no_defect"), (2, "defects"), (2, "invalid")}
    assert None in answers


@pytest.mark.parametrize("classes", [False, True], ids=["finding-classes-off", "finding-classes-on"])
@pytest.mark.parametrize("path", BODIES, ids=[path.stem for path in BODIES])
def test_the_hub_answers_as_the_guard(path: Path, classes: bool) -> None:
    """In both states of the switch `finding_classes` (ADR-2294): off is the default of both parsers."""
    body = path.read_text(encoding="utf-8")
    named = {"classes": True} if classes else {}
    assert hub.read_comment(body, **named) == guard_answer(body, classes=classes)
    assert hub.read_comment_once(body, **named) == hub.read_comment(body, **named)
    if hub.looks_like_review(body):
        assert hub.declaration_reasons(body, **named) == guard_reasons(body, classes=classes)


def hostile(body: str, value: str) -> str:
    """A review comment whose `defects` holds `value` instead of its number."""
    changed, count = re.subn(r'"defects"\s*:\s*\d+', lambda _: f'"defects":{value}', body, count=1)
    assert count == 1
    return changed


@pytest.mark.parametrize(
    # 20,000 levels stay within GitHub's 65,536 characters of a comment and exceed what the JSON decoder nests.
    "value",
    ["1" * 5000, "[" * 20000 + "]" * 20000],
    ids=["integer-beyond-digit-limit", "nesting-beyond-recursion"],
)
def test_a_hostile_block_is_an_invalid_review_never_an_error(value: str) -> None:
    """Anyone may comment on a core pull request: a block Python's JSON parser refuses with a `ValueError` or a
    `RecursionError` is an invalid review, so it can never stop the reader (Review 2 of #1166 on 114ae85a)."""
    body = next(
        text
        for text in (path.read_text(encoding="utf-8") for path in BODIES)
        if (answer := hub.read_comment(text)) is not None and answer.result == "no_defect"
    )
    answer = hub.read_comment(hostile(body, value))
    assert answer is not None
    assert (answer.head, answer.result, answer.defects) == (None, "invalid", None)
    with pytest.raises(hub.ReviewError, match="JSON is invalid"):
        hub.loads_strict('{"defects":' + value + "}")


@pytest.mark.parametrize("value", ["[]", "{}", "1", "null", "true"])
def test_a_schema_of_another_type_is_an_invalid_review_never_an_error(value: str) -> None:
    """Review 1 of #1166 on e58e03bd: `"schema":[]` made `validate_declaration` raise `TypeError` (unhashable), which
    left `read_comment` and stopped the reader. Any value of another type is an invalid review."""
    body = next(
        text
        for text in (path.read_text(encoding="utf-8") for path in BODIES)
        if (answer := hub.read_comment(text)) is not None and answer.result == "no_defect"
    )
    changed, count = re.subn(r'"schema"\s*:\s*"[^"]*"', lambda _: f'"schema":{value}', body, count=1)
    assert count == 1
    answer = hub.read_comment(changed)
    assert answer is not None
    assert answer.result == "invalid"


def with_defects(body: str, defects: str) -> str:
    """A second-run review comment with defects whose count is `defects`, in its block and its visible result."""
    old = re.search(r'"defects"\s*:\s*(\d+)', body)
    assert old is not None
    changed = re.sub(r'"defects"\s*:\s*\d+', f'"defects":{defects}', body, count=1)
    return re.sub(rf"`defects` {old.group(1)}\b", f"`defects` {defects}", changed)


def test_a_defect_count_beyond_the_column_is_an_invalid_review() -> None:
    """Review 1 of #1166 on b0afe30a: a Review 2 comment with `defects` above 2^31-1 was read as a review the hub
    could not store (`hub.core_review.defects` is an integer), and its write stopped the reader."""
    body = next(
        text
        for text in (path.read_text(encoding="utf-8") for path in BODIES)
        if (answer := hub.read_comment(text)) is not None and answer.run == 2 and answer.result == "defects"
    )
    kept = hub.read_comment(with_defects(body, str(hub.DEFECTS_MAX)))
    assert kept is not None
    assert (kept.result, kept.defects) == ("defects", hub.DEFECTS_MAX)
    beyond = hub.read_comment(with_defects(body, str(hub.DEFECTS_MAX + 1)))
    assert beyond is not None
    assert (beyond.result, beyond.defects) == ("invalid", None)


def test_a_review_2_keeps_the_model_of_its_pass_lanes() -> None:
    """The coordinator counts only a Review 2 of the base's model (second live test of 2026-12-21, an Opus Review 2
    moved the driver on where develop requires `claude-fable-5-2`): the reader keeps the model every pass lane names
    alike, none for Review 1, an invalid record or lanes that differ."""
    payload = {
        "schema": "a38-review/v2",
        "lanes": [
            {"id": "conformity-b", "result": "pass", "model_number": "claude-fable-5-2"},
            {"id": "logic-b", "result": "pass", "model_number": "claude-fable-5-2"},
        ],
    }
    assert hub.model_of(payload) == "claude-fable-5-2"
    mixed = {**payload, "lanes": [payload["lanes"][0], {"id": "logic-b", "result": "pass", "model_number": "other"}]}
    assert hub.model_of(mixed) is None
    assert hub.model_of({**payload, "schema": "a38-review/v1"}) is None
    assert (
        hub.model_of({**payload, "lanes": [{"id": "logic-b", "result": "pass", "model_number": "bad model"}]}) is None
    )
    assert hub.model_of({**payload, "lanes": "none"}) is None
    answers = [answer for path in BODIES if (answer := hub.read_comment(path.read_text(encoding="utf-8"))) is not None]
    assert any(answer.model is not None for answer in answers if answer.run == 2)
    assert all(answer.model is None for answer in answers if answer.run == 1 or answer.result == "invalid")


UNKNOWN = "review declaration has unknown keys"
REPLACED = "review blocks_merge is replaced by merge_blockers"
MALFORMED = "review merge_blockers must be an integer >= 0"
BLOCKERS = {
    # name: (the answer and reasons with the switch off, the same with it on)
    "blockers-second-none": (((2, "invalid", None), [UNKNOWN]), ((2, "no_defect", 0), [])),
    "blockers-second-two": (((2, "invalid", None), [UNKNOWN]), ((2, "defects", 2), [])),
    "blockers-second-flag-too": (((2, "invalid", None), [UNKNOWN]), ((2, "invalid", None), [UNKNOWN, REPLACED])),
    "blockers-second-differs": (
        ((2, "invalid", None), [UNKNOWN]),
        ((2, "invalid", None), ["review merge_blockers do not match the defects"]),
    ),
    "blockers-second-negative": (((2, "invalid", None), [UNKNOWN]), ((2, "invalid", None), [MALFORMED])),
    "blockers-second-bool": (((2, "invalid", None), [UNKNOWN]), ((2, "invalid", None), [MALFORMED])),
    "blockers-second-text": (((2, "invalid", None), [UNKNOWN]), ((2, "invalid", None), [MALFORMED])),
    "blockers-first": (
        ((1, "invalid", None), [UNKNOWN]),
        ((1, "invalid", None), ["review merge_blockers is only for the second run"]),
    ),
    "blockers-v1": (((2, "invalid", None), [UNKNOWN]), ((2, "invalid", None), [UNKNOWN])),
    # a Review 2 of today's shape: valid off, refused on (the count takes the place of `blocks_merge`)
    "second-no-defect": (((2, "no_defect", 0), []), ((2, "invalid", None), [UNKNOWN, REPLACED])),
    "second-blocking": (((2, "defects", 2), []), ((2, "invalid", None), [UNKNOWN, REPLACED])),
    # a Review 1 names neither, so it reads alike in both states
    "first-no-defect": (((1, "no_defect", 0), []), ((1, "no_defect", 0), [])),
}
"""The answer and the reasons of the declaration of a comment in both states of the switch `finding_classes`
(ADR-2294): on, a Review 2 block of v2 carries `merge_blockers`, an integer >= 0 equal to `defects`, in place of
`blocks_merge`; off, the key is unknown, as before."""


@pytest.mark.parametrize("classes", [False, True], ids=["finding-classes-off", "finding-classes-on"])
@pytest.mark.parametrize("name", sorted(BLOCKERS))
def test_the_count_of_merge_blockers_takes_the_place_of_blocks_merge_only_with_the_switch(
    name: str, classes: bool
) -> None:
    """Review 2 of #2294 (D1): the hub's copy and the guard answer alike in both states, and with the switch on the
    count of merge blockers is the record's signal - a count above 0 blocks the merge (`blocks_merge_of`)."""
    body = (FIXTURES / f"{name}.txt").read_text(encoding="utf-8")
    (run, result, defects), reasons = BLOCKERS[name][classes]
    named = {"classes": True} if classes else {}
    answer = hub.read_comment(body, **named)
    assert answer is not None
    assert (answer.run, answer.result, answer.defects) == (run, result, defects)
    found = hub.declaration_reasons(body, **named)
    assert all(reason in found for reason in reasons), found
    if not reasons:
        assert found == []
    assert answer == guard_answer(body, classes=classes)
    assert found == guard_reasons(body, classes=classes)
    flag = blocks_merge_of(body, answer, **named)
    assert flag is ((result == "defects") if run == 2 and result != "invalid" else None)


def test_no_body_is_no_review() -> None:
    assert hub.read_comment(None) is None
    assert not hub.mixes_report_and_review(None)
    assert guard.looks_like_review(None) is hub.looks_like_review(None)


def test_the_compliance_sentence_is_the_guards() -> None:
    assert hub.COMPLIANCE_PROMPT == guard.COMPLIANCE_PROMPT
    assert hub.RUNS == guard.RUNS
    assert (hub.REVIEW_BEGIN, hub.REVIEW_END) == (guard.REVIEW_BEGIN, guard.REVIEW_END)
