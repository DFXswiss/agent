"""`agent_platform.pageviews` (ADR-4749 section 4, the actions without a number): every action that had only the raw
signed call has a command that exists in the tool, checks its options before anything is sent, asks the route of its
row with the names of the hub's contract, follows the pages of a list and never takes an answer without its list for an
empty one. The commands against the real hub, as a person's agent with full access, as another person's agent and as a
revoked one, are `realhub/test_pageviews_realhub.py`."""

from __future__ import annotations

from typing import Any

import pytest

from agent_platform import cli, lookup, pageviews
from agent_platform.errors import PlatformError
from agent_runner.crypto.ids import uuid7

ORG, TASK, WG, USER, RECORD, SESSION = (uuid7() for _ in range(6))
COMMANDS = {
    "orchestrator show": "",
    "task sessions": f"--task {TASK}",
    "task ci-runs": f"--task {TASK}",
    "pulls counts": f"--org {ORG}",
    "pulls list": f"--org {ORG} --repo octo-org/Carol",
    "pulls history": f"--org {ORG}",
    "pulls all": f"--org {ORG}",
    "pulls states": f"--org {ORG}",
    "pulls overview show": f"--org {ORG}",
    "pulls overview set": f"--org {ORG} octo-org/Carol",
    "github owner show": f"--org {ORG} --owner octo-org",
    "github owner entries": f"--org {ORG} --owner octo-org",
    "pr records": f"octo-org/Carol#7 --org {ORG}",
    "pr findings": f"--org {ORG} --record {RECORD}",
}
"""Every command of the module with the least it takes."""


class Hub:
    """The account as the module uses it: scripted answers, and what was asked."""

    def __init__(self, *answers: Any) -> None:
        self.answers = list(answers)
        self.asked: list[tuple[str, str, Any]] = []

    def call(self, method: str, path: str, body: Any = None) -> dict[str, Any]:
        self.asked.append((method, path, body))
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return dict(answer)


def parsed(command: str, options: str = "") -> Any:
    return cli.build_parser().parse_args([*command.split(), *options.split()])


def ran(command: str, options: str, *answers: Any) -> tuple[dict[str, Any], list[tuple[str, str, Any]]]:
    """The command run on scripted answers: its result and what it asked."""
    hub = Hub(*answers)
    work = WORKS[command]
    return work(hub, parsed(command, options)), hub.asked


def refused(command: str, options: str, *answers: Any) -> tuple[PlatformError, list[tuple[str, str, Any]]]:
    hub = Hub(*answers)
    with pytest.raises(PlatformError) as caught:
        WORKS[command](hub, parsed(command, options))
    return caught.value, hub.asked


WORKS: dict[str, Any] = {
    "orchestrator show": lambda hub, args: pageviews.orchestrator_show(hub),
    "task sessions": pageviews.task_sessions,
    "task ci-runs": pageviews.task_ci_runs,
    "pulls counts": pageviews.pulls_counts,
    "pulls list": pageviews.pulls_list,
    "pulls history": pageviews.pulls_history,
    "pulls all": pageviews.pulls_all,
    "pulls states": pageviews.pulls_states,
    "pulls overview show": pageviews.overview_show,
    "pulls overview set": pageviews.overview_set,
    "github owner show": pageviews.owner_show,
    "github owner entries": pageviews.owner_entries,
    "pr records": pageviews.pr_records,
    "pr findings": pageviews.pr_findings,
}
ANSWERS: dict[str, dict[str, Any]] = {
    "orchestrator show": {"orchestrator": None, "orchestrators": []},
    "task sessions": {"sessions": [], "next_before": None, "total": 0},
    "task ci-runs": {"runs": [], "next_before": None, "total": 0, "waiting": [], "waiting_next_before": None},
    "pulls counts": {"repos": [], "total": 0, "uncounted": 0, "figures": None, "counted_at": None},
    "pulls list": {"repo": "octo-org/Carol", "open": 0, "pulls": [], "more": False, "next": None, "counted_at": None},
    "pulls history": {"slot_seconds": 3600, "days": 7, "counts": {}, "points": []},
    "pulls all": {"total": 0, "uncounted": 0, "pulls": [], "more": False, "next": None, "counted_at": None},
    "pulls states": {"pulls": [], "repos": [], "next": None, "more": False},
    "pulls overview show": {"repos": ["octo-org/Carol"], "set_at": None},
    "pulls overview set": {"repos": ["octo-org/Carol"], "set_at": "2027-01-01T00:00:00.000Z"},
    "github owner show": {"owner": {"login": "octo-org"}, "repos": []},
    "github owner entries": {"owner": {"login": "octo-org"}, "entries": [], "next": None},
    "pr records": {"repo": "octo-org/Carol", "number": 7},
    "pr findings": {"record": {"id": RECORD}, "findings": [], "next": None},
}
ROUTES = {
    "orchestrator show": ("GET", "/v1/me/orchestrator"),
    "task sessions": ("GET", f"/v1/tasks/{TASK}/sessions"),
    "task ci-runs": ("GET", f"/v1/tasks/{TASK}/ci-runs"),
    "pulls counts": ("GET", f"/v1/orgs/{ORG}/pulls/open-counts?form=3"),
    "pulls list": ("GET", f"/v1/orgs/{ORG}/pulls/open-list?repo=octo-org%2FCarol&form=3"),
    "pulls history": ("GET", f"/v1/orgs/{ORG}/pulls/open-history?form=3"),
    "pulls all": ("GET", f"/v1/orgs/{ORG}/pulls/open-all?form=3"),
    "pulls states": ("GET", f"/v1/orgs/{ORG}/pulls/states"),
    "pulls overview show": ("GET", f"/v1/orgs/{ORG}/pull-overview"),
    "pulls overview set": ("PUT", f"/v1/orgs/{ORG}/pull-overview"),
    "github owner show": ("GET", f"/v1/orgs/{ORG}/github/octo-org"),
    "github owner entries": ("GET", f"/v1/orgs/{ORG}/github/octo-org/entries"),
    "pr records": ("GET", f"/v1/orgs/{ORG}/pulls/octo-org/Carol/7"),
    "pr findings": ("GET", f"/v1/orgs/{ORG}/records/{RECORD}/findings"),
}


def test_every_command_of_the_module_exists_in_the_tool() -> None:
    known = {entry.command for entry in lookup.entries(cli.build_parser())}
    assert set(COMMANDS) <= known
    assert set(COMMANDS) == set(WORKS) == set(ANSWERS) == set(ROUTES)


@pytest.mark.parametrize("command", list(COMMANDS))
def test_a_command_asks_the_route_of_its_row_once_and_answers_what_the_hub_said(command: str) -> None:
    result, asked = ran(command, COMMANDS[command], ANSWERS[command])
    method, path = ROUTES[command]
    body = {"repos": ["octo-org/Carol"]} if method == "PUT" else None
    assert asked == [(method, path, body)]
    assert result == ANSWERS[command]


@pytest.mark.parametrize("command", [name for name in COMMANDS if name != "pulls overview set"])
def test_an_answer_without_its_list_is_never_an_empty_list(command: str) -> None:
    error, _asked = refused(command, COMMANDS[command], {})
    assert (error.code, error.fields.get("reason")) == ("hub_refused", "response_invalid")


def test_the_options_carry_the_names_of_the_contract() -> None:
    options = f"--task {TASK} --parent {SESSION} --before abc_-1 --page-size 200"
    assert ran("task sessions", options, ANSWERS["task sessions"])[1][0][1] == (
        f"/v1/tasks/{TASK}/sessions?parent={SESSION}&before=abc_-1&limit=200"
    )
    options = f"--task {TASK} --page-size 20 --events 3 --sort oldest --waiting-run {RECORD} --waiting-before {SESSION}"
    assert ran("task ci-runs", options, ANSWERS["task ci-runs"])[1][0][1] == (
        f"/v1/tasks/{TASK}/ci-runs?limit=20&events=3&sort=oldest&waiting_run={RECORD}&waiting_before={SESSION}"
    )
    options = f"--org {ORG} --wg {WG} --person none --age 3d --page-size 50 --uncounted"
    assert ran("pulls counts", options, ANSWERS["pulls counts"])[1][0][1] == (
        f"/v1/orgs/{ORG}/pulls/open-counts?wg={WG}&person=none&age=3d&limit=50&form=3&show=uncounted"
    )
    options = f"--org {ORG} --kind release --state red --next person --person {USER} --age week --sort state"
    assert ran("pulls all", options, ANSWERS["pulls all"])[1][0][1] == (
        f"/v1/orgs/{ORG}/pulls/open-all?kind=release&state=red&next=person&person={USER}&age=week&sort=state&form=3"
    )
    options = f"--org {ORG} --days 30 --person hidden"
    assert ran("pulls history", options, ANSWERS["pulls history"])[1][0][1] == (
        f"/v1/orgs/{ORG}/pulls/open-history?days=30&person=hidden&form=3"
    )
    # the hub's course of `form=3` knows no workgroup: a workgroup's history is read in the form that takes one
    options = f"--org {ORG} --days 30 --wg {TASK} --person {USER}"
    assert ran("pulls history", options, ANSWERS["pulls history"])[1][0][1] == (
        f"/v1/orgs/{ORG}/pulls/open-history?days=30&wg={TASK}&person={USER}&form=2"
    )
    options = f"--org {ORG} --owner octo-org --list response-times --repo Carol --branch staging --state slow --after 3"
    assert ran("github owner entries", options, ANSWERS["github owner entries"])[1][0][1] == (
        f"/v1/orgs/{ORG}/github/octo-org/entries?list=response-times&repo=Carol&branch=staging&state=slow&after=3"
    )
    assert ran("pr records", f"octo-org/Carol#7 --org {ORG} --blockers 64", ANSWERS["pr records"])[1][0][1] == (
        f"/v1/orgs/{ORG}/pulls/octo-org/Carol/7?blockers=64"
    )
    options = f"--org {ORG} --record {RECORD} --after 2 --page-size 5 --order class"
    assert ran("pr findings", options, ANSWERS["pr findings"])[1][0][1] == (
        f"/v1/orgs/{ORG}/records/{RECORD}/findings?after=2&limit=5&order=class"
    )


@pytest.mark.parametrize(
    ("command", "options"),
    [
        ("task sessions", "--task not-an-id"),
        ("task sessions", f"--task {TASK} --page-size 201"),
        ("task sessions", f"--task {TASK} --page-size 0"),
        ("task sessions", f"--task {TASK} --before a.b"),
        ("task sessions", f"--task {TASK} --parent x"),
        ("task ci-runs", f"--task {TASK} --page-size 21"),
        ("task ci-runs", f"--task {TASK} --events 21"),
        ("task ci-runs", f"--task {TASK} --waiting-run {RECORD}"),
        ("pulls counts", "--org x"),
        ("pulls counts", f"--org {ORG} --person somebody"),
        ("pulls counts", f"--org {ORG} --wg x"),
        ("pulls counts", f"--org {ORG} --page-size 51"),
        ("pulls list", f"--org {ORG} --repo Carol"),
        ("pulls list", f"--org {ORG} --repo octo-org/Carol --after 0"),
        ("pulls all", f"--org {ORG} --repo octo-org/"),
        ("pulls all", f"--org {ORG} --after 7"),
        ("pulls states", f"--org {ORG} --after 7"),
        ("pulls overview set", f"--org {ORG}"),
        ("pulls overview set", f"--org {ORG} --clear octo-org/Carol"),
        ("pulls overview set", f"--org {ORG} octo-org/Carol octo-org/carol"),
        ("pulls overview set", f"--org {ORG} Carol"),
        ("pulls overview set", f"--org {ORG} octo-org/.."),
        ("github owner show", f"--org {ORG} --owner octo/org"),
        ("github owner show", f"--org {ORG} --owner octo-org --page-size 51"),
        ("github owner entries", f"--org {ORG} --owner octo-org --repo octo-org/Carol"),
        ("pr records", f"Carol#7 --org {ORG}"),
        ("pr records", f"octo-org/Carol#7 --org {ORG} --blockers 65"),
        ("pr findings", f"--org {ORG} --record x"),
        ("pr findings", f"--org {ORG} --record {RECORD} --after 51"),
    ],
)
def test_an_option_outside_the_contract_is_refused_before_anything_is_sent(command: str, options: str) -> None:
    error, asked = refused(command, options)
    assert error.code == "invalid_argument"
    assert asked == []


def test_the_parser_refuses_a_word_outside_an_enum() -> None:
    for command, options in (
        ("pulls counts", f"--org {ORG} --age week"),
        ("pulls all", f"--org {ORG} --kind other"),
        ("pulls history", f"--org {ORG} --days 2"),
        ("github owner entries", f"--org {ORG} --owner octo-org --list other"),
        ("pr findings", f"--org {ORG} --record {RECORD} --order newest"),
    ):
        with pytest.raises(PlatformError) as caught:
            parsed(command, options)
        assert caught.value.code == "invalid_argument"


def test_the_setting_of_the_overview_is_sent_whole_and_cleared_on_purpose() -> None:
    names = [f"octo-org/repo-{index}" for index in range(pageviews.MAX_OVERVIEW)]
    assert pageviews.overview_repos(names, False) == names
    with pytest.raises(PlatformError):
        pageviews.overview_repos([*names, "octo-org/one-more"], False)
    stored = {"repos": [], "set_at": "2027-01-01T00:00:00.000Z"}
    result, asked = ran("pulls overview set", f"--org {ORG} --clear", stored)
    assert asked == [("PUT", f"/v1/orgs/{ORG}/pull-overview", {"repos": []})]
    assert result == stored


def test_a_refusal_of_the_hub_is_the_failure_of_the_command() -> None:
    """Nothing turns it into a success or an empty list: an admin's write a member sends stays refused."""
    denied = PlatformError("hub_refused", hub_error="forbidden", status=403)
    error, asked = refused("pulls overview set", f"--org {ORG} octo-org/Carol", denied)
    assert error is denied
    assert asked == [("PUT", f"/v1/orgs/{ORG}/pull-overview", {"repos": ["octo-org/Carol"]})]
    missing = PlatformError("hub_refused", hub_error="not_found", status=404)
    assert refused("pulls counts", f"--org {ORG}", missing)[0] is missing


def test_all_follows_the_cursor_and_keeps_the_first_pages_fields() -> None:
    first = {"pulls": [{"number": 1}], "repos": [{"repo": "octo-org/Carol"}], "next": SESSION, "more": True}
    second = {"pulls": [{"number": 2}], "repos": [], "next": RECORD, "more": True}
    third = {"pulls": [{"number": 3}], "repos": [], "next": None, "more": False}
    result, asked = ran("pulls states", f"--org {ORG} --all", first, second, third)
    assert [path for _method, path, _body in asked] == [
        f"/v1/orgs/{ORG}/pulls/states",
        f"/v1/orgs/{ORG}/pulls/states?after={SESSION}",
        f"/v1/orgs/{ORG}/pulls/states?after={RECORD}",
    ]
    assert result == {
        "pulls": [{"number": 1}, {"number": 2}, {"number": 3}],
        "repos": [{"repo": "octo-org/Carol"}],
        "next": None,
        "more": False,
        "pages": 3,
    }


def test_all_pages_a_list_with_a_cursor_alone() -> None:
    first = {"sessions": [{"id": 1}], "next_before": "c1", "total": 2}
    second = {"sessions": [{"id": 2}], "next_before": None, "total": 2}
    result, asked = ran("task sessions", f"--task {TASK} --all --page-size 1", first, second)
    assert [path for _method, path, _body in asked] == [
        f"/v1/tasks/{TASK}/sessions?limit=1",
        f"/v1/tasks/{TASK}/sessions?before=c1&limit=1",
    ]
    assert result == {"sessions": [{"id": 1}, {"id": 2}], "next_before": None, "total": 2, "pages": 2}


def test_without_all_one_page_is_read_and_its_cursor_stays() -> None:
    first = {"sessions": [{"id": 1}], "next_before": "c1", "total": 2}
    result, asked = ran("task sessions", f"--task {TASK}", first)
    assert (len(asked), result) == (1, first)


def test_all_stops_at_its_bound_and_keeps_the_hubs_cursor() -> None:
    pages = [
        {"entries": [{"row": index}], "owner": {"login": "octo-org"}, "next": index + 1}
        for index in range(1, pageviews.MAX_PAGES + 2)
    ]
    result, asked = ran("github owner entries", f"--org {ORG} --owner octo-org --all", *pages)
    assert len(asked) == pageviews.MAX_PAGES
    assert (result["pages"], len(result["entries"]), result["next"]) == (
        pageviews.MAX_PAGES,
        pageviews.MAX_PAGES,
        pageviews.MAX_PAGES + 1,
    )


@pytest.mark.parametrize(
    "pages",
    [
        [{"pulls": [], "repos": [], "next": None, "more": True}],
        [{"pulls": [], "repos": [], "next": SESSION, "more": True}, {"pulls": [], "next": SESSION, "more": True}],
        [{"pulls": [], "repos": [], "next": ["x"], "more": True}],
        [{"pulls": [], "repos": [], "next": SESSION, "more": True}, {"repos": []}],
    ],
)
def test_a_cursor_that_does_not_move_or_a_cut_page_is_no_shorter_list(pages: list[dict[str, Any]]) -> None:
    error, _asked = refused("pulls states", f"--org {ORG} --all", *pages)
    assert (error.code, error.fields.get("reason")) == ("hub_refused", "response_invalid")


def test_the_records_of_another_pull_request_are_not_taken() -> None:
    error, _asked = refused("pr records", f"octo-org/Carol#7 --org {ORG}", {"repo": "octo-org/Carol", "number": 8})
    assert error.fields.get("reason") == "response_invalid"
