"""The release text `dfx-agent-release-v1` of ADR-1821 section 3 as the device reads it before it gives the approving
person's GitHub approval: the same strict form as the hub's (`agent_hub.release.text`, which the runner cannot import; a
test holds the two to the same texts), and nothing of it taken from anywhere else."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

FIRST_LINE = "dfx-agent-release-v1"
REPO = "DFXswiss/agent"
BASE, HEAD_BRANCH = "main", "staging"
FIXED = {
    "repository": REPO,
    "environment": "prd",
    "target": "agent-core/agent-hub",
    "branch": BASE,
    "head-branch": HEAD_BRANCH,
    "artifact": "source",
}
SHA = re.compile(r"[0-9a-f]{40}")
FORMS = {
    "pull": re.compile(r"[1-9][0-9]{0,9}"),
    "base": SHA,
    "head": SHA,
    "tree": SHA,
    "issued": re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z"),
    "not-after": re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z"),
    "nonce": re.compile(r"[0-9a-f]{32}"),
}
ORDER = (
    "repository",
    "environment",
    "target",
    "pull",
    "branch",
    "base",
    "head-branch",
    "head",
    "tree",
    "artifact",
    "issued",
    "not-after",
    "nonce",
)
MAX_BYTES = 1024
MAX_VALIDITY = timedelta(hours=24)
PULL_MAX = 2_147_483_647


@dataclass(frozen=True)
class Release:
    """What the device acts on: the pull request, `main` and the head it merges, the end of the approval's validity, and
    the ID of the release request, the lower-case hex SHA-256 of the text (`agent_hub.release.text.request_id`)."""

    request_id: str
    pull: int
    base: str
    head: str
    not_after: datetime


def _time(value: str) -> datetime | None:
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    except ValueError:
        return None


def _values(text: str) -> dict[str, str] | None:
    """The fields of the text in their one order and form; None for anything else."""
    if len(text) > MAX_BYTES or not text.endswith("\n") or any(c != "\n" and not " " <= c <= "~" for c in text):
        return None
    lines = text[:-1].split("\n")
    if len(lines) != len(ORDER) + 1 or lines[0] != FIRST_LINE:
        return None
    values: dict[str, str] = {}
    for line, name in zip(lines[1:], ORDER, strict=True):
        found, _, value = line.partition(" ")
        fits = value == FIXED[name] if name in FIXED else FORMS[name].fullmatch(value) is not None
        if found != name or not fits:
            return None
        values[name] = value
    return values


def parse(text: str) -> Release | None:
    """The release of exactly `text`, None for any other text (module docstring)."""
    values = _values(text)
    if values is None or int(values["pull"]) > PULL_MAX or values["base"] == values["head"]:
        return None
    issued, not_after = _time(values["issued"]), _time(values["not-after"])
    if issued is None or not_after is None or not timedelta(0) < not_after - issued <= MAX_VALIDITY:
        return None
    return Release(
        request_id=hashlib.sha256(text.encode("ascii")).hexdigest(),
        pull=int(values["pull"]),
        base=values["base"],
        head=values["head"],
        not_after=not_after,
    )
