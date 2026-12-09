"""U-RUN-modes-replacement (ADR-840 section 5): while the working mode `coordinator` is on, the task's pull request is
updated, never replaced - the pre-check of `github.create_pull_request` refuses another head or base in a repository
where the task already has a pull request (`agent_runner.github.replacement`)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any, cast

import pytest
from psycopg_pool import AsyncConnectionPool

from agent_runner.github import access, reach, replacement, text_gate
from agent_runner.github.client import GitHubError
from agent_runner.github.op_prechecks import PRECHECKS
from agent_runner.modes import state
from agent_runner.operations import results
from agent_runner.operations.extensions import CheckFailed, PrecheckRequest, PrecheckResult
from agent_runner.sessions import records
from tests.platform.runner.modes.support import MAIN, TASK, WG, entry, section, session

REPO = "example-org/example-repo"
GATE = PrecheckResult(data={"gate": "passed"})


class GitHub:
    """GitHub's answers for `GET /repos/{repo}/pulls/{number}` (head branch and base, or an error)."""

    def __init__(self, pulls: dict[int, Any]) -> None:
        self.pulls = pulls
        self.calls: list[str] = []

    async def request(self, method: str, path: str) -> Any:
        self.calls.append(f"{method} {path}")
        found = self.pulls[int(path.rsplit("/", 1)[1])]
        if isinstance(found, GitHubError):
            raise found
        head, base, *closed = found
        state = "closed" if closed else "open"
        return SimpleNamespace(data={"number": 1, "state": state, "head": {"ref": head}, "base": {"ref": base}})


@pytest.fixture
def rig(monkeypatch: pytest.MonkeyPatch) -> Any:
    """The parts around the refusal: the text gate before it, the task's pull requests and GitHub."""
    found: dict[str, Any] = {"local": set(), "hub": set(), "asked": [], "github": GitHub({})}

    async def checked(_request: PrecheckRequest) -> PrecheckResult:
        return GATE

    async def task_pulls(
        _context: Any, _pool: Any, task_id: str, *, wg_id: str, storage_key: bytes, hub: bool = False
    ) -> set[tuple[str, int]]:
        found["asked"].append((task_id, wg_id, storage_key, hub))
        return set(found["hub" if hub else "local"])

    @asynccontextmanager
    async def client(_request: PrecheckRequest) -> AsyncIterator[Any]:
        yield found["github"]

    monkeypatch.setattr(text_gate, "checked", checked)
    monkeypatch.setattr(results, "task_pulls", task_pulls)
    monkeypatch.setattr(access, "client", client)
    monkeypatch.setattr(replacement, "runtime", lambda _c: SimpleNamespace(storage_key=b"key"))
    return found


def _check(store_dsn: str, params: dict[str, Any], *, mode: str | None = "coordinator") -> PrecheckResult:
    async def main() -> PrecheckResult:
        async with AsyncConnectionPool(store_dsn, open=False, kwargs={"autocommit": True}) as pool:
            await pool.open()
            async with pool.connection() as conn:
                if await records.get(conn, MAIN) is None:
                    await session(conn)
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
    rig["local"].add((REPO, 7))
    assert _check(store_dsn, pull("other"), mode=None) is GATE
    assert _check(store_dsn, pull("other"), mode="test") is GATE
    assert rig["asked"] == []
    assert rig["github"].calls == []


def test_the_first_pull_request_of_the_task_goes_through(store_dsn: str, rig: Any) -> None:
    rig["local"].add(("example-org/other", 3))  # another repository does not count
    assert _check(store_dsn, pull()) is GATE
    assert rig["asked"] == [(TASK, WG, b"key", False), (TASK, WG, b"key", True)]
    assert rig["github"].calls == []


def test_the_same_head_and_base_go_through(store_dsn: str, rig: Any) -> None:
    rig["local"].update({(REPO, 9), (REPO, 7)})
    rig["github"] = GitHub({9: ("other", "develop"), 7: ("feature", "develop")})
    assert _check(store_dsn, pull(repo="Example-Org/Example-Repo")) is GATE  # the repository case folded
    assert rig["github"].calls == [f"GET /repos/{REPO}/pulls/9", f"GET /repos/{REPO}/pulls/7"]
    assert [asked[3] for asked in rig["asked"]] == [False]  # this device knows them: the hub is not asked


@pytest.mark.parametrize(("head", "base"), [("feature-2", "develop"), ("feature", "main")])
def test_another_head_or_base_is_refused_naming_the_newest_pull_request(
    store_dsn: str, rig: Any, head: str, base: str
) -> None:
    rig["hub"].update({(REPO, 9), (REPO, 7)})  # registered on another device (a session that moved)
    rig["github"] = GitHub({9: ("feature", "develop"), 7: ("feature", "develop")})
    with pytest.raises(CheckFailed) as refused:
        _check(store_dsn, pull(head, base))
    assert refused.value.code == "rights_denied"
    assert refused.value.message == replacement.REFUSED.format(repo=REPO, number=9)
    assert "never replaced" in str(refused.value.message)


def test_the_same_head_and_base_of_a_closed_pull_request_are_a_replacement(store_dsn: str, rig: Any) -> None:
    """GitHub answers with the existing pull request only while it is open; after it, the same head opens a new one."""
    rig["local"].add((REPO, 7))
    rig["github"] = GitHub({7: ("feature", "develop", "closed")})
    with pytest.raises(CheckFailed) as refused:
        _check(store_dsn, pull())
    assert refused.value.message == replacement.REFUSED.format(repo=REPO, number=7)


def test_a_github_error_fails_the_check_and_never_refuses_as_a_replacement(
    store_dsn: str, rig: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig["local"].add((REPO, 7))
    rig["github"] = GitHub({7: GitHubError("unreachable", retryable=True)})
    monkeypatch.setattr(reach, "refusal", lambda _client, _repo, _error: None)
    with pytest.raises(CheckFailed) as failed:
        _check(store_dsn, pull("other"))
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
    rig["local"].add((REPO, 7))
    with pytest.raises(CheckFailed) as refused:
        _check(store_dsn, pull("other"))
    assert refused.value.code == "params_invalid"
    assert rig["asked"] == []
