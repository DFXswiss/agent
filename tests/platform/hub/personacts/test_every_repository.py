"""U-HUB-personacts (ADR-3726, "Every repository" and "The command line"): a person acts on a pull request of a
repository the hub does not keep, from what the hub read in the background for them alone; and an agent of the person
only asks for an act, which the person confirms and their browser signs.

Red on the old state: such a pull request was `not_found`, `failed_only` an unknown field, and every agent was refused
the act for good.

The confirmation tests stop the clock of the hub only where they say so; every envelope is the double of the browser's
own request, signed with the person's key."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

from agent_hub import github_access
from agent_hub.personacts import jobs, outside, rights
from agent_hub.pulls.github_app import GitHubAppError
from tests.platform.hub.contexts.support import Checkpoints, error
from tests.platform.hub.merging.support import HEAD, hosted_client, local_client, session_client
from tests.platform.hub.personacts.support import ACCOUNT, KEPT, NUMBER, REPO, Acts, named, reason
from tests.platform.hub.personacts.test_person_acts import freeze, workflow_run
from tests.platform.hub.stepconfirm.test_step_confirmation import Person, required, victim

OTHER, OTHERS = "DFXswiss/example", "dfxswiss/example"
PULL = 172
NODE = "PR_kwDOexample"


def pull(**changes: Any) -> dict[str, Any]:
    """GitHub's answer for the pull request."""
    return {
        "state": "open",
        "merged": False,
        "draft": False,
        "node_id": NODE,
        "mergeable": True,
        "mergeable_state": "clean",
        "base": {"ref": "develop", "repo": {"private": False}},
        "head": {"ref": "feature/example", "sha": HEAD},
        "user": {"id": 202},
        **changes,
    }


def collaborator(account: int = ACCOUNT, **permissions: bool) -> dict[str, Any]:
    return {"id": account, "login": "invented", "permissions": {"pull": True, **permissions}}


ADMIN = [collaborator(push=True, admin=True)]


class GitHub:
    """The App's reads: the pull request and the collaborators of its repository."""

    def __init__(self, found: Any = None, people: Any = None) -> None:
        self.found, self.people = pull() if found is None else found, ADMIN if people is None else people
        self.asked: list[str] = []

    async def fresh(self, path: str) -> Any:
        self.asked.append(path)
        if isinstance(self.found, Exception):
            raise self.found
        return self.found

    async def items(self, path: str, *, max_pages: int) -> Any:
        self.asked.append(path)
        if isinstance(self.people, Exception):
            raise self.people
        return self.people


class Guard:
    def __init__(self, state: str = "ok") -> None:
        self.word = state

    def state(self, _now: float) -> str:
        return self.word


class Outside(Acts):
    """The scene's writer with a named account, and the pull request `PULL` of a repository the hub does not keep."""

    def __init__(self, checkpoints: Checkpoints) -> None:
        super().__init__(checkpoints)

    def name(self, actor: Any = None, **body: Any) -> tuple[int, Any]:
        client = getattr(actor or self.writer, "browser", actor)
        return error(client.post(f"/v1/orgs/{self.org}/person-pulls", json={"repo": OTHER, "number": PULL, **body}))

    def read(self, github: GitHub | None = None, *, permitted: Any = True, guard: str = "ok") -> int:
        def run(awaited: Any) -> Any:
            return asyncio.run(awaited)

        return outside.run_pass(
            self.hub.pool,
            self.hub.clock,
            Guard(guard),
            github or GitHub(),
            permitted=lambda _org, _repo: permitted,
            run=run,
        )

    def seen(self, github: GitHub | None = None) -> dict[str, Any]:
        """The page after the person named the pull request and the hub read it."""
        assert self.name()[0] == 200
        assert self.read(github) == 1
        status, body = self.page(repo=OTHER, number=PULL)
        assert status == 200, body
        return dict(body)

    def merge(self, *over: str, **body: Any) -> tuple[int, Any]:
        return self.ask("merge", *over, **{"repo": OTHER, "number": PULL, **body})


def offered(page: dict[str, Any], act: str) -> tuple[str | None, list[str]]:
    [found] = [item for item in page["acts"] if item["act"] == act]
    return found["refusal"], found["conditions"]


# --- the read --------------------------------------------------------------------------------------------------------


def test_a_named_pull_request_is_read_in_the_background_and_shown(checkpoints: Checkpoints) -> None:
    acts = Outside(checkpoints)
    assert acts.page(repo=OTHER, number=PULL)[0] == 404  # nobody named it
    status, first = acts.name()
    assert (status, first["outside"]["outcome"], first["outside"]["waiting"]) == (200, None, True)
    assert (first["state"], first["head_sha"], first["acts"], first["newest"]) == (None, None, [], [])
    github = GitHub()
    assert acts.read(github) == 1
    assert github.asked == [f"/repos/{OTHERS}/pulls/{PULL}", f"/repos/{OTHERS}/collaborators"]
    page = acts.page(repo=OTHER, number=PULL)[1]
    assert (page["state"], page["draft"], page["base"], page["head"], page["head_sha"]) == (
        "open",
        False,
        "develop",
        "feature/example",
        HEAD,
    )
    assert (page["outside"]["outcome"], page["outside"]["waiting"]) == ("read", False)
    assert (page["right"]["account_id"], page["right"]["role"], page["right"]["reason"]) == (ACCOUNT, "admin", None)
    assert offered(page, "merge") == (None, [])
    assert acts.read(github) == 0  # it was read once; nothing waits any more


def test_only_the_person_who_named_it_sees_it(checkpoints: Checkpoints) -> None:
    acts = Outside(checkpoints)
    acts.seen()
    assert acts.page(checkpoints.scene.reader, repo=OTHER, number=PULL)[0] == 404


def test_a_repository_the_hub_keeps_is_never_named(checkpoints: Checkpoints) -> None:
    acts = Outside(checkpoints)
    status, page = acts.name(repo=REPO, number=NUMBER)
    assert (status, page["outside"], page["repo"]) == (200, None, KEPT)
    assert acts.name(repo=REPO, number=NUMBER + 1)[0] == 404
    assert acts.desk.rows("SELECT count(*) FROM hub.person_pull") == [(0,)]


@pytest.mark.parametrize(
    ("found", "people", "outcome"),
    [
        (GitHubAppError("not_found"), None, "unknown"),
        (pull(base={"ref": "develop", "repo": {"private": True}}), [collaborator(999)], "unknown"),
        (pull(base={"ref": "develop", "repo": {"private": True}}), GitHubAppError("server"), "unknown"),
        (pull(base={"ref": "develop"}), [], "unknown"),
        (GitHubAppError("server"), None, "unread"),
        (pull(node_id=None), None, "unread"),
        (["x"], None, "unread"),
    ],
)
def test_what_the_account_may_not_read_or_github_does_not_answer_shows_no_fact(
    checkpoints: Checkpoints, found: Any, people: Any, outcome: str
) -> None:
    page = Outside(checkpoints).seen(GitHub(found, people))
    assert (page["outside"]["outcome"], page["state"], page["base"], page["acts"]) == (outcome, None, None, [])


def test_a_private_repository_the_account_may_read_is_shown(checkpoints: Checkpoints) -> None:
    private = pull(base={"ref": "develop", "repo": {"private": True}})
    page = Outside(checkpoints).seen(GitHub(private, [collaborator()]))
    assert (page["state"], page["right"]["role"], offered(page, "merge")[0]) == ("open", "read", "right_missing")


def test_a_repository_the_connection_does_not_reach_is_unknown_and_never_asked(checkpoints: Checkpoints) -> None:
    acts = Outside(checkpoints)
    acts.name()
    github = GitHub()
    assert acts.read(github, permitted=None) == 0  # GitHub has not said yet which repositories it reaches
    assert acts.read(github, permitted=False) == 1
    assert github.asked == []
    assert acts.page(repo=OTHER, number=PULL)[1]["outside"]["outcome"] == "unknown"


def test_a_low_budget_and_a_throttle_leave_the_row_due(checkpoints: Checkpoints) -> None:
    acts = Outside(checkpoints)
    acts.name()
    assert acts.read(guard="slow") == 0
    assert acts.read(GitHub(GitHubAppError("throttled"))) == 0
    assert acts.read() == 1


def test_nobody_reads_for_ever(checkpoints: Checkpoints) -> None:
    acts = Outside(checkpoints)
    acts.name()
    acts.hub.clock.advance(outside.WAITS.total_seconds() + 1)
    shown = acts.page(repo=OTHER, number=PULL)[1]["outside"]
    assert (shown["outcome"], shown["waiting"], shown["read_at"]) == ("unread", False, None)
    assert acts.read() == 0


def test_a_page_that_asks_twice_causes_one_read(checkpoints: Checkpoints) -> None:
    acts = Outside(checkpoints)
    acts.seen()
    assert acts.name()[1]["outside"]["waiting"] is False
    acts.hub.clock.advance(outside.AGAIN.total_seconds() + 1)
    assert acts.name()[1]["outside"]["waiting"] is True


def test_a_person_has_a_bounded_number_of_waiting_reads(checkpoints: Checkpoints) -> None:
    acts = Outside(checkpoints)
    acts.desk.execute(
        "INSERT INTO hub.person_pull (person_id, org_id, repo, number, asked_at) SELECT %s, %s, %s, 1000 + n, %s"
        " FROM generate_series(1, %s) n",
        acts.writer.id,
        acts.org,
        OTHERS,
        acts.hub.clock(),
        outside.OPEN_ROWS,
    )
    assert acts.name()[0] == 429


def test_another_account_is_read_again(checkpoints: Checkpoints) -> None:
    acts = Outside(checkpoints)
    acts.seen()
    acts.hub.clock.advance(1)
    assert acts.writer.browser.put("/v1/me/github-account", json={"account_id": 303}).status_code == 200
    page = acts.page(repo=OTHER, number=PULL)[1]
    assert (page["outside"]["waiting"], page["right"]["reason"]) == (True, "right_unread")
    assert acts.read(GitHub(people=[collaborator(303, push=True)])) == 1
    assert acts.page(repo=OTHER, number=PULL)[1]["right"]["role"] == "write"


def test_an_old_right_counts_no_more(checkpoints: Checkpoints) -> None:
    acts = Outside(checkpoints)
    acts.seen()
    acts.hub.clock.advance(rights.MAX_AGE.total_seconds() + 1)
    assert acts.page(repo=OTHER, number=PULL)[1]["right"]["reason"] == "right_unread"
    assert reason(acts.merge()) == (409, "conflict", "right_unread")


# --- the act ---------------------------------------------------------------------------------------------------------


def test_an_administrator_merges_past_a_required_approval(checkpoints: Checkpoints) -> None:
    acts = Outside(checkpoints)
    page = acts.seen(GitHub(pull(mergeable_state="blocked")))
    assert offered(page, "merge") == (None, ["github_blocked"])
    envelope = acts.sealed()
    assert acts.merge("github_blocked", sealed=envelope)[0] == 200
    request = str(envelope["header"]["id"])
    answer = acts.may(request)[1]
    assert (answer["state"], answer["act"]["repo"], answer["act"]["head_sha"]) == ("write", OTHERS, HEAD)
    acts.hub.clock.advance(1)
    assert acts.answer(request, "done") == (200, {})
    after = acts.page(repo=OTHER, number=PULL)[1]
    assert (after["newest"][0]["state"], after["outside"]["waiting"]) == ("done", True)  # what came of it is read


def test_without_the_administrators_right_githubs_rule_holds(checkpoints: Checkpoints) -> None:
    github = GitHub(pull(mergeable_state="blocked"), [collaborator(push=True)])
    assert offered(Outside(checkpoints).seen(github), "merge") == ("right_missing", ["github_blocked"])


def test_a_draft_is_marked_ready_and_what_github_did_not_say_is_named(checkpoints: Checkpoints) -> None:
    acts = Outside(checkpoints)
    page = acts.seen(GitHub(pull(draft=True, mergeable_state="draft")))
    assert offered(page, "ready") == (None, [])  # the platform keeps no review of such a repository
    assert offered(page, "merge") == (None, ["draft", outside.UNREAD_RULES])
    envelope = acts.sealed()
    assert acts.ask("ready", sealed=envelope, repo=OTHER, number=PULL)[0] == 200
    assert acts.may(str(envelope["header"]["id"]))[1]["node_id"] == NODE


@pytest.mark.parametrize("base", ["main", "master", "staging", "Main"])
def test_a_release_base_stays_refused(checkpoints: Checkpoints, base: str) -> None:
    acts = Outside(checkpoints)
    page = acts.seen(GitHub(pull(base={"ref": base, "repo": {"private": False}})))
    assert offered(page, "merge") == (outside.RELEASE_BASE, [])
    assert reason(acts.merge(base=base)) == (409, "conflict", outside.RELEASE_BASE)


def test_the_freeze_of_the_organization_is_a_condition_there_too(checkpoints: Checkpoints) -> None:
    acts = Outside(checkpoints)
    freeze(checkpoints)
    assert offered(acts.seen(), "merge") == (None, ["frozen"])


@pytest.mark.parametrize(
    ("change", "wanted"),
    [
        ({"head": {"ref": "feature/example", "sha": "4" * 40}}, "stale_head"),
        ({"base": {"ref": "release", "repo": {"private": False}}}, "base_mismatch"),
        ({"state": "closed"}, "not_open"),
        ({"mergeable": False, "mergeable_state": "dirty"}, "not_mergeable"),
    ],
)
def test_what_a_newer_read_shows_ends_an_ordered_act(
    checkpoints: Checkpoints, change: dict[str, Any], wanted: str
) -> None:
    acts = Outside(checkpoints)
    acts.seen()
    envelope = acts.sealed()
    assert acts.merge(sealed=envelope)[0] == 200
    acts.hub.clock.advance(outside.AGAIN.total_seconds() + 1)
    acts.seen(GitHub(pull(**change)))
    assert acts.may(str(envelope["header"]["id"]))[1]["reason"] == wanted
    assert reason(acts.merge()) == (409, "conflict", wanted)


def test_the_executors_account_is_the_one_whose_right_counts(checkpoints: Checkpoints) -> None:
    """The client named an administrator's account; the record holds another one, whose right nobody read there."""
    acts = Outside(checkpoints)
    acts.seen()
    envelope = acts.sealed()
    assert acts.merge(sealed=envelope)[0] == 200
    assert acts.may(str(envelope["header"]["id"]), account=303)[1]["reason"] == "right_unread"


# --- a re-run of the failed jobs -------------------------------------------------------------------------------------


def test_a_rerun_of_the_failed_jobs_alone(checkpoints: Checkpoints) -> None:
    acts = Acts(checkpoints)
    run = workflow_run(acts)
    held = acts.ask("rerun", run_id=run, failed_only=True)[1]["detail"]["open_conditions"]
    request = acts.ordered("rerun", *held, run_id=run, failed_only=True)
    assert acts.may(request)[1]["act"]["failed_only"] is True
    assert acts.desk.rows("SELECT failed_only FROM hub.person_act") == [(True,)]


def test_a_whole_rerun_names_no_new_field(checkpoints: Checkpoints) -> None:
    """An executor before `failed_only` reads every other act as before."""
    acts = Acts(checkpoints)
    run = workflow_run(acts)
    held = acts.ask("rerun", run_id=run)[1]["detail"]["open_conditions"]
    assert "failed_only" not in acts.may(acts.ordered("rerun", *held, run_id=run, failed_only=False))[1]["act"]


def test_failed_only_belongs_to_a_rerun(checkpoints: Checkpoints) -> None:
    sent = Acts(checkpoints).ask("close", failed_only=True)
    assert (sent[0], sent[1]["error"]) == (400, "request_invalid")


# --- the command line ------------------------------------------------------------------------------------------------


def confirmed(owner: Person, ident: str, envelope: Any) -> Any:
    path = f"/v1/me/step-confirmations/{ident}/confirm"
    return owner.browser.post(path, json={"assertion": owner.assertion(), "request": envelope})


@pytest.mark.parametrize("side", ["local", "hosted"])
def test_an_agent_asks_and_the_persons_browser_signs(checkpoints: Checkpoints, side: str) -> None:
    acts = Outside(checkpoints)
    owner = Person(acts.hub, acts.writer.id, acts.writer.browser)
    agent = (local_client if side == "local" else hosted_client)(checkpoints, acts.writer.id)
    acts.seen()
    ident = required_of(acts, agent)
    [listed] = owner.browser.get("/v1/me/step-confirmations").json()["confirmations"]
    assert (listed["confirmation_id"], listed["fields"]) == (ident, {})
    assert listed["act"] == {
        "act": "merge",
        "repo": OTHERS,
        "number": PULL,
        "base": "develop",
        "head_sha": HEAD,
        "method": "squash",
        "run_id": None,
        "workflow": None,
        "branch": None,
        "failed_only": False,
        "passed_over": [],
    }
    assert acts.desk.rows("SELECT count(*) FROM hub.person_act") == [(0,)]
    envelope = acts.sealed()
    assert confirmed(owner, ident, envelope).status_code == 200
    status, answer = acts.merge(actor=agent, request=None)
    assert (status, answer["act"]["state"]) == (200, "waiting"), answer
    assert acts.may(str(envelope["header"]["id"]))[1]["state"] == "write"
    # single use: the same request again is a new step of the person
    assert required_of(acts, agent) != ident


def required_of(acts: Outside, agent: Any, **body: Any) -> str:
    """The confirmation the hub asks for when an agent asks for the merge."""
    sent = {
        "act": "merge",
        "repo": OTHER,
        "number": PULL,
        "base": "develop",
        "head_sha": HEAD,
        "method": "squash",
        "passed_over": [],
        "request": None,
        **body,
    }
    return required(agent.post(acts.path, json=sent))


def test_a_confirmation_of_an_act_needs_the_persons_request_and_no_other_takes_one(checkpoints: Checkpoints) -> None:
    acts = Outside(checkpoints)
    owner = Person(acts.hub, acts.writer.id, acts.writer.browser)
    agent = local_client(checkpoints, acts.writer.id)
    acts.seen()
    ident = required_of(acts, agent)
    assert confirmed(owner, ident, None).status_code == 400
    other = required(agent.delete(victim(acts.hub, acts.writer.id)))
    assert confirmed(owner, other, acts.sealed()).status_code == 400
    assert acts.desk.rows("SELECT count(*) FROM hub.step_confirmation WHERE outcome IS NOT NULL") == [(0,)]


def test_a_confirmation_admits_no_other_act(checkpoints: Checkpoints) -> None:
    """Another repository, number, head, base or method is another request: the person decides anew."""
    acts = Outside(checkpoints)
    owner = Person(acts.hub, acts.writer.id, acts.writer.browser)
    agent = local_client(checkpoints, acts.writer.id)
    acts.seen()
    ident = required_of(acts, agent)
    assert confirmed(owner, ident, acts.sealed()).status_code == 200
    changes: list[dict[str, Any]] = [
        {"repo": REPO},
        {"number": PULL + 1},
        {"head_sha": "4" * 40},
        {"base": "release"},
        {"method": "merge"},
        {"passed_over": ["frozen"]},
    ]
    assert ident not in {required_of(acts, agent, **change) for change in changes}
    assert acts.desk.rows("SELECT count(*) FROM hub.person_act") == [(0,)]


def test_a_request_no_identity_of_the_person_signed_is_refused(checkpoints: Checkpoints) -> None:
    acts = Outside(checkpoints)
    owner = Person(acts.hub, acts.writer.id, acts.writer.browser)
    agent = local_client(checkpoints, acts.writer.id)
    acts.seen()
    forged = {**acts.sealed(), "sig": acts.sealed()["sig"]}  # the signature of another request
    assert confirmed(owner, required_of(acts, agent), forged).status_code == 200
    assert acts.merge(actor=agent, request=None)[0] in (400, 401, 403)
    assert acts.desk.rows("SELECT count(*) FROM hub.person_act") == [(0,)]


def test_a_used_confirmation_gives_its_request_to_no_later_one(checkpoints: Checkpoints) -> None:
    """The hub refused the act of a used confirmation, here for a head that moved: the signed request is spent with it,
    also when the old head is back and the gate asks for no confirmation, because the account lost its passkey."""
    acts = Outside(checkpoints)
    owner = Person(acts.hub, acts.writer.id, acts.writer.browser)
    agent = local_client(checkpoints, acts.writer.id)
    acts.seen()
    ident = required_of(acts, agent)
    assert confirmed(owner, ident, acts.sealed()).status_code == 200
    acts.hub.clock.advance(outside.AGAIN.total_seconds() + 1)
    acts.seen(GitHub(pull(head={"ref": "feature/example", "sha": "4" * 40})))
    assert reason(acts.merge(actor=agent, request=None)) == (409, "conflict", "stale_head")
    acts.hub.clock.advance(outside.AGAIN.total_seconds() + 1)
    acts.seen()
    acts.desk.execute("UPDATE hub.passkey SET removed_at = %s WHERE removed_at IS NULL", acts.hub.clock())
    assert reason(acts.merge(actor=agent, request=None)) == (403, "forbidden", "human_only")
    assert acts.desk.rows("SELECT count(*) FROM hub.person_act") == [(0,)]


def test_an_agent_without_a_confirmation_and_a_session_order_nothing(checkpoints: Checkpoints) -> None:
    acts = Outside(checkpoints)
    acts.seen()
    # an account without a passkey: no confirmation is possible, so nobody signed the act
    agent = local_client(checkpoints, acts.writer.id)
    assert reason(acts.merge(actor=agent, request=None)) == (403, "forbidden", "human_only")
    # an agent never brings a request of its own
    assert acts.merge(actor=agent)[0] == 400
    assert acts.merge(actor=session_client(checkpoints, acts.writer.id), request=None)[0] == 403
    assert acts.merge(request=None)[0] == 400  # and the browser always does
    assert acts.desk.rows("SELECT count(*) FROM hub.person_act") == [(0,)]


def test_a_session_names_no_pull_request_and_no_account(checkpoints: Checkpoints) -> None:
    acts = Outside(checkpoints)
    client = session_client(checkpoints, acts.writer.id)
    assert acts.name(client)[1]["error"] == "mode_needs_instruction"
    sent = client.put("/v1/me/github-account", json={"account_id": 303})
    assert (sent.status_code, sent.json()["error"]) == (403, "mode_needs_instruction")
    assert acts.name(local_client(checkpoints, acts.writer.id))[0] == 200


def test_too_many_words_to_confirm_are_refused(checkpoints: Checkpoints) -> None:
    acts = Outside(checkpoints)
    Person(acts.hub, acts.writer.id, acts.writer.browser)
    agent = local_client(checkpoints, acts.writer.id)
    assert acts.ask("merge", *["x" * 2000] * 5, actor=agent, request=None)[0] == 400


# --- the job ---------------------------------------------------------------------------------------------------------


class Reach:
    """The scope of the App's installation."""

    def __init__(self, org: str, *, reaches: bool = True, decides: bool = True) -> None:
        self.org_id, self.word, self.known = org, reaches, decides

    def refresh_installed(self) -> None:
        pass

    def seen(self) -> Any:
        return SimpleNamespace(reaches=lambda _repo: self.word, decides=lambda _repo: self.known)


def test_the_job_reads_what_waits_with_the_client_of_every_repository(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    acts = Outside(checkpoints)
    github, asked = GitHub(), list[bool]()
    process = jobs._Process()
    monkeypatch.setattr(jobs, "PROCESS", process)

    def client(_config: Any, *, outside: bool = False) -> Any:
        asked.append(outside)
        return SimpleNamespace(guard=Guard())

    monkeypatch.setattr(github_access, "client_for", client)
    monkeypatch.setattr(github_access, "scope_of", lambda _context: Reach(acts.org))
    monkeypatch.setattr(jobs, "AppRead", lambda _app, _clock: github)
    context = SimpleNamespace(pool=acts.hub.pool, clock=acts.hub.clock, config=None)
    try:
        assert jobs.read_named(context) == 0  # nothing waits: no client is built
        assert asked == []
        acts.name()
        with acts.hub.pool.connection() as other:  # another hub process holds the pass
            other.execute("SELECT pg_advisory_lock(%s)", (jobs.PULLS_LOCK_KEY,))
            assert jobs.read_named(context) == 0
            other.execute("SELECT pg_advisory_unlock(%s)", (jobs.PULLS_LOCK_KEY,))
        assert jobs.read_named(context) == 1
        assert asked == [True]
    finally:
        process.loop.close()
        process.pulls_loop.close()


def test_the_connection_of_one_organization_reads_for_no_other() -> None:
    org, other = UUID(int=1), UUID(int=2)
    assert jobs.reached(Reach(str(org)), org, OTHERS) is True
    assert jobs.reached(Reach(str(org)), other, OTHERS) is False
    assert jobs.reached(Reach(str(org), reaches=False), org, OTHERS) is False
    assert jobs.reached(Reach(str(org), reaches=False, decides=False), org, OTHERS) is None


def test_a_read_that_began_before_the_newest_ask_leaves_it_waiting(checkpoints: Checkpoints) -> None:
    acts = Outside(checkpoints)
    acts.seen()
    acts.hub.clock.advance(outside.AGAIN.total_seconds() + 1)
    acts.name()
    acts.desk.execute("UPDATE hub.person_pull SET read_at = asked_at - %s", timedelta(seconds=1))
    assert acts.page(repo=OTHER, number=PULL)[1]["outside"]["waiting"] is True


def test_an_account_github_lists_nowhere_has_no_right(checkpoints: Checkpoints) -> None:
    acts = Outside(checkpoints)
    named(checkpoints, acts.writer.id, 404)
    page = acts.seen(GitHub(people=ADMIN))
    assert page["right"]["role"] == "none"
    assert offered(page, "merge")[0] == "right_missing"
