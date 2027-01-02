"""What the ETag cache of each GitHub client keeps, drops and reads again (`agent_hub.pulls.etag_figures`, ADR-2939)."""

from __future__ import annotations

import asyncio
import gc
import json
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

import httpx
import psycopg
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from agent_hub import github_access
from agent_hub.centralbuilds import jobs as builds
from agent_hub.dfx_app import reader_app
from agent_hub.dfx_app.reader_app import ReaderApp
from agent_hub.glance import check
from agent_hub.pulls import etag_figures, github_app, linked, reader, ready
from agent_hub.pulls.github_app import AppCredentials, GitHubApp, GitHubAppError, KeptAnswers, named
from agent_hub.release import overview
from agent_hub.storage import textfile
from tests.platform.hub.dfx_app.support import NOW, GitHub, provider

ONE, TWO, THREE = (f"/repos/DFXswiss/agent/issues/{number}/comments" for number in (1, 2, 3))
CONFIG = SimpleNamespace(dfx_app=None)


@pytest.fixture(autouse=True)
def fresh(monkeypatch: pytest.MonkeyPatch) -> None:
    """Counts of this test alone: those of the process go on through every test."""
    monkeypatch.setattr(etag_figures, "COUNTS", {client: etag_figures.Counts() for client in etag_figures.CLIENTS})


@pytest.fixture(scope="module")
def key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


class World:
    """One client and GitHub's answers by path; `sent` are the ETags its reads carried."""

    def __init__(self) -> None:
        self.app: GitHubApp
        self.status = 200
        self.data: Any = [{"n": 1}]
        self.sent: list[str] = []

    def read(self, path: str, *, keep: bool = True) -> None:
        asyncio.run(self.app.rest(path, keep=keep))


@pytest.fixture(params=["provider", "own"])
def world(request: pytest.FixtureRequest, key: rsa.RSAPrivateKey, monkeypatch: pytest.MonkeyPatch) -> World:
    """The two implementations of `rest`: the provider's role (production) and the client with its own App key."""
    made = World()
    if request.param == "provider":
        github = GitHub()
        original = github.handler

        def handle(sent: httpx.Request) -> httpx.Response:
            if sent.url.path.startswith("/repos/DFXswiss/agent/"):
                github.answers[("GET", sent.url.path)] = (made.status, made.data, {"etag": '"e"'})
                made.sent.append(sent.headers.get("If-None-Match", ""))
            return original(sent)

        monkeypatch.setattr(github, "handler", handle)
        made.app = ReaderApp(provider(github, key), clock=lambda: github.clock[0])
    else:

        def answer(sent: httpx.Request) -> httpx.Response:
            made.sent.append(sent.headers.get("If-None-Match", ""))
            return httpx.Response(made.status, json=made.data, headers={"etag": '"e"'})

        made.app = GitHubApp(
            AppCredentials(42, 77, key), transport=httpx.MockTransport(answer), api_url="https://api.github.test"
        )

        async def token() -> str:
            return "ghs_x"

        monkeypatch.setattr(made.app, "token", token)
    named(made.app, etag_figures.READY)
    return made


def limit(monkeypatch: pytest.MonkeyPatch, name: str, value: int) -> None:
    for module in (github_app, reader_app):
        if hasattr(module, name):
            monkeypatch.setattr(module, name, value)


def counts(client: str = etag_figures.READY) -> tuple[dict[str, int], dict[str, int]]:
    """The drops and misses of `client` by reason, without the zeros."""
    dropped, missed = etag_figures.COUNTS[client].snapshot()
    return {k: n for k, n in dropped.items() if n}, {k: n for k, n in missed.items() if n}


def test_a_read_after_a_drop_for_the_count_is_a_miss(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    limit(monkeypatch, "ETAGS_MAX", 1)
    world.read(ONE)
    world.read(TWO)
    assert counts() == ({"count": 1}, {})  # the first read of an address is no miss
    world.read(ONE)
    assert counts() == ({"count": 2}, {"count": 1})
    assert world.sent == ["", "", ""]
    world.read(ONE)  # kept again: conditional, no miss
    assert counts() == ({"count": 2}, {"count": 1})
    assert world.sent[-1] == '"e"'


def test_a_drop_for_the_bytes_is_told_apart(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    limit(monkeypatch, "ETAGS_MAX_BYTES", 15)
    world.read(ONE)
    world.read(TWO)
    world.read(ONE)
    assert counts() == ({"bytes": 2}, {"bytes": 1})


def test_an_answer_over_the_limit_of_one_is_a_drop_and_each_later_read_a_miss(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    limit(monkeypatch, "ETAGS_MAX_ANSWER_BYTES", 5)
    for _ in range(3):
        world.read(ONE)
    assert counts() == ({"answer": 3}, {"answer": 2})
    assert not world.app.etags


def test_a_read_that_never_keeps_its_answer_counts_nothing(world: World) -> None:
    for _ in range(2):
        world.read(ONE, keep=False)
        world.read("/repos/DFXswiss/agent/pulls/1/files")
    assert counts() == ({}, {})


def test_a_request_never_sent_is_no_miss(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    limit(monkeypatch, "ETAGS_MAX", 1)
    world.read(ONE)
    world.read(TWO)
    world.app.guard.hold(NOW * 2)  # the guard refuses before anything is sent
    with pytest.raises(GitHubAppError, match="throttled"):
        world.read(ONE)
    assert counts() == ({"count": 1}, {})


def test_an_answered_failure_after_a_drop_is_a_miss(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    limit(monkeypatch, "ETAGS_MAX", 1)
    world.read(ONE)
    world.read(TWO)
    world.status, world.data = 404, {"message": "Not Found"}
    with pytest.raises(GitHubAppError, match="not_found"):
        world.read(ONE)
    assert counts() == ({"count": 1}, {"count": 1})


def test_the_limits_drop_what_they_dropped_before() -> None:
    """The figures change nothing: a counted and an uncounted cache keep the same addresses in the same order."""
    counted, plain = KeptAnswers(etag_figures.OTHER), KeptAnswers()
    for number in range(40):
        for cache in (counted, plain):
            cache.keep((f"/{number % 13}", ()), ("e", number, ""), number * 7 % 31, 9, 100)
            cache.move_to_end((f"/{number % 5}", ()))
        assert list(counted.items()) == list(plain.items())
        assert counted.bytes == plain.bytes
    assert counts(etag_figures.OTHER)[0].keys() == {"count", "bytes"}


def test_an_answer_forgotten_by_its_owner_is_no_drop() -> None:
    cache = KeptAnswers(etag_figures.OTHER)
    cache.keep(("/1", ()), ("e", 1, ""), 1, 9, 9)
    cache.drop(("/1", ()))
    cache.keep(("/2", ()), ("e", 1, ""), 1, 9, 9)
    cache.clear()
    assert cache.dropped(("/1", ())) is None
    assert cache.dropped(("/2", ())) is None
    assert counts(etag_figures.OTHER) == ({}, {})


def test_the_remembered_addresses_are_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(etag_figures, "DROPPED_MAX", 2)
    dropped = etag_figures.Dropped()
    for address in ("a", "b", "a", "c"):  # dropped again, `a` is the newer one
        dropped.add(address, etag_figures.BYTES)
    assert (len(dropped), dropped.reason("a"), dropped.reason("b")) == (2, "bytes", None)


def test_a_client_made_again_goes_on_counting_and_only_the_living_caches_are_kept() -> None:
    first, second = KeptAnswers(etag_figures.OTHER), KeptAnswers(etag_figures.OTHER)
    before = github_app.kept_by_client()[etag_figures.OTHER]
    for cache in (first, second):
        cache.keep(("/1", ()), ("e", 1, ""), 10, 9, 10)
        cache.keep(("/2", ()), ("e", 1, ""), 10, 9, 10)
    assert github_app.kept_by_client()[etag_figures.OTHER] == (before[0] + 2, before[1] + 20)
    del first, cache
    gc.collect()
    assert github_app.kept_by_client()[etag_figures.OTHER] == (before[0] + 1, before[1] + 10)
    assert counts(etag_figures.OTHER) == ({"bytes": 2}, {})


def test_every_client_and_reason_has_its_line_from_zero_on() -> None:
    etag_figures.COUNTS[etag_figures.READER].drop(etag_figures.BYTES)
    etag_figures.COUNTS[etag_figures.READER].miss(etag_figures.COUNT)
    found = etag_figures.lines({etag_figures.READER: (3, 4096)})
    values = dict(line.rsplit(" ", 1) for line in found if not line.startswith("#"))
    assert len(values) == len(etag_figures.CLIENTS) * (2 + 2 * len(etag_figures.REASONS)) == 72
    assert {name: value for name, value in values.items() if value != "0"} == {
        'agent_hub_github_etag_answers{client="pulls.read"}': "3",
        'agent_hub_github_etag_bytes{client="pulls.read"}': "4096",
        'agent_hub_github_etag_dropped_total{client="pulls.read",reason="bytes"}': "1",
        'agent_hub_github_etag_misses_total{client="pulls.read",reason="count"}': "1",
    }
    assert [line for line in found if line.startswith("# TYPE")] == [
        "# TYPE agent_hub_github_etag_answers gauge",
        "# TYPE agent_hub_github_etag_bytes gauge",
        "# TYPE agent_hub_github_etag_dropped_total counter",
        "# TYPE agent_hub_github_etag_misses_total counter",
    ]


def test_the_textfile_job_writes_the_figures(writer: psycopg.Connection[Any], tmp_path: Path) -> None:
    etag_figures.COUNTS[etag_figures.READY].drop(etag_figures.BYTES)
    text = textfile.write(writer, tmp_path, NOW).read_text(encoding="utf-8")
    assert 'agent_hub_github_etag_dropped_total{client="pulls.ready",reason="bytes"} 1\n' in text
    assert 'agent_hub_github_etag_misses_total{client="pulls.ready",reason="bytes"} 0\n' in text


# --- each job names its client ---------------------------------------------------------------------------------------


@pytest.fixture
def clients(key: rsa.RSAPrivateKey, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Every job makes its client anew, from the double."""

    def made(*_args: Any, **_kwargs: Any) -> ReaderApp:
        return ReaderApp(provider(GitHub(), key))

    for name in ("client_for", "linked_client_for", "head_reader_for"):
        monkeypatch.setattr(github_access, name, made)
    monkeypatch.setattr(github_access, "scope_of", lambda _context: None)
    monkeypatch.setattr(ready._Lane, "app", None)
    monkeypatch.setitem(reader._state, "reader", None)
    monkeypatch.setitem(builds._state, "heads", None)
    monkeypatch.setattr(linked, "STATE", linked._State())
    monkeypatch.setattr(check, "STATE", type(check.STATE)())
    monkeypatch.setattr(overview, "PROCESS", type(overview.PROCESS)())
    yield
    for loop in (linked.STATE.loop, check.STATE.loop, overview.PROCESS.loop):
        loop.close()


def _outside(context: Any) -> GitHubApp | None:
    return reader.Reader(None)._outside(context)


def _outside_read(context: Any) -> GitHubApp | None:
    from agent_hub.records import outside_reading  # noqa: PLC0415 - it imports auto-merge's rules

    found = reader.reader_of(context).app
    assert found is not None
    with mock.patch.object(outside_reading, "LANE", outside_reading.Lane()):
        return outside_reading._client(context, found)


@pytest.mark.parametrize(
    ("make", "client"),
    [
        (lambda context: reader.reader_of(context).app, "pulls.read"),
        (_outside, "pulls.read.outside"),
        (_outside_read, "pulls.read.outside"),
        (lambda context: ready._client(context, reader.Reader(None)), "pulls.ready"),
        (linked.app_of, "pulls.linked"),
        (check.app_of, "glance.stages"),
        (overview.app_of, "release.overview"),
        (lambda context: builds.heads_of(context).app, "centralbuilds.loop"),
        (lambda context: builds.heads_of(context).head_app, "centralbuilds.loop.heads"),
    ],
)
def test_each_job_names_its_client(
    clients: None, monkeypatch: pytest.MonkeyPatch, make: Callable[[Any], GitHubApp | None], client: str
) -> None:
    from agent_hub.records import outside_read  # noqa: PLC0415 - it imports auto-merge's rules

    monkeypatch.setattr(outside_read, "acting_in", lambda _context: True)
    found = make(SimpleNamespace(config=CONFIG))
    assert found is not None
    assert found.etags.client == client


def test_a_client_made_after_the_key_arrived_is_named_as_well(clients: None, monkeypatch: pytest.MonkeyPatch) -> None:
    """The one App's key arrives after the start: the reader and the central builds then set the client later."""
    context: Any = SimpleNamespace(config=SimpleNamespace(dfx_app=object()))
    later = github_access.client_for
    monkeypatch.setattr(github_access, "client_for", lambda *_args, **_kwargs: None)
    assert reader.reader_of(context).app is None
    assert builds.heads_of(context).app is None
    monkeypatch.setattr(github_access, "client_for", later)
    for found, client in (
        (reader.reader_of(context).app, "pulls.read"),
        (builds.heads_of(context).app, "centralbuilds.loop"),
    ):
        assert found is not None
        assert found.etags.client == client


def test_a_client_nobody_named_counts_as_other_and_an_unknown_name_is_refused(key: rsa.RSAPrivateKey) -> None:
    app = GitHubApp(AppCredentials(42, 77, key))
    assert app.etags.client == etag_figures.OTHER
    with pytest.raises(ValueError, match="unknown client"):
        named(app, json.dumps("pulls.reed"))
    assert named(None, etag_figures.READER) is None
