"""The A38 review rule of every merge for auto-merge (ADR-1316 P5, ADR-1153): a copy of the decisions of
`agent_runner.github.review_rule` (`review1_of`, `model_named`, `review2_of` with `_counted`, `code`, `refusal_text`,
`report`, the base's requirement of `requirement` as `requirement_of`) with the two reason tests of
`agent_cli.a38_review` it calls (`is_stale_review_reason`, `is_wrong_head_reason`); the review block is read by the
hub's own copy of the guard's parser (`agent_hub.pulls.a38_reviews.parse_review_block`, ADR-1137 section 5). The
device's words are kept and compared with it by `tests/platform/hub/automerge/rules/test_review_parity.py`.

At exactly the merged head a Review 1 comment and a Review 2 comment exist and both name that head (or a head the
visual baseline carry of ADR-1525 keeps for it, `carried`); Review 2 has the
integer defects 0 and, where the base names a model, that model on every pass lane. `one_review_authors` waives nothing
for a merge. The selection of the comments (the guard's first run and newest second run) is the caller's; this module
judges what it selected.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Protocol

from agent_hub.pulls.a38_reviews import ReviewError, parse_review_block

OK, MISSING, STALE, UNREAD = "ok", "missing", "stale", "unread"
CLEAN, DEFECTS, MODEL = "clean", "defects", "model"
NONE = "none"
ANCESTRY_UNAVAILABLE = "review ancestry unavailable"
V2 = "a38-review/v2"
PASSING = frozenset({CLEAN})
CODES: Mapping[str, str] = {
    "review_unreadable": "The A38 review comments of the head could not be read; try again.",
    "review1_missing": "Review 1 of this head is missing: post the Review 1 comment for exactly this head.",
    "review_head_mismatch": (
        "The review comment names an older head with code changes after it, or a head that is not this pull"
        " request: post the review again for exactly this head."
    ),
    "review2_missing": (
        "Review 2 of this head is missing: post the Review 2 comment for exactly this head (one_review_authors of"
        " .github/pr-guard.json does not waive Review 2 for a merge)."
    ),
    "review2_defects": "Review 2 of this head found defects: fix every one, then post Review 2 again for the new head.",
    "review2_model": (
        "Review 2 of this head does not name the model the rules of its base name ({model}) on pass lanes: it ran with"
        " another model, or it is an n_a review, whose lanes name no model. Run Review 2 with that model and post it"
        " with pass lanes for exactly this head."
    ),
}
"""The refusal codes in the order they are checked, with their sentence."""
PREFIX = "review_rule="
_STALE_REVIEW_REASON = re.compile(r"^review head ([0-9a-f]{12}) is not the current head ([0-9a-f]{12})$")
WRONG_HEAD_REASON = "review head does not match the pull request"
_WRONG_HEAD_REASON = re.compile(
    r"^review head does not match the pull request \(review head ([0-9a-f]{12}), current head ([0-9a-f]{12})\)$"
)


@dataclass(frozen=True)
class Requirement:
    """The base asks for A38 reviews; `model` is the model number Review 2 must name (None: any); `fallback` the model
    it may name instead for a pull request whose task fell back (ADR-1882 amendment of 2026-12-23)."""

    model: str | None = None
    fallback: str | None = None


@dataclass(frozen=True)
class Reviews:
    """The review facts of one head."""

    review1: str
    review2: str
    first: Mapping[str, Any] | None = None
    second: Mapping[str, Any] | None = None


UNREAD_FACTS = Reviews(UNREAD, UNREAD)


class Base(Protocol):
    """A base of the approval policy's rule (`approval_policy` of the device): its reviews, Review 2's model and the
    preferred one with its program (ADR-1882)."""

    @property
    def reviews(self) -> str: ...

    @property
    def review2_model(self) -> str | None: ...

    @property
    def review2_preferred(self) -> str | None: ...

    @property
    def review2_program(self) -> str | None: ...


def is_stale_review_reason(reason: object) -> bool:
    """The guard's forced reason of an ancestor head with non-markdown changes (`a38_review.is_stale_review_reason`)."""
    return isinstance(reason, str) and _STALE_REVIEW_REASON.fullmatch(reason) is not None


def is_wrong_head_reason(reason: object) -> bool:
    """The guard's wrong-head reason, with or without the two heads (`a38_review.is_wrong_head_reason`)."""
    return isinstance(reason, str) and (reason == WRONG_HEAD_REASON or _WRONG_HEAD_REASON.fullmatch(reason) is not None)


def review1_of(first: Mapping[str, Any] | None, reasons: list[str]) -> str:
    """`review1` of the guard's choice of the first run and its reasons."""
    if first is not None:
        return OK
    if ANCESTRY_UNAVAILABLE in reasons:
        return UNREAD
    if any(is_stale_review_reason(reason) or is_wrong_head_reason(reason) for reason in reasons):
        return STALE
    return MISSING


def model_named(payload: Mapping[str, Any], model: str) -> bool:
    """Whether every pass lane of the review block names `model` as its model number (schema `a38-review/v2`)."""
    if payload.get("schema") != V2:
        return False
    lanes = payload.get("lanes")
    found = lanes if isinstance(lanes, list) else []
    passes = [lane for lane in found if isinstance(lane, Mapping) and lane.get("result") == "pass"]
    return bool(passes) and all(lane.get("model_number") == model for lane in passes)


def models_named(payload: Mapping[str, Any], model: str, fallback: str | None = None) -> bool:
    """Whether every pass lane names `model`, or every pass lane names `fallback` (ADR-1882 amendment of 2026-12-23: a
    pull request whose task fell back); lanes of the two models mixed never count (ADR-1882 decision 1)."""
    return model_named(payload, model) or (fallback is not None and model_named(payload, fallback))


def review2_of(
    status: str,
    second: Mapping[str, Any] | None,
    model: str | None,
    *,
    head: str,
    carried: frozenset[str] = frozenset(),
    fallback: str | None = None,
) -> str:
    """`review2` of the guard's choice of the newest second run for a merge of `head` (no waiver; exactly the merged
    head, or a head of `carried` whose reviews the visual baseline carry keeps for it, ADR-1525); `fallback` the model
    a Review 2 may name instead of `model` for a pull request whose task fell back (ADR-1882 amendment of 2026-12-23,
    `policy.fallback_of`)."""
    if status == "clear" and second is not None:
        return _counted(second, model, head, carried, fallback)
    if status == "absent":
        return MISSING
    if status == ANCESTRY_UNAVAILABLE:
        return UNREAD
    if is_stale_review_reason(status):
        return STALE
    return DEFECTS if status == "blocking" else MISSING


def _counted(
    second: Mapping[str, Any],
    model: str | None,
    head: str,
    carried: frozenset[str] = frozenset(),
    fallback: str | None = None,
) -> str:
    """`review2` of a second run the guard counts as clear for a merge of `head`: its model (`model`, or `fallback` for
    a pull request whose task fell back), its defects, its head (`head` itself or a head of `carried`)."""
    try:
        payload = parse_review_block(str(second.get("body") or ""))
    except ReviewError:
        return MISSING
    if model is not None and not models_named(payload, model, fallback):
        return MODEL
    defects, named = payload.get("defects"), payload.get("head")
    if isinstance(defects, bool | float):
        return MISSING
    if defects != 0:
        return DEFECTS
    if not isinstance(named, str):
        return MISSING
    return CLEAN if named.lower() == head.lower() or named.lower() in carried else STALE


def code(reviews: Reviews) -> str | None:
    """The refusal code of the facts, None when the reviews let the head merge."""
    if UNREAD in (reviews.review1, reviews.review2):
        return "review_unreadable"
    if reviews.review1 != OK:
        return "review1_missing" if reviews.review1 == MISSING else "review_head_mismatch"
    if reviews.review2 in PASSING:
        return None
    found = {STALE: "review_head_mismatch", DEFECTS: "review2_defects", MODEL: "review2_model"}
    return found.get(reviews.review2, "review2_missing")


def refusal_text(found: str, model: str | None = None) -> str:
    """`review_rule=<code>: <sentence>` of a code of `CODES`."""
    return f"{PREFIX}{found}: " + CODES[found].format(model=model or "-")


def requirement_of(serves: bool, override: Base | None, central: Base | None) -> Requirement | None:
    """Whether a merge into the base needs the A38 reviews (`review_rule.requirement` without its reads): None for a
    repository the policy does not serve; the base of the repository's override, else the central one (an override that
    leaves the base out narrows the bases, never the reviews); None unless that base asks for `a38` reviews. Its model
    is the hub's decision (`policy.decide`, ADR-1882 as amended by ADR-1932 section 2) - the one the device's original
    takes from the device state -, never the base's `review2_model` as it stands while a preferred model is in effect
    (`policy.in_effect`: its program accepted and every device the hub gives gate work taking the decision)."""
    from agent_hub.automerge.rules import policy  # noqa: PLC0415 - the policy module reads the GitHub app's errors

    if not serves:
        return None
    base = override if override is not None else central
    if base is None or base.reviews != "a38":
        return None
    return Requirement(policy.decide(base)[0])


def report(reviews: Reviews) -> dict[str, str]:
    """The two words of the facts, never a comment."""
    return {"review1": reviews.review1, "review2": reviews.review2}
