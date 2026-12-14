"""The facts of one review comment of a kind per head the runner reads for the hub (ADR-1145, the owner's finding on
DFXswiss/agent#1105: the same Review 1 of the same head was posted twice, 30 seconds apart).

A review comment of a kind - Review 1 (the first review run) or Review 2 (the second) - is posted once per head of a
pull request; a further one of the same kind for the same head only with another result, the integer `defects` of its
machine block. The **hub** decides (`agent_hub.operations.reviews`, check H3b of the registration): it never sees the
parameters of an operation and does not read GitHub, so the runner reads the facts in the pre-check and names them in
plaintext in the registration (`review_once`). The runner refuses nothing by a rule of its own (KONZEPT E-76, E-78): a
fact it cannot read it names as unknown (`None`), and the hub refuses (fail closed).

- `Facts`: `review` - the comment is an A38 review record (`text_rules.kind`: the guard's marker anywhere, or
  `a38_review: true`); `run` - `first` or `second` (the guard's own rule: the lanes of the second run make a second
  run, `a38_review.check_comment`); `head` - the pull request's current head; `defects` - the new review's number of
  defects; `posted` - the review comments of the same kind the pull request already holds for that head: the comments
  of the pull request's author (the only poster the guard counts) whose machine block names the head, each with its
  ID and its `defects`; `None` where nothing was read or a read failed.
- `read_facts(client, repo, number, body, a38_review)` reads them: the pull request (`GET /repos/{r}/pulls/{n}`: its
  head and author), then its comments (at most `COMMENT_PAGES` pages).
- `checked(request)`: the pre-check of `github.comment` - the comment gate (`text_gate.checked`), then the facts in the
  pre-check data (`DATA`), read with the resolved identity; a comment that is no review record reads nothing.
- `web_facts(params)`: the facts of a `web.request` - a request whose body carries the review marker is a review whose
  other facts stay unknown, so the hub refuses it; nothing is read.
- `message(facts, repo, number)`: the sentence of the refusal `review_duplicate`, naming the existing comment (the hub
  answers only the code; `operations.pipeline` adds it).
- `hub_takes_facts(desired)`: the hub takes `review_once` (`limits.api` 3); an older hub refuses the unknown field.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING, Any

from agent_cli.a38_review import RUNS, parse_review_block
from agent_runner.github import text_rules
from agent_runner.github.client import GitHubClient, GitHubError
from agent_runner.github.label_ci import SHA

if TYPE_CHECKING:
    from agent_runner.operations.extensions import PrecheckRequest, PrecheckResult

CODE = "review_duplicate"
"""The hub's refusal of a repeated review comment (`agent_hub.operations.reviews.CODE`)."""
COMMENT = "github.comment"
WEB = "web.request"
HUB_TYPES = (COMMENT, WEB)
"""Every type whose registration names `review_once` (the hub's `agent_hub.operations.reviews.REVIEW_TYPES`)."""
DATA = "review_once"
"""The key of the facts in the pre-check data and in the registration."""
FIELDS = ("review", "run", "head", "defects", "posted")
"""The facts of the registration, in the contract's order."""
COMMENT_PAGES = 10
"""At most 1000 comments of a pull request are read for its reviews (as `label_ci`)."""
HUB_API = 3
"""`limits.api` of a hub that takes `review_once` in a registration."""
MARKER = "A38-REVIEW:v1"
"""The guard's review marker without its comment brackets, so it is found in a JSON-escaped request body too."""
SECOND = frozenset(RUNS[1])
"""The lanes of the second review run."""


def hub_takes_facts(desired: Mapping[str, Any] | None) -> bool:
    """The hub takes `review_once` in a registration (`limits.api` `HUB_API` or more)."""
    found = None if desired is None else desired.get("limits")
    value = found.get("api") if isinstance(found, Mapping) else None
    return isinstance(value, int) and not isinstance(value, bool) and value >= HUB_API


@dataclass(frozen=True)
class Posted:
    """A review comment of the same kind and head the pull request already holds."""

    comment_id: int
    defects: int | None


@dataclass(frozen=True)
class Facts:
    """What the device read (module docstring)."""

    review: bool
    run: str | None = None
    head: str | None = None
    defects: int | None = None
    posted: tuple[Posted, ...] | None = None

    def registration(self) -> dict[str, Any]:
        """`review_once` of the registration (`contracts/api/device-operations.request.json`)."""
        posted = None if self.posted is None else [asdict(item) for item in self.posted]
        return {"review": self.review, "run": self.run, "head": self.head, "defects": self.defects, "posted": posted}


NOT_A_REVIEW = Facts(review=False)


def block(body: object) -> dict[str, Any] | None:
    """The review block as the guard's `parse_review_block` reads it, else None (also for a block nested too deep or
    with an integer too long to parse, as `label_ci._block`)."""
    if not isinstance(body, str):
        return None
    try:
        return parse_review_block(body)
    except (ValueError, RecursionError):
        return None


def run_of(data: Mapping[str, Any]) -> str:
    """`second` when the block's lanes are exactly those of the second run, else `first`
    (`a38_review.check_comment`)."""
    lanes = data.get("lanes")
    ids = {lane.get("id") for lane in lanes if isinstance(lane, Mapping)} if isinstance(lanes, list) else set()
    return "second" if ids == SECOND else "first"


def count(value: object) -> int | None:
    """A number of defects: a non-negative integer, else None."""
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _user_id(item: Mapping[str, Any]) -> object:
    user = item.get("user")
    return user.get("id") if isinstance(user, Mapping) else None


def posted_reviews(comments: list[Any], *, author: object, head: str, run: str) -> tuple[Posted, ...]:
    """The review comments of the pull request's author whose block names `head` and is of the kind `run`."""
    found: list[Posted] = []
    for comment in comments:
        if not isinstance(comment, Mapping) or _user_id(comment) != author:
            continue
        data = block(comment.get("body"))
        comment_id = comment.get("id")
        if data is None or data.get("head") != head or run_of(data) != run or not count(comment_id):
            continue
        found.append(Posted(comment_id=int(comment_id), defects=count(data.get("defects"))))  # type: ignore[arg-type]
    return tuple(found)


async def read_facts(client: GitHubClient, repo: str, number: int, body: str, *, a38_review: bool) -> Facts:
    """The facts of a comment (module docstring); what does not read stays unknown."""
    if text_rules.kind(body, a38_review=a38_review) != text_rules.REVIEW:
        return NOT_A_REVIEW
    data = block(body)
    run = None if data is None else run_of(data)
    defects = None if data is None else count(data.get("defects"))
    unknown = Facts(review=True, run=run, defects=defects)
    try:
        pull = (await client.request("GET", f"/repos/{repo}/pulls/{number}")).data
    except GitHubError:
        return unknown
    found = pull.get("head") if isinstance(pull, Mapping) else None
    head = found.get("sha") if isinstance(found, Mapping) else None
    author = _user_id(pull) if isinstance(pull, Mapping) else None
    if not isinstance(head, str) or SHA.fullmatch(head) is None or count(author) is None:
        return unknown
    if run is None:
        return Facts(review=True, head=head, defects=defects)
    try:
        comments = await client.items(f"/repos/{repo}/issues/{number}/comments", max_pages=COMMENT_PAGES)
    except GitHubError:
        return Facts(review=True, run=run, head=head, defects=defects)
    posted = posted_reviews(comments, author=author, head=head, run=run)
    return Facts(review=True, run=run, head=head, defects=defects, posted=posted)


async def checked(request: PrecheckRequest) -> PrecheckResult:
    """The pre-check of `github.comment` (module docstring): the comment gate, then the facts of the review comments
    into the pre-check data; the registration carries them to the hub, which decides. Nothing is refused here."""
    # the registration imports this module for its facts; the pre-check's modules import the operations' modules
    from agent_runner.github import identity, ops, text_gate  # noqa: PLC0415
    from agent_runner.operations import extensions  # noqa: PLC0415

    result = await text_gate.checked(request)
    params = request.params
    body = str(params.get("body", ""))
    flagged = params.get("a38_review") is True
    if text_rules.kind(body, a38_review=flagged) != text_rules.REVIEW:
        facts = NOT_A_REVIEW
    else:
        try:
            async with ops.identity_client(request.context, request.operation, identity.current().data()) as client:
                facts = await read_facts(
                    client, str(params["repo"]), int(str(params["number"])), body, a38_review=flagged
                )
        except (ops.NotConnected, GitHubError):
            facts = Facts(review=True)
    return extensions.PrecheckResult(dedupe=result.dedupe, data={**result.data, DATA: facts.registration()})


def web_facts(params: Mapping[str, Any]) -> Facts:
    """The facts of a `web.request` (module docstring)."""
    return Facts(review=True) if MARKER in str(params.get("body", "")) else NOT_A_REVIEW


def registration(facts: Mapping[str, Any]) -> dict[str, Any]:
    """`review_once` of the registration from the facts of the pre-check data."""
    return {name: facts.get(name) for name in FIELDS}


KINDS = {"first": "Review 1", "second": "Review 2"}


def message(facts: object, repo: object, number: object) -> str:
    """The sentence of the refusal `review_duplicate` (module docstring), printable ASCII."""
    known = facts if isinstance(facts, Mapping) else {}
    kind = KINDS.get(str(known.get("run")), "review")
    head = known.get("head")
    defects = known.get("defects")
    posted = known.get("posted")
    rule = (
        " A review comment of a kind is posted once per head of a pull request; a new one only for a new head or with"
        " another number of defects (ADR-1145)."
    )
    same = [
        item
        for item in (posted if isinstance(posted, list) else [])
        if isinstance(item, Mapping) and item.get("defects") in (defects, None)
    ]
    if not isinstance(head, str) or not isinstance(defects, int) or not same:
        return (
            f"Not posted: whether pull request {repo}#{number} already holds this {kind} comment could not be read at"
            " GitHub, or the comment names no number of defects, so the platform cannot rule out a repetition." + rule
        )
    url = f"https://github.com/{repo}/pull/{number}#issuecomment-{same[0].get('comment_id')}"
    return (
        f"Not posted: pull request {repo}#{number} already holds a {kind} comment for head {head[:12]} with the same"
        f" result ({defects} defects): {url}." + rule
    )
