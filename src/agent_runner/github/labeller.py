"""Who writes the label `ci` and the gate's dispatch: the company App `dfx-agent` where the author's account may not
(the production incident of 2026-12-22, #1920, #1924, #1925, #1952, #2010).

A pull request's author whose GitHub account holds only the role read in the repository (a contributor through a fork)
may comment, but GitHub refuses that account the label (`POST /repos/{r}/issues/{n}/labels`: `403`) and silently drops
the labels of `PATCH /repos/{r}/issues/{n}`; the dispatch of the gate (`POST /actions/workflows/{id}/dispatches`) needs
write as well. The platform's own label `ci` of a Review 1 (`comments.add_label`, ADR-1145) therefore never reached
GitHub, and the Review 1 comment was never posted.

This module reads nothing at GitHub itself (REVIEW.md E-93): whether the account may label is a fact of the pre-check
(`precheck.repo_access` reads `GET /repos/{r}` anyway; `MAY_LABEL` in the pre-check data, `may_label_of`).

- `labeller(ctx, client, repo, step, always=..., gate=...)`: the client that writes labels (and, with `gate`, the
  gate's dispatch) and who it is - the operation's own client when it already is an App's (`client.company_app`) or,
  unless `always`, when the pre-check found that its account may label (`MAY_LABEL`: `permissions.triage`, `push`,
  `maintain` or `admin`); else a client of the company App whose installation names the repository's owner
  (`approval_gate.app_records`, `approval_gate.app_for`, the records the approval gate writes with, ADR-681) and whose
  record the operation may act with by the identity rules (`may_act`: `identity.usable_in`, `identity.opens` - the
  task's own organization's record enabled for the workgroup with the task owner an active member, or the operator's
  where `identity` allows it, its author not revoked; never another organization's), opened with
  `ops.app_client` for `LABEL_TYPE` (`app.WANTED`: `pull_requests` write, `app.ON_PULL`; with `gate` widened by
  `app.GATE`, `actions` write). When the App must write and none is found, the operation fails visibly
  (`upstream_error`, `NO_APP`) - the author's account is never used where it may not label. `github.comment` asks with
  `always` (the owner's decision of 2026-12-22: the label of the platform's Review 1 is the App's).
- `company_app(ctx, repo)`: the App and, without one, the reason (`no_installation`; `not_this_organization` when an
  App names the owner but its record is not one the operation may act with; `records_unreadable` when the device's
  store of records cannot be read: `psycopg.Error`).
- `refused(step, who, error, progress)`: the operation's failure of a refused step, `<step> refused by <who>: <call>
  answered HTTP <status> (<kind>): <GitHub's message>`, secrets masked (`ops.refused_text`), for a series of writes
  ended by `; already written: +a, -b; not written: -c, +ci.`; a retryable failure stays a `GitHubError` for the
  pipeline's retry.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from typing import Any

import psycopg

from agent_runner.credentials.identities import Identity
from agent_runner.github import app, identity, ops
from agent_runner.github.client import GitHubClient, GitHubError
from agent_runner.operations.extensions import CheckFailed, OperationContext, OperationFailed

LABEL_TYPE = "github.label"
"""The type of the App client that writes labels (`app.WANTED`); no operation of this type exists."""
MAY_LABEL = "may_label"
"""The key of the pre-check's fact in the pre-check data (`precheck.repo_access`)."""
AUTHOR = "author"
WRITE_ROLES = ("triage", "push", "maintain", "admin")
NO_INSTALLATION, RECORDS_UNREADABLE = "no_installation", "records_unreadable"
NOT_THIS_ORGANIZATION = "not_this_organization"
"""An App names the owner, but its record is one this operation may not act with (`may_act`)."""
NO_APP = (
    "{step}: the company App must write them, and there is no company App for {owner} on this device ({reason});"
    " nothing was changed in {repo}."
)


def may_label_of(repository: Mapping[str, Any]) -> bool:
    """The account that read `GET /repos/{r}` may label its issues and pull requests (one of `WRITE_ROLES` in the
    answer's `permissions`)."""
    found = repository.get("permissions")
    return isinstance(found, dict) and any(found.get(role) is True for role in WRITE_ROLES)


async def company_app(ctx: OperationContext, repo: str) -> tuple[app.App | None, str]:
    """The company App whose installation names the owner of `repo` (`approval_gate.app_for`) and whose record this
    operation may act with (`may_act`), and, without one, the reason (module docstring)."""
    from agent_runner.github import approval_gate  # noqa: PLC0415 - approval_gate imports the executors' modules

    context = ctx.context
    try:
        records = await approval_gate.app_records(context)
    except psycopg.Error as exc:
        context.log.write(f"runner.github labeller apps_unreadable error={type(exc).__name__}\n")
        return None, RECORDS_UNREADABLE
    owner = repo.split("/", 1)[0]
    named = [(record, made) for record, made in records if approval_gate.app_for([made], owner) is not None]
    if not named:
        return None, NO_INSTALLATION
    try:
        for record, made in named:
            if await may_act(ctx, record):
                return made, ""
    except psycopg.Error as exc:  # the store behind the identity rules (book, enablement) does not read
        context.log.write(f"runner.github labeller apps_unreadable error={type(exc).__name__}\n")
        return None, RECORDS_UNREADABLE
    return None, NOT_THIS_ORGANIZATION


async def may_act(ctx: OperationContext, record: Identity) -> bool:
    """The operation may act with the company record (the identity rules, `identity.usable_in` and `identity.opens`,
    never a copy of them): the task's own organization's record enabled for the workgroup while the task owner is an
    active member, or the operator's where `identity` allows it - never another organization's - and its author not
    revoked. A task owner who is not known, or a revoked author, is no record to act with (`CheckFailed`); a store
    that does not read (`psycopg.Error`) is raised to `company_app`, which names it `records_unreadable`."""
    try:
        user = identity.person(ctx.operation)
        book = await identity.loaded(ctx.context)
        if await identity.usable_in(ctx.context, book, record, user=user, session=ctx.session) is None:
            return False
        return await identity.opens(ctx.context, ctx.operation, record)
    except CheckFailed:
        return False


@asynccontextmanager
async def labeller(
    ctx: OperationContext, client: GitHubClient, repo: str, step: str, *, always: bool = False, gate: bool = False
) -> AsyncIterator[tuple[GitHubClient, str]]:
    """The client that writes labels (with `gate` also the gate's dispatch) and who it is (module docstring)."""
    if client.company_app is not None:
        yield client, client.company_app
        return
    if not always and ctx.data.get(MAY_LABEL) is True:
        yield client, AUTHOR
        return
    found, reason = await company_app(ctx, repo)
    if found is None:
        owner = repo.split("/", 1)[0]
        text = NO_APP.format(step=step, repo=repo, owner=owner, reason=reason)
        raise OperationFailed("upstream_error", message=ops.printable_cut(text))
    scope = app.Scope(LABEL_TYPE, repo, app.GATE if gate else frozenset())
    async with ops.app_client(ctx.context, found, scope) as made:
        yield made, found.slug


def refused(
    step: str, who: str, error: GitHubError, progress: tuple[list[str], list[str]] | None = None
) -> GitHubError | OperationFailed:
    """The failure of a refused step (module docstring): a retryable `GitHubError` as it is, else `upstream_error`
    whose message names the step, the writer, the status and GitHub's message. `progress`, the writes of a series
    already done and those not done (the refused one first, `+name` / `-name`), ends the message as `; already
    written: ...; not written: ...`; GitHub's message is cut first, so that end always fits the contract."""
    if error.retryable:
        return error
    detail = ops.refused_text(error).removeprefix(ops.REFUSED + ": ")
    head = f"{step} refused by {who}: "
    if progress is None:
        return OperationFailed("upstream_error", message=ops.printable_cut(head + detail))
    written, unwritten = progress
    tail = f"; already written: {', '.join(written) or 'nothing'}; not written: {', '.join(unwritten)}."
    detail, room = detail.removesuffix("."), ops.REFUSED_MAX - len(head) - len(tail)
    if len(detail) > room:
        detail = detail[: max(room - 3, 0)] + "..."
    return OperationFailed("upstream_error", message=ops.printable_cut(head + detail + tail))
