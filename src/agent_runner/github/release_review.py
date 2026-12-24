"""Device request `github.release_review` (ADR-1821 section 7): the GitHub approval of a release of DFXswiss/agent by
the person who just approved it with their approval passkey, through that person's own connected account.

Only the central executor carries it out (rule E-62): a device no valid central certificate names - every runner device,
of the platform or of an organization - answers `failed` `forbidden` before it reads anything (`central.role.current`,
as `model.check` in `central_models.handlers`). The hub offers and stores the request for a central executor only; this
is the executor's own check. Such an answer carries no outcome: an approval by hand at GitHub still counts.

The body (`contracts/requests/github.release_review.request.json`) is `{text, signature, key}`: the release text, the
armored WebAuthn SSHSIG of the approval and the approval key's P-256 point. The executor trusts neither the hub nor the
body and writes only when every check holds, in this order:

1. the request was signed by the person's own identity, never by an agent or a session (`Flow.person`);
2. the text parses strictly (`release_text`), the signature verifies over exactly this text with that key, for the
   RP ID and the origin of the hub this executor is enrolled at (`relying`, never a value of the request), with user
   presence and user verification (`crypto.deploysig.sshsig.verify_webauthn`), and the text has not expired;
3. the person's own GitHub account is connected on their record: a GitHub App's record and the operator's account are
   never used, so no bot and no account of the platform ever approves;
4. fresh reads at GitHub: the account may write the repository (another review would not count), the pull request is
   open from `staging` into `main` of exactly this repository at exactly the text's head, and `main` is still at the
   text's base.

Then it submits one review `APPROVE` with `commit_id` the text's head, no text. It changes no other review.

**Never a second review.** An approval of this account on exactly this head that still stands is the result. Before
every write the pull request and its reviews are read anew, also after an unclear answer (a lost connection, `5xx`, a
rate limit), at most `TRIES` times.

The answer is `{step: "done", outcome, login?}`; the outcome also goes to the hub as a plain code beside the sealed
answer (`Flow.respond`), since the merge waits for it: `given`; `review_not_connected`; `review_no_access`;
`review_refused` (GitHub refused it, for example for the person's own pull request); `review_stale`; `review_invalid`;
`review_unreachable`. The executor cannot tell whether the target allowlists the key: the hub checked that before it
released the request, and the merge and the target check it again.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

from agent_runner.central import role
from agent_runner.credentials.cache import CredentialUnavailable, opened
from agent_runner.crypto.deploysig import sshsig
from agent_runner.crypto.encoding import b64u_decode
from agent_runner.crypto.errors import CryptoError
from agent_runner.github import app, ops, release_text
from agent_runner.github.client import GitHubClient, GitHubError
from agent_runner.github.release_text import Release
from agent_runner.requests.service import Flow
from agent_runner.sync.http import HubRefusal, HubTransportError

KIND = "github.release_review"
GIVEN = "given"
NOT_CONNECTED = "review_not_connected"
NO_ACCESS = "review_no_access"
REFUSED = "review_refused"
STALE = "review_stale"
INVALID = "review_invalid"
UNREACHABLE = "review_unreachable"
OUTCOMES = frozenset({GIVEN, NOT_CONNECTED, NO_ACCESS, REFUSED, STALE, INVALID, UNREACHABLE})
KINDS = {"unauthorized": NOT_CONNECTED, "forbidden": NO_ACCESS, "not_found": NO_ACCESS}
"""The outcome of a refusal by its kind (`GitHubError.kind`); every other definite one is `review_refused`."""
UNCLEAR = frozenset({"unreachable", "server_error", "rate_limited", "invalid_response"})
"""Answers that do not tell whether GitHub took the review: everything is read again before another write."""
TRIES = 4
DELAYS = (2.0, 8.0, 30.0)
OPINIONS = frozenset({"APPROVED", "CHANGES_REQUESTED", "DISMISSED"})
"""The states that replace a person's earlier opinion; a comment does not."""


class Ended(Exception):
    """The request ends without a review, with this outcome."""

    def __init__(self, outcome: str) -> None:
        super().__init__(outcome)
        self.outcome = outcome


def relying(hub_url: str) -> tuple[str, str]:
    """`(RP ID, origin)` of the hub this executor is enrolled at, from its own configuration."""
    parts = urlsplit(hub_url)
    return str(parts.hostname), f"{parts.scheme}://{parts.netloc}"


def approved(body: dict[str, Any], hub_url: str, now: datetime) -> Release:
    """Checks 2 of the module docstring: the release the approval signs; `review_invalid` for anything else."""
    text, signature, key = body.get("text"), body.get("signature"), body.get("key")
    if set(body) != {"text", "signature", "key"} or not all(isinstance(v, str) for v in (text, signature, key)):
        raise Ended(INVALID)
    release = release_text.parse(str(text))
    if release is None or now >= release.not_after:
        raise Ended(INVALID)
    rp_id, origin = relying(hub_url)
    try:
        sshsig.verify_webauthn(
            sshsig.blob_of_armored(str(signature)),
            str(text).encode("ascii"),
            point=b64u_decode(str(key)),
            application=rp_id,
            origin=origin,
        )
    except CryptoError:
        raise Ended(INVALID) from None
    return release


def _dict(value: object) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise GitHubError("invalid_response")
    return value


async def _account(github: GitHubClient) -> tuple[int, str]:
    """The connected account and whether it may write the repository (`review_no_access`)."""
    user = _dict((await github.request("GET", "/user")).data)
    number, login = user.get("id"), user.get("login")
    if type(number) is not int or not isinstance(login, str) or not ops.LOGIN_RE.fullmatch(login):
        raise GitHubError("invalid_response")
    if user.get("type", "User") != "User" or github.account not in (None, number):
        raise Ended(NOT_CONNECTED)
    rights = _dict((await github.request("GET", f"/repos/{release_text.REPO}")).data).get("permissions")
    if not isinstance(rights, dict) or rights.get("push") is not True:
        raise Ended(NO_ACCESS)
    return number, login


async def _unmoved(github: GitHubClient, release: Release) -> None:
    """The pull request is the release's: open, `staging` into `main` of this repository, at exactly the text's head,
    with `main` itself at exactly the text's base (the base a pull request names may be older than the branch)."""
    pull = _dict((await github.request("GET", f"/repos/{release_text.REPO}/pulls/{release.pull}")).data)
    head, base = _dict(pull.get("head")), _dict(pull.get("base"))
    names = [_name(side.get("repo")) for side in (head, base)]
    found = (pull.get("state"), head.get("ref"), base.get("ref"), head.get("sha"), *names)
    repo = release_text.REPO.lower()
    if found != ("open", release_text.HEAD_BRANCH, release_text.BASE, release.head, repo, repo):
        raise Ended(STALE)
    ref = await github.request("GET", f"/repos/{release_text.REPO}/git/ref/heads/{release_text.BASE}")
    if _dict(_dict(ref.data).get("object")).get("sha") != release.base:
        raise Ended(STALE)


def _name(repo: object) -> str:
    """The full name of a side's repository in lower case; empty for a deleted one."""
    return str(repo.get("full_name")).lower() if isinstance(repo, dict) else ""


async def _standing(github: GitHubClient, release: Release, account: int) -> bool:
    """Whether the account's newest opinion on the pull request is an approval of exactly the text's head."""
    newest: dict[str, Any] = {}
    for review in await github.items(f"/repos/{release_text.REPO}/pulls/{release.pull}/reviews"):
        found = _dict(review)
        user = found.get("user")
        if isinstance(user, dict) and user.get("id") == account and found.get("state") in OPINIONS:
            newest = found  # GitHub lists the reviews in the order they were given
    return newest.get("state") == "APPROVED" and newest.get("commit_id") == release.head


async def _give(flow: Flow, github: GitHubClient, release: Release) -> str:
    """The review, read before every write (module docstring); the login that gave it."""
    account, login = await _account(github)
    await _unmoved(github, release)
    if await _standing(github, release, account):
        return login
    if flow.service.sync.wall() >= release.not_after.timestamp():
        raise Ended(INVALID)
    answer = await github.request(
        "POST",
        f"/repos/{release_text.REPO}/pulls/{release.pull}/reviews",
        body={"event": "APPROVE", "commit_id": release.head},
    )
    made = _dict(answer.data)
    if made.get("state") != "APPROVED" or made.get("commit_id") != release.head:
        raise GitHubError("invalid_response")
    return login


async def _with_retries(flow: Flow, github: GitHubClient, release: Release) -> str:
    for attempt in range(TRIES):
        try:
            return await _give(flow, github, release)
        except GitHubError as error:
            flow.service.line(f"release_review request_id={flow.id} error={error.kind} status={error.status}")
            if error.kind not in UNCLEAR:
                raise Ended(KINDS.get(error.kind, REFUSED)) from None
        if attempt < len(DELAYS):
            await flow.sleep(DELAYS[attempt])
    raise Ended(UNREACHABLE)


async def _reviewed(flow: Flow) -> str:
    """Every check and the review; the login that gave it, `Ended` otherwise."""
    if not flow.person:
        raise Ended(INVALID)
    now = datetime.fromtimestamp(flow.service.sync.wall(), UTC)
    release = approved(flow.body, str(flow.context.config.hub_url), now)
    try:
        async with opened(flow.context, flow.user, "github") as body:
            if app.app_of(body) is not None or body.get("source") == "operator":
                raise Ended(NOT_CONNECTED)
            async with ops.client_of(flow.context, body, flow.user) as github:
                github.fresh = False  # every read asks GitHub: a kept answer may be older than the approval
                return await _with_retries(flow, github, release)
    except (CredentialUnavailable, ops.NotConnected):
        raise Ended(NOT_CONNECTED) from None
    except (HubRefusal, HubTransportError):
        raise Ended(UNREACHABLE) from None


async def give(flow: Flow) -> None:
    """The handler of `github.release_review` (module docstring)."""
    if not role.current(flow.context):
        flow.service.line(f"release_review request_id={flow.id} refused=not_central")
        await flow.respond({"step": "failed", "code": "forbidden"}, final=True)
        return
    try:
        login = await _reviewed(flow)
    except Ended as ended:
        flow.service.line(f"release_review request_id={flow.id} outcome={ended.outcome}")
        await flow.respond({"step": "done", "outcome": ended.outcome}, final=True, outcome=ended.outcome)
        return
    flow.service.line(f"release_review request_id={flow.id} outcome={GIVEN}")
    await flow.respond({"step": "done", "outcome": GIVEN, "login": login}, final=True, outcome=GIVEN)
