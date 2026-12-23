"""The hub's parser of A38 review comments (ADR-1137 section 5).

Origin: an adapted copy of `src/agent_cli/a38_review.py` (the A38 guard's parser), limited to what the pull reader
needs. The hub may not import `agent_cli` (00-overview.md section 5, `tests/platform/test_import_boundaries.py`), so
the hub keeps its own copy, as the usage parsers of `agent_cli.usage` were copied for the platform. So the copy cannot
drift, `tests/platform/hub/pulls/test_a38_review_parity.py` runs every comment of the shared fixture set
`tests/platform/fixtures/a38_review_comments/` through this module and through `agent_cli.a38_review` and requires
equal answers; `src/agent_cli/a38_review.py` is a protected path and changes only together with this copy (the
count `merge_blockers` of a v2 block in place of `blocks_merge` while the switch `finding_classes` is on, ADR-2294,
came to all three copies at once: `classes`, false by default, is today's contract).

`read_comment(body)` answers for one comment whether it is an A38 review comment and, if so, its run (1 or 2), the
head it names and its result: `no_defect`, `defects` with their count, or `invalid` for a record the guard would not
count. A record counts when the guard's checks of the comment alone find no reason (`declaration_reasons`, the
guard's `_declaration_reasons`): the block (markers, one strict JSON fence), the declaration (schema, head, passes,
defects and `blocks_merge`, lanes), the visible text (titles and sentences) and the human record (head, runs, lanes,
final result, set aside, and for schema v2 the match with the declaration). What the guard decides from facts outside
the comment stays with the guard and is not read here: who wrote the comment and when, whether its head is the pull
request's current head (the reader compares the head itself, `on_head`) or an ancestor of it.

Copied with these values fixed, where the guard reads them from the pull request:

- the declared head is checked against itself (`head` = the head the record names): a wrong or stale head is no
  reason here, the reader compares it with the current head;
- `rules_bound` is true: every pass lane's prompt carries `COMPLIANCE_PROMPT` (every core repository has
  `REVIEW.md`); the branches of a repository without it are left out;
- `markdown_only` is false: a run of `n_a` lanes (a markdown-only rebase) is `invalid` here, because the reader does
  not know whether the change is markdown only; the guard may still count it.

With these values some checks of the guard cannot be reached, and the copy leaves them out: the human record is read
only after a valid declaration (one full run of pass lanes, integer counts, a full head), so the record's checks of
`n_a` lanes, of a missing run or of counts that are no integers are gone; a review marker inside a prompt or a fence
doubles a marker of the comment, which fails the block before any later check.

Anyone may comment on a core pull request, so the copy answers as the guard in linear time where the guard is
quadratic in a long comment (a line of many claims, many fence openings, many `Set aside` lines): the clause of a claim
is found from the clause ends and negation words of its text, found once (`_span_negated`), the guard's pairwise
filters of `_final_result_ok` are sets and one sorted sweep, the fence search stops at the last possible fence end, and
the bullets of a `Set aside` line are read by position. The reader parses with `read_comment_once`, which answers an
unchanged body from the answers it kept.
"""

from __future__ import annotations

import bisect
import functools
import hashlib
import itertools
import json
import re
import threading
from collections import OrderedDict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal, TypeGuard

from agent_hub.operations.reviews import MODEL_PATTERN

REVIEW_BEGIN = "<!-- A38-REVIEW:v1 -->"
REVIEW_END = "<!-- /A38-REVIEW:v1 -->"
RUNS = (
    ("conformity-a", "logic-a"),
    ("conformity-b", "logic-b"),
)
LANE_IDS = tuple(lane_id for run in RUNS for lane_id in run)
_FULL = r"(?:[0-9a-f]{64}|[0-9a-f]{40})"
_SHA = re.compile(rf"^{_FULL}$")
_FIND_SHA = re.compile(_FULL)
_NA_EVIDENCE = re.compile(rf"^markdown-only rebase, previously approved at ({_FULL})$")
_FENCE = re.compile(r"```json\s*\n(.*?)\n```", re.DOTALL)
_PASS_KEYS = frozenset({"id", "result", "status"})
_PASS_KEYS_V2 = _PASS_KEYS | {"provider", "model", "model_number", "prompt"}
_NA_KEYS = frozenset({"id", "result", "evidence"})
_OBJECT_KEYS = frozenset({"schema", "head", "passes", "defects", "lanes"})
_OBJECT_KEYS_V2 = _OBJECT_KEYS | {"set_aside", "blocks_merge"}
_OBJECT_KEYS_V2_CLASSES = _OBJECT_KEYS | {"set_aside", "merge_blockers"}
"""The keys of a schema v2 block while the switch `finding_classes` is on (ADR-2294): the count `merge_blockers` in
place of `blocks_merge` (docs/a38.md, "Review completion")."""
_SCHEMA_V2 = "a38-review/v2"
COMPLIANCE_PROMPT = (
    "Read CONTRIBUTING.md and REVIEW.md at the base revision. "
    "Review this pull request against those files and against the linked issue. "
    "Do not change any files."
)

Result = Literal["no_defect", "defects", "invalid"]


class ReviewError(ValueError):
    """The comment is not a readable A38 review block."""


@dataclass(frozen=True)
class Review:
    """What the reader keeps of one A38 review comment (`hub.core_review`)."""

    run: int
    head: str | None
    result: Result
    defects: int | None
    model: str | None = None
    """The model number every pass lane of a valid Review 2 names alike (`model_of`), None for Review 1, an invalid
    record and lanes that name none or not one alike: the coordinator counts only a Review 2 of the model the approval
    policy requires for the base (`agent_hub.coordinator.store.facts`, ADR-1153 decision 3)."""


MODEL = re.compile(MODEL_PATTERN)
"""A model number as `hub.core_review.model` keeps it (`agent_hub.operations.reviews.MODEL_PATTERN`)."""


def model_of(payload: Mapping[str, Any]) -> str | None:
    """The model number every pass lane of a review block names alike (schema `a38-review/v2`, the lanes of result
    `pass`, as `agent_hub.automerge.rules.review.model_named` compares them); None without pass lanes, for lanes that
    name none or different ones, and for a value out of form."""
    if payload.get("schema") != _SCHEMA_V2:
        return None
    lanes = payload.get("lanes")
    found = lanes if isinstance(lanes, list) else []
    passes = [lane for lane in found if isinstance(lane, Mapping) and lane.get("result") == "pass"]
    named = {lane.get("model_number") for lane in passes}
    if len(named) != 1:
        return None
    [model] = named
    return model if isinstance(model, str) and MODEL.fullmatch(model) is not None else None


def looks_like_review(body: str | None) -> bool:
    return isinstance(body, str) and "A38-REVIEW:v1" in body


def mixes_report_and_review(body: str | None) -> bool:
    """True when one comment carries both report marker pairs."""
    if not isinstance(body, str):
        return False
    has_report = "<!-- DFX-LOCAL-CI:v1 -->" in body or "<!-- /DFX-LOCAL-CI:v1 -->" in body
    has_review = REVIEW_BEGIN in body or REVIEW_END in body
    return has_report and has_review


def _reject_nonfinite(name: str) -> None:
    raise ReviewError(f"JSON contains non-finite number: {name}")


def _pairs_no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise ReviewError(f"JSON contains duplicate key: {key}")
        out[key] = value
    return out


def loads_strict(text: str) -> Any:
    try:
        return json.loads(text, parse_constant=_reject_nonfinite, object_pairs_hook=_pairs_no_duplicates)
    except ReviewError:
        raise
    except json.JSONDecodeError as exc:
        raise ReviewError(f"JSON is invalid: {exc.msg}") from exc
    except (ValueError, RecursionError) as exc:
        # A comment anyone may write: an integer beyond Python's digit limit or a nesting beyond the recursion limit
        # is an invalid block, never an error of the reader.
        raise ReviewError(f"JSON is invalid: {type(exc).__name__}") from exc


def parse_review_block(body: str) -> dict[str, Any]:
    """The JSON object of the review block (the caller passes a comment that names the marker, so it is not empty)."""
    if body.count(REVIEW_BEGIN) != 1 or body.count(REVIEW_END) != 1:
        raise ReviewError("review markers missing or duplicated")
    begin = body.find(REVIEW_BEGIN)
    end = body.find(REVIEW_END)
    if begin > end:
        raise ReviewError("review markers out of order")
    inside = body[begin + len(REVIEW_BEGIN) : end]
    # The guard's `_FENCE.findall(inside)`: no fence ends after the last "\n```", so the search stops there. Without
    # the cut, every opening after it would scan to the end of the block (quadratic in a long block of openings).
    close = inside.rfind("\n```")
    fences = _FENCE.findall(inside[: close + 4]) if close >= 0 else []
    if len(fences) != 1:
        raise ReviewError("review block must contain one json fence")
    payload = loads_strict(fences[0].strip())
    if not isinstance(payload, dict):
        raise ReviewError("review block must be a JSON object")
    return payload


def _is_int(value: object) -> TypeGuard[int]:
    return isinstance(value, int) and not isinstance(value, bool)


def _add(reasons: list[str], text: str) -> None:
    if text not in reasons:
        reasons.append(text)


_NO_DEFECTS = (("No defects.",), ("Keine Mängel.",))
_NON_BLOCKING = (
    ("There are defects that do not block the merge.",),
    ("Es gibt Mängel, die den Merge nicht blockieren.",),
)
_BLOCKING = (
    ("There are defects that must be fixed.",),
    ("Es gibt Mängel, die behoben werden müssen.",),
)


def _visible_lines(body: str) -> list[str]:
    """The comment without its review block (read only for a block that parsed: both markers, in order)."""
    begin = body.find(REVIEW_BEGIN)
    end = body.find(REVIEW_END)
    return (body[:begin] + body[end + len(REVIEW_END) :]).splitlines()


def _prefix_matches(lines: list[str], expected: tuple[str, ...]) -> bool:
    """Required lines in order. Blank lines may separate them; other text may not."""
    position = 0
    for want in expected:
        found = -1
        for index in range(position, len(lines)):
            if lines[index].strip():
                found = index
                break
        if found < 0 or lines[found] != want:
            return False
        position = found + 1
    return True


def _second_sentences(  # noqa: PLR0911 - kept as the guard's code, for the parity test
    payload: Mapping[str, Any], *, classes: bool = False
) -> tuple[tuple[str, ...], tuple[str, ...]] | None:
    """The one sentence each language must show for this second-run payload."""
    defects = payload.get("defects")
    if not _is_int(defects):
        return None
    if classes and payload.get("schema") == _SCHEMA_V2:
        count = payload.get("merge_blockers")
        if "blocks_merge" in payload or not _is_int(count) or count < 0 or count != defects:
            return None
        return _BLOCKING if count >= 1 else _NO_DEFECTS
    if payload.get("schema") != _SCHEMA_V2:
        if defects == 0 and "blocks_merge" not in payload:
            return _NO_DEFECTS
        return None
    blocks = payload.get("blocks_merge")
    if type(blocks) is not bool:
        return None
    if blocks and defects >= 1:
        return _BLOCKING
    if not blocks and defects == 0:
        return _NO_DEFECTS
    if not blocks and defects >= 1:
        return _NON_BLOCKING
    return None


def _review_titles(kind: str, model: str | None) -> tuple[str, str]:
    """Title lines. A pass run names the model. An n_a run does not."""
    en, de = ("Second review", "Zweiter Review") if kind == "second" else ("First review", "Erster Review")
    if not model:
        return en, de
    return f"{en} with {model}", f"{de} mit {model}"


def _title_model(body: str) -> tuple[bool, str | None]:  # noqa: PLR0911, PLR0912 - kept as the guard's code
    """Whether this comment must name one model, and that model (for a block that parsed)."""
    lanes = parse_review_block(body).get("lanes")
    if not isinstance(lanes, list) or not lanes:
        return True, None
    # a set, not the guard's list: each visible line asks whether its lane passed, and a block of ~1,200 lanes with
    # ~30,000 visible lines took quadratic time (Review 2 of #1166); membership answers alike
    pass_ids: set[str] = set()
    for lane in lanes:
        if not isinstance(lane, Mapping):
            return True, None
        lane_id = lane.get("id")
        result = lane.get("result")
        if not isinstance(lane_id, str):
            return True, None
        if result == "n_a":
            continue
        if result != "pass":
            return True, None
        pass_ids.add(lane_id)
    if not pass_ids:
        return False, None
    found: dict[str, str] = {}
    current: str | None = None
    in_fence = False
    for line in _visible_lines(body):
        stripped = line.strip()
        if not in_fence and stripped.startswith("```"):
            in_fence = True
            continue
        if in_fence and stripped == "```":
            in_fence = False
            continue
        if in_fence:
            continue
        match = _LANE_HEADER.match(line)
        if match:
            current = match.group(1)
            continue
        if current not in pass_ids or not _starts_with_label(line, "Model"):
            continue
        value = _plain(line.split(":", 1)[1])
        if not value or current in found:
            return True, None
        found[current] = value
    if any(lane_id not in found for lane_id in pass_ids):
        return True, None
    models = {found[lane_id] for lane_id in pass_ids}
    if len(models) != 1:
        return True, None
    model = next(iter(models))
    for lane in lanes:
        if lane.get("id") not in pass_ids:
            continue
        named = lane.get("model")
        if isinstance(named, str) and named.strip() and named.strip() != model:
            return True, None
    return True, model


def _leading_titles(lines: list[str]) -> tuple[str | None, str | None]:
    """The first content line after `EN:` and the first after `DE:`."""
    en_title: str | None = None
    de_title: str | None = None
    seen_en = False
    take_en = False
    take_de = False
    for line in lines:
        if not seen_en:
            if line == "EN:":
                seen_en = True
                take_en = True
            continue
        if take_en:
            if not line.strip():
                continue
            en_title = line
            take_en = False
            continue
        if line == "DE:":
            take_de = True
            continue
        if take_de:
            if not line.strip():
                continue
            de_title = line
            break
    return en_title, de_title


def _title_model_text(title: str | None, prefix: str) -> str | None:
    if not isinstance(title, str) or not title.startswith(prefix):
        return None
    model = title[len(prefix) :].strip()
    if not _named_value(model):
        return None
    return model


def _stated_title_model(lines: list[str], kind: str) -> str | None:
    """One model named by both titles, or None when that fact is absent."""
    en_title, de_title = _leading_titles(lines)
    if kind == "second":
        en_prefix, de_prefix = "Second review with ", "Zweiter Review mit "
    else:
        en_prefix, de_prefix = "First review with ", "Erster Review mit "
    en_model = _title_model_text(en_title, en_prefix)
    de_model = _title_model_text(de_title, de_prefix)
    if en_model is None or en_model != de_model:
        return None
    return en_model


def _next_content(lines: list[str], start: int) -> int:
    """Next non-blank line. Blank lines may separate the required lines; other text may not."""
    for index in range(start, len(lines)):
        if lines[index].strip():
            return index
    return -1


def _first_run_visible(lines: list[str], model: str | None, passes: int) -> bool:
    en_title, de_title = _review_titles("first", model)
    en_sentence = f"Ready after {passes} review passes."
    de_sentence = f"Bereit nach {passes} Review-Durchläufen."
    en_at = _next_content(lines, 0)
    title_at = _next_content(lines, en_at + 1) if en_at >= 0 and lines[en_at] == "EN:" else -1
    ready_at = _next_content(lines, title_at + 1) if title_at >= 0 and lines[title_at] == en_title else -1
    summary_at = _next_content(lines, ready_at + 1) if ready_at >= 0 and lines[ready_at] == en_sentence else -1
    if summary_at >= 0 and lines[summary_at] == "DE:":
        summary_at = -1
    de_at = _next_content(lines, summary_at + 1) if summary_at >= 0 else -1
    if de_at >= 0 and lines[de_at] != "DE:":
        de_at = -1
    de_title_at = _next_content(lines, de_at + 1) if de_at >= 0 else -1
    if de_title_at >= 0 and lines[de_title_at] != de_title:
        de_title_at = -1
    de_sentence_at = _next_content(lines, de_title_at + 1) if de_title_at >= 0 else -1
    if de_sentence_at >= 0 and lines[de_sentence_at] != de_sentence:
        de_sentence_at = -1
    de_summary = _next_content(lines, de_sentence_at + 1) if de_sentence_at >= 0 else -1
    return min(en_at, title_at, ready_at, summary_at, de_at, de_title_at, de_sentence_at, de_summary) >= 0


def validate_visible(body: str, passes: int, *, classes: bool = False) -> list[str]:
    """The visible text (the guard's `validate_visible`); `passes` is an integer >= 1, `classes` the switch
    `finding_classes` (ADR-2294)."""
    lines = _visible_lines(body)
    required, model = _title_model(body)
    second = _lane_ids_of(body) == set(RUNS[1])
    reasons: list[str] = []
    if required and _stated_title_model(lines, "second" if second else "first") is None:
        _add(reasons, "review title model missing")
    if required and not model:
        _add(reasons, "review visible text missing")
        return reasons
    if second:
        pair = _second_sentences(parse_review_block(body), classes=classes)
        if pair is None:
            _add(reasons, "review visible text missing")
            return reasons
        en_lines, de_lines = pair
        en_title, de_title = _review_titles("second", model)
        banned = (
            f"Ready after {passes} review passes.",
            f"Bereit nach {passes} Review-Durchläufen.",
            f"Second review after {passes} review passes.",
            f"Zweiter Review nach {passes} Review-Durchläufen.",
            "Nothing in this review blocks the merge.",
            "Nichts aus diesem Review blockiert den Merge.",
            "There are defects.",
            "They do not block the merge.",
            "Es gibt Mängel.",
            "Sie blockieren den Merge nicht.",
        )
        if not _prefix_matches(lines, ("EN:", en_title, *en_lines, "DE:", de_title, *de_lines)) or any(
            line in banned for line in lines
        ):
            _add(reasons, "review visible text missing")
        return reasons
    if not _first_run_visible(lines, model, passes):
        _add(reasons, "review visible text missing")
    return reasons


def _pass_lane_complete(lane: Mapping[str, Any]) -> bool:
    provider = lane.get("provider")
    model = lane.get("model")
    number = lane.get("model_number")
    prompt = lane.get("prompt")
    if not isinstance(provider, str) or not isinstance(model, str) or not isinstance(number, str):
        return False
    if not _named_value(provider) or not _named_value(model) or not _named_value(number):
        return False
    return _prompt_ok(str(prompt))  # a lane without a prompt text is `review prompt missing` before this


def _pass_lane(lane: Mapping[str, Any], complete: bool, reasons: list[str]) -> None:
    pass_keys = _PASS_KEYS_V2 if complete else _PASS_KEYS
    prompt = lane.get("prompt")
    prompt_missing = complete and not (isinstance(prompt, str) and _prompt_shape_ok(prompt))
    noncompliant = complete and isinstance(prompt, str) and _prompt_shape_ok(prompt) and COMPLIANCE_PROMPT not in prompt
    if prompt_missing:
        _add(reasons, "review prompt missing")
    elif noncompliant:
        _add(reasons, "review prompt must check CONTRIBUTING.md and REVIEW.md read-only")
    structurally_bad = set(lane) != pass_keys or lane.get("status") != "complete"
    if structurally_bad or (complete and not prompt_missing and not noncompliant and not _pass_lane_complete(lane)):
        _add(reasons, "review pass lane is malformed")


def _na_lane(lane: Mapping[str, Any], head: str, reasons: list[str], na_shas: list[str]) -> None:
    if set(lane) != _NA_KEYS:
        _add(reasons, "review n_a lane is malformed")
        return
    evidence = lane.get("evidence")
    match = _NA_EVIDENCE.fullmatch(evidence) if isinstance(evidence, str) else None
    if match is None:
        _add(reasons, "review n_a evidence is malformed")
        return
    sha = match.group(1)
    if sha == head:
        _add(reasons, "review n_a SHA equals the current head")
    na_shas.append(sha)


def _validate_lanes(lanes: list[Any], *, head: str, complete: bool) -> list[str]:  # noqa: PLR0912 - the guard's code
    reasons: list[str] = []
    seen: list[str] = []
    kinds: set[str] = set()
    na_shas: list[str] = []
    for lane in lanes:
        if not isinstance(lane, Mapping):
            _add(reasons, "review lane is not an object")
            continue
        lane_id = lane.get("id")
        if not isinstance(lane_id, str) or lane_id not in LANE_IDS or lane_id in seen:
            _add(reasons, "review lane id is invalid")
            continue
        seen.append(lane_id)
        result = lane.get("result")
        if result == "pass":
            kinds.add("pass")
            _pass_lane(lane, complete, reasons)
        elif result == "n_a":
            kinds.add("n_a")
            _na_lane(lane, head, reasons, na_shas)
        else:
            _add(reasons, "review lane result is invalid")
    full_runs = 0
    for pair in RUNS:
        count = sum(1 for lane_id in pair if lane_id in seen)
        if count == 2:
            full_runs += 1
        elif count == 1:
            _add(reasons, "review run is incomplete")
    if full_runs < 1:
        _add(reasons, "review lanes must include one full run")
    if full_runs > 1:
        _add(reasons, "review runs must be separate comments")
    if "pass" in kinds and "n_a" in kinds:
        _add(reasons, "review lanes mix pass and n_a")
    if "n_a" in kinds:
        _add(reasons, "review n_a requires a markdown-only change set")
        if len(set(na_shas)) > 1:
            _add(reasons, "review n_a SHAs differ")
    return reasons


def _payload_is_second_run(payload: Mapping[str, Any]) -> bool:
    lanes = payload.get("lanes")
    if not isinstance(lanes, list):
        return False
    ids = {lane.get("id") for lane in lanes if isinstance(lane, Mapping) and isinstance(lane.get("id"), str)}
    return ids == set(RUNS[1])


def _defect_reasons(payload: Mapping[str, Any], *, classes: bool = False) -> list[str]:
    """First run: zero defects. Second run: blocks_merge decides the count; with the switch `finding_classes` on
    (`classes`) a v2 block's `merge_blockers` takes its place (`_blocker_reasons`, ADR-2294)."""
    if classes and payload.get("schema") == _SCHEMA_V2:
        return _blocker_reasons(payload)
    reasons: list[str] = []
    defects = payload.get("defects")
    second = _payload_is_second_run(payload)
    has_flag = "blocks_merge" in payload
    flag = payload.get("blocks_merge")
    if has_flag and type(flag) is not bool:
        _add(reasons, "review blocks_merge must be a boolean")
    if second and payload.get("schema") == _SCHEMA_V2:
        if not has_flag:
            _add(reasons, "review blocks_merge missing")
        elif flag is True:
            if not _is_int(defects) or defects < 1:
                _add(reasons, "review blocking defects must be counted")
        elif flag is False and (not _is_int(defects) or defects < 0):
            _add(reasons, "review defects must be an integer >= 0")
    elif not _is_int(defects) or defects != 0:
        _add(reasons, "review defects must be 0")
    if has_flag and not second:
        _add(reasons, "review blocks_merge is only for the second run")
    return reasons


def _blocker_reasons(payload: Mapping[str, Any]) -> list[str]:
    """A v2 block with the switch `finding_classes` on (ADR-2294): `merge_blockers`, an integer >= 0, takes the place of
    `blocks_merge`; a second run names it and its `defects` equal it, a first run names none and counts no defect."""
    reasons: list[str] = []
    defects = payload.get("defects")
    second = _payload_is_second_run(payload)
    has_count = "merge_blockers" in payload
    count = payload.get("merge_blockers")
    if "blocks_merge" in payload:
        _add(reasons, "review blocks_merge is replaced by merge_blockers")
    if has_count and (not _is_int(count) or count < 0):
        _add(reasons, "review merge_blockers must be an integer >= 0")
    if second:
        if not has_count:
            _add(reasons, "review merge_blockers missing")
        elif _is_int(count) and count >= 0 and (not _is_int(defects) or defects != count):
            _add(reasons, "review merge_blockers do not match the defects")
    else:
        if not _is_int(defects) or defects != 0:
            _add(reasons, "review defects must be 0")
        if has_count:
            _add(reasons, "review merge_blockers is only for the second run")
    return reasons


def validate_declaration(payload: Mapping[str, Any], *, head: str, classes: bool = False) -> list[str]:
    """The declaration (the guard's `validate_declaration` with `rules_bound` true, `markdown_only` false and the
    declared head as the head; module docstring); `classes` the switch `finding_classes` (ADR-2294)."""
    reasons: list[str] = []
    complete = payload.get("schema") == _SCHEMA_V2
    allowed = (_OBJECT_KEYS_V2_CLASSES if classes else _OBJECT_KEYS_V2) if complete else _OBJECT_KEYS
    if set(payload) - allowed:
        _add(reasons, "review declaration has unknown keys")
    if payload.get("schema") not in {"a38-review/v1", _SCHEMA_V2}:
        _add(reasons, "review schema is not a38-review/v1 or a38-review/v2")
    if complete:
        aside = payload.get("set_aside")
        if not isinstance(aside, str) or not aside.strip() or _is_placeholder(aside, allow_none=True):
            _add(reasons, "review set aside missing")
    declared = payload.get("head")
    if not isinstance(declared, str) or _SHA.fullmatch(declared) is None:
        _add(reasons, "review head is not a 40- or 64-hex SHA")
    passes = payload.get("passes")
    if not _is_int(passes) or passes < 1:
        _add(reasons, "review passes must be an integer >= 1")
    reasons.extend(_defect_reasons(payload, classes=classes))
    lanes = payload.get("lanes")
    if not isinstance(lanes, list):
        _add(reasons, "review lanes missing")
    else:
        reasons.extend(_validate_lanes(lanes, head=head, complete=complete))
    return reasons


_PLACEHOLDERS = frozenset(
    {
        "not recorded",
        "unknown",
        "n/a",
        "na",
        "none",
        "-",
        "n.a.",
        "tbd",
        "todo",
        "example",
        "example model",
        "example-1",
    }
)
_LANE_HEADER = re.compile(r"^[*_\s]*Lane `([a-z0-9-]+)`:")


def _is_placeholder(value: str, *, allow_none: bool = False) -> bool:
    banned = _PLACEHOLDERS - {"none"} if allow_none else _PLACEHOLDERS
    text = value.strip().casefold()
    return text in banned or text.rstrip(".") in banned


def _named_value(value: str) -> bool:
    text = value.strip()
    return 1 <= len(text) <= 200 and not _is_placeholder(text)


def _plain(value: str) -> str:
    """Drop emphasis marks. Keep the underscore inside tokens such as n_a."""
    text = re.sub(r"[*`]+", "", value)
    text = re.sub(r"(?<![A-Za-z0-9])_|_(?![A-Za-z0-9])", "", text)
    return text.strip()


def _starts_with_label(line: str, label: str) -> bool:
    prefix = re.sub(r"^[*_\s]+", "", line)
    return prefix.casefold().startswith(label.casefold() + ":")


def _record_items(text: str) -> tuple[list[tuple[str, str]], bool]:
    """Prose lines and fenced bodies; an unclosed fence or a review marker inside a fence is an error."""
    items: list[tuple[str, str]] = []
    error = False
    lines = text.splitlines()
    index = 0
    while index < len(lines):
        stripped = lines[index].strip()
        if stripped.startswith("```"):
            index += 1
            body: list[str] = []
            closed = False
            while index < len(lines):
                if lines[index].strip() == "```":
                    closed = True
                    index += 1
                    break
                body.append(lines[index])
                index += 1
            if not closed:
                error = True
            items.append(("fence", "\n".join(body)))
            continue
        if stripped:
            items.append(("prose", stripped))
        index += 1
    return items, error


def _fences_between(items: Sequence[tuple[str, str]], start: int, end: int) -> list[str]:
    seen = -1
    fences: list[str] = []
    for kind, text in items:
        if kind == "prose":
            seen += 1
            if seen >= end:
                break
            continue
        if seen >= start:
            fences.append(text)
    return fences


def _prompt_shape_ok(text: str) -> bool:
    """A prompt of at least three words and 12 characters, without a review marker (the JSON may escape one)."""
    if REVIEW_BEGIN in text or REVIEW_END in text:
        return False
    stripped = text.strip()
    if not stripped or _is_placeholder(stripped):
        return False
    words = [word for word in stripped.split() if word]
    return len(words) >= 3 and len(stripped) >= 12


def _prompt_ok(text: str) -> bool:
    return _prompt_shape_ok(text) and COMPLIANCE_PROMPT in text


def _lane_label(line: str) -> tuple[str, str] | None:
    prefix = re.sub(r"^[*_\s]+", "", line)
    folded = prefix.casefold()
    for label in ("Provider", "Model number", "Model", "Result", "Prompt"):
        if folded.startswith(label.casefold() + ":"):
            return label, prefix.split(":", 1)[1].strip()
    return None


def _same_named(values: Sequence[str]) -> bool:
    cleaned = [_plain(value) for value in values if _plain(value)]
    if not cleaned or any(not _named_value(value) for value in cleaned):
        return False
    return len({value.casefold() for value in cleaned}) == 1


def _expand_negations(folded: str) -> str:
    """Punctuation stays so a later negated clause does not cross the sentence."""
    folded = re.sub(r"\bcannot\b", "can not", folded)
    folded = re.sub(r"\bcan['\u2019]t\b", "can not", folded)
    folded = re.sub(r"\bwon['\u2019]t\b", "will not", folded)
    folded = re.sub(r"\b(is|are|was|were|does|did|do)n['\u2019]?t\b", r"\1 not", folded)
    return re.sub(r"\b([a-z]+)n['\u2019]t\b", r"\1 not", folded)


def _unnegated(folded: str, pattern: str) -> bool:
    """Some match of `pattern` in `folded` is not negated in its clause."""
    return any(not _span_negated(folded, match.start(), match.end()) for match in re.finditer(pattern, folded))


def _result_is_pass(value: str) -> bool:
    folded = _expand_negations(_plain(value).casefold().strip())
    if re.match(r"(?:not|no|never|nicht|kein|keine|fail|n_a)\b", folded):
        return False
    passes = list(re.finditer(r"\bpass(?:ed)?\b", folded))
    if not passes or any(_span_negated(folded, match.start(), match.end()) for match in passes):
        return False
    return not _unnegated(folded, r"\bfail\b") and not _unnegated(folded, r"\bn_a\b")


def _pass_lane_reasons(section: list[str], fences: Sequence[str]) -> list[str]:
    reasons: list[str] = []
    found: dict[str, list[str]] = {"Provider": [], "Model": [], "Model number": [], "Result": [], "Prompt": []}
    for line in section:
        labeled = _lane_label(line)
        if labeled is not None:
            found[labeled[0]].append(labeled[1])
    for label, reason in (
        ("Provider", "review provider missing"),
        ("Model", "review model missing"),
        ("Model number", "review model number missing"),
    ):
        if not _same_named(found[label]):
            _add(reasons, reason)
    if not found["Result"] or any(not _result_is_pass(value) for value in found["Result"]):
        _add(reasons, "review result missing")
    present = [text for text in fences if text.strip() and not _is_placeholder(text.strip())]
    if not found["Prompt"] or not any(_prompt_ok(text) for text in present):
        if any(_prompt_shape_ok(text) and COMPLIANCE_PROMPT not in text for text in present):
            _add(reasons, "review prompt must check CONTRIBUTING.md and REVIEW.md read-only")
        else:
            _add(reasons, "review prompt missing")
    return reasons


def _set_aside_bullets(lines: list[str], index: int) -> list[str]:
    bullets: list[str] = []
    # by position, not over a slice: a copy of the rest of the record per `Set aside` line is quadratic
    for position in range(index + 1, len(lines)):
        line = lines[position]
        if _starts_with_label(line, "Set aside"):
            break
        if line.startswith("- "):
            bullets.append(_plain(line[2:]))
    return bullets


def _set_aside_reasons(lines: list[str]) -> list[str]:
    indexes = [index for index, line in enumerate(lines) if _starts_with_label(line, "Set aside")]
    if not indexes:
        return ["review set aside missing"]
    for index in indexes:
        value = _plain(lines[index].split(":", 1)[1])
        if value == "":
            bullets = _set_aside_bullets(lines, index)
            if not bullets or any(not item or _is_placeholder(item) for item in bullets):
                return ["review set aside missing"]
            continue
        if _is_placeholder(value, allow_none=True):
            return ["review set aside missing"]
    return []


_NEGATION_WORD = re.compile(r"\b(?:not|no|never|nicht|kein|keine)\b")
_NEGATION_WORDS = ("not", "no", "never", "nicht", "kein", "keine")
_CLAUSE_END = re.compile(r"[,.!;]")


def _is_word(char: str) -> bool:
    """A word character of Python's `re` (`\\w` of a str pattern)."""
    return char.isalnum() or char == "_"


@dataclass(frozen=True)
class _Clauses:
    """The clause ends and the negation words of one folded text, found once (`_clauses`)."""

    ends: tuple[int, ...]
    """The positions of `,`, `.`, `!` and `;`."""
    negation_starts: tuple[int, ...]
    negation_ends: tuple[int, ...]
    """The negation words `_NEGATION_WORD` finds in the whole text, in order; they never overlap."""


@functools.lru_cache(maxsize=16)
def _clauses(folded: str) -> _Clauses:
    words = list(_NEGATION_WORD.finditer(folded))
    return _Clauses(
        tuple(match.start() for match in _CLAUSE_END.finditer(folded)),
        tuple(match.start() for match in words),
        tuple(match.end() for match in words),
    )


def _negation_in(folded: str, found: _Clauses, low: int, high: int) -> bool:
    """`_NEGATION_WORD.search(folded[low:high]) is not None`, without copying or scanning the slice: a word the whole
    text holds within the slice, or one that only the slice's edges bound (a word character cut off at an edge)."""
    first = bisect.bisect_left(found.negation_starts, low)
    if first < len(found.negation_starts) and found.negation_ends[first] <= high:
        return True
    for word in _NEGATION_WORDS:
        after = low + len(word)
        if after <= high and folded.startswith(word, low) and (after == high or not _is_word(folded[after])):
            return True
        before = high - len(word)
        if before >= low and folded.startswith(word, before) and (before == low or not _is_word(folded[before - 1])):
            return True
    return False


def _span_negated(folded: str, start: int, end: int) -> bool:
    """True when this claim's own clause contains a negation word.

    The same answer as the guard's `re.split(r"[,.!;]", ...)` of the prefix and the suffix with a search in each part,
    but in logarithmic time per claim: the clause ends and the negation words of `folded` are found once per text, so a
    comment with many claims in one line is read in linear time, not quadratic."""
    found = _clauses(folded)
    before = bisect.bisect_left(found.ends, start)
    clause_start = found.ends[before - 1] + 1 if before > 0 else 0
    after = bisect.bisect_left(found.ends, end)
    clause_end = found.ends[after] if after < len(found.ends) else len(folded)
    return any(
        _negation_in(folded, found, low, high) for low, high in ((clause_start, start), (start, end), (end, clause_end))
    )


def _one_sha(line: str, expected: str) -> bool:
    folded = _expand_negations(line.casefold())
    expected_sha = expected.casefold()
    if _FIND_SHA.findall(folded) != [expected_sha]:
        return False
    start = folded.find(expected_sha)
    return not _span_negated(folded, start, start + len(expected_sha))


def _expected_pairs(lane_ids: Sequence[str]) -> set[tuple[str, str]]:
    """The run of a valid declaration's lanes (exactly one full run, no other lane)."""
    return {pair for pair in RUNS if all(lane_id in lane_ids for lane_id in pair)}


def _claimed_pairs(line: str) -> set[tuple[str, str]] | None:
    folded = _expand_negations(line.casefold())
    body = folded.split(":", 1)[1]
    pieces = re.split(r"(\band\b|\bund\b|;|,)", body, flags=re.IGNORECASE)
    claimed: set[tuple[str, str]] = set()
    negated: set[tuple[str, str]] = set()
    allowed = set(RUNS)
    offset = len(folded) - len(body)
    for index, part in enumerate(pieces):
        if index % 2 == 1:
            offset += len(part)
            continue
        ids = list(re.finditer(r"\b(?:conformity-a|logic-a|conformity-b|logic-b)\b", part))
        if not ids:
            offset += len(part)
            continue
        if len(ids) != 2 or len({match.group() for match in ids}) != 2:
            return None
        pair = (ids[0].group(), ids[1].group())
        if pair not in allowed:
            pair = (ids[1].group(), ids[0].group())
        if pair not in allowed:
            return None
        start = offset + ids[0].start()
        end = offset + ids[1].end()
        if _span_negated(folded, start, end):
            negated.add(pair)
        else:
            claimed.add(pair)
        offset += len(part)
    if not claimed or claimed & negated:
        return None
    return claimed


_COUNT_GAP = r"[^\w,.;!]{0,8}"


def _count_spans(matches: Sequence[re.Match[str]]) -> set[tuple[int, int]]:
    """The spans of the numbers of `matches` (the guard's `_same_count` compares a match with each of them)."""
    return {(match.start(1), match.end(1)) for match in matches}


def _overlaps_any(match: re.Match[str], starts: Sequence[int], reach: Sequence[int]) -> bool:
    """Whether `match` overlaps one of the spans whose starts are `starts` (sorted) and `reach[i]` the largest end of
    the first i + 1 of them: the guard's pairwise `match.start() < other.end() and other.start() < match.end()`."""
    before = bisect.bisect_left(starts, match.end())
    return before > 0 and reach[before - 1] > match.start()


def _counts(folded: str, matches: Sequence[re.Match[str]]) -> tuple[list[int], list[int]]:
    """The numbers of `matches`: those stated and those negated in their clause."""
    good: list[int] = []
    negated: list[int] = []
    for match in matches:
        (negated if _span_negated(folded, match.start(), match.end()) else good).append(int(match.group(1)))
    return good, negated


def _final_result_ok(line: str, passes: int, defects: int) -> bool:
    folded = _expand_negations(line.casefold())
    word_passes = list(re.finditer(rf"\bpasses{_COUNT_GAP}(\d+)\b", folded))
    word_defects = list(re.finditer(rf"\bdefects?{_COUNT_GAP}(\d+)\b", folded))
    # the guard's pairwise filters, in linear time (sets and one sorted sweep), so a long line cannot stall the reader
    defect_counts, pass_counts = _count_spans(word_defects), _count_spans(word_passes)
    number_passes = [
        match
        for match in re.finditer(rf"\b(\d+){_COUNT_GAP}passes\b", folded)
        if (match.start(1), match.end(1)) not in defect_counts
    ]
    number_defects = [
        match
        for match in re.finditer(rf"\b(\d+){_COUNT_GAP}defects?\b", folded)
        if (match.start(1), match.end(1)) not in pass_counts
    ]
    pass_matches = [*word_passes, *number_passes]
    spans = sorted((match.start(), match.end()) for match in pass_matches)
    starts = [start for start, _ in spans]
    reach = list(itertools.accumulate((end for _, end in spans), max))
    defect_matches = [match for match in (*word_defects, *number_defects) if not _overlaps_any(match, starts, reach)]
    good_passes, negated_passes = _counts(folded, pass_matches)
    good_defects, negated_defects = _counts(folded, defect_matches)
    return (
        bool(good_passes)
        and all(number == passes for number in good_passes)
        and bool(good_defects)
        and all(number == defects for number in good_defects)
        and passes not in negated_passes
        and defects not in negated_defects
    )


def _looks_like_record(lines: Sequence[str]) -> bool:
    labels = ("Head", "Runs", "Final result", "Set aside")
    return any(
        any(_starts_with_label(line, label) for label in labels) or _LANE_HEADER.match(line) is not None
        for line in lines
    )


def _runs_ok(lines: list[str], lane_ids: list[str]) -> bool:
    run_lines = [line for line in lines if _starts_with_label(line, "Runs")]
    expected = _expected_pairs(lane_ids)
    return bool(run_lines) and all(_claimed_pairs(line) == expected for line in run_lines)


def _final_at(lines: list[str]) -> int | None:
    return next((index for index, line in enumerate(lines) if _starts_with_label(line, "Final result")), None)


def _section_end(lines: list[str], headers: Sequence[tuple[int, str]], position: int) -> int:
    end = headers[position + 1][0] if position + 1 < len(headers) else len(lines)
    final_at = _final_at(lines)
    return end if final_at is None else min(end, final_at)


def validate_review_record(body: str, payload: Mapping[str, Any]) -> list[str]:
    """The human record agrees with a valid declaration (the guard's `validate_review_record` with `rules_bound`;
    module docstring)."""
    items, fence_error = _record_items(body[: body.find(REVIEW_BEGIN)])
    lines = [text for kind, text in items if kind == "prose"]
    if not _looks_like_record(lines):
        return ["review record missing"]
    reasons: list[str] = []
    if fence_error:
        _add(reasons, "review prompt missing")
    head = str(payload["head"])
    heads = [line for line in lines if _starts_with_label(line, "Head")]
    if not heads or any(not _one_sha(line, head) for line in heads):
        _add(reasons, "review head line does not match")
    lane_ids = [str(lane["id"]) for lane in payload["lanes"]]
    if not _runs_ok(lines, lane_ids):
        _add(reasons, "review runs line does not match")
    headers = [(index, match.group(1)) for index, line in enumerate(lines) if (match := _LANE_HEADER.match(line))]
    if [lane_id for _, lane_id in headers] != lane_ids:
        _add(reasons, "review lane record missing")
    finals = [line for line in lines if _starts_with_label(line, "Final result")]
    passes, defects = int(payload["passes"]), int(payload["defects"])
    if not finals or any(not _final_result_ok(line, passes, defects) for line in finals):
        _add(reasons, "review final result does not match")
    if len(headers) == len(lane_ids):
        for position, (start, _lane_id) in enumerate(headers):
            end = _section_end(lines, headers, position)
            for reason in _pass_lane_reasons(lines[start + 1 : end], _fences_between(items, start, end)):
                _add(reasons, reason)
    for reason in _set_aside_reasons(lines):
        _add(reasons, reason)
    if payload.get("schema") == _SCHEMA_V2:
        for reason in _original_match_reasons(lines, items, headers, payload):
            _add(reasons, reason)
    return reasons


def _norm_fact(value: str) -> str:
    return _plain(value).casefold().rstrip(".")


def _set_aside_text(lines: list[str]) -> str | None:
    indexes = [index for index, line in enumerate(lines) if _starts_with_label(line, "Set aside")]
    if not indexes:
        return None
    parts: list[str] = []
    for index in indexes:
        value = _plain(lines[index].split(":", 1)[1]).rstrip(".")
        if value == "":
            value = "\n".join(item.rstrip(".") for item in _set_aside_bullets(lines, index))
        parts.append(value.casefold())
    return "\n".join(parts)


def _lane_matches(
    lines: list[str], items: Sequence[tuple[str, str]], headers: Sequence[tuple[int, str]], position: int, lane: Any
) -> bool:
    start = headers[position][0]
    end = _section_end(lines, headers, position)
    section = lines[start + 1 : end]
    found: dict[str, str] = {}
    for line in section:
        labeled = _lane_label(line)
        if labeled is not None and labeled[0] in {"Provider", "Model", "Model number"}:
            found[labeled[0]] = labeled[1]
    expected = {"Provider": lane["provider"], "Model": lane["model"], "Model number": lane["model_number"]}
    if any(_norm_fact(found.get(label, "")) != _norm_fact(value) for label, value in expected.items()):
        return False
    prompt = str(lane["prompt"]).strip()
    has_prompt_label = any((labeled := _lane_label(line)) is not None and labeled[0] == "Prompt" for line in section)
    fences = [text.strip() for text in _fences_between(items, start, end) if text.strip()]
    return has_prompt_label and bool(fences) and all(text == prompt for text in fences)


def _original_match_reasons(
    lines: list[str], items: Sequence[tuple[str, str]], headers: Sequence[tuple[int, str]], payload: Mapping[str, Any]
) -> list[str]:
    """Human lines must carry the same record the original already holds (a valid v2 declaration: a set aside text
    and pass lanes with every fact)."""
    mismatch = ["review record does not match the original"]
    stated = _set_aside_text(lines)
    if stated is None or stated != _norm_fact(str(payload["set_aside"])):
        return mismatch
    for position, lane in enumerate(payload["lanes"]):
        if position >= len(headers) or not _lane_matches(lines, items, headers, position, lane):
            return mismatch
    return []


def _declared_sha(payload: Mapping[str, Any]) -> str | None:
    declared = payload.get("head")
    if isinstance(declared, str) and _SHA.fullmatch(declared) is not None:
        return declared
    return None


def _lane_ids_of(body: str) -> set[str]:
    try:
        payload = parse_review_block(body)
    except ReviewError:
        return set()
    lanes = payload.get("lanes")
    if not isinstance(lanes, list):
        return set()
    return {lane["id"] for lane in lanes if isinstance(lane, Mapping) and isinstance(lane.get("id"), str)}


def declaration_reasons(body: str, *, classes: bool = False) -> list[str]:
    """Every reason the guard finds in the comment alone (its `_declaration_reasons` with the module's fixed values);
    empty for a record the guard counts. `classes` is the switch `finding_classes` of the hub (ADR-2294)."""
    reasons: list[str] = []
    try:
        payload = parse_review_block(body)
    except ReviewError as exc:
        _add(reasons, str(exc))
        return reasons
    declaration = validate_declaration(payload, head=_declared_sha(payload) or "", classes=classes)
    reasons.extend(declaration)
    passes = payload.get("passes")
    if _is_int(passes) and passes >= 1:
        reasons.extend(validate_visible(body, passes, classes=classes))
    else:
        _add(reasons, "review visible text missing")
    if not declaration:
        reasons.extend(validate_review_record(body, payload))
    return reasons


DEFECTS_MAX = 2**31 - 1
"""The largest `defects` the hub stores (`hub.core_review.defects` is a PostgreSQL integer)."""


def read_comment(body: str | None, *, classes: bool = False) -> Review | None:
    """The review a comment holds (module docstring); None for a comment that is no A38 review comment. `classes` is
    the switch `finding_classes` of the hub: on, a v2 block counts `merge_blockers` in place of `blocks_merge`
    (ADR-2294)."""
    if body is None or not looks_like_review(body):
        return None
    run = 2 if _lane_ids_of(body) == set(RUNS[1]) else 1
    try:
        payload = parse_review_block(body)
        head = _declared_sha(payload)
        if mixes_report_and_review(body) or declaration_reasons(body, classes=classes):
            return Review(run, head, "invalid", None)
        defects = int(payload["defects"])
    except Exception:
        # Anyone may comment on a core pull request: whatever the body holds (a number beyond the digit limit, a
        # nesting beyond the recursion limit, a list where a string belongs, ...), it is at most an invalid review and
        # never an error that stops the reader.
        return Review(run, None, "invalid", None)
    if not 0 <= defects <= DEFECTS_MAX:
        # `hub.core_review.defects` is an integer: a count beyond it is no review the hub can keep.
        return Review(run, None, "invalid", None)
    model = model_of(payload) if run == 2 else None
    return Review(run, head, "defects" if defects > 0 else "no_defect", defects, model)


ANSWERS_KEPT = 65_536
"""How many answers of `read_comment_once` the process keeps, by the SHA-256 of the comment's body (some 200 bytes
each): more than the review comments of all pull requests the reader reads, so no flood of them on one pull request
evicts its own answers in a read."""
_ANSWERS: OrderedDict[tuple[bytes, bool], Review] = OrderedDict()
_ANSWERS_LOCK = threading.Lock()


def read_comment_once(body: str | None, *, classes: bool = False) -> Review | None:
    """`read_comment`, parsed once per body and state of the switch `finding_classes` (`classes`): the reader reads
    every comment of a pull request at each read, so an unchanged review comment is answered from the answers of the
    last `ANSWERS_KEPT` bodies (`read_comment` depends on the body and the switch alone, and a `Review` is frozen)."""
    if body is None or not looks_like_review(body):
        return None
    digest = (hashlib.sha256(body.encode("utf-8", "surrogatepass")).digest(), classes)
    with _ANSWERS_LOCK:
        kept = _ANSWERS.get(digest)
        if kept is not None:
            _ANSWERS.move_to_end(digest)
            return kept
    answer = read_comment(body, classes=classes)
    assert answer is not None  # the body names the marker
    with _ANSWERS_LOCK:
        _ANSWERS[digest] = answer
        while len(_ANSWERS) > ANSWERS_KEPT:
            _ANSWERS.popitem(last=False)
    return answer
