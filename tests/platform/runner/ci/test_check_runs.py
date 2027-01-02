"""ADR-871 section 10: agent CI reports its results as GitHub check runs of its app - queued, in progress with its
start, completed with its conclusion and end (GitHub shows the duration), a details link and the definition's
digest - instead of, or besides, commit statuses (`Repository.reports`); the merge gate counts such a run as it counts
the app's status. Against the GitHub double of agent CI (`agent_doubles.ci.github`), which keeps check runs as GitHub
does."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from agent_doubles.ci.github import CiGitHub, Installation
from agent_runner.ci import install
from agent_runner.ci.definition import DefinitionError, stamped
from agent_runner.ci.definition import parse as parse_definition
from agent_runner.ci.github import AWAITED, REPLACED, AppGitHub, GitHubUnavailable, iso, run_phase
from agent_runner.ci.repos import ConfigError, parse
from agent_runner.github import merge

from .kit import REPO, SHA, config, config_data

KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
PEM = KEY.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
NOW = 1_800_000_000.0
VERSION = "0123456789ab"
WRITE = {"pull_requests": "write", "contents": "read", "statuses": "write", "checks": "write"}


def _app(double: CiGitHub, clock: list[float]) -> AppGitHub:
    def handler(request: httpx.Request) -> httpx.Response:
        status, headers, body = double.handle(
            request.method, request.url.path, dict(request.headers), request.url.query.decode(), request.content
        )
        return httpx.Response(status, headers=headers, content=body)

    async def sleep(_seconds: float) -> None:
        return None

    return AppGitHub(config(), lambda: PEM, transport=httpx.MockTransport(handler), wall=lambda: clock[0], sleep=sleep)


def _double(**permissions: str) -> CiGitHub:
    double = CiGitHub("Iv23-test", expires_at="2027-01-15T09:00:00Z")
    double.installations[11] = Installation({REPO}, permissions or dict(WRITE))
    return double


@pytest.mark.parametrize(
    ("state", "description", "expected"),
    [
        ("pending", stamped(VERSION, "held until Review 1"), ("queued", None)),
        ("pending", stamped(VERSION, "queued"), ("queued", None)),
        ("pending", stamped(VERSION, "running"), ("in_progress", None)),
        ("pending", "running", ("in_progress", None)),
        # the aggregate `agent/ci`: it runs while one of the head's checks does
        ("pending", stamped(VERSION, "1 of 2 running, 1 queued"), ("in_progress", None)),
        ("pending", stamped(VERSION, "12 of 12 running"), ("in_progress", None)),
        ("pending", stamped(VERSION, "0 of 2 running, 2 queued"), ("queued", None)),
        ("pending", stamped(VERSION, "waiting for a clean Review 1 record of this head"), ("queued", None)),
        ("pending", stamped(VERSION, "retry 2/3 after runner_restarted"), ("queued", None)),
        ("success", stamped(VERSION, "passed in 3m 2s"), ("completed", "success")),
        ("failure", stamped(VERSION, "failed in 1m"), ("completed", "failure")),
        ("error", stamped(VERSION, "superseded by a newer head"), ("completed", "cancelled")),
        # every `error` is no result: `cancelled` (a check that timed out is posted `failure`, `STATUS_OF`)
        ("error", stamped(VERSION, "error (runner_restarted)"), ("completed", "cancelled")),
        ("error", stamped(VERSION, "cancelled (stopped)"), ("completed", "cancelled")),
    ],
)
def test_a_status_maps_to_the_phase_of_a_check_run(state: str, description: str, expected: Any) -> None:
    assert run_phase(state, description) == expected


def test_a_check_goes_from_queued_through_running_to_completed_with_its_times_and_link() -> None:
    double = _double()
    clock = [NOW]
    app = _app(double, clock)
    repository = replace(config().repositories[0], reports="check_runs")

    def report(state: str, description: str) -> None:
        asyncio.run(
            app.status(
                repository,
                SHA,
                state=state,
                context="agent/test",
                description=stamped(VERSION, description),
                target_url="https://dev-agent.example/t/1",
            )
        )

    report("pending", "queued")
    clock[0] = NOW + 10
    report("pending", "running")
    report("pending", "running")  # a report again while it runs keeps its start
    clock[0] = NOW + 190
    report("success", "passed in 3m")
    assert double.statuses == []  # check runs only
    # the run that says "running" was created so: GitHub tells the hub of no step from `queued` to `in_progress`
    assert [(method, number, body["status"]) for method, number, body in double.run_writes] == [
        ("POST", 1, "queued"),
        ("POST", 2, "in_progress"),
        ("PATCH", 1, "completed"),
        ("PATCH", 2, "completed"),
    ]
    waited = double.check_runs[1]
    assert (waited["conclusion"], waited["output"]["summary"]) == ("cancelled", stamped(VERSION, REPLACED))
    run = double.check_runs[2]
    assert run["name"] == "agent/test"
    assert run["head_sha"] == SHA
    assert run["status"] == "completed"
    assert run["conclusion"] == "success"
    assert run["started_at"] == iso(NOW + 10)
    assert run["completed_at"] == iso(NOW + 190)
    assert run["details_url"] == "https://dev-agent.example/t/1"
    assert run["external_id"] == VERSION
    assert run["output"] == {"title": "agent/test: passed", "summary": stamped(VERSION, "passed in 3m")}


def test_a_check_judged_again_after_it_completed_is_a_new_run() -> None:
    """GitHub never moves a completed check run back (the double refuses it as GitHub does): a head checked again -
    a changed definition of the base, a head that comes back - gets a new run of that name, which GitHub shows."""
    double = _double()
    clock = [NOW]
    app = _app(double, clock)
    repository = replace(config().repositories[0], reports="check_runs")

    def report(state: str, description: str) -> None:
        asyncio.run(app.status(repository, SHA, state=state, context="agent/test", description=description))

    report("pending", "running")
    report("success", "passed")
    report("pending", "queued")
    clock[0] = NOW + 5
    report("pending", "running")
    report("failure", "failed")
    assert [double.check_runs[number]["conclusion"] for number in (1, 2, 3)] == ["success", "cancelled", "failure"]
    assert double.check_runs[3]["started_at"] == iso(NOW + 5)
    assert [(method, number) for method, number, _ in double.run_writes] == [
        ("POST", 1),
        ("PATCH", 1),
        ("POST", 2),
        ("POST", 3),
        ("PATCH", 2),
        ("PATCH", 3),
    ]
    status, _headers, _body = double.handle(
        "PATCH",
        f"/repos/{REPO}/check-runs/1",
        {"authorization": f"Bearer {next(iter(double.tokens))}"},
        "",
        b'{"status": "queued"}',
    )
    assert status == 422


def test_both_reports_post_the_status_and_the_check_run() -> None:
    double = _double()
    app = _app(double, [NOW])
    repository = replace(config().repositories[0], reports="both")
    asyncio.run(app.status(repository, SHA, state="failure", context="agent/format", description="failed"))
    assert len(double.statuses) == 1
    assert double.check_runs[1]["conclusion"] == "failure"
    assert "external_id" not in double.check_runs[1]  # a text without a digest names none
    assert "details_url" not in double.check_runs[1]


def test_a_run_github_no_longer_knows_is_created_anew() -> None:
    repository = replace(config().repositories[0], reports="check_runs")
    double = _double()
    app = _app(double, [NOW])
    asyncio.run(app.status(repository, SHA, state="pending", context="agent/test", description="running"))
    double.check_runs.clear()  # GitHub no longer knows the run the controller remembers
    asyncio.run(app.status(repository, SHA, state="success", context="agent/test", description="passed"))
    assert [run["conclusion"] for run in double.check_runs.values()] == ["success"]
    with pytest.raises(ValueError, match="neutral"):
        asyncio.run(app.check_run(repository, SHA, state="neutral", context="agent/test", description="x"))


def test_an_answer_without_an_id_is_unavailable() -> None:
    double = _double()
    double.faults["check_runs"] = [(201, {"id": "x"})]
    app = _app(double, [NOW])
    repository = replace(config().repositories[0], reports="check_runs")
    with pytest.raises(GitHubUnavailable):
        asyncio.run(app.status(repository, SHA, state="pending", context="agent/test", description="queued"))


def test_agent_ci_never_reports_under_the_approval_gates_name() -> None:
    """The gate and agent CI share the App the rulesets trust for `agent/approval`: a check of the pull request's code
    must never post that name (ADR-871 section 2)."""
    with pytest.raises(DefinitionError) as refused:
        parse_definition(b'{"checks": [{"name": "approval", "command": "true", "cpus": 4}]}')
    assert refused.value.pointer == "/checks/0/name"
    double = _double()
    app = _app(double, [NOW])
    for reports in ("statuses", "check_runs", "both"):
        repository = replace(config().repositories[0], reports=reports)
        with pytest.raises(ValueError, match="agent/approval"):
            asyncio.run(app.status(repository, SHA, state="success", context="agent/approval", description="passed"))
    with pytest.raises(ValueError, match="agent/approval"):
        asyncio.run(app.check_run(repository, SHA, state="success", context="agent/approval", description="passed"))
    assert double.statuses == []
    assert double.check_runs == {}


def test_the_remembered_runs_are_bounded_and_an_unfinished_one_is_never_forgotten() -> None:
    double = _double()
    app = _app(double, [NOW])
    app.runs.kept = 2
    repository = replace(config().repositories[0], reports="check_runs")
    for name, state in (("agent/a", "pending"), ("agent/b", "success"), ("agent/c", "pending")):
        asyncio.run(app.status(repository, SHA, state=state, context=name, description="queued"))
    with pytest.raises(GitHubUnavailable, match=AWAITED):  # two unfinished ones leave no room
        asyncio.run(app.status(repository, SHA, state="pending", context="agent/d", description="queued"))
    assert [key[2] for key in app.runs.places] == ["agent/a", "agent/c"]
    asyncio.run(app.status(repository, SHA, state="success", context="agent/a", description="passed"))
    asyncio.run(app.status(repository, SHA, state="pending", context="agent/d", description="queued"))
    assert [key[2] for key in app.runs.places] == ["agent/c", "agent/d"]


def test_the_reports_mode_is_read_and_refused_out_of_form() -> None:
    data = config_data()
    assert parse(data).repositories[0].reports == "statuses"
    assert parse(data).repositories[0].as_statuses
    assert not parse(data).repositories[0].as_check_runs
    data["repositories"][0]["reports"] = "check_runs"
    found = parse(data).repositories[0]
    assert (found.as_statuses, found.as_check_runs) == (False, True)
    data["repositories"][0]["reports"] = "annotations"
    with pytest.raises(ConfigError, match="reports"):
        parse(data)


def test_install_takes_the_reports_mode() -> None:
    ids = "org=01a20964-2442-7c23-b94c-42cbc7f9d1fe,wg=01a20964-2442-786c-8adf-f5eda558456c"
    more = "task=01a25c8a-73f0-7c56-b917-0b413619b734,session=01a25c8a-741b-7983-9603-773200f957de"
    entry = install.repository_option(f"repo={REPO},{ids},{more},reports=both")
    assert entry["reports"] == "both"
    assert "reports" not in install.repository_option(f"repo={REPO},{ids},{more}")
    with pytest.raises(install.InstallFailed, match="repository_invalid"):
        install.repository_option(f"repo={REPO},{ids},{more},reports=annotations")


def test_the_merge_gate_counts_the_apps_check_runs_by_their_digest() -> None:
    class Client:
        async def items(
            self, path: str, *, key: str | None = None, max_pages: int = 100, query: dict[str, str] | None = None
        ) -> list[Any]:
            assert path == f"/repos/{REPO}/commits/{SHA}/check-runs"
            assert key == "check_runs"
            assert query == {"filter": "all"}  # every run of a name, not only the newest (Review 2 of #900)
            return [
                {
                    "name": "agent/test",
                    "status": "completed",
                    "conclusion": "success",
                    "external_id": VERSION,
                    "app": {"slug": "dfx-agent"},
                },
                {
                    "name": "agent/format",
                    "status": "in_progress",
                    "conclusion": None,
                    "external_id": VERSION,
                    "app": {"slug": "dfx-agent"},
                },
                {
                    "name": "agent/checks",
                    "status": "completed",
                    "conclusion": "failure",
                    "external_id": VERSION,
                    "app": {"slug": "dfx-agent"},
                },
                {
                    "name": "agent/old",
                    "status": "completed",
                    "conclusion": "success",
                    "external_id": "ffffffffffff",
                    "app": {"slug": "dfx-agent"},
                },
                {
                    "name": "agent/fake",
                    "status": "completed",
                    "conclusion": "success",
                    "external_id": VERSION,
                    "app": {"slug": "someone-else"},
                },
                {"name": "lint", "status": "completed", "conclusion": "success", "app": None},
            ]

    client: Any = Client()
    found = asyncio.run(merge.app_runs_of(client, REPO, SHA))
    login = "dfx-agent[bot]"  # the platform App 6080269 (ADR-871 section 1)
    assert merge.green_of(found, login, VERSION) == frozenset({"agent/test"})
    assert merge.earlier_of(found, login, VERSION) == frozenset({"agent/old"})
    assert found[-1] == merge.Status("lint", "success", "", None)
