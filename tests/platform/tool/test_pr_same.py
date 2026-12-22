"""`pr same --wg` (contracts/changes/PR-LINK-SAME.md): the tool opens the workgroup's open links with the user's keys,
finds every pull request with more than one open link and names its tags under every epoch the user holds in one
`POST /v1/workgroups/{wg}/pr-links/same`; only tags leave the tool."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest

from agent_platform import prsame, pulls
from agent_runner.crypto import context as crypto
from agent_runner.crypto.ids import uuid7
from agent_runner.crypto.log.state import WG

ORG, GROUP = uuid7(), uuid7()
KEYS = {1: bytes(range(32)), 2: bytes(range(32, 64))}
TASK, SESSION = uuid7(), uuid7()


def row(epoch: int, repo: str, number: int) -> dict[str, Any]:
    """A device's open link of the pull request under `epoch`, as the hub lists it."""
    key = KEYS[epoch]
    tag = crypto.pr_link_tag(crypto.pr_link_key(key), repo, number)
    sealed = crypto.seal_pr_link(
        crypto.pr_link_body_key(key),
        wg_id=GROUP,
        epoch=epoch,
        tag=tag,
        task_id=TASK,
        origin=f"device:{SESSION}",
        repo=repo,
        number=number,
    )
    return {
        "epoch": epoch,
        "tag": tag,
        "sealed": sealed,
        "task_id": TASK,
        "session_id": SESSION,
        "linked_by": None,
        "created_at": "2026-12-22T10:00:00.000Z",
        "outcome": None,
        "outcome_at": None,
    }


class Account:
    """The calls of the tool: the user's keys of the workgroup and the hub's answers."""

    def __init__(self, changed: int = 1) -> None:
        self.posts: list[tuple[str, Any]] = []
        self.changed = changed

    def keys(self, org: str) -> dict[tuple[str, str, int], bytes]:
        assert org == ORG
        return {(WG, GROUP, epoch): key for epoch, key in KEYS.items()}

    def call(self, method: str, path: str, body: Any = None) -> Any:
        assert method == "POST"
        self.posts.append((path, body))
        return {"changed": self.changed}


@pytest.fixture
def rows(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    listed: list[dict[str, Any]] = []

    def pages(account: Any, wg: str) -> Iterator[dict[str, Any]]:
        assert wg == GROUP
        yield from listed

    monkeypatch.setattr(pulls, "raw_pages", pages)
    monkeypatch.setattr(prsame, "find_org", lambda account, wg: ORG)
    return listed


def tags(repo: str, number: int) -> list[dict[str, Any]]:
    return [
        {"epoch": epoch, "tag": crypto.pr_link_tag(crypto.pr_link_key(KEYS[epoch]), repo, number)} for epoch in (2, 1)
    ]


def test_the_tags_of_every_pull_request_linked_twice_are_named(rows: list[dict[str, Any]]) -> None:
    rows += [row(2, "Octo/Repo", 5), row(1, "octo/repo", 5), row(1, "Octo/Other", 6), {"epoch": 1, "tag": "x"}]
    account = Account()
    found = prsame.pr_same(account, GROUP)  # type: ignore[arg-type]
    assert found == {
        "wg_id": GROUP,
        "pulls": [{"repo": "octo/repo", "number": 5, "open_links": 2, "changed": 1}],
        "unopened": 1,
        "dry_run": False,
    }
    assert account.posts == [(f"/v1/workgroups/{GROUP}/pr-links/same", {"places": tags("octo/repo", 5)})]
    # no repository or number leaves the tool
    assert "octo" not in str(account.posts).lower()


def test_a_dry_run_sends_nothing(rows: list[dict[str, Any]]) -> None:
    rows += [row(2, "Octo/Repo", 5), row(1, "Octo/Repo", 5)]
    account = Account()
    found = prsame.pr_same(account, GROUP, dry_run=True)  # type: ignore[arg-type]
    assert found["pulls"] == [{"repo": "octo/repo", "number": 5, "open_links": 2, "changed": None}]
    assert account.posts == []
