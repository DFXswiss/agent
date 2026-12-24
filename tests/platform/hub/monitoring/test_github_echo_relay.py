"""U-HUB-github-echo (ADR-2032 package S1b): the echo of the hub's own writes through the real path.

A write leaves through a client of an exit (`agent_hub.github_calls.counted`, sync and async, to `httpx.MockTransport`
as GitHub); its delivery is signed by the webhook double, stored by `POST /v1/github/webhooks` and handed on by the
job `webhooks.relay` (`relay.drain`, as the job runs it). The rules themselves are tested without a hub in
`tests/platform/hub/test_github_echo.py`.
"""

from __future__ import annotations

import asyncio
from typing import Any

import httpx
import psycopg
import pytest

from agent_doubles.github import webhooks as gh
from agent_doubles.github.repos import Pull
from agent_hub import github_calls, github_echo
from agent_hub.db.pool import transaction
from agent_hub.pulls import handoff
from agent_hub.storage import textfile
from agent_hub.webhooks import relay, store
from tests.platform.hub.monitoring.support import Watch
from tests.platform.hub.monitoring.test_fleet import admin
from tests.platform.hub.monitoring.test_github_webhooks import create, post, relayed, repo, secret_of, send

API = "https://api.github.test"


def answering(request: httpx.Request) -> httpx.Response:
    return httpx.Response(201 if request.method == "POST" else 200, json={"id": 1})


def client() -> httpx.Client:
    return github_calls.counted(
        httpx.Client(base_url=API, transport=httpx.MockTransport(answering)),
        github_calls.DFX_APP,
        calls=github_calls.Calls(),
    )


def switched_on(watch: Watch) -> dict[str, Any]:
    """A hook of `dfx-org`, the echo on (the relay reads the switch of the test feature file, which has every feature
    on) and on the hub's clock, which stands still until the test advances it."""
    hook = create(admin(watch), watch=watch)
    relayed(watch)
    assert github_echo.ECHO.on
    github_echo.ECHO.clock = watch.hub.clock
    return hook


def pushed(watch: Watch, hook: dict[str, Any]) -> None:
    """A delivery of the hook's owner, relayed: the owner counts as hooked from now on."""
    delivery = gh.deliver("push", gh.push(repo(), "refs/heads/other", "0" * 40, "1" * 40, 0), secret_of(hook))
    assert send(watch, delivery).status_code == 200


def test_a_write_and_its_delivery_are_matched_after_the_relay_s_commit(watch: Watch, tmp_path: Any) -> None:
    hook = switched_on(watch)
    with client() as writer:
        assert writer.post("/repos/DFX-Org/Agent/issues/12/comments", json={"body": "x"}).status_code == 201
        assert writer.get("/repos/DFX-Org/Agent/pulls/12").status_code == 200  # a read is no write
        assert writer.put("/repos/DFX-Org/Agent/pulls/12/merge").status_code == 200
    assert github_echo.ECHO.open_count() == 2
    watch.hub.clock.advance(3)
    comment = gh.deliver("issue_comment", gh.issue_comment(repo(), 12, "created", 0), secret_of(hook))
    assert post(watch, comment).status_code == 200
    assert github_echo.ECHO.writes() == {}  # stored, but nothing uses a delivery before the relay hands it on
    watch.hub.clock.advance(70)
    assert relayed(watch) == 1
    # measured from the time the route stored it, not from the relay's pass
    assert github_echo.ECHO.writes() == {("dfx_app", "comment", "echoed"): 1}
    merged = Pull(12, 1200, "t", None, "feature", "main", False, "merged", "octocat", 0)
    closed = gh.deliver("pull_request", gh.pull_request(repo(), merged, "closed", 0, "x"), secret_of(hook))
    assert send(watch, closed).status_code == 200
    assert github_echo.ECHO.writes() == {("dfx_app", "comment", "echoed"): 1, ("dfx_app", "merge", "late"): 1}
    with watch.hub.pool.connection() as connection:
        text = textfile.write(connection, tmp_path, watch.now().timestamp()).read_text(encoding="utf-8")
    assert 'agent_hub_github_echo_writes_total{exit="dfx_app",family="comment",outcome="echoed"} 1' in text
    assert 'agent_hub_github_echo_seconds_bucket{family="comment",le="5"} 1' in text
    assert 'agent_hub_github_echo_seconds_count{family="merge"} 1' in text
    assert "agent_hub_github_echo_open 0" in text


def test_an_async_client_s_write_is_recorded_too(watch: Watch) -> None:
    switched_on(watch)

    async def write() -> int:
        async with github_calls.counted(
            httpx.AsyncClient(base_url=API, transport=httpx.MockTransport(answering)), github_calls.MERGE_WRITER
        ) as writer:
            return (await writer.post("/repos/DFX-Org/Agent/statuses/" + "a" * 40, json={})).status_code

    assert asyncio.run(write()) == 201
    assert github_echo.ECHO.open_count() == 1


def test_a_write_without_its_echo_is_missing_after_its_window(watch: Watch) -> None:
    pushed(watch, switched_on(watch))
    with client() as writer:
        writer.post("/repos/DFX-Org/Agent/issues/12/labels", json={"labels": ["x"]})
        writer.post("/repos/Elsewhere/Thing/issues/1/comments", json={"body": "x"})
    watch.hub.clock.advance(61)
    assert relayed(watch) == 0  # caught up: the frontier is the pass's time
    assert github_echo.ECHO.writes() == {}
    watch.hub.clock.advance(240)
    relayed(watch)
    # the hook's owner sent a delivery earlier, the other owner none
    assert github_echo.ECHO.writes() == {("dfx_app", "labels", "missing"): 1, ("dfx_app", "comment", "unhooked"): 1}


def test_a_relay_that_finds_another_at_work_decides_nothing(watch: Watch) -> None:
    pushed(watch, switched_on(watch))
    with client() as writer:
        writer.post("/repos/DFX-Org/Agent/issues/12/comments", json={"body": "x"})
    watch.hub.clock.advance(400)
    with transaction(watch.hub.pool) as holder:
        assert store.relay_lock(holder)
        assert relayed(watch) == 0
        assert github_echo.ECHO.writes() == {}  # another relay may still hand the echo on
    relayed(watch)
    assert github_echo.ECHO.writes() == {("dfx_app", "comment", "missing"): 1}


READY = "mutation($id: ID!) { markPullRequestReadyForReview(input: {pullRequestId: $id}) { clientMutationId } }"


@pytest.mark.parametrize(("answer", "recorded"), [(b'{"errors":[{"message":"no"}]}', 0), (b'{"data":{}}', 1)])
def test_a_streamed_answer_counts_once_its_caller_read_it_and_reaches_the_caller_unchanged(
    watch: Watch, answer: bytes, recorded: int
) -> None:
    """A client that streams its answer (as `DfxAppProvider._exchange` and the reader App do): the write waits until
    the caller read the body and hands it over; a mutation GitHub refused with `errors` changed nothing."""
    switched_on(watch)
    transport = httpx.MockTransport(lambda _request: httpx.Response(200, stream=httpx.ByteStream(answer)))
    with (
        github_calls.counted(
            httpx.Client(base_url=API, transport=transport), github_calls.DFX_APP, calls=github_calls.Calls()
        ) as writer,
        writer.stream("POST", "/graphql", json={"query": READY, "variables": {"id": "PR_1200"}}) as streamed,
    ):
        assert github_echo.ECHO.open_count() == 0  # nothing read, nothing known
        read = streamed.read()
        github_echo.ECHO.read(streamed, read)
    assert read == answer
    assert github_echo.ECHO.open_count() == recorded


def test_another_relay_s_deliveries_make_the_writes_before_them_unseen(watch: Watch) -> None:
    """A second hub process relays a delivery this one never sees: the next `seq` this one relays does not follow its
    last, so a write sent before it is `unseen`, not `missing` (the echo may have been the delivery it missed)."""
    hook = switched_on(watch)
    pushed(watch, hook)
    with client() as writer:
        writer.post("/repos/DFX-Org/Agent/issues/12/comments", json={"body": "x"})
    comment = gh.deliver("issue_comment", gh.issue_comment(repo(), 12, "created", 0), secret_of(hook))
    assert post(watch, comment).status_code == 200
    with transaction(watch.hub.pool) as other:  # the other process's relay hands it on; this echo sees nothing
        step = relay.relay_one(other, watch.hub.clock())
        assert isinstance(step, relay.Step)
        assert step is not relay.BUSY
    watch.hub.clock.advance(2)
    pushed(watch, hook)
    assert github_echo.ECHO.writes() == {("dfx_app", "comment", "unseen"): 1}


def test_another_relay_s_delivery_before_a_pass_that_relays_nothing_makes_the_write_unseen(watch: Watch) -> None:
    """Review 1's probe: the other process relays the echo and this process's next pass finds nothing more; the
    position its one read found is past the last `seq` it relayed, so the write is `unseen`, never `missing`."""
    hook = switched_on(watch)
    pushed(watch, hook)
    with client() as writer:
        writer.post("/repos/DFX-Org/Agent/issues/12/comments", json={"body": "x"})
    comment = gh.deliver("issue_comment", gh.issue_comment(repo(), 12, "created", 0), secret_of(hook))
    assert post(watch, comment).status_code == 200
    with transaction(watch.hub.pool) as other:
        assert isinstance(relay.relay_one(other, watch.hub.clock()), relay.Step)
    watch.hub.clock.advance(400)
    assert relayed(watch) == 0
    assert github_echo.ECHO.writes() == {("dfx_app", "comment", "unseen"): 1}
    with transaction(watch.hub.pool) as connection:  # nothing waits: the position it read
        assert relay.relay_one(connection, watch.hub.clock()) == relay.Idle(2)


def test_without_its_position_row_the_relay_is_idle_at_zero_and_the_echo_decides_nothing(
    watch: Watch, owner: psycopg.Connection[Any]
) -> None:
    """The migration writes the relay's one position row; a database without it hands nothing on (`Idle(0)`), and a
    position below the echo's last `seq` is no other process's work."""
    hook = switched_on(watch)
    pushed(watch, hook)
    with client() as writer:
        writer.post("/repos/DFX-Org/Agent/issues/12/comments", json={"body": "x"})
    owner.execute("DELETE FROM hub.github_delivery_relay")  # the writer may not delete it; its owner may
    with transaction(watch.hub.pool) as connection:
        assert relay.relay_one(connection, watch.hub.clock()) == relay.Idle(0)
    watch.hub.clock.advance(61)
    assert relayed(watch) == 0
    assert (github_echo.ECHO.writes(), github_echo.ECHO.open_count()) == ({}, 1)


def failing(stage: str, done: list[str] | None = None) -> Any:
    def call(*_args: Any) -> Any:
        if done is not None:
            done.append(stage)
        raise RuntimeError(stage)

    return call


@pytest.mark.parametrize("stage", ["switch", "arrived", "judge"])
def test_a_failure_of_the_echo_never_holds_the_relay(watch: Watch, monkeypatch: pytest.MonkeyPatch, stage: str) -> None:
    hook = switched_on(watch)
    done: list[str] = []
    enqueue = handoff.enqueue

    def enqueued(reads: Any) -> None:
        done.append("enqueue")
        enqueue(reads)

    monkeypatch.setattr(handoff, "enqueue", enqueued)
    monkeypatch.setattr(github_echo.ECHO, stage, failing(stage, done))
    comment = gh.deliver("issue_comment", gh.issue_comment(repo(), 12, "created", 0), secret_of(hook))
    assert send(watch, comment).status_code == 200  # relayed, the position moved and the reads went to the queue
    assert relayed(watch) == 0
    # the reads go to the queue before the echo takes the step; the pass's switch and end come before and after
    assert (
        done
        == {
            "switch": ["switch", "enqueue", "switch"],
            "arrived": ["enqueue", "arrived"],
            "judge": ["enqueue", "judge", "judge"],
        }[stage]
    )
    assert watch.desk.rows("SELECT seq FROM hub.github_delivery_relay") == [(1,)]
    # each pass failed once at its switch and its end, the one delivery once at its hand-over
    failures = {"switch": 2, "arrived": 1, "judge": 2}[stage]
    assert f'agent_hub_github_echo_failures_total{{stage="{stage}"}} {failures}' in github_echo.ECHO.lines()


def test_a_failure_building_the_arrival_is_counted_and_the_step_goes_on(
    watch: Watch, monkeypatch: pytest.MonkeyPatch
) -> None:
    hook = switched_on(watch)
    monkeypatch.setattr(github_echo, "arrival_of", failing("arrival"))
    comment = gh.deliver("issue_comment", gh.issue_comment(repo(), 12, "created", 0), secret_of(hook))
    assert send(watch, comment).status_code == 200
    assert watch.desk.rows("SELECT seq FROM hub.github_delivery_relay") == [(1,)]
    assert 'agent_hub_github_echo_failures_total{stage="arrival"} 1' in github_echo.ECHO.lines()


def test_off_the_relay_hands_nothing_to_the_echo(watch: Watch, monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> None:
    hook = switched_on(watch)
    with client() as writer:
        writer.post("/repos/DFX-Org/Agent/issues/12/comments", json={"body": "x"})
    monkeypatch.setattr(relay, "GITHUB_WRITE_ECHO", "no_such_feature")  # an unknown feature is off

    built: list[str] = []
    monkeypatch.setattr(github_echo, "arrival_of", failing("arrival", built))
    comment = gh.deliver("issue_comment", gh.issue_comment(repo(), 12, "created", 0), secret_of(hook))
    assert send(watch, comment).status_code == 200
    assert built == []  # the relay builds no arrival for the echo while it is off
    assert (github_echo.ECHO.on, github_echo.ECHO.open_count(), github_echo.ECHO.writes()) == (False, 0, {})
    with client() as writer:  # nothing is recorded while it is off
        writer.post("/repos/DFX-Org/Agent/issues/12/comments", json={"body": "x"})
    assert github_echo.ECHO.open_count() == 0
    with watch.hub.pool.connection() as connection:
        text = textfile.write(connection, tmp_path, watch.now().timestamp()).read_text(encoding="utf-8")
    assert "agent_hub_github_echo" not in text
