"""U-HUB-records: whether GitHub can show a check for a head at all (`agent_hub.records.outside_ci`), and whether an
earlier pull request a text names is open where no row of the hub says it (`agent_hub.records.outside_order`), against
an inert client: every answer that does not say it leaves the head waiting."""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from time import process_time
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID

import pytest

from agent_hub.pulls.github_app import GitHubAppError, GraphQLIssue
from agent_hub.records import outside_ci, outside_order

NOW = datetime(2027, 1, 2, 12, tzinfo=UTC)
HEAD = "a" * 40
REPO = "example-org/outside"
FACTS: dict[str, Any] = {
    **{"head_sha": HEAD, "base_ref": "develop", "head_ref": "feature/x"},
    **{"light_workflows": [], "guard_file": False},
}
ON_PULL = "on: pull_request\n"
NAMED = {"headCommit": {"oid": HEAD}, "baseRef": {"name": "develop"}, "defaultBranchRef": {"name": "main"}}


def tree(**files: str) -> dict[str, Any]:
    return {
        "entries": [
            {"name": f"{name}.yml", "type": "blob", "object": {"text": text, "isTruncated": False}}
            for name, text in files.items()
        ]
    }


class Client:
    """The reader's client: `trees` by source, GitHub's list of the workflows and the setting of Actions; an exception
    is raised."""

    def __init__(self, repository: Any = None, *, flows: Any = (), enabled: Any = True, issues: Any = ()) -> None:
        self.repository, self.flows, self.enabled, self.issues = repository, flows, enabled, issues
        self.asked: list[str] = []

    def _answer(self, name: str, value: Any) -> Any:
        self.asked.append(name)
        if isinstance(value, Exception):
            raise value
        return value

    async def graphql(self, _query: str, _variables: dict[str, Any]) -> SimpleNamespace:
        found = self._answer("graphql", self.repository)
        return SimpleNamespace(data={"repository": found}, issues=self.issues)

    async def rest(self, _path: str, _params: dict[str, Any]) -> SimpleNamespace:
        flows = self._answer("rest", self.flows)
        listed = {"total_count": len(flows), "workflows": list(flows)} if isinstance(flows, (list, tuple)) else flows
        return SimpleNamespace(data=listed)

    async def actions_enabled(self, _repo: str) -> bool:
        return bool(self._answer("enabled", self.enabled))


def said(client: Any, memo: outside_ci.Memo | None = None, now: datetime = NOW, **facts: Any) -> str:
    made = outside_ci.Memo() if memo is None else memo
    return asyncio.run(outside_ci.verdict(client, REPO, {**FACTS, **facts}, now, made))


def repository(**trees: Any) -> dict[str, Any]:
    return {**NAMED, "head": None, "base": None, "main": None, **trees}


@pytest.mark.parametrize(
    ("trigger", "runs"),
    [
        ("on: pull_request", True),
        ("on: [push, pull_request]", True),
        ("on:\n  pull_request:\n    branches: [develop]", True),
        ("on:\n  pull_request:\n    branches: develop", True),
        ("on:\n  pull_request:\n    branches: [main]", False),
        ("on:\n  pull_request:\n    branches: ['dev*']", True),
        ("on:\n  pull_request:\n    branches: ['**']", True),
        ("on:\n  pull_request:\n    branches: ['*', '!develop']", False),
        ("on:\n  pull_request:\n    branches: ['dev[e]lop']", True),  # a pattern that is not judged runs
        ("on:\n  pull_request:\n    branches: ['x+']", True),
        ("on:\n  pull_request:\n    branches: ['**/develop']", True),
        ("on:\n  pull_request:\n    branches: ['***x']", True),
        ("on:\n  pull_request:\n    branches: ['!main']", True),
        ("on:\n  pull_request:\n    branches: []", True),
        ("on:\n  pull_request:\n    branches:", True),
        ("on:\n  pull_request:\n    branches: [main]\n    branches-ignore: [develop]", True),
        ("on:\n  pull_request:\n    branches-ignore: ['**', '!main']", True),
        ("on:\n  pull_request:\n    branches-ignore: []", True),
        ("on:\n  pull_request:\n    branches: {a: 1}", True),
        ("on:\n  pull_request:\n    branches-ignore: [develop]", False),
        ("on:\n  pull_request:\n    branches-ignore: [main]", True),
        ("on:\n  pull_request:\n    types: [closed]", False),
        ("on:\n  pull_request:\n    types: [opened, closed]", True),
        ("on:\n  pull_request:\n    paths: ['docs/**']", True),  # which paths changed is not judged
        ("on: push", True),
        ("on:\n  push:\n    branches: [develop]", False),
        ("on:\n  push:\n    branches: ['feature/*']", True),
        ("on:\n  push:\n    tags: ['v*']", False),
        ("on:\n  push:\n    tags: ['v*']\n    branches: ['feature/**']", True),
        ("on: workflow_dispatch", False),
        ("on:\n  schedule:\n    - cron: '0 0 * * *'", False),
        ("on: something_new", True),
    ],
)
def test_a_trigger_of_the_head_runs_or_not(trigger: str, runs: bool) -> None:
    found = outside_ci.applying(repository(head=tree(ci=trigger)), base="develop", head_ref="feature/x")
    assert bool(found) is runs


MERGE_KEYS = "a0: &a0 {x: 1}\n" + "".join(f"a{n}: &a{n} {{<<: [*a{n - 1}, *a{n - 1}]}}\n" for n in range(1, 41))
"""Forty small lines of which each doubles the one before."""
WIDE = "a: &a {" + ", ".join(f"k{n}: 1" for n in range(20_000)) + "}\n"
WIDE += "b: [" + ", ".join(["{<<: *a}"] * 20_000) + "]\n"
"""One large mapping merged into many small ones, of nearly `TEXT_MAX` characters."""
MANY = "on:\n  pull_request:\n    branches: [" + ", ".join(f"b{n}" for n in range(60_000)) + "]\n"


@pytest.mark.parametrize(
    ("text", "readable"),
    [
        (f"{MERGE_KEYS}on: pull_request\n", True),
        (f"{WIDE}on: pull_request\n", True),
        (MANY, True),
        ("on: " + "[" * 100_000 + "]" * 100_000 + "\n", False),
    ],
    ids=["merge-keys", "wide-merge-keys", "many-patterns", "deep-nesting"],
)
def test_a_file_that_unfolds_far_is_read_or_refused_in_bounded_time(text: str, readable: bool) -> None:
    began = process_time()
    if readable:
        assert outside_ci.applying(repository(head=tree(ci=text)), base="develop", head_ref="feature/x")
    else:
        with pytest.raises(outside_ci.Unread):
            outside_ci.applying(repository(head=tree(ci=text)), base="develop", head_ref="feature/x")
    assert process_time() - began < 5


@pytest.mark.parametrize(
    ("text", "runs"),
    [
        # values `yaml.load` fails at with an error of its own kind, which ended the reader's pass
        ("x: !!bool foo\non: pull_request", True),
        ("x: " + "1" + ":59" * 400 + ".5\non: pull_request", True),
        ("x: !!timestamp foo\non: workflow_dispatch", False),
        # an alias is the value it names
        ("on:\n  push:\n    branches: &b [main]\n  pull_request:\n    branches: *b", False),
        ("on:\n  push: &p\n    branches: [develop]\n  pull_request: *p", True),
        ("x: &e pull_request\non: *e", True),
        ("x: &e push\non:\n  *e :\n    branches: [main]", False),
        # a filter whose mapping is not sound is not judged
        ("x: &x {branches: [main]}\non:\n  pull_request:\n    <<: *x", True),
        ("on:\n  pull_request:\n    branches: [main]\n    branches: [main]", True),
        ("on:\n  pull_request:\n    ? [a]\n    : 1\n    branches: [main]", True),
    ],
)
def test_a_file_is_read_by_its_events_alone(text: str, runs: bool) -> None:
    """Review 1 of 07530c6b."""
    found = outside_ci.applying(repository(head=tree(ci=text)), base="develop", head_ref="feature/x")
    assert bool(found) is runs


@pytest.mark.parametrize(
    "text",
    [
        "on: *unknown",
        "x: *unknown\non: pull_request",
        "on: pull_request\n---\non: push",
        "",
        "on: {}",
        "x: &x {pull_request: {}}\non:\n  <<: *x",
        "x: &x {on: push}\n<<: *x\non: workflow_dispatch",
        "on:\n  ? [push]\n  : {}",
        "x: &x [*x]\non: *x",
    ],
)
def test_a_file_that_is_no_workflow_in_form_is_unread(text: str) -> None:
    assert said(Client(repository(head=tree(ci=text)))) == "unread:workflow_invalid"


def test_a_push_to_a_branch_without_a_known_name_runs() -> None:
    on = "on:\n  push:\n    branches: [develop]"
    assert outside_ci.applying(repository(head=tree(ci=on)), base="develop", head_ref=None)


@pytest.mark.parametrize(
    ("source", "trigger", "runs"),
    [
        ("base", "on: pull_request", True),  # a pull request that removes its own check still waits for it
        ("main", "on: pull_request", False),
        ("base", "on: push", True),
        ("base", "on:\n  push:\n    branches: [develop]", False),  # it never ran for the head's branch
        ("main", "on: push", False),
        ("head", "on: pull_request_target", False),
        ("base", "on: pull_request_target", True),
        ("main", "on: pull_request_target", True),
    ],
)
def test_which_branch_a_trigger_counts_of(source: str, trigger: str, runs: bool) -> None:
    found = outside_ci.applying(repository(**{source: tree(ci=trigger)}), base="develop", head_ref="feature/x")
    assert bool(found) is runs


@pytest.mark.parametrize("event", ["push", "pull_request"])
@pytest.mark.parametrize("change", ["deleted", "narrowed"])
def test_a_head_that_takes_its_own_workflow_away_still_waits_for_it(event: str, change: str) -> None:
    """Review 1 of e017dc10: red on the old state for `push`, which counted of the head alone, so the hub would have
    merged the pull request without the check it removed."""
    left = None if change == "deleted" else tree(ci=f"on:\n  {event}:\n    branches: [main]")
    taken = repository(head=left, base=tree(ci=f"on: {event}"))
    flows = [{"path": ".github/workflows/ci.yml", "state": "active"}]
    assert said(Client(taken, flows=flows)) == outside_ci.APPLIES
    assert said(Client(repository(head=left, base=left), flows=flows)) == outside_ci.NO_WORKFLOW


@pytest.mark.parametrize(
    "answer",
    [
        None,
        {**repository(), "headCommit": None},
        {**repository(), "baseRef": None},
        {**repository(), "defaultBranchRef": None},
        {**repository(), "headCommit": {}},
        {**repository(), "headCommit": {"oid": "b" * 40}},
        {**repository(), "baseRef": {"name": None}},
        # a directory the answer leaves out was not read, unlike one it names as null
        {**NAMED, "base": None, "main": None},
        {**NAMED, "head": None, "main": None},
        {**NAMED, "head": None, "base": None},
        repository(head={"entries": [None]}),
        repository(head={"entries": [{"type": "blob", "object": {"text": ON_PULL, "isTruncated": False}}]}),
        repository(head={"entries": [{"name": "a.yml", "object": {"text": ON_PULL, "isTruncated": False}}]}),
        repository(head={}),
        repository(head={"entries": [{"name": "a.yml", "type": "blob", "object": {"text": None}}]}),
        repository(head={"entries": [{"name": "a.yml", "type": "blob", "object": {"text": "x", "isTruncated": True}}]}),
        repository(head={"entries": [{"name": "a.yml", "type": "blob", "object": None}]}),
        repository(head=tree(ci="on: [")),
        repository(head=tree(ci="jobs: {}")),
        repository(head=tree(ci="on: pull_request\n'on': push")),
        repository(head=tree(ci="on: 7")),
        repository(head=tree(ci="on: []")),
        repository(head=tree(ci="- a")),
        repository(head=tree(ci="on: push\n#" + "x" * outside_ci.TEXT_MAX)),
    ],
)
def test_an_answer_that_does_not_say_it_is_unread(answer: Any) -> None:
    assert said(Client(answer)).startswith(outside_ci.UNREAD)


def test_other_files_of_the_directory_are_no_workflow() -> None:
    other = {"entries": [{"name": "README.md", "type": "blob"}, {"name": "sub.yml", "type": "tree"}]}
    assert said(Client(repository(head=other))) == outside_ci.NO_WORKFLOW


def test_without_a_workflow_the_setting_is_not_asked() -> None:
    client = Client(repository(), enabled=GitHubAppError("forbidden"))
    assert said(client) == outside_ci.NO_WORKFLOW
    assert client.asked == ["graphql", "rest"]


@pytest.mark.parametrize(("enabled", "expected"), [(True, outside_ci.APPLIES), (False, outside_ci.ACTIONS_OFF)])
def test_where_a_workflow_would_run_the_setting_of_actions_decides(enabled: bool, expected: str) -> None:
    assert said(Client(repository(head=tree(ci=ON_PULL)), enabled=enabled)) == expected


@pytest.mark.parametrize(
    ("path", "state", "expected"),
    [
        (".github/workflows/ci.yml", "disabled_manually", outside_ci.NO_WORKFLOW),
        (".github/workflows/ci.yml", "active", outside_ci.APPLIES),
        ("dynamic/github-code-scanning/codeql", "active", outside_ci.APPLIES),
        ("dynamic/github-code-scanning/codeql", "disabled_manually", outside_ci.APPLIES),
        ("dynamic/pages/pages-build-deployment", "active", outside_ci.APPLIES),
    ],
)
def test_a_disabled_workflow_does_not_run(path: str, state: str, expected: str) -> None:
    assert said(Client(repository(head=tree(ci=ON_PULL)), flows=[{"path": path, "state": state}])) == expected


@pytest.mark.parametrize(
    ("path", "state", "expected"),
    [
        ("dynamic/github-code-scanning/codeql", "active", outside_ci.APPLIES),
        ("dynamic/github-code-scanning/codeql", "disabled_manually", outside_ci.NO_WORKFLOW),
        ("dynamic/pages/pages-build-deployment", "active", outside_ci.NO_WORKFLOW),
        (".github/workflows/old.yml", "active", outside_ci.NO_WORKFLOW),
    ],
)
def test_github_s_own_workflows_count_without_a_file(path: str, state: str, expected: str) -> None:
    assert said(Client(repository(), flows=[{"path": path, "state": state}])) == expected


def test_the_light_workflows_the_hub_starts_count() -> None:
    assert said(Client(repository()), light_workflows=[".github/workflows/light.yml"]) == outside_ci.APPLIES


@pytest.mark.parametrize(
    ("facts", "expected"),
    [
        ({"light_unread": True}, "unread:light_unread"),
        ({"guard_file": None}, "unread:light_unread"),
        ({"light_workflows": None}, "unread:light_unread"),
        ({"guard_file": True}, outside_ci.NO_WORKFLOW),
    ],
)
def test_light_workflows_that_did_not_read_whole_are_not_none(facts: dict[str, Any], expected: str) -> None:
    assert said(Client(repository()), **facts) == expected


def test_a_workflow_the_list_names_twice_runs_while_one_of_them_does() -> None:
    path = ".github/workflows/ci.yml"
    for states in (("active", "disabled_manually"), ("disabled_manually", "active")):
        flows = [{"path": path, "state": state} for state in states]
        assert said(Client(repository(head=tree(ci=ON_PULL)), flows=flows)) == outside_ci.APPLIES


@pytest.mark.parametrize(
    "flows",
    [{"workflows": None}, {"workflows": [], "total_count": 3}, {}, [None], [{"state": "active"}], [{"path": "a.yml"}]],
)
def test_a_list_that_is_cut_or_out_of_form_is_unread(flows: Any) -> None:
    assert said(Client(repository(), flows=flows)).startswith(outside_ci.UNREAD)


@pytest.mark.parametrize(
    ("client", "expected"),
    [
        (Client(GitHubAppError("not_found")), "unread:not_found"),
        (Client(repository(), issues=(GraphQLIssue("FORBIDDEN", ()),)), "unread:workflows_unread"),
        (Client(repository(), flows=GitHubAppError("timeout")), "unread:timeout"),
        (
            Client(
                repository(head=tree(ci=ON_PULL)),
                enabled=GitHubAppError("forbidden", message="dfx_app permission_missing"),
            ),
            "unread:permission_missing",
        ),
        (Client(repository(head=tree(ci=ON_PULL)), enabled=GitHubAppError("Odd code")), "unread:failed"),
        # Actions that is off says it, whatever the workflows are
        (Client(GitHubAppError("not_found"), enabled=False), outside_ci.ACTIONS_OFF),
    ],
)
def test_a_failed_read_names_its_code(client: Client, expected: str) -> None:
    assert said(client) == expected


def test_a_client_without_the_permission_and_a_read_without_a_base_are_unread() -> None:
    full = Client(repository(head=tree(ci=ON_PULL)))
    assert said(SimpleNamespace(graphql=full.graphql, rest=full.rest)) == "unread:permission_missing"
    assert said(full, base_ref=None) == "unread:base_unread"


@pytest.mark.parametrize("code", sorted(outside_ci.HOLDING))
@pytest.mark.parametrize("part", ["repository", "enabled"])
def test_a_rate_limit_ends_the_pass(code: str, part: str) -> None:
    client = Client(repository(head=tree(ci=ON_PULL)))
    setattr(client, part, GitHubAppError(code))
    with pytest.raises(GitHubAppError):
        said(client)


def test_a_verdict_is_kept_for_its_time_and_an_unread_one_never() -> None:
    memo = outside_ci.Memo()
    client = Client(repository())
    assert said(client, memo) == said(client, memo) == outside_ci.NO_WORKFLOW
    assert client.asked == ["graphql", "rest"]
    later = NOW + timedelta(seconds=outside_ci.MEMO_SECONDS)
    client.repository = None
    assert said(client, memo, later).startswith(outside_ci.UNREAD)
    client.repository = repository()
    assert said(client, memo, later) == outside_ci.NO_WORKFLOW
    for number in range(outside_ci.MEMO_MAX):
        memo.keep((REPO, str(number), "develop"), NOW, outside_ci.APPLIES)
    assert len(memo.kept) <= outside_ci.MEMO_MAX


@pytest.mark.parametrize(
    "other",
    [
        {"head_ref": "develop"},
        {"head_ref": None},
        {"base_ref": "main"},
        {"light_workflows": [".github/workflows/light.yml"]},
        {"light_unread": True},
        {"guard_file": None},
    ],
)
def test_two_pull_requests_share_a_verdict_only_where_all_it_depends_on_is_the_same(other: dict[str, Any]) -> None:
    """Red before for the branch: two branches at one commit shared the verdict, though `push` is judged by the name."""
    memo = outside_ci.Memo()
    client = Client(repository(head=tree(ci="on:\n  push:\n    branches: [develop]")))
    assert said(client, memo) == outside_ci.NO_WORKFLOW
    client.asked.clear()
    assert said(client, memo, **other) == said(client, **other)
    assert client.asked.count("graphql") == 2
    client.asked.clear()
    assert said(client, memo) == outside_ci.NO_WORKFLOW
    assert client.asked == []


def test_a_fresh_read_takes_no_kept_verdict_and_leaves_none_when_it_fails() -> None:
    memo = outside_ci.Memo()
    client = Client(repository(head=tree(ci=ON_PULL)), enabled=False)

    def again() -> str:
        return asyncio.run(outside_ci.verdict(client, REPO, FACTS, NOW, memo, fresh=True))

    assert said(client, memo) == outside_ci.ACTIONS_OFF
    client.enabled = True
    assert said(client, memo) == outside_ci.ACTIONS_OFF
    assert again() == said(client, memo) == outside_ci.APPLIES
    client.enabled = GitHubAppError("throttled")
    with pytest.raises(GitHubAppError):
        again()
    assert memo.kept == {}


@pytest.mark.parametrize(
    ("facts", "expected"),
    [
        ({"checks": "none", "no_ci": "actions_off"}, True),
        ({"checks": "none", "no_ci": "no_workflow"}, True),
        ({"checks": "none", "no_ci": "applies"}, False),
        ({"checks": "none", "no_ci": "unread:failed"}, False),
        ({"checks": "none"}, False),
        ({"checks": "pending", "no_ci": "actions_off"}, False),
        (None, False),
    ],
)
def test_only_a_verdict_beside_no_check_stands_in(facts: Any, expected: bool) -> None:
    assert outside_ci.stands(facts) is expected


class Pool:
    """A pool whose rows know the numbers `known` of the own repository."""

    def __init__(self, *known: int) -> None:
        self.known = known

    @contextmanager
    def connection(self) -> Any:
        yield self

    @contextmanager
    def transaction(self) -> Any:
        yield self

    def execute(self, _statement: str, _params: Any = None) -> SimpleNamespace:
        return SimpleNamespace(fetchall=lambda: [(number,) for number in self.known])


def first(client: Any, line: str, *known: int) -> bool:
    return bool(asked_for(client, line, *known))


def asked_for(client: Any, line: str, *known: int) -> list[str]:
    body = f"EN: x\n\n## Depends on\n\n- Merge order: {line}\n"
    org = UUID(int=1)
    return asyncio.run(outside_order.unmerged(cast(Any, Pool(*known)), client, org, (REPO, 7), body))


@pytest.mark.parametrize(
    ("state", "expected"), [("OPEN", True), ("MERGED", False), ("CLOSED", False), (None, False), ("odd", True)]
)
def test_an_earlier_pull_request_without_a_row_holds_while_github_shows_it_open(state: Any, expected: bool) -> None:
    found = {"p3": None if state is None else {"state": state}}
    for line in ("after #3", "after other#3", "after someone/else#3"):
        issues = (GraphQLIssue("NOT_FOUND", ()),) if state is None else ()
        assert first(Client(found, issues=issues), line) is expected


def test_the_rows_of_the_hub_answer_without_a_read() -> None:
    client = Client({"p3": {"state": "OPEN"}})
    assert first(client, "after #3", 3) is False
    assert first(client, "none, it stands alone") is False
    assert client.asked == []


@pytest.mark.parametrize(
    "client",
    [
        Client(GitHubAppError("forbidden")),
        Client(None),
        Client({}),
        Client({"p3": None}),
        Client({"p3": "MERGED"}),
        Client({"p3": {"state": "MERGED"}}, issues=(GraphQLIssue("FORBIDDEN", ()),)),
    ],
)
def test_an_earlier_one_that_does_not_read_holds(client: Client) -> None:
    assert first(client, "after #3") is True


def test_the_hold_names_every_pull_request_it_asked_for() -> None:
    client = Client({"p3": {"state": "OPEN"}, "p4": {"state": "MERGED"}, "p5": {"state": "OPEN"}})
    assert asked_for(client, "after #3, #4 and Someone/Else#5", 4) == ["example-org/outside#3", "someone/else#5"]


def test_a_rate_limit_ends_the_pass_of_the_earlier_ones_too() -> None:
    with pytest.raises(GitHubAppError):
        first(Client(GitHubAppError("throttled")), "after #3")


def test_a_text_that_names_too_many_repositories_waits() -> None:
    client = Client({})
    names = ", ".join(f"r{number}#3" for number in range(outside_order.REPOS_MAX + 1))
    assert first(client, f"after {names}") is True
    assert client.asked == []
