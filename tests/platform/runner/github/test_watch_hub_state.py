"""U-RUN-github ADR-1316 work package P3: the watch's state comes from the hub's reader (`agent_runner.github.watch`,
step 2) - a link whose core pull request the hub's reader keeps takes its state from the assignment's `pull` and reads
none of it at GitHub; the report names the pull request of a core link in the clear so the hub can join it; a link the
reader keeps nothing of is read at GitHub as before.

Red on the old state: every round read every linked pull request at GitHub (`GET /pulls/{n}` and the base tip) with
the task's identity, and the report never named a pull request.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from agent_runner.crypto import prnotice
from agent_runner.github import ops, watch
from agent_runner.sync.http import HubTransportError

from ..operations.kit import TASK, WG
from .conftest import REPO
from .run10_kit import R10, run10
from .test_keeper import SIGNED, guest, state
from .test_merge_base import repo, world
from .test_watch import assign, checked_out, conflicting, rows, wg_key, with_hub

UPDATED = "2026-12-21T10:00:00.000Z"


@dataclass
class Hub:
    """The hub's two routes of the watch, with the answer's `core_repos` (None: an older hub that sends none)."""

    items: list[dict[str, Any]] = field(default_factory=list)
    reports: list[dict[str, Any]] = field(default_factory=list)
    core_repos: list[str] | None = field(default_factory=lambda: [REPO.lower()])
    down: bool = False

    async def request(self, method: str, path: str, body: Any = None) -> Any:
        assert path == watch.TARGET
        if self.down:
            raise HubTransportError("unreachable")
        if method == "GET":
            answer: dict[str, Any] = {"items": self.items, "notices": []}
            if self.core_repos is not None:
                answer["core_repos"] = self.core_repos
            return answer
        self.reports += body["items"]
        return {"items": [{**{k: item[k] for k in ("wg_id", "epoch", "tag")}, "found": True} for item in body["items"]]}


def hub_pull(github: Any, **changes: Any) -> dict[str, Any]:
    """The reader's state of pull request #1 as the double holds it now: open, clean for its head and base tip."""
    head, base = repo(github).branch("feature"), repo(github).branch("main")
    return {
        "repo": REPO.lower(),
        "number": 1,
        "state": "open",
        "head": "feature",
        "head_sha": head,
        "base": "main",
        "mergeable": "clean",
        "mergeable_head_sha": head,
        "mergeable_base_sha": base,
        "mergeable_current": True,
        "updated_at": UPDATED,
        **changes,
    }


def counted(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Every client of a GitHub identity the watch opens (its reads at GitHub go through one)."""
    opened: list[str] = []
    real = ops.identity_client

    def counting(*args: Any, **kwargs: Any) -> Any:
        opened.append("client")
        return real(*args, **kwargs)

    monkeypatch.setattr(ops, "identity_client", counting)
    return opened


def core(hub: Hub, pull: dict[str, Any] | None) -> None:
    hub.items[0]["core"] = True
    if pull is None:
        hub.items[0].pop("pull", None)
    else:
        hub.items[0]["pull"] = pull


def test_the_readers_state_is_taken_and_github_is_read_only_for_a_change(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    github = start_github(world=world())
    hub = Hub()
    with_hub(monkeypatch, hub)  # type: ignore[arg-type]
    files = guest(tmp_path)
    opened = counted(monkeypatch)

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        await assign(r, hub, sid)  # type: ignore[arg-type]
        core(hub, hub_pull(github))
        opened.clear()  # the checkout above used a client too
        assert await watch.run_once(deliverer) == 1
        # the state is the hub's; the title and text are judged once (the first round), which reads the pull request
        assert (hub.reports[-1]["state"], hub.reports[-1]["pull"]) == ("clean", {"repo": REPO.lower(), "number": 1})
        assert opened == ["client"]
        # unchanged on the hub: nothing is read at GitHub at all
        assert await watch.run_once(deliverer) == 1
        assert (hub.reports[-1]["state"], opened) == ("clean", ["client"])
        # GitHub computes the merge state of a new base tip: `checking`, still nothing read here
        core(hub, hub_pull(github, mergeable_current=False))
        await watch.run_once(deliverer)
        assert (hub.reports[-1]["state"], hub.reports[-1]["reason"], opened) == ("checking", "pending", ["client"])
        # an edit of the title or text moves GitHub's `updated_at`: judged again, with a read
        core(hub, hub_pull(github, updated_at="2026-12-21T11:00:00.000Z"))
        await watch.run_once(deliverer)
        assert (hub.reports[-1]["state"], opened) == ("clean", ["client", "client"])
        for ended in ("merged", "closed"):
            core(hub, hub_pull(github, state=ended))
            await watch.run_once(deliverer)
            assert (hub.reports[-1]["state"], len(opened)) == (ended, 2)
        assert files.prompts == []

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


def test_a_conflict_of_the_readers_state_is_told_with_the_keepers_files(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A conflict GitHub computed for the current head and base tip needs no merge of the device to confirm it: the
    first round reports it, on the base tip the reader names, and its notice carries the files the keeper's merge
    names (a failed session: sealed for the hub)."""
    github = start_github(world=world())
    hub = Hub()
    with_hub(monkeypatch, hub)  # type: ignore[arg-type]
    files = guest(tmp_path)
    conflicting(github)

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        await state(r, sid, "failed")
        tag = await assign(r, hub, sid, state_name="failed")  # type: ignore[arg-type]
        core(hub, hub_pull(github, mergeable="conflict"))
        await watch.run_once(deliverer)
        report = hub.reports[-1]
        assert (report["state"], report["told_session_id"]) == ("conflict", None)
        expected = prnotice.conflict_key(
            prnotice.conflict_mac_key(await wg_key(r)),
            base_sha=repo(github).branch("main"),
            head_sha=repo(github).branch("feature"),
            tag=tag,
        )
        assert report["conflict_key"] == expected
        _actor, _conflict, text = prnotice.open_notice(
            prnotice.notice_key(await wg_key(r)), wg_id=WG, epoch=1, tag=tag, task_id=TASK, sealed=report["notice"]
        )
        assert "Conflicting files (1): src/app.py" in text
        assert [row[:2] for row in await rows(r)] == [("conflict", ["src/app.py"])]

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


@pytest.mark.parametrize(
    "case",
    [
        (lambda item: item.update(pull={**item["pull"], "number": 2}), True),  # another pull request: not trusted
        (lambda item: item.update(pull={**item["pull"], "state": "draft"}), True),  # out of form
        (lambda item: item.pop("pull"), True),  # the hub keeps no current state of it (yet)
        # another organization: the hub's coordination does not cover it, and nothing is named in the clear
        (lambda item: (item.update(core=False), item.pop("pull")), False),
    ],
)
def test_a_link_without_the_readers_state_is_read_only_where_the_hub_does_not_cover_it(
    store_dsn: str,
    start_github: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    case: tuple[Callable[[dict[str, Any]], object], bool],
) -> None:
    """A covered link without the reader's state is `checking` and read nowhere (ADR-1316 section 5, no device
    fallback); a link the hub's coordination does not cover yet (D-2) is read at GitHub as before."""
    change, covered = case
    github = start_github(world=world())
    hub = Hub()
    with_hub(monkeypatch, hub)  # type: ignore[arg-type]
    files = guest(tmp_path)
    opened = counted(monkeypatch)
    conflicting(github)

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        await assign(r, hub, sid)  # type: ignore[arg-type]
        core(hub, hub_pull(github))  # the hub's state says clean ...
        change(hub.items[0])
        opened.clear()  # the checkout above used a client too
        await watch.run_once(deliverer)
        report = hub.reports[-1]
        if covered:  # ... but it is not taken, and nothing is read at GitHub instead
            assert (opened, report["state"], report["reason"]) == ([], "checking", "pending")
            assert report["pull"] == {"repo": REPO.lower(), "number": 1}
        else:  # ... the round reads the pull request at GitHub, which reports the conflict
            assert opened == ["client"]
            assert report["state"] in ("checking", "conflict")
            assert "pull" not in report

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


def test_a_hub_that_lists_no_core_repositories_is_named_no_pull_request(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An older hub sends no `core_repos` and refuses `pull` (`extra` fields are forbidden); a repository the hub does
    not list is never named either."""
    github = start_github(world=world())
    hub = Hub(core_repos=None)
    with_hub(monkeypatch, hub)  # type: ignore[arg-type]
    files = guest(tmp_path)

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        await assign(r, hub, sid)  # type: ignore[arg-type]
        core(hub, None)
        await watch.run_once(deliverer)
        assert hub.reports[-1]["state"] == "clean"
        assert "pull" not in hub.reports[-1]
        hub.core_repos = ["octo-org/other"]
        await watch.run_once(deliverer)
        assert "pull" not in hub.reports[-1]
        hub.core_repos = [REPO.upper()]  # the hub's list is lower case; any case of it matches
        await watch.run_once(deliverer)
        assert hub.reports[-1]["pull"] == {"repo": REPO.lower(), "number": 1}
        assert hub.reports[-1]["state"] == "checking"  # covered, without the reader's state yet: read nowhere

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


SHA = "c" * 40


def pull_value(**changes: Any) -> dict[str, Any]:
    return {
        "repo": "Octo-Org/Hello",
        "number": 1,
        "state": "open",
        "head": "feature",
        "head_sha": SHA,
        "base": "main",
        "mergeable": "conflict",
        "mergeable_head_sha": SHA,
        "mergeable_base_sha": SHA,
        "mergeable_current": True,
        "updated_at": UPDATED,
        **changes,
    }


@pytest.mark.parametrize(
    "changes",
    [
        {"repo": "octo-org/other"},
        {"number": 7},
        {"state": "draft"},
        {"head": "bad..ref"},
        {"base": ""},
        {"head_sha": "short"},
        {"mergeable": "dirty"},
        {"mergeable_base_sha": "short"},
        {"mergeable_current": "yes"},
        {"updated_at": None, "number": "x"},
    ],
)
def test_a_pull_out_of_form_or_of_another_pull_request_is_ignored(changes: dict[str, Any]) -> None:
    assert watch._hub_pull(pull_value(**changes), REPO, 1) is None


def test_the_readers_state_as_the_rounds_state() -> None:
    hub = watch._hub_pull(pull_value(), REPO, 1)
    assert hub is not None
    assert hub.settled()
    assert watch._hub_found(hub).state == watch.CONFLICT
    assert watch._hub_pull("none", REPO, 1) is None
    for changes, found in (
        ({"mergeable": "clean"}, watch.CLEAN),
        ({"mergeable_current": False}, watch.CHECKING),
        ({"mergeable_head_sha": "d" * 40}, watch.CHECKING),
        ({"mergeable_base_sha": None}, watch.CHECKING),
        ({"mergeable": None}, watch.CHECKING),
        ({"state": "merged"}, watch.MERGED),
        ({"state": "closed"}, watch.CLOSED),
    ):
        other = watch._hub_pull(pull_value(**changes), REPO, 1)
        assert other is not None
        assert watch._hub_found(other).state == found, changes
