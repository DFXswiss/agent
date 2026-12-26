"""The clear facts of a session's notice record the runner names for the hub (docs/platform/pull-request-records.md,
"Closing and notice records").

A session closes a pull request with `github.update_issue` (`state` closed) or records a person-wait with
`github.update_pull_request` (`labels` with `waits-for:<login>`); with the optional parameter `notice`
(`contracts/ops/objects.json#/$defs/pull_notice`) it gives the reason as its notice record instead of a comment. The
text stays sealed in the parameters. This device decides nothing about a record (rule E-76): it names the clear facts
beside the sealed parameters - the repository as `owner/name`, the number, whether the update closes the pull request
and the login a `waits-for:` label names - and the hub checks and stores them (`agent_hub.operations.notice_records`).

- `notice(value)`, `fits(op_type, params)`: the form of `notice` and its formal rule (`checks.TYPES`), exactly what
  the executor carries out: `github.update_issue` with `state` closed and nothing else (on a pull request it changes
  only the state, `agent_runner.github.issues.update_issue`), `github.update_pull_request` with labels that name a
  person to wait for; else `params_invalid` with the pointer `/notice`, before anything is registered.
- `field(op_type, params, enabled=...)`: `notice_record` of the registration of an update with `notice`, only towards a
  hub that takes it (`hub_takes`, `limits.api` `HUB_API`); empty otherwise. A hub before it gets the registration it
  always got: the update goes on and no record is kept.
- `parse_refused(value)` / `message(reason)`: the hub's answer `notice_record` - `{accepted: true}` or
  `{refused: <reason>}` - and the session's sentence of a refusal, `notice_record=<reason>: ...`.
- `kept(reason)` / `result(checked)`: an accepted update for which the hub kept no record names the reason in its
  result (`notice_record: {refused, message}`), since the session may have posted no comment.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

TYPES = frozenset({"github.update_issue", "github.update_pull_request"})
ISSUE_TYPE = "github.update_issue"
ISSUE_FIELDS = ("state", "state_reason", "title", "body", "labels")
"""The fields `github.update_issue` writes (`agent_runner.github.issues.UPDATE_FIELDS` is this tuple): with `notice`
only `state`, the one field the executor writes on a pull request's number (`issues.PULL_FIELDS`)."""
DATA = "notice_record"
"""The key of the facts in the registration and of the hub's answer."""
PARAM = "notice"
"""The parameter of both types that names the notice."""
HUB_API = 13
"""`limits.api` of a hub that takes `notice_record`."""
TEXT_MAX = 4000
"""The longest notice text (`contracts/ops/objects.json#/$defs/pull_notice`)."""
PREFIX = "notice_record="
LABEL_PREFIX = "waits-for:"
"""The person-wait label (`agent_hub.openpulls.store.LABEL_PREFIX`)."""
LOGIN_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}")
REASON_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")


def hub_takes(desired: Mapping[str, Any] | None) -> bool:
    """The hub takes `notice_record` in a registration (`limits.api` `HUB_API` or more)."""
    found = None if desired is None else desired.get("limits")
    value = found.get("api") if isinstance(found, Mapping) else None
    return isinstance(value, int) and not isinstance(value, bool) and value >= HUB_API


def notice(value: object) -> bool:
    """The form of `notice` (`contracts/ops/objects.json#/$defs/pull_notice`): `{text}` of 1 to `TEXT_MAX`
    characters."""
    return (
        isinstance(value, dict)
        and set(value) == {"text"}
        and isinstance(value["text"], str)
        and 1 <= len(value["text"]) <= TEXT_MAX
    )


def waits_for(params: Mapping[str, Any]) -> str | None:
    """The login the update's labels name with `waits-for:` (any case, trimmed), None without one of a login's form."""
    for label in params.get("labels") or ():
        if isinstance(label, str) and label.lower().startswith(LABEL_PREFIX):
            login = label[len(LABEL_PREFIX) :].strip()
            if LOGIN_RE.fullmatch(login) is not None:
                return login
    return None


def closes(op_type: str, params: Mapping[str, Any]) -> bool:
    """The update closes the pull request (`github.update_issue` with `state` closed)."""
    return op_type == "github.update_issue" and params.get("state") == "closed"


def fits(op_type: str, params: Mapping[str, Any]) -> bool:
    """A `notice` comes with exactly what the executor carries out and it records (module docstring): on a pull
    request's number `github.update_issue` changes only the state (`agent_runner.github.issues.PULL_FIELDS`), so its
    notice goes with `state` closed and no other field of `ISSUE_FIELDS`; `github.update_pull_request` never closes,
    so its notice goes with a `waits-for:<login>` label."""
    if op_type == ISSUE_TYPE:
        return closes(op_type, params) and [name for name in ISSUE_FIELDS if name in params] == ["state"]
    return op_type in TYPES and waits_for(params) is not None


def field(op_type: str, params: Mapping[str, Any], *, enabled: bool) -> dict[str, Any]:
    """`notice_record` of a checked update with `notice` towards a hub that takes it (`enabled`; module docstring);
    empty otherwise and for every other type."""
    if not enabled or op_type not in TYPES or PARAM not in params:
        return {}
    return {
        DATA: {
            "repo": str(params["repo"]),
            "number": int(params["number"]),
            "closes": closes(op_type, params),
            "waits_for": waits_for(params),
        }
    }


REFUSED_SENTENCES: Mapping[str, str] = {
    "not_core": (
        "The update is done, but the hub keeps no row of the pull requests of this repository, so no notice record"
        " was kept; say it in a comment instead."
    ),
    "not_kept": (
        "The update is done, but the hub keeps no row of this pull request yet, so no notice record was kept; say it"
        " with pull.note once the hub has read the pull request."
    ),
    "notice_facts": (
        "A notice records what the update carries out: github.update_issue a close (state closed alone),"
        " github.update_pull_request a person to wait for (a label waits-for:<login>)."
    ),
    "not_worker": "This session's task has no link of this pull request, so it gives no notice of it.",
}
"""The hub's reasons (`notice_record: {refused}`) with their sentences."""
UNKNOWN_SENTENCE = "The hub kept no notice record of this update."


def message(reason: str) -> str:
    """`notice_record=<reason>: <sentence>`, the generic `UNKNOWN_SENTENCE` for a reason this runner does not know."""
    return f"{PREFIX}{reason}: {REFUSED_SENTENCES.get(reason, UNKNOWN_SENTENCE)}"


def kept(reason: str | None) -> dict[str, Any]:
    """What of an accepted answer of an update with `notice` the pipeline keeps with the checks (`DATA`): the reason
    the hub kept no notice record (`not_core`, `not_kept`); empty when it kept one or named nothing."""
    return {} if reason is None else {DATA: {"refused": reason}}


def result(checked: Mapping[str, Any] | None) -> dict[str, Any]:
    """The field `notice_record` of the update's result (`contracts/ops/objects.json`, `result_github_update_issue`
    and `result_github_update_pull_request`) from what the pipeline kept (`kept`): `{refused, message}` with the
    session's sentence, so a session that posted no comment learns that no record was kept; empty otherwise."""
    found = (checked or {}).get(DATA)
    try:
        reason = parse_refused(found)
    except ValueError:
        return {}
    return {} if reason is None else {DATA: {"refused": reason, "message": message(reason)}}


def parse_refused(value: object) -> str | None:
    """The reason of an answer's `notice_record` (`{refused}`), None when absent or `{accepted: true}`; `ValueError`
    otherwise."""
    if value is None:
        return None
    if isinstance(value, Mapping) and set(value) == {"accepted"} and value["accepted"] is True:
        return None
    reason = value.get("refused") if isinstance(value, Mapping) and set(value) == {"refused"} else None
    if not isinstance(reason, str) or not REASON_RE.fullmatch(reason):
        raise ValueError("decision")
    return reason
