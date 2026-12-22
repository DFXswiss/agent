"""Executor `github.update_pull_request` (HOT-30; 05-runner.md section 12.1, 03-api.md section 9): a task changes the
title, the text, the draft state or the labels of a pull request in a repository it may use (the formal checks apply
the workgroup's repository list, the pre-check `precheck.repo_access` the resolved identity's access, as for every
`github.*` type). The type has no field that closes, merges or approves: merging stays `github.merge` with its own
rights profile, approving is no operation at all.

1. `GET /repos/{r}/pulls/{n}`: `404` is `not_found` and nothing is changed; the answer gives the pull request's node
   id and its draft state.
2. `title` or `body` given: `PATCH /repos/{r}/pulls/{n}` with exactly those fields.
3. `labels` given: `PATCH /repos/{r}/issues/{n} {labels}` (GitHub keeps a pull request's labels on its issue; the list
   replaces every label, `[]` removes them all) - with the operation's own account when the pre-check found that it
   may label (`labeller.MAY_LABEL`). For an account that may not (the role read: GitHub drops its labels silently) the
   company App `dfx-agent` writes exactly the requested difference to the labels of step 1 (`difference`), one label
   at a time - `POST …/labels {labels: [name]}` for each added label, `DELETE …/labels/{name}` for each removed one,
   never a replacement of the whole set; an added `ci` last, after every other write succeeded (`order`) - and sends
   the gate's dispatch of step 6 when `ci` is newly added (`labeller.labeller`, widened by `app.GATE` only then; the
   production incident of 2026-12-22). No difference writes nothing (log line `labels … unchanged=true`). A refused
   write names the step with its label, the writer, the request, GitHub's status and the writes already done and not
   done (`Label <name> refused by <writer>: …; already written: +bug; not written: -old, +ci.`, `labeller.refused`;
   the earlier writes stay); no App on the device fails
   visibly (`labeller.NO_APP`). The hub's rule of `ci` (`label_forbidden`, ADR-983) holds as before.
4. `draft` given and different from the current state: GraphQL `convertPullRequestToDraft` (`true`) or
   `markPullRequestReadyForReview` (`false`) with the node id (`client.graphql`; the REST API cannot change it). The
   same state sends nothing. A GraphQL refusal is `upstream_error`, one of type `NOT_FOUND` `not_found`.
   `false` takes a draft out of draft only through the Ready rule (`ready_rule`, ADR-1298), checked in the pre-check
   (`text_gate.ready_checked`) and once more here right before the mutation (`ready`): Review 1 and a clean Review 2
   of exactly the current head, never while a person's draft hold stands (ADR-1905); else `rights_denied` with
   `ready_rule=<code>`. The mutation is sent under the rule's permit; the client refuses it without one.
5. `GET /repos/{r}/pulls/{n}` again -> `{number, url, title, state, draft, labels}` after the change (a title beyond
   1024 characters is cut, labels outside the contract are left out; the result has no `truncated`).
6. The labels added `ci` (any case, trimmed: `label_names.has_ci`) to a pull request that is an open draft after the
   change: `POST /repos/{r}/actions/workflows/ci-after-review-1.yml/dispatches {ref: <default branch>, inputs: {pr}}`
   (`start_gate`, ADR-1145). The hub lets `ci` through only once a defect-free Review 1 comment names the head
   (ADR-983), and the gate reads that comment itself, so the label set after the comment starts the light checks
   without a second comment. A repository without the gate answers `404` and gets nothing; any refusal is logged
   (`runner.github gate ...`) and changes neither the labels nor the result.

An answer that does not fit the result contract is `upstream_error` (`ops.executor`).
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import quote

from agent_runner.github import labeller, ops, ready_rule
from agent_runner.github.client import GitHubClient, GitHubError
from agent_runner.github.issues import label_names
from agent_runner.github.label_names import has_ci, is_ci, names
from agent_runner.github.pulls import MAX_TITLE, cut
from agent_runner.operations.extensions import OperationContext, OperationFailed

LABELS_STEP = "Labels"
GATE = "ci-after-review-1.yml"
"""The gate that starts the light checks of a pull request once a Review 1 comment names its head (ADR-902)."""
NODE_ID_RE = ready_rule.NODE_ID_RE
TEXT_FIELDS = ("title", "body")
TO_DRAFT = "mutation($id: ID!) { convertPullRequestToDraft(input: {pullRequestId: $id}) { pullRequest { isDraft } } }"
TO_READY = (
    "mutation($id: ID!) { markPullRequestReadyForReview(input: {pullRequestId: $id}) { pullRequest { isDraft } } }"
)


def result_of(pull: dict[str, Any]) -> dict[str, Any]:
    """The result fields of a pull request answer (`GitHubError` when it does not fit the contract)."""
    state = pull.get("state")
    if state not in ("open", "closed"):
        raise ops.invalid()
    title, _cut = cut(ops.text(pull.get("title"), re.compile(r"^.*$", re.S)), MAX_TITLE)
    labels, _left_out = label_names(pull.get("labels", []))
    return {
        "number": ops.integer(pull.get("number"), ops.MAX_NUMBER),
        "url": ops.text(pull.get("html_url"), ops.URL_RE),
        "title": title,
        "state": state,
        "draft": ops.flag(pull.get("draft")),
        "labels": labels,
    }


async def update_pull_request(ctx: OperationContext, client: GitHubClient) -> dict[str, Any]:
    params = ctx.params
    repo, number = str(params["repo"]), int(params["number"])
    path = f"/repos/{repo}/pulls/{number}"
    current = ops.obj((await client.request("GET", path)).data)
    texts = {name: params[name] for name in TEXT_FIELDS if name in params}
    if texts:
        await client.request("PATCH", path, body=texts)
    if "labels" not in params:
        return await _rest(ctx, client, repo, number, current, labels=None)
    wanted, held = list(params["labels"]), current.get("labels")
    if client.company_app is not None or ctx.data.get(labeller.MAY_LABEL) is True:
        await client.request("PATCH", f"/repos/{repo}/issues/{number}", body={"labels": wanted})
        return await _rest(ctx, client, repo, number, current, labels=(client, client.company_app or labeller.AUTHOR))
    added, removed = difference(wanted, held)
    if not added and not removed:  # the account may not label, and the labels stay as they are: nothing is written
        ctx.context.log.write(f"runner.github labels operation_id={ctx.operation.id} pr={number} unchanged=true\n")
        return await _rest(ctx, client, repo, number, current, labels=None)
    adds_ci = any(is_ci(name) for name in added)
    writes = order(added, removed)
    async with labeller.labeller(ctx, client, repo, LABELS_STEP, gate=adds_ci) as (writer, who):
        for done, (sign, name) in enumerate(writes):
            try:
                await _one(writer, repo, number, sign, name)
            except GitHubError as error:
                marks = [f"{mark}{label}" for mark, label in writes]
                raise labeller.refused(f"Label {name}", who, error, (marks[:done], marks[done:])) from None
        return await _rest(ctx, client, repo, number, current, labels=(writer, who) if adds_ci else None)


def order(added: list[str], removed: list[str]) -> list[tuple[str, str]]:
    """The writes of the company App (`+name` added, `-name` removed): every other added label, then every removed
    one, and an added `ci` last - only after all of them succeeded, so a refusal partway never leaves `ci` behind
    without the gate's dispatch (a repeat would see `ci` present and dispatch nothing)."""
    plain = [("+", name) for name in added if not is_ci(name)]
    return plain + [("-", name) for name in removed] + [("+", name) for name in added if is_ci(name)]


def _key(name: str) -> str:
    """GitHub matches label names without regard to case; `ci` also with surrounding whitespace (`is_ci`)."""
    return name.strip().casefold()


def difference(wanted: list[Any], held: object) -> tuple[list[str], list[str]]:
    """The labels `wanted` adds to and removes from the labels the pull request holds (`held`, as GitHub answered them
    in step 1), each once, in the order given: the writes of the company App for an account that may not label."""
    have = [name for name in names(held) if isinstance(name, str)]
    want = [str(name) for name in wanted]
    return _missing(want, have), _missing(have, want)


def _missing(names_of: list[str], other: list[str]) -> list[str]:
    """The names of `names_of` that `other` does not hold (`_key`), each once, in their order."""
    seen = {_key(name) for name in other}
    found: list[str] = []
    for name in names_of:
        if _key(name) not in seen:
            seen.add(_key(name))
            found.append(name)
    return found


async def _one(writer: GitHubClient, repo: str, number: int, sign: str, name: str) -> None:
    """One label added (`+`: `POST …/labels {labels: [name]}`) or removed (`-`: `DELETE …/labels/{name}`) by the
    writer; a refusal is raised to the caller, which names what was written and what not (`labeller.refused`)."""
    path = f"/repos/{repo}/issues/{number}/labels"
    if sign == "+":
        await writer.request("POST", path, body={"labels": [name]})
    else:
        await writer.request("DELETE", f"{path}/{quote(name, safe='')}")


async def _rest(
    ctx: OperationContext,
    client: GitHubClient,
    repo: str,
    number: int,
    current: dict[str, Any],
    *,
    labels: tuple[GitHubClient, str] | None,
) -> dict[str, Any]:
    """Steps 4 to 6 (module docstring); `labels`: the writer of the labels and who it is, which also starts the gate."""
    params, path = ctx.params, f"/repos/{repo}/pulls/{number}"
    if "draft" in params and bool(params["draft"]) != ops.flag(current.get("draft")):
        node = ops.text(current.get("node_id"), NODE_ID_RE)
        if params["draft"]:
            await client.graphql(TO_DRAFT, {"id": node})
        else:
            await ready(ctx, client, repo, number, current)
    after = ops.obj((await client.request("GET", path)).data)
    if labels is not None and has_ci(params["labels"]) and not has_ci(current.get("labels")):
        await start_gate(ctx, labels[0], repo, number, after)
    return result_of(after)


async def ready(ctx: OperationContext, client: GitHubClient, repo: str, number: int, pull: dict[str, Any]) -> None:
    """Step 4 for `draft: false` (module docstring): the Ready rule once more, right before the mutation - the head may
    have moved since the pre-check (`ready_rule`, ADR-1298; the rule reads the pull request again and refuses when its
    head is no longer the one of step 1); a refusal is `rights_denied` with `ready_rule=<code>` and the log line
    `ready_refused`. The mutation goes out under the rule's permit for exactly this pull request (`ready_rule.permit`);
    without it the client refuses it."""
    try:
        found = await ready_rule.check(client, repo, number, pull)
    except ready_rule.Denied as denied:
        ops.ready_refused(ctx, denied.code)
        raise OperationFailed(
            "rights_denied", message=ready_rule.refusal_text(denied.code, denied.model, denied.note)
        ) from None
    with ready_rule.permit(found):
        await client.graphql(TO_READY, {"id": found.node_id})


async def start_gate(ctx: OperationContext, client: GitHubClient, repo: str, number: int, pull: dict[str, Any]) -> None:
    """Step 6 (module docstring): the label `ci` this update added to an open draft starts the gate of the light checks
    for its head (`GATE`, ADR-1145) - the gate itself checks the defect-free Review 1 comment of the current head among
    every comment of the pull request, so the label set after that comment starts the light checks without a second
    comment. A repository without the gate (`404`) gets nothing; any other refusal is logged and leaves the labels as
    they are (the CI controller starts the gate on a later poll, `agent_runner.ci.controller`, step 1b)."""
    base = pull.get("base")
    found = base.get("repo") if isinstance(base, dict) else None
    branch = found.get("default_branch") if isinstance(found, dict) else None
    if pull.get("state") != "open" or pull.get("draft") is not True or not isinstance(branch, str) or not branch:
        return
    try:
        await client.request(
            "POST",
            f"/repos/{repo}/actions/workflows/{GATE}/dispatches",
            body={"ref": branch, "inputs": {"pr": str(number)}},
        )
    except GitHubError as error:
        outcome = "absent" if error.kind == "not_found" else f"refused:{error.kind}"
    else:
        outcome = "dispatched"
    ctx.context.log.write(f"runner.github gate operation_id={ctx.operation.id} pr={number} gate={outcome}\n")


execute = ops.executor(update_pull_request)
