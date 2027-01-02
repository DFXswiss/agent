"""The one operation of the hub that writes files (`measuring.results`, ADR-2852): the two lists of a repository on one
branch of its own, and a pull request from there into develop. Everything else is refused before a request leaves, also
an ID GitHub did not give the same client."""

from __future__ import annotations

from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from agent_hub.dfx_app.pending import Pending
from agent_hub.dfx_app.provider import DfxAppError
from agent_hub.dfx_app.results import BASE, BRANCH
from tests.platform.hub.dfx_app.support import (
    APP_ID,
    HEAD,
    NOW,
    OTHER_TENANT,
    OURS,
    TENANT,
    Bindings,
    GitHub,
    provider,
)

REF = "git/refs/heads/measuring/results"
LIST = {"path": "docs/platform/test-results.csv", "mode": "100644", "type": "blob", "content": "rows"}
TREE = {"base_tree": HEAD, "tree": [LIST]}
MADE, ENTERED, BEFORE, OTHER = "1" * 40, "2" * 40, "3" * 40, "4" * 40
"""The tree and the commit the client makes, the head of its branch and an ID GitHub never gave it."""
COMMIT = {"message": "Enter.", "tree": MADE, "parents": [BEFORE, HEAD]}
PULL = {"title": "a", "body": "b", "head": "measuring/results", "base": "develop", "draft": False}


@pytest.fixture(scope="module")
def key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def pull(number: int, **changed: Any) -> dict[str, Any]:
    """An open pull request of the branch as GitHub lists it."""
    head = {"ref": BRANCH, "repo": {"full_name": "DFXswiss/agent"}}
    return {"number": number, "state": "open", "head": head, "base": {"ref": BASE}, **changed}


def begin(client: Any, *, branch: bool = True) -> None:
    """The ordinary way to a commit: the client reads the heads and the open pull requests and makes a tree and a
    commit."""
    path = "/repos/DFXswiss/agent"
    for read in (f"git/ref/heads/{BASE}", f"git/ref/heads/{BRANCH}", "git/ref/heads/main", "pulls"):
        client.request("GET", f"{path}/{read}")
    client.request("POST", f"{path}/git/trees", json=TREE)
    parents = [BEFORE, HEAD] if branch else [HEAD]
    client.request("POST", f"{path}/git/commits", json={**COMMIT, "parents": parents})


def client_of(
    key: rsa.RSAPrivateKey, *, branch: bool = True, verified: bool = True, pending: Pending | None = None
) -> tuple[GitHub, Any]:
    """A client that read the heads and the open pull requests and made a tree and a commit, and its GitHub."""
    path = "/repos/DFXswiss/agent"
    fork = {"ref": BRANCH, "repo": {"full_name": "somebody/agent"}}
    pulls = [pull(7), pull(8, head=fork), pull(9, base={"ref": "main"}), pull(10, state="closed")]
    github = GitHub(
        answers={
            ("GET", f"{path}/git/ref/heads/{BASE}"): (200, {"object": {"sha": HEAD}}, {}),
            ("GET", f"{path}/git/ref/heads/{BRANCH}"): (200 if branch else 404, {"object": {"sha": BEFORE}}, {}),
            ("GET", f"{path}/git/ref/heads/main"): (200, {"object": {"sha": OTHER}}, {}),
            ("GET", f"{path}/pulls"): (200, pulls, {}),
            ("POST", f"{path}/git/trees"): (201, {"sha": MADE}, {}),
            ("POST", f"{path}/git/commits"): (201, {"sha": ENTERED, "verification": {"verified": verified}}, {}),
        }
    )
    held = provider(github, key, pending=pending)
    client = held.role("coordinator").client("measuring.results", "DFXswiss/agent", tenant=TENANT)
    begin(client, branch=branch)
    github.calls.clear()
    return github, client


def send(key: rsa.RSAPrivateKey, method: str, rest: str, body: Any) -> GitHub:
    github, client = client_of(key)
    client.request(method, f"/repos/DFXswiss/agent/{rest}", json=body)
    return github


@pytest.mark.parametrize(
    ("method", "rest", "body"),
    [
        ("POST", "git/trees", TREE),
        ("POST", "git/commits", COMMIT),
        ("POST", "git/refs", {"ref": "refs/heads/measuring/results", "sha": ENTERED}),
        ("PATCH", REF, {"sha": ENTERED, "force": False}),
        ("POST", "pulls", PULL),
        ("PATCH", "pulls/7", {"title": "a", "body": "b"}),
    ],
)
def test_the_writes_of_a_measuring_run_are_sent(key: rsa.RSAPrivateKey, method: str, rest: str, body: Any) -> None:
    [sent] = send(key, method, rest, body).requests()
    assert (sent.method, sent.path, sent.body) == (method, f"/repos/DFXswiss/agent/{rest}", body)


@pytest.mark.parametrize(
    ("method", "rest", "body"),
    [
        ("POST", "git/trees", {**TREE, "tree": [LIST, {**LIST, "path": ".github/workflows/ci.yml"}]}),
        ("POST", "git/trees", {**TREE, "tree": [{**LIST, "path": "docs/test-results.csv"}]}),  # another repository's
        ("POST", "git/trees", {**TREE, "tree": [{**LIST, "mode": "100755"}]}),
        (
            "POST",
            "git/trees",
            {**TREE, "tree": [{"path": LIST["path"], "mode": "100644", "type": "blob", "sha": None}]},
        ),
        ("POST", "git/trees", {**TREE, "tree": []}),
        ("POST", "git/trees", {"tree": [LIST]}),  # without the files of develop
        ("POST", "git/commits", {**COMMIT, "author": {"name": "somebody", "email": "somebody@example.com"}}),
        ("POST", "git/commits", {**COMMIT, "parents": []}),
        ("POST", "git/refs", {"ref": "refs/heads/develop", "sha": ENTERED}),
        ("POST", "git/refs", {"ref": "refs/tags/v1", "sha": ENTERED}),
        ("PATCH", REF, {"sha": ENTERED, "force": True}),
        ("PATCH", REF, {"sha": ENTERED}),
        ("POST", "pulls", {**PULL, "head": "another"}),
        ("POST", "pulls", {**PULL, "base": "main"}),
        ("POST", "pulls", {**PULL, "draft": True}),
        ("PATCH", "pulls/7", {"title": "a", "body": "b", "state": "closed"}),
        ("PATCH", "pulls/7", {"title": "a", "body": "b", "base": "main"}),
        ("PATCH", "pulls/7", None),
        # an ID GitHub did not give this client for it
        ("POST", "git/trees", {**TREE, "base_tree": OTHER}),
        ("POST", "git/trees", {**TREE, "base_tree": BEFORE}),
        ("POST", "git/commits", {**COMMIT, "tree": OTHER}),
        ("POST", "git/commits", {**COMMIT, "parents": [OTHER, HEAD]}),
        ("POST", "git/commits", {**COMMIT, "parents": [HEAD]}),
        ("POST", "git/refs", {"ref": "refs/heads/measuring/results", "sha": OTHER}),
        ("PATCH", REF, {"sha": HEAD, "force": False}),
        ("PATCH", "pulls/6", {"title": "a", "body": "b"}),
        ("PATCH", "pulls/8", {"title": "a", "body": "b"}),  # of a fork
        ("PATCH", "pulls/9", {"title": "a", "body": "b"}),  # into main
        ("PATCH", "pulls/10", {"title": "a", "body": "b"}),  # closed
    ],
)
def test_every_other_body_is_refused(key: rsa.RSAPrivateKey, method: str, rest: str, body: Any) -> None:
    with pytest.raises(DfxAppError) as raised:
        send(key, method, rest, body)
    assert raised.value.code == "body_refused"


@pytest.mark.parametrize(
    ("method", "rest"),
    [
        ("PATCH", "git/refs/heads/develop"),
        ("PATCH", f"{REF}/more"),
        ("DELETE", REF),
        ("PUT", "contents/README.md"),
        ("PUT", "pulls/7/merge"),
        ("POST", "merges"),
        ("POST", "git/blobs"),
        ("POST", "issues/7/labels"),
    ],
)
def test_every_other_path_is_refused(key: rsa.RSAPrivateKey, method: str, rest: str) -> None:
    with pytest.raises(DfxAppError) as raised:
        send(key, method, rest, {"sha": HEAD, "force": False})
    assert raised.value.code == "path_refused"


def test_a_commit_github_did_not_verify_never_moves_the_branch(key: rsa.RSAPrivateKey) -> None:
    github, client = client_of(key, verified=False)
    with pytest.raises(DfxAppError) as raised:
        client.request("PATCH", f"/repos/DFXswiss/agent/{REF}", json={"sha": ENTERED, "force": False})
    assert (raised.value.code, github.requests()) == ("body_refused", [])


def test_without_the_branch_the_commit_follows_develop_alone(key: rsa.RSAPrivateKey) -> None:
    github, client = client_of(key, branch=False)
    with pytest.raises(DfxAppError):
        client.request("POST", "/repos/DFXswiss/agent/git/commits", json=COMMIT)
    assert github.requests() == []


RECORDED = (TENANT, "dfxswiss/agent", ENTERED, 7)
"""What a provider asks for, with the repository of its token's key."""
MOVED = {"sha": ENTERED, "force": False}
TEXT = {"title": "a", "body": "b"}


def recorded(*asked: Any) -> bool:
    """The hub's record of open refreshes: one."""
    return asked == RECORDED


def unasked(*_asked: Any) -> bool:
    raise AssertionError("the record was asked")


def fresh(
    key: rsa.RSAPrivateKey,
    github: GitHub,
    pending: Pending | None = recorded,
    *,
    operation: str = "measuring.results",
    repo: str = "DFXswiss/agent",
    tenant: str = TENANT,
) -> Any:
    """A client that read and made nothing, of a provider with this record."""
    bound = Bindings({(tenant, APP_ID): OURS})
    held = provider(github, key, tenant=tenant, binding=bound, pending=pending)
    return held.role("coordinator").client(operation, repo, tenant=tenant)


def finishing(key: rsa.RSAPrivateKey, *, status: int = 200, head: str = ENTERED) -> tuple[GitHub, Any]:
    """A client that finishes the recorded refresh; GitHub answers the move of the branch with `status` and `head`."""
    moved = {"object": {"sha": head}}
    github = GitHub(answers={("PATCH", f"/repos/DFXswiss/agent/{REF}"): (status, moved, {})})
    client = fresh(key, github)
    client.recover(ENTERED, 7)
    return github, client


@pytest.mark.parametrize(
    ("commit", "number", "options"),
    [
        (OTHER, 7, {}),
        (ENTERED, 8, {}),
        (ENTERED, 7, {"repo": "DFXswiss/app"}),
        (ENTERED, 7, {"tenant": OTHER_TENANT}),
        (ENTERED, 7, {"pending": None}),  # a provider without the hub's record
        (ENTERED, 7, {"operation": "pull.text", "pending": unasked}),  # an operation of its own never finishes one
    ],
)
def test_a_refresh_the_hub_did_not_record_is_refused(
    key: rsa.RSAPrivateKey, commit: str, number: int, options: dict[str, Any]
) -> None:
    """Whatever the caller says: the record decides, by the client's own organization and repository, and nothing the
    caller named may be written after the refusal."""
    github = GitHub()
    client = fresh(key, github, **options)
    with pytest.raises(DfxAppError) as raised:
        client.recover(commit, number)
    assert raised.value.code == "recovery_refused"
    if "operation" in options:
        return
    for rest, body in ((REF, {"sha": commit, "force": False}), (f"pulls/{number}", {"title": "a", "body": "b"})):
        with pytest.raises(DfxAppError) as raised:
            client.request("PATCH", f"/repos/{client.repo}/{rest}", json=body)
        assert raised.value.code == "body_refused"
    assert github.requests() == []


def test_the_hub_records_only_a_verified_commit_the_client_made(key: rsa.RSAPrivateKey) -> None:
    """So what `recover` finds in the record holds the two lists alone and is signed. The hub gets the commit from the
    client that checked it."""
    kept: list[str] = []
    _github, client = client_of(key)
    client.record(ENTERED, kept.append)
    _github, unverified = client_of(key, verified=False)
    for refusing, commit in (
        (client, OTHER),  # no commit of this client
        (client, BEFORE),  # a head it only read
        (unverified, ENTERED),
        (fresh(key, GitHub()), ENTERED),  # what another client made
        (fresh(key, GitHub(), operation="pull.text"), ENTERED),
    ):
        with pytest.raises(DfxAppError) as raised:
            refusing.record(commit, kept.append)
        assert raised.value.code == "commit_unverified"
    assert kept == [ENTERED]


def test_a_client_finishes_what_the_hub_kept_without_a_read(key: rsa.RSAPrivateKey) -> None:
    github, client = finishing(key)
    client.request("PATCH", f"/repos/DFXswiss/agent/{REF}", json={"sha": ENTERED, "force": False})
    client.request("PATCH", "/repos/DFXswiss/agent/pulls/7", json={"title": "a", "body": "b"})
    assert [(sent.method, sent.path) for sent in github.requests()] == [
        ("PATCH", f"/repos/DFXswiss/agent/{REF}"),
        ("PATCH", "/repos/DFXswiss/agent/pulls/7"),
    ]


@pytest.mark.parametrize(
    ("method", "rest", "body"),
    [
        ("PATCH", REF, {"sha": OTHER, "force": False}),
        ("PATCH", REF, {"sha": ENTERED, "force": True}),
        ("PATCH", "pulls/7", {"title": "a", "body": "b"}),  # before the branch is at the commit
        ("POST", "git/refs", {"ref": "refs/heads/measuring/results", "sha": ENTERED}),
        ("POST", "git/trees", TREE),
        ("POST", "git/commits", COMMIT),
    ],
)
def test_what_the_hub_kept_serves_for_nothing_else(key: rsa.RSAPrivateKey, method: str, rest: str, body: Any) -> None:
    github, client = finishing(key)
    with pytest.raises(DfxAppError) as raised:
        client.request(method, f"/repos/DFXswiss/agent/{rest}", json=body)
    assert (raised.value.code, github.requests()) == ("body_refused", [])


@pytest.mark.parametrize(("status", "head", "number"), [(422, ENTERED, 7), (200, OTHER, 7), (200, ENTERED, 8)])
def test_no_text_is_sent_before_github_has_the_kept_commit_or_for_another_pull_request(
    key: rsa.RSAPrivateKey, status: int, head: str, number: int
) -> None:
    github, client = finishing(key, status=status, head=head)
    client.request("PATCH", f"/repos/DFXswiss/agent/{REF}", json={"sha": ENTERED, "force": False})
    with pytest.raises(DfxAppError) as raised:
        client.request("PATCH", f"/repos/DFXswiss/agent/pulls/{number}", json={"title": "a", "body": "b"})
    assert (raised.value.code, len(github.requests())) == ("body_refused", 1)


class Runs:
    """The hub's record while other passes change it: the commit that is pending for pull request 7, if any."""

    def __init__(self, commit: str | None = ENTERED) -> None:
        self.commit = commit

    def __call__(self, org: str, repo: str, commit: str, number: int) -> bool:
        return (org, repo, commit, number) == (TENANT, "dfxswiss/agent", self.commit, 7)


def writes(client: Any, rest: str, body: Any) -> str:
    """The code of a refused write of the client, empty for one that was sent."""
    try:
        client.request("PATCH", f"/repos/DFXswiss/agent/{rest}", json=body)
    except DfxAppError as error:
        return error.code
    return ""


def taking(status: int = 200) -> GitHub:
    """A GitHub that moves the branch to the recorded commit, or answers this status."""
    return GitHub(answers={("PATCH", f"/repos/DFXswiss/agent/{REF}"): (status, {"object": {"sha": ENTERED}}, {})})


def test_a_recovery_authorizes_each_of_its_two_writes_once(key: rsa.RSAPrivateKey) -> None:
    """Although the record still names the refresh, as until the hub kept that its text is there."""
    github = taking()
    client = fresh(key, github, Runs())
    client.recover(ENTERED, 7)
    assert [writes(client, REF, MOVED), writes(client, "pulls/7", TEXT)] == ["", ""]
    assert [writes(client, "pulls/7", TEXT), writes(client, REF, MOVED)] == ["body_refused"] * 2
    client.recover(ENTERED, 7)
    assert [writes(client, REF, MOVED), writes(client, REF, MOVED)] == ["", "body_refused"]
    assert writes(client, "pulls/7", TEXT) == "body_refused"  # the refused write ended it
    assert len(github.requests()) == 3


@pytest.mark.parametrize("now", [None, OTHER])
@pytest.mark.parametrize("moved", [False, True])
def test_a_refresh_that_is_not_pending_any_more_gets_no_further_write(
    key: rsa.RSAPrivateKey, moved: bool, now: str | None
) -> None:
    """Finished, closed, pointed at another branch or too old by now (`None`), or superseded by a newer commit, before
    either write; and the client that was refused sends nothing once the record names it again."""
    github, runs = taking(), Runs()
    client = fresh(key, github, runs)
    client.recover(ENTERED, 7)
    if moved:
        assert writes(client, REF, MOVED) == ""
    runs.commit = now
    step, body = ("pulls/7", TEXT) if moved else (REF, MOVED)
    assert writes(client, step, body) == "recovery_refused"
    runs.commit = ENTERED
    assert [writes(client, REF, MOVED), writes(client, "pulls/7", TEXT)] == ["body_refused"] * 2
    assert len(github.requests()) == moved


@pytest.mark.parametrize("now", [ENTERED, None, OTHER])
@pytest.mark.parametrize("moved", [False, True])
def test_a_write_answered_with_401_goes_once_more_only_while_the_refresh_is_pending(
    key: rsa.RSAPrivateKey, moved: bool, now: str | None
) -> None:
    """The record changes while the provider takes the new token: the repeated write asks it again, and a refused one
    ends the authorization like every other."""
    github, runs, refused = taking(), Runs(), list[str]()
    step, body = ("pulls/7", TEXT) if moved else (REF, MOVED)
    path = f"/repos/DFXswiss/agent/{step}"

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == path and not refused:
            refused.append(request.headers["authorization"])
            return httpx.Response(401, json={"message": "Bad credentials"})
        if refused and request.url.path.endswith("/access_tokens"):
            runs.commit = now
        return github.handler(request)

    held = provider(github, key, pending=runs, transport=httpx.MockTransport(handler))
    client = held.role("coordinator").client("measuring.results", "DFXswiss/agent", tenant=TENANT)
    client.recover(ENTERED, 7)
    if moved:
        assert writes(client, REF, MOVED) == ""
    github.calls.clear()
    assert writes(client, step, body) == ("" if now == ENTERED else "recovery_refused")
    sent = github.requests()
    assert [call.path for call in sent] == ([path] if now == ENTERED else [])
    assert len(refused) == 1
    assert refused[0] not in {call.authorization for call in sent}
    if now != ENTERED:
        runs.commit = ENTERED
        assert [writes(client, REF, MOVED), writes(client, "pulls/7", TEXT)] == ["body_refused"] * 2
        assert github.requests() == []


@pytest.mark.parametrize("now", [ENTERED, None, OTHER])
@pytest.mark.parametrize("moved", [False, True])
def test_a_write_whose_token_is_renewed_goes_out_only_while_the_refresh_is_pending_then(
    key: rsa.RSAPrivateKey, moved: bool, now: str | None
) -> None:
    """The kept token is due, and the record changes while the provider takes the new one: the write asks the record
    once, after that, and a refused one ends the authorization like every other."""
    github, runs, order = taking(), Runs(), list[str]()
    step, body = ("pulls/7", TEXT) if moved else (REF, MOVED)

    def pending(org: str, repo: str, commit: str, number: int) -> bool:
        order.append("record")
        return runs(org, repo, commit, number)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/access_tokens"):
            order.append("token")
            if github.clock[0] > NOW:
                runs.commit = now
        elif request.method == "PATCH":
            order.append("write")
        return github.handler(request)

    held = provider(github, key, pending=pending, transport=httpx.MockTransport(handler))
    client = held.role("coordinator").client("measuring.results", "DFXswiss/agent", tenant=TENANT)
    client.recover(ENTERED, 7)
    if moved:
        assert writes(client, REF, MOVED) == ""
    github.calls.clear()
    order.clear()
    github.clock[0] += 3600
    assert writes(client, step, body) == ("" if now == ENTERED else "recovery_refused")
    assert order == ["token", "record", *(["write"] if now == ENTERED else [])]
    assert len([call for call in github.requests() if call.method == "PATCH"]) == (now == ENTERED)
    if now != ENTERED:
        runs.commit = ENTERED
        assert [writes(client, REF, MOVED), writes(client, "pulls/7", TEXT)] == ["body_refused"] * 2
        assert "write" not in order


@pytest.mark.parametrize("moved", [False, True])
def test_a_refused_recovery_ends_the_one_before_it(key: rsa.RSAPrivateKey, moved: bool) -> None:
    github = taking()
    client = fresh(key, github, Runs())
    client.recover(ENTERED, 7)
    if moved:
        assert writes(client, REF, MOVED) == ""
    with pytest.raises(DfxAppError) as raised:
        client.recover(OTHER, 7)
    assert raised.value.code == "recovery_refused"
    assert [writes(client, REF, MOVED), writes(client, "pulls/7", TEXT)] == ["body_refused"] * 2
    assert len(github.requests()) == moved


@pytest.mark.parametrize("pending", [False, True])
def test_a_recovery_ends_the_permission_a_read_of_the_pull_request_gave(key: rsa.RSAPrivateKey, pending: bool) -> None:
    """Refused or not: the client read the open pull request 7 before, and still writes its text only as a recovery."""
    github = taking()
    github.answers["GET", "/repos/DFXswiss/agent/pulls"] = (200, [pull(7)], {})
    client = fresh(key, github, Runs(ENTERED if pending else OTHER))
    client.request("GET", "/repos/DFXswiss/agent/pulls")
    assert writes(client, "pulls/7", TEXT) == ""
    if pending:
        client.recover(ENTERED, 7)
    else:
        with pytest.raises(DfxAppError) as raised:
            client.recover(ENTERED, 7)
        assert raised.value.code == "recovery_refused"
    assert [writes(client, "pulls/7", TEXT), writes(client, "pulls/7", TEXT)] == ["body_refused"] * 2
    assert len(github.requests()) == 2


@pytest.mark.parametrize("outcome", ["refused", "begun", "finished"])
def test_the_client_that_made_the_commit_keeps_no_write_beside_a_recovery(key: rsa.RSAPrivateKey, outcome: str) -> None:
    """The very client that read the heads and the open pull request and made the commit: after a refused or a finished
    recovery, or one another write ended, it can neither move the branch nor write a text, a tree or a commit, until it
    begins anew with its reads."""
    github, client = client_of(key, pending=Runs(OTHER if outcome == "refused" else ENTERED))
    github.answers["PATCH", f"/repos/DFXswiss/agent/{REF}"] = (200, {"object": {"sha": ENTERED}}, {})
    if outcome == "refused":
        with pytest.raises(DfxAppError) as raised:
            client.recover(ENTERED, 7)
        assert raised.value.code == "recovery_refused"
    else:
        client.recover(ENTERED, 7)
    if outcome == "finished":
        assert [writes(client, REF, MOVED), writes(client, "pulls/7", TEXT)] == ["", ""]
    github.calls.clear()
    for method, rest, body in (
        ("POST", "git/refs", {"ref": "refs/heads/measuring/results", "sha": ENTERED}),
        ("PATCH", REF, MOVED),
        ("PATCH", "pulls/7", TEXT),
        ("POST", "git/trees", TREE),
        ("POST", "git/commits", COMMIT),
    ):
        with pytest.raises(DfxAppError) as raised:
            client.request(method, f"/repos/DFXswiss/agent/{rest}", json=body)
        assert raised.value.code == "body_refused"
    with pytest.raises(DfxAppError) as raised:
        client.record(ENTERED, lambda _commit: None)
    assert (raised.value.code, github.requests()) == ("commit_unverified", [])
    begin(client)
    assert writes(client, REF, MOVED) == ""


def test_after_a_refused_recovery_only_the_list_of_open_pull_requests_gives_the_text_back(
    key: rsa.RSAPrivateKey,
) -> None:
    """The client has no ID left. A read of the single pull request gives nothing back; one read of the list of the
    open pull requests names the pull request of the branch again, and the client writes its text without a new commit.
    The branch still needs one: the commit from before the recovery never reaches it."""
    github, client = client_of(key, pending=Runs(OTHER))
    path = "/repos/DFXswiss/agent"
    github.answers["GET", f"{path}/pulls/7"] = (200, pull(7), {})
    with pytest.raises(DfxAppError) as raised:
        client.recover(ENTERED, 7)
    assert raised.value.code == "recovery_refused"
    client.request("GET", f"{path}/pulls/7")
    assert writes(client, "pulls/7", TEXT) == "body_refused"
    client.request("GET", f"{path}/pulls")
    assert [writes(client, "pulls/7", TEXT), writes(client, REF, MOVED)] == ["", "body_refused"]
    with pytest.raises(DfxAppError) as raised:
        client.request("POST", f"{path}/git/refs", json={"ref": "refs/heads/measuring/results", "sha": ENTERED})
    assert raised.value.code == "body_refused"
    assert [(sent.method, sent.path) for sent in github.requests()] == [
        ("GET", f"{path}/pulls/7"),
        ("GET", f"{path}/pulls"),
        ("PATCH", f"{path}/pulls/7"),
    ]


def test_a_write_github_refused_ends_the_recovery(key: rsa.RSAPrivateKey) -> None:
    github = taking(502)
    client = fresh(key, github, Runs())
    client.recover(ENTERED, 7)
    assert writes(client, REF, MOVED) == ""
    assert [writes(client, "pulls/7", TEXT), writes(client, REF, MOVED)] == ["body_refused"] * 2
    assert len(github.requests()) == 1


def test_an_older_pass_writes_no_text_after_a_newer_one(key: rsa.RSAPrivateKey) -> None:
    github, runs = taking(), Runs()
    older = fresh(key, github, runs)
    older.recover(ENTERED, 7)
    assert writes(older, REF, MOVED) == ""
    runs.commit = OTHER  # the newer pass kept its commit
    github.answers["PATCH", f"/repos/DFXswiss/agent/{REF}"] = (200, {"object": {"sha": OTHER}}, {})
    newer = fresh(key, github, runs)
    newer.recover(OTHER, 7)
    said = {**TEXT, "body": "newer"}
    assert [writes(newer, REF, {**MOVED, "sha": OTHER}), writes(newer, "pulls/7", said)] == ["", ""]
    assert writes(older, "pulls/7", TEXT) == "recovery_refused"
    assert github.requests()[-1].body == said


@pytest.mark.parametrize(
    ("step", "named", "code"),
    [
        ("recover", "app", "recovery_refused"),
        ("move", "app", "cross_repo"),
        ("move", "agent", "recovery_refused"),
        ("text", "app", "cross_repo"),
        ("text", "agent", "recovery_refused"),
    ],
)
def test_a_recovery_is_bound_to_the_repository_of_the_token(
    key: rsa.RSAPrivateKey, step: str, named: str, code: str
) -> None:
    """`repo` of a client can be changed after it was made; the key of its token cannot. The record here names the
    refresh in either repository."""
    asked: list[str] = []

    def pending(_org: str, repo: str, _commit: str, _number: int) -> bool:
        asked.append(repo)
        return True

    github = taking()
    client = fresh(key, github, pending)
    if step != "recover":
        client.recover(ENTERED, 7)
    if step == "text":
        assert writes(client, REF, MOVED) == ""
    sent = len(github.requests())
    client.repo = "DFXswiss/app"
    rest, body = (REF, MOVED) if step == "move" else ("pulls/7", TEXT)

    def go() -> None:
        if step == "recover":
            client.recover(ENTERED, 7)
        else:
            client.request("PATCH", f"/repos/DFXswiss/{named}/{rest}", json=body)

    with pytest.raises(DfxAppError) as raised:
        go()
    assert (raised.value.code, len(github.requests())) == (code, sent)
    assert set(asked) <= {"dfxswiss/agent"}


def test_a_new_client_knows_no_id_of_another_one(key: rsa.RSAPrivateKey) -> None:
    client_of(key)
    client = provider(GitHub(), key).role("coordinator").client("measuring.results", "DFXswiss/agent", tenant=TENANT)
    with pytest.raises(DfxAppError) as raised:
        client.request("POST", "/repos/DFXswiss/agent/git/trees", json=TREE)
    assert raised.value.code == "body_refused"
