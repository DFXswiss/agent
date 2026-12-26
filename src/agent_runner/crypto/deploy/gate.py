"""Copied from src/agent_hub/deploy/gate.py.

The request texts of the receiving device's gate (ADR-849 section 3.3), an exact port of its parser.

The gate (`infrastructure/deploy-gate/deploy_gate.py` of the server repository named in ADR-849) parses
`dfx-deploy-approval-v1` with `parse_request`, `check_fields`, `check_artifacts` and `check_time`, and, on the one
target whose device switched it on, `dfx-agent-release-v1` with `parse_release` (ADR-1821). This module repeats those
functions rule for rule and message for message, so the approval page and the agent tool refuse every text the gate
would refuse before a person signs it; `tests/platform/hub/deploy/test_gate.py` runs the cases of the gate's own tests
against it.

Every refusal raises `Rejected` with the gate's message. Times are naive UTC datetimes here (the gate uses aware ones;
the comparisons are the same).
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import datetime, timedelta

VERSION_LINE = "dfx-deploy-approval-v1"
RELEASE_LINE = "dfx-agent-release-v1"
ENVIRONMENTS = {"dev": "develop", "stg": "staging", "prd": "main"}
MAX_VALIDITY = timedelta(hours=24)
MAX_SKEW = timedelta(minutes=5)
MAX_REQUEST_BYTES = 1024

SHA_RE = re.compile(r"^[0-9a-f]{40}$")
REPO_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}$")
TARGET_RE = re.compile(r"^[a-z0-9][a-z0-9.-]{0,62}(/[a-z0-9@][a-z0-9.@-]{0,62}){1,3}$")
TIME_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
NONCE_RE = re.compile(r"^[0-9a-f]{32}$")
IMAGE_RE = re.compile(r"^image [a-z0-9]+([._-][a-z0-9]+)*/[a-z0-9]+([._-][a-z0-9]+)*@sha256:[0-9a-f]{64}$")
NPM_RE = re.compile(r"^npm (@[a-z0-9._-]+/)?[a-z0-9._-]+@[0-9]+\.[0-9]+\.[0-9]+(-[0-9A-Za-z.-]+)?$")
PULL_RE = re.compile(r"^[1-9][0-9]{0,9}$")

ORDER = ("repository", "environment", "branch", "target", "commit", "base", "rollback")
TAIL = ("issued", "not-after", "nonce")
RELEASE_ORDER = (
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
RELEASE_FIXED = {
    "repository": "DFXswiss/agent",
    "environment": "prd",
    "target": "agent-core/agent-hub",
    "branch": "main",
    "head-branch": "staging",
    "artifact": "source",
}


class Rejected(Exception):
    """The gate refuses the text; the message is the gate's."""


@dataclass(frozen=True)
class Request:
    """A parsed request text, every field exactly as in the signed text.

    For `dfx-agent-release-v1` (`release`), `commit` is empty (the gate finds the merge commit on `main` itself) and
    `head`, `pull` and `tree` are set; for `dfx-deploy-approval-v1` they are empty.
    """

    text: str
    request_id: str
    release: bool
    repository: str
    environment: str
    branch: str
    target: str
    commit: str
    base: str
    rollback: bool
    artifacts: tuple[str, ...]
    issued: datetime
    not_after: datetime
    nonce: str
    head: str = ""
    pull: int = 0
    tree: str = ""

    @property
    def namespace(self) -> str:
        return "dfx-deploy-" + self.environment


def parse_time(value: str) -> datetime:
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")


def format_second(moment: datetime) -> str:
    """A time in the gate's form `YYYY-MM-DDTHH:MM:SSZ` (the inverse of `parse_time`)."""
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def text_lines(text: str) -> list[str]:
    """Size, printable ASCII with LF and a final LF; the lines without the last LF."""
    if len(text.encode("utf-8")) > MAX_REQUEST_BYTES:
        raise Rejected(f"request larger than {MAX_REQUEST_BYTES} bytes")
    if any(c != "\n" and not " " <= c <= "~" for c in text):
        raise Rejected("request is not printable ASCII with LF line ends")
    if not text.endswith("\n"):
        raise Rejected("request does not end with a line feed")
    return text[:-1].split("\n")


def expect_line(lines: list[str], pos: int, key: str) -> str:
    if pos >= len(lines) or not lines[pos].startswith(key + " "):
        raise Rejected(f"line {pos + 1} is not '{key} ...'")
    return lines[pos][len(key) + 1 :]


def _times(fields: dict[str, str]) -> None:
    for key in ("issued", "not-after"):
        if not TIME_RE.match(fields[key]):
            raise Rejected(f"bad {key}")
        try:
            parse_time(fields[key])
        except ValueError:
            raise Rejected(f"bad {key}") from None


def check_artifacts(artifacts: list[str]) -> None:
    if artifacts == ["source"]:
        return
    if len(artifacts) == 1 and IMAGE_RE.match(artifacts[0]):
        return
    names = [a[len("npm ") :].rsplit("@", 1)[0] for a in artifacts]
    if artifacts and all(NPM_RE.match(a) for a in artifacts) and len(set(names)) == len(names):
        return
    raise Rejected("bad artifact lines")


def check_fields(fields: dict[str, str], artifacts: list[str]) -> None:
    if not REPO_RE.match(fields["repository"]):
        raise Rejected("bad repository")
    if ENVIRONMENTS.get(fields["environment"]) != fields["branch"]:
        raise Rejected("environment and branch do not match")
    if not TARGET_RE.match(fields["target"]):
        raise Rejected("bad target")
    if not SHA_RE.match(fields["commit"]):
        raise Rejected("commit is not 40 lower-case hex")
    if fields["base"] != "none" and not SHA_RE.match(fields["base"]):
        raise Rejected("base is neither none nor 40 lower-case hex")
    if fields["rollback"] not in ("no", "yes"):
        raise Rejected("rollback is neither no nor yes")
    check_artifacts(artifacts)
    _times(fields)
    if not NONCE_RE.match(fields["nonce"]):
        raise Rejected("nonce is not 32 lower-case hex")


def _request_id(text: str) -> str:
    return hashlib.sha256(text.encode("ascii")).hexdigest()


def parse_request(text: str) -> Request:
    """`dfx-deploy-approval-v1`, line by line."""
    lines = text_lines(text)
    if lines[0] != VERSION_LINE:
        raise Rejected("first line is not " + VERSION_LINE)
    fields: dict[str, str] = {}
    pos = 1
    for key in ORDER:
        fields[key] = expect_line(lines, pos, key)
        pos += 1
    artifacts: list[str] = []
    while pos < len(lines) and lines[pos].startswith("artifact "):
        artifacts.append(lines[pos][len("artifact ") :])
        pos += 1
    for key in TAIL:
        fields[key] = expect_line(lines, pos, key)
        pos += 1
    if pos != len(lines):
        raise Rejected(f"unexpected line {pos + 1}")
    check_fields(fields, artifacts)
    return Request(
        text=text,
        request_id=_request_id(text),
        release=False,
        repository=fields["repository"],
        environment=fields["environment"],
        branch=fields["branch"],
        target=fields["target"],
        commit=fields["commit"],
        base=fields["base"],
        rollback=fields["rollback"] == "yes",
        artifacts=tuple(artifacts),
        issued=parse_time(fields["issued"]),
        not_after=parse_time(fields["not-after"]),
        nonce=fields["nonce"],
    )


def parse_release(text: str) -> Request:
    """`dfx-agent-release-v1`: exactly these lines in this order, each with a fixed or checked value."""
    lines = text_lines(text)
    if lines[0] != RELEASE_LINE:
        raise Rejected("first line is not " + RELEASE_LINE)
    fields: dict[str, str] = {}
    for pos, key in enumerate(RELEASE_ORDER, start=1):
        fields[key] = expect_line(lines, pos, key)
    if len(lines) != len(RELEASE_ORDER) + 1:
        raise Rejected(f"unexpected line {len(RELEASE_ORDER) + 2}")
    for key, value in RELEASE_FIXED.items():
        if fields[key] != value:
            raise Rejected(f"{key} is not {value}")
    if not PULL_RE.match(fields["pull"]):
        raise Rejected("pull is not a positive decimal without leading zeros")
    for key in ("base", "head", "tree"):
        if not SHA_RE.match(fields[key]):
            raise Rejected(f"{key} is not 40 lower-case hex")
    if fields["base"] == fields["head"]:
        raise Rejected("base and head are the same commit")
    _times(fields)
    if not NONCE_RE.match(fields["nonce"]):
        raise Rejected("nonce is not 32 lower-case hex")
    return Request(
        text=text,
        request_id=_request_id(text),
        release=True,
        repository=fields["repository"],
        environment=fields["environment"],
        branch=fields["branch"],
        target=fields["target"],
        commit="",
        base=fields["base"],
        rollback=False,
        artifacts=(fields["artifact"],),
        issued=parse_time(fields["issued"]),
        not_after=parse_time(fields["not-after"]),
        nonce=fields["nonce"],
        head=fields["head"],
        pull=int(fields["pull"]),
        tree=fields["tree"],
    )


def parse_any(text: str, *, release: bool) -> Request:
    """`dfx-agent-release-v1` only where the target is the release target (`release`), else `dfx-deploy-approval-v1`."""
    if text.startswith(RELEASE_LINE + "\n"):
        if not release:
            raise Rejected("agent release requests are not enabled on this device")
        return parse_release(text)
    return parse_request(text)


def check_time(req: Request, now: datetime) -> None:
    """The gate's time rules (T8) at `now` (naive UTC)."""
    if req.not_after < req.issued:
        raise Rejected("not-after before issued")
    if req.not_after - req.issued > MAX_VALIDITY:
        raise Rejected("validity longer than 24 hours")
    if req.issued - now > MAX_SKEW:
        raise Rejected("issued lies in the future")
    if now > req.not_after:
        raise Rejected("request expired")
