"""The clear facts of a release record the runner names for the hub, and the hub's answer it carries out
(docs/platform/pull-request-records.md, kind `release`).

The parameters of `github.comment` are sealed for the hub. A session that gives the release review or the security
review of a release pull request's head names its facts in the optional parameter `release_record`
(`contracts/ops/objects.json#/$defs/release_record`): the head, the type, the outcome and the count of findings. This
device decides nothing about a record (rule E-76): it names those facts in clear beside the sealed parameters, with the
repository and the number of the comment, and the hub checks and stores them (`agent_hub.operations.release_records`,
check H3f).

- `hub_takes(desired)`: the hub publishes `limits.release_record` exactly true (its switches `pull_records` and
  `pull_records_release` are on); with either off, and toward a hub before it, the registration names nothing more and
  the comment is posted as before.
- `field(op_type, params, enabled=...)`: `release_record` of the registration of a `github.comment` whose parameters
  name it, only towards a hub that takes it; empty otherwise, and for an A38 review comment (`a38_review`), which is
  never a release record and is always posted.
- `parse(value)`: the hub's answer `release_record` - to an accepted registration `{accepted: true, post: <bool>}` or
  `{refused: <reason>}` (`not_core`, `not_kept`: the comment is posted as without it), to a rejection
  `{refused: <reason>}` (among them `not_synced`: the hub has not read the pull request yet while the record alone
  counts, so nothing is posted and the session repeats the comment); any reason of the form `REASON_RE`.
  `message(reason)` is the session's sentence, `release_record=<reason>: ...`.
- `kept(answer)` / `posts(checked)` / `result(checked)`: what of an accepted answer the pipeline keeps with the checks,
  whether the executor posts the comment (false only for a record the hub stored while `records_decide` is on: the
  record alone counts) and the field `release_record` of the comment's result.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

TYPE = "github.comment"
DATA = "release_record"
"""The key of the facts in the parameters, in the registration and of the hub's answer."""
LIMIT = "release_record"
"""The flag of `limits` in the hub's device state (`contracts/api/device-state.response.json`)."""
PREFIX = "release_record="
REASON_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")


def hub_takes(desired: Mapping[str, Any] | None) -> bool:
    """The hub takes `release_record` in a registration (`limits.release_record` exactly true)."""
    found = None if desired is None else desired.get("limits")
    return isinstance(found, Mapping) and found.get(LIMIT) is True


def field(op_type: str, params: Mapping[str, Any], *, enabled: bool) -> dict[str, Any]:
    """`release_record` of a checked `github.comment` towards a hub that takes it (`enabled`; module docstring); empty
    otherwise. The facts are the checked parameters (`checks.RELEASE_RECORD`); the head in lower case, as the hub keeps
    it."""
    facts = params.get(DATA)
    if not enabled or op_type != TYPE or not isinstance(facts, Mapping) or params.get("a38_review") is True:
        return {}
    return {
        DATA: {
            "repo": str(params["repo"]),
            "number": int(params["number"]),
            "head_sha": str(facts["head_sha"]).lower(),
            "type": str(facts["type"]),
            "outcome": str(facts["outcome"]),
            "findings": int(facts["findings"]),
        }
    }


REFUSED_SENTENCES: Mapping[str, str] = {
    "not_core": (
        "The comment is posted, but the hub keeps no row of the pull requests of this repository, so it stored no"
        " release record of it."
    ),
    "release_facts": (
        "The type is release_review or security_review, the outcome pass or fail, and a pass names no findings."
    ),
    "not_kept": (
        "The comment is posted, but the hub keeps no row of this pull request yet, so it stored no release record."
    ),
    "not_synced": (
        "The hub has not read this pull request yet and the release record alone counts, so nothing was stored or"
        " posted; repeat the comment in a minute."
    ),
    "not_release": "This pull request is no release pull request, so it takes no release record.",
    "stale_head": "The pull request's head moved; a release record names exactly the head the hub keeps.",
    "not_preparer": "This session's task has no link of this pull request, so it does not prepare its release.",
    "release_recorded": "A release record of this type exists for this head already; a newer head needs its own.",
}
"""The hub's reasons of H3f (`release_record: {refused}`) with their sentences: `not_core` and `not_kept` with an
accepted comment, every other one with its rejection."""
UNKNOWN_SENTENCE = "The hub stored no release record of this comment."


def message(reason: str) -> str:
    """`release_record=<reason>: <sentence>` (module docstring); the generic `UNKNOWN_SENTENCE` for a reason this runner
    does not know."""
    return f"{PREFIX}{reason}: {REFUSED_SENTENCES.get(reason, UNKNOWN_SENTENCE)}"


def parse(value: object) -> dict[str, Any] | None:
    """The field of an answer: `{"accepted": True, "post": <bool>}`, `{"refused": <reason>}` or None when the answer
    names none; `ValueError` otherwise."""
    if value is None:
        return None
    if isinstance(value, Mapping) and set(value) == {"accepted", "post"}:
        if value["accepted"] is True and isinstance(value["post"], bool):
            return {"accepted": True, "post": value["post"]}
        raise ValueError("decision")
    return {"refused": parse_refused(value)}


def parse_refused(value: object) -> str | None:
    """The reason of an answer's `release_record` (`{refused}`), None when absent; `ValueError` otherwise."""
    if value is None:
        return None
    reason = value.get("refused") if isinstance(value, Mapping) and set(value) == {"refused"} else None
    if not isinstance(reason, str) or not REASON_RE.fullmatch(reason):
        raise ValueError("decision")
    return reason


def kept(answer: Mapping[str, Any] | None) -> dict[str, Any]:
    """What of an accepted answer of a `github.comment` the pipeline keeps with the checks (`DATA`); empty when the
    answer named none."""
    return {} if answer is None else {DATA: dict(answer)}


def _kept_answer(checked: Mapping[str, Any] | None) -> dict[str, Any] | None:
    try:
        return parse((checked or {}).get(DATA))
    except ValueError:
        return None


def posts(checked: Mapping[str, Any] | None) -> bool:
    """Whether the executor posts the comment: false only when the hub stored the record and answered `post` false
    (`records_decide` on); true for every other kept value, also none."""
    answer = _kept_answer(checked)
    return not (answer is not None and answer.get("post") is False)


def result(checked: Mapping[str, Any] | None, *, posted: bool) -> dict[str, Any]:
    """The field `release_record` of the comment's result (`contracts/ops/objects.json` `result_github_comment`) from
    what the pipeline kept (`kept`): `{accepted: true, posted}`, or `{refused, message}` with the session's sentence;
    empty when nothing was kept."""
    answer = _kept_answer(checked)
    if answer is None:
        return {}
    if answer.get("accepted") is True:
        return {DATA: {"accepted": True, "posted": posted}}
    reason = str(answer["refused"])
    return {DATA: {"refused": reason, "message": message(reason)}}
