"""The controller's calls with the GitHub App "DFX Agent" against the GitHub double (`agent_doubles.ci.github`): open
pull requests, `.agent/ci.json`, the head archive and commit statuses - no GitHub Actions."""

from __future__ import annotations

import asyncio
import base64
import json
import os
import stat
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa

from agent_doubles.ci.github import CiGitHub, Installation
from agent_runner.ci import github as ci_github
from agent_runner.ci.github import AppGitHub, GitHubUnavailable, Pull, app_jwt, web_url
from agent_runner.ci.repos import parse
from agent_runner.github import gitobj, quota
from agent_runner.github.client import RateGate

from .kit import REPO, SHA, config, config_data, pull_item

KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
PEM = KEY.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
NOW = 1_800_000_000.0
DEFINITION = b'{"checks": [{"name": "unit", "command": "pytest"}]}'
ARCHIVE = b"\x1f\x8b fake tarball"
PERMISSIONS = {"pull_requests": "read", "contents": "read", "statuses": "write"}


def _part(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def test_the_app_jwt_is_signed_with_the_app_key() -> None:
    token = app_jwt("Iv23-test", PEM, NOW)
    header, claims, signature = token.split(".")
    assert json.loads(_part(header)) == {"alg": "RS256", "typ": "JWT"}
    assert json.loads(_part(claims)) == {"iat": int(NOW) - 60, "exp": int(NOW) + 540, "iss": "Iv23-test"}
    KEY.public_key().verify(_part(signature), f"{header}.{claims}".encode(), padding.PKCS1v15(), hashes.SHA256())


def test_a_key_that_is_not_rsa_is_refused() -> None:
    other = ec.generate_private_key(ec.SECP256R1()).private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    with pytest.raises(ValueError, match="RSA"):
        app_jwt("Iv23-test", other, NOW)


def test_the_web_host_of_the_api() -> None:
    assert web_url("https://api.github.com") == "https://github.com"
    assert web_url("https://api.github.test") == "https://api.github.test"


def _github(**permissions: str) -> CiGitHub:
    double = CiGitHub("Iv23-test", expires_at="2027-01-15T09:00:00Z")
    double.installations[11] = Installation({REPO}, permissions or dict(PERMISSIONS))
    double.pulls[REPO] = [
        pull_item(7, created_at="2026-12-05T12:00:00Z"),
        pull_item(8, sha="b" * 40, base="main", draft=True, created_at="not a time"),
        {"number": "x"},  # items of the wrong shape are skipped
        {"number": 9, "head": {"sha": "short"}, "base": {"ref": "develop"}},
        {"number": 10, "head": {"sha": SHA}, "base": {"ref": "bad ref!"}},
        {"number": True, "head": {"sha": SHA}, "base": {"ref": "develop"}},
        {"number": 11, "head": "x", "base": "y"},
        "not an object",
    ]
    double.files[(REPO, SHA, ".agent/ci.json")] = DEFINITION
    double.archives[(REPO, SHA)] = ARCHIVE
    return double


def _app(double: CiGitHub, clock: list[float] | None = None, **changes: Any) -> AppGitHub:
    def handler(request: httpx.Request) -> httpx.Response:
        status, headers, body = double.handle(
            request.method, request.url.path, dict(request.headers), request.url.query.decode(), request.content
        )
        return httpx.Response(status, headers=headers, content=body)

    now = clock or [NOW]

    async def sleep(_seconds: float) -> None:
        return None

    return AppGitHub(
        config(**changes), lambda: PEM, transport=httpx.MockTransport(handler), wall=lambda: now[0], sleep=sleep
    )


def test_the_slug_of_the_app_is_read_with_the_app_jwt() -> None:
    """`GET /app` names the slug whose `<slug>[bot]` the merge gate counts; an answer without a slug, a refusal and an
    unreadable key are `GitHubUnavailable`."""
    double = _github()
    app = _app(double)
    assert asyncio.run(app.app_slug()) == "agent-ci"
    assert ("GET", "/app") in double.journal
    double.faults["/app"] = [(200, {"slug": "Not A Slug"}), (200, "[1]"), (404, {"message": "Not Found"})]
    for kind in ("invalid_response", "invalid_response", "not_found"):
        with pytest.raises(GitHubUnavailable, match=kind):
            asyncio.run(app.app_slug())

    def unreadable() -> bytes:
        raise OSError("gone")

    with pytest.raises(GitHubUnavailable, match="key_invalid"):
        asyncio.run(AppGitHub(config(), unreadable).app_slug())


def test_the_open_pull_requests_are_listed() -> None:
    double = _github()
    app = _app(double)
    found = asyncio.run(app.open_pulls(config().repositories[0]))
    double.pulls[REPO].append(pull_item(12, base="main"))  # no `created_at` at all
    found += asyncio.run(app.open_pulls(config().repositories[0]))[2:]
    assert found[2] == Pull(12, SHA, "main", head_ref="feature")
    found = found[:2]
    opened = datetime(2026, 12, 5, 12, tzinfo=UTC).timestamp()
    assert found == [
        Pull(7, SHA, "develop", created_at=opened, head_ref="feature"),
        Pull(8, "b" * 40, "main", draft=True, head_ref="feature"),
    ]
    posts = [path for method, path in double.journal if method == "POST"]
    assert posts == ["/app/installations/11/access_tokens", "/graphql", "/graphql"]  # one query per poll, no REST
    assert ("GET", f"/repos/{REPO}/pulls") not in double.journal


def test_the_query_and_the_rest_pages_list_the_same_pull_requests() -> None:
    """The query of the open pull requests (ADR-1052 section 5) answers what REST's pages answer, also across pages."""
    double = _github()
    double.pulls[REPO] = [
        pull_item(n, title=f"T{n}", labels=[{"name": "ci"}], created_at="2026-12-05T12:00:00Z") for n in range(1, 151)
    ]
    for item in double.pulls[REPO]:
        item["base"]["repo"] = {"id": 501}  # GitHub names the base's repository on every one
    double.pulls[REPO][3]["head"] = {"sha": SHA, "ref": "own", "repo": {"id": 501}}
    double.pulls[REPO][4]["draft"] = True
    repository = config().repositories[0]
    queried = asyncio.run(_app(double).open_pulls(repository))
    assert [method for method, path in double.journal if path == "/graphql"] == ["POST", "POST"]  # two pages
    double.graphql = False
    double.journal.clear()
    read = asyncio.run(_app(double).open_pulls(repository))
    assert ("GET", f"/repos/{REPO}/pulls") in double.journal
    assert queried == read
    assert len(read) == 150
    assert read[3].same_repository
    assert read[4].draft


def test_the_query_and_the_rest_pages_read_githubs_id_of_the_pull_request() -> None:
    """Follow-up of #4598: REST's `id` and the query's `fullDatabaseId` (GraphQL's BigInt, a decimal text) name the
    same ID of the pull request (`Pull.pull_id`), which the runner compares with its creation's (`area.Area.pull`); a
    value that is no positive ID within `bigint` names none."""
    double = _github()
    double.pulls[REPO] = [pull_item(1, id=6169217407), pull_item(2, id=True), pull_item(3), pull_item(4, id=2**63)]
    repository = config().repositories[0]
    queried = asyncio.run(_app(double).open_pulls(repository))
    double.graphql = False
    read = asyncio.run(_app(double).open_pulls(repository))
    assert queried == read
    assert [pull.pull_id for pull in read] == [6169217407, None, None, None]
    for value, expected in (("6169217407", 6169217407), ("0", None), ("12a", None), (12, None), (None, None)):
        app = _answering(_page([{**NODE, "fullDatabaseId": value}]))
        found = asyncio.run(app.open_pulls(repository))
        assert [(pull.number, pull.pull_id) for pull in found] == [(9, expected)]  # the query answered


def _answering(*answers: Any) -> AppGitHub:
    queue = list(answers)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/access_tokens"):
            return httpx.Response(201, json={"token": "t", "expires_at": "2027-01-15T09:00:00Z"})
        if request.url.path == "/graphql":
            return httpx.Response(200, json=queue.pop(0))
        return httpx.Response(200, json=[pull_item(7)])

    async def sleep(_seconds: float) -> None:
        return None

    return AppGitHub(config(), lambda: PEM, transport=httpx.MockTransport(handler), wall=lambda: NOW, sleep=sleep)


def _page(nodes: list[Any], more: bool = False, cursor: Any = None, labels_more: bool = False) -> dict[str, Any]:
    for node in nodes:
        if isinstance(node, dict):
            node.setdefault("labels", {"pageInfo": {"hasNextPage": labels_more}, "nodes": []})
    info = {"hasNextPage": more, "endCursor": cursor}
    return {"data": {"repository": {"databaseId": 501, "pullRequests": {"pageInfo": info, "nodes": nodes}}}}


NODE = {"number": 9, "title": "Q", "isDraft": False, "headRefName": "f", "headRefOid": SHA, "baseRefName": "develop"}


@pytest.mark.parametrize(
    "answers",
    [
        [{"errors": [{"type": "FORBIDDEN"}], "data": None}],  # refused
        [{"data": {"repository": None}, "errors": [{"type": "NOT_FOUND"}]}],
        [{"data": {"repository": {"pullRequests": None}}}],  # outside the form
        [_page([dict(NODE)], labels_more=True)],  # more labels than one page
        [{**_page([dict(NODE)]), "errors": [{"type": "SOMETHING"}]}],  # an error beside the data
        [_page(["odd"])],
        [_page([dict(NODE)], more=True, cursor=None)],  # a next page without a cursor
        [_page([dict(NODE)], more=True, cursor="1")] * 10,  # more than `PULL_PAGES` pages
    ],
)
def test_a_query_that_cannot_answer_leaves_the_list_to_rest(answers: list[Any]) -> None:
    app = _answering(*[json.loads(json.dumps(answer)) for answer in answers])
    assert [pull.number for pull in asyncio.run(app.open_pulls(config().repositories[0]))] == [7]


def test_a_query_that_fails_leaves_the_list_to_rest() -> None:
    double = _github()
    double.faults["/graphql"] = [(502, {"message": "Server Error"})]
    found = asyncio.run(_app(double).open_pulls(config().repositories[0]))
    assert [pull.number for pull in found] == [7, 8]
    assert ("GET", f"/repos/{REPO}/pulls") in double.journal


@pytest.mark.parametrize("blocked", [30.0, 2400.0])  # within and beyond `RATE_WAIT_MAX_S`
def test_a_used_up_graphql_budget_leaves_the_list_to_rest_at_once(blocked: float) -> None:
    """Review 2 of #1052: while the `graphql` budget is used up the poll reads REST's pages at once - no query and no
    sleep of up to a minute in the poll."""
    double, slept = _github(), []

    async def sleep(seconds: float) -> None:
        slept.append(seconds)

    app = _app(double)
    app.sleep = sleep
    repository = config().repositories[0]
    assert repository.installation_id is not None
    # the installation's own gate (ADR-1051: one gate per installation, the executors' key)
    gate = app.gates.setdefault(quota.installation_gate(repository.installation_id), RateGate())
    gate.budget("graphql").blocked_until = NOW + blocked
    found = asyncio.run(app.open_pulls(repository))
    assert [pull.number for pull in found] == [7, 8]
    assert ("POST", "/graphql") not in double.journal
    assert ("GET", f"/repos/{REPO}/pulls") in double.journal
    assert slept == []


def test_the_double_answers_a_body_that_is_no_json_with_400() -> None:
    status, _headers, body = _github().handle("POST", "/graphql", {}, "", b"{not json")
    assert (status, json.loads(body)) == (400, {"message": "Problems parsing JSON"})


def test_the_double_refuses_a_check_run_without_its_head() -> None:
    double = _github(**PERMISSIONS, checks="write")
    double.tokens["double-token"] = 11  # not a secret: the double only compares it
    headers = {"Authorization": "Bearer double-token"}
    status, _headers, _body = double.handle("POST", f"/repos/{REPO}/check-runs", headers, "", b'{"name": "unit"}')
    assert status == 422
    assert double.check_runs == {}


def test_a_renewed_installation_token_finds_what_the_one_before_kept() -> None:
    """The answers of an installation's tokens are kept under one key of the installation (ADR-809 section 1): an
    object named by its SHA, read with the token before the renewal, needs no request with the new token."""
    double = _github()
    blob = gitobj.blob_sha(b"-- requires: x\n")
    double.blobs[(REPO, blob)] = b"-- requires: x\n"
    double.expires_at = "2027-01-15T08:20:00Z"  # NOW + 1200 s
    clock = [NOW]
    app = _app(double, clock)
    repository = config().repositories[0]
    asyncio.run(app.blob(repository, blob))
    clock[0] = NOW + 1000  # within the margin: a new token
    double.expires_at = "2027-01-15T09:20:00Z"
    assert asyncio.run(app.blob(repository, blob)) == b"-- requires: x\n"
    assert sum(1 for _method, path in double.journal if path.endswith("/access_tokens")) == 2
    assert sum(1 for _method, path in double.journal if "/git/blobs/" in path) == 1


def test_the_query_answers_the_list_from_one_page() -> None:
    app = _answering(_page([dict(NODE, headRepository={"databaseId": 501})]))
    found = asyncio.run(app.open_pulls(config().repositories[0]))
    assert found == [Pull(9, SHA, "develop", head_ref="f", same_repository=True, title="Q")]


def test_each_poll_of_the_open_pull_requests_costs_no_core_request(monkeypatch: pytest.MonkeyPatch) -> None:
    """The load figure of the CI controller's list (ADR-1052 section 5): per repository and poll REST read one page per
    hundred open pull requests, counted whenever the list changed since the poll before (an unchanged one answers `304`,
    not counted); the query costs nothing on `core` and one `graphql` point per hundred."""
    double = _github()
    double.pulls[REPO] = [pull_item(n) for n in range(1, 91)]
    repository = config().repositories[0]
    figures = {}
    for before in (True, False):
        with monkeypatch.context() as patched:
            if before:

                async def no_query(*_args: Any) -> None:
                    return None

                patched.setattr(ci_github, "open_pulls_query", no_query)
            double.journal.clear()
            asyncio.run(_app(double).open_pulls(repository))
        core = [path for method, path in double.journal if method == "GET"]
        points = [path for method, path in double.journal if path == "/graphql"]
        figures[before] = (len(core), len(points))
    print(f"ADR-1052 CI open pull requests per poll (90 open), core and graphql: {figures[True]} -> {figures[False]}")
    assert figures == {True: (1, 0), False: (0, 1)}


def test_the_title_and_the_label_names_of_a_pull_request_are_read() -> None:
    """They only order the checks that wait for room (ADR-817); what is not text is left out."""
    double = _github()
    double.pulls[REPO] = [
        pull_item(7, title="01a25600 - Unblocks develop", labels=[{"name": "unblocks-develop"}, {"name": "bug"}]),
        pull_item(8, title=None, labels=[{"name": 5}, "x", {}, None]),
        pull_item(9, labels="unblocks-develop"),
    ]
    found = asyncio.run(_app(double).open_pulls(config().repositories[0]))
    assert [(pull.number, pull.title, pull.labels) for pull in found] == [
        (7, "01a25600 - Unblocks develop", ("unblocks-develop", "bug")),
        (8, "", ()),
        (9, "", ()),
    ]


def test_a_pull_request_from_the_repository_itself_is_told_from_a_fork_by_repository_id() -> None:
    """A release rule serves no fork (spec 16 section 18.2): head and base are the same repository only when GitHub's
    numeric repository IDs are equal - a fork may have the same owner/name text in its head label, never the ID. REST's
    form, which names the base's repository per pull request (the query names it once, `open_pulls_query`)."""
    double = _github()
    double.graphql = False

    def item(number: int, head_repo: object, base_repo: object, ref: object = "develop") -> dict[str, Any]:
        found = pull_item(number, head={"sha": SHA, "ref": ref, "repo": head_repo})
        found["base"] = {"ref": "main", "repo": base_repo}
        return found

    double.pulls[REPO] = [
        item(20, {"id": 501, "full_name": REPO}, {"id": 501, "full_name": REPO}),  # the repository's own branch
        item(21, {"id": 777, "full_name": REPO}, {"id": 501, "full_name": REPO}),  # a fork, even with the same name
        item(22, None, {"id": 501}),  # a deleted fork: GitHub's head has no repository
        item(23, {"id": True}, {"id": True}),  # a boolean is no ID
        item(24, {"id": 501}, {"id": 501}, ref="bad ref!"),  # an unreadable head branch
        item(25, {"id": 501}, "x"),
    ]
    found = asyncio.run(_app(double).open_pulls(config().repositories[0]))
    assert [(pull.number, pull.head_ref, pull.same_repository) for pull in found] == [
        (20, "develop", True),
        (21, "develop", False),
        (22, "develop", False),
        (23, "develop", False),
        (24, None, True),
        (25, "develop", False),
    ]


def test_the_definition_is_read_at_the_ref_asked_for() -> None:
    double = _github()
    double.files[(REPO, "develop", ".agent/ci.json")] = b'{"checks": []}'
    app = _app(double)
    repository = config().repositories[0]
    assert asyncio.run(app.definition(repository, "develop")) == b'{"checks": []}'
    assert asyncio.run(app.definition(repository, SHA)) == DEFINITION
    assert asyncio.run(app.definition(repository, "c" * 40)) is None


def test_the_head_archive_goes_into_the_spool_without_the_token_at_codeload(tmp_path: Path) -> None:
    double = _github()
    app = _app(double)
    target = tmp_path / "head.tar.gz"
    assert asyncio.run(app.archive(config().repositories[0], SHA, target)) == len(ARCHIVE)
    assert target.read_bytes() == ARCHIVE
    assert stat.S_IMODE(target.stat().st_mode) & 0o007 == 0
    assert ("GET", f"/codeload/{REPO}/legacy.tar.gz/{SHA}") in double.journal


def test_the_archive_link_is_the_tarball_redirect_not_followed_and_without_the_token() -> None:
    """ML-20: the link a check placed on another device downloads from is the tarball's redirect at GitHub's archive
    host; the controller does not follow it (nothing downloaded here) and the installation token is not in it."""
    double = _github()
    app = _app(double)
    url = asyncio.run(app.archive_url(config().repositories[0], SHA))
    assert url.endswith(f"/codeload/{REPO}/legacy.tar.gz/{SHA}") or f"/{REPO}/legacy.tar.gz/{SHA}" in url
    assert ("GET", f"/repos/{REPO}/tarball/{SHA}") in double.journal
    assert ("GET", f"/codeload/{REPO}/legacy.tar.gz/{SHA}") not in double.journal
    assert "t11" not in url
    with pytest.raises(GitHubUnavailable, match="not_found"):
        asyncio.run(app.archive_url(config().repositories[0], "c" * 40))


def test_a_failed_archive_leaves_no_file(tmp_path: Path) -> None:
    app = _app(_github())
    target = tmp_path / "head.tar.gz"
    with pytest.raises(GitHubUnavailable, match="not_found"):
        asyncio.run(app.archive(config().repositories[0], "c" * 40, target))
    assert not target.exists()


def test_a_spool_that_takes_no_write_is_an_archive_that_did_not_come(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #4463: a full disk raised `OSError` through the controller's poll, so no other head went on, and
    left a part of the archive in the spool. It is the failure the caller already knows, and nothing stays."""
    app = _app(_github())
    with pytest.raises(GitHubUnavailable, match="spool_unwritable"):
        asyncio.run(app.archive(config().repositories[0], SHA, tmp_path / "gone" / "head.tar.gz"))
    target = tmp_path / "head.tar.gz"
    opened = os.fdopen

    def full(descriptor: int, *mode: Any, **how: Any) -> Any:
        handle = opened(descriptor, *mode, **how)
        handle.write(b"part")
        handle.close()
        raise OSError("no space left on device")

    monkeypatch.setattr(os, "fdopen", full)
    with pytest.raises(GitHubUnavailable, match="spool_unwritable"):
        asyncio.run(app.archive(config().repositories[0], SHA, target))
    assert not target.exists()


AT = "2026-12-05T12:00:00Z"


def _said(body: str, user: Any) -> dict[str, Any]:
    return {"body": body, "user": user, "created_at": AT}


def test_only_a_strict_review_1_comment_reaches_the_guard_s_check(monkeypatch: pytest.MonkeyPatch) -> None:
    """Spec 16 section 18.6, decision of 2026-12-05: a comment reaches the guard's check only when its machine block is
    well-formed, names exactly the head and reports 0 defects, and its author's numeric user ID is the pull request
    author's (a login is never compared); it then counts only as the first run on that head without a reason. The
    guard's reads go through the app's token (`GuardApi`) from its worker thread."""
    from agent_cli.a38_errors import GuardError  # noqa: PLC0415
    from agent_cli.a38_review import REVIEW_BEGIN, REVIEW_END, CommentCheck  # noqa: PLC0415
    from agent_runner.ci import github as module  # noqa: PLC0415
    from agent_runner.github.a38 import Transient  # noqa: PLC0415
    from agent_runner.github.client import GitHubError  # noqa: PLC0415

    double = _github()
    double.pull_details[(REPO, 7)] = {"user": {"id": 77, "login": "octo-author"}}
    app = _app(double)
    repository = config().repositories[0]
    checked: list[tuple[str, int, str, int, str]] = []
    verdicts: list[CommentCheck | Exception] = []

    def check_comment(api: Any, *, repo: str, number: int, body: str, poster_id: int, posted_at: str) -> CommentCheck:
        status, _data, _headers = api.request("GET", f"/repos/{repo}/pulls/{number}")
        assert status == 200  # the read went through the app's token
        checked.append((repo, number, body, poster_id, posted_at))
        verdict = verdicts.pop(0)
        if isinstance(verdict, Exception):
            raise verdict
        return verdict

    monkeypatch.setattr(module, "check_comment", check_comment)
    author = {"id": 77, "login": "octo-author"}
    malformed = f'x\n{REVIEW_BEGIN}\n```json\n{{"head": "{SHA}", "defects": 0,\n```\n{REVIEW_END}\n'
    double.comments[(REPO, 7)] = [
        "not an object",
        _said(_review(SHA), "x"),  # no user object
        _said(_review(SHA), {"id": True}),  # a boolean is no user ID
        _said(_review(SHA), {"id": 78, "login": "octo-author"}),  # the author's login, another numeric ID
        _said(_review("b" * 40), author),  # names another head
        _said(_review(SHA[:39]), author),  # names a prefix of the head
        _said("no machine block", author),
        _said(malformed, author),  # a machine block that does not parse
        _said(_review(SHA, defects=1), author),  # reports a defect
        _said(_review(SHA, defects=True), author),  # a boolean is no defect count
        _said(_review(SHA, defects=None), author),  # no defect count
        _said(_review(SHA), author),
    ]
    verdicts += [CommentCheck(["not the author"], "first", SHA)]
    assert asyncio.run(app.first_review(repository, 7, SHA)) is False
    assert checked == [(REPO, 7, _review(SHA), 77, AT)]  # only the last comment reached the guard
    for verdict in (CommentCheck([], "second", SHA, "clear"), CommentCheck([], "first", "b" * 40), GuardError("x")):
        verdicts.append(verdict)
        assert asyncio.run(app.first_review(repository, 7, SHA)) is False
    verdicts.append(CommentCheck([], "first", SHA))
    assert asyncio.run(app.first_review(repository, 7, SHA)) is True
    verdicts.append(Transient(GitHubError("rate_limited", status=429, retryable=True)))
    with pytest.raises(GitHubUnavailable, match="rate_limited"):
        asyncio.run(app.first_review(repository, 7, SHA))
    double.pull_details[(REPO, 7)] = {"user": {"id": True}}  # an author without a numeric ID releases nothing
    with pytest.raises(GitHubUnavailable, match="invalid_response"):
        asyncio.run(app.first_review(repository, 7, SHA))
    double.pull_details[(REPO, 7)] = ["no object"]
    with pytest.raises(GitHubUnavailable, match="invalid_response"):
        asyncio.run(app.first_review(repository, 7, SHA))
    reads = len(double.journal)
    assert asyncio.run(app.first_review(repository, 8, SHA)) is False  # no comments: the author is not even read
    assert ("GET", f"/repos/{REPO}/pulls/8") not in double.journal[reads:]
    assert ("GET", f"/repos/{REPO}/issues/7/comments") in double.journal


@pytest.mark.parametrize("after", ["a markdown-only commit", "an empty commit"])
def test_a_review_1_of_an_ancestor_never_releases_a_newer_head(monkeypatch: pytest.MonkeyPatch, after: str) -> None:
    """ADR-902: a new commit voids Review 1. The guard's own check reports the pull request's current head and still
    counts a defect-free Review 1 of an ancestor when only markdown changed after it, or nothing (an empty commit;
    `a38_review._covering_review_heads`): for such a comment its verdict is a first run on the current head without a
    reason - the verdict this test gives. The CI controller's hold is released only by a comment whose machine block
    names exactly the head (live test on a pull request of a private product repository: the Review 1 of an older head
    must not release the newer one); a Review 1 of exactly the head releases it."""
    from agent_cli.a38_review import CommentCheck  # noqa: PLC0415
    from agent_runner.ci import github as module  # noqa: PLC0415

    ancestor, head = "d" * 40, "f" * 40
    double = _github()
    author = {"id": 77, "login": "octo-author"}
    double.pull_details[(REPO, 7)] = {"user": author}
    app = _app(double)
    repository = config().repositories[0]
    checked: list[str] = []

    def check_comment(_api: Any, *, repo: str, number: int, body: str, poster_id: int, posted_at: str) -> CommentCheck:
        checked.append(body)
        return CommentCheck([], "first", head)  # the guard covers the ancestor after `after`

    monkeypatch.setattr(module, "check_comment", check_comment)
    double.comments[(REPO, 7)] = [_said(_review(ancestor), author)]
    assert asyncio.run(app.first_review(repository, 7, head)) is False, after
    assert checked == []  # the ancestor's comment never reaches the guard's check
    double.comments[(REPO, 7)].append(_said(_review(head), author))
    assert asyncio.run(app.first_review(repository, 7, head)) is True
    assert checked == [_review(head)]


def _review(head: str, *, second: bool = False, defects: Any = 0) -> str:
    """A review comment in the shape the A38 guard counts (no `REVIEW.md` at the base): the first or second run."""
    from agent_cli.a38_review import REVIEW_BEGIN, REVIEW_END, render_review_record  # noqa: PLC0415

    ids = ("conformity-b", "logic-b") if second else ("conformity-a", "logic-a")
    lanes = [{"id": lane, "result": "pass", "status": "complete"} for lane in ids]
    payload: dict[str, Any] = {"schema": "a38-review/v1", "head": head, "passes": 2, "defects": 0, "lanes": lanes}
    shown = {
        **payload,
        "lanes": [
            {
                **lane,
                "provider": "Acme",
                "model": "Acme model",
                "model_number": "acme-1",
                "prompt": "Review this in full.",
            }
            for lane in lanes
        ],
    }
    visible = (
        "EN:\nSecond review with Acme model\nNo defects.\n\nDE:\nZweiter Review mit Acme model\nKeine Mängel.\n\n"
        if second
        else "EN:\nFirst review with Acme model\nReady after 2 review passes.\nThe change is covered.\n\n"
        "DE:\nErster Review mit Acme model\nBereit nach 2 Review-Durchläufen.\nDie Änderung ist abgedeckt.\n\n"
    )
    payload = {**payload, "defects": defects}  # the machine block; the record shown above stays well-formed
    return (
        visible
        + "<details>\n<summary>Details</summary>\n\n"
        + render_review_record(shown, rules_bound=False)
        + f"{REVIEW_BEGIN}\n```json\n{json.dumps(payload)}\n```\n{REVIEW_END}\n"
    )


def test_the_review_1_comment_of_a_platform_app_author_counts() -> None:
    """ADR-902: a pull request a platform App opened (`dfx-agent[bot]`) gets its Review 1 comment from that bot; the
    guard's count compares numeric user IDs only, so the bot author's own comment counts, and another App's does not."""
    double = _github()
    base = "e" * 40
    bot = {"id": 4242, "login": "dfx-agent[bot]", "type": "Bot"}
    double.pull_details[(REPO, 7)] = {"head": {"sha": SHA}, "base": {"sha": base}, "user": bot}
    double.commits[(REPO, SHA)] = "2026-09-01T00:00:00Z"
    double.commits[(REPO, base)] = "2026-07-01T00:00:00Z"
    double.pull_files[(REPO, 7)] = [{"status": "modified", "filename": "src/app.py"}]
    app = _app(double)
    repository = config().repositories[0]
    other = {"id": 9000, "login": "other-app[bot]", "type": "Bot"}
    double.comments[(REPO, 7)] = [{"body": _review(SHA), "user": other, "created_at": "2026-09-02T00:00:00Z"}]
    assert asyncio.run(app.first_review(repository, 7, SHA)) is False  # not the pull request's author
    double.comments[(REPO, 7)] = [{"body": _review(SHA), "user": bot, "created_at": "2026-09-02T00:00:00Z"}]
    assert asyncio.run(app.first_review(repository, 7, SHA)) is True


def test_the_guard_s_own_check_reads_the_pull_request_through_the_app() -> None:
    """The real `check_comment` against the double: the defect-free first run on the head, posted by the pull request's
    author after the head commit, counts; another author, an earlier time or a second run does not."""
    double = _github()
    base = "e" * 40
    double.pull_details[(REPO, 7)] = {"head": {"sha": SHA}, "base": {"sha": base}, "user": {"id": 10}}
    double.commits[(REPO, SHA)] = "2026-09-01T00:00:00Z"
    double.commits[(REPO, base)] = "2026-07-01T00:00:00Z"
    double.pull_files[(REPO, 7)] = [{"status": "modified", "filename": "src/app.py"}]
    app = _app(double)
    repository = config().repositories[0]

    def comment(body: str, author: int = 10, at: str = "2026-09-02T00:00:00Z") -> dict[str, Any]:
        return {"body": body, "user": {"id": author}, "created_at": at}

    for refused in (
        comment(_review(SHA), author=11),  # not the pull request's author
        comment(_review(SHA), at="2026-08-01T00:00:00Z"),  # before the head commit
        comment(_review(SHA, second=True)),  # the second run
        comment(_review(SHA, defects=1)),  # a defect
        comment(_review("b" * 40)),  # another head
    ):
        double.comments[(REPO, 7)] = [refused]
        assert asyncio.run(app.first_review(repository, 7, SHA)) is False
    double.comments[(REPO, 7)] = [comment(_review(SHA))]
    assert asyncio.run(app.first_review(repository, 7, SHA)) is True
    assert ("GET", f"/repos/{REPO}/pulls/7") in double.journal
    assert ("GET", f"/repos/{REPO}/commits/{SHA}") in double.journal
    assert ("GET", f"/repos/{REPO}/contents/REVIEW.md") in double.journal
    for route, status in ((f"/repos/{REPO}/pulls/8", 404), (f"/repos/{REPO}/commits/{'f' * 40}", 404)):
        token = next(iter(double.tokens))
        assert double.handle("GET", route, {"Authorization": f"Bearer {token}"})[0] == status


def test_a_status_is_written_on_the_head() -> None:
    double = _github()
    app = _app(double)
    repository = config().repositories[0]
    asyncio.run(
        app.status(
            repository, SHA, state="pending", context="agent/unit", description="queued", target_url="https://t/1"
        )
    )
    asyncio.run(app.status(repository, SHA, state="failure", context="agent/unit", description="x" * 200))
    assert double.statuses == [
        (
            REPO,
            SHA,
            {"state": "pending", "context": "agent/unit", "description": "queued", "target_url": "https://t/1"},
        ),
        (REPO, SHA, {"state": "failure", "context": "agent/unit", "description": "x" * 137 + "..."}),
    ]
    with pytest.raises(ValueError, match="neutral"):
        asyncio.run(app.status(repository, SHA, state="neutral", context="agent/unit", description="x"))


def test_a_status_text_with_a_vendor_name_is_refused_with_its_own_reason() -> None:
    """ADR-657: the client refuses the status before it is sent; the controller's log names `vendor_names`."""
    double = _github()
    app = _app(double)
    repository = config().repositories[0]
    with pytest.raises(GitHubUnavailable, match="vendor_names"):
        asyncio.run(app.status(repository, SHA, state="failure", context="agent/unit", description="Cla" + "ude"))
    assert double.statuses == []


def test_the_installation_token_is_kept_until_shortly_before_it_expires() -> None:
    double = _github()
    double.expires_at = "2027-01-15T08:20:00Z"  # NOW + 1200 s (NOW is 2027-01-15T08:00:00Z)
    clock = [NOW]
    app = _app(double, clock)
    repository = config().repositories[0]
    asyncio.run(app.open_pulls(repository))
    asyncio.run(app.open_pulls(repository))
    clock[0] = NOW + 1000  # within the margin of 300 s before the expiry
    asyncio.run(app.open_pulls(repository))
    assert sum(1 for method, path in double.journal if method == "POST" and path.endswith("/access_tokens")) == 2


@pytest.mark.parametrize(
    ("permissions", "call"),
    [
        ({"contents": "read", "statuses": "write"}, "open_pulls"),
        ({"pull_requests": "read", "statuses": "write"}, "definition"),
        ({"pull_requests": "read", "contents": "read", "statuses": "read"}, "status"),
    ],
)
def test_without_its_permission_a_call_is_forbidden(permissions: dict[str, str], call: str) -> None:
    app = _app(_github(**permissions))
    repository = config().repositories[0]

    async def main() -> None:
        if call == "open_pulls":
            await app.open_pulls(repository)
        elif call == "definition":
            await app.definition(repository, SHA)
        else:
            await app.status(repository, SHA, state="success", context="agent/unit", description="ok")

    with pytest.raises(GitHubUnavailable, match="forbidden"):
        asyncio.run(main())


def test_a_revoked_token_is_dropped() -> None:
    double = _github()
    app = _app(double)
    repository = config().repositories[0]
    asyncio.run(app.open_pulls(repository))
    double.tokens.clear()
    with pytest.raises(GitHubUnavailable, match="unauthorized"):
        asyncio.run(app.open_pulls(repository))
    assert app.tokens == {}


@pytest.mark.parametrize(
    ("route", "fault", "kind"),
    [
        ("token", (500, {"message": "boom"}), "server_error"),
        ("token", (201, {"token": "", "expires_at": "x"}), "invalid_response"),
        ("token", (201, ["not", "an", "object"]), "invalid_response"),
        ("token", (201, {"token": "t", "expires_at": "not a time"}), "invalid_response"),
        ("pulls", (200, {"not": "a list"}), "invalid_response"),
        ("contents", (200, {"encoding": "none", "content": "x"}), "invalid_response"),
        ("contents", (200, ["no object"]), "invalid_response"),
        ("contents", (200, {"encoding": "base64", "content": "abc"}), "invalid_response"),
        ("contents", (500, {"message": "boom"}), "server_error"),
    ],
)
def test_answers_of_the_wrong_shape_are_unavailable(route: str, fault: tuple[int, Any], kind: str) -> None:
    double = _github()
    double.faults[route] = [fault]
    app = _app(double)
    repository = config().repositories[0]

    async def main() -> None:
        await app.open_pulls(repository)
        await app.definition(repository, SHA)

    with pytest.raises(GitHubUnavailable, match=kind):
        asyncio.run(main())


def test_a_key_that_cannot_be_read_is_key_invalid() -> None:
    def missing() -> bytes:
        raise FileNotFoundError("app.pem")

    for read_key in (missing, lambda: b"not a key"):
        app = AppGitHub(config(), read_key)
        with pytest.raises(GitHubUnavailable, match="key_invalid"):
            asyncio.run(app.open_pulls(app.config.repositories[0]))


def test_a_repository_without_an_installation_cannot_be_read() -> None:
    entry = {k: v for k, v in config_data()["repositories"][0].items() if k != "installation_id"}
    app = AppGitHub(parse(config_data(repositories=[entry])), lambda: PEM)
    with pytest.raises(GitHubUnavailable, match="not_installed"):
        asyncio.run(app.open_pulls(app.config.repositories[0]))


def test_the_double_refuses_what_github_refuses() -> None:
    double = _github()
    assert double.handle("GET", "/unknown", {})[0] == 404
    bad = [
        "Bearer x.y",
        "Bearer a.b.c",
        "Bearer "
        + ".".join(
            base64.urlsafe_b64encode(json.dumps(part).encode()).decode().rstrip("=")
            for part in ({"alg": "HS256"}, {"iat": 1, "exp": 2})
        )
        + ".s",
        "Bearer "
        + ".".join(
            base64.urlsafe_b64encode(json.dumps(part).encode()).decode().rstrip("=")
            for part in ({"alg": "RS256"}, {"iat": 1, "exp": 10_000})
        )
        + ".s",
    ]
    for authorization in bad:
        status, _headers, _body = double.handle(
            "POST", "/app/installations/11/access_tokens", {"Authorization": authorization}
        )
        assert status == 401
    assert double.handle("POST", "/app/installations/99/access_tokens", {})[0] == 404
    assert double.handle("GET", f"/repos/{REPO}/pulls", {"authorization": "Bearer nope"})[0] == 401
    double.installations[12] = Installation({"example-org/other"}, dict(PERMISSIONS))
    double.tokens["t12"] = 12
    assert double.handle("GET", f"/repos/{REPO}/pulls", {"authorization": "Bearer t12"})[0] == 404
    double.tokens["t11"] = 11
    double.faults["pulls"] = [(200, "not json")]
    assert double.handle("GET", f"/repos/{REPO}/pulls", {"authorization": "Bearer t11"})[2] == b"not json"
    assert double.handle("GET", "/repos/example-org/none/pulls", {"authorization": "Bearer t12"})[0] == 404
    double.installations[12].repos.add("example-org/none")
    assert double.handle("GET", "/repos/example-org/none/pulls", {"authorization": "Bearer t12"})[2] == b"[]"
    codeload = f"/codeload/{REPO}/legacy.tar.gz/{SHA}"
    assert double.handle("GET", codeload, {"authorization": "Bearer t11"})[0] == 400
    assert double.handle("GET", f"/codeload/{REPO}/legacy.tar.gz/{'c' * 40}", {})[0] == 404
    assert double.handle("GET", f"/repos/{REPO}/tarball/{'c' * 40}", {"authorization": "Bearer t11"})[0] == 404
    assert double.handle("GET", f"/repos/{REPO}/git/blobs/{'c' * 40}", {"authorization": "Bearer t11"})[0] == 404
    double.faults[f"/repos/{REPO}/pulls"] = [(503, {"message": "down"})]
    assert double.handle("GET", f"/repos/{REPO}/pulls", {})[0] == 503
