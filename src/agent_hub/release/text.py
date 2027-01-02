"""The release text `dfx-agent-release-v1` of ADR-1821 section 3, parsed strictly, as the target's gate parses it.

ASCII lines in exactly this order, one space between name and value, LF line ends and a final LF:

    dfx-agent-release-v1
    repository DFXswiss/agent
    environment prd
    target agent-core/agent-hub
    pull <positive decimal without leading zeros>
    branch main
    base <40 lower-case hex: the commit of main, the merge's first parent>
    head-branch staging
    head <40 lower-case hex: the commit of staging, the merge's second parent>
    tree <40 lower-case hex: the tree of GitHub's computed merge of exactly these two>
    artifact source
    issued <YYYY-MM-DDTHH:MM:SSZ>
    not-after <YYYY-MM-DDTHH:MM:SSZ, after issued and at most 24 hours after it>
    nonce <32 lower-case hex>

The fixed values are this one release's and nothing else's; `base` and `head` differ; the text holds at most
`MAX_BYTES` bytes (the gate's `MAX_REQUEST_BYTES`). Anything else is `request_invalid`. The request ID is the lower-case
hex SHA-256 of the text's bytes (`request_id`), as the gate and the sealed mailbox of ADR-849 compute it.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from agent_hub import repo_names
from agent_hub.errors import HubError

FIRST_LINE = "dfx-agent-release-v1"
REPOSITORY = "DFXswiss/agent"
REPO = "dfxswiss/agent"
"""The repository as the release text names it, in lower case; the hub's tables name it `repo_now`."""
ENVIRONMENT = "prd"
TARGET = "agent-core/agent-hub"
BRANCH = "main"
HEAD_BRANCH = "staging"
ARTIFACT = "source"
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
FIXED = {
    "repository": REPOSITORY,
    "environment": ENVIRONMENT,
    "target": TARGET,
    "branch": BRANCH,
    "head-branch": HEAD_BRANCH,
    "artifact": ARTIFACT,
}
MAX_BYTES = 1024
MAX_VALIDITY = timedelta(hours=24)
SHA = re.compile(r"[0-9a-f]{40}")
PULL = re.compile(r"[1-9][0-9]{0,9}")
TIME = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
NONCE = re.compile(r"[0-9a-f]{32}")
PULL_MAX = 2_147_483_647


@dataclass(frozen=True)
class Release:
    """One parsed release text: every field exactly as signed, and its request ID."""

    text: str
    request_id: str
    pull: int
    base: str
    head: str
    tree: str
    issued: datetime
    not_after: datetime
    nonce: str


def repo_now() -> str:
    """The name the repository has now, as the hub's tables name it (lower case; `agent_hub.repo_names`)."""
    return repo_names.listed(REPO, (REPO,))


def governs(repo: str, base: str) -> bool:
    """A merge of `repo` into `base` is this release (ADR-1821 section 1): only its release approval orders it. The
    approval follows the repository's identity: it is asked under every name of the repository (`agent_hub.repo_names`),
    and for no other repository that took a former one."""
    return repo_names.named((REPO,), repo) and base.lower() == BRANCH


def opens(repo: str, base: str, head: str) -> bool:
    """The pull request is this release: exactly the two branches its text can name (`FIXED`), so an approval can exist.
    Every other one into `main`, in any case of letters, stays governed (`governs`) and has nowhere to be approved."""
    return governs(repo, base) and (base, head) == (BRANCH, HEAD_BRANCH)


ORIGIN = "release"
"""The origin of the one merge request the release approval inserts (`merging.requests.insert_release`)."""


def refuse_unapproved(repo: str, base: str, origin: str) -> None:
    """The guard of the one insert of every merge request (`merging.requests._insert`, ADR-1821 section 5): a request
    into `main` of `dfxswiss/agent` of any origin but `release` - the ordinary route, an automatic path, a merge order,
    a merge on demand - is refused `403 forbidden` with the reason `release_approval_required`, and the origin
    `release` names no other target. The executor's check right before its write is the second line
    (`release.gate.check_merge`)."""
    if governs(repo, base) and origin != ORIGIN:
        raise HubError("forbidden", detail={"reason": "release_approval_required"})
    if origin == ORIGIN and not governs(repo, base):
        raise HubError("request_invalid", detail={"pointers": ["/base"]})


def request_id(text: str) -> str:
    """The lower-case hex SHA-256 of the text's bytes."""
    return hashlib.sha256(text.encode("ascii")).hexdigest()


def _invalid() -> HubError:
    return HubError("request_invalid", detail={"pointers": ["/text"]})


def _time(value: str) -> datetime:
    if not TIME.fullmatch(value):
        raise _invalid()
    try:
        moment = datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        moment = None
    if moment is None:
        raise _invalid()
    return moment.replace(tzinfo=UTC)


def _lines(text: str) -> list[str]:
    if not isinstance(text, str) or len(text) > MAX_BYTES or not text.endswith("\n"):
        raise _invalid()
    if any(c != "\n" and not " " <= c <= "~" for c in text):
        raise _invalid()
    return text[:-1].split("\n")


def parse(text: str) -> Release:
    """The release of exactly `text` (module docstring); `request_invalid` (pointer `/text`) for anything else."""
    lines = _lines(text)
    if len(lines) != len(ORDER) + 1 or lines[0] != FIRST_LINE:
        raise _invalid()
    values: dict[str, str] = {}
    for line, name in zip(lines[1:], ORDER, strict=True):
        if not line.startswith(name + " "):
            raise _invalid()
        values[name] = line[len(name) + 1 :]
    if any(values[name] != value for name, value in FIXED.items()):
        raise _invalid()
    if not PULL.fullmatch(values["pull"]) or int(values["pull"]) > PULL_MAX:
        raise _invalid()
    if not all(SHA.fullmatch(values[name]) for name in ("base", "head", "tree")) or values["base"] == values["head"]:
        raise _invalid()
    issued, not_after = _time(values["issued"]), _time(values["not-after"])
    if not_after <= issued or not_after - issued > MAX_VALIDITY:
        raise _invalid()
    if not NONCE.fullmatch(values["nonce"]):
        raise _invalid()
    return Release(
        text=text,
        request_id=request_id(text),
        pull=int(values["pull"]),
        base=values["base"],
        head=values["head"],
        tree=values["tree"],
        issued=issued,
        not_after=not_after,
        nonce=values["nonce"],
    )


def render(*, pull: int, base: str, head: str, tree: str, issued: datetime, not_after: datetime, nonce: str) -> str:
    """The text of these values (the device writes it; for the tests and the shared vectors)."""
    values = {
        **FIXED,
        "pull": str(pull),
        "base": base,
        "head": head,
        "tree": tree,
        "issued": issued.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "not-after": not_after.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "nonce": nonce,
    }
    return FIRST_LINE + "\n" + "".join(f"{name} {values[name]}\n" for name in ORDER)
