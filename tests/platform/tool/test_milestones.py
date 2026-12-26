"""`agent_platform.milestones` on answers the real hub does not give (ADR-1049 section 11): the switch read as off for
every answer but `true`, the one organization of a user, the hub's refusals passed on unless the tool has words for
them, sealed texts that do not open or do not fit, answers out of form, the pages of the list, a link row of an older
epoch and a pull request whose link row is gone. The commands themselves run against the real hub in
`realhub/test_milestones_realhub.py`."""

from __future__ import annotations

from typing import Any

import pytest

from agent_platform import milestones, pulls
from agent_platform.errors import PlatformError
from agent_runner.crypto.ids import uuid7

ORG = uuid7()
WG = uuid7()
MILESTONE = uuid7()
USER = uuid7()
TAG = "A" * 43


class Hub:
    """The account as the module uses it: scripted answers of the hub (an exception is raised), the user's
    organizations and no keys."""

    origin = "https://hub.example"
    """The address the account signs in with: the origin of the tasks' links (`agent_platform.weblinks`)."""

    def __init__(self, *answers: Any, orgs: list[Any] | None = None) -> None:
        self.answers = list(answers)
        self.asked: list[tuple[str, str, Any]] = []
        self.user_id = USER
        self.orgs = [{"org_id": ORG}] if orgs is None else orgs

    def call(self, method: str, path: str, body: Any = None) -> dict[str, Any]:
        self.asked.append((method, path, body))
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return dict(answer)

    def me(self) -> dict[str, Any]:
        return {"orgs": self.orgs}

    def unique_name(self, _org: str) -> None:
        """No unique name: the links carry the organization's ID."""

    def keys(self, _org: str) -> dict[Any, bytes]:
        return {}


def stone(**changes: Any) -> dict[str, Any]:
    found = {
        "id": MILESTONE,
        "org_id": ORG,
        "wg_id": None,
        "responsible_id": USER,
        "target": {"day": "2027-01-15", "time": None, "zone": "UTC"},
        "state": "open",
        "reasons": ["prs_open"],
        "figures": {"prs": {"total": 1}},
    }
    return {**found, **changes}


def detail(**changes: Any) -> dict[str, Any]:
    found = {
        "milestone": stone(),
        "prs": [],
        "tasks": [],
        "items": [],
        "hidden": {"prs": 0, "tasks": 0},
        "missing": {"prs": [], "items": []},
        "profiles": {MILESTONE: None},
        "item_texts": {},
    }
    return {**found, **changes}


def refused(code: str, **fields: Any) -> PlatformError:
    error = PlatformError("hub_refused", hub_error=code, status=400)
    error.detail = fields
    return error


def run(work: Any, *args: Any) -> PlatformError:
    with pytest.raises(PlatformError) as caught:
        work(*args)
    return caught.value


def test_the_switch_is_on_only_for_true() -> None:
    for answer, on in (
        ({"features": {"milestones": True}}, True),
        ({"features": {"milestones": "true"}}, False),
        ({"features": {}}, False),
        ({"features": None}, False),
        ({}, False),
    ):
        assert milestones.enabled(Hub(answer)) is on, answer  # type: ignore[arg-type]


def test_the_organization_is_the_only_one_or_named() -> None:
    assert milestones.org_of(Hub(), None) == ORG  # type: ignore[arg-type]
    assert milestones.org_of(Hub(orgs=[{"org_id": ORG}, "no row"]), None) == ORG  # type: ignore[arg-type]
    assert milestones.org_of(Hub(orgs=[]), WG) == WG  # type: ignore[arg-type]
    assert run(milestones.org_of, Hub(orgs=[]), None).code == "no_org"
    assert run(milestones.org_of, Hub(orgs=[]), "not an id").code == "invalid_argument"
    several = run(milestones.org_of, Hub(orgs=[{"org_id": ORG}, {"org_id": WG}]), None)
    assert (several.fields["reason"], several.fields["orgs"]) == ("org_ambiguous", [ORG, WG])


def test_refusals_of_the_hub_in_the_tools_words_or_as_they_came() -> None:
    ended = milestones.refusal(refused("conflict", reason="milestone_ended"))
    assert (ended.fields["reason"], ended.fields["hub_error"]) == ("milestone_ended", "conflict")
    for pointer, field in milestones.POINTERS.items():
        found = milestones.refusal(refused("request_invalid", pointers=[pointer]))
        assert (found.fields["reason"], found.fields["field"]) == ("milestone_field", field)
    for error in (
        refused("conflict", reason="other"),
        refused("conflict"),
        refused("request_invalid", pointers=["/target/day", "/target/time"]),
        refused("request_invalid", pointers=["/cursor"]),
        refused("request_invalid", pointers="/target/day"),
        refused("request_invalid"),
        refused("forbidden", pointers=["/wg_id"]),
        refused("id_conflict", reason="milestone_ended"),
    ):
        assert milestones.refusal(error) is error
    other = refused("not_found")
    assert run(milestones.call, Hub(other), "GET", "/v1/x") is other


def test_the_sealed_bodies_fit_the_contract_or_not() -> None:
    assert milestones.profile_fits({"title": "T", "goal": "G"})
    assert milestones.profile_fits({"title": "x" * 120, "goal": "y" * 500})
    for body in (
        {"title": "T"},
        {"title": "T", "goal": "G", "more": 1},
        {"title": "", "goal": "G"},
        {"title": "x" * 121, "goal": "G"},
        {"title": "two\nlines", "goal": "G"},
        {"title": 7, "goal": "G"},
        {"title": "T", "goal": ""},
        {"title": "T", "goal": "y" * 501},
        {"title": "T", "goal": 7},
        "no object",
    ):
        assert not milestones.profile_fits(body), body
    assert milestones.item_fits({"text": "x" * 300})
    items: tuple[object, ...] = ({"text": ""}, {"text": "x" * 301}, {"text": 1}, {"text": "x", "more": 1}, ["x"])
    for item in items:
        assert not milestones.item_fits(item), item


def test_a_sealed_text_reads_as_it_is(monkeypatch: pytest.MonkeyPatch) -> None:
    scope = ("org", ORG)
    events: list[Any] = []
    monkeypatch.setattr(milestones, "open_item", lambda *_args: events.pop(0))

    def read(stored: Any, event: Any = None) -> milestones.Opened:
        events.append(event)
        hub: Any = Hub()
        return milestones.opened(
            hub, ORG, scope, kind="milestone.item", ref="r", stored=stored, fits=milestones.item_fits
        )

    good = {"kind": "milestone.item", "ref": "r", "body": {"text": "Step"}}
    assert read(None) == ("none", None)
    events.clear()
    assert read("no object") == ("unverified", None)
    events.clear()
    assert read({}, None) == ("unverified", None)
    assert read({}, {**good, "kind": "milestone.profile"}) == ("unverified", None)
    assert read({}, {**good, "ref": "other"}) == ("unverified", None)
    assert read({}, {"kind": "milestone.item", "ref": "r", "locked": True}) == ("locked", None)
    assert read({}, {**good, "body": {"text": ""}}) == ("unverified", None)
    assert read({}, good) == ("available", {"text": "Step"})
    assert milestones.scope_of(ORG, stone()) == ("org", ORG)
    assert milestones.scope_of(ORG, stone(wg_id=WG)) == ("wg", WG)


def test_an_answer_out_of_form_is_not_taken() -> None:
    for value in (
        None,
        stone(id="not an id"),
        stone(id=7),
        stone(org_id=WG),
        stone(wg_id=7),
        stone(state="lost"),
        stone(target=None),
        stone(figures=[]),
        stone(reasons={}),
    ):
        assert run(milestones.checked, value, ORG).fields["reason"] == "response_invalid", value
    assert milestones.checked(stone(wg_id=WG), ORG)["wg_id"] == WG
    for answer in (
        detail(milestone=stone(id=uuid7())),
        detail(item_texts=None),
        detail(hidden=None),
        detail(profiles=[]),
        detail(prs=None),
    ):
        refusal = run(milestones.read, Hub(answer), ORG, MILESTONE)
        assert refusal.fields["reason"] == "response_invalid", answer
    shown = milestones.milestone_show(Hub(detail()), None, MILESTONE)  # type: ignore[arg-type]
    assert (shown["milestone"]["title"], shown["milestone"]["profile"], shown["prs"]) == (None, "none", [])


def test_a_pull_request_of_the_milestone_opens_from_its_link_row(monkeypatch: pytest.MonkeyPatch) -> None:
    row = {"id": uuid7(), "wg_id": WG, "epoch": 1, "tag": TAG, "task_id": uuid7(), "state": "open", "link": None}
    gone = milestones.open_pr(Hub(), ORG, row)  # type: ignore[arg-type]
    assert (gone["details"], gone["repo"], gone["outcome"], gone["state"]) == ("missing", None, None, "open")
    # the pull request's task with the link of its page after its `task_id` (`agent_platform.weblinks`)
    assert gone["url"] == f"https://hub.example/o/{ORG}/t/{row['task_id']}"
    assert list(gone).index("url") == list(gone).index("task_id") + 1
    for odd in ({**row, "link": "no object"}, {**row, "link": {}, "wg_id": None}, {**row, "link": {"task_id": 1}}):
        assert milestones.open_pr(Hub(), ORG, odd)["details"] == "unverified", odd  # type: ignore[arg-type]
    opened = {"repo": "Octo/Repo", "number": 5, "outcome": "merged", "details": "available"}
    monkeypatch.setattr(pulls, "open_row", lambda *_args, **_kwargs: opened)
    found = milestones.open_pr(Hub(), ORG, {**row, "link": {}})  # type: ignore[arg-type]
    assert (found["repo"], found["number"], found["outcome"], found["details"]) == (
        "Octo/Repo",
        5,
        "merged",
        "available",
    )
    rows = [{**found, "repo": None}, found, {**found, "repo": "octo/repo", "number": 6}]
    assert milestones._matching(rows, ("OCTO/REPO", 5)) == [found]


def test_the_list_reads_its_pages() -> None:
    first = {"items": [stone()], "counts": {"open": 2}, "next_cursor": "c1", "profiles": {}}
    second = {"items": [stone(id=uuid7())], "counts": {"open": 9}, "next_cursor": "c1", "profiles": {}}
    hub = Hub(first, second)
    found = milestones.milestone_list(hub, ORG, None, "open", None)  # type: ignore[arg-type]
    assert (len(found["milestones"]), found["counts"], found["complete"]) == (2, {"open": 2}, True)
    assert [path for _method, path, _body in hub.asked] == [
        f"/v1/orgs/{ORG}/milestones?state=open&limit=50",
        f"/v1/orgs/{ORG}/milestones?state=open&limit=50&cursor=c1",
    ]
    endless = Hub(*({**first, "next_cursor": f"c{page}"} for page in range(milestones.PAGES)))
    cut = milestones.milestone_list(endless, ORG, WG, "ended", MILESTONE)  # type: ignore[arg-type]
    assert (len(cut["milestones"]), cut["complete"]) == (milestones.PAGES, False)
    assert f"wg={WG}" in endless.asked[0][1]
    assert f"task={MILESTONE}" in endless.asked[0][1]
    for answer in ({**first, "counts": None, "next_cursor": None}, {**first, "profiles": None}):
        assert (
            run(milestones.milestone_list, Hub(answer), ORG, None, "open", None).fields["reason"] == "response_invalid"
        )


def test_texts_that_cannot_be_sealed_are_refused() -> None:
    for text in ("A\ud800", "x" * 121, ""):
        assert run(milestones.checked_title, text).fields["field"] == "title"
    for text in ("A\udc00", "x" * 501, ""):
        assert run(milestones.checked_goal, text).fields["field"] == "goal"
    assert run(milestones.item_add, Hub(), None, MILESTONE, "A\ud800").fields["field"] == "text"
    assert milestones.target_of("2027-01-15", None, "UTC") == {"day": "2027-01-15", "zone": "UTC"}
    assert milestones.person_of(Hub(), "me") == USER  # type: ignore[arg-type]
    assert milestones.person_of(Hub(), WG) == WG  # type: ignore[arg-type]


def test_an_edit_of_one_half_of_a_locked_profile_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    changes = dict.fromkeys(("title", "goal", "target", "time", "tz", "responsible"))
    hub = Hub(detail())
    locked = run(milestones.milestone_edit, hub, ORG, MILESTONE, {**changes, "no_time": False, "title": "New"})
    assert locked.fields["reason"] == "profile_locked"
    monkeypatch.setattr(milestones, "_sealed", lambda *_args, **_kwargs: {"sealed": True})
    both = Hub(detail(), {"milestone": stone()})
    edited = milestones.milestone_edit(both, ORG, MILESTONE, {**changes, "no_time": False, "title": "T", "goal": "G"})  # type: ignore[arg-type]
    assert (edited["milestone"]["title"], edited["milestone"]["goal"], edited["milestone"]["profile"]) == (
        "T",
        "G",
        "available",
    )
    assert both.asked[1] == ("PUT", f"/v1/orgs/{ORG}/milestones/{MILESTONE}", {"event": {"sealed": True}})


def test_a_pull_request_linked_under_several_epochs_takes_the_newest(monkeypatch: pytest.MonkeyPatch) -> None:
    older = {"wg_id": WG, "epoch": 1, "tag": TAG}
    newer = {"wg_id": WG, "epoch": 2, "tag": "B" * 43}
    assert milestones._chosen([older, newer]) == newer
    monkeypatch.setattr(pulls, "lookup", lambda *_args: [older])
    for answer in ({}, {"pr": "no object"}, {"pr": {**newer}}):
        hub = Hub(detail(milestone=stone(wg_id=WG)), answer)
        assert run(milestones.link_pr, hub, ORG, MILESTONE, "Octo/Repo#5", None).fields["reason"] == "response_invalid"


def test_writes_whose_answer_names_another_object_are_not_taken(monkeypatch: pytest.MonkeyPatch) -> None:
    task = uuid7()
    for answer in ({}, {"task": {"task_id": uuid7()}}):
        assert run(milestones.link_task, Hub(answer), ORG, MILESTONE, task).fields["reason"] == "response_invalid"
    # `unlink-task`: the ended link with the page of its task (`agent_platform.weblinks`); an answer without an object
    # for it is shown as it came, without a link
    row = {"id": uuid7(), "task_id": task, "state": "open"}
    ended = {"task": {**row, "state": "ended"}, "milestone": stone()}
    unlinked = milestones.unlink_task(Hub(detail(tasks=[row]), ended), ORG, MILESTONE, task)  # type: ignore[arg-type]
    assert unlinked["unlinked"]["url"] == f"https://hub.example/o/{ORG}/t/{task}"
    for odd in (None, "ended"):
        plain: dict[str, Any] = {"task": odd, "milestone": stone()}
        shown = milestones.unlink_task(Hub(detail(tasks=[row]), plain), ORG, MILESTONE, task)  # type: ignore[arg-type]
        assert shown["unlinked"] == odd
    monkeypatch.setattr(milestones, "_sealed", lambda *_args, **_kwargs: {"sealed": True})
    for answer in ({}, {"item": {"id": uuid7()}}):
        hub = Hub(detail(), answer)
        assert run(milestones.item_add, hub, ORG, MILESTONE, "Step").fields["reason"] == "response_invalid"
