#!/usr/bin/env python3
# agent-resources: cpus=1 memory=2GiB
"""The open measurements of ADR-1937 section 7 for W1: what a delivery's size costs the route of
`POST /v1/github/webhooks` on its way from GitHub's socket to the stored row.

- `sizes <index.json>`: the size of GitHub's example payloads per event (`api.github.com/index.json` of the npm
  package `@octokit/webhooks-examples`, the examples of GitHub's documentation), each compacted as GitHub sends a body.
- `cpu`: per body size the CPU work of the route in the hub's process: the HMAC SHA-256 with one key and with the
  `store.MAX_ACTIVE` (20) keys the route compares, the JSON parse and the SHA-256 of the stored digest.
- `store --admin <url>`: per body size the time of the one statement that stores a delivery (`store.STORE_RAW`, its
  lock and its commit) into a migrated hub database, with PostgreSQL's default storage of `bytea` (compressed, pglz)
  and with the column set to `EXTERNAL` (stored uncompressed) in a second database.
- `receive`: per body size the time uvicorn, started with the hub's settings (`agent_hub.cli.build_server`'s
  `uvicorn.Config` values), takes from its hand-over of a request to the application until the application holds the
  whole body, over a local TCP socket.

Every figure is the median and the largest of `RUNS` single runs on one core; the sizes go up to GitHub's cap of 25 MB.
Run it as root in the work VM of `setup.sh`, from the repository root with `/root/venv/bin/python`.
"""

# ruff: noqa: PLC0415, PLW0603
# (a measurement script, outside the linted paths of the Makefile: the hub imports are taken where they are needed)

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import secrets
import statistics
import sys
import threading
import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

sys.path.insert(0, os.getcwd())

KIB = 1024
MIB = 1024 * KIB
SIZES = {
    "4 KiB": 4 * KIB,
    "64 KiB": 64 * KIB,
    "256 KiB": 256 * KIB,
    "1 MiB": MIB,
    "2 MiB": 2 * MIB,
    "4 MiB": 4 * MIB,
    "8 MiB": 8 * MIB,
    "16 MiB": 16 * MIB,
    "25 MB": 25_000_000,
}
RUNS = 9
PORT = 8898


def body(size: int) -> bytes:
    """A JSON object of exactly `size` bytes shaped like a large push: commits with ids, messages and file lists (the
    text varies, so compression sees text, not one repeated byte)."""
    words = [secrets.token_hex(4) for _ in range(512)]
    commits: list[dict[str, Any]] = []
    payload: dict[str, Any] = {"ref": "refs/heads/main", "commits": commits, "pad": ""}

    def length() -> int:
        return len(json.dumps(payload, separators=(",", ":")).encode())

    estimate = 0
    while not commits or estimate < size - 4096:
        commits.append(
            {
                "id": secrets.token_hex(20),
                "message": " ".join(secrets.choice(words) for _ in range(60)),
                "author": {"name": "a", "email": "a@example.com"},
                "modified": [f"src/{secrets.choice(words)}/{secrets.choice(words)}.py" for _ in range(5)],
            }
        )
        estimate += len(json.dumps(commits[-1], separators=(",", ":"))) + 1
    while length() > size - 16:
        commits.pop()
    payload["pad"] = "x" * (size - length())
    found = json.dumps(payload, separators=(",", ":")).encode()
    assert len(found) == size, (len(found), size)
    return found


def timed(work: Callable[[], object]) -> tuple[float, float]:
    """(median, largest) milliseconds of `RUNS` runs of `work`."""
    found = []
    for _ in range(RUNS):
        started = time.perf_counter()
        work()
        found.append((time.perf_counter() - started) * 1000)
    return statistics.median(found), max(found)


def row(name: str, *cells: tuple[float, float]) -> str:
    return f"| {name} | " + " | ".join(f"{median:.2f} / {top:.2f}" for median, top in cells) + " |"


def sizes(index: Path) -> None:
    """`index`: the package's `api.github.com/index.json`, a list of events, each with its `name` and `examples`."""
    by_event: dict[str, list[int]] = {}
    for event in json.loads(index.read_bytes()):
        if not isinstance(event, dict) or not isinstance(event.get("name"), str):
            continue
        for example in event.get("examples") or []:
            if isinstance(example, dict):
                size = len(json.dumps(example, separators=(",", ":")).encode())
                by_event.setdefault(event["name"], []).append(size)
    every = sorted(size for found in by_event.values() for size in found)
    print(f"events {len(by_event)}, examples {len(every)}")
    print("| event | examples | smallest | median | largest |")
    print("|---|---|---|---|---|")
    for event, found in sorted(by_event.items(), key=lambda item: -max(item[1])):
        print(f"| {event} | {len(found)} | {min(found)} | {int(statistics.median(found))} | {max(found)} |")
    print(f"all: smallest {every[0]}, median {int(statistics.median(every))}, largest {every[-1]} bytes")


def cpu() -> None:
    from agent_hub.webhooks import deliveries, store

    keys = [secrets.token_bytes(32).hex().encode() for _ in range(store.MAX_ACTIVE)]
    print("| size | HMAC 1 key ms | HMAC 20 keys ms | JSON parse ms | SHA-256 ms |")
    print("|---|---|---|---|---|")
    for name, size in SIZES.items():
        found = body(size)
        header = "sha256=" + hmac.new(keys[-1], found, hashlib.sha256).hexdigest()
        print(
            row(
                name,
                timed(lambda found=found: hmac.new(keys[0], found, hashlib.sha256).hexdigest()),
                timed(lambda found=found, header=header: deliveries.signature_valid(header, found, keys)),
                timed(lambda found=found: json.loads(found)),
                timed(lambda found=found: store.body_digest(found)),
            ),
            flush=True,
        )


STORAGES = {
    "pglz": None,
    "lz4": "ALTER TABLE hub.github_delivery_raw ALTER COLUMN body SET COMPRESSION lz4",
    "EXTERNAL": "ALTER TABLE hub.github_delivery_raw ALTER COLUMN body SET STORAGE EXTERNAL",
}
"""The storages of the body measured: PostgreSQL's default for `bytea` (compressed with pglz, the migration's), lz4
compression and no compression."""


def _database(admin_url: str, change: str | None) -> Any:
    import psycopg
    from psycopg import sql
    from psycopg.conninfo import conninfo_to_dict

    from agent_hub.db.migrate import run_migrate
    from tests.platform.hub.conftest import HubDatabase, create_role

    params = conninfo_to_dict(admin_url)
    suffix = secrets.token_hex(4)
    database = HubDatabase(
        admin_params=params,
        name=f"w1_{suffix}",
        owner_role=f"w1_owner_{suffix}",
        writer_role=f"w1_writer_{suffix}",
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
    if change is not None:
        with database.connect(database.owner_role, autocommit=True) as owner:
            owner.execute(change)
    return database


def store_times(admin_url: str) -> None:
    from agent_hub.webhooks import store

    print("| size | " + " | ".join(f"statement ms ({kind}) | commit ms ({kind})" for kind in STORAGES) + " |")
    print("|---|" + "---|---|" * len(STORAGES))
    databases = {kind: _database(admin_url, change) for kind, change in STORAGES.items()}
    results: dict[str, dict[str, tuple[tuple[float, float], tuple[float, float]]]] = {}
    for name, size in SIZES.items():
        found = body(size)
        digest = store.body_digest(found)
        for kind, database in databases.items():
            with database.connect(database.writer_role) as connection:
                statements, commits = [], []
                for _ in range(RUNS):
                    raw = store.Raw(
                        uuid.uuid4().hex[:36],
                        uuid.uuid4(),
                        "push",
                        None,
                        "dfxswiss",
                        "dfxswiss/agent",
                        {"x-github-event": "push"},
                        found,
                        digest,
                    )
                    started = time.perf_counter()
                    store.store_raw(connection, raw, datetime.now(UTC))
                    stored = time.perf_counter()
                    connection.commit()
                    statements.append((stored - started) * 1000)
                    commits.append((time.perf_counter() - stored) * 1000)
                results.setdefault(name, {})[kind] = (
                    (statistics.median(statements), max(statements)),
                    (statistics.median(commits), max(commits)),
                )
        cells = [cell for kind in STORAGES for cell in results[name][kind]]
        print(row(name, *cells), flush=True)
    import psycopg
    from psycopg import sql

    for kind, database in databases.items():
        with database.connect(database.owner_role, autocommit=True) as owner:
            total = owner.execute("SELECT pg_total_relation_size('hub.github_delivery_raw')").fetchone()[0]
            stored = owner.execute("SELECT sum(size) FROM hub.github_delivery_raw").fetchone()[0]
        print(f"{kind}: {int(stored):,} body bytes stored in {int(total):,} bytes of table, TOAST and index")
        with psycopg.connect(**database.admin_params, autocommit=True) as admin:  # the VM's disk is small
            admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(database.name)))


def receive() -> None:
    import httpx
    import uvicorn

    from agent_hub import cli

    received: dict[str, float] = {}

    async def app(scope: Any, receive_: Any, send: Any) -> None:
        if scope["type"] != "http":
            return
        started = scope.get("bench.handed") or time.perf_counter_ns()
        chunks = 0
        while True:
            message = await receive_()
            chunks += len(message.get("body", b""))
            if not message.get("more_body"):
                break
        received["ms"] = (time.perf_counter_ns() - started) / 1e6
        received["bytes"] = chunks
        await send({"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"text/plain")]})
        await send({"type": "http.response.body", "body": b"ok"})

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

    # the settings of `agent_hub.cli.build_server` apart from the app, its lifespan and its logging
    config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=PORT,
        lifespan="off",
        proxy_headers=False,
        server_header=False,
        timeout_keep_alive=cli.KEEP_ALIVE_S,
        log_level="warning",
    )
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    while not server.started:
        time.sleep(0.05)
    print(f"uvicorn {uvicorn.__version__}, http={config.http}, loop={config.loop}")
    print("| size | received ms (median / largest) |")
    print("|---|---|")
    with httpx.Client(base_url=f"http://127.0.0.1:{PORT}", timeout=60) as client:
        for name, size in SIZES.items():
            found = body(size)
            times = []
            for _ in range(RUNS):
                answer = client.post("/", content=found, headers={"content-type": "application/json"})
                assert answer.status_code == 200
                assert received["bytes"] == size
                times.append(received["ms"])
            print(f"| {name} | {statistics.median(times):.2f} / {max(times):.2f} |", flush=True)
    server.should_exit = True
    thread.join(timeout=10)


def main() -> None:
    global RUNS
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    s = sub.add_parser("sizes")
    s.add_argument("index", type=Path)
    sub.add_parser("cpu")
    t = sub.add_parser("store")
    t.add_argument("--admin", required=True)
    sub.add_parser("receive")
    parser.add_argument("--runs", type=int, default=RUNS)
    args = parser.parse_args()
    RUNS = args.runs
    if args.command == "sizes":
        sizes(args.index)
    elif args.command == "cpu":
        cpu()
    elif args.command == "store":
        store_times(args.admin)
    else:
        receive()


if __name__ == "__main__":
    main()
