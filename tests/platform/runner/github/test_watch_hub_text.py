"""U-RUN-github (pull request #3054): what the conflict watch and the outcome round still send to GitHub where the hub
answers, counted against the GitHub double.

- A due title and text the hub judged itself (`text_kept` of the assignment's `pull`): the round reports no code under
  the hub's mark and sends nothing (`watch._hub_kept`).
- A due text the device judges before GitHub counted the changed files: the count is the hub's (`changed_files`).
- The review facts of several merged pull requests: the repository's rule is read once per round
  (`obligations.Kept.rules`).

Red on the old state: a due text cost the query, the rule's files and the list of the changed files at every move of the
base, and every merged pull request read the repository and its override again.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.contexts import obligations, outcomes
from agent_runner.github import absent, watch

from .conftest import REPO
from .run10_kit import R10, no_git, run10
from .test_merge_base import advance, world
from .test_pull_obligations import ObligedHub, policy
from .test_pull_outcomes import contexts, merge, opened, session_state
from .test_watch import RULES, assign, checked_out, with_hub
from .test_watch_hub_state import MARK, NEWER, CoreHub, core, hub_pull, link, pull_value
from .watch_kit import SIGNED, guest


def core_reads(lines: list[str]) -> list[str]:
    """The requests on the `core` budget: every one but a GraphQL query."""
    return [line for line in lines if line != "POST /graphql"]


def test_a_text_the_hub_judged_itself_costs_no_request(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same due text without and with the hub's judgement: a round of before sends the query, the rule's files and
    the list of the changed files, a round with `text_kept` nothing at all, and the same codes go back."""
    github = start_github(world=world())
    advance(github, "main", {"CONTRIBUTING.md": RULES})
    hub = CoreHub()
    with_hub(monkeypatch, hub)
    files = guest(tmp_path)

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        await assign(r, hub, sid)

        async def round_of(**changes: Any) -> list[str]:
            core(hub, hub_pull(github, **changes))
            before = len(r.journal())
            assert await watch.run_once(deliverer) == 1
            return list(r.journal()[before:])

        old = await round_of()
        assert "POST /graphql" in old
        assert len(core_reads(old)) >= 2, old
        print("core requests of a round, before:", len(core_reads(old)), core_reads(old))
        kept = watch.memory(deliverer.env.context)
        assert kept.texts  # judged by this device: its codes are broken ones of the double's text
        assert await round_of(text_mark=NEWER, text_kept=True) == []
        report = hub.reports[-1]
        assert (report["text"], report["pull"]["text_mark"]) == ([], NEWER)
        assert (kept.texts, kept.text_own, kept.text_told) == ({}, {}, {})

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


def test_the_hubs_count_of_the_changed_files_saves_its_read(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """GitHub has not settled the pull request in the first round, so its query names no count: with the hub's count
    for the head the round asks the query once, without it twice; a count of another head is not taken."""
    queries: dict[str, int] = {}
    for name, changes in (("none", {}), ("hub", {"changed_files": 1}), ("moved", {"head_sha": "e" * 40})):
        github = start_github(world=world())
        hub = CoreHub()
        with_hub(monkeypatch, hub)
        folder = tmp_path / name
        folder.mkdir()
        files = guest(folder)

        async def body(
            r: R10, name: str = name, changes: dict[str, Any] = changes, hub: CoreHub = hub, github: Any = github
        ) -> None:
            sid, deliverer = await checked_out(r)
            await assign(r, hub, sid)
            core(hub, hub_pull(github, **{"changed_files": 1, **changes} if name == "moved" else changes))
            before = len(r.journal())
            await watch.run_once(deliverer)
            queries[name] = r.journal()[before:].count("POST /graphql")
            assert hub.reports[-1]["pull"]["text_mark"] == MARK

        run10(store_dsn, github, folder, body, guest=files, extra=SIGNED)
    assert queries == {"none": 2, "hub": 1, "moved": 2}


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({}, (False, None)),
        ({"text_due": True, "text_kept": True, "changed_files": 0}, (True, 0)),
        ({"text_kept": True}, (False, None)),  # nothing is due: nothing to report
        ({"text_due": True, "text_kept": "yes", "changed_files": True}, (False, None)),
        ({"text_due": True, "changed_files": -1}, (False, None)),
    ],
)
def test_the_hubs_judgement_and_count_are_taken_only_in_form(
    changes: dict[str, Any], expected: tuple[bool, int | None]
) -> None:
    found = watch._hub_pull(pull_value(**changes), "octo-org/hello", 1)
    assert found is not None
    assert (found.text_kept, found.changed_files) == expected


def test_a_kept_text_forgets_only_the_judgement_of_its_own_pull_request() -> None:
    kept = watch.memory(SimpleNamespace())
    own, other = link().candidate_key, link(number=2).candidate_key
    for key in (own, other):
        kept.texts[key] = ("key", [], datetime.now(UTC))
    hub = watch._hub_pull(pull_value(text_due=True, text_kept=True), "octo-org/hello", 1)
    assert hub is not None
    found = watch.Found(watch.CONFLICT)
    watch._hub_kept(kept, link(), hub, found)
    assert (found.text_codes, found.text_mark, set(kept.texts)) == ([], MARK, {other})


async def never(*_args: Any) -> bool:
    """No listing answers for a missing file: it is asked every time, as before."""
    return False


class Forgetful(dict[tuple[str, str], Any]):
    """A round's kept rules that never hold one: every pull request reads the rule itself, as before."""

    def __contains__(self, key: object) -> bool:
        return False


def test_the_review_facts_of_a_round_read_the_repositorys_rule_once(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Three merged pull requests whose facts the hub asks for: the repository's override is read once in the round
    (3 times before), and not again in the next round that needs the rule, while its directory stays the same."""
    no_git(monkeypatch)  # the way over REST: over the Git protocol the override costs no counted request
    policy(tmp_path, monkeypatch)
    github = start_github(world=world())
    merge(github)

    async def body(r: R10) -> None:
        sid = await r.session()
        await session_state(r, sid, "idle")
        for index in range(3):
            await opened(r, sid, link=(1, f"{index}" * 42 + "A"))
        env = contexts(r, ObligedHub(), tmp_path)

        def rule_reads(lines: list[str]) -> tuple[int, int]:
            override = [line for line in lines if "/contents/" in line and "approval" in line]
            return lines.count(f"GET /repos/{REPO}"), len(override)

        await outcomes.round(env)
        assert len(obligations.kept(env).merged) == 3
        assert rule_reads(list(r.journal())) == (1, 1)
        obligations.kept(env).merged.clear()
        before = len(r.journal())
        await outcomes.round(env)
        # the repository answers 304, which the double's journal leaves out; an override that is not there has no ETag,
        # so the listing of its directory answers for it (`github.absent`)
        assert rule_reads(list(r.journal())[before:]) == (0, 0)
        # without the round's kept rule, as before: once for every merged pull request
        kept = obligations.kept(env)
        kept.merged.clear()
        kept.rules = Forgetful()
        monkeypatch.setattr(absent, "_unlisted", never)
        before = len(r.journal())
        await outcomes.round(env)
        assert rule_reads(list(r.journal())[before:]) == (0, 3)

    run10(store_dsn, github, tmp_path, body)
