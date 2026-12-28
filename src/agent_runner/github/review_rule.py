"""The A38 review rule of every merge (owner decision of 2026-12-14, ADR-1153: a merge never waives Review 2 or its
fixes).

The owner's words: "dir ist schon klar dass ein merge nicht bedeutet auf review 2 und allfällige fixes zu verzichten?"
Pull requests were merged with no Review 2 at all, with reviews of an older head, with a Review 2 of another model than
the rules ask for, and with an open Review 2 defect: `github.merge` read only the workgroup's verdicts, never the A38
review comments on the pull request. This module reads those comments at one head with the A38 guard's own selection
functions (`agent_cli.a38_review`, as `automerge.guard_sync` calls them; no parser of its own) and names what is
missing. It does not use the guard's whole judgement of Ready (`a38_review.evaluate_review_gate`, which the approval
gate runs): that one lets a Review 2 of an earlier head cover a head that only merged the base (the reduced review of
ADR-1193, `_reduced_review_cover`), and a merge never does (module docstring, "Exactly the merged head").

**Where it applies** (`requirement`): a repository the shipped approval policy serves (`approval_policy`), on a base
whose rule - the central one narrowed by the repository's trusted override (`approval_gate.rule_of`) - asks for `a38`
reviews. An override that leaves out a base the central policy lists keeps the central base, with its reviews and its
model: leaving a base out narrows the bases the override names, never the reviews of a merge. The release pull
requests (`staging`, `main`: reviews `none`) keep their own rules, and a repository the policy does not serve has none
of these. The base's `review2_model` names the model Review 2 must run with.

**The facts** (`read_sync`, synchronous: in a worker thread with the guard's interface): the pull request as the guard
reads it (`a38_guard.fetch_pull`), its comments, whether it is Markdown-only, whether `REVIEW.md` binds at its base, the
head's commit time and the heads a review still covers (`a38_review._covering_review_heads`: the head itself, an
older commit of the pull request with only `.md` changes after it, CONTRIBUTING.md "Ready for review" point 2, or one
the visual baseline carry keeps, ADR-1525, collected in `visual`); then
the guard's choice of the first run (`select_review_comment`) and of the newest second run (`_second_run_selection`),
without the reduced review's cover (`_reduced_review_cover`, ADR-1193).
Only comments of the pull request's author count, as the guard counts them; no comment is skipped as a guard's own
(`NO_GUARD`), whoever reads.

**Exactly the merged head** (owner decision of 2026-12-14, ADR-1153 decision 1): at exactly the head being merged, a
Review 1 comment and a Review 2 comment exist, and both name that head, or both name a head the visual baseline carry
keeps for it ("Visual baselines" below). A Review 2 the guard carries over a head that only merged the base counts for
Ready only, never for a merge: such a head needs Review 1 and Review 2 naming it.

- `review1`: `ok` (a valid first run covers the head), `stale` (the newest declaration names an older head with code
  changes after it, or a head that is not this pull request), else `missing`.
- `review2`: `clean` (the integer defects 0, a block that names exactly the head and, where the base names a model,
  that model number on every pass lane), `defects` (any defect, also one that does not block the merge), `model` (a
  clean second run of another model), `stale` (a clean second run of an older head the guard lets cover the head, also
  when no second run counts at the head and the author's second runs name another head only, `_second_run_heads`: an
  older head before a merge of the base, refused `review_head_mismatch`), else `missing`.
  An `n_a` second run of a Markdown-only pull request has no pass lane, and the guard counts an `n_a` lane only without
  a model number: where the base names a model it is `model` too (fail closed; the refusal asks for pass lanes).
- **Visual baselines** (ADR-1525): the one carry a merge takes besides exactly the head. When every file changed since
  the head a Review 1 and Review 2 name is an approved screenshot baseline PNG of the repository and a visual review of
  exactly the merged head approved every one of them (`a38_visual.cover`, read by `_covering_review_heads` into
  `visual`), both reviews of that earlier head count for the merge (`carried` of `review2_of`). A Markdown carry or the
  reduced review's cover still counts for no Review 2 of a merge.
- A fact that does not read is `unread` (fail closed), also the guard's `review ancestry unavailable`
  (`ANCESTRY_UNAVAILABLE`) for either run; a transient GitHub failure is raised (`Transient`).

**No waiver** (owner decision of 2026-12-14, ADR-1153): `one_review_authors` of the trusted `.github/pr-guard.json`
waives no Review 2 for a merge. The account that opens the platform's own pull requests is listed there, so the waiver
would let exactly the merges of the incident through with Review 1 only; the rule does not read the file. The A38
guard's own reading of the file (its status) stays as it is.

**The refusal** (`code`, `refusal_text`): the first of `CODES` that holds, as `review_rule=<code>: <sentence>` inside
`rights_denied` (the form of `comment_rules=<codes>` of the text rule).

**Review records** (docs/platform/pull-request-records.md, switch `records_decide`): `facts` and `refusal` first read
the hub's review facts of the head (`reviews`, `review_records.read`). While the hub answers that the review records
decide for the repository, the facts are the hub's count of the records of exactly that head (`from_records`) and no
comment is read: `review1` is `ok` for a clean Review 1 record, else `missing`; `review2` is `clean` for a clean
Review 2 record the hub counts, `model` for one of another model, `defects` for one with merge blockers, else
`missing`; a read of the hub that failed is `unread` for both. The hub counts the model of Review 2 and the fallback
itself (`agent_hub.pulls.device_reviews`), and no carry of a visual baseline applies to a record. While the hub
answers that the comments decide, the comments are read as above.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any

from agent_runner.github.a38 import Transient
from agent_runner.github.client import GitHubClient

ReviewFacts = Callable[[str, str, int], Awaitable[Any]]
"""Reads the hub's review facts of `(repository, head, number)` (`review_records.read` with the runner's context)."""

NO_GUARD = 0
"""The guard user of the selection: GitHub has no user 0, so no comment is skipped as the guard's own."""
OK, MISSING, STALE, UNREAD = "ok", "missing", "stale", "unread"
CLEAN, DEFECTS, MODEL = "clean", "defects", "model"
NONE = "none"
"""Both words of a merge into a base whose rule asks no A38 reviews (`agent_runner.contexts.obligations`)."""
ANCESTRY_UNAVAILABLE = "review ancestry unavailable"
"""The guard's reason and status (`agent_cli.a38_review`) when it could not read which heads a review covers: the facts
are `unread`, never `missing`."""
V2 = "a38-review/v2"
"""The schema of a review block whose pass lanes name their model number (`model_named`)."""
PASSING = frozenset({CLEAN})
"""The values of `review2` that let a merge pass."""
CODES: Mapping[str, str] = {
    "review_unreadable": "The A38 review comments of the head could not be read; try again.",
    "review1_missing": "Review 1 of this head is missing: post the Review 1 comment for exactly this head.",
    "review_head_mismatch": (
        "The review comment names an older head with code changes after it, or a head that is not this pull"
        " request: post the review again for exactly this head."
    ),
    "review2_missing": (
        "Review 2 of this head is missing: post the Review 2 comment for exactly this head (one_review_authors of"
        " .github/pr-guard.json does not waive Review 2 for a merge)."
    ),
    "review2_defects": "Review 2 of this head found defects: fix every one, then post Review 2 again for the new head.",
    "review2_model": (
        "Review 2 of this head does not name the model the rules of its base name ({model}) on pass lanes: it ran with"
        " another model, or it is an n_a review, whose lanes name no model. Run Review 2 with that model and post it"
        " with pass lanes for exactly this head."
    ),
}
"""The refusal codes in the order they are checked, with their sentence."""
RECORD_CODES: Mapping[str, str] = {
    "review_unreadable": "The review records of the head could not be read at the hub; try again.",
    "review1_missing": (
        "Review 1 of this head has no clean review record: give Review 1 for exactly this head with review.verdict and"
        " its record; a review comment without a record counts for nothing while the review records decide."
        " The hub keeps the review of an earlier head by itself when this one only takes the base in, also after a"
        " conflict in nothing but Markdown and CSV files, or changes only CSV files: right after such a push ask again"
        " in a minute and give no new review."
    ),
    "review2_missing": (
        "Review 2 of this head has no review record: give Review 2 for exactly this head with review.verdict and its"
        " record (one_review_authors of .github/pr-guard.json does not waive Review 2 for a merge)."
        " The hub keeps the review of an earlier head by itself when this one only takes the base in, also after a"
        " conflict in nothing but Markdown and CSV files, or changes only CSV files: right after such a push ask again"
        " in a minute and give no new review."
    ),
    "review2_defects": (
        "The Review 2 record of this head names merge blockers: fix every one, then give Review 2 again for the new"
        " head with review.verdict."
    ),
    "review2_model": (
        "The Review 2 record of this head is not of the model the rules of its base name ({model}): run Review 2 with"
        " that model and give it with review.verdict for exactly this head."
    ),
}
"""The sentences of the codes while the review records decide (module docstring, "Review records")."""
PREFIX = "review_rule="


@dataclass(frozen=True)
class Requirement:
    """The base asks for A38 reviews; `model` is the model number Review 2 must name (None: any); `fallback` the model
    it may name instead for a link whose task fell back, as the hub names it (ADR-1882 amendment of 2026-12-23)."""

    model: str | None = None
    fallback: str | None = None


@dataclass(frozen=True)
class Reviews:
    """The review facts of one head (module docstring)."""

    review1: str
    review2: str
    first: Mapping[str, Any] | None = None
    second: Mapping[str, Any] | None = None
    records: bool = False
    """True for the facts of the review records (`from_records`): the refusals name `RECORD_CODES`."""


UNREAD_FACTS = Reviews(UNREAD, UNREAD)


def from_records(found: Any) -> Reviews | None:
    """The facts of the hub's answer `found` (`review_records.Reviews`; module docstring, "Review records"), None while
    the comments decide for the repository."""
    if not found.records:
        return None
    if found.unread is not None:
        return Reviews(UNREAD, UNREAD, records=True)
    second = found.review2
    if second is None:
        review2 = MISSING
    elif not second.counts:
        review2 = MODEL
    else:
        review2 = CLEAN if second.clean else DEFECTS
    return Reviews(OK if found.clean(1) else MISSING, review2, records=True)


def review1_of(first: Mapping[str, Any] | None, reasons: list[str]) -> str:
    """`review1` of the guard's choice of the first run and its reasons (module docstring)."""
    from agent_cli.a38_review import is_stale_review_reason, is_wrong_head_reason  # noqa: PLC0415

    if first is not None:
        return OK
    if ANCESTRY_UNAVAILABLE in reasons:
        return UNREAD
    if any(is_stale_review_reason(reason) or is_wrong_head_reason(reason) for reason in reasons):
        return STALE
    return MISSING


def model_named(payload: Mapping[str, Any], model: str) -> bool:
    """Whether every pass lane of the review block names `model` as its model number (schema `a38-review/v2`). A v1
    block never does: the guard counts a v1 pass lane only with exactly `id`, `result` and `status`
    (`agent_cli.a38_review._validate_lanes`), so a `model_number` there is no model it recorded."""
    if payload.get("schema") != V2:
        return False
    lanes = payload.get("lanes")
    found = lanes if isinstance(lanes, list) else []
    passes = [lane for lane in found if isinstance(lane, Mapping) and lane.get("result") == "pass"]
    return bool(passes) and all(lane.get("model_number") == model for lane in passes)


def models_named(payload: Mapping[str, Any], model: str, fallback: str | None = None) -> bool:
    """Whether every pass lane names `model`, or every pass lane names `fallback` - the model the hub named for a link
    whose task fell back (ADR-1882 amendment of 2026-12-23); lanes of the two models mixed never count."""
    return model_named(payload, model) or (fallback is not None and model_named(payload, fallback))


def review2_of(
    status: str,
    second: Mapping[str, Any] | None,
    model: str | None,
    *,
    head: str,
    carried: frozenset[str] = frozenset(),
    fallback: str | None = None,
) -> str:
    """`review2` of the guard's choice of the newest second run for a merge of `head` (module docstring; no waiver, "No
    waiver"; "Exactly the merged head"; `carried`: "Visual baselines"; `fallback`: `Requirement.fallback`)."""
    from agent_cli.a38_review import is_stale_review_reason  # noqa: PLC0415

    if status == "clear" and second is not None:
        return _counted(second, model, head, carried, fallback)
    if status == "absent":
        return MISSING
    if status == ANCESTRY_UNAVAILABLE:
        return UNREAD
    if is_stale_review_reason(status):
        return STALE
    return DEFECTS if status == "blocking" else MISSING


def _counted(
    second: Mapping[str, Any],
    model: str | None,
    head: str,
    carried: frozenset[str] = frozenset(),
    fallback: str | None = None,
) -> str:
    """`review2` of a second run the guard counts as clear (no blocking defect) for a merge of `head`: its model, its
    defects and its head - the one rule of `github.merge` and auto-merge (`automerge.review2_of`). Defects that are no
    integer are no result (`MISSING`: `false == 0` and `0.0 == 0` in Python); any other count than the integer 0 is
    `DEFECTS`, whichever head the run names; the integer 0 is `CLEAN` only when the block names exactly `head` (without
    case) or a head of `carried`, whose reviews the visual baseline carry keeps for `head` (ADR-1525) - a run of an
    older head the guard lets cover it otherwise is `STALE`, a block without a head `MISSING`."""
    from agent_cli.a38_review import ReviewError, parse_review_block  # noqa: PLC0415

    try:
        payload = parse_review_block(str(second.get("body") or ""))
    except ReviewError:
        return MISSING
    if model is not None and not models_named(payload, model, fallback):
        return MODEL
    defects, named = payload.get("defects"), payload.get("head")
    if isinstance(defects, bool | float):
        return MISSING
    if defects != 0:
        return DEFECTS
    if not isinstance(named, str):
        return MISSING
    return CLEAN if named.lower() == head.lower() or named.lower() in carried else STALE


def read_sync(
    api: Any,
    repo: str,
    number: int,
    head: str,
    *,
    model: str | None = None,
    fallback: str | None = None,
    classes: bool = False,
) -> Reviews:
    """The review facts of `head` (module docstring) with the guard's interface `api`; `UNREAD_FACTS` when they do not
    read, `Transient` raised. `fallback`: `Requirement.fallback`; `classes`: the hub's switch `finding_classes`
    (`review_once.held`, ADR-2294), with which the guard's selection reads a second run by `merge_blockers`."""
    from agent_cli import a38_guard, a38_review, readme_only  # noqa: PLC0415

    guard: Any = api
    try:
        snap = a38_guard.fetch_pull(guard, repo, number)
        comments = a38_guard.collect_comments(guard, repo, number)
        markdown_only = readme_only.pull_markdown_and_guard_docs(api, repo, number)[0]
        rules_bound = a38_review.review_rules_bound(api, repo, snap.base_sha)
        committed_at = a38_review._head_committed_at(api, repo, head)
        if rules_bound is None or committed_at is None or snap.head_sha != head:
            return UNREAD_FACTS
        visual: set[str] = set()
        covered, unavailable, stale = a38_review._covering_review_heads(
            api,
            repo,
            head,
            comments,
            base_sha=snap.base_sha,
            author_id=snap.author_id,
            guard_user_id=NO_GUARD,
            visual=visual,
        )
        covered[head] = committed_at
        args: dict[str, Any] = {
            "author_id": snap.author_id,
            "guard_user_id": NO_GUARD,
            "committed_at": committed_at,
            "head": head,
            "markdown_only": markdown_only,
            "rules_bound": rules_bound,
            "covered_at": covered,
            "ancestry_unavailable": unavailable,
            "stale_heads": stale,
            **({"classes": True} if classes else {}),
        }
        first, reasons = a38_review.select_review_comment(comments, **args)
        status, second = a38_review._second_run_selection(comments, **args)
        carried = frozenset(found.lower() for found in visual)
        review2 = review2_of(status, second, model, head=head, carried=carried, fallback=fallback)
        named = a38_review._second_run_heads(comments, author_id=snap.author_id, guard_user_id=NO_GUARD)
        if status == "absent" and any(found != head for found in named):
            review2 = STALE  # a second run names another head only (module docstring, "Exactly the merged head")
    except Transient:
        raise
    except Exception:  # fail closed: the guard's code may raise anything on an answer it does not expect
        return UNREAD_FACTS
    return Reviews(review1_of(first, reasons), review2, first, second)


def code(reviews: Reviews) -> str | None:
    """The refusal code of the facts, None when the reviews let the head merge (module docstring)."""
    if UNREAD in (reviews.review1, reviews.review2):
        return "review_unreadable"
    if reviews.review1 != OK:
        return "review1_missing" if reviews.review1 == MISSING else "review_head_mismatch"
    if reviews.review2 in PASSING:
        return None
    found = {STALE: "review_head_mismatch", DEFECTS: "review2_defects", MODEL: "review2_model"}
    # every other word is no Review 2 (module docstring, "No waiver")
    return found.get(reviews.review2, "review2_missing")


def refusal_text(found: str, model: str | None = None, *, records: bool = False) -> str:
    """`review_rule=<code>: <sentence>` of a code of `CODES`; with `records` the sentence of `RECORD_CODES` where it
    names one (module docstring, "Review records")."""
    sentences = RECORD_CODES if records and found in RECORD_CODES else CODES
    return f"{PREFIX}{found}: " + sentences[found].format(model=model or "-")


def central_model(repo: str, base_ref: str) -> str | None:
    """The model of Review 2 the central approval policy names for `base_ref` of `repo`, without a read of GitHub (the
    auto-merge facts; an override may not change it, `approval_policy.override`); None where it names none, the policy
    does not serve the repository or does not load (the guard's fact fails then, `automerge.guard_state`)."""
    from agent_runner.github import approval_policy, review2_decision  # noqa: PLC0415

    try:
        policy = approval_policy.load()
        base = policy.rule.base(base_ref) if policy.serves(repo) else None
        return None if base is None else review2_decision.model(base_ref, base)
    except approval_policy.PolicyInvalid:  # also the hub's decision not known yet (`DecisionMissing`)
        return None


GOVERNED_UNKNOWN = "<unknown>"
"""`governed_model` of a base the central policy names a Review 2 model for while the hub's decision of it is not known
on this device yet (`review2_decision.DecisionMissing`); no model number has this form (`approval_policy.MODEL_RE`)."""


def governed_model(repo: str, base_ref: str, task: str | None = None) -> str | None:
    """The Review 2 model of the centrally governed scope (ADR-1882): for a base of a repository the central approval
    policy serves that names a Review 2 model, that model - for a base with a preferred one the hub's decision, for a
    pull request of `task` the base's model where the hub named the task as one that cannot start the preferred one
    (`review2_decision.for_task`, second amendment of 2026-12-23) - or `GOVERNED_UNKNOWN` while that decision is not
    known; None where no central Review 2 model rule applies (a repository the policy does not serve, a base it names no
    model for, or a policy that does not load), so a review there goes on as before."""
    from agent_runner.github import approval_policy, review2_decision  # noqa: PLC0415

    try:
        policy = approval_policy.load()
    except approval_policy.PolicyInvalid:
        return None
    base = policy.rule.base(base_ref) if policy.serves(repo) else None
    if base is None or base.reviews != "a38" or base.review2_model is None:
        return None
    try:
        return review2_decision.for_task(base_ref, base, task)
    except review2_decision.DecisionMissing:
        return GOVERNED_UNKNOWN


async def requirement(
    client: GitHubClient, repo: str, base_ref: str, *, rules: dict[tuple[str, str], Any] | None = None
) -> Requirement | None:
    """Whether the merge of a pull request into `base_ref` needs the A38 reviews, and the model of Review 2 (module
    docstring, "Where it applies"); None when it does not. `approval_policy.PolicyInvalid` for a policy or override
    that does not load (the caller refuses), `GitHubError` for an override that does not read. `rules`: the
    repositories' rules a round read already, by repository and identity (`cache_key`), taken and filled here, so a
    round over many pull requests reads each rule once; None: read now."""
    from agent_runner.github import approval_gate, approval_policy, review2_decision  # noqa: PLC0415

    policy = approval_policy.load()
    if not policy.serves(repo):
        return None
    if rules is None:
        rule = await approval_gate.rule_of(client, policy, repo)
    else:
        key = (repo.lower(), client.cache_key)
        if key not in rules:
            rules[key] = await approval_gate.rule_of(client, policy, repo)
        rule = rules[key]
    base = rule.base(base_ref)
    if base is None:  # an override that leaves the base out narrows the bases, never the reviews of a central one
        base = policy.rule.base(base_ref)
    if base is None or base.reviews != "a38":
        return None
    # the model of a base with a preferred one is the hub's decision (ADR-1882): `DecisionMissing` (a `PolicyInvalid`)
    # while the device does not know it, which every caller refuses as a policy that does not load
    return Requirement(review2_decision.model(base_ref, base))


async def facts(
    client: GitHubClient, repo: str, number: int, head: str, need: Requirement, *, reviews: ReviewFacts | None = None
) -> Reviews:
    """The review facts of `head` read with `client` in a worker thread (`read_sync`); a transient failure raises its
    `GitHubError`. No trusted file is read: nothing waives Review 2 (module docstring, "No waiver"). `reviews`: the
    hub's review facts of a head (module docstring, "Review records"); None: the comments."""
    from agent_runner.github import approval_gate, review_once  # noqa: PLC0415 - the gate imports `merge`

    recorded = None if reviews is None else from_records(await reviews(repo, head, number))
    if recorded is not None:
        return recorded
    api = approval_gate.GateApi(client, asyncio.get_running_loop())
    named = {"classes": True} if review_once.held() else {}  # the hub's switch `finding_classes` (ADR-2294)
    try:
        return await asyncio.to_thread(
            read_sync, api, repo, number, head, model=need.model, fallback=need.fallback, **named
        )
    except Transient as transient:
        raise transient.taken() from None


async def refusal(
    client: GitHubClient,
    repo: str,
    number: int,
    *,
    head: str,
    base_ref: str,
    failure: Callable[..., Exception],
    reviews: ReviewFacts | None = None,
) -> None:
    """The review check of a merge: raises `failure("rights_denied", message=...)` with `refusal_text` when the A38
    reviews of `head` do not let it merge (module docstring); nothing for a base without them. A policy that does not
    load refuses as `review_unreadable`. `reviews`: as for `facts`."""
    from agent_runner.github import approval_policy, review2_decision  # noqa: PLC0415

    try:
        need = await requirement(client, repo, base_ref)
    except review2_decision.DecisionMissing:  # the hub's decision is not known yet: refused visibly (ADR-820 §4, §5)
        raise failure(
            "rights_denied", message=f"{refusal_text('review_unreadable')} ({review2_decision.MISSING})"
        ) from None
    except approval_policy.PolicyInvalid:
        raise failure("rights_denied", message=refusal_text("review_unreadable")) from None
    if need is None:
        return
    named: dict[str, Any] = {} if reviews is None else {"reviews": reviews}
    reviewed = await facts(client, repo, number, head, need, **named)
    found = code(reviewed)
    if found is not None:
        raise failure("rights_denied", message=refusal_text(found, need.model, records=reviewed.records))


def report(reviews: Reviews) -> dict[str, str]:
    """The facts as the hub takes them with a merged pull request (`POST /v1/device/pr-outcomes` `reviews`): the two
    words only, never a comment."""
    return {"review1": reviews.review1, "review2": reviews.review2}
