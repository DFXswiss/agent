"""Executor `github.update_pull_request` (HOT-30; 05-runner.md section 12.1, 03-api.md section 9): a task changes the
title, the text, the draft state or the labels of a pull request in a repository it may use (the formal checks apply
the workgroup's repository list, the pre-check `precheck.repo_access` the resolved identity's access, as for every
`github.*` type). The type has no field that closes, merges or approves: merging stays `github.merge` with its own
rights profile, approving is no operation at all.

1. `GET /repos/{r}/pulls/{n}`: `404` is `not_found` and nothing is changed; the answer gives the pull request's node
   id and its draft state.
2. `title` or `body` given: `PATCH /repos/{r}/pulls/{n}` with exactly those fields; when the hub answered the
   registration with the address of the pull request's page without its number (PR-2279, `pull_page`, kept with the
   checks), the `body` sent has that address as its first line - every leading copy of it is taken off and it is put
   first, whatever the session sent (`pull_page.put_first`). Without that answer the text is sent as the session wrote
   it.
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
4. `draft` given and different from the current state: `true` sends GraphQL `convertPullRequestToDraft` with the
   node id (`client.graphql`; the REST API cannot change it); the same state sends nothing. A GraphQL refusal is
   `upstream_error`, one of type `NOT_FOUND` `not_found`. `false` sends nothing at all (WP-29b of ADR-1932): the hub
   decided Ready at the registration from its own facts (`agent_hub.operations.readying`) and its own writer marks the
   draft ready moments later (`agent_hub.prflow.ready`), so the result still shows the draft; without the hub's
   acceptance (an older hub) the update is `rights_denied` with `ready_rule=hub_outdated` (`ready`,
   `ready_target.carried_out`), checked right after step 1, so nothing of the update is written then. The GitHub
   client refuses every Ready write of a runner anyway (`ready_shapes`). Outside the core repositories the hub answers
   this device to write the Ready it accepted at exactly one head (`ready_target.parse_device`,
   docs/platform/pull-request-records.md): step 1 must read that head (else `rights_denied` with
   `ready_rule=stale_head` before any write), and after the other writes `write_ready` sends GraphQL
   `markPullRequestReadyForReview` (`TO_READY`) under the one permit `ready_shapes.device_ready`; an answer with
   another head is put back to draft at once (`TO_DRAFT`) and the update is `rights_denied` with
   `ready_rule=stale_head`; when GitHub refuses that way back it is logged and the refusal names it (`REVERT_FAILED`).
5. `{number, url, title, state, draft, labels}` after the change from the writes' own answers, `GET
   /repos/{r}/pulls/{n}` again only where an answer does not name its part (below; a title beyond 1024 characters is
   cut, labels outside the contract are left out; the result has no `truncated`).
6. The labels added `ci` (any case, trimmed: `label_names.has_ci`) to a pull request that is an open draft after the
   change: `POST /repos/{r}/actions/workflows/ci-after-review-1.yml/dispatches {ref: <default branch>, inputs: {pr}}`
   (`start_gate`, ADR-1145). The hub lets `ci` through only once a defect-free Review 1 comment names the head
   (ADR-983), and the gate reads that comment itself, so the label set after the comment starts the light checks
   without a second comment. A repository without the gate answers `404` and gets nothing; any refusal is logged
   (`runner.github gate ...`) and changes neither the labels nor the result. While the review records decide for the
   repository (the pre-check's facts of the label, `records_decided`, switch `records_decide`) nothing is sent and
   nothing is read for it (`gate=records`): the gate reads the comment, and the hub's flow starts the light checks on
   the Review 1 record.

An answer that does not fit the result contract is `upstream_error` (`ops.executor`).

ADR-2032 pull request B, always: step 5 reads nothing where GitHub's own answers to the writes give the result
completely - step 2's `PATCH /pulls/{n}` answers the whole pull request; step 3's issue `PATCH` answers number,
address, title, state, `draft` and labels; the company App's `POST`/`DELETE …/labels` answer the label list only and
the draft mutation `isDraft` only, so those two suffice only on top of step 2's answer. So an update of the title or
text, a label replacement, both together and either with `draft` true read nothing after the write; an update of
`draft` alone, the App's label steps without a text, an update that writes nothing, and an added `ci` whose gate needs
a default branch no answer names (a label replacement without a text) read step 5 at GitHub. With the switch
`hub_pull_facts`: the hub's facts are as old as its last read, and GitHub guards none of these writes with an expected
state, so step 1 takes them (`hubpull.facts`) instead of GitHub only where no decision rests on them
(`hub_may_answer`): on the first attempt (a retry must see what an earlier attempt wrote) of an update that sets no
`draft` (the mutation and the Ready refusal decide on the current draft state) and writes labels, if any, as one
replacement (the company App's label-by-label writes decide on the current labels; with a replacement only the gate's
dispatch reads the old labels, and a skipped dispatch is started by the CI controller's later poll). Everywhere else,
and without the hub's facts (the switch off, an older hub, stale or unkept facts), step 1 reads GitHub.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any
from urllib.parse import quote

from agent_runner.github import hubpull, label_ci, labeller, ops, pull_page, ready_rule, ready_shapes, ready_target
from agent_runner.github.client import GitHubClient, GitHubError
from agent_runner.github.issues import label_names
from agent_runner.github.label_names import has_ci, is_ci, names
from agent_runner.github.pulls import MAX_TITLE, cut
from agent_runner.operations import notice_record
from agent_runner.operations.extensions import OperationContext, OperationFailed

LABELS_STEP = "Labels"
GATE = "ci-after-review-1.yml"
"""The gate that starts the light checks of a pull request once a Review 1 comment names its head (ADR-902)."""
NODE_ID_RE = ready_rule.NODE_ID_RE
TEXT_FIELDS = ("title", "body")
TO_DRAFT = "mutation($id: ID!) { convertPullRequestToDraft(input: {pullRequestId: $id}) { pullRequest { isDraft } } }"
TO_READY = (
    "mutation($id: ID!) { markPullRequestReadyForReview(input: {pullRequestId: $id})"
    " { pullRequest { isDraft headRefOid } } }"
)
"""The Ready the hub accepted for this device outside the core repositories (`write_ready`), sent only inside
`ready_shapes.device_ready`."""
REVERT_FAILED = (
    "Putting it back to draft failed at GitHub, so it may be out of draft at a head no review named: set it to draft"
    " again with github.update_pull_request and draft true."
)
"""The sentence added to `ready_rule=stale_head` when the way back to draft failed (`_back_to_draft`)."""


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
    # step 1 read once (GitHub, or the hub's facts only where no decision rests on them: ADR-2032 pull request B,
    # module docstring); GitHub's own answers to the writes then make the result (`after`) where they suffice
    held = await hubpull.facts(ctx, repo, number) if hub_may_answer(ctx, client) else None
    current = held if held is not None else ops.obj((await client.request("GET", path)).data)
    after: dict[str, Any] | None = None
    head: str | None = None
    if params.get("draft") is False and ops.flag(current.get("draft")):
        head = ready(ctx, current)  # before any write: without the hub's acceptance nothing of the update is written
    texts = {name: params[name] for name in TEXT_FIELDS if name in params}
    prefix = pull_page.kept(getattr(ctx.operation, "checked", None))
    if "body" in texts and prefix is not None:
        # PR-2279: the hub's page address stays the first line, whatever the session sent
        texts["body"] = pull_page.put_first(str(texts["body"]), pull_page.address(prefix, number))
    if texts:
        after = ops.obj((await client.request("PATCH", path, body=texts)).data)  # the whole pull request
    if "labels" not in params:
        return await _rest(ctx, client, repo, number, current, labels=None, after=after, device_head=head)
    wanted, held_labels = list(params["labels"]), current.get("labels")
    if client.company_app is not None or ctx.data.get(labeller.MAY_LABEL) is True:
        labelled = (await client.request("PATCH", f"/repos/{repo}/issues/{number}", body={"labels": wanted})).data
        by = (client, client.company_app or labeller.AUTHOR)
        labelled_after = _labelled(after, labelled)
        return await _rest(ctx, client, repo, number, current, labels=by, after=labelled_after, device_head=head)
    added, removed = difference(wanted, held_labels)
    if not added and not removed:  # the account may not label, and the labels stay as they are: nothing is written
        ctx.context.log.write(f"runner.github labels operation_id={ctx.operation.id} pr={number} unchanged=true\n")
        return await _rest(ctx, client, repo, number, current, labels=None, after=after, device_head=head)
    adds_ci = any(is_ci(name) for name in added)
    writes = order(added, removed)
    # while the records decide no gate is started (`_rest`), so the company App's token needs no `actions: write`
    gated = adds_ci and not records_decided(ctx)
    async with labeller.labeller(ctx, client, repo, LABELS_STEP, gate=gated) as (writer, who):
        for done, (sign, name) in enumerate(writes):
            try:
                answered = await _one(writer, repo, number, sign, name)
            except GitHubError as error:
                marks = [f"{mark}{label}" for mark, label in writes]
                raise labeller.refused(f"Label {name}", who, error, (marks[:done], marks[done:])) from None
            after = _listed(after, answered)
        by_writer = (writer, who) if adds_ci else None
        return await _rest(ctx, client, repo, number, current, labels=by_writer, after=after, device_head=head)


def hub_may_answer(ctx: OperationContext, client: GitHubClient) -> bool:
    """Whether step 1 may take the hub's facts (module docstring): the first attempt of an update that sets no draft
    state and writes its labels, if any, as one replacement - never where the facts decide a write (the draft state,
    the difference of the company App's label writes) or a retry may follow an earlier attempt's own writes."""
    params = ctx.params
    replaces = client.company_app is not None or ctx.data.get(labeller.MAY_LABEL) is True
    return ctx.attempt == 1 and "draft" not in params and ("labels" not in params or replaces)


ISSUE_FIELDS = ("number", "html_url", "title", "state", "draft", "labels")
"""What the issue `PATCH …/issues/{n}` of a pull request answers of the result (`draft` where GitHub names it)."""


def _labelled(after: dict[str, Any] | None, answer: object) -> dict[str, Any] | None:
    """The result after the issue `PATCH …/issues/{n}`: its answer's number, address, title, state, draft state and
    labels over the text `PATCH`'s answer, if any; None - step 5 reads GitHub - when it does not name each of them."""
    issue = answer if isinstance(answer, dict) else {}
    found = {name: issue.get(name) for name in ISSUE_FIELDS}
    if type(found["number"]) is not int or not isinstance(found["html_url"], str):
        return None
    if not isinstance(found["title"], str) or found["state"] not in ("open", "closed"):
        return None
    if type(found["draft"]) is not bool or not isinstance(found["labels"], list):
        return None
    return {**(after or {}), **found}


def _listed(after: dict[str, Any] | None, answer: object) -> dict[str, Any] | None:
    """The result after one of the company App's label steps: `POST` and `DELETE …/labels` answer the issue's label list
    only, enough on top of the text `PATCH`'s whole answer; None - step 5 reads GitHub - without that answer."""
    return {**after, "labels": answer} if after is not None and isinstance(answer, list) else None


def _gate_base(pull: dict[str, Any]) -> bool:
    """Whether `pull` names the default branch the gate's dispatch needs (`start_gate`)."""
    base = pull.get("base")
    found = base.get("repo") if isinstance(base, dict) else None
    branch = found.get("default_branch") if isinstance(found, dict) else None
    return isinstance(branch, str) and bool(branch)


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


async def _one(writer: GitHubClient, repo: str, number: int, sign: str, name: str) -> object:
    """One label added (`+`: `POST …/labels {labels: [name]}`) or removed (`-`: `DELETE …/labels/{name}`) by the
    writer, and GitHub's answer (the issue's labels after the write); a refusal is raised to the caller, which names
    what was written and what not (`labeller.refused`)."""
    path = f"/repos/{repo}/issues/{number}/labels"
    if sign == "+":
        return (await writer.request("POST", path, body={"labels": [name]})).data
    return (await writer.request("DELETE", f"{path}/{quote(name, safe='')}")).data


async def _rest(
    ctx: OperationContext,
    client: GitHubClient,
    repo: str,
    number: int,
    current: dict[str, Any],
    *,
    labels: tuple[GitHubClient, str] | None,
    after: dict[str, Any] | None = None,
    device_head: str | None = None,
) -> dict[str, Any]:
    """Steps 4 to 6 (module docstring); `labels`: the writer of the labels and who it is, which also starts the gate;
    `after`: the pull request as GitHub's own answers to the writes leave it (ADR-2032 pull request B), else - and when
    the gate needs a default branch they do not name - step 5 reads it at GitHub; `device_head`: the head of a Ready
    the hub accepted for this device (`ready`), which `write_ready` writes."""
    params, path = ctx.params, f"/repos/{repo}/pulls/{number}"
    if params.get("draft") is True and not ops.flag(current.get("draft")):
        drafted = await client.graphql(TO_DRAFT, {"id": ops.text(current.get("node_id"), NODE_ID_RE)})
        after = None if after is None else _drafted(after, drafted)
    if device_head is not None:
        readied = await write_ready(ctx, client, current, device_head)
        after = None if after is None else _drafted(after, readied, "markPullRequestReadyForReview")
    gate = labels is not None and has_ci(params["labels"]) and not has_ci(current.get("labels"))
    if gate and records_decided(ctx):
        # the records decide: no gate, so no read of the default branch it would need either (`start_gate`)
        ctx.context.log.write(f"runner.github gate operation_id={ctx.operation.id} pr={number} gate=records\n")
        gate = False
    if after is None or (gate and not _gate_base(after)):
        after = ops.obj((await client.request("GET", path)).data)
    if labels is not None and gate:
        await start_gate(ctx, labels[0], repo, number, after)
    # check H3h: the reason the hub kept no notice record of this update, if any (`notice_record.result`)
    return {**result_of(after), **notice_record.result(getattr(ctx.operation, "checked", None))}


def _drafted(
    after: dict[str, Any], answer: dict[str, Any], mutation: str = "convertPullRequestToDraft"
) -> dict[str, Any] | None:
    """`after` with the draft state the draft mutation answered (`convertPullRequestToDraft`, or
    `markPullRequestReadyForReview` of `write_ready`); None - step 5 reads GitHub - without one."""
    found = answer.get(mutation)
    pull = found.get("pullRequest") if isinstance(found, dict) else None
    draft = pull.get("isDraft") if isinstance(pull, dict) else None
    return {**after, "draft": draft} if type(draft) is bool else None


def ready(ctx: OperationContext, current: dict[str, Any]) -> str | None:
    """Step 4 for `draft: false` on a draft (module docstring): the device writes nothing - the hub decided Ready at
    the registration and its own writer marks the pull request ready (`ready_target.carried_out`, WP-29b of ADR-1932);
    without the hub's acceptance `rights_denied` with `ready_rule=hub_outdated` and the log line `ready_refused`. The
    head the hub accepted the Ready for this device outside the core repositories, which `write_ready` writes later;
    `rights_denied` with `ready_rule=stale_head` when step 1 read another head (nothing of the update is written)."""
    try:
        head = ready_target.carried_out(getattr(ctx.operation, "checked", None))
    except OperationFailed:
        ops.ready_refused(ctx, "hub_outdated")
        raise
    read = ops.obj(current.get("head")).get("sha")
    if head is not None and (not isinstance(read, str) or read.lower() != head):
        ops.ready_refused(ctx, "stale_head")
        raise OperationFailed("rights_denied", message=ready_target.message("stale_head"))
    return head


async def write_ready(
    ctx: OperationContext, client: GitHubClient, current: dict[str, Any], head: str
) -> dict[str, Any]:
    """Step 4 of a Ready the hub accepted for this device outside the core repositories (module docstring): GraphQL
    `markPullRequestReadyForReview` of the node id under the one permit of `ready_shapes.device_ready`, and GitHub's
    answer. When the answer names another head than the accepted one (a push between step 1 and the write), the
    pull request goes back to draft at once (`TO_DRAFT`, ADR-1298: no unreviewed head leaves draft) and the update is
    `rights_denied` with `ready_rule=stale_head` (`_back_to_draft`, which names a failed way back as well)."""
    node = ops.text(current.get("node_id"), NODE_ID_RE)
    with ready_shapes.device_ready(ready_shapes.device_permit(getattr(ctx.operation, "checked", None), node)):
        answer = await client.graphql(TO_READY, {"id": node})
    found = answer.get("markPullRequestReadyForReview")
    pull = found.get("pullRequest") if isinstance(found, dict) else None
    written = pull.get("headRefOid") if isinstance(pull, dict) else None
    if not isinstance(written, str) or written.lower() != head:
        reverted = await _back_to_draft(ctx, client, node)
        ops.ready_refused(ctx, "stale_head")
        message = ready_target.message("stale_head")
        raise OperationFailed("rights_denied", message=message if reverted else f"{message} {REVERT_FAILED}")
    ctx.context.log.write(f"runner.github ready operation_id={ctx.operation.id} pr={ctx.params.get('number')}\n")
    return answer


async def _back_to_draft(ctx: OperationContext, client: GitHubClient, node: str) -> bool:
    """`TO_DRAFT` after a Ready GitHub wrote at another head (`write_ready`): True once the pull request is a draft
    again; False when GitHub refused the way back, with the log line `runner.github ready_revert_failed` and its kind,
    so the update fails closed with `REVERT_FAILED` instead of leaving an unreviewed head out of draft unsaid."""
    try:
        await client.graphql(TO_DRAFT, {"id": node})
    except GitHubError as error:
        ctx.context.log.write(
            f"runner.github ready_revert_failed operation_id={ctx.operation.id} pr={ctx.params.get('number')}"
            f" kind={error.kind}\n"
        )
        return False
    return True


async def start_gate(ctx: OperationContext, client: GitHubClient, repo: str, number: int, pull: dict[str, Any]) -> None:
    """Step 6 (module docstring): the label `ci` this update added to an open draft starts the gate of the light checks
    for its head (`GATE`, ADR-1145) - the gate itself checks the defect-free Review 1 comment of the current head among
    every comment of the pull request, so the label set after that comment starts the light checks without a second
    comment. A repository without the gate (`404`) gets nothing; any other refusal is logged and leaves the labels as
    they are (the CI controller starts the gate on a later poll, `agent_runner.ci.controller`, step 1b). While the
    review records decide for the repository (`records_decided`) its only caller `_rest` does not call it: the gate
    reads the Review 1 comment and starts nothing then, and the hub's flow starts the light checks on the Review 1
    record."""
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


def records_decided(ctx: OperationContext) -> bool:
    """The review records decide for the pull request's repository: the pre-check's facts of the label `ci` say so
    (`label_ci.Facts.records`, the hub's answer of `review_records.read`, switch `records_decide`), kept with the
    operation in the facts behind a refusal (`label_ci.DETAIL` of the pre-check's data, `ctx.data`, as
    `labeller.MAY_LABEL`; `Facts.detail` - the registration's `label_ci` does not carry it). Without them - no label
    `ci`, an older runner's operation - False."""
    facts = ctx.data.get(label_ci.DETAIL) if isinstance(ctx.data, Mapping) else None
    return isinstance(facts, Mapping) and facts.get("records") is True


execute = ops.executor(update_pull_request)
