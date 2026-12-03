"""The migration status of the CI controller (HOT-54, `agent_runner.ci.migrations`): every open pull request of a base
that declares `.agent/migrations.json` gets `agent/migrations`, posted again only when it changes - for example when
the base took the number meanwhile - and reads that fail leave the pull request for the next poll. The reads of the
app (`AppGitHub.series`, `listing`, `changes`) against the CI GitHub double are at the end."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import httpx
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from agent_doubles.ci.github import CiGitHub, Installation
from agent_runner.ci.controller import Controller
from agent_runner.ci.github import AppGitHub, GitHubUnavailable, Pull
from agent_runner.ci.migrations import MigrationGate
from agent_runner.ci.repos import Repository
from agent_runner.github.migration_numbers import CONTEXT, IDS_PATH, SERIES_PATH, Change, Series, SeriesError

from .kit import REPO, SHA, config

RUNNER = Series("runner", "db/runner")
HUB = Series("hub", "db/hub")
NEW = "b" * 40
OTHER = "c" * 40
PEM = rsa.generate_private_key(public_exponent=65537, key_size=2048).private_bytes(
    serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
)


class FakeReads:
    """The app's reads and statuses in memory."""

    def __init__(self) -> None:
        self.declared: dict[str, tuple[Series, ...] | Exception] = {"develop": (RUNNER, HUB), "main": ()}
        self.listings: dict[tuple[str, str], tuple[str, ...]] = {
            ("develop", RUNNER.dir): ("0001_a.sql", "0002_b.sql"),
            ("develop", HUB.dir): ("0001_h.sql",),
        }
        self.files: dict[int, tuple[Change, ...]] = {
            7: (Change(f"{RUNNER.dir}/0003_mine.sql", "added"),),
            8: (Change(f"{RUNNER.dir}/0003_theirs.sql", "added"),),
            9: (Change("README.md", "modified"),),
        }
        self.with_ids: dict[str, frozenset[str] | Exception] = {}
        self.blobs: dict[str, bytes] = {}
        self.fail: dict[str, list[str]] = {}
        self.calls: list[tuple[str, Any]] = []
        self.statuses: list[tuple[str, str, str, str]] = []

    def _fail(self, call: str) -> None:
        failing = self.fail.get(call)
        if failing:
            raise GitHubUnavailable(failing.pop(0))

    async def series(self, repository: Repository, ref: str) -> tuple[Series, ...]:
        self.calls.append(("series", ref))
        self._fail("series")
        found = self.declared[ref]
        if isinstance(found, Exception):
            raise found
        return found

    async def ids(self, repository: Repository, ref: str, series: tuple[Series, ...]) -> frozenset[str]:
        self.calls.append(("ids", ref))
        self._fail("ids")
        found = self.with_ids.get(ref, frozenset())
        if isinstance(found, Exception):
            raise found
        return found

    async def listing(self, repository: Repository, ref: str, directory: str) -> tuple[str, ...]:
        self.calls.append(("listing", (ref, directory)))
        self._fail("listing")
        return self.listings[(ref, directory)]

    async def blob(self, repository: Repository, sha: str) -> bytes:
        self.calls.append(("blob", sha))
        self._fail("blob")
        return self.blobs[sha]

    async def changes(self, repository: Repository, number: int) -> tuple[Change, ...]:
        self.calls.append(("changes", number))
        self._fail("changes")
        return self.files[number]

    async def status(
        self,
        repository: Repository,
        sha: str,
        *,
        state: str,
        context: str,
        description: str,
        target_url: str | None = None,
    ) -> None:
        self._fail("status")
        assert target_url is None
        self.statuses.append((sha, context, state, description))


def _gate() -> tuple[MigrationGate, FakeReads, list[str], list[str]]:
    reads, logs, failed = FakeReads(), list[str](), list[str]()
    return MigrationGate(reads, logs.append, failed=failed.append), reads, logs, failed


def _poll(gate: MigrationGate, pulls: list[Pull]) -> None:
    asyncio.run(gate.poll(config().repositories[0], pulls))


def test_two_pull_requests_with_the_same_number_then_the_base_takes_it() -> None:
    gate, reads, logs, _failed = _gate()
    pulls = [Pull(7, SHA, "develop"), Pull(8, NEW, "develop"), Pull(9, OTHER, "develop"), Pull(10, SHA, "main")]
    _poll(gate, pulls)
    assert reads.statuses == [
        (SHA, CONTEXT, "success", "runner 0003 free; also taken by #8: whoever merges second renumbers"),
        (NEW, CONTEXT, "success", "runner 0003 free; also taken by #7: whoever merges second renumbers"),
        (OTHER, CONTEXT, "success", "no migration"),
    ]
    assert ("series", "main") in reads.calls  # main declares nothing: #10 gets no status
    assert f"ci.migrations_status sha={SHA[:12]} state=success" in logs
    # the same heads again: the files are not read again and nothing is posted twice
    reads.calls.clear()
    _poll(gate, pulls)
    assert [call for call in reads.calls if call[0] == "changes"] == []
    assert len(reads.statuses) == 3
    # #7 is merged: the base has 0003_mine, #8 is now blocked; #7 and #10 are gone
    reads.listings[("develop", RUNNER.dir)] = ("0001_a.sql", "0002_b.sql", "0003_mine.sql")
    _poll(gate, [Pull(8, NEW, "develop"), Pull(9, OTHER, "develop")])
    assert reads.statuses[-1] == (NEW, CONTEXT, "failure", "not mergeable: runner 0003 is taken on develop, use 0004")
    assert set(gate.heads) == {(REPO.lower(), 8), (REPO.lower(), 9)}
    # #8 renames its migration: a new head, read again and green
    reads.files[8] = (Change(f"{RUNNER.dir}/0004_theirs.sql", "added"),)
    _poll(gate, [Pull(8, "d" * 40, "develop")])
    assert reads.statuses[-1] == ("d" * 40, CONTEXT, "success", "runner 0004 free on develop")


def test_reads_that_fail_leave_the_pull_request_for_the_next_poll() -> None:
    gate, reads, logs, failed = _gate()
    pulls = [Pull(7, SHA, "develop"), Pull(8, NEW, "develop")]
    reads.fail = {"series": ["rate_limited"]}
    _poll(gate, pulls)
    assert reads.statuses == []
    assert "ci.migrations_failed call=series error=rate_limited" in logs
    reads.declared["develop"] = SeriesError("/series")
    _poll(gate, pulls)
    assert "ci.migrations_failed call=series error=declaration_invalid" in logs
    reads.declared["develop"] = (RUNNER, HUB)
    reads.fail = {"changes": ["server_error"]}
    _poll(gate, pulls)  # #7's files fail, #8 is assessed alone
    assert reads.statuses == [(NEW, CONTEXT, "success", "runner 0003 free on develop")]
    reads.fail = {"listing": ["unreachable"]}
    _poll(gate, pulls)  # the base's directory fails: nothing is assessed
    assert len(reads.statuses) == 1
    reads.fail = {"status": ["server_error"]}
    _poll(gate, pulls)  # #7's status is refused once and posted on the next poll
    _poll(gate, pulls)
    assert reads.statuses[-2:] == [
        (NEW, CONTEXT, "success", "runner 0003 free; also taken by #7: whoever merges second renumbers"),
        (SHA, CONTEXT, "success", "runner 0003 free; also taken by #8: whoever merges second renumbers"),
    ]
    assert failed == [
        "migrations_series",
        "migrations_series",
        "migrations_changes",
        "migrations_listing",
        "migrations_status",
    ]


ID = 20261203101530
BLOB = "e" * 40
CONVERT = "run scripts/new_migration.py --convert"


def test_ids_the_lower_number_keeps_a_shared_id_and_requirements_are_read_once() -> None:
    gate, reads, logs, failed = _gate()
    reads.with_ids["develop"] = frozenset({"runner", "hub"})
    reads.listings[("develop", HUB.dir)] = ("0001_h.sql", f"{ID + 100}_h.sql")
    reads.files = {
        7: (Change(f"{RUNNER.dir}/{ID + 500}_mine.sql", "added", sha=BLOB),),
        8: (Change(f"{HUB.dir}/{ID + 500}_theirs.sql", "added"),),
        9: (Change(f"{RUNNER.dir}/0003_numbered.sql", "added"),),
    }
    reads.blobs[BLOB] = b"-- requires: 0002_b\nSELECT 1;\n"
    pulls = [Pull(7, SHA, "develop"), Pull(8, NEW, "develop"), Pull(9, OTHER, "develop")]
    reads.fail = {"blob": ["server_error"], "changes": ["unreachable"]}
    _poll(gate, pulls)  # #7's files fail: without #7, #8 would look free, so nothing is posted on the base
    _poll(gate, pulls)  # #7's text fails: the same
    assert reads.statuses == []
    assert "ci.migrations_failed call=changes error=unreachable" in logs
    assert "ci.migrations_failed call=blob error=server_error" in logs
    _poll(gate, pulls)
    assert reads.statuses == [
        (SHA, CONTEXT, "success", f"runner {ID + 500} free; #8 adds the same ID and restamps"),
        (NEW, CONTEXT, "failure", f"not mergeable: hub {ID + 500} is used twice, use {ID + 501}"),
        (OTHER, CONTEXT, "failure", f"not mergeable: runner 0003_numbered.sql has no ID, {CONVERT}, use {ID + 101}"),
    ]
    _poll(gate, pulls)
    assert len(reads.statuses) == 3
    assert [call for call in reads.calls if call[0] == "blob"] == [("blob", BLOB), ("blob", BLOB)]  # once per head
    # a declaration of IDs that does not fit or cannot be read leaves the base for the next poll
    reads.with_ids["develop"] = SeriesError("/series/0", ".agent/migration-ids.json")
    reads.fail = {"ids": ["rate_limited"]}
    _poll(gate, pulls)
    _poll(gate, pulls)
    assert "ci.migrations_failed call=ids error=declaration_invalid" in logs
    assert failed == ["migrations_changes", "migrations_blob", "migrations_ids", "migrations_ids"]


def test_the_controller_runs_the_gate_for_every_repository(tmp_path: Path) -> None:
    gate, reads, _logs, _failed = _gate()

    class GitHub:
        async def open_pulls(self, repository: Repository) -> list[Pull]:
            return [Pull(9, OTHER, "develop")]

        async def definition(self, repository: Repository, sha: str) -> bytes | None:
            return None

    class Link:
        async def call(self, op: str, **body: Any) -> dict[str, Any]:
            return {"owner": None} if op == "pull" else {}

    settings = config(spool=str(tmp_path))
    control = Controller(settings, Link(), GitHub(), lambda _line: None, migrations=gate)  # type: ignore[arg-type]
    asyncio.run(control.poll())
    assert reads.statuses == [(OTHER, CONTEXT, "success", "no migration")]  # refused for checks, still checked here
    assert control.refused == {(REPO.lower(), 9): OTHER}


# -- the app's reads at the double -------------------------------------------------------------------------------------


def test_the_app_reads_the_declaration_directories_and_files() -> None:
    double = CiGitHub("Iv23-test", expires_at="2027-01-15T09:00:00Z")
    double.installations[11] = Installation({REPO}, {"pull_requests": "read", "contents": "read"})
    declaration = {"series": [{"name": "runner", "dir": RUNNER.dir}]}
    double.files[(REPO, "develop", SERIES_PATH)] = json.dumps(declaration).encode()
    double.directories[(REPO, "develop", RUNNER.dir)] = ["0001_a.sql"]
    double.pull_files[(REPO, 7)] = [{"filename": f"{RUNNER.dir}/0002_x.sql", "status": "added"}]
    double.files[(REPO, "develop", IDS_PATH)] = b'{"series": ["runner"]}'
    double.blobs[(REPO, BLOB)] = b"SELECT 1;\n"

    def handler(request: httpx.Request) -> httpx.Response:
        status, headers, body = double.handle(
            request.method, request.url.path, dict(request.headers), request.url.query.decode(), request.content
        )
        return httpx.Response(status, headers=headers, content=body)

    async def sleep(_seconds: float) -> None:
        return None

    app = AppGitHub(
        config(), lambda: PEM, transport=httpx.MockTransport(handler), wall=lambda: 1_800_000_000.0, sleep=sleep
    )
    repository = config().repositories[0]

    async def main() -> tuple[Any, ...]:
        return (
            await app.series(repository, "develop"),
            await app.series(repository, "main"),
            await app.listing(repository, "develop", RUNNER.dir),
            await app.changes(repository, 7),
            await app.ids(repository, "develop", (RUNNER,)),
            await app.blob(repository, BLOB),
        )

    assert asyncio.run(main()) == (
        (RUNNER,),
        (),
        ("0001_a.sql",),
        (Change(f"{RUNNER.dir}/0002_x.sql", "added"),),
        frozenset({"runner"}),
        b"SELECT 1;\n",
    )
