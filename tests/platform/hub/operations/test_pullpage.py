"""U-HUB-operations (PR-2279): the hub decides the page address of a pull request write at its registration
(`agent_hub.operations.pullpage`, step 5d of `agent_hub.operations.register`) - only while the switch `pull_page_link`
is on, only for a listed, coordinated repository of the task's organization, only to a registration that named the
fact; every other registration is answered as before."""

from __future__ import annotations

import time
from types import SimpleNamespace
from typing import Any

import pytest

from agent_hub.automerge.rules import pull_text, text
from agent_hub.features import PULL_PAGE_LINK, Switches
from agent_hub.operations import pullpage
from agent_hub.operations.pullpage import PullPageFacts
from agent_hub.scheduler import settings
from tests.platform.hub.conftest import TEST_PUBLIC_URL
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.orgs.support import new_id

CREATE = "github.create_pull_request"
UPDATE = "github.update_pull_request"
REPO = "invented-org/invented-core"
"""As the hub keeps a repository's name: in lower case (the check of `hub.core_repo.full_name`)."""
TYPED = "Invented-Org/Invented-Core"
"""The same repository as a session may type it."""
ORIGIN = "https://agent.example.org"
ON = Switches("local", frozenset({PULL_PAGE_LINK}))
OFF = Switches("local")


def seed(ops: Ops, *, coordinated: bool = True, listed: bool = True) -> None:
    """A repository of the hub's list (`hub.core_repo`) of the desk's organization."""
    ops.desk.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, unlisted_at, reader, reconcile_seconds, private,"
        " coordinated) VALUES (%s, %s, %s, now(), %s, 'ok', 60, false, %s)",
        new_id(),
        ops.desk.org,
        REPO,
        None if listed else "2026-12-01T00:00:00Z",
        coordinated,
    )


def answer(
    ops: Ops,
    facts: PullPageFacts | None,
    *,
    op_type: str = CREATE,
    switches: Switches = ON,
    origin: str | None = ORIGIN,
    org: str | None = None,
) -> dict[str, Any]:
    with ops.hub.pool.connection() as connection:
        return pullpage.answer(connection, op_type, facts, org=org or ops.desk.org, switches=switches, origin=origin)


def test_the_answer_names_the_page_address_of_a_coordinated_repository(ops: Ops) -> None:
    seed(ops)
    prefix = f"{ORIGIN}/github/{REPO}/pull/"
    assert answer(ops, PullPageFacts(repo=REPO)) == {"pull_page": {"prefix": prefix}}
    assert answer(ops, PullPageFacts(repo=REPO), op_type=UPDATE) == {"pull_page": {"prefix": prefix}}
    # the repository as the hub keeps it, whatever case the session typed
    assert answer(ops, PullPageFacts(repo=TYPED)) == {"pull_page": {"prefix": prefix}}
    assert pullpage.prefix(ORIGIN + "/", REPO) == prefix


def test_without_the_switch_the_answer_names_nothing(ops: Ops) -> None:
    seed(ops)
    assert answer(ops, PullPageFacts(repo=REPO), switches=OFF) == {}


@pytest.mark.parametrize(
    "case", ["no_fact", "other_type", "no_origin", "unknown", "uncoordinated", "unlisted", "foreign"]
)
def test_no_answer_for_anything_but_a_coordinated_repository_of_the_organization(ops: Ops, case: str) -> None:
    if case == "uncoordinated":
        seed(ops, coordinated=False)
    elif case == "unlisted":
        seed(ops, listed=False)
    elif case != "unknown":
        seed(ops)
    facts = None if case == "no_fact" else PullPageFacts(repo=REPO)
    found = answer(
        ops,
        facts,
        op_type="github.comment" if case == "other_type" else CREATE,
        origin=None if case == "no_origin" else ORIGIN,
        org=new_id() if case == "foreign" else ops.desk.org,  # a task of another organization than the repository's
    )
    assert found == {}, case


def test_the_registration_answers_the_prefix_also_on_a_repetition(ops: Ops) -> None:
    """The route (every feature on in the tests' hub): the answer of an accepted creation that named its repository,
    with the hub's public address; a repetition answers the same."""
    seed(ops)
    _task, session = ops.session()
    body = ops.request(session, CREATE, pull_page={"repo": TYPED})
    first = ops.register(body)
    assert first.status_code == 200, first.text
    assert first.json()["state"] == "accepted"
    assert first.json()["pull_page"] == {"prefix": f"{TEST_PUBLIC_URL}/github/{REPO}/pull/"}
    again = ops.register(body)
    assert again.json()["replayed"] is True
    assert again.json()["pull_page"] == first.json()["pull_page"]


def test_a_registration_without_the_fact_is_answered_as_before(ops: Ops) -> None:
    seed(ops)
    _task, session = ops.session()
    _operation, found = ops.decide(session, CREATE)
    assert found["state"] == "accepted"
    assert "pull_page" not in found
    _operation, found = ops.decide(session, CREATE, pull_page={"repo": "invented-org/not-listed"})
    assert "pull_page" not in found


def test_the_one_statement_stays_far_below_100_ms_at_volume(ops: Ops) -> None:
    """ADR-1191 (F-PR2279): the one probe of `hub.core_repo` of a registration that named the fact, measured with 2,000
    listed repositories in the organization (the index `core_repo_listed_name` leads with the organization, so the
    repositories of other organizations are never read); every single call is timed, none may take 100 ms."""
    with ops.hub.pool.connection() as connection, connection.transaction():
        connection.execute(
            "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, reader, reconcile_seconds, private,"
            " coordinated) SELECT gen_random_uuid(), %s, 'invented-org/repo-' || n, now(), 'ok', 60, false, true"
            " FROM generate_series(1, 2000) AS n",
            (ops.desk.org,),
        )
        connection.execute("ANALYZE hub.core_repo")
    seed(ops)
    times: list[float] = []
    for _ in range(50):
        started = time.perf_counter()
        found = answer(ops, PullPageFacts(repo=REPO))
        times.append((time.perf_counter() - started) * 1000)
        assert found
    with ops.hub.pool.connection() as connection:
        plan = connection.execute("EXPLAIN (ANALYZE, FORMAT JSON) " + pullpage.COORDINATED, (ops.desk.org, REPO))
        execution = float(plan.fetchone()[0][0]["Execution Time"])
    print(f"F-PR2279 pullpage.answer max={max(times):.3f} ms median={sorted(times)[25]:.3f} ms plan={execution:.3f} ms")
    assert max(times) < 100
    assert execution < 100


def test_the_fact_of_another_type_is_refused(ops: Ops) -> None:
    _task, session = ops.session()
    response = ops.register(ops.request(session, "task.set_title", pull_page={"repo": REPO}))
    assert response.status_code == 400
    assert response.json() == {"error": "request_invalid", "detail": {"pointers": ["/pull_page"]}}


def test_the_hubs_copy_of_the_text_rule_skips_the_page_line_only_while_its_switch_is_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Review 1 of a0dec5f: the hub judges a text with the page line first by its own switch (`pull_text.page_line_on`,
    the bound settings); unbound or off, the rule as before."""
    rule = text.repo_rule(
        "Visible summary: at most one sentence of English, labeled `EN:` / `DE:` on their own lines.\n",
        "CONTRIBUTING.md",
    )
    assert rule is not None
    facts = pull_text.Facts(rule, False, False)
    pull = {"title": "01a2a311 - Title", "body": f"{ORIGIN}/github/{REPO}/pull/7\n\nEN:\nOne."}
    for known, on in ((SimpleNamespace(features=ON), True), (SimpleNamespace(features=OFF), False), (None, False)):
        monkeypatch.setattr(settings, "access", lambda found=known: found)
        assert pull_text.page_line_on() is on
        assert {item.code for item in pull_text.judged(pull, facts)} == (set() if on else {"summary_labels"})
