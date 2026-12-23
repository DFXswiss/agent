"""Routes of the records of a pull request (docs/platform/pull-request-records.md, "The Agent API"; 03-api.md section
4.20), only while the switch `pull_records` is on: off, each answers as an unknown route.

| Route | Right |
|---|---|
| `GET /v1/orgs/{org}/pulls/{owner}/{name}/{number}/records` | `org:member`: read resource `org.pull_records` |
| `GET /v1/orgs/{org}/records/{record}/findings` | `org:member`: read resource `org.pull_record_findings` |

Records are visible to members only, also those of a public repository (owner decision of 2026-12-23): both routes
check the membership of the organization first (`rights.ORG_MEMBER`), and a record or pull request of another
organization is `404 not_found` like an unknown one.

- `records`: the records of a pull request of a listed core repository, newest first, `PAGE` a page
  (`{records, next}`); `before` is the `next` of the page before, `<time>,<id>` of the last record of that page. Three
  rows by key (`records.store.pull_of`, the same pull requests `GET /v1/orgs/{org}/pulls/{owner}/{name}/{number}`
  answers, and the repository's organization) and one range of `pull_record_by_pull`.
- `findings`: the record (`{record, findings}`) and its findings by position, at most `MAX_FINDINGS`: two rows by key
  (the record, its organization) and one range of the key of `hub.pull_finding`.

The extension of `GET /v1/orgs/{org}/pulls/{owner}/{name}/{number}` (`counts`, `head_records`) is
`agent_hub.records.store.pull_extension`, which `agent_hub.pulls.routes.get_pull` calls in its transaction while the
switch is on. Each route observes the time of its
transaction, the right's check included, in `agent_hub.pulls.metrics.READ_SECONDS` (labels `records`, `findings`).
"""

from __future__ import annotations

import re
from typing import Any
from uuid import UUID

from agent_hub import features
from agent_hub.crypto.encoding import format_time, parse_time
from agent_hub.crypto.errors import CryptoError
from agent_hub.errors import HubError
from agent_hub.http.context import Context, CurrentPrincipal
from agent_hub.http.routing import HubRouter
from agent_hub.pulls import routes as pull_routes
from agent_hub.records import store
from agent_hub.workgroups.routes import path_id

router = HubRouter()
CURSOR_RE = re.compile(
    r"([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{3}Z),"
    r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})"
)
"""`before`: the time and the ID of the last record of the page before (`next`)."""


def cursor(value: str | None) -> tuple[Any, UUID] | None:
    """`before` as (time, ID); `400 request_invalid` at `/before` for any other form."""
    if value is None:
        return None
    found = CURSOR_RE.fullmatch(value)
    if found is None:
        raise HubError("request_invalid", detail={"pointers": ["/before"]})
    try:
        return parse_time(found.group(1)), UUID(found.group(2))
    except (CryptoError, ValueError):
        raise HubError("request_invalid", detail={"pointers": ["/before"]}) from None


def next_cursor(page: store.Page) -> str | None:
    if page.next is None:
        return None
    at, record_id = page.next
    return f"{format_time(at)},{record_id}"


def pull_key(owner: str, name: str, number: str) -> tuple[str, int]:
    """`owner/name` in lower case and the number of the path, `404 not_found` for a malformed one (the checks of
    `agent_hub.pulls.routes.get_pull`)."""
    valid = (
        pull_routes.OWNER_RE.fullmatch(owner)
        and pull_routes.NAME_RE.fullmatch(name)
        and pull_routes.NUMBER_RE.fullmatch(number)
    )
    if not valid or int(number) > pull_routes.NUMBER_MAX:
        raise HubError("not_found")
    return f"{owner}/{name}".lower(), int(number)


@router.get(
    "/v1/orgs/{org}/pulls/{owner}/{name}/{number}/records",
    auth="browser",
    right="org:member",
    read_resource="org.pull_records",
    feature=features.PULL_RECORDS,
)
async def get_records(
    context: Context,
    principal: CurrentPrincipal,
    *,
    org: str,
    owner: str,
    name: str,
    number: str,
    before: str | None = None,
) -> dict[str, Any]:
    full_name, wanted = pull_key(owner, name, number)
    after = cursor(before)

    def work(connection: Any, org_id: UUID, _user: UUID) -> dict[str, Any]:
        pull = store.pull_of(connection, org_id, full_name, wanted)
        if pull is None:
            raise HubError("not_found")
        page = store.records_of_pull(connection, org_id, pull.repo, wanted, after)
        return {"records": [record.api() for record in page.rows], "next": next_cursor(page)}

    return await pull_routes.read_route(context, principal, org, "records", work)


@router.get(
    "/v1/orgs/{org}/records/{record}/findings",
    auth="browser",
    right="org:member",
    read_resource="org.pull_record_findings",
    feature=features.PULL_RECORDS,
)
async def get_findings(context: Context, principal: CurrentPrincipal, *, org: str, record: str) -> dict[str, Any]:
    record_id = path_id(record)

    def work(connection: Any, org_id: UUID, _user: UUID) -> dict[str, Any]:
        found = store.record(connection, org_id, record_id)
        if found is None:
            raise HubError("not_found")
        rows = store.findings(connection, org_id, record_id)
        return {"record": found.api(), "findings": [row.api() for row in rows]}

    return await pull_routes.read_route(context, principal, org, "findings", work)
