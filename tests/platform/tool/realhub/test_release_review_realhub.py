"""`release reviews` and `release review-start` against the real hub (ADR-4749 B6;
docs/platform/pull-request-records.md, "How a release is recorded"): the person's agent with full access starts both
reviews of a release pull request with the tool's own command, the hub stores each as a review of the person with
the person's grant, and the agent of a session stays refused. The agent in the main session of the person's hosted
orchestrator has full access too and starts them the same way (second test).

The hub's side alone: `tests/platform/hub/release/test_release_reviews.py`; the command against the hub double:
`tests/platform/tool/test_release_reviews.py`.

Red on the old state: the tool knows neither command."""

from __future__ import annotations

import secrets
from typing import Any

from agent_platform.release_review_order import RELEASE_REVIEW, SECURITY_REVIEW, Facts, review_order
from tests.platform.hub.orgs.support import new_id

from .support import Person, RealHub, pair, person, run_ok
from .test_step_confirmation_realhub import _hosted as hosted

REPO, NUMBER = "dfxswiss/agent", 1830
BASE, HEAD = "0123456789abcdef0123456789abcdef01234567", "fedcba9876543210fedcba9876543210fedcba98"
PULL = ("--pull", str(NUMBER), "--repo", "DFXswiss/agent")


def _rows(real: RealHub, query: str, *params: Any) -> list[Any]:
    with real.harness.pool.connection() as connection:
        return connection.execute(query, params).fetchall()


def _execute(real: RealHub, query: str, *params: Any) -> None:
    with real.harness.pool.connection() as connection, connection.transaction():
        connection.execute(query, params)


def _release(real: RealHub, org: str) -> None:
    """The open release pull request `staging` -> `main` of the organization's listed repository as the hub's reader
    keeps it, with the tips of both branches: the head is the repository's own."""
    repo = new_id()
    _execute(
        real,
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, reader, reconcile_seconds)"
        " VALUES (%s, %s, %s, now(), 'ok', 60)",
        *(repo, org, REPO),
    )
    _execute(
        real,
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " created_at, updated_at, class, counted, merge_ready, release, read_at, written_by) VALUES (%s, %s, %s, %s,"
        " 'Release: staging -> main', 'github-actions', false, 'open', 'main', 'staging', %s, now(), now(), 'release',"
        " true, false, true, now(), 'reconcile')",
        *(new_id(), org, repo, NUMBER, HEAD),
    )
    for name, sha in (("main", BASE), ("staging", HEAD)):
        _execute(
            real,
            "INSERT INTO hub.core_branch (id, org_id, repo_id, name, listed_at, head_sha)"
            " VALUES (%s, %s, %s, %s, now(), %s)",
            *(new_id(), org, repo, name, sha),
        )


def _session(real: RealHub, task: str) -> str:
    """A session of an ordinary task, for an agent that acts as one."""
    session = new_id()
    _execute(
        real,
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, parent_session_id, depth, state, created_at,"
        " ended_at, model_id) SELECT %s, id, org_id, wg_id, owner_id, NULL, 0, 'stopped', now(), now(),"
        " 'claude-opus-5-5' FROM hub.task WHERE id = %s",
        *(session, task),
    )
    return session


def _paired(real: RealHub, who: Person, session: str | None, device: str | None) -> None:
    """Pair the person's agent to `session` on `device`, with the device's signature, as the table keeps the three
    together (`agent_session_check`); None for both: the agent the person connected, paired to no session."""
    signature = None if session is None else secrets.token_bytes(64)
    _execute(
        real,
        "UPDATE hub.agent SET session_id = %s, device_id = %s, device_sig = %s WHERE id = %s",
        *(session, device, signature, who.agent_id),
    )


def _reviews(real: RealHub) -> list[tuple[str, str, str, str]]:
    found = _rows(
        real,
        "SELECT v.type, v.state, v.task_id::text, v.person_id::text FROM hub.release_review_run v"
        " ORDER BY v.created_at, v.task_id",
    )
    return [(str(row[0]), str(row[1]), str(row[2]), str(row[3])) for row in found]


def _states(ada: Person) -> dict[str, tuple[str, bool]]:
    [kept] = run_ok(ada.tool, "release", "reviews", *PULL)["orgs"]
    return {item["type"]: (item["state"], item["can_start"]) for item in kept["reviews"]}


def test_the_agent_with_full_access_starts_both_reviews_and_a_session_none(real: RealHub) -> None:
    ada = person(real, "Ada")
    pair(real, ada)
    org = str(
        run_ok(ada.tool, "org", "create", "--session-vm-cpus", "4", "--name", "Acme", "--display-name", "Ada")["org_id"]
    )
    wg = str(run_ok(ada.tool, "wg", "create", "--session-vm-cpus", "4", "--org", org, "--name", "Release")["wg_id"])
    other = str(run_ok(ada.tool, "task", "create", "--wg", wg, "--text", "Other work")["task_id"])
    _release(real, org)

    # without a grant to merge into `main` the hub names no workgroup, and nothing is sent
    [kept] = run_ok(ada.tool, "release", "reviews", *PULL)["orgs"]
    assert (kept["org_id"], kept["open"], kept["head_sha"], kept["base_sha"]) == (org, True, HEAD, BASE)
    assert kept["start_in"] == []
    code, refused = ada.tool.run("release", "review-start", *PULL, "--type", RELEASE_REVIEW)
    assert (code != 0, refused["error"], refused["reason"]) == (True, "hub_refused", "no_grant")
    # named all the same, the hub refuses it itself
    code, refused = ada.tool.run("release", "review-start", *PULL, "--type", RELEASE_REVIEW, "--wg", wg)
    assert (refused["reason"], refused["hub_error"], refused["status"]) == ("no_grant", "forbidden", 403)
    assert _reviews(real) == []

    granted = ada.actor.browser.post(
        f"/v1/workgroups/{wg}/merge-grants", json={"person_id": ada.id, "repo": REPO, "base": "main", "release": True}
    )
    assert granted.status_code == 200, granted.text
    [kept] = run_ok(ada.tool, "release", "reviews", *PULL)["orgs"]
    assert kept["start_in"] == [wg]
    assert _states(ada) == {RELEASE_REVIEW: ("not_started", True), SECURITY_REVIEW: ("not_started", True)}

    # the start: one task of the person with the fixed order, stored as the person's review
    started = run_ok(ada.tool, "release", "review-start", *PULL, "--type", RELEASE_REVIEW, "--head", HEAD)
    asked = {"repo": REPO, "number": NUMBER, "type": RELEASE_REVIEW, "head_sha": HEAD, "base_sha": BASE}
    assert started["review"] == {**asked, "from_sha": BASE, "builds_on": None}
    assert (started["org_id"], started["wg_id"]) == (org, wg)
    assert _reviews(real) == [(RELEASE_REVIEW, "running", started["task_id"], ada.id)]
    shown = run_ok(ada.tool, "task", "show", "--task", started["task_id"])
    assert shown["events"][-1]["body"]["text"] == review_order(RELEASE_REVIEW, Facts(REPO, NUMBER, BASE, HEAD))
    assert _states(ada)[RELEASE_REVIEW] == ("running", False)

    # never a second one of the same type at the same head
    code, refused = ada.tool.run("release", "review-start", *PULL, "--type", RELEASE_REVIEW)
    assert (code != 0, refused["error"], refused["reason"]) == (True, "hub_refused", "exists")
    # and none of another head than the pull request's
    code, refused = ada.tool.run("release", "review-start", *PULL, "--type", SECURITY_REVIEW, "--head", BASE)
    assert (refused["reason"], refused["head_sha"]) == ("stale_head", HEAD)
    assert len(_reviews(real)) == 1

    # the same agent acting as a session of a task: the hub refuses the start, and nothing is stored
    device = real.world.device("platform")
    _paired(real, ada, _session(real, other), device.id)
    tasks = _rows(real, "SELECT count(*) FROM hub.task")
    code, refused = ada.tool.run("release", "review-start", *PULL, "--type", SECURITY_REVIEW)
    assert (code != 0, refused["error"], refused["reason"]) == (True, "hub_refused", "release_review_session")
    assert (refused["hub_error"], refused["status"]) == ("mode_needs_instruction", 403)
    assert (len(_reviews(real)), _rows(real, "SELECT count(*) FROM hub.task")) == (1, tasks)

    # with full access again it starts the security review
    _paired(real, ada, None, None)
    second = run_ok(ada.tool, "release", "review-start", *PULL, "--type", SECURITY_REVIEW, "--wg", wg)
    assert second["review"]["type"] == SECURITY_REVIEW
    assert [(kind, state, person) for kind, state, _task, person in _reviews(real)] == [
        (RELEASE_REVIEW, "running", ada.id),
        (SECURITY_REVIEW, "running", ada.id),
    ]
    assert _states(ada) == {RELEASE_REVIEW: ("running", False), SECURITY_REVIEW: ("running", False)}


def _acts_as(real: RealHub, agent: str, session: str) -> None:
    """Mark the agent as the one of `session`, whole as the table takes it (`agent_session_check`): the session, a
    device of the fleet and the device's signature together."""
    _execute(
        real,
        "UPDATE hub.agent SET session_id = %s, device_id = %s, device_sig = %s WHERE id = %s",
        *(session, real.world.device("platform").id, secrets.token_bytes(64), agent),
    )


def test_the_hosted_orchestrator_starts_a_review_and_the_session_of_a_task_none(real: RealHub) -> None:
    """The hosted way beside the local one: the agent that works in the main session of the person's hosted
    orchestrator has full access, so `release review-start` passes for it and the hub stores the review as the
    person's; the same agent marked as the session of an ordinary task stays refused, and nothing is stored."""
    ada = person(real, "Ada")
    pair(real, ada)
    org = str(
        run_ok(ada.tool, "org", "create", "--session-vm-cpus", "4", "--name", "Acme", "--display-name", "Ada")["org_id"]
    )
    wg = str(run_ok(ada.tool, "wg", "create", "--session-vm-cpus", "4", "--org", org, "--name", "Release")["wg_id"])
    other = str(run_ok(ada.tool, "task", "create", "--wg", wg, "--text", "Other work")["task_id"])
    _release(real, org)
    granted = ada.actor.browser.post(
        f"/v1/workgroups/{wg}/merge-grants", json={"person_id": ada.id, "repo": REPO, "base": "main", "release": True}
    )
    assert granted.status_code == 200, granted.text

    # the session of an ordinary task: refused, and neither a task nor a review is stored
    _acts_as(real, ada.agent_id, _session(real, other))
    tasks = _rows(real, "SELECT count(*) FROM hub.task")
    code, refused = ada.tool.run("release", "review-start", *PULL, "--type", RELEASE_REVIEW, "--wg", wg)
    assert (code != 0, refused["error"], refused["reason"]) == (True, "hub_refused", "release_review_session")
    assert (refused["hub_error"], refused["status"]) == ("mode_needs_instruction", 403)
    assert (_reviews(real), _rows(real, "SELECT count(*) FROM hub.task")) == ([], tasks)

    # the main session of the person's hosted orchestrator: the start passes, as the person's review
    hosted(real, ada)
    [(session, device, signed)] = _rows(
        real,
        "SELECT session_id::text, device_id IS NOT NULL, octet_length(device_sig) FROM hub.agent WHERE id = %s",
        ada.agent_id,
    )
    assert (device, signed) == (True, 64)
    assert _rows(
        real,
        "SELECT s.depth, h.user_id::text FROM hub.session s JOIN hub.hosted_orchestrator_task h"
        " ON h.task_id = s.task_id WHERE s.id = %s",
        session,
    ) == [(0, ada.id)]
    started = run_ok(ada.tool, "release", "review-start", *PULL, "--type", RELEASE_REVIEW, "--wg", wg, "--head", HEAD)
    asked = {"repo": REPO, "number": NUMBER, "type": RELEASE_REVIEW, "head_sha": HEAD, "base_sha": BASE}
    assert started["review"] == {**asked, "from_sha": BASE, "builds_on": None}
    assert (started["org_id"], started["wg_id"]) == (org, wg)
    assert _reviews(real) == [(RELEASE_REVIEW, "running", started["task_id"], ada.id)]
    second = run_ok(ada.tool, "release", "review-start", *PULL, "--type", SECURITY_REVIEW, "--wg", wg)
    assert second["review"]["type"] == SECURITY_REVIEW
    assert [(kind, state, who) for kind, state, _task, who in _reviews(real)] == [
        (RELEASE_REVIEW, "running", ada.id),
        (SECURITY_REVIEW, "running", ada.id),
    ]
