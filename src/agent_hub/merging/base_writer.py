"""The one call that merges the base into the head of a pull request (`merging.basetake`, ADR-1660 section 4): `PUT
/repos/{repo}/pulls/{number}/update-branch` with the judged head as `expected_head_sha`, through the shared provider's
role `coordinator` and its operation `pull.base`, which admits nothing else (`dfx_app.base_take`, ADR-1759). GitHub
makes the merge commit and signs it; the hub has no key and builds no commit.

What the answer says (`Sender`): `202` or `200` is taken. GitHub refuses `422` for a conflict or a head that moved
(`REFUSED`), `403` and `404` where the App may not write the branch (`UNWRITABLE`). Every failure before the request
left the hub is told from one after it (`DfxAppError.unsent`): only the first is ever tried again, and one that does not
pass by itself - a missing permission, a repository out of reach - is `UNWRITABLE`. Anything else says nothing."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from agent_hub import github_access
from agent_hub.dfx_app.provider import DfxAppError
from agent_hub.merging.basetake import REFUSED, UNSENT, UNWRITABLE, Call, Sender

ROLE, OPERATION = "coordinator", "pull.base"


def sender(source: Callable[[], Any], scope: github_access.Scope) -> Sender:
    """The sender of the shared provider (`merging.jobs.wire`): `source` answers the process's provider
    (`dfx_app.shared.current`), `scope` is that of its installation (ADR-1778)."""
    from agent_hub.prflow.ready_writer import TRANSIENT  # noqa: PLC0415 - the orchestration imports the merging area

    def send(call: Call) -> str | None:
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
            )
        except DfxAppError as error:
            if not error.unsent:
                return None
            return UNSENT if error.code in TRANSIENT else UNWRITABLE
        return {403: UNWRITABLE, 404: UNWRITABLE, 422: REFUSED}.get(int(answer.status))

    return send
