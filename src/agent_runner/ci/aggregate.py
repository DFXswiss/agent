"""One commit status per pull request head for all its checks (spec 16 section 18.1 step 6).

The checks of `.agent/ci.json` run separately and in parallel; towards GitHub the controller reports their aggregate on
the context `agent/ci` (`CONTEXT`, the context that already carries the `error` of a definition that does not fit).
Its target URL is the head's CI page on agent.dfx.swiss with the detail per check - name, state, duration, log
(`Controller.target`, ADR-691; the task's link for an older runner without `report`); the description names the
checks that did not pass.

`aggregate` is fail-closed: it is `success` only when the head has at least one check and every check `passed`. Any
other final state (`failed`, `timed_out`, `cancelled`, `error`) - and any state it does not know - makes it `failure`
(a check failed or timed out) or `error` (else) at once, naming those checks, even while other checks still run. While
no check is negative and one is not final, it is `pending`: "waiting for the defect-free Review 1 comment of this head"
while the head is held (ADR-655) - "waiting for a clean Review 1 record of this head" where the review records decide -,
else how many run, wait and passed.

Which statuses a repository gets is its setting `statuses` (`repos.STATUS_MODES`): `checks` (one status per check,
`agent/<name>`, as before), `both` (per check and the aggregate, the default during the transition, so a branch rule
that requires `agent/<name>` keeps working) or `aggregate` (only `agent/ci`).
"""

from __future__ import annotations

from collections.abc import Sequence

CONTEXT = "agent/ci"
HELD = "waiting for the defect-free Review 1 comment of this head"
HELD_RECORD = "waiting for a clean Review 1 record of this head"
"""`HELD` where the review records decide (docs/platform/pull-request-records.md): no comment counts there."""
SUPERSEDED = "superseded by a newer head"
DESCRIPTION_MAX = 140
"""GitHub keeps at most 140 characters of a status description."""
OPEN = frozenset({"queued", "running"})
FAILURE = frozenset({"failed", "timed_out"})
OUTDATED = "outdated"
"""A check that passed before a restart while another controller reported it since (`controller.Run.outdated`)."""
WORDS = {"failed": "failed", "timed_out": "timed out", "cancelled": "cancelled", "error": "error", OUTDATED: OUTDATED}


def shorten(text: str) -> str:
    """`text` cut to `DESCRIPTION_MAX` characters (an ellipsis marks the cut)."""
    return text if len(text) <= DESCRIPTION_MAX else text[: DESCRIPTION_MAX - 1] + "…"


def aggregate(checks: Sequence[tuple[str, str]], *, held: bool, records: bool = False) -> tuple[str, str]:
    """`(state, description)` of the status `agent/ci` for the checks `(name, state)` of one head (module docstring);
    `held`: the head's checks wait for its Review 1 - its record while the records decide (`records`, `HELD_RECORD`),
    else its comment (`HELD`)."""
    total = len(checks)
    negative = [(name, state) for name, state in checks if state != "passed" and state not in OPEN]
    if negative:
        state = "failure" if any(found in FAILURE for _name, found in negative) else "error"
        named = ", ".join(f"{name} ({WORDS.get(found, 'unknown')})" for name, found in negative)
        return state, shorten(f"{len(negative)} of {total} not passed: {named}")
    if total == 0:
        return "error", "no check ran"
    running = sum(state == "running" for _name, state in checks)
    queued = sum(state == "queued" for _name, state in checks)
    passed = total - running - queued
    if running == 0 and queued == 0:
        return "success", f"{total} of {total} passed"
    if queued and not running and held:
        return "pending", HELD_RECORD if records else HELD
    parts = [f"{running} of {total} running"]
    if queued:
        parts.append(f"{queued} queued")
    if passed:
        parts.append(f"{passed} passed")
    return "pending", ", ".join(parts)
