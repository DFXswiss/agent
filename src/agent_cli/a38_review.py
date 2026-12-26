"""Author review-completion declaration checked by dfx pr guard.

The guard does not run the review lanes and does not execute pull-request
code. A passing declaration is a consistent author statement plus the
guard's own thread check, not cryptographic proof that a review ran.
The statement must include the review record. The guard rejects a missing,
placeholder, or contradictory record. It does not prove which model ran.
When the base revision contains REVIEW.md, every pass lane's prompt must
contain COMPLIANCE_PROMPT. That sentence reminds the lane to read
CONTRIBUTING.md and REVIEW.md at the base revision and the linked issue,
and not to change files. Further sentences may follow. The guard does not
judge them and does not prove that a model ran. A short, missing, or
placeholder prompt stays "review prompt missing". The reminder reason is
only for a shaped prompt that lacks the sentence. A contents 404 means the
file is absent only when the base commit itself can be read. Otherwise the
lookup fails closed. A repository without REVIEW.md at a readable base
keeps the previous prompt check.
A review declaration stays valid when its head is the pull request head,
or when a later commit still contains the named commit, that commit is
after the pull request base, and every file changed between that commit
and the current head ends with ``.md``. The comment must be created after
the commit it names. The base commit, an older commit, an unrelated or
diverged SHA, and a non-markdown change after the named commit do not
count. An unreadable or possibly truncated change list fails closed. The
local CI report stays bound to the current head.
"""

from __future__ import annotations

import json
import re
from collections.abc import Collection
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Mapping, Sequence

from .a38_errors import is_guard_error, is_rate_limit_error
from .a38_head_class import AHEAD, MERGE, SAME_COMMIT, UNREADABLE, GitHubReader, classify
from .readme_only import github_file_paths, is_markdown_path, pull_is_markdown_only
from . import a38_visual, object_ids


def _reraise_rate_limit(exc: BaseException) -> None:
    """A rate limit is not an unreadable review fact."""
    if is_rate_limit_error(exc):
        raise exc


REVIEW_BEGIN = "<!-- A38-REVIEW:v1 -->"
REVIEW_END = "<!-- /A38-REVIEW:v1 -->"
LIFECYCLE_REASON = "Review completion missing"
BLOCKING_REVIEW_REASON = "Review defects block the merge"
SECOND_REVIEW_MISSING = "second review comment missing"
# Each comment holds one full run: conformity plus logic of one suffix.
# Two reviews are required before Ready. One review is enough only when the
# opener is listed in one_review_authors on the trusted default branch.
# A missing file, a missing key, or an empty list keeps two reviews required.
# An entry that exists only on the pull request head does not count.
RUNS = (
    ("conformity-a", "logic-a"),
    ("conformity-b", "logic-b"),
)
LANE_IDS = tuple(lane_id for run in RUNS for lane_id in run)
# GitHub caps a compare response's file list at 300 entries and does not mark
# the list as truncated. A list at that length is treated as incomplete.
GITHUB_COMPARE_FILES_CAP = 300
_SHA = object_ids.FULL_RE
_STALE_REVIEW_REASON = re.compile(
    r"^review head ([0-9a-f]{12}) is not the current head ([0-9a-f]{12})$"
)
WRONG_HEAD_REASON = "review head does not match the pull request"
_WRONG_HEAD_REASON = re.compile(
    r"^review head does not match the pull request "
    r"\(review head ([0-9a-f]{12}), current head ([0-9a-f]{12})\)$"
)
_NA_EVIDENCE = re.compile(
    rf"^markdown-only rebase, previously approved at ({object_ids.FULL})$"
)
_FENCE = re.compile(r"```json\s*\n(.*?)\n```", re.DOTALL)
_PASS_KEYS = frozenset({"id", "result", "status"})
_PASS_KEYS_V2 = _PASS_KEYS | {"provider", "model", "model_number", "prompt"}
_NA_KEYS = frozenset({"id", "result", "evidence"})
_OBJECT_KEYS = frozenset({"schema", "head", "passes", "defects", "lanes"})
_OBJECT_KEYS_V2 = _OBJECT_KEYS | {"set_aside", "blocks_merge"}
# With the switch finding_classes of the hub on (ADR-2294), the count
# merge_blockers takes the place of blocks_merge in a v2 block.
_OBJECT_KEYS_V2_CLASSES = _OBJECT_KEYS | {"set_aside", "merge_blockers"}
_SCHEMA_V2 = "a38-review/v2"
# Reminder given to every pass lane when the base revision has REVIEW.md.
# Extra sentences may follow. This is not a proof that a model obeyed it.
COMPLIANCE_PROMPT = (
    "Read CONTRIBUTING.md and REVIEW.md at the base revision. "
    "Review this pull request against those files and against the linked issue. "
    "Do not change any files."
)


class ReviewError(ValueError):
    """The comment is not a readable A38 review block."""


def is_stale_review_reason(reason: object) -> bool:
    """True for the forced reason of an ancestor head with non-markdown changes."""
    return isinstance(reason, str) and _STALE_REVIEW_REASON.fullmatch(reason) is not None


def stale_review_heads(reason: object) -> tuple[str, str] | None:
    """The record head and current head named by a stale review reason."""
    if not isinstance(reason, str):
        return None
    match = _STALE_REVIEW_REASON.fullmatch(reason)
    if match is None:
        return None
    return match.group(1), match.group(2)


def wrong_head_reason(declared: str, head: str) -> str:
    """The reason for a declared head that is not this pull request, naming both short heads."""
    return f"{WRONG_HEAD_REASON} (review head {declared[:12]}, current head {head[:12]})"


def is_wrong_head_reason(reason: object) -> bool:
    """True for the wrong-head reason, with or without the two heads."""
    return isinstance(reason, str) and (
        reason == WRONG_HEAD_REASON
        or _WRONG_HEAD_REASON.fullmatch(reason) is not None
    )


def wrong_review_heads(reason: object) -> tuple[str, str] | None:
    """The record head and current head named by a wrong-head reason, else None."""
    if not isinstance(reason, str):
        return None
    match = _WRONG_HEAD_REASON.fullmatch(reason)
    if match is None:
        return None
    return match.group(1), match.group(2)


def looks_like_review(body: str | None) -> bool:
    return isinstance(body, str) and "A38-REVIEW:v1" in body


def mixes_report_and_review(body: str | None) -> bool:
    """True when one comment carries both report marker pairs."""
    if not isinstance(body, str):
        return False
    has_report = (
        "<!-- DFX-LOCAL-CI:v1 -->" in body or "<!-- /DFX-LOCAL-CI:v1 -->" in body
    )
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
        return json.loads(
            text,
            parse_constant=_reject_nonfinite,
            object_pairs_hook=_pairs_no_duplicates,
        )
    except ReviewError:
        raise
    except json.JSONDecodeError as exc:
        raise ReviewError(f"JSON is invalid: {exc.msg}") from exc


def parse_review_block(body: str) -> dict[str, Any]:
    if not isinstance(body, str) or not body:
        raise ReviewError("review comment body missing")
    if body.count(REVIEW_BEGIN) != 1 or body.count(REVIEW_END) != 1:
        raise ReviewError("review markers missing or duplicated")
    begin = body.find(REVIEW_BEGIN)
    end = body.find(REVIEW_END)
    if begin > end:
        raise ReviewError("review markers out of order")
    inside = body[begin + len(REVIEW_BEGIN) : end]
    fences = _FENCE.findall(inside)
    if len(fences) != 1:
        raise ReviewError("review block must contain one json fence")
    payload = loads_strict(fences[0].strip())
    if not isinstance(payload, dict):
        raise ReviewError("review block must be a JSON object")
    return payload


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _add(reasons: list[str], text: str) -> None:
    if text not in reasons:
        reasons.append(text)


# The second review uses one sentence. The JSON boolean blocks_merge and
# the defect count pick which sentence. A pass-count line is none of them.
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
    begin = body.find(REVIEW_BEGIN)
    end = body.find(REVIEW_END)
    visible = body
    if 0 <= begin < end:
        visible = body[: begin] + body[end + len(REVIEW_END) :]
    return visible.splitlines()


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


def _second_sentences(
    payload: Mapping[str, Any], *, classes: bool = False
) -> tuple[tuple[str, ...], tuple[str, ...]] | None:
    """The one sentence each language must show for this second-run payload."""
    defects = payload.get("defects")
    if not _is_int(defects):
        return None
    # With the switch finding_classes on, a v2 second run names the count
    # merge_blockers, equal to defects, and no blocks_merge (ADR-2294).
    if classes and payload.get("schema") == _SCHEMA_V2:
        count = payload.get("merge_blockers")
        if "blocks_merge" in payload or not _is_int(count) or count < 0 or count != defects:
            return None
        return _BLOCKING if count >= 1 else _NO_DEFECTS
    # A v1 second run can only say that it found no defects. v2 must name
    # the boolean; a missing or non-boolean flag is not one of the sentences.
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


def _title_model(body: str) -> tuple[bool, str | None]:
    """Whether this comment must name one model, and that model.

    An n_a-only run names no model. Every pass lane must have one Model
    line, and those lines must all be the same text. A model in the JSON,
    when a lane has one, must be that same text.
    """
    try:
        payload = parse_review_block(body)
    except ReviewError:
        return True, None
    lanes = payload.get("lanes")
    if not isinstance(lanes, list) or not lanes:
        return True, None
    pass_ids: list[str] = []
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
        pass_ids.append(lane_id)
    if not pass_ids:
        return False, None
    found: dict[str, str] = {}
    current: str | None = None
    in_fence = False
    for line in _visible_lines(body):
        # Same fence rule as _record_items: an opening line may carry
        # an info string, and only a bare closing fence ends the body.
        # A line such as ```python inside the prompt must not flip this
        # and hide the next lane's Model line.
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
        if not isinstance(lane, Mapping) or lane.get("id") not in pass_ids:
            continue
        named = lane.get("model")
        if isinstance(named, str) and named.strip() and named.strip() != model:
            return True, None
    return True, model


def _leading_titles(lines: list[str]) -> tuple[str | None, str | None]:
    """The first content line after ``EN:`` and the first after ``DE:``."""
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
    """One model named by both titles, or None when that fact is absent.

    The guard does not judge the name and does not keep a list of models.
    Both titles must carry the same non-empty text. A placeholder is absent.
    """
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


def validate_visible(body: str, passes: int, *, classes: bool = False) -> list[str]:
    if not isinstance(body, str) or not _is_int(passes) or passes < 1:
        return ["review visible text missing"]
    lines = _visible_lines(body)
    required, model = _title_model(body)
    kind = "second" if _lane_ids_of(body) == set(RUNS[1]) else "first"
    reasons: list[str] = []
    # A pass run must name one model in both titles. An n_a run must not.
    # Two reviews are required. This still rejects a posted comment on its
    # own shape. Absence of the second run is a separate Ready failure.
    # One review is enough only when the opener is listed in one_review_authors
    # on the trusted default branch. A missing file, a missing key, or an empty
    # list keeps two reviews required. An entry only on the pull request head
    # does not count.
    if required and _stated_title_model(lines, kind) is None:
        _add(reasons, "review title model missing")

    def fail() -> list[str]:
        _add(reasons, "review visible text missing")
        return reasons

    if required and not model:
        return fail()
    if _lane_ids_of(body) == set(RUNS[1]):
        try:
            second_payload = parse_review_block(body)
        except ReviewError:
            return fail()
        pair = _second_sentences(second_payload, classes=classes)
        if pair is None:
            return fail()
        en_lines, de_lines = pair
        en_title, de_title = _review_titles("second", model)
        if not _prefix_matches(
            lines, ("EN:", en_title, *en_lines, "DE:", de_title, *de_lines)
        ):
            return fail()
        # Ready lines are the first run. The pass-count lines are neither run.
        # The old two-line defect pair is not a second-run sentence.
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
        if any(line in banned for line in lines):
            return fail()
        return reasons
    en_title, de_title = _review_titles("first", model)
    en_sentence = f"Ready after {passes} review passes."
    de_sentence = f"Bereit nach {passes} Review-Durchläufen."

    def next_content(start: int) -> int:
        """Next non-blank line. Blank lines may separate the required lines; other text may not."""
        for index in range(start, len(lines)):
            if lines[index].strip():
                return index
        return -1

    en_at = next_content(0)
    title_at = next_content(en_at + 1) if en_at >= 0 and lines[en_at] == "EN:" else -1
    ready_at = next_content(title_at + 1) if title_at >= 0 and lines[title_at] == en_title else -1
    summary_at = next_content(ready_at + 1) if ready_at >= 0 and lines[ready_at] == en_sentence else -1
    if summary_at >= 0 and lines[summary_at] == "DE:":
        summary_at = -1
    de_at = next_content(summary_at + 1) if summary_at >= 0 else -1
    if de_at >= 0 and lines[de_at] != "DE:":
        de_at = -1
    de_title_at = next_content(de_at + 1) if de_at >= 0 else -1
    if de_title_at >= 0 and lines[de_title_at] != de_title:
        de_title_at = -1
    de_sentence_at = next_content(de_title_at + 1) if de_title_at >= 0 else -1
    if de_sentence_at >= 0 and lines[de_sentence_at] != de_sentence:
        de_sentence_at = -1
    de_summary = next_content(de_sentence_at + 1) if de_sentence_at >= 0 else -1
    if min(en_at, title_at, ready_at, summary_at, de_at, de_title_at, de_sentence_at, de_summary) < 0:
        return fail()
    return reasons


def _pass_lane_complete(lane: Mapping[str, Any], *, rules_bound: bool) -> bool:
    provider = lane.get("provider")
    model = lane.get("model")
    number = lane.get("model_number")
    prompt = lane.get("prompt")
    if not all(isinstance(value, str) for value in (provider, model, number, prompt)):
        return False
    if not _named_value(provider) or not _named_value(model) or not _named_value(number):
        return False
    if rules_bound:
        return _prompt_ok(prompt)
    return _prompt_shape_ok(prompt)


def _validate_lanes(
    lanes: list[Any],
    *,
    head: str,
    markdown_only: bool,
    complete: bool,
    rules_bound: bool,
) -> list[str]:
    reasons: list[str] = []
    seen: list[str] = []
    kinds: set[str] = set()
    na_shas: list[str] = []
    present: set[str] = set()
    for lane in lanes:
        if not isinstance(lane, Mapping):
            _add(reasons, "review lane is not an object")
            continue
        lane_id = lane.get("id")
        if not isinstance(lane_id, str) or lane_id not in LANE_IDS or lane_id in seen:
            _add(reasons, "review lane id is invalid")
            continue
        seen.append(lane_id)
        present.add(lane_id)
        result = lane.get("result")
        if result == "pass":
            kinds.add("pass")
            pass_keys = _PASS_KEYS_V2 if complete else _PASS_KEYS
            prompt = lane.get("prompt")
            # A short, blank, or placeholder prompt is missing. That must
            # not be reported as a malformed lane, or the reminder reason
            # would be the only special case and this one would never surface.
            prompt_missing = complete and not (
                isinstance(prompt, str) and _prompt_shape_ok(prompt)
            )
            noncompliant = (
                rules_bound
                and complete
                and isinstance(prompt, str)
                and _prompt_shape_ok(prompt)
                and COMPLIANCE_PROMPT not in prompt
            )
            if prompt_missing:
                _add(reasons, "review prompt missing")
            elif noncompliant:
                _add(
                    reasons,
                    "review prompt must check CONTRIBUTING.md and REVIEW.md read-only",
                )
            structurally_bad = set(lane) != pass_keys or lane.get("status") != "complete"
            if structurally_bad or (
                complete
                and not prompt_missing
                and not noncompliant
                and not _pass_lane_complete(lane, rules_bound=rules_bound)
            ):
                _add(reasons, "review pass lane is malformed")
        elif result == "n_a":
            kinds.add("n_a")
            if set(lane) != _NA_KEYS:
                _add(reasons, "review n_a lane is malformed")
            else:
                evidence = lane.get("evidence")
                match = _NA_EVIDENCE.fullmatch(evidence) if isinstance(evidence, str) else None
                if match is None:
                    _add(reasons, "review n_a evidence is malformed")
                else:
                    sha = match.group(1)
                    if sha == head:
                        _add(reasons, "review n_a SHA equals the current head")
                    na_shas.append(sha)
        else:
            _add(reasons, "review lane result is invalid")
    complete = 0
    for pair in RUNS:
        count = sum(1 for lane_id in pair if lane_id in present)
        if count == 2:
            complete += 1
        elif count == 1:
            _add(reasons, "review run is incomplete")
    if complete < 1:
        _add(reasons, "review lanes must include one full run")
    if complete > 1:
        _add(reasons, "review runs must be separate comments")
    if "pass" in kinds and "n_a" in kinds:
        _add(reasons, "review lanes mix pass and n_a")
    if "n_a" in kinds:
        if not markdown_only:
            _add(reasons, "review n_a requires a markdown-only change set")
        if len(set(na_shas)) > 1:
            _add(reasons, "review n_a SHAs differ")
    return reasons


def _payload_is_second_run(payload: Mapping[str, Any]) -> bool:
    lanes = payload.get("lanes")
    if not isinstance(lanes, list):
        return False
    ids = {
        lane.get("id")
        for lane in lanes
        if isinstance(lane, Mapping) and isinstance(lane.get("id"), str)
    }
    return ids == set(RUNS[1])


def _defect_reasons(payload: Mapping[str, Any], *, classes: bool = False) -> list[str]:
    """First run: zero defects. Second run: blocks_merge decides the count.

    With the switch finding_classes on (``classes``), a v2 block's
    ``merge_blockers`` takes the place of ``blocks_merge`` (ADR-2294).
    """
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
        elif flag is False:
            if not _is_int(defects) or defects < 0:
                _add(reasons, "review defects must be an integer >= 0")
    elif not _is_int(defects) or defects != 0:
        _add(reasons, "review defects must be 0")
    if has_flag and not second:
        _add(reasons, "review blocks_merge is only for the second run")
    return reasons


def _blocker_reasons(payload: Mapping[str, Any]) -> list[str]:
    """A v2 block with the switch finding_classes on (ADR-2294).

    ``merge_blockers``, an integer >= 0, takes the place of ``blocks_merge``.
    A second run names it and its ``defects`` equal it; a first run names
    none and counts no defect.
    """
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


def validate_declaration(
    payload: Mapping[str, Any],
    *,
    head: str,
    markdown_only: bool,
    rules_bound: bool = True,
    covered_heads: Collection[str] | None = None,
    classes: bool = False,
) -> list[str]:
    if not isinstance(payload, Mapping):
        return ["review declaration is not an object"]
    reasons: list[str] = []
    complete = payload.get("schema") == _SCHEMA_V2
    allowed = (_OBJECT_KEYS_V2_CLASSES if classes else _OBJECT_KEYS_V2) if complete else _OBJECT_KEYS
    if set(payload) - allowed:
        _add(reasons, "review declaration has unknown keys")
    if payload.get("schema") not in {"a38-review/v1", _SCHEMA_V2}:
        _add(reasons, "review schema is not a38-review/v1 or a38-review/v2")
    if complete:
        aside = payload.get("set_aside")
        if (
            not isinstance(aside, str)
            or not aside.strip()
            or _is_placeholder(aside, allow_none=True)
        ):
            _add(reasons, "review set aside missing")
    declared = payload.get("head")
    if not isinstance(declared, str) or _SHA.fullmatch(declared) is None:
        _add(reasons, "review head is not a 40- or 64-hex SHA")
    elif declared != head and (covered_heads is None or declared not in covered_heads):
        # ``head`` stays the pull request head. ``covered_heads`` lists that
        # head and ancestors the caller has already proved. A caller that
        # passes nothing still requires an exact match.
        if _SHA.fullmatch(head):
            _add(reasons, wrong_head_reason(declared, head))
        else:
            _add(reasons, WRONG_HEAD_REASON)
    passes = payload.get("passes")
    if not _is_int(passes) or passes < 1:
        _add(reasons, "review passes must be an integer >= 1")
    reasons.extend(_defect_reasons(payload, classes=classes))
    lanes = payload.get("lanes")
    if not isinstance(lanes, list):
        _add(reasons, "review lanes missing")
    else:
        reasons.extend(
            _validate_lanes(
                lanes,
                head=head,
                markdown_only=markdown_only,
                complete=complete,
                rules_bound=rules_bound,
            )
        )
    return reasons


def _utc(value: str) -> datetime | None:
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(timezone.utc)


_PLACEHOLDERS = frozenset({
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
})
_LANE_HEADER = re.compile(r"^[*_\s]*Lane `([a-z0-9-]+)`:")


def _is_placeholder(value: str, *, allow_none: bool = False) -> bool:
    banned = _PLACEHOLDERS - {"none"} if allow_none else _PLACEHOLDERS
    text = value.strip().casefold()
    return text in banned or text.rstrip(".") in banned


def _named_value(value: str) -> bool:
    text = value.strip()
    return 1 <= len(text) <= 200 and not _is_placeholder(text)


def _runs_line(lane_ids: Sequence[str]) -> str | None:
    present = set(lane_ids)
    complete = [pair for pair in RUNS if all(lane_id in present for lane_id in pair)]
    if len(complete) == 1:
        left, right = complete[0]
        return f"Runs: `{left}` with `{right}`. Two reviews are required."
    if len(complete) == 2:
        return "Runs: `conformity-a` with `logic-a`, and `conformity-b` with `logic-b`."
    return None


def render_review_record(payload: Mapping[str, Any], *, rules_bound: bool = True) -> str:
    """Record lines the guard requires before the review machine block.

    A pass lane must already name its provider, model, model number, and
    prompt. A missing fact is an error. This does not fill in a sample.
    The reminder sentence is required only when ``rules_bound`` is true,
    the same rule the validator uses when the base revision has ``REVIEW.md``.
    Extra sentences stay allowed either way.
    """
    lanes = payload.get("lanes")
    if not isinstance(lanes, list):
        raise ReviewError("review lanes missing")
    lane_ids = [
        lane.get("id")
        for lane in lanes
        if isinstance(lane, Mapping) and isinstance(lane.get("id"), str)
    ]
    lines = [
        f"Head: `{payload.get('head')}`",
        _runs_line([lane_id for lane_id in lane_ids if isinstance(lane_id, str)]) or "",
        "",
    ]
    for lane in lanes:
        if not isinstance(lane, Mapping):
            raise ReviewError("review lane is not an object")
        lines.append(f"Lane `{lane.get('id')}`:")
        if lane.get("result") == "n_a":
            lines.append("Result: n_a")
        elif lane.get("result") == "pass":
            provider = lane.get("provider")
            model = lane.get("model")
            number = lane.get("model_number")
            prompt = lane.get("prompt")
            if not all(isinstance(value, str) for value in (provider, model, number, prompt)):
                raise ReviewError("review pass lane is malformed")
            assert isinstance(provider, str)
            assert isinstance(model, str)
            assert isinstance(number, str)
            assert isinstance(prompt, str)
            if (
                not _named_value(provider)
                or not _named_value(model)
                or not _named_value(number)
                or not _prompt_shape_ok(prompt)
            ):
                raise ReviewError("review pass lane is malformed")
            if rules_bound and COMPLIANCE_PROMPT not in prompt:
                raise ReviewError(
                    "review prompt must check CONTRIBUTING.md and REVIEW.md read-only"
                )
            lines.extend([
                f"Provider: {provider}",
                f"Model: {model}",
                f"Model number: {number}",
                "Result: pass",
                "Prompt:",
                "```text",
                prompt.strip(),
                "```",
            ])
        else:
            raise ReviewError("review pass lane is malformed")
        lines.append("")
    lines.append(
        f"Final result: `passes` {payload.get('passes')}, `defects` {payload.get('defects')}."
    )
    aside = payload.get("set_aside")
    lines.append(
        f"Set aside: {aside}" if isinstance(aside, str) and aside.strip() else "Set aside: none."
    )
    lines.append("")
    return "\n".join(lines)


def _plain(value: str) -> str:
    """Drop emphasis marks. Keep the underscore inside tokens such as n_a."""
    text = re.sub(r"[*`]+", "", value)
    text = re.sub(r"(?<![A-Za-z0-9])_|_(?![A-Za-z0-9])", "", text)
    return text.strip()


def _starts_with_label(line: str, label: str) -> bool:
    prefix = re.sub(r"^[*_\s]+", "", line)
    return prefix.casefold().startswith(label.casefold() + ":")


def _record_items(text: str) -> tuple[list[tuple[str, str]], bool]:
    """Prose lines and fenced bodies. The fence tag is not significant.

    An unclosed fence, or a review marker inside a fence, is an error.
    """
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
                if REVIEW_BEGIN in lines[index] or REVIEW_END in lines[index]:
                    error = True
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


def _fences_between(
    items: Sequence[tuple[str, str]],
    start: int,
    end: int,
) -> list[str]:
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
        token = label.casefold() + ":"
        if folded.startswith(token):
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
    folded = re.sub(
        r"\b(is|are|was|were|does|did|do)n['\u2019]?t\b",
        r"\1 not",
        folded,
    )
    return re.sub(r"\b([a-z]+)n['\u2019]t\b", r"\1 not", folded)


def _result_is_pass(value: str) -> bool:
    folded = _plain(value).casefold().strip()
    folded = _expand_negations(folded)
    if re.match(r"(?:not|no|never|nicht|kein|keine|fail|n_a)\b", folded):
        return False
    passes = list(re.finditer(r"\bpass(?:ed)?\b", folded))
    if not passes:
        return False
    if any(_span_negated(folded, match.start(), match.end()) for match in passes):
        return False
    if any(
        not _span_negated(folded, match.start(), match.end())
        for match in re.finditer(r"\bfail\b", folded)
    ):
        return False
    if any(
        not _span_negated(folded, match.start(), match.end())
        for match in re.finditer(r"\bn_a\b", folded)
    ):
        return False
    return True


def _is_na_result(value: str) -> bool:
    folded = _plain(value).casefold().strip()
    folded = _expand_negations(folded)
    if re.match(r"(?:not|no|never|nicht|kein|keine|pass|fail)\b", folded):
        return False
    nas = list(re.finditer(r"\bn_a\b", folded))
    if not nas:
        return False
    if any(_span_negated(folded, match.start(), match.end()) for match in nas):
        return False
    if any(
        not _span_negated(folded, match.start(), match.end())
        for match in re.finditer(r"\bpass(?:ed)?\b", folded)
    ):
        return False
    if any(
        not _span_negated(folded, match.start(), match.end())
        for match in re.finditer(r"\bfail\b", folded)
    ):
        return False
    return True


def _pass_lane_reasons(
    section: list[str], fences: Sequence[str], *, rules_bound: bool
) -> list[str]:
    reasons: list[str] = []
    found: dict[str, list[str]] = {
        "Provider": [],
        "Model": [],
        "Model number": [],
        "Result": [],
        "Prompt": [],
    }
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
    acceptable = _prompt_ok if rules_bound else _prompt_shape_ok
    if not found["Prompt"] or not any(acceptable(text) for text in present):
        # A short or missing prompt is still "missing". The reminder
        # reason is only for a prompt that already has a valid shape,
        # and only when the base revision has REVIEW.md.
        shaped_without_rules = [
            text
            for text in present
            if _prompt_shape_ok(text) and COMPLIANCE_PROMPT not in text
        ]
        if rules_bound and shaped_without_rules:
            _add(
                reasons,
                "review prompt must check CONTRIBUTING.md and REVIEW.md read-only",
            )
        else:
            _add(reasons, "review prompt missing")
    return reasons


def _na_lane_reasons(section: list[str], fences: Sequence[str]) -> list[str]:
    for line in section:
        labeled = _lane_label(line)
        if labeled is not None and labeled[0] != "Result":
            return ["review n_a lane must not name a model"]
    if any(text.strip() for text in fences):
        return ["review n_a lane must not name a model"]
    results = [
        labeled[1]
        for line in section
        if (labeled := _lane_label(line)) is not None and labeled[0] == "Result"
    ]
    if not results or any(not _is_na_result(value) for value in results):
        return ["review result missing"]
    return []


def _set_aside_reasons(lines: list[str]) -> list[str]:
    indexes = [
        index for index, line in enumerate(lines) if _starts_with_label(line, "Set aside")
    ]
    if not indexes:
        return ["review set aside missing"]
    for index in indexes:
        value = _plain(lines[index].split(":", 1)[1])
        if value == "":
            bullets: list[str] = []
            for line in lines[index + 1 :]:
                if _starts_with_label(line, "Set aside"):
                    break
                if line.startswith("- "):
                    bullets.append(_plain(line[2:]))
            if not bullets or any(not item or _is_placeholder(item) for item in bullets):
                return ["review set aside missing"]
            continue
        if _is_placeholder(value, allow_none=True):
            return ["review set aside missing"]
    return []


_NEGATION_WORD = re.compile(r"\b(?:not|no|never|nicht|kein|keine)\b")


def _span_negated(folded: str, start: int, end: int) -> bool:
    """True when this claim's own clause contains a negation word.

    The clause runs from the previous comma or sentence break to the next one.
    """
    prefix = re.split(r"[,.!;]", folded[:start])[-1]
    suffix = re.split(r"[,.!;]", folded[end:], maxsplit=1)[0]
    return any(
        _NEGATION_WORD.search(part) is not None
        for part in (prefix, folded[start:end], suffix)
    )


def _one_sha(line: str, expected: object) -> bool:
    if not isinstance(expected, str):
        return False
    folded = _expand_negations(line.casefold())
    expected_sha = expected.casefold()
    found = object_ids.find_full(folded)
    if found != [expected_sha]:
        return False
    start = folded.find(expected_sha)
    return not _span_negated(folded, start, start + len(expected_sha))


def _expected_pairs(lane_ids: Sequence[str]) -> set[tuple[str, str]] | None:
    present = set(lane_ids)
    complete = [pair for pair in RUNS if all(lane_id in present for lane_id in pair)]
    if not complete:
        return None
    covered = {lane_id for pair in complete for lane_id in pair}
    if any(lane_id not in covered for lane_id in lane_ids):
        return None
    return set(complete)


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
        ids = list(
            re.finditer(
                r"\b(?:conformity-a|logic-a|conformity-b|logic-b)\b",
                part,
            )
        )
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


# A count stays inside its own clause. A comma is the field boundary.
_COUNT_GAP = r"[^\w,.;!]{0,8}"


def _same_count(left: re.Match[str], right: re.Match[str]) -> bool:
    return left.start(1) == right.start(1) and left.end(1) == right.end(1)


def _final_result_ok(line: str, passes: object, defects: object = 0) -> bool:
    if not _is_int(passes) or not _is_int(defects):
        return False
    if not _starts_with_label(line, "Final result"):
        return False
    folded = _expand_negations(line.casefold())
    word_passes = list(re.finditer(rf"\bpasses{_COUNT_GAP}(\d+)\b", folded))
    word_defects = list(re.finditer(rf"\bdefects?{_COUNT_GAP}(\d+)\b", folded))
    # "defects 0, passes 1" must not read the 0 as a pass count.
    number_passes = [
        match
        for match in re.finditer(rf"\b(\d+){_COUNT_GAP}passes\b", folded)
        if not any(_same_count(match, owner) for owner in word_defects)
    ]
    number_defects = [
        match
        for match in re.finditer(rf"\b(\d+){_COUNT_GAP}defects?\b", folded)
        if not any(_same_count(match, owner) for owner in word_passes)
    ]
    pass_matches = [*word_passes, *number_passes]
    defect_matches = [
        match
        for match in (*word_defects, *number_defects)
        if not any(
            match.start() < other.end() and other.start() < match.end()
            for other in pass_matches
        )
    ]
    good_passes: list[int] = []
    negated_passes: list[int] = []
    for match in pass_matches:
        number = int(match.group(1))
        if _span_negated(folded, match.start(), match.end()):
            negated_passes.append(number)
        else:
            good_passes.append(number)
    good_defects: list[int] = []
    negated_defects: list[int] = []
    for match in defect_matches:
        number = int(match.group(1))
        if _span_negated(folded, match.start(), match.end()):
            negated_defects.append(number)
        else:
            good_defects.append(number)
    if not good_passes or any(number != passes for number in good_passes):
        return False
    if not good_defects or any(number != defects for number in good_defects):
        return False
    if any(number == passes for number in negated_passes):
        return False
    if any(number == defects for number in negated_defects):
        return False
    return True


def _looks_like_record(lines: Sequence[str]) -> bool:
    for line in lines:
        if _starts_with_label(line, "Head") or _starts_with_label(line, "Runs"):
            return True
        if _starts_with_label(line, "Final result") or _starts_with_label(line, "Set aside"):
            return True
        if _LANE_HEADER.match(line):
            return True
    return False


def validate_review_record(
    body: str, payload: Mapping[str, Any], *, rules_bound: bool = True
) -> list[str]:
    """Require the human record to agree with the declaration.

    Field order, the fence tag, and extra explanation do not matter.
    A missing fact, a placeholder, or a contradiction still invalidates it.
    Lines inside a fence are the prompt, not record fields.
    """
    if not isinstance(body, str) or not isinstance(payload, Mapping):
        return ["review record missing"]
    begin = body.find(REVIEW_BEGIN)
    record = body[:begin] if begin >= 0 else body
    items, fence_error = _record_items(record)
    lines = [text for kind, text in items if kind == "prose"]
    if not _looks_like_record(lines):
        return ["review record missing"]
    reasons: list[str] = []
    if fence_error:
        _add(reasons, "review prompt missing")
    head = payload.get("head")
    heads = [line for line in lines if _starts_with_label(line, "Head")]
    if not heads or any(not _one_sha(line, head) for line in heads):
        _add(reasons, "review head line does not match")
    lanes = payload.get("lanes")
    lane_ids: list[str] = []
    lane_results: list[str] = []
    if isinstance(lanes, list):
        for lane in lanes:
            if isinstance(lane, Mapping) and isinstance(lane.get("id"), str):
                lane_ids.append(lane["id"])
                result = lane.get("result")
                lane_results.append(result if isinstance(result, str) else "")
            else:
                lane_ids.append("")
                lane_results.append("")
    run_lines = [line for line in lines if _starts_with_label(line, "Runs")]
    expected_pairs = _expected_pairs(lane_ids)
    if (
        expected_pairs is None
        or not run_lines
        or any(
            (claimed := _claimed_pairs(line)) is None or claimed != expected_pairs
            for line in run_lines
        )
    ):
        _add(reasons, "review runs line does not match")
    headers = [
        (index, match.group(1))
        for index, line in enumerate(lines)
        if (match := _LANE_HEADER.match(line)) is not None
    ]
    if [lane_id for _, lane_id in headers] != lane_ids:
        _add(reasons, "review lane record missing")
    passes = payload.get("passes")
    defects = payload.get("defects")
    finals = [line for line in lines if _starts_with_label(line, "Final result")]
    if not finals or any(not _final_result_ok(line, passes, defects) for line in finals):
        _add(reasons, "review final result does not match")
    final_at = next(
        (index for index, line in enumerate(lines) if _starts_with_label(line, "Final result")),
        None,
    )
    if len(headers) == len(lane_ids):
        for position, (start, _lane_id) in enumerate(headers):
            end = headers[position + 1][0] if position + 1 < len(headers) else len(lines)
            if final_at is not None:
                end = min(end, final_at)
            section = lines[start + 1 : end]
            fences = _fences_between(items, start, end)
            if lane_results[position] == "n_a":
                for reason in _na_lane_reasons(section, fences):
                    _add(reasons, reason)
            else:
                for reason in _pass_lane_reasons(section, fences, rules_bound=rules_bound):
                    _add(reasons, reason)
    for reason in _set_aside_reasons(lines):
        _add(reasons, reason)
    if payload.get("schema") == _SCHEMA_V2:
        for reason in _original_match_reasons(lines, items, headers, payload):
            _add(reasons, reason)
    return reasons


def _norm_fact(value: str) -> str:
    return _plain(value).casefold().rstrip(".")


def _set_aside_text(lines: Sequence[str]) -> str | None:
    indexes = [
        index for index, line in enumerate(lines) if _starts_with_label(line, "Set aside")
    ]
    if not indexes:
        return None
    parts: list[str] = []
    for index in indexes:
        value = _plain(lines[index].split(":", 1)[1]).rstrip(".")
        if value == "":
            bullets: list[str] = []
            for line in lines[index + 1 :]:
                if _starts_with_label(line, "Set aside"):
                    break
                if line.startswith("- "):
                    bullets.append(_plain(line[2:]).rstrip("."))
            value = "\n".join(bullets)
        parts.append(value.casefold())
    return "\n".join(parts)


def _original_match_reasons(
    lines: list[str],
    items: Sequence[tuple[str, str]],
    headers: Sequence[tuple[int, str]],
    payload: Mapping[str, Any],
) -> list[str]:
    """Human lines must carry the same record the original already holds."""
    reasons: list[str] = []
    aside = payload.get("set_aside")
    stated = _set_aside_text(lines)
    if not isinstance(aside, str) or stated is None or stated != _norm_fact(aside):
        _add(reasons, "review record does not match the original")
    lanes = payload.get("lanes")
    if not isinstance(lanes, list):
        return ["review record does not match the original"]
    final_at = next(
        (index for index, line in enumerate(lines) if _starts_with_label(line, "Final result")),
        None,
    )
    for position, lane in enumerate(lanes):
        if not isinstance(lane, Mapping) or lane.get("result") != "pass":
            continue
        if position >= len(headers):
            _add(reasons, "review record does not match the original")
            continue
        start = headers[position][0]
        end = headers[position + 1][0] if position + 1 < len(headers) else len(lines)
        if final_at is not None:
            end = min(end, final_at)
        section = lines[start + 1 : end]
        found: dict[str, str] = {}
        for line in section:
            labeled = _lane_label(line)
            if labeled is not None and labeled[0] in {"Provider", "Model", "Model number"}:
                found[labeled[0]] = labeled[1]
        expected = {
            "Provider": lane.get("provider"),
            "Model": lane.get("model"),
            "Model number": lane.get("model_number"),
        }
        if any(
            not isinstance(value, str) or _norm_fact(found.get(label, "")) != _norm_fact(value)
            for label, value in expected.items()
        ):
            _add(reasons, "review record does not match the original")
        prompt = lane.get("prompt")
        has_prompt_label = any(
            (labeled := _lane_label(line)) is not None and labeled[0] == "Prompt"
            for line in section
        )
        fences = [text.strip() for text in _fences_between(items, start, end) if text.strip()]
        if (
            not isinstance(prompt, str)
            or not has_prompt_label
            or not fences
            or any(text != prompt.strip() for text in fences)
        ):
            _add(reasons, "review record does not match the original")
    return reasons


def _comment_stamp(comment: Mapping[str, Any]) -> datetime | None:
    """When the comment was created. An edit does not make it newer."""
    created_raw = comment.get("created_at")
    if not isinstance(created_raw, str):
        return None
    return _utc(created_raw)


def _declared_sha(body: str) -> str | None:
    """40- or 64-hex head inside a parseable review block, if it has one."""
    try:
        payload = parse_review_block(body)
    except ReviewError:
        return None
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
    ids: set[str] = set()
    for lane in lanes:
        if isinstance(lane, Mapping) and isinstance(lane.get("id"), str):
            ids.add(lane["id"])
    return ids


def _declaration_reasons(
    body: str,
    *,
    head: str,
    markdown_only: bool,
    rules_bound: bool,
    covered_heads: Collection[str] | None = None,
    classes: bool = False,
) -> list[str]:
    reasons: list[str] = []
    try:
        payload = parse_review_block(body)
    except ReviewError as exc:
        _add(reasons, str(exc))
        return reasons
    declaration = validate_declaration(
        payload,
        head=head,
        markdown_only=markdown_only,
        rules_bound=rules_bound,
        covered_heads=covered_heads,
        classes=classes,
    )
    reasons.extend(declaration)
    passes = payload.get("passes")
    if _is_int(passes) and passes >= 1:
        reasons.extend(validate_visible(body, passes, classes=classes))
    else:
        _add(reasons, "review visible text missing")
    # A half run fails on the lane rules. Do not also demand a finished record.
    if not declaration:
        reasons.extend(validate_review_record(body, payload, rules_bound=rules_bound))
    return reasons


def _review_candidates(
    comments: Sequence[Mapping[str, Any]],
    *,
    author_id: int,
    guard_user_id: int,
    committed: datetime,
    head: str,
    covered_at: Mapping[str, str] | None,
    ancestry_unavailable: Collection[str] | None,
    stale_heads: Collection[str] | None = None,
) -> tuple[list[tuple[datetime, int, Mapping[str, Any], str | None]], bool]:
    """Author review comments that are new enough to cover this head.

    The fourth item is a forced reason when ancestry cannot be read, the
    declared head is not this pull request, or the declared head is an
    ancestor with a non-markdown change after it. ``mixed_after_head`` is
    true when a comment carries both the review block and the local CI report.
    """
    unavailable = frozenset(ancestry_unavailable or ())
    stale = frozenset(stale_heads or ())
    candidates: list[tuple[datetime, int, Mapping[str, Any], str | None]] = []
    mixed_after_head = False
    for comment in comments:
        user = comment.get("user") if isinstance(comment, Mapping) else None
        if not isinstance(user, Mapping):
            continue
        if user.get("id") == guard_user_id:
            continue
        if not isinstance(comment.get("id"), int) or not isinstance(comment.get("created_at"), str):
            continue
        if user.get("id") != author_id:
            continue
        body = comment.get("body")
        text = body if isinstance(body, str) else None
        stamp = _comment_stamp(comment)
        if mixes_report_and_review(text):
            if stamp is not None and stamp > committed:
                mixed_after_head = True
            continue
        if not looks_like_review(text):
            continue
        if stamp is None:
            continue
        forced: str | None = None
        boundary: datetime | None = committed
        if covered_at is not None and isinstance(text, str):
            declared = _declared_sha(text)
            if declared in unavailable:
                forced = "review ancestry unavailable"
                boundary = None
            elif declared is not None and declared in stale:
                forced = (
                    f"review head {declared[:12]} is not the current head "
                    f"{head[:12]}"
                )
                boundary = None
            elif declared is not None and declared in covered_at:
                named = _utc(covered_at[declared])
                if named is None:
                    forced = "review ancestry unavailable"
                    boundary = None
                else:
                    boundary = named
            elif declared is not None:
                # Not the head and not an ancestor after the base. Say so
                # even when the comment is older than the current head.
                forced = (
                    wrong_head_reason(declared, head)
                    if _SHA.fullmatch(head)
                    else WRONG_HEAD_REASON
                )
                boundary = None
        if boundary is not None and stamp <= boundary:
            continue
        candidates.append((stamp, int(comment["id"]), comment, forced))
    return candidates, mixed_after_head


def _second_run_merge_signal(payload: Mapping[str, Any], *, classes: bool = False) -> bool | None:
    """True drafts, False clears, None is not a signal.

    Only a JSON boolean counts. The string ``"true"`` does not. A true flag
    without a counted defect does not draft and does not clear an older
    signal. A v1 second run with ``defects`` 0 and no flag clears. With the
    switch finding_classes on (``classes``), a v2 second run signals by its
    count ``merge_blockers``, equal to ``defects``: one or more drafts, 0
    clears (ADR-2294).
    """
    if not _payload_is_second_run(payload):
        return None
    defects = payload.get("defects")
    if (
        payload.get("schema") == "a38-review/v1"
        and "blocks_merge" not in payload
        and defects == 0
    ):
        return False
    if classes and payload.get("schema") == _SCHEMA_V2:
        count = payload.get("merge_blockers")
        if "blocks_merge" in payload or not _is_int(count) or count < 0 or count != defects:
            return None
        return count >= 1
    if payload.get("schema") != _SCHEMA_V2 or type(payload.get("blocks_merge")) is not bool:
        return None
    if payload.get("blocks_merge") is True and _is_int(defects) and defects >= 1:
        return True
    if payload.get("blocks_merge") is False and _is_int(defects) and defects >= 0:
        return False
    return None


def _second_run_selection(
    comments: Sequence[Mapping[str, Any]],
    *,
    author_id: int,
    guard_user_id: int,
    committed_at: str,
    head: str,
    markdown_only: bool,
    rules_bound: bool,
    covered_at: Mapping[str, str] | None = None,
    ancestry_unavailable: Collection[str] | None = None,
    stale_heads: Collection[str] | None = None,
    classes: bool = False,
) -> tuple[str, Mapping[str, Any] | None]:
    """Status and the comment that carries it, if a second run covers the head."""
    committed = _utc(committed_at)
    if committed is None:
        return "absent", None
    if covered_at is not None and _utc(covered_at.get(head, "")) is None:
        return "absent", None
    candidates, _mixed = _review_candidates(
        comments,
        author_id=author_id,
        guard_user_id=guard_user_id,
        committed=committed,
        head=head,
        covered_at=covered_at,
        ancestry_unavailable=ancestry_unavailable,
        stale_heads=stale_heads,
    )
    candidates.sort(key=lambda item: (item[0], item[1]), reverse=True)
    ancestry_reason: str | None = None
    stale_reason: str | None = None
    for _stamp, _cid, comment, forced in candidates:
        body = comment.get("body")
        text = body if isinstance(body, str) else ""
        if _lane_ids_of(text) != set(RUNS[1]):
            continue
        # A wrong head is not this pull request. Keep looking. Unreadable
        # ancestry is remembered and must not hide an older well-formed run.
        if is_wrong_head_reason(forced):
            continue
        if forced:
            if is_stale_review_reason(forced):
                if stale_reason is None:
                    stale_reason = forced
            elif ancestry_reason is None:
                ancestry_reason = forced
            continue
        try:
            payload = parse_review_block(text)
        except ReviewError:
            continue
        signal = _second_run_merge_signal(payload, classes=classes)
        if signal is None:
            continue
        # Same declaration and record as the first run. A missing prompt
        # or a missing human record is not a signal. The sentence check
        # lives in that declaration.
        if _declaration_reasons(
            text,
            head=head,
            markdown_only=markdown_only,
            rules_bound=rules_bound,
            covered_heads=None if covered_at is None else covered_at.keys(),
            classes=classes,
        ):
            continue
        return ("blocking" if signal else "clear"), comment
    # Nothing covers the head. Unreadable ancestry outranks stale, which
    # outranks absence.
    if ancestry_reason is not None:
        return ancestry_reason, None
    if stale_reason is not None:
        return stale_reason, None
    return "absent", None


def second_run_status(
    comments: Sequence[Mapping[str, Any]],
    *,
    author_id: int,
    guard_user_id: int,
    committed_at: str,
    head: str,
    markdown_only: bool,
    rules_bound: bool,
    covered_at: Mapping[str, str] | None = None,
    ancestry_unavailable: Collection[str] | None = None,
    stale_heads: Collection[str] | None = None,
    classes: bool = False,
) -> str:
    """``blocking``, ``clear``, or ``absent`` for the newest well-formed second run.

    The signal is boolean ``blocks_merge`` together with a counted ``defects``.
    A v1 second run with ``defects`` 0 and no flag is ``clear``. The visible
    sentence must be the one that flag requires, and a pass run must name one
    shared non-empty model in both titles. The guard does not judge that name.
    The comment must also pass the same declaration and human-record checks
    as the first run, including the prompt. A comment that does not parse,
    whose declaration or record is invalid, whose prompt or record is missing,
    whose sentence does not match the flag, whose pass-run titles do not name
    that model, or whose flag is not a boolean paired with a counted defect,
    is skipped. A declared head that is not this pull request is skipped
    before those checks. It is not an ancestry failure. A stale second run,
    whose declared head is an ancestor with a non-markdown change after it,
    is also skipped. A second run whose ancestry cannot be read, or that is
    stale, is remembered, and the search continues. An older well-formed
    second run remains the signal and is ``blocking`` or ``clear``. If none
    remains, unreadable ancestry outranks stale: the result is
    ``review ancestry unavailable``, then the stale reason, and only then
    ``absent``. ``absent`` is no well-formed second run, no unread read, and
    no stale run. Under the standard that absence fails Ready. One review is
    enough only when the opener is listed in one_review_authors on the
    trusted default-branch file. A missing file, a missing key, or an empty
    list keeps that failure. An entry only on the pull request head does
    not count. Unreadable ancestry fails Ready for every opener, including
    one on that list.
    This does not choose the first-run completion comment. With the switch
    finding_classes on (``classes``, ADR-2294), the signal of a v2 block is
    its count ``merge_blockers`` in place of ``blocks_merge``.
    """
    return _second_run_selection(
        comments,
        author_id=author_id,
        guard_user_id=guard_user_id,
        committed_at=committed_at,
        head=head,
        markdown_only=markdown_only,
        rules_bound=rules_bound,
        covered_at=covered_at,
        ancestry_unavailable=ancestry_unavailable,
        stale_heads=stale_heads,
        classes=classes,
    )[0]


def newest_second_run_blocks_merge(
    comments: Sequence[Mapping[str, Any]],
    *,
    author_id: int,
    guard_user_id: int,
    committed_at: str,
    head: str,
    markdown_only: bool,
    rules_bound: bool,
    covered_at: Mapping[str, str] | None = None,
    ancestry_unavailable: Collection[str] | None = None,
    stale_heads: Collection[str] | None = None,
    classes: bool = False,
) -> bool:
    """True when the newest well-formed second-run comment counts blocking defects."""
    return (
        second_run_status(
            comments,
            author_id=author_id,
            guard_user_id=guard_user_id,
            committed_at=committed_at,
            head=head,
            markdown_only=markdown_only,
            rules_bound=rules_bound,
            covered_at=covered_at,
            ancestry_unavailable=ancestry_unavailable,
            stale_heads=stale_heads,
            classes=classes,
        )
        == "blocking"
    )


def select_review_comment(
    comments: Sequence[Mapping[str, Any]],
    *,
    author_id: int,
    guard_user_id: int,
    committed_at: str,
    head: str,
    markdown_only: bool,
    rules_bound: bool = True,
    covered_at: Mapping[str, str] | None = None,
    ancestry_unavailable: Collection[str] | None = None,
    stale_heads: Collection[str] | None = None,
    classes: bool = False,
) -> tuple[Mapping[str, Any] | None, list[str]]:
    """Newest valid first-run author declaration that still covers this head.

    Age is ``created_at`` only. An edit does not make a comment newer; post a
    new comment instead. Other comments do not remove an earlier valid
    declaration. A newer malformed declaration falls back to an older valid one.
    A later second-run comment is ignored for this choice and does not hide
    an older valid first-run comment. It does not replace this comment.
    If it is the only review comment, the result is
    ``review completion comment missing``. Two reviews are required. One review
    is enough only when the opener is listed in one_review_authors on the
    trusted default-branch file. A missing file, a missing key, or an empty
    list keeps two reviews required. An entry only on the pull request head
    does not count. That check is separate and uses
    ``second review comment missing``. Blocking defects on the
    second run are also separate: they do not choose this comment, and
    they still return Ready to Draft. A comment that also carries
    local-CI markers is skipped.

    Without ``covered_at``, the declaration must name ``head`` and the comment
    must be created after ``committed_at``. With ``covered_at``, each key is a
    SHA the caller has proved is ``head`` or an ancestor of it, and the value
    is that SHA's committer time. The comment must be created after the commit
    it names, not after every later commit. A declared SHA that is not one of
    those keys gives ``review head does not match the pull request`` with both
    short heads, including when the comment is older than the current head.
    ``ancestry_unavailable``
    lists SHAs whose ancestry could not be read; those declarations fail closed.
    ``stale_heads`` lists ancestor SHAs with a non-markdown change after them;
    those declarations fail with the stale reason naming both heads.
    """
    committed = _utc(committed_at)
    if committed is None:
        return None, ["review commit time unavailable"]
    if covered_at is not None and _utc(covered_at.get(head, "")) is None:
        return None, ["review commit time unavailable"]
    covered_heads = frozenset(covered_at) if covered_at is not None else None
    candidates, mixed_after_head = _review_candidates(
        comments,
        author_id=author_id,
        guard_user_id=guard_user_id,
        committed=committed,
        head=head,
        covered_at=covered_at,
        ancestry_unavailable=ancestry_unavailable,
        stale_heads=stale_heads,
    )
    if not candidates:
        if mixed_after_head:
            return None, ["local CI report and review record must be separate comments"]
        return None, ["review completion comment missing"]
    candidates.sort(key=lambda item: (item[0], item[1]), reverse=True)
    newest_reasons: list[str] = []
    for _stamp, _cid, comment, forced in candidates:
        body = comment.get("body")
        text = body if isinstance(body, str) else ""
        # The second run never satisfies this selector. Absence is a
        # separate Ready failure under the standard. One review is enough
        # only when the opener is listed in one_review_authors on the trusted
        # default branch. A missing file, a missing key, or an empty list
        # keeps two reviews required. An entry only on the pull request head
        # does not count.
        if _lane_ids_of(text) == set(RUNS[1]):
            continue
        if forced:
            reasons = [forced]
        else:
            reasons = _declaration_reasons(
                text,
                head=head,
                markdown_only=markdown_only,
                rules_bound=rules_bound,
                covered_heads=covered_heads,
                classes=classes,
            )
        if not reasons:
            return comment, []
        if not newest_reasons:
            newest_reasons = reasons
    if not newest_reasons:
        return None, ["review completion comment missing"]
    return None, newest_reasons


def _is_bot(author: Any) -> bool:
    if not isinstance(author, Mapping):
        return False
    if author.get("__typename") == "Bot":
        return True
    login = author.get("login")
    return isinstance(login, str) and login.endswith("[bot]")


def _comment_nodes(thread: Mapping[str, Any]) -> list[Mapping[str, Any]] | None:
    comments = thread.get("comments")
    if not isinstance(comments, Mapping):
        return None
    nodes = comments.get("nodes")
    if not isinstance(nodes, list):
        return None
    out: list[Mapping[str, Any]] = []
    for node in nodes:
        if not isinstance(node, Mapping):
            return None
        out.append(node)
    return out


def _decision_marker(body: str) -> str | None:
    latest: str | None = None
    for line in body.splitlines():
        stripped = line.strip()
        if stripped.startswith("User-Entscheid aufgehoben:"):
            latest = "off"
        elif stripped.startswith("User-Entscheid:"):
            latest = "on"
    return latest


def _open_thread_allowed(nodes: Sequence[Mapping[str, Any]]) -> bool:
    if not nodes:
        return False
    if _is_bot(nodes[0].get("author")):
        return False
    latest: str | None = None
    for node in nodes:
        body = node.get("body")
        if not isinstance(body, str):
            continue
        marker = _decision_marker(body)
        if marker is not None:
            latest = marker
    return latest == "on"


def unresolved_thread_reasons(threads: Sequence[Mapping[str, Any]]) -> list[str]:
    if isinstance(threads, (str, bytes)) or not isinstance(threads, Sequence):
        return ["review thread payload invalid"]
    blocked = False
    for thread in threads:
        if not isinstance(thread, Mapping) or not isinstance(thread.get("isResolved"), bool):
            return ["review thread payload invalid"]
        if thread["isResolved"]:
            continue
        nodes = _comment_nodes(thread)
        if nodes is None:
            return ["review thread payload invalid"]
        if not _open_thread_allowed(nodes):
            blocked = True
    if blocked:
        return ["unresolved review threads"]
    return []


_THREADS_QUERY = """
query($owner: String!, $name: String!, $number: Int!, $cursor: String) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      reviewThreads(first: 50, after: $cursor) {
        pageInfo { hasNextPage endCursor }
        nodes {
          isResolved
          comments(first: 100) {
            pageInfo { hasNextPage endCursor }
            nodes { body author { login __typename } }
          }
        }
      }
    }
  }
}
""".strip()


def _load_threads(api: Any, repo: str, number: int) -> list[str]:
    # A thread whose first comment page is truncated fails closed. Paging
    # every thread's comments would be a second query shape; 100 comments
    # is the cap this gate will read.
    if repo.count("/") != 1:
        return ["review thread query failed"]
    owner, name = repo.split("/", 1)
    nodes: list[Any] = []
    cursor: str | None = None
    for _page in range(20):
        try:
            status, data, _headers = api.request(
                "POST",
                "/graphql",
                body={
                    "query": _THREADS_QUERY,
                    "variables": {
                        "owner": owner,
                        "name": name,
                        "number": number,
                        "cursor": cursor,
                    },
                },
                retry=False,
            )
        except Exception as exc:
            _reraise_rate_limit(exc)
            return ["review thread query failed"]
        if status != 200 or not isinstance(data, Mapping) or data.get("errors"):
            return ["review thread query failed"]
        repository = (data.get("data") or {}) if isinstance(data.get("data"), Mapping) else None
        if not isinstance(repository, Mapping):
            return ["review thread query failed"]
        pull = (repository.get("repository") or {}) if isinstance(repository.get("repository"), Mapping) else None
        if not isinstance(pull, Mapping):
            return ["review thread query failed"]
        pull_request = pull.get("pullRequest")
        connection = pull_request.get("reviewThreads") if isinstance(pull_request, Mapping) else None
        if not isinstance(connection, Mapping):
            return ["review thread query failed"]
        page = connection.get("nodes")
        info = connection.get("pageInfo")
        if not isinstance(page, list) or not isinstance(info, Mapping):
            return ["review thread query failed"]
        for node in page:
            comments = node.get("comments") if isinstance(node, Mapping) else None
            page_info = comments.get("pageInfo") if isinstance(comments, Mapping) else None
            # A missing page, a non-boolean flag, or another page all fail closed.
            if not isinstance(page_info, Mapping) or page_info.get("hasNextPage") is not False:
                return ["review thread query failed"]
        nodes.extend(page)
        if info.get("hasNextPage") is True:
            cursor = info.get("endCursor")
            if not isinstance(cursor, str) or not cursor:
                return ["review thread query failed"]
            continue
        if info.get("hasNextPage") is not False:
            return ["review thread query failed"]
        return unresolved_thread_reasons(nodes)
    return ["review thread query failed"]


def _head_committed_at(api: Any, repo: str, head: str) -> str | None:
    """Committer time of the current head. Missing or unreadable time fails closed."""
    if _SHA.fullmatch(head) is None:
        return None
    try:
        status, data, _headers = api.request("GET", f"/repos/{repo}/commits/{head}")
    except Exception as exc:
        _reraise_rate_limit(exc)
        return None
    if status != 200 or not isinstance(data, Mapping):
        return None
    commit = data.get("commit")
    committer = commit.get("committer") if isinstance(commit, Mapping) else None
    date = committer.get("date") if isinstance(committer, Mapping) else None
    if not isinstance(date, str) or _utc(date) is None:
        return None
    return date


def review_rules_bound(api: Any, repo: str, base_sha: str) -> bool | None:
    """Whether the base revision has REVIEW.md.

    True and false are answers. None means the lookup failed, and the gate
    then fails closed instead of skipping the reminder. A contents 404 is
    false only when the base commit itself can be read. A missing commit
    and a missing repository use that same 404, so they are not "unbound".
    """
    if not isinstance(base_sha, str) or _SHA.fullmatch(base_sha) is None:
        return None
    try:
        status, _data, _headers = api.request(
            "GET", f"/repos/{repo}/contents/REVIEW.md?ref={base_sha}"
        )
    except Exception as exc:
        _reraise_rate_limit(exc)
        return None
    if status == 200:
        return True
    if status != 404:
        return None
    try:
        commit_status, commit_data, _headers = api.request(
            "GET", f"/repos/{repo}/commits/{base_sha}"
        )
    except Exception as exc:
        _reraise_rate_limit(exc)
        return None
    if commit_status == 200 and isinstance(commit_data, Mapping):
        return False
    return None


def _history_relation(
    api: Any, repo: str, earlier: str, later: str
) -> tuple[str, Any]:
    """How ``later`` stands relative to ``earlier``.

    ``descendant`` means ``later`` is strictly ahead and ``behind_by`` is 0.
    ``same`` means the two SHAs are the same commit. ``other`` means behind,
    diverged, or the earlier object is missing. ``unavailable`` means the
    comparison could not be read. The compare is ``earlier...later``.

    The second item is the compare response's raw ``files`` value, or None
    when no usable response was read. Callers that compare against the base
    ignore it.
    """
    if (
        repo.count("/") != 1
        or _SHA.fullmatch(earlier) is None
        or _SHA.fullmatch(later) is None
    ):
        return "unavailable", None
    if earlier == later:
        return "same", None
    try:
        status, data, _headers = api.request(
            "GET", f"/repos/{repo}/compare/{earlier}...{later}"
        )
    except Exception as exc:
        _reraise_rate_limit(exc)
        return "unavailable", None
    if status == 404:
        return "other", None
    if status != 200 or not isinstance(data, Mapping):
        return "unavailable", None
    relation = data.get("status")
    files = data.get("files")
    if relation == "identical":
        return "same", files
    if relation == "ahead":
        behind = data.get("behind_by")
        if isinstance(behind, int) and not isinstance(behind, bool) and behind == 0:
            return "descendant", files
        return "unavailable", None
    if relation in {"behind", "diverged"}:
        return "other", None
    return "unavailable", None


def _changes_after_are_markdown(files: Any) -> bool | None:
    """Whether a compare file list is readable and holds only markdown files.

    None means the list is unreadable, malformed, or possibly truncated, so
    the caller must fail closed. An empty list is a readable change set with
    no files and therefore counts as markdown-only.
    """
    if not isinstance(files, list):
        return None
    if len(files) >= GITHUB_COMPARE_FILES_CAP:
        return None
    paths = github_file_paths(files)
    if paths is None:
        return None
    return all(is_markdown_path(path) for path in paths)


def drive_sync(api: Any, steps: Any) -> Any:
    """Run a read plan of ``a38_visual`` (a generator of GET paths) with ``api``.

    A read that raises answers ``(0, None)``, except GitHub's rate limit,
    which is raised as everywhere in the guard. Returns the plan's result.
    """
    try:
        path = next(steps)
        while True:
            try:
                status, data, _headers = api.request("GET", path)
                answer: tuple[int, Any] = (status, data)
            except Exception as exc:
                _reraise_rate_limit(exc)
                answer = (0, None)
            path = steps.send(answer)
    except StopIteration as done:
        return done.value


def _covering_review_heads(
    api: Any,
    repo: str,
    head: str,
    comments: Sequence[Mapping[str, Any]],
    *,
    base_sha: str,
    author_id: int,
    guard_user_id: int,
    visual: set[str] | None = None,
) -> tuple[dict[str, str], frozenset[str], frozenset[str]]:
    """Commit times of declared heads that still cover this pull request.

    ``head`` itself is not included. A declared head counts when the current
    head contains it, it is after ``base_sha``, and every file changed between
    that commit and ``head`` ends with ``.md``. The base commit itself does not
    count. Only the author's review comments are read. A commit whose history,
    change list, or commit time cannot be read is unreadable. A readable
    ancestor with a non-markdown change after it is stale.

    The one other change a declared head is kept over is the visual baseline
    carry (ADR-1525, ``a38_visual.cover``): only approved screenshot baseline
    PNGs changed after it, and a visual review of exactly ``head`` approved
    every one of them. Such a head is also added to ``visual`` when given, so
    the review rule of every merge can tell it from a Markdown carry. Evidence
    that does not read completely is unreadable, every other miss is stale.

    Returns ``(covered, unavailable, stale)``.
    """
    declared_shas: list[str] = []
    for comment in comments:
        user = comment.get("user") if isinstance(comment, Mapping) else None
        if not isinstance(user, Mapping) or user.get("id") in {guard_user_id, None}:
            continue
        if user.get("id") != author_id:
            continue
        body = comment.get("body")
        text = body if isinstance(body, str) else None
        if mixes_report_and_review(text) or not looks_like_review(text) or text is None:
            continue
        declared = _declared_sha(text)
        if declared is None or declared == head or declared in declared_shas:
            continue
        declared_shas.append(declared)
    covered: dict[str, str] = {}
    unavailable: set[str] = set()
    stale: set[str] = set()
    for declared in declared_shas:
        to_head, files = _history_relation(api, repo, declared, head)
        if to_head == "other":
            continue
        if to_head not in {"descendant", "same"}:
            unavailable.add(declared)
            continue
        to_base, _base_files = _history_relation(api, repo, base_sha, declared)
        if to_base == "unavailable":
            unavailable.add(declared)
            continue
        if to_base != "descendant":
            continue
        named_at = _head_committed_at(api, repo, declared)
        if named_at is None:
            unavailable.add(declared)
            continue
        if to_head == "descendant":
            markdown_after = _changes_after_are_markdown(files)
            if markdown_after is None:
                unavailable.add(declared)
                continue
            if not markdown_after:
                carried = drive_sync(
                    api,
                    a38_visual.cover(
                        repo,
                        declared,
                        head,
                        files,
                        comments,
                        author_id=author_id,
                        guard_user_id=guard_user_id,
                    ),
                )
                if carried == a38_visual.UNAVAILABLE:
                    unavailable.add(declared)
                    continue
                if carried != a38_visual.COVERED:
                    stale.add(declared)
                    continue
                if visual is not None:
                    visual.add(declared)
        covered[declared] = named_at
    return covered, frozenset(unavailable), frozenset(stale)


def _record_review_comment(
    record: dict[str, Any], which: str, comment: Mapping[str, Any]
) -> None:
    """Fill the declared head, and for the first run its creation time."""
    body = comment.get("body")
    declared = _declared_sha(body) if isinstance(body, str) else None
    if declared is not None:
        record[f"{which}_head"] = declared
    if which == "first":
        created = comment.get("created_at")
        if isinstance(created, str):
            record["first_created_at"] = created


def first_review_on_head_at(
    comments: Sequence[Mapping[str, Any]],
    *,
    author_id: int,
    guard_user_id: int,
    committed_at: str,
    head: str,
    markdown_only: bool,
    rules_bound: bool,
    classes: bool = False,
) -> str:
    """Creation time of the oldest valid first-run comment that names exactly ``head``.

    This is the defect-free Review 1 comment of the head (a first run counts
    only with ``defects`` 0). A comment that names an ancestor does not count
    here, even when it still covers ``head`` for the review gate: a new head
    needs a new Review 1 comment before its next full test run. Each comment
    is judged alone by ``select_review_comment``, so a newer comment never
    hides an older valid one. An empty string means there is none.
    ``classes`` is the switch finding_classes (ADR-2294).
    """
    named = {"classes": True} if classes else {}
    found: list[tuple[datetime, str]] = []
    for comment in comments:
        created = comment.get("created_at")
        stamp = _utc(created) if isinstance(created, str) else None
        if stamp is None:
            continue
        chosen, _reasons = select_review_comment(
            [comment],
            author_id=author_id,
            guard_user_id=guard_user_id,
            committed_at=committed_at,
            head=head,
            markdown_only=markdown_only,
            rules_bound=rules_bound,
            covered_at={head: committed_at},
            **named,
        )
        if chosen is not None:
            found.append((stamp, str(created)))
    return min(found)[1] if found else ""


CARRY_CANDIDATES = 5
"""Second-run heads the reduced review reads at most, newest first, to find the last reviewed head (ADR-1193)."""


def _second_run_heads(
    comments: Sequence[Mapping[str, Any]], *, author_id: int, guard_user_id: int
) -> list[str]:
    """Heads the author's second-run comments name, newest comment first, each once."""
    found: list[tuple[datetime, int, str]] = []
    for comment in comments:
        user = comment.get("user") if isinstance(comment, Mapping) else None
        if not isinstance(user, Mapping) or user.get("id") != author_id or author_id == guard_user_id:
            continue
        body = comment.get("body")
        stamp = _comment_stamp(comment)
        if not isinstance(body, str) or stamp is None or mixes_report_and_review(body):
            continue
        declared = _declared_sha(body) if looks_like_review(body) else None
        if declared is None or _lane_ids_of(body) != set(RUNS[1]):
            continue
        cid = comment.get("id")
        found.append((stamp, cid if _is_int(cid) else 0, declared))
    found.sort(reverse=True)
    heads: list[str] = []
    for _stamp, _cid, declared in found:
        if declared not in heads:
            heads.append(declared)
    return heads


def _reduced_review_cover(
    api: Any,
    repo: str,
    head: str,
    first_comment: Mapping[str, Any] | None,
    comments: Sequence[Mapping[str, Any]],
    *,
    author_id: int,
    guard_user_id: int,
    covered: Mapping[str, str],
    stale: frozenset[str],
    base_sha: str,
) -> tuple[dict[str, str], frozenset[str]]:
    """The heads a second run may name for ``head`` (ADR-1193, reduced review).

    A second run of an earlier head still covers ``head`` when the selected
    first run names exactly ``head`` (the reduced review of this head) and
    ``head`` only merged the base branch since that earlier head
    (``a38_head_class.classify`` is ``merge``). The earlier head is the newest
    second-run head the head contains that is no commit of ``base_sha``; a
    merge of the base leaves it before ``base_sha``, so it may be in neither
    ``covered`` nor ``stale``. Only that one head is classified, and at most
    ``CARRY_CANDIDATES`` second-run heads are read to find it. A head whose
    facts cannot be read is not carried (fail closed).
    """
    carried = dict(covered)
    body = first_comment.get("body") if first_comment is not None else None
    if not isinstance(body, str) or _declared_sha(body) != head:
        return carried, stale
    reader = GitHubReader(api, repo)
    heads = _second_run_heads(comments, author_id=author_id, guard_user_id=guard_user_id)
    for reviewed in heads[:CARRY_CANDIDATES]:
        if reviewed == head or reviewed in covered:
            return carried, stale
        contained = reader.compare(reviewed, head)[0]
        if contained == UNREADABLE:
            return carried, stale  # a failed read must not skip a newer review run
        if contained != AHEAD:
            continue
        if reader.compare(reviewed, base_sha)[0] in (AHEAD, SAME_COMMIT, UNREADABLE):
            return carried, stale
        if classify(reader, reviewed=reviewed, head=head, base=base_sha) != MERGE:
            return carried, stale
        named_at = _head_committed_at(api, repo, reviewed)
        if named_at is None:
            return carried, stale
        carried[reviewed] = named_at
        return carried, frozenset(stale - {reviewed})
    return carried, stale


def evaluate_review_gate(
    api: Any,
    *,
    repo: str,
    number: int,
    head: str,
    base_sha: str,
    author_id: int,
    comments: Sequence[Mapping[str, Any]],
    markdown_only: bool,
    one_review_author: bool = False,
    record: dict[str, Any] | None = None,
    rules_base_sha: str = "",
    classes: bool = False,
) -> tuple[bool, list[str]]:
    """Ready needs two review runs. ``one_review_author`` is the only exception.

    ``classes`` is the switch finding_classes of the hub (ADR-2294): on, a
    second run signals by ``merge_blockers`` in place of ``blocks_merge``;
    off (the default) the gate reads exactly as before.

    ``base_sha`` is the base a covering review head must be after;
    ``rules_base_sha``, when given, is the base whose ``REVIEW.md`` binds the
    review prompt (empty: ``base_sha``). The approval gate gives the merge
    base and the tip of the base branch it judges against (ADR-871).

    The flag is true only when the pull opener is listed in
    ``one_review_authors`` on the trusted default-branch pr-guard config.
    A missing file, a missing key, or an empty list keeps two reviews required.
    An entry that exists only on the pull request head does not count.
    A blocking second run still fails Ready for that opener. An unreadable
    second-run ancestry fails Ready for every opener, including one listed
    in one_review_authors. A second run that is stale names both heads; for
    that opener it is not added. A missing file, a missing key, or an empty
    list keeps two reviews required. An entry that exists only on the pull
    request head does not count.

    ``record``, when given, receives ``first_head``, ``first_created_at``,
    and ``second_head`` for the comments this gate selected, and
    ``first_on_head_at`` (``first_review_on_head_at``), the time the local
    CI run must start after. Missing values stay empty strings. The return
    shape is unchanged.
    """
    if record is not None:
        record["first_head"] = ""
        record["first_created_at"] = ""
        record["second_head"] = ""
        record["first_on_head_at"] = ""
    try:
        guard_id, _login = api.resolve_own_user()
    except Exception as exc:
        _reraise_rate_limit(exc)
        if not is_guard_error(exc):
            raise
        return False, ["guard identity unavailable"]
    if not isinstance(guard_id, int):
        return False, ["guard identity unavailable"]
    named = {"classes": True} if classes else {}
    reasons: list[str] = []
    rules_bound = review_rules_bound(api, repo, rules_base_sha or base_sha)
    if rules_bound is None:
        return False, ["review rules unavailable"]
    committed_at = _head_committed_at(api, repo, head)
    if committed_at is None:
        _add(reasons, "review commit time unavailable")
    else:
        covered, unread, stale = _covering_review_heads(
            api,
            repo,
            head,
            comments,
            base_sha=base_sha,
            author_id=author_id,
            guard_user_id=guard_id,
        )
        covered[head] = committed_at
        first_comment, selected = select_review_comment(
            comments,
            author_id=author_id,
            guard_user_id=guard_id,
            committed_at=committed_at,
            head=head,
            markdown_only=markdown_only,
            rules_bound=rules_bound,
            covered_at=covered,
            ancestry_unavailable=unread,
            stale_heads=stale,
            **named,
        )
        reasons.extend(selected)
        if record is not None and first_comment is not None:
            _record_review_comment(record, "first", first_comment)
        if record is not None:
            record["first_on_head_at"] = first_review_on_head_at(
                comments,
                author_id=author_id,
                guard_user_id=guard_id,
                committed_at=committed_at,
                head=head,
                markdown_only=markdown_only,
                rules_bound=rules_bound,
                **named,
            )
        # The completion comment stays the first run. Two reviews are
        # required. One review is enough only when this opener is listed in
        # one_review_authors on the trusted default branch. A missing file,
        # a missing key, or an empty list keeps two reviews required. An
        # entry only on the pull request head does not count. A second run
        # that counts blocking defects still returns Ready to Draft,
        # including for that exception.
        if not selected:
            second_covered, second_stale = _reduced_review_cover(
                api,
                repo,
                head,
                first_comment,
                comments,
                author_id=author_id,
                guard_user_id=guard_id,
                covered=covered,
                stale=stale,
                base_sha=base_sha,
            )
            status, second_comment = _second_run_selection(
                comments,
                author_id=author_id,
                guard_user_id=guard_id,
                committed_at=committed_at,
                head=head,
                markdown_only=markdown_only,
                rules_bound=rules_bound,
                covered_at=second_covered,
                ancestry_unavailable=unread,
                stale_heads=second_stale,
                **named,
            )
            if record is not None and second_comment is not None:
                _record_review_comment(record, "second", second_comment)
            if status == "blocking":
                _add(reasons, BLOCKING_REVIEW_REASON)
            elif status == "absent":
                if not one_review_author:
                    _add(reasons, SECOND_REVIEW_MISSING)
            elif is_stale_review_reason(status):
                # A stale second run is news for a two-review opener. It is
                # not blocking and it does not fail the one-review exception.
                if not one_review_author:
                    _add(reasons, status)
            elif status != "clear":
                # Unreadable ancestry, and any other non-signal reason.
                # This fails Ready for every opener, including one listed
                # in one_review_authors.
                _add(reasons, status)
    reasons.extend(_load_threads(api, repo, number))
    if reasons:
        return False, reasons
    return True, []


PULL_UNAVAILABLE = "pull request unavailable"
NOT_THE_AUTHOR = "review comment author is not the pull request author"
NOT_AFTER_HEAD = "review comment would not be newer than the head commit"
NO_SECOND_SIGNAL = "review second run gives no merge signal"
_CHECK_COMMENT_ID = 2**53 - 1


@dataclass(frozen=True)
class CommentCheck:
    """What the guard would make of one review comment before it is posted.

    ``reasons`` is empty when the guard would count it. ``run`` is ``first``
    or ``second``. ``head`` is the pull request head the check read, empty
    when the pull request could not be read. ``signal`` is ``blocking`` or
    ``clear`` for a counted second run and None otherwise.
    """

    reasons: list[str]
    run: str
    head: str = ""
    signal: str | None = None
    facts: dict[str, Any] = field(default_factory=dict)


def _pull_facts(api: Any, repo: str, number: int) -> tuple[str, str, int] | None:
    """Head SHA, base SHA and author ID of the pull request; None when unreadable."""
    try:
        status, data, _headers = api.request("GET", f"/repos/{repo}/pulls/{number}")
    except Exception as exc:
        _reraise_rate_limit(exc)
        return None
    if status != 200 or not isinstance(data, Mapping):
        return None
    head = data.get("head")
    base = data.get("base")
    user = data.get("user")
    head_sha = head.get("sha") if isinstance(head, Mapping) else None
    base_sha = base.get("sha") if isinstance(base, Mapping) else None
    author = user.get("id") if isinstance(user, Mapping) else None
    if not isinstance(head_sha, str) or _SHA.fullmatch(head_sha) is None:
        return None
    if not isinstance(base_sha, str) or _SHA.fullmatch(base_sha) is None:
        return None
    if not _is_int(author) or author < 1:
        return None
    return head_sha, base_sha, author


def check_comment(
    api: Any,
    *,
    repo: str,
    number: int,
    body: str,
    poster_id: int,
    posted_at: str,
    classes: bool = False,
) -> CommentCheck:
    """Whether the guard would count ``body`` as a review comment.

    ``classes`` is the switch finding_classes of the hub (ADR-2294): on, a
    second run must signal by ``merge_blockers`` and ``blocks_merge`` is
    refused; off (the default) the check is exactly as before.

    The comment is taken as created by ``poster_id`` at ``posted_at`` (ISO
    time, normally now) on pull request ``number``. The check reads what
    the guard reads (the pull request, ``REVIEW.md`` at the base, the head
    commit time, the changed files and, for a declared ancestor, its
    history) and runs the guard's own selection on that one comment:
    ``select_review_comment`` for a first run, ``second_run_status`` for a
    second run. Only a second run with a merge signal counts. It does not
    judge the rest of the pull request: another review run, the local CI
    report and open threads stay the guard's business. A rate limit is
    raised, as in the guard. Any other unreadable fact fails closed with
    the guard's reason.
    """
    run = "second" if _lane_ids_of(body) == set(RUNS[1]) else "first"
    pull = _pull_facts(api, repo, number)
    if pull is None:
        return CommentCheck([PULL_UNAVAILABLE], run)
    head, base_sha, author_id = pull
    reasons: list[str] = []
    if poster_id != author_id:
        _add(reasons, NOT_THE_AUTHOR)
    if mixes_report_and_review(body):
        _add(reasons, "local CI report and review record must be separate comments")
    elif not looks_like_review(body):
        _add(reasons, "review markers missing or duplicated")
    if reasons:
        return CommentCheck(reasons, run, head)
    rules_bound = review_rules_bound(api, repo, base_sha)
    if rules_bound is None:
        return CommentCheck(["review rules unavailable"], run, head)
    committed_at = _head_committed_at(api, repo, head)
    if committed_at is None:
        return CommentCheck(["review commit time unavailable"], run, head)
    posted = _utc(posted_at)
    committed = _utc(committed_at)
    if posted is None or committed is None or posted <= committed:
        return CommentCheck([NOT_AFTER_HEAD], run, head)
    markdown_only = pull_is_markdown_only(api, repo, number)
    comment = {"id": _CHECK_COMMENT_ID, "created_at": posted_at, "user": {"id": poster_id}, "body": body}
    covered, unread, stale = _covering_review_heads(
        api, repo, head, [comment], base_sha=base_sha, author_id=author_id, guard_user_id=0
    )
    covered[head] = committed_at
    facts = {"rules_bound": rules_bound, "markdown_only": markdown_only}
    selection: dict[str, Any] = {
        "author_id": author_id,
        "guard_user_id": 0,
        "committed_at": committed_at,
        "head": head,
        "markdown_only": markdown_only,
        "rules_bound": rules_bound,
        "covered_at": covered,
        "ancestry_unavailable": unread,
        "stale_heads": stale,
        **({"classes": True} if classes else {}),
    }
    if run == "first":
        _selected, reasons = select_review_comment([comment], **selection)
        return CommentCheck(reasons, run, head, facts=facts)
    status = second_run_status([comment], **selection)
    if status in ("blocking", "clear"):
        return CommentCheck([], run, head, signal=status, facts=facts)
    if status != "absent":
        return CommentCheck([status], run, head, facts=facts)
    declared = _declaration_reasons(
        body,
        head=head,
        markdown_only=markdown_only,
        rules_bound=rules_bound,
        covered_heads=covered.keys(),
        classes=classes,
    )
    return CommentCheck(declared or [NO_SECOND_SIGNAL], run, head, facts=facts)
