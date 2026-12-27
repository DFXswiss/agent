"""What GitHub proved of an identity's rights, and what a reading operation is registered for: the two proofs the hub
asks for before it answers a read from its mirror (ADR-2032 S9; hub side `agent_hub.ghmirror.sessionread`).

**The right.** An account that sees a repository may still lack the right to its pull requests, checks or workflow runs
(a fine-grained token, an App without the permission). Only GitHub knows, so its own answer is the proof: every `GET` of
one of the reads the mirror replaces (`READS`) that GitHub answers is kept with its time, by the token's digest, the
repository and the read (`agent_runner.github.quota.ResponseCache.rights`, noted by `client.GitHubClient`); a refusal
(`REFUSED`) ends it. `age` names the seconds since the oldest proof of the reads an answer needs, and the hub decides
whether that is recent enough (E-76). An answer from the device's own cache is no proof, only one GitHub gave, a `304`
included. Without a proof the hub refuses, the operation reads GitHub, and that answer is the next proof.

**The target.** The registration of a reading operation names the digest of what it reads (`target`, `field`), and the
hub answers the operation for that alone. A digest, because the hub never sees the parameters of an operation.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from typing import Any

DATA = "mirror_target"
"""The key of the target in the registration."""
HUB_API = 17
"""`limits.api` of a hub that takes `mirror_target`."""
REFUSED = frozenset({401, 403, 404})
"""The answers by which GitHub refuses a read; it hides what a token may not see behind `404`."""
PULL, PULLS, REVIEWS, COMMENTS = "pull", "pulls", "reviews", "comments"
CHECK_RUNS, STATUS, RUNS = "check_runs", "status", "runs"
READS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (PULLS, re.compile(r"/pulls")),
    (PULL, re.compile(r"/pulls/[0-9]+")),
    (REVIEWS, re.compile(r"/pulls/[0-9]+/reviews")),
    (COMMENTS, re.compile(r"/issues/[0-9]+/comments")),
    (CHECK_RUNS, re.compile(r"/commits/.+/check-runs")),
    (STATUS, re.compile(r"/commits/.+/status")),
    (RUNS, re.compile(r"/actions/runs")),
)
"""The reads the mirror replaces, by the path below the repository."""
_REPO = re.compile(r"/repos/([^/]+/[^/]+)(/.*)")
BY_NUMBER = frozenset({"github.get_pull_request", "github.list_reviews"})
BY_REF = "github.get_checks"
BY_EITHER = "github.get_job_logs"
OF_THE_REPOSITORY = "github.list_pull_requests"


def read_of(path: str) -> tuple[str, str] | None:
    """The repository in lower case and the read a `GET` of `path` (below the API URL) is, None for any other."""
    found = _REPO.fullmatch(path)
    if found is None:
        return None
    return next(((found[1].lower(), name) for name, form in READS if form.fullmatch(found[2])), None)


def target(repo: str, key: str, value: object = "") -> str:
    """The digest of what an operation reads (`agent_hub.ghmirror.sessionread.target`, the same bytes)."""
    return hashlib.sha256(f"{repo.lower()}\n{key}\n{value}".encode()).hexdigest()


def hub_takes(desired: Mapping[str, Any] | None) -> bool:
    """The hub takes `mirror_target` in a registration (`limits.api` `HUB_API` or more)."""
    found = None if desired is None else desired.get("limits")
    value = found.get("api") if isinstance(found, Mapping) else None
    return isinstance(value, int) and not isinstance(value, bool) and value >= HUB_API


def field(op_type: str, params: Mapping[str, Any], *, enabled: bool) -> dict[str, str]:
    """`mirror_target` of a checked reading operation towards a hub that takes it (`enabled`), empty otherwise and for
    an operation the mirror serves nothing for (the logs of one run)."""
    if not enabled:
        return {}
    repo = str(params.get("repo"))
    if op_type == OF_THE_REPOSITORY:
        return {DATA: target(repo, "repository")}
    if op_type in BY_NUMBER or (op_type == BY_EITHER and "number" in params):
        return {DATA: target(repo, "number", int(params["number"]))}
    if op_type in (BY_REF, BY_EITHER) and "ref" in params:
        return {DATA: target(repo, "ref", str(params["ref"]))}
    return {}
