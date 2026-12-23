"""The address of a pull request's page as the first line of the text this device writes (PR-2279; the link at the top
of the pull request text, `docs/platform/pull-request-records.md`).

The hub decides whether a pull request carries the line and what it reads (`agent_hub.operations.pullpage`): this device
names the repository of the operation to the hub and applies the hub's answer, nothing more. It chooses no host, keeps
no list of repositories and judges no switch.

- `facts_of(op_type, params)`: `pull_page` of the registration, `{repo}` as the session named it, for a
  `github.create_pull_request` and for a `github.update_pull_request` that changes `body`; None for everything else.
  Only towards a hub that takes it and publishes its switch on (`hub_takes`: `limits.api` `HUB_API` and
  `limits.pull_page_link` true): an older hub refuses an unknown field, and with the switch off the registration stays
  the one it was before the feature.
- `parse(value)`: the hub's answer `{prefix}` (the address without the number), None when absent; `ValueError` for any
  other form (`PREFIX_RE`). The pipeline keeps the prefix with the operation's checks (`DATA`).
- `address(prefix, number)`: the line, the prefix and the pull request's number.
- `put_first(body, line)`: the text with the line first - every leading line that is exactly that line or blank is
  taken off, then the line, exactly one blank line and the rest, which starts with neither; a text that is empty or
  only such lines becomes the line alone. Applied to the same line again it changes nothing.
- `first(body, line)`: whether the text's first line is exactly the line.

Without the hub's answer (the switch off, a repository the hub does not coordinate, a hub older than `HUB_API`) the
executors write the text exactly as before.

`publish(desired)` / `published()`: the hub's switch `pull_page_link` as its device state publishes it
(`limits.pull_page_link`, taken at every fetch of the state, `reconcile.state.fetch_state`); the text rules
(`text_rules`, through `pull_text.judged` and `text_gate`) skip a first line that is a page address only while it is
true. Unknown - no state fetched yet, an older hub - is off: the rule as before.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

CREATE = "github.create_pull_request"
UPDATE = "github.update_pull_request"
TYPES = frozenset({CREATE, UPDATE})
DATA = "pull_page"
"""The key of the fact in the registration, of the hub's answer and of the prefix in the operation's `checked`."""
HUB_API = 11
"""`limits.api` of a hub that takes `pull_page` in a registration."""
REPO_RE = re.compile(r"^[A-Za-z0-9._-]{1,100}/[A-Za-z0-9._-]{1,100}$")
PREFIX_RE = re.compile(
    r"^https?://[a-z0-9.-]{1,253}(?::[0-9]{1,5})?/github/[A-Za-z0-9._-]{1,100}/[A-Za-z0-9._-]{1,100}/pull/$"
)
"""The form of the hub's answer (`api/device-operations.response.json` `pull_page.prefix`)."""
PREFIX_MAX = 600


PUBLISHED = [False]
"""Whether the hub's switch `pull_page_link` is on, as its last device state published it (`limits.pull_page_link`,
`publish`); False until a device state named it true - a device that does not know the state behaves as before."""


def publish(desired: Mapping[str, Any] | None) -> None:
    """Take the hub's published switch from its device state (`limits.pull_page_link`): true only when the hub names
    it true; an older hub names none, and its absence is off."""
    found = None if desired is None else desired.get("limits")
    PUBLISHED[0] = isinstance(found, Mapping) and found.get("pull_page_link") is True


def published() -> bool:
    """The hub's switch `pull_page_link` as it was last published (`publish`): the text rules skip a first line that is
    a page address only then (`text_rules.unlinked`); this device decides nothing of it."""
    return PUBLISHED[0]


def hub_takes(desired: Mapping[str, Any] | None) -> bool:
    """The registration names `pull_page`: the hub takes it (`limits.api` `HUB_API` or more) and publishes its switch
    `pull_page_link` on (`limits.pull_page_link` exactly true, as `publish` reads it). With the switch off, absent or of
    any other value, the registration is the one it was before the feature: no repository name is sent."""
    found = None if desired is None else desired.get("limits")
    if not isinstance(found, Mapping) or found.get("pull_page_link") is not True:
        return False
    value = found.get("api")
    return isinstance(value, int) and not isinstance(value, bool) and value >= HUB_API


def facts_of(op_type: str, params: Mapping[str, Any]) -> dict[str, str] | None:
    """`pull_page` of the registration (module docstring), None for every other operation."""
    if op_type not in TYPES or (op_type == UPDATE and "body" not in params):
        return None
    repo = params.get("repo")
    return {"repo": repo} if isinstance(repo, str) and REPO_RE.fullmatch(repo) else None


def parse(value: object) -> str | None:
    """The prefix of the hub's answer `{prefix}`, None when absent; `ValueError` for any other form."""
    if value is None:
        return None
    found = value.get("prefix") if isinstance(value, Mapping) and set(value) == {"prefix"} else None
    if not isinstance(found, str) or len(found) > PREFIX_MAX or not PREFIX_RE.fullmatch(found):
        raise ValueError("decision")
    return found


def kept(checked: Mapping[str, Any] | None) -> str | None:
    """The prefix the pipeline kept with the operation's checks (`DATA`), None without one."""
    found = (checked or {}).get(DATA)
    return found if isinstance(found, str) and PREFIX_RE.fullmatch(found) else None


def address(prefix: str, number: int) -> str:
    """The address of the page of pull request `number` (module docstring)."""
    return f"{prefix}{int(number)}"


def _lines(body: str) -> list[str]:
    return body.split("\n")


def _same(line: str, wanted: str) -> bool:
    """A line of the text is the address: equal up to a trailing carriage return and spaces, as GitHub keeps a text
    edited on its page."""
    return line.rstrip(" \t\r") == wanted


def first(body: str | None, line: str) -> bool:
    """Whether the first line of `body` is exactly `line` (module docstring)."""
    return body is not None and _same(_lines(body)[0], line)


def put_first(body: str | None, line: str) -> str:
    """`body` with `line` first (module docstring)."""
    lines = _lines(body or "")
    at = 0
    while at < len(lines) and (_same(lines[at], line) or not lines[at].strip()):
        at += 1  # every leading copy of the line and every leading blank line: the result is the same each time
    rest = "\n".join(lines[at:])
    return line if not rest.strip() else f"{line}\n\n{rest}"
