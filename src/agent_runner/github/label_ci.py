"""The facts of the label `ci` the runner reads for the hub (ADR-983, the owner's decision of 2026-12-11).

The label `ci` (any case, with surrounding whitespace: `label_names.is_ci`) is added to a pull request only once a
defect-free Review 1 comment names its **current** head, and never to an issue by the platform; removing it, and keeping
a `ci` the target already carries, is always allowed. The **hub** decides (`agent_hub.operations.labels`, check H3a of
the registration): it never sees the parameters of an operation and does not read GitHub, so the runner reads the
facts in the pre-check and names them in plaintext in the registration (`label_ci`). The runner refuses nothing by a
rule of its own (KONZEPT E-76, E-78): a fact it cannot read it names as unknown (`None`), and the hub refuses (fail
closed).

- `Facts`: `requested` - the labels the operation leaves contain `ci` (for a `web.request`: the request would put `ci`
  on an issue or pull request); `present` - the target carries `ci` now; `review1` - a defect-free Review 1 comment
  names the pull request's current head; `None` where nothing was read or a read failed.
- `review1_head(comment)` reads a Review 1 comment exactly as the gate `.github/workflows/ci-after-review-1.yml` does:
  its job condition (the marker `<!-- A38-REVIEW:v1 -->`, a first-review title, the compact `"defects":0` in the
  text, a person with an accepted author association or the platform App), then its script - the guard's
  `a38_review.parse_review_block`, the title in the visible text before the block, `defects` the integer 0 and a full
  SHA as `head`. `tests/platform/runner/github/test_label_ci.py` holds it equal to the gate's script on its cases.
- `read_facts(client, repo, number, kind)` reads the facts of an update whose labels name `ci`: the pull request (`GET
  /repos/{r}/pulls/{n}`: its labels and head) or the issue (`GET /repos/{r}/issues/{n}`: its labels), then the comments
  of the pull request (at most `COMMENT_PAGES` pages) and, for a person's comment, the poster's permission (`write`,
  `maintain` or `admin`, as the gate's `may_write`; the runner's existing read `automerge.may_write`, where a
  permission that does not read counts as none). A read of the target or the comments that fails leaves the facts it
  would give unknown.
- `web_facts(params)`: the facts of a `web.request` (`label_names.adds_ci_text`); it never carries a Review 1.
- `hub_takes_facts(desired)`: the hub takes `label_ci` (`limits.api` 2); an older hub refuses the unknown field.

**Review 1 from the records** (docs/platform/pull-request-records.md, switch `records_decide`): before the comments,
`read_facts` reads the hub's review facts of the current head (`reviews`, `review_records.read`). While the hub
answers that the review records decide for the repository, `review1` is the hub's count of a defect-free Review 1
record of exactly that head and no comment is read; a read of the hub that failed leaves `review1` unknown, so the
hub's check refuses, and the message names the failed read (`_records_reason`). A pull request outside the core list
the hub keeps a row of is answered the same way while its switch `pull_records_all_repositories` is on
(`agent_hub.pulls.device_reviews`), so its message names review.verdict, never a comment. While the hub answers that
the comments decide, the comments are read as above. While `ci` is already present, only whether the records decide
is read (`_present`): the label may stay, and the update then sends no gate start. The registration and the hub's
check H3a stay as they are.
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from agent_cli.a38_review import REVIEW_BEGIN, parse_review_block
from agent_runner.github import review_records
from agent_runner.github.client import GitHubClient, GitHubError
from agent_runner.github.label_names import adds_ci_text, has_ci, person_text

ReviewFacts = Callable[[str, str, int], Awaitable[review_records.Reviews]]
"""Reads the hub's review facts of `(repository, head, number)` (`review_records.read` with the runner's context)."""

LABEL_TYPES = ("github.create_issue", "github.update_issue", "github.update_pull_request")
"""Every `github.*` operation type that sets labels (a test compares them with the contracts)."""
WEB = "web.request"
"""A request with a vault item may reach a GitHub API as well (`web_facts`)."""
HUB_TYPES = (*LABEL_TYPES, WEB)
"""Every type whose registration names `label_ci` (the hub's `agent_hub.operations.labels.LABEL_TYPES`)."""
DATA = "label_ci"
"""The key of the facts in the pre-check data and in the registration."""
DETAIL = "label_ci_detail"
"""The key of the facts behind a refusal in the pre-check data (`Facts.detail`); never sent to the hub."""
CODE = "label_forbidden"
"""The hub's refusal of the label `ci` (`agent_hub.operations.labels.CODE`)."""
COMMENT_PAGES = 10
"""At most 1000 comments of a pull request are read for its Review 1 comment (as the CI controller)."""
HUB_API = 2
"""`limits.api` of a hub that takes `label_ci` in a registration."""
PERSON_API = 19
"""`limits.api` of a hub that takes `person` in `label_ci`."""

TRUSTED = frozenset({"OWNER", "MEMBER", "COLLABORATOR", "CONTRIBUTOR"})
PLATFORM_APPS = frozenset({"dfx-agent[bot]"})
TITLES = ("First review with ", "Erster Review mit ")
COMPACT = '"defects":0'
SHA = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")


def _hub_api(desired: Mapping[str, Any] | None, least: int) -> bool:
    found = None if desired is None else desired.get("limits")
    value = found.get("api") if isinstance(found, Mapping) else None
    return isinstance(value, int) and not isinstance(value, bool) and value >= least


def hub_takes_facts(desired: Mapping[str, Any] | None) -> bool:
    """The hub takes `label_ci` in a registration (`limits.api` `HUB_API` or more)."""
    return _hub_api(desired, HUB_API)


def hub_takes_person(desired: Mapping[str, Any] | None) -> bool:
    """The hub takes `person` in `label_ci` (`limits.api` `PERSON_API` or more)."""
    return _hub_api(desired, PERSON_API)


@dataclass(frozen=True)
class Facts:
    """What the device read (module docstring); `head`, `reviewed` (the heads the defect-free Review 1 comments of
    the pull request name, the current head only from a poster with write access) and `unwritable` (a defect-free
    Review 1 comment names the current head, but its poster has no write access) stay on this device: they name the
    reason of a refusal (`message`), never the hub."""

    requested: bool
    present: bool | None = None
    review1: bool | None = None
    person: bool = False
    """The labels name a person to wait for (`label_names.names_person`, #3317)."""
    head: str | None = field(default=None, compare=False)
    reviewed: tuple[str, ...] | None = field(default=None, compare=False)
    unwritable: bool = field(default=False, compare=False)
    records: bool = field(default=False, compare=False)
    """The review records decide for the repository: `review1` is the hub's answer (`review_records`)."""
    unread: str | None = field(default=None, compare=False)
    """Why the hub's review facts did not read while the records may decide (`review_records.Reviews.unread`)."""

    def registration(self) -> dict[str, bool | None]:
        """`label_ci` of the registration (`contracts/api/device-operations.request.json`)."""
        return {"requested": self.requested, "present": self.present, "review1": self.review1, "person": self.person}

    def detail(self) -> dict[str, Any]:
        """The facts behind a refusal, kept in the pre-check data (`DETAIL`) for its message."""
        reviewed = None if self.reviewed is None else list(self.reviewed)
        found = {"head": self.head, "reviewed": reviewed, "unwritable": self.unwritable}
        return {**found, "records": self.records, "unread": self.unread} if self.records else found


# -- Review 1, as the gate reads it ------------------------------------------------------------------------------


def platform_app(comment: Mapping[str, Any]) -> bool:
    """The comment was posted by the platform App (`user.type` Bot and an allowlisted login)."""
    user = comment.get("user") or {}
    return isinstance(user, Mapping) and user.get("type") == "Bot" and user.get("login") in PLATFORM_APPS


def trusted_person(comment: Mapping[str, Any]) -> bool:
    """A person's comment (`user.type` not Bot) with an accepted author association."""
    user = comment.get("user") or {}
    return isinstance(user, Mapping) and user.get("type") != "Bot" and comment.get("author_association") in TRUSTED


def _condition(body: str) -> bool:
    """The gate's job condition on the text (the poster is checked by `review1_head`)."""
    return REVIEW_BEGIN in body and any(title in body for title in TITLES) and COMPACT in body


def _block(body: str) -> dict[str, Any] | None:
    """The review block as the guard's `parse_review_block` reads it, else None - also for a block nested too deep or
    with an integer too long to parse (`ValueError`, as the gate's `block` catches it; `ReviewError` is one), so such a
    comment does not count and never stops the reading of the others."""
    try:
        return parse_review_block(body)
    except (ValueError, RecursionError):
        return None


def review1_head(comment: object) -> str | None:
    """The head a defect-free Review 1 comment of a trusted poster names, else None (module docstring)."""
    if not isinstance(comment, Mapping):
        return None
    body = comment.get("body")
    if not isinstance(body, str) or not _condition(body) or not (trusted_person(comment) or platform_app(comment)):
        return None
    data = _block(body)
    visible = body[: body.find(REVIEW_BEGIN)].splitlines()
    if data is None or not any(line.strip().startswith(TITLES) for line in visible):
        return None
    defects, head = data.get("defects"), data.get("head")
    clean = isinstance(defects, int) and not isinstance(defects, bool) and defects == 0
    return head if clean and isinstance(head, str) and SHA.fullmatch(head) else None


async def _may_write(client: GitHubClient, repo: str, comment: Mapping[str, Any]) -> bool:
    """The poster has write, maintain or admin permission (`automerge.may_write`, the same read the gate's `may_write`
    makes; a permission that does not read counts as none); the platform App stands for itself."""
    from agent_runner.github.automerge import may_write  # noqa: PLC0415 - automerge imports the executors' modules

    if platform_app(comment):
        return True
    user = comment.get("user") or {}
    login = user.get("login") if isinstance(user, Mapping) else None
    return isinstance(login, str) and bool(login) and await may_write(client, repo, login)


async def _reviews(
    client: GitHubClient, repo: str, number: int, head: str
) -> tuple[bool | None, tuple[str, ...] | None, bool]:
    """Whether a defect-free Review 1 comment of a trusted poster with write access names `head`; the heads the
    defect-free Review 1 comments of trusted posters name (oldest first, each once; for the message of a refusal) -
    `head` only from a poster with write access, so a comment of `head` whose poster has none (a contributor through a
    fork) is never named as a Review 1 of the current head -; and whether such a comment of `head` exists (Review 2 of
    #1145: the refusal named it as a Review 1 of the current head and asked for one more, which `review_once` refuses
    as a repetition). `(None, None, False)` when the comments do not read."""
    try:
        comments = await client.items(f"/repos/{repo}/issues/{number}/comments", max_pages=COMMENT_PAGES)
    except GitHubError:
        return None, None, False
    named: dict[str, None] = {}
    unwritable = False
    for comment in comments:
        found = review1_head(comment)
        if found is None:
            continue
        if found == head:
            if await _may_write(client, repo, comment):
                return True, (*named, head), unwritable
            unwritable = True
            continue
        named.setdefault(found, None)
    return False, tuple(named), unwritable


async def read_facts(
    client: GitHubClient,
    repo: str,
    number: int,
    kind: str,
    *,
    pull: Mapping[str, Any] | None = None,
    reviews: ReviewFacts | None = None,
) -> Facts:
    """The facts of an update (`kind`: `github.update_pull_request` or `github.update_issue`) whose labels name `ci`
    (module docstring); what does not read stays unknown. `pull`: GitHub's answer of the pull request the same
    pre-check read already (`text_gate._pull_of`, ADR-2032 pull request B), taken instead of reading it again.
    `reviews`: the hub's review facts of a head (`review_records.read` with the runner's context; module docstring,
    "Review 1 from the records"); None: the comments."""
    is_pull = kind == "github.update_pull_request"
    path = f"/repos/{repo}/pulls/{number}" if is_pull else f"/repos/{repo}/issues/{number}"
    try:
        data = pull if is_pull and pull is not None else (await client.request("GET", path)).data
    except GitHubError:
        return Facts(requested=True)
    if not isinstance(data, Mapping):
        return Facts(requested=True)
    found = data.get("head") if is_pull else None
    head = found.get("sha") if isinstance(found, Mapping) else None
    head = head if isinstance(head, str) and SHA.fullmatch(head) is not None else None
    if has_ci(data.get("labels")):
        return await _present((repo, number, head), reviews)
    if not is_pull:
        return Facts(requested=True, present=False, review1=False)  # an issue has no head and no Review 1
    if head is None:
        return Facts(requested=True, present=False)
    return await _head_facts(client, (repo, number, head), reviews)


async def _present(pull: tuple[str, int, str | None], reviews: ReviewFacts | None) -> Facts:
    """The facts while `ci` is already present: the label may stay, whatever a Review 1 says; still the hub is asked
    whether the review records decide for the repository (`Facts.records`, `pull_update.records_decided`), so an update
    whose own read of the labels no longer finds `ci` sends no gate start then (Review 2 of #2440). An issue, a head
    that does not read or no reader of the hub's facts: nothing more is read."""
    repo, number, head = pull
    if head is None or reviews is None:
        return Facts(requested=True, present=True)
    hub = await reviews(repo, head, number)
    return Facts(requested=True, present=True, head=head, records=hub.records, unread=hub.unread)


async def _head_facts(client: GitHubClient, pull: tuple[str, int, str], reviews: ReviewFacts | None) -> Facts:
    """The facts of the current head `head` of the pull request `(repo, number, head)` without `ci`: from the hub's
    count of the head's Review 1 record while the records decide (a read that failed leaves `review1` unknown, and the
    hub refuses), else from the comments."""
    repo, number, head = pull
    hub = review_records.COMMENTS if reviews is None else await reviews(repo, head, number)
    if hub.records:
        review1 = None if hub.unread is not None else hub.clean(1)
        return Facts(requested=True, present=False, review1=review1, head=head, records=True, unread=hub.unread)
    review1, reviewed, unwritable = await _reviews(client, repo, number, head)
    return Facts(requested=True, present=False, review1=review1, head=head, reviewed=reviewed, unwritable=unwritable)


RULE = (
    " The label ci is added to a pull request only once a defect-free Review 1 comment names its current head, never to"
    " an issue (ADR-983); the platform sets it itself right before it posts a defect-free Review 1 comment on a draft"
    " (ADR-1145)."
)
RECORDS_RULE = (
    " While the review records decide, the label ci is added to a pull request only once the hub counts a defect-free"
    " Review 1 record of its current head (docs/platform/pull-request-records.md), never to an issue (ADR-983)."
)


def _records_reason(repo: object, number: object, head: object, unread: object) -> str:
    """The missing fact while the review records decide (`Facts.records`): the hub's facts did not read, or the hub
    counts no defect-free Review 1 record of the current head."""
    short = head[:12] if isinstance(head, str) else "unknown"
    if isinstance(unread, str):
        return (
            f"the review records decide for {repo}, and the review records of the current head {short} of pull request"
            f" {repo}#{number} could not be read: {unread}. Try again when the hub answers."
        )
    return (
        f"the review records decide for {repo}, and the hub counts no defect-free Review 1 record of the current head"
        f" {short} of pull request {repo}#{number}; a review comment without a record counts for nothing. Give"
        " Review 1 for the current head with review.verdict and its record."
    )


def _short(heads: object) -> str:
    found = [head[:12] for head in heads if isinstance(head, str)] if isinstance(heads, list) else []
    return ", ".join(found)


PERSON_REFUSED = (
    "Label waits-for:<login> not set: who waits for whom stands only on agent.dfx.swiss, never on GitHub. Leave every"
    " label that starts with waits-for: out of the labels and ask again only for the rest of the change. Wait for no"
    " person: do the work, and say in your last answer in one plain sentence what was impossible for you and why."
)
"""The sentence of a refusal for a label that names a person (#3317)."""


def message(op_type: str, facts: object, detail: object, repo: object, number: object) -> str:
    """The sentence of the hub's refusal `label_forbidden` (which answers only the code): the fact that is missing,
    read from the pre-check data (`DATA`, `DETAIL`), printable ASCII, at most 1024 characters."""
    known = facts if isinstance(facts, Mapping) else {}
    if known.get("person") is True:
        return PERSON_REFUSED
    more = detail if isinstance(detail, Mapping) else {}
    head = more.get("head")
    if op_type == WEB:
        reason = "a web request never adds the label ci; add it with github.update_pull_request after Review 1."
    elif op_type == "github.create_issue":
        reason = f"a new issue in {repo} never gets ci; the platform never adds ci to an issue."
    elif op_type != "github.update_pull_request":
        reason = f"issue {repo}#{number} does not carry ci, and the platform never adds ci to an issue."
    elif known.get("present") is None:
        reason = f"pull request {repo}#{number} could not be read at GitHub, so its labels and head are unknown."
    elif more.get("records") is True:
        reason = _records_reason(repo, number, head, more.get("unread"))
    elif known.get("review1") is None:
        reason = (
            f"the comments of pull request {repo}#{number} could not be read at GitHub, so its Review 1 is unknown."
        )
    elif not isinstance(head, str):
        reason = f"the current head of pull request {repo}#{number} could not be read at GitHub."
    elif more.get("unwritable") is True:
        reason = (
            f"a defect-free Review 1 comment names the current head {head[:12]} of pull request {repo}#{number}, but"
            f" its poster has no write access to the repository {repo}; only a Review 1 comment of a poster with write"
            " access (or of the platform App) counts."
        )
    elif _short(more.get("reviewed")):
        reason = (
            f"no defect-free Review 1 comment names the current head {head[:12]} of pull request {repo}#{number}; the"
            f" defect-free Review 1 comments name {_short(more.get('reviewed'))}. Post Review 1 for the current head."
        )
    else:
        reason = (
            f"pull request {repo}#{number} has no defect-free Review 1 comment of a poster with write access for its"
            f" current head {head[:12]}. Post Review 1 for the current head."
        )
    text = "Label ci not added: " + reason + (RECORDS_RULE if more.get("records") is True else RULE)
    text = "".join(char if " " <= char <= "~" else "?" for char in text)
    return text if len(text) <= 1024 else text[:1021] + "..."


def web_facts(params: Mapping[str, Any]) -> Facts:
    """The facts of a `web.request`: `requested` when its method, path and body would put `ci` on an issue or pull
    request (`label_names.adds_ci_text`, any host); a web request never carries a Review 1, so `review1` is `False`
    and nothing is read."""
    from agent_runner.vaultuse.web import target  # noqa: PLC0415 - keeps this module free of the vault's imports

    found = target(params.get("url"))
    path, _mark, query = ("", "", "") if found is None else found.path.partition("?")
    request = (str(params.get("method", "GET")), path, str(params.get("body", "")), query)
    return Facts(requested=adds_ci_text(*request), present=None, review1=False, person=person_text(*request))
