"""`GET /v1/device/core-local-ci/{owner}/{name}/{number}?head=<sha>`: the local CI records of one head of a pull request
of a core repository, the one read of every place of a device that judges the local CI report while the records decide
(docs/platform/pull-request-records.md, "The local CI record", switches `pull_records`, `pull_records_local_ci` and
`records_decide`).

While the switches `pull_records`, `pull_records_local_ci` and `records_decide` are on (`kinds.decides`, published to
devices as `limits.local_ci_decides`), the local CI record alone counts for a pull request of a listed coordinated
core repository: the report's comment is not posted (`agent_hub.operations.local_ci_records`). A device that judges the
report - the approval gate, which carries the A38 guard's judgment (`agent_runner.github.a38_local_ci`) - then reads
the records here instead of the comments, and only while that flag is true. The hub
decides which records exist; the device judges them against the repository's job set as the guard judges a report
(in the shape of a report, `agent_cli.local_ci_gate`, KONZEPT E-76):

- `{records: false, reason}`: the comments decide for the repository, as before - `switch` while one of the switches is
  off (nothing is read), `not_core` for a device of no workgroup of the core organization (`AGENT_HUB_CORE_REPOS_ORG`,
  as `GET /v1/device/core-repos`) or a repository that is no listed coordinated core repository of that organization.
- `{records: true, head_sha, pull, local_ci}`: the records decide. `pull` is null when the hub keeps no such pull
  request, else its number and current head. `local_ci` holds the local CI records of `head_sha`, newest
  run first (`ran_at`), at most `MAX_RUNS`: each with the time of its run, the base it names, whether the report says
  the repository is private, why it omitted its jobs and its jobs (`agent_hub.records.store.CiFacts`), each with the
  digest of its definition (never a name or a command), which the device compares with the trusted policy's job.

**Statements** (ADR-1191): the device's view (`_device_work`), and nothing else while a switch is off; else the
repository by the key `core_repo_listed_name`, the pull request by the key `core_pull_repo_id_number_key` and at most
`MAX_RUNS` records of the head by the partial index `pull_record_local_ci` (its prefix repository, number and head,
then `ran_at` and the session, read backwards: newest run first, no sort).
Nothing is written, no GitHub request is made.
"""

from __future__ import annotations

import re
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.crypto.encoding import format_time
from agent_hub.device.access import DeviceView
from agent_hub.records import kinds, store

Connection = psycopg.Connection[Any]
SHA_RE = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
"""A head as the hub keeps it (`hub.core_pull.head_sha`)."""
MAX_RUNS = 20
"""The most local CI records of one head an answer names, newest run first."""
REASONS = ("switch", "not_core")
_REPO = "SELECT id FROM hub.core_repo WHERE org_id = %s AND full_name = %s AND unlisted_at IS NULL AND coordinated"
"""The listed coordinated core repository of the organization by its name in lower case (`core_repo_listed_name`)."""
_PULL = "SELECT head_sha FROM hub.core_pull WHERE repo_id = %s AND number = %s"
"""The pull request by its key (`core_pull_repo_id_number_key`)."""
_RECORDS = (
    "SELECT base_sha, ran_at, runner_version, ci_private, ci_omitted, ci_jobs, ci_outcomes, ci_exits, ci_durations_ms,"
    " ci_timeouts_ms, ci_digests FROM hub.pull_record WHERE repo_id = %s AND number = %s AND head_sha = %s"
    " AND kind = 'local_ci' ORDER BY ran_at DESC, session_id DESC LIMIT %s"
)
"""The local CI records of the head, newest run first (`pull_record_local_ci`), at most `MAX_RUNS`."""


def _run(row: Any) -> dict[str, Any]:
    """One record of the answer (module docstring) from its row of `_RECORDS`: per job the facts of the page
    (`store.CiFacts.api`) and the digest of its definition."""
    facts = store._ci(row)
    return {
        "ran_at": format_time(facts.ran_at),
        "base_sha": facts.base,
        "private": facts.private,
        "omitted": facts.omitted,
        "jobs": [{**shown, "digest": job.digest} for shown, job in zip(facts.api()["jobs"], facts.jobs, strict=True)],
    }


def device_local_ci(
    connection: Connection,
    view: DeviceView,
    core_org: str | None,
    asked: tuple[str, int, str],
    *,
    switches: Any,
) -> dict[str, Any]:
    """The answer of the route (module docstring); `asked` is `(owner/name in any case, number, head)` and `switches`
    the hub's features."""
    full_name, number, head = asked
    if not kinds.decides(switches, "local_ci"):
        return {"records": False, "reason": "switch"}
    org = None if core_org is None else view.org(core_org)
    found = None
    if org is not None and org.wgs:
        found = connection.execute(_REPO, (core_org, full_name.lower())).fetchone()
    if found is None:
        return {"records": False, "reason": "not_core"}
    repo: UUID = found[0]
    answer: dict[str, Any] = {"records": True, "head_sha": head, "pull": None, "local_ci": []}
    pull = connection.execute(_PULL, (repo, number)).fetchone()
    if pull is None:
        return answer
    answer["pull"] = {"number": number, "head_sha": str(pull[0])}
    rows = connection.execute(_RECORDS, (repo, number, head, MAX_RUNS)).fetchall()
    answer["local_ci"] = [_run(row) for row in rows]
    return answer
