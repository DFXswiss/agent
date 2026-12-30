"""No check that did not pass is taken for a display, and no display holds a head back (ADR-3794 point 4): every way in
which GitHub's list and the hub's answer can disagree, through both callers, `measure_mergeable` of `agent run` and the
CI observation of the coordinator. Only GitHub's command line and the hub's answer are made up here; the hub's answer is
read by `agent_platform.displays` as in the tool."""

from __future__ import annotations

import json
import sys
from typing import Any

import pytest

from agent_cli import coordinator_github, git_act
from agent_cli.runtime import Completed
from agent_platform import displays

Entry = dict[str, Any]

HEAD, REPO, NUMBER = "a" * 40, "octo/repo", 9
BEFORE, AT, LATER = "2026-12-29T14:00:00Z", "2026-12-29T15:00:00Z", "2026-12-29T15:04:00Z"
UNSET = "0001-01-01T00:00:00Z"
READ_AT, STORED = "2026-12-29T16:00:00.000Z", "2026-12-29T15:30:00.000Z"
NAME, RUN, SCAN = "due tests", "https://github.com/octo/repo/actions/runs/7", "https://scan.example/1"
CHECK_FIELDS = ("name", "state", "workflow", "link", "startedAt", "completedAt")


def ended(conclusion: str = "FAILURE", at: str = AT, name: str = NAME, link: str = RUN, **changes: Any) -> Entry:
    """A check run of an App in `statusCheckRollup` that ended at `at`."""
    entry = {"__typename": "CheckRun", "name": name, "workflowName": "", "status": "COMPLETED", "detailsUrl": link}
    return entry | {"conclusion": conclusion, "startedAt": BEFORE, "completedAt": at, **changes}


def without(entry: Entry, key: str) -> Entry:
    return {name: value for name, value in entry.items() if name != key}


def goes(state: str = "IN_PROGRESS", at: str = AT, **changes: Any) -> Entry:
    return ended("", **{"status": state, "startedAt": at, "completedAt": UNSET, **changes})


def posted(state: str = "FAILURE", context: str = NAME, **changes: Any) -> Entry:
    """A commit status in `statusCheckRollup`."""
    entry = {"__typename": "StatusContext", "context": context, "state": state, "targetUrl": RUN, "startedAt": AT}
    return entry | changes


BUILD = ended("SUCCESS", name="build", link=RUN + "/job/1", workflowName="ci")
FOREIGN = ended(link=SCAN)
"""A failed check of another App with the name of a display, whose delivery the hub has not read yet."""


def shows(entry: Entry, **changes: Any) -> Entry:
    """What the hub names when `entry` is a display it knows; the value `...` takes a field away."""
    over = entry["status"].upper() == "COMPLETED"
    found = {"kind": "check_run", "name": entry["name"], "github_id": 1, "status": entry["status"].lower()}
    found |= {"conclusion": entry["conclusion"].lower() or None, "stored_at": STORED}
    found |= {"at": entry["completedAt"] if over else entry["startedAt"], **changes}
    return {key: value for key, value in found.items() if value is not ...}


def answer(*entries: Entry, checks: tuple[Entry, ...] = (), **changes: Any) -> Entry:
    """The hub's answer of the pull request."""
    found = {"app_id": displays.APP_ID, "read_at": READ_AT, "entries": list(entries)}
    pull = {"head_sha": HEAD, "displays": found, "checks": list(checks), **changes}
    return {key: value for key, value in pull.items() if value is not ...}


def kept(**changes: Any) -> Entry:
    """A check of another App the hub keeps under the name of a display."""
    return {"kind": "check_run", "name": NAME, "status": "completed", "conclusion": "success", **changes}


def listed(rollup: list[Entry]) -> list[Entry]:
    """What `gh pr checks` makes of the list, oldest first: of a name, workflow and event only the newest entry, and no
    time of a commit status."""
    newest: dict[tuple[str, str], Entry] = {}
    for entry in rollup:
        status = "context" in entry
        name = entry.get("name") or entry.get("context") or ""
        state = entry.get("state") or entry.get("conclusion") or entry.get("status") or ""
        times = (UNSET, UNSET) if status else (entry.get("startedAt", UNSET), entry.get("completedAt", UNSET))
        link, workflow = entry.get("targetUrl") or entry.get("detailsUrl") or "", entry.get("workflowName") or ""
        row = dict(zip(CHECK_FIELDS, (name, state, workflow, link, *times), strict=True))
        newest[(name, workflow)] = row
    return list(newest.values())


@pytest.fixture
def pull(monkeypatch: pytest.MonkeyPatch) -> Entry:
    """The hub's answer, which the test fills in; the tool reads it with its own code."""
    held: Entry = {}

    class Account:
        @staticmethod
        def open(_home: object) -> Account:
            return Account()

        def me(self) -> Entry:
            return {"orgs": [{"org_id": "one"}]}

        def close(self) -> None:
            pass

    class Hub:
        def __init__(self, _account: object) -> None:
            pass

        def repos(self, _org: str) -> set[str]:
            return {REPO}

        def row(self, _org: str, _repo: str, _number: int) -> Entry:
            return held

    monkeypatch.setattr(displays, "Account", Account)
    monkeypatch.setattr(displays, "Hub", Hub)
    monkeypatch.setattr("agent_platform.displays.Home.from_env", lambda _environ: None)
    return held


def measured(rollup: list[Entry], checks: list[Entry] | None = None) -> str:
    """What `agent run` says of the head: the evidence or the error; `checks` is what `gh pr checks` lists after it."""

    def runner(argv: list[str]) -> Completed:
        fields = argv[-1].split(",")
        if argv[2] == "checks":
            rows = listed(rollup) if checks is None else checks
            return Completed(0, json.dumps([{key: row[key] for key in fields if key in row} for row in rows]), "")
        view = {"mergeable": "MERGEABLE", "state": "OPEN", "number": NUMBER, "headRefOid": HEAD}
        return Completed(0, json.dumps(view | {"statusCheckRollup": rollup}), "")

    try:
        return git_act.measure_mergeable(cwd="/none", runner=runner, repo=REPO, number=NUMBER)
    except git_act.GitActError as error:
        return str(error)


def observed(rollup: list[Entry]) -> str:
    """What the coordinator says of the head, whose own workflow run passed."""
    run = {"id": 7, "path": ".github/workflows/ci.yml", "event": "pull_request", "head_sha": HEAD, "run_attempt": 1}
    run |= {"status": "completed", "conclusion": "success"}
    with pytest.MonkeyPatch.context() as patch:
        view = {"headRefOid": HEAD, "statusCheckRollup": rollup}
        patch.setattr(coordinator_github, "_fetch_pr_json", lambda *_asked: view)
        patch.setattr(coordinator_github, "_paginate_workflow_runs", lambda *_asked: [run])

        def runner(argv: list[str]) -> Completed:
            raise AssertionError(argv)

        return coordinator_github._observe_exact_head_ci(runner, REPO, NUMBER, HEAD, fields="x").kind


OK = f"mergeable number={NUMBER} checks=ok"
PASSED = ended("SUCCESS", LATER)
SECOND = "2026-12-29T15:59:59.000Z"
LAST_ID = "https://github.com/octo/repo/actions/runs/8"
CASES: dict[str, tuple[list[Entry], Entry]] = {
    # the hub knows the display as it was
    "stale mirror: the start of the running display is the end of the check": (
        [PASSED, FOREIGN],
        answer(shows(goes())),
    ),
    "stale mirror: the check stands alone at the start of the display": ([FOREIGN], answer(shows(goes()))),
    "stale mirror: the display goes, the hub knows it queued": ([goes(at=LATER)], answer(shows(goes("QUEUED")))),
    "stale mirror: queued in the hub, going in the list, one start": ([goes()], answer(shows(goes("QUEUED")))),
    "stale mirror: going in the hub, queued in the list, one start": ([goes("QUEUED")], answer(shows(goes()))),
    "stale mirror: another unfinished state, one start": ([goes("WAITING")], answer(shows(goes("QUEUED")))),
    "no start: queued in both, GitHub says none": (
        [goes("QUEUED", UNSET)],
        answer(shows(goes("QUEUED", UNSET), at=AT)),
    ),
    "no start: not even a time in the hub": ([goes("QUEUED", UNSET)], answer(shows(goes("QUEUED", UNSET)))),
    "stale mirror: the display ended, the hub knows it going": ([ended()], answer(shows(goes()))),
    # the hub knows more than GitHub's list, which was read first
    "mirror ahead: the display is not in the list yet": ([FOREIGN], answer(shows(ended(), stored_at=SECOND))),
    "mirror ahead: only the end of the display is known": ([goes(), FOREIGN], answer(shows(ended()))),
    # GitHub lists the newest display alone
    "superseded display: the check has the older one's time": (
        [ended(at=LATER), FOREIGN],
        answer(shows(ended()), shows(ended(at=LATER))),
    ),
    "superseded display: the check stands alone": ([FOREIGN], answer(shows(ended()), shows(ended(at=LATER)))),
    "superseded display: only the newer one is named": ([FOREIGN], answer(shows(ended(at=LATER)))),
    "repeated dispatch: two displays and one check": (
        [ended(link=LAST_ID), ended(at=LATER), FOREIGN],
        answer(shows(ended()), shows(ended(at=LATER))),
    ),
    "repeated dispatch: one of two entries is the check": ([FOREIGN, ended(at=LATER)], answer(shows(ended(at=LATER)))),
    "one time: the display and the check are alike": ([ended(), FOREIGN], answer(shows(ended()))),
    "one time: the display passed": ([ended("SUCCESS"), FOREIGN], answer(shows(ended("SUCCESS")))),
    "one time: another conclusion": ([FOREIGN], answer(shows(ended("CANCELLED")))),
    "another kind: a commit status": ([ended(), posted()], answer(shows(ended()))),
    "another kind: a commit status alone": ([posted()], answer(shows(ended()))),
    "another kind: a commit status the hub names": ([posted()], answer(shows(ended(), kind="status"))),
    "another kind: the status of the light checks": ([posted(context="agent/light-checks")], answer()),
    "another kind: a job of a workflow": ([ended(workflowName="ci")], answer(shows(ended()))),
    "another kind: a passed job of a workflow": (
        [ended(), ended("SUCCESS", workflowName="ci")],
        answer(shows(ended())),
    ),
    "letter case: the check": ([PASSED, ended(name="Due Tests", link=SCAN)], answer(shows(PASSED))),
    "letter case: the check beside a failed display": ([ended(), ended(name="DUE TESTS ")], answer(shows(ended()))),
    "letter case: the check alone": ([ended(name="Due Tests")], answer(shows(ended()))),
    "letter case: the state": ([ended("failure", link=SCAN)], answer()),
    "more than 100 entries": (
        [ended(), *(ended("SUCCESS", name=f"check {n}") for n in range(150)), FOREIGN],
        answer(shows(ended())),
    ),
    "another head: the hub holds an older one": ([FOREIGN], answer(shows(ended()), head_sha="b" * 40)),
    "another head: the hub does not say which": ([FOREIGN], answer(shows(ended()), head_sha=...)),
    "no hub: it cannot say": ([FOREIGN], answer(displays=None)),
    "no hub: an older one without the field": ([FOREIGN], answer(displays=...)),
    "no hub: another App": (
        [FOREIGN],
        answer(displays={"app_id": 777, "read_at": READ_AT, "entries": [shows(ended())]}),
    ),
    "no hub: no time of its own": (
        [FOREIGN],
        answer(displays={"app_id": displays.APP_ID, "entries": [shows(ended())]}),
    ),
    **{
        f"missing in the list: {key}": ([without(ended(), key)], answer(shows(ended())))
        for key in ("__typename", "workflowName", "status", "conclusion", "completedAt")
    },
    "missing in the list: name": ([without(ended(), "name")], answer(shows(ended()))),
    "missing in the list: the name of a neighbour": ([ended(), ended("SUCCESS", name="")], answer(shows(ended()))),
    "missing in the list: the end": ([ended(completedAt=UNSET, startedAt=AT)], answer(shows(ended()))),
    "missing in the list: the start": ([without(goes(), "startedAt")], answer(shows(goes()))),
    "contradiction in the list: a conclusion before the end": (
        [{**goes(), "conclusion": "FAILURE"}],
        answer(shows(goes())),
    ),
    "contradiction in the list: passed before the end": ([{**goes(), "conclusion": "SUCCESS"}], answer(shows(goes()))),
    **{
        f"missing in the hub's answer: {key}": ([FOREIGN], answer(shows(ended(), **{key: ...})))
        for key in ("kind", "name", "status", "conclusion", "at", "stored_at")
    },
}


@pytest.mark.parametrize("case", CASES)
def test_what_did_not_pass_is_reported_by_both_callers(pull: Entry, case: str) -> None:
    rollup, hub = CASES[case]
    pull.update(hub)
    failed = any((entry.get("conclusion") or entry.get("state") or "").upper() == "FAILURE" for entry in rollup)
    for entries in ([BUILD, *rollup], [*reversed(rollup), BUILD]):
        assert measured(entries).startswith("check "), measured(entries)
        assert observed(entries) == ("failed" if failed else observed(entries)) != "green"


@pytest.mark.parametrize("name", [NAME, "agent/light-checks"])
@pytest.mark.parametrize(
    "state", [goes("QUEUED"), goes(), ended(), ended("CANCELLED"), ended("TIMED_OUT"), ended("SUCCESS")]
)
def test_a_lone_display_the_hub_knows_holds_nothing_back(pull: Entry, state: Entry, name: str) -> None:
    shown = {**state, "name": name}
    pull.update(answer(shows(shown), shows({**ended(at=LATER), "name": "another display"})))
    rollup = [BUILD, shown, *(ended("SUCCESS", name=f"check {n}") for n in range(150)), posted("SUCCESS", "a status")]
    assert (measured(rollup), observed(rollup)) == (OK, "green")


LISTS: dict[str, Entry] = {
    # what `gh pr checks` lists instead of the display, a moment after the rollup: a failure of another App
    "another end": {"completedAt": LATER},
    "another start": {"startedAt": AT},
    "another link": {"link": SCAN},
    "another name": {"name": "Due Tests"},
    "another kind: a job of a workflow": {"workflow": "ci"},
    "another kind: a commit status": {"startedAt": UNSET, "completedAt": UNSET},
    "no start": {"startedAt": ...},
    "no end": {"completedAt": ...},
}


@pytest.mark.parametrize("case", LISTS)
def test_a_failure_that_came_after_the_rollup_is_reported(pull: Entry, case: str) -> None:
    """Two snapshots: the rollup has the failed display alone, the later list a failure in its place. The coordinator
    reads one list only, so it sees the check with its next look."""
    pull.update(answer(shows(ended())))
    [build, before] = listed([BUILD, ended()])
    assert measured([BUILD, ended()], [build, before]) == OK
    after = {key: value for key, value in (before | LISTS[case]).items() if value is not ...}
    assert measured([BUILD, ended()], [build, after]) == f"check {after['name']} is FAILURE"
    assert observed([BUILD, ended()]) == "green"
    # the entry as the rollup of the next look has it, beside the display
    late = ended(name=after["name"], link=after["link"], at=after.get("completedAt", LATER))
    late |= {"workflowName": after["workflow"], "startedAt": after.get("startedAt", LATER)}
    assert observed([BUILD, ended(), late]) == "failed"
    assert measured([BUILD, ended(), late]).startswith("check ")


@pytest.mark.parametrize(
    "checks",
    [
        (),
        (kept(conclusion="failure"),),
        (kept(conclusion=None),),
        (kept(), kept(conclusion="failure")),
        (kept(kind="status"),),
        (kept(name=NAME.upper()),),
        # a conclusion of a check that did not end, or of which the hub does not say that it did
        (kept(status="in_progress"),),
        (kept(status="queued"),),
        (kept(status=None),),
        (without(kept(), "status"),),
        (kept(), kept(status="in_progress")),
        (kept(), without(kept(), "status")),
        # a commit status of the name the hub keeps as a check too says otherwise
        (kept(), kept(kind="status", conclusion="failure")),
        (kept(kind="status", conclusion="failure"), kept()),
        (kept(), kept(kind="status", status="in_progress", conclusion=None)),
        # both agree with each other, not with the entry
        (kept(conclusion="failure"), kept(kind="status", conclusion="failure")),
    ],
)
@pytest.mark.parametrize("known", [True, False])
def test_a_passed_display_is_no_proof_of_a_run(pull: Entry, checks: tuple[Entry, ...], known: bool) -> None:
    """Without another passed entry the coordinator waits. `measure_mergeable` asks for no proof: a head without any
    check passes it as well."""
    entries = [shows(PASSED)] if known else []
    pull.update(answer(*entries, checks=checks))
    assert observed([PASSED]) == "pending"
    assert observed([PASSED, posted("SUCCESS", "agent/light-checks")]) == "pending"
    assert observed([PASSED, BUILD]) == "green"


def test_the_status_that_always_passes_is_no_proof_of_a_run(pull: Entry) -> None:
    """`agent/hub` is `success` whatever the hub explains in it, so the hub never counts it."""
    pull.update(answer())
    assert observed([posted("SUCCESS", "agent/hub")]) == "pending"
    assert observed([posted("SUCCESS", "agent/hub"), posted("SUCCESS", "a status")]) == "green"


@pytest.mark.parametrize(
    "beside",
    [(), (kept(),), (kept(kind="status"),), (kept(name="another name", conclusion="failure"),)],
    ids=["alone", "a second run", "a status that agrees", "another name"],
)
def test_a_passed_check_of_another_app_the_hub_keeps_proves_its_run(pull: Entry, beside: tuple[Entry, ...]) -> None:
    pull.update(answer(checks=(kept(), *beside)))
    assert observed([PASSED]) == "green"


def test_without_the_platform_s_tool_no_entry_is_a_display_and_the_reason_is_named(
    pull: Entry, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`agent` installed without `agent_platform`: what cannot be asked exempts nothing and is no error of its own."""
    pull.update(answer(shows(ended())))
    assert (measured([BUILD, ended()]), observed([BUILD, ended()])) == (OK, "green")
    monkeypatch.setitem(sys.modules, "agent_platform.displays", None)  # the import raises `ImportError`
    reason = "the agent platform's tool is not installed"
    known = git_act.known_displays(REPO, NUMBER, HEAD, git_act.clocks())
    assert known == git_act.Known(unknown=reason)
    said = measured([BUILD, ended()])
    assert said.startswith(f"check {NAME} is FAILURE")
    assert reason in said
    assert observed([BUILD, ended()]) == "failed"
    assert observed([PASSED]) == "pending"  # nor is a passed entry of its name proof of a run
    assert (measured([BUILD]), observed([BUILD])) == (OK, "green")  # what needs no display is judged as before
