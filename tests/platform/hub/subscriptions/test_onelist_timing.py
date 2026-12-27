"""U-HUB-subscriptions (timing, rule E-87, ADR-1191 sections 2 and 6; PR-3381): what a person reads of the own
subscriptions of both providers answers within 100 ms for every single call, and so does every statement, while the
person holds as many as the contract takes: `MAX_SUBSCRIPTIONS` of the first provider, as many further ones of the
second and its primary one, 401 records. An organization's one list is measured at the same number by
`test_org_program_manage_timing.py`.

Every subscription has a reading, a need of a login, a use, `HELD` limits that hold and `ENDED` ended ones; behind them
lie the records and limits of other owners of `test_org_program_subscription_timing`. A person cannot store a further
record of the second provider yet (the check `credential_primary_check` of the table), so the test's own database drops
that check for the seed. The form of before is measured beside the one list: it is made of the same reads and must not
get slower.

`_unchecked` measures what a person reads while the hub keeps no signature check of the 401 records, and right after
their author's signing key changed: the list, the figures, the tile "Needs a decision" and the use per hour. No request
makes a check then, whatever it answers; only the threads outside the requests do. Marked `timing`: CI runs it without
coverage tracing."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from datetime import timedelta
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from psycopg.types.json import Jsonb

from agent_hub.credentials.records import MAX_SUBSCRIPTIONS
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.models import limits
from agent_hub.monitoring.rollup import bucket_start
from agent_hub.subscriptions import checks, verdict
from tests.platform.hub import statement_budget
from tests.platform.hub.credentials.login_timing import TRIES, status
from tests.platform.hub.credentials.test_device import PROGRAM_LOGIN
from tests.platform.hub.github.support import Studio
from tests.platform.hub.quiet import quiet
from tests.platform.hub.subscriptions import test_org_owned as first_program
from tests.platform.hub.subscriptions.test_org_owned_timing import (
    _header_text,
    _raw,
    _restart_without_warmed_signatures,
)
from tests.platform.hub.subscriptions.test_org_program_manage import _primary, _studio
from tests.platform.hub.subscriptions.test_org_program_manage_timing import (
    _HISTORY,
    _NEEDS,
    _READINGS,
    ENDED,
    Routes,
    _restart,
)
from tests.platform.hub.subscriptions.test_org_program_subscription import KIND, _own
from tests.platform.hub.subscriptions.test_org_program_subscription_timing import (
    _OTHER_LIMITS,
    _OTHER_RECORDS,
    LIMITS,
    RECORDS,
)
from tests.platform.hub.usage.support import window

pytestmark = [pytest.mark.timing, pytest.mark.timeout(900)]

FIRST = first_program.KIND
LISTING, SUMMARY = "/v1/me/subscriptions", "/v1/me/subscriptions/summary"
TILE, HOURS = "/v1/me/attention/summary", "/v1/me/subscriptions/usage/hours"
HELD = 3
"""The limits that hold for every subscription."""
_LIMITS = """
INSERT INTO hub.access_limit (id, access_key, kind, at, until, org_id, session_id, device_id, created_at)
SELECT gen_random_uuid(), c.id::text, 'exhausted', %(now)s - i * interval '1 minute', %(now)s + i * interval '1 hour',
  %(org)s, gen_random_uuid(), %(device)s, %(now)s
FROM hub.credential c, generate_series(1, %(held)s) i WHERE c.owner_id = %(org)s
"""
_USES = """
INSERT INTO hub.subscription_use (credential_id, owner_id, pool, orgs, set_at)
SELECT id, owner_id, false, jsonb_build_array(%(shared)s::text), %(now)s FROM hub.credential
WHERE owner_id = %(org)s AND kind = ANY(%(kinds)s)
"""


def _further(studio: Studio, owner: Any, kind: str) -> list[str]:
    """`MAX_SUBSCRIPTIONS` further records of the person, sealed as a client does, inserted as the hub stores them."""
    now, ids = studio.hub.clock(), []
    body = PROGRAM_LOGIN if kind == KIND else first_program._body()
    for _ in range(MAX_SUBSCRIPTIONS):
        record = studio.desk.record(studio.scene.writer, kind, record_id=str(uuid7()), body=body)
        ids.append(str(record["header"]["id"]))
        owner.execute(
            "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at,"
            " owner_kind, created_at, is_primary) VALUES (%s, %s, %s, 1, 1, %s, %s, %s, %s, 'user', %s, false)",
            (ids[-1], studio.scene.writer.id, kind, _header_text(record), _raw(record["ct"]), _raw(record["sig"]), now,
             now),
        )  # fmt: skip
    return ids


def _volume(studio: Studio, owner: Any, migrated_db: Any, primary: str) -> None:
    now = studio.hub.clock()
    windows = [window("five_hour", 20, format_time(now + timedelta(hours=2)))]
    values = {
        "now": now, "org": studio.scene.writer.id, "kind": KIND, "kinds": [KIND, FIRST], "record": primary,
        "device": studio.scene.device.id, "own": limits.own_key(studio.scene.writer.id, "openai"),
        "windows": Jsonb(windows), "held": HELD, "shared": studio.org,
    }  # fmt: skip
    with owner.transaction():
        for statement in (_READINGS, _NEEDS, _USES, _LIMITS):
            owner.execute(statement, values)
        owner.execute(_HISTORY, {**values, "count": ENDED})
        owner.execute(_OTHER_RECORDS, {**values, "count": RECORDS})
        owner.execute(_OTHER_LIMITS, {**values, "count": LIMITS})
    tables = ("credential", "access_limit", "subscription_quota", "subscription_need", "subscription_use")
    quiet(migrated_db, *(f"hub.{table}" for table in tables))


def _changed_key(patch: pytest.MonkeyPatch) -> None:
    """Every author signs with another key from now on: no kept check is one under that key."""
    key = Ed25519PrivateKey.generate().public_key().public_bytes_raw()
    patch.setattr(verdict, "_author_key", lambda *_args: key)


def _figures(routes: Routes, name: str, writer: Any, params: dict[str, str]) -> Any:
    """The figures of "My subscriptions" as a client reads them, every request measured on its own: the one that leaves
    the order and each one that asks for its answer while the hub's thread makes it."""
    found: list[Any] = []

    def ask(**order: str) -> None:
        answer = writer.browser.get(SUMMARY, params={**params, **order}, extensions={"one_answer": True})
        status(answer, 200)
        found.append(answer.json())

    routes.once(f"{name}: the order", ask)
    until = time.monotonic() + 60
    while "order" in found[-1]:
        assert time.monotonic() < until, "the figures were not made in time"
        time.sleep(0.005)
        routes.once(f"{name}: its answer", lambda order=found[-1]["order"]["id"]: ask(order=order))
    return found[-1]


def _unchecked(studio: Studio, routes: Routes) -> None:
    """The four reads without a kept check and right after a changed key (module docstring), `TRIES` times each, and
    once more while the background thread makes the checks."""
    writer, everyone = studio.scene.writer, 2 * MAX_SUBSCRIPTIONS + 1
    day = {"since": format_time(studio.hub.clock() - timedelta(hours=24)), "partial": "true"}
    # the checks missing from each answer: the hours judge the first provider's records alone (`hours.listed`)
    reads: list[tuple[str, dict[str, str], int]] = [
        (LISTING, {}, 0), (LISTING, {"list": "one"}, 0), (TILE, {}, everyone), (HOURS, day, MAX_SUBSCRIPTIONS),
    ]  # fmt: skip
    checking: list[str] = []
    real = verdict.verify_stored

    def named(*parts: Any) -> Any:
        checking.append(threading.current_thread().name.rpartition("_")[0])
        return real(*parts)

    def restarted(_patch: pytest.MonkeyPatch) -> None:
        _restart_without_warmed_signatures()

    cases: list[tuple[str, Callable[[pytest.MonkeyPatch], None]]] = [
        ("no kept check", restarted), ("right after a changed key", _changed_key),
    ]  # fmt: skip
    for case, begin in cases:
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(verdict, "verify_stored", named)
            for path, params, missing in reads:
                name = f"GET {path}{'?list=one' if 'list' in params else ''}"
                answers: list[Any] = []

                def call(p: str = path, q: dict[str, str] = params, into: list[Any] = answers) -> None:
                    answer = writer.browser.get(p, params=q)
                    status(answer, 200)
                    into.append(answer.json())

                for _ in range(TRIES):
                    checking.clear()
                    begin(patch)
                    routes.once(f"{name} ({case})", call)
                    assert answers[-1].get("unchecked", 0) == missing
                    routes.once(f"{name} ({case}, while the checks are made)", call)
                    checks.wait()
                    assert checking == ["subscriptions-check"] * missing
                    call()
                    assert "unchecked" not in answers[-1]
            for form in ({}, {"list": "one"}):
                for _ in range(TRIES):
                    checking.clear()
                    begin(patch)
                    shown = f"GET {SUMMARY}{'?list=one' if form else ''} ({case})"
                    rows = _figures(routes, shown, writer, form)["general"]["subscriptions"]
                    assert checking == ["agent-hub-summary"] * everyone
                    judged = verdict.UNVERIFIABLE if begin is _changed_key else verdict.VERIFIED
                    assert [row["verdict"] for row in rows] == [judged] * everyone


def test_a_persons_subscriptions_of_both_providers_answer_within_100_ms(
    desk: Any, owner: Any, migrated_db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    studio = _studio(desk)
    writer = studio.scene.writer
    # the organization's own primary record is the one the records of other owners are copied from
    pattern = _primary(studio)
    primary = _own(studio, writer)
    with statement_budget.fixture_setup("401 records of a person"):
        owner.execute("ALTER TABLE hub.credential DROP CONSTRAINT credential_primary_check")
        first, second = _further(studio, owner, FIRST), _further(studio, owner, KIND)
        _volume(studio, owner, migrated_db, pattern)
    held = {primary, *first, *second}
    routes = Routes(desk, monkeypatch)
    start = bucket_start(studio.hub.clock())
    course = {
        "since": format_time(start - timedelta(hours=24)),
        "until": format_time(start + timedelta(minutes=5)),
        "step": "300",
        "ahead": "86400",
        "variant": "general",
    }
    calls: list[tuple[str, str, dict[str, str]]] = [
        (f"GET {path}{name}", path, {**params, **form})
        for path, name, params in (
            (LISTING, "", {}),
            (SUMMARY, "", {}),
            (SUMMARY, " (24 h course)", course),
        )
        for form in ({}, {"list": "one"})
    ]
    for name, path, params in calls:
        shown = f"{name}{' ?list=one' if 'list' in params else ''}"

        def call(p: str = path, q: dict[str, str] = params) -> None:
            status(writer.browser.get(p, params=q), 200)

        _restart(studio)
        routes.once(f"{shown} (first call after a restart)", call)
        routes.tries(shown, call)
    _unchecked(studio, routes)
    _restart(studio)
    rows = writer.browser.get(LISTING, params={"list": "one"}).json()["subscriptions"]
    assert {row["id"] for row in rows} == held
    assert all(row["reading"] is not None and row["need"] is not None for row in rows)
    assert all(len(row["limits"]) == 1 for row in rows if row["id"] != primary)
    counted = writer.browser.get(SUMMARY, params={"list": "one"}).json()["general"]["subscriptions"]
    assert {row["key"] for row in counted if row["source"] == "record"} == held
    for name, record_id in (("primary", primary), ("second provider", second[0]), ("first provider", first[0])):
        path = f"/v1/subscriptions/{record_id}"
        routes.tries(f"GET /v1/subscriptions/{{id}} ({name})", lambda p=path: status(writer.browser.get(p), 200))
        routes.tries(
            f"GET /v1/subscriptions/{{id}}/limits ({name})",
            lambda p=path: status(writer.browser.get(f"{p}/limits"), 200),
        )
    for name, ids in (("second provider", second), ("first provider", first)):
        for record_id in ids[1 : 1 + TRIES]:
            routes.once(
                f"DELETE /v1/subscriptions/{{id}} ({name})",
                lambda i=record_id: status(writer.browser.delete(f"/v1/subscriptions/{i}"), 200),
            )
    routes.once(
        "DELETE /v1/subscriptions/{id} (primary)",
        lambda: status(writer.browser.delete(f"/v1/subscriptions/{primary}"), 200),
    )
    routes.check()
