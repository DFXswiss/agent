"""The hub's REST read of the facts of auto-merge (ADR-1316 P5): `GitHubApp.rest` with its ETag cache and
`hubfacts.AppRead` (`rules.read.GitHubRead`) over it - GitHub fully mocked (`test_github_app.GitHub`)."""

from __future__ import annotations

import asyncio
import base64
import json
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from agent_hub.automerge import hubfacts
from agent_hub.pulls import github_app
from agent_hub.pulls.github_app import AppCredentials, GitHubApp, GitHubAppError, RestAnswer
from tests.platform.hub.pulls.test_github_app import NOW, Clock, GitHub, refusal

PULL = "/repos/o/r/pulls/7"
MIB = 1 << 20


@pytest.fixture(scope="module")
def key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture
def github() -> GitHub:
    return GitHub()


@pytest.fixture
def app(key: rsa.RSAPrivateKey, github: GitHub) -> GitHubApp:
    credentials = AppCredentials(app_id=42, installation_id=77, key=key)
    return GitHubApp(credentials, transport=github.transport(), clock=Clock(), api_url="https://api.github.test")


def run(coroutine: Any) -> Any:
    return asyncio.run(coroutine)


def answer(data: Any, *, etag: str | None = '"e1"', link: str | None = None, status: int = 200) -> httpx.Response:
    headers = {"x-ratelimit-remaining": "4000", "x-ratelimit-reset": str(int(NOW) + 3600)}
    if etag is not None:
        headers["etag"] = etag
    if link is not None:
        headers["link"] = link
    return httpx.Response(status, json=data, headers=headers)


def test_a_rest_read_sends_the_etag_back_and_a_304_answers_from_the_kept_body(app: GitHubApp, github: GitHub) -> None:
    github.token()
    github.queue(PULL, answer({"number": 7}), httpx.Response(304), answer({"number": 7, "x": 1}, etag='"e2"'))
    first = run(app.rest(PULL))
    assert (first.data, first.cached) == ({"number": 7}, False)
    again = run(app.rest(PULL))
    assert (again.data, again.cached) == ({"number": 7}, True)
    assert github.requests[2].headers["if-none-match"] == '"e1"'
    changed = run(app.rest(PULL))
    assert changed.data == {"number": 7, "x": 1}
    # the budget the answer named is the guard's reading
    assert app.guard.remaining == 4000


def test_an_answer_without_etag_is_not_kept_and_a_query_is_part_of_the_address(app: GitHubApp, github: GitHub) -> None:
    github.token()
    github.queue(PULL, answer([1], etag=None), answer([2]), answer([3]))
    assert run(app.rest(PULL)).data == [1]
    assert run(app.rest(PULL, {"page": 1})).data == [2]
    assert "if-none-match" not in github.requests[2].headers
    assert run(app.rest(PULL, {"page": 2})).data == [3]
    assert github.requests[3].url.params["page"] == "2"


def test_a_read_that_keeps_nothing_sends_no_etag_and_keeps_no_answer(app: GitHubApp, github: GitHub) -> None:
    """`keep` false (ADR-1468, E-67): an answer that carries code is read without the ETag and never stays in the
    cache, also where the address was read and kept before."""
    github.token()
    github.queue(PULL, answer({"a": 1}), answer({"a": 2}))
    run(app.rest(PULL))
    assert run(app.rest(PULL, keep=False)).data == {"a": 2}
    assert "if-none-match" not in github.requests[2].headers
    assert app.etags[(PULL, ())][1] == {"a": 1}  # the kept answer is not replaced by the one read without keeping
    compare = "/repos/o/r/compare/develop...abc"
    github.queue(compare, answer({"files": []}))
    assert run(app.rest(compare, keep=False)).data == {"files": []}
    assert [key[0] for key in app.etags] == [PULL]


def test_the_etag_cache_keeps_the_newest_addresses(
    app: GitHubApp, github: GitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(github_app, "ETAGS_MAX", 1)
    github.token()
    github.queue(PULL, answer({"a": 1}))
    github.queue("/repos/o/r", answer({"b": 1}))
    run(app.rest(PULL))
    run(app.rest("/repos/o/r"))
    assert [key[0] for key in app.etags] == ["/repos/o/r"]


KEPT_BOUND = 32 * MIB
"""The bytes of answers one client's ETag cache keeps at most (`github_app.ETAGS_MAX_BYTES`), written out here so the
regression reads the same bound on a base without it."""


def kept_bytes(app: GitHubApp) -> int:
    """The JSON bytes of every answer the client keeps, measured from the kept answers themselves."""
    return sum(len(json.dumps(entry[1], separators=(",", ":")).encode()) for entry in app.etags.values())


def test_the_etag_cache_of_new_addresses_stays_within_its_bytes(app: GitHubApp, github: GitHub) -> None:
    """Regression of the production hub's memory (task 01a29f27): every new head and every new merge commit names new
    addresses (their check runs among them) whose answers can run to hundreds of KiB, and the count of `ETAGS_MAX` alone
    let the reader's one client keep all of them until the container's limit ended the process. 160 such answers of
    512 KiB (80 MiB) leave at most the bound kept, the newest answers among them, and a 304 still answers from a kept
    body."""
    github.token()
    paths = [f"/repos/o/r/commits/{number:040x}/check-runs" for number in range(160)]
    for number, path in enumerate(paths):
        github.queue(path, answer({"check_runs": [{"output": "x" * (512 * 1024)}], "n": number}, etag=f'"{number}"'))
    for path in paths:
        run(app.rest(path))
    assert kept_bytes(app) <= KEPT_BOUND
    assert kept_bytes(app) >= KEPT_BOUND - 2 * 512 * 1024  # the bound is used, not undercut
    assert paths[-1] in [key[0] for key in app.etags]
    assert paths[0] not in [key[0] for key in app.etags]  # the oldest went first
    github.queue(paths[-1], httpx.Response(304))
    again = run(app.rest(paths[-1]))
    assert (again.cached, again.data["n"]) == (True, 159)


def test_an_answer_over_the_answer_bound_is_not_kept_and_drops_nothing(app: GitHubApp, github: GitHub) -> None:
    """An answer longer than `ETAGS_MAX_ANSWER_BYTES` is read but not kept: it pushes no kept answer out, and the
    older answer of its own address goes, so a 304 never answers with it."""
    github.token()
    kept = answer({"b": 1})
    github.queue(PULL, answer({"a": 1}, etag='"small"'))
    github.queue("/repos/o/r", kept)
    run(app.rest(PULL))
    run(app.rest("/repos/o/r"))
    large = {"files": [{"patch": "x" * (github_app.ETAGS_MAX_ANSWER_BYTES + 1)}]}
    github.queue(PULL, answer(large, etag='"large"'))
    assert run(app.rest(PULL)).data == large
    assert github.requests[-1].headers["if-none-match"] == '"small"'  # the kept answer's ETag went with the read
    assert [key[0] for key in app.etags] == ["/repos/o/r"]
    assert app.etags.bytes == len(kept.content)


def test_the_bytes_bound_drops_the_least_recently_used_and_every_cache_is_counted(
    app: GitHubApp, github: GitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A 304 makes its answer the newest, so the bytes bound drops the answers no build reads again; `kept_totals`
    counts every client's cache for the line `hub.memory`, and a cleared cache counts nothing."""
    monkeypatch.setattr(github_app, "ETAGS_MAX_BYTES", 100)
    github.token()
    size = len(answer({"v": "x" * 30}).content)
    assert 2 * size <= 100 < 3 * size
    for name in ("a", "b"):
        github.queue(f"/repos/o/{name}", answer({"v": "x" * 30}, etag=f'"{name}"'))
        run(app.rest(f"/repos/o/{name}"))
    github.queue("/repos/o/a", httpx.Response(304))
    run(app.rest("/repos/o/a"))  # `a` is the newest now
    github.queue("/repos/o/c", answer({"v": "x" * 30}, etag='"c"'))
    run(app.rest("/repos/o/c"))
    assert [key[0] for key in app.etags] == ["/repos/o/a", "/repos/o/c"]
    assert app.etags.bytes == 2 * size
    answers, kept = github_app.kept_totals()
    assert answers >= 2
    assert kept >= 2 * size
    app.etags.clear()
    assert (len(app.etags), app.etags.bytes) == (0, 0)


def test_a_304_of_an_answer_another_build_dropped_meanwhile_answers_from_the_body_it_read(
    app: GitHubApp, github: GitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The builds of a pass read at once (`hubfacts.CONCURRENT`): while one waits for its 304, another's answer drops
    the entry. Red on the old state: a `KeyError` ended the reader's pass."""
    github.token()
    github.queue(PULL, answer({"a": 1}), httpx.Response(304))
    run(app.rest(PULL))
    send = app._send

    async def dropping(*args: Any, **named: Any) -> Any:
        found = await send(*args, **named)
        app.etags.clear()
        return found

    monkeypatch.setattr(app, "_send", dropping)
    again = run(app.rest(PULL))
    assert (again.data, again.cached) == ({"a": 1}, True)
    assert not app.etags


CODE_PATHS = (
    "/repos/o/r/compare/develop...abc",
    "/repos/o/r/compare/release%2F1.2...abc",
    "/repos/o/r/pulls/7/files",
    f"/repos/o/r/commits/{'a' * 40}",
    f"/repos/o/r/git/blobs/{'b' * 40}",
)
NO_CODE_PATHS = (
    "/repos/o/r",
    "/repos/o/r/contents/.github/pr-guard.json",
    "/repos/o/r/pulls/7",
    "/repos/o/r/pulls/7/reviews",
    f"/repos/o/r/commits/{'a' * 40}/check-runs",
    f"/repos/o/r/commits/{'a' * 40}/status",
    "/repos/o/r/actions/runs",
    "/repos/o/r/compare",
)


def test_which_answers_carry_code() -> None:
    """A comparison, a pull request's files, one commit with its files and a git blob carry code (E-67); a commit's
    check runs and statuses, the pull request itself, its reviews and the configuration files the rules read do not."""
    assert [path for path in CODE_PATHS if not github_app.carries_code(path)] == []
    assert [path for path in NO_CODE_PATHS if github_app.carries_code(path)] == []


def test_a_comparison_and_a_files_list_are_never_kept(app: GitHubApp, github: GitHub) -> None:
    """Review 1 of #2101 (E-67, ADR-1468): an answer that carries code is read without an ETag and kept by no client,
    also when the caller asks to keep it (`AppRead.get` of a comparison, `items` of a pull request's files); a 304
    can then never answer from it."""
    github.token()
    read = hubfacts.AppRead(app, lambda: datetime(2026, 12, 22, tzinfo=UTC))
    compare, files = "/repos/o/r/compare/develop...abc", "/repos/o/r/pulls/7/files"
    github.queue(compare, answer({"files": [{"patch": "+x"}]}), answer({"files": [{"patch": "+y"}]}))
    github.queue(files, answer([{"filename": "a.py", "patch": "+x"}]))
    assert run(read.get(compare)) == {"files": [{"patch": "+x"}]}
    assert run(read.items(files)) == [{"filename": "a.py", "patch": "+x"}]
    assert run(app.rest(compare, keep=True)).data == {"files": [{"patch": "+y"}]}
    assert not app.etags
    assert app.etags.bytes == 0
    assert all("if-none-match" not in request.headers for request in github.requests[1:])


@pytest.mark.parametrize(
    ("response", "code"),
    [
        (refusal(404, "Not Found"), "not_found"),
        (refusal(403, "Resource not accessible by integration"), "forbidden"),
        (httpx.Response(502, text="Bad Gateway"), "unavailable"),
        (httpx.Response(304), "refused"),  # a 304 without a kept answer
        (httpx.Response(200, content=b"not json"), "invalid_answer"),
    ],
)
def test_every_refusal_of_a_rest_read(app: GitHubApp, github: GitHub, response: httpx.Response, code: str) -> None:
    github.token()
    github.queue(PULL, response)
    with pytest.raises(GitHubAppError) as error:
        run(app.rest(PULL))
    assert error.value.code == code


def test_a_rest_read_of_json_null_and_a_rate_limit(app: GitHubApp, github: GitHub) -> None:
    github.token()
    github.queue(PULL, httpx.Response(200, content=b"null"))
    assert run(app.rest(PULL)).data is None
    github.queue(PULL, refusal(429, "You have exceeded a secondary rate limit.", **{"retry-after": "30"}))
    with pytest.raises(GitHubAppError) as error:
        run(app.rest(PULL))
    assert (error.value.code, error.value.reset_at) == ("rate_limited", NOW + 30)
    with pytest.raises(GitHubAppError) as held:  # held: nothing is sent
        run(app.rest(PULL))
    assert held.value.code == "throttled"


def test_a_refused_token_is_dropped(app: GitHubApp, github: GitHub) -> None:
    github.token()
    github.queue(PULL, httpx.Response(401))
    with pytest.raises(GitHubAppError):
        run(app.rest(PULL))
    github.token()
    github.queue(PULL, answer({}))
    run(app.rest(PULL))
    assert github.paths().count("/app/installations/77/access_tokens") == 2


def test_a_rest_path_is_a_path_without_query(app: GitHubApp) -> None:
    for path in ("repos/o/r", "/repos/o/r?x=1"):
        with pytest.raises(ValueError, match="REST path"):
            run(app.rest(path))


def test_a_next_page_is_named_by_githubs_link() -> None:
    assert RestAnswer([], '<https://api.github.com/x?page=2>; rel="next"').has_next
    assert not RestAnswer([], "").has_next


def test_the_read_of_the_rule_modules(app: GitHubApp, github: GitHub) -> None:
    """Each read through an `AppRead` of its own: one instance gives an answer again within `MEMO_S`
    (`test_hubfacts_memo.py`), and each step here reads the same address with another answer, as a later pass does."""

    def pass_read() -> hubfacts.AppRead:
        return hubfacts.AppRead(app, lambda: datetime.fromtimestamp(NOW, UTC))

    github.token()
    files = "/repos/o/r/pulls/7/files"
    github.queue(files, answer([1, 2], link='<x?page=2>; rel="next"'), answer([3]))
    assert run(pass_read().items(files)) == [1, 2, 3]
    runs = "/repos/o/r/commits/a/check-runs"
    github.queue(runs, answer({"check_runs": [{"id": 1}]}))
    assert run(pass_read().items(runs, key="check_runs", params={"filter": "all"})) == [{"id": 1}]
    assert github.requests[-1].url.params["filter"] == "all"
    github.queue(files, answer([1], link='rel="next"'))
    with pytest.raises(GitHubAppError, match="invalid_answer"):  # more pages than allowed
        run(pass_read().items(files, max_pages=1))
    github.queue(files, answer({"not": "a list"}))
    with pytest.raises(GitHubAppError, match="invalid_answer"):
        run(pass_read().items(files))
    contents = "/repos/o/r/contents/.github/pr-guard.json"
    text = base64.b64encode('{"a": "ä"}'.encode()).decode()
    github.queue(contents, answer({"content": text}))
    assert run(pass_read().file("o/r", ".github/pr-guard.json", "develop")) == '{"a": "ä"}'
    assert github.requests[-1].url.params["ref"] == "develop"
    github.queue(contents, refusal(404, "Not Found"))
    assert run(pass_read().file("o/r", ".github/pr-guard.json", "develop")) is None
    # GitHub wraps the base64 in lines, so it is decoded as the device decodes it (not strictly); a padding error,
    # text that is no UTF-8, a content that is no text and an answer that is no object do not read
    broken: Any
    for broken in ({"content": 5}, {"content": "a"}, {"content": base64.b64encode(b"\xff").decode()}, []):
        github.queue(contents, answer(broken, etag=None))
        with pytest.raises(GitHubAppError, match="invalid_answer"):
            run(pass_read().file("o/r", ".github/pr-guard.json", "develop"))
    github.queue(contents, refusal(403, "Forbidden"))
    with pytest.raises(GitHubAppError, match="forbidden"):
        run(pass_read().file("o/r", ".github/pr-guard.json", "develop"))
    github.queue(PULL, answer({"n": 1}, etag=None))
    assert run(pass_read().get(PULL)) == {"n": 1}
