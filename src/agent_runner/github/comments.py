"""Executor `github.comment` (05-runner.md section 12.1, 03-api.md section 9):
`POST /repos/{r}/issues/{n}/comments {body}` -> `{comment_id, url}`; an unknown issue or pull request is `not_found`.
With `a38_review: true` (FIX-02), and for every body that carries the A38 review marker anywhere, also inside code,
as the guard reads it (`text_rules.kind`, ADR-382, KONZEPT E-80), the comment is posted only when the A38 guard would
count it
(`a38.check`); the result then carries `a38 {run, head, signal?, timings_ms}`. A body that carries the local CI report
marker is posted only when the guard's report gate would accept it (`a38_report.check`). Both hold in every
repository, whether or not it adopted A38. The comment gate (`text_gate`) judged the text before.

A defect-free Review 1 comment the guard would count, whose machine block names the pull request's current head, on a
draft pull request that does not carry the label `ci` gets the label first (`label_first`, ADR-1145):
`POST /repos/{r}/issues/{n}/labels {labels: ["ci"]}`, then the comment. So the gate of the light checks
(`.github/workflows/ci-after-review-1.yml`, ADR-902), which starts them for a draft only when it carries `ci` at the
time of the comment, finds the label, and no second comment is ever needed. A refusal of the label fails the operation
and posts nothing (the order would be wrong again); a comment that fails after the label was added takes the label
back (`label_back`).

One refusal of the label is no reason to withhold the comment (`LabelForbidden`, the production incident of
2026-12-22): a `403` - the posting account may not label the repository's issues (a contributor without the triage
role, who writes through a fork, or a token without the issues permission). Such an account's Review 1 never starts the
gate (its job counts only a poster with write access, `label_ci._reviews`), so the label would change nothing, while
the comment is the review record the A38 guard counts; the comment is posted without the label, and the log line
`label=refused status=403` names it. A person can add `ci` afterwards: the CI controller then starts the gate for that
head (ADR-1145)."""

from __future__ import annotations

import time
from typing import Any

from agent_runner.github import a38, a38_models, a38_report, ops, review_once, text_rules, vendor_names
from agent_runner.github.client import GitHubClient, GitHubError
from agent_runner.github.label_names import has_ci
from agent_runner.operations.extensions import OperationContext

CI = "ci"


class LabelForbidden(Exception):
    """GitHub refused the label `ci` with a `403`: the posting account may not label issues (module docstring)."""

    def __init__(self, error: GitHubError) -> None:
        super().__init__("label refused")
        self.error = error


async def label_first(client: GitHubClient, repo: str, number: int, checked: a38.Checked, body: str) -> bool:
    """The label `ci` on a draft pull request without it, before its defect-free Review 1 comment of the pull request's
    current head (module docstring); True when it was added. A Review 1 that names an ancestor head (the guard counts
    it after markdown-only commits) gets no label: the gate counts only a comment that names the current head, and
    ADR-983 lets `ci` through only then. A refusal of GitHub is raised (`ops.executor` maps it), so nothing is
    posted - except a `403` of the label itself, raised as `LabelForbidden` (module docstring)."""
    data = review_once.block(body)
    if checked.check.run != "first" or data is None or review_once.count(data.get("defects")) != 0:
        return False
    pull = ops.obj((await client.request("GET", f"/repos/{repo}/pulls/{number}")).data)
    if pull.get("draft") is not True or pull.get("state") != "open" or has_ci(pull.get("labels")):
        return False
    head = pull.get("head")
    if not isinstance(head, dict) or data.get("head") != head.get("sha"):
        return False
    try:
        await client.request("POST", f"/repos/{repo}/issues/{number}/labels", body={"labels": [CI]})
    except GitHubError as error:
        if error.kind == "forbidden":
            raise LabelForbidden(error) from None
        raise
    return True


async def label_back(ctx: OperationContext, client: GitHubClient, repo: str, number: int) -> None:
    """The comment was not posted after `label_first` added `ci`: the label is removed again (`DELETE
    /repos/{r}/issues/{n}/labels/ci`), so no `ci` stays without its Review 1 (ADR-983); the outcome is logged, and a
    refused removal leaves the comment's own failure as the operation's."""
    try:
        await client.request("DELETE", f"/repos/{repo}/issues/{number}/labels/{CI}")
    except GitHubError as error:
        outcome = f"refused:{error.kind}"
    else:
        outcome = "removed"
    ctx.context.log.write(f"runner.github a38_review operation_id={ctx.operation.id} label_back={outcome}\n")


async def comment(ctx: OperationContext, client: GitHubClient) -> dict[str, Any]:
    repo, number, body = str(ctx.params["repo"]), int(ctx.params["number"]), str(ctx.params["body"])
    found = text_rules.kind(body, a38_review=ctx.params.get("a38_review") is True)
    checked = await a38.check(ctx, client, repo, number, body) if found == text_rules.REVIEW else None
    if found == text_rules.REPORT:
        await a38_report.check(ctx, client, repo, number, body)
    try:
        labelled = checked is not None and await label_first(client, repo, number, checked, body)
    except LabelForbidden as refused:
        labelled = False
        status = "none" if refused.error.status is None else str(refused.error.status)
        ctx.context.log.write(
            f"runner.github a38_review operation_id={ctx.operation.id} label=refused status={status}\n"
        )
    if labelled:
        ctx.context.log.write(f"runner.github a38_review operation_id={ctx.operation.id} label=ci\n")
    post_began = time.monotonic()
    # the verified model texts of an A38 review record pass the client's name rule for this one request (KONZEPT E-80)
    permitted = frozenset(a38_models.permitted_of(ctx.data)) if found == text_rules.REVIEW else frozenset()
    try:
        with vendor_names.permitting(permitted):
            answer = await client.request("POST", f"/repos/{repo}/issues/{number}/comments", body={"body": body})
    except GitHubError:
        if labelled:
            await label_back(ctx, client, repo, number)
        raise
    data = ops.obj(answer.data)
    result: dict[str, Any] = {
        "comment_id": ops.integer(data.get("id")),
        "url": ops.text(data.get("html_url"), ops.URL_RE),
    }
    if checked is not None:
        result["a38"] = a38.finish(ctx, checked, post_began)
    return result


execute = ops.executor(comment)
