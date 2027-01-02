"""U-RUN-github: the ways of "Connect GitHub" (KOR-65, ADR-015 addendum) against the GitHub double: the OAuth App's
device flow is preferred when it is set up (scopes `repo workflow`, an OAuth token that reaches every repository of
the account), `{app}` names the device flow, a flow that is not set up is `flow_unavailable` (never a dead
`upstream_error`), and the live channel announces the ways of the device."""

from __future__ import annotations

from collections.abc import Callable
from types import SimpleNamespace
from urllib.parse import parse_qs

import pytest

from agent_runner.credentials import cache
from agent_runner.github.device_flow import OAUTH_SCOPES
from agent_runner.sync.ws import CENTRAL_FEATURES, DEVICE_WORK, features

from ..credentials.kit import ALICE, CLIENT_ID, Env
from .conftest import GitHub
from .test_device_flow import connect

OAUTH_ID = "Ov23double00000000"
ANNOUNCED = (
    "run.placed",
    "run.relay",
    "log.admit",
    "log.org_assign",
    "log.platform_join",
    "log.policy",
    "log.support",
    "log.trust",
    "log.agents_alongside",
    "log.agent_access",
    "log.agent_chain",
    "vm.choice",
    "github.ways",
    "github.identities",
    "github.enablement",
    "github.app",
    "prompt.withdraw",
    "subscriptions",
    "agent.profiles",
    "platform.analysis",
    "subscriptions.parallel",
    "vnc",
    "terminal",
    "terminal.files",
    "browser.operate",
    "task.model",
    "telegram",
    "code.runner_outdated",  # the hub's compatibility window (agent_hub.compat)
    "model.access_order",
    "orchestrator.lookups",
    "model.relay",
    "profile.tools",
    "mac.booking",
    "vm.cpus",
    "capacity.move",
    "review.once",
    "subagent.retry",
    "model.admin_private",
    "model.program_records",
    "model.program_personal",
    "subscriptions.own",
    "ready.hub",
    "review.ended",
    "github.release_review",
    "github.person_act",
    "github.person_act_agent",
    "wait.self_pull",
    "mac.refusal",
    "loki.pending",
    "subscriptions.addresses",
    "program.sessions",
    "start.confirmed",
    "subagent.beside",
    "log.capacity",
    "child.program",
    "work.placed",
    "login.program_options",
    "subscriptions.own_words",
    "child.refusal",
    "idle.live",
    "rerun.heavy",
    "hold.files",
    "notice.checks_unread",
    *DEVICE_WORK,
)
"""What every device announces before its GitHub ways, in the order of `agent_runner.sync.ws.FEATURES` (`run.placed`,
`ready.hub`, `review.ended`, `wait.self_pull`, `mac.refusal`, `loki.pending`, `log.capacity` and `child.program` as that
list names them; `subscriptions.addresses`: ADR-1892 section 6e; `model.program_records`, `model.program_personal`,
`subscriptions.own`, `subscriptions.own_words`: ADR-1882; `start.confirmed`, `subagent.beside`: ADR-2928;
`github.release_review`: ADR-1821 section 7;
`github.person_act`: ADR-3726; `github.person_act_agent`: ADR-4749;
`wait.self_pull`: ADR-1191;
`github.app`: ADR-681; `terminal`, `terminal.files`: ADR-544;
`task.model`: ADR-641; `telegram`: ADR-706; `model.access_order`: ADR-818; `orchestrator.lookups`: ADR-912;
`model.admin_private`: ADR-1907; `mac.refusal`: ADR-1106;
`model.relay`: ADR-538 section 3a; `profile.tools`: ADR-1012; `mac.booking`:
ADR-1106; `vm.cpus`: ADR-1085; `capacity.move`: ADR-1284; `review.once`: ADR-1145; `subagent.retry`: the owner's
order of 2026-12-15, SUBAGENT-RETRY; `program.sessions`: ADR-544; `start.confirmed`, `subagent.beside`: ADR-2928;
`log.capacity`: VM-SLOTS; `work.placed`: ML-18; `child.refusal`: ADR-4487; `idle.live`: ADR-4588;
`rerun.heavy`: RERUN-HEAVY; `hold.files`: ADR-4767; `notice.checks_unread`: ADR-695; `browser.operate`: ADR-5285;
`log.agent_access`: ADR-4880; `log.agent_chain`: ADR-5003;
`run.relay`: ADR-4674; `DEVICE_WORK`: ADR-1316)."""


def authorize(github: GitHub) -> Callable[[int], None]:
    def decide(count: int) -> None:
        if count == 1:
            github.decide("authorize", login="octo-user")

    return decide


def form(github: GitHub) -> dict[str, list[str]]:
    (first,) = [r for r in github.double.journal.records() if r["path"] == "/login/device/code"]
    return parse_qs(first["body"])


def test_the_oauth_app_is_preferred_and_asks_for_repo_and_workflow(store_dsn: str, github: GitHub) -> None:
    async def check(env: Env, request_id: str) -> None:
        last = env.hub.bodies(request_id)[-1]
        identity_id = last.pop("identity_id")
        assert last == {"step": "done", "login": "octo-user", "scopes": ["repo", "workflow"], "source": "device_flow"}
        assert isinstance(identity_id, str)  # the record the connection filled (KOR-47)
        assert form(github) == {"client_id": [OAUTH_ID], "scope": [OAUTH_SCOPES]}
        async with cache.opened(env.context, ALICE, "github") as body:
            assert body["token"].startswith("gho_")
            assert body["scopes"] == ["repo", "workflow"]
        assert f"github_connect device_flow request_id={request_id} app=oauth_app\n" in env.log()

    connect(store_dsn, github, authorize(github), check, oauth=OAUTH_ID)


def test_the_github_app_is_used_when_asked_for(store_dsn: str, github: GitHub) -> None:
    async def check(env: Env, request_id: str) -> None:
        assert env.hub.bodies(request_id)[-1]["step"] == "done"
        assert form(github) == {"client_id": [CLIENT_ID]}
        async with cache.opened(env.context, ALICE, "github") as body:
            assert body["token"].startswith("ghu_")

    connect(store_dsn, github, authorize(github), check, oauth=OAUTH_ID, body={"app": "github_app"})


@pytest.mark.parametrize(
    ("body", "oauth", "client_id"),
    [
        ({"app": "oauth_app"}, None, CLIENT_ID),
        ({"app": "github_app"}, OAUTH_ID, None),
        ({}, None, None),
    ],
)
def test_a_flow_that_is_not_set_up_is_flow_unavailable(
    store_dsn: str, github: GitHub, body: dict[str, str], oauth: str | None, client_id: str | None
) -> None:
    async def check(env: Env, request_id: str) -> None:
        assert env.hub.bodies(request_id) == [{"step": "failed", "code": "flow_unavailable"}]
        assert github.paths() == []
        assert "github_connect client_id_missing app=" in env.log()

    connect(store_dsn, github, lambda _count: None, check, oauth=oauth, client_id=client_id, body=body)


@pytest.mark.parametrize("body", [{"app": "gitlab"}, {"app": "oauth_app", "token": "x-token"}, {"other": 1}])
def test_a_body_outside_the_contract_is_upstream_error(store_dsn: str, github: GitHub, body: dict[str, object]) -> None:
    async def check(env: Env, request_id: str) -> None:
        assert env.hub.bodies(request_id) == [{"step": "failed", "code": "upstream_error"}]
        assert github.paths() == []

    connect(store_dsn, github, lambda _count: None, check, oauth=OAUTH_ID, body=body)


@pytest.mark.parametrize(
    ("config", "found"),
    [
        (
            None,
            ANNOUNCED,
        ),
        (
            SimpleNamespace(github_oauth_client_id=None, github_client_id=None, operator_github_token_file=None),
            ANNOUNCED,
        ),
        (
            SimpleNamespace(github_oauth_client_id=OAUTH_ID, github_client_id=None, operator_github_token_file=None),
            (*ANNOUNCED, "github.device_flow", "github.oauth_app"),
        ),
        (
            SimpleNamespace(github_oauth_client_id=None, github_client_id=CLIENT_ID, operator_github_token_file="t"),
            (*ANNOUNCED, "github.device_flow", "github.operator"),
        ),
    ],
)
def test_the_live_channel_announces_the_github_ways(config: object, found: tuple[str, ...]) -> None:
    context = SimpleNamespace() if config is None else SimpleNamespace(config=config)
    assert features(context) == (*found, *CENTRAL_FEATURES)  # every runner of ADR-538 step P2 ends with them
