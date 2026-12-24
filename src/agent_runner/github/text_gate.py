"""The comment gate: the pre-check of `github.comment`, `github.create_pull_request` and `github.update_pull_request`
(ADR-382; RUN-07's registry hook `op_prechecks.PRECHECKS`).

`checked(request)` runs the repository check of every type with `repo` (`precheck.repo_access`) and then judges the
text the operation leaves on GitHub (`text_rules.written`: `params.body`, the empty text of a new pull request without
one; an update without `body` leaves the text as it is and is not judged) with `text_rules`. A text with nothing in it
is refused at once (`summary_missing`). Then:

1. A comment: the refusals of its kind (`text_rules.shape`: report and review in one comment, a review or review
   results without the machine block, a local CI report whose block does not parse). An A38 review comment and a
   local CI report then keep their own format check; an A38 review comment is posted only when the guard would count
   it (`github.a38`). Every other comment follows the team rule (`text_rules.TEAM`), without a GitHub request: a
   repository's `Visible summary:` line is its rule of the pull request text, not of comments.
2. A pull request text: no review block, no review record's title, no local CI report marker and no review results
   (`text_rules.pull_shape`, also for its title, pointer `/params/title`; KONZEPT E-80), then the visible rule its
   repository states: the `Visible summary:` line of its `CONTRIBUTING.md` (`.github/`, the root, `docs/`: GitHub's
   own order) at the base branch of the pull request (`params.base` of a new one, `base.ref` of an existing one, the
   default branch when GitHub names none). A file without that line, or no file, leaves the team rule. Under either
   rule the summary may be followed by the visible sections `Production impact` and `Depends on`
   (`text_rules.sections`, ADR-702).
3. The required parts of that rule (CONTRIBUTING.md "Pull request text", the single binding definition; ADR-702 as
   amended on 2026-12-14; `text_rules.title_of`, `text_rules.required`): a title the operation sets starts with the
   first eight characters of the session id and ` - ` (`title_prefix`), and a text it sets shows both sections, or
   `Production impact: none - docs only` for a Markdown-only pull request (`section_missing`, `docs_only_impact`).
   Whether the pull request is Markdown-only is read at GitHub (`pull_text`): a new one by GitHub's compare of its base
   with its head (the identity's fork's branch when the repository check routed it there), an existing one by its
   changed files. Only the parts the operation sets are judged: an update of the title alone is not held back by a
   text that breaks the rule (it may be the fix of the title), and an update of the text needs a text that keeps the
   whole rule. An update of labels or the draft state alone is not judged. A release pull request of the release
   automation (`pull_text.release_of`) is exempt. Fail closed: a rule or a file list that does not read is
   `upstream_error` (`UNREADABLE`, `FILES_UNREADABLE`), an update of a pull request GitHub does not know whose text
   needs the sections `not_found`. A refusal of the title has the pointer `/params/title`, of the text `/params/body`.
   An existing pull request whose text changed outside the platform is marked by the central watch, and its merge is
   refused (`merge`, `automerge`).
4. Draft (ADR-1298, the owner's order of 2026-12-15): after the text, a new pull request is opened only as a draft
   (`new_pull_draft`, `rights_denied` with the pointer `/params/draft` and `ready_rule=new_pull_not_draft`, a local
   rejection like the text rule's). An update with `draft` false is judged by no rule of this device (WP-29b of
   ADR-1932): `ready_checked` reads the pull request and names the target for the hub (`ready_target`), which decides
   Ready from its own facts at the registration; a read that fails is `upstream_error` (`READY_UNREADABLE`).

A refusal is `params_invalid` with the pointer `/params/body` and `text_rules.message`: it is registered as a local
rejection (05-runner.md section 12 step 2), so the hub records it in the task's operations and its audit, no dedupe
slot is taken and the corrected text can be sent at once. Nothing is rewritten. A failure to read the rule at GitHub
is `upstream_error` (a pre-check is not retried; the session may request the operation again).

Before all of this, and for every type of `TEXT_FIELDS` (also issues and commit messages), `vendor_free` refuses a
text that names a vendor or model of AI, carries a generated-with footer or a co-author trailer of AI (ADR-657), with
the pointer of the parameter and the place in the text; the GitHub client refuses such a text once more for every
write request (`client.TextRefused`). First of all, an A38 review comment's model fields are checked against the
models of the task's subagent sessions (`review_models`, `a38_models`, KONZEPT E-80): a record that does not name the
model its review session ran with is refused, and only its verified model texts pass the name rule, in its title,
lane and machine-block lines.

After all of this, for every type that sets labels (`label_ci.LABEL_TYPES`: `github.update_pull_request`,
`github.create_issue`, `github.update_issue`), `labelled` reads the facts of the label `ci` into the pre-check data for
the hub, which decides (ADR-983); it refuses nothing itself. While the review records decide, the Review 1 of a pull
request is the hub's record of its head (`review_records.read`, `label_ci.read_facts`).
"""

from __future__ import annotations

import functools
from collections.abc import Mapping
from contextvars import ContextVar
from typing import Any

from agent_runner.github import (
    a38_models,
    hubpull,
    identity,
    label_ci,
    label_names,
    ops,
    precheck,
    pull_page,
    pull_text,
    ready_rule,
    ready_target,
    review_records,
    text_rules,
    vendor_names,
)
from agent_runner.github.client import GitHubClient, GitHubError
from agent_runner.operations.extensions import CheckFailed, PrecheckRequest, PrecheckResult

COMMENT = "github.comment"
CREATE_PULL = text_rules.CREATE_PULL
GATED = (COMMENT, CREATE_PULL, "github.update_pull_request")
"""Every operation type that writes a comment or a pull request text (a test compares them with the contracts)."""
CONTRIBUTING = pull_text.CONTRIBUTING
POINTER = "/params/body"
UNREADABLE = "The comment rules of the repository could not be read at GitHub."
FILES_UNREADABLE = (
    "The changed files of the pull request could not be read at GitHub, and the rule of the pull request text depends"
    " on them (Markdown-only or not); request the operation again."
)
NO_PULL = "The pull request does not exist."
DRAFT_POINTER = "/params/draft"
PULL = "pull"
_SEEN: ContextVar[dict[str, dict[str, Any] | None] | None] = ContextVar("text_gate_seen", default=None)
"""GitHub's answer of the pull request within one pre-check (`checked`, ADR-2032 pull request B): the text rule, the
Ready target and the facts of the label `ci` each read the same pull request, so it is read once and handed on."""
READY_UNREADABLE = (
    "The pull request could not be read at GitHub, and the hub's Ready decision needs its head (ADR-1298, ADR-1932);"
    " request the operation again."
)


TEXT_FIELDS: dict[str, tuple[str, ...]] = {
    COMMENT: ("body",),
    CREATE_PULL: ("title", "body"),
    "github.update_pull_request": ("title", "body", "labels"),
    "github.create_issue": ("title", "body", "labels"),
    "github.update_issue": ("title", "body", "labels"),
    "github.commit": ("message",),
}
"""Every operation type a session sends a text to GitHub with, and the parameters that hold it (ADR-657; a test
compares them with the contracts)."""


def refused(broken: list[text_rules.Broken]) -> CheckFailed:
    return CheckFailed("params_invalid", pointers=[POINTER], message=text_rules.message(broken))


def vendor_free(request: PrecheckRequest, permitted: frozenset[str] = frozenset()) -> None:
    """Refuse a text that names a vendor or model of AI, carries a generated-with footer or a co-author trailer of AI
    (`vendor_names`, ADR-657): `params_invalid` with the pointer of the parameter and the place in it. Pure: it sends
    no request itself; the pre-checks run it after the identity resolution (`identity.resolved`, which reads the
    account at GitHub) and before the repository check and anything that is written. `permitted`: the verified model
    texts of an A38 review record (`review_models`, KONZEPT E-80)."""
    fields = TEXT_FIELDS.get(request.operation.type, ())
    found = vendor_names.first_refusal(
        {name: request.params[name] for name in fields if name in request.params}, permitted
    )
    if found is not None:
        name, message = found
        raise CheckFailed("params_invalid", pointers=[f"/params/{name}"], message=message)


async def issue_checked(request: PrecheckRequest) -> PrecheckResult:
    """`github.create_issue` and `github.update_issue`: no vendor or model name of AI (`vendor_free`),
    `precheck.repo_access`, then the label `ci` (`labelled`)."""
    vendor_free(request)
    return await labelled(request, await precheck.repo_access(request))


async def labelled(request: PrecheckRequest, result: PrecheckResult) -> PrecheckResult:
    """The facts of the label `ci` of the types that set labels (`label_ci`, ADR-983), read at GitHub with the resolved
    identity - nothing is read when the labels leave out `ci`, or for a new issue - into the pre-check data: the
    registration carries them to the hub, which decides (`agent_hub.operations.labels`). Nothing is refused here; a
    fact that does not read stays unknown, and the hub refuses on it."""
    if request.operation.type not in label_ci.LABEL_TYPES:
        return result
    params, kind = request.params, request.operation.type
    if not label_names.has_ci(params.get("labels")):
        facts = label_ci.Facts(requested=False)
    elif kind == "github.create_issue":
        facts = label_ci.Facts(requested=True, present=False, review1=False)
    else:
        try:
            async with ops.identity_client(request.context, request.operation, identity.current().data()) as client:
                repo, number = str(params["repo"]), int(str(params["number"]))
                if kind != "github.update_pull_request":
                    facts = await label_ci.read_facts(client, repo, number, kind)
                else:  # the pre-check's one read of the pull request (`_pull_of`); None: GitHub knows none
                    pull = await _pull_of(client, request)
                    facts = label_ci.Facts(requested=True)
                    if pull is not None:
                        reviews = functools.partial(review_records.read, request.context)  # `records_decide`
                        facts = await label_ci.read_facts(client, repo, number, kind, pull=pull, reviews=reviews)
        except (ops.NotConnected, GitHubError):
            facts = label_ci.Facts(requested=True)
    data = {**result.data, label_ci.DATA: facts.registration(), label_ci.DETAIL: facts.detail()}
    return PrecheckResult(dedupe=result.dedupe, data=data)


async def _pull_of(
    client: GitHubClient, request: PrecheckRequest, need: tuple[str, ...] | None = None
) -> dict[str, Any] | None:
    """The pull request an update writes to (`GET /pulls/{n}`), None when GitHub knows none. `need`: the hub's facts
    may stand in when they hold these fields (`hubpull.facts`, ADR-2032 pull request B); None: always GitHub (the Ready
    target names the repository as GitHub spells it, which the hub does not keep). Within one pre-check (`checked`)
    GitHub's answer is read once and handed to every step that asks again (`_SEEN`); it is never shared between
    operations, and the hub's facts are never kept there."""
    params = request.params
    seen = _SEEN.get()
    if seen is not None and PULL in seen:
        return seen[PULL]
    if need is not None:
        found = await hubpull.facts(request, str(params["repo"]), int(str(params["number"])), need)
        if found is not None:
            return found
    pull: dict[str, Any] | None = None  # None: no such pull request, the default branch's rule; the update fails there
    try:
        answer = await client.request("GET", f"/repos/{params['repo']}/pulls/{params['number']}")
    except GitHubError as error:
        if error.kind != "not_found":
            raise
    else:
        pull = ops.obj(answer.data)
    if seen is not None:
        seen[PULL] = pull
    return pull


def _base_of(pull: dict[str, Any] | None) -> str | None:
    base = None if pull is None else pull.get("base")
    ref = base.get("ref") if isinstance(base, dict) else None
    return ref if isinstance(ref, str) and ref else None


async def base_ref(client: GitHubClient, request: PrecheckRequest) -> str | None:
    """The branch whose `CONTRIBUTING.md` binds the text; None: the default branch."""
    if request.operation.type == CREATE_PULL:
        return str(request.params["base"])
    return _base_of(await _pull_of(client, request))


contributing = pull_text.contributing


async def binding_rule(request: PrecheckRequest) -> text_rules.Rule:
    """The repository's rule, else the team rule (module docstring, step 2)."""
    return (await read_facts(request, files=False)).rule


def _head(request: PrecheckRequest, data: Mapping[str, Any]) -> str:
    """The head a new pull request is opened from: the identity's fork's branch when the pre-check routed it there."""
    routed = data.get("fork")
    if isinstance(routed, dict) and isinstance(routed.get("head"), str):
        return str(routed["head"])
    return str(request.params["head"])


async def read_facts(
    request: PrecheckRequest, *, files: bool, data: Mapping[str, Any] | None = None
) -> pull_text.Facts:
    """The rule of the pull request text (module docstring, step 2) and, with `files` and a rule that requires the
    sections, whether the pull request changes only Markdown files (`pull_text`); whether it is a release pull request.
    Fail closed: a rule or a file list that does not read is `upstream_error`, a pull request GitHub does not know
    while the sections must be judged `not_found`."""
    repo = str(request.params["repo"])
    reading = UNREADABLE
    try:
        async with ops.identity_client(request.context, request.operation, identity.current().data()) as client:
            if request.operation.type == CREATE_PULL:
                base = str(request.params["base"])
                rule = await pull_text.rule_at(client, repo, base)
                if not (files and rule.sections):
                    return pull_text.Facts(rule, False, False)
                reading = FILES_UNREADABLE
                return pull_text.Facts(
                    rule, await pull_text.compared(client, repo, base, _head(request, data or {})), False
                )
            pull = await _pull_of(client, request, ("changed_files",) if files else ())
            rule = await pull_text.rule_at(client, repo, _base_of(pull))
            if pull is None:
                if files and rule.sections:
                    raise CheckFailed("not_found", message=NO_PULL)
                return pull_text.Facts(rule, False, False)
            release = pull_text.release_of(pull, repo)
            if not (files and rule.sections) or release:
                return pull_text.Facts(rule, False, release)
            reading = FILES_UNREADABLE
            number = int(str(request.params["number"]))
            changed = pull.get("changed_files")
            docs = await pull_text.markdown_only(client, repo, number, changed)
            return pull_text.Facts(rule, docs, False, pull_text.over_ceiling(changed))
    except ops.NotConnected:
        raise CheckFailed("github_not_connected", message=ops.NOT_CONNECTED) from None
    except GitHubError:
        raise CheckFailed("upstream_error", message=reading) from None


async def judge(request: PrecheckRequest, data: Mapping[str, Any] | None = None) -> None:
    """Raise the refusal of the text the operation writes (module docstring); `data`: the repository check's pre-check
    data (the fork a new pull request's head was routed to)."""
    title = request.params.get("title")
    if request.operation.type != COMMENT and isinstance(title, str):
        broken = text_rules.pull_shape(title)
        if broken:
            raise CheckFailed("params_invalid", pointers=["/params/title"], message=text_rules.message(broken))
    body = text_rules.written(request.operation.type, request.params)
    if body is not None and not body.strip():
        raise refused([text_rules.MISSING])
    if request.operation.type == COMMENT:
        assert body is not None  # a comment always has its body
        flagged = request.params.get("a38_review") is True
        broken = text_rules.shape(body, a38_review=flagged)
        if broken:
            raise refused(broken)
        if text_rules.exempt(body, a38_review=flagged):
            return
        broken = text_rules.summary(body, text_rules.TEAM)
        if broken:
            raise refused(broken)
        return
    if body is not None:
        broken = text_rules.pull_shape(body)
        if broken:
            raise refused(broken)
    elif not isinstance(title, str):
        return  # an update of labels or the draft state alone writes no text
    await _judge_pull(request, title if isinstance(title, str) else None, body, data)


async def _judge_pull(
    request: PrecheckRequest, title: str | None, body: str | None, data: Mapping[str, Any] | None
) -> None:
    """The parts of a pull request text the operation sets, under the repository's rule (module docstring, step 3):
    the title when it sets one, the text when it sets one; a release pull request of the release automation is
    exempt."""
    facts = await read_facts(request, files=body is not None, data=data)
    if facts.release:
        return
    titled = [] if title is None else text_rules.title_of(title, facts.rule)
    written: list[text_rules.Broken] = []
    if body is not None:
        on = pull_page.published()  # the hub's switch `pull_page_link`, as the hub publishes it (PR-2279)
        found = text_rules.summary(body, facts.rule, pull=True, page_line=on)
        written = found + text_rules.required(
            body, facts.rule, markdown_only=facts.markdown_only, many=facts.many, page_line=on
        )
    if titled or written:
        pointers = (["/params/title"] if titled else []) + ([POINTER] if written else [])
        broken = list(dict.fromkeys([*titled, *written]))
        raise CheckFailed("params_invalid", pointers=pointers, message=text_rules.message(broken))


async def review_models(request: PrecheckRequest) -> frozenset[str]:
    """For an A38 review comment (`text_rules.kind`): its model fields checked against the models of the task's
    subagent sessions (`a38_models.checked`, KONZEPT E-80), and the verified texts; empty for any other text."""
    body = request.params.get("body")
    if request.operation.type != COMMENT or not isinstance(body, str):
        return frozenset()
    flagged = request.params.get("a38_review") is True
    if text_rules.kind(body, a38_review=flagged) != text_rules.REVIEW or text_rules.shape(body, a38_review=flagged):
        return frozenset()  # no review record, or one the gate refuses by its kind anyway (`judge`)
    return frozenset(await a38_models.checked(request, body))


def new_pull_draft(request: PrecheckRequest) -> None:
    """A new pull request is a draft (ADR-1298): `github.create_pull_request` whose effective `draft` (the formal checks
    fill it from `pr_draft_default`) is not true is `rights_denied` with `ready_rule=new_pull_not_draft`."""
    if request.operation.type == CREATE_PULL and request.params.get("draft") is not True:
        raise CheckFailed(
            "rights_denied", pointers=[DRAFT_POINTER], message=ready_rule.refusal_text("new_pull_not_draft")
        )


async def ready_checked(request: PrecheckRequest) -> dict[str, Any]:
    """The target of a Ready for the hub (`ready_target`, WP-29b of ADR-1932) of every `github.update_pull_request`:
    `wanted` false without `draft` false, else the pull request as GitHub answers it - `wanted` true with its head for
    a draft. Nothing is refused here: the hub decides Ready from its own facts (`agent_hub.operations.readying`).
    Outside the core repositories the facts the hub cannot read itself are named beside it (`ready_outside.facts`). A
    read that fails is `upstream_error`, as the rest of the gate; empty for every other type."""
    from agent_runner.github import ready_outside  # noqa: PLC0415 - it imports the readers of merge and auto-merge

    if request.operation.type != ready_target.TYPE:
        return {}
    if request.params.get("draft") is not False:
        return {ready_target.DATA: {"wanted": False}}
    outside: dict[str, Any] | None = None
    try:
        async with ops.identity_client(request.context, request.operation, identity.current().data()) as client:
            pull = await _pull_of(client, request)
            actor = ready_target.actor_of(client)
            found = ready_target.facts_of(request.params, pull)
            if found["wanted"] and pull is not None:
                outside = await ready_outside.facts(request.context, client, str(found["repo"]), pull)
    except ops.NotConnected:
        raise CheckFailed("github_not_connected", message=ops.NOT_CONNECTED) from None
    except GitHubError:
        raise CheckFailed("upstream_error", message=READY_UNREADABLE) from None
    if not found["wanted"]:
        return {ready_target.DATA: found}
    named = found if actor is None else {**found, "actor": actor}
    return {ready_target.DATA: named if outside is None else {**named, ready_target.OUTSIDE: outside}}


async def checked(request: PrecheckRequest) -> PrecheckResult:
    """The model of an A38 review record (`review_models`), no other vendor or model name of AI (`vendor_free`),
    `precheck.repo_access`, the gate (module docstring), then a new pull request only as a draft (`new_pull_draft`)
    and the Ready rule of a draft change (`ready_checked`). The verified model texts go to the executor in the data
    (`a38_models.DATA_KEY`). GitHub's answer of the pull request is read once for all of it (`_SEEN`)."""
    seen = _SEEN.set({})
    try:
        permitted = await review_models(request)
        vendor_free(request, permitted)
        result = await precheck.repo_access(request)
        await judge(request, result.data)
        new_pull_draft(request)
        target = await ready_checked(request)
        if permitted:
            data = {**result.data, a38_models.DATA_KEY: sorted(permitted)}
            result = PrecheckResult(dedupe=result.dedupe, data=data)
        if target:
            result = PrecheckResult(dedupe=result.dedupe, data={**result.data, **target})
        return await labelled(request, result)
    finally:
        _SEEN.reset(seen)
