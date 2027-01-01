"""U-HUB-merging: `GET /v1/workgroups/{wg}/pulls/{owner}/{name}/{number}/merge-conditions`
(`agent_hub.merging.conditions`) answers every condition of the hub's merge as a tree, from the hub's own rows and in
the form of its contract.

- Only a reader of a workgroup whose task is linked to the pull request gets it, everyone else `404 not_found`.
- The entries carry the outcomes the stored decision keeps, the checks and the review records of the head, the reason a
  required check has not started and how long a running one usually takes.
- A new head makes everything that rests on the decision unknown until the hub judged it.
- Without fresh facts the entries show the newest facts of the head with their time, and nothing of them is met.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import jsonschema
import pytest
from psycopg.types.json import Jsonb

from agent_hub.automerge import hubfacts, mergerules, review_columns
from agent_hub.automerge.conditions import Conditions
from agent_hub.automerge.rules import checks as check_rules
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.evaluation import decide
from agent_hub.mergepolicy import constraints, engine, tree
from agent_hub.merging import conditions, policy
from agent_hub.pulls import leftovers
from tests.platform.hub.automerge.support import creation, pull_release, task_release
from tests.platform.hub.contexts.support import Checkpoints, error
from tests.platform.hub.merging.support import HEAD, open_order, pull, repo_id, set_pull, switch_on
from tests.platform.hub.sessions.test_question_rule import _registry

NUMBER = 42
NEW_HEAD = "d" * 40
RESPONSE = "https://agent.dfx.swiss/contracts/api/workgroup-merge-conditions.response.json"
WORDS = {"checks": "success", "merge_method": "squash", "review1": "clean", "review2": "clean", "guard": "success",
         "migrations": "untouched", "not_eligible": "tests"}  # fmt: skip


@pytest.fixture(autouse=True)
def handed_over(checkpoints: Checkpoints) -> Iterator[None]:
    """The hub hands merges to its executor, as in production; set after the hub's start, which reads its own."""
    policy.set_hand_over(True)
    yield
    policy.set_hand_over(False)
    policy.configure()


def path(checkpoints: Checkpoints, number: int = NUMBER, wg: str | None = None, name: str = "DFXswiss/agent") -> str:
    return f"/v1/workgroups/{wg or checkpoints.scene.wg}/pulls/{name}/{number}/merge-conditions"


def rules(**outcomes: tuple[str, str | None]) -> dict[str, Any]:
    codes = (*tree.FEATURE_RULES, "not_eligible")
    found = [[code, *outcomes.get(code, ("pass", WORDS.get(code)))] for code in codes]
    judged = {"head": HEAD, "base": "develop", "stage": tree.FEATURE, "authorization": "unattended"}
    return {**judged, "rules": found}


def decided(checkpoints: Checkpoints, stored: dict[str, Any], *, blockers: tuple[str, ...] = ()) -> None:
    """The stored decision of the pull request at `HEAD`."""
    desk, now = checkpoints.outbox.desk, checkpoints.outbox.hub.clock()
    desk.execute(
        "INSERT INTO hub.core_pull_decision (repo_id, number, org_id, head_sha, assessed_sha, verdict, blockers,"
        " rule_version, assessed_at, facts_built_at, rules, source_changed_at) SELECT p.repo_id, p.number, p.org_id,"
        " %s, %s, 'wait', %s, %s, %s, %s, %s, p.changed_at FROM hub.core_pull p WHERE p.repo_id = %s AND p.number = %s"
        " ON CONFLICT (repo_id, number) DO UPDATE SET rules = EXCLUDED.rules, blockers = EXCLUDED.blockers,"
        " source_changed_at = EXCLUDED.source_changed_at",
        HEAD,
        HEAD,
        list(blockers),
        engine.VERSION,
        now,
        now,
        Jsonb(stored),
        repo_id(checkpoints),
        NUMBER,
    )


def facts(checkpoints: Checkpoints, **details: Any) -> None:
    """The kept facts of `HEAD` with the details of its checks."""
    desk, now = checkpoints.outbox.desk, checkpoints.outbox.hub.clock()
    kept = {"approvals": 0, "check_details": {"not_started": [], "helpers": [], "time_limit": [], **details}}
    desk.execute(
        "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read, built_at,"
        " source_read_at) VALUES (%s, %s, %s, %s, 'develop', %s, true, %s, now() + interval '1 day')",
        repo_id(checkpoints),
        NUMBER,
        desk.org,
        HEAD,
        Jsonb({"heavy_rows_v2": "success", **kept}),
        now,
    )


def check(
    checkpoints: Checkpoints,
    name: str,
    ident: int,
    *,
    head: str = HEAD,
    conclusion: str | None = "success",
    started: datetime | None = None,
    seconds: int = 60,
) -> None:
    """One check run of the workflow `CI`; without a conclusion it still runs."""
    desk, now = checkpoints.outbox.desk, checkpoints.outbox.hub.clock()
    began = started or now - timedelta(hours=1)
    desk.execute(
        "INSERT INTO hub.core_check (id, org_id, repo_id, head_sha, kind, workflow, name, status, conclusion,"
        " github_id, read_at, started_at, completed_at) VALUES (%s, %s, %s, %s, 'check_run', 'CI', %s, %s, %s, %s, %s,"
        " %s, %s)",
        uuid7(),
        desk.org,
        repo_id(checkpoints),
        head,
        name,
        "in_progress" if conclusion is None else "completed",
        conclusion,
        ident,
        now,
        began,
        None if conclusion is None else began + timedelta(seconds=seconds),
    )


def review(checkpoints: Checkpoints, run: int, harms: tuple[str, ...] = ()) -> None:
    """The record of a review run at `HEAD` with a merge blocker per harm, its review row and the review columns of the
    pull request, as `agent_hub.records.store` writes the three."""
    desk, now, ident = checkpoints.outbox.desk, checkpoints.outbox.hub.clock(), uuid7()
    desk.execute(
        "INSERT INTO hub.pull_record (id, org_id, wg_id, repo_id, number, kind, head_sha, session_id, task_id, at, run,"
        " passes, models, blockers, todos, hints) VALUES (%s, %s, %s, %s, %s, 'review', %s, %s, %s, %s, %s, 1,"
        " ARRAY['model-a'], %s, 0, 0)",
        ident,
        desk.org,
        desk.wg,
        repo_id(checkpoints),
        NUMBER,
        HEAD,
        uuid7(),
        uuid7(),
        now,
        run,
        len(harms),
    )
    for position, harm in enumerate(harms, start=1):
        desk.execute(
            "INSERT INTO hub.pull_finding (record_id, position, org_id, class, harm)"
            " VALUES (%s, %s, %s, 'merge_blocker', %s)",
            ident,
            position,
            desk.org,
            harm,
        )
    result = "defects" if harms else "no_defect"
    desk.execute(
        "INSERT INTO hub.core_review (id, org_id, repo_id, number, record_id, run, head_sha, result, defects, author,"
        " at, read_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'dev-one', %s, %s)",
        uuid7(),
        desk.org,
        repo_id(checkpoints),
        NUMBER,
        ident,
        run,
        HEAD,
        result,
        len(harms),
        now,
        now,
    )
    desk.execute(
        f"UPDATE hub.core_pull SET review{run}_count = 1, review{run}_result = %s, review{run}_head_sha = %s,"
        f" review{run}_on_head = true WHERE repo_id = %s AND number = %s",
        result,
        HEAD,
        repo_id(checkpoints),
        NUMBER,
    )


def started(checkpoints: Checkpoints, outcome: str) -> None:
    """The hub's start of the light checks of `HEAD` with its outcome."""
    desk, now, key = checkpoints.outbox.desk, checkpoints.outbox.hub.clock(), "1" * 64
    desk.execute(
        "INSERT INTO hub.core_pull_intent (id, org_id, repo_id, number, head_sha, kind, key, mode, detail, recorded_at)"
        " VALUES (%s, %s, %s, %s, %s, 'ci_dispatch', %s, 'live', '{}'::jsonb, %s)",
        uuid7(),
        desk.org,
        repo_id(checkpoints),
        NUMBER,
        HEAD,
        key,
        now,
    )
    for one in ("claimed", outcome):
        desk.execute(
            "INSERT INTO hub.core_pull_intent_run (id, org_id, key, outcome, ran_at) VALUES (%s, %s, %s, %s, %s)",
            uuid7(),
            desk.org,
            key,
            one,
            now,
        )


def leads(checkpoints: Checkpoints, task: str, *, older: int = 0, **changes: Any) -> None:
    """The coordinator leads the pull request at `HEAD` for `task`: with its job `review_1` and the wait for it unless
    `changes` say otherwise, as the task's own pull request, or with `older` as the last of so many kept ones."""
    desk = checkpoints.outbox.desk
    found = checkpoints.scene.writer.browser.put(f"/v1/tasks/{task}/modes/coordinator", json={})
    assert found.status_code == 200, found.text
    own = {"repo": "dfxswiss/agent", "number": NUMBER, "head": HEAD, "order": {"kind": "review_1"}}
    state: dict[str, Any] = {**own, "wait_reason": "review_running", **changes}
    if older:
        others = {f"dfxswiss/agent#{n}": {**state, "number": n} for n in range(NUMBER - older + 1, NUMBER + 1)}
        state = {**own, "number": NUMBER + 1, "wait_reason": None, "others": others}
    desk.execute("UPDATE hub.task_mode SET driver_state = %s WHERE task_id = %s", Jsonb(state), task)


def read(checkpoints: Checkpoints) -> dict[str, Any]:
    """The answer to a reader of the workgroup, in the form of its contract."""
    status, body = error(checkpoints.scene.reader.browser.get(path(checkpoints)))
    assert status == 200, body
    registry = _registry()
    jsonschema.Draft202012Validator({"$ref": RESPONSE}, registry=registry).validate(body)
    return dict(body)


def entries(nodes: list[dict[str, Any]]) -> Iterator[dict[str, Any]]:
    for node in nodes:
        yield node
        yield from entries(node["children"])


def entry(found: dict[str, Any], kind: str, name: str | None = None) -> dict[str, Any]:
    return next(node for node in entries(found["points"]) if node["kind"] == kind and node["name"] == name)


def test_only_a_reader_of_a_linked_workgroup_reads_the_tree(checkpoints: Checkpoints) -> None:
    client = checkpoints.scene.reader.browser
    missing = (404, {"error": "not_found"})
    assert error(client.get(path(checkpoints))) == missing, "a pull request the hub does not keep"
    pull(checkpoints, NUMBER)
    assert error(client.get(path(checkpoints)))[0] == 200
    assert error(client.get(path(checkpoints, NUMBER + 1))) == missing
    assert error(client.get(path(checkpoints, name="DFXswiss/other"))) == missing
    assert error(client.get(path(checkpoints, wg=str(uuid7()))))[0] in (403, 404)
    checkpoints.outbox.desk.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " created_at, updated_at, class, counted, merge_ready, release, read_at, written_by) SELECT %s, org_id,"
        " repo_id, %s, title, author, draft, state, base, head, head_sha, created_at, updated_at, class, counted,"
        " merge_ready, release, read_at, written_by FROM hub.core_pull WHERE number = %s",
        uuid7(),
        NUMBER + 2,
        NUMBER,
    )
    assert error(client.get(path(checkpoints, NUMBER + 2))) == missing, "no task of the workgroup is linked to it"


def test_a_pull_request_the_hub_has_not_judged_yet_is_unknown_and_never_met(checkpoints: Checkpoints) -> None:
    pull(checkpoints, NUMBER)
    found = read(checkpoints)
    assert (found["repo"], found["number"], found["head_sha"]) == ("dfxswiss/agent", NUMBER, HEAD)
    assert (found["stage"], found["judged"], found["assessed_at"]) == ("feature", False, None)
    assert {entry(found, kind)["found"]["code"] for kind in ("text", "change_class", "all_checks")} == {"never_read"}
    assert {entry(found, kind)["state"] for kind in ("text", "change_class", "all_checks")} == {"unknown"}
    # the background stores the entry of a review with the first decision; the request makes none of its own
    given = entry(found, "review1_given")
    assert (given["state"], given["found"]["code"], given["read_at"]) == ("unknown", "never_read", None)
    # what the hub's own rows say needs no facts
    assert entry(found, "no_draft")["state"] in ("met", "open")
    assert (found["facts_built_at"], found["facts_outdated"], found["done"]) == (None, False, 0)
    assert len(found["points"]) == 10


STATEMENTS = (conditions.PULL, conditions.CHECKS, conditions.REVIEWS, conditions.WORKGROUP, conditions.REQUESTS)


def aged(
    checkpoints: Checkpoints,
    *,
    head: str = HEAD,
    base: str = "develop",
    minutes: int = 20,
    words: tuple[str, str] | None = None,
) -> str:
    """The decision without fresh facts of the pull request (`unknown`, blocker `facts`) with the outcomes on facts of
    `head` and `base` from `minutes` ago, and with the reviews `words` of its records read as long ago; the time of
    these facts as the answer has it."""
    built = checkpoints.outbox.hub.clock() - timedelta(minutes=minutes)
    decided(checkpoints, {**rules(), "rules": [["facts", "unknown", "not_read_yet"]]}, blockers=("facts",))
    shown = {**rules(), "head": head, "rules": [*rules()["rules"], ["not_admin", "pass", None]], "approvals": 1}
    view = tree.refreshed(tree.view(shown, base))
    if words is not None:
        view = tree.reviewed(view, words, format_time(built))
    checkpoints.outbox.desk.execute(
        "UPDATE hub.core_pull_decision SET verdict = 'unknown', assessed_sha = NULL, shown_rules = %s,"
        " shown_facts_built_at = %s WHERE number = %s",
        Jsonb(view),
        built,
        NUMBER,
    )
    checkpoints.outbox.desk.execute(
        "UPDATE hub.core_pull_facts SET built_at = %s, base_ref = %s WHERE number = %s", built, base, NUMBER
    )
    return format_time(built)


def constrained(checkpoints: Checkpoints) -> None:
    """The workgroup publishes its merge constraints: green checks and one approval."""
    criteria = {"passed_verdicts": 0, "verdict_profile": "review", "checks_green": True, "github_approvals": 1}
    kept: dict[str, Any] = {"scope_seq": 0, "event_id": None, "separate_duties": False, "protected_branches": []}
    route = f"/v1/workgroups/{checkpoints.scene.wg}/merge-constraints"
    found = checkpoints.scene.writer.browser.put(route, json={**kept, "merge_criteria": criteria})
    assert found.status_code == 200, found.text


def test_a_draft_with_aged_facts_shows_its_real_state_and_no_merge(checkpoints: Checkpoints) -> None:
    """Red before: every entry that rests on the facts was unknown while the hub kept the facts of this head."""
    constrained(checkpoints)
    pull(checkpoints, NUMBER)
    facts(checkpoints)
    built = aged(checkpoints, words=("defects", "missing"))
    set_pull(checkpoints, NUMBER, draft=True, mergeable="clean", mergeable_current=True)
    review(checkpoints, 1, ("money",))
    found = read(checkpoints)
    assert (found["facts_built_at"], found["facts_outdated"]) == (built, True)
    text = entry(found, "text")
    assert (text["state"], text["found"]["code"], text["refreshing"], text["read_at"]) == (
        "running", "text_ok", True, built,
    )  # fmt: skip
    assert (entry(found, "no_draft")["state"], entry(found, "no_conflict")["state"]) == ("open", "met")
    given = entry(found, "review1_given")
    assert (given["found"]["code"], given["read_at"]) == ("review_blocked", built)
    assert entry(found, "fresh_facts")["state"] == "running"
    asked = [entry(found, tree.PLACES[code]) for code in (constraints.NOT_GREEN, constraints.APPROVALS)]
    assert [(node["state"], node["found"]["code"], node["refreshing"]) for node in asked] == [
        ("running", "checks_green", True),
        ("running", "approvals_read", True),
    ]
    unread = [node["kind"] for node in entries(found["points"]) if node["found"]["code"] in ("unread", "never_read")]
    assert unread == []
    assert found["done"] == sum(point["state"] in ("met", "not_needed") for point in found["points"])
    kept = checkpoints.outbox.desk.rows(
        "SELECT verdict, blockers FROM hub.core_pull_decision WHERE number = %s", NUMBER
    )
    assert [tuple(row) for row in kept] == [("unknown", ["facts"])], "what the page shows decides nothing"


@pytest.mark.parametrize(("minutes", "reader"), [(20, "ok"), (1, "throttled")], ids=["aged", "a throttled reader"])
def test_what_rests_on_facts_nothing_is_decided_on_is_shown_with_their_time_and_not_met(
    checkpoints: Checkpoints, minutes: int, reader: str
) -> None:
    """Facts a minute old decide nothing either while the reader is throttled. Red before for the approvals a link
    asks for (Review 1 of #4580): they were met and read now."""
    constrained(checkpoints)
    task = pull(checkpoints, NUMBER)
    facts(checkpoints)
    built = aged(checkpoints, minutes=minutes)
    desk, repo = checkpoints.outbox.desk, repo_id(checkpoints)
    one = Jsonb({"approvals": 1})
    desk.execute("UPDATE hub.core_pull_facts SET facts = facts || %s WHERE repo_id = %s", one, repo)
    if reader == "throttled":
        desk.execute(
            "UPDATE hub.core_repo SET reader = 'throttled', reconcile_seconds = NULL, reader_reset_at = now()"
            " WHERE id = %s",
            repo,
        )
    linked = (desk.wg, "t" * 43)
    desk.execute(
        "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at) VALUES (%s, 1, %s, %s, %s, %s)",
        *linked,
        task,
        uuid7(),
        checkpoints.outbox.hub.clock(),
    )
    desk.execute(
        "INSERT INTO hub.pr_link_auto_merge (wg_id, epoch, tag, setting, conditions, set_by, set_at, repo_id, number)"
        " VALUES (%s, 1, %s, 'on', %s, %s, %s, %s, %s)",
        *linked,
        Jsonb({"github_approvals": 1}),
        checkpoints.scene.writer.id,
        checkpoints.outbox.hub.clock(),
        repo,
        NUMBER,
    )
    found = read(checkpoints)
    assert (found["facts_built_at"], found["facts_outdated"]) == (built, True)
    kinds = ("text", "green_checks", "github_approvals", "extra_approvals")
    shown = {kind: entry(found, kind) for kind in kinds}
    assert {kind: (node["state"], node["found"]["code"], node["refreshing"]) for kind, node in shown.items()} == {
        "text": ("running", "text_ok", True),
        "green_checks": ("running", "checks_green", True),
        "github_approvals": ("running", "approvals_read", True),
        "extra_approvals": ("running", "approvals_read", True),
    }
    assert {node["read_at"] for node in shown.values()} == {built}
    assert entry(found, "extra")["state"] == "running"
    assert entry(found, "fresh_facts")["state"] == "running"


@pytest.mark.parametrize(
    ("setting", "kind", "before"), [("off", "not_set_off", "met"), ("on", "extra_approvals", "not_needed")]
)
def test_a_link_known_by_its_watch_row_alone_counts_in_the_tree(
    checkpoints: Checkpoints, setting: str, kind: str, before: str
) -> None:
    """Review 2 of #5264: no involvement row ties the link, only its watch row and the work of its task; its `off` and
    its conditions stand in the tree as those of every other link (`merging.requests.settings_of`)."""
    task = pull(checkpoints, NUMBER)
    desk, link = checkpoints.outbox.desk, (checkpoints.outbox.desk.wg, "w" * 43)
    desk.execute(
        "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at)"
        " VALUES (%s, 1, %s, %s, %s, now())",
        *link,
        task,
        uuid7(),
    )
    desk.execute(
        "INSERT INTO hub.pr_link_auto_merge (wg_id, epoch, tag, setting, conditions, set_by, set_at)"
        " VALUES (%s, 1, %s, %s, %s, %s, now())",
        *link,
        setting,
        Jsonb({"github_approvals": 1} if setting == "on" else {}),
        checkpoints.scene.writer.id,
    )
    assert entry(read(checkpoints), kind)["state"] == before
    desk.execute(
        "INSERT INTO hub.pr_link_watch (wg_id, epoch, tag, state, checked_at, polled_at, repo_id, number)"
        " VALUES (%s, 1, %s, 'clean', now(), now(), %s, %s)",
        *link,
        repo_id(checkpoints),
        NUMBER,
    )
    assert entry(read(checkpoints), kind)["state"] not in ("met", "not_needed")


@pytest.mark.parametrize("changes", [{"head": NEW_HEAD}, {"base": "staging"}], ids=["another head", "another base"])
def test_facts_of_another_head_or_base_are_never_shown(checkpoints: Checkpoints, changes: dict[str, Any]) -> None:
    pull(checkpoints, NUMBER)
    facts(checkpoints)
    aged(checkpoints, **changes)
    found = read(checkpoints)
    assert (entry(found, "text")["found"]["code"], found["facts_built_at"]) == ("never_read", None)


def test_a_pull_request_moved_to_another_base_shows_nothing_of_the_base_before(checkpoints: Checkpoints) -> None:
    """Red before: the view was of another base and refused, but the rules and the stage of the same fresh decision
    counted on, so a pull request moved from develop to main without a new commit showed the path of a change with its
    rules met, the red check of the old merge commit and the old merge request as its own."""
    pull(checkpoints, NUMBER)
    set_pull(checkpoints, NUMBER, mergeable="clean", mergeable_current=True)
    facts(checkpoints, not_started=[["report", False]])
    check(checkpoints, "merged", 102, head=NEW_HEAD, conclusion="failure")
    decided(checkpoints, rules())
    desk, now = checkpoints.outbox.desk, checkpoints.outbox.hub.clock()
    desk.execute("UPDATE hub.core_pull_facts SET merge_sha = %s WHERE repo_id = %s", NEW_HEAD, repo_id(checkpoints))
    view = tree.reviewed(tree.view(rules(), "develop"), ("clean", "clean"), format_time(now))
    desk.execute(
        "UPDATE hub.core_pull_decision SET shown_rules = %s, shown_facts_built_at = facts_built_at WHERE number = %s",
        Jsonb(view),
        NUMBER,
    )
    desk.execute(
        "INSERT INTO hub.merge_request (id, org_id, wg_id, repo, number, base, head_sha, actor_kind, origin,"
        " policy_version, idempotency_key, state, created_at, updated_at, ended_at, reason) VALUES (%s, %s, %s,"
        " 'dfxswiss/agent', %s, 'develop', %s, 'hub', 'auto_merge', 'v1', 'old-base', 'refused', now(), now(), now(),"
        " 'github_refused')",
        uuid7(),
        desk.org,
        desk.wg,
        NUMBER,
        HEAD,
    )
    before = read(checkpoints)
    assert (before["stage"], before["judged"], before["facts_built_at"]) == ("feature", True, format_time(now))
    assert (entry(before, "text")["state"], entry(before, "last_attempt")["state"]) == ("met", "open")
    assert entry(before, "check", "merged")["state"] == "open"
    set_pull(checkpoints, NUMBER, base="main")
    moved = read(checkpoints)
    assert (moved["head_sha"], moved["base"]) == (HEAD, "main")
    assert (moved["stage"], moved["judged"], moved["facts_built_at"]) == ("release_main", False, None)
    for kind in ("release_head", "path", "method", "release_reviews", "all_checks", "release_gate", "migrations"):
        one = entry(moved, kind)
        assert (one["state"], one["found"]["code"], one["read_at"]) == ("unknown", "never_read", None), kind
    assert {node["name"] for node in entries(moved["points"])} & {"merged", "report"} == set()
    assert (entry(moved, "last_attempt")["state"], entry(moved, "approval")["state"]) == ("met", "open")
    assert entry(moved, "no_draft")["state"] == "met", "the hub's own row"
    set_pull(checkpoints, NUMBER, base="develop")
    assert read(checkpoints)["judged"] is True


def test_fresh_facts_of_the_old_base_judge_no_constraint_of_the_workgroup(checkpoints: Checkpoints) -> None:
    """Review 2 of #4664: a pull request retargeted at an unchanged commit, decided anew on the fresh facts of the old
    base. Red before: the approvals and the checks of these facts met the workgroup's constraints for the new base."""
    constrained(checkpoints)
    pull(checkpoints, NUMBER)
    facts(checkpoints)
    desk, repo = checkpoints.outbox.desk, repo_id(checkpoints)
    given = Jsonb({"approvals": 1})
    desk.execute("UPDATE hub.core_pull_facts SET facts = facts || %s WHERE repo_id = %s", given, repo)
    decided(checkpoints, rules())
    store = "UPDATE hub.core_pull_decision SET shown_rules = %s, shown_facts_built_at = %s WHERE number = %s"
    view = tree.view({**rules(), "approvals": 1}, "develop")
    desk.execute(store, Jsonb(view), checkpoints.outbox.hub.clock(), NUMBER)
    assert entry(read(checkpoints), "github_approvals")["state"] == "met"
    set_pull(checkpoints, NUMBER, base="staging")
    decided(checkpoints, {**rules(), "base": "staging"})
    # what the job stores then (`evaluation.decide.view_of`): nothing of the facts of another base
    desk.execute(store, Jsonb(tree.view(tree.of_branches((), HEAD), "staging")), None, NUMBER)
    found = read(checkpoints)
    assert found["facts_built_at"] is None
    for kind in ("all_checks", "green_checks", "github_approvals"):
        assert entry(found, kind)["state"] not in ("met", "not_needed"), kind


def test_the_same_rows_give_the_same_reviews_whatever_the_time_of_the_request(checkpoints: Checkpoints) -> None:
    """KONZEPT E-101. Red before: the entries of the reviews carried the time of the request."""
    pull(checkpoints, NUMBER)
    facts(checkpoints)
    built = aged(checkpoints, words=("clean", "missing"))
    kinds = ("review1", "review2")
    first = [entry(read(checkpoints), kind) for kind in kinds]
    checkpoints.outbox.hub.clock.advance(timedelta(hours=2).total_seconds())
    assert [entry(read(checkpoints), kind) for kind in kinds] == first
    assert [point["children"][0]["read_at"] for point in first] == [built] * 2


def test_the_request_shows_the_stored_flag_and_compares_no_time(checkpoints: Checkpoints) -> None:
    """KONZEPT E-101: the same rows give the same words however long ago the hub wrote them, until the job writes
    others, and what the job kept for the end of the pull request is not read."""
    pull(checkpoints, NUMBER)
    facts(checkpoints)
    built = aged(checkpoints)
    desk = checkpoints.outbox.desk
    first = read(checkpoints)
    checkpoints.outbox.hub.clock.advance(timedelta(hours=1).total_seconds())
    later = read(checkpoints)
    for found in (first, later):
        text = entry(found, "text")
        assert (text["state"], text["refreshing"], text["read_at"]) == ("running", True, built)
        assert (found["facts_built_at"], found["facts_outdated"]) == (built, True)
    kept = "UPDATE hub.core_pull_decision SET shown_rules = shown_rules -> %s WHERE number = %s"
    desk.execute(kept, tree.BEFORE, NUMBER)
    fresh = read(checkpoints)
    assert (entry(fresh, "text")["state"], fresh["facts_outdated"], fresh["facts_built_at"]) == ("met", False, built)


def test_the_ageing_step_alone_turns_the_answer_and_the_time_of_a_request_never_does(checkpoints: Checkpoints) -> None:
    """KONZEPT E-101: the same rows give the same answer at any time; what turns it is the row the background stores,
    without a decision of this pull request."""
    pull(checkpoints, NUMBER)
    facts(checkpoints)
    decided(checkpoints, rules())
    desk, hub = checkpoints.outbox.desk, checkpoints.outbox.hub
    built = hub.clock()
    fresh = "UPDATE hub.core_pull_decision SET shown_rules = %s, shown_facts_built_at = %s WHERE number = %s"
    desk.execute(fresh, Jsonb(tree.view(rules(), "develop")), built, NUMBER)

    def answer() -> tuple[Any, ...]:
        found = read(checkpoints)
        text = entry(found, "text")
        return text["state"], text["refreshing"], text["read_at"], found["facts_outdated"], found["facts_built_at"]

    at = format_time(built)
    assert answer() == ("met", False, at, False, at)
    assert decide.age(hub.pool, hub.clock()) == (0, [])
    hub.clock.advance(hubfacts.MAX_AGE_S + 1)
    assert answer() == ("met", False, at, False, at), "the request compares no time"
    assert decide.age(hub.pool, hub.clock()) == (1, [])
    assert answer() == ("running", True, at, True, at)
    hub.clock.advance(3600)
    assert answer() == ("running", True, at, True, at)


@pytest.mark.parametrize("key", [tree.BEFORE, tree.BEFORE_FORMER])
def test_an_ended_pull_request_shows_its_last_state_and_says_that_it_has_ended(
    checkpoints: Checkpoints, key: str
) -> None:
    """The stored `state` says that nothing is read again; also a view stored under the key's former name is read."""
    pull(checkpoints, NUMBER)
    facts(checkpoints)
    built = aged(checkpoints)
    checkpoints.outbox.desk.execute(
        "UPDATE hub.core_pull_decision SET shown_rules = (shown_rules - %s) || jsonb_build_object(%s::text,"
        " shown_rules -> %s) WHERE number = %s",
        tree.BEFORE,
        key,
        tree.BEFORE,
        NUMBER,
    )
    opened = read(checkpoints)
    assert (opened["state"], entry(opened, "text")["state"], opened["facts_outdated"]) == ("open", "running", True)
    set_pull(checkpoints, NUMBER, state="closed")
    found = read(checkpoints)
    assert (found["state"], entry(found, "text")["state"], found["facts_outdated"]) == ("closed", "met", False)
    assert found["facts_built_at"] == built


def test_a_pull_request_opened_again_never_shows_old_outcomes_as_current(checkpoints: Checkpoints) -> None:
    """Red before: the end of the pull request stored the view as current, and one opened again at the same head showed
    it so until its next decision."""
    pull(checkpoints, NUMBER)
    facts(checkpoints)
    decided(checkpoints, rules())
    desk, clock = checkpoints.outbox.desk, checkpoints.outbox.hub.clock
    built = clock() - timedelta(minutes=1)
    fresh = "UPDATE hub.core_pull_decision SET shown_rules = %s, shown_facts_built_at = %s WHERE number = %s"
    desk.execute(fresh, Jsonb(tree.view(rules(), "develop")), built, NUMBER)

    def text() -> tuple[Any, ...]:
        found = read(checkpoints)
        node = entry(found, "text")
        return node["state"], node["refreshing"], node["read_at"], found["facts_outdated"], found["judged"]

    set_pull(checkpoints, NUMBER, state="merged")
    with checkpoints.outbox.hub.pool.connection() as connection, connection.transaction():
        assert decide.end(connection, clock()) == 1
    assert text() == ("met", False, format_time(built), False, True), "nobody reads its facts again"
    set_pull(checkpoints, NUMBER, state="open")
    assert text() == ("running", True, format_time(built), True, False)
    # a decision that ended before the hub stored such a view: its rules count for no open pull request
    desk.execute(fresh, Jsonb(rules()), built, NUMBER)
    assert text() == ("unknown", False, None, False, False)


def test_the_tree_is_read_in_five_statements_by_key(checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch) -> None:
    """The page asks for nothing but the hub's own rows of this pull request (ADR-1191)."""
    pull(checkpoints, NUMBER)
    facts(checkpoints)
    aged(checkpoints)
    asked: list[object] = []
    with checkpoints.outbox.hub.pool.connection() as connection:
        execute = connection.execute

        def counted(statement: Any, *values: Any, **named: Any) -> Any:
            asked.append(statement)
            return execute(statement, *values, **named)

        monkeypatch.setattr(connection, "execute", counted)
        now = checkpoints.outbox.hub.clock()
        conditions.source(connection, UUID(str(checkpoints.scene.wg)), "dfxswiss/agent", NUMBER, now)
    assert tuple(asked) == STATEMENTS


def test_the_tree_shows_the_stored_outcomes_the_records_and_the_checks_of_the_head(checkpoints: Checkpoints) -> None:
    pull(checkpoints, NUMBER)
    set_pull(checkpoints, NUMBER, mergeable="clean")
    switch_on(checkpoints)
    now = checkpoints.outbox.hub.clock()
    facts(checkpoints, not_started=[["report", False]], helpers=["cancel older runs"], time_limit=[104])
    decided(
        checkpoints,
        rules(checks=("fail", "failure"), review2=("fail", "defects"), merge_blockers=("fail", None)),
        blockers=("review2", "checks", "merge_blockers"),
    )
    review(checkpoints, 1)
    review(checkpoints, 2, ("money", "build"))
    for index, seconds in enumerate((240, 300, 600)):
        check(checkpoints, "tests", 200 + index, head=f"{index:040x}", seconds=seconds)
    check(checkpoints, "lint", 101)
    check(checkpoints, "tests", 102, conclusion=None, started=now - timedelta(minutes=4))
    check(checkpoints, "cancel older runs", 103, conclusion="skipped")
    check(checkpoints, "types", 104, conclusion="cancelled")
    started(checkpoints, "done")

    found = read(checkpoints)
    assert (found["judged"], found["stage"]) == (True, "feature")
    states = {point["kind"]: point["state"] for point in found["points"]}
    assert states["review1"] == "met"
    assert (states["review2"], states["checks"]) == ("open", "open")
    blockers = entry(found, "review2_blockers")["children"]
    assert [node["found"]["code"] for node in blockers] == ["harm_money", "harm_build"]
    assert entry(found, "review2_given")["link"] == {"kind": "review", "run": 2}
    # the median of the three earlier runs, whatever commit they ran at
    running = entry(found, "check", "tests")
    assert running["found"] == {"code": "check_running_usual", "values": {"minutes": 4, "usual": 5}}
    assert running["link"] == {"kind": "run", "id": 102}
    assert entry(found, "check", "types")["found"]["code"] == "check_timed_out"
    assert entry(found, "check", "report")["found"]["code"] == "not_started_sent"
    assert "cancel older runs" not in {node["name"] for node in entries(found["points"])}
    assert entry(found, "switch")["state"] == "met"


def test_the_tree_names_the_release_the_decision_was_taken_with(checkpoints: Checkpoints) -> None:
    """KONZEPT E-101 and ADR-1153, amendment of 2026-12-30: the entry names the release stored with the decision, its
    level, its person and its time; what an admin releases or takes back after it shows with the next decision, never
    beside the outcomes of the old one."""
    task = pull(checkpoints, NUMBER)
    desk, admin, before = checkpoints.outbox.desk, str(checkpoints.scene.admin.id), str(uuid7())
    follows = rules(review2=("not_applicable", "missing"))
    facts(checkpoints)
    decided(checkpoints, follows)
    review(checkpoints, 1)

    def given() -> tuple[str, str | None]:
        found = entry(read(checkpoints), "review2_given")["found"]
        return found["code"], found["values"].get("by")

    creation(checkpoints, repo_id(checkpoints), task, number=NUMBER)
    assert given() == ("review_follows", None)  # by the organization's setting
    task_release(desk, task, admin)
    pull_release(desk, repo_id(checkpoints), NUMBER, admin)
    assert given() == ("review_follows", None)  # the decision was taken without a release
    at = format_time(checkpoints.outbox.hub.clock())
    decided(checkpoints, {**follows, "release": {"level": "task", "set_by": before, "set_at": at}})
    assert given() == ("review_released_task", before)  # neither the other person nor the other level of now
    pull_release(desk, repo_id(checkpoints), NUMBER, admin, released=False)
    task_release(desk, task, admin, released=False)
    assert given() == ("review_released_task", before)
    decided(checkpoints, rules(review2=("fail", "missing")), blockers=("review2",))
    assert given() == ("review_missing", None)


def test_the_tree_names_a_test_run_the_change_may_not_ignore(checkpoints: Checkpoints) -> None:
    pull(checkpoints, NUMBER)
    facts(checkpoints, ignores=[["hub/tasks", "ignore_task_closed"]])
    decided(checkpoints, rules(checks=("fail", "failure")), blockers=("checks",))
    found = entry(read(checkpoints), "check", "hub/tasks")
    assert (found["state"], found["found"]["code"], found["link"]) == ("open", "ignore_task_closed", {"kind": "files"})


def test_the_tree_names_what_the_hub_judged_itself_where_it_names_the_rows(checkpoints: Checkpoints) -> None:
    """ADR-3826, amendment of 2026-12-28: the failed judgement of the database change notice and an aggregate of the
    light checks that does not count stand in the kept facts beside the refused rows, so the request reads them as it
    read the rows before and computes nothing for them."""
    pull(checkpoints, NUMBER)
    held = [["Database change notice", "notice_missing"], ["agent/ci", "aggregate_foreign"]]
    facts(checkpoints, ignores=[*held, ["hub/tasks", "ignore_task_closed"]])
    decided(checkpoints, rules(checks=("fail", "failure")), blockers=("checks",))
    answered = read(checkpoints)
    found = {name: entry(answered, "check", name) for name in ("Database change notice", "agent/ci", "hub/tasks")}
    assert {name: (one["state"], one["found"]["code"]) for name, one in found.items()} == {
        "Database change notice": ("open", "notice_missing"),
        "agent/ci": ("open", "aggregate_foreign"),
        "hub/tasks": ("open", "ignore_task_closed"),
    }


def test_the_records_are_read_only_while_they_decide(checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch) -> None:
    """With the switch `records_decide` off the stored decision alone gives the state and no record is linked."""
    pull(checkpoints, NUMBER)
    facts(checkpoints)
    decided(checkpoints, rules())
    review(checkpoints, 1)
    assert entry(read(checkpoints), "review1_given")["link"] == {"kind": "review", "run": 1}
    monkeypatch.setattr(review_columns, "_BOUND", [False])
    given = entry(read(checkpoints), "review1_given")
    assert (given["state"], given["link"]) == ("met", None)


ABSENT = object()
"""A key the kept facts lack."""
KEPT_VALUES: list[tuple[str, tuple[object, ...]]] = [
    (hubfacts.EVIDENCE_CHECK, (ABSENT, None, "unidentified-creator-moved-files", hubfacts.EVIDENCE_VERSION)),
    (check_rules.ROWS, (ABSENT, None, "failure", "success")),
    ("approvals", (ABSENT, None, 0, 2)),
    (leftovers.KEY, (ABSENT, None, ["agent/coverage"])),
]
"""Each key the enforcement reads of the kept facts: absent, a JSON null, an old or other value and the current one."""
KEPT_CASES = [(key, value) for key, values in KEPT_VALUES for value in values]
KEPT_IDS = [f"{key} {'absent' if value is ABSENT else repr(value)}" for key, value in KEPT_CASES]


@pytest.mark.parametrize(("key", "value"), KEPT_CASES, ids=KEPT_IDS)
def test_the_view_reads_the_kept_facts_as_the_enforcement_reads_them(
    checkpoints: Checkpoints, key: str, value: object
) -> None:
    """Review 2 of #4245: the view reads each key of the kept facts exactly as the enforcement does
    (`constraints.FACTS_BEFORE`): absent where the facts lack it, a JSON null as null. Before, the view dropped a null,
    so facts with a mark of the judged evidence of null read as facts without one and the view showed the constraints
    as held where the enforcement refuses the facts."""
    pull(checkpoints, NUMBER)
    facts(checkpoints)
    desk = checkpoints.outbox.desk
    kept: dict[str, Any] = {check_rules.ROWS: "success", "approvals": 2}
    kept |= {hubfacts.EVIDENCE_CHECK: hubfacts.EVIDENCE_VERSION, leftovers.KEY: ["agent/coverage"]}
    kept["check_details"] = {"not_started": [], "helpers": [], "time_limit": []}
    if value is ABSENT:
        del kept[key]
    else:
        kept[key] = value
    desk.execute(
        "UPDATE hub.core_pull_facts SET facts = %s WHERE repo_id = %s AND number = %s",
        Jsonb(kept),
        repo_id(checkpoints),
        NUMBER,
    )
    now, repo = checkpoints.outbox.hub.clock(), "dfxswiss/agent"
    with checkpoints.outbox.hub.pool.connection() as connection:
        named = {"wg": UUID(str(checkpoints.scene.wg)), "repo": repo, "number": NUMBER}
        viewed = connection.execute(conditions.PULL, named).fetchone()
        named = {"org": UUID(str(desk.org)), "repo": repo, "number": NUMBER}
        enforced = connection.execute(constraints.FACTS_BEFORE, named).fetchone()
    assert viewed is not None
    assert enforced is not None
    for name in (*conditions.VIEWED, mergerules.NOTICE_OWED):
        assert (name in viewed[9], viewed[9].get(name)) == (name in enforced[2], enforced[2].get(name)), name
    # the states as the view judges them (`conditions.source`) and as the enforcement does, asked for both constraints
    shown = constraints.fact_states((viewed[4], *viewed[8:17], viewed[17], []), HEAD, True, 1, now, repo=repo)
    assert shown == constraints.fact_states(enforced, HEAD, True, 1, now, repo=repo)


def test_a_new_head_takes_every_outcome_of_the_decision_away(checkpoints: Checkpoints) -> None:
    pull(checkpoints, NUMBER)
    facts(checkpoints)
    decided(checkpoints, rules())
    review(checkpoints, 1)
    assert entry(read(checkpoints), "review1_given")["state"] == "met"
    set_pull(checkpoints, NUMBER, head_sha=NEW_HEAD)
    found = read(checkpoints)
    assert (found["head_sha"], found["judged"]) == (NEW_HEAD, False)
    given = entry(found, "review1_given")
    assert (given["state"], given["found"]["code"]) == ("unknown", "never_read"), "until the next pass stores its own"
    assert entry(found, "text")["found"]["code"] == "never_read"
    assert entry(found, "review1_given")["link"] is None, "the record is of the older commit"
    assert entry(found, "same_commit")["state"] == "running"


def test_the_tree_shows_what_the_coordinator_waits_for(checkpoints: Checkpoints) -> None:
    """The reason of the wait of the coordinator that leads the pull request, as the task's own one and as one of its
    others; nothing of an older head, and nothing once the mode is off."""
    task = pull(checkpoints, NUMBER)

    def shown() -> tuple[str, str]:
        found = entry(read(checkpoints), "driver")
        return found["state"], found["found"]["code"]

    assert shown() == ("not_needed", "driver_none")
    leads(checkpoints, task)
    assert shown() == ("running", "driver_waits_review_running")
    leads(checkpoints, task, older=3, wait_reason="person_asked", order={"kind": "ask"})
    assert shown() == ("open", "driver_waits_person_asked")
    leads(checkpoints, task, wait_reason=None)
    assert shown() == ("running", "driver_job_review_1")
    leads(checkpoints, task, wait_reason="merge_unknown", late="merge_unknown")
    assert shown() == ("open", "driver_late_merge_unknown")
    leads(checkpoints, task, head=NEW_HEAD)
    assert shown() == ("not_needed", "driver_none")
    leads(checkpoints, task)
    checkpoints.outbox.desk.execute("UPDATE hub.task_mode SET state = 'off' WHERE task_id = %s", task)
    assert shown() == ("not_needed", "driver_none")


def test_a_check_that_turns_red_after_the_decision_is_shown_red_at_once(checkpoints: Checkpoints) -> None:
    """The decision passed the checks; the reader then writes a red one. Until the hub decides again, neither the
    checks nor the hub's point is met (red on the old state: the red check read as ignored, the point as met)."""
    pull(checkpoints, NUMBER)
    check(checkpoints, "tests", 101)
    facts(checkpoints)
    decided(checkpoints, rules())
    assert entry(read(checkpoints), "checks")["state"] == "met"
    later = datetime.now(UTC) + timedelta(days=2)  # the rows of the pull request carry the real time
    checkpoints.outbox.desk.execute(
        "UPDATE hub.core_check SET conclusion = 'failure', read_at = %s WHERE repo_id = %s AND name = 'tests'",
        later,
        repo_id(checkpoints),
    )
    set_pull(checkpoints, NUMBER, changed_at=later)
    found = read(checkpoints)
    assert entry(found, "check", "tests")["found"]["code"] == "check_failed"
    assert entry(found, "checks")["state"] == "open"
    assert entry(found, "all_checks")["found"]["code"] == "facts_waiting"
    assert entry(found, "fresh_facts")["state"] == "running"


@pytest.mark.parametrize(
    ("conclusion", "later", "state", "code"),
    [("failure", True, "open", "check_failed"), ("failure", False, "not_needed", "check_ignored"),
     ("success", True, "met", "check_passed")],
)  # fmt: skip
def test_a_check_of_the_merge_commit_that_turns_red_after_the_decision_is_shown_red_at_once(
    checkpoints: Checkpoints, conclusion: str, later: bool, state: str, code: str
) -> None:
    """A later build of the facts writes the checks of GitHub's merge commit without a change of the pull request (red
    on the old state: the red check read as ignored and the checks as met)."""
    pull(checkpoints, NUMBER)
    check(checkpoints, "tests", 101)
    check(checkpoints, "merged", 102, head=NEW_HEAD, conclusion=conclusion)
    facts(checkpoints)
    decided(checkpoints, rules())
    desk = checkpoints.outbox.desk
    desk.execute("UPDATE hub.core_pull_facts SET merge_sha = %s WHERE repo_id = %s", NEW_HEAD, repo_id(checkpoints))
    # the view the background stores with the decision names the red check only when its facts read it
    red = tree.Check("check_run", "merged", "CI", "completed", conclusion, 102, checkpoints.outbox.hub.clock())
    desk.execute(
        "UPDATE hub.core_pull_decision SET shown_rules = %s, shown_facts_built_at = facts_built_at WHERE number = %s",
        Jsonb(tree.view(rules(), "develop", tree.excused(rules(), () if later else (red,)))),
        NUMBER,
    )
    if later:
        desk.execute(
            "UPDATE hub.core_check SET read_at = read_at + interval '5 minutes' WHERE repo_id = %s AND name = 'merged'",
            repo_id(checkpoints),
        )
    found = read(checkpoints)
    one = entry(found, "check", "merged")
    assert (one["state"], one["found"]["code"]) == (state, code)
    assert entry(found, "checks")["state"] == ("open" if state == "open" else "met")
    assert entry(found, "fresh_facts")["state"] == ("running" if state == "open" else "met")


@pytest.mark.parametrize(
    ("answer", "current", "state", "code"),
    [("clean", True, "met", "no_conflict"), ("clean", False, "running", "facts_waiting"),
     ("conflict", True, "open", "conflict"), ("conflict", False, "running", "facts_waiting")],
)  # fmt: skip
def test_an_answer_on_the_conflict_counts_only_for_the_base_as_it_is_now(
    checkpoints: Checkpoints, answer: str, current: bool, state: str, code: str
) -> None:
    """A push to the base keeps GitHub's last answer and marks it as no longer current (red on the old state: the old
    "clean" read as met and the old conflict as open)."""
    pull(checkpoints, NUMBER)
    facts(checkpoints)
    decided(checkpoints, rules())
    set_pull(checkpoints, NUMBER, mergeable=answer, mergeable_current=current)
    set_pull(checkpoints, NUMBER, changed_at=datetime.now(UTC) + timedelta(days=2))
    found = entry(read(checkpoints), "no_conflict")
    assert (found["state"], found["found"]["code"]) == (state, code)


def test_a_hub_that_cannot_merge_now_says_so(checkpoints: Checkpoints) -> None:
    pull(checkpoints, NUMBER)
    facts(checkpoints)
    decided(checkpoints, rules())
    assert entry(read(checkpoints), "assessor")["state"] == "met"
    policy.set_hand_over(True, writable=frozenset)  # no installation can write for the organization
    found = entry(read(checkpoints), "assessor")
    assert (found["state"], found["found"]["code"]) == ("open", "executor_unavailable")
    policy.set_hand_over(False)
    assert entry(read(checkpoints), "assessor")["state"] == "open"


def test_a_persons_merge_order_covers_a_change_in_no_class(checkpoints: Checkpoints) -> None:
    pull(checkpoints, NUMBER, task=_task_of_the_writer(checkpoints))
    facts(checkpoints)
    decided(checkpoints, rules(not_eligible=("fail", "no_class")))
    assert entry(read(checkpoints), "change_class")["state"] == "open"
    open_order(checkpoints)
    found = entry(read(checkpoints), "change_class")
    assert (found["state"], found["found"]["code"]) == ("met", "class_ordered")


def _task_of_the_writer(checkpoints: Checkpoints) -> str:
    """A task the writer owns, whose order `open_order` keeps."""
    task, _session = checkpoints.outbox.session()
    checkpoints.outbox.desk.execute(
        "UPDATE hub.task SET owner_id = %s WHERE id = %s", checkpoints.scene.writer.id, task
    )
    return str(task)


def test_the_extra_conditions_of_several_links_count_at_their_strictest() -> None:
    found = conditions.strictest(
        [
            {"github_approvals": 1, "checks": ["tests", "lint"], "quiet_minutes": 30},
            {"github_approvals": 2, "checks": ["lint", "types"], "quiet_minutes": 5},
            None,
        ]
    )
    assert (found.github_approvals, found.checks, found.quiet_minutes) == (2, ("tests", "lint", "types"), 30)
    assert conditions.strictest([]) == Conditions()


@pytest.mark.parametrize(
    ("names", "read_checks", "conclusion", "state"),
    [
        ((), True, "success", "none"),
        (("tests",), False, "success", "failure"),
        (("tests",), True, "success", "success"),
        (("tests",), True, "failure", "failure"),
        (("deploy",), True, "success", "success"),
    ],
)
def test_the_checks_a_link_names_are_read_from_the_kept_rows(
    names: tuple[str, ...], read_checks: bool, conclusion: str, state: str
) -> None:
    at = datetime(2026, 12, 24, tzinfo=UTC)
    kept = (
        tree.Check("check_run", "tests", "CI", "completed", conclusion, 1, at),
        tree.Check("status", "deploy", "", "completed", "success", 2, at),
    )
    assert conditions._named_state(names, read_checks, kept) == state
    # a heavy check never runs, so a name of one asks for nothing (ADR-4552)
    found = conditions._named_state((*names, "agent/coverage"), read_checks, kept, frozenset({"agent/coverage"}))
    assert found == (state if names else "success")


@pytest.mark.parametrize("conclusion", ["failure", "success"])
def test_a_check_run_of_a_heavy_check_a_link_names_still_counts(conclusion: str) -> None:
    """The view says what the decision says (`hubfacts.named_checks`): the check run counts, the status does not."""
    at, heavy = datetime(2026, 12, 24, tzinfo=UTC), frozenset({"agent/coverage"})
    kept = (
        tree.Check("check_run", "agent/coverage", "", "completed", conclusion, 1, at),
        tree.Check("status", "agent/coverage", "", "completed", "error", 2, at),
    )
    assert conditions._named_state(("agent/coverage",), True, kept, heavy) == conclusion
    assert conditions._named_state(("agent/coverage",), True, kept[1:], heavy) == "success"


def test_the_freeze_and_a_merge_into_the_same_base_hold_the_point_of_the_hub(checkpoints: Checkpoints) -> None:
    pull(checkpoints, NUMBER)
    facts(checkpoints)
    decided(checkpoints, rules())
    desk = checkpoints.outbox.desk
    assert entry(read(checkpoints), "hub")["state"] == "met"
    desk.execute(
        "INSERT INTO hub.merge_request (id, org_id, wg_id, repo, number, base, head_sha, actor_kind, origin,"
        " policy_version, idempotency_key, state, claim_id, lease_until, created_at, updated_at) VALUES (%s, %s, %s,"
        " 'dfxswiss/agent', 7, 'develop', %s, 'hub', 'auto_merge', 'v1', 'other-key', 'running', %s,"
        " now() + interval '1 minute', now(), now())",
        uuid7(),
        desk.org,
        desk.wg,
        HEAD,
        uuid7(),
    )
    busy = read(checkpoints)
    assert (entry(busy, "base_idle")["state"], entry(busy, "hub")["state"]) == ("running", "running")
    desk.execute(
        "INSERT INTO hub.merge_freeze (org_id, frozen, set_by, set_at) VALUES (%s, true, %s, now())",
        desk.org,
        checkpoints.scene.admin.id,
    )
    frozen = read(checkpoints)
    assert (entry(frozen, "no_freeze")["state"], entry(frozen, "hub")["state"]) == ("open", "open")
