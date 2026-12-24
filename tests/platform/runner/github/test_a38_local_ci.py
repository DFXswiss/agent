"""U-RUN-github (docs/platform/pull-request-records.md, "The local CI record"): the approval gate's read of the local CI
records of a head from the hub (`agent_runner.github.a38_local_ci`) while the hub publishes `limits.local_ci_decides` -
no hub call while that flag is off, None while the comments decide, the records while they decide, and a failed read
that fails closed only once the hub said that the records decide for the repository."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from agent_cli import local_ci_gate
from agent_runner.github import a38_local_ci
from agent_runner.operations import local_ci_record, record_kinds
from agent_runner.sync.http import HubRefusal, HubTransportError

REPO = "example-org/example-repo"
HEAD = "a" * 40
DIGEST = local_ci_gate.job_digest("ruff", "Ruff lint", "ruff check .", 600.0)
JOB = {"id": "ruff", "result": "pass", "exit_code": 0, "duration_ms": 4200, "timeout_ms": 600_000, "digest": DIGEST}
RUN = {"ran_at": "2026-12-23T19:58:00.000Z", "base_sha": "e" * 40, "private": True, "omitted": None, "jobs": [JOB]}
DECIDING = {"records": True, "head_sha": HEAD, "pull": {"number": 7, "head_sha": HEAD}, "local_ci": [RUN]}
ON = {"limits": {"api": 13, "local_ci_record": True, "local_ci_decides": True}}


class Hub:
    """The hub's answers in order: a mapping is answered, an exception raised; the targets asked are kept."""

    def __init__(self, *answers: Any) -> None:
        self.answers = list(answers)
        self.asked: list[str] = []

    async def request(self, method: str, target: str) -> Any:
        assert method == "GET"
        self.asked.append(target)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


@pytest.fixture(autouse=True)
def fresh() -> Iterator[None]:
    """The hub's flag `limits.local_ci_decides` true, as the device state of a hub with the three switches on."""
    a38_local_ci.DECIDING.clear()
    record_kinds.take(ON)
    yield
    record_kinds.take({})


def test_nothing_is_asked_while_the_flag_of_the_kind_is_off(monkeypatch: pytest.MonkeyPatch) -> None:
    """The flag off (a switch off, an older hub without it, no device state yet): the comments decide without a hub
    call, and a repository whose records decided before is forgotten."""
    assert read(monkeypatch, Hub(DECIDING)) is not None
    assert sorted(a38_local_ci.DECIDING) == [REPO]
    states: list[dict[str, Any]] = [
        {},
        {"limits": {"api": 13}},
        {"limits": {"local_ci_record": True, "local_ci_decides": False}},
    ]
    for state in states:
        record_kinds.take(state)
        hub = Hub()
        assert read(monkeypatch, hub) is None
        assert hub.asked == []
        assert not a38_local_ci.DECIDING
    record_kinds.take(None)  # no state: the newest flag stays
    assert record_kinds.held("local_ci") is False
    record_kinds.take(ON)
    assert record_kinds.held("local_ci") is True


def read(monkeypatch: pytest.MonkeyPatch, hub: Hub | None, *, repo: str = REPO, head: str = HEAD) -> Any:
    monkeypatch.setattr(a38_local_ci, "runtime", lambda _context: None if hub is None else SimpleNamespace(client=hub))
    context = SimpleNamespace(identity=object())
    return asyncio.run(a38_local_ci.read(context, repo, 7, head))


def test_the_comments_decide_while_the_hub_says_so(monkeypatch: pytest.MonkeyPatch) -> None:
    hub = Hub({"records": False, "reason": "switch"}, {"records": False, "reason": "not_core"})
    assert read(monkeypatch, hub) is None
    assert read(monkeypatch, hub) is None
    assert hub.asked == [f"/v1/device/core-local-ci/{REPO}/7?head={HEAD}"] * 2
    # no hub connection, an unreachable or refusing hub, an answer outside the contract: the comments decide, as before
    assert read(monkeypatch, None) is None
    assert asyncio.run(a38_local_ci.read(None, REPO, 7, HEAD)) is None
    assert read(monkeypatch, Hub(HubTransportError("hub_unreachable"))) is None
    assert read(monkeypatch, Hub(HubRefusal(403, "forbidden"))) is None
    assert read(monkeypatch, Hub({"records": False, "reason": "other"})) is None
    assert not a38_local_ci.DECIDING


def test_the_records_of_the_head_while_they_decide(monkeypatch: pytest.MonkeyPatch) -> None:
    found = read(monkeypatch, Hub(DECIDING))
    assert found == local_ci_gate.Records(
        records=(
            local_ci_gate.Record(
                datetime(2026, 12, 23, 19, 58, tzinfo=UTC),
                "e" * 40,
                True,
                None,
                (local_ci_gate.Job("ruff", "pass", 0, 4200, 600_000, DIGEST),),
            ),
        )
    )
    assert found.unread is None
    assert sorted(a38_local_ci.DECIDING) == [REPO]
    none = read(monkeypatch, Hub({**DECIDING, "pull": None, "local_ci": []}))
    assert none == local_ci_gate.Records(records=())


def test_a_failed_read_fails_closed_once_the_records_decided(monkeypatch: pytest.MonkeyPatch) -> None:
    """After the hub said that the records decide for the repository, a read that fails names why and no report
    counts; an answer that the comments decide again ends that."""
    assert read(monkeypatch, Hub(DECIDING)) is not None
    unreachable = read(monkeypatch, Hub(HubTransportError("hub_unreachable")))
    assert unreachable == local_ci_gate.Records(unread=a38_local_ci.UNREACHABLE)
    refused = read(monkeypatch, Hub(HubRefusal(403, "forbidden")))
    assert refused.unread == a38_local_ci.REFUSED.format(code="forbidden")
    assert read(monkeypatch, None).unread == a38_local_ci.NO_HUB
    assert read(monkeypatch, Hub(), head="x").unread == a38_local_ci.BROKEN
    broken = [
        {**DECIDING, "head_sha": "b" * 40},
        {**DECIDING, "local_ci": [{**RUN, "command": "ruff check ."}]},
        {**DECIDING, "local_ci": [{**RUN, "jobs": [{**JOB, "result": "skipped"}]}]},
        {**DECIDING, "local_ci": [{**RUN, "ran_at": "2026-12-23T19:58:00Z"}]},
        {**DECIDING, "local_ci": [{**RUN, "omitted": "docs"}]},
        {**DECIDING, "local_ci": [{**RUN, "jobs": [{**JOB, "exit_code": True}]}]},
        {**DECIDING, "local_ci": [{**RUN, "jobs": [{**JOB, "duration_ms": -1}]}]},
        {**DECIDING, "pull": {"number": "7"}},
        {**DECIDING, "local_ci": None},
        [],
        # the asked pull request and the bounds of the contract
        {**DECIDING, "pull": {"number": 8, "head_sha": HEAD}},
        {**DECIDING, "pull": None},
        {**DECIDING, "local_ci": [RUN] * (a38_local_ci.MAX_RUNS + 1)},
        {**DECIDING, "local_ci": [{**RUN, "jobs": [JOB] * (local_ci_record.MAX_JOBS + 1)}]},
        {**DECIDING, "local_ci": [{**RUN, "jobs": [{**JOB, "exit_code": 2**40}]}]},
        {**DECIDING, "local_ci": [{**RUN, "jobs": [{**JOB, "timeout_ms": 1.5}]}]},
        # a time of the contract's form that is no date, unhashable values where a closed list is asked
        {**DECIDING, "local_ci": [{**RUN, "ran_at": "2026-02-31T19:58:00.000Z"}]},
        {**DECIDING, "local_ci": [{**RUN, "omitted": ["markdown"]}]},
        {**DECIDING, "local_ci": [{**RUN, "jobs": [{**JOB, "result": ["pass"]}]}]},
        {"records": False, "reason": ["switch"]},
        # the digest of a job's definition: 64 lower-case hex digits, always named
        {**DECIDING, "local_ci": [{**RUN, "jobs": [{**JOB, "digest": DIGEST.upper()}]}]},
        {**DECIDING, "local_ci": [{**RUN, "jobs": [{k: v for k, v in JOB.items() if k != "digest"}]}]},
        {**DECIDING, "extra": True},
    ]
    for answer in broken:
        assert read(monkeypatch, Hub(answer)).unread == a38_local_ci.BROKEN, answer
    assert read(monkeypatch, Hub({"records": False, "reason": "switch"})) is None
    assert read(monkeypatch, Hub(HubTransportError("hub_unreachable"))) is None
