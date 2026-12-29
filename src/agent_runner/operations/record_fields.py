"""The one table of the records a registration may name (docs/platform/pull-request-records.md; the hub's side is
`agent_hub.operations.review_records.RECORD_TYPES`).

Per kind of record (`KINDS`) the table names the module that builds its clear facts and says whether the hub takes them
now (`field`, `hub_takes`), what the pipeline keeps of the hub's answer for the executor and the result (`kept`) and the
session's sentence of a reason the hub refused it with (`refused`, `message`). The registration takes the facts of every
kind the hub takes (`taken`, `fields`, `agent_runner.operations.register.build`), the pipeline keeps the answer and
words a refusal through it (`kept`, `refusal`, `agent_runner.operations.pipeline`): one path for every kind, and a kind
of a later step adds its line to `KINDS` and nothing else here.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from agent_runner.operations import local_ci_record, notice_record, pull_note, release_record, review_record


@dataclass(frozen=True)
class Kind:
    """One kind of record a registration may name (module docstring). `decision` is the runner's
    `agent_runner.operations.register.Decision`, read by its fields only."""

    name: str
    types: frozenset[str]
    hub_takes: Callable[[Mapping[str, Any] | None], bool]
    field: Callable[[str, Mapping[str, Any]], dict[str, Any]]
    kept: Callable[[Any], dict[str, Any]]
    refused: Callable[[Any], str | None]
    message: Callable[[str], str]
    named: Callable[[Any], Mapping[str, str] | None] | None = None
    """What the hub named beside the reason of a review record, for the kinds worded with it
    (`review_record.message`)."""


REVIEW_READ = "review_read"
"""The kind of a review record's facts towards a hub that decides with the session's read of the pull request."""


def _read_field(op_type: str, params: Mapping[str, Any]) -> dict[str, Any]:
    """`review_record` with the class and `details` (`review_record.read_field`); empty for a verdict without one."""
    found = review_record.field(op_type, params, enabled=True, classes=True)
    return {name: review_record.read_field(facts, None) for name, facts in found.items()}


def _visual_read_field(op_type: str, params: Mapping[str, Any]) -> dict[str, Any]:
    """`visual_record` with `details`; empty for a verdict without `visual`."""
    found = review_record.visual_field(op_type, params, enabled=True)
    return {name: review_record.read_field(facts, None) for name, facts in found.items()}


KINDS: tuple[Kind, ...] = (
    Kind(
        name="review",
        types=frozenset({review_record.TYPE}),
        hub_takes=review_record.hub_takes,
        field=lambda op_type, params: review_record.field(op_type, params, enabled=True),
        kept=lambda decision: review_record.kept(
            decision.review_record,
            decision.record_refused,
            decided=decision.record_decides,
            named=decision.record_named,
        ),
        refused=lambda decision: decision.record_refused,
        message=review_record.message,
        named=lambda decision: decision.record_named,
    ),
    # the auto-merge class a review record confirms: no record of its own, but the review's facts with the class,
    # towards a hub that takes it (`review_record.hub_takes_class`); its field replaces the review's (`fields` takes
    # the later entry of the same key), and the review's line above keeps and words the hub's answer
    Kind(
        name="review_class",
        types=frozenset({review_record.TYPE}),
        hub_takes=review_record.hub_takes_class,
        field=lambda op_type, params: review_record.field(op_type, params, enabled=True, classes=True),
        kept=lambda decision: {},
        refused=lambda decision: None,
        message=review_record.message,
    ),
    # that this runner reads what the answer names (ADR-4405): the review's facts with `details`, towards a hub that
    # takes it; the registration adds the session's read of the pull request (`agent_runner.operations.register.build`)
    Kind(
        name=REVIEW_READ,
        types=frozenset({review_record.TYPE}),
        hub_takes=review_record.hub_takes_read,
        field=_read_field,
        kept=lambda decision: {},
        refused=lambda decision: None,
        message=review_record.message,
    ),
    Kind(
        name="local_ci",
        types=frozenset({local_ci_record.TYPE}),
        hub_takes=local_ci_record.hub_takes,
        field=lambda op_type, params: local_ci_record.field(op_type, params, enabled=True),
        kept=lambda decision: local_ci_record.kept(decision.ci_record, decision.ci_refused, alone=decision.ci_alone),
        refused=lambda decision: decision.ci_refused,
        message=local_ci_record.refusal,
    ),
    Kind(
        name="notice",
        types=notice_record.TYPES,
        hub_takes=notice_record.hub_takes,
        field=lambda op_type, params: notice_record.field(op_type, params, enabled=True),
        kept=lambda decision: notice_record.kept(decision.notice_refused),
        refused=lambda decision: decision.notice_refused,
        message=notice_record.message,
    ),
    Kind(
        name="visual_review",
        types=frozenset({review_record.TYPE, review_record.COMMENT_TYPE}),
        hub_takes=review_record.hub_takes_visual,
        field=lambda op_type, params: review_record.visual_field(op_type, params, enabled=True),
        kept=lambda decision: review_record.kept(
            decision.review_record,
            decision.record_refused,
            decided=decision.record_decides,
            named=decision.record_named,
        ),
        refused=lambda decision: decision.record_refused,
        message=review_record.message,
        named=lambda decision: decision.record_named,
    ),
    # the same of a visual review's facts, whose field it replaces; the visual review's line keeps and words the answer
    Kind(
        name="visual_read",
        types=frozenset({review_record.TYPE}),
        hub_takes=review_record.hub_takes_read,
        field=_visual_read_field,
        kept=lambda decision: {},
        refused=lambda decision: None,
        message=review_record.message,
    ),
    Kind(
        name="release",
        types=frozenset({release_record.TYPE}),
        hub_takes=release_record.hub_takes,
        field=lambda op_type, params: release_record.field(op_type, params, enabled=True),
        kept=lambda decision: release_record.kept(decision.release_record),
        refused=lambda decision: None if decision.release_record is None else decision.release_record.get("refused"),
        message=release_record.message,
    ),
    # a plain comment on a pull request (ADR-2925): no record, but a comment `pull.note` replaces; the hub's refusal
    # (`note_instead`) comes as `review_record` and is worded with it
    Kind(
        name="plain_comment",
        types=frozenset({pull_note.COMMENT_TYPE}),
        hub_takes=pull_note.hub_takes,
        field=pull_note.comment_field,
        kept=lambda decision: {},
        refused=lambda decision: decision.record_refused,
        message=review_record.message,
    ),
)
"""Every kind of record a registration may name, in the order the hub decides them."""


def taken(desired: Mapping[str, Any] | None) -> frozenset[str]:
    """The names of the kinds whose facts the hub takes now, from the device state `desired` (each kind's
    `hub_takes`)."""
    return frozenset(kind.name for kind in KINDS if kind.hub_takes(desired))


def fields(op_type: str, params: Mapping[str, Any], names: frozenset[str]) -> dict[str, Any]:
    """The record fields of a registration of `op_type`: the facts of every kind of `names` (`taken`) that fits it."""
    found: dict[str, Any] = {}
    for kind in KINDS:
        if kind.name in names and op_type in kind.types:
            found.update(kind.field(op_type, params))
    return found


def kept(op_type: str, decision: Any) -> dict[str, Any]:
    """What the pipeline keeps of the hub's answer to the record of an accepted registration of `op_type`, for the
    executor and the result (each kind's `kept`)."""
    found: dict[str, Any] = {}
    for kind in KINDS:
        if op_type in kind.types:
            found.update(kind.kept(decision))
    return found


def refusal(op_type: str, decision: Any) -> str | None:
    """The session's sentence of the record the hub refused a registration of `op_type` for, by its kind; None when
    the hub refused no record."""
    for kind in KINDS:
        reason = kind.refused(decision)
        if reason is not None and op_type in kind.types:
            if kind.named is not None:
                return review_record.message(reason, kind.named(decision))
            return kind.message(reason)
    return None
