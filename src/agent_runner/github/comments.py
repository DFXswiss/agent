"""Executor `github.comment` (05-runner.md section 12.1, 03-api.md section 9):
`POST /repos/{r}/issues/{n}/comments {body}` -> `{comment_id, url}`; an unknown issue or pull request is `not_found`.
With `a38_review: true` (FIX-02), and for every body that carries the A38 review marker anywhere, also inside code,
as the guard reads it (`text_rules.kind`, ADR-382, KONZEPT E-80), the comment is posted only when the A38 guard would
count it
(`a38.check`); the result then carries `a38 {run, head, signal?, timings_ms}`. A body that carries the local CI report
marker is posted only when the guard's report gate would accept it (`a38_report.check`). Both hold in every
repository, whether or not it adopted A38. The comment gate (`text_gate`) judged the text before. A report whose
registration named its local CI record (pull request records, check H3g) names in the result whether the hub stored it
(`local_ci_record`, `operations.local_ci_record.result`). While the hub's switch `records_decide` is on the record alone
counts: when the hub's answer says so (`local_ci_record.alone`), nothing is checked or posted, and the result names
`local_ci_record: {accepted: true, posted: false}` without a comment.

A defect-free Review 1 comment the guard would count, whose machine block names the pull request's current head, on a
draft pull request that does not carry the label `ci` gets the label first (`label_wanted`, `add_label`, ADR-1145):
`POST /repos/{r}/issues/{n}/labels {labels: ["ci"]}`, then the comment. So the gate of the light checks
(`.github/workflows/ci-after-review-1.yml`, ADR-902), which starts them for a draft only when it carries `ci` at the
time of the comment, finds the label, and no second comment is ever needed. A refusal of the label fails the operation
and posts nothing (the order would be wrong again); a comment that fails after the label was added takes the label
back (`label_back`).

The label and its removal are written by the company App `dfx-agent` (`labeller.labeller` with `always`), the comment
by the author's own account (the production incident of 2026-12-22: authors with the role read in the repository may
comment, but GitHub refused their account the label, so no Review 1 of theirs was ever posted; #1920, #1924, #1925,
#1952, #2010). Without such an App on the device the operation fails visibly and posts nothing (`labeller.NO_APP`).
A refused label
fails `upstream_error` with `Label ci refused by <who>: <call> answered HTTP <status> (<kind>): <GitHub's message>`
(`labeller.refused`); the log lines name the writer (`label=ci by=<who>`, `label_back=<outcome> by=<who>`).

A comment with `release_record` (pull request records, kind `release`): the hub's answer kept with the checks decides
(`operations.release_record.posts`). While the hub stored the record with `records_decide` on, nothing is posted and
the result is `{release_record: {accepted: true, posted: false}}` alone; otherwise the comment is posted as above and
the result names the hub's answer beside it (`release_record.result`)."""

from __future__ import annotations

import time
from typing import Any

from agent_runner.github import a38, a38_models, a38_report, labeller, ops, review_once, text_rules, vendor_names
from agent_runner.github.client import GitHubClient, GitHubError
from agent_runner.github.label_names import has_ci
from agent_runner.operations import local_ci_record, release_record
from agent_runner.operations.extensions import OperationContext

CI = "ci"
STEP = "Label ci"


async def label_wanted(client: GitHubClient, repo: str, number: int, checked: a38.Checked, body: str) -> bool:
    """Whether the comment gets the label `ci` first: a defect-free Review 1 comment of the pull request's current head
    on an open draft without `ci` (module docstring). A Review 1 that names an ancestor head (the guard counts it after
    markdown-only commits) gets no label: the gate counts only a comment that names the current head, and ADR-983 lets
    `ci` through only then. A refusal of the read is raised (`ops.executor` maps it), so nothing is posted."""
    data = review_once.block(body)
    if checked.check.run != "first" or data is None or review_once.count(data.get("defects")) != 0:
        return False
    pull = ops.obj((await client.request("GET", f"/repos/{repo}/pulls/{number}")).data)
    if pull.get("draft") is not True or pull.get("state") != "open" or has_ci(pull.get("labels")):
        return False
    head = pull.get("head")
    return isinstance(head, dict) and data.get("head") == head.get("sha")


async def add_label(writer: GitHubClient, who: str, repo: str, number: int) -> None:
    """`POST /repos/{r}/issues/{n}/labels {labels: ["ci"]}` with the writer's client; a refusal is the operation's
    failure naming the step, the writer and GitHub's status (`labeller.refused`), so nothing is posted."""
    try:
        await writer.request("POST", f"/repos/{repo}/issues/{number}/labels", body={"labels": [CI]})
    except GitHubError as error:
        raise labeller.refused(STEP, who, error) from None


async def label_back(
    ctx: OperationContext, writer: GitHubClient, repo: str, number: int, who: str = labeller.AUTHOR
) -> None:
    """The comment was not posted after the label `ci` was added: the label is removed again by the writer that added
    it (`DELETE /repos/{r}/issues/{n}/labels/ci`), so no `ci` stays without its Review 1 (ADR-983); the outcome is
    logged, and a refused removal leaves the comment's own failure as the operation's."""
    try:
        await writer.request("DELETE", f"/repos/{repo}/issues/{number}/labels/{CI}")
    except GitHubError as error:
        outcome = f"refused:{error.kind}"
    else:
        outcome = "removed"
    ctx.context.log.write(f"runner.github a38_review operation_id={ctx.operation.id} label_back={outcome} by={who}\n")


async def _post(
    ctx: OperationContext, client: GitHubClient, repo: str, number: int, body: str, *, found: str
) -> object:
    """The comment's request alone; its answer is judged by the caller after the label's `try` (`ops.obj`), so a
    posted comment whose answer does not fit never takes its label back."""
    # the verified model texts of an A38 review record pass the client's name rule for this one request (KONZEPT E-80)
    permitted = frozenset(a38_models.permitted_of(ctx.data)) if found == text_rules.REVIEW else frozenset()
    with vendor_names.permitting(permitted):
        answer = await client.request("POST", f"/repos/{repo}/issues/{number}/comments", body={"body": body})
    return answer.data


async def comment(ctx: OperationContext, client: GitHubClient) -> dict[str, Any]:
    kept = getattr(ctx.operation, "checked", None)  # what the pipeline kept of the hub's answer (`pipeline._answered`)
    if not release_record.posts(kept):
        # the hub stored the release record while `records_decide` is on: the record alone counts, nothing is posted
        return release_record.result(kept, posted=False)
    repo, number, body = str(ctx.params["repo"]), int(ctx.params["number"]), str(ctx.params["body"])
    found = text_rules.kind(body, a38_review=ctx.params.get("a38_review") is True)
    if local_ci_record.alone(kept):
        # pull request records, switch `records_decide`: the hub stored the local CI record, which alone counts
        ctx.context.log.write(f"runner.github a38_report operation_id={ctx.operation.id} posted=false record=alone\n")
        return local_ci_record.result(kept)
    checked = await a38.check(ctx, client, repo, number, body) if found == text_rules.REVIEW else None
    if found == text_rules.REPORT:
        await a38_report.check(ctx, client, repo, number, body)
    wanted = checked is not None and await label_wanted(client, repo, number, checked, body)
    post_began = time.monotonic()
    if not wanted:
        answered = await _post(ctx, client, repo, number, body, found=found)
    else:
        async with labeller.labeller(ctx, client, repo, STEP, always=True) as (writer, who):
            await add_label(writer, who, repo, number)
            ctx.context.log.write(f"runner.github a38_review operation_id={ctx.operation.id} label=ci by={who}\n")
            post_began = time.monotonic()
            try:
                answered = await _post(ctx, client, repo, number, body, found=found)
            except GitHubError:
                await label_back(ctx, writer, repo, number, who)
                raise
    data = ops.obj(answered)  # after the label's `try`: the comment is posted, its label stays
    result: dict[str, Any] = {
        "comment_id": ops.integer(data.get("id")),
        "url": ops.text(data.get("html_url"), ops.URL_RE),
    }
    if checked is not None:
        result["a38"] = a38.finish(ctx, checked, post_began)
    if found == text_rules.REPORT:
        # pull request records: whether the hub stored the local CI record of the report (check H3g)
        result.update(local_ci_record.result(kept))
    return result | release_record.result(kept, posted=True)


execute = ops.executor(comment)
