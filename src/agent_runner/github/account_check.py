"""Whose GitHub account a person connected (ADR-3819): the `credential.check` of the kind `github`.

A person's sealed record names an account, but the person writes that record themselves, so its number proves nothing.
Only GitHub says whose token it holds. The central executor alone asks (`central.role.current`, rule E-62): it opens the
person's own record as it does for an act of theirs (`credentials.acting.opened_for_approval`), never a GitHub App's
record or the operator's account, sends one `GET /user` with that token (`named`) and hands the number GitHub names to
the hub with the signature of that record (`hand_in`, `POST /v1/device/requests/{id}/github-account`,
`agent_hub.personacts.rights.prove`). The hub takes it only while that record is the person's present one. It then
reads the pull requests that person named, and shows them what it read. The number in the record plays no part.

`valid` is false when GitHub refuses the token. No token, number or login is logged or answered.
"""

from __future__ import annotations

from agent_runner.central import role
from agent_runner.credentials import acting
from agent_runner.credentials.cache import CredentialUnavailable
from agent_runner.github import ops, release_review
from agent_runner.github.client import GitHubClient, GitHubError
from agent_runner.requests.service import Flow
from agent_runner.sync.http import HubRefusal, HubTransportError

KIND = "github"


class Refused(Exception):
    """The check ends without an answer about the token, with this failure code of `contracts/requests/objects.json`."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


async def named(github: GitHubClient) -> int:
    """The account GitHub names for the token of `github`."""
    answer = await github.request("GET", "/user")
    return ops.integer(ops.obj(answer.data).get("id"))


async def hand_in(flow: Flow, account: int, record: str) -> None:
    """Tell the hub that GitHub named `account` for the token of the person's record with the signature `record`."""
    path = f"/v1/device/requests/{flow.id}/github-account"
    await flow.service.sync.client.request("POST", path, {"account_id": account, "record_sig": record})


async def _account(flow: Flow) -> tuple[int, str] | None:
    """The account GitHub names for the token of the person's record and the signature of that record, None when GitHub
    refuses the token."""
    try:
        async with (
            acting.opened_for_approval(flow.context, flow.user) as (record, body),
            ops.client_of(flow.context, body, flow.user) as github,
        ):
            return await named(github), record
    except (CredentialUnavailable, ops.NotConnected):
        raise Refused("credential_missing") from None
    except GitHubError as error:
        if error.kind == "unauthorized":
            return None
        raise Refused("upstream_unreachable" if error.kind in release_review.UNCLEAR else "upstream_error") from None


async def valid(flow: Flow) -> bool:
    """The check (module docstring): whether GitHub accepts the token, whose account the hub knows afterwards."""
    if not role.current(flow.context):
        raise Refused("forbidden")
    try:
        found = await _account(flow)
        if found is None:
            return False
        await hand_in(flow, *found)
    except HubRefusal:
        raise Refused("upstream_error") from None
    except HubTransportError:
        raise Refused("upstream_unreachable") from None
    return True
