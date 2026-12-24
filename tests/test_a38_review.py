"""Pure checks for the A38 review-completion declaration."""

from __future__ import annotations

import copy
import json
import os
import subprocess
from pathlib import Path

import pytest

from agent_cli.a38_guard import LOCAL_CI_BEGIN, LOCAL_CI_END, choose_author_report
from agent_cli.allow import second_review_na
from agent_cli.a38_review import (
    BLOCKING_REVIEW_REASON,
    SECOND_REVIEW_MISSING,
    COMPLIANCE_PROMPT,
    REVIEW_BEGIN,
    REVIEW_END,
    ReviewError,
    is_wrong_head_reason,
    parse_review_block,
    render_review_record,
    review_rules_bound,
    second_run_status,
    select_review_comment,
    evaluate_review_gate,
    unresolved_thread_reasons,
    validate_declaration,
    validate_review_record,
    validate_visible,
    wrong_head_reason,
    wrong_review_heads,
)

pytestmark = pytest.mark.no_pg

HEAD = "a" * 40
OTHER = "b" * 40
BASE = "e" * 40
ANCIENT = "f" * 40
LANES = ("conformity-a", "logic-a", "conformity-b", "logic-b")


def _pass_payload(**overrides: object) -> dict:
    payload = {
        "schema": "a38-review/v1",
        "head": HEAD,
        "passes": 2,
        "defects": 0,
        "lanes": [
            {"id": lane, "result": "pass", "status": "complete"} for lane in LANES
        ],
    }
    payload.update(overrides)
    return payload


def _run(suffix: str, *, result: str = "pass", evidence: str | None = None) -> list[dict]:
    lanes = []
    for kind in ("conformity", "logic"):
        lane: dict = {"id": f"{kind}-{suffix}", "result": result}
        if result == "pass":
            lane["status"] = "complete"
        else:
            lane["evidence"] = evidence
        lanes.append(lane)
    return lanes


_RECORD_PROVIDER = "Acme"
_RECORD_MODEL = "Acme model"
_RECORD_NUMBER = "acme-1"
_RECORD_PROMPT = COMPLIANCE_PROMPT


def _visible_model(payload: dict) -> str | None:
    """Model the visible title names. Pass lanes without one use the record default."""
    lanes = payload.get("lanes")
    if not isinstance(lanes, list):
        return None
    models: list[str] = []
    for lane in lanes:
        if not isinstance(lane, dict) or lane.get("result") == "n_a":
            continue
        named = lane.get("model")
        if isinstance(named, str) and named.strip():
            models.append(named.strip())
        else:
            models.append(_RECORD_MODEL)
    if not models or len(set(models)) != 1:
        return None
    return models[0]


def _renderable(payload: dict) -> dict:
    """Facts the human record needs. A v1 payload must not carry them."""
    if payload.get("schema") == "a38-review/v2":
        return payload
    rendered = copy.deepcopy(payload)
    lanes = rendered.get("lanes")
    if not isinstance(lanes, list):
        return rendered
    for lane in lanes:
        if not isinstance(lane, dict) or lane.get("result") != "pass":
            continue
        lane.setdefault("provider", _RECORD_PROVIDER)
        lane.setdefault("model", _RECORD_MODEL)
        lane.setdefault("model_number", _RECORD_NUMBER)
        lane.setdefault("prompt", _RECORD_PROMPT)
    return rendered


def _body(payload: dict, *, passes: int = 2) -> str:
    lanes = payload.get("lanes")
    ids: set[str] = set()
    if isinstance(lanes, list):
        for lane in lanes:
            if isinstance(lane, dict) and isinstance(lane.get("id"), str):
                ids.add(lane["id"])
    if ids == {"conformity-b", "logic-b"}:
        en_title = "Second review"
        de_title = "Zweiter Review"
        defects = payload.get("defects")
        if payload.get("blocks_merge") is True:
            en_lines = ["There are defects that must be fixed."]
            de_lines = ["Es gibt Mängel, die behoben werden müssen."]
        elif isinstance(defects, int) and not isinstance(defects, bool) and defects >= 1:
            en_lines = ["There are defects that do not block the merge."]
            de_lines = ["Es gibt Mängel, die den Merge nicht blockieren."]
        else:
            en_lines = ["No defects."]
            de_lines = ["Keine Mängel."]
    else:
        en_title = "First review"
        de_title = "Erster Review"
        en_lines = [f"Ready after {passes} review passes.", "The change is covered."]
        de_lines = [f"Bereit nach {passes} Review-Durchläufen.", "Die Änderung ist abgedeckt."]
    model = _visible_model(payload)
    if model:
        en_title = f"{en_title} with {model}"
        de_title = f"{de_title} mit {model}"
    return (
        "EN:\n"
        f"{en_title}\n"
        + "".join(f"{line}\n" for line in en_lines)
        + "\n"
        "DE:\n"
        f"{de_title}\n"
        + "".join(f"{line}\n" for line in de_lines)
        + "\n"
        "<details>\n<summary>Details</summary>\n\n"
        + render_review_record(_renderable(payload))
        + f"{REVIEW_BEGIN}\n"
        "```json\n"
        + json.dumps(payload)
        + "\n```\n"
        f"{REVIEW_END}\n"
    )


def _comment(body: str, *, cid: int, user: int, created: str = "2026-09-01T00:00:00Z") -> dict:
    return {
        "id": cid,
        "created_at": created,
        "user": {"id": user, "login": "someone", "type": "User"},
        "body": body,
    }


def _thread(*bodies: str, resolved: bool = False, bot: bool = False) -> dict:
    author = {"login": "review-helper[bot]", "__typename": "Bot"} if bot else {
        "login": "ada",
        "__typename": "User",
    }
    return {
        "isResolved": resolved,
        "comments": {
            "pageInfo": {"hasNextPage": False, "endCursor": None},
            "nodes": [{"body": body, "author": author} for body in bodies],
        },
    }


def test_visible_text_rejects_a_line_between_required_steps() -> None:
    payload = _pass_payload()
    broken = _body(payload).replace(
        "The change is covered.\n\nDE:",
        "The change is covered.\nExtra note.\nDE:",
        1,
    )
    assert validate_visible(broken, 2) == ["review visible text missing"]
    trailing = _body(payload) + "\n<details>\n<summary>Details</summary>\n\nMore.\n</details>\n"
    assert validate_visible(trailing, 2) == []
    record = (
        "<details>\n<summary>Details</summary>\n\n"
        f"Head: `{HEAD}`\n"
        "The amount is checked before it is sent.\n"
        "Set aside: a note judged not relevant because it contradicted the repo convention.\n\n"
    )
    recorded = _body(payload).replace(f"{REVIEW_BEGIN}\n", record + f"{REVIEW_BEGIN}\n", 1)
    assert validate_visible(recorded, 2) == []
    assert parse_review_block(recorded) == payload


def test_second_run_ready_lines_are_visible_text_missing() -> None:
    payload = _pass_payload(lanes=_run("b"))
    passes = payload["passes"]
    body = (
        _body(payload)
        .replace(
            "No defects.",
            f"Ready after {passes} review passes.",
            1,
        )
        .replace(
            "Keine Mängel.",
            f"Bereit nach {passes} Review-Durchläufen.",
            1,
        )
    )
    assert validate_visible(body, passes) == ["review visible text missing"]


def test_second_run_second_review_lines_are_visible() -> None:
    payload = _pass_payload(lanes=_run("b"))
    body = _body(payload)
    assert "Nothing in this review blocks the merge." not in body
    assert "Nichts aus diesem Review blockiert den Merge." not in body
    assert validate_visible(body, payload["passes"]) == []


def test_first_run_second_review_lines_are_visible_text_missing() -> None:
    payload = _pass_payload(lanes=_run("a"))
    passes = payload["passes"]
    body = (
        _body(payload)
        .replace(
            f"Ready after {passes} review passes.",
            f"Second review after {passes} review passes.",
            1,
        )
        .replace(
            f"Bereit nach {passes} Review-Durchläufen.",
            f"Zweiter Review nach {passes} Review-Durchläufen.",
            1,
        )
    )
    assert validate_visible(body, passes) == ["review visible text missing"]


def test_first_run_first_review_title_is_visible() -> None:
    payload = _pass_payload(lanes=_run("a"))
    body = _body(payload)
    assert f"First review with {_RECORD_MODEL}\n" in body
    assert f"Erster Review mit {_RECORD_MODEL}\n" in body
    assert validate_visible(body, payload["passes"]) == []


def test_first_run_second_review_title_is_visible_text_missing() -> None:
    payload = _pass_payload(lanes=_run("a"))
    body = (
        _body(payload)
        .replace(f"First review with {_RECORD_MODEL}\n", f"Second review with {_RECORD_MODEL}\n", 1)
        .replace(f"Erster Review mit {_RECORD_MODEL}\n", f"Zweiter Review mit {_RECORD_MODEL}\n", 1)
    )
    assert validate_visible(body, payload["passes"]) == [
        "review title model missing",
        "review visible text missing",
    ]


def test_title_model_must_match_the_recorded_model() -> None:
    payload = _pass_payload(lanes=_run("a"))
    body = _body(payload).replace("Model: Acme model\n", "Model: Other model\n", 1)
    assert validate_visible(body, payload["passes"]) == ["review visible text missing"]


def test_pass_run_without_the_model_in_the_title_is_visible_text_missing() -> None:
    payload = _pass_payload(lanes=_run("a"))
    body = (
        _body(payload)
        .replace(f"First review with {_RECORD_MODEL}", "First review", 1)
        .replace(f"Erster Review mit {_RECORD_MODEL}", "Erster Review", 1)
    )
    assert validate_visible(body, payload["passes"]) == [
        "review title model missing",
        "review visible text missing",
    ]


def test_first_run_ready_lines_without_title_are_visible_text_missing() -> None:
    payload = _pass_payload(lanes=_run("a"))
    body = (
        _body(payload)
        .replace(f"First review with {_RECORD_MODEL}\n", "", 1)
        .replace(f"Erster Review mit {_RECORD_MODEL}\n", "", 1)
    )
    assert validate_visible(body, payload["passes"]) == [
        "review title model missing",
        "review visible text missing",
    ]


def test_second_run_second_review_title_is_visible() -> None:
    payload = _pass_payload(lanes=_run("b"))
    body = _body(payload)
    assert f"Second review with {_RECORD_MODEL}\n" in body
    assert f"Zweiter Review mit {_RECORD_MODEL}\n" in body
    assert validate_visible(body, payload["passes"]) == []


def test_second_run_first_review_title_is_visible_text_missing() -> None:
    payload = _pass_payload(lanes=_run("b"))
    body = (
        _body(payload)
        .replace(f"Second review with {_RECORD_MODEL}\n", f"First review with {_RECORD_MODEL}\n", 1)
        .replace(f"Zweiter Review mit {_RECORD_MODEL}\n", f"Erster Review mit {_RECORD_MODEL}\n", 1)
    )
    assert validate_visible(body, payload["passes"]) == [
        "review title model missing",
        "review visible text missing",
    ]


def test_second_run_second_review_lines_without_title_are_visible_text_missing() -> None:
    payload = _pass_payload(lanes=_run("b"))
    body = (
        _body(payload)
        .replace(f"Second review with {_RECORD_MODEL}\n", "", 1)
        .replace(f"Zweiter Review mit {_RECORD_MODEL}\n", "", 1)
    )
    assert validate_visible(body, payload["passes"]) == [
        "review title model missing",
        "review visible text missing",
    ]


def test_second_run_ready_lines_as_summary_are_visible_text_missing() -> None:
    payload = _pass_payload(lanes=_run("b"))
    passes = payload["passes"]
    body = (
        _body(payload, passes=passes)
        .replace(
            "No defects.\n",
            f"No defects.\nReady after {passes} review passes.\n",
            1,
        )
        .replace(
            "Keine Mängel.\n",
            f"Keine Mängel.\nBereit nach {passes} Review-Durchläufen.\n",
            1,
        )
    )
    assert "No defects." in body
    assert "Keine Mängel." in body
    assert validate_visible(body, passes) == ["review visible text missing"]


def _v2_lane(lane_id: str) -> dict:
    return {
        "id": lane_id,
        "result": "pass",
        "status": "complete",
        "provider": _RECORD_PROVIDER,
        "model": _RECORD_MODEL,
        "model_number": _RECORD_NUMBER,
        "prompt": _RECORD_PROMPT,
    }


def _v2_second(*, blocks_merge: bool, defects: int) -> dict:
    return {
        "schema": "a38-review/v2",
        "head": HEAD,
        "passes": 1,
        "defects": defects,
        "set_aside": "none",
        "blocks_merge": blocks_merge,
        "lanes": [_v2_lane("conformity-b"), _v2_lane("logic-b")],
    }


def test_second_run_non_blocking_defects_are_visible() -> None:
    payload = _v2_second(blocks_merge=False, defects=2)
    body = _body(payload, passes=1)
    assert "There are defects that do not block the merge." in body
    assert "Es gibt Mängel, die den Merge nicht blockieren." in body
    assert "They do not block the merge." not in body
    assert validate_visible(body, payload["passes"]) == []
    assert validate_declaration(payload, head=HEAD, markdown_only=False) == []
    assert validate_review_record(body, payload) == []


def test_second_run_blocking_defects_are_visible() -> None:
    payload = _v2_second(blocks_merge=True, defects=1)
    body = _body(payload, passes=1)
    assert "There are defects that must be fixed." in body
    assert "Es gibt Mängel, die behoben werden müssen." in body
    assert validate_visible(body, payload["passes"]) == []
    assert validate_declaration(payload, head=HEAD, markdown_only=False) == []


def test_second_run_blocking_flag_without_a_count_is_rejected() -> None:
    payload = _v2_second(blocks_merge=True, defects=0)
    assert "review blocking defects must be counted" in validate_declaration(
        payload, head=HEAD, markdown_only=False
    )
    assert validate_visible(_body(payload, passes=1), payload["passes"]) == [
        "review visible text missing"
    ]


def test_second_run_v2_without_blocks_merge_is_rejected() -> None:
    payload = _v2_second(blocks_merge=False, defects=0)
    del payload["blocks_merge"]
    assert "review blocks_merge missing" in validate_declaration(
        payload, head=HEAD, markdown_only=False
    )
    assert validate_visible(_body(payload, passes=1), payload["passes"]) == [
        "review visible text missing"
    ]


def test_second_run_string_flag_is_not_a_boolean() -> None:
    payload = _v2_second(blocks_merge=True, defects=2)
    payload["blocks_merge"] = "true"
    reasons = validate_declaration(payload, head=HEAD, markdown_only=False)
    assert "review blocks_merge must be a boolean" in reasons
    assert validate_visible(_body(payload, passes=1), payload["passes"]) == [
        "review visible text missing"
    ]


def test_first_run_rejects_blocks_merge() -> None:
    payload = _v2_second(blocks_merge=True, defects=1)
    payload["lanes"] = [_v2_lane("conformity-a"), _v2_lane("logic-a")]
    reasons = validate_declaration(payload, head=HEAD, markdown_only=False)
    assert "review blocks_merge is only for the second run" in reasons
    assert "review defects must be 0" in reasons


def test_second_run_old_defect_pair_is_visible_text_missing() -> None:
    payload = _pass_payload(lanes=_run("b"))
    body = (
        _body(payload)
        .replace("No defects.\n", "There are defects.\nThey do not block the merge.\n", 1)
        .replace("Keine Mängel.\n", "Es gibt Mängel.\nSie blockieren den Merge nicht.\n", 1)
    )
    assert validate_visible(body, payload["passes"]) == ["review visible text missing"]


def test_second_run_old_combined_sentence_is_visible_text_missing() -> None:
    payload = _pass_payload(lanes=_run("b"))
    body = (
        _body(payload)
        .replace("No defects.", "No defects, and nothing in this review blocks the merge.", 1)
        .replace(
            "Keine Mängel.",
            "Keine Mängel, und nichts aus diesem Review blockiert den Merge.",
            1,
        )
    )
    assert validate_visible(body, payload["passes"]) == ["review visible text missing"]


def test_second_run_mixed_pair_is_visible_text_missing() -> None:
    payload = _pass_payload(lanes=_run("b"))
    body = _body(payload).replace(
        "No defects.",
        "There are defects that do not block the merge.",
        1,
    )
    assert validate_visible(body, payload["passes"]) == ["review visible text missing"]


def test_second_run_no_defect_merge_sentence_is_visible_text_missing() -> None:
    payload = _pass_payload(lanes=_run("b"))
    between = (
        _body(payload)
        .replace("No defects.\n", "No defects.\nNothing in this review blocks the merge.\n", 1)
        .replace(
            "Keine Mängel.\n",
            "Keine Mängel.\nNichts aus diesem Review blockiert den Merge.\n",
            1,
        )
    )
    assert validate_visible(between, payload["passes"]) == ["review visible text missing"]
    trailing = _body(payload).replace(
        "Keine Mängel.\n",
        "Keine Mängel.\nNothing in this review blocks the merge.\n",
        1,
    )
    assert validate_visible(trailing, payload["passes"]) == ["review visible text missing"]


def test_second_run_pass_count_line_is_visible_text_missing() -> None:
    payload = _pass_payload(lanes=_run("b"))
    passes = payload["passes"]
    body = _body(payload).replace(
        "Keine Mängel.\n",
        f"Keine Mängel.\nSecond review after {passes} review passes.\n",
        1,
    )
    assert validate_visible(body, passes) == ["review visible text missing"]


def test_second_run_ready_lines_with_second_review_title_are_visible_text_missing() -> None:
    payload = _pass_payload(lanes=_run("b"))
    passes = payload["passes"]
    body = (
        _body(payload)
        .replace(
            "No defects.",
            f"Ready after {passes} review passes.",
            1,
        )
        .replace(
            "Keine Mängel.",
            f"Bereit nach {passes} Review-Durchläufen.",
            1,
        )
    )
    assert f"Second review with {_RECORD_MODEL}\n" in body
    assert f"Zweiter Review mit {_RECORD_MODEL}\n" in body
    assert validate_visible(body, passes) == ["review visible text missing"]


def test_both_runs_first_review_title_passes_visible() -> None:
    payload = _pass_payload()
    body = _body(payload)
    assert f"First review with {_RECORD_MODEL}\n" in body
    assert f"Erster Review mit {_RECORD_MODEL}\n" in body
    assert f"Ready after {payload['passes']} review passes." in body
    assert validate_visible(body, payload["passes"]) == []
    assert "review runs must be separate comments" in validate_declaration(
        payload, head=HEAD, markdown_only=False
    )


def test_comment_page_without_false_has_next_page_fails_closed() -> None:
    from agent_cli.a38_review import _load_threads

    class Api:
        def request(self, method, path, body=None, retry=None):
            return 200, {
                "data": {
                    "repository": {
                        "pullRequest": {
                            "reviewThreads": {
                                "pageInfo": {"hasNextPage": False, "endCursor": None},
                                "nodes": [{
                                    "isResolved": True,
                                    "comments": {
                                        "nodes": [],
                                        "pageInfo": {"hasNextPage": None},
                                    },
                                }],
                            }
                        }
                    }
                }
            }, {}

    assert _load_threads(Api(), "acme/repo", 1) == ["review thread query failed"]


def test_valid_pass_declaration() -> None:
    payload = _pass_payload(lanes=_run("a"))
    assert validate_declaration(payload, head=HEAD, markdown_only=False) == []
    assert validate_visible(_body(payload), 2) == []
    assert parse_review_block(_body(payload))["head"] == HEAD
    both = _pass_payload()
    both_reasons = validate_declaration(both, head=HEAD, markdown_only=False)
    assert "review runs must be separate comments" in both_reasons
    assert "review lanes must include one full run" not in both_reasons


def test_duplicate_key_rejected() -> None:
    raw = _body(_pass_payload()).replace(
        '"defects": 0',
        '"defects": 0, "defects": 0',
        1,
    )
    with pytest.raises(Exception, match="duplicate key"):
        parse_review_block(raw)
    nan_body = _body(_pass_payload()).replace('"passes": 2', '"passes": NaN', 1)
    with pytest.raises(Exception, match="non-finite"):
        parse_review_block(nan_body)
    duplicated = _body(_pass_payload()).replace(REVIEW_BEGIN, REVIEW_BEGIN + REVIEW_BEGIN, 1)
    with pytest.raises(Exception, match="review markers missing or duplicated"):
        parse_review_block(duplicated)
    two_fences = _body(_pass_payload()).replace(
        "```json\n",
        "```json\n{}\n```\n```json\n",
        1,
    )
    with pytest.raises(Exception, match="review block must contain one json fence"):
        parse_review_block(two_fences)
    payload = _pass_payload()
    payload["extra"] = 1
    assert "review declaration has unknown keys" in validate_declaration(
        payload, head=HEAD, markdown_only=False
    )


def test_wrong_head_and_defects() -> None:
    wrong = _pass_payload(head=OTHER, lanes=_run("a"))
    assert (
        "review head does not match the pull request "
        f"(review head {OTHER[:12]}, current head {HEAD[:12]})"
    ) in validate_declaration(wrong, head=HEAD, markdown_only=False)
    defects = _pass_payload(defects=1, lanes=_run("a"))
    assert "review defects must be 0" in validate_declaration(
        defects, head=HEAD, markdown_only=False
    )


def test_wrong_head_reason_helpers() -> None:
    declared = OTHER
    head = HEAD
    full = wrong_head_reason(declared, head)
    assert full == (
        "review head does not match the pull request "
        f"(review head {declared[:12]}, current head {head[:12]})"
    )
    assert is_wrong_head_reason(full)
    assert is_wrong_head_reason("review head does not match the pull request")
    assert wrong_review_heads(full) == (declared[:12], head[:12])
    assert wrong_review_heads("review head does not match the pull request") is None
    stale = f"review head {OTHER[:12]} is not the current head {HEAD[:12]}"
    assert not is_wrong_head_reason(stale)
    assert wrong_review_heads(stale) is None
    assert not is_wrong_head_reason(None)
    assert not is_wrong_head_reason(1)
    assert wrong_review_heads(None) is None


def test_one_full_run_is_enough() -> None:
    for suffix in ("a", "b"):
        payload = _pass_payload()
        payload["lanes"] = _run(suffix)
        assert validate_declaration(payload, head=HEAD, markdown_only=False) == []
    both = _pass_payload()
    reasons = validate_declaration(both, head=HEAD, markdown_only=False)
    assert "review runs must be separate comments" in reasons
    assert "review lanes must include one full run" not in reasons


def test_half_run_is_rejected() -> None:
    payload = _pass_payload()
    payload["lanes"] = [{"id": "conformity-a", "result": "pass", "status": "complete"}]
    reasons = validate_declaration(payload, head=HEAD, markdown_only=False)
    assert "review run is incomplete" in reasons
    assert "review lanes must include one full run" in reasons
    payload["lanes"] = _run("a") + [
        {"id": "conformity-b", "result": "pass", "status": "complete"}
    ]
    reasons = validate_declaration(payload, head=HEAD, markdown_only=False)
    assert reasons == ["review run is incomplete"]
    payload["lanes"] = [{"id": "conformity-c", "result": "pass", "status": "complete"}]
    reasons = validate_declaration(payload, head=HEAD, markdown_only=False)
    assert "review lane id is invalid" in reasons


def test_one_run_na_is_enough_when_markdown_only() -> None:
    evidence = f"markdown-only rebase, previously approved at {OTHER}"
    payload = _pass_payload()
    payload["lanes"] = _run("a", result="n_a", evidence=evidence)
    assert validate_declaration(payload, head=HEAD, markdown_only=True) == []
    assert "review n_a requires a markdown-only change set" in validate_declaration(
        payload, head=HEAD, markdown_only=False
    )


def test_mixed_lanes_rejected() -> None:
    payload = _pass_payload()
    payload["lanes"][0] = {
        "id": "conformity-a",
        "result": "n_a",
        "evidence": f"markdown-only rebase, previously approved at {OTHER}",
    }
    reasons = validate_declaration(payload, head=HEAD, markdown_only=True)
    assert "review lanes mix pass and n_a" in reasons


def test_na_only_when_markdown_only_and_sha_differs() -> None:
    evidence = f"markdown-only rebase, previously approved at {OTHER}"
    payload = _pass_payload()
    payload["lanes"] = [
        {"id": lane, "result": "n_a", "evidence": evidence} for lane in LANES
    ]
    both_na = validate_declaration(payload, head=HEAD, markdown_only=True)
    assert "review runs must be separate comments" in both_na
    payload["lanes"] = _run("a", result="n_a", evidence=evidence)
    assert validate_declaration(payload, head=HEAD, markdown_only=True) == []
    assert "review n_a requires a markdown-only change set" in validate_declaration(
        payload, head=HEAD, markdown_only=False
    )
    same = f"markdown-only rebase, previously approved at {HEAD}"
    payload["lanes"] = _run("a", result="n_a", evidence=same)
    assert "review n_a SHA equals the current head" in validate_declaration(
        payload, head=HEAD, markdown_only=True
    )


def _select(comments: list[dict], **overrides: object) -> tuple:
    kwargs = {
        "author_id": 10,
        "guard_user_id": 99,
        "committed_at": "2026-08-01T00:00:00Z",
        "head": HEAD,
        "markdown_only": False,
    }
    kwargs.update(overrides)
    return select_review_comment(comments, **kwargs)


def test_later_comments_do_not_invalidate_a_declaration() -> None:
    declaration = _comment(_body(_pass_payload(lanes=_run("a"))), cid=1, user=10)
    guard = _comment("guard note", cid=2, user=99, created="2026-09-02T00:00:00Z")
    chosen, reasons = _select([declaration, guard])
    assert reasons == []
    assert chosen is declaration
    later = _comment("please look again", cid=3, user=11, created="2026-09-03T00:00:00Z")
    chosen, reasons = _select([declaration, guard, later])
    assert reasons == []
    assert chosen is declaration


def test_malformed_later_block_falls_back_to_older_valid() -> None:
    good = _comment(_body(_pass_payload(lanes=_run("a"))), cid=1, user=10)
    bad = _comment(
        "<!-- A38-REVIEW:v1 --> not json <!-- /A38-REVIEW:v1 -->",
        cid=2,
        user=10,
        created="2026-09-02T00:00:00Z",
    )
    chosen, reasons = _select([good, bad])
    assert reasons == []
    assert chosen is good
    chosen, reasons = _select([bad])
    assert chosen is None
    assert any("json fence" in reason for reason in reasons)


def test_declaration_must_be_after_the_head_commit() -> None:
    early = _comment(
        _body(_pass_payload(lanes=_run("a"))), cid=1, user=10, created="2026-09-01T00:00:00Z"
    )
    chosen, reasons = _select([early], committed_at="2026-09-02T00:00:00Z")
    assert chosen is None
    assert reasons == ["review completion comment missing"]
    same_instant = _comment(
        _body(_pass_payload(lanes=_run("a"))), cid=2, user=10, created="2026-09-02T00:00:00Z"
    )
    chosen, reasons = _select([same_instant], committed_at="2026-09-02T00:00:00Z")
    assert chosen is None
    edited = _comment(
        _body(_pass_payload(lanes=_run("a"))), cid=3, user=10, created="2026-09-01T00:00:00Z"
    )
    edited["updated_at"] = "2026-09-03T00:00:00Z"
    chosen, reasons = _select([edited], committed_at="2026-09-02T00:00:00Z")
    assert chosen is None
    assert reasons == ["review completion comment missing"]
    posted = _comment(
        _body(_pass_payload(lanes=_run("a"))), cid=4, user=10, created="2026-09-03T00:00:00Z"
    )
    chosen, reasons = _select([edited, posted], committed_at="2026-09-02T00:00:00Z")
    assert reasons == []
    assert chosen is posted


def test_unreadable_other_comment_keeps_an_older_declaration() -> None:
    good = _comment(_body(_pass_payload(lanes=_run("a"))), cid=1, user=10)
    deleted = {
        "id": 5,
        "created_at": "2026-09-05T00:00:00Z",
        "user": None,
        "body": "account gone",
    }
    broken = {
        "id": "not-an-int",
        "created_at": None,
        "user": {"id": 12, "login": "other", "type": "User"},
        "body": "<!-- A38-REVIEW:v1 -->",
    }
    chosen, reasons = _select([good, deleted, broken, "not-a-comment"])
    assert reasons == []
    assert chosen is good
    only, reasons = _select([deleted, broken])
    assert only is None
    assert reasons == ["review completion comment missing"]


def test_another_author_cannot_satisfy_the_gate() -> None:
    foreign = _comment(
        _body(_pass_payload(lanes=_run("a"))), cid=4, user=11, created="2026-09-04T00:00:00Z"
    )
    chosen, reasons = _select([foreign])
    assert chosen is None
    assert reasons == ["review completion comment missing"]
    own = _comment(_body(_pass_payload(lanes=_run("a"))), cid=1, user=10)
    chosen, reasons = _select([own, foreign])
    assert reasons == []
    assert chosen is own


def test_review_record_requires_prompt_model_and_set_aside() -> None:
    payload = _pass_payload()
    assert validate_review_record(_body(payload), payload) == []
    bare_fence = _body(payload).replace("```text\n", "```\n", 1)
    assert validate_review_record(bare_fence, payload) == []
    placeholder_prompt = _body(payload).replace(_RECORD_PROMPT, "not recorded")
    assert "review prompt missing" in validate_review_record(placeholder_prompt, payload)
    placeholder = _body(payload).replace(
        f"Provider: {_RECORD_PROVIDER}\n", "Provider: not recorded\n", 1
    )
    assert validate_review_record(placeholder, payload) == ["review provider missing"]
    wrong_runs = _body(payload).replace(
        "Runs: `conformity-a` with `logic-a`, and `conformity-b` with `logic-b`.",
        "Runs: `conformity-a` with `logic-a`. Two reviews are required.",
        1,
    )
    assert "review runs line does not match" in validate_review_record(wrong_runs, payload)
    bare = (
        "EN:\nFirst review\nReady after 2 review passes.\nThe change is covered.\n\n"
        "DE:\nErster Review\nBereit nach 2 Review-Durchläufen.\nDie Änderung ist abgedeckt.\n\n"
        f"{REVIEW_BEGIN}\n```json\n{json.dumps(payload)}\n```\n{REVIEW_END}\n"
    )
    assert validate_review_record(bare, payload) == ["review record missing"]
    assert validate_visible(bare, 2) == [
        "review title model missing",
        "review visible text missing",
    ]
    without_prompt_label = "\n".join(
        line for line in _body(payload).splitlines() if not line.startswith("Prompt:")
    ) + "\n"
    assert "review prompt missing" in validate_review_record(without_prompt_label, payload)
    inline_only = _body(payload).replace(
        "```text\n" + _RECORD_PROMPT + "\n```\n",
        "Prompt: " + _RECORD_PROMPT + "\n",
    )
    assert "review prompt missing" in validate_review_record(inline_only, payload)
    underscored = _body(payload).replace("Lane `", "_Lane `")
    assert validate_review_record(underscored, payload) == []
    emphasized = _body(payload).replace("Lane `", "__Lane `")
    assert validate_review_record(emphasized, payload) == []
    for denied_head in (
        f"Head: isn't `{HEAD}`",
        f"Head: cannot be `{HEAD}`",
        f"Head: `{HEAD}` is not this commit.",
    ):
        denied = _body(payload).replace(f"Head: `{HEAD}`", denied_head, 1)
        assert "review head line does not match" in validate_review_record(denied, payload)
    other_clause = _body(payload).replace(
        f"Head: `{HEAD}`",
        f"Head: `{HEAD}`, not a different repository.",
        1,
    )
    assert validate_review_record(other_clause, payload) == []


def test_one_run_record_and_na_lane_shape() -> None:
    payload = _pass_payload()
    payload["lanes"] = _run("a")
    payload["passes"] = 1
    body = _body(payload, passes=1)
    assert validate_review_record(body, payload) == []
    assert "Two reviews are required." in body
    evidence = f"markdown-only rebase, previously approved at {OTHER}"
    na = _pass_payload()
    na["lanes"] = _run("a", result="n_a", evidence=evidence)
    na_body = _body(na)
    assert validate_review_record(na_body, na) == []
    assert "First review with" not in na_body
    assert validate_visible(na_body, na["passes"]) == []
    named = na_body.replace(
        "Lane `conformity-a`:\nResult: n_a\n",
        "Lane `conformity-a`:\nProvider: Acme\nResult: n_a\n",
        1,
    )
    assert "review n_a lane must not name a model" in validate_review_record(named, na)
    explained = na_body.replace(
        "Lane `conformity-a`:\nResult: n_a\n",
        "Lane `conformity-a`:\nResult: n_a\nMarkdown-only rebase, previously approved.\n",
        1,
    )
    assert validate_review_record(explained, na) == []


def test_set_aside_rejects_placeholder_and_accepts_none() -> None:
    payload = _pass_payload(passes=1)
    payload["lanes"] = _run("a")
    body = _body(payload, passes=1)
    assert validate_review_record(body, payload) == []
    dropped = body.replace("Set aside: none.", "Set aside: not recorded")
    assert validate_review_record(dropped, payload) == ["review set aside missing"]
    filed = body.replace(
        "Set aside: none.",
        "Set aside: none were filed and then dropped. The note did not cover this diff.",
    )
    assert validate_review_record(filed, payload) == []
    bullets = body.replace(
        "Set aside: none.",
        "Set aside:\n- A style note, not counted because it does not cover this diff.",
    )
    assert validate_review_record(bullets, payload) == []


def test_review_record_ignores_field_order_and_extra_lines() -> None:
    payload = _pass_payload(passes=1)
    payload["lanes"] = _run("a")
    body = _body(payload, passes=1)
    reordered = body.replace(
        f"Provider: {_RECORD_PROVIDER}\nModel: {_RECORD_MODEL}\n"
        f"Model number: {_RECORD_NUMBER}\nResult: pass\nPrompt:",
        f"Prompt:\nResult: pass, complete.\nModel number: {_RECORD_NUMBER}\n"
        f"Model: {_RECORD_MODEL}\nProvider: {_RECORD_PROVIDER}",
    )
    worded = reordered.replace(
        "Runs: `conformity-a` with `logic-a`. Two reviews are required.",
        "Runs: logic-a with conformity-a (the other run is omitted).",
    )
    extra = worded.replace(
        "Set aside: none.\n",
        "Set aside: none.\n</details>\nNothing else was dropped.\n",
    )
    assert validate_review_record(extra, payload) == []
    contradicted = body.replace(
        f"Provider: {_RECORD_PROVIDER}\n",
        f"Provider: {_RECORD_PROVIDER}\nProvider: Someone else\n",
        1,
    )
    assert validate_review_record(contradicted, payload) == ["review provider missing"]


def test_na_result_wording_does_not_reject_an_explanation() -> None:
    evidence = f"markdown-only rebase, previously approved at {OTHER}"
    payload = _pass_payload()
    payload["lanes"] = _run("a", result="n_a", evidence=evidence)
    body = _body(payload)
    assert validate_review_record(body, payload) == []
    accepted = (
        "Result: n_a. It did not fail.",
        "Result: n_a. A pass was not required.",
        "Result: n_a. A pass wasn't required.",
        "Result: n_a. It didn't fail.",
        "Result: n_a. It doesn't fail.",
        "Result: n_a. It can't fail.",
        "Result: n_a. Ein Pass war nicht nötig.",
    )
    for line in accepted:
        worded = body.replace("Result: n_a\n", f"{line}\n")
        assert validate_review_record(worded, payload) == []
    rejected = (
        "Result: not n_a",
        "Result: this is not n_a",
        "Result: n_a but it passed",
        "Result: n_a was not recorded.",
        "Result: n_a wasn't recorded.",
        "Result: this isn't n_a.",
        "Result: this doesn't n_a.",
        "Result: don't n_a.",
        "Result: this can't n_a.",
        "Result: never n_a.",
        "Result: nicht n_a",
        "Result: kein n_a",
        "Result: keine n_a",
    )
    for line in rejected:
        worded = body.replace("Result: n_a\n", f"{line}\n")
        assert validate_review_record(worded, payload) == ["review result missing"]


def test_pass_result_wording_does_not_reject_an_explanation() -> None:
    payload = _pass_payload(passes=1)
    payload["lanes"] = _run("a")
    body = _body(payload, passes=1)
    assert validate_review_record(body, payload) == []
    accepted = (
        "Result: pass, no findings left.",
        "Result: pass. The lane finished.",
        "Result: pass. It did not fail.",
        "Result: passed, no findings left.",
        "Result: **pass**, no findings left.",
        "Result: pass. n_a was not required.",
        "Result: pass. It didn't fail.",
        "Result: pass. It didn\u2019t fail.",
        "Result: pass. It doesn't fail.",
        "Result: pass. It can't fail.",
        "Result: pass. It won't fail.",
        "Result: pass. It cannot fail.",
        "Result: pass. It couldn't fail.",
        "Result: pass. It can never fail.",
        "Result: pass. I want the change.",
        "Result: pass, not fail",
        "Result: pass, nicht fail",
    )
    for line in accepted:
        worded = body.replace("Result: pass\n", f"{line}\n")
        assert validate_review_record(worded, payload) == []
    rejected = (
        "Result: not pass",
        "Result: not a pass",
        "Result: no",
        "Result: no pass",
        "Result: fail",
        "Result: n_a",
        "Result: this is not a pass",
        "Result: pass but fail",
        "Result: no, it passed",
        "Result: pass, n_a",
        "Result: pass n_a",
        "Result: pass was not achieved.",
        "Result: pass wasn't achieved.",
        "Result: this isn't a pass.",
        "Result: this doesn't pass.",
        "Result: pass. This doesn't pass.",
        "Result: don't pass.",
        "Result: this doesn\u2019t pass.",
        "Result: this can't pass.",
        "Result: pass. This can't pass.",
        "Result: this won't pass.",
        "Result: this cannot pass.",
        "Result: this couldn't pass.",
        "Result: never pass.",
        "Result: this can\u2019t pass.",
        "Result: nicht pass",
        "Result: kein pass",
        "Result: keine pass",
        "Result: nicht ein pass",
        "Result: das Pass ist nicht.",
    )
    for line in rejected:
        worded = body.replace("Result: pass\n", f"{line}\n")
        assert validate_review_record(worded, payload) == ["review result missing"]


def test_runs_and_final_result_follow_the_clause_rule() -> None:
    payload = _pass_payload(passes=1)
    payload["lanes"] = _run("a")
    body = _body(payload, passes=1)
    rendered_runs = (
        "Runs: `conformity-a` with `logic-a`. Two reviews are required."
    )
    accepted_runs = (
        "Runs: `conformity-a` with `logic-a`, not a different repository. "
        "Two reviews are required.",
        "Runs: `conformity-a` with `logic-a`. The second run may be omitted.",
    )
    for line in accepted_runs:
        worded = body.replace(rendered_runs, line)
        assert validate_review_record(worded, payload) == []
    rejected_runs = (
        "Runs: not conformity-a with logic-a. The second run may be omitted.",
        "Runs: not conformity-a with logic-a, conformity-a with logic-a",
    )
    for line in rejected_runs:
        worded = body.replace(rendered_runs, line)
        assert validate_review_record(worded, payload) == [
            "review runs line does not match"
        ]
    rendered_final = "Final result: `passes` 1, `defects` 0."
    accepted_final = (
        "Final result: `passes` 1, `defects` 0. It is not passes 2.",
        "Final result: `passes` 1, `defects` 0, not defects 1.",
        "Final result: `defects` 0, `passes` 1.",
        "Final result: defects 0, passes 1.",
        "Final result: defects 0 passes 1.",
        "Final result: 0 defects, 1 passes.",
        "Final result: defects 0, passes 1. It is not passes 2.",
    )
    for line in accepted_final:
        worded = body.replace(rendered_final, line)
        assert validate_review_record(worded, payload) == []
    rejected_final = (
        "Final result: not passes 1, defects 0",
        "Final result: passes 1, not defects 0",
        "Final result: passes 1, not passes 1, defects 0",
        "Final result: defects 0, not passes 1",
        "Final result: not defects 0, passes 1",
        "Final result: defects 1, passes 1",
        "Final result: defects 0, passes 2",
    )
    for line in rejected_final:
        worded = body.replace(rendered_final, line)
        assert validate_review_record(worded, payload) == [
            "review final result does not match"
        ]


def test_unreadable_commit_time_fails_closed() -> None:
    declaration = _comment(_body(_pass_payload(lanes=_run("a"))), cid=1, user=10)
    chosen, reasons = _select([declaration], committed_at="yesterday")
    assert chosen is None
    assert reasons == ["review commit time unavailable"]


def test_threads() -> None:
    assert unresolved_thread_reasons([]) == []
    assert unresolved_thread_reasons([_thread("nit", bot=True)]) == [
        "unresolved review threads"
    ]
    assert unresolved_thread_reasons([_thread("nit", bot=True, resolved=True)]) == []
    kept = _thread("User-Entscheid: leave the name.")
    assert unresolved_thread_reasons([kept]) == []
    revoked = _thread(
        "User-Entscheid: leave the name.\nUser-Entscheid aufgehoben: reopen."
    )
    assert unresolved_thread_reasons([revoked]) == ["unresolved review threads"]


def test_v2_original_holds_the_lane_record() -> None:
    prompt = COMPLIANCE_PROMPT + " Confirm the added file is valid JSON and is not imported."
    lane = {
        "id": "conformity-a",
        "result": "pass",
        "status": "complete",
        "provider": "Vendor A",
        "model": "Model A",
        "model_number": "model-a-4.7",
        "prompt": prompt,
    }
    payload = {
        "schema": "a38-review/v2",
        "head": HEAD,
        "passes": 1,
        "defects": 0,
        "set_aside": "none",
        "lanes": [lane, dict(lane, id="logic-a")],
    }
    body = _body(payload, passes=1)
    assert validate_declaration(payload, head=HEAD, markdown_only=False) == []
    assert validate_review_record(body, payload) == []
    drifted = dict(payload)
    drifted["lanes"] = [
        dict(lane, prompt="A different prompt that is still long enough."),
        dict(lane, id="logic-a"),
    ]
    assert "review record does not match the original" in validate_review_record(body, drifted)
    inline_only = body.replace(
        "```text\n" + prompt + "\n```\n",
        "Prompt: " + prompt + "\n",
    )
    inline_reasons = validate_review_record(inline_only, payload)
    assert "review prompt missing" in inline_reasons
    assert "review record does not match the original" in inline_reasons
    short = dict(payload)
    short["lanes"] = [{"id": "conformity-a", "result": "pass", "status": "complete"}]
    assert "review pass lane is malformed" in validate_declaration(
        short, head=HEAD, markdown_only=False
    )


def test_render_skips_the_reminder_when_rules_are_not_bound() -> None:
    lane = {
        "id": "conformity-a",
        "result": "pass",
        "status": "complete",
        "provider": "Vendor A",
        "model": "Model A",
        "model_number": "model-a-4.7",
        "prompt": "Confirm the added file is valid JSON and is not imported.",
    }
    payload = {
        "schema": "a38-review/v2",
        "head": HEAD,
        "passes": 1,
        "defects": 0,
        "set_aside": "none",
        "lanes": [lane, dict(lane, id="logic-a")],
    }
    rendered = render_review_record(payload, rules_bound=False)
    assert lane["prompt"] in rendered
    assert COMPLIANCE_PROMPT not in rendered
    with pytest.raises(
        ReviewError,
        match="review prompt must check CONTRIBUTING.md and REVIEW.md read-only",
    ):
        render_review_record(payload)


def test_render_rejects_a_prompt_that_skips_the_repo_rules() -> None:
    lane = {
        "id": "conformity-a",
        "result": "pass",
        "status": "complete",
        "provider": "Vendor A",
        "model": "Model A",
        "model_number": "model-a-4.7",
        "prompt": "Confirm the added file is valid JSON and is not imported.",
    }
    payload = {
        "schema": "a38-review/v2",
        "head": HEAD,
        "passes": 1,
        "defects": 0,
        "set_aside": "none",
        "lanes": [lane, dict(lane, id="logic-a")],
    }
    with pytest.raises(
        ReviewError,
        match="review prompt must check CONTRIBUTING.md and REVIEW.md read-only",
    ):
        render_review_record(payload)


def test_short_machine_prompt_is_missing_not_malformed() -> None:
    lane = {
        "id": "conformity-a",
        "result": "pass",
        "status": "complete",
        "provider": "Vendor A",
        "model": "Model A",
        "model_number": "model-a-4.7",
        "prompt": "too short",
    }
    payload = {
        "schema": "a38-review/v2",
        "head": HEAD,
        "passes": 1,
        "defects": 0,
        "set_aside": "none",
        "lanes": [lane, dict(lane, id="logic-a", prompt="not recorded")],
    }
    reasons = validate_declaration(payload, head=HEAD, markdown_only=False)
    assert "review prompt missing" in reasons
    assert "review pass lane is malformed" not in reasons
    assert "review prompt must check CONTRIBUTING.md and REVIEW.md read-only" not in reasons
    unbound = validate_declaration(
        payload, head=HEAD, markdown_only=False, rules_bound=False
    )
    assert "review prompt missing" in unbound
    assert "review prompt must check CONTRIBUTING.md and REVIEW.md read-only" not in unbound


def test_short_human_prompt_stays_missing() -> None:
    payload = _pass_payload()
    body = _body(payload).replace(COMPLIANCE_PROMPT, "too short")
    reasons = validate_review_record(body, payload)
    assert "review prompt missing" in reasons
    assert "review prompt must check CONTRIBUTING.md and REVIEW.md read-only" not in reasons


def test_shaped_human_prompt_without_the_sentence_names_the_reason() -> None:
    payload = _pass_payload()
    body = _body(payload).replace(
        COMPLIANCE_PROMPT,
        "Confirm the added file is valid JSON and is not imported.",
    )
    reasons = validate_review_record(body, payload)
    assert "review prompt must check CONTRIBUTING.md and REVIEW.md read-only" in reasons


def test_pass_prompt_must_check_the_repo_rules() -> None:
    lane = {
        "id": "conformity-a",
        "result": "pass",
        "status": "complete",
        "provider": "Vendor A",
        "model": "Model A",
        "model_number": "model-a-4.7",
        "prompt": "Confirm the added file is valid JSON and is not imported.",
    }
    payload = {
        "schema": "a38-review/v2",
        "head": HEAD,
        "passes": 1,
        "defects": 0,
        "set_aside": "none",
        "lanes": [lane, dict(lane, id="logic-a")],
    }
    reasons = validate_declaration(payload, head=HEAD, markdown_only=False)
    assert "review prompt must check CONTRIBUTING.md and REVIEW.md read-only" in reasons


def _shaped_prompt_payload() -> dict:
    lane = {
        "id": "conformity-a",
        "result": "pass",
        "status": "complete",
        "provider": "Vendor A",
        "model": "Model A",
        "model_number": "model-a-4.7",
        "prompt": "Confirm the added file is valid JSON and is not imported.",
    }
    return {
        "schema": "a38-review/v2",
        "head": HEAD,
        "passes": 1,
        "defects": 0,
        "set_aside": "none",
        "lanes": [lane, dict(lane, id="logic-a")],
    }


def test_unbound_rules_accept_a_shaped_prompt_without_the_sentence() -> None:
    payload = _shaped_prompt_payload()
    assert validate_declaration(
        payload, head=HEAD, markdown_only=False, rules_bound=False
    ) == []
    compliant = copy.deepcopy(payload)
    for lane in compliant["lanes"]:
        lane["prompt"] = COMPLIANCE_PROMPT
    body = _body(compliant, passes=1).replace(
        COMPLIANCE_PROMPT, payload["lanes"][0]["prompt"]
    )
    assert validate_review_record(body, payload, rules_bound=False) == []
    bound = validate_review_record(body, payload, rules_bound=True)
    assert "review prompt must check CONTRIBUTING.md and REVIEW.md read-only" in bound


def test_a_short_prompt_stays_missing_when_rules_are_unbound() -> None:
    payload = _pass_payload()
    body = _body(payload).replace(COMPLIANCE_PROMPT, "too short")
    reasons = validate_review_record(body, payload, rules_bound=False)
    assert "review prompt missing" in reasons
    assert "review prompt must check CONTRIBUTING.md and REVIEW.md read-only" not in reasons


class _RulesLookup:
    def __init__(
        self,
        status: int,
        *,
        explode: bool = False,
        commit_status: int = 200,
        commit_explode: bool = False,
    ) -> None:
        self.status = status
        self.explode = explode
        self.commit_status = commit_status
        self.commit_explode = commit_explode
        self.calls: list[str] = []

    def resolve_own_user(self) -> tuple[int, str]:
        return 99, "guard"

    def request(self, method: str, path: str) -> tuple[int, dict, dict]:
        self.calls.append(path)
        if "/commits/" in path:
            if self.commit_explode:
                raise RuntimeError("commit lookup down")
            body = {"sha": HEAD} if self.commit_status == 200 else {}
            return self.commit_status, body, {}
        if self.explode:
            raise RuntimeError("lookup down")
        return self.status, {}, {}


def test_review_rules_bound_reads_the_base_file() -> None:
    present = _RulesLookup(200)
    assert review_rules_bound(present, "o/r", HEAD) is True
    assert all("/commits/" not in path for path in present.calls)
    assert review_rules_bound(_RulesLookup(404), "o/r", HEAD) is False
    assert review_rules_bound(_RulesLookup(404, commit_status=404), "o/r", HEAD) is None
    assert review_rules_bound(_RulesLookup(404, commit_status=500), "o/r", HEAD) is None
    assert review_rules_bound(_RulesLookup(404, commit_explode=True), "o/r", HEAD) is None
    assert review_rules_bound(_RulesLookup(500), "o/r", HEAD) is None
    assert review_rules_bound(_RulesLookup(200, explode=True), "o/r", HEAD) is None
    assert review_rules_bound(_RulesLookup(200), "o/r", "not-a-sha") is None


def test_unreadable_base_commit_fails_the_review_gate_closed() -> None:
    ok, reasons = evaluate_review_gate(
        _RulesLookup(404, commit_status=404),
        repo="o/r",
        number=1,
        head=HEAD,
        base_sha=HEAD,
        author_id=10,
        comments=[],
        markdown_only=False,
    )
    assert ok is False
    assert reasons == ["review rules unavailable"]


def test_review_gate_fails_closed_when_the_rules_lookup_fails() -> None:
    ok, reasons = evaluate_review_gate(
        _RulesLookup(500),
        repo="o/r",
        number=1,
        head=HEAD,
        base_sha=HEAD,
        author_id=10,
        comments=[],
        markdown_only=False,
    )
    assert ok is False
    assert reasons == ["review rules unavailable"]


def test_render_requires_pass_lane_facts() -> None:
    with pytest.raises(ReviewError, match="review lanes missing"):
        render_review_record({"head": HEAD})
    bare = _pass_payload()
    with pytest.raises(ReviewError, match="review pass lane is malformed"):
        render_review_record(bare)
    broken = _pass_payload()
    broken["lanes"] = ["nope"]
    with pytest.raises(ReviewError, match="review lane is not an object"):
        render_review_record(broken)
    invented = _body(bare).replace(f"Provider: {_RECORD_PROVIDER}\n", "Provider: Example\n", 1)
    assert validate_review_record(invented, bare) == ["review provider missing"]
    assert json.loads(_body(bare).split("```json\n", 1)[1].split("\n```", 1)[0]) == bare


def test_mixed_comment_is_neither_review_nor_report() -> None:
    mixed_body = (
        f"EN: measured\n{LOCAL_CI_BEGIN}\nLOCAL-OK\n{LOCAL_CI_END}\n"
        + _body(_pass_payload())
    )
    mixed = _comment(mixed_body, cid=1, user=10, created="2026-09-02T00:00:00Z")
    comments = [mixed]
    chosen, reasons = _select(comments)
    assert chosen is None
    assert reasons == ["local CI report and review record must be separate comments"]
    report, report_reason = choose_author_report(
        comments,
        10,
        committed_at="2026-08-01T00:00:00Z",
        meets=lambda body: "LOCAL-OK" in body,
    )
    assert report is None
    assert report_reason == "local CI report and review record must be separate comments"


def test_older_separate_comments_win_over_newer_mixed() -> None:
    report_body = f"EN: measured\n{LOCAL_CI_BEGIN}\nLOCAL-OK\n{LOCAL_CI_END}\n"
    review = _comment(
        _body(_pass_payload(lanes=_run("a"))), cid=1, user=10, created="2026-09-01T00:00:00Z"
    )
    report = _comment(report_body, cid=2, user=10, created="2026-09-01T00:00:00Z")
    mixed = _comment(
        report_body + _body(_pass_payload()),
        cid=3,
        user=10,
        created="2026-09-03T00:00:00Z",
    )
    comments = [review, report, mixed]
    chosen, reasons = _select(comments)
    assert chosen is review
    assert reasons == []
    picked, report_reason = choose_author_report(
        comments,
        10,
        committed_at="2026-08-01T00:00:00Z",
        meets=lambda body: "LOCAL-OK" in body,
    )
    assert picked is report
    assert report_reason is None


def test_separate_review_then_report_both_accepted() -> None:
    report_body = f"EN: measured\n{LOCAL_CI_BEGIN}\nLOCAL-OK\n{LOCAL_CI_END}\n"
    review = _comment(
        _body(_pass_payload(lanes=_run("a"))), cid=1, user=10, created="2026-09-01T00:00:00Z"
    )
    report = _comment(report_body, cid=2, user=10, created="2026-09-02T00:00:00Z")
    comments = [review, report]
    chosen, reasons = _select(comments)
    assert chosen is review
    assert reasons == []
    picked, report_reason = choose_author_report(
        comments,
        10,
        committed_at="2026-08-01T00:00:00Z",
        meets=lambda body: "LOCAL-OK" in body,
    )
    assert picked is report
    assert report_reason is None


def test_separate_report_then_review_both_accepted() -> None:
    report_body = f"EN: measured\n{LOCAL_CI_BEGIN}\nLOCAL-OK\n{LOCAL_CI_END}\n"
    report = _comment(report_body, cid=1, user=10, created="2026-09-01T00:00:00Z")
    review = _comment(
        _body(_pass_payload(lanes=_run("a"))), cid=2, user=10, created="2026-09-02T00:00:00Z"
    )
    comments = [report, review]
    chosen, reasons = _select(comments)
    assert chosen is review
    assert reasons == []
    picked, report_reason = choose_author_report(
        comments,
        10,
        committed_at="2026-08-01T00:00:00Z",
        meets=lambda body: "LOCAL-OK" in body,
    )
    assert picked is report
    assert report_reason is None


def test_select_first_run_then_later_second_run() -> None:
    first = _comment(
        _body(_pass_payload(lanes=_run("a"))), cid=1, user=10, created="2026-09-01T00:00:00Z"
    )
    second = _comment(
        _body(_pass_payload(lanes=_run("b"))), cid=2, user=10, created="2026-09-02T00:00:00Z"
    )
    chosen, reasons = _select([first, second])
    assert chosen is first
    assert reasons == []


def test_select_second_run_then_later_first_run() -> None:
    second = _comment(
        _body(_pass_payload(lanes=_run("b"))), cid=1, user=10, created="2026-09-01T00:00:00Z"
    )
    first = _comment(
        _body(_pass_payload(lanes=_run("a"))), cid=2, user=10, created="2026-09-02T00:00:00Z"
    )
    chosen, reasons = _select([second, first])
    assert chosen is first
    assert reasons == []


def test_select_only_second_run_is_missing() -> None:
    second = _comment(_body(_pass_payload(lanes=_run("b"))), cid=1, user=10)
    chosen, reasons = _select([second])
    assert chosen is None
    assert reasons == ["review completion comment missing"]


def test_select_only_a_malformed_second_run_is_completion_missing() -> None:
    payload = _pass_payload(lanes=_run("b"))
    passes = payload["passes"]
    body = (
        _body(payload)
        .replace(
            "No defects.",
            f"Ready after {passes} review passes.",
            1,
        )
        .replace(
            "Keine Mängel.",
            f"Bereit nach {passes} Review-Durchläufen.",
            1,
        )
    )
    second = _comment(body, cid=1, user=10)
    chosen, reasons = _select([second])
    assert chosen is None
    assert reasons == ["review completion comment missing"]


def test_select_rejects_a_first_review_without_the_title_model() -> None:
    body = (
        _body(_pass_payload(lanes=_run("a")))
        .replace(f"First review with {_RECORD_MODEL}", "First review", 1)
        .replace(f"Erster Review mit {_RECORD_MODEL}", "Erster Review", 1)
    )
    chosen, reasons = _select([_comment(body, cid=1, user=10)])
    assert chosen is None
    assert reasons == ["review title model missing", "review visible text missing"]


def test_select_accepts_a_model_name_it_does_not_judge() -> None:
    body = _body(_pass_payload(lanes=_run("a"))).replace(_RECORD_MODEL, "Model A 4.7")
    chosen, reasons = _select([_comment(body, cid=1, user=10)])
    assert reasons == []
    assert chosen is not None
    second_body = _body(_pass_payload(lanes=_run("b"))).replace(_RECORD_MODEL, "Model B Astra 6")
    assert validate_visible(second_body, 2) == []


def test_select_a_sloppy_second_run_does_not_hide_the_first_runs_missing_model() -> None:
    first_body = (
        _body(_pass_payload(lanes=_run("a")))
        .replace(f"First review with {_RECORD_MODEL}", "First review", 1)
        .replace(f"Erster Review mit {_RECORD_MODEL}", "Erster Review", 1)
    )
    first = _comment(first_body, cid=1, user=10, created="2026-09-01T00:00:00Z")
    second_payload = _pass_payload(lanes=_run("b"))
    passes = second_payload["passes"]
    second = _comment(
        _body(second_payload)
        .replace("No defects.", f"Ready after {passes} review passes.", 1)
        .replace("Keine Mängel.", f"Bereit nach {passes} Review-Durchläufen.", 1),
        cid=2,
        user=10,
        created="2026-09-02T00:00:00Z",
    )
    chosen, reasons = _select([first, second])
    assert chosen is None
    assert "review title model missing" in reasons


def test_a_placeholder_title_is_not_a_model() -> None:
    body = (
        _body(_pass_payload(lanes=_run("a")))
        .replace(f"First review with {_RECORD_MODEL}", "First review with example model", 1)
        .replace(f"Erster Review mit {_RECORD_MODEL}", "Erster Review mit example model", 1)
    )
    assert validate_visible(body, 2) == [
        "review title model missing",
        "review visible text missing",
    ]


def test_titles_that_name_different_models_are_missing() -> None:
    body = _body(_pass_payload(lanes=_run("a"))).replace(
        f"Erster Review mit {_RECORD_MODEL}",
        "Erster Review mit Model B Astra 6",
        1,
    )
    assert validate_visible(body, 2) == [
        "review title model missing",
        "review visible text missing",
    ]


def test_select_first_run_when_newer_second_run_says_ready() -> None:
    first = _comment(
        _body(_pass_payload(lanes=_run("a"))), cid=1, user=10, created="2026-09-01T00:00:00Z"
    )
    payload = _pass_payload(lanes=_run("b"))
    passes = payload["passes"]
    ready_second = _comment(
        _body(payload)
        .replace(
            "No defects.",
            f"Ready after {passes} review passes.",
            1,
        )
        .replace(
            "Keine Mängel.",
            f"Bereit nach {passes} Review-Durchläufen.",
            1,
        ),
        cid=2,
        user=10,
        created="2026-09-02T00:00:00Z",
    )
    chosen, reasons = _select([first, ready_second])
    assert chosen is first
    assert reasons == []


def test_select_newer_both_runs_does_not_displace_first_run() -> None:
    first = _comment(
        _body(_pass_payload(lanes=_run("a"))), cid=1, user=10, created="2026-09-01T00:00:00Z"
    )
    both = _comment(
        _body(_pass_payload()), cid=2, user=10, created="2026-09-02T00:00:00Z"
    )
    chosen, reasons = _select([first, both])
    assert chosen is first
    assert reasons == []


def test_select_newer_malformed_second_run_does_not_displace_first_run() -> None:
    first = _comment(
        _body(_pass_payload(lanes=_run("a"))), cid=1, user=10, created="2026-09-01T00:00:00Z"
    )
    defects = _comment(
        _body(_pass_payload(defects=1, lanes=_run("b"))),
        cid=2,
        user=10,
        created="2026-09-02T00:00:00Z",
    )
    chosen, reasons = _select([first, defects])
    assert chosen is first
    assert reasons == []
    broken = _comment(
        "<!-- A38-REVIEW:v1 --> not json <!-- /A38-REVIEW:v1 -->",
        cid=3,
        user=10,
        created="2026-09-03T00:00:00Z",
    )
    chosen, reasons = _select([first, broken])
    assert chosen is first
    assert reasons == []


def test_select_only_both_runs_must_be_separate_comments() -> None:
    both = _comment(_body(_pass_payload()), cid=1, user=10)
    chosen, reasons = _select([both])
    assert chosen is None
    assert "review runs must be separate comments" in reasons


def test_validate_declaration_accepts_second_run_only() -> None:
    payload = _pass_payload(lanes=_run("b"))
    assert validate_declaration(payload, head=HEAD, markdown_only=False) == []


def test_second_review_na_only_exact_evidence() -> None:
    markdown = f"markdown-only rebase, previously approved at {HEAD}"
    assert not second_review_na("review_2_quality", "")
    assert not second_review_na("review_2_logic", "")
    assert not second_review_na("review_2_quality", markdown)
    assert not second_review_na("review_2_logic", markdown)
    assert not second_review_na("review_2_quality", "something else")
    assert not second_review_na("review_1_quality", "second review not posted")
    assert not second_review_na("review_1_logic", "second review not posted")
    assert second_review_na("review_2_quality", "second review not posted")
    assert second_review_na("review_2_logic", "second review not posted")


def _covered(ancestor: str = OTHER) -> dict[str, str]:
    return {HEAD: "2026-09-01T00:00:00Z", ancestor: "2026-08-01T00:00:00Z"}


def test_covered_ancestor_matches_and_a_stranger_does_not() -> None:
    ancestor = _pass_payload(head=OTHER, lanes=_run("a"))
    assert (
        "review head does not match the pull request "
        f"(review head {OTHER[:12]}, current head {HEAD[:12]})"
    ) in validate_declaration(ancestor, head=HEAD, markdown_only=False)
    assert (
        validate_declaration(
            ancestor,
            head=HEAD,
            markdown_only=False,
            covered_heads=frozenset({HEAD, OTHER}),
        )
        == []
    )
    stranger = _pass_payload(head="d" * 40, lanes=_run("a"))
    assert (
        "review head does not match the pull request "
        f"(review head {'d' * 12}, current head {HEAD[:12]})"
    ) in validate_declaration(
        stranger,
        head=HEAD,
        markdown_only=False,
        covered_heads=frozenset({HEAD, OTHER}),
    )


def test_ancestor_review_stays_valid_for_a_later_commit() -> None:
    payload = _pass_payload(head=OTHER, lanes=_run("a"))
    comment = _comment(_body(payload), cid=1, user=10, created="2026-08-02T00:00:00Z")
    chosen, reasons = _select(
        [comment], committed_at="2026-09-01T00:00:00Z", covered_at=_covered()
    )
    assert reasons == []
    assert chosen is comment
    same_instant = _comment(
        _body(payload), cid=2, user=10, created="2026-08-01T00:00:00Z"
    )
    chosen, reasons = _select(
        [same_instant], committed_at="2026-09-01T00:00:00Z", covered_at=_covered()
    )
    assert chosen is None
    assert reasons == ["review completion comment missing"]


def test_current_head_review_must_still_follow_that_commit() -> None:
    early = _comment(
        _body(_pass_payload(lanes=_run("a"))),
        cid=1,
        user=10,
        created="2026-08-02T00:00:00Z",
    )
    chosen, reasons = _select(
        [early],
        committed_at="2026-09-01T00:00:00Z",
        covered_at={HEAD: "2026-09-01T00:00:00Z"},
    )
    assert chosen is None
    assert reasons == ["review completion comment missing"]
    chosen, reasons = _select(
        [early],
        committed_at="2026-09-01T00:00:00Z",
        covered_at={OTHER: "2026-08-01T00:00:00Z"},
    )
    assert chosen is None
    assert reasons == ["review commit time unavailable"]


def test_unrelated_review_head_is_still_rejected() -> None:
    payload = _pass_payload(head="d" * 40, lanes=_run("a"))
    comment = _comment(_body(payload), cid=1, user=10, created="2026-09-02T00:00:00Z")
    chosen, reasons = _select(
        [comment],
        committed_at="2026-09-01T00:00:00Z",
        covered_at={HEAD: "2026-09-01T00:00:00Z"},
    )
    expected = (
        "review head does not match the pull request "
        f"(review head {'d' * 12}, current head {HEAD[:12]})"
    )
    assert chosen is None
    assert reasons == [expected]
    before_head = _comment(
        _body(payload), cid=2, user=10, created="2026-08-02T00:00:00Z"
    )
    chosen, reasons = _select(
        [before_head],
        committed_at="2026-09-01T00:00:00Z",
        covered_at={HEAD: "2026-09-01T00:00:00Z"},
    )
    assert chosen is None
    assert reasons == [expected]


def test_newer_unrelated_review_does_not_hide_an_ancestor() -> None:
    older = _comment(
        _body(_pass_payload(head=OTHER, lanes=_run("a"))),
        cid=1,
        user=10,
        created="2026-08-02T00:00:00Z",
    )
    newer = _comment(
        _body(_pass_payload(head="d" * 40, lanes=_run("a"))),
        cid=2,
        user=10,
        created="2026-09-02T00:00:00Z",
    )
    chosen, reasons = _select(
        [older, newer], committed_at="2026-09-01T00:00:00Z", covered_at=_covered()
    )
    assert reasons == []
    assert chosen is older


def test_unreadable_ancestry_fails_closed() -> None:
    broken = _comment(
        _body(_pass_payload(head=OTHER, lanes=_run("a"))),
        cid=2,
        user=10,
        created="2026-08-02T00:00:00Z",
    )
    chosen, reasons = _select(
        [broken],
        committed_at="2026-09-01T00:00:00Z",
        covered_at={HEAD: "2026-09-01T00:00:00Z"},
        ancestry_unavailable=frozenset({OTHER}),
    )
    assert chosen is None
    assert reasons == ["review ancestry unavailable"]
    good = _comment(
        _body(_pass_payload(lanes=_run("a"))),
        cid=1,
        user=10,
        created="2026-09-02T00:00:00Z",
    )
    later = _comment(
        _body(_pass_payload(head=OTHER, lanes=_run("a"))),
        cid=3,
        user=10,
        created="2026-09-03T00:00:00Z",
    )
    chosen, reasons = _select(
        [good, later],
        committed_at="2026-09-01T00:00:00Z",
        covered_at={HEAD: "2026-09-01T00:00:00Z"},
        ancestry_unavailable=frozenset({OTHER}),
    )
    assert reasons == []
    assert chosen is good


def test_ancestor_second_run_does_not_satisfy_the_gate() -> None:
    payload = _pass_payload(head=OTHER, lanes=_run("b"))
    comment = _comment(_body(payload), cid=1, user=10, created="2026-08-02T00:00:00Z")
    chosen, reasons = _select(
        [comment], committed_at="2026-09-01T00:00:00Z", covered_at=_covered()
    )
    assert chosen is None
    assert reasons == ["review completion comment missing"]


def test_na_evidence_still_cannot_name_the_pull_request_head() -> None:
    payload = _pass_payload(head=OTHER)
    payload["lanes"] = _run(
        "a",
        result="n_a",
        evidence=f"markdown-only rebase, previously approved at {HEAD}",
    )
    reasons = validate_declaration(
        payload,
        head=HEAD,
        markdown_only=True,
        covered_heads=frozenset({HEAD, OTHER}),
    )
    assert reasons == ["review n_a SHA equals the current head"]


class _GateApi:
    def __init__(
        self,
        commits: dict[str, str],
        compares: dict[str, object] | None = None,
    ) -> None:
        self.commits = commits
        self.compares = compares or {}
        self.compare_calls: list[str] = []

    def resolve_own_user(self) -> tuple[int, str]:
        return 99, "guard"

    def request(self, method: str, path: str, **_kwargs: object) -> tuple[int, dict, dict]:
        if path == "/graphql":
            return 200, {
                "data": {
                    "repository": {
                        "pullRequest": {
                            "reviewThreads": {
                                "pageInfo": {"hasNextPage": False},
                                "nodes": [],
                            }
                        }
                    }
                }
            }, {}
        if "/contents/REVIEW.md" in path:
            return 404, {}, {}
        if "/commits/" in path:
            date = self.commits.get(path.rsplit("/", 1)[-1])
            if date is None:
                return 404, {}, {}
            return 200, {"commit": {"committer": {"date": date}}}, {}
        if "/compare/" in path:
            self.compare_calls.append(path)
            spec = self.compares.get(path)
            if spec is None:
                return 404, {}, {}
            if isinstance(spec, Exception):
                raise spec
            status, body, headers = spec
            return status, body, headers
        return 404, {}, {}


def _gate(
    api: _GateApi,
    comments: list[dict],
    *,
    one_review_author: bool = False,
    record: dict | None = None,
    classes: bool = False,
) -> tuple[bool, list[str]]:
    return evaluate_review_gate(
        api,
        repo="o/r",
        number=1,
        head=HEAD,
        base_sha=BASE,
        author_id=10,
        comments=comments,
        markdown_only=False,
        one_review_author=one_review_author,
        record=record,
        **({"classes": True} if classes else {}),
    )


def _ahead(files: object = ()) -> tuple[int, dict[str, object], dict]:
    return (
        200,
        {"status": "ahead", "ahead_by": 1, "behind_by": 0, "files": list(files)},
        {},
    )


def _gate_api() -> _GateApi:
    return _GateApi({BASE: "2026-07-01T00:00:00Z", HEAD: "2026-09-01T00:00:00Z"})


def _first_run_comment() -> dict:
    return _comment(
        _body(_pass_payload(lanes=_run("a"))),
        cid=1,
        user=10,
        created="2026-09-02T00:00:00Z",
    )


def _second_run_comment(
    payload: dict, *, cid: int, created: str
) -> dict:
    return _comment(_body(payload, passes=payload["passes"]), cid=cid, user=10, created=created)


def test_gate_requires_a_second_run_unless_the_opener_is_listed() -> None:
    ok, reasons = _gate(_gate_api(), [_first_run_comment()])
    assert ok is False
    assert reasons == [SECOND_REVIEW_MISSING]
    excused, excused_reasons = _gate(
        _gate_api(), [_first_run_comment()], one_review_author=True
    )
    assert excused is True
    assert excused_reasons == []


def test_gate_a_missing_first_run_does_not_also_report_the_second() -> None:
    ok, reasons = _gate(_gate_api(), [])
    assert ok is False
    assert reasons == ["review completion comment missing"]


def test_gate_drafts_when_the_second_run_blocks_the_merge() -> None:
    second = _second_run_comment(
        _v2_second(blocks_merge=True, defects=2),
        cid=2,
        created="2026-09-03T00:00:00Z",
    )
    ok, reasons = _gate(_gate_api(), [_first_run_comment(), second])
    assert ok is False
    assert reasons == [BLOCKING_REVIEW_REASON]


def test_gate_a_second_run_without_the_prompt_is_not_a_signal() -> None:
    payload = _v2_second(blocks_merge=False, defects=0)
    body = _body(payload, passes=1)
    stripped = body.replace("```text\n" + _RECORD_PROMPT + "\n```\n", "")
    assert stripped != body
    assert validate_visible(stripped, 1) == []
    assert validate_review_record(stripped, payload) != []
    comment = _comment(stripped, cid=2, user=10, created="2026-09-03T00:00:00Z")
    status = second_run_status(
        [_first_run_comment(), comment],
        author_id=10,
        guard_user_id=99,
        committed_at="2026-09-01T00:00:00Z",
        head=HEAD,
        markdown_only=False,
        rules_bound=True,
        covered_at={HEAD: "2026-09-01T00:00:00Z"},
    )
    assert status == "absent"
    ok, reasons = _gate(_gate_api(), [_first_run_comment(), comment])
    assert ok is False
    assert reasons == [SECOND_REVIEW_MISSING]


def test_second_run_prompt_without_the_rules_sentence_needs_review_md() -> None:
    payload = _v2_second(blocks_merge=False, defects=0)
    shaped = "Review the complete pull request diff and leave the tree unchanged."
    for lane in payload["lanes"]:
        lane["prompt"] = shaped
    record = render_review_record(payload, rules_bound=False)
    body = (
        "EN:\n"
        f"Second review with {_RECORD_MODEL}\n"
        "No defects.\n\n"
        "DE:\n"
        f"Zweiter Review mit {_RECORD_MODEL}\n"
        "Keine Mängel.\n\n"
        "<details>\n<summary>Details</summary>\n\n"
        + record
        + f"{REVIEW_BEGIN}\n```json\n"
        + json.dumps(payload)
        + f"\n```\n{REVIEW_END}\n"
    )
    assert COMPLIANCE_PROMPT not in body
    parsed = parse_review_block(body)
    assert validate_review_record(body, parsed, rules_bound=False) == []
    assert validate_review_record(body, parsed, rules_bound=True) != []
    comment = _comment(body, cid=2, user=10, created="2026-09-03T00:00:00Z")
    common = dict(
        author_id=10,
        guard_user_id=99,
        committed_at="2026-09-01T00:00:00Z",
        head=HEAD,
        markdown_only=False,
        covered_at={HEAD: "2026-09-01T00:00:00Z"},
    )
    assert second_run_status([comment], rules_bound=False, **common) == "clear"
    assert second_run_status([comment], rules_bound=True, **common) == "absent"


def test_wrong_head_second_run_does_not_block() -> None:
    payload = _v2_second(blocks_merge=True, defects=1)
    payload["head"] = OTHER
    comment = _second_run_comment(payload, cid=2, created="2026-09-03T00:00:00Z")
    ok, reasons = _gate(_gate_api(), [_first_run_comment(), comment])
    assert BLOCKING_REVIEW_REASON not in reasons
    assert reasons == [SECOND_REVIEW_MISSING]
    excused, excused_reasons = _gate(
        _gate_api(), [_first_run_comment(), comment], one_review_author=True
    )
    assert excused is True
    assert excused_reasons == []
    assert "review ancestry unavailable" not in reasons
    assert "review ancestry unavailable" not in excused_reasons


def test_wrong_head_second_run_is_skipped_with_the_new_reason() -> None:
    from agent_cli.a38_review import _second_run_selection

    payload = _v2_second(blocks_merge=True, defects=1)
    payload["head"] = OTHER
    comment = _second_run_comment(payload, cid=2, created="2026-09-03T00:00:00Z")
    status, chosen = _second_run_selection(
        [comment],
        author_id=10,
        guard_user_id=99,
        committed_at="2026-09-01T00:00:00Z",
        head=HEAD,
        markdown_only=False,
        rules_bound=True,
        covered_at={HEAD: "2026-09-01T00:00:00Z"},
    )
    assert status == "absent"
    assert chosen is None


def _ancestry_down_api() -> _GateApi:
    to_head = f"/repos/o/r/compare/{OTHER}...{HEAD}"
    return _GateApi(
        {BASE: "2026-07-01T00:00:00Z", HEAD: "2026-09-01T00:00:00Z"},
        {to_head: (500, {}, {})},
    )


def _ancestry_down_second(*, cid: int, created: str) -> dict:
    payload = _v2_second(blocks_merge=True, defects=1)
    payload["head"] = OTHER
    return _second_run_comment(payload, cid=cid, created=created)


def test_unreadable_second_run_ancestry_fails_closed_for_every_opener() -> None:
    second = _ancestry_down_second(cid=2, created="2026-09-03T00:00:00Z")
    comments = [_first_run_comment(), second]
    ok, reasons = _gate(_ancestry_down_api(), comments, one_review_author=True)
    assert ok is False
    assert reasons == ["review ancestry unavailable"]
    plain, plain_reasons = _gate(_ancestry_down_api(), comments)
    assert plain is False
    assert plain_reasons == ["review ancestry unavailable"]


def test_newer_unreadable_second_run_does_not_hide_an_older_signal() -> None:
    newer = _ancestry_down_second(cid=3, created="2026-09-04T00:00:00Z")
    clear = _second_run_comment(
        _v2_second(blocks_merge=False, defects=0),
        cid=2,
        created="2026-09-03T00:00:00Z",
    )
    ok, reasons = _gate(
        _ancestry_down_api(), [_first_run_comment(), clear, newer]
    )
    assert ok is True
    assert reasons == []
    blocked = _second_run_comment(
        _v2_second(blocks_merge=True, defects=2),
        cid=2,
        created="2026-09-03T00:00:00Z",
    )
    blocked_ok, blocked_reasons = _gate(
        _ancestry_down_api(), [_first_run_comment(), blocked, newer]
    )
    assert blocked_ok is False
    assert blocked_reasons == [BLOCKING_REVIEW_REASON]


def test_gate_keeps_ready_when_second_run_defects_do_not_block() -> None:
    second = _second_run_comment(
        _v2_second(blocks_merge=False, defects=2),
        cid=2,
        created="2026-09-03T00:00:00Z",
    )
    ok, reasons = _gate(_gate_api(), [_first_run_comment(), second])
    assert ok is True
    assert reasons == []


def _v2_counted(*, defects: int, blockers: int) -> dict:
    """A Review 2 block of v2 with the switch finding_classes on (ADR-2294): the count
    merge_blockers in place of blocks_merge."""
    payload = _v2_second(blocks_merge=False, defects=defects)
    del payload["blocks_merge"]
    return {**payload, "merge_blockers": blockers}


def test_gate_counts_a_second_run_with_merge_blockers_only_with_the_switch() -> None:
    """ADR-2294: with the switch finding_classes on, the gate counts a Review 2
    that names merge_blockers and refuses one that names blocks_merge; off, it is
    exactly as before."""
    created = "2026-09-03T00:00:00Z"
    counted = _second_run_comment(_v2_counted(defects=0, blockers=0), cid=2, created=created)
    flagged = _second_run_comment(_v2_second(blocks_merge=False, defects=0), cid=2, created=created)
    assert _gate(_gate_api(), [_first_run_comment(), counted], classes=True) == (True, [])
    assert _gate(_gate_api(), [_first_run_comment(), flagged]) == (True, [])
    assert _gate(_gate_api(), [_first_run_comment(), counted])[0] is False
    assert _gate(_gate_api(), [_first_run_comment(), flagged], classes=True)[0] is False


def test_gate_a_later_clear_second_run_drops_an_older_block() -> None:
    blocked = _second_run_comment(
        _v2_second(blocks_merge=True, defects=1),
        cid=2,
        created="2026-09-03T00:00:00Z",
    )
    cleared = _second_run_comment(
        _v2_second(blocks_merge=False, defects=0),
        cid=3,
        created="2026-09-04T00:00:00Z",
    )
    ok, reasons = _gate(_gate_api(), [_first_run_comment(), blocked, cleared])
    assert ok is True
    assert reasons == []


def test_gate_true_without_a_count_does_not_draft() -> None:
    second = _second_run_comment(
        _v2_second(blocks_merge=True, defects=0),
        cid=2,
        created="2026-09-03T00:00:00Z",
    )
    ok, reasons = _gate(_gate_api(), [_first_run_comment(), second])
    assert ok is False
    assert reasons == [SECOND_REVIEW_MISSING]
    excused, excused_reasons = _gate(
        _gate_api(), [_first_run_comment(), second], one_review_author=True
    )
    assert excused is True
    assert excused_reasons == []


def test_gate_a_sentence_that_disagrees_does_not_draft() -> None:
    payload = _v2_second(blocks_merge=True, defects=2)
    body = (
        _body(payload, passes=1)
        .replace("There are defects that must be fixed.", "No defects.", 1)
        .replace("Es gibt Mängel, die behoben werden müssen.", "Keine Mängel.", 1)
    )
    second = _comment(body, cid=2, user=10, created="2026-09-03T00:00:00Z")
    ok, reasons = _gate(_gate_api(), [_first_run_comment(), second])
    assert ok is False
    assert reasons == [SECOND_REVIEW_MISSING]
    excused, excused_reasons = _gate(
        _gate_api(), [_first_run_comment(), second], one_review_author=True
    )
    assert excused is True
    assert excused_reasons == []


def test_gate_a_disagreeing_newer_comment_does_not_clear_a_block() -> None:
    blocked = _second_run_comment(
        _v2_second(blocks_merge=True, defects=2),
        cid=2,
        created="2026-09-03T00:00:00Z",
    )
    newer_payload = _v2_second(blocks_merge=False, defects=0)
    newer = _comment(
        _body(newer_payload, passes=1)
        .replace("No defects.", "There are defects that must be fixed.", 1)
        .replace("Keine Mängel.", "Es gibt Mängel, die behoben werden müssen.", 1),
        cid=3,
        user=10,
        created="2026-09-04T00:00:00Z",
    )
    ok, reasons = _gate(_gate_api(), [_first_run_comment(), blocked, newer])
    assert ok is False
    assert reasons == [BLOCKING_REVIEW_REASON]


def test_a_model_line_inside_the_prompt_fence_still_blocks() -> None:
    payload = _v2_second(blocks_merge=True, defects=2)
    for lane in payload["lanes"]:
        lane["prompt"] = _RECORD_PROMPT + "\n```python\nModel: not a lane label"
    body = _body(payload, passes=1)
    assert "Model: not a lane label" in body
    assert validate_visible(body, 1) == []
    assert validate_review_record(body, payload) == []
    second = _comment(body, cid=2, user=10, created="2026-09-03T00:00:00Z")
    ok, reasons = _gate(_gate_api(), [_first_run_comment(), second])
    assert ok is False
    assert reasons == [BLOCKING_REVIEW_REASON]


def test_gate_a_second_run_without_the_title_model_is_not_a_signal() -> None:
    payload = _v2_second(blocks_merge=True, defects=2)
    body = (
        _body(payload, passes=1)
        .replace(f"Second review with {_RECORD_MODEL}", "Second review", 1)
        .replace(f"Zweiter Review mit {_RECORD_MODEL}", "Zweiter Review", 1)
    )
    second = _comment(body, cid=2, user=10, created="2026-09-03T00:00:00Z")
    ok, reasons = _gate(_gate_api(), [_first_run_comment(), second])
    assert ok is False
    assert reasons == [SECOND_REVIEW_MISSING]
    excused, excused_reasons = _gate(
        _gate_api(), [_first_run_comment(), second], one_review_author=True
    )
    assert excused is True
    assert excused_reasons == []


def test_gate_a_broken_newer_second_run_does_not_clear_a_block() -> None:
    blocked = _second_run_comment(
        _v2_second(blocks_merge=True, defects=2),
        cid=2,
        created="2026-09-03T00:00:00Z",
    )
    broken_payload = _v2_second(blocks_merge=True, defects=2)
    broken_payload["blocks_merge"] = "true"
    string_flag = _second_run_comment(
        broken_payload, cid=3, created="2026-09-04T00:00:00Z"
    )
    missing = _v2_second(blocks_merge=False, defects=0)
    del missing["blocks_merge"]
    missing_flag = _second_run_comment(
        missing, cid=4, created="2026-09-05T00:00:00Z"
    )
    unreadable = _second_run_comment(
        _v2_second(blocks_merge=False, defects=0),
        cid=5,
        created="2026-09-06T00:00:00Z",
    )
    unreadable["body"] = unreadable["body"].replace(
        '"blocks_merge": false', '"blocks_merge": ', 1
    )
    ok, reasons = _gate(
        _gate_api(),
        [_first_run_comment(), blocked, string_flag, missing_flag, unreadable],
    )
    assert ok is False
    assert reasons == [BLOCKING_REVIEW_REASON]


def test_gate_keeps_a_review_of_a_commit_still_in_the_pull_request() -> None:
    to_head = f"/repos/o/r/compare/{OTHER}...{HEAD}"
    to_base = f"/repos/o/r/compare/{BASE}...{OTHER}"
    comment = _comment(
        _body(_pass_payload(head=OTHER, lanes=_run("a"))),
        cid=7,
        user=10,
        created="2026-08-02T00:00:00Z",
    )
    commits = {
        BASE: "2026-07-01T00:00:00Z",
        OTHER: "2026-08-01T00:00:00Z",
        HEAD: "2026-09-01T00:00:00Z",
    }
    ahead = _GateApi(commits, {to_head: _ahead(), to_base: _ahead()})
    clear = _second_run_comment(
        _v2_second(blocks_merge=False, defects=0),
        cid=70,
        created="2026-09-02T00:00:00Z",
    )
    ok, reasons = _gate(ahead, [comment, clear])
    assert reasons == []
    assert ok is True
    assert ahead.compare_calls == [to_head, to_base]

    same = _GateApi(
        commits,
        {
            to_head: (200, {"status": "identical", "ahead_by": 0, "behind_by": 0}, {}),
            to_base: _ahead(),
        },
    )
    ok, reasons = _gate(same, [comment, clear])
    assert ok is True
    assert reasons == []

    current = _comment(
        _body(_pass_payload(lanes=_run("a"))),
        cid=8,
        user=10,
        created="2026-09-02T00:00:00Z",
    )
    exact = _GateApi({BASE: "2026-07-01T00:00:00Z", HEAD: "2026-09-01T00:00:00Z"})
    ok, reasons = _gate(exact, [current, clear])
    assert ok is True
    assert exact.compare_calls == []

    later = _comment(
        _body(_pass_payload(head=OTHER, lanes=_run("a"))),
        cid=9,
        user=10,
        created="2026-09-02T00:00:00Z",
    )
    later_expected = (
        "review head does not match the pull request "
        f"(review head {OTHER[:12]}, current head {HEAD[:12]})"
    )
    known = {BASE: "2026-07-01T00:00:00Z", HEAD: "2026-09-01T00:00:00Z"}
    for relation in ("diverged", "behind"):
        rejected = _GateApi(
            known,
            {to_head: (200, {"status": relation, "ahead_by": 1, "behind_by": 1}, {})},
        )
        ok, reasons = _gate(rejected, [later])
        assert ok is False
        assert reasons == [later_expected]
        assert rejected.compare_calls == [to_head]

    missing = _GateApi(known)
    ok, reasons = _gate(missing, [later])
    assert ok is False
    assert reasons == [later_expected]

    for broken in (
        (500, {}, {}),
        (200, {"status": "ahead", "ahead_by": 1}, {}),
        (200, {"status": "ahead", "ahead_by": 1, "behind_by": 1}, {}),
        RuntimeError("compare down"),
    ):
        failed = _GateApi(known, {to_head: broken})
        ok, reasons = _gate(failed, [later])
        assert ok is False
        assert reasons == ["review ancestry unavailable"]
        assert failed.compare_calls == [to_head]

    base_down = _GateApi(known, {to_head: _ahead(), to_base: (500, {}, {})})
    ok, reasons = _gate(base_down, [later])
    assert ok is False
    assert reasons == ["review ancestry unavailable"]
    assert base_down.compare_calls == [to_head, to_base]

    unreadable = _GateApi(known, {to_head: _ahead(), to_base: _ahead()})
    ok, reasons = _gate(unreadable, [later])
    assert ok is False
    assert reasons == ["review ancestry unavailable"]

    base_review = _comment(
        _body(_pass_payload(head=BASE, lanes=_run("a"))),
        cid=10,
        user=10,
        created="2026-09-02T00:00:00Z",
    )
    on_base = _GateApi(
        known,
        {f"/repos/o/r/compare/{BASE}...{HEAD}": _ahead()},
    )
    ok, reasons = _gate(on_base, [base_review])
    assert ok is False
    assert reasons == [
        "review head does not match the pull request "
        f"(review head {BASE[:12]}, current head {HEAD[:12]})"
    ]
    assert on_base.compare_calls == [f"/repos/o/r/compare/{BASE}...{HEAD}"]

    early_base = _comment(
        _body(_pass_payload(head=BASE, lanes=_run("a"))),
        cid=12,
        user=10,
        created="2026-08-02T00:00:00Z",
    )
    early = _GateApi(
        known,
        {f"/repos/o/r/compare/{BASE}...{HEAD}": _ahead()},
    )
    ok, reasons = _gate(early, [early_base])
    assert ok is False
    assert reasons == [
        "review head does not match the pull request "
        f"(review head {BASE[:12]}, current head {HEAD[:12]})"
    ]

    ancient_path = f"/repos/o/r/compare/{ANCIENT}...{HEAD}"
    ancient_base = f"/repos/o/r/compare/{BASE}...{ANCIENT}"
    ancient = _comment(
        _body(_pass_payload(head=ANCIENT, lanes=_run("a"))),
        cid=11,
        user=10,
        created="2026-09-02T00:00:00Z",
    )
    before_base = _GateApi(
        known,
        {
            ancient_path: _ahead(),
            ancient_base: (200, {"status": "behind", "ahead_by": 0, "behind_by": 4}, {}),
        },
    )
    ok, reasons = _gate(before_base, [ancient])
    assert ok is False
    assert reasons == [
        "review head does not match the pull request "
        f"(review head {ANCIENT[:12]}, current head {HEAD[:12]})"
    ]
    assert before_base.compare_calls == [ancient_path, ancient_base]


def _markdown_files(*names: str) -> list[dict[str, str]]:
    return [{"status": "modified", "filename": name} for name in names]


def _ancestor_api(files: object, *, files_present: bool = True) -> _GateApi:
    to_head = f"/repos/o/r/compare/{OTHER}...{HEAD}"
    to_base = f"/repos/o/r/compare/{BASE}...{OTHER}"
    body: dict[str, object] = {
        "status": "ahead",
        "ahead_by": 1,
        "behind_by": 0,
    }
    if files_present:
        body["files"] = files
    return _GateApi(
        {
            BASE: "2026-07-01T00:00:00Z",
            OTHER: "2026-08-01T00:00:00Z",
            HEAD: "2026-09-01T00:00:00Z",
        },
        {to_head: (200, body, {}), to_base: _ahead()},
    )


def _ancestor_first_run() -> dict:
    return _comment(
        _body(_pass_payload(head=OTHER, lanes=_run("a"))),
        cid=7,
        user=10,
        created="2026-08-02T00:00:00Z",
    )


def _ancestor_second_run(
    *, cid: int, created: str, head: str = OTHER
) -> dict:
    payload = _v2_second(blocks_merge=False, defects=0)
    payload["head"] = head
    return _second_run_comment(payload, cid=cid, created=created)


def test_ancestor_with_only_markdown_changes_covers_both_runs() -> None:
    first = _ancestor_first_run()
    second = _ancestor_second_run(cid=8, created="2026-08-03T00:00:00Z")
    for files in ([], _markdown_files("docs/a.md", "README.md")):
        ok, reasons = _gate(_ancestor_api(files), [first, second])
        assert ok is True, reasons
        assert reasons == []


def test_markdown_relaxation_reports_both_record_heads() -> None:
    first = _ancestor_first_run()
    second = _ancestor_second_run(cid=8, created="2026-08-03T00:00:00Z")
    record: dict = {}
    ok, reasons = _gate(_ancestor_api(_markdown_files("docs/a.md")), [first, second], record=record)
    assert ok is True
    assert reasons == []
    assert record == {
        "first_head": OTHER,
        "first_created_at": "2026-08-02T00:00:00Z",
        "second_head": OTHER,
        # ADR-655: a comment on an ancestor covers the head for the gate, but is no Review 1 of this head
        "first_on_head_at": "",
    }


class _GitApi(_GateApi):
    """The GitHub reads of the guard answered from a real local repository (ADR-1193): commits with their committer
    time and parents, and three-dot compares with GitHub's status, `behind_by` and file list."""

    def __init__(self, repo: Path) -> None:
        super().__init__({})
        self.repo = repo

    def _git(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(["git", "-C", str(self.repo), *args], capture_output=True, text=True, check=False)

    def request(self, method: str, path: str, **kwargs: object) -> tuple[int, dict, dict]:
        if "/commits/" in path:
            done = self._git("show", "-s", "--format=%cI %P", path.rsplit("/", 1)[-1])
            if done.returncode != 0:
                return 404, {}, {}
            date, *parents = done.stdout.split()
            return 200, {"commit": {"committer": {"date": date}}, "parents": [{"sha": p} for p in parents]}, {}
        if "/compare/" in path:
            self.compare_calls.append(path)
            earlier, later = path.rsplit("/", 1)[-1].split("...")
            if any(self._git("cat-file", "-e", f"{sha}^{{commit}}").returncode for sha in (earlier, later)):
                return 404, {}, {}
            ahead = int(self._git("rev-list", "--count", f"{earlier}..{later}").stdout)
            behind = int(self._git("rev-list", "--count", f"{later}..{earlier}").stdout)
            status = (
                "identical" if not (ahead or behind) else "ahead" if not behind else "behind" if not ahead else "diverged"
            )
            names = self._git("diff", "--name-only", f"{earlier}...{later}").stdout.split()
            files = [{"status": "modified", "filename": name} for name in names]
            return 200, {"status": status, "ahead_by": ahead, "behind_by": behind, "files": files}, {}
        return super().request(method, path, **kwargs)


def _git_run(repo: Path, *args: str, date: str = "2026-07-01T00:00:00Z") -> str:
    env = {**os.environ, "GIT_AUTHOR_DATE": date, "GIT_COMMITTER_DATE": date}
    done = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True, env=env)
    return done.stdout.strip()


def _git_commit(repo: Path, files: dict[str, str], date: str) -> str:
    for name, text in files.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(text, encoding="utf-8")
    _git_run(repo, "add", "-A")
    _git_run(repo, "commit", "-q", "-m", "Change.", date=date)
    return _git_run(repo, "rev-parse", "HEAD")


@pytest.fixture
def merge_history(tmp_path: Path) -> dict[str, object]:
    """develop B0 -> feature A (reviewed) and develop D; head M merges D into A, as a session's merge does."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git_run(repo, "init", "-q", "-b", "develop")
    _git_run(repo, "config", "user.email", "t@example.invalid")
    _git_run(repo, "config", "user.name", "t")
    app = "# a\n# b\n# c\nfrom .lib import f\n"
    start = _git_commit(repo, {"src/app.py": app, "src/lib.py": "X = 1\n", "src/far.py": "Y = 1\n"}, "2026-07-01T00:00:00Z")
    _git_run(repo, "checkout", "-q", "-b", "feature")
    reviewed = _git_commit(repo, {"src/app.py": app + "V = f()\n"}, "2026-08-01T00:00:00Z")
    _git_run(repo, "checkout", "-q", "develop")
    develop = _git_commit(
        repo, {"src/lib.py": "X = 2\n", "src/far.py": "Y = 2\n", "src/app.py": app.replace("# a", "# A")}, "2026-08-15T00:00:00Z"
    )
    _git_run(repo, "checkout", "-q", "feature")
    _git_run(repo, "merge", "-q", "--no-edit", "develop", date="2026-09-01T00:00:00Z")
    head = _git_run(repo, "rev-parse", "HEAD")
    return {"repo": repo, "start": start, "reviewed": reviewed, "develop": develop, "head": head}


def _git_gate(api: _GateApi, comments: list[dict], *, head: str, base: str, record: dict | None = None) -> tuple[bool, list[str]]:
    return evaluate_review_gate(
        api, repo="o/r", number=1, head=head, base_sha=base, author_id=10, comments=comments, markdown_only=False, record=record
    )


def _run_on(head: str, *, second: bool = False, blocks: bool = False, cid: int, created: str) -> dict:
    if second:
        payload = _v2_second(blocks_merge=blocks, defects=1 if blocks else 0)
        payload["head"] = head
        return _second_run_comment(payload, cid=cid, created=created)
    return _comment(_body(_pass_payload(head=head, lanes=_run("a"))), cid=cid, user=10, created=created)


def _merge_comments(history: dict, *, blocks: bool = False, reduced: bool = True) -> list[dict]:
    comments = [
        _run_on(history["reviewed"], cid=1, created="2026-08-02T00:00:00Z"),
        _run_on(history["reviewed"], second=True, blocks=blocks, cid=2, created="2026-08-03T00:00:00Z"),
    ]
    if reduced:
        comments.append(_run_on(history["head"], cid=3, created="2026-09-02T00:00:00Z"))
    return comments


def test_merge_only_head_keeps_the_second_run_after_a_reduced_review(merge_history: dict) -> None:
    """The reviewed head lies before the base the gate judges against (the merge base of tip and head)."""
    record: dict = {}
    api = _GitApi(merge_history["repo"])
    ok, reasons = _git_gate(
        api, _merge_comments(merge_history), head=merge_history["head"], base=merge_history["develop"], record=record
    )
    assert ok is True, reasons
    assert record["first_head"] == merge_history["head"]
    assert record["second_head"] == merge_history["reviewed"]


def test_merge_only_head_without_its_own_first_run_is_not_reviewed(merge_history: dict) -> None:
    api = _GitApi(merge_history["repo"])
    comments = _merge_comments(merge_history, reduced=False)
    ok, reasons = _git_gate(api, comments, head=merge_history["head"], base=merge_history["develop"])
    assert ok is False
    assert reasons == [wrong_head_reason(merge_history["reviewed"], merge_history["head"])]


def test_a_blocking_second_run_of_the_reviewed_head_still_blocks_the_merge_only_head(merge_history: dict) -> None:
    api = _GitApi(merge_history["repo"])
    comments = _merge_comments(merge_history, blocks=True)
    ok, reasons = _git_gate(api, comments, head=merge_history["head"], base=merge_history["develop"])
    assert ok is False
    assert reasons == [BLOCKING_REVIEW_REASON]


class _FlakyGitApi(_GitApi):
    """`_GitApi` whose compare of one path fails from its `fail_from`-th read on (a transient GitHub error)."""

    def __init__(self, repo: Path, path: str, fail_from: int) -> None:
        super().__init__(repo)
        self.path, self.fail_from, self.reads = path, fail_from, 0

    def request(self, method: str, path: str, **kwargs: object) -> tuple[int, dict, dict]:
        if path == self.path:
            self.reads += 1
            if self.reads >= self.fail_from:
                return 502, {}, {}
        return super().request(method, path, **kwargs)


def _second_merge(history: dict) -> dict[str, str]:
    """M1 (the fixture's head) got a reduced Review 1 and a blocking Review 2; M2 merges a newer develop D2."""
    repo = history["repo"]
    _git_run(repo, "checkout", "-q", "develop")
    newer = _git_commit(repo, {"src/far.py": "Y = 4\n"}, "2026-09-10T00:00:00Z")
    _git_run(repo, "checkout", "-q", "feature")
    _git_run(repo, "merge", "-q", "--no-edit", "develop", date="2026-09-11T00:00:00Z")
    return {"develop": newer, "head": _git_run(repo, "rev-parse", "HEAD")}


@pytest.mark.parametrize("failing", ["contained", "base"])
def test_a_failed_read_never_skips_a_newer_blocking_second_run(merge_history: dict, failing: str) -> None:
    second = _second_merge(merge_history)
    first_merge = merge_history["head"]
    comments = [
        *_merge_comments(merge_history),
        _run_on(first_merge, second=True, blocks=True, cid=4, created="2026-09-03T00:00:00Z"),
        _run_on(second["head"], cid=5, created="2026-09-12T00:00:00Z"),
    ]
    gate = dict(head=second["head"], base=second["develop"])
    ok, reasons = _git_gate(_GitApi(merge_history["repo"]), comments, **gate)
    assert ok is False
    assert reasons == [BLOCKING_REVIEW_REASON]
    path, fail_from = {
        # the guard's own ancestry read of the head goes first and succeeds; the reduced review's read fails
        "contained": (f"/repos/o/r/compare/{first_merge}...{second['head']}", 2),
        "base": (f"/repos/o/r/compare/{first_merge}...{second['develop']}", 1),
    }[failing]
    ok, reasons = _git_gate(_FlakyGitApi(merge_history["repo"], path, fail_from), comments, **gate)
    assert ok is False
    assert reasons == [SECOND_REVIEW_MISSING]


def test_a_merge_with_an_own_change_keeps_the_full_second_run(merge_history: dict) -> None:
    repo = merge_history["repo"]
    _git_run(repo, "reset", "-q", "--hard", merge_history["reviewed"])
    _git_run(repo, "merge", "-q", "--no-commit", "develop")
    (repo / "src/far.py").write_text("Y = 3\n", encoding="utf-8")
    _git_run(repo, "commit", "-q", "-a", "-m", "Merge with an edit.", date="2026-09-01T00:00:00Z")
    head = _git_run(repo, "rev-parse", "HEAD")
    comments = [*_merge_comments(merge_history, reduced=False), _run_on(head, cid=3, created="2026-09-02T00:00:00Z")]
    ok, reasons = _git_gate(_GitApi(repo), comments, head=head, base=merge_history["develop"])
    assert ok is False
    assert reasons == [SECOND_REVIEW_MISSING]


def test_an_own_code_commit_after_the_reviewed_head_keeps_the_full_second_run(merge_history: dict) -> None:
    repo = merge_history["repo"]
    _git_run(repo, "reset", "-q", "--hard", merge_history["reviewed"])
    head = _git_commit(repo, {"src/app.py": "W = 1\n"}, "2026-09-01T00:00:00Z")
    comments = [*_merge_comments(merge_history, reduced=False), _run_on(head, cid=3, created="2026-09-02T00:00:00Z")]
    ok, reasons = _git_gate(_GitApi(repo), comments, head=head, base=merge_history["start"])
    assert ok is False
    assert reasons == [f"review head {merge_history['reviewed'][:12]} is not the current head {head[:12]}"]


def test_a_second_run_on_a_commit_of_the_base_is_not_carried(merge_history: dict) -> None:
    comments = [
        _run_on(merge_history["develop"], second=True, cid=2, created="2026-08-16T00:00:00Z"),
        _run_on(merge_history["head"], cid=3, created="2026-09-02T00:00:00Z"),
    ]
    api = _GitApi(merge_history["repo"])
    ok, reasons = _git_gate(api, comments, head=merge_history["head"], base=merge_history["develop"])
    assert ok is False
    assert reasons == [SECOND_REVIEW_MISSING]


def test_a_merge_only_head_whose_reviewed_commit_time_is_unreadable_is_not_carried(merge_history: dict) -> None:
    from agent_cli import a38_review

    reviewed = merge_history["reviewed"]
    real = a38_review._head_committed_at

    def flaky(api_: object, repo: str, sha: str) -> str | None:
        return None if sha == reviewed else real(api_, repo, sha)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(a38_review, "_head_committed_at", flaky)
        ok, reasons = _git_gate(
            _GitApi(merge_history["repo"]),
            _merge_comments(merge_history),
            head=merge_history["head"],
            base=merge_history["develop"],
        )
    assert ok is False
    assert reasons == [SECOND_REVIEW_MISSING]


def test_the_reduced_review_reads_a_bounded_number_of_second_runs(merge_history: dict) -> None:
    """Newer second runs of heads the head does not contain are skipped, at most CARRY_CANDIDATES of them."""
    from agent_cli.a38_review import CARRY_CANDIDATES

    unrelated = [
        _run_on(f"{n:040x}", second=True, cid=10 + n, created=f"2026-09-0{3 + n % 5}T00:00:00Z")
        for n in range(1, CARRY_CANDIDATES + 1)
    ]
    api = _GitApi(merge_history["repo"])
    comments = [*_merge_comments(merge_history), *unrelated]
    ok, reasons = _git_gate(api, comments, head=merge_history["head"], base=merge_history["develop"])
    assert ok is False
    assert reasons == [SECOND_REVIEW_MISSING]
    within = [*_merge_comments(merge_history), *unrelated[1:]]
    ok, reasons = _git_gate(_GitApi(merge_history["repo"]), within, head=merge_history["head"], base=merge_history["develop"])
    assert ok is True, reasons


def test_a_second_run_of_the_head_itself_needs_no_carry(merge_history: dict) -> None:
    comments = [
        *_merge_comments(merge_history),
        _run_on(merge_history["head"], second=True, cid=4, created="2026-09-03T00:00:00Z"),
    ]
    api = _GitApi(merge_history["repo"])
    ok, reasons = _git_gate(api, comments, head=merge_history["head"], base=merge_history["develop"])
    assert ok is True, reasons
    assert f"/repos/o/r/compare/{merge_history['reviewed']}...{merge_history['develop']}" not in api.compare_calls


def test_a_markdown_head_keeps_both_runs_without_a_classification(merge_history: dict) -> None:
    repo = merge_history["repo"]
    _git_run(repo, "reset", "-q", "--hard", merge_history["reviewed"])
    head = _git_commit(repo, {"docs/a.md": "Text.\n"}, "2026-09-01T00:00:00Z")
    comments = [*_merge_comments(merge_history, reduced=False), _run_on(head, cid=3, created="2026-09-02T00:00:00Z")]
    api = _GitApi(repo)
    ok, reasons = _git_gate(api, comments, head=head, base=merge_history["start"])
    assert ok is True, reasons
    assert f"/repos/o/r/compare/{merge_history['reviewed']}...{merge_history['start']}" not in api.compare_calls


def test_second_run_heads_are_the_authors_newest_first() -> None:
    from agent_cli.a38_review import _second_run_heads

    second_other = _run_on(OTHER, second=True, cid=2, created="2026-08-03T00:00:00Z")
    second_head = _run_on(HEAD, second=True, cid=3, created="2026-08-04T00:00:00Z")
    again = _run_on(OTHER, second=True, cid=4, created="2026-08-02T00:00:00Z")
    foreign = {**_run_on(BASE, second=True, cid=5, created="2026-08-05T00:00:00Z"), "user": {"id": 11}}
    first = _run_on(BASE, cid=6, created="2026-08-06T00:00:00Z")
    undated = {**_run_on(BASE, second=True, cid=7, created="2026-08-07T00:00:00Z"), "created_at": ""}
    mixed = {**second_other, "body": second_other["body"] + f"\n{LOCAL_CI_BEGIN}\n{LOCAL_CI_END}\n"}
    plain = {**second_other, "body": "no review here"}
    odd_id = {**_run_on(ANCIENT, second=True, cid=8, created="2026-08-01T00:00:00Z"), "id": "x"}
    comments = [second_other, second_head, again, foreign, first, undated, mixed, plain, odd_id, "not a comment"]
    assert _second_run_heads(comments, author_id=10, guard_user_id=99) == [HEAD, OTHER, ANCIENT]
    assert _second_run_heads(comments, author_id=10, guard_user_id=10) == []


def test_first_on_head_at_is_the_oldest_counted_first_run_that_names_the_head() -> None:
    """ADR-655: the local CI run must start after this comment; a newer comment never hides an older one."""
    older = _comment(_body(_pass_payload(lanes=_run("a"))), cid=2, user=10, created="2026-09-02T00:00:00Z")
    newer = _comment(_body(_pass_payload(lanes=_run("a"))), cid=3, user=10, created="2026-09-03T00:00:00Z")
    before_head = _comment(_body(_pass_payload(lanes=_run("a"))), cid=4, user=10, created="2026-08-30T00:00:00Z")
    other_author = _comment(_body(_pass_payload(lanes=_run("a"))), cid=5, user=11, created="2026-09-01T12:00:00Z")
    second = _second_run_comment(_v2_second(blocks_merge=False, defects=0), cid=6, created="2026-09-01T06:00:00Z")
    defects = _comment(
        _body(_pass_payload(lanes=_run("a"), defects=1)), cid=7, user=10, created="2026-09-01T01:00:00Z"
    )
    undated = _comment(_body(_pass_payload(lanes=_run("a"))), cid=8, user=10, created="")
    record: dict = {}
    ok, reasons = _gate(
        _gate_api(), [newer, older, before_head, other_author, second, defects, undated], record=record
    )
    assert ok is True, reasons
    assert record["first_created_at"] == "2026-09-03T00:00:00Z"  # the gate reads the newest
    assert record["first_on_head_at"] == "2026-09-02T00:00:00Z"  # the order check the oldest


def test_first_on_head_at_is_empty_without_a_counted_first_run() -> None:
    record: dict = {}
    _gate(_gate_api(), [], record=record)
    assert record["first_on_head_at"] == ""
    unread: dict = {}
    _gate(_GateApi({BASE: "2026-07-01T00:00:00Z"}), [_first_run_comment()], record=unread)
    assert unread["first_on_head_at"] == ""  # the head commit time cannot be read


@pytest.mark.parametrize(
    "files",
    [
        None,
        "docs/a.md",
        [{"status": "modified"}],
        _markdown_files("a.md") * 300,
    ],
)
def test_unreadable_compare_file_list_fails_closed(files: object) -> None:
    ok, reasons = _gate(_ancestor_api(files), [_ancestor_first_run()])
    assert ok is False
    assert reasons == ["review ancestry unavailable"]


def test_missing_compare_file_list_fails_closed() -> None:
    ok, reasons = _gate(
        _ancestor_api([], files_present=False), [_ancestor_first_run()]
    )
    assert ok is False
    assert reasons == ["review ancestry unavailable"]


def test_ancestor_with_a_non_markdown_change_is_stale() -> None:
    api = _ancestor_api(
        _markdown_files("docs/a.md")
        + [{"status": "modified", "filename": "src/app.py"}]
    )
    ok, reasons = _gate(api, [_ancestor_first_run()])
    assert ok is False
    assert reasons == [
        f"review head {OTHER[:12]} is not the current head {HEAD[:12]}"
    ]


def test_stale_blocking_second_run_neither_blocks_nor_excuses_it() -> None:
    payload = _v2_second(blocks_merge=True, defects=1)
    payload["head"] = OTHER
    stale = _second_run_comment(payload, cid=8, created="2026-09-03T00:00:00Z")
    api = _ancestor_api([{"status": "modified", "filename": "src/app.py"}])
    ok, reasons = _gate(api, [_first_run_comment(), stale])
    assert ok is False
    assert reasons == [
        f"review head {OTHER[:12]} is not the current head {HEAD[:12]}"
    ]
    assert BLOCKING_REVIEW_REASON not in reasons
    excused, excused_reasons = _gate(
        api, [_first_run_comment(), stale], one_review_author=True
    )
    assert excused is True
    assert excused_reasons == []


def test_stale_second_run_does_not_hide_an_older_signal() -> None:
    stale = _ancestor_second_run(
        cid=9, created="2026-09-03T00:00:00Z"
    )
    clear = _second_run_comment(
        _v2_second(blocks_merge=False, defects=0),
        cid=8,
        created="2026-09-02T00:00:00Z",
    )
    ok, reasons = _gate(
        _ancestor_api([{"status": "modified", "filename": "src/app.py"}]),
        [_first_run_comment(), clear, stale],
    )
    assert ok is True
    assert reasons == []


def test_exact_head_second_run_is_the_signal_over_a_newer_stale_one() -> None:
    exact = _second_run_comment(
        _v2_second(blocks_merge=False, defects=0),
        cid=8,
        created="2026-09-02T00:00:00Z",
    )
    stale = _ancestor_second_run(cid=9, created="2026-09-03T00:00:00Z")
    ok, reasons = _gate(
        _ancestor_api([{"status": "modified", "filename": "src/app.py"}]),
        [_first_run_comment(), exact, stale],
    )
    assert ok is True
    assert reasons == []


def test_a_stale_second_run_alone_is_not_a_missing_second_review() -> None:
    stale = _ancestor_second_run(cid=9, created="2026-09-03T00:00:00Z")
    ok, reasons = _gate(
        _ancestor_api([{"status": "modified", "filename": "src/app.py"}]),
        [_first_run_comment(), stale],
    )
    assert ok is False
    assert reasons == [
        f"review head {OTHER[:12]} is not the current head {HEAD[:12]}"
    ]
    assert SECOND_REVIEW_MISSING not in reasons
    assert BLOCKING_REVIEW_REASON not in reasons


def test_unreadable_second_run_ancestry_outranks_stale() -> None:
    broken_head = "c" * 40
    broken = _ancestor_second_run(
        cid=7, created="2026-09-02T00:00:00Z", head=broken_head
    )
    stale = _ancestor_second_run(cid=8, created="2026-09-03T00:00:00Z")
    api = _GateApi(
        {
            BASE: "2026-07-01T00:00:00Z",
            OTHER: "2026-08-01T00:00:00Z",
            broken_head: "2026-08-05T00:00:00Z",
            HEAD: "2026-09-01T00:00:00Z",
        },
        {
            f"/repos/o/r/compare/{OTHER}...{HEAD}": (
                200,
                {
                    "status": "ahead",
                    "ahead_by": 1,
                    "behind_by": 0,
                    "files": [
                        {"status": "modified", "filename": "src/app.py"}
                    ],
                },
                {},
            ),
            f"/repos/o/r/compare/{BASE}...{OTHER}": _ahead(),
            f"/repos/o/r/compare/{broken_head}...{HEAD}": (500, {}, {}),
        },
    )
    ok, reasons = _gate(api, [_first_run_comment(), broken, stale])
    assert ok is False
    assert reasons == ["review ancestry unavailable"]


# -- check_comment: the guard's verdict before posting (FIX-02) -------------------------------------------------------


class _CheckApi(_GateApi):
    """The gate double plus the pull request and its changed files."""

    def __init__(
        self,
        commits: dict[str, str] | None = None,
        compares: dict[str, object] | None = None,
        *,
        pull: object = None,
        files: object = (),
        review_md: int = 404,
    ) -> None:
        super().__init__(
            commits if commits is not None else {BASE: "2026-07-01T00:00:00Z", HEAD: "2026-09-01T00:00:00Z"},
            compares,
        )
        self.pull = pull if pull is not None else (
            200,
            {"head": {"sha": HEAD}, "base": {"sha": BASE}, "user": {"id": 10}},
            {},
        )
        self.files = files
        self.review_md = review_md
        self.paths: list[str] = []

    def request(self, method: str, path: str, **kwargs: object) -> tuple[int, dict, dict]:
        self.paths.append(path)
        if path == "/repos/o/r/pulls/1":
            if isinstance(self.pull, Exception):
                raise self.pull
            return self.pull  # type: ignore[return-value]
        if "/contents/REVIEW.md" in path and self.review_md != 404:
            return self.review_md, {}, {}
        return super().request(method, path, **kwargs)

    def paginate(self, path: str, *, hard_limit: int) -> list[object]:
        assert path == "/repos/o/r/pulls/1/files"
        if isinstance(self.files, Exception):
            raise self.files
        return list(self.files)  # type: ignore[call-overload]


def _check(api: _CheckApi, body: str, *, poster: int = 10, at: str = "2026-09-02T00:00:00Z"):
    from agent_cli.a38_review import check_comment

    return check_comment(api, repo="o/r", number=1, body=body, poster_id=poster, posted_at=at)


def test_check_counts_a_valid_first_run_as_the_guard_does() -> None:
    body = _body(_pass_payload(lanes=_run("a")))
    api = _CheckApi(files=_markdown_files("docs/a.md"))
    check = _check(api, body)
    assert (check.reasons, check.run, check.head, check.signal) == ([], "first", HEAD, None)
    assert check.facts == {"rules_bound": False, "markdown_only": True}
    assert api.paths[0] == "/repos/o/r/pulls/1"
    # the guard selects the same comment once it is posted
    comment = _comment(body, cid=1, user=10, created="2026-09-02T00:00:00Z")
    chosen, reasons = select_review_comment(
        [comment],
        author_id=10,
        guard_user_id=99,
        committed_at="2026-09-01T00:00:00Z",
        head=HEAD,
        markdown_only=True,
        rules_bound=False,
    )
    assert (chosen, reasons) == (comment, [])


def test_check_returns_the_guards_reasons_for_a_broken_first_run() -> None:
    body = _body(_pass_payload(lanes=_run("a"), defects=1))
    check = _check(_CheckApi(), body)
    assert check.run == "first"
    assert "review defects must be 0" in check.reasons
    wrong = _check(_CheckApi(), _body(_pass_payload(head=OTHER, lanes=_run("a"))))
    assert wrong.reasons == [wrong_head_reason(OTHER, HEAD)]


def test_check_requires_the_rules_reminder_when_the_base_has_review_md() -> None:
    body = _body(_pass_payload(lanes=_run("a")))
    bound = _check(_CheckApi(review_md=200), body)
    assert (bound.reasons, bound.facts["rules_bound"]) == ([], True)
    without = body.replace(COMPLIANCE_PROMPT, "Review this change carefully and report every defect.")
    assert without != body
    assert _check(_CheckApi(review_md=404), without).reasons == []
    assert "review prompt must check CONTRIBUTING.md and REVIEW.md read-only" in _check(
        _CheckApi(review_md=200), without
    ).reasons


def test_check_second_runs_need_a_merge_signal() -> None:
    clear = _check(_CheckApi(), _body(_v2_second(blocks_merge=False, defects=0), passes=1))
    assert (clear.reasons, clear.run, clear.signal) == ([], "second", "clear")
    blocking = _check(_CheckApi(), _body(_v2_second(blocks_merge=True, defects=2), passes=1))
    assert (blocking.reasons, blocking.signal) == ([], "blocking")
    broken = _v2_second(blocks_merge=True, defects=0)
    no_count = _check(_CheckApi(), _body(broken, passes=1))
    assert no_count.signal is None
    assert "review blocking defects must be counted" in no_count.reasons
    wrong_payload = _v2_second(blocks_merge=False, defects=0)
    wrong_payload["head"] = OTHER
    wrong = _check(_CheckApi(), _body(wrong_payload, passes=1))
    assert wrong.reasons == [wrong_head_reason(OTHER, HEAD)]


def test_check_second_run_without_any_other_reason_names_the_missing_signal(monkeypatch: pytest.MonkeyPatch) -> None:
    from agent_cli import a38_review

    monkeypatch.setattr(a38_review, "second_run_status", lambda comments, **_kw: "absent")
    check = _check(_CheckApi(), _body(_v2_second(blocks_merge=False, defects=0), passes=1))
    assert check.reasons == [a38_review.NO_SECOND_SIGNAL]


def test_check_second_run_of_an_unreadable_or_stale_ancestor() -> None:
    payload = _v2_second(blocks_merge=False, defects=0)
    payload["head"] = OTHER
    body = _body(payload, passes=1)
    unread = _check(_CheckApi(compares={f"/repos/o/r/compare/{OTHER}...{HEAD}": (500, {}, {})}), body)
    assert unread.reasons == ["review ancestry unavailable"]
    commits = {BASE: "2026-07-01T00:00:00Z", OTHER: "2026-08-01T00:00:00Z", HEAD: "2026-09-01T00:00:00Z"}
    stale_api = _CheckApi(
        commits,
        {
            f"/repos/o/r/compare/{OTHER}...{HEAD}": _ahead([{"status": "modified", "filename": "src/app.py"}]),
            f"/repos/o/r/compare/{BASE}...{OTHER}": _ahead(),
        },
    )
    stale = _check(stale_api, body)
    assert stale.reasons == [f"review head {OTHER[:12]} is not the current head {HEAD[:12]}"]
    covered_api = _CheckApi(
        commits,
        {
            f"/repos/o/r/compare/{OTHER}...{HEAD}": _ahead(_markdown_files("docs/a.md")),
            f"/repos/o/r/compare/{BASE}...{OTHER}": _ahead(),
        },
    )
    assert _check(covered_api, body).signal == "clear"


def test_check_refuses_another_author_and_a_mixed_or_unmarked_comment() -> None:
    body = _body(_pass_payload(lanes=_run("a")))
    other = _check(_CheckApi(), body, poster=11)
    assert other.reasons == ["review comment author is not the pull request author"]
    mixed = _check(_CheckApi(), f"{LOCAL_CI_BEGIN}\nx\n{LOCAL_CI_END}\n" + body)
    assert mixed.reasons == ["local CI report and review record must be separate comments"]
    plain = _check(_CheckApi(), "Looks good.", poster=11)
    assert plain.reasons == [
        "review comment author is not the pull request author",
        "review markers missing or duplicated",
    ]
    assert plain.run == "first"


@pytest.mark.parametrize(
    "pull",
    [
        (404, {}, {}),
        (200, [], {}),
        (200, {"head": {"sha": "x"}, "base": {"sha": BASE}, "user": {"id": 10}}, {}),
        (200, {"head": {"sha": HEAD}, "base": None, "user": {"id": 10}}, {}),
        (200, {"head": {"sha": HEAD}, "base": {"sha": BASE}, "user": {"id": True}}, {}),
        (200, {"head": {"sha": HEAD}, "base": {"sha": BASE}, "user": {"id": 0}}, {}),
        (200, {"head": None, "base": {"sha": BASE}, "user": None}, {}),
        RuntimeError("down"),
    ],
)
def test_check_fails_closed_on_an_unreadable_pull_request(pull: object) -> None:
    check = _check(_CheckApi(pull=pull), _body(_pass_payload(lanes=_run("a"))))
    assert (check.reasons, check.head) == (["pull request unavailable"], "")


def test_check_passes_a_rate_limit_on() -> None:
    from agent_cli.a38_errors import RateLimitError

    limit = RateLimitError("limit", retry_at=None)
    with pytest.raises(RateLimitError):
        _check(_CheckApi(pull=limit), _body(_pass_payload(lanes=_run("a"))))


def test_check_fails_closed_on_unreadable_rules_and_commit_time() -> None:
    body = _body(_pass_payload(lanes=_run("a")))
    assert _check(_CheckApi(review_md=500), body).reasons == ["review rules unavailable"]
    no_time = _CheckApi({BASE: "2026-07-01T00:00:00Z"})
    assert _check(no_time, body).reasons == ["review commit time unavailable"]


@pytest.mark.parametrize("at", ["2026-09-01T00:00:00Z", "2026-08-01T00:00:00Z", "not a time"])
def test_check_refuses_a_comment_not_newer_than_the_head(at: str) -> None:
    check = _check(_CheckApi(), _body(_pass_payload(lanes=_run("a"))), at=at)
    assert check.reasons == ["review comment would not be newer than the head commit"]


def test_check_reads_unreadable_files_as_not_markdown_only() -> None:
    check = _check(_CheckApi(files=RuntimeError("down")), _body(_pass_payload(lanes=_run("a"))))
    assert check.facts["markdown_only"] is False
    assert check.reasons == []
