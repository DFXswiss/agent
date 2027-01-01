"""PR-2279: the address of a pull request's page as the first line of the text the runner writes
(`agent_runner.github.pull_page`), the registration's fact and the hub's answer (`agent_runner.operations.register`),
and the two executors that write a text (`pulls.create_pull_request`, `pull_update.update_pull_request`), with and
without the hub's answer."""

from __future__ import annotations

import asyncio
import io
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.github import pull_page, pull_text, pull_update, pulls, text_rules
from agent_runner.github.client import GitHubError
from agent_runner.operations import register

REPO = "DFXswiss/agent"
PREFIX = "https://agent.example.org/github/DFXswiss/agent/pull/"
LINE = PREFIX + "12"


# ------------------------------------------------------------------------------------------------- the pure parts


def test_the_fact_is_named_from_limits_api_11_only_while_the_hub_publishes_its_switch_on() -> None:
    """Review 2 of a874790: with the switch off the registration is the one before the feature (no repository name)."""
    assert pull_page.hub_takes({"limits": {"api": 11, "pull_page_link": True}})
    assert pull_page.hub_takes({"limits": {"api": 12, "pull_page_link": True}})
    refused: list[dict[str, Any] | None] = [
        None,
        {},
        {"limits": {"api": 11}},  # switch absent
        {"limits": {"api": 11, "pull_page_link": False}},  # switch off
        {"limits": {"api": 11, "pull_page_link": "true"}},  # not exactly true
        {"limits": {"api": 11, "pull_page_link": 1}},
        {"limits": {"api": 10, "pull_page_link": True}},  # below 11 (10: the to-dos of develop)
        {"limits": {"api": True, "pull_page_link": True}},
        {"limits": {"api": 9}},
        {"limits": {"api": True}},
        {"limits": "x"},
        {"limits": {}},
    ]
    for desired in refused:
        assert not pull_page.hub_takes(desired), desired


def test_the_fact_names_the_repository_of_a_creation_and_of_a_change_of_the_text() -> None:
    assert pull_page.facts_of(pull_page.CREATE, {"repo": REPO}) == {"repo": REPO}
    assert pull_page.facts_of(pull_page.UPDATE, {"repo": REPO, "number": 3, "body": "x"}) == {"repo": REPO}
    # an update that does not change the text, another type, a repository out of form: no fact
    assert pull_page.facts_of(pull_page.UPDATE, {"repo": REPO, "number": 3, "title": "t"}) is None
    assert pull_page.facts_of("github.comment", {"repo": REPO, "body": "x"}) is None
    assert pull_page.facts_of(pull_page.CREATE, {"repo": "no repo"}) is None
    assert pull_page.facts_of(pull_page.CREATE, {}) is None


def test_the_registration_names_the_fact_only_towards_a_hub_that_takes_it() -> None:
    params = {"repo": REPO, "head": "fix", "base": "develop", "title": "t", "draft": True}
    assert register.page_field(pull_page.CREATE, params, enabled=True) == {"pull_page": {"repo": REPO}}
    assert register.page_field(pull_page.CREATE, params, enabled=False) == {}
    assert register.page_field("github.comment", params, enabled=True) == {}


def test_the_answer_is_parsed_and_anything_else_is_refused() -> None:
    assert pull_page.parse(None) is None
    assert pull_page.parse({"prefix": PREFIX}) == PREFIX
    assert (
        pull_page.parse({"prefix": "http://localhost:8080/github/o/r/pull/"})
        == "http://localhost:8080/github/o/r/pull/"
    )
    for value in (
        {"prefix": LINE},  # with a number
        {"prefix": "ftp://agent.example.org/github/o/r/pull/"},
        {"prefix": PREFIX, "more": 1},
        {"prefix": 7},
        "x",
        {"prefix": "https://agent.example.org/github/o/r/pull/" + "x" * 600},
    ):
        with pytest.raises(ValueError, match="decision"):
            pull_page.parse(value)


def test_the_decision_of_the_hub_carries_the_prefix() -> None:
    decision = register.parse_decision({"state": "accepted", "pull_page": {"prefix": PREFIX}})
    assert decision.pull_page == PREFIX
    assert register.parse_decision({"state": "accepted"}).pull_page is None
    with pytest.raises(ValueError, match="decision"):
        register.parse_decision({"state": "accepted", "pull_page": {"prefix": "x"}})
    with pytest.raises(ValueError, match="decision"):
        register.parse_decision({"state": "rejected", "error_code": "params_invalid", "pull_page": {"prefix": PREFIX}})


def test_the_kept_prefix_is_read_from_the_checks() -> None:
    assert pull_page.kept({"pull_page": PREFIX}) == PREFIX
    assert pull_page.kept({"pull_page": "x"}) is None
    assert pull_page.kept({}) is None
    assert pull_page.kept(None) is None


@pytest.mark.parametrize(
    ("body", "written"),
    [
        (None, LINE),
        ("", LINE),
        ("EN:\nOne.", f"{LINE}\n\nEN:\nOne."),
        (f"{LINE}\n\nEN:\nOne.", f"{LINE}\n\nEN:\nOne."),
        (f"{LINE}\r\n\r\nEN:\r\nOne.", f"{LINE}\n\nEN:\r\nOne."),
        (f"{LINE}\n{LINE}\nEN:\nOne.", f"{LINE}\n\nEN:\nOne."),
        (f"{LINE} \n", LINE),
        ("\n\nEN:\nOne.", f"{LINE}\n\nEN:\nOne."),  # the session's leading blank lines are taken off
        (f"\n{LINE}\n\n{LINE}\n \nEN:\nOne.", f"{LINE}\n\nEN:\nOne."),
        (f"{LINE}\n\n\n\nEN:\nOne.", f"{LINE}\n\nEN:\nOne."),
        # another page's address is text: the line goes before it
        (f"{PREFIX}13\n\nEN:\nOne.", f"{LINE}\n\n{PREFIX}13\n\nEN:\nOne."),
        (f"EN:\n{LINE}", f"{LINE}\n\nEN:\n{LINE}"),
    ],
)
def test_the_line_is_put_first_once(body: str | None, written: str) -> None:
    assert pull_page.put_first(body, LINE) == written
    assert pull_page.put_first(written, LINE) == written  # applied again it changes nothing
    assert pull_page.first(written, LINE)


def test_the_first_line_is_compared_exactly() -> None:
    assert pull_page.first(LINE, LINE)
    assert pull_page.first(f"{LINE}\r\nrest", LINE)
    assert not pull_page.first(f"x{LINE}", LINE)
    assert not pull_page.first(f"{LINE}0", LINE)
    assert not pull_page.first(None, LINE)
    assert pull_page.address(PREFIX, 12) == LINE


# ------------------------------------------------------------------------------------------------- the executors


class Answer:
    def __init__(self, data: Any) -> None:
        self.data = data


class Client:
    """A GitHub client double: answers by method and path, records every request; `refuse` names a method whose
    request fails with GitHub's refusal."""

    def __init__(self, answers: dict[tuple[str, str], Any], *, refuse: str | None = None) -> None:
        self.answers = answers
        self.refuse = refuse
        self.seen: list[tuple[str, str, Any]] = []
        self.account = 77
        self.company_app = None

    async def request(self, method: str, path: str, *, body: Any = None, params: Any = None) -> Answer:
        self.seen.append((method, path, body))
        if method == self.refuse:
            raise GitHubError("forbidden", status=403)
        return Answer(self.answers[(method, path)])


def _pull(number: int = 12, body: str | None = None, **extra: Any) -> dict[str, Any]:
    return {
        "number": number,
        "html_url": f"https://github.com/{REPO}/pull/{number}",
        "id": 500 + number,
        "draft": True,
        "state": "open",
        "title": "01a2a311 - Title",
        "labels": [],
        "body": body,
        **extra,
    }


def _ctx(params: dict[str, Any], checked: dict[str, Any] | None, attempt: int = 1) -> SimpleNamespace:
    operation = SimpleNamespace(id="op-1", checked=checked, created_at=datetime.now(UTC), session_id=None, vm_id=None)
    return SimpleNamespace(
        params=params,
        data={},
        attempt=attempt,
        operation=operation,
        context=SimpleNamespace(log=io.StringIO(), pool=None, identity=None),
        session=SimpleNamespace(id=None),  # no session the hub keeps facts for: step 1 reads GitHub (`hubpull.facts`)
    )


CREATE = {
    "repo": REPO,
    "head": "fix",
    "base": "develop",
    "title": "01a2a311 - Title",
    "draft": True,
    "body": "EN:\nOne.",
}
LIST = ("GET", f"/repos/{REPO}/pulls")
POST = ("POST", f"/repos/{REPO}/pulls")
PATCH = ("PATCH", f"/repos/{REPO}/pulls/12")


def _create(client: Client, ctx: SimpleNamespace) -> dict[str, Any]:
    return asyncio.run(pulls.create_pull_request(ctx, client))  # type: ignore[arg-type]


def test_a_creation_with_the_hubs_answer_writes_the_text_again_with_the_line_first() -> None:
    client = Client({LIST: [], POST: _pull(body="EN:\nOne."), PATCH: _pull(body=f"{LINE}\n\nEN:\nOne.")})
    ctx = _ctx(CREATE, {"pull_page": PREFIX})
    result = _create(client, ctx)
    assert result["number"] == 12
    assert "existing" not in result
    assert [(method, path) for method, path, _ in client.seen] == [LIST, POST, PATCH]
    assert client.seen[1][2]["body"] == "EN:\nOne."  # the creation sends the session's text as before
    assert client.seen[2][2] == {"body": f"{LINE}\n\nEN:\nOne."}
    assert "outcome=written" in ctx.context.log.getvalue()


def test_a_creation_without_the_hubs_answer_is_the_one_write_it_was() -> None:
    for checked in (None, {}, {"pull_page": "not a prefix"}):
        client = Client({LIST: [], POST: _pull(body="EN:\nOne.")})
        ctx = _ctx(CREATE, checked)
        assert _create(client, ctx)["number"] == 12
        assert [(method, path) for method, path, _ in client.seen] == [LIST, POST]
        assert ctx.context.log.getvalue() == ""


def test_a_creation_without_a_text_gets_the_line_alone() -> None:
    params = {key: value for key, value in CREATE.items() if key != "body"}
    client = Client({LIST: [], POST: _pull(), PATCH: _pull(body=LINE)})
    _create(client, _ctx(params, {"pull_page": PREFIX}))
    assert client.seen[-1] == ("PATCH", PATCH[1], {"body": LINE})


def test_a_refused_second_write_keeps_the_creation_and_is_logged() -> None:
    client = Client({LIST: [], POST: _pull(body="EN:\nOne.")}, refuse="PATCH")
    ctx = _ctx(CREATE, {"pull_page": PREFIX})
    result = _create(client, ctx)
    assert result["number"] == 12
    assert "page_line operation_id=op-1 pr=12 outcome=refused:forbidden" in ctx.context.log.getvalue()


@pytest.fixture
def owned(monkeypatch: pytest.MonkeyPatch) -> None:
    """A pull request found that account 77 opened is the session's own creation: what the device keeps says so
    (`operations.creations`, whose decision `test_creations.py` tests)."""

    async def own(_ctx: Any, client: Any, pull: dict[str, Any], **_branches: str) -> bool:
        return bool(pull["user"]["id"] == client.account)

    monkeypatch.setattr(pulls, "_own", own)


@pytest.mark.usefixtures("owned")
def test_the_sessions_own_creation_found_again_gets_the_line_and_a_foreign_one_does_not() -> None:
    now = datetime.now(UTC).isoformat()
    own = _pull(body="EN:\nOne.", user={"id": 77}, created_at=now)
    client = Client({LIST: [own], PATCH: own})
    ctx = _ctx(CREATE, {"pull_page": PREFIX}, attempt=2)  # a later attempt after a lost answer
    result = _create(client, ctx)
    assert "existing" not in result
    assert client.seen[-1] == ("PATCH", PATCH[1], {"body": f"{LINE}\n\nEN:\nOne."})
    # already first: nothing is written again
    client = Client({LIST: [_pull(body=f"{LINE}\n\nEN:\nOne.", user={"id": 77}, created_at=now)]})
    ctx = _ctx(CREATE, {"pull_page": PREFIX}, attempt=2)
    _create(client, ctx)
    assert [method for method, _, _ in client.seen] == ["GET"]
    assert "outcome=present" in ctx.context.log.getvalue()
    # somebody else's pull request: adopted as it is, its text untouched
    client = Client({LIST: [_pull(body="Theirs.", user={"id": 5}, created_at=now)]})
    result = _create(client, _ctx(CREATE, {"pull_page": PREFIX}))
    assert result["existing"] is True
    assert [method for method, _, _ in client.seen] == ["GET"]


@pytest.mark.usefixtures("owned")
def test_the_found_creations_result_is_the_answer_of_its_second_write() -> None:
    """Review 2 of a874790: the session's own creation found again answers GitHub's answer to the second write, not the
    older list; the list's result stays only when nothing was written or the write was refused."""
    now = datetime.now(UTC).isoformat()
    listed = _pull(body="EN:\nOne.", user={"id": 77}, created_at=now, draft=True)
    answered = _pull(body=f"{LINE}\n\nEN:\nOne.", draft=False, id=9012)
    client = Client({LIST: [listed], PATCH: answered})
    result = _create(client, _ctx(CREATE, {"pull_page": PREFIX}, attempt=2))
    assert (result["draft"], result["id"]) == (False, 9012)
    assert "existing" not in result
    # refused: the list's result stands
    client = Client({LIST: [listed]}, refuse="PATCH")
    result = _create(client, _ctx(CREATE, {"pull_page": PREFIX}, attempt=2))
    assert (result["draft"], result["id"]) == (True, 512)
    # nothing written (no answer of the hub): the list's result stands
    client = Client({LIST: [listed]})
    result = _create(client, _ctx(CREATE, None, attempt=2))
    assert (result["draft"], result["id"]) == (True, 512)
    assert [method for method, _, _ in client.seen] == ["GET"]


UPDATE_PATH = f"/repos/{REPO}/pulls/12"


def _update(params: dict[str, Any], checked: dict[str, Any] | None) -> Client:
    client = Client({("GET", UPDATE_PATH): _pull(body="old"), ("PATCH", UPDATE_PATH): _pull()})
    asyncio.run(pull_update.update_pull_request(_ctx(params, checked), client))  # type: ignore[arg-type]
    return client


def test_a_change_of_the_text_keeps_the_line_first_whatever_the_session_sent() -> None:
    for sent in ("EN:\nNew.", f"{LINE}\n\nEN:\nNew.", f"{LINE}\n{LINE}\nEN:\nNew."):
        client = _update({"repo": REPO, "number": 12, "body": sent}, {"pull_page": PREFIX})
        patched = [body for method, _, body in client.seen if method == "PATCH"]
        assert patched == [{"body": f"{LINE}\n\nEN:\nNew."}], sent


def test_a_change_without_the_hubs_answer_or_without_a_text_is_sent_as_before() -> None:
    client = _update({"repo": REPO, "number": 12, "body": "EN:\nNew."}, None)
    assert [body for method, _, body in client.seen if method == "PATCH"] == [{"body": "EN:\nNew."}]
    client = _update({"repo": REPO, "number": 12, "title": "01a2a311 - T"}, {"pull_page": PREFIX})
    assert [body for method, _, body in client.seen if method == "PATCH"] == [{"title": "01a2a311 - T"}]


# ------------------------------------------------------------------------------------------------- the published switch


RULE_TEXT = "Visible summary: at most one sentence of English, labeled `EN:` / `DE:` on their own lines.\n"


def test_the_device_takes_the_switch_the_hub_publishes_and_knows_none_before() -> None:
    """Review 1 of a0dec5f: the device's text rule skips the page line only while the hub publishes its switch on
    (`limits.pull_page_link`); no state, an older hub or any other value is off - the rule as before."""
    try:
        for desired, on in (
            ({"limits": {"api": 11, "pull_page_link": True}}, True),
            ({"limits": {"api": 11, "pull_page_link": False}}, False),
            ({"limits": {"api": 9}}, False),
            ({"limits": {"pull_page_link": "true"}}, False),
            ({}, False),
            (None, False),
        ):
            pull_page.publish(desired)
            assert pull_page.published() is on, desired
    finally:
        pull_page.publish(None)


def test_the_device_judges_a_text_with_the_page_line_by_the_published_switch() -> None:
    rule = text_rules.repo_rule(RULE_TEXT, "CONTRIBUTING.md")
    assert rule is not None
    facts = pull_text.Facts(rule, False, False)
    pull = {"title": "01a2a311 - Title", "body": f"{LINE}\n\nEN:\nOne."}
    try:
        pull_page.publish({"limits": {"pull_page_link": True}})
        assert pull_text.judged(pull, facts) == []
        pull_page.publish({"limits": {"pull_page_link": False}})
        assert {item.code for item in pull_text.judged(pull, facts)} == {"summary_labels"}
    finally:
        pull_page.publish(None)
