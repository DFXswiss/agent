"""Executor `github.comment` (05-runner.md section 12.1, 03-api.md section 9):
`POST /repos/{r}/issues/{n}/comments {body}` -> `{comment_id, url}`; an unknown issue or pull request is `not_found`.
With `a38_review: true` (FIX-02), and for every body that carries the A38 review marker anywhere, also inside code,
as the guard reads it (`text_rules.kind`, ADR-382, KONZEPT E-80), the comment is posted only when the A38 guard would
count it
(`a38.check`); the result then carries `a38 {run, head, signal?, timings_ms}`. A body that carries the local CI report
marker is posted only when the guard's report gate would accept it (`a38_report.check`). Both hold in every
repository, whether or not it adopted A38. The comment gate (`text_gate`) judged the text before."""

from __future__ import annotations

import time
from typing import Any

from agent_runner.github import a38, a38_models, a38_report, ops, text_rules, vendor_names
from agent_runner.github.client import GitHubClient
from agent_runner.operations.extensions import OperationContext


async def comment(ctx: OperationContext, client: GitHubClient) -> dict[str, Any]:
    repo, number, body = str(ctx.params["repo"]), int(ctx.params["number"]), str(ctx.params["body"])
    found = text_rules.kind(body, a38_review=ctx.params.get("a38_review") is True)
    checked = await a38.check(ctx, client, repo, number, body) if found == text_rules.REVIEW else None
    if found == text_rules.REPORT:
        await a38_report.check(ctx, client, repo, number, body)
    post_began = time.monotonic()
    # the verified model texts of an A38 review record pass the client's name rule for this one request (KONZEPT E-80)
    permitted = frozenset(a38_models.permitted_of(ctx.data)) if found == text_rules.REVIEW else frozenset()
    token = vendor_names.PERMITTED.set(permitted)
    try:
        answer = await client.request("POST", f"/repos/{repo}/issues/{number}/comments", body={"body": body})
    finally:
        vendor_names.PERMITTED.reset(token)
    data = ops.obj(answer.data)
    result: dict[str, Any] = {
        "comment_id": ops.integer(data.get("id")),
        "url": ops.text(data.get("html_url"), ops.URL_RE),
    }
    if checked is not None:
        result["a38"] = a38.finish(ctx, checked, post_began)
    return result


execute = ops.executor(comment)
