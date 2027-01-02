"""What a general GitHub request (`github.request`, ADR-5867) may name: pure functions, no GitHub and no hub.

GitHub alone decides whether the person's account may do what the request asks. This module decides only two things:

- **The form** (`parsed`): a method, a path with one reading and a JSON object as the body. A path that could be read in
  two ways is refused (`Invalid`), since the judgement below and GitHub would then not read the same request.
- **The acts that have a way of their own** (`redirect`): a merge, Ready, an approval and every write onto a production
  branch (`PRODUCTION`). Each answers with the act to take instead (`Redirect`), never with a refusal of the right.

The judgement reads the path as GitHub's routes do and never the method: GitHub takes `POST` on many routes documented
with `PATCH`. It covers a repository by its name and by its number (`/repositories/{id}`), with or without the API
prefix `/api/v3`, in any case. Where a route takes its branch from the repository's settings when the request names
none, the request has to name it (`branch_unnamed`).

GraphQL has no judgement yet, so a path that names it is refused (`graphql`).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import unquote

from agent_runner.github.label_names import too_deep

SHOWN = {
    "repo": re.compile(r"#[0-9]{1,20}|[a-z0-9_.-]{1,100}/[a-z0-9_.-]{1,100}"),
    "head_sha": re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}"),
    "method": re.compile(r"merge|squash|rebase"),
    "base": re.compile(r"[A-Za-z0-9._/-]{1,255}"),
}
"""What a redirect names of the request, each only in this form (`contracts/requests/github.request.response.json`)."""
NUMBER_MAX = 2_147_483_647
METHODS = frozenset({"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE"})
READS = frozenset({"GET", "HEAD"})
PRODUCTION = frozenset({"main", "master", "staging"})
"""The branches a merge goes into by its own way only (the hub's `records.outside_merge.RELEASE_BASES`; a test keeps
both equal)."""
JUDGED = frozenset(
    {"pulls", "merges", "merge-upstream", "contents", "git", "branches", "code-scanning", "deployments"}
)
"""The first segment below a repository of the routes `redirect` judges by their body: a write there has no query."""
TARGET_RE = re.compile(r"/[!-~]{0,2047}")
"""A path with its query: printable ASCII without spaces, as it stands in a URL."""
ACCEPT_RE = re.compile(r"application/vnd\.github[a-z0-9.+-]{0,80}")
"""The media types of GitHub a request may ask for: the raw file, a diff, a preview."""
FIELDS = frozenset({"method", "path", "body", "accept"})
MERGE, READY, APPROVE = "merge", "ready", "approve"
SECRET_PATH_RE = re.compile(r"(?<=/app-manifests/)[^/]+", re.IGNORECASE)
"""The one route of GitHub whose path holds a secret: the one-time code of a new App."""


class Invalid(Exception):
    """The request is not sent: `reason` says what of its form is wrong."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class Redirect:
    """The act that does what the request asks, and what the request says about it."""

    act: str
    parameters: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def of(cls, act: str, **named: object) -> Redirect:
        """The act with every parameter that has its form (`SHOWN`); another one is left out."""
        kept = {
            name: value
            for name, value in named.items()
            if (isinstance(value, str) and name in SHOWN and SHOWN[name].fullmatch(value) is not None)
            or (name == "number" and type(value) is int and 1 <= value <= NUMBER_MAX)
        }
        return cls(act, kept)


@dataclass(frozen=True)
class Asked:
    """A request in its checked form. `path` has no query; `target` is what goes to GitHub."""

    method: str
    path: str
    query: str
    body: dict[str, Any] | None
    accept: str | None

    @property
    def target(self) -> str:
        return f"{self.path}?{self.query}" if self.query else self.path

    @property
    def writes(self) -> bool:
        return self.method not in READS

    @property
    def shown(self) -> str:
        """The path as the audit keeps it: without the query, and without the one secret a path may hold."""
        return SECRET_PATH_RE.sub("*", self.path)


def _segments(path: str) -> list[str]:
    """The decoded segments of a path with exactly one reading: no empty and no dot segment, no escape that is left
    after one decoding, no control character."""
    decoded = unquote(path, errors="strict")
    parts = decoded.split("/")[1:]
    if unquote(decoded, errors="replace") != decoded or any(part in ("", ".", "..") for part in parts):
        raise Invalid("path")
    if any(ord(char) < 32 or char in "\x7f\\?#" for char in decoded):
        raise Invalid("path")
    return parts


def parsed(body: Mapping[str, Any]) -> Asked:
    """The request of a device request's body; `Invalid` for anything out of form."""
    method, target, sent, accept = body.get("method"), body.get("path"), body.get("body"), body.get("accept")
    if not set(body) <= FIELDS or not isinstance(method, str) or method not in METHODS:
        raise Invalid("method" if set(body) <= FIELDS else "field")
    if not isinstance(target, str) or TARGET_RE.fullmatch(target) is None or "#" in target:
        raise Invalid("path")
    if accept is not None and (not isinstance(accept, str) or ACCEPT_RE.fullmatch(accept) is None):
        raise Invalid("accept")
    if sent is not None and (not isinstance(sent, dict) or method in READS or too_deep(sent) or "_method" in sent):
        raise Invalid("body")
    path, _, query = target.partition("?")
    try:
        parts = _segments(path)
    except UnicodeDecodeError:
        raise Invalid("path") from None
    if any(_literal(part) == "graphql" for part in parts[:3]):
        raise Invalid("graphql")
    return Asked(method, path, query, sent, accept)


def _literal(segment: str) -> str:
    """A fixed segment of a route as GitHub compares it: in any case, a format suffix left out."""
    return segment.lower().partition(".")[0]


def below_repository(parts: list[str]) -> tuple[str, list[str]] | None:
    """The repository a path names (`owner/name`, or `#<id>`) and the segments below it, None for any other path."""
    if [part.lower() for part in parts[:2]] == ["api", "v3"]:
        parts = parts[2:]
    root = _literal(parts[0]) if parts else ""
    if root == "repos" and len(parts) >= 3:
        return f"{parts[1]}/{parts[2]}".lower(), parts[3:]
    if root == "repositories" and len(parts) >= 2:
        return f"#{parts[1]}", parts[2:]
    return None


def branch_of(value: object) -> str:
    """The plain name of a branch a request names, without `refs/heads/` or `heads/`; `branch_unnamed` for none."""
    if not isinstance(value, str) or not value.strip():
        raise Invalid("branch_unnamed")
    name = value.strip()
    while True:
        bare = name.removeprefix("refs/").removeprefix("heads/")
        if bare == name:
            return name
        name = bare


def production(value: object) -> bool:
    return branch_of(value).lower() in PRODUCTION


def _pull(rest: list[str], body: Mapping[str, Any]) -> tuple[str, dict[str, Any]] | None:
    """The act a write below `pulls/{n}` stands for."""
    number = int(rest[1]) if rest[1].isascii() and rest[1].isdigit() else None
    named: dict[str, Any] = {"number": number}
    if _literal(rest[2]).startswith("merge"):
        return MERGE, {**named, "head_sha": body.get("sha"), "method": body.get("merge_method")}
    if _literal(rest[2]) == "update-branch":
        # it merges the base into the head, and the request names neither; the same merge with both names is judged
        raise Invalid("update_branch")
    if _literal(rest[2]) == "reviews":
        event = body.get("event")
        if event is not None and not isinstance(event, str):
            raise Invalid("body")
        if isinstance(event, str) and event.strip().upper() == "APPROVE":
            return APPROVE, {**named, "head_sha": body.get("commit_id")}
    return None


def _tag(ref: object) -> bool:
    return isinstance(ref, str) and ref.strip().removeprefix("refs/").startswith("tags/")


def _branches(rest: list[str], body: Mapping[str, Any]) -> list[object]:
    """Every branch a write below a repository may move, each judged by its name (`production`)."""
    head = _literal(rest[0])
    if head == "merges":
        return [body.get("base")]
    if head == "merge-upstream":
        return [body.get("branch")]
    if head == "contents":
        return [body.get("branch")]
    if head == "git" and len(rest) > 1 and _literal(rest[1]).startswith("ref"):
        named = ["/".join(rest[2:])] if rest[2:] else [body.get("ref")]
        if rest[2:] and "ref" in body:
            named.append(body["ref"])
        return [ref for ref in named if not _tag(ref)]
    if head == "branches" and len(rest) > 2 and _literal(rest[-1]) == "rename":
        return ["/".join(rest[1:-1]), body.get("new_name")]
    if head == "code-scanning" and "autofix" in [_literal(part) for part in rest]:
        return [body.get("target_ref")] if _literal(rest[-1]) == "commits" else []
    if head == "deployments" and len(rest) == 1 and body.get("auto_merge") is not False:
        return [body.get("ref")]  # GitHub merges the default branch into `ref` unless the request says otherwise
    return []


def redirect(asked: Asked) -> Redirect | None:
    """The act to take instead of this request (module docstring), None for a request that goes to GitHub."""
    found = below_repository(_segments(asked.path))
    if not asked.writes or found is None or not found[1]:
        return None
    repo, rest = found
    body = asked.body or {}
    head = _literal(rest[0])
    act = _pull(rest, body) if head == "pulls" and len(rest) > 2 else None
    if act is not None:
        return Redirect.of(act[0], repo=repo, **act[1])
    branches = [branch_of(branch) for branch in _branches(rest, body)]
    target = next((branch for branch in branches if production(branch)), None)
    if target is not None:
        return Redirect.of(MERGE, repo=repo, base=target)
    if head.startswith("merge") and not branches:
        return Redirect.of(MERGE, repo=repo)  # a way to merge this module does not know
    if asked.query and head in JUDGED:
        raise Invalid("query")  # a field GitHub may take from there too would pass unjudged
    return None
