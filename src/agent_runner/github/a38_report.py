"""The A38 check of a local CI report before `github.comment` posts it (KONZEPT E-80, ADR-382).

A comment that carries the report marker `DFX-LOCAL-CI:v1` outside code (`text_rules.kind` `REPORT`) is posted only
when the A38 guard's own report gate would accept it as the author's report of the pull request now: the comment gate
(`text_gate`) parsed its machine block and its visible shape before; this check runs, in a worker thread, the guard's
code on the facts the guard reads (`agent_cli.a38_guard`: `fetch_pull`, `_active_policy` - the trusted
`.github/a38.json` of the base, or of the head for an approved migration -, `readme_only.list_pull_files` and
`_report_body_outcome` - `agent_cli.a38.verify_report` and the report's facts). There is no second copy of the format
rules here.

- The posting account must be the pull request's author: the guard reads only the author's report
  (`choose_author_report`).
- A repository without `.github/a38.json` on the base has no job set the report could be verified against: the guard
  says `not_configured`, and the report is refused with the guard's sentence (`NOT_CONFIGURED`), whether or not the
  repository adopted A38. Nothing else names the job set (KONZEPT E-80, open question of the owner).
- Fail closed: every fact that cannot be read, every error of the guard's code is a reason, never a pass; only a
  transient GitHub failure (`a38.Transient`) is raised again, so the pipeline retries it.

A refusal is `params_invalid` with the guard's reasons (`refusal`); nothing is posted.
"""

from __future__ import annotations

import asyncio
from typing import Any

from agent_runner.github import a38, approval_gate
from agent_runner.github.client import GitHubClient
from agent_runner.operations.extensions import OperationContext, OperationFailed

REFUSED = "The A38 guard would not accept this local CI report, so it was not posted: "
NOT_THE_AUTHOR = "local CI report author is not the pull request author"
NOT_CONFIGURED = "{path} missing on base {base}; maintainer must add a valid A38 manifest before the guard can pass"
"""The guard's reason for a base without the A38 manifest (`a38_guard.assess_pull`, status `not_configured`)."""


def refusal(reasons: list[str]) -> str:
    """The failure message: the guard's reasons, printable ASCII, at most `a38.MESSAGE_LIMIT` characters."""
    text = REFUSED + "; ".join(reasons) + "."
    text = "".join(char if " " <= char <= "~" else "?" for char in text)
    return text if len(text) <= a38.MESSAGE_LIMIT else text[: a38.MESSAGE_LIMIT - 3] + "..."


def reasons_sync(api: Any, repo: str, number: int, body: str, poster: int) -> list[str]:
    """The guard's reasons against `body` as the author's report of pull request `number`; empty when it passes."""
    from agent_cli import a38_guard, readme_only  # noqa: PLC0415 - the guard's module is large; only a report loads it

    try:
        snap = a38_guard.fetch_pull(api, repo, number)
    except a38.Transient:
        raise
    except Exception as error:  # fail closed: the guard's code may raise anything on an answer it does not expect
        return [f"pull request unavailable: {type(error).__name__}: {str(error)[:200]}"]
    if poster != snap.author_id:
        return [NOT_THE_AUTHOR]
    try:
        policy, policy_error, *_rest = a38_guard._active_policy(api, snap)
        if policy is None:
            return [policy_error or NOT_CONFIGURED.format(path=a38_guard.POLICY_PATH, base=snap.base_sha)]
        entries = readme_only.list_pull_files(api, snap.repo, snap.number)
        paths = None if entries is None else readme_only.github_file_paths(entries)
        ok, status, reasons = a38_guard._report_body_outcome(
            body, pull=snap, policy=policy, api=api, changed_paths=paths
        )
    except a38.Transient:
        raise
    except Exception as error:  # fail closed, as above
        return [f"report check unavailable: {type(error).__name__}: {str(error)[:200]}"]
    if ok:
        return []
    return [str(reason) for reason in reasons] or [f"report status {status}"]


async def check(ctx: OperationContext, client: GitHubClient, repo: str, number: int, body: str) -> None:
    """Raise `OperationFailed` `params_invalid` with the guard's reasons unless it would accept `body` (module
    docstring)."""
    poster = await a38.poster_id(client)
    api = approval_gate.GateApi(client, asyncio.get_running_loop())
    try:
        reasons = await asyncio.to_thread(reasons_sync, api, repo, number, body, poster)
    except a38.Transient as transient:
        raise transient.error from None
    if reasons:
        ctx.context.log.write(
            f"runner.github a38_report operation_id={ctx.operation.id} posted=false reasons={len(reasons)}\n"
        )
        raise OperationFailed("params_invalid", message=refusal(reasons))
