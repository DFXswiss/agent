"""The clear facts of a review record the runner names for the hub, and the hub's answer it passes on
(docs/platform/pull-request-records.md, "How a review is recorded").

The parameters of `review.verdict` are sealed for the hub. A session that records its review names the review's facts in
the optional parameter `record` (`contracts/ops/objects.json#/$defs/review_record`): run, complete passes, the model
number of each lane in lane order and the findings in their order. This device decides nothing about a record (rule
E-76): it names those facts in clear beside the sealed parameters, with the repository, the number and the head of the
verdict, and the hub checks and stores them (`agent_hub.operations.review_records`, check H3f).

- `field(op_type, params, enabled=...)`: `review_record` of the registration of a `review.verdict` whose parameters name
  a `record`, only towards a hub that takes it (`hub_takes`, `limits.api` `HUB_API`); empty otherwise. A hub before it
  gets the registration it always got, and the verdict is given as before. The auto-merge class the review confirms
  (`automerge_class` of `record`, one of `bugfix`, `feature_off` and `tests`) goes with the facts only towards a hub
  of `limits.api` `HUB_CLASS` (`hub_takes_class`, the kind `review_class` of `operations.record_fields`); towards an
  older hub the facts go without it.
- `parse(value)` / `parse_refused(value)`: the hub's answer `review_record` - to an accepted registration
  `{accepted: true}` (the record is stored) or `{refused: <reason>}` (the verdict is accepted, but the hub stored no
  record: `not_core`, the review stays a comment; `not_kept`, the session rules say what follows), to a rejection
  `{refused: <reason>}`; any reason of the form `REASON_RE` (a later hub may name one this runner does not know).
  `message(reason)` is the session's sentence, `review_record=<reason>: ...`, with a generic sentence for a reason it
  does not know.
- `kept(stored, reason)` / `result(checked)`: what of an accepted answer the pipeline keeps with the checks, and the
  field `review_record` the verdict's result names from it (`agent_runner.reviews.executors.verdict`), so the session
  reads whether its record was stored.

The visual review as a record (docs/platform/pull-request-records.md, "The visual review as a record"): a
`review.verdict` with the parameter `visual` (ADR-1525) has `visual_record` named instead - the repository, number,
head, the reviewed head, `approved` or `rejected` (the verdict's outcome), the defects, the number of changed baselines
and their digest (`agent_cli.a38_visual.files_digest`; the paths stay sealed) - and a `github.comment` whose text is a
visual review comment has `visual_comment` named (its repository and number), both only toward a hub of `limits.api`
`HUB_VISUAL` (`hub_takes_visual`). The hub's answer `{accepted: true, decides: true}` says that the record alone
counts (switches `records_decide` and `pull_records_visual_review`): the session posts no visual review comment, and
the hub refuses one (`visual_recorded`). A plain comment on a pull request the hub refuses (`note_instead`, ADR-2925,
`agent_runner.operations.pull_note`) is worded here as well.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from agent_cli import a38_visual

TYPE = "review.verdict"
COMMENT_TYPE = "github.comment"
DATA = "review_record"
"""The key of the facts in the registration and of the hub's answer."""
VISUAL_DATA = "visual_record"
"""The key of the facts of a visual review record in the registration."""
COMMENT_DATA = "visual_comment"
"""The key of a visual review comment's pull request in the registration."""
PARAM = "record"
"""The parameter of `review.verdict` that names the facts."""
VISUAL_PARAM = "visual"
"""The parameter of `review.verdict` that names a visual review."""
HUB_API = 12
"""`limits.api` of a hub that takes `review_record`."""
HUB_VISUAL = 13
"""`limits.api` of a hub that takes `visual_record` and `visual_comment` and may answer `decides`."""
HUB_CLASS = 14
"""`limits.api` of a hub that takes `automerge_class` in `review_record`."""
CLASS = "automerge_class"
"""The key of the auto-merge class a review confirms, in `record` and in `review_record`."""
PREFIX = "review_record="
REASON_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")


def _api(desired: Mapping[str, Any] | None) -> int:
    found = None if desired is None else desired.get("limits")
    value = found.get("api") if isinstance(found, Mapping) else None
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def hub_takes(desired: Mapping[str, Any] | None) -> bool:
    """The hub takes `review_record` in a registration (`limits.api` `HUB_API` or more)."""
    return _api(desired) >= HUB_API


def hub_takes_visual(desired: Mapping[str, Any] | None) -> bool:
    """The hub takes `visual_record` and `visual_comment` in a registration (`limits.api` `HUB_VISUAL` or more)."""
    return _api(desired) >= HUB_VISUAL


def hub_takes_class(desired: Mapping[str, Any] | None) -> bool:
    """The hub takes `automerge_class` in `review_record` (`limits.api` `HUB_CLASS` or more)."""
    return _api(desired) >= HUB_CLASS


def _changes(visual: Mapping[str, Any]) -> list[a38_visual.Change]:
    return [
        a38_visual.Change(str(item["status"]), str(item["path"]), str(item["sha"]), str(item.get("previous", "")))
        for item in visual["files"]
    ]


def visual_field(op_type: str, params: Mapping[str, Any], *, enabled: bool) -> dict[str, Any]:
    """`visual_record` of a checked `review.verdict` with `visual`, or `visual_comment` of a checked `github.comment`
    whose text is a visual review comment (`a38_visual.parse_record` reads it), towards a hub that takes them
    (`enabled`, `hub_takes_visual`; module docstring); empty otherwise. The digest is computed here from the sealed
    list of baselines, so the hub never sees a path."""
    if not enabled:
        return {}
    if op_type == COMMENT_TYPE:
        if a38_visual.parse_record(params.get("body")) is None:
            return {}
        return {COMMENT_DATA: {"repo": str(params["repo"]), "number": int(params["number"])}}
    visual = params.get(VISUAL_PARAM)
    if op_type != TYPE or not isinstance(visual, Mapping):
        return {}
    changes = _changes(visual)
    return {
        VISUAL_DATA: {
            "repo": str(params["repo"]),
            "number": int(params["number"]),
            "head_sha": str(params["head_sha"]).lower(),
            "base_sha": str(visual["base_sha"]).lower(),
            "result": "approved" if params["outcome"] == "passed" else "rejected",
            "defects": int(visual["defects"]),
            "files": len(changes),
            "digest": a38_visual.files_digest(changes),
        }
    }


def field(
    op_type: str, params: Mapping[str, Any], *, enabled: bool, visual: bool = False, classes: bool = False
) -> dict[str, Any]:
    """`review_record` of a checked `review.verdict` with `record` towards a hub that takes it (`enabled`; module
    docstring), or the facts of a visual review towards a hub that takes them (`visual`, `visual_field`); empty
    otherwise and for every other type. The facts are the checked parameters (`checks.TYPES`), carried in their order;
    the head in lower case, as the hub keeps it. The auto-merge class the record names (`CLASS`) is carried only
    towards a hub that takes it (`classes`, `hub_takes_class`); a record without one names none, and the hub stores
    none."""
    found = visual_field(op_type, params, enabled=visual)
    if found:
        return found
    record = params.get(PARAM)
    if not enabled or op_type != TYPE or not isinstance(record, Mapping):
        return {}
    findings = []
    for finding in record.get("findings") or ():
        item = {"class": finding["class"]}
        for name in ("harm", "reopens"):
            if name in finding:
                item[name] = finding[name]
        findings.append(item)
    facts: dict[str, Any] = {
        "repo": str(params["repo"]),
        "number": int(params["number"]),
        "head_sha": str(params["head_sha"]).lower(),
        "run": int(record["run"]),
        "passes": int(record["passes"]),
        "models": [str(model) for model in record["models"]],
        "findings": findings,
    }
    if classes and CLASS in record:
        facts[CLASS] = str(record[CLASS])
    return {DATA: facts}


REFUSED_SENTENCES: Mapping[str, str] = {
    "not_core": (
        "The verdict is recorded, but the hub keeps no row of the pull requests of this repository, so it stored no"
        " review record of it; the review stays a comment."
    ),
    "review_facts": "The run, the complete passes or the model numbers of the lanes are not within the hub's limits.",
    "findings_limit": "A review record names at most 50 findings.",
    "harm_missing": (
        "A merge blocker names what gets worse after the merge, from the closed list: build, regression, security,"
        " data, money, rule or false_rule."
    ),
    "finding": (
        "A finding has one class of merge_blocker, task_todo and hint; only a merge blocker names a harm, and only a"
        " task_todo the done to-do it finds not done, each at most once."
    ),
    "not_kept": (
        "The verdict is recorded, but the hub keeps no row of this pull request yet, so it stored no review record;"
        " the session rules say what follows."
    ),
    "stale_head": "The pull request's head moved; a review record names exactly the head the hub keeps.",
    "not_reviewer": "This session's task has no link of this pull request, so it does not review it.",
    "no_change_yet": (
        "The head changes no file against its base, so there is nothing to review: push the change first, then review"
        " the new head."
    ),
    "review_recorded": "A review record of this run exists for this head already; a newer head needs its own.",
    "open_todos_limit": "The task's list of to-dos is full (200 open to-dos).",
    "visual_facts": (
        "A visual review names another head as the reviewed head, no defect when it passes and at least one when it"
        " rejects, at most 50 defects and 1 to 100 changed baselines."
    ),
    "visual_recorded": (
        "The visual review record decides for this repository: post no visual review comment, the verdict with visual"
        " is the visual review."
    ),
    "note_instead": (
        "The notes about a pull request of this repository are kept in agent, not on GitHub: write it with pull.note"
        " (repo, number, class, text); it reaches the responsible task and is shown on the pull request's page."
    ),
}
"""The hub's reasons of H3f (`review_record: {refused}`) with their sentences: `not_core` and `not_kept` with an
accepted verdict, every other one with its rejection."""
UNKNOWN_SENTENCE = "The hub stored no review record of this verdict."


def message(reason: str) -> str:
    """`review_record=<reason>: <sentence>` (module docstring); the generic `UNKNOWN_SENTENCE` for a reason this runner
    does not know (`parse` and `parse_refused` take only reasons of the form `REASON_RE`)."""
    return f"{PREFIX}{reason}: {REFUSED_SENTENCES.get(reason, UNKNOWN_SENTENCE)}"


def parse(value: object) -> tuple[bool, str | None]:
    """The field of an accepted answer: `(True, None)` for a stored record (`{accepted: true}`), `(False, reason)` for
    a verdict accepted without one (`{refused}`), `(False, None)` when the answer names none; `ValueError` otherwise."""
    if value is None:
        return False, None
    if _accepted(value):
        return True, None
    return False, parse_refused(value)


def _accepted(value: object) -> bool:
    """`{accepted: true}`, or `{accepted: true, decides: true}` of a visual review record the record alone counts
    for."""
    if not isinstance(value, Mapping) or value.get("accepted") is not True:
        return False
    return set(value) == {"accepted"} or (set(value) == {"accepted", "decides"} and value["decides"] is True)


def decides(value: object) -> bool:
    """Whether an accepted answer says that the visual review record alone counts (`{accepted: true, decides: true}`,
    switches `records_decide` and `pull_records_visual_review`): the session then posts no visual review comment."""
    return _accepted(value) and isinstance(value, Mapping) and value.get("decides") is True


def parse_refused(value: object) -> str | None:
    """The reason of an answer's `review_record` (`{refused}`), None when absent; `ValueError` otherwise."""
    if value is None:
        return None
    reason = value.get("refused") if isinstance(value, Mapping) and set(value) == {"refused"} else None
    if not isinstance(reason, str) or not REASON_RE.fullmatch(reason):
        raise ValueError("decision")
    return reason


def kept(stored: bool, reason: str | None, *, decided: bool = False) -> dict[str, Any]:
    """What of an accepted answer of a `review.verdict` the pipeline keeps with the checks (`DATA`): the stored record
    (with `decides` when the record alone counts, `decided`) or the reason the hub stored none; empty when the answer
    named neither."""
    if stored:
        return {DATA: {"accepted": True, "decides": True} if decided else {"accepted": True}}
    if reason is not None:
        return {DATA: {"refused": reason}}
    return {}


def result(checked: Mapping[str, Any] | None) -> dict[str, Any]:
    """The field `review_record` of the verdict's result (`contracts/ops/objects.json` `result_review_verdict`) from
    what the pipeline kept (`kept`): `{accepted: true}`, or `{refused, message}` with the session's sentence; empty when
    nothing was kept or the kept value is out of form."""
    found = (checked or {}).get(DATA)
    try:
        stored, reason = parse(found)
    except ValueError:
        return {}
    if stored:
        return {DATA: {"accepted": True, "decides": True} if decides(found) else {"accepted": True}}
    if reason is not None:
        return {DATA: {"refused": reason, "message": message(reason)}}
    return {}
