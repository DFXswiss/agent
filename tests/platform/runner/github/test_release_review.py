"""U-RUN-github: `github.release_review` (05-runner.md section 11.1, ADR-1821 section 7) through the real request frame:
the central executor writes one approving review of exactly the released commit with the platform's GitHub App, and
nothing at all unless the person signed the request, every check of the text and the passkey signature holds, the App's
record opens and the hub lets it write. Beside the App's tokens the write is the only request to GitHub (`GitHub` fails
every other one); after an unclear answer it is repeated only when the hub, whose facts are newer than the write, asks
for it. A device no central certificate names refuses the request.

Red on the old state: the review went through the person's own GitHub account, so a person without one, or with the
operator's account on their record, could release nothing (`review_not_connected`)."""

from __future__ import annotations

import asyncio
import hashlib
import json
import struct
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from agent_hub.release import review
from agent_hub.release import text as hub_text
from agent_runner.credentials import acting
from agent_runner.crypto.deploysig import sshsig
from agent_runner.crypto.encoding import b64u_encode
from agent_runner.github import release_review, release_text
from agent_runner.github.client import GitHubClient, GitHubOptions
from agent_runner.model import gateways
from agent_runner.requests.service import service_for
from agent_runner.sync.http import HubTransportError

from ..central.kit import DEVICE, central, certificate
from ..credentials.identity_kit import ORG_A, IdentityHub, identity_body
from ..credentials.kit import ALICE, WALL, CredHub, Env, github_body, kit_env, make_record, ms, pid, seal_request
from ..reconcile.rig import HUB_URL
from ..requests.test_agents import agent_world
from ..settle import settle
from . import test_app
from .test_release_review_agent import body_of as agent_body_of

Json = dict[str, Any]
PULL, BASE, HEAD, TREE = 2274, "1" * 40, "2" * 40, "3" * 40
NOW = datetime.fromtimestamp(WALL, UTC).replace(microsecond=0)
RP, ORIGIN = "127.0.0.1", HUB_URL
KIND = "github.release_review"
INSTALLATION = "/app/installations/41"
WRITES = {"metadata": "read", "contents": "write", "pull_requests": "write"}


def release(**changes: Any) -> str:
    fields = {"pull": PULL, "base": BASE, "head": HEAD, "tree": TREE, "nonce": "0" * 32}
    times = {"issued": NOW - timedelta(minutes=5), "not_after": NOW + timedelta(hours=12)}
    return hub_text.render(**{**fields, **times, **changes})


class Passkey:
    """A software approval passkey: the armored SSHSIG of one assertion over a release text."""

    def __init__(self) -> None:
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.point = self.key.public_key().public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)

    def sign(self, text: str, *, rp: str = RP, origin: str = ORIGIN) -> str:
        message = text.encode("ascii")
        client_data = sshsig.client_data_prefix(sshsig.signed_data(message, sshsig.NS_PRD), origin)
        client_data += b',"crossOrigin":false}'
        auth_data = hashlib.sha256(rp.encode()).digest() + bytes([0x05]) + struct.pack(">I", 1)
        der = self.key.sign(auth_data + hashlib.sha256(client_data).digest(), ec.ECDSA(hashes.SHA256()))
        return sshsig.wrap_assertion(
            message=message,
            point=self.point,
            application=rp,
            origin=origin,
            authenticator_data=auth_data,
            client_data_json=client_data,
            der_signature=der,
        )


def app_body(slug: str = release_review.APP_SLUG, **fields: Any) -> Json:
    """The company record of the platform's App, installed on DFXswiss; its bot is account 101."""
    listed = [{"id": 41, "account": "DFXswiss"}]
    body = test_app.body(slug=slug, installations=listed)
    return {**body, "login": f"{slug}[bot]", "user_id": 101, **fields}


def body_of(text: str, passkey: Passkey | None = None, changes: Json | None = None) -> Json:
    passkey = passkey or Passkey()
    signed = {"text": text, "signature": passkey.sign(text), "key": b64u_encode(passkey.point)}
    return {**signed, **(changes or {})}


class GitHub:
    """api.github.com and the hub's database for one request. GitHub takes the one write and nothing else; `answers` are
    the hub's judgements in order (the last one stays), by default as the hub judges: write, then the kept approval."""

    def __init__(self, *answers: Json) -> None:
        self.calls: list[str] = []
        self.written: list[Json] = []
        self.asked = 0
        self.answers = list(answers) or [write(), judged("wait", "unconfirmed"), judged("wait", "unconfirmed", [101])]
        self.on_ask: Callable[[], None] = lambda: None
        self.on_post: Callable[[Json], httpx.Response] = self.store
        self.now = WALL  # the device's clock while the request runs
        self.mints: Callable[[], httpx.Response] | None = None
        self.minted: list[Json] = []

    def store(self, sent: Json) -> httpx.Response:
        return httpx.Response(200, json={"id": 7, "user": {"id": 101}, "state": "APPROVED", **sent})

    def judge(self) -> tuple[int, Json]:
        self.asked += 1
        self.on_ask()
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        return int(answer.get("status", 200)), answer.get("body", answer)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path == f"{INSTALLATION}/access_tokens":
            self.minted.append(json.loads(request.content))
            if self.mints is not None:
                return self.mints()
            return httpx.Response(201, json={"token": f"minted-{len(self.minted)}", "expires_at": ms(WALL + 3600)})
        self.calls.append(f"{request.method} {request.url.path}")
        assert self.calls[-1] == f"POST /repos/DFXswiss/agent/pulls/{PULL}/reviews", "the write is the only request"
        sent = json.loads(request.content)
        self.written.append(sent)
        return self.on_post(sent)


def judged(state: str, reason: str | None = None, approved: list[int] | None = None, **lists: Any) -> Json:
    """An answer of the hub for the release of `release()`, unless `release` names another one."""
    named = {"state": state, "reason": reason, "release": hub_text.request_id(release())}
    return {**named, "approved": approved or [], "no_access": [], **lists}


def write(**lists: Any) -> Json:
    return judged("write", **lists)


def refusal(status: int, code: str) -> Json:
    return {"status": status, "body": {"error": code}}


def named(env: Env) -> Json | None:
    """The desired state of the last reconcile: a valid central certificate names this device."""
    return central(env, DEVICE)


def run(
    dsn: str,
    github: GitHub,
    body: Json,
    *,
    record: Json | None = None,
    apps: tuple[Json, ...] | None = None,
    desired: Callable[[Env], Json | None] = named,
    world: Any = None,
    closes: list[str] | None = None,
    **request: Any,
) -> tuple[Json, str | None]:
    """Process one request on a central executor (`desired`); its answer and the plain outcome it posted beside it.
    `record` is what the person connected themselves (default: nothing), `apps` the company records of the
    organization (default: the App's), `world` the logs the device verified (default: alice with her agent `bot`,
    whose certificate names no kind of access). With `closes` the request ends without an answer and without an
    outcome (`process`), and the device's log is appended to it."""
    found: list[tuple[Json, str | None]] = []

    async def main() -> None:
        async with kit_env(dsn, world or agent_world(), github_url="https://github.mock") as env:
            sessions = SimpleNamespace(env=SimpleNamespace(desired=desired(env)))
            patched.setattr(gateways, "running_service", lambda _context: sessions)
            env.context.config.hub_url = HUB_URL
            env.context.github_options = GitHubOptions(wall=lambda: WALL, transport=httpx.MockTransport(github))
            await env.add_ck()
            await env.add_ck(owner=ORG_A)
            company = IdentityHub(env.hub).install()
            for held in (app_body(),) if apps is None else apps:
                company.add(held, owner=ORG_A, kind="org")
            if record is not None:
                env.hub.records[(ALICE, "github")] = make_record(record)
            service = service_for(env.context)
            assert service is not None
            service.sync.wall = lambda: github.now
            env.hub.judge = github.judge
            found.append(await process(env, body, closes=closes, **request))

    with pytest.MonkeyPatch.context() as patched:
        asyncio.run(main())
    return found[0]


async def process(env: Env, body: Json, *, closes: list[str] | None = None, **request: Any) -> tuple[Json, str | None]:
    """The one answer of the request and the outcome posted beside it. With `closes` the request must end without
    either: the hub serves it no more and takes no answer, and the device's log goes into `closes`."""
    posted: list[str | None] = []
    inner = env.hub.response

    def response(request_id: str, sent: Any) -> Any:
        posted.append(sent.get("outcome"))
        return inner(request_id, sent)

    env.hub.response = response  # type: ignore[method-assign, assignment]
    service = service_for(env.context)
    assert service is not None
    request_id = env.hub.add_request(seal_request(KIND, body, **request))
    await service.process(request_id)
    await settle(lambda: [flow.task for flow in service.flows.values()], "the request flows")
    if closes is not None:
        assert (env.hub.bodies(request_id, user=request.get("signer") or "alice"), posted) == ([], [])
        closes.append(env.log().replace(request_id, "ID"))
        return {}, None
    [answer] = env.hub.bodies(request_id, user=request.get("signer") or "alice")
    [outcome] = posted
    return answer, outcome


def refused(answer: tuple[Json, str | None], outcome: str, github: GitHub) -> None:
    assert answer == ({"step": "done", "outcome": outcome}, outcome)
    assert github.written == []


@pytest.mark.parametrize(
    "record",
    [
        pytest.param(None, id="no account"),
        pytest.param({**github_body(), "source": "operator"}, id="the platform operator's account"),
        pytest.param(github_body(token="double-other-token", login="octo-other"), id="an account of their own"),
    ],
)
def test_one_review_of_exactly_the_released_commit_by_the_app(store_dsn: str, record: Json | None) -> None:
    """Whatever the person connected at GitHub plays no part. The token of the write reaches this repository alone."""
    github = GitHub()
    answer = run(store_dsn, github, body_of(release()), record=record)
    assert answer == ({"step": "done", "outcome": "given"}, "given")
    assert github.written == [{"event": "APPROVE", "commit_id": HEAD}]
    assert github.minted == [{"repositories": ["agent"], "permissions": WRITES}]


@pytest.mark.parametrize(
    "desired",
    [
        pytest.param(central, id="no certificate"),
        pytest.param(lambda _env: None, id="before the first reconcile"),
        pytest.param(
            lambda env: {"central": {"certificates": [certificate(env, DEVICE, root="alice")]}},
            id="a certificate the root did not sign",
        ),
        pytest.param(lambda env: central(env, executor=True), id="the hub's word alone"),
    ],
)
def test_a_device_that_is_no_central_executor_refuses(store_dsn: str, desired: Callable[[Env], Json | None]) -> None:
    """A runner device submits no review, although the App's record opens and everything else holds: no
    outcome, so an approval given by hand still counts. Red on the old state: every device submitted it."""
    github = GitHub()
    answer = run(store_dsn, github, body_of(release()), desired=desired)
    assert answer == ({"step": "failed", "code": "forbidden"}, None)
    assert github.calls == []


def test_an_approval_the_hub_keeps_already_is_the_result(store_dsn: str) -> None:
    github = GitHub(write(approved=[102, 101]))
    assert run(store_dsn, github, body_of(release()))[1] == "given"
    assert github.calls == []


def test_somebody_elses_approval_does_not_stand_for_it(store_dsn: str) -> None:
    github = GitHub(write(approved=[102], no_access=[103]), judged("wait", "unconfirmed", [101, 102]))
    assert run(store_dsn, github, body_of(release()))[1] == "given"
    assert len(github.written) == 1


def test_an_agent_of_the_person_is_refused(store_dsn: str) -> None:
    github = GitHub()
    refused(run(store_dsn, github, body_of(release()), user="bot", signer="bot"), "review_invalid", github)
    assert github.calls == []


def _foreign_text() -> Json:
    key = Passkey()
    return body_of(release(), key, {"signature": key.sign(release(nonce="f" * 32))})


def _foreign_key() -> Json:
    return body_of(release(), changes={"key": b64u_encode(Passkey().point)})


def _other_site(**site: str) -> Callable[[], Json]:
    def made() -> Json:
        key = Passkey()
        return body_of(release(), key, {"signature": key.sign(release(), **site)})

    return made


@pytest.mark.parametrize(
    "body",
    [
        pytest.param(_foreign_text, id="signature over another text"),
        pytest.param(_foreign_key, id="another key"),
        pytest.param(_other_site(origin="https://elsewhere.example"), id="another origin"),
        pytest.param(_other_site(rp="elsewhere.example"), id="another RP ID"),
        pytest.param(
            lambda: body_of(release(issued=NOW - timedelta(hours=13), not_after=NOW - timedelta(seconds=1))),
            id="expired",
        ),
        pytest.param(lambda: body_of(release().replace("DFXswiss/agent", "DFXswiss/app")), id="another repository"),
        pytest.param(lambda: body_of(release().replace("branch main", "branch develop", 1)), id="another branch"),
        pytest.param(lambda: body_of(release() + "x 1\n"), id="a further line"),
        pytest.param(lambda: body_of(release(), changes={"signature": "not armored"}), id="no signature"),
        pytest.param(lambda: body_of(release(), changes={"key": "AAAA"}), id="no key"),
        pytest.param(lambda: body_of(release(), changes={"head": HEAD}), id="a further field"),
        pytest.param(lambda: {"text": release()}, id="fields missing"),
        pytest.param(lambda: body_of(release(), changes={"text": 7}), id="a text that is none"),
    ],
)
def test_what_does_not_verify_never_reaches_github(store_dsn: str, body: Callable[[], Json]) -> None:
    github = GitHub()
    refused(run(store_dsn, github, body()), "review_invalid", github)
    assert github.calls == []


@pytest.mark.parametrize(
    "other",
    [
        pytest.param({"pull": PULL + 1}, id="another pull request"),
        pytest.param({"head": "4" * 40}, id="another commit"),
        pytest.param({"base": "4" * 40}, id="another main"),
        pytest.param({"nonce": "f" * 32}, id="another text of the same pull request and commit"),
    ],
)
@pytest.mark.parametrize("answer", [write(), write(approved=[101]), judged("wait", "unconfirmed", no_access=[101])])
def test_a_body_with_another_release_than_the_approved_one_writes_nothing(
    store_dsn: str, other: Json, answer: Json
) -> None:
    """The text is signed, valid and names everything a release names, but it is not the one whose approval the hub
    verified. Red on the old state: the review went to the pull request and the commit of the body."""
    github = GitHub(answer)
    refused(run(store_dsn, github, body_of(release(**other))), "review_invalid", github)
    assert (github.calls, github.asked) == ([], 1)


def test_every_answer_before_a_write_names_the_release(store_dsn: str) -> None:
    """Not only the first one."""
    github = GitHub(judged("wait", "facts_missing"), write(release="a" * 64))
    refused(run(store_dsn, github, body_of(release())), "review_invalid", github)
    assert github.asked == 2


def _without_release() -> Json:
    return {name: value for name, value in write().items() if name != "release"}


@pytest.mark.parametrize(
    "answer",
    [
        pytest.param(_without_release, id="missing"),
        pytest.param(lambda: write(release=None), id="null"),
        pytest.param(lambda: write(release=hub_text.request_id(release()).upper()), id="upper case"),
        pytest.param(lambda: write(release=hub_text.request_id(release())[:-1]), id="cut"),
        pytest.param(lambda: write(release=[hub_text.request_id(release())]), id="a list"),
        pytest.param(lambda: write(release=7), id="a number"),
    ],
)
def test_an_answer_that_names_no_release_writes_nothing(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, answer: Callable[[], Json]
) -> None:
    """An older hub or a fault: the contract refuses such an answer, so the double sends it unchecked."""
    checked = CredHub.check

    def check(self: CredHub, name: str, body: Any) -> None:
        if name != "api/device-request-release-review.response.json":
            checked(self, name, body)

    monkeypatch.setattr(CredHub, "check", check)
    github = GitHub(answer())
    refused(run(store_dsn, github, body_of(release())), "review_invalid", github)
    assert (github.calls, github.asked) == ([], 1)


@pytest.mark.parametrize(
    ("url", "rp", "origin"),
    [
        ("https://hub.example", "hub.example", "https://hub.example"),
        ("https://hub.example:443", "hub.example", "https://hub.example"),
        ("http://127.0.0.1:80", "127.0.0.1", "http://127.0.0.1"),
        ("https://hub.example:8443", "hub.example", "https://hub.example:8443"),
        ("https://hub.example:80", "hub.example", "https://hub.example:80"),
    ],
)
def test_the_origin_is_the_one_the_hub_and_browsers_write(url: str, rp: str, origin: str) -> None:
    assert release_review.relying(url) == (rp, origin)


@pytest.mark.parametrize(
    ("reason", "outcome"),
    [
        ("not_open", "review_stale"),
        ("stale_head", "review_stale"),
        ("stale_base", "review_stale"),
        ("replaced", "review_stale"),
        ("expired", "review_invalid"),
    ],
)
def test_a_release_the_hub_ended_gets_no_review(store_dsn: str, reason: str, outcome: str) -> None:
    """Also when the account approved the commit before: the release is not the approved one any more."""
    github = GitHub(judged("ended", reason, [101]))
    refused(run(store_dsn, github, body_of(release())), outcome, github)


def test_missing_facts_wait_and_then_refuse_with_their_own_reason(store_dsn: str) -> None:
    github = GitHub(judged("wait", "facts_missing"))
    refused(run(store_dsn, github, body_of(release())), "review_facts_missing", github)
    assert github.asked == release_review.LIMIT_S // release_review.PAUSE_S + 1


def test_facts_that_come_in_time_let_the_review_happen(store_dsn: str) -> None:
    missing = judged("wait", "facts_missing")
    github = GitHub(missing, missing, write(), judged("wait", "unconfirmed", [101]))
    assert run(store_dsn, github, body_of(release()))[1] == "given"
    assert len(github.written) == 1


@pytest.mark.parametrize(
    "apps",
    [
        pytest.param((), id="no record"),
        pytest.param((identity_body(),), id="a company account that is no App"),
        pytest.param((app_body(slug="other-agent"),), id="another App"),
        pytest.param(({k: v for k, v in app_body().items() if k != "user_id"},), id="a record that names no account"),
    ],
)
def test_without_the_platforms_app_nothing_is_written(store_dsn: str, apps: tuple[Json, ...]) -> None:
    """Also not through the account the person connected."""
    github = GitHub()
    answer = run(store_dsn, github, body_of(release()), record=github_body(), apps=apps)
    refused(answer, "review_not_connected", github)
    assert (github.calls, github.asked) == ([], 0)


def test_the_app_is_found_beside_other_company_records(store_dsn: str) -> None:
    github = GitHub()
    apps = (identity_body(), app_body(slug="other-agent"), app_body())
    assert run(store_dsn, github, body_of(release()), apps=apps)[1] == "given"
    assert len(github.written) == 1


@pytest.mark.parametrize(
    ("status", "message", "outcome"),
    [
        (404, "Not Found", "review_not_connected"),
        (422, "The permissions requested are not granted to this installation.", "review_no_access"),
        (401, "A JSON web token could not be decoded", "review_not_connected"),
    ],
)
def test_a_token_github_does_not_make_writes_nothing(store_dsn: str, status: int, message: str, outcome: str) -> None:
    """Rule E-93: the refusal of the token says it. Red on the old state: the executor read the installation first."""
    github = GitHub()
    github.mints = lambda: httpx.Response(status, json={"message": message})
    refused(run(store_dsn, github, body_of(release())), outcome, github)
    assert github.calls == []


def test_a_record_without_an_installation_for_the_repository_asks_github_nothing(store_dsn: str) -> None:
    github = GitHub()
    record = app_body()
    record["app"] = {**record["app"], "installations": [{"id": 41, "account": "another-owner"}]}
    refused(run(store_dsn, github, body_of(release()), apps=(record,)), "review_not_connected", github)
    assert (github.calls, github.minted) == ([], [])


def test_a_token_of_another_account_than_the_records_is_no_connection(store_dsn: str) -> None:
    github = GitHub()
    answer = run(store_dsn, github, body_of(release()), apps=(app_body(user_id=999),))
    assert answer[1] == "review_not_connected"
    assert len(github.written) == 1


def test_an_approval_github_does_not_count_is_no_access(store_dsn: str) -> None:
    """As the hub's facts show."""
    github = GitHub(write(), judged("wait", "unconfirmed", no_access=[101]))
    assert run(store_dsn, github, body_of(release()))[1] == "review_no_access"
    assert len(github.written) == 1


@pytest.mark.parametrize(
    ("status", "outcome"),
    [(401, "review_not_connected"), (403, "review_no_access"), (404, "review_no_access")],
)
def test_a_definite_refusal_of_the_write_ends_it(store_dsn: str, status: int, outcome: str) -> None:
    github = GitHub(write())
    github.on_post = lambda _sent: httpx.Response(status, json={"message": "no"})
    assert run(store_dsn, github, body_of(release()))[1] == outcome
    assert len(github.written) == 1


def test_githubs_refusal_of_the_review_is_definite(store_dsn: str) -> None:
    """For example a pull request of the App itself (`422`)."""
    github = GitHub()
    github.on_post = lambda _sent: httpx.Response(422, json={"message": "Can not approve your own pull request"})
    answer = run(store_dsn, github, body_of(release()))
    assert answer == ({"step": "done", "outcome": "review_refused"}, "review_refused")
    assert len(github.written) == 1


def lost(_sent: Json) -> httpx.Response:
    raise httpx.ReadTimeout("lost")


@pytest.mark.parametrize(
    "unclear",
    [
        pytest.param(lost, id="lost"),
        pytest.param(lambda _sent: httpx.Response(502, json={}), id="502"),
        pytest.param(lambda _sent: httpx.Response(200, json={"state": "PENDING", "commit_id": HEAD}), id="unconfirmed"),
        pytest.param(lambda _sent: httpx.Response(200, json=[]), id="no answer the device can read"),
    ],
)
def test_an_unclear_write_is_confirmed_by_the_hub_and_never_repeated(store_dsn: str, unclear: Any) -> None:
    waits = judged("wait", "unconfirmed")
    github = GitHub(write(), waits, waits, waits, judged("wait", "unconfirmed", [101]))
    github.on_post = unclear
    assert run(store_dsn, github, body_of(release()))[1] == "given"
    assert (len(github.written), github.asked) == (1, 5)


def test_an_unclear_write_nobody_confirms_is_no_given_one(store_dsn: str) -> None:
    github = GitHub(write(), judged("wait", "unconfirmed"))
    github.on_post = lost
    assert run(store_dsn, github, body_of(release()))[1] == "review_unreachable"
    assert len(github.written) == 1


def test_only_the_hub_lets_a_second_write_happen(store_dsn: str) -> None:
    waits = judged("wait", "unconfirmed")
    github = GitHub(write(), waits, waits, write(), judged("wait", "unconfirmed", [101]))
    github.on_post = lambda sent: httpx.Response(502) if len(github.written) == 1 else github.store(sent)
    assert run(store_dsn, github, body_of(release()))[1] == "given"
    assert github.written == [{"event": "APPROVE", "commit_id": HEAD}] * 2


@pytest.mark.parametrize(("approved", "outcome"), [([], "review_unreachable"), ([101], "given")])
def test_the_hub_bounds_the_writes_of_a_review_that_never_arrives(
    store_dsn: str, approved: list[int], outcome: str
) -> None:
    github = GitHub(write(), write(), judged("ended", "exhausted", approved))
    github.on_post = lambda _sent: httpx.Response(502, json={})
    assert run(store_dsn, github, body_of(release()))[1] == outcome
    assert (len(github.written), github.asked) == (2, 3)


@pytest.mark.parametrize(
    "after",
    [
        pytest.param(judged("ended", "not_open"), id="ended"),
        pytest.param(judged("ended", "expired"), id="expired"),
        pytest.param(judged("ended", "replaced", release=None), id="replaced"),
        pytest.param(judged("wait", "facts_missing"), id="no facts"),
        pytest.param(refusal(403, "forbidden"), id="refused"),
        pytest.param(refusal(503, "unavailable"), id="no answer"),
    ],
)
def test_a_review_github_named_as_made_is_given_whatever_the_hub_says_then(store_dsn: str, after: Json) -> None:
    """Red on the old state: a review that exists was reported as `review_stale` or `review_unreachable`."""
    github = GitHub(write(), after)
    answer = run(store_dsn, github, body_of(release()))
    assert answer == ({"step": "done", "outcome": "given"}, "given")
    assert len(github.written) == 1


def test_a_text_that_expires_after_the_review_was_made_takes_nothing_back(store_dsn: str) -> None:
    github = GitHub(write(), judged("wait", "unconfirmed"))

    def late(sent: Json) -> httpx.Response:
        github.now = WALL + 13 * 3600
        return github.store(sent)

    github.on_post = late
    assert run(store_dsn, github, body_of(release()))[1] == "given"
    assert len(github.written) == 1


def test_a_review_github_named_as_made_is_never_written_again(store_dsn: str) -> None:
    """The facts read after it name no approval (dismissed at once, for example): the merge waits for what counts."""
    github = GitHub(write())
    assert run(store_dsn, github, body_of(release()))[1] == "given"
    assert len(github.written) == 1


def test_a_write_without_an_answer_ends_in_time(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """A write that hangs is ended before the hub takes it as finished, and is unclear."""
    assert timedelta(seconds=release_review.GRANT_S + release_review.WRITE_S) < review.SETTLE
    monkeypatch.setattr(release_review, "WRITE_S", 2.0)  # the tokens are minted within it
    request = GitHubClient.request

    async def hangs(self: GitHubClient, method: str, path: str, **options: Any) -> Any:
        if not path.endswith("/reviews"):
            return await request(self, method, path, **options)
        github.written.append({"method": method})
        await asyncio.sleep(30)

    monkeypatch.setattr(GitHubClient, "request", hangs)
    github = GitHub(write(), judged("wait", "unconfirmed", [101]))
    assert run(store_dsn, github, body_of(release()))[1] == "given"
    assert github.written == [{"method": "POST"}]


def test_the_time_of_a_write_includes_the_opening_of_the_record(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A record that opens slowly after the hub's permission ends the write before it begins, so no write can follow
    later than the hub's `SETTLE` allows."""
    opens: list[int] = []
    opened = acting.opened_for_release

    @asynccontextmanager
    async def slow(*arguments: Any) -> AsyncIterator[Any]:
        opens.append(1)
        if len(opens) == 2:  # the first one names the account before the hub is asked
            await asyncio.sleep(2)
        async with opened(*arguments) as found:
            yield found

    monkeypatch.setattr(acting, "opened_for_release", slow)
    monkeypatch.setattr(release_review, "WRITE_S", 0.05)
    github = GitHub(write(), judged("wait", "unconfirmed"))
    refused(run(store_dsn, github, body_of(release())), "review_unreachable", github)
    assert len(opens) == 2


def test_a_late_permission_of_the_hub_is_not_used(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(release_review, "GRANT_S", -1.0)
    github = GitHub(write(), judged("wait", "unconfirmed"))
    refused(run(store_dsn, github, body_of(release())), "review_unreachable", github)


def test_a_head_that_moves_after_an_unclear_answer_gets_no_second_try(store_dsn: str) -> None:
    github = GitHub(write(), judged("ended", "stale_head"))
    github.on_post = lost
    assert run(store_dsn, github, body_of(release()))[1] == "review_stale"
    assert len(github.written) == 1


@pytest.mark.parametrize("reason", ["not_open", "stale_base", "expired"])
def test_a_review_the_hub_keeps_is_given_although_its_answer_was_lost_and_the_release_ended(
    store_dsn: str, reason: str
) -> None:
    """Red on the old state: `review_stale` (`review_invalid` once expired) for a review the hub keeps."""
    github = GitHub(write(), judged("ended", reason, [101]))
    github.on_post = lost
    assert run(store_dsn, github, body_of(release()))[1] == "given"
    assert len(github.written) == 1


def test_a_kept_approval_of_another_release_is_none_of_this_one(store_dsn: str) -> None:
    github = GitHub(judged("wait", "unconfirmed", [101], release="0" * 64))
    refused(run(store_dsn, github, body_of(release())), "review_invalid", github)


def test_an_approval_that_expires_between_two_tries_is_not_used_any_more(store_dsn: str) -> None:
    github = GitHub(write())

    def late(_sent: Json) -> httpx.Response:
        github.now = WALL + 13 * 3600
        return httpx.Response(502, json={})

    github.on_post = late
    assert run(store_dsn, github, body_of(release()))[1] == "review_invalid"
    assert len(github.written) == 1


@pytest.mark.parametrize(("status", "code"), [(403, "forbidden"), (404, "not_found")])
def test_a_hub_that_refuses_the_question_ends_the_request_with_its_own_code(
    store_dsn: str, status: int, code: str
) -> None:
    """ADR-5312 section 9: a refusal is the hub's word that it serves the request no more. Nothing is written, the
    question is not asked again, and the request ends with the hub's code and without an outcome: `review_unreachable`
    is the reason of a hub that gave no answer. Red on the old state: the refusal ended `review_unreachable` too."""
    github = GitHub(refusal(status, code))
    log: list[str] = []
    run(store_dsn, github, body_of(release()), closes=log)
    assert (github.written, github.calls, github.asked) == ([], [], 1)
    assert f"closed request_id=ID code={code}" in log[0]
    assert "outcome=" not in log[0]


def test_a_hub_that_gives_no_answer_is_asked_again_until_the_time_is_over(store_dsn: str) -> None:
    """Nobody refused: the executor writes nothing, asks again, and `review_unreachable` is the outcome only when its
    time is over. Red on the old state: the first `503` ended the request."""
    github = GitHub(refusal(503, "unavailable"))
    refused(run(store_dsn, github, body_of(release())), "review_unreachable", github)
    assert github.calls == []
    assert github.asked > 1


def test_an_answer_that_comes_after_none_lets_the_review_happen(store_dsn: str) -> None:
    """The second reason is one that passes: the same request gets its review once the hub answers."""
    none = refusal(503, "unavailable")
    github = GitHub(none, none, write(), judged("wait", "unconfirmed", [101]))
    answer = run(store_dsn, github, body_of(release()))
    assert answer == ({"step": "done", "outcome": "given"}, "given")
    assert github.written == [{"event": "APPROVE", "commit_id": HEAD}]


def test_no_answer_is_an_outcome_the_same_release_text_is_approved_again_after() -> None:
    assert release_review.UNREACHABLE in review.RENEWABLE


def test_a_hub_that_does_not_hand_out_the_credential_is_no_failure_of_the_person(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unreachable(*_arguments: Any) -> Any:
        raise HubTransportError("unreachable")

    monkeypatch.setattr(acting, "opened_for_release", unreachable)
    github = GitHub()
    refused(run(store_dsn, github, body_of(release())), "review_unreachable", github)


BOT = {"id": pid("bot"), "gen": 1}
"""How the hub names alice's agent `bot` and the generation its approval is stored with."""


def full_world(*steps: Callable[[Any], object]) -> Any:
    """`agent_world` after alice stated in the log that `bot` has full access (ADR-4880 section 1), then `steps`."""
    return agent_world(lambda log: log.add("agent_access", "alice", subject=pid("bot"), access="full"), *steps)


def agent_body(text: str, **changes: Any) -> Json:
    """The body `bot` hands in with its own approval of `text` in alice's organization."""
    return agent_body_of(text, org=ORG_A, expires=NOW + timedelta(minutes=4), **changes)


def by_bot(dsn: str, github: GitHub, body: Json, world: Any = None) -> tuple[Json, str | None]:
    return run(dsn, github, body, world=world or full_world(), user="bot", signer="bot")


def test_the_agent_with_full_access_orders_the_review_with_its_own_approval(store_dsn: str) -> None:
    """ADR-5312 section 9: the executor takes the agent on its own signature, the log and the hub's answer that names
    it, and writes the same one review as for the person. Red on the old state: every request of an agent ended
    `review_invalid`."""
    kept = judged("wait", "unconfirmed", [101], agent=BOT)
    github = GitHub(write(agent=BOT), judged("wait", "unconfirmed", agent=BOT), kept)
    answer = by_bot(store_dsn, github, agent_body(release()))
    assert answer == ({"step": "done", "outcome": "given"}, "given")
    assert github.written == [{"event": "APPROVE", "commit_id": HEAD}]


@pytest.mark.parametrize(
    ("answer", "outcome"),
    [
        pytest.param(refusal(404, "not_found"), None, id="the hub serves the revoked agent no more"),
        pytest.param(refusal(503, "unavailable"), "review_unreachable", id="the hub does not answer"),
        pytest.param(judged("ended", "unapproved"), "review_invalid", id="the approval counts no longer"),
        pytest.param(write(), "review_invalid", id="the hub names no agent"),
        pytest.param(write(agent={"id": pid("bot"), "gen": 2}), "review_invalid", id="another stored generation"),
        pytest.param(write(agent={"id": pid("bot8"), "gen": 1}), "review_invalid", id="another agent"),
    ],
)
def test_the_executor_writes_nothing_for_an_agent_the_hub_does_not_stand_for(
    store_dsn: str, answer: Json, outcome: str | None
) -> None:
    """The device asks the hub before it acts on the signature of an agent, and refuses when the hub says that the
    agent is revoked, when it gives no answer and when its answer is not about exactly this agent: approve, revoke
    before the write, and no review is written. The hub's refusal ends the request with the hub's code and without an
    outcome (None); no answer ends `review_unreachable` when the executor's time is over."""
    github = GitHub(answer)
    if outcome is None:
        log: list[str] = []
        run(store_dsn, github, agent_body(release()), world=full_world(), closes=log, user="bot", signer="bot")
        assert "closed request_id=ID code=not_found" in log[0]
        assert github.written == []
    else:
        refused(by_bot(store_dsn, github, agent_body(release())), outcome, github)
    assert github.calls == []


def test_an_agent_the_log_does_not_prove_orders_no_review(store_dsn: str) -> None:
    """Without a kind of access in the log, with a statement for another organization and with a key that is not its
    own the agent's request ends before the hub is asked and before a record opens for a write."""
    for body, world in (
        (agent_body(release()), agent_world()),
        (agent_body_of(release(), org=pid("org/b"), expires=NOW + timedelta(minutes=4)), full_world()),
        (agent_body(release(), key=b64u_encode(Passkey().point)), full_world()),
    ):
        github = GitHub(write(agent=BOT))
        refused(by_bot(store_dsn, github, body, world), "review_invalid", github)
        assert (github.asked, github.calls) == (0, [])


def test_the_device_reads_a_release_text_exactly_as_the_hub_does() -> None:
    """`release_text.parse` takes and refuses the same texts as `agent_hub.release.text.parse`, with the same values."""
    good = release()
    lines = good.splitlines(keepends=True)
    texts = [
        good,
        good[:-1],
        good + "\n",
        "",
        good.replace("\n", "\r\n"),
        good.replace("prd", "stg", 1),
        good.replace(f"pull {PULL}", "pull 0"),
        good.replace(f"pull {PULL}", "pull 9999999999"),
        good.replace(HEAD, BASE),
        good.replace(HEAD, HEAD.replace("2", "A")),
        good.replace("staging", "develop"),
        "".join([lines[0], lines[2], lines[1], *lines[3:]]),
        "".join(lines[:-1]),
        good.replace("artifact source", "artifact  source"),
        good.replace("artifact source", "artifact \u00fc"),
        release(not_after=NOW + timedelta(hours=24), issued=NOW),
        *(good.replace(line, "") for line in lines),
        *(good.replace(line, line + line) for line in lines),
    ]
    for start, end in (("2026-02-30", None), (None, "2027-02-30"), (None, "2020-01-01"), (None, "2099-01-01")):
        issued, until = lines[-3].split()[1], lines[-2].split()[1]
        changed = good.replace(issued, (start or issued[:10]) + issued[10:])
        texts.append(changed.replace(until, (end or until[:10]) + until[10:]))
    for text in texts:
        try:
            wanted = hub_text.parse(text)
        except Exception:
            wanted = None
        found = release_text.parse(text)
        assert (found is None) == (wanted is None), text
        if found is not None and wanted is not None:
            assert (found.pull, found.base, found.head) == (wanted.pull, wanted.base, wanted.head)
            assert found.not_after == wanted.not_after
            assert found.request_id == hub_text.request_id(text)
    assert release_text.parse(good) is not None


def test_every_outcome_is_one_the_hub_takes() -> None:
    assert review.OUTCOMES == release_review.OUTCOMES
