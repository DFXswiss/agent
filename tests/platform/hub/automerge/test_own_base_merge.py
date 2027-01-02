"""U-HUB-automerge (ADR-1660 section 4, "No model turn"): a base merge the hub makes itself moves the head of a finished
pull request, and the merge request of the old head ends `stale_head`. That is no refusal: the attempt is `outdated`,
the task is told nothing, no refusal is counted, the old head is not ordered again and the new one is decided as every
other. Every other `stale_head` refuses the head as before. While the light checks of the new head run, the gate holds
it, and the task is told nothing of that either (ADR-695 section 10 point 7).

Red on the old state (#5051): the attempt was `refused` with `rights_denied`, and the session was woken with the text
that its merge was refused."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from typing import Any

import pytest

from agent_hub.automerge import hubdecide, hubfacts, ignores, store
from agent_hub.automerge.reads import READ_REASONS
from agent_hub.automerge.rules import checks, database_notice, gate
from agent_hub.automerge.rules import policy as approval
from agent_hub.coordinator import light as platform_light
from agent_hub.crypto.ids import uuid7
from agent_hub.device.features import CHECKS_UNREAD
from agent_hub.merging import policy
from agent_hub.pulls.github_app import GitHubAppError
from agent_runner.github import approval_gate
from tests.platform.hub.automerge import test_hubfacts_backend as backend
from tests.platform.hub.automerge.support import hub_key
from tests.platform.hub.automerge.test_decision import (
    HEAD,
    NEW_HEAD,
    OTHER_FACTS,
    THIRD_FACTS,
    THIRD_HEAD,
    events,
    facts,
    full,
    merge_item,
    ready,
)
from tests.platform.hub.automerge.test_executor_handover import core_repo
from tests.platform.hub.automerge.test_heavyrows import LIGHT, RUNS, STATUSES, built
from tests.platform.hub.automerge.test_heavyrows import running as head_of
from tests.platform.hub.automerge.test_hubdecide import finished, hub_pass, hub_rows, requests, state_of
from tests.platform.hub.automerge.test_hubdecide_again import end, handed, reported, untold
from tests.platform.hub.automerge.test_hubfacts_build import CONFIG, MERGE, NUMBER, REPO, Rules, pull, rules, run_
from tests.platform.hub.automerge.test_hubfacts_build import HEAD as BUILT
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.contexts.test_pr_links import TAG

__all__ = ["rules"]

QUEUED = {"status": "queued", "conclusion": None}
LAST_HEAD, LAST_FACTS = "K" * 42 + "A", "D" * 42 + "Q"
REFUSED = ("refused", "rights_denied", False)


@pytest.fixture(autouse=True)
def fresh_memory() -> Iterator[None]:
    hubdecide.WAITING.clear()
    yield
    hubdecide.WAITING.clear()
    policy.set_hand_over(False)
    policy.configure()


def base_merge(checkpoints: Checkpoints, ident: Any, **changes: Any) -> None:
    """The row of a base merge the hub sent for the request `ident` and its head (`merging.basetake`), but for
    `changes`."""
    values = {"state": "sent", "reason": None, "released": True, "request": ident, "head": None, **changes}
    checkpoints.outbox.desk.execute(
        "INSERT INTO hub.base_take (id, org_id, pull_id, request_id, repo, number, base, head_sha, base_tip,"
        " merge_base, common, own, round, state, reason, taken_at, held_until, sent_at)"
        " SELECT %s, m.org_id, p.id, %s, m.repo, m.number, m.base, coalesce(%s, m.head_sha), repeat('d', 40),"
        " repeat('e', 40), ARRAY['a.py'], ARRAY['a.py'], 1, %s, %s, now(), now() + interval '30 minutes',"
        " CASE WHEN %s THEN now() END FROM hub.merge_request m JOIN hub.core_repo r ON r.org_id = m.org_id"
        " AND r.full_name = m.repo JOIN hub.core_pull p ON p.repo_id = r.id AND p.number = m.number WHERE m.id = %s",
        uuid7(),
        values["request"],
        values["head"],
        values["state"],
        values["reason"],
        values["released"],
        ident,
    )


def moved(checkpoints: Checkpoints, ident: Any) -> None:
    """The hub merged the base into the head of the request `ident`, and the executor ended it."""
    base_merge(checkpoints, ident)
    end(checkpoints, ident, "refused", store.STALE_HEAD)


def live(checkpoints: Checkpoints) -> Any:
    [(ident,)] = checkpoints.outbox.desk.rows("SELECT id FROM hub.merge_request WHERE state = 'queued'")
    return ident


def counted(checkpoints: Checkpoints) -> int:
    [(refusals,)] = checkpoints.outbox.desk.rows("SELECT refusals FROM hub.auto_merge_state WHERE tag = %s", TAG)
    return int(refusals)


def test_the_hubs_own_base_merge_refuses_nothing_and_the_new_head_is_ordered_once(checkpoints: Checkpoints) -> None:
    """The hub's own pass: no refusal, no notice for the session, nothing counted; the new head waits for its checks
    and is ordered once when it is finished."""
    moved(checkpoints, handed(checkpoints))
    finished(checkpoints, facts(head_key=NEW_HEAD, facts_key=OTHER_FACTS, guard="pending"))
    assert hub_pass(checkpoints) == 0
    assert state_of(checkpoints)[:2] == ("waiting", "guard")
    assert (untold(checkpoints), counted(checkpoints)) == (None, 0)
    finished(checkpoints, facts(head_key=NEW_HEAD, facts_key=THIRD_FACTS))
    for ordered in (1, 0, 0):
        hubdecide.WAITING.clear()
        assert hub_pass(checkpoints) == ordered
    assert requests(checkpoints) == 2
    names = [name for name, *_rest in hub_rows(checkpoints)]
    assert [name for name in names if name != "waiting"] == ["ordered", "outdated", "ordered"]
    assert reported(checkpoints)["tell"] is None


def test_a_report_tells_nothing_of_the_hubs_own_base_merge(checkpoints: Checkpoints) -> None:
    """The same end taken by a device's report (`Prefetched.executed_of`)."""
    ready(checkpoints)
    core_repo(checkpoints)
    assert full(checkpoints, merge_item(facts()))[0]["state"] == "merging"
    moved(checkpoints, live(checkpoints))
    [found] = full(checkpoints, merge_item(facts(head_key=NEW_HEAD, facts_key=OTHER_FACTS)))
    assert (found["state"], found["tell"], counted(checkpoints)) == ("merging", None, 0)
    assert [event for event in events(checkpoints) if event[0] != "waiting"] == [
        ("ordered", None, None),
        ("outdated", "outdated", None),
        ("ordered", None, None),
    ]


def test_a_persons_push_still_refuses_the_old_head(checkpoints: Checkpoints) -> None:
    """Without a base merge of the hub nothing changes: refused, kept for the session, told once."""
    end(checkpoints, handed(checkpoints), "refused", store.STALE_HEAD)
    finished(checkpoints, facts(head_key=NEW_HEAD, facts_key=OTHER_FACTS))
    assert hub_pass(checkpoints) == 1
    assert [name for name, *_rest in hub_rows(checkpoints)] == ["ordered", "refused", "ordered"]
    first = reported(checkpoints)
    assert (first["tell"]["event"], first["tell"]["head_key"]) == ("refused", HEAD)


def test_three_base_merges_in_a_row_never_stop_the_link(checkpoints: Checkpoints) -> None:
    """As many as the executor makes until somebody pushes (`basetake.ROUNDS`), and as many as refusals of one head stop
    a link (`store.MAX_REFUSALS`)."""
    handed(checkpoints)
    heads = [(NEW_HEAD, OTHER_FACTS), (THIRD_HEAD, THIRD_FACTS), (LAST_HEAD, LAST_FACTS)]
    assert len(heads) == store.MAX_REFUSALS
    for head, key in heads:
        moved(checkpoints, live(checkpoints))
        hubdecide.WAITING.clear()
        assert hub_pass(checkpoints) == 0  # the end is taken before the new head's facts are there
        assert (counted(checkpoints), untold(checkpoints)) == (0, None)
        finished(checkpoints, facts(head_key=head, facts_key=key))
        hubdecide.WAITING.clear()
        assert hub_pass(checkpoints) == 1
        assert state_of(checkpoints)[:2] == ("merging", None)
    names = [name for name, *_rest in hub_rows(checkpoints)]
    assert names == ["ordered", *["outdated", "ordered"] * 3]


HELD: dict[str, dict[str, Any]] = {
    "checks": {"checks": "failure"},
    "guard": {"checks": "failure", "guard": "failure", "guard_source": "approval"},
}
"""What the gate makes of a head while its checks run or one is red, by the reason the link then shows."""


def running(checkpoints: Checkpoints, reason: str) -> dict[str, Any]:
    """The head of the hub's own base merge while its light checks run: shown, and told by no report. Its facts."""
    moved(checkpoints, handed(checkpoints))
    found = facts(head_key=NEW_HEAD, facts_key=OTHER_FACTS, checks_running=True, workflow_red=False, **HELD[reason])
    finished(checkpoints, found)
    assert hub_pass(checkpoints) == 0
    for _ in range(2):
        answer = reported(checkpoints)
        assert (answer["state"], answer["reason"], answer["tell"]) == ("waiting", reason, None)
    return found


def told(reason: str) -> dict[str, Any]:
    source = {"guard_source": "approval"} if reason == "guard" else {}
    return {"event": "waiting", "reason": reason, "code": None, "head_key": NEW_HEAD, **source}


@pytest.mark.parametrize("reason", HELD)
def test_a_check_that_fails_while_others_run_is_told_once(checkpoints: Checkpoints, reason: str) -> None:
    """Red on the old state (#5051 at 23c174d): the running checks alone were told as a red check."""
    found = running(checkpoints, reason)
    finished(checkpoints, {**found, "facts_key": THIRD_FACTS, "red_checks": True})
    assert [reported(checkpoints)["tell"] for _ in range(2)] == [told(reason), None]


@pytest.mark.usefixtures("rules")
@pytest.mark.parametrize(
    ("status", "conclusion", "tells"),
    [
        ("completed", "failure", [told("checks"), None]),
        ("completed", "timed_out", [told("checks"), None]),
        ("in_progress", None, [None, None]),
    ],
)
def test_a_workflow_that_ended_red_without_a_red_check_is_told_while_another_check_runs(
    checkpoints: Checkpoints, status: str, conclusion: str | None, tells: list[dict[str, Any] | None]
) -> None:
    """From GitHub's answers to the session. Red on the old state (#5203): `red_checks` counts the check runs and
    statuses alone, so the failure of the workflow stayed silent as long as any other check ran."""
    read = head_of(status)
    read.answers[RUNS]["workflow_runs"][0]["conclusion"] = conclusion
    read.answers[LIGHT] = {"check_runs": [run_("check"), {**run_("other", ident=12), **QUEUED}]}
    seen = built(read, asked=False)
    assert seen[checks.WORKFLOW_RED] is (status == "completed")
    assert tells_of(checkpoints, seen) == tells


def tells_of(checkpoints: Checkpoints, seen: dict[str, Any]) -> list[dict[str, Any] | None]:
    """What two reports tell of the new head whose build found `seen`: a check runs, and `red_checks` names none."""
    assert (seen["red_checks"], seen["light_missing"], seen[checks.RUNNING]) == (False, False, True)
    said = {name: seen[name] for name in ("red_checks", "light_missing", checks.RUNNING, checks.WORKFLOW_RED)}
    moved(checkpoints, handed(checkpoints))
    # the gate's hold makes `checks` `failure` also while a check only runs (`hubfacts._gate_holds`)
    finished(checkpoints, facts(head_key=NEW_HEAD, facts_key=OTHER_FACTS, checks="failure", **said))
    assert hub_pass(checkpoints) == 0
    return [reported(checkpoints)["tell"] for _ in range(2)]


def passed(*others: dict[str, Any]) -> Any:
    """GitHub's answers for a head whose required workflow passed, with `others` and a check that is still queued."""
    read = head_of("completed")
    read.answers[RUNS]["workflow_runs"][0]["conclusion"] = "success"
    read.answers[LIGHT] = {"check_runs": [run_("check"), *others, {**run_("other", ident=12), **QUEUED}]}
    read.answers[f"/repos/{REPO}/check-runs/13/annotations"] = []  # the build asks them of a red check
    return read


@pytest.mark.usefixtures("rules")
@pytest.mark.parametrize(
    ("name", "conclusion", "tells"),
    [
        ("lint", "skipped", [told("checks"), None]),
        ("lint", "neutral", [told("checks"), None]),
        ("lint", "success", [None, None]),
        ("lint (${{ matrix.part }})", "skipped", [None, None]),  # a documented skip is no result
    ],
)
def test_a_check_that_ended_without_a_result_is_told_while_another_check_runs(
    checkpoints: Checkpoints, name: str, conclusion: str, tells: list[dict[str, Any] | None]
) -> None:
    """From GitHub's answers to the session. Red on the old state (#5308): `checks` stays `failure` for a skipped or
    neutral check, `red_checks` takes it as good, and the task heard of it only once the other check had ended."""
    seen = built(passed(run_(name, conclusion, ident=13)), asked=False)
    assert seen["checks"] == ("failure" if tells[0] else "pending")
    assert tells_of(checkpoints, seen) == tells


IGNORED_ONLY = {"required_workflows": [], "ignored_workflows": [".github/workflows/cancel.yml"]}
REQUIRED_ONLY = {
    "required_workflows": [".github/workflows/check.yml"],
    "required_checks": {".github/workflows/check.yml": ["check"]},
}
MERGED = f"/repos/{REPO}/commits/{MERGE}/check-runs"
TOLD_BY = (
    "red_checks",
    "light_missing",
    checks.RUNNING,
    checks.WORKFLOW_RED,
    checks.UNREAD,
    checks.WITHHELD,
    checks.REFUSED,
    checks.GUARD_UNREAD,
)
"""The facts of the checks the tell asks besides `checks`."""


def unknown(seen: dict[str, Any]) -> str | None:
    """Why nobody knows whether a check of the head is red: lists that did not read (`checks.UNREAD`), or something red
    that may be none of the head (`checks.WITHHELD`), which `develop` told as `checks`; None where it is known."""
    words = [name for name in (checks.UNREAD, checks.WITHHELD) if name in seen]
    assert len(words) < 2  # never both
    return words[0] if words else None


def shows(checkpoints: Checkpoints, read: Any, *, running: bool, **more: Any) -> tuple[dict[str, Any], list[Any]]:
    """What the build of GitHub's answers `read` finds of the new head, and what two reports then tell of it."""
    seen = built(read, asked=False)
    return seen, tells_held(checkpoints, seen, running=running, **more)


def announce(checkpoints: Checkpoints, *tokens: str) -> None:
    """The device that reports the link announced the features `tokens`."""
    checkpoints.outbox.desk.execute("UPDATE hub.device SET features = %s", list(tokens))


def tells_held(checkpoints: Checkpoints, seen: dict[str, Any], *, running: bool, **more: Any) -> list[Any]:
    """What two reports of a runner of this release tell of the new head, held by the facts `seen` of a build."""
    announce(checkpoints, CHECKS_UNREAD)
    assert seen.get(checks.RUNNING, False) is running
    said = {name: seen[name] for name in TOLD_BY if name in seen}
    # the gate holds the head until its checks end, which makes `checks` `failure` (`hubfacts._gate_holds`)
    state = "failure" if running else seen["checks"]
    finished(checkpoints, facts(head_key=NEW_HEAD, facts_key=OTHER_FACTS, checks=state, **said, **more))
    hubdecide.WAITING.clear()
    assert hub_pass(checkpoints) == 0  # the head stays held
    answers = [reported(checkpoints) for _ in range(2)]
    assert {answer["state"] for answer in answers} == {"waiting"}
    if "guard" not in more:
        assert {answer["reason"] for answer in answers} == {"checks"}  # and shows why
    return [answer["tell"] for answer in answers]


@pytest.mark.parametrize("conclusion", ["failure", "skipped"])
@pytest.mark.parametrize(
    ("lifecycle", "lost", "running"),
    [
        (IGNORED_ONLY, RUNS, True),
        (IGNORED_ONLY, RUNS, False),
        (REQUIRED_ONLY, RUNS, True),
        (REQUIRED_ONLY, RUNS, False),
        (CONFIG["lifecycle"], LIGHT, False),  # without the check runs nobody knows whether one runs
    ],
    ids=["ignored, running", "ignored, ended", "required, running", "required, ended", "no check runs"],
)
def test_an_unread_result_leaves_the_notice_to_the_real_failure(
    checkpoints: Checkpoints, rules: Rules, lifecycle: dict[str, Any], lost: str, conclusion: str, *, running: bool
) -> None:
    """From GitHub's answers to the session, at one head: reads that fail again and again, told once as what they are,
    one that works, and a check that really fails. Red on the old state (#5360): the failed read was told as a red
    check, once per head and reason, so the task heard nothing of the failure."""
    rules.config = {**CONFIG, "lifecycle": lifecycle}
    moved(checkpoints, handed(checkpoints))

    def answers(*others: dict[str, Any]) -> Any:
        read = passed(*others)
        if not running:
            read.answers[LIGHT]["check_runs"].pop()
        return read

    for first in (told(checks.UNREAD), None, None):
        read = answers()
        read.answers[lost] = GitHubAppError("unavailable", 502)
        seen, tells = shows(checkpoints, read, running=running)
        assert (seen["checks"], seen.get(checks.WORKFLOW_RED, False), seen[checks.UNREAD]) == ("failure", False, True)
        assert tells == [first, None]
    # the gate has not ended yet, else the head without a running check would be merged
    seen, tells = shows(checkpoints, answers(), running=running, **({} if running else {"guard": "pending"}))
    assert unknown(seen) is None
    assert tells == [None, None]
    failed = answers(run_("lint", conclusion, ident=13))
    seen, tells = shows(checkpoints, failed, running=running)
    assert seen["checks"] == "failure"
    assert tells == [told("checks"), None]


@pytest.mark.parametrize("lost", [RUNS, LIGHT])
def test_a_failure_that_did_read_is_told_beside_an_unread_result(
    checkpoints: Checkpoints, rules: Rules, lost: str
) -> None:
    """A red check of the head is known without the workflow runs, and one of the merge commit without the head's, where
    the lifecycle ignores no workflow."""
    rules.config = {**CONFIG, "lifecycle": REQUIRED_ONLY}
    moved(checkpoints, handed(checkpoints))
    read = passed()
    red = {"check_runs": [run_("check"), run_("lint", "failure", ident=13)]}
    read.answers[LIGHT if lost == RUNS else MERGED] = red
    read.answers[lost] = GitHubAppError("unavailable", 502)
    seen, tells = shows(checkpoints, read, running=False)
    assert unknown(seen) is None
    assert tells == [told("checks"), None]


@pytest.mark.parametrize("lost", [RUNS, LIGHT])
@pytest.mark.parametrize("conclusion", ["failure", "cancelled"])
def test_a_failure_that_may_be_one_of_an_ignored_workflow_is_told_as_unread(
    checkpoints: Checkpoints, rules: Rules, conclusion: str, lost: str
) -> None:
    """Only the workflow runs say that a failed check belongs to a workflow the lifecycle ignores. Red on the old state
    (#5589): `red_checks` counts it, so the task was told of a red check. Once they read, the check is left out and the
    head is no longer held."""
    rules.config = {**CONFIG, "lifecycle": IGNORED_ONLY}
    moved(checkpoints, handed(checkpoints))
    read, at = passed(), LIGHT if lost == RUNS else MERGED
    [passing] = read.answers[RUNS]["workflow_runs"]
    ignored = {"id": 9, "path": IGNORED_ONLY["ignored_workflows"][0], "check_suite_id": 9, "conclusion": conclusion}
    read.answers[RUNS]["workflow_runs"].append({**passing, **ignored})
    read.answers[at] = {"check_runs": [run_("check"), run_("cancel", conclusion, suite=9, ident=13)]}
    whole, read.answers[lost] = read.answers[lost], GitHubAppError("unavailable", 502)
    seen, tells = shows(checkpoints, read, running=False)
    assert (seen["checks"], seen["red_checks"], unknown(seen)) == ("failure", True, checks.WITHHELD)
    assert tells == [told(checks.UNREAD), None]
    read.answers[lost] = whole
    if lost == LIGHT:
        read.answers[LIGHT]["check_runs"].pop()
    seen = built(read, asked=False)
    assert (seen["checks"], seen[checks.WORKFLOW_RED], unknown(seen)) == ("success", False, None)


@pytest.mark.parametrize(
    ("run", "counts"),
    [
        (run_("lint", "failure", suite=9), False),
        (run_("lint", "failure", suite=None), True),
        ({**run_("lint", "failure"), "check_suite": {"id": "9"}}, True),  # no workflow run can name this suite
        (run_("lint", "failure", suite=5), True),  # the suite of a run that did read and is of no ignored workflow
        ({**run_("lint", "failure", suite=9), "app": {"id": 1, "slug": "another"}}, True),
        (run_("check", "failure", suite=9), True),
        (run_("check / part", "failure", suite=9), True),
    ],
    ids=["unknown", "no suite", "malformed suite", "known suite", "another app", "required", "required, called"],
)
def test_without_the_workflow_runs_only_a_run_of_no_ignored_workflow_counts(
    run: dict[str, Any], *, counts: bool
) -> None:
    runs = hubfacts._runs_in([run])
    assert checks.counting(runs, ("check",), ignored=None, settled={5}) == (runs if counts else [])
    assert checks.counting(runs, ("check",), ignored=frozenset()) == runs
    assert checks.counting(runs, (), ignored=frozenset({9})) == ([] if runs[0]["suite"] == 9 else runs)


@pytest.mark.parametrize("running", [True, False], ids=["running", "ended"])
def test_a_failed_database_notice_is_told_beside_unread_runs(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch, *, running: bool
) -> None:
    """The hub's own judgement comes after the lists of checks are judged. Red on the old state (#5397): the runs that
    did not read kept the failed judgement silent as long as they did not."""
    lifecycle = {"lifecycle": dict(backend.LIFECYCLE)}
    monkeypatch.setattr(hubfacts, "_rules", backend.JudgedRules(config=lifecycle).modules)
    monkeypatch.setattr(platform_light, "controller", lambda: backend.LOGIN)
    moved(checkpoints, handed(checkpoints))

    def seen(body: str) -> dict[str, Any]:
        read = backend.finished(files=[backend.MIGRATION], body=body)
        read.answers[f"/repos/{backend.JUDGED}/actions/runs"] = GitHubAppError("unavailable", 502)
        if running:
            read.answers[f"/repos/{backend.JUDGED}/commits/{BUILT}/check-runs"] = {
                "check_runs": [{**run_("other", ident=12), **QUEUED}]
            }
        return backend.build(read)

    unread = seen(f"Summary\n\n{database_notice.MARKER}")
    assert (unread["checks"], unread["red_checks"], unread[checks.UNREAD]) == ("failure", False, True)
    assert tells_held(checkpoints, unread, running=running) == [told(checks.UNREAD), None]
    failed = seen("Summary")
    assert (failed["checks"], failed["red_checks"], checks.UNREAD in failed) == ("failure", True, False)
    assert tells_held(checkpoints, failed, running=running) == [told("checks"), None]
    assert tells_held(checkpoints, seen("Summary"), running=running) == [None, None]


@pytest.mark.parametrize("running", [True, False], ids=["running", "ended"])
def test_an_invalid_ignore_is_told_beside_unread_runs(checkpoints: Checkpoints, rules: Rules, *, running: bool) -> None:
    """The ignored rows are judged after the build. Red on the old state (#5397), as with the database notice. A row
    that did not read is no failure and leaves the head as unread as it was."""
    rules.config = {**CONFIG, "lifecycle": IGNORED_ONLY}
    moved(checkpoints, handed(checkpoints))
    read = passed()
    if not running:
        read.answers[LIGHT]["check_runs"].pop()
    read.answers[RUNS] = GitHubAppError("unavailable", 502)
    seen = built(read, asked=False)

    def with_row(reason: str) -> dict[str, Any]:
        found = hubfacts.Built(BUILT, "develop", seen, hubfacts.Checked(True, None))
        return ignores.with_reasons(found, [["web", reason]]).facts

    unread = with_row(ignores.UNREAD)
    assert (unread["checks"], unread["red_checks"], unread[checks.UNREAD]) == ("failure", False, True)
    assert tells_held(checkpoints, unread, running=running) == [told(checks.UNREAD), None]
    refused = with_row(ignores.OWN)
    assert (refused["checks"], refused["red_checks"], checks.UNREAD in refused) == ("failure", True, False)
    assert tells_held(checkpoints, refused, running=running) == [told("checks"), None]
    assert tells_held(checkpoints, refused, running=running) == [None, None]


def ended() -> Any:
    """GitHub's answers for a head whose checks all passed."""
    read = passed()
    read.answers[LIGHT]["check_runs"].pop()
    return read


@pytest.mark.parametrize(("word", "rule"), [(checks.GATE_UNREAD, "gate"), (checks.LIGHT_UNREAD, "light")])
def test_a_gate_rule_that_did_not_read_is_told_as_unread(
    checkpoints: Checkpoints, rules: Rules, word: str, rule: str
) -> None:
    """Every check passed, and the rule that holds the head got no answer. Red on the old state (#5589): it was told as
    a red check, so a later refusal of the same rule was told no more. While a check still runs nothing is told."""
    moved(checkpoints, handed(checkpoints))
    rules.unread = {word}
    seen, tells = shows(checkpoints, passed(), running=True)
    assert (seen["checks"], tells) == ("failure", [None, None])
    seen, tells = shows(checkpoints, ended(), running=False)
    assert (seen["checks"], seen["red_checks"], unknown(seen)) == ("failure", False, checks.WITHHELD)
    assert tells == [told(checks.UNREAD), None]
    other = {"gate": "light", "light": "gate"}[rule]
    setattr(rules, other, False)  # the other rule did read and refuses the head
    assert unknown(built(ended(), asked=False)) is None
    setattr(rules, other, True)
    rules.unread = set()
    setattr(rules, rule, False)
    seen, tells = shows(checkpoints, ended(), running=False)
    assert (seen["checks"], unknown(seen), tells) == ("failure", None, [told("checks"), None])


@pytest.mark.parametrize("source", ["approval", "status"])
def test_a_verdict_that_did_not_read_is_told_as_unread(checkpoints: Checkpoints, rules: Rules, source: str) -> None:
    """Red on the old state (#5589): it was told as a red verdict, so the verdict was told no more once it read and was
    red. The verdict holds the head, so a red check beside it is not told in its place."""
    moved(checkpoints, handed(checkpoints))
    guard = {"guard": "failure", "guard_source": source}
    rules.unread = {checks.GUARD_UNREAD}
    seen = built(ended(), asked=False)
    assert (seen["guard"], seen["checks"], seen[checks.GUARD_UNREAD]) == ("failure", "success", True)
    assert tells_held(checkpoints, seen, running=False, **guard) == [told(checks.UNREAD), None]
    red = ended()
    red.answers[LIGHT]["check_runs"].append(run_("lint", "failure", ident=13))
    assert shows(checkpoints, red, running=False, **guard)[1] == [None, None]
    rules.unread = set()
    seen = built(ended(), asked=False)
    assert checks.GUARD_UNREAD not in seen
    assert tells_held(checkpoints, seen, running=False, **guard) == [{**told("guard"), "guard_source": source}, None]


def test_an_ignored_row_that_did_not_read_is_told_as_unread(checkpoints: Checkpoints, rules: Rules) -> None:
    """Beside checks that all passed. Red on the old state (#5589): it was told as a red check."""
    moved(checkpoints, handed(checkpoints))

    def with_row(read: Any, reason: str) -> dict[str, Any]:
        found = hubfacts.Built(BUILT, "develop", built(read, asked=False), hubfacts.Checked(True, None))
        return ignores.with_reasons(found, [["web", reason]]).facts

    waits = with_row(passed(), ignores.UNREAD)
    assert tells_held(checkpoints, waits, running=True) == [None, None]
    unread = with_row(ended(), ignores.UNREAD)
    assert (unread["checks"], unread["red_checks"], unknown(unread)) == ("failure", False, checks.WITHHELD)
    assert tells_held(checkpoints, unread, running=False) == [told(checks.UNREAD), None]
    assert tells_held(checkpoints, with_row(ended(), ignores.OWN), running=False) == [told("checks"), None]


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ({"checks": "success"}, {checks.WITHHELD: True}),
        ({"checks": "success", "guard": "failure"}, {checks.WITHHELD: True, checks.REFUSED: True}),
        ({"checks": "success", "guard": "failure", checks.GUARD_UNREAD: True}, {checks.WITHHELD: True}),
        ({"checks": "failure"}, {}),
        ({"checks": "failure", checks.UNREAD: True}, {}),
    ],
    ids=["green", "a red verdict that read", "an unread verdict", "red", "unread lists"],
)
def test_a_rule_that_did_not_read_says_so_only_where_it_alone_holds_the_head(
    before: dict[str, Any], after: dict[str, Any]
) -> None:
    facts = dict(before)
    checks.withhold(facts)
    assert facts == {**before, **after}
    checks.add_failure(facts)
    assert not {checks.UNREAD, checks.WITHHELD, checks.REFUSED} & facts.keys()


@pytest.mark.parametrize(
    ("before", "proven", "after"),
    [
        (checks.UNREAD, {"checks"}, {checks.WORKFLOW_RED: True}),
        (checks.UNREAD, {"checks", checks.LIGHT_IDLE}, {checks.WORKFLOW_RED: True, checks.WITHHELD: True}),
        (checks.UNREAD, {"guard"}, {checks.UNREAD: True, checks.REFUSED: True}),
        (checks.WITHHELD, {"checks"}, {}),
        (checks.WITHHELD, {"checks", checks.LIGHT_IDLE}, {checks.WITHHELD: True}),
        (checks.WITHHELD, {"guard"}, {checks.WITHHELD: True, checks.REFUSED: True}),
        ("other", {"checks", "guard"}, {"other": True}),
    ],
)
def test_what_the_gate_proved_decides_what_is_still_unknown(
    before: str, proven: set[str], after: dict[str, Any]
) -> None:
    facts: dict[str, Any] = {before: True}
    checks.add_proven(facts, proven)
    assert facts == after


def half_read(lost: str, *found: dict[str, Any]) -> Any:
    """GitHub's answers while the check runs of `lost`, the head or the merge commit, do not read and `found` are those
    of the other one."""
    read = passed()
    read.answers[MERGED if lost == LIGHT else LIGHT] = {"check_runs": list(found)}
    read.answers[lost] = GitHubAppError("unavailable", 502)
    return read


@pytest.mark.parametrize("lost", [LIGHT, MERGED], ids=["head unread", "merge commit unread"])
@pytest.mark.parametrize("conclusion", ["neutral", "skipped"])
@pytest.mark.parametrize(
    ("name", "lifecycle"),
    [("check", CONFIG["lifecycle"]), ("lint", REQUIRED_ONLY)],
    ids=["required", "nothing is ignored"],
)
def test_a_check_without_a_result_is_told_where_only_one_list_reads(
    checkpoints: Checkpoints, rules: Rules, *, name: str, lifecycle: dict[str, Any], conclusion: str, lost: str
) -> None:
    """Red on the old state (#5397): without the other list no required check was judged, and `red_checks` takes neutral
    and skipped as good. A skipped check that is not required may be one of a workflow the base deleted, which nobody
    asks without the other list, so it stays unread; red before (#5589)."""
    rules.config = {**CONFIG, "lifecycle": lifecycle}
    moved(checkpoints, handed(checkpoints))
    seen, tells = shows(checkpoints, half_read(lost, run_(name)), running=False)
    assert (seen["checks"], seen[checks.UNREAD], tells) == ("failure", True, [told(checks.UNREAD), None])
    failed = half_read(lost, run_(name, conclusion, ident=13))
    red = name == "check" or conclusion == "neutral"
    seen, tells = shows(checkpoints, failed, running=False)
    assert (seen["checks"], unknown(seen)) == ("failure", None if red else checks.WITHHELD)
    assert tells == [told("checks") if red else None, None]
    assert shows(checkpoints, failed, running=False)[1] == [None, None]


TIP = "7" * 40
TREE, COMPARED = f"/repos/{REPO}/contents/.github/workflows", f"/repos/{REPO}/compare/{TIP}...{BUILT}"
TIP_AT, JOBS = f"/repos/{REPO}/git/ref/heads/develop", f"/repos/{REPO}/actions/runs/9/attempts/1/jobs"
AT = {"TIP": TIP_AT, "TREE": TREE, "COMPARED": COMPARED, "RUNS": RUNS, "MERGED": MERGED, "JOBS": JOBS}
LOST, MISSING = GitHubAppError("unavailable", 502), GitHubAppError("not_found", 404)
GONE, OTHER_YML = ".github/workflows/gone.yml", ".github/workflows/other.yml"
PAGE = {"files": [{"filename": f"{at}.md", "status": "added"} for at in range(hubfacts.COMPARE_FILES)]}
SKIP = run_("lint", "skipped", suite=9, ident=13)
ELSEWHERE = {**SKIP, "app": {"id": 1, "slug": "another"}}
JOB = {"id": 13, "run_id": 9, "run_attempt": 1, "status": "completed", "conclusion": "skipped",
       "html_url": f"https://github.com/{REPO}/actions/runs/9/job/13"}  # fmt: skip


def one_file(**item: Any) -> dict[str, Any]:
    return {"files": [item]}


def judged(**answers: Any) -> Any:
    """GitHub's answers for a head whose workflow `gone.yml` was skipped and is no longer on the base, all of them
    whole, so the skipped run `SKIP` is left out, but for `answers` by the name of a path in `AT`. `files` is the
    count of the pull request, `skip` the skipped check run, `suite` the one the workflow run names."""
    read = passed()
    [passing] = read.answers[RUNS]["workflow_runs"]
    run = {"id": 9, "path": GONE, "check_suite_id": answers.pop("suite", 9), "conclusion": "skipped", "run_attempt": 1}
    read.answers[RUNS] = {"workflow_runs": [passing, {**passing, **run}]}
    read.answers[LIGHT] = {"check_runs": [run_("check"), answers.pop("skip", SKIP)]}
    read.answers[TIP_AT] = {"object": {"sha": TIP}}
    read.answers[TREE] = [{"name": "check.yml", "path": ".github/workflows/check.yml"}]
    read.answers[COMPARED] = one_file(filename="a.py", status="modified")
    read.answers[JOBS] = {"total_count": 1, "jobs": [JOB]}
    read.pulls = [pull(changed_files=answers.pop("files", 1), additions=0, deletions=0)]
    read.answers.update({AT[name]: answer for name, answer in answers.items()})
    return read


def reports(checkpoints: Checkpoints, rules: Rules, lifecycle: dict[str, Any], read: Any) -> Iterator[tuple[Any, ...]]:
    """What is found and told, one report after the other: the checks of the head do not read, then twice `read`."""
    rules.config = {**CONFIG, "lifecycle": lifecycle}
    moved(checkpoints, handed(checkpoints))
    whole, read.answers[LIGHT] = read.answers[LIGHT], LOST
    for turn in range(3):
        seen, tells = shows(checkpoints, read, running=False)
        read.answers[LIGHT] = whole
        assert seen["checks"] == "failure", turn
        yield unknown(seen) is not None, *tells


MANY = hubfacts.COMPARE_FILES
DEFINITE: dict[str, dict[str, Any]] = {
    "many files, no listing": {"files": MANY, "TREE": MISSING},
    "many files, no workflow runs": {"files": MANY, "RUNS": LOST},
    "many files, no merge commit": {"files": MANY, "MERGED": LOST},
    "full comparison": {"files": 2, "COMPARED": PAGE},  # fewer files than entries: a type change is two entries
    # a small pull request adds the first workflow of the repository
    "added, no listing": {"TREE": MISSING, "COMPARED": one_file(filename=GONE, status="added")},
    "added, listing unread": {"TREE": LOST, "COMPARED": one_file(filename=GONE, status="added")},
    "changed, listing unread": {"TREE": LOST, "COMPARED": one_file(filename=GONE, status="modified")},
    "deleted, listing unread": {"TREE": LOST, "COMPARED": one_file(filename=GONE, status="removed")},
    "renamed, listing unread": {
        "TREE": LOST, "COMPARED": one_file(filename=OTHER_YML, status="renamed", previous_filename=GONE)
    },
    "renamed to it, listing unread": {
        "TREE": LOST, "COMPARED": one_file(filename=GONE, status="renamed", previous_filename=OTHER_YML)
    },
    "many files, listing unread": {"files": 2, "TREE": LOST, "COMPARED": PAGE},
    "no workflow on the base": {"TREE": MISSING},
    "empty listing": {"TREE": []},
    "listing out of form": {"TREE": [{"name": "check.yml"}]},
    "a run without a suite": {"suite": None},
    "a run with a malformed suite": {"suite": "9"},
    "another app, no workflow runs": {"skip": ELSEWHERE, "RUNS": LOST},
    "another app, no merge commit": {"skip": ELSEWHERE, "MERGED": LOST},
}  # fmt: skip
"""Answers no later build can change at this head and base (`hubfacts._place`): of none the base deleted the
workflow."""
OPEN: dict[str, dict[str, Any]] = {
    **{name: {name: LOST} for name in AT},
    "no comparison": {"COMPARED": MISSING},
    "another comparison": {"files": 2},
    "no jobs": {"JOBS": MISSING},
    "jobs cut": {"JOBS": {"total_count": 2, "jobs": [JOB]}},
}
"""Answers that prove nothing, so a later build asks again."""


@pytest.mark.parametrize("name", DEFINITE)
def test_a_skipped_check_no_build_can_ever_leave_out_is_told_after_an_unread_list(
    checkpoints: Checkpoints, rules: Rules, name: str
) -> None:
    """Red before (#5589): it stayed unread for ever, so no notice named the check after the first one."""
    found = list(reports(checkpoints, rules, REQUIRED_ONLY, judged(**DEFINITE[name])))
    assert found == [(True, told(checks.UNREAD), None), (False, told("checks"), None), (False, None, None)]


@pytest.mark.parametrize("name", OPEN)
def test_a_skipped_check_a_later_read_can_leave_out_stays_unread_until_then(
    checkpoints: Checkpoints, rules: Rules, name: str
) -> None:
    """The read fails and then works: nothing was told as a failure, and the head is no longer held."""
    found = list(reports(checkpoints, rules, REQUIRED_ONLY, judged(**OPEN[name])))
    assert found == [(True, told(checks.UNREAD), None), (True, None, None), (True, None, None)]
    assert built(judged(), asked=False)["checks"] == "success"


@pytest.mark.parametrize("name", ["RUNS", "MERGED"])
@pytest.mark.parametrize("required", [False, True], ids=["not required", "required"])
def test_many_files_say_nothing_of_a_check_that_may_be_ignored(
    checkpoints: Checkpoints, rules: Rules, name: str, *, required: bool
) -> None:
    """They settle whether the base deleted the workflow, not whether the lifecycle ignores it, which only the workflow
    runs say; a required check is none of an ignored workflow."""
    skip = {**SKIP, "name": "check"} if required else SKIP
    lifecycle: Any = CONFIG["lifecycle"]
    found = list(reports(checkpoints, rules, lifecycle, judged(files=MANY, skip=skip, **{name: LOST})))
    after = [(False, told("checks"), None), (False, None, None)] if required else [(True, None, None)] * 2
    assert found == [(True, told(checks.UNREAD), None), *after]


@pytest.mark.parametrize("lost", [LIGHT, MERGED], ids=["head unread", "merge commit unread"])
@pytest.mark.parametrize(
    ("name", "suite", "lifecycle"),
    [
        ("lint (${{ matrix.part }})", 1, REQUIRED_ONLY),
        (checks.CANCELLER_JOB, None, REQUIRED_ONLY),
        ("lint", 9, CONFIG["lifecycle"]),  # nobody knows whether its workflow is an ignored one
    ],
    ids=["placeholder", "canceller", "maybe ignored"],
)
def test_a_documented_skip_is_no_failure_where_only_one_list_reads(
    checkpoints: Checkpoints, rules: Rules, *, name: str, suite: int | None, lifecycle: dict[str, Any], lost: str
) -> None:
    """The skip takes nothing from the failure of a required check that comes beside it."""
    rules.config = {**CONFIG, "lifecycle": lifecycle}
    moved(checkpoints, handed(checkpoints))
    skip = run_(name, "skipped", suite=suite, ident=13)
    seen, tells = shows(checkpoints, half_read(lost, run_("check"), skip), running=False)
    assert (seen["checks"], seen[checks.UNREAD], tells) == ("failure", True, [told(checks.UNREAD), None])
    _, tells = shows(checkpoints, half_read(lost, run_("check", "skipped"), skip), running=False)
    assert tells == [told("checks"), None]


@pytest.mark.usefixtures("rules")
@pytest.mark.parametrize("asked", [False, True])
def test_the_status_of_the_rows_is_a_failure_only_where_no_runs_verdict_is_owed(*, asked: bool) -> None:
    """Where a run's verdict is owed, the status only shows it, and that verdict did not read."""
    read = half_read(MERGED, run_("check"))
    read.answers[STATUSES] = {"statuses": [{"context": checks.HEAVY_ROWS, "state": "failure"}], "total_count": 1}
    seen = built(read, asked=asked)
    assert (seen["checks"], seen["red_checks"], seen.get(checks.UNREAD, False)) == ("failure", True, asked)


def without_job(conclusion: str = "failure") -> Any:
    """GitHub's answers for a head whose required workflow ended with `conclusion` and without a red job (#5308)."""
    read = passed()
    read.answers[RUNS]["workflow_runs"][0]["conclusion"] = conclusion
    return read


@pytest.mark.usefixtures("rules")
@pytest.mark.parametrize("conclusion", ["failure", "success", "skipped", "startup_failure"])
def test_a_failed_workflow_is_told_while_the_runs_of_the_merge_commit_do_not_read(
    checkpoints: Checkpoints, conclusion: str
) -> None:
    """Red on the old state (#5397): without the runs of the merge commit those of the head were dropped as well, so
    the task was told that nobody knows. A workflow that passed proves no failure, and the head stays unread. Nor does
    one whose only run on the head had no job, red before for `skipped` and `startup_failure` (#5589)."""
    moved(checkpoints, handed(checkpoints))
    lost = without_job(conclusion)
    items = lost.items

    async def half(path: str, *, params: Any = None, **named: Any) -> Any:
        if path == RUNS and params == {"head_sha": MERGE}:
            raise GitHubAppError("unavailable", 502)
        return await items(path, params=params, **named)

    lost.items = half
    red = conclusion == "failure"
    seen, tells = shows(checkpoints, lost, running=True)
    # the merge, its key and every other judge take the runs as unread all the same
    assert (seen["checks"], seen[hubfacts.LIGHT_UNREAD], seen["light_missing"]) == ("failure", True, False)
    why = {"failure": None, "success": checks.UNREAD}.get(conclusion, checks.WITHHELD)
    assert (seen[checks.WORKFLOW_RED], unknown(seen)) == (conclusion != "success", why)
    assert tells == [told("checks" if red else checks.UNREAD), None]
    _, tells = shows(checkpoints, without_job(), running=True)
    assert tells == [None if red else told("checks"), None]


@pytest.mark.parametrize("conclusion", ["failure", "success", "skipped", "startup_failure"])
def test_the_light_check_rule_names_a_failed_workflow_beside_an_unread_list(
    checkpoints: Checkpoints, rules: Rules, monkeypatch: pytest.MonkeyPatch, conclusion: str
) -> None:
    """Without the checks of the merge commit the build asks for no workflow runs, but the light-check rule reads those
    of the head. Red on the old state (#5397): its yes or no lost that a workflow failed. One whose only run had no job
    holds the head and proves no failure, red before for `skipped` and `startup_failure` (#5589)."""
    modules = rules.modules()
    modules["gate"].light_passes = gate.light_passes
    monkeypatch.setattr(hubfacts, "_rules", lambda: modules)
    moved(checkpoints, handed(checkpoints))
    read = half_read(MERGED, run_("check"))
    read.answers[RUNS]["workflow_runs"][0]["conclusion"] = conclusion
    lifecycle = {"enabled": True, "auto_ready": False, "required_workflows": [PATH], "ignored_workflows": []}
    trusted = {"schema": "pr-guard/v1", "a38": {"enforce": [], "exclude": [], "default": "enforce"}}
    read.files[".github/pr-guard.json"] = json.dumps({**trusted, "lifecycle": lifecycle})
    assert asyncio.run(gate.light_passes(read, REPO, NUMBER, BUILT)) is (conclusion == "success")
    seen, tells = shows(checkpoints, read, running=False)
    red = conclusion == "failure"
    why = {"failure": None, "success": checks.UNREAD}.get(conclusion, checks.WITHHELD)
    assert (seen["checks"], unknown(seen)) == ("failure", why)
    assert tells == [told("checks" if red else checks.UNREAD), None]


@pytest.mark.parametrize("cut", [False, True], ids=["502", "cut"])
@pytest.mark.parametrize("lost", [BUILT, MERGE], ids=["head", "merge commit"])
@pytest.mark.parametrize("conclusion", ["failure", "success"])
def test_a_failed_check_is_told_while_the_statuses_of_its_commit_do_not_read(
    checkpoints: Checkpoints, rules: Rules, *, conclusion: str, lost: str, cut: bool
) -> None:
    """Red on the old state (#5397): a commit's checks and statuses read together or not at all, so the red check that
    did read was dropped with the statuses."""
    rules.config = {**CONFIG, "lifecycle": REQUIRED_ONLY}
    moved(checkpoints, handed(checkpoints))
    read, status = passed(), f"/repos/{REPO}/commits/{lost}/status"
    whole = read.answers[status]
    read.answers[f"/repos/{REPO}/commits/{lost}/check-runs"] = {
        "check_runs": [run_("check"), run_("lint", conclusion, ident=13)]
    }
    read.answers[status] = {**whole, "total_count": 300} if cut else GitHubAppError("unavailable", 502)
    red = conclusion == "failure"
    seen, tells = shows(checkpoints, read, running=False)
    assert (seen["checks"], seen["red_checks"], checks.UNREAD in seen) == ("failure", True, not red)
    assert tells == [told("checks" if red else checks.UNREAD), None]
    if red:
        read.answers[status] = whole
        assert shows(checkpoints, read, running=lost == MERGE)[1] == [None, None]


@pytest.mark.parametrize(
    ("repo", "app", "name", "kept"),
    [
        (backend.JUDGED, "dfx", "agent/checks", False),  # a newer green status may have replaced it
        (backend.JUDGED, "actions", "lint", True),
        (REPO, "dfx", "agent/checks", True),
        (REPO, "dfx", "agent/migrations", False),
    ],
)
def test_only_what_no_status_can_replace_is_known_without_the_statuses(
    repo: str, app: str, name: str, *, kept: bool
) -> None:
    own = {checks.OWN: True} if app == "dfx" else {}
    run = {"id": 1, "name": name, "status": "completed", "conclusion": "failure", "suite": 1, **own}
    assert hubfacts._still_known(repo, [run, {**run, "id": 2, checks.DISPLAY: True}]) == ([run] if kept else [])


@pytest.mark.parametrize(
    ("reasons", "reason"),
    [
        ((approval_gate.SHARED,), "guard"),
        ((approval_gate.SHARED, approval_gate.RUNNING), "guard"),
        ((approval_gate.RUNNING,), checks.UNREAD),
        ((approval_gate.TRUNCATED,), checks.UNREAD),
        ((f"{approval_gate.UNREADABLE}: unavailable",), checks.UNREAD),
        (None, checks.UNREAD),  # the mirror of the check runs names no text of the verdict: nobody knows why it is red
    ],
    ids=["shared", "shared, running", "running", "cut", "unreadable", "no text"],
)
def test_a_refusal_of_the_gates_own_is_told_beside_an_unread_list(
    checkpoints: Checkpoints,
    rules: Rules,
    monkeypatch: pytest.MonkeyPatch,
    reasons: tuple[str, ...] | None,
    reason: str,
) -> None:
    """From the gate's check run to the session, while the checks of the merge commit do not read. Red on the old state
    (#5397): the refusal was told as if nobody knew it."""
    a38 = approval.SHIPPED["a38"]
    served = {name: [*a38[name], REPO] for name in ("inline", "guard_removed")}
    monkeypatch.setattr(approval, "SHIPPED", {**approval.SHIPPED, "a38": {**a38, **served}})
    modules = rules.modules()
    modules["policy"].guard_of = approval.guard_of
    monkeypatch.setattr(hubfacts, "_rules", lambda: modules)
    moved(checkpoints, handed(checkpoints))
    verdict = {**run_("agent/approval", "failure", ident=14), "app": {"id": approval.SHIPPED["check_app_id"]}}
    if reasons is not None:
        title, text = approval_gate.summary(approval_gate.Decision(False, reasons, False, None), BUILT)
        verdict["output"] = {"title": title, "summary": text}
    read = half_read(MERGED, run_("check"), verdict)
    seen = built(read, asked=False)
    assert (seen["guard"], seen["guard_source"], seen[checks.UNREAD]) == ("failure", "approval", True)
    assert seen.get(checks.REFUSED, False) is (reason == "guard")
    guard = {name: seen[name] for name in ("guard", "guard_source")}
    assert tells_held(checkpoints, seen, running=False, **guard) == [told(reason), None]


BLIND = {checks.WORKFLOW_RED: False, checks.UNREAD: True}
TURNS: dict[str, dict[str, Any]] = {
    "unread": {**HELD["checks"], **BLIND},
    "unread guard": {**HELD["guard"], **BLIND},
    "unread, running": {**HELD["checks"], **BLIND, checks.RUNNING: True},
    "red": {**HELD["checks"], "red_checks": True},
    "withheld": {**HELD["checks"], "red_checks": True, checks.WITHHELD: True},
    "withheld guard": {**HELD["guard"], "red_checks": True, checks.WITHHELD: True},
    # the gate refuses the head for a reason of its own, for example one several open pull requests share
    "red guard": {"guard": "failure", "guard_source": "approval"},
    "refused guard": {**HELD["guard"], **BLIND, checks.REFUSED: True},
    "migrations": {"migrations": "failure"},
    "unread migrations": {"migrations": "failure", hubfacts.MIGRATIONS_UNREAD: True},
    "unread verdict of the guard": {"guard": "failure", "guard_source": "approval", checks.GUARD_UNREAD: True},
    "red behind the unread guard": {**HELD["guard"], "red_checks": True, checks.GUARD_UNREAD: True},
}
"""What a build finds of one head, by a name."""


@pytest.mark.parametrize("older", [False, True], ids=["this runner", "older runner"])
@pytest.mark.parametrize(
    ("turns", "tells", "key"),
    [
        (["unread"] * 3, ["checks_unread", None, None], "checks_unread"),
        (["unread, running", "unread"], ["checks_unread", None], "checks_unread"),
        (["unread", "red", "unread", "red"], ["checks_unread", "checks", None, None], "checks"),
        (["red", "unread", "red"], ["checks", None, None], "checks"),
        (["unread", "unread guard"], ["checks_unread", None], "checks_unread"),
        (["unread guard", "red guard", "unread guard"], ["checks_unread", "guard", None], "guard"),
        (["red guard", "unread"], ["guard", None], "guard"),
        (["unread guard", "refused guard", "red guard"], ["checks_unread", "guard", None], "guard"),
        (["refused guard", "unread", "red"], ["guard", None, "checks"], "checks"),
        # the key names the last reason alone: another one in between does not bring the unread notice back
        (["unread", "migrations", "unread"], ["checks_unread", "migrations", None], "migrations_checks_unread"),
        (["red", "migrations"], ["checks", "migrations"], "migrations_checks_unread"),
        (["red", "migrations", "unread"], ["checks", "migrations", None], "migrations_checks_unread"),
        (["unread", "migrations", "red"], ["checks_unread", "migrations", "checks"], "checks"),
    ],
)
def test_an_unread_head_is_told_once_and_takes_no_notice_from_a_failure(
    checkpoints: Checkpoints, *, turns: list[str], tells: list[str | None], key: str, older: bool
) -> None:
    """At one head, two reports after each build. Red on the old state (#5397): what did not read was told nothing, and
    with it a red verdict of the gate that has a reason of its own. A runner without a text for `checks_unread` is told
    the reason the link shows, as before, under the key of the unread notice: the failure is told there as well."""
    announce(checkpoints, *([] if older else [CHECKS_UNREAD]))
    moved(checkpoints, handed(checkpoints))
    for turn, reason in zip(turns, tells, strict=True):
        finished(checkpoints, facts(head_key=NEW_HEAD, facts_key=OTHER_FACTS, **TURNS[turn]))
        answers = [reported(checkpoints) for _ in range(2)]
        shown = "migrations" if turn.endswith("migrations") else "guard" if turn.endswith("guard") else "checks"
        assert {(answer["state"], answer["reason"]) for answer in answers} == {("waiting", shown)}
        named = shown if older and reason == checks.UNREAD else reason
        assert [answer["tell"] for answer in answers] == [None if named is None else told(named), None], turn
    assert state_of(checkpoints)[6] == f"{hub_key(NEW_HEAD)} {key}"


@pytest.mark.parametrize("older", [False, True], ids=["this runner", "older runner"])
@pytest.mark.parametrize(
    ("turns", "tells", "older_tells"),
    [
        (["withheld", "withheld", "red"], ["checks_unread", None, "checks"], ["checks", None, None]),
        (["red", "withheld", "red"], ["checks", None, None], ["checks", None, None]),
        (["withheld guard", "red guard"], ["checks_unread", "guard"], ["guard", None]),
        (["unread", "withheld", "red"], ["checks_unread", None, "checks"], ["checks", None, "checks"]),
        (
            ["unread migrations", "unread migrations", "migrations"],
            ["checks_unread", None, "migrations"],
            ["migrations", None, None],
        ),
        (
            ["migrations", "unread migrations", "migrations"],
            ["migrations", None, None],
            ["migrations", None, None],
        ),
        (["unread migrations", "red"], ["checks_unread", "checks"], ["migrations", "checks"]),
        (["unread verdict of the guard", "red guard"], ["checks_unread", "guard"], ["guard", None]),
        (["unread verdict of the guard", "red behind the unread guard"], ["checks_unread", None], ["guard", None]),
    ],
)
def test_what_is_withheld_is_told_as_unread_and_takes_no_notice_from_a_failure(
    checkpoints: Checkpoints, *, turns: list[str], tells: list[str | None], older_tells: list[str | None], older: bool
) -> None:
    """Red on the old state (#5589): each was told as red and used up that notice. A runner without a text for
    `checks_unread` hears the reason itself, once, under its own key: the failure found later is the one it heard.
    `test_unread_states.py` asks what the time does."""
    announce(checkpoints, *([] if older else [CHECKS_UNREAD]))
    moved(checkpoints, handed(checkpoints))
    for turn, reason in zip(turns, older_tells if older else tells, strict=True):
        finished(checkpoints, facts(head_key=NEW_HEAD, facts_key=OTHER_FACTS, **TURNS[turn]))
        answers = [reported(checkpoints) for _ in range(2)]
        shown = "migrations" if turn.endswith("migrations") else "guard" if turn.endswith("guard") else "checks"
        assert {(answer["state"], answer["reason"]) for answer in answers} == {("waiting", shown)}
        assert [answer["tell"] for answer in answers] == [None if reason is None else told(reason), None], turn


@pytest.mark.parametrize(
    ("turn", "before", "told_as"),
    [
        ("withheld", "checks", checks.UNREAD),
        ("red", "checks", "checks"),
        ("unread verdict of the guard", "guard", checks.UNREAD),
        ("red guard", "guard", "guard"),
        ("unread migrations", "migrations", checks.UNREAD),
        ("migrations", "migrations", "migrations"),
    ],
)
def test_the_first_report_after_a_deployment_tells_no_failure_the_earlier_build_could_not_judge(
    checkpoints: Checkpoints, turn: str, before: str, told_as: str
) -> None:
    """The facts an earlier release kept say `failure` and not whether something only did not read. Red on the old state
    (#5589): they were told as red at the first report, which used up the notice. The next build says which it is."""
    announce(checkpoints, CHECKS_UNREAD)
    moved(checkpoints, handed(checkpoints))
    kept = {"head_key": NEW_HEAD, "facts_key": OTHER_FACTS, **TURNS[turn]}
    words = (checks.WITHHELD, checks.GUARD_UNREAD, hubfacts.MIGRATIONS_UNREAD)
    earlier = {name: value for name, value in kept.items() if name not in words}
    finished(checkpoints, facts(**earlier, **{hubfacts.TELL_CHECK: None}))
    for _ in range(2):
        answer = reported(checkpoints)
        assert (answer["state"], answer["reason"], answer["tell"]) == ("waiting", before, None)
    finished(checkpoints, facts(**kept))
    assert [reported(checkpoints)["tell"] for _ in range(2)] == [told(told_as), None]


def test_every_other_reason_is_told_from_the_facts_of_an_earlier_build(checkpoints: Checkpoints) -> None:
    moved(checkpoints, handed(checkpoints))
    found = facts(head_key=NEW_HEAD, facts_key=OTHER_FACTS, changes_requested=True)
    finished(checkpoints, {**found, hubfacts.TELL_CHECK: None})
    assert [reported(checkpoints)["tell"] for _ in range(2)] == [told("changes_requested"), None]


PATH = ".github/workflows/check.yml"
ENDED = {"path": PATH, "status": "completed", "conclusion": "success", "order": ("2026-12-15T10:00:00Z", 1, 1)}


@pytest.mark.parametrize(
    ("paths", "workflow_runs", "run", "ignored", "expected"),
    [
        ((PATH,), [ENDED], ("other", "success", 1), frozenset(), False),
        ((PATH,), [{**ENDED, "conclusion": "failure"}], ("other", "success", 1), frozenset(), True),
        # runs that did not read are no failure, whether the lifecycle requires or ignores some
        ((PATH,), None, ("other", "success", 1), frozenset(), False),
        ((), None, ("other", "success", 1), frozenset(), False),
        ((), None, ("other", "success", 1), None, False),
        ((PATH,), None, ("other", "skipped", 1), frozenset(), True),  # nothing is ignored, so this check is known
        ((), None, ("other", "skipped", 1), None, False),  # nobody knows whether it is ignored
        ((PATH,), None, ("check", "skipped", 1), None, True),
        ((PATH,), [ENDED], ("other", "skipped", 1), frozenset(), True),
        ((PATH,), [ENDED], ("other", "skipped", 9), frozenset({9}), False),
        ((PATH,), [ENDED], ("check", "skipped", 9), frozenset({9}), True),  # a required check has no ignored run
        ((PATH,), [ENDED], ("agent/approval", "neutral", 1), frozenset(), False),  # the gate's own verdict
    ],
)
def test_the_fact_says_whether_something_really_ended_red(
    paths: tuple[str, ...],
    workflow_runs: list[dict[str, Any]] | None,
    run: tuple[str, str, int],
    ignored: frozenset[int] | None,
    *,
    expected: bool,
) -> None:
    name, conclusion, suite = run
    runs: list[dict[str, Any]] = [
        {"id": 1, "name": name, "status": "completed", "conclusion": conclusion, "suite": suite},
        {"id": 2, "name": "late", "suite": 1, **QUEUED},
    ]
    verdicts = frozenset({"agent/approval"})
    found = checks.workflow_red(paths, ("check",), workflow_runs, runs, verdicts=verdicts, ignored=ignored)
    assert found == {checks.WORKFLOW_RED: expected}


@pytest.mark.parametrize(
    ("name", "conclusion", "red", "unknown"),
    [
        ("other", "skipped", False, True),
        ("other", "neutral", True, False),
        ("check", "skipped", True, True),  # a required check counts whatever its workflow is
        ("agent/approval", "skipped", False, False),
        ("lint (${{ matrix.part }})", "skipped", False, False),
    ],
)
def test_a_skipped_run_nobody_can_place_is_no_proven_failure(
    name: str, conclusion: str, *, red: bool, unknown: bool
) -> None:
    runs = [{"id": 1, "name": name, "status": "completed", "conclusion": conclusion, "suite": 9}]
    verdicts = frozenset({"agent/approval"})
    named: dict[str, Any] = {"verdicts": verdicts, "ignored": frozenset(), "unsure": frozenset({9})}
    assert checks.workflow_red((), ("check",), [], runs, **named) == {checks.WORKFLOW_RED: red}
    assert checks.doubted(runs, **named) is unknown


@pytest.mark.parametrize("reason", HELD)
def test_a_head_still_held_when_nothing_runs_any_more_is_told_once(checkpoints: Checkpoints, reason: str) -> None:
    """The facts differ in the running check alone, which is no part of the facts key."""
    found = running(checkpoints, reason)
    del found["checks_running"]
    finished(checkpoints, found)
    assert [reported(checkpoints)["tell"] for _ in range(2)] == [told(reason), None]


@pytest.mark.parametrize("reason", HELD)
def test_a_head_whose_checks_pass_is_ordered_without_a_tell(checkpoints: Checkpoints, reason: str) -> None:
    running(checkpoints, reason)
    finished(checkpoints, facts(head_key=NEW_HEAD, facts_key=THIRD_FACTS))
    hubdecide.WAITING.clear()
    assert hub_pass(checkpoints) == 1
    assert (reported(checkpoints)["tell"], requests(checkpoints)) == (None, 2)


@pytest.mark.parametrize("restarted", [False, True], ids=["as it is", "after a person's setting"])
def test_the_old_head_is_not_ordered_again_while_its_facts_are_still_there(
    checkpoints: Checkpoints, *, restarted: bool
) -> None:
    """The facts a report read before the new head came are those of the attempt: neither the hub's pass nor a report
    orders them again, and the link shows `outdated`, never a refusal. The new head is ordered."""
    moved(checkpoints, handed(checkpoints))
    checkpoints.outbox.desk.execute("UPDATE hub.auto_merge_state SET restarted = %s WHERE tag = %s", restarted, TAG)
    for _ in range(3):
        hubdecide.WAITING.clear()
        assert hub_pass(checkpoints) == 0
        assert state_of(checkpoints)[:3] == ("waiting", "outdated", False)
        [found] = full(checkpoints, merge_item(facts()))
        assert (found["state"], found["reason"], found["tell"]) == ("waiting", "outdated", None)
    assert (requests(checkpoints), counted(checkpoints)) == (1, 0)
    finished(checkpoints, facts(head_key=NEW_HEAD, facts_key=OTHER_FACTS))
    hubdecide.WAITING.clear()
    assert hub_pass(checkpoints) == 1
    assert requests(checkpoints) == 2


def unread(checkpoints: Checkpoints) -> None:
    """A report while the hub has no facts of the head."""
    [found] = full(checkpoints, merge_item(None))
    assert (found["state"], found["reason"] in READ_REASONS) == ("waiting", True), found


def missed(checkpoints: Checkpoints) -> None:
    """A report on facts of the head that miss a condition."""
    [found] = full(checkpoints, merge_item(facts(facts_key=OTHER_FACTS, changes_requested=True)))
    assert (found["state"], found["reason"]) == ("waiting", "changes_requested")


@pytest.mark.parametrize("way", ["report", "pass"])
@pytest.mark.parametrize("restarted", [False, True], ids=["as it is", "after a person's setting"])
@pytest.mark.parametrize("between", [(unread,), (missed,), (unread, missed, unread)], ids=["unread", "missed", "both"])
def test_the_old_head_never_shows_a_refusal_whatever_came_in_between(
    checkpoints: Checkpoints, between: tuple[Any, ...], *, restarted: bool, way: str
) -> None:
    """The facts of the attempt come back after a report without fresh facts or with another wait. Red on the old state
    (#5203): that report replaced the shown `outdated`, so the link then showed `refused`, which nobody had said."""
    moved(checkpoints, handed(checkpoints))
    checkpoints.outbox.desk.execute("UPDATE hub.auto_merge_state SET restarted = %s WHERE tag = %s", restarted, TAG)
    assert hub_pass(checkpoints) == 0
    for report in between:
        report(checkpoints)
    finished(checkpoints, facts())
    if way == "report":
        [found] = full(checkpoints, merge_item(facts()))
        assert found["tell"] is None
    else:
        hubdecide.WAITING.clear()
        assert hub_pass(checkpoints) == 0
    assert state_of(checkpoints)[:3] == ("waiting", "outdated", False)
    assert (requests(checkpoints), counted(checkpoints)) == (1, 0)


def test_a_later_refusal_of_the_same_head_still_shows(checkpoints: Checkpoints) -> None:
    """The mark names the attempt the base merge ended, so it says nothing of the next one, which GitHub refuses."""
    moved(checkpoints, handed(checkpoints))
    assert hub_pass(checkpoints) == 0
    again = facts(facts_key=OTHER_FACTS)
    finished(checkpoints, again)
    hubdecide.WAITING.clear()
    assert hub_pass(checkpoints) == 1
    end(checkpoints, live(checkpoints), "refused", "github_refused")
    assert hub_pass(checkpoints) == 0
    unread(checkpoints)
    [found] = full(checkpoints, merge_item(again))
    assert (found["state"], found["reason"], counted(checkpoints)) == ("waiting", "refused", 1)


@pytest.mark.parametrize(
    ("row", "reason", "expected"),
    [
        ({}, "stale_head", ("outdated", None, True)),
        (None, "stale_head", REFUSED),
        ({"released": False}, "stale_head", REFUSED),
        ({"state": "unsent", "reason": "stale_head"}, "stale_head", REFUSED),
        ({"state": "refused", "reason": "stale_head"}, "stale_head", REFUSED),
        ({"request": uuid7()}, "stale_head", REFUSED),
        ({"head": "f" * 40}, "stale_head", REFUSED),
        ({}, "github_refused", REFUSED),
    ],
    ids=[
        "the hub's own base merge",
        "a push",
        "never released for the send",
        "not sent",
        "refused by GitHub",
        "another request",
        "another head",
        "another end",
    ],
)
def test_both_reads_of_an_ended_request_agree(
    checkpoints: Checkpoints, row: dict[str, Any] | None, reason: str, expected: tuple[Any, ...]
) -> None:
    """The one read of a report (`_EXECUTED_MANY`) and the read of a single attempt (`_EXECUTED`)."""
    ident = handed(checkpoints)
    if row is not None:
        base_merge(checkpoints, ident, **row)
    end(checkpoints, ident, "refused", reason)
    desk = checkpoints.outbox.desk
    key = (str(desk.wg), 1, TAG)
    found = []
    with desk.hub.pool.connection() as connection, connection.transaction():
        state, link = store._locked(connection, key), store.links(connection, [key])[key]
        assert state is not None
        for known in (store._executed_many(connection, (key,))[key], None):
            outcome = store._executed(connection, link, state, gone=False, known=known)
            assert outcome is not None
            found.append((outcome.outcome, outcome.code, outcome.base_taken))
    assert found == [expected, expected]


def nodes(plan: dict[str, Any]) -> Iterator[dict[str, Any]]:
    yield plan
    for each in plan.get("Plans", ()):
        yield from nodes(each)


@pytest.mark.parametrize("reason", ["stale_head", "github_refused"])
def test_the_base_merges_are_read_by_their_key_and_only_after_a_moved_head(
    checkpoints: Checkpoints, reason: str
) -> None:
    """ADR-1191: among many base merges the probe reads those of the head by `base_take_once`, and a request with any
    other end reads none."""
    ident = handed(checkpoints)
    checkpoints.outbox.desk.execute(
        "INSERT INTO hub.base_take (id, org_id, pull_id, request_id, repo, number, base, head_sha, base_tip,"
        " merge_base, common, round, state, taken_at, held_until, sent_at) SELECT gen_random_uuid(), m.org_id, p.id,"
        " gen_random_uuid(), m.repo, m.number, m.base, lpad(to_hex(g), 40, '0'), repeat('d', 40), repeat('e', 40),"
        " ARRAY['a.py'], 1, 'sent', now(), now() + interval '30 minutes', now() FROM generate_series(1, 2000) g"
        " CROSS JOIN hub.merge_request m JOIN hub.core_repo r ON r.org_id = m.org_id AND r.full_name = m.repo"
        " JOIN hub.core_pull p ON p.repo_id = r.id AND p.number = m.number WHERE m.id = %s",
        ident,
    )
    base_merge(checkpoints, ident)
    end(checkpoints, ident, "refused", reason)
    desk = checkpoints.outbox.desk
    asked = {"wgs": [str(desk.wg)], "epochs": [1], "tags": [TAG]}
    with desk.hub.pool.connection() as connection, connection.transaction():
        row = connection.execute("EXPLAIN (ANALYZE, FORMAT JSON) " + store._EXECUTED_MANY, asked).fetchone()
    assert row is not None
    reads = [node for node in nodes(row[0][0]["Plan"]) if node.get("Relation Name") == "base_take"]
    if reason == "stale_head":
        assert [(node["Index Name"], node["Actual Rows"]) for node in reads] == [("base_take_once", 1)]
    else:
        assert [node["Actual Loops"] for node in reads] == [0]
