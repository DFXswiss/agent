"""The reader's queries and the parsing of GitHub's answers (ADR-1137 section 3; `agent_hub.pulls.graphql`).

Every field the reader reads is checked: a missing field or one of another type than GitHub documents is
`AnswerInvalid`, never a wrong value in the hub's tables.
"""

from __future__ import annotations

import copy
from collections.abc import Iterator, Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from functools import cache
from itertools import product
from typing import Any
from uuid import UUID

import pytest

from agent_hub.pulls import derive, graphql, reader, store
from agent_hub.pulls.github_app import GraphQLAnswer, GraphQLIssue
from agent_hub.pulls.graphql import AnswerInvalid, Check
from agent_hub.pulls.queue import Key
from tests.platform.hub.pulls.github_double import FakePull, actor, check_run, comment, status

SHA = "4c1f0e6a9b2d3c5e7f8091a2b3c4d5e6f7a8b9c0"
AT = datetime(2026, 11, 21, 11, 0, tzinfo=UTC)


def full_node(**change: Any) -> dict[str, Any]:
    pull = FakePull(5, SHA, contexts=[check_run("lint", 1)], comments=[comment(1, "hi")])
    node = pull.listed()
    node.update(
        {
            "baseRefOid": "b" * 40,
            "merged": False,
            "mergedAt": None,
            "closedAt": None,
            "changedFiles": 2,
            "mergedBy": None,
            "allComments": {"pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": pull.comments},
            "head": {
                "nodes": [
                    {
                        "commit": {
                            "oid": SHA,
                            "statusCheckRollup": {
                                "contexts": {
                                    "pageInfo": {"hasNextPage": True, "endCursor": "1"},
                                    "nodes": pull.contexts,
                                }
                            },
                        }
                    }
                ]
            },
        }
    )
    node.update(change)
    return node


def test_the_queries_ask_the_rate_limit_and_the_listed_branches() -> None:
    query = graphql.reconcile_query(2)
    assert "rateLimit { remaining resetAt }" in query
    assert "$branch0: String!, $branch1: String!" in query
    assert "branch1: ref(qualifiedName: $branch1) @include(if: $first)" in query
    assert "branch2" not in query
    assert "$branch" not in graphql.reconcile_query(0)
    assert "rateLimit { remaining resetAt }" in graphql.PULL_QUERY
    assert graphql.variables("o", "n", number=3) == {"owner": "o", "name": "n", "number": 3}


def test_a_full_pull_request_is_parsed() -> None:
    pull = graphql.parse_pull(full_node(mergedBy=actor("dev-four"), author={"__typename": "User", "login": ""}))
    assert (pull.number, pull.state, pull.author, pull.merged_by, pull.head_sha) == (
        5,
        "open",
        "ghost",
        "dev-four",
        SHA,
    )
    assert pull.comments[0].comment_id == 1
    assert pull.checks_cursor == "1"
    assert pull.comments_cursor is None
    assert graphql.parse_pull(full_node(state="MERGED", merged=True)).state == "merged"
    # GitHub's count of the files of the diff against the merge base (ADR-1417 addendum of 2026-12-22)
    assert (
        graphql.parse_pull(full_node()).changed_files,
        graphql.parse_pull(full_node(changedFiles=0)).changed_files,
    ) == (
        2,
        0,
    )
    assert "changedFiles" in graphql.PULL_QUERY
    with pytest.raises(AnswerInvalid):
        graphql.parse_pull(without("changedFiles"))
    assert graphql.parse_pull(full_node(state="CLOSED")).state == "closed"
    long = graphql.parse_pull(full_node(title="t" * 400, labels={"nodes": [{"name": "é" * 300}]}))
    assert len(long.title) == 300
    assert len(long.labels[0].encode()) <= 255
    # pages of comments and checks that GitHub answers as null
    bare = graphql.parse_pull(full_node(allComments=None, head=None))
    assert (bare.comments, bare.checks, bare.comments_cursor, bare.checks_cursor) == ((), (), None, None)
    assert graphql.parse_pull(full_node(head={"nodes": []})).checks == ()
    assert (
        graphql.parse_pull(full_node(head={"nodes": [{"commit": {"oid": SHA, "statusCheckRollup": None}}]})).checks
        == ()
    )
    # a comment of a deleted account, and one without a body
    node = full_node()
    node["allComments"]["nodes"] = [comment(2, "x", author=None) | {"body": None}]
    assert graphql.parse_pull(node).comments[0].author == "ghost"
    assert graphql.parse_pull(node).comments[0].body == ""


def test_a_count_is_kept_only_once_github_computed_the_head_s_merge_state() -> None:
    """Review 1 of #2149 on 123f23a: GitHub computes the diff of a new head asynchronously and may answer its count as
    0 until then. A count is kept only from an answer with the merge state of that head (`MERGEABLE`,
    `CONFLICTING`); an answer with `UNKNOWN` keeps the row's earlier count, so the coordinator reads the new head as not
    counted yet (`Facts.change_read` false) and waits at most `CARRY_WAIT`."""
    old = "c" * 40
    before = {"changed_files": 4, "changed_files_head": old}
    for state in ("MERGEABLE", "CONFLICTING"):
        computed = graphql.parse_pull(full_node(changedFiles=0, mergeable=state))
        assert store.changed_files_of(computed, before) == {"changed_files": 0, "changed_files_head": SHA}
    pending = graphql.parse_pull(full_node(changedFiles=0, mergeable="UNKNOWN"))
    assert store.changed_files_of(pending, before) == before  # a stale 0 of the new head is never kept
    assert store.changed_files_of(pending, None) == {"changed_files": None, "changed_files_head": None}
    assert store.changed_files_of(replace(pending, mergeable="MERGEABLE", changed_files=None), before) == before


def without(*keys: str) -> dict[str, Any]:
    """A full node without `keys`, as GitHub answers a field whose `@include` was false: left out."""
    node = full_node()
    for key in keys:
        del node[key]
    return node


def test_a_list_that_was_not_asked_is_not_parsed() -> None:
    """Review 2 of #1166: the reader asks the next page of only the list that has one, and GitHub leaves the other
    one out of its answer."""
    assert "@include(if: $withComments)" in graphql.PULL_QUERY
    assert "@include(if: $withContexts)" in graphql.PULL_QUERY
    only_contexts = graphql.parse_pull(without("allComments"), comments=False)
    assert (only_contexts.comments, only_contexts.comments_cursor) == ((), None)
    assert (len(only_contexts.checks), only_contexts.checks_cursor) == (2, "1")
    only_comments = graphql.parse_pull(without("head"), contexts=False)
    assert (only_comments.checks, only_comments.checks_cursor) == ((), None)
    assert [item.comment_id for item in only_comments.comments] == [1]
    neither = graphql.parse_pull(without("allComments", "head"), comments=False, contexts=False)
    assert (neither.comments, neither.checks, neither.comments_cursor, neither.checks_cursor) == ((), (), None, None)
    # a list that was not asked is not read even when an answer carries it
    assert graphql.parse_pull(full_node(), comments=False, contexts=False).comments == ()
    # the rest of the pull request is parsed alike
    assert replace(neither, comments=(), checks=()) == replace(
        graphql.parse_pull(full_node()), comments=(), checks=(), checks_cursor=None
    )


@pytest.mark.parametrize(
    ("missing", "asked"),
    [
        (("allComments",), {}),
        (("head",), {}),
        (("allComments",), {"contexts": False}),
        (("head",), {"comments": False}),
    ],
)
def test_a_list_that_was_asked_and_is_missing_is_refused(missing: tuple[str, ...], asked: dict[str, bool]) -> None:
    with pytest.raises(AnswerInvalid):
        graphql.parse_pull(without(*missing), **asked)


def test_an_apps_login_carries_the_bot_suffix_of_the_webhook_payloads() -> None:
    # GraphQL answers a GitHub App as a `Bot` whose login lacks `[bot]`; the webhook hand-off stores the payload's
    # `name[bot]`, so the reader stores the same login for author, merger and comment author
    assert actor("invented-app[bot]") == {"__typename": "Bot", "login": "invented-app"}
    node = full_node(author=actor("invented-app[bot]"), mergedBy=actor("other-app[bot]"))
    node["allComments"]["nodes"] = [comment(3, "x", author="invented-app[bot]")]
    pull = graphql.parse_pull(node)
    assert (pull.author, pull.merged_by, pull.comments[0].author) == (
        "invented-app[bot]",
        "other-app[bot]",
        "invented-app[bot]",
    )
    # a login that already carries the suffix keeps one, a person's login stays as it is
    assert graphql.parse_pull(full_node(author={"__typename": "Bot", "login": "x[bot]"})).author == "x[bot]"
    assert graphql.parse_pull(full_node(author={"__typename": "User", "login": "dev-one"})).author == "dev-one"
    # the actor's type is part of the answer
    with pytest.raises(AnswerInvalid):
        graphql.parse_pull(full_node(author={"login": "dev-one"}))
    assert "author { __typename login }" in graphql.PULL_QUERY
    assert "mergedBy { __typename login }" in graphql.PULL_QUERY
    assert "author { __typename login }" in graphql.reconcile_query(0)


@pytest.mark.parametrize(
    "change",
    [
        {"number": "5"},
        {"title": 7},
        {"title": "a\x00b"},
        {"title": "\ud800"},
        {"headRefName": "a\x00b"},
        {"isDraft": "false"},
        {"updatedAt": "yesterday"},
        {"updatedAt": "2026-11-21T11:00:00"},
        {"createdAt": None},
        {"mergedAt": 5},
        {"labels": {"nodes": "x"}},
        {"labels": {}},
        {"commits": {"nodes": [{}]}},
        {
            "head": {
                "nodes": [
                    {
                        "commit": {
                            "statusCheckRollup": {
                                "contexts": {"pageInfo": {"hasNextPage": False}, "nodes": [{"__typename": "Other"}]}
                            }
                        }
                    }
                ]
            }
        },
        {"author": {"name": "x"}},
    ],
)
def test_an_answer_out_of_form_is_refused(change: dict[str, Any]) -> None:
    with pytest.raises(AnswerInvalid):
        graphql.parse_pull(full_node(**change))


def test_an_optional_text_postgresql_cannot_store_counts_as_missing() -> None:
    """Review 1 of #1166 on a1d4a606: the hand-off's rule (`derive.storable`) for the reader's texts too."""
    assert graphql._optional_text({"body": "a\x00b"}, "body") is None
    assert graphql._optional_text({"body": "\ud800"}, "body") is None
    assert graphql._optional_text({"body": "fine"}, "body") == "fine"


def test_a_listed_branch_leaves_out_a_check_it_cannot_store() -> None:
    """Review 1 of #1166 on b0afe30a: a check name with a NUL on a listed branch's head refused the whole first page
    of the reconciliation, every pass. The branch keeps its other checks."""
    nodes = [check_run("a\x00b", 1), check_run("build", 2), status("x\x00y", node_id="SC_bad"), status("ci/ok")]
    with pytest.raises(AnswerInvalid):
        graphql.parse_checks(nodes)
    names = sorted(check.name for check in graphql.branch_checks(nodes))
    assert "build" in names
    assert "ci/ok" in names
    assert not any("\x00" in name for name in names)


def test_an_empty_check_name_is_refused_and_a_listed_branch_leaves_it_out() -> None:
    """Review 1 of #1166 on f201eb83: an empty check-run name, status context or check suite app name was parsed as
    a check, and its insert broke `core_check_name_check` (`octet_length(name) BETWEEN 1 AND 1024`) on every pass."""
    empty = [
        check_run("", 1),
        status("", node_id="SC_empty"),
        check_run("build", 2, workflow=None, app="", suite_id=901),
    ]
    for node in empty:
        with pytest.raises(AnswerInvalid):
            graphql.parse_checks([node])
    kept = graphql.branch_checks([*empty, check_run("lint", 3)])
    assert sorted((check.kind, check.name) for check in kept) == [
        ("check_run", "lint"),
        ("check_suite", "platform-static"),
    ]


@pytest.mark.parametrize(
    "node",
    [
        check_run("x", 1, status="in progress"),
        check_run("x", 1, status="A" * 33),
        check_run("x", 1, conclusion="NOT/OK"),
        check_run("x", 0),
        check_run("x", 2**63),
        check_run("x", 1, suite_id=0),
        status("x", "WEIRD STATE"),
    ],
    ids=[
        "status-with-space",
        "status-too-long",
        "conclusion-no-word",
        "id-zero",
        "id-beyond-bigint",
        "suite-id-zero",
        "state-with-space",
    ],
)
def test_a_check_value_hub_core_check_refuses_is_refused(node: dict[str, Any]) -> None:
    """Review 1 of #1166 on f201eb83: every value of a check the reader writes keeps the CHECK constraints of
    `hub.core_check` (status and conclusion `^[a-z_]{1,32}$`, `github_id` a positive `bigint`), so a value GitHub or an
    App sends that a column refuses is refused before the write, and a listed branch leaves the check out."""
    with pytest.raises(AnswerInvalid):
        graphql.parse_checks([node])
    assert graphql.branch_checks([node]) == []


def _comment_id(value: int) -> dict[str, Any]:
    node = full_node()
    return {"allComments": node["allComments"] | {"nodes": [comment(value, "x")]}}


@pytest.mark.parametrize(
    "change",
    [
        {"number": 0},
        {"number": 2**31},
        {"baseRefName": ""},
        {"headRefName": ""},
        {"headRefName": "h" * 256},
        {"headRefOid": "xyz"},
        {"baseRefOid": "g" * 40},
        {"comments": {"totalCount": -1}},
        {"comments": {"totalCount": 2**31}},
        {"changedFiles": -1},
        {"changedFiles": None},
        _comment_id(0),
        _comment_id(2**63),
    ],
)
def test_a_pull_value_hub_core_pull_refuses_is_refused(change: dict[str, Any]) -> None:
    """Review 1 of #1166 on f201eb83: the number, branches, SHAs and counts of a pull request keep the CHECK
    constraints of `hub.core_pull` and `hub.core_review` (a read the database would refuse is an invalid answer)."""
    with pytest.raises(AnswerInvalid):
        graphql.parse_pull(full_node(**change))


def test_a_pull_value_a_column_cannot_keep_is_left_out_or_cut() -> None:
    # a review decision GitHub adds later is shown as none; a login is cut to 100 bytes; a SHA is kept in lower case
    assert graphql.parse_pull(full_node(reviewDecision="SOMETHING_NEW")).review_decision is None
    assert graphql.parse_pull(full_node(reviewDecision="APPROVED")).review_decision == "APPROVED"
    author = graphql.parse_pull(full_node(author={"__typename": "User", "login": "é" * 100})).author
    assert author == "é" * 50
    assert graphql.parse_pull(full_node(headRefOid=SHA.upper())).head_sha == SHA


@pytest.mark.parametrize(
    "change",
    [
        {"databaseId": 0},
        {"defaultBranchRef": {"name": ""}},
        {"defaultBranchRef": {"name": "b" * 256}},
        {"issues": {"totalCount": -1}},
        {"branch0": {"target": {"oid": "nope", "statusCheckRollup": None}}},
    ],
)
def test_a_repository_value_hub_core_repo_refuses_is_refused(change: dict[str, Any]) -> None:
    """Review 1 of #1166 on f201eb83: the facts of a repository and the head of a listed branch keep the CHECK
    constraints of `hub.core_repo` and `hub.core_branch`."""
    with pytest.raises(AnswerInvalid):
        graphql.parse_page(page_answer(**change), first=True, guard=True, branches=("develop",))


def test_checks_runs_suites_and_statuses() -> None:
    nodes = [
        check_run("build", 1),
        check_run("test", 2, status="IN_PROGRESS", conclusion=None),
        check_run("plain", 3, workflow=None, suite_id=7),
        check_run("lonely", 4, workflow=None, app=None, suite_id=8),
        check_run("orphan", 5) | {"checkSuite": None},
        status("agent/migrations"),
        status("ci/legacy", "PENDING", node_id="SC_other"),
        status("ci/expected", "EXPECTED", node_id="SC_third"),
    ]
    checks = {(check.kind, check.name): check for check in graphql.parse_checks(nodes)}
    assert (checks[("check_run", "test")].status, checks[("check_run", "test")].conclusion) == ("in_progress", None)
    assert checks[("check_run", "build")].conclusion == "success"
    # the workflow name of a check run is its check suite's workflow (the reader reads it, ADR-1137 section 4)
    assert checks[("check_run", "build")].workflow == "platform-static"
    assert checks[("check_suite", "platform-static")].workflow == "platform-static"
    assert checks[("check_suite", "GitHub Actions")].workflow == ""
    assert ("check_suite", "check suite") in checks
    assert checks[("check_run", "orphan")].workflow == ""
    assert checks[("status", "agent/migrations")] == Check(
        "status",
        "agent/migrations",
        "",
        "completed",
        "success",
        checks[("status", "agent/migrations")].github_id,
        datetime(2026, 11, 21, 11, 51, tzinfo=UTC),
        None,
    )
    assert (checks[("status", "ci/legacy")].status, checks[("status", "ci/legacy")].conclusion) == ("pending", None)
    assert checks[("status", "ci/expected")].conclusion is None
    assert checks[("status", "agent/migrations")].github_id > 0
    assert checks[("status", "ci/legacy")].github_id != checks[("status", "agent/migrations")].github_id
    long = graphql.parse_checks([check_run("n" * 2000, 9)])
    assert all(len(check.name.encode()) <= 1024 for check in long)


@pytest.mark.parametrize("parse", [graphql.parse_checks, graphql.branch_checks])
def test_of_two_runs_of_one_name_the_one_with_the_higher_id_is_kept(parse: Any) -> None:
    """The CI controller may start a check of a head anew. Red on the old state: the run GitHub listed last was kept."""
    older = check_run("agent/ci", 5, workflow=None)
    newer = check_run("agent/ci", 9, workflow=None, status="IN_PROGRESS", conclusion=None)
    for nodes in ([older, newer], [newer, older]):
        found = [check for check in parse(nodes) if check.kind == "check_run"]
        assert [(check.github_id, check.status) for check in found] == [(9, "in_progress")]


KEY = Key.pull(UUID(int=7), 5)
Listed = tuple[Check, bool]
"""A run and whether GitHub names it on the first page, which is all the listing of a branch sees."""
KINDS = tuple(product(("", "CI", "Nightly"), ("failure", "success", None), (True, False)))
"""What one run of a scene can be: its workflow, its result and its page."""


@cache
def run_of(
    github_id: int, workflow: str, conclusion: str | None, name: str = "test", *, ended: int | None = None
) -> Check:
    """A run; `ended` names the minute after `AT` it ended in, where the time matters."""
    status = "in_progress" if conclusion is None else "completed"
    completed = None if ended is None else AT + timedelta(minutes=ended)
    return Check("check_run", name, workflow, status, conclusion, github_id, AT, completed)


class Model:
    """A head that is also a listed branch's and holds the red status of a heavy check, so GitHub's rollup is red
    whatever its runs give and only the checks behind the stored CI order a read. The rows are plain values; the
    functions that judge them are the hub's own."""

    def __init__(self, scene: Sequence[Listed]) -> None:
        self.rows: dict[tuple[str, str, str], Check] = {}
        self.answer(scene)
        self.read()

    def answer(self, scene: Sequence[Listed]) -> None:
        """What GitHub answers from now on: its two pages, each with one run per workflow and name."""
        pages: list[list[Check]] = []
        for first in (True, False):
            kept: dict[tuple[str, str, str], Check] = {}
            for check, on_first in scene:
                if on_first is first:
                    graphql._keep(kept, check)
            pages.append(list(kept.values()))
        self.listed, self.beyond = pages

    def write(self, checks: Sequence[Check]) -> None:
        """The rows of an answer, as `store._write_checks` leaves them: a run stands in one row, the one it names, and
        of two runs of the answer that share a row the newest has it."""
        named = {check.github_id: check.workflow for check in checks}
        kept = {key: run for key, run in self.rows.items() if named.get(run.github_id, run.workflow) == run.workflow}
        newest = sorted(checks, key=lambda check: check.github_id)
        self.rows = kept | {(check.kind, check.workflow, check.name): check for check in newest}

    def given(self) -> str:
        """The CI a full read stores of GitHub's answer."""
        return store._ci([*self.listed, *self.beyond])[0]

    def read(self) -> None:
        """A full read of the pull request; every run of the answer counts in the CI, also one without a row."""
        self.answered = [*self.listed, *self.beyond]
        self.before = [row_of(check) for check in self.rows.values()]
        self.write(self.answered)
        self.ci = self.given()

    def remember(self, found: reader.Reader) -> None:
        """The last full read was one of the reader `found`, which took the stored rows before it asked."""
        answer = answer_of(*self.answered)
        found._learn(KEY, answer, SHA, self.before)
        found._answer(KEY, answer, self.ci, AT)

    def miscounted(self) -> bool:
        """Whether develop's rule orders a read (`Stored.miscounted`): no row stands behind the stored CI, as the
        statement of `store.stored_pulls` counts them (`_BEHIND`)."""
        results = [check.conclusion for check in self.rows.values()]
        if self.ci == "failure":
            return not any(result in derive.FAILURE for result in results)
        return self.ci == "pending" and all(result in derive.SUCCESS for result in results)

    def reconcile(self, found: reader.Reader | None, after: float = 0) -> bool:
        """One reconciliation `after` seconds, whether it read the pull request in full: it takes the stored rows,
        writes the listing of the branch and then reads. Without a reader `found` only develop's rule orders a read."""
        wanted = self.miscounted()
        if found is not None:
            judged: frozenset[derive.CheckRow] = frozenset()  # the statement gives none for another CI
            if self.ci in ("failure", "pending"):
                judged = frozenset(row_of(check) for check in self.rows.values())
            newer = derive.superseding(self.ci, judged) if judged else frozenset()
            row = stored(ci=self.ci, miscounted=wanted, superseded_by=newer, judged=judged)
            pull = found._judged(KEY, row, AT + timedelta(seconds=after))
            wanted = pull is not None and pull.miscounted
        self.write(self.listed)
        if wanted:
            self.read()
            if found is not None:
                self.remember(found)
        return wanted

    def reads(self, found: reader.Reader | None) -> tuple[int, int]:
        """The full reads of eight reconciliations, and how many of them develop's rule orders none of from the same
        rows; one that neither reads nor writes is followed by its like alone."""
        count = extra = 0
        for _ in range(8):
            before, ruled = self.rows, self.miscounted()
            read = self.reconcile(found)
            count, extra = count + read, extra + (read and not ruled)
            if not read and self.rows == before:
                break
        return count, extra


def row_of(check: Check) -> derive.CheckRow:
    return derive.CheckRow(
        check.kind, check.workflow, check.name, check.github_id, check.conclusion, check.completed_at
    )


OPEN = graphql.parse_pull(full_node())


def answer_of(*checks: Check, head_sha: str = SHA) -> graphql.Pull:
    """GitHub's answer on the open pull request with `checks`."""
    return replace(OPEN, head_sha=head_sha, checks=checks, checks_cursor=None)


def scenes() -> Iterator[list[Listed]]:
    """Every scene of up to three runs of one name, in the order of their IDs; the first ID is 2 and each next one 2
    more, so another run fits below each."""
    for count in (1, 2, 3):
        for kinds in product(KINDS, repeat=count):
            yield [
                (run_of(2 * index, workflow, result), first)
                for index, (workflow, result, first) in enumerate(kinds, start=1)
            ]


def starts(scene: list[Listed]) -> Iterator[Model]:
    """The stored states the scene is reconciled from: its own full read, and the full read of a red answer before its
    newest run: with the failed run it replaced, once with the newest run delivered since; and without either. A new run
    that is neither delivered nor on the first page is left out: nothing tells the hub of it. So is an answer that was
    not red: beside the status of the heavy check GitHub's rollup shows no failure that is new."""
    yield Model(scene)
    *others, (newest, first) = scene
    told = Model(replaced(scene))
    told.write([run_of(newest.github_id, "", newest.conclusion)])
    told.answer(scene)
    yield told
    for earlier in (replaced(scene), others) if first else ():
        model = Model(earlier)
        if model.ci == "failure":
            model.answer(scene)
            yield model


def replaced(scene: list[Listed]) -> list[Listed]:
    """The scene before its newest run, with the failed run that one replaced."""
    *others, (newest, first) = scene
    return [*others, (run_of(newest.github_id - 1, newest.workflow, "failure"), first)]


def stale(scene: list[Listed], model: Model, twin: Model, found: reader.Reader) -> Iterator[tuple[str, Model, Model]]:
    """`model`, whose newest run is delivered, and its `twin` under develop's rule after one more reconciliation with a
    stale answer of GitHub, which is right again from then on: the run missing, listed as unfinished, or listed on the
    other page beside the failed run it replaced."""
    *others, (newest, first) = scene
    unfinished = [*others, (run_of(newest.github_id, newest.workflow, None), first)]
    mixed = [*replaced(scene), (newest, not first)]
    memory = dict(found.answers)
    for name, answer in (("missing", replaced(scene)), ("unfinished", unfinished), ("mixed", mixed)):
        found.answers = dict(memory)
        late, other = copy.copy(model), copy.copy(twin)  # `write` replaces the rows, so they share none
        for one, own in ((late, found), (other, None)):
            one.answer(answer)
            one.reconcile(own)
            one.answer(scene)
        yield name, late, other


def test_the_stored_ci_becomes_the_one_github_s_runs_give_with_one_read_more_than_develop_s_rule() -> None:
    """Reviews of #4709: once GitHub's answer stops changing, the stored CI becomes the one it gives, in every scene,
    with and without the memory of the read before, also after a stale answer that followed the delivery. Of the reads
    of eight reconciliations at most one is none that develop's rule orders from the same rows, and at most three after
    a new run that is delivered and that GitHub never lists. Where a read leaves no row that gives the CI, the rule of
    develop itself goes on reading (`Stored.miscounted`): that is no read of this rule."""
    found = reader.Reader(None)
    played = more = beyond = 0
    wrong: list[str] = []

    def judge(step: str, scene: list[Listed], model: Model, twin: Model, *, unlisted: bool = False) -> None:
        nonlocal played, more, beyond
        least = int(unlisted and step == "a new run" and model.ci != "success")
        (reads, extra), (develop, _) = model.reads(found), twin.reads(None)
        played, more, beyond = played + 1, more + (reads > develop), beyond + (reads > develop + 3)
        if reads < least or extra > (3 if unlisted else 1) or model.ci != model.given():
            runs = [(run.github_id, run.workflow, run.conclusion, first) for run, first in scene]
            wrong.append(f"{step}: {runs}: {reads} reads, {extra} extra, develop {develop}, ci {model.ci}")

    try:
        for scene in scenes():
            for index, start in enumerate(starts(scene)):
                for remembered in (False, True):
                    found.answers.clear()
                    model = copy.copy(start)
                    if remembered:
                        model.remember(found)
                    memory = dict(found.answers)
                    if index == 1:
                        for name, late, twin in stale(scene, model, copy.copy(model), found):
                            judge(f"a stale answer, {name}, remembered {remembered}", scene, late, twin)
                    found.answers = memory
                    judge(f"start {index}, remembered {remembered}", scene, model, copy.copy(model))
                    model.write([run_of(scene[-1][0].github_id + 1, "", "success")])
                    judge("a new run", scene, model, copy.copy(model), unlisted=True)
                    found.answers.clear()
                    judge("a restart", scene, model, copy.copy(model), unlisted=True)
    finally:
        found.loop.close()
    print(
        f"{played} plays, {more} with more reads than develop alone, {beyond} of them with more than three more"
        f" (develop's rule goes on reading), {len(wrong)} wrong"
    )
    assert not wrong, "\n".join([str(len(wrong)), *wrong[:20]])
    assert played > 60_000
    assert more


@pytest.mark.parametrize(
    ("ci", "results", "miscounted"),
    [
        ("pending", ["failure"], False),
        ("pending", [None], False),
        ("pending", ["success", "failure"], False),
        ("pending", ["success"], True),
        ("failure", [None], True),
        ("failure", ["success", "failure"], False),
    ],
)
def test_the_model_s_rule_of_develop_counts_a_failed_row_as_evidence_of_a_pending_ci(
    ci: str, results: list[str | None], miscounted: bool
) -> None:
    """Review 2 of #4709: as the statement does (`store._BEHIND`), a CI that is `pending` with only a failed row has a
    row behind it."""
    model = Model([(run_of(2 * index, str(index), result), True) for index, result in enumerate(results, start=1)])
    model.ci = ci
    assert model.miscounted() is miscounted


def test_a_superseding_run_orders_reads_until_an_answer_lists_it_or_three_left_it_out() -> None:
    found = reader.Reader(None)
    failed, other = run_of(21, "CI", "failure"), "d" * 40

    def answer(pull: graphql.Pull, ci: str | None = "failure") -> None:
        found._answer(KEY, pull, ci, AT)

    def ordered(run: int = 22, result: str | None = "success", head_sha: str = SHA, after: float = 0) -> bool:
        judged = frozenset({row_of(failed), row_of(run_of(run, "", result))})
        row = stored(ci="failure", head_sha=head_sha, superseded_by=frozenset({run}), judged=judged)
        pull = found._judged(KEY, row, AT + timedelta(seconds=after))
        return pull is not None and pull.miscounted

    try:
        assert found._judged(KEY, None, AT) is None
        assert found._judged(KEY, stored(miscounted=True), AT) == stored(miscounted=True), "no head of a heavy check"
        assert all(ordered(result=None) for _ in range(8)), "an order that no answer followed marks nothing"
        answer(answer_of(failed, run_of(22, "", None)), None)
        assert ordered(result=None), "an answer that was not written"
        for expected in (True, True, False, False):
            answer(answer_of(failed))
            assert ordered(result=None) is expected
        assert not ordered(result=None, after=reader.AGAIN_SECONDS - 1)
        assert ordered(result=None, after=reader.AGAIN_SECONDS), "a late answer may still list it"
        assert ordered(), "its new result is news"
        assert ordered(23)
        answer(answer_of(failed, run_of(23, "", "success")))
        assert not ordered(23, after=reader.AGAIN_SECONDS - 1)
        assert ordered(23, after=reader.AGAIN_SECONDS), "a stale answer may have listed the failed run as well"
        assert ordered(23, head_sha=other)
        answer(answer_of(failed, head_sha=other))
        assert ordered(23), "nothing is kept of an earlier head"
        answer(answer_of(failed, run_of(24, "Nightly", "failure")))
        assert found.answers[KEY].awaited == {row_of(run_of(23, "", "success"))}, "another workflow's run replaces none"
        answer(answer_of(failed, run_of(24, "", "failure")))
        assert not found.answers[KEY].awaited, "GitHub lists the run that replaced it"
        # an unfinished run that ended before GitHub was asked is listed
        assert ordered(25, None)
        answer(answer_of(failed, run_of(25, "", "success")))
        assert not found.answers[KEY].awaited
        answer(replace(answer_of(failed), state="closed"))
        assert found.answers == {}
    finally:
        found.loop.close()


STALE = ("missing", "unfinished", "right")
"""What a stale answer says of a re-run: the failed run it replaced, the run as unfinished, or the run as it is."""


@pytest.mark.parametrize("pages", list(product((True, False), repeat=2)), ids=str)
@pytest.mark.parametrize("says", list(product(STALE, repeat=2)), ids="-".join)
def test_every_one_of_two_re_runs_is_awaited(says: tuple[str, str], pages: tuple[bool, bool]) -> None:
    """Review 2 of #4709: two failed checks were run again and both re-runs passed. An answer that listed the newer one
    as it is and the older one as unfinished settled the one awaited run, and the CI stayed `pending` for good where the
    older one is not on the first page."""
    names = ("test", "lint")
    failed = [run_of(21 + 2 * at, "CI", "failure", name) for at, name in enumerate(names)]
    passed = [run_of(22 + 2 * at, "CI", "success", name) for at, name in enumerate(names)]
    unfinished = [run_of(run.github_id, "CI", None, run.name) for run in passed]
    answers = {"missing": failed, "unfinished": unfinished, "right": passed}
    found = reader.Reader(None)
    try:
        model = Model(list(zip(failed, pages, strict=True)))
        model.remember(found)
        model.write([run_of(run.github_id, "", "success", run.name) for run in passed])
        model.answer([(answers[said][at], pages[at]) for at, said in enumerate(says)])
        assert model.reconcile(found), "the re-runs of both order the read"
        both = {run.github_id for run in passed}
        assert {row.github_id for row in found.answers[KEY].awaited} == (both if says != ("right", "right") else set())
        model.answer(list(zip(passed, pages, strict=True)))
        reads, _extra = model.reads(found)
        assert (model.ci, reads) == ("success", int(says != ("right", "right")))
    finally:
        found.loop.close()


@pytest.mark.parametrize("pages", list(product((True, False), repeat=2)), ids=str)
@pytest.mark.parametrize("first", [0, 1])
@pytest.mark.parametrize("ended", [True, False])
def test_two_answers_that_cross_settle_no_re_run(ended: bool, first: int, pages: tuple[bool, bool]) -> None:
    """Review 2 of #5018: an answer lists one re-run as passed and the other as unfinished, and the next one the other
    way round. Each settled one run, none was awaited any more, and the CI stayed `pending` for good. Review 1 of
    #5061: also where the run the first answer lists as passed had not `ended` when the waiting began."""
    names = ("test", "lint")
    failed = [run_of(21 + 2 * at, "CI", "failure", name) for at, name in enumerate(names)]
    passed = [run_of(22 + 2 * at, "CI", "success", name) for at, name in enumerate(names)]
    found = reader.Reader(None)
    try:
        model = Model(list(zip(failed, pages, strict=True)))
        model.remember(found)
        told: list[str | None] = ["success", "success"]
        if not ended:
            told[first] = None
        model.write([run_of(run.github_id, "", told[at], run.name) for at, run in enumerate(passed)])
        for right in (first, 1 - first):
            said = [run_of(run.github_id, "CI", None, run.name) for run in passed]
            said[right] = passed[right]
            model.answer(list(zip(said, pages, strict=True)))
            assert model.reconcile(found)
            assert model.ci == "pending"
            assert found.answers[KEY].awaited == frozenset(map(row_of, passed)), "both, as they ended"
        model.answer(list(zip(passed, pages, strict=True)))
        reads, _extra = model.reads(found)
        assert (model.ci, reads) == ("success", 1)
        assert not found.answers[KEY].awaited
    finally:
        found.loop.close()


@pytest.mark.parametrize("listed", [True, False])
def test_a_run_opened_again_settles_with_the_result_it_ends_with(listed: bool) -> None:
    """Review 1 of #5061: a re-run was awaited as passed, opened again under its ID and then failed. No answer settled
    it, so the red head was read every ten minutes. The first answer lists it as unfinished, or not at all."""
    found = reader.Reader(None)
    failed = run_of(21, "CI", "failure")
    try:
        model = Model([(failed, False)])
        model.remember(found)
        model.write([run_of(22, "", "success", ended=1)])
        model.answer([(run_of(22, "CI", None) if listed else failed, False)])
        assert model.reconcile(found)
        assert [run.conclusion for run in found.answers[KEY].awaited] == ["success"]
        model.write([run_of(22, "CI" if listed else "", None)])
        model.answer([(run_of(22, "CI", "failure", ended=2), False)])
        reads, _extra = model.reads(found)
        assert (model.ci, reads) == ("failure", 2), "one that names the new result and one that confirms it"
        assert not found.answers[KEY].awaited
    finally:
        found.loop.close()


@pytest.mark.parametrize("first", [True, False], ids=["first_page", "second_page"])
def test_the_result_of_an_earlier_end_replaces_no_later_one(first: bool) -> None:
    """Review 1 of #5078: re-run 22 failed, was opened again and passed. Two outdated answers still list its failure:
    the first one replaced the awaited result, the second one settled it, and the CI stayed red for good."""
    found = reader.Reader(None)
    earlier, last = run_of(22, "CI", "failure", ended=1), run_of(22, "CI", "success", ended=2)
    try:
        model = Model([(run_of(21, "CI", "failure"), first)])
        model.remember(found)
        model.write([run_of(22, "", "success", ended=2)])
        model.answer([(earlier, first)])
        for _ in range(2):
            assert model.reconcile(found)
            assert model.ci == "failure"
            assert found.answers[KEY].awaited == {row_of(last)}
        model.answer([(last, first)])
        reads, _extra = model.reads(found)
        assert (model.ci, reads) == ("success", 1)
        assert not found.answers[KEY].awaited
    finally:
        found.loop.close()
    awaited = frozenset({row_of(last)})
    assert reader._awaiting(awaited, [row_of(earlier)]) == awaited, "nor does an outdated row"
    again = row_of(run_of(22, "CI", "failure", ended=3))
    assert reader._awaiting(awaited, [again]) == {again}


@pytest.mark.parametrize(
    ("end", "outdated"), [(2, 2), (2, None), (None, 1), (None, None)], ids=["same", "answer", "pass", "neither"]
)
@pytest.mark.parametrize("settled", [False, True], ids=["awaited", "settled"])
@pytest.mark.parametrize("first", [True, False], ids=["first_page", "second_page"])
def test_a_result_whose_end_has_no_order_replaces_no_known_one(
    first: bool, settled: bool, end: int | None, outdated: int | None
) -> None:
    """Review 2 of #5078: the pass of re-run 22 is known, and two outdated answers name its failure with the same end
    time, or one of the two results has no time. The first answer replaced the awaited pass, the second one settled the
    failure, and the CI stayed red for good. Also where an answer had `settled` the pass before."""
    found = reader.Reader(None)
    failure, last = run_of(22, "CI", "failure", ended=outdated), run_of(22, "CI", "success", ended=end)
    try:
        model = Model([(run_of(21, "CI", "failure"), first)])
        model.remember(found)
        model.write([run_of(22, "", "success", ended=end)])
        if settled:
            model.answer([(last, first)])
            assert model.reconcile(found)
            assert not found.answers[KEY].awaited
            # a delivery orders the read of the next answer
            model.answer([(failure, first)])
            model.read()
            model.remember(found)
        model.answer([(failure, first)])
        for _ in range(1 if settled else 2):
            assert model.reconcile(found)
            assert model.ci == "failure"
            assert found.answers[KEY].awaited == {row_of(last)}
        model.answer([(last, first)])
        reads, _extra = model.reads(found)
        assert (model.ci, reads) == ("success", 1)
        assert not found.answers[KEY].awaited
    finally:
        found.loop.close()
    awaited = frozenset({row_of(last)})
    assert reader._awaiting(awaited, [row_of(failure)]) == awaited, "nor does a row"


@pytest.mark.parametrize("ends", [(2, 2), (2, None), (None, 2), (None, None)], ids=str)
@pytest.mark.parametrize("results", [("success", "failure"), ("failure", "success")], ids="-".join)
@pytest.mark.parametrize("first", [True, False], ids=["first_page", "second_page"])
def test_a_settled_result_whose_end_had_no_order_is_read_again_after_ten_minutes(
    first: bool, results: tuple[str, str], ends: tuple[int | None, int | None]
) -> None:
    """Review 1 of #5296: re-run 22 had one result and then really the other one, without an order of their ends. One
    outdated answer with the former settled it, and the CI kept it for good."""
    found = reader.Reader(None)
    former, real = (run_of(22, "CI", result, ended=end) for result, end in zip(results, ends, strict=True))
    try:
        model = Model([(run_of(21, "CI", "failure"), first)])
        model.remember(found)
        for answer in (former, real):  # a delivery orders the read of each
            model.answer([(answer, first)])
            model.read()
            model.remember(found)
        assert model.ci == results[1]
        model.answer([(former, first)])
        assert model.reconcile(found), "the former result is awaited"
        assert model.ci == results[0]
        assert not found.answers[KEY].awaited, "and settled"
        assert not model.reconcile(found, reader.AGAIN_SECONDS - 1)
        model.answer([(real, first)])
        assert model.reconcile(found, reader.AGAIN_SECONDS)
        assert model.ci == results[1]
    finally:
        found.loop.close()


def two_runs(*said: tuple[str, int]) -> list[Listed]:
    """The re-runs 22 (`test`) and 24 (`lint`) on the second page, each with its result and the minute of its end."""
    return [
        (run_of(22 + 2 * at, "CI", result, name, ended=ended), False)
        for at, (name, (result, ended)) in enumerate(zip(("test", "lint"), said, strict=True))
    ]


def test_an_earlier_end_with_the_same_result_replaces_no_known_end() -> None:
    """Review 2 of #5296: the second answer named the failure of 22 with an earlier end, which replaced the known one,
    so the pass of the third answer seemed to be later, and the CI stayed green for good."""
    found = reader.Reader(None)
    right = two_runs(("failure", 3), ("success", 3))
    try:
        model = Model(right)
        model.remember(found)
        outdated = two_runs(("failure", 1), ("failure", 2)), two_runs(("success", 2), ("success", 3))
        for answer in outdated:
            model.answer(answer)
            model.read()
            model.remember(found)
        assert model.ci == "success"
        model.answer(right)
        reads, _extra = model.reads(found)
        assert (model.ci, reads) == ("failure", 1)
        assert not found.answers[KEY].awaited
    finally:
        found.loop.close()


def test_the_ci_becomes_right_after_every_three_answers_of_which_one_was_right() -> None:
    """Two re-runs on the second page ended three times each, with every result. Once an answer named the last ends,
    whichever outdated answers came before or after it, the CI becomes the one they give, after `AGAIN_SECONDS` at the
    latest."""
    found = reader.Reader(None)
    ends = list(product(range(3), repeat=2))
    wrong, played = [], 0
    try:
        for results in product(product(("failure", "success"), repeat=3), repeat=2):
            said = {at: two_runs(*((results[run][end], end + 1) for run, end in enumerate(at))) for at in ends}
            for sequence in product(ends, repeat=3):
                if (2, 2) not in sequence:
                    continue
                found.answers.clear()
                model = Model(said[sequence[0]])
                model.remember(found)
                for at in sequence[1:]:
                    model.answer(said[at])
                    model.read()
                    model.remember(found)
                model.answer(said[2, 2])
                model.reads(found)
                model.reconcile(found, reader.AGAIN_SECONDS)
                played += 1
                if model.ci != model.given():
                    wrong.append((results, sequence, model.ci))
    finally:
        found.loop.close()
    assert not wrong, (len(wrong), wrong[:5])
    assert played == 64 * (9**3 - 8**3)


@pytest.mark.parametrize("first", [True, False], ids=["first_page", "second_page"])
def test_answers_that_alternate_order_no_read_without_end(first: bool) -> None:
    """Review 2 of #5296: each of two answers in turn names the failure of one re-run and the earlier pass of the other.
    Every one of them took a known failure back and began the count anew, so every reconciliation read for ever."""
    found = reader.Reader(None)
    said = [two_runs(("failure", 2), ("success", 1)), two_runs(("success", 1), ("failure", 2))]
    answers = [[(run, first) for run, _first in answer] for answer in said]
    try:
        model = Model(answers[0])
        model.remember(found)
        model.answer(answers[1])
        model.read()
        model.remember(found)
        ordered = []
        for turn in range(12):
            model.answer(answers[turn % 2])
            ordered.append(model.reconcile(found))
        assert ordered == [True] * reader.TRIES + [False] * (12 - reader.TRIES)
        assert {run.conclusion for run in found.answers[KEY].awaited} == {"failure"}
        assert len(found.answers[KEY].awaited) == 2
        assert model.reconcile(found, reader.AGAIN_SECONDS)
        assert not model.reconcile(found)
    finally:
        found.loop.close()


def crossed(*said: str) -> list[Listed]:
    """One answer on the checks `test` and `lint`, all on the second page. X lists the older run without a workflow
    beside the newer one of `CI`, Y the newer one alone, without a workflow; X2 and Y2 with the failures in which both
    ended last, X1 and Y1 with their earlier passes."""
    runs = []
    for at, (name, word) in enumerate(zip(("test", "lint"), said, strict=True)):
        older, newer, ended = 22 + 4 * at, 23 + 4 * at, int(word[1])
        result = {1: "success", 2: "failure"}[ended]
        if word[0] == "X":
            runs.append(run_of(older, "", result, name, ended=ended))
        runs.append(run_of(newer, "CI" if word[0] == "X" else "", result, name, ended=ended))
    return [(run, False) for run in runs]


def test_a_run_one_answer_drops_and_the_next_brings_back_begins_no_count_anew() -> None:
    """Review 2 of #5296 at its last head: all failures are known, then GitHub names the earlier passes and in turn
    leaves one of the older runs out. Each one dropped and brought back began the count of the tries anew."""
    found = reader.Reader(None)
    try:
        model = Model(crossed("X2", "X2"))
        model.remember(found)
        model.answer(crossed("Y1", "X1"))
        model.read()
        model.remember(found)
        ordered = []
        for turn in range(30):
            model.answer(crossed(*(("X1", "X1"), ("X1", "Y1"), ("Y1", "X1"))[turn % 3]))
            ordered.append(model.reconcile(found))
        assert ordered.count(True) <= 4 * reader.TRIES, "each of the four failures begins the count once"
        assert ordered == sorted(ordered, reverse=True), "no read follows once one was not ordered"
        assert {run.conclusion for run in found.answers[KEY].awaited} == {"failure"}
        assert model.reconcile(found, reader.AGAIN_SECONDS), "the read after ten minutes stays"
        model.answer(crossed("X2", "X2"))
        assert model.reconcile(found, reader.AGAIN_SECONDS)
        assert model.ci == "failure"
        assert not found.answers[KEY].awaited
    finally:
        found.loop.close()


@pytest.mark.parametrize("length", [1, 2, 3])
def test_no_answers_in_turn_order_reads_without_end(length: int) -> None:
    """Every turn of up to three answers of `crossed`, for ever: from some reconciliation on, no read is ordered but by
    develop's rule."""
    found = reader.Reader(None)
    endless, played = [], 0
    try:
        for turns in product(product(("X2", "X1", "Y2", "Y1"), repeat=2), repeat=length):
            found.answers.clear()
            model = Model(crossed("X2", "X2"))
            model.remember(found)
            model.answer(crossed(*turns[-1]))
            model.read()
            model.remember(found)
            late = 0
            for turn in range(48):
                model.answer(crossed(*turns[turn % length]))
                ruled = model.miscounted()
                late += model.reconcile(found) and not ruled and turn >= 24
            played += 1
            if late:
                endless.append((turns, late))
    finally:
        found.loop.close()
    assert not endless, (len(endless), endless[:5])
    assert played == 16**length


@pytest.mark.parametrize(
    "answers",
    [
        [
            [(run_of(25, "", None), True), (run_of(27, "", "success", ended=3), False)],
            [(run_of(25, "CI", "failure", ended=2), False)],
        ],
        [
            [(run_of(21, "", "failure", ended=3), True)],
            [(run_of(21, "", None), True), (run_of(20, "CI", "failure", ended=2), True)],
        ],
    ],
    ids=["a_newer_run_left_out", "beside_an_older_run"],
)
def test_a_settled_run_a_stored_row_brings_back_is_a_try(answers: list[list[Listed]]) -> None:
    """Two answers in turn: each settles what was awaited, and the rows of the next listing bring the run back, so every
    second reconciliation read for ever although no answer left a run out."""
    found = reader.Reader(None)
    try:
        model = Model(answers[0])
        model.remember(found)
        ordered = []
        for turn in range(40):
            model.answer(answers[turn % 2])
            ruled = model.miscounted()
            ordered.append(model.reconcile(found) and not ruled)
        assert any(ordered)
        assert not any(ordered[20:])
    finally:
        found.loop.close()


@pytest.mark.parametrize("between", ["unfinished", "missing"])
def test_a_known_result_lasts_across_an_answer_without_it(between: str) -> None:
    """Review 1 of #5296: 22 failed, the next answer listed it as unfinished or not at all, and the one after named its
    earlier pass: the CI stayed green for good."""
    found = reader.Reader(None)
    last = run_of(22, "CI", "failure", ended=2)
    other = run_of(24, "CI", "success", "lint", ended=1)
    gap = [run_of(22, "CI", None), other] if between == "unfinished" else [other]
    try:
        model = Model([(last, False), (other, False)])
        model.remember(found)
        for runs in (gap, [run_of(22, "CI", "success", ended=1), other]):
            model.answer([(run, False) for run in runs])
            model.read()
            model.remember(found)
        assert model.ci == "success"
        model.answer([(last, False), (other, False)])
        reads, _extra = model.reads(found)
        assert (model.ci, reads) == ("failure", 1)
    finally:
        found.loop.close()


@pytest.mark.parametrize("first", [True, False], ids=["first_page", "second_page"])
@pytest.mark.parametrize("outdated", ["instead", "unfinished"])
def test_a_settled_pass_an_outdated_answer_does_not_name_is_awaited(outdated: str, first: bool) -> None:
    """Review 2 of #5296: re-run 22 passed and was settled. The next answer listed the failed run 21 in its place, or 22
    as unfinished: nothing was awaited, and the CI stayed red or pending for good."""
    found = reader.Reader(None)
    failed, passed = run_of(21, "CI", "failure", ended=1), run_of(22, "CI", "success", ended=2)
    try:
        model = Model([(failed, first)])
        model.remember(found)
        model.write([run_of(22, "", "success", ended=2)])
        model.answer([(passed, first)])
        assert model.reconcile(found)
        assert not found.answers[KEY].awaited
        model.answer([(failed if outdated == "instead" else run_of(22, "CI", None), first)])
        model.read()
        model.remember(found)
        assert model.ci == ("failure" if outdated == "instead" else "pending")
        assert found.answers[KEY].awaited == {row_of(passed)}
        model.answer([(passed, first)])
        reads, _extra = model.reads(found)
        assert (model.ci, reads) == ("success", 1)
        assert not found.answers[KEY].awaited
    finally:
        found.loop.close()


@pytest.mark.parametrize("first", [True, False], ids=["first_page", "second_page"])
def test_a_failure_is_awaited_where_an_outdated_answer_lists_no_check(first: bool) -> None:
    """Review 2 of #5614: A failed and B passed, one answer named B as unfinished, and the next one listed nothing but
    the heavy check's status. The CI was `none`, which no rule judged, and no read followed."""
    found = reader.Reader(None)
    failed, passed = run_of(22, "CI", "failure", ended=2), run_of(24, "CI", "success", "lint", ended=2)
    try:
        model = Model([(failed, first), (passed, first)])
        model.remember(found)
        for answer in ([(failed, first), (run_of(24, "CI", None, "lint"), first)], []):
            model.answer(answer)
            model.read()
            model.remember(found)
        model.rows = {}  # as a head whose rows are gone
        assert model.ci == "none"
        model.answer([(failed, first), (passed, first)])
        reads, _extra = model.reads(found)
        assert (model.ci, reads) == ("failure", 1)
        assert not found.answers[KEY].awaited
    finally:
        found.loop.close()


def test_a_newer_run_settles_one_whose_workflow_nobody_named() -> None:
    """Review 1 of #5614: 22 failed by a delivery that names no workflow, and an outdated answer listed the run before
    it. The right answer lists 23 of the workflow `CI` alone: the head was read every ten minutes all the same."""
    found = reader.Reader(None)
    passed = run_of(23, "CI", "success", ended=3)
    try:
        model = Model([(run_of(21, "CI", "success", ended=1), False)])
        model.remember(found)
        model.write([run_of(22, "", "failure", ended=2)])
        model.read()
        model.remember(found)
        assert {run.github_id for run in found.answers[KEY].awaited} == {22}
        model.answer([(passed, False)])
        model.read()
        model.remember(found)
        assert not found.answers[KEY].awaited
        assert not model.reconcile(found, reader.AGAIN_SECONDS)
    finally:
        found.loop.close()
    awaited = frozenset({row_of(run_of(22, "", "success"))})
    older = run_of(21, "CI", "failure")
    assert reader._left(awaited, [older, run_of(23, "Nightly", "success")]) == awaited, "it may have replaced 21"


def test_a_listed_run_whose_workflow_nobody_named_is_settled_by_no_other_workflow() -> None:
    """Review 2 of #5614: 22 passed by a delivery that names no workflow. An outdated answer listed it under `CI` as
    unfinished, beside the newer 23 of `Nightly` with the same name: 23 settled 22, and the CI stayed `pending`."""
    found = reader.Reader(None)
    nightly = (run_of(23, "Nightly", "success", ended=3), False)
    try:
        model = Model([(run_of(21, "CI", "success", ended=1), False)])
        model.remember(found)
        model.write([run_of(22, "", "success", ended=2)])
        model.answer([(run_of(22, "CI", None), False), nightly])
        model.read()
        model.remember(found)
        assert model.ci == "pending"
        assert {(run.github_id, run.workflow) for run in found.answers[KEY].awaited} == {(22, "CI")}
        model.answer([(run_of(22, "CI", "success", ended=2), False), nightly])
        reads, _extra = model.reads(found)
        assert (model.ci, reads) == ("success", 1)
        assert not found.answers[KEY].awaited
    finally:
        found.loop.close()
    awaited = frozenset({row_of(run_of(22, "", "success"))})
    unfinished = run_of(22, "CI", None)
    assert not reader._left(awaited, [unfinished, run_of(23, "CI", "success")]), "a newer one of its own workflow"
    unnamed = run_of(22, "", None)
    assert reader._left(awaited, [unnamed, run_of(23, "Nightly", "success")]) == awaited, "listed without a workflow"


@pytest.mark.parametrize("named", [False, True], ids=["nobody_named_23", "an_answer_named_23"])
@pytest.mark.parametrize("outdated", ["its_earlier_pass", "the_run_before", "none"])
def test_a_failed_run_of_no_workflow_is_awaited_beside_a_newer_one_nobody_named(outdated: str, named: bool) -> None:
    """Review 1 of #5614: a delivery told that 23 passed, which is of `CI`, without naming the workflow. An answer
    listed the failed 22, which belongs to none, and an outdated one its earlier pass, both without 23: only 23 was
    awaited as the newest of the name, and the CI stayed green."""
    found = reader.Reader(None)
    failed, passed = (run_of(22, "", "failure", ended=2), False), (run_of(23, "CI", "success", ended=3), False)
    answer = {
        "its_earlier_pass": [(run_of(22, "", "success", ended=1), False)],
        "the_run_before": [(run_of(21, "", "success", ended=1), False)],
        "none": [],
    }[outdated]
    try:
        model = Model([(run_of(21, "", "success", ended=1), False)])
        model.remember(found)
        model.write([run_of(23, "", "success", ended=3)])
        model.answer([failed])
        model.read()
        model.remember(found)
        assert {run.github_id for run in found.answers[KEY].awaited} == {23}
        if named:
            model.answer([failed, passed])
            model.read()
            model.remember(found)
            assert not found.answers[KEY].awaited
        model.answer(answer)
        model.read()
        model.remember(found)
        assert model.ci != "failure"
        assert 22 in {run.github_id for run in found.answers[KEY].awaited}
        model.answer([failed, passed])
        reads, _extra = model.reads(found)
        assert (model.ci, reads) == ("failure", 1)
        assert not found.answers[KEY].awaited
    finally:
        found.loop.close()
    awaited = frozenset({row_of(failed[0])})
    assert reader._left(awaited, [passed[0]], frozenset({22})) == awaited, "a run of a workflow does not replace it"


@pytest.mark.parametrize("unfinished", [False, True], ids=["passed", "unfinished_first"])
def test_a_pass_is_awaited_where_an_answer_lists_no_check(unfinished: bool) -> None:
    """Review 1 of #5614: beside the red status of a heavy check an answer listed no run of a head whose runs had all
    passed. Only a failure was awaited then, so the CI stayed `none`."""
    found = reader.Reader(None)
    passed = (run_of(22, "CI", "success", ended=2), False)
    try:
        model = Model([passed])
        model.remember(found)
        for answer in ([(run_of(22, "CI", None), False)], []) if unfinished else ([],):
            model.answer(answer)
            model.read()
            model.remember(found)
        model.rows = {}
        assert model.ci == "none"
        assert found.answers[KEY].awaited == {row_of(passed[0])}
        model.answer([passed])
        reads, _extra = model.reads(found)
        assert (model.ci, reads) == ("success", 1)
        assert not found.answers[KEY].awaited
    finally:
        found.loop.close()


CI_21, CI_22 = run_of(21, "CI", "success", ended=1), run_of(22, "CI", "failure", ended=2)
NONE_21, NONE_22 = run_of(21, "", "success", ended=1), run_of(22, "", "failure", ended=2)
NIGHTLY_23, UNNAMED_23 = run_of(23, "Nightly", "success", ended=3), run_of(23, "", "success", ended=3)
CI_23 = run_of(23, "CI", "success", ended=3)


@pytest.mark.parametrize(
    ("answered", "delivered", "outdated", "right"),
    [
        ([CI_21], [NONE_22], [CI_21, NIGHTLY_23], [CI_22, NIGHTLY_23]),
        ([CI_22], [UNNAMED_23], [CI_21], [CI_22, NIGHTLY_23]),
        ([CI_22, UNNAMED_23], [], [NONE_21], [CI_22, UNNAMED_23]),
        ([NONE_22], [], [CI_23], [NONE_22, CI_23]),
    ],
    ids=["unnamed_beside_another", "named_before_an_unnamed", "named_before_none", "none_before_a_named"],
)
def test_a_failed_run_is_awaited_unless_one_rule_says_it_is_replaced(
    answered: list[Check], delivered: list[Check], outdated: list[Check], right: list[Check]
) -> None:
    """Reviews 1 of #5614: any newer run of the name hid a failed one an answer left out where either had no workflow,
    but it did not settle the failed one (`_settles`), so the CI stayed green for good."""
    found = reader.Reader(None)
    try:
        model = Model([(check, False) for check in answered])
        model.remember(found)
        model.write(delivered)
        model.answer([(check, False) for check in outdated])
        model.read()
        model.remember(found)
        assert model.ci == "success"
        assert 22 in {run.github_id for run in found.answers[KEY].awaited}
        model.answer([(check, False) for check in right])
        model.reads(found)
        assert model.ci == "failure"
        assert not found.answers[KEY].awaited
        assert not model.reconcile(found)
    finally:
        found.loop.close()


@pytest.mark.parametrize("last", ["failure", "success"])
def test_a_result_another_reader_read_is_known_from_the_rows(last: str) -> None:
    """Review 2 of #5296: each of the hub's two readers remembers its own answers. This one never read the last result
    of 22; the row of the other one's read says it, so the outdated answer that this one gets settles nothing."""
    found = reader.Reader(None)
    earlier = "success" if last == "failure" else "failure"
    newest = run_of(22, "CI", last, ended=2)
    try:
        model = Model([(newest, False)])
        assert not found.answers
        model.answer([(run_of(22, "CI", earlier, ended=1), False)])
        model.read()
        model.remember(found)
        assert model.ci == earlier
        assert found.answers[KEY].awaited == {row_of(newest)}
        model.answer([(newest, False)])
        reads, _extra = model.reads(found)
        assert (model.ci, reads) == (last, 1)
    finally:
        found.loop.close()


def test_a_run_a_row_brings_back_before_the_first_answer_is_no_try() -> None:
    """Review 1 of #5370: the tries end in a read by the age of the last answer, and without one there is none."""
    found = reader.Reader(None)
    run = row_of(run_of(22, "", "success"))
    row = stored(ci="failure", superseded_by=frozenset({22}), judged=frozenset({run}))
    try:
        for _ in range(reader.TRIES + 1):
            found.answers[KEY] = reader.Answer(SHA, expected=reader._expected([run]))
            pull = found._judged(KEY, row, AT)
            assert pull is not None
            assert pull.miscounted
            assert found.answers[KEY].missed == 0
    finally:
        found.loop.close()


def test_a_stored_row_without_an_order_is_read_again_after_ten_minutes() -> None:
    """The stored row names the failure at the time the awaited pass ended, and no answer has named it."""
    found = reader.Reader(None)
    passed, failed = run_of(22, "CI", "success", ended=2), run_of(22, "CI", "failure", ended=2)
    try:
        found.answers[KEY] = reader.Answer(SHA, awaited=frozenset({row_of(passed)}))
        pull = found._judged(KEY, stored(ci="failure", judged=frozenset({row_of(failed)})), AT)
        assert pull is not None
        assert pull.miscounted
        found._answer(KEY, answer_of(passed), "success", AT)
        assert not found.answers[KEY].awaited
        green = found._judged(KEY, stored(ci="success"), AT + timedelta(seconds=reader.AGAIN_SECONDS))
        assert green is not None
        assert green.miscounted
        other = stored(ci="success", head_sha="d" * 40)
        assert found._judged(KEY, other, AT + timedelta(seconds=reader.AGAIN_SECONDS)) is other, "a new head"
    finally:
        found.loop.close()
    known = [row_of(passed)]
    assert reader._unordered(known, [row_of(failed)])
    for run in (passed, run_of(22, "CI", None), run_of(23, "CI", "failure", ended=2)):
        assert not reader._unordered(known, [row_of(run)])
    for ended in (1, 3):
        assert not reader._unordered(known, [row_of(run_of(22, "CI", "failure", ended=ended))]), "ends with an order"


@pytest.mark.parametrize("first", [True, False], ids=["first_page", "second_page"])
def test_a_run_that_passed_was_opened_again_and_failed_ends_red(first: bool) -> None:
    """Review 1 of #5078: re-run 22 passed, was opened again and failed. Two answers do not list it yet, one names its
    failure and the next one is outdated and names the pass again: the CI becomes red and no run stays awaited."""
    found = reader.Reader(None)
    failed = run_of(21, "CI", "failure")
    passed, last = run_of(22, "CI", "success", ended=1), run_of(22, "CI", "failure", ended=2)
    try:
        model = Model([(failed, first)])
        model.remember(found)
        steps = [(run_of(22, "", "success", ended=1), [failed]), (run_of(22, "", None), [failed])]
        for delivered, answers in [*steps, (run_of(22, "", "failure", ended=2), [last, passed])]:
            model.write([delivered])
            for answer in answers:
                model.answer([(answer, first)])
                model.reconcile(found)
        model.answer([(last, first)])
        reads, _extra = model.reads(found)
        assert model.ci == "failure"
        assert reads <= 2, "one that names the last result and one that confirms it"
        # the tries may be used up by then: the read after `AGAIN_SECONDS` settles the run at the latest
        model.read()
        model.remember(found)
        assert model.ci == "failure"
        assert not found.answers[KEY].awaited
    finally:
        found.loop.close()


@pytest.mark.parametrize("outdated", [1, 2, 4])
@pytest.mark.parametrize("missing", [0, 1, 2, 3])
@pytest.mark.parametrize("first", [True, False], ids=["first_page", "second_page"])
def test_an_outdated_pass_leaves_no_failed_run_green(first: bool, missing: int, outdated: int) -> None:
    """Review 1 of #5275: re-run 22 passed, was opened again and failed. An answer named its failure and settled it, and
    the next one named the earlier pass: the CI was stored as green for good, since GitHub's rollup stays red by the
    heavy check and a green CI ordered no read. Any number of answers before may leave the re-run out."""
    found = reader.Reader(None)
    failed = run_of(21, "CI", "failure")
    passed, last = run_of(22, "CI", "success", ended=1), run_of(22, "CI", "failure", ended=2)
    try:
        model = Model([(failed, first)])
        model.remember(found)
        model.write([run_of(22, "", "success", ended=1)])
        for _ in range(missing):
            model.reconcile(found)
        model.write([run_of(22, "", "failure", ended=2)])
        # each answer is read in full, whatever asked for it: a delivery orders reads as well
        for answer in [last, *[passed] * outdated]:
            model.answer([(answer, first)])
            model.read()
            model.remember(found)
        assert model.ci == "success", "what the outdated answer gives"
        assert found.answers[KEY].awaited == {row_of(last)}
        model.answer([(last, first)])
        reads, _extra = model.reads(found)
        if outdated < reader.TRIES:
            assert (model.ci, reads) == ("failure", 1)
        else:
            row = stored(ci="success")
            pull = found._judged(KEY, row, AT + timedelta(seconds=reader.AGAIN_SECONDS))
            assert pull is not None
            assert pull.miscounted, "once the newest answer is old"
            model.read()
            model.remember(found)
        assert model.ci == "failure"
        assert not found.answers[KEY].awaited
    finally:
        found.loop.close()


def test_a_green_ci_is_read_again_only_for_a_failed_run_an_outdated_answer_took_back() -> None:
    passed, last = run_of(22, "CI", "success", ended=1), run_of(22, "CI", "failure", ended=2)
    known = frozenset({row_of(last)})

    def taken_back(*answer: Check, known: frozenset[derive.CheckRow] = known) -> list[derive.CheckRow]:
        return reader._taken_back(known, [row_of(check) for check in answer])

    assert taken_back(passed) == [row_of(last)]
    assert not taken_back(last)
    assert not taken_back(run_of(22, "CI", "success", ended=3)), "a later end"
    assert taken_back(run_of(22, "CI", None)), "opened again, or not yet ended in an outdated answer"
    for ended in (2, None):
        assert taken_back(run_of(22, "CI", "success", ended=ended)), "ends without an order"
    assert not taken_back(run_of(23, "CI", "success", ended=1)), "the newer run replaced it"
    assert taken_back(run_of(21, "CI", "success", ended=1)), "the run it replaced"
    assert taken_back(run_of(21, "CI", "success", "lint", ended=1)), "a failure left out"
    assert not taken_back(run_of(21, "CI", "failure", ended=1)), "the CI is red by the older one as well"
    again = frozenset({row_of(passed)})
    assert taken_back(run_of(21, "CI", "failure", ended=1), known=again) == [row_of(passed)]
    assert not taken_back(run_of(21, "CI", "failure", "lint", ended=1), known=again), "a pass left out changes no CI"
    newer = row_of(run_of(23, "CI", "success", ended=3))
    assert taken_back(known=known | {newer}) == [newer], "the known newer run replaced it, and no check is listed"
    found = reader.Reader(None)
    green = stored(ci="success")
    try:
        assert found._judged(KEY, green, AT) is green
        found._answer(KEY, answer_of(run_of(22, "CI", "success", ended=2)), "success", AT)
        assert found._judged(KEY, green, AT) is green
        found.answers[KEY] = replace(found.answers[KEY], awaited=frozenset({row_of(passed)}))
        assert found._judged(KEY, green, AT) is green, "an awaited pass changes no green CI"
    finally:
        found.loop.close()


def test_a_kept_run_is_awaited_under_the_workflow_the_answer_names() -> None:
    awaited = frozenset(map(row_of, (run_of(22, "", "success"), run_of(24, "", "success", "lint"))))
    unfinished = run_of(24, "CI", None, "lint")
    kept = reader._left(awaited, [run_of(22, "CI", "success"), unfinished])
    assert kept == frozenset(map(row_of, (run_of(22, "CI", "success"), run_of(24, "CI", "success", "lint"))))
    assert not reader._left(kept, [run_of(26, "CI", "failure"), run_of(24, "CI", "success", "lint")])


@pytest.mark.parametrize("workflow", ["", "CI"])
def test_a_newer_run_an_answer_lists_is_awaited_in_place_of_the_one_it_replaced(workflow: str) -> None:
    """Review 2 of #5061: 26 replaced the awaited 22, and two answers that cross settled 22 by the ID of 26 and so left
    26 unfinished. Also where the delivery of 26 came and is awaited beside 22 without its workflow's name."""
    test, lint = run_of(26, "CI", "success"), run_of(24, "CI", "success", "lint")
    running = run_of(24, "CI", None, "lint")
    awaited = frozenset(map(row_of, (run_of(22, "CI", "success"), run_of(26, workflow, "success"), lint)))
    both = frozenset(map(row_of, (test, lint)))
    alone = awaited - {row_of(run_of(26, workflow, "success"))}
    for before in (awaited, alone):
        kept = reader._left(before, [test, running])
        assert kept == both
        assert reader._left(kept, [run_of(26, "CI", None), lint]) == both, "the other way round"
        assert not reader._left(kept, [test, lint])
    unfinished = reader._left(alone, [run_of(26, "CI", None), running])
    assert unfinished == frozenset(map(row_of, (run_of(26, "CI", None), lint)))
    assert reader._left(unfinished, [test, running]) == both
    assert reader._left(awaited, [run_of(26, "CI", None), running]) == both, "its known result stays"


def test_the_runs_to_wait_for_are_the_newest_of_each_workflow_and_name_as_stored_last() -> None:
    def rows(*runs: Check) -> frozenset[derive.CheckRow]:
        return frozenset(map(row_of, runs))

    lint = run_of(24, "", "success", "lint")
    awaited = rows(run_of(22, "", None), lint)
    assert reader._awaiting(awaited, []) == awaited
    assert reader._awaiting(awaited, awaited) == awaited
    assert reader._awaiting(awaited, rows(run_of(21, "", "success"))) == awaited, "an older one"
    for news in (run_of(22, "", "success"), run_of(22, "CI", "success"), run_of(23, "", None)):
        newer = reader._awaiting(awaited, rows(news))
        assert newer == rows(news, lint)
        assert reader._awaiting(newer, rows(news)) == newer
    assert reader._awaiting(awaited, rows(run_of(23, "CI", None))) == awaited | rows(run_of(23, "CI", None))
    outdated = reader._awaiting(rows(run_of(22, "", "success"), lint), rows(run_of(22, "CI", None)))
    assert outdated == rows(run_of(22, "CI", "success"), lint), "an outdated listing takes no result back"


def test_develop_s_rule_orders_a_read_whatever_the_last_answer_listed() -> None:
    """Review 2 of #4709: the answer listed the failed run 24 beside run 30 that replaced it and has its row, so GitHub
    may name 30 alone from then on."""
    found = reader.Reader(None)
    row = stored(ci="failure", miscounted=True, judged=frozenset({row_of(run_of(30, "CI", "success"))}))
    try:
        for _ in range(8):
            pull = found._judged(KEY, row, AT)
            assert pull is not None
            assert pull.miscounted
            found._answer(KEY, answer_of(run_of(24, "CI", "failure"), run_of(30, "CI", "success")), "failure", AT)
    finally:
        found.loop.close()


def page_answer(**change: Any) -> GraphQLAnswer:
    repository: dict[str, Any] = {
        "databaseId": 4242,
        "isPrivate": True,
        "defaultBranchRef": {"name": "main"},
        "issues": {"totalCount": 2},
        "guardFile": {"text": '{"one_review_authors": ["dev-one", 7, ""]}'},
        "branch0": {"target": {"oid": SHA, "statusCheckRollup": None}},
        "branch1": None,
        "pullRequests": {
            "pageInfo": {"hasNextPage": True, "endCursor": "Y3Vyc29yOjE="},
            "nodes": [FakePull(5, SHA, rollup=None).listed() | {"commits": {"nodes": []}}],
        },
    }
    repository.update(change)
    return GraphQLAnswer({"repository": repository})


def test_a_page_of_the_reconciliation() -> None:
    page = graphql.parse_page(page_answer(), first=True, guard=True, branches=("develop", "main"))
    assert (page.github_id, page.private, page.default_branch, page.open_issues, page.cursor) == (
        4242,
        True,
        "main",
        2,
        "Y3Vyc29yOjE=",
    )
    assert page.guard == ("dev-one",)
    assert page.branches == (graphql.Branch("develop", SHA, None, ()), graphql.Branch("main", None, None, ()))
    assert page.pulls[0].rollup is None
    later = graphql.parse_page(
        page_answer(pullRequests={"pageInfo": {"hasNextPage": False, "endCursor": "x"}, "nodes": []}),
        first=False,
        guard=False,
        branches=(),
    )
    assert (later.cursor, later.default_branch, later.guard, later.branches) == (None, None, None, ())
    empty = graphql.parse_page(page_answer(defaultBranchRef=None, guardFile=None), first=True, guard=True, branches=())
    assert (empty.default_branch, empty.guard) == (None, ())


def compared(status: str, head: str, *, ahead: Any = 0, tip: str = SHA) -> dict[str, Any]:
    """GitHub's comparison of the default branch at `tip` with the commit `head`."""
    return {"status": status, "aheadBy": ahead, "baseTarget": {"oid": tip}, "headTarget": {"oid": head}}


def test_the_first_page_names_what_github_says_the_default_branch_contains() -> None:
    """ADR-695 addendum of 2026-12-30: the first page asks GitHub, in the same request, to compare the default branch
    with each wanted head (`base<i>`), and names the tip and exactly the heads GitHub answered contained at that tip.
    Every answer of another form names nothing contained and never makes the read invalid; no `pushedAt` is asked."""
    query = graphql.reconcile_query(1, 0, 2)
    assert "$base0: String!" in query
    assert "$base1: String!" in query
    assert "pushedAt" not in query
    assert "base1: compare(headRef: $base1) { status aheadBy baseTarget { oid } headTarget { oid } }" in query
    assert "compare" not in graphql.reconcile_query(1)
    other, again = "c" * 40, "d" * 40
    bases = ("a" * 40, SHA, other, again, "e" * 40, "f" * 40, "1" * 40, "2" * 40)
    default = {
        "name": "main",
        "target": {"oid": SHA.upper()},
        "base0": compared("BEHIND", bases[0]),
        "base1": compared("IDENTICAL", bases[1]),
        "base2": compared("DIVERGED", other, ahead=1),
        "base3": compared("BEHIND", again, tip=other),  # compared with another tip: no answer for this one
        "base4": compared("BEHIND", other),  # another head than asked
        "base5": compared("BEHIND", "f" * 40, ahead=True),
        "base6": None,  # a head GitHub cannot resolve
    }
    page = graphql.parse_page(page_answer(defaultBranchRef=default), first=True, guard=False, branches=(), bases=bases)
    assert (page.default_branch, page.default_tip, page.contained) == ("main", SHA, bases[:2])
    # outside only for a comparison of exactly the asked head and the tip with something ahead; anything else no answer
    assert page.compared == {**dict.fromkeys(bases), bases[0]: True, bases[1]: True, other: False}
    unnamed = graphql.parse_page(
        page_answer(defaultBranchRef={"name": "main", "base0": compared("BEHIND", bases[0])}),
        first=True,
        guard=False,
        branches=(),
        bases=bases[:1],
    )
    assert (unnamed.default_tip, unnamed.contained) == (None, ())
    found = graphql.ancestry({"target": {"oid": "x"}, "base0": compared("BEHIND", bases[0])}, bases[:1])
    assert found == (None, {bases[0]: None})
    assert graphql.ancestry(None, bases) == (None, dict.fromkeys(bases))
    assert graphql.ancestry(default, (bases[2],))[1] == {bases[2]: None}, "base0 compared another head than asked"
    later = graphql.parse_page(
        page_answer(defaultBranchRef=default), first=False, guard=False, branches=(), bases=bases
    )
    assert (later.default_tip, later.contained) == (None, ())


def test_github_s_rest_compare_reads_as_the_comparison_of_the_first_page() -> None:
    """Second analysis of #4457, point 3, and the third, point 5: for what the first page left unanswered the reader
    asks the REST compare `/repos/{repo}/compare/{tip}...{commit}`, read as `ancestry` reads a comparison: contained for
    `behind` or `identical` with nothing ahead and exactly the asked commit as the merge base, outside for `ahead` or
    `diverged` with something ahead, each only when GitHub compared exactly the tip; anything else no answer."""
    commit = "d" * 40

    def rest(status: Any, ahead: Any = 0, base: Any = SHA, merge: Any = commit) -> dict[str, Any]:
        answer = {"status": status, "ahead_by": ahead, "base_commit": {"sha": base}, "commits": []}
        return answer | {"merge_base_commit": {"sha": merge}}

    assert graphql.compared_rest(rest("behind"), SHA, commit) is True
    assert graphql.compared_rest(rest("identical", merge=SHA), SHA, SHA) is True
    assert graphql.compared_rest(rest("diverged", 3, merge="e" * 40), SHA, commit) is False
    assert graphql.compared_rest(rest("ahead", 1, merge=SHA), SHA, commit) is False
    assert graphql.compared_rest(rest("behind", base="c" * 40), SHA, commit) is None, "another tip than asked"
    assert graphql.compared_rest(rest("behind", merge="e" * 40), SHA, commit) is None, "another merge base"
    assert graphql.compared_rest(rest("behind", merge=None), SHA, commit) is None, "no merge base"
    assert graphql.compared_rest(rest("identical", merge=SHA), SHA, commit) is None, "the tip is not the commit"
    assert graphql.compared_rest(rest("behind", ahead=True), SHA, commit) is None
    assert graphql.compared_rest(rest("diverged", 0), SHA, commit) is None
    assert graphql.compared_rest({"status": "behind", "ahead_by": 0}, SHA, commit) is None
    assert graphql.compared_rest(None, SHA, commit) is None


def test_the_chain_of_a_partial_first_page_reads_github_s_id_on_its_own() -> None:
    """Follow-up of #4558: `parse_chain` answered nothing where GitHub named an error of the default branch, of one of
    its comparisons or of no part, so another GitHub ID on the same page was dropped. Now the ID is read on its own: a
    default branch that does not parse leaves it alone (`default_read` false) and a failure never makes a comparison an
    answer; only an error of the ID or an ID that does not parse gives nothing. Red on develop at f52d8254: None for
    each failed part. Since the follow-up of #4589 the name and the tip GitHub still gave beside such an error count
    (`test_the_chain_of_a_partial_first_page_reads_the_default_branch_apart_from_a_failed_comparison`)."""
    base = "a" * 40
    default = {"name": "main", "target": {"oid": SHA}, "base0": compared("BEHIND", base)}
    node = GraphQLIssue("FORBIDDEN", ("repository", "pullRequests", "nodes", 0))

    def chain(*issues: GraphQLIssue, **change: Any) -> graphql.Chain | None:
        answer = page_answer(**({"defaultBranchRef": default} | change))
        return graphql.parse_chain(GraphQLAnswer(answer.data, (node, *issues)), (base,))

    assert chain() == graphql.Chain(4242, "main", SHA, {base: True})
    read = chain(GraphQLIssue("INTERNAL", ("repository", "defaultBranchRef")), defaultBranchRef=None)
    assert read is not None, "GitHub's ID is read on its own"
    unread = graphql.Chain(4242, None, None, {base: None}, default_read=False)
    assert read == unread
    named = graphql.Chain(4242, "main", SHA, {base: None})
    assert chain(GraphQLIssue("INTERNAL", ("repository", "defaultBranchRef"))) == named
    assert chain(GraphQLIssue("INTERNAL", ("repository", "defaultBranchRef", "base0"))) == named
    assert chain(GraphQLIssue("INTERNAL", ())) == named
    assert chain(defaultBranchRef={"name": 7, "target": {"oid": SHA}}) == unread, "a default branch out of form"
    assert chain(GraphQLIssue("INTERNAL", ("repository", "databaseId"))) is None
    assert chain(databaseId=None) is None
    assert graphql.parse_chain(GraphQLAnswer({"repository": None}, (node,)), (base,)) is None


def test_the_chain_of_a_partial_first_page_reads_the_default_branch_apart_from_a_failed_comparison() -> None:
    """Review 1 of #4589 (to-do 181 of the task): on a partial first page an error of one comparison (`base0`) also
    dropped the readable name and tip of another default branch, so that break was not kept. Now the name and the tip
    are read apart from it: the comparison the error names is no answer, the others count, and without a tip the chain
    keeps the name it was given (`default_read` false). Red on develop at 6557536f: the name and the tip were None."""
    failed, other = "a" * 40, "c" * 40
    default = {
        "name": "trunk",
        "target": {"oid": SHA},
        "base0": None,
        "base1": compared("DIVERGED", other, ahead=2),
    }
    node = GraphQLIssue("FORBIDDEN", ("repository", "pullRequests", "nodes", 0))
    issue = GraphQLIssue("INTERNAL", ("repository", "defaultBranchRef", "base0"))
    answer = page_answer(defaultBranchRef=default)
    chain = graphql.parse_chain(GraphQLAnswer(answer.data, (node, issue)), (failed, other))
    assert chain == graphql.Chain(4242, "trunk", SHA, {failed: None, other: False})
    tipless = page_answer(defaultBranchRef={"name": "trunk", "target": None})
    target = GraphQLIssue("INTERNAL", ("repository", "defaultBranchRef", "target"))
    unread = graphql.parse_chain(GraphQLAnswer(tipless.data, (node, target)), (failed,))
    assert unread == graphql.Chain(4242, "trunk", None, {failed: None}, default_read=False)


@pytest.mark.parametrize(
    ("text", "authors"),
    [
        (None, ()),
        ("not json", ()),
        ("[1]", ()),
        ('{"one_review_authors": "dev-one"}', ()),
        ("{}", ()),
        ('{"one_review_authors": ["a", "b"]}', ("a", "b")),
        # Review 1 of #1166 on a1d4a606: a nesting beyond the decoder's depth and a name PostgreSQL cannot store
        ("[" * 20000 + "]" * 20000, ()),
        ('{"one_review_authors": ["a", "b\\u0000c", "\\ud800", "d"]}', ("a", "d")),
    ],
)
def test_the_one_review_authors_of_the_guard_file(text: str | None, authors: tuple[str, ...]) -> None:
    assert graphql.one_review_authors(text) == authors


def test_the_read_error_of_a_repository() -> None:
    assert graphql.repository_error(page_answer()) is None
    missing = {"repository": None}
    assert graphql.repository_error(GraphQLAnswer(missing, (GraphQLIssue("NOT_FOUND", ("repository",)),))) == (
        "not_installed"
    )
    forbidden = (GraphQLIssue("FORBIDDEN", ("repository",)), GraphQLIssue("NOT_FOUND", ("repository",)))
    assert graphql.repository_error(GraphQLAnswer(missing, forbidden)) == "forbidden"
    with pytest.raises(AnswerInvalid):
        graphql.repository_error(GraphQLAnswer(missing, (GraphQLIssue("NOT_FOUND", ("viewer",)),)))
    with pytest.raises(AnswerInvalid):
        graphql.repository_error(GraphQLAnswer({}))
    assert graphql.pull_of(GraphQLAnswer(missing)) is None
    assert graphql.pull_of(GraphQLAnswer({"repository": {"pullRequest": None}})) is None


def test_a_list_index_beyond_the_answer_is_refused() -> None:
    with pytest.raises(AnswerInvalid):
        graphql._get({"a": [1]}, "a", 3)
    with pytest.raises(AnswerInvalid):
        graphql._get({"a": 1}, "a", 0)
    assert graphql._get({"a": [1, 2]}, "a", -1) == 2
    with pytest.raises(AnswerInvalid):
        graphql._optional_text({"a": 1}, "a")


def stored(**change: Any) -> store.Stored:
    values: dict[str, Any] = {
        "state": "open",
        "updated_at": AT,
        "head_sha": SHA,
        "mergeable": "clean",
        "mergeable_current": True,
        "pending": False,
        "ci": "success",
        "comments": 0,
        "base": "develop",
        "head": "feat/invented",
        "counted": True,
        "author": "dev-two",
        "draft": False,
        "title": "Add a feature",
        "labels": (),
        "review1_result": "no_defect",
        "review1_head_sha": SHA,
        "review2_result": "no_defect",
        "review2_head_sha": SHA,
        "pull_class": "merge_ready",
        "merge_ready": True,
    }
    values.update(change)
    return store.Stored(**values)


def listed(**change: Any) -> graphql.Listed:
    values: dict[str, Any] = {
        "number": 1,
        "updated_at": AT,
        "head_sha": SHA,
        "mergeable": "MERGEABLE",
        "rollup": "SUCCESS",
        "comments": 0,
    }
    values.update(change)
    return graphql.Listed(**values)


def test_what_makes_a_listed_pull_request_differ() -> None:
    base = "develop"

    def differs(row: store.Stored | None, pull: graphql.Listed, counting_base: str | None) -> bool:
        return reader._differs(row, pull, counting_base, no_model)

    assert not differs(stored(), listed(), base)
    # the runs of a row with a Review 2 comment rest on the policy's model of the base: another one now reads it again
    seen = stored(review2_seen=True, review2_model="model-a")
    assert not reader._differs(seen, listed(), base, lambda wanted: "model-a" if wanted == base else None)
    assert reader._differs(seen, listed(), base, lambda wanted: "model-b")
    assert reader._differs(seen, listed(), base, no_model)
    assert not differs(stored(review2_model="model-a"), listed(), base)  # no Review 2 comment: the model is no matter
    assert differs(stored(unmodelled=True), listed(), base)  # a Review 2 row whose model was never read
    for records in (False, True):  # a delivery took its node ID and the read queued with it was lost (ADR-1153)
        assert reader._differs(stored(unidentified=True), listed(), base, no_model, records=records)
    assert differs(None, listed(), base)
    assert differs(stored(state="closed"), listed(), base)
    assert differs(stored(), listed(comments=1), base)
    assert differs(stored(), listed(rollup="FAILURE"), base)
    assert differs(stored(), listed(mergeable="CONFLICTING"), base)
    assert differs(stored(mergeable_current=False), listed(), base)
    # a stored row still waiting for the merge state is read once GitHub lists an answer (a lost retry heals)
    assert differs(stored(pending=True), listed(), base)
    assert differs(stored(pending=True, mergeable="conflict"), listed(mergeable="CONFLICTING"), base)
    # GitHub still computes: only a merge state nobody waits for is read
    assert differs(stored(), listed(mergeable="UNKNOWN"), base)
    assert not differs(stored(pending=True), listed(mergeable="UNKNOWN"), base)
    # a stored `counted` the counting base no longer gives is read again (a wrongly derived row heals)
    assert differs(stored(), listed(), "main")
    assert differs(stored(), listed(), None)
    assert differs(stored(counted=False), listed(), base)
    assert not differs(stored(counted=False, base="main"), listed(), base)
    assert not differs(stored(counted=False, head="develop", base="main", pull_class="release"), listed(), "main")


def test_the_hub_s_own_statuses_are_no_difference() -> None:
    """ADR-2915, ADR-1661: GitHub's rollup counts them and the stored CI does not, so they alone cause no read."""
    base = "develop"
    for light, rollup in (("pending", "PENDING"), ("failure", "FAILURE"), ("success", "SUCCESS")):
        for own in ((light,), (light, "success")):
            assert not reader._differs(stored(own=own), listed(rollup=rollup), base, no_model)
    assert reader._differs(stored(own=()), listed(rollup="PENDING"), base, no_model)
    assert reader._differs(stored(own=("success", "success")), listed(rollup="FAILURE"), base, no_model)


@pytest.mark.parametrize("name", ["agent/hub", "agent/light-checks"])
def test_a_head_with_the_hub_s_own_status_alone_settles(name: str) -> None:
    """Review 2 of #3240: such a head has no CI, while GitHub's rollup says `SUCCESS` for good. The reconciliation
    reads a row an older hub counted from the status once and the row that read writes never again."""
    base = "develop"
    old = stored(own=("success",), miscounted=True)
    assert reader._differs(old, listed(), base, no_model)
    ci, counts = store._ci([Check("status", name, "", "completed", "success", 7, None, None)])
    assert (ci, counts) == ("none", {})
    written = replace(old, ci=ci, miscounted=False, pull_class="waiting", merge_ready=False)
    assert not reader._differs(written, listed(), base, no_model)
    # a real check that begins is news as ever
    assert reader._differs(written, listed(rollup="PENDING"), base, no_model)


def test_a_stored_class_or_merge_ready_the_facts_no_longer_give_differs() -> None:
    base = "develop"
    # Review 1 alone, merge-ready under the one-review waiver of before (ADR-1153 took it from `merge_ready`): the row
    # differs, whoever the author is, so it heals at the next reconciliation
    one_review: dict[str, Any] = {"author": "dev-one", "review2_result": None, "review2_head_sha": None}
    assert reader._differs(stored(**one_review), listed(), base, no_model)
    # the healed row no longer differs
    healed = stored(**one_review, pull_class="waiting", merge_ready=False)
    assert not reader._differs(healed, listed(), base, no_model)
    # a stored class alone that the facts do not give differs as well
    assert reader._differs(stored(pull_class="waiting"), listed(), base, no_model)
    draft = stored(draft=True, pull_class="draft", merge_ready=False)
    assert not reader._differs(draft, listed(), base, no_model)


def test_with_records_a_row_of_a_comment_orders_no_read_for_its_model_or_flag() -> None:
    """Switch `records_decide` (Review 2 of #2296): a row of a comment without its model or flag would order a read in
    every reconciliation, since a read with the switch on parses no comment and writes neither; it counts for nothing
    then, so it orders none. Off, it orders its read as before; anything else that differs still does."""
    base = "develop"
    for row in (stored(unmodelled=True), stored(unflagged=True)):
        assert reader._differs(row, listed(), base, no_model)
        assert not reader._differs(row, listed(), base, no_model, records=True)
        assert reader._differs(row, listed(comments=1), base, no_model, records=True)


def test_with_records_only_a_review_2_of_the_current_head_rests_on_the_policy_model() -> None:
    """Switch `records_decide` (Review 2 pass 2 of #2296): `review2_count` counts the Review 2 records of every head,
    while a read of a head without one writes no model (`store.recorded_runs`). Head A had a Review 2 record, head B has
    none: the unchanged row of B orders no read, also when the policy names a model. A Review 2 record of the current
    head still orders its read when the policy's model changed; off, the row of B orders its read as before."""
    base = "develop"

    def model_a(wanted: str) -> str | None:
        return "model-a"

    def model_b(wanted: str) -> str | None:
        return "model-b"

    pushed = stored(
        review2_seen=True,
        review2_model=None,
        review2_result=None,
        review2_head_sha=None,
        pull_class="waiting",
        merge_ready=False,
    )
    assert not reader._differs(pushed, listed(), base, model_a, records=True)
    assert not reader._differs(pushed, listed(), base, no_model, records=True)
    assert reader._differs(pushed, listed(comments=1), base, model_a, records=True)
    # off: the Review 2 comment of any head rests on the model, as before
    assert reader._differs(pushed, listed(), base, model_a)
    # a Review 2 record of the current head, counted under model-a
    current = stored(review2_seen=True, review2_model="model-a")
    assert not reader._differs(current, listed(), base, model_a, records=True)
    assert reader._differs(current, listed(), base, model_b, records=True)
    assert reader._differs(current, listed(), base, no_model, records=True)
    # one counted while the policy named no model: a model named now reads it again
    unnamed = stored(review2_seen=True, review2_model=None)
    assert not reader._differs(unnamed, listed(), base, no_model, records=True)
    assert reader._differs(unnamed, listed(), base, model_a, records=True)


def no_model(base: str) -> str | None:
    """The policy names no Review 2 model for any base (`reader._differs`' `model_of`)."""
    return None


def test_a_copy_of_an_answer_is_parsed_alike() -> None:
    node = full_node()
    assert graphql.parse_pull(copy.deepcopy(node)) == graphql.parse_pull(node)


def test_the_node_id_of_a_pull_request_is_kept_in_its_form() -> None:
    """WP-29b (E-93, Review 1 of #1939): `PULL_QUERY` asks GitHub's node ID, which the hub's Ready write takes from the
    reader's row instead of reading it itself; an answer without one, or one out of GitHub's form, keeps none."""
    assert " id baseRefOid " in graphql.PULL_QUERY
    assert graphql.parse_pull(full_node(id="PR_kwDOAbc123")).node_id == "PR_kwDOAbc123"
    assert graphql.parse_pull(full_node()).node_id is None
    assert graphql.parse_pull(full_node(id="not a node id")).node_id is None


def test_the_database_id_of_a_pull_request_is_kept_in_its_form() -> None:
    """ADR-1153: `PULL_QUERY` asks the ID a task's creation or adoption reports; GraphQL answers a `BigInt` as text."""
    assert " fullDatabaseId" in graphql.PULL_QUERY
    assert graphql.parse_pull(full_node(fullDatabaseId="2147483648123")).github_id == 2147483648123
    assert graphql.parse_pull(full_node()).github_id is None
    for found in (12, "", "x1", "-1", "9" * 25, None):
        assert graphql.parse_pull(full_node(fullDatabaseId=found)).github_id is None, found
