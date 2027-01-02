"""What a GitHub webhook delivery is to the platform (ADR-798 A1.1, ADR-1937 W1): its signature, what the hub stores of
every delivery and the few fields the feed routes by. Pure functions, no database.

**Signature** (`signature_valid`): GitHub signs the raw body with the hook's secret, HMAC SHA-256, and sends
`X-Hub-Signature-256: sha256=<64 hex>`; the key is the text pasted into GitHub's form, the secret's hex (`pasted_key`).
The comparison is constant-time (`hmac.compare_digest`) against the digest of each active secret's key; a missing,
malformed or wrong header verifies against none.

**Every event** (ADR-1937 section 4.2): the hub accepts a delivery of any event name GitHub sends (`EVENT_RE`: lower
case letters, digits and `_`, as `projects_v2_item`, at most 64 characters), also one the code has never seen, and
stores it whole (`agent_hub.webhooks.store.store_raw`): the body as received, GitHub's delivery headers (`headers_of`:
`X-GitHub-*`, the signatures `X-Hub-Signature*`, `Content-Type` and `User-Agent`, names in lower case), the action
(`action_of`), the owner (`owner_of`) and the repository (`repo_of`). `EVENTS` no longer decides what is stored: it is
only the list of the events the readers of today route (the feed of the platform devices and the pull reader).

**Fields** (`extract`): of the events in `EVENTS` only what routes the delivery - the action, the repository
(`owner/name` in lower case, GitHub's names ignore case), the head commit, the pull request number and a state - and
the time the payload names (`sent_at`, for the lag). Everything else of the payload is dropped.

- `check_run`, `check_suite`, `workflow_run` (the item `<event>`): head commit `<event>.head_sha`, number the first of
  `<event>.pull_requests`, state its `conclusion`, else its `status`; time `completed_at`, else `started_at` of a check
  run, `updated_at` of the others.
- `status`: head commit `sha`, state `state`, time `updated_at`.
- `pull_request`, `pull_request_review`, `pull_request_review_comment`: head commit `pull_request.head.sha`, number
  `pull_request.number`, state `pull_request.state`, time `pull_request.updated_at`.
- `issue_comment`: number `issue.number` of a pull request's issue, time `comment.updated_at`.
- `push`: head commit `after` (none for a deleted branch), time `head_commit.timestamp`.
- `issues`: the repository only (ADR-1035: the count of open issues is read again).
- `ping`: nothing.

**Owner** (`owner_of`): the GitHub owner the delivery speaks for, in lower case - the owner part of
`repository.full_name` (the name it is stored by) when `repository.owner.login` agrees, nobody when they differ;
without a repository `organization.login` (an organization hook's `ping`), else `sender.login`. An `owner` hook accepts
only deliveries of its own owner (`routes`), so whoever holds one hook's secret can speak only for that owner's
repositories.

**Installation** (`installation_of`, since 2026-12-22, ADR-1937 W2, ADR-2032 S2): the App installation a delivery of
an App's webhook names (`installation.id`); an `app` hook accepts a delivery only for an installation of its App that
a public organization of the platform has bound (`routes`). Through an `app` hook the events of `INSTALLATION_EVENTS`
speak for their installation's account (`installation_account`), and the App webhook's own `ping`, which names no
installation, is told by the App it names (`ping_app_of`).
"""

from __future__ import annotations

import hashlib
import hmac
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

EVENTS = frozenset(
    {
        "check_run",
        "check_suite",
        "workflow_run",
        "status",
        "pull_request",
        "pull_request_review",
        "pull_request_review_comment",
        "issue_comment",
        "push",
        "issues",
        "ping",
    }
)
"""The events the readers of today route (the owner's checklist, ADR-798 A1.7; `issues` for the count of open issues of
the repository overview, ADR-1137 section 3; `pull_request_review_comment` for the hub's pull reader, ADR-1137
section 3): only these reach the feed `hub.github_delivery` and the pull reader. Every other event is stored all the
same (ADR-1937 section 4.2) and handed to no reader of today."""
EVENT_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
"""An event name GitHub sends (`X-GitHub-Event`; GitHub's 78 documented events of 2026-12-21 are 4 to 31 characters of
lower-case letters, digits and `_`, `agent_doubles.github.webhooks.EVENTS`); also the pattern of a stored action."""
HEADER_PREFIXES = ("x-github-", "x-hub-signature")
HEADER_NAMES = frozenset({"content-type", "user-agent"})
MAX_HEADERS = 32
MAX_HEADER_VALUE = 1024
PREFIX = "sha256="
_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
_SHA_RE = re.compile(r"^([0-9a-f]{40}|[0-9a-f]{64})$")
_WORD_RE = re.compile(r"^[a-z_]{1,32}$")
_OWNER_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,38}$")
_REPO_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,38}/[a-z0-9._-]{1,100}$")
DELIVERY_RE = re.compile(r"^[A-Za-z0-9-]{1,64}$")
MAX_NUMBER = 2**31 - 1
MAX_BIGINT = 2**63 - 1
"""The largest ID of an App installation or an App the hub keeps (`hub.github_app.installation_id`,
`hub.github_hook.app_id`, PostgreSQL `bigint`)."""
INSTALLATION_EVENTS = frozenset({"installation", "installation_repositories", "installation_target"})
"""The App's events about an installation itself, which name no repository and no organization: they are the source of
the mirror's `gh_installation` and `gh_installation_repo` (plan section 4.1 of `github-request-inventory.md`), and they
speak for the installation's account (`installation_account`), not for the person who sent them."""


@dataclass(frozen=True)
class Delivery:
    """The routed fields of one delivery (module docstring)."""

    event: str
    action: str | None = None
    repo: str | None = None
    head_sha: str | None = None
    number: int | None = None
    state: str | None = None
    sent_at: datetime | None = None


def digest(secret: bytes, body: bytes) -> str:
    """The `X-Hub-Signature-256` value GitHub sends for `body` signed with `secret`."""
    return PREFIX + hmac.new(secret, body, hashlib.sha256).hexdigest()


def pasted_key(secret: bytes) -> bytes:
    """The HMAC key GitHub signs with for a hook secret: the text the operator pasted into GitHub's form, which is the
    secret's 64 hex characters as the hub answered them once (`POST /v1/platform/github-hooks`), never its raw bytes."""
    return secret.hex().encode("ascii")


def signature_valid(header: str | None, body: bytes, secrets: Iterable[bytes]) -> int | None:
    """The index in `secrets` of the secret that signed `body` (None when none did, or the header is missing or
    malformed). Every secret is compared, constant-time, so the time does not tell which one matched."""
    if header is None or not header.startswith(PREFIX) or _HEX_RE.fullmatch(header[len(PREFIX) :]) is None:
        return None
    found: int | None = None
    for index, secret in enumerate(secrets):
        if hmac.compare_digest(digest(secret, body).encode("ascii"), header.encode("ascii")) and found is None:
            found = index
    return found


def _obj(value: object) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _word(value: object) -> str | None:
    return value if isinstance(value, str) and _WORD_RE.fullmatch(value) else None


def _sha(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    lowered = value.lower()
    return lowered if _SHA_RE.fullmatch(lowered) and lowered.strip("0") else None


def _number(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and 0 < value <= MAX_NUMBER else None


def _time(value: object) -> datetime | None:
    """A time of the payload in UTC, None for one that is none or that UTC cannot name (`OverflowError`: a year before
    1 or after 9999). The time of a push is its commit's, which whoever commits chooses freely, and the relay hands no
    later delivery on while one raises (`agent_hub.webhooks.relay`)."""
    if not isinstance(value, str):
        return None
    try:
        found = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return found.astimezone(UTC) if found.tzinfo is not None else None
    except (ValueError, OverflowError):
        return None


def _first_number(items: object) -> int | None:
    for item in items if isinstance(items, list) else []:
        found = _number(_obj(item).get("number"))
        if found is not None:
            return found
    return None


def owner_of(payload: Mapping[str, Any], event: str | None = None) -> str | None:
    """The GitHub owner the delivery speaks for, in lower case (module docstring). A delivery that names a repository
    speaks for the owner its `full_name` names - the name the delivery is stored and routed by -, and only when
    `repository.owner.login` names the same owner; a repository without a valid `full_name`, or with an owner login
    that differs from it, speaks for nobody (None: refused as malformed). Without a repository:
    `organization.login`, else `sender.login`. With `event` (the route names it only for an `app` hook, ADR-2032 S2) an
    event of `INSTALLATION_EVENTS` speaks for the account of its installation (`installation_account`), never for its
    sender."""
    if event in INSTALLATION_EVENTS:
        return installation_account(payload)
    repository = payload.get("repository")
    if repository is not None:
        name = repo_of(payload)
        login = _obj(_obj(repository).get("owner")).get("login")
        owner = None if name is None else name.split("/", 1)[0]
        return owner if isinstance(login, str) and login.lower() == owner else None
    for found in (_obj(payload.get("organization")).get("login"), _obj(payload.get("sender")).get("login")):
        if isinstance(found, str) and _OWNER_RE.fullmatch(found.lower()):
            return found.lower()
    return None


def installation_of(payload: Mapping[str, Any]) -> int | None:
    """The ID of the App installation a delivery of an App's webhook is for (`installation.id`, which GitHub puts into
    every delivery to an App), None without a valid one: an `app` hook accepts a delivery only for an installation of
    its App that a public organization of the platform has bound (`agent_hub.webhooks.routes`, ADR-1937 section 4.3)."""
    return _bigint(_obj(payload.get("installation")).get("id"))


def installation_account(payload: Mapping[str, Any]) -> str | None:
    """The login of the account an installation event is about, in lower case: `installation.account.login`
    (`installation`, `installation_repositories`), else the top-level `account.login` (`installation_target`); None
    without a valid one."""
    for found in (
        _obj(_obj(payload.get("installation")).get("account")).get("login"),
        _obj(payload.get("account")).get("login"),
    ):
        if isinstance(found, str) and _OWNER_RE.fullmatch(found.lower()):
            return found.lower()
    return None


RIGHT, NAME = "right", "name"
"""What an installation delivery says changed (`installation_tells`): the right an installation has in its repositories,
or which repositories, by their names, it reaches."""
GAINED, LOST = "gained", "lost"
"""Which way it changed: a repository or a right came, or went."""
_INSTALLATION_ACTIONS: Mapping[tuple[str, str | None], tuple[tuple[str, str], ...]] = {
    ("installation", "created"): ((RIGHT, GAINED), (NAME, GAINED)),
    ("installation", "deleted"): ((RIGHT, LOST), (NAME, LOST)),
    ("installation", "suspend"): ((RIGHT, LOST), (NAME, LOST)),
    ("installation", "unsuspend"): ((RIGHT, GAINED), (NAME, GAINED)),
    ("installation", "new_permissions_accepted"): ((RIGHT, GAINED),),
    ("installation_target", "renamed"): ((NAME, GAINED),),
}
"""What a delivery says of every repository of its installation's account."""
_LISTED_ACTIONS: Mapping[str | None, tuple[str, str]] = {
    "added": ("repositories_added", GAINED),
    "removed": ("repositories_removed", LOST),
}
"""The list an action of `installation_repositories` names, and which way its repositories changed."""
RIGHTS_GAINED = tuple(
    sorted(f"{event}.{action}" for (event, action), ways in _INSTALLATION_ACTIONS.items() if (RIGHT, GAINED) in ways)
)
"""The deliveries, as `<event>.<action>`, after which an installation may have a right in its account's repositories it
did not have before."""
NAMES_GAINED = tuple(
    sorted(
        {"installation_repositories.added"}
        | {f"{event}.{action}" for (event, action), ways in _INSTALLATION_ACTIONS.items() if (NAME, GAINED) in ways}
        - set(RIGHTS_GAINED)
    )
)
"""Those after which it may only reach a repository of its account it did not reach before."""
REPOSITORY_ACTIONS = frozenset({"created", "deleted", "renamed", "transferred"})
"""The actions of a `repository` delivery that change which names an installation reaches. GitHub sends no installation
event for a renamed repository, nor for every new one of an installation of all repositories."""


def changes_installation(event: str, action: str | None) -> bool:
    """Whether a delivery says that what an installation reaches or may do changed, so the hub asks GitHub again."""
    return event in INSTALLATION_EVENTS or (event == "repository" and action in REPOSITORY_ACTIONS)


def installation_tells(event: str, payload: Mapping[str, Any]) -> tuple[tuple[str, str, str], ...]:
    """The changes a delivery of `changes_installation` tells of, each as what changed (`RIGHT`, `NAME`), which way
    (`GAINED`, `LOST`) and of whom, in lower case: an account, for all its repositories, or one repository `owner/name`,
    which `installation_repositories` lists and a `repository` delivery is about. A renamed account or repository, and
    one that moved to another account, lost the old name and gained the new one. Nothing for an action the hub does not
    know, of whichever event: a change is rather logged as untold than taken for told (`linked.UNTOLD`)."""
    action = action_of(payload)
    if event == "repository":
        return _repository_tells(action, payload)
    if event == "installation_repositories":
        if action not in _LISTED_ACTIONS:
            return ()
        key, way = _LISTED_ACTIONS[action]
        names = (repo_of({"repository": item}) for item in _items(payload.get(key)))
        return tuple((NAME, way, name) for name in names if name is not None)
    ways = _INSTALLATION_ACTIONS.get((event, action), ())
    account = installation_account(payload)
    told = [] if account is None else [(what, way, account) for what, way in ways]
    before = _obj(_obj(payload.get("changes")).get("login")).get("from")
    if ways and event == "installation_target" and isinstance(before, str) and _OWNER_RE.fullmatch(before.lower()):
        told.insert(0, (NAME, LOST, before.lower()))
    return tuple(told)


def _repository_tells(action: str | None, payload: Mapping[str, Any]) -> tuple[tuple[str, str, str], ...]:
    """`installation_tells` of a `repository` delivery: the payload names the repository as it is now, and in `changes`
    the old name of a renamed one or the old owner of a transferred one."""
    name = repo_of(payload)
    if name is None or action not in REPOSITORY_ACTIONS:
        return ()
    if action == "deleted":
        return ((NAME, LOST, name),)
    changes = _obj(payload.get("changes"))
    owner, _, short = name.partition("/")
    before: object = None
    if action == "renamed":
        before = _obj(_obj(changes.get("repository")).get("name")).get("from")
        before = f"{owner}/{before}" if isinstance(before, str) else None
    elif action == "transferred":
        source = _obj(_obj(changes.get("owner")).get("from"))
        before = _obj(source.get("organization") or source.get("user")).get("login")
        before = f"{before}/{short}" if isinstance(before, str) else None
    was = repo_of({"repository": {"full_name": before}})
    gained = (NAME, GAINED, name)
    return (gained,) if was is None else ((NAME, LOST, was), gained)


def _items(value: object) -> list[Any]:
    return value if isinstance(value, list) else []


def ping_app_of(payload: Mapping[str, Any]) -> int | None:
    """The App a `ping` of an App's own webhook names (`hook.app_id`, ADR-2032 S2), None without a valid one: GitHub
    sends that ping when the App's webhook is set and it names no installation."""
    return _bigint(_obj(payload.get("hook")).get("app_id"))


def _bigint(found: object) -> int | None:
    return found if isinstance(found, int) and not isinstance(found, bool) and 0 < found <= MAX_BIGINT else None


def repo_of(payload: Mapping[str, Any]) -> str | None:
    """`owner/name` of the delivery's repository in lower case, None without one."""
    name = _obj(payload.get("repository")).get("full_name")
    if not isinstance(name, str) or _REPO_RE.fullmatch(name.lower()) is None:
        return None
    return name.lower()


def action_of(payload: Mapping[str, Any]) -> str | None:
    """The payload's `action` when it is a word of `EVENT_RE`, else None (the body keeps whatever GitHub sent)."""
    found = payload.get("action")
    return found if isinstance(found, str) and EVENT_RE.fullmatch(found) else None


def headers_of(items: Iterable[tuple[str, str]]) -> dict[str, str]:
    """GitHub's delivery headers of a request, names in lower case: every `X-GitHub-*` (event, delivery, hook and its
    target), the signatures `X-Hub-Signature*`, `Content-Type` and `User-Agent`; at most `MAX_HEADERS`, each value at
    most `MAX_HEADER_VALUE` characters. A value PostgreSQL cannot keep in `jsonb` (a NUL) or a longer one is left out;
    every other header of the request (the proxy's, the connection's) is no part of GitHub's delivery."""
    found: dict[str, str] = {}
    for name, value in items:
        lowered = name.lower()
        if not (lowered in HEADER_NAMES or lowered.startswith(HEADER_PREFIXES)):
            continue
        if len(value) > MAX_HEADER_VALUE or "\x00" in value:
            continue
        if lowered not in found and len(found) >= MAX_HEADERS:
            continue
        found[lowered] = value
    return found


def _run(event: str, payload: Mapping[str, Any], time_keys: tuple[str, ...]) -> Delivery:
    item = _obj(payload.get(event))
    state = _word(item.get("conclusion")) or _word(item.get("status"))
    sent = next((found for key in time_keys if (found := _time(item.get(key))) is not None), None)
    return Delivery(
        event,
        _word(payload.get("action")),
        repo_of(payload),
        _sha(item.get("head_sha")),
        _first_number(item.get("pull_requests")),
        state,
        sent,
    )


def _status(event: str, payload: Mapping[str, Any]) -> Delivery:
    sha, state, sent = _sha(payload.get("sha")), _word(payload.get("state")), _time(payload.get("updated_at"))
    return Delivery(event, None, repo_of(payload), sha, None, state, sent)


def _pull(event: str, payload: Mapping[str, Any]) -> Delivery:
    pull = _obj(payload.get("pull_request"))
    return Delivery(
        event,
        _word(payload.get("action")),
        repo_of(payload),
        _sha(_obj(pull.get("head")).get("sha")),
        _number(pull.get("number")),
        _word(pull.get("state")),
        _time(pull.get("updated_at")),
    )


def _comment(event: str, payload: Mapping[str, Any]) -> Delivery:
    issue = _obj(payload.get("issue"))
    number = _number(issue.get("number")) if issue.get("pull_request") is not None else None
    sent = _time(_obj(payload.get("comment")).get("updated_at"))
    return Delivery(event, _word(payload.get("action")), repo_of(payload), None, number, None, sent)


def _push(event: str, payload: Mapping[str, Any]) -> Delivery:
    sent = _time(_obj(payload.get("head_commit")).get("timestamp"))
    return Delivery(event, None, repo_of(payload), _sha(payload.get("after")), None, None, sent)


_EXTRACT: dict[str, Callable[[str, Mapping[str, Any]], Delivery]] = {
    "check_run": lambda event, payload: _run(event, payload, ("completed_at", "started_at")),
    "check_suite": lambda event, payload: _run(event, payload, ("updated_at",)),
    "workflow_run": lambda event, payload: _run(event, payload, ("updated_at",)),
    "status": _status,
    "pull_request": _pull,
    "pull_request_review": _pull,
    "pull_request_review_comment": _pull,
    "issue_comment": _comment,
    "push": _push,
}


def extract(event: str, payload: Mapping[str, Any]) -> Delivery:
    """The routed fields of a delivery of `event` (module docstring); any other event keeps its name and action."""
    found = _EXTRACT.get(event)
    if found is not None:
        return found(event, payload)
    return Delivery(event if _WORD_RE.fullmatch(event) else "other", _word(payload.get("action")), repo_of(payload))
