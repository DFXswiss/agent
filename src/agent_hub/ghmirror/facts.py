"""What one stored GitHub delivery says, as the mirror keeps it (ADR-2032 S3a; github-request-inventory.md sections 4.1
and 4.2). Pure functions, no database.

`read(event, payload)` gives the facts of one delivery (`Facts`):

- **The repository** (`RepoFact`) of every payload that names one with its `id`, `full_name`, `owner.id`,
  `owner.login` and `updated_at` (the time GitHub names for the repository's settings, the order of `hub.gh_repo`);
  a payload whose repository lacks one of them gives no repository fact, and the event's own facts are still read.
  The event `repository` `deleted` marks it deleted, until a newer fact opens it again (GitHub restores a repository
  under its ID); a transfer or a rename is a newer fact like any other.
- **`pull_request`** (`PullFact`, `PullEventFact`, `LabelFact`): the pull request object of every documented action
  (`PULL_ACTIONS`), its labels with their IDs, and one event row per delivery: the action, the pull request's
  `updated_at` as the event's time, the sender as the actor and what the action names (`detail`).
  The text (title and body) is no fact: only its digest is kept, and what the hub derives from it, the declared
  auto-merge class (`agent_hub.automerge.declared.declaration`, the hub's own parser).
- **`issue_comment`** (`CommentFact`) `created`, `edited` and `deleted`: the comment, whether its issue is a pull
  request's, the digest of its text, and the A38 review record the hub's parser reads from it
  (`agent_hub.pulls.a38_reviews.read_comment_once`, with `agent_hub.pulls.store.blocks_merge_of`), so no second parser
  exists.
- **`label`** (`LabelFact`) `created`, `edited` and `deleted`. A label object carries no time, so its order is the
  order of the deliveries (`agent_hub.ghmirror.store`): `created` keeps a label only when the mirror holds none of that
  ID (`Facts.labels`, as a label a pull request names), `edited` replaces it (`Facts.label`), and `deleted` is final.

Every other event, and an action of these events that `ACTIONS` does not name, is skipped and counted by its name
(`Facts.skipped`): its body stays stored, and a later version of the projector projects it from there. The repository
of a skipped delivery is still kept. A known event whose payload lacks a field the mirror needs raises `Missing` with
the field's path, which the projector records as a reason (`field_missing`) for the object the payload names.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import astuple, dataclass, fields
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from agent_hub.automerge.declared import Declaration, declaration, layout_of
from agent_hub.pulls import a38_reviews
from agent_hub.pulls.store import blocks_merge_of

if TYPE_CHECKING:
    from agent_hub.ghmirror.checks import CheckFacts
    from agent_hub.ghmirror.reviews import PullReviewFact, ThreadFact

PULL_ACTIONS = frozenset(
    {
        "assigned",
        "auto_merge_disabled",
        "auto_merge_enabled",
        "closed",
        "converted_to_draft",
        "demilestoned",
        "dequeued",
        "edited",
        "enqueued",
        "labeled",
        "locked",
        "milestoned",
        "opened",
        "ready_for_review",
        "reopened",
        "review_request_removed",
        "review_requested",
        "synchronize",
        "unassigned",
        "unlabeled",
        "unlocked",
    }
)
"""The documented actions of `pull_request` (webhook-facts.md table A note 1) but `stacked`, whose payload GitHub's
schema does not describe: it is counted as skipped until a delivery shows its shape."""
COMMENT_ACTIONS = frozenset({"created", "edited", "deleted"})
"""The documented actions of `issue_comment`; `pinned` and `unpinned` stand in the schema only (webhook-facts.md table
C) and are counted as skipped."""
LABEL_ACTIONS = frozenset({"created", "edited", "deleted"})
REPOSITORY_ACTIONS = frozenset(
    {"archived", "created", "deleted", "edited", "privatized", "publicized", "renamed", "transferred", "unarchived"}
)
ACTIONS: Mapping[str, frozenset[str]] = {
    "pull_request": PULL_ACTIONS,
    "issue_comment": COMMENT_ACTIONS,
    "label": LABEL_ACTIONS,
    "repository": REPOSITORY_ACTIONS,
}
"""The events and actions this version projects (module docstring)."""
MAX_NAME = 255
"""The longest name the mirror keeps (a ref, a label), in UTF-8 bytes, as `hub.gh_pull` and `hub.gh_label` check."""
ACTION_RE = re.compile(r"[a-z][a-z0-9_]{0,63}")
"""An action a skipped delivery is counted by (`hub.gh_count.name`); any other is counted as `unknown`."""
_SHA_LENGTHS = (40, 64)
_HEX = frozenset("0123456789abcdef")


class Missing(ValueError):
    """A known event's payload lacks a field the mirror needs (`field` its path, `kind` and `object_id` the object the
    payload names as far as it could be read)."""

    def __init__(self, field: str, kind: str = "delivery", object_id: int | None = None) -> None:
        super().__init__(field)
        self.field = field
        self.kind = kind
        self.object_id = object_id


def digest(*values: object) -> bytes:
    """The SHA-256 of `values` as compact JSON (times as ISO text, bytes as hex): the digest of a fact or a text."""

    def plain(value: object) -> object:
        if isinstance(value, datetime):
            return value.isoformat()
        if isinstance(value, bytes):
            return value.hex()
        if isinstance(value, tuple):
            return [plain(item) for item in value]
        return value

    text = json.dumps([plain(value) for value in values], separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).digest()


def fact_digest(fact: Any) -> bytes:
    """The digest of a fact's fields without its order key (`as_of`): equal for the same fact over two hooks."""
    names = [item.name for item in fields(fact)]
    return digest(*(value for name, value in zip(names, astuple(fact), strict=True) if name != "as_of"))


# --- reading a payload ---------------------------------------------------------------------------------------------


def _obj(value: object) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _id(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and 0 < value < 2**63 else None


def _number(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and 0 < value < 2**31 else None


def _text(value: object, limit: int = MAX_NAME) -> str | None:
    return value if isinstance(value, str) and 0 < len(value.encode("utf-8", "surrogatepass")) <= limit else None


def _time(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        found = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return found.astimezone(UTC) if found.tzinfo is not None else None
    except (ValueError, OverflowError):  # out of form, or outside Python's range in UTC (year 1 or 9999 at an offset)
        return None


def _sha(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    lowered = value.lower()
    return lowered if len(lowered) in _SHA_LENGTHS and set(lowered) <= _HEX else None


def _bool(value: object) -> bool | None:
    return value if isinstance(value, bool) else None


def _need(value: Any, field: str, kind: str = "delivery", object_id: int | None = None) -> Any:
    if value is None:
        raise Missing(field, kind, object_id)
    return value


# --- the facts -----------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class RepoFact:
    """A repository (`hub.gh_repo`)."""

    id: int
    owner_id: int
    owner_login: str
    full_name: str
    private: bool
    fork: bool
    archived: bool
    default_ref: str | None
    deleted: bool
    as_of: datetime


@dataclass(frozen=True)
class LabelFact:
    """A label of a repository (`hub.gh_label`); a label has no time of its own, so its order is the delivery's."""

    id: int
    repository_id: int
    name: str
    color: str | None
    deleted: bool


@dataclass(frozen=True)
class PullFact:
    """A pull request (`hub.gh_pull`); `text_digest` stands for its title and body, which are not kept."""

    id: int
    repository_id: int
    number: int
    state: str
    merged: bool
    draft: bool
    author_id: int | None
    author_login: str | None
    head_ref: str
    head_sha: str
    head_repository_id: int | None
    base_ref: str
    base_sha: str
    label_ids: tuple[int, ...]
    labels: tuple[str, ...]
    created_at: datetime
    closed_at: datetime | None
    merged_at: datetime | None
    merged_by: str | None
    merge_sha: str | None
    auto_merge: bool
    declared_class: str | None
    declared_switches: tuple[str, ...]
    text_digest: bytes
    as_of: datetime


@dataclass(frozen=True)
class PullEventFact:
    """One action of a pull request (`hub.gh_pull_event`)."""

    pull_id: int
    repository_id: int
    number: int
    action: str
    at: datetime
    actor_id: int | None
    actor_login: str | None
    detail: str | None


@dataclass(frozen=True)
class ReviewFact:
    """The A38 review record of a comment (`hub.gh_a38_review`), as the hub's parser reads it."""

    run: int
    head_sha: str | None
    outcome: str
    defects: int | None
    model: str | None
    blocks_merge: bool | None


@dataclass(frozen=True)
class CommentFact:
    """An issue comment (`hub.gh_comment`), with the review record its text holds (`review`, None for none)."""

    id: int
    repository_id: int
    number: int
    target: str
    """`pull` for a comment on a pull request's issue, `issue` for one on a plain issue."""
    author_id: int | None
    author_login: str | None
    created_at: datetime
    deleted: bool
    text_digest: bytes
    review: ReviewFact | None
    as_of: datetime


@dataclass(frozen=True)
class Facts:
    """Everything one delivery says to the mirror (module docstring)."""

    repo: RepoFact | None = None
    pull: PullFact | None = None
    pull_event: PullEventFact | None = None
    labels: tuple[LabelFact, ...] = ()
    """Labels kept when they are new: those a pull request names and the one a `label` `created` names."""
    label: LabelFact | None = None
    """The label a `label` `edited` or `deleted` changes."""
    comment: CommentFact | None = None
    skipped: str | None = None
    """The name a skipped delivery is counted by: the event, or `<event>.<action>` for an action not projected."""
    checks: CheckFacts | None = None
    """The fact of a check run, a status or a workflow run (ADR-2032 S4, `agent_hub.ghmirror.checks`)."""
    pull_review: PullReviewFact | None = None
    """An ordinary review of a pull request (`agent_hub.ghmirror.reviews`)."""
    edited: bool = False
    """The delivery says that the text of `pull_review` changed."""
    thread: ThreadFact | None = None
    """The review thread a review comment or a thread event names (`agent_hub.ghmirror.reviews`)."""


def repository(payload: Mapping[str, Any], *, deleted: bool = False) -> RepoFact | None:
    """The repository fact of a payload (module docstring); None when it does not name one completely."""
    item = _obj(payload.get("repository"))
    owner = _obj(item.get("owner"))
    repo_id, owner_id = _id(item.get("id")), _id(owner.get("id"))
    name, login, at = item.get("full_name"), owner.get("login"), _time(item.get("updated_at"))
    if repo_id is None or owner_id is None or at is None or not isinstance(name, str) or not isinstance(login, str):
        return None
    full_name, owner_login = name.lower(), login.lower()
    if full_name.split("/", 1)[0] != owner_login:
        return None
    return RepoFact(
        repo_id,
        owner_id,
        owner_login,
        full_name,
        item.get("private") is True,
        item.get("fork") is True,
        item.get("archived") is True,
        _text(item.get("default_branch")),
        deleted,
        at,
    )


def label(item: Mapping[str, Any], repository_id: int, *, deleted: bool = False) -> LabelFact | None:
    """A label of a payload; None for an entry without an ID or a name."""
    label_id, name = _id(item.get("id")), _text(item.get("name"))
    if label_id is None or name is None:
        return None
    found = item.get("color")
    color = found.lower() if isinstance(found, str) else ""
    return LabelFact(label_id, repository_id, name, color if len(color) == 6 and set(color) <= _HEX else None, deleted)


def _declared(body: object, full_name: str) -> tuple[str | None, tuple[str, ...]]:
    found = declaration(body, layout_of(full_name).name_re)
    if isinstance(found, Declaration):
        return found.name, found.switches
    return found, ()


def _detail(action: str, payload: Mapping[str, Any], pull: Mapping[str, Any]) -> str | None:
    """What the action names (`hub.gh_pull_event.detail`)."""
    if action in ("labeled", "unlabeled"):
        return _text(_obj(payload.get("label")).get("name"))
    if action in ("review_requested", "review_request_removed"):
        reviewer = _obj(payload.get("requested_reviewer")).get("login")
        return _text(reviewer) or _text(_obj(payload.get("requested_team")).get("slug"))
    if action == "synchronize":
        return _sha(payload.get("after")) or _sha(_obj(pull.get("head")).get("sha"))
    if action == "edited":
        return _text(_obj(_obj(_obj(payload.get("changes")).get("base")).get("ref")).get("from"))
    if action in ("assigned", "unassigned"):
        return _text(_obj(payload.get("assignee")).get("login"))
    return None


def _pull(action: str, payload: Mapping[str, Any], repo: RepoFact) -> tuple[PullFact, PullEventFact, tuple[Any, ...]]:
    item = _obj(payload.get("pull_request"))
    pull_id = _need(_id(item.get("id")), "pull_request.id")
    number = _need(_number(item.get("number")), "pull_request.number", "pull", pull_id)

    def need(value: Any, field: str) -> Any:
        return _need(value, f"pull_request.{field}", "pull", pull_id)

    head, base = _obj(item.get("head")), _obj(item.get("base"))
    state = need(item.get("state") if item.get("state") in ("open", "closed") else None, "state")
    updated = need(_time(item.get("updated_at")), "updated_at")
    user = _obj(item.get("user"))
    entries = item.get("labels")
    found = [label(_obj(entry), repo.id) for entry in (entries if isinstance(entries, list) else [])]
    labels = tuple(entry for entry in found if entry is not None)
    if not isinstance(entries, list) or len(labels) != len(entries):
        raise Missing("pull_request.labels", "pull", pull_id)
    title, body = item.get("title"), item.get("body")
    declared, switches = _declared(body, repo.full_name)
    merged_by = _obj(item.get("merged_by")).get("login")
    pull = PullFact(
        pull_id,
        repo.id,
        number,
        state,
        item.get("merged") is True or item.get("merged_at") is not None,
        need(_bool(item.get("draft")), "draft"),
        _id(user.get("id")),
        _text(user.get("login"), 100),
        need(_text(head.get("ref")), "head.ref"),
        need(_sha(head.get("sha")), "head.sha"),
        _id(_obj(head.get("repo")).get("id")),
        need(_text(base.get("ref")), "base.ref"),
        need(_sha(base.get("sha")), "base.sha"),
        tuple(entry.id for entry in labels),
        tuple(entry.name for entry in labels),
        need(_time(item.get("created_at")), "created_at"),
        _time(item.get("closed_at")),
        _time(item.get("merged_at")),
        _text(merged_by, 100),
        _sha(item.get("merge_commit_sha")) if item.get("merged") is True else None,
        item.get("auto_merge") is not None,
        declared,
        switches,
        digest(title if isinstance(title, str) else None, body if isinstance(body, str) else None),
        updated,
    )
    sender = _obj(payload.get("sender"))
    event = PullEventFact(
        pull_id,
        repo.id,
        number,
        action,
        updated,
        _id(sender.get("id")),
        _text(sender.get("login"), 100),
        _detail(action, payload, item),
    )
    return pull, event, labels


def _review(body: str | None, *, classes: bool = False) -> ReviewFact | None:
    """The review a comment carries, read as the hub's reader of pull requests reads it (`agent_hub.pulls.reader`):
    with `classes`, the switch `finding_classes` (ADR-2294), a Review 2 by its `merge_blockers`, so the comparison with
    the core (`agent_hub.ghmirror.compare`) finds no difference the reading made."""
    named = {"classes": True} if classes else {}
    found = a38_reviews.read_comment_once(body, **named)
    if found is None:
        return None
    blocks = blocks_merge_of(body, found, **named)
    return ReviewFact(found.run, found.head, found.result, found.defects, found.model, blocks)


def _comment(action: str, payload: Mapping[str, Any], repo: RepoFact, *, classes: bool = False) -> CommentFact:
    item, issue = _obj(payload.get("comment")), _obj(payload.get("issue"))
    comment_id = _need(_id(item.get("id")), "comment.id")

    def need(value: Any, field: str) -> Any:
        return _need(value, field, "comment", comment_id)

    body = item.get("body")
    text = body if isinstance(body, str) else None
    user = _obj(item.get("user"))
    deleted = action == "deleted"
    return CommentFact(
        comment_id,
        repo.id,
        need(_number(issue.get("number")), "issue.number"),
        "issue" if issue.get("pull_request") is None else "pull",
        _id(user.get("id")),
        _text(user.get("login"), 100),
        need(_time(item.get("created_at")), "comment.created_at"),
        deleted,
        digest(text),
        None if deleted else _review(text, classes=classes),
        need(_time(item.get("updated_at")), "comment.updated_at"),
    )


OBJECTS: Mapping[str, tuple[str, str]] = {
    "pull_request": ("pull", "pull_request"),
    "issue_comment": ("comment", "comment"),
    "label": ("label", "label"),
    "repository": ("repository", "repository"),
}
"""The kind of object each projected event names and the payload's key of it."""


def named(event: str, payload: Mapping[str, Any]) -> tuple[str, int | None, int | None]:
    """What a delivery names as far as its payload can be read, for the reason of a delivery the projector could not
    apply: the kind and ID of its object (`delivery` and None when it names none readable) and its repository's ID."""
    repository_id = _id(_obj(payload.get("repository")).get("id"))
    kind, key = OBJECTS.get(event, ("delivery", ""))
    object_id = _id(_obj(payload.get(key)).get("id")) if key else None
    return (kind, object_id, repository_id) if object_id is not None else ("delivery", None, repository_id)


def read(event: str, payload: Mapping[str, Any], *, classes: bool = False) -> Facts:
    """The facts of one delivery (module docstring); `Missing` for a known event without a field it needs; `classes`:
    the switch `finding_classes` (ADR-2294), with which a comment's review is read (`_review`)."""
    action = payload.get("action")
    known = ACTIONS.get(event)
    deleted = event == "repository" and action == "deleted"
    repo = repository(payload, deleted=deleted)
    if known is None:
        return Facts(repo=repo, skipped=event)
    if not isinstance(action, str) or action not in known:
        named = action if isinstance(action, str) and ACTION_RE.fullmatch(action) else "unknown"
        return Facts(repo=repo, skipped=f"{event}.{named}")
    if event == "repository":
        return Facts(repo=_need(repo, "repository"))
    found = _need(repo, "repository")
    if event == "pull_request":
        pull, pull_event, labels = _pull(action, payload, found)
        return Facts(repo=found, pull=pull, pull_event=pull_event, labels=labels)
    if event == "issue_comment":
        return Facts(repo=found, comment=_comment(action, payload, found, classes=classes))
    entry = _need(label(_obj(payload.get("label")), found.id, deleted=action == "deleted"), "label")
    return Facts(repo=found, labels=(entry,)) if action == "created" else Facts(repo=found, label=entry)
