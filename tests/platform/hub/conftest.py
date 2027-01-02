"""Fixtures of the hub suites (docs/platform/spec/07-testing.md section 1, 02-data-model.md section 6).

Every database test gets its own database `t_hub_<hex>` on the server of AGENT_HUB_TEST_POSTGRES (a superuser
connection string of a throwaway PostgreSQL >= 16), owned by a fresh owner role, with a fresh writer role; both are
dropped at the end. A missing variable fails the test, it never skips (pattern of the legacy tests/conftest.py). A
migrated database (`migrated_db`) is a copy of a template that `run_migrate` migrated once per test process, with the
owner and writer roles of that template (`template_copy`).
The app, key and client fixtures (HUB-02) follow the database fixtures.
"""

from __future__ import annotations

import atexit
import contextlib
import dataclasses
import itertools
import json
import os
import re
import secrets
import shutil
import tempfile
import threading
import time
import uuid
import warnings
from collections import Counter
from collections.abc import Callable, Generator, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from functools import cache
from threading import local as thread_state
from typing import Any

import httpx
import psycopg
import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from fastapi import FastAPI
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from agent_core.record.connection import parse_connection_string
from agent_core.signing import b64url_decode, b64url_encode, format_time, request_text, response_text, sha256_hex
from agent_hub import github_echo
from agent_hub.app import create_app
from agent_hub.auth.keys import (
    DEVICE_PREFIX,
    SESSION_PREFIX,
    KeyContext,
    KeyResolver,
    Principal,
    ResolvedKey,
    ed25519_verifier,
    session_verifier,
)
from agent_hub.automerge import hubdecide, review_columns, selfmerge
from agent_hub.automerge.rules import policy
from agent_hub.capacity import later as work_starts
from agent_hub.capacity import starts
from agent_hub.config import HubConfig, load_config
from agent_hub.db.migrate import OWNER_VARIABLE, WRITER_VARIABLE, run_migrate
from agent_hub.db.pool import open_pool, transaction
from agent_hub.device import runner_version
from agent_hub.errors import HubError
from agent_hub.features import Switches
from agent_hub.http import timing
from agent_hub.http.writelog import UNAUDITED
from agent_hub.models import access, names
from agent_hub.platform import fleet_store
from agent_hub.registry import KEY_RESOLVERS, merge_mappings
from agent_hub.scheduler import load as scheduler_load
from agent_hub.scheduler import occupancy as scheduler_occupancy
from agent_hub.scheduler import reach
from tests.platform.conftest import hard_limit
from tests.platform.contracts.harness import CONTRACTS, Contracts
from tests.platform.hub import hub_start, io_figures, resting_sessions, statement_budget, subscription_addresses
from tests.platform.hub.contract_checks import held
from tests.platform.hub.scheduler_hold import SCHEDULER_HELD
from tests.platform.hub.seeding import storing

with warnings.catch_warnings():
    # Starlette asks for `httpx2`; the platform extras pin httpx (00-overview.md section 4).
    warnings.filterwarnings("ignore", message="Using `httpx` with `starlette.testclient`")
    from starlette.testclient import TestClient

TEST_POSTGRES = "AGENT_HUB_TEST_POSTGRES"
CURRENT_RUNNER_FEATURES = ["log.trust", "log.agents_alongside", "log.agent_access", "capacity.move", "log.capacity"]
"""What a device of the tests announces unless a test says otherwise: the runner of this release verifies `trust`
(ADR-082 section 9.1 as amended), agents added `alongside` (ADR-432) and their kind of access (ADR-4880), so an
organization with devices accepts them, takes part in the moves of ADR-631 (`capacity.move`, ADR-1284 decision 6) and
verifies a certification with three counters (`log.capacity`, contracts/changes/VM-SLOTS.md)."""
CURRENT_RUNNER_VERSION = max(runner_version.MINIMUM, policy.GATE_WORK_MINIMUM)
"""The runner version a device of the tests runs unless a test says otherwise: one that meets the minimum of the hub
(KONZEPT E-89) and gets gate work (`policy.GATE_WORK_MINIMUM`, ADR-1932 amendment of 2026-12-22); a test of either rule
sets another one."""
MIN_SERVER_VERSION = 160000
LOOPBACK_HOSTS = frozenset({"localhost", "::1"})
ROLE_ATTRIBUTES = sql.SQL("LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS")
FIXED_NOW = datetime(2026, 11, 21, 12, 0, 0, 123000, tzinfo=UTC)


def admin_params() -> dict[str, Any]:
    """The superuser's connection parameters; fails, never skips, without the variable."""
    value = os.environ.get(TEST_POSTGRES)
    if not value:
        pytest.fail(
            f"{TEST_POSTGRES} is not set: the hub tests need the connection string of a superuser on a "
            "throwaway local PostgreSQL 16 or later (docs/platform/runbooks/local-development-and-tests.md)",
            pytrace=False,
        )
    params = conninfo_to_dict(value)
    if not params.get("host") or str(params["host"]).startswith("/"):
        pytest.fail(f"{TEST_POSTGRES} must name a TCP host", pytrace=False)
    return params


@dataclass(frozen=True)
class HubDatabase:
    """A fresh database of one test with its owner and writer roles: its own (`own_database`) or those of the process's
    shared template (`template_copy`)."""

    admin_params: dict[str, Any] = field(repr=False)
    name: str
    owner_role: str
    writer_role: str
    owner_password: str = field(repr=False)
    writer_password: str = field(repr=False)
    host: str
    port: int

    def url(self, role: str, password: str, *, database: str | None = None) -> str:
        """A connection string in the strict form of `agent_core.record.connection`."""
        host = f"[{self.host}]" if ":" in self.host else self.host
        loopback = self.host in LOOPBACK_HOSTS or self.host.startswith("127.")
        sslmode = "disable" if loopback else "require"
        return f"postgresql://{role}:{password}@{host}:{self.port}/{database or self.name}?sslmode={sslmode}"

    @property
    def owner_url(self) -> str:
        return self.url(self.owner_role, self.owner_password)

    @property
    def writer_url(self) -> str:
        return self.url(self.writer_role, self.writer_password)

    def migrate_env(self) -> dict[str, str]:
        return {OWNER_VARIABLE: self.owner_url, WRITER_VARIABLE: self.writer_url}

    def admin(self, *, autocommit: bool = True) -> psycopg.Connection[Any]:
        """A superuser connection to this database."""
        return psycopg.connect(**{**self.admin_params, "dbname": self.name}, autocommit=autocommit)

    def connect(self, role: str, *, autocommit: bool = False) -> psycopg.Connection[Any]:
        """A connection as `owner` or `writer`, in UTC."""
        password = self.owner_password if role == self.owner_role else self.writer_password
        connection = psycopg.connect(
            host=self.host,
            port=self.port,
            dbname=self.name,
            user=role,
            password=password,
            options="-c TimeZone=UTC",
            autocommit=autocommit,
        )
        return connection

    def secret_values(self) -> tuple[str, ...]:
        """Values that must never appear in printed output."""
        return (self.owner_password, self.writer_password, self.owner_url, self.writer_url)


def create_role(admin: psycopg.Connection[Any], role: str, password: str) -> None:
    admin.execute(
        sql.SQL("CREATE ROLE {} {} PASSWORD {}").format(sql.Identifier(role), ROLE_ATTRIBUTES, sql.Literal(password))
    )


def drop_database(admin: psycopg.Connection[Any], name: str, roles: tuple[str, ...]) -> None:
    admin.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name)))
    for role in roles:
        admin.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(role)))


def unaudited_since(before: Counter[str]) -> dict[str, int]:
    """The successful writes without an audit row of their own since `before` (a copy of `UNAUDITED`); the routes the
    pipeline tests declare for themselves (`/v1/test/...`) are no product routes."""
    return {key: count for key, count in (UNAUDITED - before).items() if " /v1/test/" not in key}


@pytest.fixture(autouse=True)
def echo_of_own_writes() -> Iterator[None]:
    """The echo of the hub's own writes (`agent_hub.github_echo.ECHO`, ADR-2032 S1b) is one object of the process, which
    a relay's pass switches on with the test feature file: every test starts and ends with it off, so no figure of one
    test reaches another."""
    github_echo.ECHO.switch(False)
    clock = github_echo.ECHO.clock
    yield
    github_echo.ECHO.switch(False)
    github_echo.ECHO.clock = clock


@pytest.fixture(autouse=True)
def owners_cursor_at_the_start() -> Iterator[None]:
    """The cursors of the hub's own passes over the finished pull requests (`hubdecide._FINISHED_AFTER`) and over the
    pull requests of its merge owners (`hubdecide._UNLINKED_AFTER`, `_UNLINKED_FIRST`) are memory of the process: every
    test starts and ends with them at the start, so no window of one test hides a pull request of another. The waiting
    list of the link path (`hubdecide.WAITING`), the pull requests whose links wait to be named (`hubdecide._UNNAMED`)
    and the marks of pull requests without an entry (`hubdecide._GONE`) are such memory too: every test starts and ends
    with them empty."""
    hubdecide._FINISHED_AFTER.clear()
    hubdecide._UNLINKED_AFTER.clear()
    hubdecide._UNLINKED_FIRST.clear()
    hubdecide.WAITING.clear()
    hubdecide._UNNAMED.clear()
    hubdecide._GONE.clear()
    hubdecide._GONE_FLOOR[0] = 0
    yield
    hubdecide._FINISHED_AFTER.clear()
    hubdecide._UNLINKED_AFTER.clear()
    hubdecide._UNLINKED_FIRST.clear()
    hubdecide.WAITING.clear()
    hubdecide._UNNAMED.clear()
    hubdecide._GONE.clear()
    hubdecide._GONE_FLOOR[0] = 0


@pytest.fixture(autouse=True)
def waits_at_the_release(monkeypatch: pytest.MonkeyPatch) -> None:
    """The hub suites check a session's wait against the release it waits for: the offset that spreads the waits of
    the sessions of one account past the release (`agent_hub.models.access.spread`, 2026-12-14) is 0 here. Its own
    tests set the real bound again (`tests/platform/hub/models/test_access_none.py`)."""
    monkeypatch.setattr(access, "SPREAD", timedelta(0))


WORK_START_TRY = scheduler_occupancy.try_alone
"""The hub's own try of the placement lock by a work start (`agent_hub.capacity.starts.judge_start`), which never
waits."""
WORK_START_DISPATCH = starts.dispatch
WORK_START_LEFT = work_starts.left
"""The hub's own answer to a work start that is to be judged: it leaves the judgement to the worker."""


@pytest.fixture(autouse=True)
def work_starts_judged_in_their_request() -> Iterator[None]:
    """The hub suites read the judgement of a work start in the answer to its request. The hub itself never judges there
    (V23 of the hub call inventory): its worker makes the judgement after the answer, by the same `starts.judge_start`,
    and the next poll tells it. Here that call stands in the request, in place of `later.left`, and waits for the
    placement lock (`occupancy.TRY_WAIT_MS`, within the maximum of every statement), so a background writer of the test
    hub that holds the lock for a moment leaves no judgement to the worker. The tests of a held lock use
    `work_start_tries`, those of the hub's own answers and of their time `work_starts_left`."""
    asked = thread_state()

    def waits(db: Any) -> bool:
        if not WORK_START_TRY(db):
            db.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (scheduler_occupancy.LOCK,))
        return True

    def dispatch(db: Any, device: Any, req: Any, now: datetime, online: int, **options: Any) -> dict[str, Any]:
        asked.online, asked.effects = online, options["effects"]
        try:
            return WORK_START_DISPATCH(db, device, req, now, online, **options)
        finally:
            del asked.online, asked.effects

    def left(db: Any, device: Any, req: Any, now: datetime, **options: Any) -> dict[str, Any]:
        if hasattr(asked, "online"):  # else a test calls it itself
            key = (req.session_id, req.ticket, device, req.kind)
            with contextlib.suppress(starts.Held):
                return starts.judge_start(db, device, req, now, asked.online, effects=asked.effects, key=key, **options)
        return WORK_START_LEFT(db, device, req, now, **options)

    with pytest.MonkeyPatch.context() as patched:  # its own: a test may undo the ones it made
        patched.setattr(scheduler_occupancy, "try_alone", waits)
        patched.setattr(starts, "dispatch", dispatch)
        patched.setattr(work_starts, "left", left)
        yield


@pytest.fixture
def work_start_tries(work_starts_judged_in_their_request: None) -> Iterator[None]:
    """The hub's own try again (`WORK_START_TRY`), for the tests of a held placement lock: the judgement that met it is
    left to the worker, as every one is in the running hub."""
    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(scheduler_occupancy, "try_alone", WORK_START_TRY)
        yield


@pytest.fixture
def work_starts_left(work_start_tries: None) -> Iterator[None]:
    """The running hub's own path: no request judges its start, the worker does after the answer."""
    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(starts, "dispatch", WORK_START_DISPATCH)
        patched.setattr(work_starts, "left", WORK_START_LEFT)
        yield


_IO_STARTED = pytest.StashKey["io_figures.Snapshot | None"]()
_IO_DEADLINE = pytest.StashKey[float]()
IO_TEARDOWN_SECONDS = io_figures.POLL_SECONDS + io_figures.SNAPSHOT_SECONDS + 10.0
"""What the flush wait of a timing test's io figures leaves of its hard limit: the longest the wait runs past its end
(one poll, `io_figures.SNAPSHOT_SECONDS`) and 10 s for the test's teardown."""


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_protocol(item: pytest.Item) -> Generator[None, None, None]:
    """A test marked `timing` keeps when its hard limit (pytest-timeout, `hard_limit` of `tests/platform/conftest.py`)
    ends, less `IO_TEARDOWN_SECONDS`: the flush wait of its io figures starts no new reading after it, so the wait never
    lets the signal fire inside `pytest_runtest_makereport`, where it would end the run without the test's report (a
    call that fails in the last `IO_TEARDOWN_SECONDS` still takes its one reading, of at most
    `io_figures.SNAPSHOT_SECONDS`, as before this wait)."""
    limit = hard_limit(item)
    if limit > 0 and item.get_closest_marker("timing") is not None:
        item.stash[_IO_DEADLINE] = time.monotonic() + limit - IO_TEARDOWN_SECONDS
    yield


@pytest.fixture(autouse=True)
def io_figures_of_a_timing_test(request: pytest.FixtureRequest) -> None:
    """A test marked `timing` keeps the server's WAL, I/O and checkpoint counters at its start; its report carries
    the figures of its measurement (`pytest_runtest_makereport` below, `tests/platform/hub/io_figures.py`). Every other
    test reads nothing."""
    if request.node.get_closest_marker("timing") is not None:
        request.node.stash[_IO_STARTED] = io_figures.begin()


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item: pytest.Item, call: pytest.CallInfo[None]) -> Generator[None, Any, None]:
    """The report of a timing test's call carries the section `io figures` (pytest prints it with a failure), so a
    slow call can be matched with a slow flush of the machine's disk; for a failed call its end waits until the server's
    backends flushed their counters (`io_figures.report`), within the time left before its hard limit
    (`pytest_runtest_protocol` above)."""
    outcome = yield
    if call.when != "call" or _IO_STARTED not in item.stash:
        return
    result = outcome.get_result()
    deadline = item.stash.get(_IO_DEADLINE, None)
    within = None if deadline is None else deadline - time.monotonic()
    found = io_figures.report(item.stash[_IO_STARTED], failed=result.failed, within=within)
    if found is not None:
        result.sections.append(("io figures", found))


@pytest.fixture(autouse=True)
def every_write_audited() -> Iterator[None]:
    """ADR-063 section 1: a successful write whose route left no audit row of its own (outside
    `agent_hub.audit.generic_routes.GENERIC` and the handler's `unchanged()`) fails the test that made it - so a new
    route without its own audit fails the suite the first time its success path is tested."""
    before = Counter(UNAUDITED)
    yield
    added = unaudited_since(before)
    if added:
        pytest.fail(f"successful writes left no audit row of their own (ADR-063 section 1): {sorted(added)}")


@pytest.fixture
def unsigned_records(monkeypatch: pytest.MonkeyPatch) -> None:
    """The subscription records a test inserts by SQL carry no signature, so none verifies: with this fixture the
    placement (`agent_hub.scheduler.reach`) counts them all the same, for tests of what it does with a record that
    counts. The hub's verdict is still asked, so a timing test measures it as well. That a record without a verified
    signature does not count is tested with signed ones (`tests/platform/hub/models/test_session_types.py`)."""
    verified = reach._verified

    def every(connection: Any, records: Any, walk: Any, platform: Any) -> list[Any]:
        verified(connection, records, walk, platform)
        return list(records)

    monkeypatch.setattr(reach, "_verified", every)


@pytest.fixture
def slow_statements(request: pytest.FixtureRequest) -> statement_budget.SlowStatements:
    """The collector of the running test (`statement_budget.Plugin`, registered by `tests/platform/conftest.py` for
    every platform test: a hub statement over the maximum in a test is named, and fails it in a measuring run of the
    response times), for a test of the timing machinery that
    makes a statement slow on purpose and takes exactly that record (`SlowStatements.take`); refused in every other
    test file (`statement_budget.TAKERS`)."""
    item: pytest.Item = request.node
    if not statement_budget.taker(item):
        pytest.fail("slow_statements is only for the tests of the timing machinery (statement_budget.TAKERS)")
    return item.stash[statement_budget.COLLECTOR]


@contextmanager
def own_database(*, empty: bool) -> Iterator[HubDatabase]:
    """A database name with a fresh owner role and a fresh writer role; all dropped at the end. With `empty` the
    database is there and empty, else its user makes it (`copy_template`): a database made only to be dropped again
    cost every test a checkpoint of the whole server, which stalled the commits of the other workers (F-PR2306)."""
    params = admin_params()
    suffix = secrets.token_hex(6)
    host = str(params["host"])
    database = HubDatabase(
        admin_params=params,
        name=f"t_hub_{suffix}",
        owner_role=f"t_hub_owner_{suffix}",
        writer_role=f"t_hub_writer_{suffix}",
        owner_password=secrets.token_hex(32),
        writer_password=secrets.token_hex(32),
        host=host,
        port=int(params.get("port") or 5432),
    )
    try:
        with psycopg.connect(**params, autocommit=True) as admin:
            if admin.info.server_version < MIN_SERVER_VERSION:
                pytest.fail("the hub tests need PostgreSQL 16 or later", pytrace=False)
            create_role(admin, database.owner_role, database.owner_password)
            create_role(admin, database.writer_role, database.writer_password)
            if empty:
                admin.execute(
                    sql.SQL("CREATE DATABASE {} OWNER {}").format(
                        sql.Identifier(database.name), sql.Identifier(database.owner_role)
                    )
                )
        yield database
    finally:
        with psycopg.connect(**params, autocommit=True) as admin:
            drop_database(admin, database.name, (database.writer_role, database.owner_role))


@pytest.fixture
def hub_db() -> Iterator[HubDatabase]:
    """An empty database owned by a fresh owner role, and a fresh writer role; all dropped at the end."""
    with own_database(empty=True) as database:
        yield database


@dataclass(frozen=True)
class MigratedTemplate:
    """The database of one test process that `run_migrate` migrated once, with the owner and writer roles it ran for;
    `migrated_db` copies it instead of applying every migration again for each test."""

    name: str
    owner_role: str
    writer_role: str
    grants: sql.SQL
    """The writer's privileges on the template's objects as one script of GRANT statements whose grantee is the
    placeholder `{writer}` (`writer_grants`)."""
    database: HubDatabase
    """The template's own database with the passwords of its roles (`template_copy`)."""


# The privileges of a writer on the objects of the database, one row per privilege: the privilege (a column privilege
# with its column), the object and whether it may be granted on; relations, sequences, columns, schemas, functions and
# procedures, types (the forms the migrations grant).
_WRITER_PRIVILEGES = """
SELECT a.privilege_type, CASE WHEN c.relkind = 'S' THEN 'SEQUENCE ' ELSE 'TABLE ' END || c.oid::regclass::text,
       a.is_grantable
FROM pg_catalog.pg_class c, pg_catalog.aclexplode(c.relacl) a
WHERE a.grantee = %(role)s::regrole
UNION ALL
SELECT a.privilege_type || ' (' || pg_catalog.quote_ident(t.attname) || ')', 'TABLE ' || t.attrelid::regclass::text,
       a.is_grantable
FROM pg_catalog.pg_attribute t, pg_catalog.aclexplode(t.attacl) a
WHERE a.grantee = %(role)s::regrole
UNION ALL
SELECT a.privilege_type, 'SCHEMA ' || pg_catalog.quote_ident(n.nspname), a.is_grantable
FROM pg_catalog.pg_namespace n, pg_catalog.aclexplode(n.nspacl) a
WHERE a.grantee = %(role)s::regrole
UNION ALL
SELECT a.privilege_type, CASE WHEN p.prokind = 'p' THEN 'PROCEDURE ' ELSE 'FUNCTION ' END || p.oid::regprocedure::text,
       a.is_grantable
FROM pg_catalog.pg_proc p, pg_catalog.aclexplode(p.proacl) a
WHERE a.grantee = %(role)s::regrole
UNION ALL
SELECT a.privilege_type, 'TYPE ' || y.oid::regtype::text, a.is_grantable
FROM pg_catalog.pg_type y, pg_catalog.aclexplode(y.typacl) a
WHERE a.grantee = %(role)s::regrole
"""


def writer_grants(admin: psycopg.Connection[Any], role: str) -> sql.SQL:
    """The privileges of `role` in the database of `admin` as one script of GRANT statements, one per object and grant
    option, whose grantee is the placeholder `{writer}` (one round trip for a copy instead of one per privilege). The
    privilege and object texts come from the catalog (`privilege_type`, `regclass`, `regprocedure`, `regtype`, quoted
    identifiers); braces in them are escaped for `format`."""
    objects: dict[tuple[str, bool], list[str]] = {}
    for privilege, target, grantable in admin.execute(_WRITER_PRIVILEGES, {"role": role}).fetchall():
        objects.setdefault((target, grantable), []).append(privilege)

    def literal(text: str) -> str:
        return text.replace("{", "{{").replace("}", "}}")

    script = "".join(
        f"GRANT {literal(', '.join(sorted(privileges)))} ON {literal(target)} TO {{writer}}"
        f"{' WITH GRANT OPTION' if grantable else ''};\n"
        for (target, grantable), privileges in sorted(objects.items())
    )
    return sql.SQL(script)


def make_template(params: dict[str, Any]) -> tuple[HubDatabase, MigratedTemplate]:
    """A fresh database migrated by `run_migrate`, handed to the superuser and closed for connections, so it can be
    copied (CREATE DATABASE ... TEMPLATE) and a copy's REASSIGN OWNED never touches the template itself."""
    suffix = secrets.token_hex(6)
    database = HubDatabase(
        admin_params=params,
        name=f"t_hub_template_{suffix}",
        owner_role=f"t_hub_template_owner_{suffix}",
        writer_role=f"t_hub_template_writer_{suffix}",
        owner_password=secrets.token_hex(32),
        writer_password=secrets.token_hex(32),
        host=str(params["host"]),
        port=int(params.get("port") or 5432),
    )
    with psycopg.connect(**params, autocommit=True) as admin:
        if admin.info.server_version < MIN_SERVER_VERSION:
            pytest.fail("the hub tests need PostgreSQL 16 or later", pytrace=False)
        create_role(admin, database.owner_role, database.owner_password)
        create_role(admin, database.writer_role, database.writer_password)
        admin.execute(
            sql.SQL("CREATE DATABASE {} OWNER {}").format(
                sql.Identifier(database.name), sql.Identifier(database.owner_role)
            )
        )
    try:
        line, code = run_migrate(database.migrate_env())
        assert code == 0, line
        with database.admin() as admin:
            grants = writer_grants(admin, database.writer_role)
        with psycopg.connect(**params, autocommit=True) as admin:
            admin.execute(sql.SQL("ALTER DATABASE {} OWNER TO CURRENT_USER").format(sql.Identifier(database.name)))
            admin.execute(sql.SQL("ALTER DATABASE {} ALLOW_CONNECTIONS false").format(sql.Identifier(database.name)))
    except BaseException:
        with psycopg.connect(**params, autocommit=True) as admin:
            drop_database(admin, database.name, (database.writer_role, database.owner_role))
        raise
    return database, MigratedTemplate(database.name, database.owner_role, database.writer_role, grants, database)


_TEMPLATES: dict[str, MigratedTemplate] = {}


def migrated_template(params: dict[str, Any], *, shared: bool = False) -> MigratedTemplate:
    """The migrated template of this test process on the server of `params` (each xdist worker has its own, so no
    other session reads it while it is copied), made on first use and dropped when the process ends. A function, not
    a fixture: the conftests that reuse `migrated_db` by importing it need nothing more.

    `shared` names the template whose roles its copies keep (`template_copy`), a second one beside the template of
    `copy_template`: REASSIGN OWNED and DROP OWNED also reach the databases of a role on the whole server, so a
    `copy_template` from the shared one would take every living copy from its owner and its writer."""
    key = json.dumps([params, shared], sort_keys=True, default=str)
    found = _TEMPLATES.get(key)
    if found is None:
        database, found = make_template(params)
        _TEMPLATES[key] = found
        atexit.register(_drop_template, database)
    return found


def _drop_template(database: HubDatabase) -> None:
    with psycopg.connect(**database.admin_params, autocommit=True) as admin:
        drop_database(admin, database.name, (database.writer_role, database.owner_role))


def copy_template(database: HubDatabase, template: MigratedTemplate) -> None:
    """Make the database a copy of the template, in place of the one of its name if there is one, owned by the test's
    owner role with the test's writer role, exactly as `run_migrate` leaves a fresh database
    (`hub/db/test_migrated_copy.py`): the objects go to the owner (REASSIGN OWNED), the writer's privileges to the
    test's writer, and the database's own privileges (a copy starts with the defaults) are those of `0001_hub`."""
    name = sql.Identifier(database.name)
    with psycopg.connect(**database.admin_params, autocommit=True) as admin:
        admin.execute(sql.SQL("DROP DATABASE IF EXISTS {}").format(name))
        admin.execute(
            sql.SQL("CREATE DATABASE {} TEMPLATE {} OWNER {}").format(
                name, sql.Identifier(template.name), sql.Identifier(database.owner_role)
            )
        )
    names = {
        "template_owner": sql.Identifier(template.owner_role),
        "owner": sql.Identifier(database.owner_role),
        "template_writer": sql.Identifier(template.writer_role),
        "database": name,
        "writer": sql.Identifier(database.writer_role),
    }
    script = (
        sql.SQL("BEGIN;\nREASSIGN OWNED BY {template_owner} TO {owner};\n").format(**names)
        + template.grants.format(**names)
        + sql.SQL(
            "DROP OWNED BY {template_writer};\n"
            "REVOKE ALL ON DATABASE {database} FROM PUBLIC;\n"
            "GRANT CONNECT ON DATABASE {database} TO {writer};\n"
            "COMMIT;"
        ).format(**names)
    )
    with database.admin() as admin:
        admin.execute(script)  # one round trip, one transaction


_COPY_NUMBERS = itertools.count(1)
"""The numbers of this process's copies (`template_copy`), each given once."""


@contextmanager
def template_copy() -> Iterator[HubDatabase]:
    """A database of its own that is a copy of the process's migrated template, with the template's two roles: its
    objects and privileges are theirs already, so nothing is handed over (`copy_template` does that for other roles,
    which cost as much as the copy itself). Its name is the template's, which is there once on the server and belongs to
    this process, with a number given once. Dropped at the end over a connection of its own, also when making it failed
    or the server's answer was lost, but only when the name was seen free before: else the database is another's. The
    roles stay for the next test of the process, so a test that changes a role puts it back."""
    template = migrated_template(admin_params(), shared=True)
    database = dataclasses.replace(template.database, name=f"{template.name}_{next(_COPY_NUMBERS)}")
    name, owner, writer = map(sql.Identifier, (database.name, database.owner_role, database.writer_role))
    ours = False
    try:
        with psycopg.connect(**database.admin_params, autocommit=True) as admin:
            there = admin.execute("SELECT 1 FROM pg_catalog.pg_database WHERE datname = %s", (database.name,))
            ours = there.fetchone() is None
            admin.execute(
                sql.SQL("CREATE DATABASE {} TEMPLATE {} OWNER {}").format(name, sql.Identifier(template.name), owner)
            )
            admin.execute(
                sql.SQL("REVOKE ALL ON DATABASE {0} FROM PUBLIC; GRANT CONNECT ON DATABASE {0} TO {1}").format(
                    name, writer
                )
            )
        yield database
    finally:
        if ours:
            with psycopg.connect(**database.admin_params, autocommit=True) as admin:
                drop_database(admin, database.name, ())


def forget_access_decisions() -> None:
    """Empty what the process keeps of the rows of one database between two passes: the parts of the open access
    decisions and the rows a lock left over (`agent_hub.models.pending`), and the positions, the pause after a failed
    pass and the left-over steps of the hub's continuations (`agent_hub.sessions.model_wake`). Not the counts of the
    notification worker (`agent_hub.notifications.signals`): each piece it took still runs and is counted, so they agree
    by themselves, and emptying them under a waiting piece would put them out of step. Nor the counts of the look at the
    logins (`_Look.changes`, `_Look.moves`): a pass only compares them with what it found when it began."""
    from agent_hub.jobs import turns  # noqa: PLC0415 - imported with the app's areas
    from agent_hub.models import pending  # noqa: PLC0415 - imported with the app's areas
    from agent_hub.sessions import model_wake  # noqa: PLC0415 - imported with the app's areas

    pending._PART.clear()
    pending.LEFT.clear()
    for tasks in (model_wake.WOKEN, model_wake.KEPT, model_wake.LOGINS):
        tasks.clear()
    model_wake.CHILDREN.clear()
    model_wake._Cursor.last = model_wake._Look.after = model_wake._FIRST
    model_wake._Look.again = False
    model_wake._Look.pause = turns.AGAIN_S


@pytest.fixture
def migrated_db() -> Iterator[HubDatabase]:
    """A migrated database of the test's own: a copy of the process's migrated template (`template_copy`; applying the
    migrations for each test cost about 0.3 s of every hub test). What the process keeps of the rows of a database
    lives no longer than the database (`forget_access_decisions`)."""
    with template_copy() as database:
        forget_access_decisions()
        yield database
        forget_access_decisions()


@pytest.fixture
def writer(migrated_db: HubDatabase) -> Iterator[psycopg.Connection[Any]]:
    """A writer connection to the migrated database (autocommit, transactions explicit)."""
    with migrated_db.connect(migrated_db.writer_role, autocommit=True) as connection:
        yield connection


@pytest.fixture
def owner(migrated_db: HubDatabase) -> Iterator[psycopg.Connection[Any]]:
    """An owner connection to the migrated database (autocommit)."""
    with migrated_db.connect(migrated_db.owner_role, autocommit=True) as connection:
        yield connection


class FixedClock:
    """A clock that stands still until a test advances it."""

    def __init__(self, now: datetime = FIXED_NOW) -> None:
        self._now = now

    def __call__(self) -> datetime:
        return self._now

    def advance(self, seconds: float) -> datetime:
        self._now += timedelta(seconds=seconds)
        return self._now


@pytest.fixture
def clock() -> FixedClock:
    """The fixed hub clock (2026-11-21T12:00:00.123Z) injected into code under test."""
    return FixedClock()


# ---------------------------------------------------------------------------------------------------------------------
# HUB-02: configuration, app, keys and signed test clients.
#
# `hub` gives a running app (lifespan entered) on a migrated database with the fixed clock and these clients:
# `hub.anon`, `hub.browser()` (a browser session key, P-256), `hub.device()` (a device key, Ed25519) and `hub.root`
# (the platform root key). Every request and response of an endpoint of `contracts/api/INDEX.json` is validated
# against its schema (pass `extensions={"contract": False}` for a deliberately invalid request), and every response
# to a signed request must carry a valid `agent-response-v1` signature (a success without one fails the test).
# Session and device keys are written to the database in the form of 02-data-model.md section 2.1, so the real
# resolvers of HUB-03 and HUB-08 find them; until those exist, in-memory resolvers of this file stand in for them.
# ---------------------------------------------------------------------------------------------------------------------


TEST_HUB_SEED = "4a" * 32
TEST_HUB_KEY_ID = "hub-test"
TEST_ROOT_SEED = bytes(range(1, 33))
TEST_PUBLIC_URL = "http://localhost:8788"
TEST_MODEL_CATALOG = CONTRACTS / "model-catalog.example.json"
UUID7_VERSION = 7


def uuid7(moment: datetime = FIXED_NOW) -> uuid.UUID:
    """A UUIDv7 for `moment` with random tail bits (RFC 9562)."""
    millis = int(moment.timestamp() * 1000)
    value = (millis << 80) | (0x7 << 76) | (secrets.randbits(12) << 64) | (0b10 << 62) | secrets.randbits(62)
    return uuid.UUID(int=value)


def root_private_key() -> Ed25519PrivateKey:
    return Ed25519PrivateKey.from_private_bytes(TEST_ROOT_SEED)


def raw_public(key: Ed25519PrivateKey) -> bytes:
    return key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)


_BLOB_STORES: list[str] = []
"""The directory `blob_store_dir` made for this test process, once it made one."""


def blob_store_dir() -> str:
    """The directory of this test process for the bytes of context objects (ADR-5846,
    `AGENT_HUB_BLOB_STORE_DIR`): every test hub of the process names it, since object IDs are unique and a hub
    without a store stores no piece. Removed when the process ends. A test of the store itself uses a directory of its
    own (`tmp_path`)."""
    if not _BLOB_STORES:
        _BLOB_STORES.append(tempfile.mkdtemp(prefix="agent-hub-blob-store-"))
        atexit.register(shutil.rmtree, _BLOB_STORES[0], ignore_errors=True)
    return _BLOB_STORES[0]


def hub_environ(database: HubDatabase | None = None, **overrides: str) -> dict[str, str]:
    """A complete, valid hub environment; `overrides` replace or (with "") empty single variables."""
    environ = {
        "AGENT_HUB_PUBLIC_URL": TEST_PUBLIC_URL,
        "AGENT_HUB_DATABASE": database.writer_url
        if database is not None
        else "postgresql://writer:" + "0" * 64 + "@127.0.0.1:5432/hub?sslmode=disable",
        "AGENT_HUB_SIGNING_KEY": TEST_HUB_SEED,
        "AGENT_HUB_HUB_KEY_ID": TEST_HUB_KEY_ID,
        "AGENT_HUB_PLATFORM_ROOT_KEY": b64url_encode(raw_public(root_private_key())),
        "AGENT_HUB_HOST": "127.0.0.1",
        "AGENT_HUB_MODEL_CATALOG": str(TEST_MODEL_CATALOG),
        "AGENT_HUB_BLOB_STORE_DIR": blob_store_dir(),
    }
    environ.update(overrides)
    return environ


SWITCHED_OFF = Switches("stg")
"""A hub in an environment where every feature is off (ADR-906 section 11)."""
switched_off = pytest.mark.parametrize("switches", [SWITCHED_OFF], ids=["switched-off"])
"""Marks a test that runs against a hub with every feature off: it replaces the fixture `switches`, so `hub_config`,
`hub` and every fixture built on them belong to that hub. Every package tests both states (rule 2 of
work-management-work-packages.md, from ADR-906 section 11 and invariants 10 and 11): its function switched on, which
is the test hub's own state, and with this mark the `404`, the refused fields and the unchanged old behaviour."""


_LIVE_BINDINGS: list[bool] = []
"""The binding of `records_decide` of each test hub `start_hub` built and that still runs, innermost last."""


@pytest.fixture(autouse=True)
def records_switch_unbound() -> Iterator[None]:
    """The process switch `records_decide` (`agent_hub.automerge.review_columns.bind`) starts every hub test as the
    innermost running test hub bound it - a module's or session's hub that outlives one test keeps its own (`start_hub`,
    `_LIVE_BINDINGS`) - and off without one, as for code that runs without an app: a test hub built by the test binds
    its own switches when the app is built. After the test the binding from before it is restored, so no test inherits
    the binding of a hub an earlier test built."""
    before = review_columns._BOUND[0]
    review_columns._BOUND[0] = _LIVE_BINDINGS[-1] if _LIVE_BINDINGS else False
    yield
    review_columns._BOUND[0] = before


_LIVE_IMAGES: list[bool] = []
"""The binding of `central_images` of each test hub `start_hub` built and that still runs, innermost last."""


@pytest.fixture(autouse=True)
def images_switch_unbound() -> Iterator[None]:
    """The process switch `central_images` (`agent_hub.scheduler.occupancy.bind`), handled as `records_switch_unbound`
    handles its own: a test without an app counts as a hub with the switch off, whatever hub an earlier test of the
    same worker built (the statements of `diskroom.reservations` and `occupancy.counts` depend on it)."""
    before = scheduler_occupancy._bound["central_images"]
    scheduler_occupancy._bound["central_images"] = _LIVE_IMAGES[-1] if _LIVE_IMAGES else False
    yield
    scheduler_occupancy._bound["central_images"] = before


@pytest.fixture(autouse=True)
def fleet_read_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """The builder of the platform overview's stored answer (`agent_hub.platform.fleet_store`) builds for a read and
    ends, keeping the answer current for no span after it (`KEEP_SECONDS` 0): a test that reads the fleet - its own
    checks, or the statement budget and timing tests of other areas through `tests/platform/hub/fleet_beat.py` - leaves
    no builder that builds every `REFRESH_SECONDS` beside its later work. The tests of the span name their own
    (`tests/platform/hub/monitoring/test_fleet.py`)."""
    monkeypatch.setattr(fleet_store, "KEEP_SECONDS", 0.0)


@pytest.fixture
def switches() -> Switches | None:
    """The feature switches of the test hub. None: those of the test feature file for the test hub's environment
    (`local`, a hub on `localhost`: every feature on, `tests/platform/feature_switches.py`), never the shipped
    `src/agent_hub/features.json`; `switched_off` names others."""
    return None


@pytest.fixture
def scene_db(migrated_db: HubDatabase) -> HubDatabase:
    """The migrated test database that completes the addresses of the subscriptions a test writes itself
    (`subscription_addresses`) and what the devices report of the sessions a test lets rest (`resting_sessions`);
    every `hub_config` is built on it, also one a suite defines itself."""
    with migrated_db.connect(migrated_db.owner_role, autocommit=True) as connection:
        connection.execute(subscription_addresses.FIXTURES + resting_sessions.FIXTURES)  # one round trip
    return migrated_db


@pytest.fixture
def hub_config(scene_db: HubDatabase, switches: Switches | None) -> HubConfig:
    """The hub configuration for the migrated test database."""
    config = load_config(hub_environ(scene_db))
    return config if switches is None else dataclasses.replace(config, features=switches)


@pytest.fixture
def hub_pool(migrated_db: HubDatabase) -> Iterator[ConnectionPool[psycopg.Connection[Any]]]:
    """A writer pool on the migrated test database."""
    pool = open_pool(parse_connection_string(migrated_db.writer_url), min_size=1, max_size=4)
    try:
        yield pool
    finally:
        pool.close()


@dataclass(frozen=True)
class SigningKey:
    """A signing key of a test client."""

    key_id: str
    sign: Callable[[bytes], bytes] = field(repr=False)
    principal: Principal
    attributes: dict[str, Any] = field(default_factory=dict)


def p256_raw_signature(key: ec.EllipticCurvePrivateKey, text: bytes) -> bytes:
    """The session-key signature encoding: raw `r‖s`, 32 bytes each."""
    r, s = decode_dss_signature(key.sign(text, ec.ECDSA(hashes.SHA256())))
    return r.to_bytes(32, "big") + s.to_bytes(32, "big")


class KeyRing:
    """Keys of the test clients, written to the database (02-data-model.md section 2.1) and resolvable in memory."""

    def __init__(self, pool: ConnectionPool[psycopg.Connection[Any]], clock: FixedClock) -> None:
        self._pool = pool
        self._clock = clock
        self._lock = threading.Lock()
        self._keys: dict[str, tuple[SigningKey, Callable[[bytes, bytes], bool]]] = {}
        root = root_private_key()
        self.root = SigningKey(
            key_id="platform-root",
            sign=root.sign,
            principal=Principal(kind="root", key_id="platform-root", principal_id=None, actor_kind="operator"),
        )

    def _remember(self, key: SigningKey, verify: Callable[[bytes, bytes], bool]) -> SigningKey:
        with self._lock:
            self._keys[key.key_id] = (key, verify)
        return key

    def session(self, user_id: uuid.UUID | None = None, *, expired: bool = False, ended: bool = False) -> SigningKey:
        """A browser session key of a (new) user, valid for 12 h unless `expired`; `ended` = session ended."""
        user = user_id or uuid7(self._clock())
        private = ec.generate_private_key(ec.SECP256R1())
        point = private.public_key().public_bytes(
            serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
        )
        key_id = SESSION_PREFIX + secrets.token_hex(16)
        now = self._clock()
        credential = secrets.token_bytes(16)
        expires = now - timedelta(seconds=1) if expired else now + timedelta(hours=12)
        with storing(self._pool) as connection:
            connection.execute(
                "INSERT INTO hub.principal (id, kind, created_at) VALUES (%s, 'user', %s) ON CONFLICT DO NOTHING",
                (user, now),
            )
            connection.execute(
                "INSERT INTO hub.passkey (credential_id, user_id, public_key, created_at, last_used_at)"
                " VALUES (%s, %s, %s, %s, %s)",
                (credential, user, point, now, now),
            )
            connection.execute(
                "INSERT INTO hub.browser_session (key_id, user_id, credential_id, public_key, statement, created_at,"
                " expires_at, ended_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                (key_id, user, credential, point, "test", now - timedelta(seconds=2), expires, now if ended else None),
            )
        principal = Principal(kind="session", key_id=key_id, principal_id=user, actor_kind="user")
        key = SigningKey(
            key_id=key_id,
            sign=lambda text: p256_raw_signature(private, text),
            principal=principal,
            attributes={"expired": expired, "ended": ended},
        )
        return self._remember(key, session_verifier(point))

    def device(
        self, device_id: uuid.UUID | None = None, *, state: str = "active", kind: str = "platform"
    ) -> SigningKey:
        """A device key of a (new) platform device in `state`."""
        device = device_id or uuid7(self._clock())
        private = Ed25519PrivateKey.generate()
        public = raw_public(private)
        now = self._clock()
        with storing(self._pool) as connection:
            connection.execute(
                "INSERT INTO hub.principal (id, kind, created_at) VALUES (%s, 'device', %s)", (device, now)
            )
            connection.execute(
                "INSERT INTO hub.device (id, kind, kem_pub, sig_pub, owner_org, state, enrolled_at, agent_version, os,"
                " arch, capacity, updated_at, features, name_hint, vm_class, runner_version)"
                # a Mac mini M6 that reported its hardware: the hub stored the class of its chip (ADR-1085 D15); its
                # runner is the one of this release (`CURRENT_RUNNER_VERSION`, KONZEPT E-89)
                " VALUES (%s, %s, %s, %s, %s, %s, %s, '0.1.0', 'macos', 'arm64', %s, %s, %s, 'Mac mini M6', 'M6',"
                " %s)",
                (
                    device,
                    kind,
                    secrets.token_bytes(32),
                    public,
                    uuid7(now) if kind == "org" else None,
                    state,
                    now,
                    Jsonb({}),
                    now,
                    CURRENT_RUNNER_FEATURES,
                    CURRENT_RUNNER_VERSION,
                ),
            )
        principal = Principal(
            kind="device",
            key_id=DEVICE_PREFIX + device.hex,
            principal_id=device,
            actor_kind="device",
            attributes={"state": state},
        )
        key = SigningKey(key_id=principal.key_id or "", sign=private.sign, principal=principal)
        return self._remember(key, ed25519_verifier(public))

    def resolve(self, _context: KeyContext, key_id: str) -> ResolvedKey | None:
        """In-memory stand-in for the session and device resolvers."""
        with self._lock:
            found = self._keys.get(key_id)
        if found is None:
            return None
        key, verify = found
        if key.attributes.get("ended"):
            raise HubError("key_revoked")
        if key.attributes.get("expired"):
            raise HubError("session_expired")
        return ResolvedKey(principal=key.principal, verify=verify)

    def resolvers(self) -> dict[str, KeyResolver]:
        """The discovered resolvers, with in-memory ones for prefixes no area registers yet."""
        found: dict[str, KeyResolver] = {SESSION_PREFIX: self.resolve, DEVICE_PREFIX: self.resolve}
        found.update(merge_mappings(KEY_RESOLVERS))
        return found


@cache
def contracts_registry() -> Contracts:
    """`contracts/` loaded once per test run."""
    return Contracts.load()


@dataclass(frozen=True)
class Endpoint:
    """One row of contracts/api/INDEX.json with its path pattern."""

    row: dict[str, Any]
    pattern: re.Pattern[str]


@cache
def endpoints() -> tuple[Endpoint, ...]:
    index = json.loads((CONTRACTS / "api" / "INDEX.json").read_text(encoding="utf-8"))
    found = []
    for row in index["endpoints"]:
        parts = re.split(r"\{[a-z_]+\}", row["path"])
        pattern = "[^/]+".join(re.escape(part) for part in parts)
        found.append(Endpoint(row=row, pattern=re.compile(pattern)))
    return tuple(found)


def endpoint_of(method: str, path: str) -> Endpoint | None:
    """The INDEX row of a request, None outside the API index."""
    for endpoint in endpoints():
        if endpoint.row["method"] == method and endpoint.pattern.fullmatch(path):
            return endpoint
    return None


def query_instance(schema: Mapping[str, Any], params: httpx.QueryParams) -> dict[str, Any]:
    """The query parameters as the request schema describes them (repeatable parameters as arrays)."""
    properties = schema.get("properties", {})
    out: dict[str, Any] = {}
    for name in params:
        values = params.get_list(name)
        repeatable = properties.get(name, {}).get("type") == "array"
        out[name] = values if repeatable else values[-1]
    return out


def check_contract_request(request: httpx.Request) -> None:
    """Validate a request of an INDEX endpoint against its schema (at the end of an open block of
    `tests.platform.hub.contract_checks.contracts_after`)."""
    if not held(lambda: _check_request(request)):
        _check_request(request)


def check_contract_response(response: httpx.Response) -> None:
    """Validate a response of an INDEX endpoint against its schema (at the end of an open block of
    `tests.platform.hub.contract_checks.contracts_after`)."""
    if not held(lambda: _check_response(response)):
        _check_response(response)


def _check_request(request: httpx.Request) -> None:
    """Validate a request of an INDEX endpoint against its schema."""
    endpoint = endpoint_of(request.method, request.url.path)
    if endpoint is None or not request.extensions.get("contract", True) or endpoint.row["request"] is None:
        return
    registry = contracts_registry()
    rel = endpoint.row["request"]
    if endpoint.row["request_kind"] == "body":
        registry.validate(rel, json.loads(request.content or b"null"))
    else:
        registry.validate(rel, query_instance(registry.schemas[rel], request.url.params))


def _check_response(response: httpx.Response) -> None:
    """Validate a response of an INDEX endpoint against its schema (errors against the error body)."""
    request = response.request
    endpoint = endpoint_of(request.method, request.url.path)
    if endpoint is None or not request.extensions.get("contract", True) or endpoint.row["streaming"]:
        return
    response.read()
    rel = endpoint.row["response"] if response.status_code < 300 else "api/error.response.json"
    if rel is not None and request.method != "HEAD":
        # the body's text, checked once per distinct text (`Contracts.validate_text`): the same text is the same answer
        contracts_registry().validate_text(rel, response.content)


class RequestSigner(httpx.Auth):
    """Signs a request with `agent-request-v1` and verifies the hub's `agent-response-v1` answer."""

    requires_request_body = True
    requires_response_body = True

    def __init__(self, key: SigningKey, clock: FixedClock, hub_key: Ed25519PublicKey, hub_key_id: str) -> None:
        self.key = key
        self.clock = clock
        self.hub_key = hub_key
        self.hub_key_id = hub_key_id

    def auth_flow(self, request: httpx.Request) -> Generator[httpx.Request, httpx.Response, None]:
        agent_time = request.headers.get("agent-time") or format_time(int(self.clock().timestamp()))
        nonce = request.headers.get("agent-nonce") or b64url_encode(secrets.token_bytes(16))
        body = request.content
        text = request_text(
            self.key.key_id,
            request.method,
            request.url.netloc.decode("ascii"),
            request.url.raw_path.decode("ascii"),
            agent_time,
            nonce,
            sha256_hex(body),
        )
        request.headers["Agent-Key"] = self.key.key_id
        request.headers["Agent-Time"] = agent_time
        request.headers["Agent-Nonce"] = nonce
        request.headers.setdefault("Agent-Signature", b64url_encode(self.key.sign(text)))
        response = yield request
        check_response_signature(response, Exchange(self.key.key_id, nonce, agent_time, self.hub_key, self.hub_key_id))


@dataclass(frozen=True)
class Exchange:
    """What a response signature binds: the request's key ID, nonce and time, and the expected hub key."""

    key_id: str
    nonce: str
    agent_time: str
    hub_key: Ed25519PublicKey
    hub_key_id: str


def response_signature_valid(response: httpx.Response, exchange: Exchange) -> bool | None:
    """True/False for a signed response, None when the response carries no signature."""
    key_id, nonce, agent_time = exchange.key_id, exchange.nonce, exchange.agent_time
    hub_key, hub_key_id = exchange.hub_key, exchange.hub_key_id
    signature = response.headers.get("agent-hub-signature")
    if signature is None:
        return None
    hub_time = response.headers.get("agent-hub-time", "")
    body = b"" if response.request.method == "HEAD" else response.read()
    text = response_text(key_id, nonce, agent_time, response.status_code, hub_time, sha256_hex(body))
    try:
        raw = b64url_decode(signature)
        hub_key.verify(raw or b"", text)
    except Exception:
        return False
    return bool(response.headers.get("agent-hub-key") == hub_key_id)


def check_response_signature(response: httpx.Response, exchange: Exchange) -> None:
    """Fail on an invalid signature and on an unsigned success; record the outcome in `extensions["hub_signature"]`."""
    valid = response_signature_valid(response, exchange)
    response.extensions["hub_signature"] = valid
    if valid is False:
        raise AssertionError(f"the hub's response signature does not verify ({response.status_code})")
    if valid is None and response.status_code < 400 and not response.request.extensions.get("streaming", False):
        raise AssertionError(f"a successful response to a signed request is not signed ({response.status_code})")


ORDERED_PATHS = re.compile(r"/v1/(me/subscriptions/(summary|usage/hours)|orgs/[^/?]+/usage/hours)(\?|$)")
"""The routes whose figures are made after the request (SUB-SUMMARY-ORDER, SUB-HOURS-ORDER,
`agent_hub.subscriptions.orders`)."""
USAGE_PATH = "/v1/me/subscriptions/usage"
"""The route that makes the figures of a chosen span after the request (SUB-USAGE-ORDER)."""
ORDER_WAIT_SECONDS = 60.0


class SignedClient:
    """Requests of one key (or anonymous) through the hub's test client. A read of `ORDERED_PATHS` follows its order as
    the clients do and returns the answer with the figures (or the refusal), and one of `USAGE_PATH` without an order
    is repeated while the hub asks for it (`429`), as the agent tool does, as is one of the hours with `partial` and
    without an order, as a page from before SUB-HOURS-ORDER does; every other `429` is returned as it is, so no test
    hides the hub's limit of requests. With `one_answer` in the request's
    `extensions` it returns the first answer. So a time taken around it is that of all its requests together, never less
    than the slowest of them."""

    def __init__(self, base: TestClient, auth: RequestSigner | None) -> None:
        self.base = base
        self.auth = auth

    @property
    def key(self) -> SigningKey | None:
        return None if self.auth is None else self.auth.key

    def request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        if self.auth is not None:
            kwargs.setdefault("auth", self.auth)
        if "json" in kwargs and (kwargs.get("extensions") or {}).get("addressed", True):
            kwargs["json"] = subscription_addresses.addressed(method, url, kwargs["json"])
        response: httpx.Response = self.base.request(method, url, **kwargs)
        if method != "GET" or (kwargs.get("extensions") or {}).get("one_answer"):
            return response
        until = time.monotonic() + ORDER_WAIT_SECONDS
        path, _mark, named = url.partition("?")
        # `params` in every form httpx takes, also a list of pairs with a repeated name (`pull` of the auto-fix read)
        query = httpx.QueryParams(named).merge(kwargs.get("params"))
        # a page of the hours that names no order is told to repeat its read as well (PR-3672); every other `429` of
        # the ordered routes, the hub's limit of requests among them, is returned as it is
        page = ORDERED_PATHS.match(url) is not None and query.get("partial") == "true" and "order" not in query
        repeats = path == USAGE_PATH or page
        while repeats and response.status_code == 429:
            assert time.monotonic() < until, "the figures were not made in time"
            time.sleep(0.005)
            response = self.base.request(method, url, **kwargs)
        if ORDERED_PATHS.match(url) is not None:
            while response.status_code == 200 and "order" in response.json():
                assert time.monotonic() < until, "the figures were not made in time"
                time.sleep(0.005)
                asked = query.set("order", response.json()["order"]["id"])
                response = self.base.request(method, path, **{**kwargs, "params": asked})
        return response

    def get(self, url: str, **kwargs: Any) -> httpx.Response:
        return self.request("GET", url, **kwargs)

    def post(self, url: str, **kwargs: Any) -> httpx.Response:
        return self.request("POST", url, **kwargs)

    def put(self, url: str, **kwargs: Any) -> httpx.Response:
        return self.request("PUT", url, **kwargs)

    def delete(self, url: str, **kwargs: Any) -> httpx.Response:
        return self.request("DELETE", url, **kwargs)


@dataclass
class HubHarness:
    """A running hub app with its keys and clients."""

    app: FastAPI
    config: HubConfig
    clock: FixedClock
    keys: KeyRing
    pool: ConnectionPool[psycopg.Connection[Any]]
    base: TestClient

    def client(self, key: SigningKey | None = None) -> SignedClient:
        if key is None:
            return SignedClient(self.base, None)
        signer = self.config.signer()
        hub_key = Ed25519PublicKey.from_public_bytes(signer.public_key)
        return SignedClient(self.base, RequestSigner(key, self.clock, hub_key, signer.key_id))

    @property
    def anon(self) -> SignedClient:
        return self.client()

    @property
    def root(self) -> SignedClient:
        return self.client(self.keys.root)

    def browser(self, user_id: uuid.UUID | None = None, **options: bool) -> SignedClient:
        return self.client(self.keys.session(user_id, **options))

    def device(self, device_id: uuid.UUID | None = None, **options: str) -> SignedClient:
        return self.client(self.keys.device(device_id, **options))

    def flush_read_log(self) -> int:
        """Write the queued read-log rows now."""
        return int(self.app.state.hub.read_log.flush())


def start_hub(
    config: HubConfig,
    pool: ConnectionPool[psycopg.Connection[Any]],
    clock: FixedClock,
    **options: Any,
) -> Iterator[HubHarness]:
    """Build and run an app (lifespan entered) with contract checks on its test client."""
    keys = KeyRing(pool, clock)
    # as the job `models.names` does before the hub serves, and under its name as in the job runner: no statement of a
    # running hub is without an owner
    with timing.attributed("models.names"), transaction(pool) as connection:
        names.fill(connection, config.model_catalog.labels())
    if options.get("jobs") is None:  # a hub with a job list of its own has no back-fill whose end this would be
        with timing.attributed("subscriptions.fill_usage_hours"), transaction(pool) as connection:
            hub_start.no_hours_left(connection, clock())
    options.setdefault("run_jobs", False)
    with hub_start.once_per_process():
        options.setdefault("resolvers", keys.resolvers())
        app = create_app(config, pool=pool, clock=clock, **options)
    # the process switch `hub_self_merge` is off in every test hub: the suites state the rules of a link one by one, the
    # class among them; a test of the switch pins it on itself (`tests/platform/hub/automerge/test_selfmerge.py`)
    selfmerge._BOUND[0] = False
    _LIVE_BINDINGS.append(review_columns.records())
    _LIVE_IMAGES.append(scheduler_occupancy.counting_images())
    try:
        with (
            hub_start.once_per_process() as started,
            TestClient(app, base_url=config.public.origin) as base,
            inline_decisions(app.state.hub),
        ):
            started()
            base.event_hooks = {
                "request": [check_contract_request],
                "response": [check_contract_response, placed_after_the_answer],
            }
            yield HubHarness(app=app, config=config, clock=clock, keys=keys, pool=pool, base=base)
            work_starts.wait()  # a work start left to the worker is judged on this test's database, never on the next
    finally:
        _LIVE_BINDINGS.pop()
        _LIVE_IMAGES.pop()


PLACING_ROUTES = re.compile(r"/v1/tasks(/[^/]+/prompts)?")
"""The paths of `POST /v1/tasks` and `POST /v1/tasks/{task}/prompts`: each leaves the main session it creates for the
scheduler's worker right after its answer (ADR-2431 decision 9 as amended, `agent_hub.scheduler.core.AFTER_ANSWER`)."""


def placed_after_the_answer(response: httpx.Response) -> None:
    """After the answer of a route that leaves its new main session for the scheduler's worker (`PLACING_ROUTES`):
    wait until the worker ran (`agent_hub.scheduler.signals.wait`), so the caller reads the placement when the call
    returned, as `inline_decisions` does for the access worker. The worker runs on its own thread as in production, and
    its statements count under `signal scheduler`, never under the route. Not while a test holds the worker
    (`tests/platform/hub/scheduler_hold.SCHEDULER_HELD`). Only these routes: each takes the global audit lock itself,
    so a test that holds that lock calls neither, and the wait never meets a placement that waits for the test."""
    from agent_hub.scheduler import signals as scheduler_signals  # noqa: PLC0415 - imported with the app's areas

    request = response.request
    if request.method == "POST" and PLACING_ROUTES.fullmatch(request.url.path) and not SCHEDULER_HELD.is_set():
        scheduler_signals.wait()


class _Inline:
    """The notification worker of `agent_hub.models.pending` and `agent_hub.usage.frames` in a test: queued work runs
    at once, on the thread that sent the signal, with the test hub's context - after the commit of the call that left
    it, as the worker runs it, so the call's caller reads the decisions and the frames when the call returned."""

    def __init__(self, context: Any) -> None:
        self.context = context

    def queue(self, work: Callable[[Any], None], _lane: str = "") -> None:
        work(self.context)


@contextlib.contextmanager
def _worker_of_the_areas(worker: Any) -> Iterator[None]:
    """`worker` as the notification worker of the areas that leave work for after an answer, until the block ends."""
    from agent_hub.models import pending  # noqa: PLC0415 - imported with the app's areas
    from agent_hub.usage import frames  # noqa: PLC0415 - imported with the app's areas

    areas = (pending, frames)
    kept = [getattr(area, "worker") for area in areas]  # noqa: B009 - the modules' worker, swapped for the test
    for area in areas:
        setattr(area, "worker", worker)  # noqa: B010
    try:
        yield
    finally:
        for area, before in zip(areas, kept, strict=True):
            setattr(area, "worker", before)  # noqa: B010


@contextlib.contextmanager
def inline_decisions(context: Any) -> Iterator[None]:
    """Decide the open rows of `hub.access_pending` and send the `session` frames of `usage` items right after each
    call in the test's thread (`_Inline`), unless a test binds the real notification worker (`real_decisions`, the
    timing tests: every statement of the worker is measured there on its own thread)."""
    with _worker_of_the_areas(_Inline(context)):
        yield


@contextlib.contextmanager
def real_decisions(context: Any) -> Iterator[None]:
    """The real notification worker for `access.pending` and the `session` frames of `usage` items, bound to `context`
    and drained at the end (`signals.wait`)."""
    from agent_hub.notifications import signals as worker  # noqa: PLC0415 - imported with the app's areas

    with _worker_of_the_areas(worker):
        worker.bind(context)
        try:
            yield
        finally:
            worker.wait()
            worker.bind(None)


@pytest.fixture
def hub(
    hub_config: HubConfig, hub_pool: ConnectionPool[psycopg.Connection[Any]], clock: FixedClock
) -> Iterator[HubHarness]:
    """The running hub with every discovered extension point, the fixed clock and the test keys."""
    yield from start_hub(hub_config, hub_pool, clock)


@pytest.fixture
def child_anywhere_off(hub: HubHarness, monkeypatch: pytest.MonkeyPatch) -> None:
    """The hub switch `child_anywhere` off for one test (`agent_hub.scheduler.load.child_anywhere`): the child placement
    before ML-17. Set after the test's hub bound its switches, which the test feature file has all on, and only for a
    test that asks for it: a test of the placement while the switch is off."""
    del hub
    monkeypatch.setitem(scheduler_load._bound, "child_anywhere", False)
