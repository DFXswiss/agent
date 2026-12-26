"""U-RUN-github (ADR-2032 pull request B): the text rule of `github.update_pull_request` and its executor's first read,
where no decision rests on it, take the pull request's facts from the hub (`agent_runner.github.hubpull.facts`) and
send no read of it to GitHub while the hub keeps them fresh; with stale or unkept facts, a field the hub keeps none of,
a release pull request, an older hub or the switch `hub_pull_facts` off (`400`) and a hub out of reach they read GitHub
exactly as before, and the decisions GitHub guards with no expected state (the draft state, the company App's label
difference, the label `ci` before a Review 1, a retried attempt) always read GitHub. Against the GitHub double and a
real PostgreSQL, and with recording clients where only the decision matters."""

from __future__ import annotations

import asyncio
import contextlib
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.github import a38, comments, hubpull, pull_update, text_gate
from agent_runner.github.op_prechecks import PRECHECKS
from agent_runner.operations.extensions import OperationFailed
from agent_runner.sync.http import HubRefusal, HubTransportError

from ..credentials.kit import Env
from .conftest import REPO, GitHub
from .test_executors import execute, precheck_request, with_env
from .test_hubpull import SESSION, Hub
from .test_pull_update import MAY_LABEL, pull_of
from .test_review_once import HEAD, checked, review_body

PULL = f"/repos/{REPO}/pulls/1"
NOW = "2026-12-23T10:00:00.000Z"
FACTS = {
    "number": 1,
    "title": "01a2a2dd - Fewer GitHub requests",
    "state": "open",
    "draft": True,
    "labels": ["bug"],
    "author": "someone",
    "node_id": "PR_kwDO1",
    "head": {"ref": "feature", "sha": HEAD},
    "base": "main",
    "changed_files": 2,
    "release": False,
    "default_branch": "main",
    "as_of": NOW,
}
NOT_HELD = [
    {"kept": False, "reason": "stale"},
    {"kept": False, "reason": "written"},  # the hub may not have read the task's own write yet
    {"kept": True, "facts": {**FACTS, "release": True}},  # GitHub decides a release pull request
    {"kept": True, "facts": {**FACTS, "default_branch": None}},
    {"kept": True, "facts": {**FACTS, "number": 2}},
    # a field outside the contract: never a default, GitHub answers (`hubpull._rest`)
    {"kept": True, "facts": {**FACTS, "title": None}},
    {"kept": True, "facts": {**FACTS, "state": "reopened"}},
    {"kept": True, "facts": {**FACTS, "draft": "yes"}},
    {"kept": True, "facts": {**FACTS, "author": 7}},
    {"kept": True, "facts": {**FACTS, "base": ""}},
    {"kept": True, "facts": {**FACTS, "labels": "bug"}},
    {"kept": True, "facts": {**FACTS, "labels": ["bug", 7]}},
    {"kept": True, "pull": {}},  # the brief answer of a hub that ignored the query
    HubRefusal(400, "request_invalid"),  # the switch off, or a hub of before the query
    HubRefusal(404, "not_found"),  # a hub of before the route
    HubTransportError("unreachable"),
]


def use(monkeypatch: pytest.MonkeyPatch, answer: Any) -> Hub:
    hub = Hub(answer)
    monkeypatch.setattr(hubpull, "runtime", lambda _context: SimpleNamespace(client=hub))
    return hub


class Client:
    """A GitHub client that records its reads and answers the pull request of `pull`."""

    def __init__(self, pull: dict[str, Any]) -> None:
        self.pull = pull
        self.calls: list[str] = []

    async def request(self, method: str, path: str, **_kw: Any) -> Any:
        self.calls.append(f"{method} {path}")
        return SimpleNamespace(data=self.pull, status=200, headers={})


# --- the shape -------------------------------------------------------------------------------------------------------


def test_the_hub_s_facts_in_the_shape_of_github_s_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    """The asking operation is named in the query; a merged pull request is GitHub's `closed` with `merged` true, and a
    field the caller needs that the hub keeps none of sends it to GitHub."""
    holder = SimpleNamespace(context=None, session=SimpleNamespace(id=SESSION), operation=SimpleNamespace(id="op"))
    hub = use(monkeypatch, {"kept": True, "facts": FACTS})
    found = asyncio.run(hubpull.facts(holder, REPO, 1, ("node_id", "changed_files")))
    assert hub.calls == [f"GET /v1/device/core-pulls/{REPO}/1?session={SESSION}&operation=op"]
    assert found == {
        "number": 1,
        "title": FACTS["title"],
        "state": "open",
        "merged": False,
        "draft": True,
        "labels": [{"name": "bug"}],
        "head": {"ref": "feature", "sha": HEAD},
        "base": {"ref": "main", "repo": {"default_branch": "main"}},
        "user": {"login": "someone"},
        "html_url": f"https://github.com/{REPO}/pull/1",
        "node_id": "PR_kwDO1",
        "changed_files": 2,
    }
    use(monkeypatch, {"kept": True, "facts": {**FACTS, "state": "merged", "node_id": None, "changed_files": None}})
    merged = asyncio.run(hubpull.facts(holder, REPO, 1))
    assert merged is not None
    assert (merged["state"], merged["merged"], "node_id" in merged, "changed_files" in merged) == (
        "closed",
        True,
        False,
        False,
    )
    assert asyncio.run(hubpull.facts(holder, REPO, 1, ("node_id",))) is None


@pytest.mark.parametrize("answer", NOT_HELD)
def test_what_the_hub_does_not_hold_is_read_at_github(monkeypatch: pytest.MonkeyPatch, answer: Any) -> None:
    holder = SimpleNamespace(context=None, session=SimpleNamespace(id=SESSION), operation=SimpleNamespace(id="op"))
    use(monkeypatch, answer)
    assert asyncio.run(hubpull.facts(holder, REPO, 1)) is None


# --- github.update_pull_request: the pre-check's text gate and the executor --------------------------------------


def test_the_text_gate_reads_the_pull_request_from_the_hub(
    store_dsn: str, github: GitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-037: the base, the release flag and the count of changed files of the text rule come from the hub; without the
    count (or with the switch off) GitHub answers; the Ready target (`need` None) always reads GitHub."""

    async def body(env: Env) -> None:
        request = precheck_request(env, "github.update_pull_request", {"repo": REPO, "number": 1, "body": "x"})
        client = Client({"number": 1})
        use(monkeypatch, {"kept": True, "facts": FACTS})
        found = await text_gate._pull_of(client, request, ("changed_files",))  # type: ignore[arg-type]
        assert found is not None
        assert (found["base"]["ref"], found["changed_files"], client.calls) == ("main", 2, [])
        use(monkeypatch, {"kept": True, "facts": {**FACTS, "changed_files": None}})
        assert await text_gate._pull_of(client, request, ("changed_files",)) == {"number": 1}  # type: ignore[arg-type]
        use(monkeypatch, HubRefusal(400, "request_invalid"))
        assert await text_gate._pull_of(client, request, ()) == {"number": 1}  # type: ignore[arg-type]
        hub = use(monkeypatch, {"kept": True, "facts": FACTS})
        assert await text_gate._pull_of(client, request) == {"number": 1}  # type: ignore[arg-type]
        assert hub.calls == []
        assert client.calls == [f"GET {PULL}"] * 3

    with_env(store_dsn, github, body)


def test_an_update_with_fresh_facts_reads_the_pull_request_nowhere_at_github(
    store_dsn: str, github: GitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-062 twice: the facts stand in for step 1 of a first attempt without `draft` whose labels are one
    replacement, and the writes' own answers for step 5."""
    hub = use(monkeypatch, {"kept": True, "facts": FACTS})

    async def body(env: Env) -> None:
        params = {"repo": REPO, "number": 1, "title": "Fix the login", "labels": ["bug", "ui"]}
        result = await execute(env, "github.update_pull_request", params, data=MAY_LABEL)
        assert (result["title"], result["labels"], result["state"]) == ("Fix the login", ["bug", "ui"], "open")
        assert github.journal() == [f"PATCH {PULL}", f"PATCH /repos/{REPO}/issues/1"]
        assert len(hub.calls) == 1
        assert "&operation=" in hub.calls[0]

    with_env(store_dsn, github, body)


def test_a_label_replacement_takes_title_state_and_draft_from_github_s_answer(
    store_dsn: str, github: GitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D2: the result of a labels-only replacement is GitHub's issue answer, never the hub's older title, state or
    draft state (the facts say another title and a draft; GitHub's pull request is neither)."""
    use(monkeypatch, {"kept": True, "facts": FACTS})

    async def body(env: Env) -> None:
        params = {"repo": REPO, "number": 1, "labels": ["bug"]}
        result = await execute(env, "github.update_pull_request", params, data=MAY_LABEL)
        stored = pull_of(github)
        assert (result["title"], result["draft"], result["labels"]) == (stored["title"], False, ["bug"])
        assert result["title"] != FACTS["title"]
        assert github.journal() == [f"PATCH /repos/{REPO}/issues/1"]

    with_env(store_dsn, github, body)


@pytest.mark.parametrize(
    ("params", "data", "attempt"),
    [
        ({"repo": REPO, "number": 1, "draft": True}, MAY_LABEL, 1),  # the mutation decides on the draft state
        ({"repo": REPO, "number": 1, "draft": False}, MAY_LABEL, 1),  # the Ready refusal decides on it
        ({"repo": REPO, "number": 1, "labels": ["bug"]}, {}, 1),  # the company App's difference decides on labels
        ({"repo": REPO, "number": 1, "title": "Fix the login"}, {}, 2),  # a retry sees an earlier attempt's writes
    ],
)
def test_where_a_decision_rests_on_step_1_github_answers_and_the_hub_is_not_asked(
    store_dsn: str,
    github: GitHub,
    monkeypatch: pytest.MonkeyPatch,
    *,
    params: dict[str, Any],
    data: dict[str, Any],
    attempt: int,
) -> None:
    """D1, D4: with fresh facts an update with `draft` true or false, a label update through the company App's
    difference and a second attempt still read the pull request at GitHub first and send no query of the facts."""
    hub = use(monkeypatch, {"kept": True, "facts": FACTS})

    async def body(env: Env) -> None:
        # a refusal after the read is allowed here (the Ready rule without the hub's acceptance, no App on the device)
        with contextlib.suppress(OperationFailed):
            await execute(env, "github.update_pull_request", params, data=data, attempt=attempt)
        assert github.journal()[0] == f"GET {PULL}"
        assert hub.calls == []

    with_env(store_dsn, github, body)


def test_step_5_reads_github_where_the_write_answers_do_not_suffice() -> None:
    """`_labelled`: the issue answer alone gives the result only with number, address, title, state, draft state and
    labels; `_listed`: a label step's list is enough only on top of the text `PATCH`'s whole answer; `_gate_base`:
    the gate's default branch is named by a pull request answer, never by an issue answer."""
    pulled = {"number": 1, "html_url": f"https://github.com/{REPO}/pull/1", "title": "old", "draft": True}
    issue = {**pulled, "title": "new", "state": "open", "draft": False, "labels": [{"name": "bug"}]}
    assert pull_update._labelled(None, issue) == issue  # a label replacement alone needs no read
    assert pull_update._labelled({**pulled, "base": {"ref": "main"}}, issue) == {**issue, "base": {"ref": "main"}}
    for part in pull_update.ISSUE_FIELDS:
        assert pull_update._labelled(None, {name: value for name, value in issue.items() if name != part}) is None
    assert pull_update._labelled(None, [{"name": "bug"}]) is None  # a list of labels names no title or state
    labels = [{"name": "bug"}]
    assert pull_update._listed(pulled, labels) == {**pulled, "labels": labels}
    assert pull_update._listed(None, labels) is None  # a label step without a text update: step 5 reads
    assert pull_update._gate_base({"base": {"repo": {"default_branch": "main"}}})
    assert not pull_update._gate_base(issue)


SWITCH_OFF = HubRefusal(400, "request_invalid")
"""The hub's answer to the query of the facts while the switch `hub_pull_facts` is off (and from an older hub)."""


@pytest.mark.parametrize(
    ("params", "data", "sent"),
    [
        ({"title": "Fix the login"}, {}, [f"GET {PULL}", f"PATCH {PULL}"]),
        ({"body": "Closes #17."}, {}, [f"GET {PULL}", f"PATCH {PULL}"]),
        ({"labels": ["bug"]}, MAY_LABEL, [f"GET {PULL}", f"PATCH /repos/{REPO}/issues/1"]),
        (
            {"title": "Fix the login", "labels": ["bug"]},
            MAY_LABEL,
            [f"GET {PULL}", f"PATCH {PULL}", f"PATCH /repos/{REPO}/issues/1"],
        ),
        ({"draft": True}, {}, [f"GET {PULL}", "POST /graphql", f"GET {PULL}"]),  # `isDraft` alone is no result
    ],
)
def test_with_the_switch_off_the_read_after_the_write_ends_where_github_s_answers_suffice(
    store_dsn: str,
    github: GitHub,
    monkeypatch: pytest.MonkeyPatch,
    *,
    params: dict[str, Any],
    data: dict[str, Any],
    sent: list[str],
) -> None:
    """Item 1 (always, independent of the switch): an update of the title or text, a label replacement and both
    together read the pull request once before the write and never after it; `draft` alone still reads after it."""
    use(monkeypatch, SWITCH_OFF)

    async def body(env: Env) -> None:
        await execute(env, "github.update_pull_request", {"repo": REPO, "number": 1, **params}, data=data)
        assert github.journal() == sent

    with_env(store_dsn, github, body)


# --- one read of the pull request per operation and phase, whatever the switch ----------------------------------


def test_an_update_with_text_labels_and_draft_reads_the_pull_request_once(store_dsn: str, github: GitHub) -> None:
    """The executor reads the pull request once (step 1) and builds the result from the writes' own answers: the text
    `PATCH`, the issue `PATCH` of the labels and the mutation's draft state - no read after the writes. The hub's facts
    play no part (`draft` is set, `pull_update.hub_may_answer`): this holds whatever the switch."""

    async def body(env: Env) -> None:
        params = {"repo": REPO, "number": 1, "title": "Fix the login", "labels": ["bug"], "draft": True}
        result = await execute(env, "github.update_pull_request", params, data=MAY_LABEL)
        assert (result["title"], result["labels"], result["draft"]) == ("Fix the login", ["bug"], True)
        assert github.journal() == [f"GET {PULL}", f"PATCH {PULL}", f"PATCH /repos/{REPO}/issues/1", "POST /graphql"]

    with_env(store_dsn, github, body)


def test_the_pre_check_reads_the_pull_request_once_for_all_its_steps(store_dsn: str, github: GitHub) -> None:
    """Within one pre-check the text rule, the Ready target and the facts of the label `ci` take the same answer of the
    pull request (`text_gate._SEEN`): one read, where each step read it before; a second pre-check reads it again."""

    async def body(env: Env) -> None:
        params = {"repo": REPO, "number": 1, "title": "01a2a2dd - Fix the login", "draft": False, "labels": ["ci"]}
        await PRECHECKS["github.update_pull_request"](precheck_request(env, "github.update_pull_request", params))
        assert github.journal().count(f"GET {PULL}") == 1
        await PRECHECKS["github.update_pull_request"](precheck_request(env, "github.update_pull_request", params))
        assert github.journal().count(f"GET {PULL}") == 2  # never shared between operations

    with_env(store_dsn, github, body)


def test_the_guard_reads_once_and_the_label_decision_reads_again_at_its_instant() -> None:
    """Within the guard's check a repeated read of the pull request is answered from the first (`a38.GuardApi.kept`);
    the label decision after the check reads GitHub again (ADR-983, ADR-1145): a `ci` set meanwhile is seen."""
    pull = {"draft": True, "state": "open", "labels": [], "head": {"sha": HEAD}}

    async def main() -> tuple[bool, list[str]]:
        client = Client(pull)
        api = a38.GuardApi(client, asyncio.get_running_loop(), PULL)  # type: ignore[arg-type]
        first = await asyncio.to_thread(api.request, "GET", PULL)
        again = await asyncio.to_thread(api.request, "GET", PULL)
        assert first == again == (200, pull, {})
        assert client.calls == [f"GET {PULL}"]
        client.pull = {**pull, "labels": [{"name": "ci"}]}  # set on GitHub after the guard's read
        wanted = await comments.label_wanted(client, REPO, 1, checked(), review_body())  # type: ignore[arg-type]
        return wanted, client.calls

    assert asyncio.run(main()) == (False, [f"GET {PULL}", f"GET {PULL}"])


def test_a_label_replacement_that_newly_adds_ci_without_a_text_still_reads_after_the_write(
    store_dsn: str, github: GitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The gate of an added `ci` needs the default branch, which the issue answer does not name (`_gate_base`): the
    read after the write stays."""
    use(monkeypatch, SWITCH_OFF)

    async def body(env: Env) -> None:
        params = {"repo": REPO, "number": 1, "labels": ["ci"]}
        await execute(env, "github.update_pull_request", params, data=MAY_LABEL)
        assert github.journal()[:3] == [f"GET {PULL}", f"PATCH /repos/{REPO}/issues/1", f"GET {PULL}"]

    with_env(store_dsn, github, body)


def test_the_shared_read_is_reset_after_an_exception_inside_a_pre_check(monkeypatch: pytest.MonkeyPatch) -> None:
    """`text_gate._SEEN` lives only within one pre-check: a pre-check that raises leaves nothing behind for the next."""
    inside: list[object] = []

    async def failing(_request: object) -> frozenset[str]:
        inside.append(text_gate._SEEN.get())
        raise RuntimeError("a step of the pre-check failed")

    monkeypatch.setattr(text_gate, "review_models", failing)

    async def main() -> object:
        with pytest.raises(RuntimeError):
            await text_gate.checked(SimpleNamespace())  # type: ignore[arg-type]
        return text_gate._SEEN.get()

    assert asyncio.run(main()) is None
    assert inside == [{}]


# --- github.comment: the label `ci` before a defect-free Review 1 -----------------------------------------------


def test_the_label_decision_of_a_review_1_reads_github_even_with_fresh_facts(monkeypatch: pytest.MonkeyPatch) -> None:
    """D3 (R-050, ADR-983, ADR-1145): GitHub guards no expected state on the label `ci`, so its decision reads the pull
    request at GitHub at this instant; the hub is not asked, however fresh its facts."""
    hub = use(monkeypatch, {"kept": True, "facts": FACTS})
    client = Client({"draft": True, "state": "open", "labels": [{"name": "ci"}], "head": {"sha": HEAD}})
    wanted = asyncio.run(comments.label_wanted(client, REPO, 1, checked(), review_body()))  # type: ignore[arg-type]
    assert (wanted, client.calls, hub.calls) == (False, [f"GET {PULL}"], [])  # GitHub's answer: ci is there


# --- the end of a pull request (ADR-2032 S11) -------------------------------------------------------------------------

ENDED = "2026-12-26T09:58:12.000Z"


def outcome_of(monkeypatch: pytest.MonkeyPatch, answer: Any, repo: str = REPO) -> tuple[hubpull.Outcome | None, Hub]:
    hub = use(monkeypatch, answer)
    return asyncio.run(hubpull.outcome(None, SESSION, "op", repo, 1)), hub


@pytest.mark.parametrize("release", [False, True])
def test_the_outcome_of_a_pull_request_the_hub_keeps(monkeypatch: pytest.MonkeyPatch, release: bool) -> None:
    """Open, merged or closed with GitHub's time, the head and the base, also of a release pull request; an open one
    needs no `ended_at`, which a hub before it does not name."""
    base = {**FACTS, "release": release}
    found, hub = outcome_of(monkeypatch, {"kept": True, "facts": base})
    assert found == hubpull.Outcome("open", None, HEAD, "main")
    assert hub.calls == [f"GET /v1/device/core-pulls/{REPO}/1?session={SESSION}&operation=op"]
    at = datetime(2026, 12, 26, 9, 58, 12, tzinfo=UTC)
    for state in ("merged", "closed"):
        found, _hub = outcome_of(monkeypatch, {"kept": True, "facts": {**base, "state": state, "ended_at": ENDED}})
        assert found == hubpull.Outcome(state, at, HEAD, "main")


@pytest.mark.parametrize(
    "answer",
    [
        {"kept": False, "reason": "not_core"},
        {"kept": False, "reason": "stale"},
        {"kept": True, "facts": {**FACTS, "state": "merged"}},  # a hub before `ended_at`
        {"kept": True, "facts": {**FACTS, "state": "merged", "ended_at": None}},
        {"kept": True, "facts": {**FACTS, "state": "closed", "ended_at": "yesterday"}},
        {"kept": True, "facts": {**FACTS, "number": 2}},
        {"kept": True, "facts": {**FACTS, "state": "reopened"}},
        {"kept": True, "facts": {**FACTS, "head": None}},
        {"kept": True, "facts": {**FACTS, "base": ""}},
        {"kept": True, "facts": {**FACTS, "base": None}},
        {"kept": True},
        "text",
        HubRefusal(400, "request_invalid"),
        HubRefusal(404, "not_found"),
        HubTransportError("unreachable"),
    ],
)
def test_an_outcome_the_hub_does_not_name_is_read_at_github(monkeypatch: pytest.MonkeyPatch, answer: Any) -> None:
    assert outcome_of(monkeypatch, answer)[0] is None


def test_no_hub_and_no_repository_name_no_outcome(monkeypatch: pytest.MonkeyPatch) -> None:
    found, hub = outcome_of(monkeypatch, {"kept": True, "facts": FACTS}, repo="nameless")
    assert (found, hub.calls) == (None, [])
    monkeypatch.setattr(hubpull, "runtime", lambda _context: None)
    assert asyncio.run(hubpull.outcome(None, SESSION, "op", REPO, 1)) is None
