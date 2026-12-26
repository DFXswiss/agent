"""The link of a task's page in the web client (`agent_platform.weblinks`): the one helper every result that names a
task uses, the hub's origin with `/o/<unique name or org_id>/t/<task>` (ADR-2813; how the name is read:
`test_org_unique_name.py`); no link for an organization or task that is not known as text; the next step of the
commands that create or start a task tells the agent to give it."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_platform import lookup, weblinks
from agent_platform.account import Account
from agent_platform.cli import build_parser
from agent_platform.errors import PlatformError

ORG = "0190f000-0000-7000-8000-000000000001"
TASK = "0190f000-0000-7000-8000-000000000002"


def account(origin: str, **names: str) -> Account:
    """An account at `origin`; `names` holds the unique names by organization."""
    return cast(Account, SimpleNamespace(origin=origin, unique_name=names.get))


@pytest.mark.parametrize("origin", ["https://hub.example", "https://hub.example/"])
def test_the_link_is_the_task_page_at_the_hub_origin(origin: str) -> None:
    assert weblinks.task_url(account(origin), ORG, TASK) == f"https://hub.example/o/{ORG}/t/{TASK}"
    assert weblinks.org_url(account(origin), ORG) == f"https://hub.example/o/{ORG}"


def test_the_link_carries_the_unique_name_of_its_organization_alone() -> None:
    hub = account("https://hub.example", o1="acme", o2="a b/c")
    assert weblinks.task_url(hub, "o1", TASK) == f"https://hub.example/o/acme/t/{TASK}"
    assert weblinks.linked(hub, "o1", {"task_id": TASK}) == {"url": f"https://hub.example/o/acme/t/{TASK}"}
    assert weblinks.org_url(hub, "o1") == "https://hub.example/o/acme"
    # quoted like every part, also a name the hub should never hand out
    assert weblinks.task_url(hub, "o2", TASK) == f"https://hub.example/o/a%20b%2Fc/t/{TASK}"
    assert weblinks.task_url(hub, ORG, TASK) == f"https://hub.example/o/{ORG}/t/{TASK}"


def test_a_part_that_is_no_text_is_quoted_or_gives_no_link() -> None:
    hub = account("https://hub.example")
    assert weblinks.task_url(hub, "a/b", "c?d") == "https://hub.example/o/a%2Fb/t/c%3Fd"
    missing: list[tuple[Any, Any]] = [(None, TASK), (ORG, None), ("", TASK), (ORG, ""), (1, TASK), (ORG, 2)]
    for org, task in missing:
        assert weblinks.task_url(hub, org, task) is None, (org, task)


def test_linked_names_the_task_of_a_row_under_the_one_field() -> None:
    hub = account("https://hub.example")
    assert weblinks.FIELD == "url"
    assert weblinks.linked(hub, ORG, {"task_id": TASK}) == {"url": f"https://hub.example/o/{ORG}/t/{TASK}"}
    assert weblinks.linked(hub, ORG, {}) == {"url": None}


class Hub:
    """An account whose hub answers `GET /v1/tasks/{task}` with `answer` (an error to raise, or a body)."""

    origin = "https://hub.example"

    def __init__(self, answer: object) -> None:
        self.answer = answer
        self.calls: list[tuple[str, str]] = []

    def unique_name(self, _org: str) -> None:
        """No unique name: the links carry the organization's ID."""

    def call(self, method: str, path: str, body: object = None) -> Any:
        self.calls.append((method, path))
        if isinstance(self.answer, PlatformError):
            raise self.answer
        return self.answer


WG = "0190f000-0000-7000-8000-000000000003"


@pytest.fixture
def orgs(monkeypatch: pytest.MonkeyPatch) -> None:
    """The workgroup `WG` belongs to `ORG` (`orgs.find_org` of a real account reads the verified logs)."""
    monkeypatch.setattr(weblinks, "find_org", lambda _account, wg: ORG if wg == WG else pytest.fail(wg))


def test_of_task_reads_the_row_and_resolves_its_organization(orgs: None) -> None:
    hub = Hub({"task": {"task_id": TASK, "wg_id": WG}})
    assert weblinks.of_task(cast(Account, hub), TASK) == {"url": f"https://hub.example/o/{ORG}/t/{TASK}"}
    assert hub.calls == [("GET", f"/v1/tasks/{TASK}")]
    # the organization the row names comes first (no lookup of the workgroup)
    named = cast(Account, Hub({"task": {"task_id": TASK, "wg_id": "elsewhere", "org_id": "o1"}}))
    assert weblinks.of_task(named, TASK) == {"url": f"https://hub.example/o/o1/t/{TASK}"}
    answers: list[object] = [
        {},
        {"task": None},
        {"task": {"task_id": ORG, "wg_id": WG}},
        {"task": {"task_id": TASK}},
        [],
    ]
    for answer in answers:
        with pytest.raises(PlatformError) as error:
            weblinks.of_task(cast(Account, Hub(answer)), TASK)
        assert error.value.fields.get("reason") == "response_invalid", answer


def test_first_reads_the_link_before_the_work_and_places_it_after_the_task(orgs: None) -> None:
    hub = cast(Account, Hub({"task": {"task_id": TASK, "wg_id": WG}}))
    url = f"https://hub.example/o/{ORG}/t/{TASK}"
    done = weblinks.first(hub, TASK, lambda: {"task_id": TASK, "state": "on"})
    assert list(done.items()) == [("task_id", TASK), ("url", url), ("state", "on")]
    assert weblinks.first(hub, TASK, lambda: {"state": "on"}) == {"state": "on", "url": url}
    # a refused read: the work never runs, the refusal is the command's own
    ran: list[bool] = []

    def work() -> dict[str, Any]:
        ran.append(True)
        return {}

    refused = cast(Account, Hub(PlatformError("hub_refused", hub_error="not_found")))
    with pytest.raises(PlatformError) as error:
        weblinks.first(refused, TASK, work, lambda _e: PlatformError("not_found", reason="x"))
    assert (error.value.code, error.value.fields.get("reason"), ran) == ("not_found", "x", [])
    with pytest.raises(PlatformError) as error:
        weblinks.first(refused, TASK, work)
    assert (error.value.fields.get("hub_error"), ran) == ("not_found", [])
    with pytest.raises(PlatformError) as error:
        weblinks.first(refused, "not-an-id", lambda: {})
    assert error.value.code == "invalid_argument"


def test_beside_places_the_link_after_the_task_or_at_the_end() -> None:
    link = {"url": "u"}
    assert list(weblinks.beside({"a": 1, "task_id": TASK, "b": 2}, link)) == ["a", "task_id", "url", "b"]
    assert weblinks.beside({"a": 1}, link) == {"a": 1, "url": "u"}


def test_the_guide_tells_an_agent_and_the_hosted_orchestrator_to_give_the_link() -> None:
    """The guide is served as `/agents.md` and read first by the hosted orchestrator: its answers give the link."""
    text = " ".join(lookup.guide("all")["guide"].split())
    for statement in (
        "Whenever you name a task to your user, give its `url` (the link of its page), never the bare task ID.",
        "Every answer you write to your user that names a task gives the task's link, the `url` of the tool's result",
        "never the bare task ID.",
        "and for answers that reach your user over Telegram.",
        "A handle (`#42`), a key or a title may stand next to the link, never instead of it.",
        "give this link, never the bare ID.",
    ):
        assert statement in text, statement
    short = " ".join(lookup.guide(None)["guide"].split())
    assert "never the bare task ID." in short


@pytest.mark.parametrize("command", ["task create", "task capture", "task start"])
def test_the_next_step_of_a_new_task_says_to_give_the_link(command: str) -> None:
    [hit] = [hit for hit in lookup.search(build_parser(), command)["results"] if hit["command"] == command]
    assert hit["next"].startswith("agent-platform task ")
    assert hit["next"].endswith(weblinks.REPORT)
    assert "never by the bare ID" in weblinks.REPORT
