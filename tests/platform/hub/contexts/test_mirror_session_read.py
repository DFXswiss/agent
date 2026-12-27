"""The reads of a session's GitHub operations the hub answers from its own state (ADR-2032 S9b and S9c,
`agent_hub.ghmirror.sessionread`) on a real PostgreSQL: a pull request, its comments and its reviews as GitHub's
deliveries hold them, only to an operation of a session of the asking device; every state in which the hub may not know
the present fact - reader or mirror behind, a delivery not yet projected, a lost delivery, the session's own write -
names its reason, and the device reads GitHub as before."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import psycopg
import pytest

from agent_doubles.github import webhooks as gh
from agent_doubles.github.repos import iso
from agent_hub.crypto.encoding import format_time
from agent_hub.ghmirror import projector, sessionread
from agent_hub.pulls import device_pull
from tests.platform.hub.contexts.support import NOT_CONTRACT, error
from tests.platform.hub.contexts.test_core_pull_read import operation
from tests.platform.hub.contexts.test_core_pull_task import CoreOrg, core_org, fresh_budget, ops, pull_row, repo
from tests.platform.hub.ghmirror.support import BASE, HEAD, NEXT_HEAD, Sent, deliver, double, pull, stored
from tests.platform.hub.ghmirror.test_reviews import review, thread
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.tasks.support import audit_rows

__all__ = ["core_org", "fresh_budget", "ops"]  # the fixtures of the module they come from
Database = psycopg.Connection[Any]
NAME = "Invented-Org/Mirror"
NUMBER = 12
KINDS = ("pull", "comments", "reviews")


class Scene:
    """A core repository both witnesses hold: the reader's row of pull request 12 and the deliveries of the mirror."""

    def __init__(self, ops: Ops, writer: Database, owner: Database) -> None:
        self.ops, self.writer, self.owner, self.double = ops, writer, owner, double()
        self.client = ops.fleet.client(ops.device)
        self.task, self.session = ops.session()
        self.reads = operation(
            ops, self.task, self.session, "github.get_pull_request", state="executing", finished=None
        )
        self.lists = operation(ops, self.task, self.session, "github.list_reviews", state="executing", finished=None)
        self.now: datetime = ops.hub.clock()
        self.second = int(self.now.timestamp()) - 60
        self.repo_id = repo(ops, NAME.lower())
        pull_row(ops, self.repo_id, NUMBER, pull().title)
        self.repository(github_id=self.double.id, reader="ok", reconcile_seconds=60, reconciled_at=self.now)
        self.reader(
            head_sha=HEAD, updated_at=self.now, mergeable="clean", mergeable_head_sha=HEAD, mergeable_current=True
        )
        self.deliver(self.pull("opened"))
        self.compared(self.now)

    def compared(self, at: datetime | None, hook: str = "app:1") -> None:
        """The ledger compared the webhook with GitHub's list at `at`; None: it never did."""
        self.write(
            "INSERT INTO hub.gh_hook_health (hook, kind, created_at, updated_at, compared_at)"
            " VALUES (%s, 'app', now(), now(), %s) ON CONFLICT (hook) DO UPDATE SET compared_at = EXCLUDED.compared_at",
            hook,
            at,
        )

    def _set(self, table: str, key: str, value: object, columns: dict[str, Any]) -> None:
        named = ", ".join(f"{name} = %s" for name in columns)
        self.ops.desk.execute(f"UPDATE hub.{table} SET {named} WHERE {key} = %s", *columns.values(), value)

    def repository(self, **columns: Any) -> None:
        self._set("core_repo", "id", self.repo_id, columns)

    def reader(self, **columns: Any) -> None:
        self._set("core_pull", "repo_id", self.repo_id, columns)

    def pull(self, action: str, *, seconds: int = 0, **change: Any) -> Sent:
        payload = gh.pull_request(self.double, pull(**change), action, self.second + seconds)
        item = payload["pull_request"]
        item.update(html_url=f"https://github.com/{NAME}/pull/{NUMBER}", changed_files=3)
        return Sent("pull_request", payload)

    def comment(self, comment_id: int, body: str | None = "A comment.", action: str = "created") -> Sent:
        sent = gh.issue_comment(self.double, NUMBER, action, self.second, comment_id=comment_id, body=body, user="a")
        return Sent("issue_comment", sent)

    def deliver(self, *sent: Sent, at: datetime | None = None) -> int:
        """Store and project the deliveries; how many."""
        with self.writer.transaction():
            return len(deliver(self.writer, list(sent), at or self.now))

    def write(self, statement: str, *values: Any) -> None:
        self.owner.execute(cast(Any, statement), values)

    def path(self, kind: str = "pull", **change: Any) -> str:
        values = {"number": NUMBER, "session": self.session, "name": NAME, "after": None, "through": None, **change}
        values.setdefault("right_age", 0)
        reads = values.get("operation", self.lists if kind == "reviews" else self.reads)
        middle = f"issues/{values['number']}/comments" if kind == "comments" else f"pulls/{values['number']}"
        query = f"session={values['session']}&operation={reads}"
        page = "".join(f"&{key}={values[key]}" for key in ("after", "through", "right_age") if values[key] is not None)
        tail = "/reviews" if kind == "reviews" else ""
        return f"/v1/device/github-mirror/{values['name']}/{middle}{tail}?{query}{page}"

    def asks_for(self, change: dict[str, Any]) -> tuple[str, object]:
        return "number", change.get("number", NUMBER)

    def bind(self, operation_id: str, key: str, value: object, name: str = NAME) -> None:
        """The registration of the operation named this as what it reads."""
        target = sessionread.target(name, key, value)
        self.write("UPDATE hub.operation SET mirror_target = %s WHERE id = %s", target, operation_id)

    def read(self, kind: str = "pull", *, bound: bool = True, **change: Any) -> dict[str, Any]:
        """The hub's answer to an operation registered for exactly this question, else (`bound`) as it is."""
        if bound:
            asking = change.get("operation") or self.operation_of(kind)
            self.bind(asking, *self.asks_for(change), change.get("name", NAME))
        status, body = error(self.client.get(self.path(kind, **change)))
        assert status == 200, body
        return body

    def operation_of(self, kind: str) -> str:
        return self.lists if kind == "reviews" else self.reads

    def reason(self, kind: str = "pull", **change: Any) -> str | None:
        body = self.read(kind, **change)
        assert body["kept"] is ("reason" not in body)
        return body.get("reason")


@pytest.fixture
def scene(ops: Ops, core_org: CoreOrg, writer: Database, owner: Database) -> Scene:
    core_org(ops.scene.org)
    return Scene(ops, writer, owner)


def test_the_pull_request_is_the_one_github_sent(scene: Scene) -> None:
    title, body = pull().title, pull().body
    expected = {
        "number": NUMBER,
        "title": title,
        "body": body,
        "state": "open",
        "draft": False,
        "html_url": f"https://github.com/{NAME}/pull/{NUMBER}",
        "changed_files": 3,
        "head": {"ref": "feature", "sha": HEAD},
        "base": {"ref": "develop", "sha": BASE},
        "mergeable": True,
        "ci": "none",
    }
    answer = scene.read()
    assert answer == {"kept": True, "as_of": answer["as_of"], "pull": expected}
    assert scene.read(name=NAME.upper())["pull"] == expected  # GitHub's names are case-insensitive
    assert scene.read(operation=scene.lists)["pull"] == expected  # `github.list_reviews` reads the head
    # the reader's merge state counts only for the present head
    scene.reader(mergeable="conflict")
    assert scene.read()["pull"]["mergeable"] is False
    scene.reader(mergeable_head_sha=NEXT_HEAD)
    assert scene.read()["pull"]["mergeable"] is None
    # a change of the text alone
    scene.deliver(scene.pull("edited", seconds=1, title="A new title", body=None))
    assert scene.reason() == "not_current"  # the reader still names the old one
    scene.reader(title="A new title")
    found = scene.read()["pull"]
    assert (found["title"], found["body"]) == ("A new title", None)
    long = "t" * 400
    scene.deliver(scene.pull("edited", seconds=2, title=long))
    scene.reader(title=long[:300])  # the reader keeps no longer one
    assert scene.read()["pull"]["title"] == long
    logged = {row[2] for row in audit_rows(scene.ops.desk, "read.device.github_mirror_pull")}
    assert logged


def test_a_merged_pull_request(scene: Scene) -> None:
    scene.deliver(scene.pull("closed", seconds=2, state="merged", merged_at=scene.second + 2, closed=scene.second + 2))
    assert scene.reason() == "not_current"  # the reader still says open
    scene.reader(state="merged")
    found = scene.read()["pull"]
    assert (found["state"], found["mergeable"]) == ("closed", None)


def test_comments_oldest_first_and_only_when_complete(scene: Scene) -> None:
    assert scene.read("comments") == {"kept": True, "total": 0, "version": 0, "next": None, "comments": []}
    scene.deliver(scene.comment(902, None), scene.comment(901))
    assert scene.reason("comments") == "incomplete"  # the reader counted none
    scene.reader(comments=2)
    answer = scene.read("comments")
    created = iso(scene.second)
    assert (answer["total"], answer["next"]) == (2, None)
    assert answer["comments"] == [
        {"id": 901, "user": {"login": "a"}, "created_at": created, "body": "A comment."},
        {"id": 902, "user": {"login": "a"}, "created_at": created, "body": None},
    ]
    scene.reader(comments=3)
    assert scene.reason("comments") == "incomplete"  # one was written before the hook
    scene.deliver(scene.comment(901, action="deleted"))
    scene.reader(comments=1)
    assert [found["id"] for found in scene.read("comments")["comments"]] == [902]
    scene.write(
        "INSERT INTO hub.gh_sync_reason (id, kind, object_id, owner, repository_id, cause, seq, opened_at)"
        " SELECT gen_random_uuid(), 'comment', id, owner, repository_id, 'tie', 1, now() FROM hub.gh_comment"
        " WHERE id = 902"
    )
    assert scene.reason("comments") == "not_current"


def test_a_list_goes_page_by_page(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sessionread, "PAGE", 2)
    scene.deliver(*(scene.comment(number) for number in range(901, 906)))
    scene.reader(comments=5)
    found: list[int] = []
    pages: list[tuple[int, int, int]] = []
    after = 0
    while True:
        answer = scene.read("comments", after=after)
        found.extend(entry["id"] for entry in answer["comments"])
        pages.append((len(answer["comments"]), answer["total"], answer["version"]))
        if answer["next"] is None:
            break
        after = answer["next"]
    assert found == [901, 902, 903, 904, 905]
    assert [page[0] for page in pages] == [2, 2, 1]
    assert len({page[1:] for page in pages}) == 1
    # a page holds at least one comment, however large its delivery
    monkeypatch.setattr(sessionread, "PAGE_BYTES", 1)
    assert [entry["id"] for entry in scene.read("comments")["comments"]] == [901]
    assert scene.read("comments", after=905)["comments"] == []


def test_reviews_are_complete_from_the_opening_delivery_on(scene: Scene) -> None:
    assert scene.read("reviews")["reviews"] == []
    scene.deliver(review(scene.double, "submitted", scene.second), thread(scene.double, "resolved", (1, None)))
    answer = scene.read("reviews")
    assert answer["reviews"] == [
        {
            "id": 301,
            "user": {"login": "reviewer"},
            "state": "APPROVED",
            "commit_id": HEAD,
            "submitted_at": iso(scene.second),
            "body": "a review text no column holds",
        }
    ]
    scene.write(
        "INSERT INTO hub.gh_sync_reason (id, kind, object_id, owner, repository_id, cause, seq, opened_at)"
        " SELECT gen_random_uuid(), 'pull_review', id, owner, repository_id, 'tie', 1, now() FROM hub.gh_review"
    )
    assert scene.reason("reviews") == "not_current"


def test_reviews_of_a_pull_request_opened_before_the_hook(scene: Scene) -> None:
    pull_row(scene.ops, scene.repo_id, 13, pull().title)
    scene.reader(head_sha=HEAD, updated_at=scene.now)
    scene.deliver(scene.pull("edited", number=13))
    assert scene.reason("pull", number=13) is None
    assert scene.reason("reviews", number=13) == "incomplete"  # an earlier review may be missing


@pytest.mark.parametrize("kind", KINDS)
def test_only_an_operation_of_the_device_s_own_session_reads(scene: Scene, core_org: CoreOrg, kind: str) -> None:
    ops = scene.ops
    assert scene.reason(kind) is None
    assert scene.reason(kind, session=new_id()) == "session"
    assert scene.reason(kind, operation=new_id()) == "access"
    task, other = ops.session()
    assert scene.reason(kind, session=other) == "access"  # the operation of another session
    push = operation(ops, task, other, "github.push", state="executing", finished=None)
    assert scene.reason(kind, session=other, operation=push) == "access"  # an operation that reads nothing here
    ops.desk.execute("UPDATE hub.session SET device_id = NULL WHERE id = %s", other)
    assert scene.reason(kind, session=other) == "session"
    foreign_task, foreign = ops.session()
    reads = operation(ops, foreign_task, foreign, "github.get_pull_request", state="executing", finished=None)
    ops.desk.execute("UPDATE hub.session SET org_id = %s WHERE id = %s", new_id(), foreign)
    assert scene.reason(kind, session=foreign, operation=reads) == "scope"
    assert scene.reason(kind, name="invented-org/unknown") == "scope"
    scene.repository(coordinated=False)
    assert scene.reason(kind) == "scope"
    scene.repository(coordinated=True, unlisted_at=scene.now)
    assert scene.reason(kind) == "scope"
    core_org(new_id())
    assert scene.reason(kind) == "scope"  # a device of no workgroup of the core organization
    core_org(None)
    assert scene.reason(kind) == "scope"


@pytest.mark.parametrize("kind", KINDS)
def test_a_state_that_may_be_behind_is_not_answered(scene: Scene, kind: str) -> None:
    old = scene.now - timedelta(seconds=device_pull.FRESH_S + 1)
    assert scene.reason(kind, number=13) == "incomplete"
    scene.repository(reconciled_at=old)
    assert scene.reason(kind) is None  # the pull request itself was read just now
    scene.reader(read_at=old)
    assert scene.reason(kind) == "not_current"
    scene.repository(reconciled_at=scene.now, read_error="forbidden")
    assert scene.reason(kind) == "not_current"
    scene.repository(read_error=None)
    assert scene.reason(kind) is None
    for change in ({"state": "closed"}, {"draft": True}, {"head_sha": NEXT_HEAD}, {"base": "main"}):
        kept = {"state": "open", "draft": False, "head_sha": HEAD, "base": "develop"}
        scene.reader(**change)
        assert scene.reason(kind) == "not_current", change  # the two witnesses disagree
        scene.reader(**kept)
    # the reader saw a change whose delivery never came
    scene.reader(updated_at=scene.now + timedelta(seconds=sessionread.SLACK_S + 1))
    assert scene.reason(kind) == "not_current"
    scene.deliver(scene.comment(903), at=scene.now + timedelta(seconds=2))
    scene.reader(comments=1)
    assert scene.reason(kind) == "not_current"  # the ledger has not compared GitHub's list since
    scene.compared(scene.now + timedelta(seconds=2))
    assert scene.reason(kind) is None  # it came: a comment moves GitHub's time of the pull request too
    scene.write(
        "INSERT INTO hub.gh_sync_reason (id, kind, object_id, owner, repository_id, cause, seq, opened_at)"
        " SELECT gen_random_uuid(), 'pull', id, owner, repository_id, 'tie', 1, now() FROM hub.gh_pull"
    )
    assert scene.reason(kind) == "not_current"


@pytest.mark.parametrize("kind", KINDS)
def test_a_delivery_on_its_way_into_the_mirror(scene: Scene, monkeypatch: pytest.MonkeyPatch, kind: str) -> None:
    other = replace(scene.double, name="Other", id=99)
    foreign = Sent("pull_request", gh.pull_request(other, pull(), "opened", 1000))

    def store(sent: Sent) -> int:
        with scene.writer.transaction():
            return stored(scene.writer, sent, scene.now)

    store(foreign)
    store(Sent("push", gh.push(scene.double, "refs/heads/feature", BASE, HEAD, scene.second)))
    assert scene.reason(kind) is None  # another repository's, and an event that changes nothing of the answer
    first = store(scene.comment(904))
    assert scene.read(kind) == {"kept": False, "reason": "projecting", "through": first}
    with scene.writer.transaction():
        while projector.project_one(scene.writer, scene.now) is not None:
            pass
    scene.reader(comments=1)
    store(scene.comment(905))
    assert scene.reason(kind, through=first) is None  # all that had arrived at the first question is in the answer
    assert scene.reason(kind) == "projecting"
    monkeypatch.setattr(sessionread, "AHEAD", 1)
    assert scene.reason(kind) == "projecting"
    with scene.writer.transaction():
        while projector.project_one(scene.writer, scene.now) is not None:
            pass
    last = store(foreign)
    assert scene.read(kind)["through"] == last  # as many wait as are looked through: all of them count
    scene.write("UPDATE hub.gh_position SET rebuild_requested_at = %s WHERE name = 'projector'", scene.now)
    assert scene.reason(kind) == "not_current"


def test_a_projector_that_is_behind(scene: Scene) -> None:
    with scene.writer.transaction():
        stored(scene.writer, scene.comment(905), scene.now - timedelta(seconds=60))
    assert scene.reason() == "not_current"


def test_a_repository_the_mirror_does_not_hold(scene: Scene) -> None:
    scene.repository(github_id=98)
    assert scene.reason() == "incomplete"
    scene.repository(github_id=scene.double.id)
    assert scene.reason() is None
    scene.write(
        "INSERT INTO hub.gh_sync_reason (id, kind, object_id, repository_id, cause, seq, opened_at)"
        " VALUES (gen_random_uuid(), 'repository', %s, %s, 'moved', 1, now())",
        scene.double.id,
        scene.double.id,
    )
    assert scene.reason() == "incomplete"
    scene.write("DELETE FROM hub.gh_sync_reason")
    scene.write("DELETE FROM hub.gh_pull")
    assert scene.reason() == "incomplete"


def test_the_text_of_an_edited_review_is_read_at_github(scene: Scene) -> None:
    sent = [review(scene.double, action, scene.second) for action in ("submitted", "edited")]
    sent[1].payload["review"]["body"] = "Another text."
    scene.deliver(sent[0])
    assert scene.reason("reviews") is None
    scene.deliver(sent[1], scene.comment(906))  # GitHub keeps the submission time, so the row stays as it is
    assert scene.reason("reviews") == "not_current"


@pytest.mark.parametrize(
    ("kind", "event"), [("pull", "pull_request"), ("comments", "issue_comment"), ("reviews", "pull_request_review")]
)
def test_a_delivery_the_hub_never_stored(scene: Scene, kind: str, event: str) -> None:
    """GitHub lists it, and a later delivery of the pull request hides it from the rule of the last change."""
    created = scene.writer.execute("SELECT created_at FROM hub.gh_pull").fetchone()
    assert created is not None
    since = created[0] if kind != "pull" else datetime.fromtimestamp(scene.second, UTC)

    def lost(
        at: datetime,
        reason: str = "failed",
        *,
        of: str | None = event,
        by: str | None = None,
        repository: int | None = None,
    ) -> None:
        scene.write(
            "INSERT INTO hub.gh_delivery_gap (hook, delivery_id, event, http_status, reason, delivered_at, listed_at,"
            " closed_at, closed_by, repository_id) VALUES ('app:1', %s, %s, 0, %s, %s, now(), CASE WHEN %s::text IS NOT"
            " NULL THEN now() END, %s, %s)",
            str(new_id()),
            of,
            reason,
            at,
            by,
            by,
            repository,
        )

    lost(since - timedelta(seconds=1))  # before the text's state, or before the pull request
    lost(scene.now, of="push")
    lost(scene.now, by="stored")
    lost(scene.now, "owner", by="settled")
    lost(scene.now, repository=scene.double.id + 1)  # of another repository
    assert scene.reason(kind) is None
    lost(scene.now, by="expired")
    assert scene.reason(kind) == "incomplete"
    scene.write("DELETE FROM hub.gh_delivery_gap WHERE closed_by = 'expired'")
    assert scene.reason(kind) is None
    # of this repository; of none GitHub's list named; of an event it did not name
    for of, repository in ((event, scene.double.id), (event, None), (None, scene.double.id), (None, None)):
        lost(since, of=of, repository=repository)
        assert scene.reason(kind) == "incomplete"
        scene.write("DELETE FROM hub.gh_delivery_gap WHERE delivered_at = %s AND closed_at IS NULL", since)
        assert scene.reason(kind) is None


@pytest.mark.parametrize("kind", KINDS)
def test_a_lost_delivery_the_ledger_could_not_list_yet(scene: Scene, kind: str) -> None:
    """A review, a comment or a text lost just before the newest stored delivery of the pull request."""
    assert scene.reason(kind) is None
    scene.compared(scene.now - timedelta(seconds=1))
    assert scene.reason(kind) == "not_current"
    scene.compared(None)
    assert scene.reason(kind) == "not_current"  # nothing compares the webhooks
    scene.compared(scene.now)
    scene.compared(scene.now - timedelta(seconds=1), "app:2")
    assert scene.reason(kind) == "not_current"  # each webhook may have carried it
    scene.compared(scene.now - timedelta(days=2), "app:2")
    assert scene.reason(kind) is None  # a former webhook is compared no more


@pytest.mark.parametrize("kind", KINDS)
def test_only_with_a_recent_proof_of_the_account_s_right(scene: Scene, kind: str) -> None:
    """An account that sees the repository may not read its pull requests: GitHub's own answer is the proof."""
    assert scene.reason(kind, right_age=None) == "access"
    assert scene.reason(kind, right_age=sessionread.RIGHT_S + 1) == "access"
    assert scene.reason(kind, right_age=sessionread.RIGHT_S) is None


@pytest.mark.parametrize("kind", KINDS)
def test_only_what_the_operation_was_registered_for(scene: Scene, kind: str) -> None:
    asking = scene.operation_of(kind)
    assert scene.reason(kind, bound=False) == "access"  # an older runner names nothing
    for key, value, name in (
        ("number", 13, NAME),
        ("number", NUMBER, "Invented-Org/other"),
        ("ref", NUMBER, NAME),
        ("repository", "", NAME),
    ):
        scene.bind(asking, key, value, name)
        assert scene.reason(kind, bound=False) == "access"
    scene.bind(asking, "number", NUMBER)
    assert scene.reason(kind, bound=False) is None
    scene.write("UPDATE hub.operation SET finished_at = now(), state = 'succeeded' WHERE id = %s", asking)
    assert scene.reason(kind, bound=False) == "access"  # a finished operation reads nothing any more


def test_a_row_without_the_delivery_of_its_text(scene: Scene) -> None:
    scene.write("UPDATE hub.gh_pull SET text_seq = NULL")
    assert scene.reason() == "incomplete"
    assert scene.reason("comments") is None  # the comments need no text of the pull request


def test_the_task_s_own_write_sends_the_read_to_github(scene: Scene) -> None:
    ops = scene.ops
    operation(ops, scene.task, scene.session, "github.comment", state="succeeded", finished=-60)
    assert scene.reason() is None  # long before the reader's read
    write = operation(ops, scene.task, scene.session, "github.comment", state="executing", finished=None)
    assert scene.reason() == "written"
    ops.desk.execute("UPDATE hub.operation SET state = 'succeeded', finished_at = %s WHERE id = %s", scene.now, write)
    assert scene.reason() == "written"


@pytest.mark.parametrize(
    ("change", "status", "pointers"),
    [
        ({"session": "x"}, 400, ["/session"]),
        ({"session": "x", "operation": "y"}, 400, ["/session", "/operation"]),
        ({"number": 0}, 404, None),
        ({"number": 2147483648}, 404, None),
        ({"name": "-/Mirror"}, 404, None),
    ],
)
def test_a_malformed_question(scene: Scene, change: dict[str, Any], status: int, pointers: list[str] | None) -> None:
    for kind in KINDS:
        found = scene.client.get(scene.path(kind, **change), extensions=NOT_CONTRACT)
        assert found.status_code == status
        if pointers is not None:
            assert found.json()["detail"] == {"pointers": pointers}
    found = scene.client.get(scene.path("comments", after="01"), extensions=NOT_CONTRACT)
    assert found.status_code == 400
    for query in ({"through": "x"}, {"right_age": "-1"}):
        found = scene.client.get(scene.path(**query), extensions=NOT_CONTRACT)
        assert found.status_code == 400


def test_the_time_of_the_fact(scene: Scene) -> None:
    assert scene.read()["as_of"] == format_time(datetime.fromtimestamp(scene.second, scene.now.tzinfo))
