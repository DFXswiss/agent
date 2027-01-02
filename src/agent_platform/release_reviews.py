"""`release reviews` and `release review-start`: the two reviews of a release pull request `staging` -> `main`, their
state and their start (docs/platform/pull-request-records.md, "How a release is recorded"; the hub's side:
`agent_hub.release.review_page`) - the agent tool's twin of the two buttons of the web's pull request page
(`web/src/core/release/reviewStart.ts`).

The user's local agent and their hosted orchestrator start a review like the user (ADR-4749): the hub takes the start
from an agent with full access and checks the user's own release grant. An agent that acts as a session of a task
starts none, so that no session orders its own review.

- **The state.** `release reviews --pull <n> [--repo <owner>/<name>] [--org <org_id>]` answers what the hub keeps of
  the release pull request in each organization of the user that keeps it (`GET /v1/me/release-reviews`, page by page),
  or in the named one (`GET /v1/orgs/{org}/release-reviews`): whether it is open, its head and the tip of `main`, the
  workgroups a review starts in (`start_in`) and both reviews with their state and whether one starts now
  (`can_start`). `--repo` is DFXswiss/agent unless named.
- **The start.** `release review-start --pull <n> --type release_review|security_review` creates the review's task:
  one ordinary task with the fixed order of `agent_platform.release_review_order`, sent with `POST /v1/tasks` and
  `release_review`, whose values are the hub's own of the state read just before. It starts in `--wg`, which must be
  a workgroup the hub names (`start_in`), else in the first one the hub names. `--head <sha>` starts it only while
  that commit is the head.
- **The hub's answer is checked before it is shown or sealed** (`_view`): every field of the hub's contract
  (`contracts/api/org-release-reviews.response.json`) is there and every commit it names has the form of a commit
  hash; any other answer is `response_invalid`, and nothing of it is shown and no task is created.
- **Checked before anything is sent** (`asked`): the repository, the number, the type, the head and the IDs have the
  form of the hub's contract (`contracts/api/tasks-create.request.json`, `release_review`); any other is
  `invalid_argument` with `reason` the option, and the command sends nothing: neither a read of the state nor the
  start.
- **Refusals.** What the hub's state rules out is refused after that one read, before a task is sealed (`offered`);
  the hub's own refusal of the start comes with its `reason` (`REASONS`, `FORBIDDEN`, `CODES`), and `next` says what to
  do about it: the text of `errors.NEXT_FOR_REASON` for `release_review_<reason>`, because the same reason means
  something else to another command. Only a refusal of the hub is one, and only with the HTTP status the hub gives
  it (`STATUS`): a hub that is not reached, answers too late, limits the rate (429) or fails (5xx) is passed on as
  that failure, whatever its body names, with the task ID the send used (`task_id`) and, for a 429 and a 5xx, the
  step to read the state and run the command again.
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import quote, urlencode

from agent_platform import tasks
from agent_platform.account import Account, unverified
from agent_platform.commands import Context, Tree
from agent_platform.deploy import RELEASE_REPOSITORY
from agent_platform.errors import NEXT_FOR_REASON, PlatformError
from agent_platform.hub import segment
from agent_platform.orgs import find_org
from agent_platform.release_review_order import TYPES, Facts, review_order, review_title
from agent_runner.crypto.ids import is_uuid7

REPO_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}")
SHA_RE = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
NUMBER_MAX = 2_147_483_647
"""The form of `release_review` in the hub's contract: the repository, a commit and the largest number."""
PAGES_MAX = 10
"""The most pages of `GET /v1/me/release-reviews` one command reads; `cut` says that older ones follow."""
VIEW = ("repo", "number", "open", "head_sha", "base_sha", "start_in", "reviews")
"""The fields of the hub's answer for one organization."""
REVIEW = (
    "type",
    "state",
    "can_start",
    "findings",
    "at",
    "head_sha",
    "task",
    "record_id",
    "from_sha",
    "builds_on",
)
"""The fields of one review in that answer (`contracts/api/org-release-reviews.response.json`)."""
BUILDS_ON = ("task_id", "head_sha")
"""The fields of the earlier review a security review adds to."""
REASONS = ("not_open", "stale_head", "stale_base", "exists", "records_off")
"""Why the hub refuses a start with `409 conflict` (`agent_hub.release.review_page.start`)."""
FORBIDDEN = ("no_grant",)
"""Why the hub refuses the person with `403 forbidden`."""
CODES = {"mode_needs_instruction": "release_review_session"}
"""The hub's refusal without a reason of its own, by its code."""
STATUS = {"conflict": 409, "forbidden": 403, "mode_needs_instruction": 403}
"""The HTTP status of each refusal of a start: a code is that refusal only together with its status."""
NOT_TAKEN = "release_review_not_taken"
"""The key of the next step after a start the hub did not take: it limited the rate (429) or failed (5xx)."""
NOT_KEPT, NOT_OFFERED = "release_review_not_kept", "release_review_not_offered"
"""The tool's own reasons: no organization keeps the release, and the hub's state offers no start."""
RUNS = ("running", "passed")
"""The states of a review no new one replaces."""
WORDS = "release review security sicherheitsreview freigabe review starten start staging main produktion prüfung"


def asked(args: Any) -> dict[str, Any]:
    """The options of both commands in the form of the hub's contract (module docstring): `invalid_argument` with the
    option as `reason` for any other. Nothing is sent before it."""
    given = {
        "repo": REPO_RE.fullmatch(args.repo) is not None,
        "pull": 1 <= args.pull <= NUMBER_MAX,
        "org": args.org is None or is_uuid7(args.org),
        "wg": getattr(args, "wg", None) is None or is_uuid7(args.wg),
        "type": getattr(args, "type", TYPES[0]) in TYPES,
        "head": getattr(args, "head", None) is None or SHA_RE.fullmatch(args.head) is not None,
    }
    wrong = next((name for name, holds in given.items() if not holds), None)
    if wrong is not None:
        raise PlatformError("invalid_argument", reason=wrong)
    if args.org is not None and getattr(args, "wg", None) is not None:
        raise PlatformError("invalid_argument", reason="org")  # the workgroup names its organization
    return {"repo": args.repo.lower(), "number": args.pull}


def _is_id(value: object) -> bool:
    return isinstance(value, str) and is_uuid7(value)


def _is_sha(value: object) -> bool:
    return isinstance(value, str) and SHA_RE.fullmatch(value) is not None


def _review(item: object) -> bool:
    """Whether one review of the answer has the form of the hub's contract: every field of `REVIEW` is there, and
    each commit it names is a commit hash."""
    if not isinstance(item, dict) or any(name not in item for name in REVIEW):
        return False
    start, built, shown = item["from_sha"], item["builds_on"], item["head_sha"]
    earlier = built is None or (
        isinstance(built, dict)
        and all(name in built for name in BUILDS_ON)
        and (built["task_id"] is None or _is_id(built["task_id"]))
        and _is_sha(built["head_sha"])
    )
    return (
        isinstance(item["state"], str)
        and isinstance(item["can_start"], bool)
        and (start is None or _is_sha(start))
        and (shown is None or _is_sha(shown))
        and earlier
    )


def _view(answer: object, pull: dict[str, Any]) -> dict[str, Any]:
    """One organization's answer, checked before anything of it is shown or sealed: exactly the pull request asked
    for, with both reviews in their order, every field of the hub's contract and every commit in the form of a commit
    hash (`response_invalid` otherwise)."""
    if not isinstance(answer, dict) or any(name not in answer for name in VIEW):
        raise unverified("response_invalid")
    reviews, places, base = answer["reviews"], answer["start_in"], answer["base_sha"]
    whole = (
        (answer["repo"], answer["number"]) == (pull["repo"], pull["number"])
        and isinstance(answer["open"], bool)
        and _is_sha(answer["head_sha"])
        and (base is None or _is_sha(base))
        and isinstance(places, list)
        and all(_is_id(place) for place in places)
        and isinstance(reviews, list)
        and [item.get("type") if isinstance(item, dict) else None for item in reviews] == list(TYPES)
        and all(_review(item) for item in reviews)
    )
    if not whole:
        raise unverified("response_invalid")
    return {name: answer[name] for name in VIEW}


def kept(account: Account, pull: dict[str, Any], org: str | None) -> tuple[list[dict[str, Any]], bool]:
    """What the hub keeps of the release pull request: one entry per organization with its `org_id`, and whether more
    organizations follow than the command read. With `org` that organization's alone (`hub_refused`
    `release_review_not_kept` when it keeps none)."""
    query = urlencode({"repo": pull["repo"], "number": str(pull["number"])}, quote_via=quote)
    if org is not None:
        try:
            answer = account.call("GET", f"/v1/orgs/{segment(org)}/release-reviews?{query}")
        except PlatformError as error:
            if error.fields.get("status") == 404:
                raise _refused(NOT_KEPT) from None
            raise
        return [{"org_id": org, **_view(answer, pull)}], False
    found: list[dict[str, Any]] = []
    answer = account.call("GET", f"/v1/me/release-reviews?{query}")
    following = answer.get("reviews_next_before")
    pages = 0
    while True:
        listed = answer.get("reviews")
        if not isinstance(listed, list) or not (following is None or isinstance(following, str)):
            raise unverified("response_invalid")
        for item in listed:
            if not isinstance(item, dict) or not _is_id(item.get("org_id")):
                raise unverified("response_invalid")
            found.append({"org_id": item["org_id"], **_view(item, pull)})
        pages += 1
        if following is None or pages == PAGES_MAX:
            return found, following is not None
        more = urlencode({"part": "reviews", "before": following}, quote_via=quote)
        answer = account.call("GET", f"/v1/me/release-reviews?{query}&{more}")
        following = answer.get("next_before")


def _refused(reason: str, **fields: object) -> PlatformError:
    """A start that does not happen, with what to do about it."""
    step = NEXT_FOR_REASON[("hub_refused", f"release_review_{reason.removeprefix('release_review_')}")]
    return PlatformError("hub_refused", reason=reason, next=step, **fields)


def refusal(error: PlatformError) -> PlatformError:
    """The hub's refusal of a start with its `reason` and, as `next`, what to do about it (module docstring); any other
    failure as it came, so that a hub that is not reached or fails is never read as a refusal.

    A code is a refusal only together with its HTTP status (`STATUS`). A 429 and a 5xx are never one, whatever their
    body names: the hub did not take the start, so the failure keeps its fields, among them the `task_id` the send
    used, and its `next` says to read the state and run the command again."""
    code, status = error.fields.get("hub_error"), error.fields.get("status")
    if isinstance(status, int) and (status == 429 or status >= 500):
        error.fields["next"] = NEXT_FOR_REASON[("hub_refused", NOT_TAKEN)]
        return error
    if STATUS.get(str(code)) != status:
        return error
    reason = error.detail.get("reason")
    known = {"conflict": REASONS, "forbidden": FORBIDDEN}.get(str(code), ())
    if reason not in known:
        reason = CODES.get(str(code))
        if reason is None:
            return error
    return _refused(str(reason), hub_error=code, status=error.fields.get("status"))


def _line(item: dict[str, Any]) -> str:
    start = " can_start" if item["can_start"] else ""
    return f"  {item['type']}: {item['state']}{start}"


def release_reviews(account: Account, pull: dict[str, Any], org: str | None) -> dict[str, Any]:
    """`release reviews` (module docstring): the hub's state of the reviews, per organization."""
    found, cut = kept(account, pull, org)
    shown = f"{pull['repo']}#{pull['number']}"
    lines = []
    for view in found:
        state = "open" if view["open"] else "not open"
        lines.append(f"{shown} in {view['org_id']}: {state}, head {view['head_sha'][:12]}")
        lines += [_line(item) for item in view["reviews"]]
    if not found:
        lines.append(f"no organization of yours keeps a release pull request {shown}")
    return {"pull": shown, "orgs": found, "cut": cut, "lines": lines}


def offered(view: dict[str, Any], kind: str, wg: str | None, head: str | None) -> tuple[str, dict[str, Any]]:
    """The workgroup a review of `kind` starts in and the `release_review` of its task, as the hub's state offers it
    now; the refusal of what that state rules out (module docstring)."""
    review = view["reviews"][TYPES.index(kind)]
    if head is not None and head != view["head_sha"]:
        raise _refused("stale_head", head_sha=view["head_sha"])
    if not view["open"]:
        raise _refused("not_open")
    if not review["can_start"] and review["state"] in RUNS:
        raise _refused("exists", state=review["state"])
    places = view["start_in"]
    # a review starts only in a workgroup the hub names, also one named with `--wg`: checked here, before a task is
    # created and gets a device
    place = next(iter(places), None) if wg is None else wg
    if place is None or place not in places:
        raise _refused("no_grant")
    built = review["builds_on"]
    earlier = None if built is None else built["task_id"]
    base, start = view["base_sha"], review["from_sha"]
    if not review["can_start"] or base is None or start is None or (built is not None and earlier is None):
        raise _refused(NOT_OFFERED)
    return place, {
        "repo": view["repo"],
        "number": view["number"],
        "type": kind,
        "head_sha": view["head_sha"],
        "base_sha": base,
        "from_sha": start,
        "builds_on": earlier,
    }


def review_start(
    account: Account, pull: dict[str, Any], kind: str, *, org: str | None, wg: str | None, head: str | None
) -> dict[str, Any]:
    """`release review-start` (module docstring): the task of the review as the hub created it."""
    found, _cut = kept(account, pull, find_org(account, wg) if org is None and wg is not None else org)
    if not found:
        raise _refused(NOT_KEPT)
    if len(found) > 1:  # the user names the organization whose review they start
        raise PlatformError("invalid_argument", reason="org", org_ids=[view["org_id"] for view in found])
    [view] = found
    place, review = offered(view, kind, wg, head)
    built = view["reviews"][TYPES.index(kind)]["builds_on"]
    facts = Facts(
        repo=review["repo"],
        number=review["number"],
        base_sha=review["base_sha"],
        head_sha=review["head_sha"],
        from_sha=review["from_sha"],
        builds_on=None if built is None else (built["task_id"], built["head_sha"]),
    )
    title = review_title(kind, facts)
    try:
        task = tasks.task_create(account, place, review_order(kind, facts), title=title, release_review=review)
    except PlatformError as error:
        raise refusal(error) from None
    lines = [
        f"started: {kind} of {review['repo']}#{review['number']} at {review['head_sha'][:12]} as task"
        f" {task['task_id']}",
        f"  > its state: release reviews --pull {review['number']} --repo {review['repo']} --org {view['org_id']}",
    ]
    return {**task, "review": review, "lines": lines}


def _reviews(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return release_reviews(account, asked(args), args.org)


def _start(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return review_start(account, asked(args), args.type, org=args.org, wg=args.wg, head=args.head)


def register(tree: Tree) -> None:
    group = tree.group("release", "the one-step production release of DFXswiss/agent (ADR-1821)")
    listed = tree.command(
        group,
        "reviews",
        _reviews,
        "the release review and the security review of a release pull request staging -> main: their state at its"
        " head, whether one starts now and the workgroups it starts in",
        example="agent-platform release reviews --pull <n>",
        words=WORDS,
    )
    start = tree.command(
        group,
        "review-start",
        _start,
        "start the release review or the security review of a release pull request as a task with the fixed order;"
        " the hub checks your grant to merge the repository into main, the open pull request and its head",
        writes=True,
        example="agent-platform release review-start --pull <n> --type release_review",
        words=WORDS,
        then="agent-platform release reviews --pull <n>",
    )
    for sub in (listed, start):
        sub.add_argument("--pull", required=True, type=int, help="the number of the release pull request")
        sub.add_argument(
            "--repo", default=RELEASE_REPOSITORY, help=f"its repository, <owner>/<name> (default: {RELEASE_REPOSITORY})"
        )
        sub.add_argument("--org", help="the organization that keeps it (default: the one of yours that does)")
    start.add_argument("--type", required=True, help="release_review or security_review")
    start.add_argument("--wg", help="the workgroup of the task (default: the first one the hub names)")
    start.add_argument("--head", help="start it only while this commit is the head of the pull request")
