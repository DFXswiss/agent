"""Claude subscriptions in the hub fake as `agent_hub.subscriptions.routes` and `store` run them (ADR-090, 03-api.md
section 4.8):

- every record is equal; the one the forms without an ID mean (`primary` of the answers) is the row of
  `HubFake.credentials` of its kind, the others live in `records` by ID with their reading (`readings`, by ID; that
  one's under the user's ID);
- `GET /v1/me/subscriptions`: the caller's records of the first program, newest first, with their readings and
  `own_use` (that row and the ones in `serving`; none of it from an older hub, `knows_own_use` false), and `shared` as
  it is (ADR-703);
- `GET /v1/subscriptions/{id}`: an own record of either program, else `404`;
- `PUT /v1/subscriptions/{id}`: an own record signed by the caller under the current `CK` epoch (`409 epoch_stale`), at
  the stored version (`409 version_conflict`), with `use.own` (absent: as it is; `keep`); a `use` of a second-program
  record is `400 request_invalid`; an older hub refuses `use.own` so and the record without an ID with
  `403 forbidden`;
- `DELETE /v1/subscriptions/{id}`: an own record, with the kind it removed, else `404`;
- `GET /v1/me/subscriptions/usage`: the answer in `usage` as it is (ADR-103), the queries in `usage_queries`;
- `GET /v1/me/subscriptions/summary`: the answer in `summary` as it is (SUB-SUMMARY: an answer of the real hub, e.g.
  the shared fixture `contracts/fixtures/api/subscriptions-summary.response/valid/fixed-readings.json`), the queries
  in `summary_queries`; without one the answer of a hub without any subscription (`empty_variant`, the course only
  with a span);
- `GET /v1/me/subscriptions/usage/hours`: the answer in `hours` as it is (SUB-HOURS), else one hour without use from
  `since`; the queries in `hours_queries`;
- `GET /v1/orgs/{org}/usage/hours`: the answer in `workspace_hours` as it is (WS-HOURS), else `404 not_found`; the
  organization and query of every read in `workspace_queries`; both answer the next of `hours_orders` first
  (SUB-HOURS-ORDER);
- `GET /v1/subscriptions/{id}/limits`: the page of `limits` for the record and cursor as it is (SUB-LIMITS), to the
  record's owner only, else `404 not_found`; the record and query of every read in `limits_queries`;
- `GET /v1/me/devices` lists `features` once `announce` is on: `subscriptions` for every device but those in
  `outdated` (none) and `cli_missing` (`login.cli_missing`), `subscriptions.parallel` (KOR-73) for the devices in
  `parallel`, `vnc` for those in `screens`, `login.program` for those in `programs` and `model.own_records` for those
  in `own_records`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, cast

from agent_runner.crypto.credential import verify_credential
from agent_runner.crypto.errors import CryptoError

from ..hubfake import HubFake, Json, Request, now_ms_text

KIND = "claude_subscription"
PROGRAM_KIND = "openai_subscription"


@dataclass
class Subscriptions:
    records: dict[str, Json] = field(default_factory=dict)
    readings: dict[str, Json | None] = field(default_factory=dict)
    announce: bool = False
    """`GET /v1/me/devices` lists `features` (on in the tests of this area; other suites see the rows as before)."""
    outdated: set[str] = field(default_factory=set)
    cli_missing: set[str] = field(default_factory=set)
    """Devices whose login program is missing: they announce `login.cli_missing` instead of `subscriptions` and
    `subscriptions.parallel` (`agent_runner.sync.ws.LOGIN_FEATURES`)."""
    parallel: set[str] = field(default_factory=set)
    """Devices that announce `subscriptions.parallel` (ADR-100 section 7)."""
    screens: set[str] = field(default_factory=set)
    """Devices that announce `vnc` (ADR-106 section 6)."""
    programs: set[str] = field(default_factory=set)
    """Devices that announce `login.program`: they run the second agent program's login (`program.login`)."""
    own_records: set[str] = field(default_factory=set)
    """Devices that announce `model.own_records`: they keep every own subscription by its ID."""
    serving: set[str] = field(default_factory=set)
    """IDs in `records` that serve their owner's own sessions."""
    knows_own_use: bool = True
    """False: a hub before the use for the own sessions, which names no `own_use` and refuses `use.own`."""
    puts: list[Json] = field(default_factory=list)
    conflicts: int = 0
    """The next PUTs answered `409 version_conflict` regardless."""
    raw_list: Json | None = None
    """An answer of `GET /v1/me/subscriptions` sent as it is (a hub that breaks the contract)."""
    refuse_delete: bool = False
    refuse_put: bool = False
    """Every PUT is answered `403 forbidden`."""
    usage: Json | None = None
    """The answer of `GET /v1/me/subscriptions/usage` (ADR-103), sent as it is; None answers no subscription."""
    usage_queries: list[dict[str, str]] = field(default_factory=list)
    usage_knows_subscription: bool = True
    """False: a hub before SUB-USAGE-SESSIONS, which refuses the query parameter `subscription`."""
    usage_knows_order: bool = True
    """False: a hub before SUB-USAGE-ORDER, which refuses the query parameter `order`."""
    usage_orders: list[Any] = field(default_factory=list)
    """The `order` of the next answers of that route to a request with `order` (SUB-USAGE-ORDER), one each and without
    figures; then the figures come."""
    duplicates: set[str] = field(default_factory=set)
    """Record IDs the list marks `duplicate` (HOT-39)."""
    needs: dict[str, Json] = field(default_factory=dict)
    """Record ID -> the `need` the list names (SUB-NEED)."""
    summary: Json | None = None
    """The answer of `GET /v1/me/subscriptions/summary` (SUB-SUMMARY), sent as it is; None answers no subscription.
    That default is no pair the hub sends beside a list with records: a test that lists records without setting it
    reads no figure of the summary; a test that sets one pairs it with the list (`summary_stubs.beside`,
    `assert_hub_order`)."""
    summary_queries: list[dict[str, str]] = field(default_factory=list)
    summary_pages: dict[str, Json] = field(default_factory=dict)
    """`cursor` -> the answer of that page of the course (SUB-COURSE-PAGED), sent as it is; a query without a cursor
    the fake names gets `summary`."""
    summary_orders: list[Any] = field(default_factory=list)
    """The `order` of the next answers of that route (SUB-SUMMARY-ORDER), one each and without figures; then the figures
    come."""
    shared: list[Json] | None = None
    """`shared` of `GET /v1/me/subscriptions` (ADR-703), sent as it is; None leaves it out (an older hub)."""
    hours: Any = None
    """The answer of `GET /v1/me/subscriptions/usage/hours` (SUB-HOURS), sent as it is; None answers one hour without
    use from `since`."""
    hours_queries: list[dict[str, str]] = field(default_factory=list)
    hours_orders: list[Any] = field(default_factory=list)
    """The `order` of the next answers of either route of the hours (SUB-HOURS-ORDER), one each and without figures;
    then the figures come."""
    workspace_hours: Any = None
    """The answer of `GET /v1/orgs/{org}/usage/hours` (WS-HOURS), sent as it is; None answers `404 not_found` (no
    member, or the feature off)."""
    workspace_queries: list[tuple[str, dict[str, str]]] = field(default_factory=list)
    limits: dict[str, dict[str, Any]] = field(default_factory=dict)
    """The answers of `GET /v1/subscriptions/{id}/limits` (SUB-LIMITS) by record ID and cursor ("" for the first page),
    sent as they are to the record's owner; a record without answers is `404 not_found`."""
    limits_queries: list[tuple[str, dict[str, str]]] = field(default_factory=list)


def empty_variant(query: dict[str, str]) -> Json:
    """A variant of the answer of the real hub for a user without any subscription (the course only with a span)."""
    preview = {"from": now_ms_text(), "to": now_ms_text(), "x": [now_ms_text(), now_ms_text()], "lines": []}
    course = (
        None
        if "since" not in query
        else {"since": query["since"], "until": query["until"], "step": int(query["step"]), "x": [], "lines": []}
    )
    return {
        "subscriptions": [],
        "orders": {"least_free": [], "usable_again": []},
        "sections": [],
        "preview": preview,
        "ahead": None,
        "history": course,
    }


def state_of(hub: HubFake) -> Subscriptions:
    found = getattr(hub, "kor69_subscriptions", None)
    if found is None:
        found = Subscriptions()
        setattr(hub, "kor69_subscriptions", found)  # noqa: B010
    return cast(Subscriptions, found)


def add(hub: HubFake, owner: str, record: Json, reading: Json | None = None) -> str:
    """Seed a further record (as stored) and its reading."""
    header = record["header"]
    state_of(hub).records[header["id"]] = {"owner_id": owner, "record": record}
    state_of(hub).readings[header["id"]] = reading
    return str(header["id"])


def list_rows(hub: HubFake, user: str) -> list[Json]:
    """The caller's records as `GET /v1/me/subscriptions` lists them, in the hub's order (`owner_records`: newest
    change first, then the ID descending): the fake knows no time of a change, so every record of one answer has the
    same `updated_at` and the IDs decide."""
    found = state_of(hub)
    listed = []
    row_without_id = hub.credentials.get((user, KIND))
    if row_without_id is not None:
        listed.append((row_without_id["record"], True, found.readings.get(user)))
    for record_id, row in found.records.items():
        if row["owner_id"] == user:
            listed.append((row["record"], False, found.readings.get(record_id)))
    listed.sort(key=lambda item: str(item[0]["header"]["id"]), reverse=True)
    changed = now_ms_text()
    return [
        {
            "id": record["header"]["id"],
            "owner_id": user,
            "primary": unnamed,
            **({"own_use": unnamed or record["header"]["id"] in found.serving} if found.knows_own_use else {}),
            "version": record["header"]["version"],
            "epoch": record["header"]["epoch"],
            "created_at": changed,
            "updated_at": changed,
            "reading": reading,
            "duplicate": record["header"]["id"] in found.duplicates,
            "need": found.needs.get(record["header"]["id"]),
            "record": record,
        }
        for record, unnamed, reading in listed
    ]


def _program_row(hub: HubFake, user: str) -> list[Json]:
    """The user's own second-program record, which `GET /v1/me/subscriptions` does not list."""
    stored = hub.credentials.get((user, PROGRAM_KIND))
    if stored is None:
        return []
    record = stored["record"]
    return [{"id": record["header"]["id"], "owner_id": user, "primary": True, "version": stored["version"],
             "record": record}]  # fmt: skip


def _checked(hub: HubFake, user: Any, record: Json, wanted: tuple[str, str]) -> tuple[int, Json]:
    """The header of a written record (200) when its author and epoch are the caller's, else the refusal; `wanted`: the
    kind and the ID it must name."""
    header = record["header"]
    key = user.identity.sig_public() if header["author"] == user.id else hub.agents[header["author"]].sig
    try:
        checked = verify_credential(record, key)
    except CryptoError:
        return 400, {"error": "signature_invalid"}
    if (checked["owner"], checked["kind"], checked["id"]) != (user.id, *wanted):
        return 400, {"error": "header_invalid"}
    if checked["epoch"] != user.cred_epoch:
        return 409, {"error": "epoch_stale"}
    return 200, checked


def keep(hub: HubFake, user: str, record: Json, own: bool | None) -> None:
    """Store a checked record where it lies and set its use for the own sessions (`own` None: as it is). The record of
    the forms without an ID that loses that use lies in `records` from then on; no other one takes its place here."""
    found, header = state_of(hub), record["header"]
    kept = hub.credentials.get((user, header["kind"]))
    if kept is not None and kept["record"]["header"]["id"] == header["id"]:
        if own is not False:
            hub.credentials[(user, header["kind"])] = {"record": record, "version": header["version"]}
            return
        del hub.credentials[(user, header["kind"])]
        found.readings[header["id"]] = found.readings.pop(user, None)
    found.records[header["id"]] = {"owner_id": user, "record": record}
    if own is not None:
        (found.serving.add if own else found.serving.discard)(header["id"])


def install(hub: HubFake) -> None:  # noqa: PLR0915
    found = state_of(hub)

    def rows(user: str) -> list[Json]:
        return list_rows(hub, user)

    def own(user: str, record_id: str) -> Json | None:
        return next((row for row in [*rows(user), *_program_row(hub, user)] if row["id"] == record_id), None)

    def listing(request: Request, body: Any) -> tuple[int, Any]:
        if found.raw_list is not None:
            return 200, found.raw_list
        found_rows = rows(cast(str, request.user))
        answer: Json = {"subscriptions": [{k: v for k, v in row.items() if k != "record"} for row in found_rows]}
        if found.shared is not None:
            answer["shared"] = found.shared
        return 200, answer

    def get(request: Request, body: Any, record_id: str) -> tuple[int, Any]:
        row = own(cast(str, request.user), record_id)
        if row is None:
            return 404, {"error": "not_found"}
        return 200, {"owner_id": row["owner_id"], "primary": row["primary"], "record": row["record"]}

    def put(request: Request, body: Json, record_id: str) -> tuple[int, Any]:  # noqa: PLR0911
        user = hub.users[cast(str, request.user)]
        found.puts.append(body)
        if found.refuse_put:
            return 403, {"error": "forbidden"}
        if found.conflicts:
            found.conflicts -= 1
            return 409, {"error": "version_conflict", "detail": {"expected": 0}}
        row = own(user.id, record_id)
        kind = KIND if row is None else str(row["record"]["header"]["kind"])
        serves = body.get("use", {}).get("own")
        if (kind != KIND and "use" in body) or (serves is not None and not found.knows_own_use):
            return 400, {"error": "request_invalid"}
        if row is not None and row["primary"] and not found.knows_own_use:
            return 403, {"error": "forbidden"}
        record = body["record"]
        status, checked = _checked(hub, user, record, (kind, record_id))
        if status != 200:
            return status, checked
        version = 0 if row is None else int(row["version"])
        if row is not None and row["record"] == record:
            # the identical record again (a resend whose first answer was lost) is answered as unchanged, as in the
            # hub (`agent_hub.credentials.records`)
            return 200, {"version": version}
        if body["expected_version"] != version:
            return 409, {"error": "version_conflict", "detail": {"expected": version}}
        keep(hub, user.id, record, serves)
        return 200, {"version": checked["version"]}

    def delete(request: Request, body: Any, record_id: str) -> tuple[int, Any]:
        user = cast(str, request.user)
        row = own(user, record_id)
        if found.refuse_delete:
            return 403, {"error": "forbidden"}
        if row is None:
            return 404, {"error": "not_found"}
        kind = str(row["record"]["header"]["kind"])
        if row["primary"]:
            hub.credentials.pop((user, kind))
        else:
            del found.records[record_id]
        return 200, {"kind": kind}

    original_devices = hub.r_devices

    def devices(request: Request, body: Any) -> tuple[int, Any]:
        status, answer = original_devices(request, body)
        if status == 200 and found.announce:
            for row in answer["devices"]:
                if isinstance(row, dict) and "features" not in row:
                    device = row.get("device_id")
                    row["features"] = (
                        []
                        if device in found.outdated
                        else ["login.cli_missing"]
                        if device in found.cli_missing
                        else ["subscriptions"]
                    )
                    if device in found.parallel and device not in found.cli_missing:
                        row["features"].append("subscriptions.parallel")
                    if device in found.screens:
                        row["features"].append("vnc")
                    if device in found.programs:
                        row["features"].append("login.program")
                    if device in found.own_records:
                        row["features"].append("model.own_records")
        return status, answer

    def usage(request: Request, body: Any) -> tuple[int, Any]:
        found.usage_queries.append(dict(request.query))
        if "subscription" in request.query and not found.usage_knows_subscription:
            return 400, {"error": "request_invalid"}
        if "order" in request.query:
            if not found.usage_knows_order:
                return 400, {"error": "request_invalid"}
            if found.usage_orders:
                nothing: Json = dict.fromkeys(("subscriptions", "people", "people_total"))
                return 200, {"period": request.query["period"], **nothing, "order": found.usage_orders.pop(0)}
        return 200, found.usage if found.usage is not None else {"period": "five_hour", "subscriptions": []}

    def summary(request: Request, body: Any) -> tuple[int, Any]:
        query = dict(request.query)
        found.summary_queries.append(query)
        if found.summary_orders:
            return 200, {"at": now_ms_text(), "general": None, "fable": None, "order": found.summary_orders.pop(0)}
        empty = {"at": now_ms_text(), "general": empty_variant(query), "fable": empty_variant(query)}
        if query.get("cursor") in found.summary_pages:
            return 200, found.summary_pages[query["cursor"]]
        return 200, found.summary if found.summary is not None else empty

    def placed(query: dict[str, str], *figures: str) -> Json:
        """The answer of the hours without figures and with the next of `hours_orders`."""
        span = {"since": query["since"], "until": query["until"], "minute": int(query["minute"])}
        return {**span, **dict.fromkeys(figures), "order": found.hours_orders.pop(0)}

    def hours(request: Request, body: Any) -> tuple[int, Any]:
        query = dict(request.query)
        found.hours_queries.append(query)
        if found.hours_orders:
            return 200, placed(query, "hours", "lines")
        if found.hours is not None:
            return 200, found.hours
        empty = {"start": query["since"], "tokens": 0}
        return 200, {
            "since": query["since"],
            "until": query["until"],
            "minute": int(query["minute"]),
            "hours": [empty],
            "lines": [],
        }

    def workspace_hours(request: Request, body: Any, org: str) -> tuple[int, Any]:
        found.workspace_queries.append((org, dict(request.query)))
        if found.workspace_hours is None:
            return 404, {"error": "not_found"}
        if found.hours_orders:
            splits = ("people", "people_rest", "categories", "categories_rest")
            return 200, placed(dict(request.query), "hours", "total", *splits)
        return 200, found.workspace_hours

    def limits(request: Request, body: Any, record_id: str) -> tuple[int, Any]:
        found.limits_queries.append((record_id, dict(request.query)))
        pages = found.limits.get(record_id)
        if pages is None or own(cast(str, request.user), record_id) is None:
            return 404, {"error": "not_found"}
        return 200, pages[request.query.get("cursor", "")]

    hub.override("r_devices", devices)
    hub.add_route("GET", r"/v1/orgs/(?P<org>[0-9a-f-]+)/usage/hours", workspace_hours)
    hub.add_route("GET", r"/v1/subscriptions/(?P<record_id>[0-9a-f-]+)/limits", limits)
    path = r"/v1/subscriptions/(?P<record_id>[0-9a-f-]+)"
    hub.add_route("GET", r"/v1/me/subscriptions", listing)
    hub.add_route("GET", r"/v1/me/subscriptions/usage", usage)
    hub.add_route("GET", r"/v1/me/subscriptions/usage/hours", hours)
    hub.add_route("GET", r"/v1/me/subscriptions/summary", summary)
    hub.add_route("GET", path, get)
    hub.add_route("PUT", path, put)
    hub.add_route("DELETE", path, delete)
