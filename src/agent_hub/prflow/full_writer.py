"""The full writer of the organization of the hub's installation: every GitHub write of the hub's pull request
orchestration (ADR-1661 step 5, ADR-1759 section 3; switch `hub_pr_live`).

The hub's start registers it in `live.WRITER` (`ready_writer.register`) while the switch is on, in place of the
Ready-only writer. Every path that writes through `live.WRITER` then uses it: `prflow.live`, the hub's own Ready and its
compensation (`prflow.ready`) and the Ready outside the core repositories (`agent_hub.records.outside_write`).

Each write goes through the shared provider's role `coordinator` with the one operation of its kind (`OPERATIONS`,
`dfx_app.json`), so its token holds only the permissions of that operation, and the provider admits only that
operation's paths and mutations. The writer narrows that further: a write may send exactly the requests it names
(`_requests`) - the status of exactly its head, the dispatch of exactly the repository's light workflows, the
cancellation, re-run or approval of exactly its runs - and a lifecycle write only its one mutation. Any other request is
refused `not_this_write` before it is sent, a read of GitHub included (KONZEPT E-93).

Before any call it refuses a write of another organization (`org_not_authorized`) and of a repository the installation
does not reach as GitHub last reported it (`not_found`). It is available only while the provider is verified and GitHub
has reported that scope, so a write never fails because the hub has just started: it waits (`live.OrgWriters.waits`).
While the provider's rate guard holds every request (`paused`) the writes of `prflow.live` wait as well.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from agent_hub.coordinator import light
from agent_hub.coordinator.writes import RATE_LIMITED
from agent_hub.dfx_app.provider import DfxAppError

from . import live, ready_writer

OPERATIONS: Mapping[str, str] = {
    "status": "status.hub",
    "ready": ready_writer.OPERATION,
    "draft_hold": ready_writer.OPERATION,
    "ci_dispatch": "actions.dispatch",
    "ci_recover": "actions.dispatch",
    "ci_cancel": "actions.runs",
    "ci_rerun": "actions.runs",
    "ci_approve": "actions.runs",
}
"""The provider's operation of each kind of write (`plan.WRITES`)."""
VERBS: Mapping[str, str] = {"ci_cancel": "cancel", "ci_rerun": "rerun-failed-jobs", "ci_approve": "approve"}
"""What a write of the operation `actions.runs` does with each of its runs."""
NOT_THIS_WRITE = "not_this_write"


def _workflows(write: live.Write) -> tuple[str, ...]:
    """The light workflows of the write's repository: those `light.LIGHT` names, else its trusted file's."""
    return light.workflows_of(write.repo) or write.workflows


def _requests(write: live.Write) -> frozenset[str]:
    """The paths of the `POST` requests the write may send (module docstring)."""
    root = f"/repos/{write.repo}"
    if write.kind == "status":
        return frozenset({f"{root}/statuses/{write.head_sha}"})
    if write.kind in VERBS:
        return frozenset(f"{root}/actions/runs/{ident}/{VERBS[write.kind]}" for ident in write.runs)
    return frozenset(f"{root}/actions/workflows/{name}/dispatches" for name in _workflows(write))


def _call(client: Any, allowed: frozenset[str]) -> live.Call:
    """The one call `live.GitHubWriter` makes for a REST write: only a `POST` of `allowed`; GitHub's rate limit is its
    status, as every other answer of GitHub, and any other failure of the provider its code."""

    def call(method: str, path: str, body: Mapping[str, Any] | None) -> tuple[int, Any]:
        if method != "POST" or path not in allowed:
            raise live.WriteRefused(NOT_THIS_WRITE)
        try:
            answer = client.request(method, path, json=body)
        except DfxAppError as error:
            if error.code == RATE_LIMITED and error.status is not None:
                return int(error.status), None
            raise live.WriteRefused(ready_writer._code(error.code)) from None
        return int(answer.status), answer.data

    return call


class FullWriter(ready_writer.ReadyWriter):
    """The full writer of one organization (module docstring)."""

    def available(self) -> bool:
        """The provider is ready for this organization and the installation's scope is known, from memory only."""
        found = self._scope()
        return super().available() and found is not None and found.known

    def paused(self) -> bool:
        """The provider waits out a rate limit (`DfxAppProvider.paused`), from memory only."""
        provider = self._source()
        return provider is not None and provider.paused()

    def write(self, write: live.Write) -> str | None:
        operation = OPERATIONS.get(write.kind)
        if operation is None:
            raise live.WriteRefused("unknown_kind")
        client = self._client(write, operation)
        lifecycle = operation == ready_writer.OPERATION
        call = ready_writer._call(client) if lifecycle else _call(client, _requests(write))
        return live.GitHubWriter(call, {write.repo: _workflows(write)}).write(write)
