"""Parity of the hub's merge gate of agent CI (`agent_hub.automerge.rules.gate`, ADR-1316 P5) with the device's original
(`agent_runner.github.merge._decide` with the gate and none of the workgroup's rules, as `automerge.gate_passes` calls
it, and the functions it calls), as ADR-1137 section 5 does for `pulls.a38_reviews`: the original reads the head, its
checks and the definition from a double of GitHub, the copy gets the same answers, and both must name the same
refusal."""

from __future__ import annotations

import asyncio
import json
import random
from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import pytest

from agent_hub.automerge.rules import checks, gate
from agent_hub.dfx_app import display
from agent_runner import vm_size as device_vm_size
from agent_runner.ci import definition as device_definition
from agent_runner.github import merge as device_merge
from agent_runner.operations import settings as workgroup_settings
from tests.platform.hub.automerge.rules import device_original as device_automerge

from .fake_github import FakeGitHub, contents

REPO, NUMBER, HEAD = "o/r", 7, "a" * 40
LOGIN = "dfx-agent[bot]"
OLD_NAME = next(iter(device_vm_size.OLD_NAMES))
"""A former size name of the class sold, which a check may still name instead of `cpus`."""


def definition(*checks: object) -> bytes:
    return json.dumps({"checks": list(checks)}).encode()


def check(name: object, **changes: Any) -> dict[str, Any]:
    return {"name": name, "command": "make test", "cpus": 4, **changes}


DEFINITIONS: list[bytes | None] = [
    None,
    b"not json",
    b"[]",
    json.dumps({"checks": []}).encode(),
    json.dumps({"checks": "x"}).encode(),
    json.dumps({"checks": [check(f"c{i}") for i in range(21)]}).encode(),
    b" " * 65537,
    definition(check("lint", kind="light"), check("e2e", kind="heavy")),
    definition(check("lint", kind="light")),
    definition(check("e2e")),
    definition(check("lint", kind="light"), check("lint")),
    definition({"name": "lint", "command": "make", "size": OLD_NAME}),
    definition({"name": "lint", "command": "make", "size": "huge"}),
    definition({"name": "lint", "command": "make", "size": 4}),
    definition(check("lint", size=OLD_NAME)),
    definition(check("lint", cpus=3)),
    definition(check("lint", cpus=True)),
    definition({"name": "lint", "command": "x"}),
    definition(check("ci")),
    definition(check("Lint")),
    definition(check(5)),
    definition(check("lint", command="")),
    definition(check("lint", command="a\x00b")),
    definition(check("lint", timeout_seconds=10)),
    definition(check("lint", timeout_seconds=True)),
    definition(check("lint", timeout_seconds=600)),
    definition(check("lint", timeout_seconds=5280)),  # the work time of a CI VM (ADR-1849)
    definition(check("lint", timeout_seconds=5281)),  # valid before that limit, still read
    definition(check("lint", timeout_seconds=21600)),
    definition(check("lint", timeout_seconds=21601)),
    definition(check("lint", cwd="/abs")),
    definition(check("lint", cwd="a/../b")),
    definition(check("lint", cwd="sub dir")),
    definition(check("lint", cwd="sub")),
    definition(check("lint", kind="medium")),
    definition(check("lint", extra=1)),
    definition("not a check"),
]
CONTEXTS = ("agent/lint", "agent/e2e", "agent/ci", "agent/migrations", "other/ci", "agent/hub", "agent/light-checks")
STATES = ("success", "failure", "pending", "error")
CREATORS = (LOGIN, "someone", None)
RUN_FORMS = (("completed", "success"), ("completed", "failure"), ("completed", "timed_out"), ("completed", "cancelled"),
             ("completed", "neutral"), ("in_progress", None))  # fmt: skip


def scenario(rng: random.Random, raw: bytes | None) -> FakeGitHub:
    """One head: its pull request, a few statuses and check runs stamped with the definition's digest, another one or
    none, and the definition on the base."""
    version = device_definition.version_of(raw)
    stamps = (f"[{version}] ", "[0123456789ab] ", "", "free text")
    statuses = [
        {
            "context": rng.choice(CONTEXTS),
            "state": rng.choice(STATES),
            "description": rng.choice(stamps) + "result",
            "creator": None if (who := rng.choice(CREATORS)) is None else {"login": who},
        }
        for _ in range(rng.randint(0, 5))
    ]
    runs = []
    for ident in rng.sample(range(1, 50), rng.randint(0, 4)):
        status, conclusion = rng.choice(RUN_FORMS)
        runs.append(
            {
                "id": ident,
                "name": rng.choice((*CONTEXTS, "lint", "build")),
                "status": status,
                "conclusion": conclusion,
                "app": rng.choice(({"slug": "dfx-agent"}, {"slug": "other"}, None)),
                "external_id": rng.choice((version, "0123456789ab", "", None)),
            }
        )
    combined = [{"context": item["context"], "state": item["state"]} for item in statuses]
    answers: dict[str, Any] = {
        f"/repos/{REPO}/pulls/{NUMBER}": {
            "state": "open",
            "merged": False,
            "draft": False,
            "title": "t",
            "head": {"sha": HEAD, "ref": "feat", "repo": {"full_name": REPO}},
            "base": {"ref": "develop"},
        },
        f"/repos/{REPO}/commits/{HEAD}/status": {"sha": HEAD, "statuses": combined, "total_count": len(combined)},
    }
    if raw is not None:
        answers[f"/repos/{REPO}/contents/.agent/ci.json"] = contents(raw)
    return FakeGitHub(
        answers=answers,
        lists={
            f"/repos/{REPO}/commits/{HEAD}/check-runs": runs,
            f"/repos/{REPO}/commits/{HEAD}/check-runs?all": runs,
            f"/repos/{REPO}/commits/{HEAD}/statuses": statuses,
        },
    )


def device_refusal(client: FakeGitHub, login: str | None) -> str | None:
    """The sentence `merge._decide` refuses with as `automerge.gate_passes` calls it, None when the head may merge."""
    settings = replace(
        workgroup_settings.DEFAULTS,
        merge_criteria=workgroup_settings.MergeCriteria(),
        separate_duties=False,
        protected_branches=(),
    )
    target: Any = SimpleNamespace(repo=REPO, number=NUMBER, task_id="t", wg_id="w")

    async def run() -> str | None:
        try:
            await device_merge._decide(
                client,  # type: ignore[arg-type]
                pool=None,
                session=device_automerge.merger_session(target),
                settings=settings,
                params={"repo": REPO, "number": NUMBER, "head_sha": HEAD},
                failure=device_automerge.Refusal,
                gate=device_merge.Gate(login),
            )
        except device_automerge.Refusal as refused:
            return str(refused)
        return None

    return asyncio.run(run())


def hub_refusal(client: FakeGitHub, login: str | None, raw: bytes | None) -> str | None:
    lists = client.lists
    status = client.answers[f"/repos/{REPO}/commits/{HEAD}/status"]
    runs = [
        {"name": item["name"], "status": item["status"], "conclusion": item["conclusion"]}
        for item in lists[f"/repos/{REPO}/commits/{HEAD}/check-runs"]
        if not display.is_display(item)  # as `gate.checks_of` reads them (ADR-3794)
    ]
    found = tuple(gate.status_of(item) for item in lists[f"/repos/{REPO}/commits/{HEAD}/statuses"])
    found += gate.app_runs_of(lists[f"/repos/{REPO}/commits/{HEAD}/check-runs?all"])
    return gate.refusal(runs, status["statuses"], found, login, raw)


@pytest.mark.parametrize("raw", DEFINITIONS)
def test_the_gate_refuses_alike(raw: bytes | None) -> None:
    rng = random.Random(len(raw or b"") * 31 + 7)
    for _ in range(60):
        client = scenario(rng, raw)
        for login in (LOGIN, None):
            assert hub_refusal(client, login, raw) == device_refusal(client, login), (raw, client)


def head_with(raw: bytes, statuses: list[dict[str, Any]], runs: list[dict[str, Any]]) -> FakeGitHub:
    """An open pull request whose head carries exactly these statuses and check runs, with the definition `raw` on its
    base."""
    combined = [{"context": item["context"], "state": item["state"]} for item in statuses]
    return FakeGitHub(
        answers={
            f"/repos/{REPO}/pulls/{NUMBER}": {
                "state": "open",
                "merged": False,
                "draft": False,
                "title": "t",
                "head": {"sha": HEAD, "ref": "feat", "repo": {"full_name": REPO}},
                "base": {"ref": "develop"},
            },
            f"/repos/{REPO}/commits/{HEAD}/status": {"sha": HEAD, "statuses": combined, "total_count": len(combined)},
            f"/repos/{REPO}/contents/.agent/ci.json": contents(raw),
        },
        lists={
            f"/repos/{REPO}/commits/{HEAD}/check-runs": runs,
            f"/repos/{REPO}/commits/{HEAD}/check-runs?all": runs,
            f"/repos/{REPO}/commits/{HEAD}/statuses": statuses,
        },
    )


@pytest.mark.parametrize("state", ["pending", "failure", "error"])
def test_the_hub_s_explaining_status_never_holds_the_gate(state: str) -> None:
    """ADR-1661 step 5: the status `agent/hub` explains the head; neither gate counts it as a check."""
    assert checks.HUB_STATUS == device_merge.HUB_STATUS == "agent/hub"
    raw = definition(check("lint", kind="light"))
    version = device_definition.version_of(raw)
    green = {"context": "agent/lint", "state": "success", "description": f"[{version}] ok", "creator": {"login": LOGIN}}
    own = {"context": "agent/hub", "state": state, "description": "merge_refused", "creator": {"login": LOGIN}}
    client = head_with(raw, [green, own], [])
    assert hub_refusal(client, LOGIN, raw) is None
    assert device_refusal(client, LOGIN) is None


RUN_OF = {
    "success": ("completed", "success"),
    "failure": ("completed", "failure"),
    "pending": ("in_progress", None),
    "error": ("completed", "cancelled"),
}
"""The form of a check run that reads as each state of a status."""


@pytest.mark.parametrize("light", [None, *STATES], ids=lambda state: f"light-{state}")
@pytest.mark.parametrize("heavy", [None, *STATES], ids=lambda state: f"heavy-{state}")
@pytest.mark.parametrize("digest", ["current", "earlier"])
@pytest.mark.parametrize("mode", ["statuses", "check-runs"])
def test_neither_gate_counts_a_heavy_check(mode: str, digest: str, heavy: str | None, light: str | None) -> None:
    """ADR-4552: whatever a heavy check left on the head, as a status or a check run, under the base's definition or an
    earlier one, both gates say what the light check alone says: green merges, a missing, running, red or cancelled one
    refuses. Red on the old state: a heavy check that was red, or running under the base's definition, refused too."""
    raw = definition(check("lint", kind="light"), check("e2e", kind="heavy"))
    version = device_definition.version_of(raw)
    left = [("agent/e2e", heavy, version if digest == "current" else "0123456789ab"), ("agent/lint", light, version)]
    statuses: list[dict[str, Any]] = []
    runs: list[dict[str, Any]] = []
    for ident, (context, state, stamp) in enumerate(left, start=1):
        if state is None:
            continue
        if mode == "statuses":
            described = {"description": f"[{stamp}] result", "creator": {"login": LOGIN}}
            statuses.append({"context": context, "state": state, **described})
            continue
        status, conclusion = RUN_OF[state]
        form = {"id": ident, "name": context, "status": status, "conclusion": conclusion}
        runs.append({**form, "app": {"slug": LOGIN.removesuffix("[bot]")}, "external_id": stamp})
    told = {None: "none", "pending": "pending", "failure": "failure", "error": "failure"}
    expected = None if light == "success" else gate.GATE.format(state=told[light])
    client = head_with(raw, statuses, runs)
    assert hub_refusal(client, LOGIN, raw) == expected
    assert device_refusal(client, LOGIN) == expected


@pytest.mark.parametrize("state", STATES)
@pytest.mark.parametrize("kinds", [("heavy",), ("light", "heavy")], ids=["heavy-alone", "with-a-light-one"])
def test_an_aggregate_left_where_every_check_is_heavy_holds_no_head(kinds: tuple[str, ...], state: str) -> None:
    """ADR-4552: where the base defines heavy checks alone, `agent/ci` stands for no check that runs and nothing posts
    it anew, so one an earlier controller left there under the same definition counts for nothing. Beside a light check
    it counts as before: the controller posts it anew from the light checks. Red on the old state: a red or pending one
    held a head of heavy checks alone for good."""
    raw = definition(*(check(kind, kind=kind) for kind in kinds))
    described = {"description": f"[{device_definition.version_of(raw)}] result", "creator": {"login": LOGIN}}
    client = head_with(raw, [{"context": "agent/ci", "state": state, **described}], [])
    told = {"success": None, "pending": "pending", "failure": "failure", "error": "failure"}[state]
    expected = None if told is None or "light" not in kinds else gate.GATE.format(state=told)
    assert hub_refusal(client, LOGIN, raw) == expected
    assert device_refusal(client, LOGIN) == expected


@pytest.mark.parametrize("raw", DEFINITIONS)
def test_the_definition_reads_alike(raw: bytes | None) -> None:
    client = FakeGitHub(answers={} if raw is None else {f"/repos/{REPO}/contents/.agent/ci.json": contents(raw)})
    expected = asyncio.run(device_merge.required_checks(client, REPO, "develop"))  # type: ignore[arg-type]
    assert gate.required_checks_of(raw) == expected
    assert gate.version_of(raw) == device_definition.version_of(raw)


@pytest.mark.parametrize(("timeout", "defined"), [(5281, True), (5400, True), (21600, True), (21601, False)])
def test_a_former_time_limit_on_the_base_still_defines_its_checks(timeout: int, defined: bool) -> None:
    """ADR-1849, addendum of 2026-12-27: a base branch from before the limit of 5280 defines its checks as before, so
    the gate can pass the pull request that corrects it."""
    contexts, heavy, _version = gate.required_checks_of(definition(check("coverage", timeout_seconds=timeout)))
    assert contexts == heavy == (frozenset({"agent/coverage"}) if defined else frozenset())


def test_the_statuses_of_a_head_agree() -> None:
    rng = random.Random(11)
    for raw in DEFINITIONS[:9]:
        for _ in range(40):
            client = scenario(rng, raw)
            path = f"/repos/{REPO}/commits/{HEAD}"
            device_found = asyncio.run(device_merge.statuses_of(client, REPO, HEAD))  # type: ignore[arg-type]
            device_found += asyncio.run(device_merge.app_runs_of(client, REPO, HEAD))  # type: ignore[arg-type]
            found = tuple(gate.status_of(item) for item in client.lists[f"{path}/statuses"])
            found += gate.app_runs_of(client.lists[f"{path}/check-runs?all"])
            assert [tuple(vars(item).values()) for item in found] == [
                tuple(vars(item).values()) for item in device_found
            ]
            version = gate.version_of(raw)
            ported = tuple(device_merge.Status(*vars(item).values()) for item in found)
            for login in (LOGIN, "someone"):
                for name in ("green_of", "earlier_of"):
                    assert getattr(gate, name)(found, login, version) == getattr(device_merge, name)(
                        ported, login, version
                    ), name
                contexts = frozenset(CONTEXTS[:3])
                assert gate.own_states(found, login, contexts) == device_merge.own_states(ported, login, contexts)


def test_odd_run_ids_and_stamps_agree() -> None:
    for run in ({"id": True}, {"id": "7"}, {}, {"id": 3}):
        assert gate.newest_first(run) == device_merge._newest_first(run)
    for text in ("[0123456789ab] x", "[0123456789AB] x", "x [0123456789ab] ", "[0123456789ab]x", ""):
        assert gate.version_in(text) == device_definition.version_in(text)


def test_the_refusal_without_the_app_names_its_reason_alike() -> None:
    """ADR-2911: the refusal asks nobody and hands nothing over, in the same words on the hub and on the device."""
    assert gate.GATE_NO_APP == device_merge.GATE_NO_APP
    assert "say in your answer that you did not merge it, and why" in gate.GATE_NO_APP
    assert "person.request" not in gate.GATE_NO_APP
    assert "human." not in gate.GATE_NO_APP
    assert "ask the operator" not in gate.GATE_NO_APP
