"""The migration status of the CI controller (HOT-54, `agent_runner.ci.migrations`): every open pull request of a base
that declares `.agent/migrations.json` gets `agent/migrations`, posted again only when it changes - for example when
the base took the number meanwhile - and reads that fail leave the pull request for the next poll; in a series that
takes IDs (ADR-504 section 6) the open pull request with the lowest number keeps a shared ID and the requirements of
new migrations are read once per head. The reads of the app (`AppGitHub.series`, `listing`, `changes`, `blob`) against
the CI GitHub double are at the end."""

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
from agent_runner.github import gitobj
from agent_runner.github.migration_numbers import CONTEXT, SERIES_PATH, Change, Released, Series, SeriesError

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

    async def listing(self, repository: Repository, ref: str, directory: str) -> tuple[str, ...]:
        self.calls.append(("listing", (ref, directory)))
        self._fail("listing")
        return self.listings[(ref, directory)]

    async def changes(self, repository: Repository, number: int) -> tuple[Change, ...]:
        self.calls.append(("changes", number))
        self._fail("changes")
        return self.files[number]

    async def blob(self, repository: Repository, sha: str) -> bytes:
        self.calls.append(("blob", sha))
        self._fail("blob")
        return self.blobs[sha]

    async def released(self, repository: Repository, ref: str, directory: str) -> Released:
        self.calls.append(("released", (ref, directory)))
        return Released()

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


def test_the_controller_runs_the_gate_for_every_repository(tmp_path: Path) -> None:
    gate, reads, _logs, _failed = _gate()

    class GitHub:
        async def open_pulls(self, repository: Repository) -> list[Pull]:
            return [Pull(9, OTHER, "develop")]

        async def definition(self, repository: Repository, ref: str) -> bytes | None:
            return None

        async def light_workflows(self, repository: Repository) -> tuple[str, ...] | None:
            return None  # no `lifecycle.light_workflows`: the repository keeps the gate (ADR-902, 2026-12-18)

        async def first_review(self, repository: Repository, number: int, sha: str) -> bool:
            return False  # no Review 1 comment: the gate of GitHub Actions is not started (ADR-1145)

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
        )

    assert asyncio.run(main()) == (
        (RUNNER,),
        (),
        ("0001_a.sql",),
        (Change(f"{RUNNER.dir}/0002_x.sql", "added"),),
    )


# -- series with IDs (ADR-504 section 6) -----------------------------------------------------------------------------

T1, T3 = 20261203101530, 20261203130000


def _ids_gate() -> tuple[MigrationGate, FakeReads, list[str], list[str]]:
    gate, reads, logs, failed = _gate()
    reads.declared["develop"] = (Series("runner", RUNNER.dir, ids=True), HUB)
    reads.listings[("develop", RUNNER.dir)] = ("0001_a.sql", "0002_b.sql", f"{T1}_c.sql")
    reads.blobs = {"1" * 40: b"-- requires: 0002_b\n", "2" * 40: b"-- requires: 0009_gone\n"}
    reads.files = {
        21: (Change(f"{RUNNER.dir}/{T3}_mine.sql", "added", sha="1" * 40),),
        22: (Change(f"{RUNNER.dir}/{T3}_theirs.sql", "added"),),
        23: (Change(f"{RUNNER.dir}/{T3 + 5}_broken.sql", "added", sha="2" * 40),),
        24: (Change(f"{RUNNER.dir}/0003_numbered.sql", "added"),),
    }
    return gate, reads, logs, failed


def test_ids_the_lowest_number_keeps_an_id_and_requirements_are_read_once_per_head() -> None:
    gate, reads, _logs, _failed = _ids_gate()
    pulls = [
        Pull(21, SHA, "develop"),
        Pull(22, NEW, "develop"),
        Pull(23, OTHER, "develop"),
        Pull(24, "e" * 40, "develop"),
    ]
    _poll(gate, pulls)
    assert reads.statuses == [
        (SHA, CONTEXT, "success", f"runner {T3} free; also added by #22: the lowest number keeps it"),
        (NEW, CONTEXT, "failure", f"not mergeable: runner ID {T3} is not unique, use {T3 + 1}"),
        (
            OTHER,
            CONTEXT,
            "failure",
            f"not mergeable: runner {T3 + 5}_broken.sql requires a migration that is missing or not older",
        ),
        (
            "e" * 40,
            CONTEXT,
            "failure",
            f"not mergeable: runner 0003_numbered.sql is not <id>_<name>.sql (scripts/new_migration.py), use {T1 + 1}",
        ),
    ]
    assert [call for call in reads.calls if call[0] == "blob"] == [("blob", "1" * 40), ("blob", "2" * 40)]
    reads.calls.clear()
    _poll(gate, pulls)
    assert [call for call in reads.calls if call[0] in ("blob", "changes")] == []
    assert len(reads.statuses) == 4


def test_ids_a_blob_that_cannot_be_read_waits_for_the_next_poll() -> None:
    gate, reads, logs, failed = _ids_gate()
    reads.fail = {"blob": ["server_error"]}
    _poll(gate, [Pull(21, SHA, "develop")])
    assert reads.statuses == []
    assert "ci.migrations_failed call=blob error=server_error" in logs
    assert failed == ["migrations_blob"]
    _poll(gate, [Pull(21, SHA, "develop")])
    assert reads.statuses == [(SHA, CONTEXT, "success", f"runner {T3} free on develop")]


def test_ids_an_unread_pull_request_holds_the_pull_requests_of_its_base_that_add_an_id() -> None:
    """#21 and #22 share an ID; while #21 cannot be read, #22 is not judged as if #21 did not exist. #24 adds no ID and
    #9 no migration: they do not depend on #21 and get their status."""
    pulls = [
        Pull(21, SHA, "develop"),
        Pull(22, NEW, "develop"),
        Pull(24, "e" * 40, "develop"),
        Pull(9, OTHER, "develop"),
    ]
    for call in ("blob", "changes"):
        gate, reads, _logs, _failed = _ids_gate()
        reads.files[9] = (Change("README.md", "modified"),)
        reads.fail = {call: ["server_error"]}
        _poll(gate, pulls)
        assert [(status[0], status[2]) for status in reads.statuses] == [("e" * 40, "failure"), (OTHER, "success")], (
            call
        )
        _poll(gate, pulls)
        assert [status[2] for status in reads.statuses[2:]] == ["success", "failure"], call
    # the base's directory cannot be read: nothing that touches it is assessed
    gate, reads, _logs, _failed = _ids_gate()
    reads.fail = {"listing": ["server_error"]}
    _poll(gate, pulls[:2])
    assert reads.statuses == []


def test_the_app_reads_a_blob() -> None:
    double = CiGitHub("Iv23-test", expires_at="2027-01-15T09:00:00Z")
    double.installations[11] = Installation({REPO}, {"pull_requests": "read", "contents": "read"})
    content = b"-- requires: 0001_a\n"
    double.blobs[(REPO.lower(), gitobj.blob_sha(content))] = content
    # a blob of a SHA-256 repository: 64 digits on the route, checked in SHA-256
    double.blobs[(REPO.lower(), gitobj.blob_sha(content, gitobj.SHA256))] = content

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

    async def main(sha: str) -> bytes:
        return await app.blob(repository, sha)

    assert asyncio.run(main(gitobj.blob_sha(content))) == b"-- requires: 0001_a\n"
    assert asyncio.run(main(gitobj.blob_sha(content, gitobj.SHA256))) == b"-- requires: 0001_a\n"
