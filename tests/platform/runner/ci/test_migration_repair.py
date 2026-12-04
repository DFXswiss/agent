"""The status `agent/migrations` of a pull request that repairs a duplicate on the base (ADR-504 sections 6 and 7):
`released.txt` of the base is read once per poll and base for the series a pull request renames a file in, and a read
that fails leaves the pull request for the next poll. The app's read (`AppGitHub.released`) against the CI GitHub
double is at the end."""

from __future__ import annotations

import asyncio
from typing import Any

import httpx

from agent_doubles.ci.github import CiGitHub, Installation
from agent_runner.ci.github import AppGitHub, Pull
from agent_runner.ci.migrations import MigrationGate
from agent_runner.ci.repos import Repository
from agent_runner.github.migration_numbers import CONTEXT, REPAIR_TEXT, Change, Released

from .kit import REPO, SHA, config
from .test_migrations import HUB, NEW, PEM, RUNNER, FakeReads

SEED = Released({"0001_a": 1}, 1)
TRUSTED = Released({"0001_a": 1, "0002_b": 2}, 1)


class RepairReads(FakeReads):
    """The fake reads with `released.txt` per (ref, directory)."""

    def __init__(self) -> None:
        super().__init__()
        self.records: dict[tuple[str, str], Released] = {("develop", RUNNER.dir): SEED}
        self.listings[("develop", RUNNER.dir)] = ("0001_a.sql", "0002_b.sql", "0002_c.sql", "released.txt")
        self.files = {
            30: (Change(f"{RUNNER.dir}/0003_c.sql", "renamed", f"{RUNNER.dir}/0002_c.sql", changes=0),),
            31: (Change(f"{RUNNER.dir}/0003_c.sql", "renamed", f"{RUNNER.dir}/0002_c.sql", changes=0),),
        }

    async def released(self, repository: Repository, ref: str, directory: str) -> Released:
        self.calls.append(("released", (ref, directory)))
        self._fail("released")
        return self.records[(ref, directory)]


def _gate() -> tuple[MigrationGate, RepairReads, list[str], list[str]]:
    reads, logs, failed = RepairReads(), list[str](), list[str]()
    return MigrationGate(reads, logs.append, failed=failed.append), reads, logs, failed


def _poll(gate: MigrationGate, pulls: list[Pull]) -> None:
    asyncio.run(gate.poll(config().repositories[0], pulls))


def test_a_repair_is_held_until_released_txt_is_trusted() -> None:
    gate, reads, _logs, _failed = _gate()
    pulls = [Pull(30, SHA, "develop"), Pull(31, NEW, "develop")]
    _poll(gate, pulls)
    assert reads.statuses == [
        (SHA, CONTEXT, "failure", f"not mergeable: runner renames 0002_c.sql: {REPAIR_TEXT}"),
        (NEW, CONTEXT, "failure", f"not mergeable: runner renames 0002_c.sql: {REPAIR_TEXT}"),
    ]
    assert [call for call in reads.calls if call[0] == "released"] == [("released", ("develop", RUNNER.dir))]
    # a release above the seed is listed: the repair is let through
    reads.records[("develop", RUNNER.dir)] = TRUSTED
    _poll(gate, pulls)
    assert reads.statuses[-1][2:] == ("success", "runner 0003 free; also taken by #30: whoever merges second renumbers")


def test_a_failed_read_of_released_txt_waits_for_the_next_poll() -> None:
    gate, reads, logs, failed = _gate()
    reads.fail = {"released": ["server_error"]}
    _poll(gate, [Pull(30, SHA, "develop")])
    assert reads.statuses == []
    assert "ci.migrations_failed call=released error=server_error" in logs
    assert failed == ["migrations_released"]
    _poll(gate, [Pull(30, SHA, "develop")])
    assert reads.statuses == [(SHA, CONTEXT, "failure", f"not mergeable: runner renames 0002_c.sql: {REPAIR_TEXT}")]
    assert ("released", ("develop", HUB.dir)) not in reads.calls  # the hub renames nothing


def test_the_app_reads_released_txt() -> None:
    double = CiGitHub("Iv23-test", expires_at="2027-01-15T09:00:00Z")
    double.installations[11] = Installation({REPO}, {"pull_requests": "read", "contents": "read"})
    double.files[(REPO.lower(), "develop", f"{RUNNER.dir}/released.txt")] = b"# seed 1\n0001_a 1\n0002_b 2\n"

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

    async def main() -> tuple[Any, Any]:
        return await app.released(repository, "develop", RUNNER.dir), await app.released(repository, "develop", "x")

    assert asyncio.run(main()) == (TRUSTED, Released())
