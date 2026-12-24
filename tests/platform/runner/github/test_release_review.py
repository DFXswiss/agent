"""U-RUN-github: `github.release_review` (05-runner.md section 11.1, ADR-1821 section 7) through the real request frame:
the central executor writes one approving review of exactly the released commit through the person's own account, and
nothing at all unless the person signed the request and every check of the text, the passkey signature, the account and
the pull request holds; an unclear answer of GitHub never leads to a second review. A device no central certificate
names refuses the request.

Red on the old state: the kind had no handler (`failed`, `upstream_error`)."""

from __future__ import annotations

import asyncio
import hashlib
import json
import struct
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from agent_hub.release import text as hub_text
from agent_runner.crypto.deploysig import sshsig
from agent_runner.crypto.encoding import b64u_encode
from agent_runner.github import release_review, release_text
from agent_runner.github.client import GitHubOptions
from agent_runner.model import gateways
from agent_runner.requests.service import service_for
from agent_runner.sync.http import HubTransportError

from ..central.kit import DEVICE, central, certificate
from ..credentials.kit import ALICE, WALL, Env, github_body, kit_env, make_record, seal_request
from ..reconcile.rig import HUB_URL
from ..requests.test_agents import agent_world
from ..settle import settle

Json = dict[str, Any]
PULL, BASE, HEAD, TREE = 2274, "1" * 40, "2" * 40, "3" * 40
NOW = datetime.fromtimestamp(WALL, UTC).replace(microsecond=0)
RP, ORIGIN = "127.0.0.1", HUB_URL
KIND = "github.release_review"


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


def body_of(text: str, passkey: Passkey | None = None, changes: Json | None = None) -> Json:
    passkey = passkey or Passkey()
    signed = {"text": text, "signature": passkey.sign(text), "key": b64u_encode(passkey.point)}
    return {**signed, **(changes or {})}


class GitHub:
    """The routes of api.github.com the handler uses; every request is recorded, `on_post` answers a write."""

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.written: list[Json] = []
        self.user: Json = {"id": 101, "login": "octo-user", "type": "User"}
        self.push = True
        self.reviews: list[Json] = []
        side = {"repo": {"full_name": "DFXswiss/agent"}}
        self.pull: Json = {
            "state": "open",
            "head": {"ref": "staging", "sha": HEAD, **side},
            "base": {"ref": "main", "sha": BASE, **side},
        }
        self.main = BASE  # the tip of `main`
        self.on_post: Callable[[Json], httpx.Response] = self.store
        self.refuse: dict[str, int] = {}
        self.now = WALL  # the device's clock while the request runs

    def store(self, sent: Json) -> httpx.Response:
        made = {"id": 7, "user": self.user, "state": "APPROVED", "commit_id": sent["commit_id"]}
        self.reviews.append(made)
        return httpx.Response(200, json=made)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.calls.append(f"{request.method} {path}")
        if path in self.refuse:
            return httpx.Response(self.refuse[path], json={"message": "no"})
        root = "/repos/DFXswiss/agent"
        if request.method == "POST" and path == f"{root}/pulls/{PULL}/reviews":
            sent = json.loads(request.content)
            self.written.append(sent)
            return self.on_post(sent)
        answers: dict[str, Any] = {
            "/user": self.user,
            root: {"full_name": "DFXswiss/agent", "permissions": {"push": self.push}},
            f"{root}/pulls/{PULL}": self.pull,
            f"{root}/pulls/{PULL}/reviews": self.reviews,
            f"{root}/git/ref/heads/main": {"ref": "refs/heads/main", "object": {"type": "commit", "sha": self.main}},
        }
        assert request.method == "GET", request
        assert path in answers, request
        return httpx.Response(200, json=answers[path])


def named(env: Env) -> Json | None:
    """The desired state of the last reconcile: a valid central certificate names this device."""
    return central(env, DEVICE)


def run(
    dsn: str,
    github: GitHub,
    body: Json,
    *,
    record: Json | None = None,
    desired: Callable[[Env], Json | None] = named,
    **request: Any,
) -> tuple[Json, str | None]:
    """Process one request on a central executor (`desired`); its answer and the plain outcome it posted beside it."""
    found: list[tuple[Json, str | None]] = []

    async def main() -> None:
        async with kit_env(dsn, agent_world(), github_url="https://github.mock") as env:
            sessions = SimpleNamespace(env=SimpleNamespace(desired=desired(env)))
            patched.setattr(gateways, "running_service", lambda _context: sessions)
            env.context.config.hub_url = HUB_URL
            env.context.github_options = GitHubOptions(wall=lambda: WALL, transport=httpx.MockTransport(github))
            await env.add_ck()
            if record is None:
                env.hub.records[(ALICE, "github")] = make_record(github_body())
            elif record:
                env.hub.records[(ALICE, "github")] = make_record(record)
            service = service_for(env.context)
            assert service is not None
            service.sync.wall = lambda: github.now
            found.append(await process(env, body, **request))

    with pytest.MonkeyPatch.context() as patched:
        asyncio.run(main())
    return found[0]


async def process(env: Env, body: Json, **request: Any) -> tuple[Json, str | None]:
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
    [answer] = env.hub.bodies(request_id, user=request.get("signer") or "alice")
    [outcome] = posted
    return answer, outcome


def refused(answer: tuple[Json, str | None], outcome: str, github: GitHub) -> None:
    assert answer == ({"step": "done", "outcome": outcome}, outcome)
    assert github.written == []


def test_one_review_of_exactly_the_released_commit_through_the_persons_account(store_dsn: str) -> None:
    github = GitHub()
    answer = run(store_dsn, github, body_of(release()))
    assert answer == ({"step": "done", "outcome": "given", "login": "octo-user"}, "given")
    assert github.written == [{"event": "APPROVE", "commit_id": HEAD}]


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
    """A runner device submits no review, although the person's account is connected and everything else holds: no
    outcome, so an approval given by hand still counts. Red on the old state: every device submitted it."""
    github = GitHub()
    answer = run(store_dsn, github, body_of(release()), desired=desired)
    assert answer == ({"step": "failed", "code": "forbidden"}, None)
    assert github.calls == []


def test_an_approval_that_stands_already_is_the_result(store_dsn: str) -> None:
    github = GitHub()
    mine = {"user": {"id": 101}, "commit_id": HEAD}
    github.reviews = [{**mine, "state": "APPROVED"}, {**mine, "state": "COMMENTED"}]
    assert run(store_dsn, github, body_of(release()))[1] == "given"
    assert github.written == []


@pytest.mark.parametrize(
    "reviews",
    [
        [{"user": {"id": 102}, "state": "APPROVED", "commit_id": HEAD}],  # somebody else's
        [{"user": {"id": 101}, "state": "APPROVED", "commit_id": "4" * 40}],  # of another commit
        [
            {"user": {"id": 101}, "state": "APPROVED", "commit_id": HEAD},
            {"user": {"id": 101}, "state": "DISMISSED", "commit_id": HEAD},
        ],
        [{"user": None, "state": "APPROVED", "commit_id": HEAD}],
    ],
)
def test_any_other_review_does_not_stand_for_it(store_dsn: str, reviews: list[Json]) -> None:
    github = GitHub()
    github.reviews = list(reviews)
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
    ("side", "change"),
    [
        ("", {"state": "closed"}),
        ("head", {"sha": "4" * 40}),
        ("head", {"ref": "feature"}),
        ("head", {"repo": {"full_name": "someone/agent"}}),
        ("head", {"repo": None}),
        ("base", {"ref": "develop"}),
        ("base", {"repo": {"full_name": "DFXswiss/app"}}),
    ],
)
def test_a_pull_request_that_is_not_the_releases_gets_no_review(store_dsn: str, side: str, change: Json) -> None:
    github = GitHub()
    (github.pull if side == "" else github.pull[side]).update(change)
    refused(run(store_dsn, github, body_of(release())), "review_stale", github)


def test_a_main_that_moved_since_the_text_gets_no_review(store_dsn: str) -> None:
    """The base the pull request names may lag behind the branch, so the branch itself is read."""
    github = GitHub()
    github.main = "9" * 40
    assert github.pull["base"]["sha"] == BASE
    refused(run(store_dsn, github, body_of(release())), "review_stale", github)


@pytest.mark.parametrize(
    ("record", "kind", "calls"),
    [
        pytest.param({}, "User", [], id="no record"),
        pytest.param({**github_body(), "source": "operator"}, "User", [], id="the platform operator's account"),
        pytest.param({**github_body(), "user_id": 999}, "User", ["GET /user"], id="another account's token"),
        pytest.param(None, "Bot", ["GET /user"], id="a bot"),
    ],
)
def test_without_an_own_connected_account_nothing_is_written(
    store_dsn: str, record: Json | None, kind: str, calls: list[str]
) -> None:
    """Each case with a store of its own: after a run without a record the next one would end there as well."""
    github = GitHub()
    github.user["type"] = kind
    refused(run(store_dsn, github, body_of(release()), record=record), "review_not_connected", github)
    assert github.calls == calls


@pytest.mark.parametrize("user", [{"login": "octo-user"}, {"id": 101}, {"id": 101, "login": "no login"}])
def test_an_account_github_does_not_name_writes_nothing(store_dsn: str, user: Json) -> None:
    github = GitHub()
    github.user = user
    refused(run(store_dsn, github, body_of(release())), "review_unreachable", github)


def test_an_account_without_write_access_writes_nothing(store_dsn: str) -> None:
    github = GitHub()
    github.push = False
    refused(run(store_dsn, github, body_of(release())), "review_no_access", github)


@pytest.mark.parametrize(
    ("path", "status", "outcome"),
    [
        ("/user", 401, "review_not_connected"),
        ("/repos/DFXswiss/agent", 404, "review_no_access"),
        ("/repos/DFXswiss/agent", 403, "review_no_access"),
    ],
)
def test_a_definite_refusal_of_a_read_ends_it(store_dsn: str, path: str, status: int, outcome: str) -> None:
    github = GitHub()
    github.refuse[path] = status
    refused(run(store_dsn, github, body_of(release())), outcome, github)


def test_githubs_refusal_of_the_review_is_definite(store_dsn: str) -> None:
    """For example the person's own pull request (`422`)."""
    github = GitHub()
    github.on_post = lambda _sent: httpx.Response(422, json={"message": "Can not approve your own pull request"})
    answer = run(store_dsn, github, body_of(release()))
    assert answer == ({"step": "done", "outcome": "review_refused"}, "review_refused")
    assert len(github.written) == 1


def test_a_lost_answer_is_read_back_and_never_written_twice(store_dsn: str) -> None:
    github = GitHub()

    def lost(sent: Json) -> httpx.Response:
        github.store(sent)
        raise httpx.ReadTimeout("lost")

    github.on_post = lost
    assert run(store_dsn, github, body_of(release()))[1] == "given"
    assert len(github.written) == 1


def test_a_write_that_never_arrives_is_tried_a_bounded_number_of_times(store_dsn: str) -> None:
    github = GitHub()
    github.on_post = lambda _sent: httpx.Response(502, json={})
    assert run(store_dsn, github, body_of(release()))[1] == "review_unreachable"
    assert 1 <= len(github.written) <= release_review.TRIES


def test_a_head_that_moves_after_an_unclear_answer_gets_no_second_try(store_dsn: str) -> None:
    github = GitHub()

    def moved(_sent: Json) -> httpx.Response:
        github.pull["head"]["sha"] = "4" * 40
        return httpx.Response(502, json={})

    github.on_post = moved
    assert run(store_dsn, github, body_of(release()))[1] == "review_stale"
    assert len(github.written) == 1


def test_an_approval_that_expires_between_two_tries_is_not_used_any_more(store_dsn: str) -> None:
    github = GitHub()

    def late(_sent: Json) -> httpx.Response:
        github.now = WALL + 13 * 3600
        return httpx.Response(502, json={})

    github.on_post = late
    assert run(store_dsn, github, body_of(release()))[1] == "review_invalid"
    assert len(github.written) == 1


@pytest.mark.parametrize("change", [{"user": {"id": "x", "login": "octo-user"}}, {"pull": []}])
def test_an_answer_the_device_cannot_read_writes_nothing(store_dsn: str, change: Json) -> None:
    github = GitHub()
    for name, value in change.items():
        setattr(github, name, value)
    refused(run(store_dsn, github, body_of(release())), "review_unreachable", github)


def test_a_write_githubs_answer_does_not_confirm_is_read_back(store_dsn: str) -> None:
    github = GitHub()

    def unconfirmed(sent: Json) -> httpx.Response:
        github.store(sent)
        return httpx.Response(200, json={"id": 7, "state": "PENDING", "commit_id": HEAD})

    github.on_post = unconfirmed
    assert run(store_dsn, github, body_of(release()))[1] == "given"
    assert len(github.written) == 1


def test_a_hub_that_does_not_hand_out_the_credential_is_no_failure_of_the_person(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unreachable(*_arguments: Any) -> Any:
        raise HubTransportError("unreachable")

    monkeypatch.setattr(release_review, "opened", unreachable)
    github = GitHub()
    refused(run(store_dsn, github, body_of(release())), "review_unreachable", github)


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
    assert release_text.parse(good) is not None


def test_every_outcome_is_one_the_hub_takes() -> None:
    from agent_hub.release import review  # noqa: PLC0415 - the hub's list, compared only here

    assert review.OUTCOMES == release_review.OUTCOMES
