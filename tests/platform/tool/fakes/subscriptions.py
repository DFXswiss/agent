"""The subscriptions of both providers in the hub fake as `agent_hub.subscriptions.routes` and `store` run them
(ADR-090, 03-api.md section 4.8):

- the primary record of a user of either provider is the row of its kind in `HubFake.credentials`; further records live
  in `records` by ID with their reading (`readings`, by ID; the first provider's primary one's under the user's ID);
- `GET /v1/me/subscriptions`: the caller's records, newest first, with their readings, and `shared` as it is (ADR-703);
  with `list=one` the records of both providers in one shape (PR-3381), without it the first provider's in the answer of
  before; with `older` the hub is one before that form: it refuses the parameter (`400 request_invalid`) and serves the
  second provider's record by its kind alone (`/v1/me/credentials/{kind}`);
- `PUT /v1/me/credentials/{kind}`: as `HubFake` runs it, each body in `kind_puts`; an `older` hub refuses the field
  `same_login`, which it does not know, and points at the body (`400 request_invalid`, `pointers: [""]`); without
  `keeps_fields` a write of the first provider's record that leaves its login alone is `409 conflict`
  (`device_outdated`);
- `GET /v1/subscriptions/{id}`: an own record, also one of `unlisted`, which the list leaves out, else `404`;
- `PUT /v1/subscriptions/{id}`: an own further record (the primary one is `403 forbidden`) signed by the caller under
  the current `CK` epoch (`409 epoch_stale`), at the stored version (`409 version_conflict`), a new one only with its
  `address` (`400 request_invalid`, reason `address_required`; ADR-1892 section 6e), and only over the record whose
  signature it names; a write that brings `address` ends the addresses stored before (`sealed`), as in the hub;
- `PUT /v1/subscriptions/{id}/addresses`: the addresses of an own record in the state named (`409 version_conflict` for
  another one), at most 50 in one request; none stored before ends;
- `DELETE /v1/subscriptions/{id}`: an own record (also the primary one), else `404`;
- `GET /v1/me/subscriptions/usage`: the answer in `usage` as it is (ADR-103), the queries in `usage_queries`;
- `GET /v1/me/subscriptions/summary`: the answer in `summary` as it is (SUB-SUMMARY: an answer of the real hub, e.g.
  the shared fixture `contracts/fixtures/api/subscriptions-summary.response/valid/fixed-readings.json`), the queries
  in `summary_queries` (without `list=one`, for which the source `program` of a row becomes `record`, and without the
  request an `older` hub refuses for it); without one the answer of a hub without any subscription
  (`empty_variant`, the course only with a span);
- `GET /v1/me/subscriptions/usage/hours`: the answer in `hours` as it is (SUB-HOURS), else one hour without use from
  `since`; the queries in `hours_queries`;
- `GET /v1/orgs/{org}/usage/hours`: the answer in `workspace_hours` as it is (WS-HOURS), else `404 not_found`; the
  organization and query of every read in `workspace_queries`; both answer the next of `hours_orders` first
  (SUB-HOURS-ORDER);
- `GET /v1/subscriptions/{id}/limits`: the page of `limits` for the record and cursor as it is (SUB-LIMITS), to the
  record's owner only, else `404 not_found`; the record and query of every read in `limits_queries`;
- `GET /v1/me/devices` lists `features` once `announce` is on: `subscriptions` for every device but those in
  `outdated` (none) and `cli_missing` (`login.cli_missing`), both with `subscriptions.addresses` (ADR-1892 section 6e),
  `subscriptions.parallel` (KOR-73) for the devices in `parallel`, `vnc` for those in `screens`, `login.program` for
  those in `programs`, `login.program_options` for those in `options` and `login.primary_options` for those in
  `primaries`.
"""

from __future__ import annotations

from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass, field
from typing import Any, cast

from agent_runner.crypto.credential import new_header, seal_credential, verify_credential
from agent_runner.crypto.encoding import body_json
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.ids import uuid7

from ..hubfake import HubFake, Json, Request, User, now_ms_text
from . import onelist

KIND = onelist.FIRST_KIND
SECOND_KIND = onelist.SECOND_KIND
PROGRAM_KIND = SECOND_KIND
KINDS = (KIND, SECOND_KIND)


def _nothing() -> None:
    """No other writer (`Subscriptions.refused_field`)."""


@dataclass
class Subscriptions:
    records: dict[str, Json] = field(default_factory=dict)
    readings: dict[str, Json | None] = field(default_factory=dict)
    older: bool = False
    """A hub before the one list of both providers (module docstring)."""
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
    """Devices that announce `login.program`: they run the second agent program's login (`program.login`), never beside
    a missing login program of the first (`cli_missing`), as the runner."""
    options: set[str] = field(default_factory=set)
    """Devices that announce `login.program_options`: they take the options of that login; one outside `programs` lacks
    its login program."""
    primaries: set[str] = field(default_factory=set)
    """Devices that announce `login.primary_options`: they take the login of a person's primary record by its ID and
    keep the owner's fields of it."""
    keeps_fields: bool = True
    """False: a device of the user would lose a name or note of the first provider's primary record, so the hub refuses
    a write of it that leaves the login alone (`409 conflict`, `device_outdated`)."""
    puts: list[Json] = field(default_factory=list)
    kind_puts: list[Json] = field(default_factory=list)
    """The bodies of `PUT /v1/me/credentials/{kind}`, refused ones too."""
    address_puts: list[Json] = field(default_factory=list)
    """The bodies of `PUT /v1/subscriptions/{id}/addresses`, refused ones too."""
    sealed: dict[str, set[str]] = field(default_factory=dict)
    """Record ID -> the organizations the hub keeps an address of the record for."""
    refuse_addresses: int = 0
    """The request of this number to the route of the addresses is answered `403 forbidden` (0: none)."""
    knows_signature: bool = True
    """False: a hub before `expected_sig`, which refuses the field of a PUT by the ID and points at the body."""
    refused_field: Callable[[], object] = _nothing
    """Runs when such a hub refused that field (another writer, before the tool answers it)."""
    conflicts: int = 0
    """The next PUTs answered `409 version_conflict` regardless."""
    raw_list: Json | None = None
    """An answer of `GET /v1/me/subscriptions` sent as it is (a hub that breaks the contract); in the one list a row
    that names no kind is the first provider's."""
    refuse_delete: bool = False
    refuse_put: bool = False
    """Every PUT is answered `403 forbidden`."""
    renewal_running: bool = False
    """A PUT of a user's primary record with its `use` is answered `409 conflict` (`in_use`)."""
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
    failures: dict[str, Json] = field(default_factory=dict)
    """Record ID -> the `failure` of a record without a reading (ADR-1892 section 6d)."""
    own_addresses: list[Json] | None = None
    """`own_addresses` of `GET /v1/me/subscriptions`, sent as it is; None leaves it out (an older hub)."""
    unlisted: set[str] = field(default_factory=set)
    """Record IDs `subscriptions` leaves out (`agent_hub.subscriptions.outcomes.LISTED`): a record before its first
    measurement, or one of an account nobody names; `own_addresses` names them all the same."""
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


def own_login(  # noqa: PLR0913 - the parts of a seeded record
    hub: HubFake,
    user: User,
    kind: str,
    content: object,
    *,
    record_id: str | None = None,
    reading: Json | None = None,
) -> str:
    """Seed the user's primary login of `kind`, sealed by the user, with its reading; its ID."""
    found = record_id or uuid7()
    fields = new_header(id=found, owner=user.id, kind=kind, version=1, epoch=1, author=user.id, ts=now_ms_text())
    record = seal_credential(user.cred_keys[1], fields, body_json(content), user.identity.sig)
    hub.credentials[(user.id, kind)] = {"record": record, "version": 1}
    state_of(hub).readings[user.id if kind == KIND else found] = reading
    return found


def second(
    hub: HubFake, user: User, content: object, *, record_id: str | None = None, reading: Json | None = None
) -> str:
    """Seed the user's own login of the second provider (`own_login`); its ID."""
    return own_login(hub, user, SECOND_KIND, content, record_id=record_id, reading=reading)


def kind_of(record: Json) -> str:
    """The kind of a stored record; one whose header a test broke is still the first provider's row."""
    return SECOND_KIND if record["header"]["kind"] == SECOND_KIND else KIND


def list_rows(hub: HubFake, user: str) -> list[Json]:
    """The caller's records of both providers in the shape of the one list, each with its `record`, in the hub's order
    (`owner_records`: newest change first, then the ID descending): the fake knows no time of a change, so every record
    of one answer has the same `updated_at` and the IDs decide."""
    found = state_of(hub)
    listed = []
    primary, second = hub.credentials.get((user, KIND)), hub.credentials.get((user, SECOND_KIND))
    if primary is not None:
        listed.append((primary["record"], True, found.readings.get(user)))
    if second is not None:
        listed.append((second["record"], True, found.readings.get(second["record"]["header"]["id"])))
    for record_id, row in found.records.items():
        if row["owner_id"] == user:
            listed.append((row["record"], False, found.readings.get(record_id)))
    listed.sort(key=lambda item: str(item[0]["header"]["id"]), reverse=True)
    changed = now_ms_text()
    return [
        {
            **onelist.SHAPE,
            "id": record["header"]["id"],
            "kind": kind_of(record),
            "provider": "openai" if kind_of(record) == SECOND_KIND else "claude",
            "owner_id": user,
            "primary": primary,
            "version": record["header"]["version"],
            "epoch": record["header"]["epoch"],
            "created_at": changed,
            "updated_at": changed,
            "reading": reading,
            "failure": found.failures.get(record["header"]["id"]),
            "duplicate": record["header"]["id"] in found.duplicates,
            "need": found.needs.get(record["header"]["id"]),
            "record": record,
        }
        for record, primary, reading in listed
    ]


BEFORE = ("id", "owner_id", "primary", "version", "epoch", "created_at", "updated_at", "reading", "duplicate", "need")
"""The fields of a row of the first provider in the answer of before."""


def summary_form(answer: Json) -> Json:
    """An answer of `GET /v1/me/subscriptions/summary` as `list=one` gives it: the source of an own record is `record`,
    whatever its provider."""
    answer = deepcopy(answer)
    for name in ("general", "fable"):
        for row in (answer.get(name) or {}).get("subscriptions", []):
            if isinstance(row, dict) and row.get("source") == "program":
                row["source"] = "record"
                row.pop("program", None)
    return answer


def install(hub: HubFake) -> None:  # noqa: PLR0915
    found = state_of(hub)

    def rows(user: str) -> list[Json]:
        """The records the hub serves by their ID."""
        return [row for row in list_rows(hub, user) if not found.older or row["kind"] == KIND]

    def own(user: str, record_id: str) -> Json | None:
        return next((row for row in rows(user) if row["id"] == record_id), None)

    def listing(request: Request, body: Any) -> tuple[int, Any]:
        one = request.query.get("list") == "one"
        if one and found.older:
            return 400, {"error": "request_invalid"}
        if found.raw_list is not None:
            raw = found.raw_list["subscriptions"]
            named = [onelist.first(row) for row in raw] if one and isinstance(raw, list) else raw
            return 200, {**found.raw_list, "subscriptions": named}
        named_rows = [row for row in rows(cast(str, request.user)) if row["id"] not in found.unlisted]
        found_rows = [row for row in named_rows if one or row["kind"] == KIND]
        shape = [name for name in found_rows[0] if name != "record"] if one and found_rows else BEFORE
        answer: Json = {"subscriptions": [{name: row[name] for name in shape} for row in found_rows]}
        if found.shared is not None:
            answer["shared"] = found.shared
        if found.own_addresses is not None:
            answer["own_addresses"] = found.own_addresses
        return 200, answer

    def get(request: Request, body: Any, record_id: str) -> tuple[int, Any]:
        row = own(cast(str, request.user), record_id)
        if row is None:
            return 404, {"error": "not_found"}
        return 200, {"owner_id": row["owner_id"], "primary": row["primary"], "record": row["record"]}

    def put(request: Request, body: Json, record_id: str) -> tuple[int, Any]:  # noqa: PLR0911
        user = hub.users[cast(str, request.user)]
        found.puts.append(body)
        if not found.knows_signature and "expected_sig" in body:
            found.refused_field()
            return 400, {"error": "request_invalid", "detail": {"pointers": [""]}}
        if found.refuse_put:
            return 403, {"error": "forbidden"}
        if found.conflicts:
            found.conflicts -= 1
            return 409, {"error": "version_conflict", "detail": {"expected": 0}}
        row = own(user.id, record_id)
        if row is not None and row["primary"] and "use" not in body:
            return 403, {"error": "forbidden"}
        if row is not None and row["primary"] and found.renewal_running:
            return 409, {"error": "conflict", "detail": {"reason": "in_use"}}
        record = body["record"]
        header = record["header"]
        key = user.identity.sig_public() if header["author"] == user.id else hub.agents[header["author"]].sig
        try:
            checked = verify_credential(record, key)
        except CryptoError:
            return 400, {"error": "signature_invalid"}
        if (checked["owner"], checked["id"]) != (user.id, record_id) or checked["kind"] not in KINDS:
            return 400, {"error": "header_invalid"}
        if checked["epoch"] != user.cred_epoch:
            return 409, {"error": "epoch_stale"}
        version = 0 if row is None else int(row["version"])
        stored = found.records.get(record_id)
        if stored is not None and stored["record"] == record:
            # the identical record again (a resend whose first answer was lost) is answered as unchanged, as in the
            # hub (`agent_hub.credentials.records`)
            return 200, {"version": version}
        sig = None if row is None else row["record"]["sig"]
        if (body["expected_version"], body.get("expected_sig", sig)) != (version, sig):
            return 409, {"error": "version_conflict", "detail": {"expected": version}}
        if version == 0 and (body.get("address") or {}).get("epoch") != checked["epoch"]:
            detail = {"pointers": ["/address"], "reason": "address_required"}
            return 400, {"error": "request_invalid", "detail": detail}
        found.records[record_id] = {"owner_id": user.id, "record": record}
        kept: set[str] = set() if "address" in body else found.sealed.get(record_id, set())
        found.sealed[record_id] = kept | {item["org_id"] for item in body.get("addresses", [])}
        if row is not None and row["primary"]:  # its owner chose its use: it is a record like any other from now on
            del hub.credentials[(user.id, row["kind"])]
        return 200, {"version": checked["version"]}

    def put_addresses(request: Request, body: Json, record_id: str) -> tuple[int, Any]:
        found.address_puts.append(body)
        if len(found.address_puts) == found.refuse_addresses:
            return 403, {"error": "forbidden"}
        row = own(cast(str, request.user), record_id)
        if row is None:
            return 404, {"error": "not_found"}
        if len(body["addresses"]) > 50:  # `agent_hub.subscriptions.addresses.MAX_WRITE`
            return 400, {"error": "request_invalid", "detail": {"pointers": ["/addresses"]}}
        if (body["version"], body["sig"]) != (row["version"], row["record"]["sig"]):
            return 409, {"error": "version_conflict"}
        orgs = {item["org_id"] for item in body["addresses"]}
        found.sealed[record_id] = found.sealed.get(record_id, set()) | orgs
        return 200, {"written": len(orgs), "unchanged": 0}

    def delete(request: Request, body: Any, record_id: str) -> tuple[int, Any]:
        user = cast(str, request.user)
        row = own(user, record_id)
        if found.refuse_delete:
            return 403, {"error": "forbidden"}
        if row is None:
            return 404, {"error": "not_found"}
        if row["primary"]:
            hub.credentials.pop((user, row["kind"]))
        else:
            del found.records[record_id]
        return 200, {} if found.older else {"kind": row["kind"]}

    original_kind_put = hub.r_credential_put

    def kind_put(request: Request, body: Json, kind: str) -> tuple[int, Any]:
        found.kind_puts.append(body)
        if found.older and body.keys() & {"same_login", "expected_sig"}:
            return 400, {"error": "request_invalid", "detail": {"pointers": [""]}}
        if not found.keeps_fields and kind == KIND and body.get("same_login") is True:
            return 409, {"error": "conflict", "detail": {"reason": "device_outdated"}}
        hub.address_rule = not found.older
        return original_kind_put(request, body, kind)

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
                        else ["login.cli_missing", "subscriptions.addresses"]
                        if device in found.cli_missing
                        else ["subscriptions", "subscriptions.addresses"]
                    )
                    if device in found.parallel and device not in found.cli_missing:
                        row["features"].append("subscriptions.parallel")
                    if device in found.screens:
                        row["features"].append("vnc")
                    if device in found.programs and device not in found.cli_missing:
                        row["features"].append("login.program")
                    if device in found.options:
                        row["features"].append("login.program_options")
                    if device in found.primaries:
                        row["features"].append("login.primary_options")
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
        one = query.pop("list", None) == "one"
        if one and found.older:
            return 400, {"error": "request_invalid"}
        found.summary_queries.append(query)
        if found.summary_orders:
            return 200, {"at": now_ms_text(), "general": None, "fable": None, "order": found.summary_orders.pop(0)}
        empty = {"at": now_ms_text(), "general": empty_variant(query), "fable": empty_variant(query)}
        answer = found.summary_pages.get(query.get("cursor", ""), found.summary)
        if answer is None:
            return 200, empty
        return 200, summary_form(answer) if one else answer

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

    hub.override("r_credential_put", kind_put)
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
    hub.add_route("PUT", path + "/addresses", put_addresses)
    hub.add_route("DELETE", path, delete)
