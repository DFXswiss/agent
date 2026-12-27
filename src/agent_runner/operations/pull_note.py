"""The clear facts of a note about a pull request and of a plain comment on one, and the hub's answer (ADR-2925,
03-api.md section 9; the hub's side is `agent_hub.records.notes`).

A session writes what it found about a pull request - its own task's or another one's - to the hub with `pull.note` and
reads the notes of one with `pull.note_list`. This device decides nothing (rule E-76):

- `fields(op_type, params)`: `pull_note` of the registration of both types, the checked parameters in clear without the
  text, which stays sealed in the operation's `operation.params` event;
- the hub's answer (`ANSWER` of the registration's answer) is kept with the checks by the pipeline; `pull.note` returns
  it as it came, `pull.note_list` with the text of each note, which this device fetches and opens itself
  (`agent_runner.queries.notes`);
- `comment_field(op_type, params)`: `plain_comment` (repository and number) of a `github.comment` that is a note and
  nothing else (`plain`), towards a hub of `limits.api` `HUB_API` or more (`hub_takes`). The hub refuses such a comment
  on a pull request of a listed and coordinated core repository (`review_record: {refused: note_instead}`), whose
  sentence `agent_runner.operations.review_record.message` names `pull.note`; a comment on an issue, or in a repository
  the hub does not coordinate, is posted as before.

A comment another part of the platform or a check reads is not `plain`: an A38 review comment, a local CI report, a
visual review comment, a release record (the parameter `release_record` or the token the release gate reads, `RELEASE`)
and a command of the CI controller (`/agent-ci`). Neither is the closing comment the hub's coordinator writes and orders
a session to post unchanged (`CLOSING`), which it does only while the hub does not keep the closing as a record.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from agent_cli import a38_visual
from agent_runner.github import review_once
from agent_runner.operations import local_ci_record, release_record

WRITE = "pull.note"
LIST = "pull.note_list"
COMMENT_TYPE = "github.comment"
DATA = "pull_note"
"""The key of the facts of both types in the registration."""
ANSWER = "note"
"""The key of the hub's answer in the registration's answer and in the operation's `checked`."""
COMMENT_DATA = "plain_comment"
"""The key of a plain comment's pull request in the registration."""
HUB_API = 15
"""`limits.api` of a hub that takes `plain_comment`."""
COMMAND = re.compile(r"^/agent-ci run [0-9a-f]{40}\b", re.MULTILINE)
"""The start of a command of the CI controller (`agent_runner.ci.github.COMMAND`, a test holds both together)."""
RELEASE = "a38-release-record"
"""The token of a release record in any case, as `.github/workflows/platform-release-gate.yml` finds it."""
CLOSING = "- Written by the coordinator of agent.dfx.swiss from the hub's records."
"""The line every closing comment of the coordinator carries (`agent_hub.coordinator.texts.closing_comment`, a test
holds both together)."""
CLEAR = {
    WRITE: ("repo", "number", "class", "head_sha"),
    LIST: ("repo", "number", "before"),
}
"""The parameters each type names in clear; the `text` of a note is none of them."""
TYPES = frozenset(CLEAR)


def fields(op_type: str, params: Mapping[str, Any]) -> dict[str, Any]:
    """`pull_note` of a checked `pull.note` or `pull.note_list`; empty for every other type."""
    names = CLEAR.get(op_type)
    return {} if names is None else {DATA: {name: params[name] for name in names if name in params}}


def hub_takes(desired: Mapping[str, Any] | None) -> bool:
    """The hub takes `plain_comment` in a registration (`limits.api` `HUB_API` or more)."""
    found = None if desired is None else desired.get("limits")
    value = found.get("api") if isinstance(found, Mapping) else None
    return isinstance(value, int) and not isinstance(value, bool) and value >= HUB_API


def plain(params: Mapping[str, Any]) -> bool:
    """The comment is a note of a session and nothing the platform or a check reads (module docstring)."""
    body = params.get("body")
    if not isinstance(body, str) or params.get("a38_review") is True or release_record.DATA in params:
        return False
    if CLOSING in body.splitlines():
        return False
    folded = body.casefold()
    if review_once.MARKER.casefold() in folded or RELEASE in folded or local_ci_record.MARKER in body:
        return False
    return a38_visual.parse_record(body) is None and COMMAND.search(body) is None


def comment_field(op_type: str, params: Mapping[str, Any]) -> dict[str, Any]:
    """`plain_comment` of a checked `github.comment` that is `plain`; empty otherwise and for every other type."""
    if op_type != COMMENT_TYPE or not plain(params):
        return {}
    return {COMMENT_DATA: {"repo": str(params["repo"]), "number": int(params["number"])}}
