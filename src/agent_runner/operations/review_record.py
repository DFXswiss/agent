"""The clear facts of a review record the runner names for the hub, and the hub's answer it passes on
(docs/platform/pull-request-records.md, "How a review is recorded").

The parameters of `review.verdict` are sealed for the hub. A session that records its review names the review's facts in
the optional parameter `record` (`contracts/ops/objects.json#/$defs/review_record`): run, complete passes, the model
number of each lane in lane order and the findings in their order. This device decides nothing about a record (rule
E-76): it names those facts in clear beside the sealed parameters, with the repository, the number and the head of the
verdict, and the hub checks and stores them (`agent_hub.operations.review_records`, check H3f).

- `field(op_type, params, enabled=...)`: `review_record` of the registration of a `review.verdict` whose parameters name
  a `record`, only towards a hub that takes it (`hub_takes`, `limits.api` `HUB_API`); empty otherwise. A hub before it
  gets the registration it always got, and the verdict is given as before.
- `parse(value)` / `parse_refused(value)`: the hub's answer `review_record` - `{accepted: true}` or, with a rejection,
  `{refused: <reason>}`, any reason of the form `REASON_RE` (a later hub may name one this runner does not know) -;
  `message(reason)` is the session's sentence of a refusal, `review_record=<reason>: ...`, with a generic sentence for
  a reason it does not know.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

TYPE = "review.verdict"
DATA = "review_record"
"""The key of the facts in the registration and of the hub's answer."""
PARAM = "record"
"""The parameter of `review.verdict` that names the facts."""
HUB_API = 11
"""`limits.api` of a hub that takes `review_record`."""
PREFIX = "review_record="
REASON_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")


def hub_takes(desired: Mapping[str, Any] | None) -> bool:
    """The hub takes `review_record` in a registration (`limits.api` `HUB_API` or more)."""
    found = None if desired is None else desired.get("limits")
    value = found.get("api") if isinstance(found, Mapping) else None
    return isinstance(value, int) and not isinstance(value, bool) and value >= HUB_API


def field(op_type: str, params: Mapping[str, Any], *, enabled: bool) -> dict[str, Any]:
    """`review_record` of a checked `review.verdict` with `record` towards a hub that takes it (`enabled`; module
    docstring); empty otherwise and for every other type. The facts are the checked parameters (`checks.TYPES`), carried
    in their order; the head in lower case, as the hub keeps it."""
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
    return {
        DATA: {
            "repo": str(params["repo"]),
            "number": int(params["number"]),
            "head_sha": str(params["head_sha"]).lower(),
            "run": int(record["run"]),
            "passes": int(record["passes"]),
            "models": [str(model) for model in record["models"]],
            "findings": findings,
        }
    }


REFUSED_SENTENCES: Mapping[str, str] = {
    "not_core": (
        "The hub keeps no row of the pull requests of this repository, so it stores no review record of it; the review"
        " stays a comment."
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
    "not_kept": "The hub keeps no row of this pull request yet; read it again and record the review then.",
    "stale_head": "The pull request's head moved; a review record names exactly the head the hub keeps.",
    "not_reviewer": "This session's task has no link of this pull request, so it does not review it.",
    "review_recorded": "A review record of this run exists for this head already; a newer head needs its own.",
    "open_todos_limit": "The task's list of to-dos is full (200 open to-dos).",
    "replayed": "The hub refused this record before; read the pull request again and give the verdict anew.",
}
"""The hub's reasons of a refusal of H3f (`review_record: {refused}`) with their sentences."""
UNKNOWN_SENTENCE = "The hub refused to store this review record; nothing was stored."


def message(reason: str | None) -> str:
    """`review_record=<reason>: <sentence>` of a refusal (module docstring); `replayed` for an answer without a reason,
    the generic `UNKNOWN_SENTENCE` for a reason of the form this runner does not know."""
    if reason is None or not REASON_RE.fullmatch(reason):
        return f"{PREFIX}replayed: {REFUSED_SENTENCES['replayed']}"
    return f"{PREFIX}{reason}: {REFUSED_SENTENCES.get(reason, UNKNOWN_SENTENCE)}"


def parse(value: object) -> bool:
    """The hub stored the record (`{accepted: true}`); False when the answer names none, `ValueError` otherwise."""
    if value is None:
        return False
    if not isinstance(value, Mapping) or set(value) != {"accepted"} or value["accepted"] is not True:
        raise ValueError("decision")
    return True


def parse_refused(value: object) -> str | None:
    """The reason of a rejected answer's `review_record` (`{refused}`), None when absent; `ValueError` otherwise."""
    if value is None:
        return None
    reason = value.get("refused") if isinstance(value, Mapping) and set(value) == {"refused"} else None
    if not isinstance(reason, str) or not REASON_RE.fullmatch(reason):
        raise ValueError("decision")
    return reason
