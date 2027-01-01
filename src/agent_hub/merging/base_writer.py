"""The one call that merges the base into the head of a pull request (`merging.basetake`, ADR-1660 section 4): `PUT
/repos/{repo}/pulls/{number}/update-branch` with the judged head as `expected_head_sha`, through the shared provider's
role `coordinator` and its operation `pull.base`, which admits nothing else (`dfx_app.base_take`, ADR-1759). GitHub
makes the merge commit and signs it; the hub has no key and builds no commit.

What the answer says (`Sender`): `202` or `200` is taken. GitHub refuses `422` for a conflict (`REFUSED`) or, as its
message says (`HEAD_MOVED`), for a head that moved (`MOVED`), `403` and `404` where the App may not write the branch
(`UNWRITABLE`). A call that provably wrote nothing is sent again (`UNSENT`): it never left the hub (`DfxAppError.unsent`), or GitHub turned it away before it looked at it
- a rate limit, a refused token (`TURNED_AWAY`) or any other `4xx`. A failure before the call that does not pass by
itself - a missing permission, a repository out of reach - is `UNWRITABLE`. A timeout, a lost connection, an unreadable
answer and a `5xx` say nothing: GitHub may have made the merge.

The caller's `check` runs once the token is there, right before the send, as `Pinned.check` does for the merge write
(`github_writer`): `ProofLost` leaves the call unsent and reaches the caller."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from agent_hub import github_access
from agent_hub.dfx_app.provider import DfxAppError
from agent_hub.merging.basetake import MOVED, REFUSED, UNSENT, UNWRITABLE, Call, Sender

ROLE, OPERATION = "coordinator", "pull.base"
TURNED_AWAY = frozenset({"rate_limited", "unauthorized"})
"""The failures of the provider that name an answer of GitHub that wrote nothing."""
_REFUSALS = {403: UNWRITABLE, 404: UNWRITABLE, 422: REFUSED}
HEAD_MOVED = "expected head sha"
"""What GitHub's message of a `422` names where the head is not the expected one; without it the refusal is taken for
one of the content."""


def sender(source: Callable[[], Any], scope: github_access.Scope) -> Sender:
    """The sender of the shared provider (`merging.jobs.wire`): `source` answers the process's provider
    (`dfx_app.shared.current`), `scope` is that of its installation (ADR-1778)."""
    from agent_hub.prflow.ready_writer import TRANSIENT  # noqa: PLC0415 - the orchestration imports the merging area

    def send(call: Call, check: Callable[[], None]) -> str | None:
        provider, seen = source(), scope.seen()
        if provider is None or not seen.decides(call.repo):
            return UNSENT
        if not seen.reaches(call.repo):
            return UNWRITABLE
        try:
            client = provider.role(ROLE).client(OPERATION, call.repo, tenant=call.org)
        except DfxAppError as error:  # no client, no request
            return UNSENT if error.code in TRANSIENT else UNWRITABLE
        try:
            answer = client.request(
                "PUT",
                f"/repos/{call.repo}/pulls/{call.number}/update-branch",
                json={"expected_head_sha": call.head_sha},
                check=check,
            )
        except DfxAppError as error:
            if not error.unsent and error.code not in TURNED_AWAY:
                return None
            return UNSENT if error.code in TURNED_AWAY | TRANSIENT else UNWRITABLE
        return _said(int(answer.status), answer.message)

    return send


def _said(status: int, message: str | None) -> str | None:
    """What a status of GitHub, and its message where the head moved, says about the call (module docstring)."""
    if status == 422 and HEAD_MOVED in (message or "").lower():
        return MOVED
    return _REFUSALS.get(status, UNSENT if 400 <= status < 500 else None)
