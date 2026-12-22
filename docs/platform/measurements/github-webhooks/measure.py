#!/usr/bin/env python3
# agent-resources: cpus=1 memory=2GiB
"""ADR-1191 section 2 measurement of `POST /v1/github/webhooks` at the hub (follow-up of #1280).

The hub runs exactly as `agent-hub serve` starts it (`agent_hub.cli.build_server`: one process, its own pool, its
jobs) on a local PostgreSQL 16 filled like production: `hub.github_hook` with `store.MAX_ACTIVE` (20) active hooks and
retired ones, `hub.github_delivery` with two million deliveries, a year of `hub.github_delivery_count`, ten million
rows of `hub.audit` (`AUDIT_ROWS`), the core pull tables of `tests/platform/hub/pulls/test_pulls_read_timing.py`
(the deliveries name a listed repository, so the hand-off to the pull reader writes), platform devices to hint and a
certified platform key (the routed fields are sealed).

The measure is ADR-1191 section 2, taken in the hub's process for every single request: from the moment uvicorn hands
the request (request line and headers) to the application - when it builds the request's `RequestResponseCycle`,
before the task that runs the app is scheduled - to the return of the `send` of the last `http.response.body`, or the
end of the hub's work on the request. Receiving the body and every wait and statement are inside.

Usage (root in the work VM after setup.sh, from /root/agent with /root/venv/bin/python):

    python measure.py prepare --admin postgresql://postgres:bench@127.0.0.1:5432/postgres --state /root/bench
    python measure.py run --state /root/bench --out /root/bench/head.jsonl
    python measure.py report /root/bench/head.jsonl
"""

# ruff: noqa: PLC0415, PLR0912, PLW0603
# (a measurement script, outside the linted paths of the Makefile: the hub and test imports are taken where they are
# needed, so `report` runs without a database, and the head SHA of the seeded pull request is set once per run)

from __future__ import annotations

import argparse
import concurrent.futures
import json
import math
import os
import secrets
import signal
import statistics
import subprocess
import sys
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import psycopg
from psycopg import sql
from psycopg.types.json import Jsonb

sys.path.insert(0, os.getcwd())

from agent_doubles.github import webhooks as gh
from agent_doubles.github.repos import CheckRun, Pull, Repo
from agent_hub.crypto import platformkey
from agent_hub.crypto.encoding import b64u_decode
from agent_hub.webhooks import store

PATH = "/v1/github/webhooks"
PORT = 8899
MAX_BODY = 1024 * 1024
HOOKS_ACTIVE = store.MAX_ACTIVE
HOOKS_RETIRED = 380
DELIVERIES = 2_000_000
AUDIT_ROWS = 10_000_000
"""Below production's about 11.8 million (ADR-1191, 2026-12-14) because a work VM's disk holds no more: an append reads
only the newest row by the primary key (`chain.append_audits`), whose B-tree has the same height at both counts
(`report_audit_index`)."""
COUNT_DAYS = 365
DEVICES = 5
OWNER = "dfxswiss"
REPO = Repo("DFXswiss", "repo-25", 25, 70, "Organization", False, "develop", None, 0)
SHA = "b" * 40
PULL = Pull(500, 50_000, "Pull 500", None, "feature-500", "develop", False, "open", "author-0", 0)
REPO.refs["refs/heads/feature-500"] = SHA
REPO.refs["refs/heads/develop"] = "a" * 40
REPO.pulls[PULL.number] = PULL
SIZES = {"4KiB": 4 * 1024, "32KiB": 32 * 1024, "256KiB": 256 * 1024, "1MiB": MAX_BODY}
EVENTS = ("push", "pull_request", "check_run", "issue_comment", "workflow_job")
"""`workflow_job` is one of the events no reader of today routes (ADR-1937 W1): stored, handed on to nobody."""
RUNS = 100
PACE_S = 0.04
"""Pause after each answer before the next sequential request: at most 1,500 a minute, below the webhook limit of one
source (3,000)."""
PLATFORM_KEY = platformkey.derive_platform_key(b"\x09" * 32, 1)


def prepare(admin_url: str, state: Path) -> None:
    from psycopg.conninfo import conninfo_to_dict

    from agent_hub.db.migrate import run_migrate
    from tests.platform.hub.conftest import HubDatabase, create_role, hub_environ
    from tests.platform.hub.pulls import test_pulls_read_timing as pulls_seed

    params = conninfo_to_dict(admin_url)
    suffix = secrets.token_hex(4)
    database = HubDatabase(
        admin_params=params,
        name=f"bench_{suffix}",
        owner_role=f"bench_owner_{suffix}",
        writer_role=f"bench_writer_{suffix}",
        owner_password=secrets.token_hex(32),
        writer_password=secrets.token_hex(32),
        host=str(params["host"]),
        port=int(params.get("port") or 5432),
    )
    with psycopg.connect(**params, autocommit=True) as admin:
        create_role(admin, database.owner_role, database.owner_password)
        create_role(admin, database.writer_role, database.writer_password)
        admin.execute(
            sql.SQL("CREATE DATABASE {} OWNER {}").format(
                sql.Identifier(database.name), sql.Identifier(database.owner_role)
            )
        )
    line, code = run_migrate(database.migrate_env())
    assert code == 0, line
    seeded = _seed(database, datetime.now(UTC), pulls_seed)
    seeded["audit_index"] = report_audit_index(params, database.name)
    state.mkdir(parents=True, exist_ok=True)
    (state / "env.json").write_text(json.dumps(hub_environ(database)), encoding="utf-8")
    (state / "hooks.json").write_text(json.dumps(seeded), encoding="utf-8")
    print(f"prepared {database.name}", flush=True)


def report_audit_index(params: dict[str, Any], name: str) -> dict[str, float]:
    """The height of `hub.audit_pkey` (`pageinspect`, as the superuser) and the rows it holds at that height: the
    rows per leaf page times the leaf pages a root of that level can reach, with the fan-out of a full leaf (a bigint
    key takes as much room in an inner page as in a leaf)."""
    with psycopg.connect(**{**params, "dbname": name}, autocommit=True) as admin:
        admin.execute("CREATE EXTENSION IF NOT EXISTS pageinspect")
        level = int(admin.execute("SELECT level FROM bt_metap('hub.audit_pkey')").fetchone()[0])
        leaves = int(
            admin.execute(
                "SELECT count(*) FROM bt_multi_page_stats('hub.audit_pkey', 1, -1) WHERE type = 'l'"
            ).fetchone()[0]
        )
        rows = int(admin.execute("SELECT count(*) FROM hub.audit").fetchone()[0])
    per_leaf = rows / leaves
    found = {
        "level": level,
        "leaves": leaves,
        "rows_per_leaf": round(per_leaf, 1),
        "rows_at_this_height": round(per_leaf ** (level + 1)),
    }
    print(f"  audit_pkey: {found}", flush=True)
    return found


def _timed(connection: Any, what: str, statement: str, params: Any = None) -> None:
    started = time.monotonic()
    connection.execute(statement, params)
    print(f"  {what}: {time.monotonic() - started:.1f} s", flush=True)


def _seed(database: Any, now: datetime, pulls_seed: Any) -> dict[str, Any]:
    """The tables filled like production. The hook of OWNER, which signs every delivery, is the oldest active one, so
    it is the last of `store.active_secrets` (newest first): the worst case of the comparison."""
    from tests.platform.hub.conftest import CURRENT_RUNNER_FEATURES, CURRENT_RUNNER_VERSION

    hooks: list[dict[str, Any]] = []
    with database.connect(database.owner_role, autocommit=True) as owner:
        with owner.transaction():
            creator = uuid.uuid4()
            for index in range(HOOKS_RETIRED):
                created = now - timedelta(days=400 - index // 2)
                owner.execute(
                    "INSERT INTO hub.github_hook (id, owner, secret, created_at, created_by, retired_at)"
                    " VALUES (%s, %s, %s, %s, %s, %s)",
                    (
                        uuid.uuid4(),
                        f"retired-{index}",
                        secrets.token_bytes(32),
                        created,
                        creator,
                        created + timedelta(days=1),
                    ),
                )
            for index in range(HOOKS_ACTIVE):
                secret = secrets.token_bytes(32)
                name = OWNER if index == 0 else f"owner-{index}"
                hook_id = uuid.uuid4()
                owner.execute(
                    "INSERT INTO hub.github_hook (id, owner, secret, created_at, created_by)"
                    " VALUES (%s, %s, %s, %s, %s)",
                    (hook_id, name, secret, now - timedelta(days=30 - index), creator),
                )
                hooks.append({"id": str(hook_id), "owner": name, "secret": secret.hex()})
            kem = b64u_decode(platformkey.platform_kem_public(PLATFORM_KEY), 32)
            owner.execute(
                "INSERT INTO hub.platform_key (epoch, kem, seq, sig, created_at) VALUES (1, %s, 0, %s, now())",
                (kem, b"\x00" * 64),
            )
            for _ in range(DEVICES):
                device = uuid.uuid4()
                owner.execute(
                    "INSERT INTO hub.principal (id, kind, created_at) VALUES (%s, 'device', %s)", (device, now)
                )
                owner.execute(
                    "INSERT INTO hub.device (id, kind, kem_pub, sig_pub, owner_org, state, enrolled_at, agent_version,"
                    " os, arch, capacity, updated_at, features, name_hint, vm_class, runner_version)"
                    " VALUES (%s, 'platform', %s, %s, NULL, 'active', %s, '0.1.0', 'linux', 'x86_64', %s, %s, %s,"
                    " 'bench', NULL, %s)",
                    (
                        device,
                        secrets.token_bytes(32),
                        secrets.token_bytes(32),
                        now,
                        Jsonb({}),
                        now,
                        CURRENT_RUNNER_FEATURES,
                        CURRENT_RUNNER_VERSION,
                    ),
                )
        ids = [hook["id"] for hook in hooks]
        _timed(
            owner,
            f"github_delivery {DELIVERIES:,}",
            "INSERT INTO hub.github_delivery (seq, delivery_id, hook_id, event, action, epoch, sealed, sent_at,"
            " received_at) SELECT i, gen_random_uuid()::text, (%(ids)s::uuid[])[1 + i %% 20],"
            " (ARRAY['push','pull_request','check_run','check_suite','issue_comment','workflow_run'])[1 + i %% 6],"
            " CASE WHEN i %% 6 = 0 THEN NULL ELSE 'completed' END, 1, %(sealed)s,"
            " %(now)s - (%(n)s - i) * interval '15 seconds' - interval '1 second',"
            " %(now)s - (%(n)s - i) * interval '15 seconds' FROM generate_series(1, %(n)s) i",
            {"ids": ids, "sealed": "A" * 300, "now": now - timedelta(minutes=1), "n": DELIVERIES},
        )
        _timed(
            owner,
            "github_delivery_count",
            "INSERT INTO hub.github_delivery_count (day, outcome, reason, count)"
            " SELECT (%(now)s::date - d), o, r, 1000 FROM generate_series(1, %(days)s) d,"
            " (VALUES ('received','push'),('received','pull_request'),('received','check_run'),"
            " ('received','check_suite'),('received','issue_comment'),('received','workflow_run'),"
            " ('refused','signature'),('refused','headers'),('refused','owner'),('refused','replay')) v(o, r)",
            {"now": now, "days": COUNT_DAYS},
        )
        _timed(
            owner,
            f"audit {AUDIT_ROWS:,}",
            "INSERT INTO hub.audit (seq, at, actor_kind, action, result, target_kind, target_id, detail, prev_hash,"
            " hash)"
            " SELECT i, date_trunc('milliseconds', %(now)s - (%(n)s - i) * interval '3 milliseconds'), 'anonymous',"
            " 'request.write', 'ok', 'route', 'POST /v1/github/webhooks', '{\"status\": 200}'::jsonb,"
            " CASE WHEN i = 1 THEN NULL ELSE encode(sha256(int8send(i - 1)), 'hex') END,"
            " encode(sha256(int8send(i)), 'hex') FROM generate_series(1, %(n)s) i",
            {"now": now - timedelta(minutes=1), "n": AUDIT_ROWS},
        )
        values = {"org": pulls_seed.ORG, "user": pulls_seed.USER, "now": now - timedelta(days=1)}
        for statement in pulls_seed.SEED.split(";"):
            if statement.strip():
                owner.execute(statement, values if "%(" in statement else None)
        _heads(owner)
        print("  core pull tables seeded", flush=True)
        _timed(owner, "vacuum analyze", "VACUUM ANALYZE")
        counts = {
            table: int(owner.execute(f"SELECT count(*) FROM hub.{table}").fetchone()[0])
            for table in (
                "github_hook",
                "github_delivery",
                "github_delivery_count",
                "audit",
                "core_repo",
                "core_pull",
                "core_pull_change",
                "device",
            )
        }
        print(f"  rows: {counts}", flush=True)
    return {"hooks": hooks, "rows": counts}


HEADS = (
    "UPDATE hub.core_pull SET head_sha = md5(id::text) || left(md5(number::text), 8),"
    " mergeable_head_sha = md5(id::text) || left(md5(number::text), 8);"
    " UPDATE hub.core_check c SET head_sha = p.head_sha FROM hub.core_pull p"
    " WHERE p.repo_id = c.repo_id AND p.number = 500;"
    " ANALYZE hub.core_pull, hub.core_check"
)
"""The read timing seed gives all 1,000 pull requests of a repository one head SHA, so a check of that head would
recompute every one of them; in production a head belongs to one pull request. Each pull request gets a head of its
own, and the seeded checks belong to the head of pull request 500, which the measured deliveries name."""


SHARED_HEADS = (
    "UPDATE hub.core_pull SET head_sha = repeat('b', 40), mergeable_head_sha = repeat('b', 40);"
    " UPDATE hub.core_check SET head_sha = repeat('b', 40);"
    " ANALYZE hub.core_pull, hub.core_check"
)
"""The read timing seed's heads again (all pull requests of a repository on one head): the harsher case of V50, where
one check computes the CI of 1,000 pull requests."""


def _heads(owner: Any, statements: str = HEADS) -> None:
    for statement in statements.split(";"):
        owner.execute(statement)


def switch_heads(admin_url: str, state: Path, shared: bool) -> None:
    """Give the prepared database the shared heads of the read timing seed or a head per pull request."""
    from psycopg.conninfo import conninfo_to_dict

    env = json.loads((state / "env.json").read_text(encoding="utf-8"))
    name = env["AGENT_HUB_DATABASE"].split("/")[-1].split("?")[0]
    with psycopg.connect(**{**conninfo_to_dict(admin_url), "dbname": name}, autocommit=True) as admin:
        _heads(admin, SHARED_HEADS if shared else HEADS)
    print(f"heads {'shared' if shared else 'own'}: pull request 500 on {head_of(env)}", flush=True)


def head_of(env: dict[str, str]) -> str:
    """The head SHA of pull request 500 of `REPO`."""
    with psycopg.connect(env["AGENT_HUB_DATABASE"].replace("?sslmode=disable", "")) as connection:
        row = connection.execute(
            "SELECT p.head_sha FROM hub.core_pull p JOIN hub.core_repo r ON r.id = p.repo_id"
            " WHERE r.full_name = %s AND p.number = %s",
            (f"{REPO.owner}/{REPO.name}".lower(), PULL.number),
        ).fetchone()
    assert row is not None
    return str(row[0])


def serve(state: Path, out: Path) -> None:
    """The hub exactly as `agent-hub serve` starts it (`agent_hub.cli.build_server`: `timing.configure`, the app with
    the frozen start heap, uvicorn's settings and `HubServer`), its app wrapped by the measure of ADR-1191 section 2."""
    from agent_hub import cli
    from agent_hub.config import load_config

    for module_name in ("uvicorn.protocols.http.httptools_impl", "uvicorn.protocols.http.h11_impl"):
        try:
            module = __import__(module_name, fromlist=["RequestResponseCycle"])
        except ImportError:
            continue
        cycle = module.RequestResponseCycle
        original = cycle.__init__

        def init(self: Any, *args: Any, _original: Any = original, **kwargs: Any) -> None:
            _original(self, *args, **kwargs)
            self.scope["bench.handed"] = time.perf_counter_ns()

        cycle.__init__ = init

    sink = out.open("a", encoding="utf-8", buffering=1)
    environ = json.loads((state / "env.json").read_text(encoding="utf-8"))
    server = cli.build_server(load_config({**environ, "AGENT_HUB_PORT": str(PORT)}))
    app = server.config.app

    async def timed(scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await app(scope, receive, send)
            return
        started = scope.get("bench.handed") or time.perf_counter_ns()
        started_app = time.perf_counter_ns()
        headers = dict(scope.get("headers") or [])
        case = headers.get(b"x-bench-case", b"").decode()
        result = {"status": 0, "done": False}

        def record() -> None:
            ended = time.perf_counter_ns()
            sink.write(
                json.dumps(
                    {
                        "path": scope.get("path"),
                        "case": case,
                        "status": result["status"],
                        "ms": (ended - started) / 1e6,
                        "queued_ms": (started_app - started) / 1e6,
                        "bytes": int(headers.get(b"content-length", b"0") or 0),
                    }
                )
                + "\n"
            )

        async def timed_send(message: Any) -> None:
            if message["type"] == "http.response.start":
                result["status"] = int(message["status"])
            await send(message)
            if message["type"] == "http.response.body" and not message.get("more_body") and not result["done"]:
                result["done"] = True
                record()

        try:
            await app(scope, receive, timed_send)
        finally:
            if not result["done"]:
                result["done"] = True
                record()

    server.config.app = timed  # uvicorn loads the app from its config when it starts
    for observer in cli.SERVER_OBSERVERS:  # as `cli.serve` does
        observer(server)
    print(f"http={server.config.http} loop={server.config.loop} port={server.config.port}", flush=True)
    server.run()


def _padded(payload: dict[str, Any], size: int) -> dict[str, Any]:
    """`payload` grown to exactly `size` bytes of compact JSON with commit-like objects (a large push carries many
    commits)."""

    def length(value: Any) -> int:
        return len(json.dumps(value, separators=(",", ":")).encode())

    if size <= length(payload):
        return payload
    commits: list[dict[str, Any]] = []
    padded = {**payload, "commits": commits}
    one = {
        "id": "0" * 40,
        "message": "x" * 600,
        "author": {"name": "a", "email": "a@b.c"},
        "added": [],
        "removed": [],
        "modified": ["src/file.py"],
    }
    per = length(one) + 1
    for _ in range(max(0, (size - length(padded)) // per - 1)):
        commits.append({**one, "id": secrets.token_hex(20)})
    commits.append({**one, "id": secrets.token_hex(20), "message": ""})
    missing = size - length(padded)
    commits[-1]["message"] = "x" * missing
    assert length(padded) == size, (length(padded), size)
    return padded


def _payload(event: str, at: int) -> dict[str, Any]:
    if event == "push":
        return gh.push(REPO, "refs/heads/develop", "a" * 40, secrets.token_hex(20), at)
    if event == "pull_request":
        return gh.pull_request(REPO, PULL, "synchronize", at)
    if event == "check_run":
        run = CheckRun(secrets.randbelow(10**9), "check-1", SHA, "completed", "success")
        return gh.check_run(REPO, run, "completed", at, [PULL.number])
    if event == "issue_comment":
        return gh.issue_comment(REPO, PULL.number, "created", at)
    return gh.event_payload(event, REPO)


def _delivery(event: str, size: int, key: bytes, *, bad: bool = False) -> gh.Delivery:
    found = gh.deliver(event, _padded(_payload(event, int(time.time())), size), key)
    if bad:
        found.headers["X-Hub-Signature-256"] = "sha256=" + "0" * 64
    return found


def _post(client: Any, case: str, delivery: gh.Delivery) -> int:
    try:
        return int(
            client.post(PATH, content=delivery.body, headers={**delivery.headers, "X-Bench-Case": case}).status_code
        )
    except Exception as error:
        print(f"  {case}: {type(error).__name__}", flush=True)
        return -1


def drive(state: Path, runs: int) -> None:
    import httpx

    global SHA
    hooks = json.loads((state / "hooks.json").read_text(encoding="utf-8"))["hooks"]
    key = hooks[0]["secret"].encode("ascii")  # GitHub signs with the pasted hex text (#1280)
    SHA = head_of(json.loads((state / "env.json").read_text(encoding="utf-8")))
    REPO.refs["refs/heads/feature-500"] = SHA
    base = f"http://127.0.0.1:{PORT}"
    statuses: dict[str, dict[str, int]] = {}

    def note(case: str, status: int) -> None:
        statuses.setdefault(case, {}).setdefault(str(status), 0)
        statuses[case][str(status)] += 1

    with httpx.Client(base_url=base, timeout=30) as client:
        for _ in range(20):
            note("warm", _post(client, "warm", _delivery("push", SIZES["4KiB"], key)))
            time.sleep(PACE_S)
        stored: list[gh.Delivery] = []
        for name, size in SIZES.items():
            for event in EVENTS:
                case = f"{event} {name}"
                for _ in range(runs):
                    found = _delivery(event, size, key)
                    note(case, _post(client, case, found))
                    if size == MAX_BODY and event == "push":
                        stored.append(found)
                    time.sleep(PACE_S)
        for name in ("4KiB", "1MiB"):
            case = f"refused signature {name}"
            for _ in range(runs):
                note(case, _post(client, case, _delivery("push", SIZES[name], key, bad=True)))
                time.sleep(PACE_S)
        case = "refused replay 1MiB"
        for found in stored[:runs]:
            note(case, _post(client, case, found))
            time.sleep(PACE_S)
    for name, size in (("1MiB+1B", MAX_BODY + 1), ("4MiB", 4 * MAX_BODY)):
        case = f"refused size {name}"
        for _ in range(max(1, runs // 5)):
            with httpx.Client(base_url=base, timeout=30) as client:
                note(case, _post(client, case, _delivery("push", size, key)))
            time.sleep(PACE_S)
    for parallel, name, rounds in ((16, "4KiB", 10), (4, "1MiB", 10)):
        case = f"burst {parallel}x check_run {name}"
        clients = [httpx.Client(base_url=base, timeout=30) for _ in range(parallel)]
        with concurrent.futures.ThreadPoolExecutor(parallel) as pool:
            for _ in range(rounds):
                batch = [_delivery("check_run", SIZES[name], key) for _ in range(parallel)]
                sent = [pool.submit(_post, client, case, found) for client, found in zip(clients, batch, strict=True)]
                for status in (future.result() for future in sent):
                    note(case, status)
                time.sleep(1.0)
        for client in clients:
            client.close()
    (state / "statuses.json").write_text(json.dumps(statuses, indent=1), encoding="utf-8")
    print(json.dumps(statuses), flush=True)


def run(state: Path, out: Path, runs: int) -> None:
    import httpx

    out.unlink(missing_ok=True)
    server = subprocess.Popen([sys.executable, __file__, "serve", "--state", str(state), "--out", str(out)])
    try:
        for _ in range(240):
            try:
                httpx.get(f"http://127.0.0.1:{PORT}/v1/health", timeout=2)
                break
            except httpx.HTTPError:
                time.sleep(0.5)
        else:
            raise SystemExit("the hub did not start")
        drive(state, runs)
    finally:
        server.send_signal(signal.SIGTERM)
        server.wait(timeout=60)


def report(path: Path) -> None:
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    rows = [row for row in rows if row["path"] == PATH]
    cases: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        cases.setdefault(row["case"], []).append(row)
    print("| case | n | status | max ms | p99 ms | median ms | min ms | > 100 ms |")
    print("|---|---|---|---|---|---|---|---|")
    worst = 0.0
    for case, found in cases.items():
        times = sorted(row["ms"] for row in found)
        codes = sorted({row["status"] for row in found})
        p99 = times[max(0, math.ceil(len(times) * 0.99) - 1)]  # nearest rank
        over = sum(1 for value in times if value > 100)
        worst = max(worst, times[-1])
        print(
            f"| {case} | {len(times)} | {','.join(map(str, codes))} | {times[-1]:.2f} | {p99:.2f} |"
            f" {statistics.median(times):.2f} | {times[0]:.2f} | {over} |"
        )
    print(
        f"requests: {len(rows)}; slowest: {worst:.2f} ms;"
        f" longest hand-over to app start: {max(row['queued_ms'] for row in rows):.2f} ms"
    )


def main() -> None:
    global DELIVERIES, AUDIT_ROWS
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("prepare")
    p.add_argument("--admin", required=True)
    p.add_argument("--state", type=Path, required=True)
    p.add_argument("--deliveries", type=int, default=DELIVERIES, help="rows of hub.github_delivery (disk of the VM)")
    p.add_argument("--audit", type=int, default=AUDIT_ROWS, help="rows of hub.audit (disk of the VM)")
    s = sub.add_parser("serve")
    s.add_argument("--state", type=Path, required=True)
    s.add_argument("--out", type=Path, required=True)
    r = sub.add_parser("run")
    r.add_argument("--state", type=Path, required=True)
    r.add_argument("--out", type=Path, required=True)
    r.add_argument("--runs", type=int, default=RUNS)
    h = sub.add_parser("heads")
    h.add_argument("--admin", required=True)
    h.add_argument("--state", type=Path, required=True)
    h.add_argument("--shared", action="store_true")
    o = sub.add_parser("report")
    o.add_argument("path", type=Path)
    args = parser.parse_args()
    if args.command == "prepare":
        DELIVERIES, AUDIT_ROWS = args.deliveries, args.audit
        prepare(args.admin, args.state)
    elif args.command == "serve":
        serve(args.state, args.out)
    elif args.command == "run":
        run(args.state, args.out, args.runs)
    elif args.command == "heads":
        switch_heads(args.admin, args.state, args.shared)
    else:
        report(args.path)


if __name__ == "__main__":
    main()
