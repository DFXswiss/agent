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
the hub, which decides (ADR-983); it refuses nothing itself.
"""

from __future__ import annotations

import base64
import binascii

from agent_runner.github import a38_models, identity, label_ci, label_names, ops, precheck, text_rules, vendor_names
from agent_runner.github.client import GitHubClient, GitHubError
from agent_runner.operations.extensions import CheckFailed, PrecheckRequest, PrecheckResult

COMMENT = "github.comment"
CREATE_PULL = text_rules.CREATE_PULL
GATED = (COMMENT, CREATE_PULL, "github.update_pull_request")
"""Every operation type that writes a comment or a pull request text (a test compares them with the contracts)."""
CONTRIBUTING = (".github/CONTRIBUTING.md", "CONTRIBUTING.md", "docs/CONTRIBUTING.md")
POINTER = "/params/body"
UNREADABLE = "The comment rules of the repository could not be read at GitHub."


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
                facts = await label_ci.read_facts(client, str(params["repo"]), int(str(params["number"])), kind)
        except (ops.NotConnected, GitHubError):
            facts = label_ci.Facts(requested=True)
    data = {**result.data, label_ci.DATA: facts.registration(), label_ci.DETAIL: facts.detail()}
    return PrecheckResult(dedupe=result.dedupe, data=data)


async def base_ref(client: GitHubClient, request: PrecheckRequest) -> str | None:
    """The branch whose `CONTRIBUTING.md` binds the text; None: the default branch."""
    params = request.params
    if request.operation.type == CREATE_PULL:
        return str(params["base"])
    try:
        answer = await client.request("GET", f"/repos/{params['repo']}/pulls/{params['number']}")
    except GitHubError as error:
        if error.kind == "not_found":
            return None  # no such pull request: the default branch's rule; the update itself fails at GitHub
        raise
    base = ops.obj(answer.data).get("base")
    ref = base.get("ref") if isinstance(base, dict) else None
    return ref if isinstance(ref, str) and ref else None


async def contributing(client: GitHubClient, repo: str, ref: str | None) -> tuple[str, str] | None:
    """The text and path of the repository's `CONTRIBUTING.md` at `ref`, None when it has none."""
    query = {} if ref is None else {"ref": ref}
    for path in CONTRIBUTING:
        try:
            answer = await client.request("GET", f"/repos/{repo}/contents/{path}", params=query)
        except GitHubError as error:
            if error.kind == "not_found":
                continue
            raise
        content = answer.data.get("content") if isinstance(answer.data, dict) else None
        if not isinstance(content, str):
            return None
        try:
            return base64.b64decode("".join(content.split())).decode("utf-8", errors="replace"), path
        except (binascii.Error, ValueError):
            return None
    return None


async def binding_rule(request: PrecheckRequest) -> text_rules.Rule:
    """The repository's rule, else the team rule (module docstring, step 2)."""
    repo = str(request.params["repo"])
    try:
        async with ops.identity_client(request.context, request.operation, identity.current().data()) as client:
            ref = await base_ref(client, request)
            found = await contributing(client, repo, ref)
    except ops.NotConnected:
        raise CheckFailed("github_not_connected", message=ops.NOT_CONNECTED) from None
    except GitHubError:
        raise CheckFailed("upstream_error", message=UNREADABLE) from None
    if found is None:
        return text_rules.TEAM
    text, path = found
    where = f"{path} of {repo} at {ref or 'the default branch'}"
    return text_rules.repo_rule(text, where) or text_rules.TEAM


async def judge(request: PrecheckRequest) -> None:
    """Raise the refusal of the text the operation writes (module docstring)."""
    title = request.params.get("title")
    if request.operation.type != COMMENT and isinstance(title, str):
        broken = text_rules.pull_shape(title)
        if broken:
            raise CheckFailed("params_invalid", pointers=["/params/title"], message=text_rules.message(broken))
    body = text_rules.written(request.operation.type, request.params)
    if body is None:
        return
    if not body.strip():
        raise refused([text_rules.MISSING])
    pull = request.operation.type != COMMENT
    if pull:
        broken = text_rules.pull_shape(body)
        if broken:
            raise refused(broken)
    else:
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
    rule = await binding_rule(request)
    broken = text_rules.summary(body, rule, pull=pull)
    if broken:
        raise refused(broken)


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


async def checked(request: PrecheckRequest) -> PrecheckResult:
    """The model of an A38 review record (`review_models`), no other vendor or model name of AI (`vendor_free`),
    `precheck.repo_access`, then the gate (module docstring). The verified model texts go to the executor in the
    data (`a38_models.DATA_KEY`)."""
    permitted = await review_models(request)
    vendor_free(request, permitted)
    result = await precheck.repo_access(request)
    await judge(request)
    if permitted:
        result = PrecheckResult(dedupe=result.dedupe, data={**result.data, a38_models.DATA_KEY: sorted(permitted)})
    return await labelled(request, result)
