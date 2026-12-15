"""The keys of tasks in the agent tool (ADR-906 section 2; work package WM-03).

The key of a task is `<prefix>-<number>`: the number is the hub's (`key {topic_id, number}` of the task row, while the
hub serves work management), the prefix is sealed in the newest `topic.key` event of the topic's organization, with
the former prefixes of the topic, which keep old keys in old texts resolving. The hub never sees a prefix.

- **The key beside the handle** (`key_text`, `prefixes_for`): every object the tool answers for a task carries `key`
  beside its handle `#<number>` - the key text, or null for a task without a key (no topic, a topic without keys, a
  prefix the reader cannot open, a hub from before the keys). The prefixes are read once per answer and only when a
  row carries a key, so a hub without keys costs no request.
- **A key wherever a command names a task** (`accept`, called by `agent_platform.commands.with_account` before every
  command): an option that names a task (`TASK_OPTIONS`) takes a key as well as an ID. A key is resolved to its task
  through the prefixes of the caller's organizations (the `--org` of the command, else every organization of the
  account) and `GET /v1/orgs/{org}/topics/{topic}/keys/{number}`, which answers the task for a reader of it, also by a
  key it had before it left the topic. A value that is no key reaches the command as it is, so a command behaves as
  before for an ID; a key on a hub with work management off ends with its refusal (`agent_platform.work`), a key that
  names nothing with `not_found`.
- **The form of a prefix** (`PREFIX_RE`) is checked here, by the client that seals it (the hub cannot), with the key
  of the query grammar (ADR-906 section 6).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any, cast

from agent_platform import work
from agent_platform.account import Account
from agent_platform.errors import PlatformError
from agent_platform.eventio import open_item
from agent_platform.hub import segment
from agent_platform.queryplan import UUID_RE
from agent_platform.reader import scope_events
from agent_runner.crypto.log.state import ORG

KIND = "topic.key"
PREFIX_RE = re.compile(r"[A-Z][A-Z0-9]{0,9}")
KEY_RE = re.compile(r"([A-Z][A-Z0-9]{0,9})-([0-9]{1,16})")
"""A key as the grammar of the query language writes it (ADR-906 section 6: `upper {upper | digit} "-" digit
{digit}`): leading zeros are taken (`SEC-012` names the number 12, as an adopted number list writes them); the number
is 1 to `NUMBER_MAX` (`is_key`). The pattern bounds the length of both parts, so no text of any length is converted
beyond 16 digits: a longer text is simply no key."""
FORMER_MAX = 10
TASK_OPTIONS = ("task", "parent")
"""The options that name a task wherever a command has them (`--task`, `--parent`): each takes a key as well as an
ID, also as a repeated option (a list of values)."""
COMMAND_TASK_OPTIONS: Mapping[tuple[str, str], tuple[str, ...]] = {
    ("task", "link"): ("to",),
    ("task", "rank"): ("before", "after"),
}
"""Options that name a task in one command only (`task link --to`, `task rank --before` and `--after`); `--to` of
`task move` names a status. A test walks every option of the tool and fails for one that names a task and is in neither
table."""
NUMBER_MAX = 999_999_999
"""The highest number of a key: the hub's `agent_hub.workitems.store.KEY_NUMBER_MAX` (a test compares them)."""


def is_key(text: object) -> bool:
    match = KEY_RE.fullmatch(text) if isinstance(text, str) else None
    return match is not None and 1 <= int(match.group(2)) <= NUMBER_MAX


def fits(body: object) -> bool:
    """Whether an opened `topic.key` body fits its contract (`body_topic_key`): a member wrote it and the hub cannot
    check a sealed body, so one that does not fit is no prefix."""
    if not isinstance(body, dict) or set(body) != {"key", "former_keys"}:
        return False
    key, former = body["key"], body["former_keys"]
    if not isinstance(key, str) or PREFIX_RE.fullmatch(key) is None or not isinstance(former, list):
        return False
    texts = [item for item in former if isinstance(item, str) and PREFIX_RE.fullmatch(item)]
    return len(texts) == len(former) <= FORMER_MAX and len(set(texts)) == len(texts) and key not in texts


def topic_keys(account: Account, org: str) -> dict[str, dict[str, Any] | None]:
    """Topic ID -> newest `topic.key` body of the organization (`None`: sealed under a key the reader does not hold,
    so the prefix is locked, never an older one); a body that does not fit is passed over."""
    ring = account.keys(org)
    found: dict[str, dict[str, Any] | None] = {}
    for item in scope_events(account, org, {"kinds": KIND}):
        opened = open_item(account, org, (ORG, org), item, ring=ring)
        if opened is None:
            continue
        if opened.get("locked") is True:
            found[str(opened["ref"])] = None
        elif fits(opened.get("body")):
            found[str(opened["ref"])] = dict(opened["body"])
    return found


def prefixes(account: Account, org: str) -> dict[str, str]:
    """Topic ID -> its current prefix, for the topics whose prefix the reader opens."""
    return {topic: str(body["key"]) for topic, body in topic_keys(account, org).items() if body is not None}


def owners(bodies: Mapping[str, dict[str, Any] | None]) -> dict[str, list[str]]:
    """Prefix -> the topics that hold it as their prefix or a former one (more than one: the key is not unique)."""
    found: dict[str, list[str]] = {}
    for topic, body in bodies.items():
        if body is None:
            continue
        for prefix in (body["key"], *body["former_keys"]):
            found.setdefault(str(prefix), []).append(topic)
    return found


def key_text(names: Mapping[str, str], row: Mapping[str, Any]) -> str | None:
    """The key of a task row as people read it: `<prefix>-<number>`, None without a key or a readable prefix."""
    key = row.get("key")
    if not isinstance(key, dict):
        return None
    topic, number = key.get("topic_id"), key.get("number")
    prefix = names.get(topic) if isinstance(topic, str) else None
    if prefix is None or type(number) is not int:
        return None
    return f"{prefix}-{number}"


class Keys:
    """The key beside the handle of every task object one answer holds: the prefixes of an organization are read
    once, and only when a row of that organization carries a key."""

    def __init__(self, account: Account) -> None:
        self.account = account
        self._prefixes: dict[str, dict[str, str]] = {}

    def of(self, org: object, row: Mapping[str, Any]) -> dict[str, Any]:
        """`{key}` of a task row (the key text, or null), nothing when the row carries no `key` - a hub without work
        management answers the object as before (ADR-906 section 12, invariant 11)."""
        if "key" not in row:
            return {}
        if not isinstance(row.get("key"), dict) or not isinstance(org, str):
            return {"key": None}
        if org not in self._prefixes:
            self._prefixes[org] = prefixes(self.account, org)
        return {"key": key_text(self._prefixes[org], row)}


def resolve(account: Account, text: str, org: str | None = None) -> str:
    """The task a key names (module docstring): the topic that holds its prefix now wins over one that held it
    before; two topics that hold it alike (two current ones, or no current and two former ones, in the caller's
    organizations) are `invalid_argument` with reason `key_ambiguous` and the candidate topics (`topics`), never a
    guess; `not_found` when no organization of the caller has the prefix or the hub knows no task of the caller for
    it."""
    if not is_key(text):
        raise PlatformError("invalid_argument", reason="key_invalid")
    work.require(account)
    match = cast(re.Match[str], KEY_RE.fullmatch(text))  # `is_key` matched it
    prefix, number = match.group(1), int(match.group(2))
    orgs = [org] if org is not None else [str(item["org_id"]) for item in account.me().get("orgs", [])]
    current: list[tuple[str, str]] = []
    former: list[tuple[str, str]] = []
    for candidate in orgs:
        for topic, body in topic_keys(account, candidate).items():
            if body is not None and body["key"] == prefix:
                current.append((candidate, topic))
            elif body is not None and prefix in body["former_keys"]:
                former.append((candidate, topic))
    holders = current or former
    if len(holders) > 1:
        raise PlatformError("invalid_argument", reason="key_ambiguous", topics=sorted(topic for _org, topic in holders))
    for candidate, topic in holders:
        path = f"/v1/orgs/{segment(candidate)}/topics/{segment(topic)}/keys/{number}"
        try:
            answer = account.call("GET", path)
        except PlatformError as error:
            if error.fields.get("hub_error") == "not_found":
                break
            raise
        found = answer.get("task_id") if isinstance(answer, dict) else None
        if isinstance(found, str) and UUID_RE.fullmatch(found):
            return found
    raise PlatformError("not_found", reason="key_unknown")


def task_options(args: Any) -> tuple[str, ...]:
    """The options of the parsed command that name a task: `TASK_OPTIONS` and those of `COMMAND_TASK_OPTIONS` for the
    command (its group and name, as the parser keeps them in `command` and `<group>_command`)."""
    group = getattr(args, "command", None)
    name = getattr(args, f"{group}_command", None) if isinstance(group, str) else None
    return (*TASK_OPTIONS, *COMMAND_TASK_OPTIONS.get((str(group), str(name)), ()))


def accept(account: Account, args: Any) -> None:
    """Every option that names a task (`task_options`) whose value is a key - or holds keys, for a repeated option -
    holds the task's ID afterwards."""
    org = getattr(args, "org", None)
    for option in task_options(args):
        value = getattr(args, option, None)
        if isinstance(value, list):
            setattr(args, option, [resolve(account, item, org) if is_key(item) else item for item in value])
        elif is_key(value):
            setattr(args, option, resolve(account, str(value), org))
