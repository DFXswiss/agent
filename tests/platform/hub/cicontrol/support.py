"""Helpers of the hub's CI controller: a pull request of a repository whose checks the platform runs, doubles for what
the controller asks and tells GitHub, and a device that carries a check."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

from agent_hub.cicontrol import checkruns, definition, jobs, lead, statuses, texts
from agent_hub.ciplace import jobs as places
from agent_hub.dfx_app import ci_checks, display
from agent_hub.dfx_app.identity import CI_CHECKS
from agent_hub.dfx_app.provider import DfxAppError
from agent_hub.measuring import sources
from agent_hub.measuring.writer import NotWritten
from agent_hub.prflow import checkrun, live
from agent_hub.pulls import mergebase
from agent_hub.pulls.github_app import GitHubAppError, RestAnswer
from tests.platform import feature_switches
from tests.platform.hub.capacity.test_moves import ROOM
from tests.platform.hub.cistart.support import RECORD_ROW, REVIEW_ROW, device_open
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.merging.support import HEAD, pull, repo_id
from tests.platform.hub.pulls.routes.test_pulls_read_timing import V7

BACKEND = "dfxswiss/backend"
NUMBER = 7
BASE = "e" * 40
APPROVAL = frozenset({"agent/approval"})
LINK = "https://codeload.github.com/dfxswiss/backend/legacy.tar.gz/x"
MERGE_BASE = "d" * 40
BASE_LINK = LINK.removesuffix("x") + "y"
ORIGIN = "https://hub.invented.example"
"""The hub's address in the links of the controller. A check run links only to a page under `https`
(`display.form_holds`), and the address of the test hub is `http`."""
CHECKS = [
    {"name": "checks", "kind": "light", "command": "make checks", "cpus": 1, "timeout_seconds": 600},
    {"name": "format", "kind": "light", "command": "make format", "cpus": 1, "timeout_seconds": 600},
    {"name": "e2e", "kind": "heavy", "command": "make e2e", "cpus": 1, "timeout_seconds": 1200},
    {"name": "suite", "kind": "heavy", "command": "make suite", "cpus": 1, "timeout_seconds": 1200},
]
RESULT = {
    "state": "passed",
    "reason": None,
    "exit_code": 0,
    "duration_ms": 61_000,
    "counts": {"passed": 3},
    "check_id": "ck-0123456789ab",
    "job_id": "j-0123456789ab",
    "workvm_id": "wvm-01234567",
}


def document(checks: list[dict[str, Any]] | None = None) -> bytes:
    return json.dumps({"version": 1, "checks": CHECKS if checks is None else checks}).encode()


@dataclass
class CheckRun:
    """A check run as GitHub shows it."""

    id: int
    sha: str
    name: str
    status: str
    conclusion: str | None
    title: str
    text: str
    digest: str | None

    @property
    def shown(self) -> tuple[str, str]:
        """In the words of a commit status."""
        state = {None: "pending", "cancelled": "error"}.get(self.conclusion, str(self.conclusion))
        return state, self.text

    def answer(self, sent: dict[str, Any]) -> dict[str, Any]:
        """The fields of GitHub's answer to the write `sent` that the hub reads."""
        app_id, slug = display.app()
        found = {"id": self.id, "head_sha": self.sha, "name": self.name, "status": self.status}
        found |= {"conclusion": self.conclusion, "completed_at": sent.get("completed_at")}
        found |= {"started_at": sent.get("started_at"), "app": {"id": app_id, "slug": slug}, "check_suite": {"id": 3}}
        return found


class GitHub:
    """What the controller reads and writes at GitHub. `answer` stands in for GitHub's to the next writes of a check
    run: `held:…` and `refused:…` for one that wrote nothing, `unclear:…` for one GitHub carried out all the same
    while `arrives` is true. With `whole` an answer shows the check run (`CheckRun.answer`), else its ID alone, so the
    hub learns a result only from a delivery."""

    def __init__(self) -> None:
        self.raw: bytes | None = document()
        self.runs: dict[int, CheckRun] = {}
        self.sent: list[tuple[str, str, str, str | None]] = []
        self.posted: list[tuple[str, str, str]] = []
        self.links = 0
        self.fault: Exception | None = None
        self.answer, self.arrives = checkrun.DONE, True
        self.linked = self.based = True
        self.whole = False
        self.merge_base = MERGE_BASE
        self.compared: list[str] = []

    def available(self) -> bool:
        return True

    def at(self, _org: str, _repo: str, _commit: str) -> definition.Definition | None:
        if self.fault is not None:
            raise self.fault
        return None if self.raw is None else definition.parse(self.raw)

    def link(self, commit: sources.Commit) -> str:
        self.links += 1
        if not self.linked:
            raise NotWritten("source_http_404")
        return BASE_LINK if commit.head == self.merge_base else LINK

    async def rest(self, path: str, _params: Any, *, keep: bool) -> RestAnswer:
        """The comparison the synchronizer reads (`agent_hub.pulls.mergebase`)."""
        assert not keep
        self.compared.append(path.removeprefix(f"/repos/{BACKEND}/compare/"))
        if not self.based:
            raise GitHubAppError("not_found", 404)
        return RestAnswer({"merge_base_commit": {"sha": self.merge_base}})

    def post(self, _head: Any, entry: statuses.Entry, url: str) -> dict[str, Any] | None:
        if self.fault is not None:
            raise self.fault
        assert "?tab=ci&run=" in url
        self.posted.append((entry.context, entry.state, entry.description.split("] ", 1)[1]))
        return {"id": 900 + len(self.posted), "context": entry.context, "state": entry.state} if self.whole else None

    def send(self, _org: str, repo: str, ident: int | None, body: dict[str, Any]) -> tuple[str, int | None]:
        """A write of a check run; one the App's operation refuses, or GitHub could not carry out, fails the test."""
        method = "POST" if ident is None else "PATCH"
        assert repo == BACKEND
        assert ci_checks.refusal(method, body, APPROVAL) is None, body
        self.sent.append((method, body["name"], body["status"], body.get("conclusion")))
        if self.answer != checkrun.DONE and not (self.answer.startswith(checkrun.UNCLEAR) and self.arrives):
            return self.answer, ident
        if ident is None:
            made = max(self.runs, default=1000) + 1
            self.runs[made] = CheckRun(made, body["head_sha"], body["name"], "", None, "", "", None)
        else:
            made = ident
            if made not in self.runs or self.runs[made].status == "completed":
                return "refused:http_422", ident
        run = self.runs[made]
        assert run.name == body["name"]
        run.status, run.conclusion = body["status"], body.get("conclusion")
        run.title, run.text = body["output"]["title"], texts.STAMP.sub("", body["output"]["summary"], count=1)
        run.digest = body.get("external_id", run.digest)
        return self.answer, ident if self.answer != checkrun.DONE else made

    def named(self, context: str = "agent/ci", sha: str | None = None) -> list[CheckRun]:
        """The check runs of the name, oldest first."""
        return [run for _, run in sorted(self.runs.items()) if run.name == context and sha in (None, run.sha)]

    def last(self, context: str = "agent/ci", sha: str | None = None) -> tuple[str, str] | None:
        """What the newest check run of the name says."""
        found = self.named(context, sha)
        return found[-1].shown if found else None

    def unfinished(self) -> list[tuple[str, str]]:
        return [(run.name, run.sha) for _, run in sorted(self.runs.items()) if run.status != "completed"]


class App:
    """The provider behind the hub's real writer (`Wire`): it answers each request about a check run as GitHub does with
    what `GitHub.send` makes of it, and keeps every request as it left the writer."""

    def __init__(self, github: GitHub) -> None:
        self.github = github
        self.requests: list[tuple[str, str, dict[str, Any]]] = []

    def ready(self) -> bool:
        return True

    def role(self, role: str) -> App:
        assert role == "coordinator"
        return self

    def client(self, operation: str, repo: str, *, tenant: str) -> Any:
        assert operation == CI_CHECKS

        def request(method: str, path: str, *, json: dict[str, Any]) -> Any:
            self.requests.append((method, path, json))
            whole, _, ident = path.partition("/check-runs/")
            assert (method, whole) == (("PATCH", f"/repos/{repo}") if ident else ("POST", f"/repos/{repo}/check-runs"))
            outcome, made = self.github.send(tenant, repo, int(ident) if ident else None, json)
            kind, _, code = outcome.partition(":")
            if code.startswith("http_"):
                return SimpleNamespace(status=int(code.removeprefix("http_")), data=None)
            if outcome != checkrun.DONE:
                raise DfxAppError(code or outcome, unsent=kind == "held")
            shown = {"id": made}
            if self.github.whole and made is not None:
                shown = self.github.runs[made].answer(json)
            return SimpleNamespace(status=200 if ident else 201, data=shown)

        return SimpleNamespace(request=request)


class Wire(statuses.ReportWriter):
    """The hub's real writer of the check runs over `App`; only a commit status goes straight to the double."""

    def __init__(self, github: GitHub) -> None:
        self.app = App(github)
        scope: Any = SimpleNamespace(known=True, permits=lambda _org, repo: repo == BACKEND)
        source: Any = lambda: self.app  # noqa: E731 - stands for the shared provider (`shared.current`)
        super().__init__(source, lambda: scope)

    def post(self, head: Any, entry: statuses.Entry, url: str) -> Any:
        return self.app.github.post(head, entry, url)


class Scene:
    """Pull request `NUMBER` of `BACKEND` at `HEAD`, a device with room, and the controller's passes."""

    def __init__(self, checkpoints: Checkpoints, github: GitHub) -> None:
        self.checkpoints, self.github = checkpoints, github
        self.pace = mergebase.Pace()
        self.desk, self.hub = checkpoints.outbox.desk, checkpoints.outbox.hub
        config = replace(self.hub.config, public=replace(self.hub.config.public, origin=ORIGIN))
        self.context = SimpleNamespace(pool=self.hub.pool, clock=self.hub.clock, config=config)
        self.task = pull(checkpoints, NUMBER, name=BACKEND)
        self.repo = repo_id(checkpoints, name=BACKEND)
        self.set(responsible_task=self.task)
        self.branch("develop", BASE)
        self.desk.online(checkpoints.outbox.device, ROOM)
        # this device alone: the other one of the scene is online as well and would take its turn
        self.desk.execute(
            "UPDATE hub.device SET features = array_append(features, 'ci.hub_check') WHERE id = %s",
            checkpoints.outbox.device.id,
        )
        self.silent()

    @contextmanager
    def without(self, *switches: str) -> Iterator[None]:
        """The hub and its jobs with these switches off and every other one on."""
        state, config = self.hub.app.state, self.context.config
        original = state.hub
        off = replace(config, features=feature_switches.without(*switches))
        state.hub, self.context.config = replace(original, config=off), off
        try:
            yield
        finally:
            state.hub, self.context.config = original, config

    def set(self, **values: Any) -> None:
        for column, value in values.items():
            self.desk.execute(
                f"UPDATE hub.core_pull SET {column} = %s WHERE repo_id = %s AND number = %s", value, self.repo, NUMBER
            )

    def branch(self, name: str, sha: str) -> None:
        self.desk.execute(
            "INSERT INTO hub.core_branch (id, org_id, repo_id, name, listed_at, head_sha)"
            " VALUES (gen_random_uuid(), %s, %s, %s, now(), %s)",
            str(self.desk.org),
            self.repo,
            name,
            sha,
        )

    def review(self, head: str = HEAD) -> None:
        record = self.desk.rows(RECORD_ROW, head, 0, self.repo, NUMBER)[0][0]
        self.desk.execute(REVIEW_ROW, None, record, head, "no_defect", 0, self.repo, NUMBER)
        self.set(review1_result="no_defect", review1_head_sha=head, review1_count=1)

    def silent(self) -> None:
        """No device's controller has asked for as long as the hub waits, so it leads."""
        now = self.hub.clock()
        heard = now - lead.SILENT
        self.desk.execute("UPDATE hub.ci_controller SET heard_at = %s, seen_at = %s, leads = true", heard, now)

    def asks(self) -> None:
        """The CI controller of a platform device asks for its starts; the scene's device is one for this question."""
        device = self.checkpoints.outbox.device.id
        kind = "UPDATE hub.device SET kind = %s, owner_org = %s WHERE id = %s"
        [owner] = self.desk.rows("SELECT owner_org FROM hub.device WHERE id = %s", device)[0]
        self.desk.execute(kind, "platform", None, device)
        assert device_open(self.checkpoints)[0] == 200
        self.desk.execute(kind, "org", owner, device)

    def wait(self, seconds: int, *, step: int = 30) -> None:
        """Time goes on while the hub looks every `step` seconds."""
        for _ in range(0, seconds, step):
            self.hub.clock.advance(step)
            jobs.plan(self.context)

    def start(self, *checks: str, rerun: bool = False, past_review: bool = False, actor: bool = True) -> str:
        scene = self.checkpoints.scene
        return str(
            self.desk.rows(
                "INSERT INTO hub.ci_start (id, org_id, wg_id, repo, number, head_sha, checks, actor_id, state,"
                f" created_at, rerun, past_review) VALUES ({V7}, %s, %s, %s, %s, %s, %s, %s, 'open', %s,"
                " %s, %s) RETURNING id",
                str(scene.org),
                str(scene.wg),
                BACKEND,
                NUMBER,
                HEAD,
                list(checks),
                scene.writer.id if actor else None,
                self.hub.clock(),
                rerun,
                past_review,
            )[0][0]
        )

    def ended(self, start: str) -> tuple[Any, ...]:
        row = self.desk.rows("SELECT state, reason, by_hub, device_id FROM hub.ci_start WHERE id = %s", start)[0]
        return tuple(row)

    def bases(self) -> int:
        """The synchronizer's step that reads the merge bases; how many it kept."""
        app: Any = self.github
        return asyncio.run(mergebase.read_due(self.context, app, [UUID(str(self.repo))], self.pace))

    def turn(self, seconds: int = 5) -> None:
        """One round of every job, and time goes on."""
        jobs.plan(self.context)
        places.run(self.context)
        self.bases()
        jobs.links(self.context)
        jobs.plan(self.context)
        jobs.write_statuses(self.context)
        self.hub.clock.advance(seconds)

    def orders(self) -> list[dict[str, Any]]:
        self.hub.clock.advance(1)
        response = self.checkpoints.client().get("/v1/device/state")
        assert response.status_code == 200, response.text
        return list(response.json().get("ci_checks") or [])

    def report(self, order: dict[str, Any], state: str, /, **result: Any) -> dict[str, Any]:
        self.hub.clock.advance(1)
        body: dict[str, Any] = {"id": order["id"], "state": state}
        if state == "ended":
            body["result"] = {**RESULT, **result}
        response = self.checkpoints.client().post("/v1/device/ci-placements/report", json=body)
        assert response.status_code == 200, response.text
        return dict(response.json())

    def carry(self, **result: Any) -> list[str]:
        """The device carries every check it was given to its end; their names."""
        found = self.orders()
        for order in found:
            assert self.report(order, "running")["claimed"] is True
            self.report(order, "ended", **result)
        return [str(order["check"]["name"]) for order in found]

    def write(self, seconds: int = 0) -> int:
        """One pass of the reports `seconds` later; the writes GitHub took."""
        self.hub.clock.advance(seconds)
        return jobs.write_statuses(self.context)

    def kept(self) -> str:
        """The mirror holds the repository; its owner."""
        owner = BACKEND.split("/", maxsplit=1)[0]
        if not self.desk.rows("SELECT 1 FROM hub.gh_repo WHERE full_name = %s", BACKEND):
            self.desk.execute(
                "INSERT INTO hub.gh_repo (id, owner, owner_id, owner_login, full_name, private, fork, archived,"
                " default_ref, fact_digest, seq, as_of, written_at, source) VALUES (7, %s, 70, %s, %s, false, false,"
                " false, 'develop', sha256('r'), 1, now(), now(), 'delivery')",
                owner,
                owner,
                BACKEND,
            )
        return owner

    def whole(self, later: int = 0) -> None:
        """`later` seconds go by; then the projector has taken every stored delivery, and the hub has just compared its
        ledger with GitHub's list."""
        self.hub.clock.advance(later)
        self.kept()
        self.desk.execute(
            "UPDATE hub.gh_position p SET seq = f.seq, checks_through = f.seq, checks_since = 0 FROM"
            " (SELECT GREATEST(1, max(seq)) AS seq FROM hub.github_delivery_raw) f WHERE p.name = 'projector'"
        )
        self.desk.execute(
            "INSERT INTO hub.gh_hook_health (hook, kind, created_at, updated_at, compared_at) VALUES ('app:1', 'app',"
            " now(), now(), %s) ON CONFLICT (hook) DO UPDATE SET compared_at = EXCLUDED.compared_at",
            self.hub.clock(),
        )

    def waits(self) -> None:
        """The hub stored a delivery of the repository, and the projector has not come to it yet."""
        self.desk.execute(
            "INSERT INTO hub.github_delivery_raw (seq, delivery_id, hook_id, event, repository, headers, body, size,"
            " digest, received_at) SELECT GREATEST(p.seq, (SELECT max(seq) FROM hub.github_delivery_raw)) + 1,"
            " gen_random_uuid()::text, gen_random_uuid(), 'check_run', %s, '{}', '\\x7b7d', 2, sha256('\\x7b7d'), %s"
            " FROM hub.gh_position p WHERE p.name = 'projector'",
            BACKEND,
            self.hub.clock(),
        )

    def lost(self, ago: int = 0) -> None:
        """GitHub lists a delivery of a check run it sent `ago` seconds ago, and the hub never took it."""
        self.desk.execute(
            "INSERT INTO hub.gh_delivery_gap (hook, delivery_id, event, http_status, reason, delivered_at, listed_at,"
            " repository_id) VALUES ('app:1', %s, 'check_run', 0, 'failed', %s, now(), 7)",
            f"lost-{ago}",
            self.hub.clock() - timedelta(seconds=ago),
        )

    def mirror(self, *runs: CheckRun, ago: int = 0) -> None:
        """GitHub's deliveries of the check runs (every one by default) reached the hub `ago` seconds ago."""
        owner = self.kept()
        for run in runs or tuple(self.github.runs.values()):
            self.desk.execute(
                "INSERT INTO hub.gh_check_run (id, repository_id, head_sha, name, suite_id, app_id, status,"
                " conclusion, fact_digest, seq, as_of, written_at, source, owner) VALUES (%s, 7, %s, %s, 3, %s, %s,"
                " %s, sha256('f'), 1, %s, now(), 'delivery', %s) ON CONFLICT (id, owner) DO UPDATE SET"
                " status = EXCLUDED.status, conclusion = EXCLUDED.conclusion, as_of = EXCLUDED.as_of",
                run.id,
                run.sha,
                run.name,
                display.app()[0],
                run.status,
                run.conclusion,
                self.hub.clock() - timedelta(seconds=ago),
                owner,
            )

    def left(self, name: str, *, ident: int, conclusion: str | None = None, sha: str = HEAD, ago: int = 0) -> CheckRun:
        """A check run a device's controller made, as GitHub and the mirror show it."""
        status = "in_progress" if conclusion is None else "completed"
        run = CheckRun(ident, sha, name, status, conclusion, f"{name}: running", "running", "0123456789ab")
        self.github.runs[ident] = run
        self.mirror(run, ago=ago)
        return run

    def checks(self) -> dict[str, tuple[Any, ...]]:
        """The newest run of each check of the newest head: its state, reason and number."""
        rows = self.desk.rows(
            "SELECT DISTINCT ON (name) name, state, reason, n FROM hub.ci_check WHERE head_id ="
            " (SELECT id FROM hub.ci_head ORDER BY created_at DESC, id DESC LIMIT 1) ORDER BY name, n DESC"
        )
        return {row[0]: tuple(row[1:]) for row in rows}


@pytest.fixture
def github(monkeypatch: pytest.MonkeyPatch) -> GitHub:
    found = GitHub()
    monkeypatch.setattr(definition, "READER", [found])
    monkeypatch.setattr(statuses, "WRITER", [Wire(found)])
    monkeypatch.setattr(live, "PACE", [live.Pace(burst=200)])  # `test_checkruns.py` tests the real one
    monkeypatch.setattr(checkruns, "_TRIED", {})
    monkeypatch.setattr(sources, "SOURCE", [found])
    return found


@pytest.fixture
def scene(checkpoints: Checkpoints, github: GitHub) -> Scene:
    return Scene(checkpoints, github)
