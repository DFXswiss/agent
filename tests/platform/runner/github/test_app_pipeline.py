"""U-RUN-github (ADR-681): a company account in the GitHub App form through the operation pipeline against the GitHub
double - the account check with the App's JWT, installation tokens per repository and operation, the commit GitHub
signs for the App (no author, committer or signature sent; the acting person as `Co-authored-by`), the push, the pull
request and the comment of the bot, the App as the default and as the preferred signer (FIX-03), a repository the App
is not installed on (held with the next step to install it), the workflow permission, and every refusal: a person's
record in the App form, another author, `signing:"none"`, another App behind the key, an unusable key.

The App's key pair is generated per test session (a test-only key, never a real one)."""

from __future__ import annotations

import asyncio
import contextlib
import copy
import io
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from agent_runner.credentials.cache import _store
from agent_runner.crypto.ids import uuid7
from agent_runner.github import a38, app, identity, ops, people, push, reach, rebase, revoke
from agent_runner.github.client import GitHubClient, GitHubError, GitHubSettings, RateGate
from agent_runner.operations.extensions import OperationFailed, PrecheckResult
from agent_runner.orgs.db import session
from agent_runner.orgs.keys import store_scope_key

from ..credentials.identity_kit import ORG_A, IdentityHub, choose, deliver, identity_body, operation_of
from ..credentials.kit import ALICE, WALL, ck, make_record, ms
from ..operations.kit import TASK, WG
from .conftest import OTHER_TOKEN, PUBLIC, REPO, GitHub
from .run10_kit import R10, refused, rest_only, run10, world

KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
PEM = KEY.private_bytes(
    serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
).decode()
PUBLIC_PEM = (
    KEY.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode()
)
APP_ID = 77
CLIENT = "Iv23.octo"
SLUG = "octo-agent"
BOT = f"{SLUG}[bot]"
BOT_ID = 4242
BOT_EMAIL = f"{BOT_ID}+{BOT}@users.noreply.github.com"
HIDDEN = "octo-org/hidden"
COMMIT = {"repo": REPO, "branch": "work", "message": "Change."}
PERSON = "Co-authored-by: octo-user <101+octo-user@users.noreply.github.com>\n"
INSTALL = {"action": "install_app", "owner": "octo-org", "url": f"{PUBLIC}/apps/{SLUG}/installations/new"}
LABEL = "PRIVATE" + " KEY"
BROKEN_KEY = f"-----BEGIN {LABEL}-----\n" + "A" * 64 + f"\n-----END {LABEL}-----\n"
"""Fits the App form's pattern, but is no RSA key (built, so no key block stands in the source)."""


def app_world(permissions: dict[str, str] | None = None) -> dict[str, Any]:
    """The RUN-10 world with the App `octo-agent` (77) of `octo-org`, installed for `hello` and `second` (41), not for
    `hidden`; `permissions` adds installation permissions."""
    data = copy.deepcopy(world())
    spec = {"id": APP_ID, "slug": SLUG, "client_id": CLIENT, "owner": "octo-org", "bot_id": BOT_ID}
    data["apps"] = [{**spec, "public_key": PUBLIC_PEM}]
    installation: dict[str, Any] = {
        "id": 41,
        "account": "octo-org",
        "app_id": APP_ID,
        "repositories": [REPO, "octo-org/second"],
    }
    if permissions:
        installation["permissions"] = permissions
    data["installations"].append(installation)
    return data


def app_body(**fields: Any) -> dict[str, Any]:
    """A company record's body in the App form (`contracts/credentials/github.json#/$defs/app_form`)."""
    spec = {"app_id": APP_ID, "client_id": CLIENT, "slug": SLUG, "private_key": PEM, "installations": []}
    return {
        "source": "app",
        "login": BOT,
        "user_id": BOT_ID,
        "scopes": [],
        "created_at": ms(WALL),
        "app": {**spec, **fields},
    }


class Kit:
    def __init__(self, r: R10) -> None:
        self.r = r
        self.env = r.ok.env
        self.hub = IdentityHub(self.env.hub).install()
        self.keyed = False

    async def company(self, **fields: Any) -> str:
        """A company record of the task's organization in the App form (its `cred` key stored once)."""
        if not self.keyed:
            async with session(self.env.pool) as conn:
                await store_scope_key(conn, self.env.sync.storage_key, ("cred", ORG_A, 1), ck(ORG_A, 1), source="wrap")
            self.keyed = True
        return self.hub.add(app_body(**fields), owner=ORG_A, kind="org")

    async def started(self) -> str:
        sid = await self.r.session()
        await deliver(self.env.pool, ALICE, 1, task_id=TASK, session_id=sid)
        return sid

    async def checkout(self, sid: str) -> None:
        op = await self.r.run(sid, "github.checkout", {"repo": REPO})
        assert op.state == "succeeded", op.answer

    def change(self, sid: str, path: str = "README.md") -> None:
        target = self.r.guest.work(sid) / "repos" / "octo-org" / "hello" / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(f"changed {uuid7()}\n")


def made_commit(github: GitHub, sha: str) -> Any:
    found: Any = github.double.world.repo("octo-org", "hello")
    return found.objects.commit(sha)


def verification(github: GitHub, sha: str) -> tuple[bool, str]:
    repo = github.double.world.repo("octo-org", "hello")
    assert repo is not None
    found = repo.verification(sha)
    return found.verified, found.reason


def minted(github: GitHub) -> list[Any]:
    """The bodies of the App's access-token requests, in order."""
    return [r["body"] for r in github.double.journal.records() if r["path"] == "/app/installations/41/access_tokens"]


def test_the_app_commits_signed_by_github_pushes_opens_the_pull_request_and_comments(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    github = start_github(world=app_world())

    async def body(r: R10) -> None:
        kit = Kit(r)
        company = await kit.company()
        sid = await kit.started()
        await kit.checkout(sid)
        kit.change(sid)
        op = await r.run(sid, "github.commit", {**COMMIT, "github_identity": company})
        assert op.state == "succeeded", op.answer
        assert op.result is not None
        assert op.checked is not None
        sha = op.result["commit_sha"]
        made = made_commit(github, sha)
        assert (made.author.name, made.author.email) == (BOT, BOT_EMAIL)
        assert (made.committer.name, made.committer.email) == (BOT, BOT_EMAIL)
        assert made.message == "Change.\n\n" + PERSON  # the acting person, of her own primary identity
        assert made.signature is None  # no own signature: GitHub signs
        assert verification(github, sha) == (True, "valid")
        attribution = op.checked["data"]["commit"]
        assert (attribution["signing"], attribution["signer"]["github_identity"]) == ("github", company)
        assert PEM not in str(op.checked)
        registration = r.ok.hub.requests[-1]
        assert (registration["github_identity"], registration["triggered_by"]) == (company, ALICE)
        push_params = {"repo": REPO, "branch": "work", "commit_sha": sha, "github_identity": company}
        pushed = await r.run(sid, "github.push", push_params)
        assert pushed.state == "succeeded", pushed.answer
        assert pushed.result is not None
        assert pushed.result["commits"] == [{"sha": sha, "verification": {"verified": True, "reason": "valid"}}]
        assert pushed.checked is not None
        assert "workflows" not in pushed.checked["data"]
        pull = {"repo": REPO, "head": "work", "base": "main", "title": "Change", "body": "Changes it."}
        opened = await r.run(sid, "github.create_pull_request", {**pull, "github_identity": company})
        assert opened.state == "succeeded", opened.answer
        assert opened.result is not None
        number = opened.result["number"]
        repo: Any = github.double.world.repo("octo-org", "hello")
        assert repo.pulls[number].user == BOT
        comment = {"repo": REPO, "number": number, "body": "Changes it.", "github_identity": company}
        commented = await r.run(sid, "github.comment", comment)
        assert commented.state == "succeeded", commented.answer

    run10(store_dsn, github, tmp_path, body)
    paths = github.paths()
    assert paths.count("GET /app") == 1  # the account check with the JWT, once per record version
    assert f"GET /repos/{REPO}/installation" in paths


def test_the_app_reads_lists_its_repositories_and_is_listed_as_signing(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    github = start_github(world=app_world())

    async def body(r: R10) -> None:
        kit = Kit(r)
        company = await kit.company()
        sid = await kit.started()
        read = await r.run(sid, "github.get_pull_request", {"repo": REPO, "number": 1, "github_identity": company})
        assert read.state == "succeeded", read.answer
        listed = await r.run(sid, "github.list_repositories", {"github_identity": company})
        assert listed.state == "succeeded", listed.answer
        assert listed.result is not None
        assert [(item["repo"], item["allowed"]) for item in listed.result["repositories"]] == [
            (REPO, True),
            ("octo-org/second", False),
        ]
        named = await r.run(sid, "github.list_identities", {})
        assert named.result is not None
        [entry] = [item for item in named.result["identities"] if item["id"] == company]
        assert (entry["login"], entry["signing"], entry["owner_kind"]) == (BOT, True, "org")

    run10(store_dsn, github, tmp_path, body)
    assert "GET /installation/repositories" in github.paths()
    bodies = minted(github)
    assert {"repositories": ["hello"], "permissions": dict(app.PULLS)} in bodies  # a read of a pull request
    assert {"permissions": dict(app.META)} in bodies  # the list of repositories: metadata alone, no repository


def test_a_repository_the_app_is_not_installed_on_waits_for_its_installation(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    github = start_github(world=app_world())

    async def body(r: R10) -> None:
        kit = Kit(r)
        company = await kit.company()
        sid = await kit.started()
        op = await r.run(sid, "github.get_pull_request", {"repo": HIDDEN, "number": 1, "github_identity": company})
        assert (op.state, op.held_reason, op.held_next) == ("received", "github_access", INSTALL), op

    run10(store_dsn, github, tmp_path, body, allowed=(REPO, HIDDEN))


LISTED = [{"id": 41, "account": "octo-org"}]
"""The record names the installation of `octo-org`, as a company record does: no lookup on the good path."""


@pytest.mark.parametrize("installations", [LISTED, []], ids=["the record names it", "looked up"])
def test_a_renamed_repository_is_refused_at_once_and_reached_under_its_new_name(
    store_dsn: str, start_github: Any, tmp_path: Path, installations: list[dict[str, Any]]
) -> None:
    """GitHub mints no token for a former name and redirects it: never an App that is not installed, never held, for
    the general pre-check (`precheck.repo_access`) and the one of a checkout (`access.client`) alike."""
    github = start_github(world=app_world())
    new = "octo-org/hello-new"
    hello: Any = github.double.world.repo("octo-org", "hello")
    github.double.world.rename(hello, "hello-new")

    async def body(r: R10) -> None:
        kit = Kit(r)
        company = await kit.company(installations=installations)
        sid = await kit.started()
        read = {"number": 1, "github_identity": company}
        for op_type, params in (
            ("github.get_pull_request", {"repo": REPO, **read}),
            ("github.checkout", {"repo": REPO, "github_identity": company}),
        ):
            op = await r.run(sid, op_type, params)
            assert refused(op) == "repo_not_accessible"
            assert op.held_reason is None
            assert op.answer is not None
            assert op.answer["error"]["message"] == reach.RENAMED.format(repo=REPO)
        found = await r.run(sid, "github.get_pull_request", {"repo": new, **read})
        assert found.state == "succeeded", found.answer

    run10(store_dsn, github, tmp_path, body, allowed=(REPO, new))


def test_a_failed_read_of_the_installation_waits_and_never_asks_for_an_installation(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    """GitHub refuses the token and then does not answer where the App is installed: the operation is held as GitHub
    that did not answer, without the step to install the App."""
    github = start_github(world=app_world())
    lookup = "GET /repos/{owner}/{repo}/installation"
    github.faults({"route": lookup, "kind": "error", "status": 502, "times": 10})

    async def body(r: R10) -> None:
        kit = Kit(r)
        company = await kit.company(installations=LISTED)
        sid = await kit.started()
        op = await r.run(sid, "github.get_pull_request", {"repo": HIDDEN, "number": 1, "github_identity": company})
        assert (op.state, op.held_reason, op.held_next) == ("received", "github_unavailable", None), op

    run10(store_dsn, github, tmp_path, body, allowed=(REPO, HIDDEN))


def test_a_repository_outside_the_installation_the_record_names_waits_for_its_installation(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    github = start_github(world=app_world())

    async def body(r: R10) -> None:
        kit = Kit(r)
        company = await kit.company(installations=LISTED)
        sid = await kit.started()
        op = await r.run(sid, "github.get_pull_request", {"repo": HIDDEN, "number": 1, "github_identity": company})
        assert (op.state, op.held_reason, op.held_next) == ("received", "github_access", INSTALL), op

    run10(store_dsn, github, tmp_path, body, allowed=(REPO, HIDDEN))
    assert f"GET /repos/{HIDDEN}/installation" in github.paths()  # GitHub itself said so


def test_the_app_as_default_and_as_the_preferred_signer(store_dsn: str, start_github: Any, tmp_path: Path) -> None:
    """ADR-681 sections 3 and 4: a person without a signing key and without a default gets the App enabled for the
    workgroup, whose installation may write the repository (FIX-03); the workgroup's default acts without a choice; an
    App not installed on a repository never writes it."""
    github = start_github(world=app_world())

    async def body(r: R10) -> None:
        kit = Kit(r)
        company = await kit.company()
        sid = await kit.started()
        await kit.checkout(sid)
        await choose(kit.env.pool, enabled=[(company, WG)], session_id=sid, task_id=TASK)
        kit.change(sid)
        preferred = await r.run(sid, "github.commit", COMMIT)
        assert preferred.state == "succeeded", preferred.answer
        assert preferred.checked is not None
        assert preferred.checked["data"]["github_identity"] == company  # the person's record holds no key
        defaults = [("wg", WG, company)]
        await choose(kit.env.pool, enabled=[(company, WG)], defaults=defaults, session_id=sid, task_id=TASK)
        kit.change(sid)
        defaulted = await r.run(sid, "github.commit", COMMIT)
        assert defaulted.state == "succeeded", defaulted.answer
        assert defaulted.checked is not None
        assert defaulted.checked["data"]["github_identity"] == company
        book = await identity.loaded(kit.env.context)
        operation = operation_of(ALICE, "github.commit")
        local = SimpleNamespace(org_id=ORG_A, wg_id=WG, id=sid, task_id=TASK)
        keyed = await identity.keyed(kit.env.context, operation, local, book)
        [item] = [found for found in keyed if found.found.id == company]
        assert (item.login, item.account) == (BOT, BOT_ID)
        assert await identity.may_write(kit.env.context, operation, item, REPO)
        assert not await identity.may_write(kit.env.context, operation, item, HIDDEN)

    run10(store_dsn, github, tmp_path, body, keyed=False)


def test_a_commit_of_the_app_with_another_author_or_unsigned_is_refused(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    github = start_github(world=app_world())

    async def body(r: R10) -> None:
        kit = Kit(r)
        company = await kit.company()
        operator = identity_body(login="other-user", user_id=102, token=OTHER_TOKEN, source="operator")
        other = kit.hub.add(operator, owner=ORG_A, kind="org")  # another company record that acts (ADR-681 §7)
        sid = await kit.started()
        await kit.checkout(sid)
        kit.change(sid)
        unsigned = await r.run(sid, "github.commit", {**COMMIT, "github_identity": company, "signing": "none"})
        assert refused(unsigned) == "identity_forbidden"
        foreign = await r.run(sid, "github.commit", {**COMMIT, "github_identity": company, "author": other})
        assert refused(foreign) == "identity_forbidden"

    run10(store_dsn, github, tmp_path, body)


WIDENED = {"repositories": ["hello"], "permissions": {**app.BRANCH, "workflows": "write"}}


def widened_mints(github: GitHub) -> list[Any]:
    """The App's access-token requests that ask for `workflows: write`."""
    return [item for item in minted(github) if (item or {}).get("permissions", {}).get("workflows") == "write"]


def test_a_commit_of_a_workflow_change_asks_for_the_workflow_permission(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    """GitHub refuses `POST /git/trees` with an entry below `.github/workflows/` to an App token without `workflows:
    write`, so the commit of a workflow change asks for it (the pre-check marks it, the executor widens its token), and
    so does the push that moves the branch to it (ADR-681)."""
    github = start_github(world=app_world({"workflows": "write"}))

    async def body(r: R10) -> None:
        kit = Kit(r)
        company = await kit.company()
        sid = await kit.started()
        await kit.checkout(sid)
        kit.change(sid, ".github/workflows/ci.yml")
        op = await r.run(sid, "github.commit", {**COMMIT, "github_identity": company, "paths": [".github"]})
        assert op.state == "succeeded", op.answer
        assert op.result is not None
        assert op.checked is not None
        assert op.checked["data"]["workflows"] is True
        assert widened_mints(github) == [WIDENED]  # the commit's token
        sha = op.result["commit_sha"]
        push_params = {"repo": REPO, "branch": "work", "commit_sha": sha, "github_identity": company}
        pushed = await r.run(sid, "github.push", push_params)
        assert pushed.state == "succeeded", pushed.answer
        assert pushed.checked is not None
        assert pushed.checked["data"]["workflows"] is True

    run10(store_dsn, github, tmp_path, body)


def test_a_commit_without_a_workflow_change_asks_for_no_workflows(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    """A commit whose tree entries stay outside `.github/workflows/` asks for no `workflows`, also when the
    installation grants it."""
    github = start_github(world=app_world({"workflows": "write"}))

    async def body(r: R10) -> None:
        kit = Kit(r)
        company = await kit.company()
        sid = await kit.started()
        await kit.checkout(sid)
        kit.change(sid, ".github/ci.yml")  # next to the workflows, not below them
        op = await r.run(sid, "github.commit", {**COMMIT, "github_identity": company})
        assert op.state == "succeeded", op.answer
        assert op.checked is not None
        assert "workflows" not in op.checked["data"]

    run10(store_dsn, github, tmp_path, body)
    assert minted(github)
    assert widened_mints(github) == []


def test_a_workflow_commit_the_installation_lacks_workflows_for_names_the_permission(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    """The installation does not grant `workflows`: the token is minted without it and GitHub refuses the tree with
    `403 Resource not accessible by integration`; the commit ends `upstream_error` naming `workflows: write`, never as
    an App that is not installed."""
    github = start_github(world=app_world())

    async def body(r: R10) -> None:
        kit = Kit(r)
        company = await kit.company()
        sid = await kit.started()
        await kit.checkout(sid)
        kit.change(sid, ".github/workflows/ci.yml")
        op = await r.run(sid, "github.commit", {**COMMIT, "github_identity": company})
        assert (op.state, op.error_code) == ("failed", "upstream_error"), op.answer
        assert op.answer is not None
        message = op.answer["error"]["message"]
        named = {"slug": SLUG, "owner": "octo-org", "repo": REPO, "lacking": "workflows: write"}
        assert message == reach.PERMISSION_LACKING.format(**named)
        assert "not installed" not in message

    run10(store_dsn, github, tmp_path, body)
    assert widened_mints(github) == []  # the installation lacks it: the token was minted without
    assert f"POST /repos/{REPO}/git/trees" in github.paths()


def test_a_persons_record_in_the_app_form_never_opens(store_dsn: str, start_github: Any, tmp_path: Path) -> None:
    github = start_github(world=app_world())

    async def body(r: R10) -> None:
        kit = Kit(r)
        own = kit.hub.add(app_body(), owner=ALICE, kind="user")
        sid = await kit.started()
        op = await r.run(sid, "github.get_issue", {"repo": REPO, "number": 1, "github_identity": own})
        assert (op.state, op.held_reason) == ("received", "github_connection"), op
        # her primary record in the App form does not open either
        async with session(kit.env.pool) as conn:
            await _store(conn, ALICE, "github", 2, make_record(app_body(), owner=ALICE, author="alice", version=2))
        assert await identity.primary(kit.env.context, operation_of(ALICE, "github.get_issue")) is None

    run10(store_dsn, github, tmp_path, body)


def test_another_app_behind_the_key_and_an_unusable_key_are_refused(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    github = start_github(world=app_world())

    async def body(r: R10) -> None:
        kit = Kit(r)
        other = await kit.company(app_id=78)  # the key and client ID of App 77
        broken = await kit.company(private_key=BROKEN_KEY)
        sid = await kit.started()
        named = await r.run(sid, "github.get_issue", {"repo": REPO, "number": 1, "github_identity": other})
        assert refused(named) == "identity_unavailable"
        assert named.answer is not None
        assert named.answer["error"]["message"] == identity.OTHER_APP
        unusable = await r.run(sid, "github.get_issue", {"repo": REPO, "number": 1, "github_identity": broken})
        assert (unusable.state, unusable.held_reason) == ("received", "github_connection"), unusable

    run10(store_dsn, github, tmp_path, body)


def test_the_pipeline_ends_an_executor_whose_app_is_not_installed(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    github = start_github(world=app_world())

    async def missing(_ctx: Any) -> dict[str, Any]:
        raise app.NotInstalled(HIDDEN, SLUG)

    async def passing(_request: Any) -> PrecheckResult:
        return PrecheckResult()

    async def body(r: R10) -> None:
        r.ok.pipeline.executors["github.get_issue"] = missing
        r.ok.pipeline.prechecks["github.get_issue"] = passing
        sid = await Kit(r).started()
        op = await r.run(sid, "github.get_issue", {"repo": HIDDEN, "number": 1})
        assert (op.state, op.error_code) == ("failed", "repo_not_accessible")
        assert op.answer is not None
        assert INSTALL["url"] in op.answer["error"]["message"]

    run10(store_dsn, github, tmp_path, body, allowed=(REPO, HIDDEN))


# --- units of the App parts of the runner -----------------------------------------------------------------


def settings_of(github: GitHub) -> SimpleNamespace:
    """A daemon context with the GitHub settings of the double (`client.settings_for` takes them as they are)."""
    settings = GitHubSettings(
        api_url=github.url, web_url=PUBLIC, client_id=None, wall=github.clock, sleep=asyncio.sleep
    )
    return SimpleNamespace(github_settings=settings)


def mock_client(answer: Callable[[httpx.Request], httpx.Response]) -> GitHubClient:
    return GitHubClient(
        api_url="https://api.mock",
        web_url=PUBLIC,
        token="ghs_x",
        wall=lambda: 0.0,
        sleep=asyncio.sleep,
        gate=RateGate(),
        transport=rest_only(answer),
    )


def test_an_app_client_drops_a_refused_token_and_passes_other_failures(start_github: Any) -> None:
    github = start_github(world=app_world())
    context = settings_of(github)
    found = app.app_of(app_body())
    assert found is not None
    scope = app.Scope("github.get_issue", REPO)
    operation = SimpleNamespace(type="github.get_issue", params={"repo": REPO})

    async def main() -> None:
        async with ops.app_client(context, found, scope) as client:
            assert (client.source, client.company_app, client.bot_id) == ("app", SLUG, BOT_ID)
            first = client.cache_key
        with pytest.raises(GitHubError):
            async with ops.app_client(context, found, scope):
                raise GitHubError("server_error")
        async with ops.app_client(context, found, scope) as client:
            assert client.cache_key == first  # kept
        with pytest.raises(GitHubError):
            async with ops.app_client(context, found, scope):
                raise GitHubError("unauthorized")
        async with ops.app_client(context, found, scope) as client:
            # dropped and minted again; the new token keeps the answers of the one before (ADR-809 section 1)
            assert client.cache_key == first
        # the operation's token and the repository's read token (`app.AppTokens.reader`), each minted again once
        assert [item["permissions"] for item in minted(github)] == [
            {"issues": "read", "metadata": "read", "pull_requests": "read"},
            {"contents": "read", "issues": "read", "metadata": "read", "pull_requests": "read"},
        ] * 2
        broken = app.App(APP_ID, SLUG, BROKEN_KEY, (), BOT, BOT_ID)
        with pytest.raises(ops.NotConnected):
            async with ops.jwt_client(context, broken):
                pass
        async with ops.client_of(context, app_body(), "label", operation) as client:
            assert client.company_app == SLUG
        with pytest.raises(ops.NotConnected):  # an App form that does not fit is no token either
            async with ops.client_of(context, {**app_body(), "user_id": 0}, "label"):
                pass

    asyncio.run(main())
    step = ops.not_installed(context, app.NotInstalled(HIDDEN, SLUG))
    assert (step.code, step.next_step) == ("repo_not_accessible", INSTALL)
    assert step.message == reach.message(INSTALL, HIDDEN)


def test_an_executor_ends_repo_not_accessible_when_the_app_is_not_installed(
    start_github: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    github = start_github(world=app_world())

    class NotInstalledClient:
        """`ops.data_client` of an App that is not installed on the repository: opening it fails."""

        async def __aenter__(self) -> Any:
            raise app.NotInstalled(HIDDEN, SLUG)

        async def __aexit__(self, *_exc: object) -> None:  # never entered
            return None

    async def unused(_ctx: Any, _client: Any) -> dict[str, Any]:  # never called
        return {}

    monkeypatch.setattr(ops, "data_client", lambda *_args: NotInstalledClient())
    ctx = SimpleNamespace(context=settings_of(github), operation=None, data={}, params={"repo": HIDDEN})
    with pytest.raises(OperationFailed) as failed:
        asyncio.run(ops.executor(unused)(ctx))  # type: ignore[arg-type]
    assert (failed.value.code, failed.value.message) == ("repo_not_accessible", reach.message(INSTALL, HIDDEN))


@pytest.mark.parametrize(
    ("path", "code"),
    [("/issues", "repo_not_accessible"), ("/issues/1/comments", "upstream_error")],
    ids=["renamed repository", "transferred issue"],
)
def test_an_executor_names_a_repository_renamed_after_its_pre_check(
    start_github: Any, monkeypatch: pytest.MonkeyPatch, path: str, code: str
) -> None:
    """The executor's own request is redirected (renamed between the pre-check and the execution); the redirect of a
    single issue GitHub transferred is no renamed repository."""
    github = start_github(world=app_world())

    async def redirected(_ctx: Any, _client: Any) -> dict[str, Any]:
        async with mock_client(lambda _request: httpx.Response(307, json={})) as client:
            await client.request("POST", f"/repos/{REPO}{path}", body={"title": "x"})
        raise AssertionError  # never reached: the request is refused

    @contextlib.asynccontextmanager
    async def opened(*_args: Any) -> AsyncIterator[None]:
        yield None

    lines: list[str] = []
    context = settings_of(github)
    context.log = SimpleNamespace(write=lines.append)
    operation = SimpleNamespace(id="op-1", type="github.comment")
    ctx = SimpleNamespace(context=context, operation=operation, data={}, params={"repo": REPO})
    monkeypatch.setattr(ops, "data_client", opened)
    with pytest.raises(OperationFailed) as failed:
        asyncio.run(ops.executor(redirected)(ctx))  # type: ignore[arg-type]
    assert failed.value.code == code
    renamed = code == "repo_not_accessible"
    assert (failed.value.message == reach.RENAMED.format(repo=REPO)) is renamed
    assert any("status=307" in line for line in lines) is not renamed  # an ordinary refusal is logged with its status


INSTALLED: tuple[int, dict[str, Any]] = (200, {"id": 41, "permissions": dict(app.READ)})


def unseen_repository(located: tuple[int, dict[str, Any]], minted_tokens: list[str]) -> httpx.MockTransport:
    """GitHub that names installation 41 and mints a token for the repository, then answers every read of the
    repository `404`; `located` is its answer to the lookup of the installation after that read."""
    asked = {"lookups": 0}

    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path == f"/repos/{REPO}/installation":
            asked["lookups"] += 1
            status, data = INSTALLED if asked["lookups"] == 1 else located
            return httpx.Response(status, json=data)
        if request.method == "POST":
            minted_tokens.append(f"ghs_{len(minted_tokens)}")
            return httpx.Response(201, json={"token": minted_tokens[-1], "expires_at": "2099-01-01T00:00:00Z"})
        return httpx.Response(404, json={"message": "Not Found"})

    return rest_only(answer)


@pytest.mark.parametrize("path", ["", "/pulls"], ids=["the repository", "its pull requests"])
@pytest.mark.parametrize(
    ("located", "outcome"),
    [
        (INSTALLED, ("invalid_response", True, None)),
        ((404, {"message": "Not Found"}), "not_installed"),
        ((502, {}), ("server_error", True, None)),
        ((301, {}), ("invalid_response", False, REPO)),
    ],
    ids=["GitHub names the installation", "GitHub names none", "the lookup fails", "renamed"],
)
def test_a_repository_hidden_from_a_minted_token_is_not_installed_only_when_github_names_no_installation(
    path: str, located: tuple[int, dict[str, Any]], outcome: Any
) -> None:
    """`GET /repos/{r}` is `404` although GitHub minted the token for it: GitHub is asked for the installation, and both
    tokens are dropped."""
    found = app.app_of(app_body())
    assert found is not None
    made: list[str] = []
    settings = GitHubSettings(
        api_url="https://api.mock",
        web_url=PUBLIC,
        client_id=None,
        wall=lambda: 1_800_000_000.0,
        sleep=asyncio.sleep,
        transport=unseen_repository(located, made),
    )
    context = SimpleNamespace(github_settings=settings)

    async def main() -> Any:
        try:
            async with ops.app_client(context, found, app.Scope("github.get_pull_request", REPO)) as client:
                await client.request("GET", f"/repos/{REPO}{path}")
        except app.NotInstalled as missing:
            assert (missing.repo, missing.slug) == (REPO, SLUG)
            return "not_installed"
        except GitHubError as error:
            return error.kind, error.retryable, error.moved
        raise AssertionError  # never reached: the read is refused

    assert asyncio.run(main()) == outcome
    assert len(made) == 2  # the operation's token and the read token
    assert app.tokens_for(settings).tokens == {}


def test_a_missing_part_or_another_repository_asks_for_no_installation() -> None:
    """A `404` of a pull request, or of another repository than the client's, says nothing about the App's reach: it is
    passed on and the tokens stay."""
    found = app.app_of(app_body())
    assert found is not None
    settings = GitHubSettings(
        api_url="https://api.mock",
        web_url=PUBLIC,
        client_id=None,
        wall=lambda: 1_800_000_000.0,
        sleep=asyncio.sleep,
        transport=unseen_repository((500, {}), []),
    )
    context = SimpleNamespace(github_settings=settings)

    async def read(path: str) -> None:
        async with ops.app_client(context, found, app.Scope("github.get_pull_request", REPO)) as client:
            await client.request("GET", path)

    for path in (f"/repos/{REPO}/pulls/1", f"/repos/{HIDDEN}"):
        with pytest.raises(GitHubError) as failed:
            asyncio.run(read(path))
        assert failed.value.kind == "not_found"
        assert len(app.tokens_for(settings).tokens) == 2


@pytest.mark.parametrize("op_type", ["github.get_pull_request", "github.checkout", "github.merge_base"])
def test_a_repository_github_hides_from_its_installed_app_waits_without_the_step_to_install(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, op_type: str
) -> None:
    """Through the pipeline, for the general pre-check and those of a checkout and a merge of the base: held as GitHub that did not answer,
    never with the step to install the App."""
    github = start_github(world=app_world())
    asked = GitHubClient.request

    async def request(client: GitHubClient, method: str, path: str, **fields: Any) -> Any:
        if (method, path) == ("GET", f"/repos/{REPO}") and client.company_app is not None:
            error = GitHubError("not_found", status=404)
            error.missing = REPO
            raise error
        return await asked(client, method, path, **fields)

    monkeypatch.setattr(GitHubClient, "request", request)

    async def body(r: R10) -> None:
        kit = Kit(r)
        company = await kit.company()
        sid = await kit.started()
        params = {"repo": REPO, "github_identity": company}
        op = await r.run(sid, op_type, params if op_type == "github.checkout" else {**params, "number": 1})
        assert (op.state, op.held_reason, op.held_next) == ("received", "github_unavailable", None), op

    run10(store_dsn, github, tmp_path, body)


def test_a_missing_installation_and_a_missing_permission_of_an_app_token_have_their_own_sentences() -> None:
    """A `404` of a company account's App token alone is no missing installation (`ops.app_client` asks GitHub); its
    `403 Resource not accessible by integration` is a missing permission, with its own sentence: what the token lacks
    when the installation does not grant it, else that the platform asked too few - never the step to install the
    App."""

    async def main() -> None:
        async with mock_client(lambda _request: httpx.Response(500)) as client:
            client.company_app = SLUG
            assert reach.refusal(client, HIDDEN, GitHubError("not_found")) is None
            refusal = GitHubError("forbidden", message="Resource not accessible by integration")
            assert reach.next_step(client, HIDDEN, refusal) is None
            unasked = reach.refusal(client, HIDDEN, refusal)
            assert unasked is not None
            assert (unasked.code, unasked.next_step) == ("upstream_error", None)
            assert unasked.message == reach.PERMISSION_UNASKED.format(slug=SLUG, owner="octo-org", repo=HIDDEN)
            client.app_lacking = ("actions: write", "workflows: write")
            lacking = reach.refusal(client, HIDDEN, refusal)
            assert lacking is not None
            assert lacking.message is not None
            assert "grant the app actions: write, workflows: write" in lacking.message
            assert "install the app" not in lacking.message.lower()
            assert "installations/new" not in lacking.message
            ctx: Any = SimpleNamespace(params={"repo": HIDDEN})
            failed = ops._refused(client, ctx, refusal)
            assert failed is not None
            assert (failed.code, failed.message, failed.retryable) == ("upstream_error", lacking.message, False)
            # another 403 of the App's token is no permission refusal; neither is this 403 of another token
            assert reach.permission_refusal(client, HIDDEN, GitHubError("forbidden", message="Forbidden")) is None
            assert reach.permission_refusal(client, HIDDEN, GitHubError("not_found")) is None
            client.company_app = None
            assert reach.permission_refusal(client, HIDDEN, refusal) is None

    asyncio.run(main())


def test_a_grant_names_what_the_installation_lacks_of_the_scope(start_github: Any) -> None:
    """`app.lacking`: a permission the installation does not grant, or grants lower, is named `name: level`; a
    grant for a repository keeps it, one without a repository lacks nothing."""
    assert app.lacking({"contents": "write", "workflows": "write", "metadata": "read"}, {"contents": "read"}) == (
        "contents: write",
        "metadata: read",
        "workflows: write",
    )
    assert app.lacking({"contents": "read"}, {"contents": "write"}) == ()
    assert app.touches_workflows(["README.md", ".github/workflows/ci.yml"])
    assert not app.touches_workflows([".github/ci.yml", "docs/.github/workflows/ci.yml", ".github/workflows"])
    github = start_github(world=app_world())
    context = settings_of(github)
    found = app.app_of(app_body())
    assert found is not None
    with app.widened("workflows"):
        scope = app.scope_of(SimpleNamespace(type="github.commit", params={"repo": REPO}))

    async def main() -> None:
        async with ops.app_client(context, found, scope) as client:
            assert client.app_lacking == ("workflows: write",)  # the installation does not grant it
            assert "workflows" not in client.app_permissions
        async with ops.app_client(context, found, scope) as kept:  # the kept token names it as well
            assert kept.app_lacking == ("workflows: write",)
        async with ops.app_client(context, found, app.Scope(None, None)) as alone:
            assert alone.app_lacking == ()

    asyncio.run(main())


def test_the_poster_of_an_app_is_its_bot_without_asking_github() -> None:
    def answer(_request: httpx.Request) -> httpx.Response:  # never asked
        raise AssertionError("GET /user asked")

    async def main() -> int:
        async with mock_client(answer) as client:
            client.bot_id = BOT_ID
            return await a38.poster_id(client)

    assert asyncio.run(main()) == BOT_ID


def test_the_login_of_an_app_body_and_nothing_to_revoke() -> None:
    assert people.login_of(app_body()) == (BOT_ID, BOT)
    assert people.login_of({**app_body(), "login": "other[bot]"}) is None  # not its App's bot
    assert people.login_of({"login": "x[bot]", "user_id": 1}) is None
    assert people.login_of({"login": 5, "user_id": 1}) is None
    log = io.StringIO()
    assert asyncio.run(revoke.revoke(SimpleNamespace(log=log), ALICE, "github", app_body())) == "skipped"
    assert log.getvalue() == f"runner.github github_revoke outcome=skipped reason=app owner={ALICE}\n"


HEAD: tuple[int, dict[str, Any]] = (200, {"object": {"sha": "a" * 40}})
MISSING: tuple[int, dict[str, Any]] = (404, {})
MAIN = {"default_branch": "main"}
PLAIN: tuple[int, dict[str, Any]] = (200, {"files": [{"filename": "README.md"}]})


def workflow_files(**files: str) -> tuple[int, list[dict[str, str]]]:
    """GitHub's list of `.github/workflows`: the object ID of each file by its name (without `.yml`)."""
    return 200, [{"name": f"{name}.yml", "sha": sha} for name, sha in files.items()]


@pytest.mark.parametrize(
    ("answers", "info", "expected"),
    [
        # the branch exists: compared from its head
        ([HEAD, (200, {"files": [{"filename": ".github/workflows/ci.yml"}]})], {}, True),
        ([HEAD, PLAIN, MISSING], {}, False),
        ([HEAD, (200, {"files": [{"filename": "x", "previous_filename": ".github/workflows/a"}]})], {}, True),
        # a new branch: from the default branch, or counted as a change without one
        ([MISSING, (200, {"files": [5]}), MISSING], MAIN, False),
        ([MISSING], {"default_branch": ""}, True),
        # an answer GitHub cuts or cannot give
        ([MISSING, (200, {"files": [{"filename": "x"}] * push.MAX_COMPARE_FILES})], MAIN, True),
        ([MISSING, (200, {})], MAIN, True),
        ([MISSING, MISSING], MAIN, True),
        # no change in the push: the commit's workflow files against the default branch's
        ([HEAD, PLAIN, workflow_files(ci="1"), workflow_files(ci="1")], MAIN, False),
        ([HEAD, PLAIN, workflow_files(ci="1"), workflow_files(ci="2")], MAIN, True),  # changed there since
        ([HEAD, PLAIN, workflow_files(ci="1", old="1"), workflow_files(ci="1")], MAIN, True),  # removed there since
        ([HEAD, PLAIN, workflow_files(ci="1"), workflow_files(ci="1", new="1")], MAIN, False),  # added there since
        ([HEAD, PLAIN, workflow_files(ci="1"), MISSING], MAIN, True),  # the default branch has none
        # a list GitHub cannot give or cuts, or an unknown default branch
        ([HEAD, PLAIN, (403, {})], MAIN, True),
        ([HEAD, PLAIN, (200, {})], MAIN, True),
        ([HEAD, PLAIN, (200, [{"name": "x", "sha": "1"}] * push.MAX_DIRECTORY_FILES)], MAIN, True),
        ([HEAD, PLAIN, workflow_files(ci="1"), (403, {})], MAIN, True),
        ([HEAD, PLAIN, workflow_files(ci="1")], {}, True),
    ],
)
def test_the_workflow_decision_of_a_push(answers: list[tuple[int, Any]], info: Any, expected: bool) -> None:
    queue = list(answers)

    def answer(_request: httpx.Request) -> httpx.Response:
        status, data = queue.pop(0)
        return httpx.Response(status, json=data)

    async def main() -> bool:
        async with mock_client(answer) as client:
            return await push._workflows(client, REPO, {"branch": "work", "commit_sha": "b" * 40}, info)

    assert asyncio.run(main()) is expected
    assert queue == []


@pytest.mark.parametrize("before", [[MISSING], [HEAD, PLAIN], [HEAD, PLAIN, workflow_files(ci="1")]])
@pytest.mark.parametrize("status", [401, 502])
def test_a_workflow_read_that_fails_for_the_token_or_for_now_fails_the_check(
    status: int, before: list[tuple[int, Any]]
) -> None:
    """The compare, the commit's workflow files and the default branch's."""
    queue = [*before, (status, {})]

    def answer(_request: httpx.Request) -> httpx.Response:
        found_status, data = queue.pop(0)
        return httpx.Response(found_status, json=data)

    async def main() -> None:
        async with mock_client(answer) as client:
            await push._workflows(client, REPO, {"branch": "work", "commit_sha": "b" * 40}, MAIN)

    with pytest.raises(GitHubError):
        asyncio.run(main())


def test_a_rebased_commit_of_the_app_leaves_author_committer_and_signature_to_github(start_github: Any) -> None:
    github = start_github(world=app_world())
    context = settings_of(github)
    found = app.app_of(app_body())
    assert found is not None

    async def main() -> None:
        async with ops.app_client(context, found, app.Scope("github.rebase", REPO)) as client:
            head = (await client.request("GET", f"/repos/{REPO}/git/ref/heads/main")).data["object"]["sha"]
            tree = (await client.request("GET", f"/repos/{REPO}/git/commits/{head}")).data["tree"]["sha"]
            entries = [{"path": "new.txt", "mode": "100644", "type": "blob", "content": "x\n"}]
            made = await client.request("POST", f"/repos/{REPO}/git/trees", body={"base_tree": tree, "tree": entries})
            ctx: Any = SimpleNamespace(params={"repo": REPO}, data={"commit": {"signing": "github"}})
            item = {"commit": {"message": "Replayed.\n\n" + PERSON}}
            sha = await rebase._replay(ctx, client, item, parent=head, tree=made.data["sha"])
            assert verification(github, sha) == (True, "valid")
            assert made_commit(github, sha).author.name == BOT

    asyncio.run(main())
