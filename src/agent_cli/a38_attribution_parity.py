"""``agent a38 attribution-parity``: whether the approval gate's trusted attribution patterns cover the variables.

An organization admin runs it read-only with the caller's own GitHub token (``GH_TOKEN`` or ``GITHUB_TOKEN``; for
example ``GH_TOKEN=$(gh auth token) agent a38 attribution-parity --org DFXswiss``). It reads the organization's Actions
variable ``A38_ATTRIBUTION_PATTERNS`` and the same variable of each repository (``--repo``, else every repository of
that organization the approval policy names in ``a38.inline``), parses each with the guard's own
``parse_attribution_patterns`` and counts, per key, the entries the trusted set of the gate
(``agent_runner.github.attribution``) does not cover as the guard matches them (``attribution.uncovered``).

It prints counts only: per source whether it was read, absent or not readable, per key the number of entries and of
uncovered entries, the trusted set's digest and ``result: pass`` or ``result: fail``. No entry, value or part of a
variable is printed, also not on an error: a failure names its HTTP status or the class of the exception, never its
message. Exit 0 only when every source was read or verified absent (404), each parses, and nothing is uncovered;
1 otherwise; 2 without a token.

A passing run is the evidence a person records with the acknowledgement ``a38.attribution`` (``org_variable``
``covered``, ``verified_digest`` the printed digest) in a reviewed pull request of ``approval-policy.json`` (ADR-871,
addendum of 2026-12-19). A change of the trusted set changes the digest and needs a new run.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterable, Mapping
from typing import Any, TextIO

VARIABLE = "A38_ATTRIBUTION_PATTERNS"
API = "https://api.github.com"
OWNER_RE = re.compile(r"^[A-Za-z0-9-]{1,39}$")
REPO_RE = re.compile(r"^[A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100}$")
TIMEOUT_S = 20
Fetch = Callable[[str], tuple[int | None, Any]]
"""`GET` of an API path: the HTTP status (None: no answer) and the JSON of a 200 answer."""


def github_fetch(token: str) -> Fetch:
    """`Fetch` with the caller's token; nothing of an answer but a 200's JSON is kept."""

    def fetch(path: str) -> tuple[int | None, Any]:
        request = urllib.request.Request(
            API + path,
            headers={
                "Accept": "application/vnd.github+json",
                "Authorization": f"Bearer {token}",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "agent-a38-attribution-parity",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=TIMEOUT_S) as answer:  # a fixed https URL
                return int(answer.status), json.loads(answer.read().decode("utf-8"))
        except urllib.error.HTTPError as error:
            error.close()  # its body is never read
            return int(error.code), None
        except (urllib.error.URLError, OSError, ValueError):
            return None, None

    return fetch


def policy_repositories(owner: str) -> list[str]:
    """The repositories of `owner` the approval policy names in `a38.inline` (exact names, no patterns)."""
    from agent_runner.github import approval_policy  # noqa: PLC0415 - the gate's own policy, one source

    return [
        name
        for name in approval_policy.load().a38_inline
        if name.split("/", 1)[0].lower() == owner.lower() and not any(char in name for char in "*?[")
    ]


def _source(fetch: Fetch, path: str) -> tuple[str, dict[str, tuple[int, int]] | None]:
    """The state of one variable (`read`, `absent`, `invalid`, `unreadable <status>`) and its counts when read."""
    from agent_cli.a38_guard import AttributionPatternsError, parse_attribution_patterns  # noqa: PLC0415
    from agent_runner.github import attribution  # noqa: PLC0415

    status, data = fetch(path)
    if status == 404:
        return "absent", None
    if status != 200:
        return f"unreadable {status if status is not None else 'no answer'}", None
    value = data.get("value") if isinstance(data, Mapping) else None
    if not isinstance(value, str):
        return "unreadable without a value", None
    try:
        parse_attribution_patterns(value)
    except AttributionPatternsError:
        return "invalid", None  # the guard's message may quote a key of the variable: never shown
    return "read", attribution.uncovered(json.loads(value))


def run(owner: str, repos: Iterable[str], fetch: Fetch, out: TextIO) -> int:
    """Check every source and print the counts (module docstring); the exit code."""
    from agent_runner.github import attribution  # noqa: PLC0415

    sources = [("organization " + owner, f"/orgs/{owner}/actions/variables/{VARIABLE}")]
    sources += [(f"repository {repo}", f"/repos/{repo}/actions/variables/{VARIABLE}") for repo in repos]
    ok = True
    out.write(f"trusted digest: {attribution.TRUSTED_PATTERNS.version}\n")
    for label, path in sources:
        try:
            state, counts = _source(fetch, path)
        except Exception as error:  # the class only: a message could quote the variable
            state, counts = f"error {type(error).__name__}", None
        out.write(f"{label}: {state}\n")
        if state not in ("read", "absent"):
            ok = False
        for key, (entries, missing) in (counts or {}).items():
            out.write(f"  {key}: entries={entries} uncovered={missing}\n")
            ok = ok and missing == 0
    out.write(f"result: {'pass' if ok else 'fail'}\n")
    return 0 if ok else 1


def _cmd_parity(args: argparse.Namespace) -> int:
    owner = args.org
    repos = list(args.repo or [])
    if not OWNER_RE.fullmatch(owner) or not all(REPO_RE.fullmatch(repo) for repo in repos):
        sys.stderr.write("--org must be an organization login and --repo owner/name\n")
        return 2
    token = next(
        (os.environ[key].strip() for key in ("GH_TOKEN", "GITHUB_TOKEN") if os.environ.get(key, "").strip()), ""
    )
    if not token:
        sys.stderr.write("GH_TOKEN or GITHUB_TOKEN is required (the caller's own token, read-only use)\n")
        return 2
    return run(owner, repos or policy_repositories(owner), github_fetch(token), sys.stdout)


def add_parity_parser(sub: Any) -> None:
    parity_p = sub.add_parser(
        "attribution-parity",
        help="Check read-only that the gate's trusted attribution patterns cover the A38 variables (counts only)",
    )
    parity_p.add_argument("--org", required=True, help="The organization whose variable is read")
    parity_p.add_argument(
        "--repo", action="append", help="owner/name of a repository to read as well (default: the policy's a38.inline)"
    )
    parity_p.set_defaults(func=_cmd_parity)
