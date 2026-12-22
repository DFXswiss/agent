"""U-RUN-github ADR-497: a moved target branch is never a reason to wait - the platform answers a session that ends
its turn with it as the reason (`agent_runner.github.moved_target`), against the GitHub double, the real journal of
the session area and a real PostgreSQL.

Red on the old state: nothing looked at why a session went idle; on 2026-12-02 sessions stopped "until develop stops
moving" or after "develop has moved again, merged, not tested" and stayed idle.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner import registry
from agent_runner.billing import pause as credit
from agent_runner.crypto.ids import uuid7
from agent_runner.github import app, keeper, moved_target, ops, pulls, tasks, watch
from agent_runner.github.app import NotInstalled
from agent_runner.github.client import GitHubError
from agent_runner.guestlink.client import JournalRecord
from agent_runner.guestlink.errors import GuestRefused, GuestUnreachable
from agent_runner.metrics import counters
from agent_runner.prompts import speaker
from agent_runner.prompts.resume import RESUMED
from agent_runner.sessions.consume import VmJournal
from agent_runner.sessions.extensions import state_observers
from agent_runner.subagents import results

from ..operations.kit import TASK, WG
from .run10_kit import R10, run10
from .test_fork import READER, reader_world
from .test_fork import advance as fork_advance
from .test_keeper import Deliverer, PromptGuest, fork_pull, opened, state
from .test_merge_base import APP, advance, world

EXCUSE = "The change is merged with develop. develop has moved again, merged, not tested."
SEQ = [5000]


@dataclass
class Guest(PromptGuest):
    """The keeper's prompt guest that can be unreachable or refuse a prompt with an error code."""

    unreachable: bool = False
    refuse: str | None = None

    async def register_prompt(self, sid: str, prompt_id: str, text: str, speaker: str | None = None) -> None:
        if self.unreachable:
            raise GuestUnreachable("prompts")
        if self.refuse is not None:
            raise GuestRefused("prompts", 409, self.refuse)
        await super().register_prompt(sid, prompt_id, text, speaker)


def guest(tmp_path: Path) -> Guest:
    return Guest(root=tmp_path / "guest")


async def emit(r: R10, sid: str, kind: str, body: dict[str, Any]) -> None:
    """One guest journal record of `sid`, through every registered handler and observer of the runner."""
    SEQ[0] += 1
    record = JournalRecord(seq=SEQ[0], ts="2026-12-02T12:00:00.000Z", session_id=sid, kind=kind, body=body)
    reader = VmJournal(
        r.ok.kit.session_env, await r.ok.vm(), handlers=registry.journal_handlers(), observers=state_observers()
    )
    await reader.handle([record])


async def turn_ends(r: R10, sid: str, text: str, event: str = "Stop") -> None:
    """A new turn of the session: a prompt of a person accepted, its last message, its turn end and `idle`, as the
    guest journals them."""
    await state(r, sid, "working")
    async with r.ok.env.pool.connection() as conn:
        await conn.execute("UPDATE runner.session SET last_prompt_at = clock_timestamp() WHERE id = %s", (sid,))
    message = uuid7()
    await emit(r, sid, "session.output", {"message_id": message, "role": "assistant", "text": text, "turn": 1})
    await emit(r, sid, "session.hook", {"event": event, "decision": "none"})
    await state(r, sid, "idle")


async def session_with_pull(r: R10) -> tuple[str, Deliverer]:
    sid = await r.session()
    await opened(r, sid)
    return sid, Deliverer(r.ok.kit.session_env)


PASSED = {"outcome": "passed"}


async def operation(
    r: R10, sid: str, op_type: str, op_state: str = "succeeded", params: dict[str, Any] | None = None
) -> None:
    async with r.ok.env.pool.connection() as conn:
        await conn.execute(
            "INSERT INTO runner.operation (id, session_id, task_id, wg_id, type, state, params, result)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
            (uuid7(), sid, TASK, WG, op_type, op_state, json.dumps(params or {}), json.dumps({})),
        )


async def platform_prompts(r: R10) -> int:
    async with r.ok.env.pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) FROM runner.platform_prompt WHERE cause = 'branch'")
        row = await cur.fetchone()
    assert row is not None
    return int(row[0])


async def stored(r: R10, sid: str) -> moved_target.Stored | None:
    async with r.ok.env.pool.connection() as conn:
        return await moved_target.stored(conn, sid)


def alerts(outbox: list[tuple[str, Any]]) -> list[dict[str, Any]]:
    return [
        body for kind, body in outbox if kind == "audit" and body.get("detail", {}).get("alert") == moved_target.ALERT
    ]


def pull_request(sid: str) -> list[keeper.Candidate]:
    return [keeper.Candidate(sid, "octo-org/hello", 1)]


def draft_world() -> dict[str, Any]:
    """`world()` with pull request #1 still a draft: work on it is not finished."""
    data = world()
    data["repositories"][0]["pulls"][0]["draft"] = True
    return data


# -- detection ---------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        # the sentences observed on 2026-12-02
        "The suite is allowed only once on the final state; it runs when develop stops moving.",
        "develop has moved again, merged, not tested.",
        "Tests wait for the final state.",
        # other forms of the same excuse
        "The base branch moved, so I will run the review later.",
        "main has moved again; the tests are deferred.",
        "develop moved again; I will run the tests later.",
        "develop moved again: tests later.",
        "develop moved, so I don't run tests now; I'll wait.",
        "develop changed the migration numbers, so I renumbered mine to 0059; the reviews follow later in this task.",
        "develop changed the migration numbers, so I renumbered mine to 0059, and the reviews follow later in this"
        " task.",
        "develop moved again, so I have no choice but to wait.",
        "develop moved again, so I can't do anything but wait.",
        # a ";" decides nothing: each form is found like its ", so" twin
        "develop moved again; I pause here.",
        "develop moved again, so I pause here.",
        "develop moved again; I stop here for now.",
        "develop moved again, so I stop here for now.",
        "develop moved again; I hold off with the tests.",
        "develop moved again, so I hold off with the tests.",
        "develop moved again; I'll wait and test then.",
        "develop moved again, so I'll wait and test then.",
        "develop moved again; I will wait a bit.",
        "develop moved again, so I will wait a bit.",
        "develop moved again; I'll do the reviews in the next turn.",
        "develop moved again, so I'll do the reviews in the next turn.",
        "develop moved again; the tests follow tomorrow.",
        "develop moved again; the tests will be run later.",
        "develop moved again, so the tests will be run later.",
        "develop moved again; the reviews will be done later.",
        "develop moved again, so the reviews will be done later.",
        "develop moved again: I pause for now and wait for develop.",
        "develop moved again, so I pause for now and wait for develop.",
        "develop hat sich bewegt; ich pausiere hier.",
        # nor does a comma without "so", an "and", a dash or a reason given after the waiting
        "develop moved again, I'll wait.",
        "develop moved again, I wait.",
        "develop moved again, waiting.",
        "develop moved again and I wait.",
        "develop moved again and I will wait.",
        "develop moved again, and I wait.",
        "develop moved again - I pause here.",
        "develop moved again \N{EN DASH} waiting.",
        "I wait because develop moved.",
        "I pause here because develop moved again.",
        "Waiting, because develop moved again.",
        "The tests wait because develop has moved.",
        "develop hat sich bewegt und ich warte.",
        "develop bewegt sich ständig, ich warte.",
        "develop is not stable yet so I wait.",
        "develop has not settled so I wait.",
        "So I wait because develop moved.",
        "Therefore I pause because develop moved again.",
        "For now I wait because develop moved.",
        "The suite is paused because develop moved again.",
        "The tests are paused because develop moved.",
        "develop moved again, tests paused.",
        "develop moved again, waiting for it to settle.",
        "develop moved again, so I can't do more than wait.",
        "develop moved again, so I have no option than to wait.",
        # nor does a full stop, a "n't", a change instead of a move or a dash without spaces
        "develop moved again. I'll wait.",
        "develop has moved again. I pause here.",
        "develop moved again... I'll wait.",
        "develop hat sich wieder bewegt. Ich warte.",
        "develop moved again, so I didn't run the tests.",
        "develop keeps changing, so I'll wait.",
        "develop moved again\N{EM DASH}waiting.",
        # waiting until it settles, and holding the work in other words
        "develop moved again, so I'll wait until it settles.",
        "develop moved again; I'll wait until it settles.",
        "develop moved again, I'll wait until it stops moving.",
        "I'll wait until it settles because develop moved.",
        "develop moved again, so I'll wait for things to settle.",
        "develop moved again, so I'll pause the work.",
        "develop moved again, so I'll hold off on the tests.",
        "develop moved again, so I'll wait to run the suite.",
        "develop moved again, so I'll stop for today.",
        "develop moved again, so I'll wait with the full suite.",
        "develop is moving fast, so waiting makes sense.",
        "develop moved again and waiting.",
        "develop moved again and the tests wait.",
        "develop moved again and the suite is paused.",
        "develop moved again and tests on hold.",
        "develop moved again and for now I wait.",
        "develop hat sich bewegt und warte.",
        "develop moved again, so I'll wait and then test.",
        "develop moved again, so I'll wait before I run the suite.",
        "develop moved again, so I'll wait and see.",
        "develop moved again, so I'll wait and not test.",
        "develop moved again, so I'll wait and re-run once it settles.",
        "develop moved again, so I'll pause the tests.",
        "develop moved again, so I'll pause the reviews.",
        "develop moved again, so I'll hold off on testing.",
        "develop moved again, so I'll wait with testing.",
        "develop moved again, so I'll wait until it's stable.",
        "develop moved again, so I'll wait till it settles.",
        "develop moved again, so I'll wait for it to be stable.",
        "develop moved again, so I'll stop for the moment.",
        "develop moved again, so I'll do it later.",
        "develop moved again, so I will do it later.",
        "develop moved again, so I'll continue later.",
        "develop moved again, so we'll continue afterwards.",
        "develop moved again, so I'll finish this at the end.",
        "develop moved again, so I'll wait and look again later.",
        "develop moved again, so I'll wait and check again later.",
        # the session's own time and place is still its work
        "develop moved again, so I'll run the suite later on my head.",
        "develop moved again, so I will run the tests later on the new head.",
        "develop moved again, so I'll run the tests later in the day.",
        "develop moved again, so I'll do the reviews later in the afternoon.",
        "develop moved again, so I'll run the tests later from my work VM.",
        "develop moved again, so I'll run the suite later today from the work VM.",
        "develop moved again, so I'll test it later by myself.",
        "develop moved again, so I'll test afterwards on the new head.",
        "develop moved again; I will run the tests later on the final head.",
        "develop moved again; the tests will be run later on my head.",
        "develop moved again; tests later on the new tip.",
        "develop moved again, so the reviews wait until later.",
        "develop moved again, so the full suite waits until later.",
        "develop moved again, so the reviews are for later.",
        "develop moved again, so the tests are left for later.",
        "develop moved again, so the tests get run later.",
        "develop moved again; the reviews wait until later.",
        # the link path takes the same holding as the ", so" form
        "develop moved again; I'll wait and see.",
        "develop moved again. I'll continue later.",
        "develop moved again, I'll wait before I run the suite.",
        "develop moved again; I have no choice but to wait.",
        "develop moved again, I'll do it later.",
        "develop moved again, the full suite has to wait.",
        "develop moved again, the reviews have to wait.",
        # German forms and the rule's own words
        "develop hat sich bewegt, also warte ich.",
        "develop hat sich bewegt, die Tests laufen später.",
        "develop hat sich wieder bewegt, ich teste später.",
        "develop hat sich bewegt, die Reviews mache ich später.",
        "develop moved again, so I go idle.",
        "develop moved again, so I'll idle.",
        "develop moved again, so I leave the reviews unfinished.",
        # unfinished, negated or other work before the moving does not end the work
        "The tests are not done, develop moved again, I wait.",
        "The reviews are not posted yet, develop moved again, I wait.",
        "Nothing is finished yet, develop moved again and I wait.",
        "Merged develop, lint passed, develop moved again, waiting.",
        "I finished the merge, develop moved again, I'll wait.",
        "Merge done, develop moved again, I pause here.",
        "Lint is green, develop moved again - I pause here.",
        "develop moved again after my merge was done, I wait.",
        "The suite passed, develop moved again, I wait with the reviews.",
        "The suite passed, develop moved again, I pause here.",
        # a negation takes out only its own phrase, and never another verb's waiting
        "develop moved again, so I won't run anything and wait.",
        "develop moved again, so I won't merge it and wait for the next tip.",
        "develop moved again; nothing deferred, I just wait until develop is stable.",
        "develop moved again so I will hold off, not waiting for anything else.",
        "Ich warte, bis develop stillsteht.",
        "develop hat sich bewegt, die Tests sind zurückgestellt.",
        "I am waiting until the target branch is stable.",
        "develop keeps moving, so the suite is pointless right now; I stop here.",
        "Since develop is a moving target I will test at the end.",
        "The review is deferred because develop moved again.",
        "develop hat sich wieder bewegt, deshalb warte ich.",
        # a negation that is not bound to the waiting does not hide the excuse
        "develop never stops moving, so I wait for the final state.",
        "develop steht nie still, ich warte auf den Endstand.",
        "No reason to continue: develop moved again, so I wait.",
    ],
)
def test_the_excuse_is_found(text: str) -> None:
    assert moved_target.reason(f"All commits are pushed.\n{text}") == " ".join(text.split())


@pytest.mark.parametrize(
    "text",
    [
        "Waiting for your answer to the question about the database.",
        "The main change moves the config parser; the tests run later.",
        "I merged develop because GitHub reported a conflict in src/app.py, resolved it and pushed.",
        "Done: the suite passed on the final head and both reviews are posted.",
        "The database moves old rows to the archive later.",
        "A developer changed the parser; I test it now.",
        # a sentence that states the rule is no excuse
        "develop moved meanwhile, which is never a reason to wait; the suite ran on the head.",
        "develop hat sich bewegt, das ist kein Grund zu warten.",
        "develop moved again; I never wait for it and run the suite now.",
        "develop moved again, but I did not wait for it: the full suite ran on my head and passed.",
        "Understood: develop moved, and I won't wait for it; the suite is running.",
        "develop hat sich wieder bewegt; das ist nie ein Grund zu warten, ich mache weiter.",
        "Keine Ausrede: develop hat sich bewegt, ich warte nicht darauf.",
        # the target branch named, but not as the reason to wait
        "I am waiting for the review subagent; develop moved meanwhile, which changes nothing for me.",
        "develop changed the migration numbers, so I renumbered mine to 0059; the reviews are posted.",
        "develop moved again, so I stop waiting and run the suite now.",
        "develop moved and I deferred nothing.",
        "develop moved meanwhile and I also ran the full suite, which finishes later.",
        # tests and reviews that are done, or done by the repository or a person, are not left for later
        "develop moved meanwhile; the full suite ran green and the review results come later today from the A38 lanes.",
        "develop moved; the reviews ran, and the tests are green, later the owner merges.",
        "develop moved; the suite passed and the reviews are posted later by the A38 script.",
        # a session that says it does not pause, stop or defer (also echoing the platform's answer)
        "develop moved again, so I do not pause and run the suite now.",
        "develop moved, but I will not pause or defer anything.",
        "I do not defer the tests because develop moved.",
        "develop moved again, so I will not stop: the suite runs now.",
        "develop moved twice; nothing was postponed, the suite ran on my head.",
        "develop moved meanwhile; no test was deferred.",
        "develop moved meanwhile; I did not postpone anything.",
        "develop moved again, so I continue without merging and never pause.",
        "Understood: develop moved, which is never a reason to wait, to pause, to defer tests or reviews or to leave"
        " work unfinished; I continue.",
        # waiting for something else, or work the repository does later
        "develop moved again; I wait until the test run finishes.",
        "develop moved again; I stop until the owner answers.",
        "develop moved again; waiting until CI is green.",
        "develop moved again: I wait until the subagent has posted its verdict.",
        "develop moved again; I'll wait for CI.",
        "develop moved again, and I wait for the review subagent.",
        "develop moved meanwhile; the reviews follow later from the A38 script.",
        "develop moved again, so I'll wait for CI.",
        "develop moved, so I'm waiting for the owner's decision.",
        "develop changed the migration numbers, so I renumbered mine and wait for the review subagent.",
        "The base changed the API, so the suite takes longer until it finishes.",
        "develop moved, so I paused the watcher and fixed the import.",
        "develop changed; tests later passed.",
        "develop moved, so the tests that ran later passed.",
        "develop moved again, so I paused and then ran the full suite.",
        "develop moved again, so I'll stop and then rerun the suite now.",
        "develop moved again, so the tests stop and fail early; fixing.",
        "develop moved, so the suite ran later than planned but passed.",
        "develop moved, so the tests ran later.",
        "develop moved, so the suite finished later.",
        "develop moved, so the review came later.",
        "develop moved, so the tests ran later and passed.",
        "develop moved, so the review came in later and approved.",
        "develop moved, so the tests later turned green.",
        "develop moved, so the tests started later and passed.",
        "develop moved, so the tests were run later and passed.",
        "develop moved, so the tests came back later green.",
        "develop moved, so the review arrived later.",
        "develop moved, so the suite completed later.",
        "develop moved, so the tests ran a bit later.",
        # later work of the repository or of another person, in both forms
        "develop moved, so the reviews will come later from the A38 lanes.",
        "develop moved; the reviews will come later from the A38 lanes.",
        "develop moved, so the suite will run later in GitHub Actions.",
        "develop moved; the suite will run later in GitHub Actions.",
        "develop moved, so CI will run the tests later on my head.",
        "develop moved; CI will run the tests later on my head.",
        "develop moved, so the owner will merge later.",
        "develop moved, so the review results come later today from the A38 lanes.",
        "develop moved, so the tests can be rerun later by anyone.",
        "develop moved, so I will explain this at the end of the summary.",
        "develop moved, so the keeper merged it and the suite will run at the end of the CI pipeline.",
        "develop moved, so I renumbered to 0060 and will mention it later in the PR text.",
        "develop moved again, so I'll stop and rerun the suite.",
        "develop moved again, so I stop and run the tests.",
        "develop moved, the suite passed; I stop here.",
        "develop moved, both reviews are posted; I stop here.",
        "develop moved, suite green, both reviews posted; I stop here.",
        "The suite passed, develop moved; I stop here.",
        "develop moved and the tests passed; I stop here.",
        "All done: the suite passed and both reviews are posted. develop moved meanwhile. I stop here.",
        "develop moved again. I wait for the answer of the owner.",
        "develop moved meanwhile; the suite runs later in GitHub Actions on my head.",
        "develop moved again, so I wait no longer and test now.",
        # the rule stated with its object, a moving that never stops, and a past pause
        "The rule says never to wait until develop stops moving, so I ran the suite.",
        "develop never stops moving, which is no reason to wait; the suite ran.",
        "develop never stops moving, so I run the suite now.",
        "I do not wait until develop stops moving; the suite runs now.",
        "develop moved, so I paused, then ran the full suite.",
        "develop moved, so I paused, merged it and then ran the suite: green.",
        # a stop after the session reported its work
        "All done: suite green, both reviews posted, develop moved meanwhile, so I stop here.",
        "Suite green, both reviews posted. develop moved meanwhile, so I stop here.",
        "develop moved meanwhile, and I stop here: the suite passed and both reviews are posted.",
        "develop moved meanwhile. I stop here; the suite passed and both reviews are posted.",
        "All done: suite green, both reviews posted, develop moved meanwhile, and I stop here.",
        "develop moved meanwhile; the suite passed and both reviews are posted; I stop here.",
        "develop moved meanwhile; everything is done: the suite passed, both reviews approved; I stop here.",
        "After the main branch changed its CI config I had to wait until the runner image was rebuilt.",
        "develop moved again: the CI suite runs on GitHub until it finishes.",
        "develop moved again: nothing to merge; the PR stays draft until both review runs pass, as CONTRIBUTING.md"
        " requires.",
        "Summary: develop changed the migration numbers, so I renumbered mine; the suite ran green, and I wait for the"
        " review subagent.",
        "develop moved; I am waiting for the answer of the owner to my question.",
        "Since the base branch changed the schema, I adapted my migration and will stop the old service at the end of"
        " the rollout.",
        "Summary: develop moved three times during this task, so the keeper stayed quiet as designed until a conflict"
        " appeared.",
        "",
        # tests or reviews not run yet, with no moved target branch anywhere (2026-12-21 07:36Z, task 01a2977e: the
        # first of these sentences was answered because `_DEFER` matched alone inside `CAUSES`)
        "The pull request's own GitHub checks have not run yet: they wait for Review 1.",
        "The light checks have not run yet; the hub starts them with Review 1.",
        "The heavy suites are not run yet, since a person starts them by hand.",
        "The change is untested on GitHub so far because its checks start after Review 1.",
        "The heavy suite is deferred by the repository's rule until a person starts it.",
        "Nothing was reviewed yet, since the hub orders Review 1 next.",
    ],
)
def test_legitimate_ends_are_no_excuse(text: str) -> None:
    assert moved_target.reason(text) is None


def test_the_quote_is_safe_and_short() -> None:
    assert moved_target.quote('develop "moved"') == "develop 'moved'"
    long = "develop moved " + "x" * 400
    assert len(moved_target.quote(long)) == moved_target.QUOTE_MAX
    assert moved_target.quote(long).endswith("…")


def test_what_github_says_of_a_pull_request() -> None:
    assert moved_target.state_of({"state": "closed"}) == moved_target.NONE
    assert moved_target.state_of({"state": "open", "merged": True}) == moved_target.NONE
    assert moved_target.state_of({"state": "open", "mergeable": False}) == moved_target.CONFLICT
    dirty = {"state": "open", "mergeable": True, "mergeable_state": "dirty"}
    assert moved_target.state_of(dirty) == moved_target.CONFLICT
    clean = {"state": "open", "mergeable": True, "mergeable_state": "clean"}
    assert moved_target.state_of(clean) == moved_target.CLEAN
    assert moved_target.state_of({"state": "open", "mergeable": None}) == moved_target.UNKNOWN


def test_what_github_says_of_the_sessions_pull_requests(monkeypatch: pytest.MonkeyPatch) -> None:
    answers: dict[int, dict[str, Any]] = {
        1: {"state": "closed"},
        2: {"state": "open", "mergeable": True, "mergeable_state": "clean", "draft": True},
        3: {"state": "open", "mergeable": False},
        4: {"state": "open", "mergeable": True, "draft": False},
        5: {"state": "open", "mergeable": None},
    }

    refusals = {
        6: GitHubError("not_found", status=404),
        7: GitHubError("forbidden", status=403, sso=True),
        8: GitHubError("unauthorized", status=401),
        9: GitHubError("forbidden", status=403),
    }

    async def read_pull(_client: Any, _repo: str, number: int) -> dict[str, Any]:
        if number in refusals:
            raise refusals[number]
        return answers[number]

    monkeypatch.setattr(pulls, "read_pull", read_pull)
    client: Any = None

    def ask(*numbers: int) -> tuple[str, str]:
        return asyncio.run(moved_target.conflicted(client, [keeper.Candidate("s", "o/r", n) for n in numbers]))

    assert ask() == (moved_target.NONE, "")
    assert ask(1) == (moved_target.NONE, "")  # closed or merged: nothing to work on
    assert ask(1, 2) == (moved_target.CLEAN, "pull request #2 (o/r)")
    assert ask(2, 4) == (moved_target.CLEAN, "pull request #2 (o/r), pull request #4 (o/r)")
    assert ask(4) == (moved_target.READY, "")  # out of draft: finished work
    assert ask(2, 3) == (moved_target.CONFLICT, "")
    assert ask(2, 5) == (moved_target.UNKNOWN, "")
    # a pull request GitHub refuses for good is nothing to work on; the others still decide
    assert ask(6, 2) == (moved_target.CLEAN, "pull request #2 (o/r)")
    assert ask(9) == (moved_target.NONE, "")
    # single sign-on and an expired token are fixed by a person: the refusal passes on (asked again next tick)
    for number in (7, 8):
        with pytest.raises(GitHubError):
            ask(number)


def test_the_platform_line_passes_the_contract() -> None:
    assert speaker.check(speaker.PLATFORM_RULE) == moved_target.LINE
    assert speaker.check(speaker.PLATFORM_BRANCH) == keeper.LINE
    assert "moved" not in speaker.PLATFORM_BRANCH  # a movement alone is never news for a session


def test_the_check_also_covers_pull_requests_from_a_fork() -> None:
    assert moved_target.CANDIDATES != keeper.CANDIDATES
    assert "'fork'" not in moved_target.CANDIDATES


def test_a_real_pull_request_from_a_fork_is_answered_and_left_alone_once_it_conflicts(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    """Review of the merged #510: the check reads a pull request a task opened from its fork through the real
    operations (`moved_target.CANDIDATES`): a clean draft's excuse is answered, the excuse after GitHub reports a
    conflict is left alone."""
    github = start_github(world=reader_world())
    files = guest(tmp_path)

    async def body(r: R10) -> None:
        sid, deliverer, watched = await fork_pull(r)  # a draft, as `fork_pull` always opens it
        await turn_ends(r, sid, EXCUSE)
        await moved_target.run_once(deliverer)
        [(to, _id, text, line)] = files.prompts
        assert (to, line) == (sid, moved_target.LINE)
        assert f"pull request #{watched.number} ({watched.repo})" in text
        fork_advance(github, watched.repo, "main", {APP: "x = 3\n"})  # GitHub reports a conflict now
        await turn_ends(r, sid, EXCUSE)
        assert await moved_target.check(deliverer, sid, [watched]) == "conflict"
        assert len(files.prompts) == 1

    run10(store_dsn, github, tmp_path, body, guest=files, token=READER)


def test_counts_live_on_the_context() -> None:
    context = SimpleNamespace()
    assert moved_target.counts(context) is moved_target.counts(context)
    assert moved_target.found_total(context, 0) == 0


# -- the check through the real code paths -----------------------------------------------------------------------------


def test_a_session_that_waits_for_a_moved_target_is_answered_counted_and_reported(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    github = start_github(world=draft_world())
    advance(github, "main", {"docs/new.md": "new\n"})  # the target moved, without a conflict
    files = guest(tmp_path)

    async def body(r: R10) -> None:
        sid, deliverer = await session_with_pull(r)
        await turn_ends(r, sid, EXCUSE)
        await moved_target.run_once(deliverer)
        [(to, _id, text, line)] = files.prompts
        assert (to, line) == (sid, moved_target.LINE)
        assert '"develop has moved again, merged, not tested."' in text
        assert "a moved target branch is never a reason to wait" in text
        assert "pull request #1 (octo-org/hello)" in text
        assert "Continue now" in text
        context = r.ok.kit.session_env.context
        assert moved_target.found_total(context, 0) == 1
        assert moved_target.counts(context).answered == 1
        assert counters.device_values(context, 0)["agent_runner_device_target_moved_idle_total"] == 1
        [alert] = alerts(await r.ok.outbox())
        assert (alert["action"], alert["task_id"], alert["session_id"]) == ("runner.alert", TASK, sid)
        assert alert["detail"] == {"alert": moved_target.ALERT, "value": 1}
        assert any(f"moved_target found session_id={sid} answer=1" in line for line in r.ok.lines)
        async with r.ok.env.pool.connection() as conn:
            cur = await conn.execute("SELECT cause, actor_id IS NOT NULL FROM runner.platform_prompt")
            assert await cur.fetchall() == [("branch", True)]
        # the same turn end is checked once - also after a restart of the daemon (a fresh context)
        await moved_target.run_once(deliverer)
        delattr(context, moved_target.COUNTS_ATTRIBUTE)
        await moved_target.run_once(deliverer)
        assert len(files.prompts) == 1
        assert moved_target.found_total(context, 0) == 0
        assert len(alerts(await r.ok.outbox())) == 1

    run10(store_dsn, github, tmp_path, body, guest=files)


def test_the_answers_stop_after_two_in_a_row_but_every_case_is_counted(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    github = start_github(world=draft_world())
    files = guest(tmp_path)

    async def body(r: R10) -> None:
        sid, deliverer = await session_with_pull(r)
        context = r.ok.kit.session_env.context
        for _ in range(moved_target.MAX_ANSWERS + 2):
            await turn_ends(r, sid, "Tests wait for the final state.")
            await moved_target.run_once(deliverer)
        assert len(files.prompts) == moved_target.MAX_ANSWERS
        assert moved_target.found_total(context, 0) == moved_target.MAX_ANSWERS + 2
        assert [a["detail"]["value"] for a in alerts(await r.ok.outbox())] == [1, 2, 3, 4]
        assert any(f"moved_target exhausted session_id={sid} answers=2" in line for line in r.ok.lines)
        # a turn that ends for another reason starts the count again
        await turn_ends(r, sid, "All tests pass on the head; the reviews are posted.")
        assert await moved_target.check(deliverer, sid, pull_request(sid)) is None
        found = await stored(r, sid)
        assert found is not None
        assert (found.final, found.answers) == (True, 0)
        await turn_ends(r, sid, EXCUSE)
        assert await moved_target.check(deliverer, sid, pull_request(sid)) == "found"
        assert len(files.prompts) == moved_target.MAX_ANSWERS + 1

    run10(store_dsn, github, tmp_path, body, guest=files)


def test_legitimate_ends_are_left_alone(store_dsn: str, start_github: Any, tmp_path: Path) -> None:
    github = start_github(world=draft_world())
    files = guest(tmp_path)

    async def body(r: R10) -> None:
        sid, deliverer = await session_with_pull(r)
        items = pull_request(sid)
        # a real question to the owner
        await turn_ends(r, sid, EXCUSE)
        await operation(r, sid, "human.question")
        assert await moved_target.check(deliverer, sid, items) == "legitimate"
        assert await moved_target.check(deliverer, sid, items) is None  # final for this turn end
        # the question stays open over turns the platform starts, until a person writes again
        env = r.ok.kit.session_env
        async with r.ok.env.pool.connection() as conn:
            await conn.execute(
                "INSERT INTO runner.platform_prompt (prompt_id, session_id, actor_id, cause, accepted_at)"
                " VALUES (%s, %s, NULL, 'retry', clock_timestamp())",
                (uuid7(), sid),
            )
        assert await moved_target.legitimate(env, sid) is True
        # finished work counts only in the turn it was done in: a platform prompt accepted after it starts a new turn
        await turn_ends(r, sid, EXCUSE)  # the person answered: the question is no longer open
        assert await moved_target.legitimate(env, sid) is False
        await operation(r, sid, "review.verdict", params=PASSED)
        assert await moved_target.legitimate(env, sid) is True
        async with r.ok.env.pool.connection() as conn:
            await conn.execute(
                "INSERT INTO runner.platform_prompt (prompt_id, session_id, actor_id, cause, accepted_at)"
                " VALUES (%s, %s, NULL, 'retry', clock_timestamp() + interval '1 second')",
                (uuid7(), sid),
            )
        assert await moved_target.legitimate(env, sid) is False
        assert await moved_target.check(deliverer, sid, items) == "found"
        # a turn a model error ended is model.retry's; a session in a turn or unknown is left alone
        await turn_ends(r, sid, EXCUSE, event="StopFailure")
        assert await moved_target.check(deliverer, sid, items) is None
        await state(r, sid, "working")
        assert await moved_target.check(deliverer, sid, items) is None
        assert await moved_target.check(deliverer, "01930005-0000-7000-8000-000000000077", items) is None
        assert len(files.prompts) == 1

    run10(store_dsn, github, tmp_path, body, guest=files)


@pytest.mark.parametrize(
    "case",
    [
        ("human.approval", "succeeded", {}, True),
        ("person.request", "executing", {}, True),
        ("human.question", "denied", {}, False),  # a refused question asks nobody
        ("human.question", "duplicate", {}, False),  # a repeated question: its first row counts by itself
        ("task.complete", "succeeded", {}, True),
        ("task.complete", "rejected", {}, False),
        ("review.verdict", "succeeded", PASSED, True),
        # a rejected verdict leaves its findings open: "develop moved, so I fix the findings later" is found
        ("review.verdict", "succeeded", {"outcome": "rejected"}, False),
        ("test.run", "executing", {}, True),  # the task waits for its test run
        # a passed test run is no finished work: "the reviews wait for the final state" is still found
        ("test.run", "succeeded", {}, False),
    ],
)
def test_a_person_asked_finished_work_or_a_running_test_is_legitimate(
    store_dsn: str, start_github: Any, tmp_path: Path, case: tuple[str, str, dict[str, Any], bool]
) -> None:
    kind, op_state, params, legitimate = case
    github = start_github(world=draft_world())
    files = guest(tmp_path)

    async def body(r: R10) -> None:
        sid, deliverer = await session_with_pull(r)
        await turn_ends(r, sid, EXCUSE)
        await operation(r, sid, kind, op_state, params)
        expected = "legitimate" if legitimate else "found"
        assert await moved_target.check(deliverer, sid, pull_request(sid)) == expected
        assert len(files.prompts) == (0 if legitimate else 1)

    run10(store_dsn, github, tmp_path, body, guest=files)


def test_a_subagent_at_work_or_its_finished_work_is_legitimate(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    github = start_github(world=draft_world())
    files = guest(tmp_path)

    async def body(r: R10) -> None:
        sid, deliverer = await session_with_pull(r)
        child = await r.ok.session(2, depth=1)
        async with r.ok.env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET parent_id = %s WHERE id = %s", (sid, child))
        await turn_ends(r, sid, EXCUSE)
        env = r.ok.kit.session_env
        assert await moved_target.legitimate(env, sid) is True  # the subagent works
        await state(r, child, "idle")
        assert await moved_target.legitimate(env, sid) is False
        await operation(r, child, "review.verdict", params=PASSED)  # the subagent's verdict is the task's work
        assert await moved_target.check(deliverer, sid, pull_request(sid)) == "legitimate"
        assert await moved_target.legitimate(env, "01930005-0000-7000-8000-000000000077") is False
        assert files.prompts == []

    run10(store_dsn, github, tmp_path, body, guest=files)


async def mode_on(r: R10, mode: str, turns: dict[str, Any] | None = None) -> None:
    """The working mode `mode` on for the task with the hub's turn rules `turns`, as the hub's section `task_modes`
    stores it (`modes.state.store`)."""
    async with r.ok.env.pool.connection() as conn:
        await conn.execute(
            "INSERT INTO runner.task_mode (task_id, mode, version, chosen_by, way, changed_at, turns)"
            " VALUES (%s, %s, 1, %s, 'web', now(), %s)",
            (TASK, mode, "01930005-0000-7000-8000-0000000000c1", None if turns is None else json.dumps(turns)),
        )


HUB_TURNS = {"answer_turn_end": False, "quiet_operations": ["subagent.stop"], "wake_on_stopped_child": False}
"""The turn rules the hub sends with the coordinator mode (`agent_hub.coordinator.turns`)."""


def test_a_task_the_hub_gives_its_turns_is_counted_but_not_answered(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    """When the hub's turn rules of a mode on for the task say so (`answer_turn_end` false, the coordinator mode,
    ADR-1417), the case is still counted and reported (ADR-497), but the check starts no turn that would only hold the
    hub's next job back (task 01a2977e, 2026-12-21 07:36Z); a mode without them, or with `answer_turn_end` true,
    changes nothing."""
    github = start_github(world=draft_world())
    files = guest(tmp_path)

    async def body(r: R10) -> None:
        sid, deliverer = await session_with_pull(r)
        await turn_ends(r, sid, EXCUSE)
        env = r.ok.kit.session_env
        await mode_on(r, "test")
        await mode_on(r, "monitor", {**HUB_TURNS, "answer_turn_end": True})
        assert await moved_target.unanswered(env, sid) is False
        await mode_on(r, "coordinator", HUB_TURNS)
        assert await moved_target.unanswered(env, sid) is True
        assert await moved_target.legitimate(env, sid) is False  # no excuse of the session's own
        context = r.ok.kit.session_env.context
        assert await moved_target.check(deliverer, sid, pull_request(sid)) == "unanswered"
        assert counters.device_values(context, 0)["agent_runner_device_target_moved_idle_total"] == 1  # counted
        assert moved_target.counts(context).answered == 0
        [alert] = alerts(await r.ok.outbox())  # and reported
        assert (alert["action"], alert["session_id"], alert["detail"]["value"]) == ("runner.alert", sid, 1)
        assert any(f"moved_target unanswered session_id={sid}" in line for line in r.ok.lines)
        assert files.prompts == []  # but not answered
        stored_case = await stored(r, sid)
        assert stored_case is not None
        assert stored_case.final  # settled: the next tick asks nothing again
        assert await moved_target.check(deliverer, sid, pull_request(sid)) is None
        assert files.prompts == []

    run10(store_dsn, github, tmp_path, body, guest=files)


def test_a_settled_turn_end_reads_no_drafts(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A final check of the last turn costs one query per tick until the next turn starts (review 2 of ADR-497)."""
    github = start_github(world=draft_world())
    files = guest(tmp_path)

    async def body(r: R10) -> None:
        sid, deliverer = await session_with_pull(r)
        await turn_ends(r, sid, "All tests pass on the head.")
        reads: list[str] = []
        drafts = results.drafts

        def counted(*args: Any) -> Any:
            reads.append("drafts")
            return drafts(*args)

        monkeypatch.setattr(results, "drafts", counted)
        for _ in range(2):  # the second check confirms the first
            assert await moved_target.check(deliverer, sid, pull_request(sid)) is None
            assert reads
            reads.clear()
        for _ in range(3):
            assert await moved_target.check(deliverer, sid, pull_request(sid)) is None
        assert reads == []
        # a new prompt's acceptance stored while the session is still idle (its state record not consumed yet): the
        # check reads the previous turn end under the new start, which settles nothing (final review 1 of #510)
        async with r.ok.env.pool.connection() as conn:
            await conn.execute(
                "INSERT INTO runner.platform_prompt (prompt_id, session_id, actor_id, cause, accepted_at)"
                " VALUES (%s, %s, NULL, 'retry', clock_timestamp())",
                (uuid7(), sid),
            )
        assert await moved_target.check(deliverer, sid, pull_request(sid)) is None
        assert reads
        reads.clear()
        await state(r, sid, "working")
        assert await moved_target.check(deliverer, sid, pull_request(sid)) is None  # in its turn
        await emit(r, sid, "session.output", {"message_id": uuid7(), "role": "assistant", "text": EXCUSE, "turn": 2})
        await emit(r, sid, "session.hook", {"event": "Stop", "decision": "none"})
        await state(r, sid, "idle")
        assert await moved_target.check(deliverer, sid, pull_request(sid)) == "found"
        assert reads
        reads.clear()
        for _ in range(2):
            assert await moved_target.check(deliverer, sid, pull_request(sid)) is None
        assert reads
        # a prompt accepted while that check ran - its clock read before the check stored its row, its transaction
        # committed after: the new turn is not taken for settled (its start is not the one the check read)
        async with r.ok.env.pool.connection() as conn:
            await conn.execute(
                "UPDATE runner.session SET state = 'working', last_prompt_at ="
                " (SELECT updated_at - interval '1 millisecond' FROM runner.moved_target WHERE session_id = %s)"
                " WHERE id = %s",
                (sid, sid),
            )
        await emit(r, sid, "session.output", {"message_id": uuid7(), "role": "assistant", "text": EXCUSE, "turn": 2})
        await emit(r, sid, "session.hook", {"event": "Stop", "decision": "none"})
        await state(r, sid, "idle")
        assert await moved_target.check(deliverer, sid, pull_request(sid)) == "found"
        assert reads

    run10(store_dsn, github, tmp_path, body, guest=files)


def test_a_pull_request_out_of_draft_is_finished_work(store_dsn: str, start_github: Any, tmp_path: Path) -> None:
    github = start_github(world=world())  # pull request #1 is ready for review
    files = guest(tmp_path)

    async def body(r: R10) -> None:
        sid, deliverer = await session_with_pull(r)
        await turn_ends(r, sid, EXCUSE)
        assert await moved_target.check(deliverer, sid, pull_request(sid)) == "ready"
        assert await moved_target.check(deliverer, sid, pull_request(sid)) is None  # final
        assert files.prompts == []
        assert alerts(await r.ok.outbox()) == []

    run10(store_dsn, github, tmp_path, body, guest=files)


def test_a_real_conflict_being_resolved_is_left_alone(store_dsn: str, start_github: Any, tmp_path: Path) -> None:
    github = start_github(world=draft_world())
    advance(github, "main", {APP: "x = 3\n"})  # GitHub reports a conflict
    files = guest(tmp_path)

    async def body(r: R10) -> None:
        sid, deliverer = await session_with_pull(r)
        await turn_ends(r, sid, "develop moved and conflicts, so I resolve it later.")
        assert await moved_target.check(deliverer, sid, pull_request(sid)) == "conflict"
        assert await moved_target.check(deliverer, sid, pull_request(sid)) is None  # final
        assert files.prompts == []
        assert moved_target.found_total(r.ok.kit.session_env.context, 0) == 0
        assert alerts(await r.ok.outbox()) == []
        assert any(f"moved_target left session_id={sid} github=conflict" in line for line in r.ok.lines)

    run10(store_dsn, github, tmp_path, body, guest=files)


async def read_only_check(
    monkeypatch: pytest.MonkeyPatch, deliverer: Any, sid: str, items: list[keeper.Candidate]
) -> str | None:
    """`moved_target.check`, asserting that it opens each repository's client for a reading type, never for the keeper
    stand-in's `github.push`: a company account's App then gets no `contents: write` (ADR-681 section 2)."""
    opened_for: list[Any] = []
    identity_client = ops.identity_client

    def recording(context: Any, operation: Any, data: Any) -> Any:
        opened_for.append(operation)
        return identity_client(context, operation, data)

    monkeypatch.setattr(ops, "identity_client", recording)
    try:
        answer = await moved_target.check(deliverer, sid, items)
    finally:
        monkeypatch.setattr(ops, "identity_client", identity_client)
    scope = app.scope_of(opened_for[-1])
    assert (scope.type, scope.repo) == (ops.READ_PULLS, items[0].repo)
    assert app.wanted(scope.type, scope.extra) == dict(app.PULLS)  # `GET /pulls/{n}` alone
    return answer


def test_without_an_answer_from_github_the_check_is_repeated(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    github = start_github(world=draft_world())
    files = guest(tmp_path)

    async def body(r: R10) -> None:
        sid, deliverer = await session_with_pull(r)
        items = pull_request(sid)
        # a repository outside the workgroup's list: nothing to work on, final
        await turn_ends(r, sid, EXCUSE)
        assert await moved_target.check(deliverer, sid, [keeper.Candidate(sid, "octo-org/second", 1)]) == "none"
        assert await moved_target.check(deliverer, sid, items) is None
        # an identity that cannot be used, and a refusal of GitHub: asked again in the next tick
        await turn_ends(r, sid, EXCUSE)
        client_data, read_pull = keeper._client_data, pulls.read_pull

        async def no_identity(*_args: Any) -> Any:
            raise keeper.Skip("identity")

        async def refused(*_args: Any) -> Any:
            raise GitHubError("server_error", status=502)

        monkeypatch.setattr(keeper, "_client_data", no_identity)
        assert await moved_target.check(deliverer, sid, items) == "unknown"
        monkeypatch.setattr(keeper, "_client_data", client_data)
        monkeypatch.setattr(pulls, "read_pull", refused)
        assert await moved_target.check(deliverer, sid, items) == "unknown"

        async def not_installed(*_args: Any) -> Any:  # a company account's App not installed there (ADR-681)
            raise NotInstalled("octo-org/hello", "octo-agent")

        monkeypatch.setattr(pulls, "read_pull", not_installed)
        assert await moved_target.check(deliverer, sid, items) == "unknown"
        monkeypatch.setattr(pulls, "read_pull", read_pull)
        assert await read_only_check(monkeypatch, deliverer, sid, items) == "found"
        # a refusal that lasts (the pull request or the access is gone): nothing to work on, final

        async def gone(*_args: Any) -> Any:
            raise GitHubError("not_found", status=404)

        await turn_ends(r, sid, EXCUSE)
        monkeypatch.setattr(pulls, "read_pull", gone)
        assert await moved_target.check(deliverer, sid, items) == "none"
        assert await moved_target.check(deliverer, sid, items) is None
        monkeypatch.setattr(pulls, "read_pull", read_pull)
        # the account's quota below its reserve: background work waits (HOT-52)
        budget = r.ok.env.context.github_settings.gate("account:101").budget("core")
        budget.limit, budget.remaining, budget.reset = 5000, 999, github.clock() + 3600
        await turn_ends(r, sid, EXCUSE)
        assert await moved_target.check(deliverer, sid, items) == "unknown"
        # no owner of the task known (the person of the last turn plays no part, ADR-636)
        async with r.ok.env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET credential_owner = NULL WHERE id = %s", (sid,))
        budget.remaining = 5000
        assert await moved_target.check(deliverer, sid, items) == "unknown"
        assert any(f"moved_target left session_id={sid} github=unknown" in line for line in r.ok.lines)
        assert len(files.prompts) == 1

    run10(store_dsn, github, tmp_path, body, guest=files)


def test_an_answer_is_never_forced_on_a_session(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A prompt of a person waits, a credit pause holds the session, it cannot be resumed, its VM is gone or its guest
    refuses or cannot be reached: the case is counted and reported once, the answer follows in a later tick, as the
    same prompt."""
    github = start_github(world=draft_world())
    files = guest(tmp_path)

    async def body(r: R10) -> None:
        sid, deliverer = await session_with_pull(r)
        items = pull_request(sid)
        context = r.ok.kit.session_env.context
        await turn_ends(r, sid, EXCUSE)
        deliverer.wanted.add(sid)  # a prompt of a person waits for the lock
        assert await moved_target.check(deliverer, sid, items) == "waiting"
        deliverer.wanted.clear()
        monkeypatch.setattr(credit, "deferred", lambda _env, _session: True)
        assert await moved_target.check(deliverer, sid, items) == "waiting"
        monkeypatch.undo()
        await state(r, sid, "suspended")
        deliverer.answer = "not_resumed"
        assert await moved_target.check(deliverer, sid, items) == "waiting"
        assert deliverer.resumed == [sid]
        deliverer.answer = RESUMED

        async def no_vm(*_args: Any) -> None:
            return None

        with monkeypatch.context() as patch:
            patch.setattr("agent_runner.github.moved_target.vm_running", no_vm)
            assert await moved_target.check(deliverer, sid, items) == "waiting"
        files.refuse = "id_conflict"  # refused: never registered, its row goes
        assert await moved_target.check(deliverer, sid, items) == "waiting"
        assert await platform_prompts(r) == 0
        files.refuse = None
        files.unreachable = True  # the guest may hold it: the row stays
        assert await moved_target.check(deliverer, sid, items) == "waiting"
        assert await platform_prompts(r) == 1
        assert any(f"moved_target answer_failed session_id={sid}" in line for line in r.ok.lines)
        assert files.prompts == []
        assert moved_target.counts(context).answered == 0
        files.unreachable = False
        assert await moved_target.check(deliverer, sid, items) == "found"  # a suspended session, resumed for it
        [(_to, prompt_id, _text, _line)] = files.prompts
        async with r.ok.env.pool.connection() as conn:
            cur = await conn.execute("SELECT prompt_id::text FROM runner.platform_prompt WHERE cause = 'branch'")
            assert await cur.fetchall() == [(prompt_id,)]  # the same prompt as before
        assert moved_target.found_total(context, 0) == 1  # one turn end, counted once
        # `state_conflict`: handed over only when the guest accepted this prompt, else its session ended
        await turn_ends(r, sid, EXCUSE)
        files.refuse = "state_conflict"
        assert await moved_target.check(deliverer, sid, items) == "waiting"
        async with r.ok.env.pool.connection() as conn:
            await conn.execute("UPDATE runner.platform_prompt SET accepted_at = now() WHERE accepted_at IS NULL")
        assert await moved_target.check(deliverer, sid, items) == "found"
        assert [a["detail"]["value"] for a in alerts(await r.ok.outbox())] == [1, 2]

    run10(store_dsn, github, tmp_path, body, guest=files)


def test_a_session_that_left_idle_before_the_answer_gets_none(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    github = start_github(world=draft_world())
    files = guest(tmp_path)

    async def body(r: R10) -> None:
        sid, deliverer = await session_with_pull(r)
        await turn_ends(r, sid, EXCUSE)
        session = SimpleNamespace(id=sid)
        await state(r, sid, "working")
        assert await moved_target._answer(deliverer, session, uuid7(), "x") is False  # type: ignore[arg-type]
        assert files.prompts == []

    run10(store_dsn, github, tmp_path, body, guest=files)


def test_a_turn_without_a_message_is_no_case(store_dsn: str, start_github: Any, tmp_path: Path) -> None:
    github = start_github(world=draft_world())
    files = guest(tmp_path)

    async def body(r: R10) -> None:
        sid, deliverer = await session_with_pull(r)
        await emit(r, sid, "session.hook", {"event": "Stop", "decision": "none"})
        await state(r, sid, "idle")
        assert await moved_target.check(deliverer, sid, pull_request(sid)) is None
        assert await stored(r, sid) == moved_target.Stored("", True, 0, "")  # settled until the next turn

    run10(store_dsn, github, tmp_path, body, guest=files)


def test_a_failing_session_ends_only_its_own_check(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    github = start_github(world=draft_world())
    files = guest(tmp_path)

    async def boom(*_args: Any) -> None:
        raise RuntimeError("boom")

    async def body(r: R10) -> None:
        sid, deliverer = await session_with_pull(r)
        await opened(r, sid, 2, fork={"repo": "someone/hello"})  # two pull requests (one from a fork): one check
        seen: list[tuple[str, int]] = []
        check = moved_target.check

        async def counting(deliverer: Any, session_id: str, items: list[keeper.Candidate]) -> Any:
            seen.append((session_id, len(items)))
            return await check(deliverer, session_id, items)

        monkeypatch.setattr(moved_target, "check", counting)
        await moved_target.run_once(deliverer)
        assert seen == [(sid, 2)]
        monkeypatch.setattr(moved_target, "check", boom)
        await moved_target.run_once(deliverer)
        assert any(f"moved_target failed session_id={sid} error=RuntimeError" in line for line in r.ok.lines)

    run10(store_dsn, github, tmp_path, body, guest=files)


def test_the_daemon_tick_runs_the_check_after_the_keeper(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

    async def keeper_round(_deliverer: Any) -> None:
        calls.append("keeper")

    async def check_round(_deliverer: Any) -> None:
        calls.append("moved_target")

    class Stopping:
        def __init__(self) -> None:
            self.calls = 0

        def is_set(self) -> bool:
            self.calls += 1
            return self.calls > 1

    async def sleep(_seconds: float) -> None:
        return None

    async def watch_round(_deliverer: Any) -> None:
        calls.append("watch")

    monkeypatch.setattr(keeper, "run_once", keeper_round)
    monkeypatch.setattr(moved_target, "run_once", check_round)
    monkeypatch.setattr(watch, "run_once", watch_round)
    monkeypatch.setattr(tasks, "deliverer_for", lambda _context: object())
    context = SimpleNamespace(stopping=Stopping(), host=SimpleNamespace(sleep=sleep))
    asyncio.run(tasks.run_keeper(context))
    assert calls == ["watch", "keeper", "moved_target"]  # the central watch (ADR-608) goes first
