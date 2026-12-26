"""The organization's unique name in the links of the CI controller (ADR-2813): the hub names it in `org_names` of the
device state, the runner's CI area hands it on with `retry`, and `CiConfig.link` puts it in place of the configured
address - after each change, without a change of the configuration. The area is the real one over a device state in
memory; the rest of the runner's socket and GitHub are the doubles of `test_controller.py`."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.ci.area import NOT_READY, Area, org_behind
from agent_runner.ci.controller import Controller
from agent_runner.ci.github import Pull
from agent_runner.ci.link import LinkDown, LinkRefused
from agent_runner.ci.repos import OrgName, org_name_of

from .kit import ORG, PR_TASK, config
from .test_controller import NEW, FakeGitHub, FakeLink, _controller, _head, _tick

FOREIGN = "0193000c-0000-7000-8000-0000000000f1"
ORIGIN = "https://agent.test/o/"


def names(name: str | None, *former: str, org: str = ORG) -> dict[str, Any]:
    """The hub's names of one organization, as an entry of `org_names`."""
    return {"org_id": org, "unique_name": name, "former_names": list(former)}


def area(desired: object) -> Area:
    """The CI area of a runner whose latest device state is `desired`; `retry` needs nothing else of it."""

    async def audit(_item: Mapping[str, Any]) -> None:
        raise AssertionError("nothing is audited")

    workvms: Any = SimpleNamespace()
    return Area(workvms, audit, lambda _line: None, env=SimpleNamespace(desired=desired))


class StateLink(FakeLink):
    """The runner's socket whose `retry` is answered by the real area from `desired`."""

    def __init__(self, desired: object) -> None:
        super().__init__()
        self.desired = desired

    async def call(self, op: str, **body: Any) -> dict[str, Any]:
        found = await super().call(op, **body)
        return dict(await area(self.desired).handle(op, body)) if op == "retry" else found


def scene(tmp_path: Path, configured: str, *entries: dict[str, Any]) -> tuple[Controller, StateLink, FakeGitHub]:
    """A controller whose links lead to the organization `configured`, and a device state with `entries`."""
    control, _link, github, _clock, _logs = _controller(tmp_path, task_url=f"{ORIGIN}{configured}/t/{{task_id}}")
    link = StateLink({"state": "active", "org_names": list(entries)} if entries else {"state": "active"})
    control.link = link
    return control, link, github


def shown(github: FakeGitHub) -> set[str]:
    """What stands behind `/o/` in the links of the statuses posted so far; forgets them."""
    links = [url for *_rest, url in github.statuses]
    github.statuses.clear()
    assert links
    assert all(url is not None and url.startswith(ORIGIN) and f"/t/{PR_TASK}" in url for url in links)
    return {str(url).removeprefix(ORIGIN).split("/")[0] for url in links}


def known(control: Controller) -> OrgName | None:
    """The organization the controller knows now; a call, since a tick between two reads changes it."""
    return control.org_name


@pytest.mark.parametrize("configured", [ORG, ORG.upper(), "dfx", "DFX", "older"])
def test_the_links_follow_the_name_without_a_change_of_the_configuration(tmp_path: Path, configured: str) -> None:
    """The configuration names the ID, the current name or a former one; the first poll of a start has the name
    already, and it follows a change and a removal."""
    control, link, github = scene(tmp_path, configured, names("dfx", "older"))
    asyncio.run(control.poll())
    assert shown(github) == {"dfx"}
    link.desired = {"state": "active", "org_names": [names("dfx-swiss", "dfx", "older")]}
    _tick(control, poll=False)
    assert shown(github) == {"dfx-swiss"}
    link.desired = {"state": "active", "org_names": [names(None, "dfx-swiss", "dfx", "older")]}
    github.open = [Pull(7, NEW, "develop")]
    _tick(control, poll=False)
    github.statuses.clear()
    _tick(control)
    assert shown(github) == {ORG}  # no name: the ID, also where the configuration writes a former name
    page = control.page_of(_head(control))
    assert page == f"{ORIGIN}{ORG}/t/{PR_TASK}?tab=ci&run={_head(control).run}"


def test_a_name_set_later_replaces_the_configured_id(tmp_path: Path) -> None:
    control, link, github = scene(tmp_path, ORG)
    _tick(control)
    assert shown(github) == {ORG}
    link.desired = {"state": "active", "org_names": [names("dfx")]}
    link.finish("ck-000000000001")
    _tick(control, poll=False)
    assert shown(github) == {"dfx"}


def test_the_status_without_a_page_links_to_the_task_under_the_name(tmp_path: Path) -> None:
    control, _link, _github = scene(tmp_path, ORG, names("dfx"))
    _tick(control)
    control.reports = False
    assert control.target(_head(control)) == f"{ORIGIN}dfx/t/{PR_TASK}"
    assert control.link_of(_head(control)) == f"{ORIGIN}dfx/t/{PR_TASK}"


@pytest.mark.parametrize(
    "entries",
    [
        [],  # an older hub, or no organization with a name
        [names("other", org=FOREIGN)],  # another organization's address
        [names("dfx", "acme", org=FOREIGN)],  # the address is one of another organization than the task's
    ],
)
def test_any_other_address_stays_as_it_is_configured(tmp_path: Path, entries: list[dict[str, Any]]) -> None:
    control, _link, github = scene(tmp_path, "acme", *entries)
    _tick(control)
    assert shown(github) == {"acme"}


def test_an_older_runner_and_one_that_is_away_change_no_link(tmp_path: Path) -> None:
    """An older runner answers `retry` without the organization or not at all: the links stay as configured. A runner
    away or without a device state leaves the name of its last answer."""
    control, _state, github = scene(tmp_path, ORG)
    control.link = FakeLink()  # its `retry` names no organization
    _tick(control)
    assert shown(github) == {ORG}
    control, link, github = scene(tmp_path / "second", ORG, names("dfx"))
    link.fail["retry"] = [LinkDown("x"), LinkRefused("unknown_op"), LinkRefused("unknown_op")]
    asyncio.run(control.poll())  # away; the next tick is refused twice, before its poll and after it
    assert shown(github) == {ORG}
    assert not control.org_asked
    _tick(control)
    assert known(control) is None
    _tick(control)
    assert known(control) == OrgName(ORG, "dfx")
    link.desired = None  # the runner restarted
    link.fail["retry"] = [LinkDown("x")]
    _tick(control)
    _tick(control)
    assert known(control) == OrgName(ORG, "dfx")


def test_the_name_costs_no_call_of_its_own_per_link(tmp_path: Path) -> None:
    """One `retry` before the first poll, then the one every tick makes anyway; a configuration without an
    organization's page names none and asks nothing more."""
    control, link, _github = scene(tmp_path, ORG, names("dfx"))
    _tick(control)
    _tick(control)
    assert link.ops("retry") == [{"org": ORG}] * 3
    plain, plain_link, _github, _clock, _logs = _controller(tmp_path / "plain")
    _tick(plain)
    _tick(plain)
    assert plain_link.ops("retry") == [{}] * 2


@pytest.mark.parametrize(
    ("task_url", "segment"),
    [
        (None, None),
        ("https://agent.test/tasks/{task_id}", None),
        ("https://agent.test/o/acme", None),  # no page below it
        ("https://agent.test/x/o/acme/t/{task_id}", None),
        ("https://agent.test/tasks?back=https://agent.test/o/acme/t/{task_id}", None),
        ("https://agent.test/o/Acme/t/{task_id}?view=1", "acme"),
    ],
)
def test_the_organization_of_the_configured_address(task_url: str | None, segment: str | None) -> None:
    assert config(task_url=task_url).org_segment == segment


def test_the_builder_replaces_only_the_organization_of_the_task() -> None:
    found = config(task_url="https://agent.test/o/acme/t/{task_id}?back=/o/acme/")
    dfx = OrgName(ORG, "dfx")
    assert found.link("t1", ORG, dfx) == "https://agent.test/o/dfx/t/t1?back=/o/acme/"
    assert found.page("t1", "r", ORG, dfx) == "https://agent.test/o/dfx/t/t1?back=/o/acme/&tab=ci&run=r"
    assert found.link("t1", FOREIGN, dfx) == "https://agent.test/o/acme/t/t1?back=/o/acme/"
    assert found.link("t1", ORG) == "https://agent.test/o/acme/t/t1?back=/o/acme/"
    plain = config(task_url="https://agent.test/tasks/{task_id}")
    assert plain.link("t1", ORG, dfx) == "https://agent.test/tasks/t1"


@pytest.mark.parametrize(
    "value",
    [
        None,
        "dfx",
        {"unique_name": "dfx"},
        {"org_id": "dfx", "unique_name": "dfx"},
        {"org_id": ORG, "unique_name": 5},
        {"org_id": ORG, "unique_name": "a/b"},
        {"org_id": ORG, "unique_name": "DFX"},
        {"org_id": ORG, "unique_name": FOREIGN},  # the form of a UUID is no name
    ],
)
def test_a_name_out_of_form_gets_into_no_link(value: object) -> None:
    assert org_name_of(value) is None
    assert org_behind([value], ORG) is None
    assert org_behind([value, names("dfx")], ORG) == {"org_id": ORG, "unique_name": "dfx"}


def test_the_area_answers_the_organization_only_to_a_controller_that_names_one() -> None:
    state = {"org_names": [names("other", "older", org=FOREIGN), names(None, "dfx")]}

    def ask(desired: object, body: dict[str, Any]) -> dict[str, Any]:
        return dict(asyncio.run(area(desired).handle("retry", body)))

    assert ask(state, {}) == {"retry": None}  # an older controller
    assert ask(state, {"org": "dfx"}) == {"retry": None, "org": {"org_id": ORG, "unique_name": None}}
    assert ask(state, {"org": "older"})["org"] == {"org_id": FOREIGN, "unique_name": "other"}
    assert ask(state, {"org": "unknown"})["org"] is None
    assert ask({"org_names": [{**names("dfx"), "former_names": None}]}, {"org": "older"})["org"] is None
    assert ask({"org_names": "dfx"}, {"org": "dfx"})["org"] is None
    assert ask("no state", {"org": "dfx"}) == {"retry": None, "org": None}
    with pytest.raises(LinkRefused, match="request_invalid"):
        ask(state, {"org": 5})
    with pytest.raises(LinkRefused, match=NOT_READY):
        ask(None, {"org": "dfx"})
