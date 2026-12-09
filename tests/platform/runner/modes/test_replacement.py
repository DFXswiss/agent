"""U-RUN-modes-replacement (ADR-840 section 5): while the working mode `coordinator` is on, the task's pull request is
updated, never replaced - the pre-check of `github.create_pull_request` refuses another head or base in a repository
where the task already has a pull request (`agent_runner.github.replacement`).

The task's pull requests are real rows of `runner.operation` in PostgreSQL (`results.task_pulls` reads them); only the
hub's answer (`device_api._get`), GitHub (`access.client`) and the text gate before the refusal are replaced."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any, cast

import pytest
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from agent_runner.crypto.ids import uuid7
from agent_runner.github import access, reach, replacement, text_gate
from agent_runner.github.client import GitHubError
from agent_runner.github.op_prechecks import PRECHECKS
from agent_runner.modes import state
from agent_runner.operations import records as operations
from agent_runner.operations.extensions import CheckFailed, PrecheckRequest, PrecheckResult
from agent_runner.queries import device_api
from agent_runner.sessions import records
from tests.platform.runner.modes.support import MAIN, ORG, TASK, WG, entry, section, session

REPO = "example-org/example-repo"
GATE = PrecheckResult(data={"gate": "passed"})
NONE = object()
"""The hub answers 403/404: no registration of the task."""


class GitHub:
    """GitHub's answers for `GET /repos/{repo}/pulls/{number}` (head branch, base and `closed`, or an error)."""

    def __init__(self, pulls: dict[int, Any]) -> None:
        self.pulls = pulls
        self.calls: list[str] = []

    async def request(self, method: str, path: str) -> Any:
        self.calls.append(f"{method} {path}")
        found = self.pulls[int(path.rsplit("/", 1)[1])]
        if isinstance(found, GitHubError):
            raise found
        head, base, *closed = found
        pull_state = "closed" if closed else "open"
        return SimpleNamespace(data={"number": 1, "state": pull_state, "head": {"ref": head}, "base": {"ref": base}})


@pytest.fixture
def rig(monkeypatch: pytest.MonkeyPatch) -> Any:
    """The parts around the refusal: the text gate before it, the hub's answer and GitHub."""
    found: dict[str, Any] = {"hub": [], "targets": [], "github": GitHub({})}

    async def checked(_request: PrecheckRequest) -> PrecheckResult:
        return GATE

    async def get(_context: Any, target: str) -> Any:
        found["targets"].append(target)
        answer = found["hub"]
        if isinstance(answer, Exception):
            raise answer
        return None if answer is NONE else {"task": {"task_id": TASK}, "operations": answer}

    @asynccontextmanager
    async def client(_request: PrecheckRequest) -> AsyncIterator[Any]:
        yield found["github"]

    monkeypatch.setattr(text_gate, "checked", checked)
    monkeypatch.setattr(device_api, "_get", get)
    monkeypatch.setattr(access, "client", client)
    monkeypatch.setattr(replacement, "runtime", lambda _c: SimpleNamespace(storage_key=b"\x00" * 32))
    return found


async def opened(conn: AsyncConnection[Any], repo: str, number: int) -> None:
    """A succeeded `github.create_pull_request` of the task, as the pipeline stores it."""
    operation_id = uuid7()
    await operations.insert(
        conn,
        operation_id=operation_id,
        session_id=MAIN,
        task_id=TASK,
        wg_id=WG,
        org_id=ORG,
        vm_id="vm-00000001",
        pending_id=uuid7(),
        op_type="github.create_pull_request",
        params={"repo": repo, "head": "feature", "base": "develop", "title": "T"},
        requested_at="2026-12-09T10:00:00.000Z",
        idempotency_key=None,
        local_error=None,
        actor_id=None,
    )
    url = f"https://github.com/{repo}/pull/{number}"
    await operations.update(
        conn, operation_id, state="succeeded", result={"number": number, "url": url, "id": 1, "draft": True}
    )


def _check(
    store_dsn: str,
    params: dict[str, Any],
    *,
    mode: str | None = "coordinator",
    pulls: tuple[tuple[str, int], ...] = (),
) -> PrecheckResult:
    async def main() -> PrecheckResult:
        async with AsyncConnectionPool(store_dsn, open=False, kwargs={"autocommit": True}) as pool:
            await pool.open()
            async with pool.connection() as conn:
                if await records.get(conn, MAIN) is None:
                    await session(conn)
                    for repo, number in pulls:
                        await opened(conn, repo, number)
                await state.store(conn, section({TASK: [entry(mode)]} if mode is not None else {}))
                found = await records.get(conn, MAIN)
            request = PrecheckRequest(
                context=SimpleNamespace(pool=pool),
                operation=cast(Any, None),
                session=cast(Any, found),
                settings=cast(Any, None),
                params=params,
            )
            return await replacement.checked(request)

    return asyncio.run(main())


def pull(head: str = "feature", base: str = "develop", repo: str = REPO) -> dict[str, Any]:
    return {"repo": repo, "head": head, "base": base, "title": "T", "body": "EN:\nA change."}


def test_the_pre_check_of_a_new_pull_request_is_the_refusal_after_the_gate() -> None:
    assert PRECHECKS["github.create_pull_request"].__wrapped__ is replacement.checked  # type: ignore[attr-defined]


def test_without_the_mode_nothing_is_read(store_dsn: str, rig: Any) -> None:
    assert _check(store_dsn, pull("other"), mode=None, pulls=((REPO, 7),)) is GATE
    assert _check(store_dsn, pull("other"), mode="test") is GATE
    assert rig["targets"] == []
    assert rig["github"].calls == []


def test_the_first_pull_request_of_the_task_goes_through(store_dsn: str, rig: Any) -> None:
    # a pull request in another repository does not count; the hub names none for this one either
    assert _check(store_dsn, pull(), pulls=(("example-org/other", 3),)) is GATE
    assert rig["targets"] == [f"/v1/device/tasks/{TASK}"]
    rig["hub"] = NONE  # 403/404: no registration of the task
    assert _check(store_dsn, pull()) is GATE
    assert rig["github"].calls == []


def test_a_hub_that_does_not_answer_fails_the_check(store_dsn: str, rig: Any) -> None:
    """Silence of the hub is no proof that the task has no pull request on another device (REVIEW.md, an automatic
    write on uncertain data): the check fails instead of letting a replacement through."""
    rig["hub"] = device_api.HUB_UNAVAILABLE
    with pytest.raises(CheckFailed) as failed:
        _check(store_dsn, pull())
    assert (failed.value.code, failed.value.message) == ("upstream_error", device_api.HUB_UNAVAILABLE.message)


def test_the_same_open_head_and_base_go_through(store_dsn: str, rig: Any) -> None:
    rig["github"] = GitHub({9: ("other", "develop"), 7: ("feature", "develop")})
    upper = "Example-Org/Example-Repo"
    assert _check(store_dsn, pull(repo=upper), pulls=((upper, 9), (REPO, 7))) is GATE  # the repository case folded
    assert rig["github"].calls == [f"GET /repos/{REPO}/pulls/9", f"GET /repos/{REPO}/pulls/7"]
    assert rig["targets"] == []  # this device knows them: the hub is not asked


@pytest.mark.parametrize(("head", "base"), [("feature-2", "develop"), ("feature", "main")])
def test_another_head_or_base_is_refused_naming_the_newest_pull_request(
    store_dsn: str, rig: Any, head: str, base: str
) -> None:
    rig["github"] = GitHub({9: ("feature", "develop"), 7: ("feature", "develop")})
    with pytest.raises(CheckFailed) as refused:
        _check(store_dsn, pull(head, base), pulls=((REPO, 7), (REPO, 9)))
    assert refused.value.code == "rights_denied"
    assert refused.value.message == replacement.REFUSED.format(repo=REPO, number=9)
    assert "never replaced" in str(refused.value.message)


def test_the_same_head_and_base_of_a_closed_pull_request_are_a_replacement(store_dsn: str, rig: Any) -> None:
    """GitHub answers with the existing pull request only while it is open; after it, the same head opens a new one."""
    rig["github"] = GitHub({7: ("feature", "develop", "closed")})
    with pytest.raises(CheckFailed) as refused:
        _check(store_dsn, pull(), pulls=((REPO, 7),))
    assert refused.value.message == replacement.REFUSED.format(repo=REPO, number=7)


def test_a_github_error_fails_the_check_and_never_refuses_as_a_replacement(
    store_dsn: str, rig: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig["github"] = GitHub({7: GitHubError("unreachable", retryable=True)})
    monkeypatch.setattr(reach, "refusal", lambda _client, _repo, _error: None)
    with pytest.raises(CheckFailed) as failed:
        _check(store_dsn, pull("other"), pulls=((REPO, 7),))
    assert (failed.value.code, failed.value.message) == (
        "upstream_error",
        "The repository could not be checked at GitHub.",
    )
    access_refused = CheckFailed("repo_not_accessible", message="no access")
    monkeypatch.setattr(reach, "refusal", lambda _client, _repo, _error: access_refused)
    rig["github"] = GitHub({7: GitHubError("not_found", status=404)})
    with pytest.raises(CheckFailed) as refused:
        _check(store_dsn, pull("other"))
    assert refused.value is access_refused


def test_the_gate_refuses_first(store_dsn: str, rig: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    async def gate(_request: PrecheckRequest) -> PrecheckResult:
        raise CheckFailed("params_invalid", pointers=["/params/body"])

    monkeypatch.setattr(text_gate, "checked", gate)
    with pytest.raises(CheckFailed) as refused:
        _check(store_dsn, pull("other"), pulls=((REPO, 7),))
    assert refused.value.code == "params_invalid"
    assert rig["targets"] == []
    assert rig["github"].calls == []
