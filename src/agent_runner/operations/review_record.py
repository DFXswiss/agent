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
- `read_field(facts, found)`: towards a hub of `limits.api` `HUB_READ` (`hub_takes_read`, the kind `review_read`) the
  facts also say that this runner reads what the answer names (`details`), and they name the newest
  `github.get_pull_request` of the pull request by the session's task on this device with the head it showed (`read`,
  `operations.records.pull_read`). The hub decides with them whether its kept head lags behind (ADR-4405).
- `parse(value)` / `parse_refused(value)`: the hub's answer `review_record` - to an accepted registration
  `{accepted: true}` (the record is stored) or `{refused: <reason>}` (the verdict is accepted, but the hub stored no
  record: `not_core`, the review stays a comment; `other_task`, the record is given by the row's task or an admin's
  task; `not_kept`, the session rules say what follows), to a rejection `{refused: <reason>}`; any reason
  of the form `REASON_RE` (a later hub may name one this runner does not know). Beside
  a reason the hub names the head it keeps (`head_sha`) and the task the pull request belongs to
  (`task_id`), read by `names(value)`. `message(reason, named)` is the session's sentence,
  `review_record=<reason>: ...`, with a generic sentence for a reason it does not know. A record stored for a head the
  hub does not keep yet comes as `{accepted: true, counts: false, head_sha}` with the head it keeps; the session reads
  what makes it count (`UNCOUNTED`).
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
HUB_READ = 21
"""`limits.api` of a hub that takes `read` and `details` in `review_record`."""
CLASS = "automerge_class"
"""The key of the auto-merge class a review confirms, in `record` and in `review_record`."""
PREFIX = "review_record="
REASON_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
NAMED: Mapping[str, re.Pattern[str]] = {
    "head_sha": re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?"),
    "task_id": re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}"),
}
"""What the hub may name beside a reason, with its form (`names`)."""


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


def hub_takes_read(desired: Mapping[str, Any] | None) -> bool:
    """The hub takes `read` and `details` in `review_record`, and `details` in `visual_record` (`limits.api` `HUB_READ`
    or more)."""
    return _api(desired) >= HUB_READ


def read_field(facts: Mapping[str, Any], found: tuple[str, str] | None) -> dict[str, Any]:
    """The facts of a review record towards a hub of `HUB_READ` (module docstring): `details`, and `read` when the
    session's task read the pull request on this device (`found`: that operation and the head it showed)."""
    read = {} if found is None else {"read": {"operation_id": found[0], "head_sha": found[1]}}
    return {**facts, "details": True, **read}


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
        "The verdict is recorded, but the hub keeps no row of this pull request, so it stored no review record: its"
        " repository is read for the overview only, or no task has created, pushed to or rebased the pull request"
        " through the platform yet. The review stays a comment: post it with github.comment and a38_review."
    ),
    "other_task": (
        "The verdict is recorded, but the pull request belongs to {task}, so the hub stored no review record. Its"
        " records come from the sessions of that task and of a task of an organization admin: have a session of that"
        " task give the verdict; a push or rebase of the pull request by this task moves it to this one. Where the"
        " records of the platform decide, no review comment takes the record's place."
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
    "stale_head": (
        "The hub keeps {head} of this pull request, read from GitHub after your verdict came, and the verdict names"
        " another one. Read the pull request with github.get_pull_request: review the head it names; if that is the"
        " verdict's, give the verdict again."
    ),
    "not_reviewer": (
        "This session's task has no link of this pull request, so it does not review it. Read it once with"
        " github.get_pull_request, which links it to the task, then give the verdict again."
    ),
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
"""The hub's reasons of H3f (`review_record: {refused}`) with their sentences: `not_core`, `not_kept` and `other_task`
with an accepted verdict, every other one with its rejection. `{task}` and `{head}` are what the hub names beside the
reason (`message`)."""
UNKNOWN_SENTENCE = "The hub stored no review record of this verdict."
UNCOUNTED = (
    "not_counted: The record is stored, but the hub keeps the head {head} of this pull request, so the record counts"
    " for nothing yet: no Ready or merge reads it, and no check starts by it. It counts by itself once the hub keeps"
    " the verdict's head, at its next read of GitHub or the next push through the platform, unless the hub would refuse"
    " the same verdict then. In a repository the hub cannot read, wait until five minutes after the last push of the"
    " pull request, read it with github.get_pull_request, and if that shows the verdict's head, give the same verdict"
    " once more: that makes this record count."
)
"""The session's sentence of a record stored for a head the hub does not keep yet, with the head it keeps."""


def message(reason: str, named: Mapping[str, str] | None = None) -> str:
    """`review_record=<reason>: <sentence>` (module docstring) with the task and the head the hub `named`, or a neutral
    word where it named none; the generic `UNKNOWN_SENTENCE` for a reason this runner does not know (`parse` and
    `parse_refused` take only reasons of the form `REASON_RE`)."""
    given = named or {}
    task = f"the task {given['task_id']}" if "task_id" in given else "another task"
    head = f"the head {given['head_sha']}" if "head_sha" in given else "another head"
    sentence = REFUSED_SENTENCES.get(reason, UNKNOWN_SENTENCE)
    return f"{PREFIX}{reason}: {sentence.replace('{task}', task).replace('{head}', head)}"


def parse(value: object) -> tuple[bool, str | None]:
    """The field of an accepted answer: `(True, None)` for a stored record (`{accepted: true}`), `(False, reason)` for
    a verdict accepted without one (`{refused}`), `(False, None)` when the answer names none; `ValueError` otherwise."""
    if value is None:
        return False, None
    if _accepted(value):
        return True, None
    return False, parse_refused(value)


def _accepted(value: object) -> bool:
    """`{accepted: true}`, with `decides: true` for a visual review record that alone counts, and with `counts: false`
    and `head_sha` for a record of a head the hub does not keep yet."""
    if not isinstance(value, Mapping) or value.get("accepted") is not True:
        return False
    beside = set(value) - {"accepted"}
    if "decides" in beside and value["decides"] is not True:
        return False
    beside -= {"decides"}
    if not beside:
        return True
    head = value.get("head_sha")
    formed = isinstance(head, str) and NAMED["head_sha"].fullmatch(head) is not None
    return beside == {"counts", "head_sha"} and value["counts"] is False and formed


def decides(value: object) -> bool:
    """Whether an accepted answer says that the visual review record alone counts (`{accepted: true, decides: true}`,
    switches `records_decide` and `pull_records_visual_review`): the session then posts no visual review comment."""
    return _accepted(value) and isinstance(value, Mapping) and value.get("decides") is True


def parse_refused(value: object) -> str | None:
    """The reason of an answer's `review_record` (`{refused}`, with what the hub names beside it, `NAMED`), None when
    absent; `ValueError` otherwise."""
    if value is None:
        return None
    reason = value.get("refused") if isinstance(value, Mapping) else None
    if not isinstance(value, Mapping) or not isinstance(reason, str) or not REASON_RE.fullmatch(reason):
        raise ValueError("decision")
    for name in set(value) - {"refused"}:
        given = value[name]
        if name not in NAMED or not isinstance(given, str) or not NAMED[name].fullmatch(given):
            raise ValueError("decision")
    return reason


def names(value: object) -> dict[str, str]:
    """What the hub named beside the reason of a parsed answer, or beside a stored record that does not count yet
    (`NAMED`), empty without."""
    return {name: str(value[name]) for name in NAMED if name in value} if isinstance(value, Mapping) else {}


def kept(
    stored: bool, reason: str | None, *, decided: bool = False, named: Mapping[str, str] | None = None
) -> dict[str, Any]:
    """What of an accepted answer of a `review.verdict` the pipeline keeps with the checks (`DATA`): the stored record
    (with `decides` when the record alone counts, `decided`, and with `counts` false and the head the hub keeps when it
    `named` one) or the reason the hub stored none with what it `named` beside it; empty when the answer named
    neither."""
    if stored:
        return {DATA: _stored(decided, (named or {}).get("head_sha"))}
    if reason is not None:
        return {DATA: {"refused": reason, **(named or {})}}
    return {}


def _stored(decided: bool, head: str | None) -> dict[str, Any]:
    """The answer of a stored record: `decides` when it alone counts, and `counts` false with the `head` the hub keeps
    while it keeps another one than the verdict's."""
    found: dict[str, Any] = {"accepted": True}
    if decided:
        found["decides"] = True
    return found if head is None else {**found, "counts": False, "head_sha": head}


def result(checked: Mapping[str, Any] | None) -> dict[str, Any]:
    """The field `review_record` of the verdict's result (`contracts/ops/objects.json` `result_review_verdict`) from
    what the pipeline kept (`kept`): `{accepted: true}`, with a sentence that names the next step (`UNCOUNTED`) while
    the record does not count yet, or `{refused, message}` with the session's sentence; empty when nothing was kept or
    the kept value is out of form."""
    found = (checked or {}).get(DATA)
    try:
        stored, reason = parse(found)
    except ValueError:
        return {}
    if stored:
        head = names(found).get("head_sha")
        said = {} if head is None else {"message": f"{PREFIX}{UNCOUNTED.replace('{head}', head)}"}
        return {DATA: {**_stored(decides(found), head), **said}}
    if reason is not None:
        return {DATA: {"refused": reason, "message": message(reason, names(found))}}
    return {}
