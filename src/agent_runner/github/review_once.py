"""The facts of one review comment of a kind per head the runner reads for the hub (ADR-1145, the owner's finding on
DFXswiss/agent#1105: the same Review 1 of the same head was posted twice, 30 seconds apart).

A review comment of a kind - Review 1 (the first review run) or Review 2 (the second) - is posted once per head of a
pull request; a further one of the same kind for the same head only with another result: the integer `defects` of its
machine block, and for Review 2 also its boolean `blocks_merge` (a newer Review 2 with `blocks_merge` false clears an
older blocking one, `docs/a38.md`, "Review completion"). The **hub** decides (`agent_hub.operations.reviews`, check
H3b of the registration): it never sees the parameters of an operation and does not read GitHub, so the runner reads
the facts in the pre-check and names them in plaintext in the registration (`review_once`). The runner refuses no
repetition by a rule of its own (KONZEPT E-76, E-78): a fact it cannot read it names as unknown (`None`), and the hub
refuses (fail closed); the one local refusal is the guard's own, of a review block the guard does not read
(`checked`).

- `Facts`: `review` - the comment is an A38 review record (`text_rules.kind`: the guard's marker anywhere, or
  `a38_review: true`); `run` - `first` or `second` (the guard's own rule: the lanes of the second run make a second
  run, `a38_review.check_comment`); `head` - the head the review's machine block names (a full commit ID), else the
  pull request's current head: the guard counts a review of an ancestor after markdown-only commits, so a review is
  held and claimed under the head it names (Review 2 of #1145); it is known only once the pull request read (its
  author is needed); `defects` - the new review's number of
  defects; `blocks_merge` - for Review 2 the block's `blocks_merge` when it is a boolean (`flag`), else - and always
  for Review 1, whose result is its `defects` alone - `None`; `model` - for Review 2 the `model_number` every pass lane
  (`result` `pass`) of its block names alike (`model_of`), else - and always for Review 1 - `None` (unknown); `posted` -
  the review comments of the same kind the pull request already holds for that head: the comments of the pull
  request's author (the only poster the guard counts) whose machine block names the head, each with its ID, its
  `defects`, its `blocks_merge` (`flag`) and its `model` (`model_of`); `None` where nothing was read or a read failed.
  ADR-1153 decision 3 counts a Review 2 without the base's `review2_model` on its pass lanes as missing, so the hub
  takes a Review 2 of another known model as no repetition of one with the same result (ADR-1145 as amended
  2026-12-19, DFXswiss/agent#1839 and #1841; `agent_hub.operations.reviews.other_model`).
- `read_facts(client, repo, number, body, a38_review)` reads them: the pull request (`GET /repos/{r}/pulls/{n}`: its
  head and author), then its comments (at most `COMMENT_PAGES` pages).
- `checked(request)`: the pre-check of `github.comment` - the comment gate (`text_gate.checked`), then for a review
  record the guard's parser (`unreadable`): a block the guard does not read, or one without a non-negative integer
  `defects`, is a local rejection `params_invalid` with the guard's reason (never the hub's `review_duplicate`); then
  the facts in the pre-check data (`DATA`), read with the resolved identity; a comment that is no review record reads
  nothing. The registration adds the pull request as its link tag (`operations.register.review_field`), under which
  the hub keeps one live review of a kind per pull request, head and result (`agent_hub.operations.reviews.claim`).
- `web_facts(params)`: the facts of a `web.request` - a request whose decoded texts (`web_texts`: the body and its
  percent and form decodings, JSON at any depth with JSON inside strings and GraphQL variables, as `label_names`
  reads a label write, and the query string) carry the review marker in any case, or that do not decode to the end, or
  that is a write to a GraphQL path of a GitHub API host (`api.github.com` or the host of the runner's configured
  GitHub API; a URL without a host counts) whose texts name the word `mutation` and a comment (its strings may hide the
  marker in GraphQL escapes; `graphql_write`), is a review whose other facts stay unknown, so the hub refuses it;
  nothing is read.
- `message(facts, repo, number, models=...)`: the sentence of the refusal `review_duplicate`, naming the existing
  comment (the hub answers only the code; `operations.pipeline` adds it); towards a hub that judges the models it names
  no comment of another known model as the same.
- `hub_takes_facts(desired)`: the hub takes `review_once` (`limits.api` 3); an older hub refuses the unknown field.
- `hub_takes_models(desired)`: the hub takes `model` in `review_once` and in each posted review (`limits.api` 7);
  towards an older hub the registration names no `model` (`registration`), exactly as before.
- `finding_classes(desired)`: the hub's switch `finding_classes` (its device state's `limits.finding_classes`,
  ADR-2294); `take(desired)` keeps it from every device state and `held()` answers it to the guard's code on this
  device, which reads the review comments with it (`a38`, `approval_gate`, `review_rule`).
"""

from __future__ import annotations

import contextlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from agent_cli.a38_review import RUNS, ReviewError, parse_review_block
from agent_runner.github import label_names, text_rules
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
FIELDS = ("review", "run", "head", "defects", "blocks_merge", "posted")
"""The facts of the registration, in the contract's order."""
MODEL_FIELD = "model"
"""The model of a Review 2 and of each posted review, named only to a hub of `HUB_MODEL_API` (`registration`)."""
POSTED_FIELDS = ("comment_id", "defects", "blocks_merge")
"""The facts of a posted review towards every hub (`MODEL_FIELD` only to a hub of `HUB_MODEL_API`)."""
COMMENT_PAGES = 10
"""At most 1000 comments of a pull request are read for its reviews (as `label_ci`)."""
HUB_API = 3
"""`limits.api` of a hub that takes `review_once` in a registration."""
HUB_MODEL_API = 7
"""`limits.api` of a hub that takes `model` in `review_once` (ADR-1145 as amended 2026-12-19)."""
MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,127}")
"""A model number the registration names (the contract's pattern, `agent_hub.operations.reviews.MODEL_PATTERN`); any
other value is an unknown model."""
MARKER = "A38-REVIEW:v1"
"""The guard's review marker without its comment brackets, so it is found in a JSON-escaped request body too."""
SECOND = frozenset(RUNS[1])
"""The lanes of the second review run."""


def hub_takes_facts(desired: Mapping[str, Any] | None) -> bool:
    """The hub takes `review_once` in a registration (`limits.api` `HUB_API` or more)."""
    found = None if desired is None else desired.get("limits")
    value = found.get("api") if isinstance(found, Mapping) else None
    return isinstance(value, int) and not isinstance(value, bool) and value >= HUB_API


def hub_takes_models(desired: Mapping[str, Any] | None) -> bool:
    """The hub takes `model` in `review_once` and in each posted review (`limits.api` `HUB_MODEL_API` or more)."""
    found = None if desired is None else desired.get("limits")
    value = found.get("api") if isinstance(found, Mapping) else None
    return isinstance(value, int) and not isinstance(value, bool) and value >= HUB_MODEL_API


SWITCH = "finding_classes"
"""The field of the hub's `limits` that is true while the hub's switch `finding_classes` is on (ADR-2294), published
like `limits.pull_page_link` (`agent_runner.github.pull_page`)."""


_SWITCH_HELD: list[bool] = [False]
"""The switch of the newest device state (`take`): off before the first one, as after a restart."""


def finding_classes(desired: Mapping[str, Any] | None) -> bool:
    """The hub's switch `finding_classes` is on: its device state names `limits.finding_classes` exactly true; absent
    (an older hub), false or any other value it is off, and the guard's code reads the review comments as before."""
    found = desired.get("limits") if isinstance(desired, Mapping) else None
    return isinstance(found, Mapping) and found.get(SWITCH) is True


def take(desired: Mapping[str, Any] | None) -> None:
    """Keep the switch of the device state `desired` (None: no state, nothing changes), called with every device state
    the runner fetches (`agent_runner.reconcile.state.fetch_state`), as `pull_page.publish`."""
    if desired is not None:
        _SWITCH_HELD[0] = finding_classes(desired)


def held() -> bool:
    """The switch `finding_classes` of the newest device state (`take`), for the guard's code of the device (`a38`,
    `approval_gate`, `review_rule`)."""
    return _SWITCH_HELD[0]


BLOCKERS = "merge_blockers"
"""The count of merge blockers a Review 2 block of the switch `finding_classes` carries in place of `blocks_merge`
(ADR-2294): facts of such a block name it in place of `blocks_merge` (`signal`), so the hub derives the result from
it."""


def signal(blocks_merge: bool | None, merge_blockers: int | None, counted: bool) -> dict[str, Any]:
    """The merge signal of facts: `merge_blockers` where the block carries the count (`counted`), else `blocks_merge`,
    exactly as before ADR-2294."""
    return {BLOCKERS: merge_blockers} if counted else {"blocks_merge": blocks_merge}


@dataclass(frozen=True)
class Posted:
    """A review comment of the same kind and head the pull request already holds."""

    comment_id: int
    defects: int | None
    blocks_merge: bool | None = None
    model: str | None = None
    merge_blockers: int | None = None
    counted: bool = False

    def registration(self) -> dict[str, Any]:
        """The posted review in the pre-check data (`signal`)."""
        signalled = signal(self.blocks_merge, self.merge_blockers, self.counted)
        return {"comment_id": self.comment_id, "defects": self.defects, **signalled, "model": self.model}


@dataclass(frozen=True)
class Facts:
    """What the device read (module docstring)."""

    review: bool
    run: str | None = None
    head: str | None = None
    defects: int | None = None
    blocks_merge: bool | None = None
    posted: tuple[Posted, ...] | None = None
    model: str | None = None
    merge_blockers: int | None = None
    counted: bool = False

    def registration(self) -> dict[str, Any]:
        """The facts of the pre-check data: `review_once` of the registration
        (`contracts/api/device-operations.request.json`) with `model`, which `registration` (the module function) names
        only to a hub of `HUB_MODEL_API`, and `merge_blockers` in place of `blocks_merge` for a block that carries the
        count (`signal`, ADR-2294)."""
        posted = None if self.posted is None else [item.registration() for item in self.posted]
        return {
            "review": self.review,
            "run": self.run,
            "head": self.head,
            "defects": self.defects,
            **signal(self.blocks_merge, self.merge_blockers, self.counted),
            "model": self.model,
            "posted": posted,
        }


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


REFUSED = "The A38 guard would not count this comment, so it was not posted: "
"""The beginning of the refusal of a review comment whose block the guard does not read (`github.a38.REFUSED`)."""
DEFECTS_REASON = "review defects must be an integer >= 0"
"""The guard's reason for a review block without a number of defects (`a38_review.validate_declaration`)."""


def unreadable(body: str) -> str | None:
    """The guard's reason why it does not read the review block of `body` (`a38_review.parse_review_block`, then a
    non-negative integer `defects`), None when it reads it: such a comment is refused locally with that reason in the
    pre-check (`checked`), so the hub's `review_duplicate` stays for a repeat that parsed or for comments that did not
    read."""
    try:
        data = parse_review_block(body)
    except ReviewError as error:
        return str(error)
    except (ValueError, RecursionError):
        return "JSON is invalid: nested too deep or a number too long"
    return None if count(data.get("defects")) is not None else DEFECTS_REASON


def run_of(data: Mapping[str, Any]) -> str:
    """`second` when the block's lanes are exactly those of the second run, else `first`
    (`a38_review.check_comment`)."""
    lanes = data.get("lanes")
    ids = {lane.get("id") for lane in lanes if isinstance(lane, Mapping)} if isinstance(lanes, list) else set()
    return "second" if ids == SECOND else "first"


def count(value: object) -> int | None:
    """A number of defects: a non-negative integer, else None."""
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def flag(data: Mapping[str, Any], run: str) -> bool | None:
    """The block's `blocks_merge` when the review is a second run and it is a boolean, else None: part of the result of
    Review 2 (a newer one with `blocks_merge` false clears an older blocking one, `docs/a38.md`), never of Review 1."""
    value = data.get("blocks_merge")
    return value if run == "second" and isinstance(value, bool) else None


def counted(data: Mapping[str, Any] | None, run: str | None) -> bool:
    """The block of a Review 2 carries `merge_blockers` (`BLOCKERS`, the switch `finding_classes`, ADR-2294)."""
    return data is not None and run == "second" and BLOCKERS in data


def blockers(data: Mapping[str, Any] | None, run: str | None) -> int | None:
    """The count of merge blockers of a Review 2 block that carries it (`counted`), a non-negative integer, else
    None."""
    return count(data.get(BLOCKERS)) if data is not None and counted(data, run) else None


def model_of(data: Mapping[str, Any], run: str) -> str | None:
    """The model of a Review 2: the `model_number` every pass lane (`result` `pass`) of its block names alike, when it
    is a model number (`MODEL`); else - no pass lane, lanes that name none or not one alike, and always for Review 1 -
    None, an unknown model, which the hub never takes for another model (fail closed)."""
    lanes = data.get("lanes")
    if run != "second" or not isinstance(lanes, list):
        return None
    numbers = [lane.get("model_number") for lane in lanes if isinstance(lane, Mapping) and lane.get("result") == "pass"]
    first = numbers[0] if numbers else None
    if not isinstance(first, str) or MODEL.fullmatch(first) is None or any(number != first for number in numbers):
        return None
    return first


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
        comment_id = count(comment.get("id"))
        if data is None or data.get("head") != head or run_of(data) != run or not comment_id:
            continue
        defects, blocks = count(data.get("defects")), flag(data, run)
        found.append(
            Posted(
                comment_id=comment_id,
                defects=defects,
                blocks_merge=blocks,
                model=model_of(data, run),
                merge_blockers=blockers(data, run),
                counted=counted(data, run),
            )
        )
    return tuple(found)


async def read_facts(client: GitHubClient, repo: str, number: int, body: str, *, a38_review: bool) -> Facts:
    """The facts of a comment (module docstring); what does not read stays unknown."""
    if text_rules.kind(body, a38_review=a38_review) != text_rules.REVIEW:
        return NOT_A_REVIEW
    data = block(body)
    run = None if data is None else run_of(data)
    defects = None if data is None else count(data.get("defects"))
    blocks = None if data is None or run is None else flag(data, run)
    model = None if data is None or run is None else model_of(data, run)
    # ADR-2294: a Review 2 block that carries `merge_blockers` names the count in place of `blocks_merge`
    shape: dict[str, Any] = {"merge_blockers": blockers(data, run), "counted": counted(data, run)}
    unknown = Facts(review=True, run=run, defects=defects, blocks_merge=blocks, model=model, **shape)
    try:
        pull = (await client.request("GET", f"/repos/{repo}/pulls/{number}")).data
    except GitHubError:
        return unknown
    found = pull.get("head") if isinstance(pull, Mapping) else None
    head = found.get("sha") if isinstance(found, Mapping) else None
    author = _user_id(pull) if isinstance(pull, Mapping) else None
    if not isinstance(head, str) or SHA.fullmatch(head) is None or count(author) is None:
        return unknown
    named = None if data is None else data.get("head")
    if isinstance(named, str) and SHA.fullmatch(named) is not None:
        # the head the review names: a Review 1 of an ancestor the guard still counts after markdown-only commits is a
        # review of that head, held and claimed under it, never under the newer current head (Review 2 of #1145)
        head = named
    if run is None:
        return Facts(review=True, head=head, defects=defects)
    try:
        comments = await client.items(f"/repos/{repo}/issues/{number}/comments", max_pages=COMMENT_PAGES)
    except GitHubError:
        return Facts(review=True, run=run, head=head, defects=defects, blocks_merge=blocks, model=model, **shape)
    posted = posted_reviews(comments, author=author, head=head, run=run)
    return Facts(
        review=True, run=run, head=head, defects=defects, blocks_merge=blocks, posted=posted, model=model, **shape
    )


async def checked(request: PrecheckRequest) -> PrecheckResult:
    """The pre-check of `github.comment` (module docstring): the comment gate, then the facts of the review comments
    into the pre-check data; the registration carries them to the hub, which decides on a repetition. The only refusal
    here is the guard's own: a review block the guard does not read is refused locally with `params_invalid` and the
    guard's reason (`unreadable`), as the executor's guard check would refuse it, before the comment gate; nothing else
    is refused."""
    # the registration imports this module for its facts; the pre-check's modules import the operations' modules
    from agent_runner.github import identity, ops, text_gate  # noqa: PLC0415
    from agent_runner.operations import extensions  # noqa: PLC0415

    params = request.params
    body = str(params.get("body", ""))
    flagged = params.get("a38_review") is True
    review = text_rules.kind(body, a38_review=flagged) == text_rules.REVIEW
    reason = unreadable(body) if review else None
    if reason is not None:
        # the guard would not count it: a local rejection with the guard's reason, never `review_duplicate` - before the
        # comment gate, whose name rule would otherwise refuse the record's model names first: a block that does not
        # parse lets no verified model through (`a38_models.pass_lanes`), so broken JSON read as a vendor-name refusal
        # (test (a) of 2026-12-23, gap 4)
        raise extensions.CheckFailed("params_invalid", pointers=["/params/body"], message=f"{REFUSED}{reason}.")
    result = await text_gate.checked(request)
    if not review:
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


def web_texts(body: str, query: str) -> list[str] | None:
    """Every text a `web.request` may carry a comment in, decoded as `label_names` decodes a label write: the body and
    every reading of its percent escapes (a form or a percent-encoded body), the keys and values of each reading as
    form fields, each of them read as JSON with the texts at any depth, also of JSON inside JSON strings and GraphQL
    variables (`label_names.graphql_texts`), and the same of the URL's query string. None when it cannot be read to
    the end: escapes left after `label_names.DECODE_ROUNDS`, JSON nested too deep, with a key twice or inside
    `label_names.JSON_ROUNDS` JSON texts."""
    readings, escaped = label_names.readings(body)
    if escaped:
        return None
    pieces = [*readings, *(text for reading in readings for pair in label_names.params(reading) for text in pair)]
    found: list[str] = []
    for piece in pieces:
        try:
            value: object = label_names.load(piece)
        except json.JSONDecodeError:
            value = piece  # no JSON: searched as the text it is
        except (ValueError, RecursionError):
            return None  # JSON that does not read to the end: a key twice, nested or an integer too long
        if label_names.too_deep(value):
            return None  # nested deeper than the texts are walked
        texts = label_names.graphql_texts(value, "")
        if texts is None:
            return None
        found.extend(texts)
    query_texts = label_names.graphql_texts(None, query)
    return None if query_texts is None else [*found, *query_texts]


MUTATION = re.compile(r"\bmutation\b", re.IGNORECASE)
COMMENT_WORD = re.compile(r"comment", re.IGNORECASE)
"""A GraphQL mutation that names a comment (`addComment`, `updateIssueComment`, ...), sent as a write to a GraphQL path
(`graphql_write`): its body text may carry the review marker in GraphQL string escapes (`\\u0041`, `\\u{41}`, a block
string) the decoding does not read, so it is a review whose facts are unknown, as `label_names.adds_ci` reads a
mutation that names a label. `mutation` is a word (the GraphQL keyword, not `permutation`); the comment field may be
part of a name (`addComment`)."""


GITHUB_API = "https://api.github.com"
"""GitHub's API (the default of the setting `GITHUB_API_URL`, `config._URL_DEFAULTS`): its host is a GitHub API host
whatever the runner is configured for (`github_hosts`)."""


def github_hosts(api_url: object) -> frozenset[str]:
    """The GitHub API hosts a review comment can be written through: `api.github.com` and the host of the GitHub API the
    runner's own client is configured for (`config.github_api_url`, `client.settings_for`), lower case."""
    hosts = {urlsplit(GITHUB_API).hostname}
    if isinstance(api_url, str):
        with contextlib.suppress(ValueError):  # a setting that does not parse names no further host
            hosts.add(urlsplit(api_url).hostname)
    return frozenset(host.lower() for host in hosts if host)


def graphql_write(method: object, url: object, api_url: object = None) -> bool:
    """A write (`label_names.WRITES`) to a GitHub API host (`github_hosts`) on a path that names GraphQL in any reading
    of its percent escapes (`label_names.readings`, `label_names.GRAPHQL`), as `label_names.adds_ci` tells a GraphQL
    request: only there can a comment mutation reach the A38 guard, so a mutation of another service (Linear's
    `commentCreate`) is none. A write whose URL does not parse to a host (`vaultuse.web.target`) counts (fail
    closed)."""
    from agent_runner.vaultuse.web import target  # noqa: PLC0415 - keeps this module free of the vault's imports

    if str(method or "GET").upper() not in label_names.WRITES:
        return False
    found = target(url)
    if found is None:
        return True  # no host to judge: fail closed
    if found.host.lower() not in github_hosts(api_url):
        return False
    readings, escaped = label_names.readings(found.path.partition("?")[0])
    return escaped or any(label_names.GRAPHQL.search(reading) for reading in readings)


def web_facts(params: Mapping[str, Any], api_url: object = None) -> Facts:
    """The facts of a `web.request` (module docstring): a request whose decoded texts (`web_texts`) carry the review
    marker in any case, or whose texts cannot be read to the end, or a GraphQL write to a GitHub API host
    (`graphql_write`, `api_url` the runner's configured GitHub API) whose texts name the word `mutation` and a comment
    (`MUTATION`, `COMMENT_WORD`), is a review whose other facts are unknown."""
    url = params.get("url")
    query = urlsplit(url).query if isinstance(url, str) else ""
    texts = web_texts(str(params.get("body", "")), query)
    if texts is None or any(MARKER.casefold() in text.casefold() for text in texts):
        return Facts(review=True)
    joined = " ".join(texts)
    if MUTATION.search(joined) and COMMENT_WORD.search(joined) and graphql_write(params.get("method"), url, api_url):
        return Facts(review=True)
    return NOT_A_REVIEW


def _swapped(name: str, facts: Mapping[str, Any]) -> str:
    """`merge_blockers` in place of `blocks_merge` where the facts name it (ADR-2294), else the name itself."""
    return BLOCKERS if name == "blocks_merge" and BLOCKERS in facts else name


def registration(facts: Mapping[str, Any], *, models: bool = False) -> dict[str, Any]:
    """`review_once` of the registration from the facts of the pre-check data: with the `model` of the review and of
    each posted review only to a hub that takes it (`models`, `hub_takes_models`); towards an older hub exactly the
    fields it knows. Facts that name `merge_blockers` (a block of the switch `finding_classes`, ADR-2294) keep it in
    place of `blocks_merge`, the review and each posted review alike."""
    found = {_swapped(name, facts): facts.get(_swapped(name, facts)) for name in FIELDS}
    posted = found["posted"]
    names = (*POSTED_FIELDS, MODEL_FIELD) if models else POSTED_FIELDS
    if isinstance(posted, list):
        found["posted"] = [
            {_swapped(name, item): item.get(_swapped(name, item)) for name in names}
            if isinstance(item, Mapping)
            else item
            for item in posted
        ]
    if models:
        found[MODEL_FIELD] = facts.get(MODEL_FIELD)
    return found


KINDS = {"first": "Review 1", "second": "Review 2"}


def known_model(value: object) -> str | None:
    """A model the facts name (`MODEL`), else None (unknown)."""
    return value if isinstance(value, str) and MODEL.fullmatch(value) is not None else None


def _blocks(facts: Mapping[str, Any]) -> bool | None:
    """The flag that is part of a Review 2's result, as the hub compares it
    (`agent_hub.operations.reviews.result_flag`): None for facts that name `merge_blockers` (their count equals their
    `defects`, so `defects` alone is the result, ADR-2294), else their boolean `blocks_merge`."""
    if BLOCKERS in facts:
        return None
    value = facts.get("blocks_merge")
    return value if isinstance(value, bool) else None


def _unread_count(facts: Mapping[str, Any]) -> bool:
    """Facts that name `merge_blockers` whose count did not read: their result is unknown (the hub's
    `_unread_count`)."""
    return BLOCKERS in facts and count(facts.get(BLOCKERS)) is None


def _readable(item: Mapping[str, Any], second: bool, classes: bool) -> bool:
    """A posted review the hub compares in the switch's state (`agent_hub.operations.reviews.readable`, ADR-2294):
    `classes` is whether the new Review 2 names `merge_blockers` (the hub takes only that shape while the switch is on).
    One of the other shape - a boolean `blocks_merge` while on, `merge_blockers` while off, or a count unequal to its
    `defects` - is left out. Every posted Review 1 is read: its result is its `defects` alone."""
    if not second:
        return True
    if BLOCKERS in item:
        found, defects = count(item.get(BLOCKERS)), count(item.get("defects"))
        return classes and (found is None or defects is None or found == defects)
    return not (classes and isinstance(item.get("blocks_merge"), bool))


def message(facts: object, repo: object, number: object, *, models: bool = False) -> str:
    """The sentence of the refusal `review_duplicate` (module docstring), printable ASCII. With `models` (a hub of
    `HUB_MODEL_API`, `hub_takes_models`) a posted Review 2 whose known model differs from the new one's known model is
    never named as the same comment, as the hub judges it (`agent_hub.operations.reviews.other_model`)."""
    known = facts if isinstance(facts, Mapping) else {}
    kind = KINDS.get(str(known.get("run")), "review")
    head = known.get("head")
    defects = known.get("defects")
    second = known.get("run") == "second"
    blocks = _blocks(known) if second else None
    classes = BLOCKERS in known
    model = known_model(known.get(MODEL_FIELD)) if second and models else None
    posted = known.get("posted")
    rule = (
        " A review comment of a kind is posted once per head of a pull request; a new one only for a new head or with"
        " another result: another number of defects, for Review 2 also another blocks_merge (ADR-1145)"
        + (", or a Review 2 of another known model." if models else ".")
    )

    def other(item: Mapping[str, Any]) -> bool:
        posted_model = known_model(item.get(MODEL_FIELD))
        return model is not None and posted_model is not None and posted_model != model

    same = [
        item
        for item in (posted if isinstance(posted, list) else [])
        if isinstance(item, Mapping)
        and _readable(item, second, classes)
        and (
            item.get("defects") is None
            or (second and _unread_count(item))
            or (item.get("defects") == defects and (not second or _blocks(item) == blocks) and not other(item))
        )
    ]
    shown = f", merge_blockers {json.dumps(known.get(BLOCKERS))}" if classes else f", blocks_merge {json.dumps(blocks)}"
    result = f"{defects} defects" + (shown if second else "")
    known_run = known.get("run") in KINDS
    if isinstance(head, str) and isinstance(defects, int) and known_run and isinstance(posted, list) and not same:
        # every fact read and no posted comment matched: the hub's claim (`hub.review_claim`) holds it for another
        # operation of the workgroup that is posting, or just posted, this review
        return (
            f"Not posted: another operation of this workgroup is already posting (or just posted) this {kind} comment"
            f" for head {head[:12]} of pull request {repo}#{number} with the same result ({result})." + rule
        )
    if not isinstance(head, str) or not isinstance(defects, int) or not same:
        return (
            f"Not posted: whether pull request {repo}#{number} already holds this {kind} comment could not be read at"
            " GitHub, or the comment names no number of defects, so the platform cannot rule out a repetition." + rule
        )
    url = f"https://github.com/{repo}/pull/{number}#issuecomment-{same[0].get('comment_id')}"
    return (
        f"Not posted: pull request {repo}#{number} already holds a {kind} comment for head {head[:12]} with the same"
        f" result ({result}): {url}." + rule
    )
