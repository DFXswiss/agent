"""Helpers of the start and re-run of workflows: the core repositories of the scene's organization with their branches
and pull requests, the runs the mirror keeps, the routes, and doubles of the provider the job writes with. Nothing here
reaches GitHub."""

from __future__ import annotations

import itertools
import json
from collections.abc import Callable
from datetime import timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

from agent_hub.dfx_app.provider import DfxAppError
from agent_hub.ghmirror.projector import ADVANCE_CHECKS
from agent_hub.workflowruns import catalog, jobs, store, target
from agent_hub.workflowruns.sender import Sender
from tests.platform.hub.cistart.support import RECORD_ROW, REVIEW_ROW
from tests.platform.hub.contexts.support import Checkpoints, error
from tests.platform.hub.merging.support import HEAD, pull, repo_id

AGENT, APP = "dfxswiss/agent", "dfxswiss/app"
GITHUB = {AGENT: 4711, APP: 4712}
"""GitHub's repository IDs of the kept repositories."""
OUTSIDE = "dfxswiss/example"
"""A repository the hub does not coordinate; `Estate.reach` has the installation reach it."""
IDS = {**GITHUB, OUTSIDE: 4713}
FORK = 9999
LEAD = "d" * 40
"""The head of develop, staging and main."""
SUITE, SECOND, THIRD, NAMED = "listed.yml", "listed-second.yml", "listed-third.yml", "listed-named.yml"
"""Workflows of `LISTED`, no files of this repository; `NAMED` takes an input."""
MAKER = "listed-artefact.yml"
"""The workflow of `LISTED` that makes files on the branch of a pull request of `APP`."""
LISTED = {
    **catalog.WORKFLOWS,
    AGENT: (
        *(
            catalog.Workflow(file, catalog.ARTEFACT, catalog.LEADS, catalog.LEADS, plain=True)
            for file in (SUITE, SECOND, THIRD)
        ),
        catalog.Workflow(NAMED, catalog.ARTEFACT, catalog.LEADS, catalog.LEADS, {"ref": "{branch}"}),
        *catalog.WORKFLOWS[AGENT],
    ),
    APP: (
        catalog.Workflow(MAKER, catalog.ARTEFACT, (catalog.PULL,), (catalog.PULL,)),
        *catalog.WORKFLOWS[APP],
    ),
}
"""The reviewed list with workflows that start on develop, staging and main and hold the slot of their branch. The
real one has none since the heavy suites left it (ADR-4554); the rules of a start there stay and are tested with
these. `MAKER` stands for a workflow that makes files on a pull request, which the real list has for
`realunitch/app` alone."""
REMOVED = "platform-web.yml"
"""A heavy suite the list held before: its runs and the requests for it stay in the database."""
REMOVED_MAKER = "visual-update.yml"
"""The workflow of `APP` that made its visual baselines and the list held before (ADR-1259, amendment of
2026-12-31): its runs and the requests for it stay in the database too."""
ON = store.Switches(records=True, mirror=True)
_runs = itertools.count(1000)
_keys = itertools.count(1)


class Estate:
    """The scene with `AGENT` and `APP` kept, each with develop, staging and main at `LEAD`, and no run."""

    def __init__(self, checkpoints: Checkpoints) -> None:
        self.checkpoints = checkpoints
        self.scene = checkpoints.scene
        self.desk = checkpoints.outbox.desk
        self.hub = checkpoints.outbox.hub
        self.org = str(self.desk.org)
        for name, github in GITHUB.items():
            repo = repo_id(checkpoints, name=name)
            self.desk.execute("UPDATE hub.core_repo SET github_id = %s WHERE id = %s", github, repo)
            for branch in ("develop", "staging", "main"):
                self.desk.execute(
                    "INSERT INTO hub.core_branch (id, org_id, repo_id, name, listed_at, head_sha)"
                    " VALUES (gen_random_uuid(), %s, %s, %s, now(), %s)",
                    self.org,
                    repo,
                    branch,
                    LEAD,
                )

    def reach(self, *names: str, mirrored: bool = True) -> None:
        """GitHub named `names` as the repositories the organization's installation reaches; the mirror holds a row of
        `OUTSIDE` when `mirrored`."""
        self.desk.execute(
            "INSERT INTO hub.installation_reach (org_id, repos, read_at) VALUES (%s, %s, now())"
            " ON CONFLICT (org_id) DO UPDATE SET repos = EXCLUDED.repos",
            self.org,
            list(names),
        )
        if mirrored:
            self.desk.execute(
                "INSERT INTO hub.gh_repo (id, owner, owner_id, owner_login, full_name, private, fork, archived,"
                " default_ref, fact_digest, seq, as_of, written_at, source) VALUES (%s, 'dfxswiss', 70, 'dfxswiss', %s,"
                " false, false, false, 'develop', sha256('a'), 1, now(), now(), 'delivery')",
                IDS[OUTSIDE],
                OUTSIDE,
            )

    @property
    def requests(self) -> str:
        return f"/v1/orgs/{self.org}/workflow-run-requests"

    @property
    def listed(self) -> str:
        return f"/v1/orgs/{self.org}/workflow-runs"

    def pull(
        self,
        number: int,
        *,
        name: str = APP,
        branch: str = "feature",
        head_repository: int | None = 0,
        reviewed: bool = True,
    ) -> str:
        """Open pull request `number` of `name` on `branch` at `HEAD`, linked to a task of the scene's workgroup, as the
        reader keeps it, with a clean Review 1 of its head when `reviewed`, and as the mirror keeps it: its head in
        `head_repository` (0: the repository itself; None: the mirror does not hold it). The task."""
        task = pull(self.checkpoints, number, name=name)
        repo = repo_id(self.checkpoints, name=name)
        self.desk.execute(
            "UPDATE hub.core_pull SET head = %s, read_at = %s WHERE repo_id = %s AND number = %s",
            branch,
            self.hub.clock(),
            repo,
            number,
        )
        if head_repository is not None:
            self.desk.execute(
                "INSERT INTO hub.gh_pull (id, owner, repository_id, number, state, merged, draft, head_ref, head_sha,"
                " head_repository_id, base_ref, base_sha, label_ids, labels, created_at, auto_merge, declared_switches,"
                " text_digest, fact_digest, as_of, written_at, source) VALUES (%s, 'dfxswiss', %s, %s, 'open', false,"
                " false, %s, %s, %s, 'develop', %s, '{}', '{}', now(), false, '{}', sha256('a'), sha256('b'), now(),"
                " now(), 'read')",
                GITHUB[name] * 1000 + number,
                GITHUB[name],
                number,
                branch,
                HEAD,
                head_repository or GITHUB[name],
                LEAD,
            )
        if reviewed:
            self.review(number, name=name)
        return task

    def delivery(self, event: str, *, name: str = APP, ago: float = 0.0, body: bytes = b"{}") -> None:
        """A stored delivery of `event` of the repository, `ago` seconds old, that the projector has not taken yet."""
        self.desk.execute(
            "INSERT INTO hub.github_delivery_raw (seq, delivery_id, hook_id, event, action, owner, repository, headers,"
            " body, size, digest, received_at) SELECT GREATEST(p.seq, COALESCE((SELECT max(seq) FROM"
            " hub.github_delivery_raw), 0)) + 1, gen_random_uuid()::text, gen_random_uuid(), %s, 'synchronize',"
            " 'dfxswiss', %s, '{}', %s, %s, sha256('a'), %s FROM hub.gh_position p"
            " WHERE p.name = 'projector'",
            event,
            name,
            body,
            len(body),
            self.hub.clock() - timedelta(seconds=ago),
        )

    def push(self, after: str, *, ref: str = "refs/heads/feature", name: str = APP, projected: bool = False) -> None:
        """A push delivered now that left `ref` at `after`, taken by the projector already when `projected`."""
        self.delivery("push", name=name, body=json.dumps({"ref": ref, "after": after}).encode())
        if projected:
            self.project()

    def project(self) -> None:
        """The projector takes every stored delivery, with its own statement: it also moves the range of the projected
        checks, without which the hub does not know every run."""
        [(newest,)] = self.desk.rows("SELECT COALESCE(max(seq), 0) FROM hub.github_delivery_raw")
        with self.hub.pool.connection() as connection:
            connection.execute(ADVANCE_CHECKS, {"seq": newest, "now": self.hub.clock()})

    def release(self) -> None:
        """The waiting requests end without a run, so their branches are free again. The hub deletes no request, and its
        role may not."""
        self.desk.execute(
            "UPDATE hub.workflow_run_request SET state = 'refused', reason = 'expired', ended_at = now()"
            " WHERE state = 'queued'"
        )

    def read(self, number: int, *, by: str = "read", after: float = 1) -> None:
        """Pull request `number` as kept, named by GitHub `after` seconds from now: to the reader (`read`), or in a
        `delivery`."""
        self.hub.clock.advance(after)
        self.desk.execute(
            "UPDATE hub.core_pull SET read_at = %s, written_by = %s, delivery_seq = %s WHERE number = %s",
            self.hub.clock(),
            by,
            1 if by == "delivery" else None,
            number,
        )

    def settle(self, number: int) -> None:
        """The reader reads pull request `number` as kept once more after the grace of every push until now."""
        self.project()
        self.read(number, after=target.GRACE.total_seconds() + 1)

    def review(self, number: int, *, name: str = APP, head: str = HEAD) -> None:
        """A clean Review 1 record of pull request `number` of `name` at `head`, as the hub keeps it."""
        repo = repo_id(self.checkpoints, name=name)
        record = self.desk.rows(RECORD_ROW, head, 0, repo, number)[0][0]
        self.desk.execute(REVIEW_ROW, None, record, head, "no_defect", 0, repo, number)
        self.facts(number, head, "no_defect", name=name)

    def facts(self, number: int, head: str, result: str, *, name: str = APP) -> None:
        """The Review 1 the row of the pull request names: of `head`, with `result`."""
        self.desk.execute(
            "UPDATE hub.core_pull SET review1_head_sha = %s, review1_result = %s, review1_count = 1"
            " WHERE repo_id = %s AND number = %s",
            head,
            result,
            repo_id(self.checkpoints, name=name),
            number,
        )

    def run(
        self,
        *,
        ident: int | None = None,
        attempt: int = 1,
        name: str = AGENT,
        file: str | None = SUITE,
        branch: str | None = "develop",
        head_repository: int | None = 0,
        head: str = LEAD,
        status: str = "completed",
        conclusion: str | None = None,
        ago: timedelta = timedelta(minutes=5),
        event: str | None = None,
    ) -> int:
        """A run the mirror keeps, created and last named by GitHub `ago` before the hub's clock, its branch in
        `head_repository` (0: the repository itself; None: the mirror does not know it), made by `event` (None: the
        mirror does not know it); its ID."""
        run, at = next(_runs) if ident is None else ident, self.hub.clock() - ago
        self.desk.execute(
            "INSERT INTO hub.gh_workflow_run (id, owner, repository_id, head_sha, attempt, workflow_file, status,"
            " conclusion, linked_numbers, created_at, head_branch, head_repository_id, fact_digest, as_of, written_at,"
            " source, event) VALUES (%s, 'dfxswiss', %s, %s, %s, %s, %s, %s, '{}', %s, %s, %s, sha256('a'), %s, %s,"
            " 'read', %s)",
            run,
            IDS[name],
            head,
            attempt,
            None if file is None else f".github/workflows/{file}",
            status,
            "failure" if conclusion is None and status == "completed" else conclusion,
            at,
            branch,
            IDS[name] if head_repository == 0 else head_repository,
            at,
            at,
            event,
        )
        return run

    def ask(self, actor: Any, **body: Any) -> tuple[int, Any]:
        """`POST …/workflow-run-requests` by `actor` (an actor of the scene or an agent client)."""
        self.hub.clock.advance(1)  # no two signed requests carry the same time
        sent = {"repo": "DFXswiss/agent", "idempotency_key": f"key-{next(_keys):08}", **body}
        return error(getattr(actor, "browser", actor).post(self.requests, json=sent))

    def start(self, actor: Any, workflow: str = SUITE, branch: str = "develop", **more: Any) -> tuple[int, Any]:
        return self.ask(actor, action="start", workflow=workflow, branch=branch, **more)

    def rerun(self, actor: Any, run: int, **more: Any) -> tuple[int, Any]:
        return self.ask(actor, action="rerun", run_id=run, **more)

    def show(self, actor: Any, request: str) -> tuple[int, Any]:
        self.hub.clock.advance(1)
        return error(getattr(actor, "browser", actor).get(f"{self.requests}/{request}"))

    def overview(self, actor: Any, **query: str) -> tuple[int, Any]:
        self.hub.clock.advance(1)
        params = {"repo": "DFXswiss/agent", **query}
        return error(getattr(actor, "browser", actor).get(self.listed, params=params))

    def stored(self) -> list[tuple[Any, ...]]:
        """The state and the reason of every request, those outside the list among them, the oldest first."""
        found: list[tuple[Any, ...]] = self.desk.rows(
            "SELECT state, reason FROM (SELECT id, created_at, state, reason FROM hub.workflow_run_request UNION ALL"
            " SELECT id, created_at, state, reason FROM hub.workflow_run_outside) r ORDER BY created_at, id"
        )
        return found

    def results(self) -> list[tuple[Any, ...]]:
        """The `pr.workflow_run` audit rows: result, target kind, event, reason."""
        found: list[tuple[Any, ...]] = self.desk.rows(
            "SELECT result, target_kind, detail->>'event', detail->>'reason' FROM hub.audit WHERE action = %s"
            " ORDER BY seq",
            store.AUDIT,
        )
        return found

    def sweep(self, sender: Any, switches: store.Switches = ON) -> dict[str, int]:
        """One pass of the job with `sender`."""
        return jobs.run_pass(self.hub.pool, self.hub.clock(), switches, sender)


HOOK = "app:1"
"""The webhook the hub of the estate expects (the fixture `estate`)."""


def compared(
    estate: Estate, hook: str = HOOK, *, ago: float = 0, floor: float = 86_400, unlisted: float | None = None
) -> None:
    """GitHub's list of `hook` was compared `ago` seconds ago and from `floor` seconds ago on; what was sent before
    `unlisted` seconds ago can be missing without a gap."""
    now = estate.hub.clock()
    estate.desk.execute(
        "INSERT INTO hub.gh_hook_health (hook, kind, created_at, updated_at, compared_at, first_floor, unlisted_until)"
        " VALUES (%s, 'app', %s, %s, %s, %s, %s)",
        hook,
        now,
        now,
        now - timedelta(seconds=ago),
        now - timedelta(seconds=floor),
        None if unlisted is None else now - timedelta(seconds=unlisted),
    )


def missed(
    estate: Estate,
    *,
    event: str | None = "push",
    repository: int | None = IDS[OUTSIDE],
    reason: str = "failed",
    closed_by: str | None = None,
    ago: float = 301,
) -> None:
    """GitHub sent a delivery `ago` seconds ago that the hub did not hold when the ledger looked."""
    now = estate.hub.clock()
    estate.desk.execute(
        "INSERT INTO hub.gh_delivery_gap (hook, delivery_id, event, http_status, reason, delivered_at, listed_at,"
        " closed_at, closed_by, repository_id) VALUES ('app:1', gen_random_uuid()::text, %s, 500, %s, %s, %s, %s, %s,"
        " %s)",
        event,
        reason,
        now - timedelta(seconds=ago),
        now,
        None if closed_by is None else now,
        closed_by,
        repository,
    )


def refusal(reason: str, **found: Any) -> tuple[int, dict[str, Any]]:
    return 409, {"error": "conflict", "detail": {"reason": reason, **found}}


class Provider:
    """The shared provider of DFX Agent's App: records each scoped client and request; `answer` is GitHub's status or
    the error the request raises, `data` its body, `refuse` an error of the client itself, `during` runs in the middle
    of the call."""

    def __init__(
        self,
        answer: int | Exception = 204,
        refuse: DfxAppError | None = None,
        during: Callable[[], None] = lambda: None,
        data: Any = None,
    ) -> None:
        self.answer, self.refuse, self.during, self.data = answer, refuse, during, data
        self.clients: list[tuple[str, str, str]] = []
        self.calls: list[tuple[str, str, Any]] = []

    def role(self, role: str) -> Any:
        def client(operation: str, repo: str, *, tenant: str) -> Any:
            self.clients.append((role, operation, repo))
            if self.refuse is not None:
                raise self.refuse
            return self

        return SimpleNamespace(client=client)

    def request(self, method: str, path: str, *, json: Any = None) -> Any:
        self.calls.append((method, path, json))
        self.during()
        if isinstance(self.answer, Exception):
            raise self.answer
        return SimpleNamespace(status=self.answer, data=self.data)


class Coordinating:
    """Whether and for whom the hub writes (`coordinator.writes.Coordination`). `decided` answers, for the repositories
    name `undecided` in the order it is asked, whether GitHub's answer decides on them (the last answer stays)."""

    def __init__(
        self,
        org: str,
        *,
        ready: bool = True,
        permitted: bool = True,
        reached: bool = True,
        undecided: str | None = None,
        decided: tuple[bool, ...] = (False,),
    ) -> None:
        self.org, self.ready, self.permitted = org.lower(), ready, permitted
        self.undecided, self.decided = undecided, list(decided)
        self.reached, self.asked = reached, list[str]()

    def available(self) -> bool:
        return self.ready

    def organizations(self) -> frozenset[str]:
        return frozenset({self.org})

    def known(self) -> bool:
        return True

    def decides(self, repo: str) -> bool:
        if repo != self.undecided:
            return True
        return self.decided.pop(0) if len(self.decided) > 1 else self.decided[0]

    def permits(self, org: str, repo: str) -> bool:
        """As the real one: false as well while GitHub's answer does not decide on `repo`."""
        return bool(self.permission(org, repo))

    def permission(self, org: str, repo: str) -> bool | None:
        return self.permitted and org == self.org if self.decides(repo) else None

    def reachable(self, org: str, repo: str) -> bool | None:
        """Outside the list alone: whatever `permitted` says of the listed ones."""
        self.asked.append(repo)
        return self.reached and org == self.org if self.decides(repo) else None


def sender(estate: Estate, provider: Provider | None, **coordinating: Any) -> Sender:
    """The job's real writer with `provider` as the process's provider."""
    found: Any = provider
    return Sender(Coordinating(str(UUID(estate.org)), **coordinating), lambda: found)
