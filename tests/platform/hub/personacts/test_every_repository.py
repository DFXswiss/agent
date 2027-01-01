"""U-HUB-personacts (ADR-3819): a person acts on a pull request of a repository the hub does not keep, from what the
hub read in the background for them alone and only for the account GitHub itself named as theirs; and an agent of the
person only asks for an act, which the person confirms and their browser signs.

Red on the old state: such a pull request was `not_found`, `failed_only` an unknown field, and every agent was refused
the act for good.

The confirmation tests stop the clock of the hub only where they say so; every envelope is the double of the browser's
own request, signed with the person's key."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub import github_access
from agent_hub.automerge import asked
from agent_hub.crypto.encoding import b64u_decode
from agent_hub.errors import HubError
from agent_hub.personacts import jobs, outside, rights, store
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
SETTINGS = {"allow_merge_commit": True, "allow_squash_merge": True, "allow_rebase_merge": False}
"""What GitHub says of the merge methods of the repository."""
READS = [f"/repos/{OTHERS}/pulls/{PULL}", f"/repos/{OTHERS}/collaborators", f"/repos/{OTHERS}"]


class GitHub:
    """The App's reads: the pull request, its repository's collaborators and settings, the rules of its base."""

    def __init__(
        self, found: Any = None, people: Any = None, settings: Any = None, rules: Any = (), branches: Any = ()
    ) -> None:
        self.found, self.people = pull() if found is None else found, ADMIN if people is None else people
        self.settings, self.rules = SETTINGS if settings is None else settings, rules
        self.branches = branches
        """The branches of the repository, or GitHub's refusal to show any."""
        self.asked: list[str] = []
        self.meanwhile: Callable[[], Any] = lambda: None
        """What happens while GitHub answers."""

    async def get(self, path: str, params: Any = None) -> Any:
        self.asked.append(path)
        if "/rules/" not in path:
            return self.settings
        if isinstance(self.rules, Exception):
            raise self.rules
        return list(self.rules)

    async def fresh(self, path: str) -> Any:
        self.asked.append(path)
        if "/branches/" in path:
            name = path.rsplit("/", 1)[1]
            if isinstance(self.branches, Exception):
                raise self.branches
            if name not in self.branches:
                raise GitHubAppError("not_found")
            return {"name": name}
        self.meanwhile()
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
    """The scene's writer with an account GitHub named as theirs unless it is not `proven`, and the pull request `PULL`
    of a repository the hub does not keep."""

    def __init__(self, checkpoints: Checkpoints, *, proven: bool = True) -> None:
        super().__init__(checkpoints)
        named(checkpoints, self.writer.id, confirmed=proven)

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
            permitted=lambda _org, repo: permitted(repo) if callable(permitted) else permitted,
            run=run,
            judge=store.offered_outside,
        )

    def refresh(self) -> int:
        """The pass of the job that stores what time alone changes."""
        return outside.refresh(self.hub.pool, self.hub.clock(), store.offered_outside)

    def ordered_merge(self, *over: str, **body: Any) -> str:
        """An ordered merge of `PULL`; the ID of its device request."""
        envelope = self.sealed()
        status, answer = self.merge(*over, sealed=envelope, **body)
        assert status == 200, answer
        return str(envelope["header"]["id"])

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
    assert github.asked == [*READS, f"/repos/{OTHERS}/rules/branches/develop"]
    page = acts.page(repo=OTHER, number=PULL)[1]
    assert (page["state"], page["draft"], page["base"], page["head"], page["head_sha"], page["node_id"]) == (
        "open",
        False,
        "develop",
        "feature/example",
        HEAD,
        NODE,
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


def test_a_repository_github_has_not_named_yet_holds_nobody_elses_read(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Twice as many as a pass reads wait longer than the one GitHub decided, over several pages of `due`."""
    monkeypatch.setattr(outside, "LOOK", 7)
    acts = Outside(checkpoints)
    undecided = "dfxswiss/undecided"
    acts.desk.execute(
        "INSERT INTO hub.person_pull (person_id, org_id, repo, number, asked_at) SELECT %s, %s, %s, n, %s"
        " FROM generate_series(1, %s) n",
        acts.writer.id,
        acts.org,
        undecided,
        acts.hub.clock(),
        2 * outside.PER_PASS,
    )
    acts.hub.clock.advance(1)
    acts.name()
    github = GitHub()
    assert acts.read(github, permitted=lambda repo: None if repo == undecided else True) == 1
    assert github.asked[0] == READS[0]
    assert acts.page(repo=OTHER, number=PULL)[1]["state"] == "open"
    # they stay due, and once GitHub decided a pass reads no more than its number
    assert [acts.read() for _ in range(3)] == [outside.PER_PASS, outside.PER_PASS, 0]


@pytest.mark.parametrize(("code", "reads"), [("server", 2), ("throttled", 1)])
def test_a_read_github_does_not_answer_is_made_once_more(checkpoints: Checkpoints, code: str, reads: int) -> None:
    acts = Outside(checkpoints)
    acts.name()
    github = GitHub(GitHubAppError(code))
    acts.read(github)
    assert github.asked == [READS[0]] * reads
    assert acts.name()[1]["outside"]["outcome"] == ("unread" if reads == 2 else None)


def test_the_second_answer_counts(checkpoints: Checkpoints) -> None:
    acts = Outside(checkpoints)
    acts.name()
    github = GitHub(GitHubAppError("server"))

    def answers() -> None:
        if len(github.asked) == 2:
            github.found = pull()

    github.meanwhile = answers
    assert acts.read(github) == 1
    assert acts.page(repo=OTHER, number=PULL)[1]["outside"]["outcome"] == "read"


def test_nobody_reads_for_ever(checkpoints: Checkpoints) -> None:
    acts = Outside(checkpoints)
    acts.name()
    acts.hub.clock.advance(outside.WAITS.total_seconds() + 1)
    acts.refresh()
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


def test_an_old_right_counts_no_more(checkpoints: Checkpoints) -> None:
    acts = Outside(checkpoints)
    acts.seen()
    acts.hub.clock.advance(rights.MAX_AGE.total_seconds() + 1)
    assert acts.refresh() == 1
    assert acts.refresh() == 0  # it is stored, and the next pass has nothing to judge
    page = acts.page(repo=OTHER, number=PULL)[1]
    assert (page["right"]["reason"], offered(page, "merge")[0]) == ("right_unread", "right_unread")
    assert reason(acts.merge()) == (409, "conflict", "right_unread")


def test_the_page_shows_what_is_stored_and_the_order_is_judged_now(checkpoints: Checkpoints) -> None:
    """Rule E-101: the page selects the acts the job judged; the order itself is judged at once."""
    acts = Outside(checkpoints)
    acts.seen()
    freeze(checkpoints)
    assert offered(acts.page(repo=OTHER, number=PULL)[1], "merge") == (None, [])
    assert acts.merge()[1]["detail"]["open_conditions"] == ["frozen"]
    assert acts.refresh() == 1
    assert offered(acts.page(repo=OTHER, number=PULL)[1], "merge") == (None, ["frozen"])


# --- whose account it is ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "github",
    [
        GitHub(),
        GitHub(pull(base={"ref": "develop", "repo": {"private": True}})),
        GitHub(GitHubAppError("not_found")),
    ],
    ids=["public", "private", "absent"],
)
def test_naming_somebody_elses_account_reveals_nothing(checkpoints: Checkpoints, github: GitHub) -> None:
    """The number of anybody's account is public. An administrator's, named by another person, brings no read and one
    and the same answer, whether the repository exists or not."""
    acts = Outside(checkpoints, proven=False)
    assert acts.writer.browser.put("/v1/me/github-account", json={"account_id": 909}).status_code == 200
    assert acts.name()[0] == 200
    assert acts.read(github) == 0
    assert github.asked == []
    page = acts.page(repo=OTHER, number=PULL)[1]
    assert page["right"] == {"account_id": 909, "role": None, "read_at": None, "reason": "account_unconfirmed"}
    assert {field: value for field, value in page["outside"].items() if field != "asked_at"} == {
        "outcome": None,
        "waiting": True,
        "read_at": None,
        "methods": None,
        "method": None,
        "ruled": [],
    }
    fields = ("state", "draft", "base", "head", "head_sha", "node_id")
    assert [page[name] for name in fields] == [None] * len(fields)
    assert (page["acts"], page["newest"]) == ([], [])
    assert reason(acts.merge()) == (409, "conflict", "account_unconfirmed")


def test_another_name_hides_what_was_read_for_the_account_before(checkpoints: Checkpoints) -> None:
    acts = Outside(checkpoints)
    whole = acts.seen()
    acts.hub.clock.advance(1)
    assert acts.writer.browser.put("/v1/me/github-account", json={"account_id": 303}).status_code == 200
    page = acts.page(repo=OTHER, number=PULL)[1]
    # nobody reads for an account that is only named
    assert (page["outside"]["outcome"], page["outside"]["waiting"], page["outside"]["methods"]) == (None, False, None)
    assert (page["state"], page["head_sha"], page["acts"], page["right"]["role"]) == (None, None, [], None)
    assert page["right"]["reason"] == "account_unconfirmed"
    acts.refresh()
    assert acts.read() == 0
    # GitHub names the other account for the person's token: it is read for that one
    assert acts.prove(acts.check(), 303) == (200, {})
    page = acts.page(repo=OTHER, number=PULL)[1]
    # still nothing of the account before, and what is stored says that nothing waits until the job marked it (E-101)
    assert (page["state"], page["outside"]["waiting"]) == (None, False)
    acts.refresh()
    assert acts.page(repo=OTHER, number=PULL)[1]["outside"]["waiting"] is True
    assert acts.read(GitHub(people=[collaborator(303, push=True)])) == 1
    now = acts.page(repo=OTHER, number=PULL)[1]
    assert (now["state"], now["right"]["role"], whole["right"]["role"]) == ("open", "write", "admin")
    assert now["outside"]["waiting"] is False
    acts.refresh()
    assert acts.read() == 0  # one proof, one new read


def test_the_proof_writes_the_account_alone_and_the_job_marks_what_it_changes(checkpoints: Checkpoints) -> None:
    """Rule ADR-1191: the request leaves the pull requests to the job, however many the person named."""
    acts = Outside(checkpoints)
    acts.seen()
    row = "SELECT asked_at, waiting FROM hub.person_pull"
    before = acts.desk.rows(row)
    acts.hub.clock.advance(1)
    assert acts.prove(acts.check()) == (200, {})
    acts.refresh()
    assert acts.desk.rows(row) == before  # it was read for this account already
    assert acts.prove(acts.check(), 303) == (200, {})
    assert acts.desk.rows(row) == before
    acts.refresh()
    assert acts.desk.rows(row) == [(acts.hub.clock(), True)]


def test_a_persons_account_asks_what_the_pull_request_pages_show(checkpoints: Checkpoints) -> None:
    """Whose a pull request without a task is rests on the author's confirmed account (ADR-1153): a new name and a proof
    ask for the stored answers after their commit (`agent_hub.automerge.asked`), the same name again for none."""
    acts = Outside(checkpoints)
    client = acts.writer.browser
    for asks in (True, False):
        asked.ASKED.clear()
        assert client.put("/v1/me/github-account", json={"account_id": 303}).status_code == 200
        assert (asked.ASKED.take() == ((asked.EVERY,), frozenset())) is asks
    check = acts.check()
    asked.ASKED.clear()
    assert acts.prove(check, 303) == (200, {})
    assert asked.ASKED.take() == ((asked.EVERY,), frozenset())


def test_the_proof_and_its_audit_row_are_one_commit(checkpoints: Checkpoints) -> None:
    """Each durable commit may wait for the disk, so the request makes one; a refused proof leaves neither."""
    acts = Outside(checkpoints, proven=False)
    check = acts.check()
    assert acts.prove(check, 303) == (200, {})
    rows = (
        "SELECT a.action, a.result, a.device_id::text, a.xmin = g.xmin FROM hub.audit a, hub.github_account g"
        " WHERE a.target_id = %s AND a.detail->>'route' = '/v1/device/requests/{id}/github-account'"
    )
    assert acts.desk.rows(rows, check) == [("request.write", "ok", acts.device.id, True)]
    other = acts.check(kind="github.connect")
    assert acts.prove(other)[0] == 403
    assert [row[:2] for row in acts.desk.rows(rows, other)] == [("request.refused", "denied")]
    assert acts.desk.rows("SELECT account_id FROM hub.github_account") == [(303,)]


def test_a_read_under_way_for_the_account_before_is_made_again(checkpoints: Checkpoints) -> None:
    acts = Outside(checkpoints)
    acts.name()
    github = GitHub()

    def proven() -> None:
        acts.hub.clock.advance(1)
        assert acts.prove(acts.check(), 303) == (200, {})

    github.meanwhile = proven
    assert acts.read(github) == 1
    shown = acts.page(repo=OTHER, number=PULL)[1]
    assert (shown["state"], shown["outside"]["waiting"]) == (None, False)
    acts.refresh()
    assert acts.page(repo=OTHER, number=PULL)[1]["outside"]["waiting"] is True
    assert acts.read(GitHub(people=[collaborator(303, push=True)])) == 1
    assert acts.page(repo=OTHER, number=PULL)[1]["right"]["role"] == "write"


def test_a_read_nobody_made_before_the_proof_is_made_after_it_once(checkpoints: Checkpoints) -> None:
    acts = Outside(checkpoints, proven=False)
    acts.name()
    acts.hub.clock.advance(outside.WAITS.total_seconds() + 1)
    acts.refresh()
    assert acts.page(repo=OTHER, number=PULL)[1]["outside"]["waiting"] is False
    assert acts.prove(acts.check()) == (200, {})
    assert acts.page(repo=OTHER, number=PULL)[1]["outside"]["waiting"] is False
    acts.refresh()
    assert acts.page(repo=OTHER, number=PULL)[1]["outside"]["waiting"] is True
    # nobody reads this time either (no GitHub connection): it ends, and no pass asks for it again
    for _ in range(2):
        acts.hub.clock.advance(outside.WAITS.total_seconds() + 1)
        acts.refresh()
        assert acts.page(repo=OTHER, number=PULL)[1]["outside"]["waiting"] is False


def test_what_was_named_long_before_the_proof_is_not_read_again(checkpoints: Checkpoints) -> None:
    acts = Outside(checkpoints)
    acts.seen()
    acts.hub.clock.advance(rights.MAX_AGE.total_seconds() + 1)
    assert acts.prove(acts.check(), 303) == (200, {})
    acts.refresh()
    assert acts.read() == 0
    shown = acts.page(repo=OTHER, number=PULL)[1]
    assert (shown["state"], shown["outside"]["waiting"]) == (None, False)


def test_the_account_github_named_opens_the_read(checkpoints: Checkpoints) -> None:
    acts = Outside(checkpoints, proven=False)
    acts.name()
    assert acts.read() == 0
    assert acts.prove(acts.check()) == (200, {})
    assert acts.read() == 1
    assert offered(acts.page(repo=OTHER, number=PULL)[1], "merge") == (None, [])


def test_the_account_github_named_takes_the_place_of_the_named_one(checkpoints: Checkpoints) -> None:
    acts = Outside(checkpoints, proven=False)
    assert acts.prove(acts.check(), 303) == (200, {})
    assert acts.desk.rows("SELECT account_id, proof_account FROM hub.github_account") == [(303, 303)]
    acts.name()
    assert acts.page(repo=OTHER, number=PULL)[1]["right"]["account_id"] == 303


def test_only_the_executor_of_the_persons_own_check_names_the_account(checkpoints: Checkpoints) -> None:
    acts = Outside(checkpoints, proven=False)
    runner = checkpoints.outbox.device
    acts.desk.execute("UPDATE hub.device SET features = %s WHERE id = %s", ["central.requests"], runner.id)
    check = acts.check()
    assert acts.prove(check, device=runner)[0] == 404  # addressed to another device
    assert acts.prove(acts.check(device=runner), device=runner)[0] == 403  # addressed to it, and no central executor
    assert acts.prove(acts.check(kind="github.connect"))[0] == 403  # a request of another kind
    signature = acts.record["sig"]
    bodies: list[dict[str, Any]] = [
        {"account_id": 0, "record_sig": signature},
        {"account_id": "101", "record_sig": signature},
        {"account": 101, "record_sig": signature},
        {"account_id": 101, "record_sig": signature[:-2]},
        {"account_id": 101, "record_sig": None},
        {"account_id": 101},  # an executor from before
    ]
    for body in bodies:
        path = f"/v1/device/requests/{check}/github-account"
        sent = checkpoints.client(acts.device).post(path, json=body, extensions={"contract": False})
        assert (sent.status_code, sent.json()["error"]) == (400, "request_invalid")
    assert acts.desk.rows("SELECT proof_account FROM hub.github_account") == [(None,)]


def test_a_write_with_the_record_alone_proves_no_account(checkpoints: Checkpoints) -> None:
    """The person writes the record themselves, so the number the executor finds in it is a claim too. One from before
    names it alone: it writes in a kept repository, where GitHub judges the write, and nowhere else."""
    acts = Outside(checkpoints, proven=False)
    assert acts.may(acts.ordered("merge"), older=True)[1]["state"] == "write"
    rerun = acts.ordered("rerun", store.RUN_UNREAD, repo=OTHER, run_id=99)
    assert acts.may(rerun, older=True)[1]["reason"] == "account_unconfirmed"
    acts.name()
    assert acts.read() == 0
    assert acts.page(repo=OTHER, number=PULL)[1]["right"]["reason"] == "account_unconfirmed"


def test_an_executor_from_before_writes_nothing_outside_also_for_a_proven_account(checkpoints: Checkpoints) -> None:
    """It names no record, so nobody can say that the token it opened is the proven account's."""
    acts = Outside(checkpoints)
    acts.seen()
    assert acts.may(acts.ordered_merge(), older=True)[1]["reason"] == "account_unconfirmed"
    assert acts.desk.rows("SELECT written_at FROM hub.person_act") == [(None,)]


# --- the proof follows the connected record --------------------------------------------------------------------------


def _hidden(acts: Outside, request: str, record: Any) -> None:
    """Nothing read for the account is shown, nothing new is read, and nothing is ordered or written with it."""
    page = acts.page(repo=OTHER, number=PULL)[1]
    assert (page["state"], page["head_sha"], page["acts"], page["outside"]["outcome"]) == (None, None, [], None)
    assert page["right"]["reason"] == "account_unconfirmed"
    acts.hub.clock.advance(outside.AGAIN.total_seconds() + 1)
    assert acts.name()[0] == 200
    github = GitHub()
    assert (acts.read(github), github.asked) == (0, [])
    assert reason(acts.merge()) == (409, "conflict", "account_unconfirmed")
    assert acts.may(request, record=record)[1]["reason"] == "account_unconfirmed"
    assert acts.desk.rows("SELECT written_at FROM hub.person_act") == [(None,)]


def test_a_removed_connection_ends_the_proof(checkpoints: Checkpoints) -> None:
    """Red before: the proof stayed with the account's number, so what was read for it was shown on."""
    acts = Outside(checkpoints)
    acts.seen()
    request = acts.ordered_merge()
    acts.disconnect()
    _hidden(acts, request, acts.record)


@pytest.mark.parametrize("change", ["another record", "a new version"])
def test_a_replaced_connection_ends_the_proof_until_github_names_the_new_one(
    checkpoints: Checkpoints, change: str
) -> None:
    acts = Outside(checkpoints)
    acts.seen()
    request = acts.ordered_merge()
    if change == "another record":
        acts.disconnect()
        before = acts.connect_again()
    else:
        before = acts.connect_again(version=2)
    _hidden(acts, request, before)
    assert acts.may(request)[1]["reason"] == "account_unconfirmed"  # nor with the present record, which nobody proved
    # the executor of the same act has GitHub name it: the same account, so the act goes on
    assert acts.prove(request) == (200, {})
    assert acts.may(request)[1]["state"] == "write"


def test_a_rotation_of_the_keys_ends_the_proof_too(checkpoints: Checkpoints) -> None:
    """Every write of the record counts, whichever route makes it: here the bytes of the row alone change."""
    acts = Outside(checkpoints)
    acts.seen()
    acts.desk.execute("UPDATE hub.credential SET sig = %s WHERE owner_id = %s", bytes(64), acts.writer.id)
    assert acts.page(repo=OTHER, number=PULL)[1]["right"]["reason"] == "account_unconfirmed"


def test_the_proof_of_another_kind_of_record_counts_for_nothing(checkpoints: Checkpoints) -> None:
    acts = Outside(checkpoints)
    acts.seen()
    acts.desk.execute("UPDATE hub.credential SET is_primary = false WHERE owner_id = %s", acts.writer.id)
    assert acts.page(repo=OTHER, number=PULL)[1]["right"]["reason"] == "account_unconfirmed"


@pytest.mark.parametrize("removed", [True, False], ids=["removed", "replaced"])
def test_a_late_answer_about_an_earlier_record_proves_nothing(checkpoints: Checkpoints, removed: bool) -> None:
    """GitHub answered for the token of a record the person removed or replaced meanwhile."""
    acts = Outside(checkpoints, proven=False)
    check = acts.check()
    acts.disconnect()
    before = acts.record if removed else acts.connect_again()
    assert reason(acts.prove(check, record=before)) == (409, "conflict", rights.RECORD_CHANGED)
    stored = "SELECT account_id, confirmed_at, proof_account, proof_sig FROM hub.github_account"
    assert acts.desk.rows(stored) == [(ACCOUNT, None, None, None)]


def test_a_late_answer_takes_no_newer_proofs_place(checkpoints: Checkpoints) -> None:
    acts = Outside(checkpoints)
    late = acts.check()
    before = acts.connect_again(version=2)
    assert acts.prove(acts.ordered("close"), 303) == (200, {})
    assert reason(acts.prove(late, record=before)) == (409, "conflict", rights.RECORD_CHANGED)
    assert acts.desk.rows("SELECT account_id, proof_account, proof_sig FROM hub.github_account") == [
        (303, 303, b64u_decode(acts.record["sig"]))
    ]


def _impatient(connection: psycopg.Connection[Any], act: Callable[[], object]) -> None:
    """`act` in the open transaction of `connection`, which waits 50 ms for a lock and no longer."""
    connection.execute("SET LOCAL lock_timeout = '50ms'")
    act()


def test_a_proof_and_a_removal_at_once_leave_no_proof(checkpoints: Checkpoints) -> None:
    """Whichever commits first: a removal under way makes the answer wait and then refuses it, and a proof under way
    makes the removal wait and ends with it."""
    acts = Outside(checkpoints, proven=False)
    remove = "DELETE FROM hub.credential WHERE owner_id = %s"
    user, record, now = UUID(acts.writer.id), b64u_decode(acts.record["sig"]), acts.hub.clock()
    with acts.hub.pool.connection() as proving, acts.hub.pool.connection() as removing:
        with proving.transaction(force_rollback=True):
            rights.prove(proving, user, ACCOUNT, record, now)
            with pytest.raises(psycopg.errors.LockNotAvailable), removing.transaction():
                _impatient(removing, lambda: removing.execute(remove, (user,)))
        assert rights.proven(proving, user, record) is None  # rolled back with the block
        proving.rollback()
        with removing.transaction():
            removing.execute(remove, (user,))
            with pytest.raises(psycopg.errors.LockNotAvailable), proving.transaction():
                _impatient(proving, lambda: rights.prove(proving, user, ACCOUNT, record, now))
        with pytest.raises(HubError) as refused, proving.transaction():
            rights.prove(proving, user, ACCOUNT, record, now)
    assert refused.value.detail == {"reason": rights.RECORD_CHANGED}
    assert acts.desk.rows("SELECT proof_account FROM hub.github_account") == [(None,)]


# --- what waits is stored --------------------------------------------------------------------------------------------


def test_the_page_says_that_a_read_is_awaited_once_it_is_stored(checkpoints: Checkpoints) -> None:
    """Rule E-101. Red before: the page worked out in the request that the proof changed what waits, though no read
    was due yet. Between the proof and the job the page shows what is stored; a client that names the pull request
    again after the proof has it wait at once."""
    acts = Outside(checkpoints)
    acts.seen()
    acts.hub.clock.advance(1)
    assert acts.prove(acts.check(), 303) == (200, {})
    stored = "SELECT waiting FROM hub.person_pull"
    assert acts.page(repo=OTHER, number=PULL)[1]["outside"]["waiting"] is False
    assert (acts.desk.rows(stored), acts.read()) == ([(False,)], 0)
    assert acts.name()[1]["outside"]["waiting"] is True  # also within `AGAIN` of the read before
    assert acts.desk.rows(stored) == [(True,)]
    assert acts.read(GitHub(people=[collaborator(303, push=True)])) == 1
    assert acts.name()[1]["outside"]["waiting"] is False  # read for this account: `AGAIN` holds again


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


def test_githubs_rule_is_named_and_github_says_who_passes_it(checkpoints: Checkpoints) -> None:
    """An account on the bypass list of a ruleset needs no role `admin`, and only GitHub knows that list."""
    acts = Outside(checkpoints)
    page = acts.seen(GitHub(pull(mergeable_state="blocked"), [collaborator(push=True)]))
    assert offered(page, "merge") == (None, ["github_blocked"])
    assert reason(acts.merge()) == (409, "conflict", "conditions_changed")
    assert acts.merge("github_blocked")[0] == 200


def test_a_draft_is_marked_ready_and_what_github_did_not_say_is_named(checkpoints: Checkpoints) -> None:
    acts = Outside(checkpoints)
    page = acts.seen(GitHub(pull(draft=True, mergeable_state="draft")))
    assert offered(page, "ready") == (None, [])  # the platform keeps no review of such a repository
    assert offered(page, "merge") == (None, ["draft", outside.UNREAD_RULES])
    envelope = acts.sealed()
    assert acts.ask("ready", sealed=envelope, repo=OTHER, number=PULL)[0] == 200
    assert acts.may(str(envelope["header"]["id"]))[1]["node_id"] == NODE


def into(base: str, default: str | None = None) -> dict[str, Any]:
    """The pull request into `base` of a repository whose default branch is `default`."""
    return pull(base={"ref": base, "repo": {"private": False, "default_branch": default}})


@pytest.mark.parametrize(
    ("base", "default", "branches"),
    [
        ("main", "develop", ["main", "develop"]),
        ("main", "main", ["main", "develop"]),
        ("main", "main", ["main", "staging"]),
        ("main", "main", []),
        ("main", "main", GitHubAppError("forbidden")),
        ("main", "main", GitHubAppError("server")),
        ("main", None, ["main"]),
        ("master", "main", ["main", "master"]),
        ("staging", "staging", ["staging"]),
        ("Main", "main", ["main"]),
    ],
    ids=[
        "another default",
        "a develop",
        "a staging",
        "branches the connection may not see",
        "branches refused",
        "branches unread",
        "no default named",
        "another branch than the default",
        "staging",
        "another spelling",
    ],
)
def test_a_release_base_stays_refused(checkpoints: Checkpoints, base: str, default: Any, branches: Any) -> None:
    acts = Outside(checkpoints)
    page = acts.seen(GitHub(into(base, default), branches=branches))
    for act in ("merge", "ready", "approve", "close"):
        assert offered(page, act) == (outside.RELEASE_BASE, [])
        refused = acts.ask(act, repo=OTHER, number=PULL, base=base)
        assert reason(refused) == (409, "conflict", outside.RELEASE_BASE)


@pytest.mark.parametrize("base", ["main", "master"])
def test_a_base_the_repository_works_on_is_no_release_base(checkpoints: Checkpoints, base: str) -> None:
    """C4 of ADR-4749. Red before: `release_base`, by the name of the branch alone."""
    acts = Outside(checkpoints)
    github = GitHub(into(base, base), branches=[base])
    page = acts.seen(github)
    assert [path for path in github.asked if "/branches/" in path and "/rules/" not in path] == [
        f"/repos/{OTHERS}/branches/{name}" for name in (base, "develop", "staging")
    ]
    assert offered(page, "merge") == (None, [])
    request = acts.ordered_merge(base=base)
    answer = acts.may(request)[1]
    assert (answer["state"], answer["act"]["base"]) == ("write", base)


def test_a_throttled_read_of_the_branches_leaves_the_row_due(checkpoints: Checkpoints) -> None:
    acts = Outside(checkpoints)
    acts.name()
    assert acts.read(GitHub(into("main", "main"), branches=GitHubAppError("throttled"))) == 0
    assert acts.page(repo=OTHER, number=PULL)[1]["outside"]["waiting"] is True


def test_a_release_path_that_came_up_after_the_order_ends_it(checkpoints: Checkpoints) -> None:
    acts = Outside(checkpoints)
    acts.seen(GitHub(into("main", "main"), branches=["main"]))
    request = acts.ordered_merge(base="main")
    _older(acts)
    assert acts.may(request)[1]["reason"] == "read_awaited"
    assert acts.read(GitHub(into("main", "main"), branches=["main", "develop"])) == 1
    assert acts.may(request)[1]["reason"] == outside.RELEASE_BASE
    assert acts.desk.rows("SELECT written_at FROM hub.person_act") == [(None,)]


def test_the_working_branch_of_an_earlier_read_opens_no_other_base(checkpoints: Checkpoints) -> None:
    """The previous hub code writes a new read without the column: the name kept from before then counts for nothing."""
    acts = Outside(checkpoints)
    acts.seen(GitHub(into("main", "main"), branches=["main"]))
    acts.desk.execute("UPDATE hub.person_pull SET base = 'staging'")
    assert reason(acts.merge(base="staging")) == (409, "conflict", outside.RELEASE_BASE)


@pytest.mark.parametrize("who", ["the writer's session", "another person's agent"])
def test_a_working_branch_opens_for_nobody_else(checkpoints: Checkpoints, who: str) -> None:
    acts = Outside(checkpoints)
    acts.seen(GitHub(into("main", "main"), branches=["main"]))
    if who == "the writer's session":
        client = session_client(checkpoints, acts.writer.id)
        assert acts.merge(actor=client, request=None, node_id=NODE, base="main")[1]["error"] == "mode_needs_instruction"
    else:
        client = local_client(checkpoints, checkpoints.scene.reader.id)
        assert acts.page(client, repo=OTHER, number=PULL)[0] == 404
        assert acts.merge(actor=client, request=None, node_id=NODE, base="main")[0] == 403
    assert acts.desk.rows("SELECT count(*) FROM hub.person_act") == [(0,)]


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


def test_a_record_that_names_another_account_than_github_did_writes_nothing(checkpoints: Checkpoints) -> None:
    """The number in the record is the person's own claim: it writes nothing, and it changes nothing of what GitHub
    said."""
    acts = Outside(checkpoints)
    acts.seen()
    request = acts.ordered_merge()
    assert acts.may(request, account=303)[1]["reason"] == "account_changed"
    assert acts.page(repo=OTHER, number=PULL)[1]["right"]["account_id"] == ACCOUNT
    assert acts.may(request)[1]["state"] == "write"


# --- the write is judged from a new read -----------------------------------------------------------------------------


def _older(acts: Outside) -> None:
    acts.hub.clock.advance(outside.FRESH.total_seconds() + 1)


def test_the_write_waits_for_a_new_read(checkpoints: Checkpoints) -> None:
    acts = Outside(checkpoints)
    acts.seen()
    request = acts.ordered_merge()
    _older(acts)
    ended = {"state": "ended", "reason": "read_awaited", "act": None, "node_id": None}
    assert acts.may(request)[1] == ended
    assert acts.may(request)[1] == ended  # asked again before the read: still the same one is awaited
    assert acts.desk.rows("SELECT written_at FROM hub.person_act") == [(None,)]
    assert acts.read() == 1
    assert acts.may(request)[1]["state"] == "write"
    assert acts.may(request)[1]["reason"] == "written"


@pytest.mark.parametrize(
    ("base", "wanted"),
    [
        ("release/1", "base_mismatch"),
        ("main", "release_base"),
        ("master", "release_base"),
        ("staging", "release_base"),
        ("Staging", "release_base"),
    ],
)
def test_a_base_changed_after_the_order_is_never_written(checkpoints: Checkpoints, base: str, wanted: str) -> None:
    acts = Outside(checkpoints)
    acts.seen()
    request = acts.ordered_merge()
    _older(acts)
    assert acts.may(request)[1]["reason"] == "read_awaited"
    assert acts.read(GitHub(pull(base={"ref": base, "repo": {"private": False}}))) == 1
    assert acts.may(request)[1]["reason"] == wanted
    assert acts.desk.rows("SELECT written_at FROM hub.person_act") == [(None,)]


def test_a_new_read_that_fails_writes_nothing(checkpoints: Checkpoints) -> None:
    acts = Outside(checkpoints)
    acts.seen()
    request = acts.ordered_merge()
    _older(acts)
    acts.may(request)
    assert acts.read(GitHub(GitHubAppError("server"))) == 1
    assert acts.may(request)[1]["reason"] == "pull_unknown"


def test_a_kept_repository_awaits_no_read(checkpoints: Checkpoints) -> None:
    acts = Acts(checkpoints)
    request = acts.ordered("merge")
    acts.hub.clock.advance(outside.FRESH.total_seconds() + 1)
    assert acts.may(request)[1]["state"] == "write"


# --- the merge method ------------------------------------------------------------------------------------------------


SQUASH_ONLY = [{"type": "pull_request", "parameters": {"allowed_merge_methods": ["squash"]}}]
"""A rule of the base: it excludes every other method, for everybody who may not pass it."""
QUEUE = [{"type": "merge_queue"}]
"""A rule of the base that takes every direct merge."""


@pytest.mark.parametrize(
    ("settings", "rules", "allowed", "chosen", "ruled"),
    [
        (SETTINGS, [], ["merge", "squash"], "merge", []),
        ({**SETTINGS, "allow_merge_commit": False}, [], ["squash"], "squash", []),
        (dict.fromkeys(SETTINGS, False) | {"allow_rebase_merge": True}, [], ["rebase"], "rebase", []),
        (SETTINGS, SQUASH_ONLY, ["merge", "squash"], "squash", ["merge"]),
        (SETTINGS, QUEUE, ["merge", "squash"], "merge", ["merge", "squash"]),
        (SETTINGS, GitHubAppError("server"), ["merge", "squash"], "merge", ["merge", "squash"]),
        ({}, SQUASH_ONLY, ["merge", "squash", "rebase"], "squash", ["merge", "rebase"]),
        ({}, QUEUE, ["merge", "squash", "rebase"], "merge", ["merge", "squash", "rebase"]),
        ({}, [*SQUASH_ONLY, *QUEUE], ["merge", "squash", "rebase"], "merge", ["merge", "squash", "rebase"]),
        ({}, GitHubAppError("server"), None, None, []),
        ({}, [], None, None, []),
        (dict.fromkeys(SETTINGS, False), [], None, None, []),
    ],
    ids=[
        "the hub's order",
        "squash alone",
        "rebase alone",
        "a rule of the base",
        "a merge queue",
        "rules that did not read",
        "a rule without settings",
        "a merge queue without settings",
        "a rule and a merge queue without settings",
        "unread rules without settings",
        "not said",
        "none",
    ],
)
def test_the_methods_github_allows_are_read_with_the_pull_request(
    checkpoints: Checkpoints, settings: Any, rules: Any, *, allowed: Any, chosen: Any, ruled: Any
) -> None:
    read = Outside(checkpoints).seen(GitHub(settings=settings, rules=rules))["outside"]
    assert (read["methods"], read["method"], read["ruled"]) == (allowed, chosen, ruled)


@pytest.mark.parametrize(
    "rules",
    [SQUASH_ONLY, QUEUE, GitHubAppError("server")],
    ids=["a rule", "a merge queue", "unread rules"],
)
def test_a_method_only_a_rule_excludes_is_a_condition_github_judges(checkpoints: Checkpoints, rules: Any) -> None:
    """Rule E-102: who may pass the rule merges with such a method on github.com. Red before: `method_not_allowed`."""
    acts = Outside(checkpoints)
    acts.seen(GitHub(rules=rules))
    status, body = acts.merge(method="merge")
    assert (status, body["detail"]) == (
        409,
        {"reason": "conditions_changed", "open_conditions": [store.METHOD_RULED]},
    )
    request = acts.ordered_merge(store.METHOD_RULED, method="merge")
    assert acts.may(request)[1]["act"]["method"] == "merge"
    # the settings stay a refusal: GitHub takes such a method from nobody
    assert reason(acts.merge(store.METHOD_RULED, method="rebase")) == (409, "conflict", store.METHOD_REFUSED)


@pytest.mark.parametrize("rules", [SQUASH_ONLY, GitHubAppError("server")], ids=["a rule", "unread rules"])
def test_a_rule_that_came_up_after_the_order_ends_it(checkpoints: Checkpoints, rules: Any) -> None:
    """So do rules that do not read in the new read right before the write: nobody knows what they say."""
    acts = Outside(checkpoints)
    acts.seen()
    request = acts.ordered_merge(method="merge")
    acts.hub.clock.advance(outside.AGAIN.total_seconds() + 1)
    acts.seen(GitHub(rules=rules))
    assert acts.may(request)[1]["reason"] == "conditions_changed"
    assert acts.desk.rows("SELECT written_at FROM hub.person_act") == [(None,)]


def test_a_merge_queue_is_a_condition_also_while_github_hides_the_settings(checkpoints: Checkpoints) -> None:
    """In the order and in the new read right before the write. Red before: with the settings hidden the queue was lost,
    and the merge had no condition the person passed over."""
    acts = Outside(checkpoints)
    acts.seen(GitHub(settings={}))
    request = acts.ordered_merge(method="squash")
    acts.hub.clock.advance(outside.AGAIN.total_seconds() + 1)
    acts.seen(GitHub(settings={}, rules=QUEUE))
    assert acts.may(request)[1]["reason"] == "conditions_changed"
    assert acts.desk.rows("SELECT written_at FROM hub.person_act") == [(None,)]
    for method in ("merge", "squash", "rebase"):
        status, body = acts.merge(method=method)
        assert (status, body["detail"]) == (
            409,
            {"reason": "conditions_changed", "open_conditions": [store.METHOD_RULED]},
        )
    request = acts.ordered_merge(store.METHOD_RULED, method="squash")
    _older(acts)
    assert acts.may(request)[1]["reason"] == "read_awaited"
    assert acts.read(GitHub(settings={}, rules=QUEUE)) == 1
    assert acts.may(request)[1]["act"]["method"] == "squash"


def test_a_method_github_does_not_allow_is_refused_with_the_ones_it_does(checkpoints: Checkpoints) -> None:
    acts = Outside(checkpoints)
    acts.seen()
    status, body = acts.merge(method="rebase")
    assert (status, body["detail"]) == (
        409,
        {"reason": "method_not_allowed", "allowed_methods": ["merge", "squash"]},
    )
    request = acts.ordered_merge(method="squash")
    acts.hub.clock.advance(outside.AGAIN.total_seconds() + 1)
    acts.seen(GitHub(settings={**SETTINGS, "allow_squash_merge": False}))
    assert acts.may(request)[1]["reason"] == "method_not_allowed"


def test_while_github_does_not_say_the_methods_it_judges_the_one_named(checkpoints: Checkpoints) -> None:
    acts = Outside(checkpoints)
    acts.seen(GitHub(settings={}))
    assert acts.merge(method="rebase")[0] == 200


# --- a re-run where the hub knows no run -----------------------------------------------------------------------------


@pytest.mark.parametrize("failed_only", [True, None])
def test_a_rerun_in_a_repository_the_hub_does_not_keep(checkpoints: Checkpoints, failed_only: Any) -> None:
    """The person names the run, and GitHub judges run and right at the write: the hub reads neither, so its answer is
    the same for a repository that does not exist."""
    acts = Acts(checkpoints)
    for repo in (OTHER, "DFXswiss/no-such-repository"):
        status, body = acts.ask("rerun", repo=repo, run_id=99, failed_only=failed_only)
        assert (status, body["detail"]) == (
            409,
            {"reason": "conditions_changed", "open_conditions": [store.RUN_UNREAD]},
        )
    request = acts.ordered("rerun", store.RUN_UNREAD, repo=OTHER, run_id=99, failed_only=failed_only)
    answer = acts.may(request)[1]
    assert (answer["state"], answer["act"]["repo"], answer["act"]["run_id"]) == ("write", OTHERS, 99)
    assert answer["act"].get("failed_only") == failed_only
    assert acts.desk.rows("SELECT repo, role, passed_over FROM hub.person_act") == [(OTHERS, None, [store.RUN_UNREAD])]
    assert acts.may(request)[1]["reason"] == "written"


def test_such_a_rerun_needs_a_named_account_and_a_start_stays_with_kept_repositories(checkpoints: Checkpoints) -> None:
    acts = Acts(checkpoints, role=None)
    assert reason(acts.ask("rerun", store.RUN_UNREAD, repo=OTHER, run_id=99)) == (409, "conflict", "account_unknown")
    named(checkpoints, acts.writer.id)
    sent = acts.ask("dispatch", repo=OTHER, workflow="ci.yaml", branch="develop")
    assert sent == (404, {"error": "not_found"})
    assert acts.desk.rows("SELECT count(*) FROM hub.person_act") == [(0,)]


# --- one act of the person -------------------------------------------------------------------------------------------


def test_the_person_alone_reads_what_came_of_their_act(checkpoints: Checkpoints) -> None:
    acts = Acts(checkpoints)
    request = acts.ordered("rerun", store.RUN_UNREAD, repo=OTHER, run_id=99)
    [(ident,)] = acts.desk.rows("SELECT id FROM hub.person_act")
    path = f"/v1/orgs/{acts.org}/person-acts/{ident}"
    shown = acts.writer.browser.get(path).json()["act"]
    assert (shown["id"], shown["act"], shown["state"], shown["role"]) == (str(ident), "rerun", "waiting", None)
    acts.may(request)
    assert acts.answer(request, "act_refused") == (200, {})
    assert acts.writer.browser.get(path).json()["act"]["outcome"] == "act_refused"
    assert checkpoints.scene.reader.browser.get(path).status_code == 404
    assert acts.writer.browser.get(f"{acts.path}/{UUID(int=7)}").status_code == 404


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
        "node_id": NODE,
        "account_id": ACCOUNT,
        "passed_over": [],
    }
    assert acts.desk.rows("SELECT count(*) FROM hub.person_act") == [(0,)]
    envelope = acts.sealed()
    assert confirmed(owner, ident, envelope).status_code == 200
    status, answer = acts.merge(actor=agent, request=None, node_id=NODE)
    assert (status, answer["act"]["state"]) == (200, "waiting"), answer
    assert acts.may(str(envelope["header"]["id"]))[1]["state"] == "write"
    # single use: the same request again is a new step of the person
    assert required_of(acts, agent) != ident


def required_of(acts: Outside, agent: Any, act: str = "merge", **body: Any) -> str:
    """The confirmation the hub asks for when an agent asks for the act. The hub binds it to the exact bytes of the
    body, so both requests come from `Acts.ask`."""
    named_there: dict[str, Any] = {"repo": OTHER, "number": PULL, "request": None, "node_id": NODE, **body}
    status, answer = acts.ask(act, actor=agent, **named_there)
    assert (status, answer["error"]) == (403, "confirmation_required"), answer
    return str(answer["detail"]["confirmation_id"])


def test_a_confirmation_names_the_account_and_counts_for_no_other(checkpoints: Checkpoints) -> None:
    """The person sees which of their accounts writes; one they connected since then writes nothing."""
    acts = Outside(checkpoints)
    owner = Person(acts.hub, acts.writer.id, acts.writer.browser)
    agent = local_client(checkpoints, acts.writer.id)
    acts.seen()
    status, refused = acts.merge(actor=agent, request=None, node_id=NODE, account_id=None)
    assert (status, refused["detail"]) == (400, {"pointers": ["/account_id"]})
    ident = required_of(acts, agent)
    named(checkpoints, acts.writer.id, 303, confirmed=True)
    assert confirmed(owner, ident, acts.sealed()).status_code == 200
    asked = acts.merge(actor=agent, request=None, node_id=NODE)
    assert reason(asked) == (409, "conflict", "account_changed")
    assert acts.desk.rows("SELECT count(*) FROM hub.person_act") == [(0,)]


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
        {"node_id": "PR_another"},
        {"node_id": None},
        {"account_id": 303},
    ]
    assert ident not in {required_of(acts, agent, **change) for change in changes}
    assert acts.desk.rows("SELECT count(*) FROM hub.person_act") == [(0,)]


def test_an_agent_that_names_another_node_orders_nothing(checkpoints: Checkpoints) -> None:
    """GitHub marks ready what the node ID names, so the one the person confirms and signs is the pull request's own."""
    acts = Outside(checkpoints)
    owner = Person(acts.hub, acts.writer.id, acts.writer.browser)
    agent = local_client(checkpoints, acts.writer.id)
    acts.seen(GitHub(pull(draft=True, mergeable_state="draft")))
    ident = required_of(acts, agent, "ready", node_id="PR_another")
    assert confirmed(owner, ident, acts.sealed()).status_code == 200
    asked = acts.ask("ready", actor=agent, repo=OTHER, number=PULL, node_id="PR_another", request=None)
    assert reason(asked) == (409, "conflict", "node_mismatch")
    assert acts.desk.rows("SELECT count(*) FROM hub.person_act") == [(0,)]


def test_a_request_no_identity_of_the_person_signed_is_refused(checkpoints: Checkpoints) -> None:
    acts = Outside(checkpoints)
    owner = Person(acts.hub, acts.writer.id, acts.writer.browser)
    agent = local_client(checkpoints, acts.writer.id)
    acts.seen()
    forged = {**acts.sealed(), "sig": acts.sealed()["sig"]}  # the signature of another request
    assert confirmed(owner, required_of(acts, agent), forged).status_code == 200
    status, refused = acts.merge(actor=agent, request=None, node_id=NODE)
    assert (status, refused["error"]) == (401, "signature_invalid")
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
    assert reason(acts.merge(actor=agent, request=None, node_id=NODE)) == (409, "conflict", "stale_head")
    acts.hub.clock.advance(outside.AGAIN.total_seconds() + 1)
    acts.seen()
    acts.desk.execute("UPDATE hub.passkey SET removed_at = %s WHERE removed_at IS NULL", acts.hub.clock())
    assert reason(acts.merge(actor=agent, request=None, node_id=NODE)) == (403, "forbidden", "human_only")
    assert acts.desk.rows("SELECT count(*) FROM hub.person_act") == [(0,)]


def test_an_agent_without_a_confirmation_and_a_session_order_nothing(checkpoints: Checkpoints) -> None:
    acts = Outside(checkpoints)
    acts.seen()
    assert acts.merge(request=None)[0] == 400  # the browser always brings its request
    # an account without a passkey: no confirmation is possible, so nobody signed the act
    acts.desk.execute("UPDATE hub.passkey SET removed_at = %s WHERE removed_at IS NULL", acts.hub.clock())
    agent = local_client(checkpoints, acts.writer.id)
    assert reason(acts.merge(actor=agent, request=None, node_id=NODE)) == (403, "forbidden", "human_only")
    # an agent never brings the request of its person: it signs its own (`test_agent_acts`)
    assert acts.merge(actor=agent, account_id=ACCOUNT)[0] in (401, 403)
    assert acts.merge(actor=session_client(checkpoints, acts.writer.id), request=None)[0] == 403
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

    def reached(asking: UUID, **answer: bool) -> bool | None:
        scope: Any = Reach(str(org), **answer)
        return jobs.reached(scope, asking, OTHERS)

    assert reached(org) is True
    assert reached(other) is False
    assert reached(org, reaches=False) is False
    assert reached(org, reaches=False, decides=False) is None


def test_a_read_that_began_before_the_newest_ask_leaves_it_waiting(checkpoints: Checkpoints) -> None:
    acts = Outside(checkpoints)
    acts.name()
    github = GitHub()

    def asked_again() -> None:
        acts.hub.clock.advance(outside.AGAIN.total_seconds() + 1)
        assert acts.name()[0] == 200

    github.meanwhile = asked_again
    assert acts.read(github) == 1
    shown = acts.page(repo=OTHER, number=PULL)[1]["outside"]
    assert (shown["outcome"], shown["waiting"]) == ("read", True)
    assert acts.read() == 1
    assert acts.page(repo=OTHER, number=PULL)[1]["outside"]["waiting"] is False


def test_an_account_github_lists_nowhere_has_no_right(checkpoints: Checkpoints) -> None:
    acts = Outside(checkpoints)
    named(checkpoints, acts.writer.id, 404, confirmed=True)
    page = acts.seen(GitHub(people=ADMIN))
    assert page["right"]["role"] == "none"
    assert offered(page, "merge")[0] == "right_missing"
