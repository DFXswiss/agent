"""The merge executor with the organization's scope (ADR-1778): the real `AppWriter` on a mock GitHub and a real
`github_access.Scope` - a scope GitHub has not answered yet ends nothing, a known scope ends a request outside it
`refused` (`not_found`) and no such request ever holds the places of a pass. Invented heads; no host is reached."""

from __future__ import annotations

import logging
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from agent_hub import github_access
from agent_hub.merging import beside, executor, policy
from agent_hub.merging.github_writer import AppWriter
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.merging.support import Engine, Writer, ask, grant, pull, repo_id
from tests.platform.hub.merging.test_executor import enqueued, queued, state

MERGED = "c" * 40
IN_SCOPE = "dfxswiss/agent"
OUTSIDE = "dfxswiss/app"
"""A repository of the merge mandate the installation does not reach in these tests."""


class GitHub:
    """The mock GitHub of the writer: every request recorded; a merge merges, a read says not merged yet."""

    def __init__(self) -> None:
        self.seen: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.seen.append(f"{request.method} {request.url.path}")
        if request.method == "PUT" and request.url.path.endswith("/merge"):
            return httpx.Response(200, json={"merged": True, "sha": MERGED})
        return httpx.Response(200, json={"merged": False, "head": {"sha": "x"}, "merge_commit_sha": None})


def _scope(checkpoints: Checkpoints, installed: frozenset[str] | None) -> github_access.Scope:
    """The organization's scope: it lists `IN_SCOPE`; GitHub reported `installed` (None: never answered yet)."""
    repo_id(checkpoints)  # the organization's listed core repository `dfxswiss/agent`
    scope = github_access.Scope(str(checkpoints.outbox.desk.org))
    if installed is not None:
        scope.set_installed(installed)
    with checkpoints.outbox.hub.pool.connection() as connection:
        scope.refresh(connection)
    return scope


def run(checkpoints: Checkpoints, engine: Engine, writer: Any) -> int:
    hub = checkpoints.outbox.hub
    return executor.run_pass(hub.pool, hub.clock, assessor=engine, writer=writer)


def _writer(scope: github_access.Scope, github: GitHub) -> AppWriter:
    tokens = SimpleNamespace(
        ready=lambda: True,
        organizations=lambda: frozenset({scope.org_id}),
        token=lambda repo, permissions, *, org: "ghs_synthetic",
        drop=lambda repo, permissions, token, *, org: None,
    )
    return AppWriter(tokens, access=scope.permission, transport=httpx.MockTransport(github))


def test_an_unknown_scope_ends_nothing_and_a_known_one_merges(checkpoints: Checkpoints) -> None:
    """Before GitHub has answered which repositories the installation reaches, a request is put back unwritten - no
    attempt, no write, not ended - and once the scope is known and covers it, it is merged."""
    engine = Engine()
    ident = queued(checkpoints, 301, engine)
    scope, github = _scope(checkpoints, None), GitHub()
    assert not scope.known
    writer = _writer(scope, github)
    assert run(checkpoints, engine, writer) == 1
    assert state(checkpoints, ident) == ("queued", executor.UNWRITTEN, 0, None)
    assert github.seen == []
    scope.set_installed(frozenset({IN_SCOPE}))
    checkpoints.outbox.hub.clock.advance(executor.RECHECK_SECONDS + 1)
    run(checkpoints, engine, writer)
    assert state(checkpoints, ident) == ("merged", None, 0, MERGED)
    writer.close()


def test_a_known_scope_without_the_repository_refuses_not_found(checkpoints: Checkpoints) -> None:
    engine = Engine()
    ident = queued(checkpoints, 302, engine)
    github = GitHub()
    writer = _writer(_scope(checkpoints, frozenset({"dfxswiss/other"})), github)
    run(checkpoints, engine, writer)
    assert state(checkpoints, ident) == ("refused", "not_found", 0, None)
    assert github.seen == []  # nothing asked of GitHub, no token
    writer.close()


def test_a_failed_read_of_the_installation_is_no_answer_and_is_tried_again_soon() -> None:
    answers: list[frozenset[str] | None] = [None, frozenset({IN_SCOPE})]
    now = [0.0]
    scope = github_access.Scope("0193002d-0000-7000-8000-00000000000a", lambda: answers.pop(0), clock=lambda: now[0])
    scope.refresh_installed()
    known = [scope.known]  # a failed read is no answer
    now[0] += github_access.INSTALLED_RETRY_SECONDS - 1
    scope.refresh_installed()
    assert answers == [frozenset({IN_SCOPE})]  # not before the retry time
    now[0] += 1
    scope.refresh_installed()
    known.append(scope.known)
    assert (known, answers) == ([False, True], [])


def test_a_request_of_an_account_github_did_not_answer_for_is_put_back(checkpoints: Checkpoints) -> None:
    """ADR-2842: while a further account may be missing from GitHub's answer, no request there ends for good; a request
    of an account the answer holds still does."""
    engine = Engine()
    ident = queued(checkpoints, 304, engine)
    reached = [frozenset({"another-org/site"}), frozenset({"dfxswiss/other"})]
    scope = github_access.Scope(
        str(checkpoints.outbox.desk.org), reach=lambda: (reached[0], True), clock=lambda: float(len(reached))
    )
    scope.refresh_installed()
    github = GitHub()
    writer = _writer(scope, github)
    run(checkpoints, engine, writer)
    assert state(checkpoints, ident)[0] == "queued"
    reached.pop(0)
    scope.set_installed(reached[0])
    checkpoints.outbox.hub.clock.advance(executor.RECHECK_SECONDS + 1)
    run(checkpoints, engine, writer)
    assert state(checkpoints, ident)[:2] == ("refused", "not_found")
    assert github.seen == []
    writer.close()


def _out_of_scope(checkpoints: Checkpoints, idents: list[str]) -> None:
    """Move requests to a repository the installation does not reach (the mandate's `dfxswiss/app`)."""
    for ident in idents:
        checkpoints.outbox.desk.execute("UPDATE hub.merge_request SET repo = %s WHERE id = %s", OUTSIDE, ident)


def test_an_enqueued_request_outside_the_scope_waits_while_unknown_and_is_ended_once_known(
    checkpoints: Checkpoints, caplog: pytest.LogCaptureFixture
) -> None:
    """A request in the merge queue whose repository leaves the scope: while the scope is unknown a look changes
    nothing and raises nothing (it moves behind the others); once known, the look ends it `refused` (`not_found`)."""
    engine = Engine()
    ident = enqueued(checkpoints, 303, engine, Writer())
    _out_of_scope(checkpoints, [ident])
    github = GitHub()
    unknown = _writer(_scope(checkpoints, None), github)
    with caplog.at_level(logging.ERROR, logger="agent_hub.merging"):
        run(checkpoints, engine, unknown)
    assert state(checkpoints, ident)[:2] == ("queued", "enqueued")
    assert "merging.execute request failed" not in caplog.text
    [(looked,)] = checkpoints.outbox.desk.rows("SELECT looked_at FROM hub.merge_request WHERE id = %s", ident)
    assert looked == checkpoints.outbox.hub.clock()  # moved behind the others
    checkpoints.outbox.hub.clock.advance(executor.RECHECK_SECONDS + 1)
    known = _writer(_scope(checkpoints, frozenset({IN_SCOPE})), github)
    with caplog.at_level(logging.ERROR, logger="agent_hub.merging"):
        run(checkpoints, engine, known)
    assert state(checkpoints, ident)[:2] == ("refused", "not_found")
    [(enqueued_at,)] = checkpoints.outbox.desk.rows("SELECT enqueued_at FROM hub.merge_request WHERE id = %s", ident)
    assert enqueued_at is None
    assert "merging.execute request failed" not in caplog.text
    assert github.seen == []
    unknown.close()
    known.close()


def test_bases_full_of_out_of_scope_requests_never_starve_a_valid_base(
    checkpoints: Checkpoints, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`BASES_PER_PASS` bases each hold an enqueued request outside the known scope, all looked at before the one
    valid request was made, so they take every place of the first pass: that pass ends each of them `refused`
    (`not_found`) without an exception, and the valid request is merged by the next pass. Each pass reads the due bases
    once here; that a woken pass reads them again is for `test_beside`."""
    monkeypatch.setattr(beside, "PASS_SECONDS", 0.0)
    engine, fake = Engine(), Writer(answer="enqueued")
    policy.configure(assessor=engine)  # the requests are pinned to the engine's version
    person = checkpoints.scene.writer
    stuck: list[str] = []
    for index in range(executor.BASES_PER_PASS):
        base, number = f"rel-{index}", 400 + index
        assert grant(checkpoints, person.id, base=base)[0] == 200
        pull(checkpoints, number, base=base)
        status, body = ask(checkpoints, person, number, base=base)
        assert status == 200, body
        stuck.append(str(body["id"]))
    run(checkpoints, engine, fake)  # every base enqueues its request
    assert {state(checkpoints, ident)[:2] for ident in stuck} == {("queued", "enqueued")}
    _out_of_scope(checkpoints, stuck)
    checkpoints.outbox.hub.clock.advance(executor.RECHECK_SECONDS + 1)
    assert grant(checkpoints, person.id)[0] == 200  # the valid request's base, `develop`
    valid = queued(checkpoints, 499, engine)  # made after their looks: it ranks behind every one of them
    github = GitHub()
    writer = _writer(_scope(checkpoints, frozenset({IN_SCOPE})), github)
    with caplog.at_level(logging.ERROR, logger="agent_hub.merging"):
        run(checkpoints, engine, writer)
        assert {state(checkpoints, ident)[:2] for ident in stuck} == {("refused", "not_found")}
        assert state(checkpoints, valid)[0] == "queued"  # the pass's places went to the stuck bases
        run(checkpoints, engine, writer)
    assert state(checkpoints, valid) == ("merged", None, 0, MERGED)
    assert "merging.execute request failed" not in caplog.text
    assert [entry for entry in github.seen if entry.startswith("PUT")] == ["PUT /repos/dfxswiss/agent/pulls/499/merge"]
    writer.close()
