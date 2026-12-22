"""U-RUN-github HOT-52: GitHub's request quota - measured, used sparingly, waited for at its end.

On 2026-12-01 the `core` quota of the one GitHub account every session works through was used up within the hour
(0 of 5 000 at 19:08 UTC): 92 operations were rejected with `upstream_error`, the keeper failed 79 times. Each test
here is red on the old state: the runner counted nothing, asked GitHub again for what it already had, downloaded the
same commit again for every checkout and merge, refused a step at once when the quota was used up, and the branch
keeper polled at full cost while people waited.
"""

from __future__ import annotations

import asyncio
import io
import tarfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from agent_runner.github import archives, keeper, merge_base, ops, quota, snapshot
from agent_runner.github.client import GitHubError, GitHubSettings, RateGate, resource_of
from agent_runner.metrics import sampler, textfile
from agent_runner.operations import pipeline as pipeline_module
from agent_runner.operations import records
from agent_runner.sessions import records as session_records

from .conftest import REPO, TOKEN, GitHub
from .run10_kit import R10, run10
from .test_client import Sleeps, answering, make, mock_client
from .test_keeper import MINE, SIGNED, THEIRS, guest, item, ready
from .test_merge_base import advance, repo, root_of, world

SHA = "a" * 40


def run(body: Any) -> None:
    asyncio.run(body())


# -- the quota module ------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("method", "path", "endpoint"),
    [
        ("GET", f"/repos/octo-org/hello/git/blobs/{SHA}", "GET /repos/{r}/git/blobs/*"),
        ("GET", "/repos/octo-org/hello/pulls/7", "GET /repos/{r}/pulls/*"),
        ("PATCH", "/repos/octo-org/hello/git/refs/heads/a/b", "PATCH /repos/{r}/git/refs/heads/*/*"),
        ("GET", "/repos/octo-org/hello", "GET /repos/{r}"),
        ("POST", "/repos/octo-org/hello/issues/7/labels", "POST /repos/{r}/issues/*/labels"),
        ("DELETE", "/repos/octo-org/hello/issues/7/labels/ci", "DELETE /repos/{r}/issues/*/labels/*"),
        ("GET", "/user", "GET /user"),
        ("POST", "/graphql", "POST /graphql"),
        ("GET", "", "GET /"),
        ("GET", "/secret-name", "GET /*"),
    ],
)
def test_endpoints_keep_only_fixed_words(method: str, path: str, endpoint: str) -> None:
    assert quota.endpoint_of(method, path) == endpoint


def test_immutable_objects_are_named_by_their_sha() -> None:
    assert quota.immutable("GET", f"/repos/o/r/git/blobs/{SHA}", None)
    assert quota.immutable("GET", f"/repos/o/r/git/trees/{SHA}", {"recursive": "1"})
    assert quota.immutable("GET", f"/repos/o/r/commits/{SHA}", {})
    assert not quota.immutable("GET", "/repos/o/r/commits/main", None)
    assert not quota.immutable("GET", f"/repos/o/r/commits/{SHA}/status", None)
    assert not quota.immutable("POST", f"/repos/o/r/git/blobs/{SHA}", None)
    assert not quota.immutable("GET", f"/repos/o/r/git/blobs/{SHA}", {"page": 2})
    assert quota.token_key(None) == ""
    assert quota.token_key("t") != "t"


def test_a_budget_is_low_below_the_reserve_or_while_used_up() -> None:
    assert not quota.Budget().low(100.0)  # GitHub named nothing yet
    assert quota.Budget(blocked_until=200.0).low(100.0)
    assert not quota.Budget(blocked_until=50.0, limit=5000, remaining=4000).low(100.0)
    assert quota.Budget(limit=5000, remaining=1999, reset=200.0).low(100.0)  # the reserve is 40 % (ADR-1051)
    assert not quota.Budget(limit=5000, remaining=2000, reset=200.0).low(100.0)
    assert not quota.Budget(limit=5000, remaining=10, reset=99.0).low(100.0)  # the window has ended
    assert quota.Budget(limit=5000, remaining=10).low(100.0)
    assert not quota.Budget(limit=0, remaining=0).low(100.0)


def test_notes_keep_the_longest_wait_and_need_a_running_step() -> None:
    quota.noted(5.0)  # no step: nothing to write into
    note = quota.Note()
    token = quota.NOTE.set(note)
    try:
        quota.noted(5.0)
        quota.noted(3.0)
        assert note.seconds == 5.0
        quota.noted(9.0)
    finally:
        quota.NOTE.reset(token)
    assert note.seconds == 9.0


def test_the_meter_counts_by_type_endpoint_and_outcome_and_per_session(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(quota, "SESSIONS_KEPT", 2)
    meter = quota.Meter()
    meter.count("GET /user", "counted")  # outside any step: `other`, no session
    for session in ("s1", "s2", "s1", "s3"):
        token = quota.CALLER.set(("github.checkout", session))
        try:
            meter.count("GET /repos/{r}", "counted")
            meter.count("GET /repos/{r}", "not_modified")  # not counted for the session
        finally:
            quota.CALLER.reset(token)
    assert meter.calls == {
        ("other", "GET /user", "counted"): 1,
        ("github.checkout", "GET /repos/{r}", "counted"): 4,
        ("github.checkout", "GET /repos/{r}", "not_modified"): 4,
    }
    assert list(meter.sessions.items()) == [("s1", 2), ("s3", 1)]  # the oldest session went first


def test_the_response_cache_keeps_the_newest_within_its_bytes() -> None:
    cache = quota.ResponseCache(limit=100)
    small = quota.Cached(200, b"x" * 30, (), "e1")
    assert small.size == 30
    cache.put(("t", "a"), small)
    cache.put(("t", "b"), small)
    assert cache.get(("t", "a")) is small  # now the newest
    cache.put(("t", "c"), quota.Cached(200, b"y" * 50, (("etag", "e"),), "e"))  # 55 bytes: b goes
    assert set(cache.entries) == {("t", "a"), ("t", "c")}
    cache.put(("t", "a"), quota.Cached(200, b"z" * 10, (), None))  # replaced, not added
    assert cache.size == 65
    cache.put(("t", "huge"), quota.Cached(200, b"h" * 101, (), None))  # larger than the cache: never kept
    assert cache.get(("t", "huge")) is None
    assert cache.size == 65


def test_a_sample_leaves_out_what_github_never_named() -> None:
    meter = quota.Meter()
    meter.count("GET /user", "counted")
    named = quota.Budget(limit=5000, remaining=10, reset=1.5)
    found = quota.sample(meter, {"account:1": {"core": named, "graphql": quota.Budget()}})
    assert found.calls == (("other", "GET /user", "counted", 1),)
    assert found.budgets == (("account:1", "core", 5000, 10, 1.5),)


def test_every_record_of_one_account_shares_one_gate() -> None:
    assert ops.quota_owner({"user_id": 101}, "person") == "account:101"
    assert ops.quota_owner({"user_id": True}, "person") == "person"
    assert ops.quota_owner({}, "org") == "org"


# -- the client ------------------------------------------------------------------------------------------------------


def test_an_unchanged_answer_is_asked_again_conditionally_and_not_counted(github: GitHub) -> None:
    async def body() -> None:
        client, _ = make(github)
        async with client:
            first = await client.request("GET", f"/repos/{REPO}")
            left = client.gate.budget("core").remaining
            again = await client.request("GET", f"/repos/{REPO}")
        assert again.data == first.data
        assert again.status == 200
        assert client.gate.budget("core").remaining == left  # GitHub did not count the 304
        (_, second) = github.double.journal.records()
        assert second["headers"]["if-none-match"] == first.headers["etag"]
        assert client.meter.calls == {
            ("other", "GET /repos/{r}", "counted"): 1,
            ("other", "GET /repos/{r}", "not_modified"): 1,
        }

    run(body)


def test_an_object_named_by_its_sha_is_asked_once(github: GitHub) -> None:
    async def body() -> None:
        client, _ = make(github)
        async with client:
            sha = (await client.request("GET", f"/repos/{REPO}/commits/main")).data["sha"]
            first = await client.request("GET", f"/repos/{REPO}/git/commits/{sha}")
            first.data["tree"]["sha"] = "changed by the caller"
            again = await client.request("GET", f"/repos/{REPO}/git/commits/{sha}")
        assert again.data["tree"]["sha"] != "changed by the caller"  # every use gets its own copy
        assert github.paths().count(f"GET /repos/{REPO}/git/commits/{sha}") == 1
        assert client.meter.calls[("other", "GET /repos/{r}/git/commits/*", "cached")] == 1
        assert client.cache_key == quota.token_key(TOKEN)

    run(body)


def test_answers_without_a_token_or_an_etag_are_not_kept() -> None:
    async def body() -> None:
        transport = answering(httpx.Response(200, json={"a": 1}), httpx.Response(200, json={"a": 2}))
        async with mock_client(transport) as client:
            await client.request("GET", "/x", params={"q": "1"})
            assert (await client.request("GET", "/x", params={"q": "1"})).data == {"a": 2}
            # a next link's query is part of the address; a SHA path with a query is not taken as fixed
            blob = f"https://api.example/api/v3/repos/o/r/git/blobs/{SHA}"
            assert client._cache_key("GET", f"{blob}?page=2", None) == (
                (quota.token_key(TOKEN), f"{blob}?page=2"),
                False,
            )
            assert client._cache_key("GET", blob, None)[1] is True
            assert client._cache_key("POST", "https://api.example/api/v3/x", None) == (None, False)
            assert client._endpoint("GET", "https://api.example/api/v3/repos/o/r") == "GET /repos/{r}"
            assert client._endpoint("GET", "https://other.example/repos/o/r") == "GET /repos/{r}"
        assert "if-none-match" not in transport.seen[1].headers  # type: ignore[attr-defined]
        assert client._cache_key("GET", "https://api.example/api/v3/x", None) == (None, False)  # closed: no token

    run(body)


def test_each_resource_has_its_own_gate_and_a_refusal_is_noted(github: GitHub) -> None:
    async def body() -> None:
        gate = RateGate()
        gate.budget("graphql").blocked_until = github.clock() + 600
        client, _ = make(github, gate=gate)
        note = quota.Note()
        token = quota.NOTE.set(note)
        try:
            async with client:
                assert (await client.request("GET", f"/repos/{REPO}")).status == 200  # core is open
                with pytest.raises(GitHubError) as refused:  # a read; a write is sent once (ADR-1051)
                    await client.graphql_read("query { viewer { login } }", {})
        finally:
            quota.NOTE.reset(token)
        assert refused.value.kind == "rate_limited"
        assert note.seconds is not None
        assert 590 <= note.seconds <= 600
        assert client.low("graphql")
        assert not client.low()
        assert gate.blocked_until == 0.0
        assert (resource_of("https://api.example/graphql"), resource_of("https://api.example/search/code")) == (
            "graphql",
            "search",
        )

    run(body)


def test_a_used_up_quota_is_low_and_named_by_the_answer(github: GitHub) -> None:
    github.faults({"route": "GET /repos/{owner}/{repo}", "kind": "exhaust", "reset_in": 600, "times": 1})

    async def body() -> None:
        client, _ = make(github)
        async with client:
            await client.request("GET", f"/repos/{REPO}")
        budget = client.gate.budget("core")
        assert (budget.limit, budget.remaining) == (5000, 0)
        assert client.low()

    run(body)


def test_a_download_is_counted_and_written_through_an_awaitable(start_github: Any) -> None:
    github = start_github(public=None)

    async def body() -> None:
        client, _ = make(github)
        got: list[bytes] = []

        async def write(chunk: bytes) -> None:
            got.append(chunk)

        async with client:
            size = await client.download(f"/repos/{REPO}/tarball/main", write, max_bytes=10_000_000)
        assert size == len(b"".join(got)) > 0
        assert client.meter.calls == {("other", "GET /repos/{r}/tarball/*", "counted"): 1}

    run(body)


def test_the_settings_sample_their_meter_and_gates() -> None:
    async def body() -> None:
        settings = GitHubSettings("https://api.example", "https://web.example", None, lambda: 0.0, Sleeps())
        settings.gate("account:1").budget("core").limit = 5000
        settings.gate("account:1").budget("core").remaining = 4000
        made = settings.client(TOKEN, "account:1")
        assert made.meter is settings.meter
        assert made.cache is settings.cache
        await made.aclose()
        assert settings.sample().budgets == (("account:1", "core", 5000, 4000, None),)
        context = SimpleNamespace()
        assert sampler.github_sample(context) is None
        context.github_settings = settings
        assert sampler.github_sample(context) == settings.sample()

    run(body)


# -- kept archives ---------------------------------------------------------------------------------------------------


def context_at(root: Path) -> Any:
    return SimpleNamespace(config=SimpleNamespace(tmp_dir=root / "tmp"))


def test_an_archive_is_downloaded_once_per_token_repository_and_commit(
    start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    github = start_github(public=None)
    context = context_at(tmp_path)
    scratch = tmp_path / "tmp" / "op-1"
    scratch.mkdir(parents=True)

    async def body() -> None:
        client, _ = make(github)
        async with client:
            sha = (await client.request("GET", f"/repos/{REPO}/commits/main")).data["sha"]
            first = await archives.plain(context, client, REPO, sha, scratch / "a.tar")
            again = await archives.plain(context, client, REPO.upper(), sha, scratch / "b.tar")
            assert (first.cached, again.cached) == (False, True)
            assert again.stats == first.stats
            assert first.stats.files == 2
            assert (scratch / "a.tar").read_bytes() == (scratch / "b.tar").read_bytes()
            other, _ = make(github, token="double-other-token")
            async with other:  # another token never gets the kept file
                assert archives.name_of(other, REPO, sha) != archives.name_of(client, REPO, sha)
            with monkeypatch.context() as older:  # a kept file of the format before HOT-62 is never taken
                older.setattr(archives, "FORMAT", "")
                assert archives.name_of(client, REPO, sha) != archives.name_of(other, REPO, sha)
                former = archives.name_of(client, REPO, sha)
            assert former != archives.name_of(client, REPO, sha)
            with monkeypatch.context() as smaller:  # a kept file over the limit is refused like its download
                smaller.setattr(archives, "ARCHIVE_LIMIT", 10)
                with pytest.raises(snapshot.TooLarge):
                    await archives.plain(context, client, REPO, sha, scratch / "d.tar")
            (archives.root(context) / f"{archives.name_of(client, REPO, sha)}.tar").unlink()
            monkeypatch.setattr(archives, "CACHE_BYTES", 0)  # nothing may stay: the new file is trimmed at once
            with pytest.raises(snapshot.TooLarge):
                await archives.plain(context, client, REPO, sha, scratch / "c.tar")
        assert sum("/tarball/" in path for path in github.paths()) == 2
        assert sorted(path.name for path in archives.root(context).iterdir()) == []  # no work directory left

    run(body)


def test_trim_removes_the_least_recently_used_files(tmp_path: Path) -> None:
    import os  # noqa: PLC0415

    for name, at in (("old", 100), ("mid", 200), ("new", 300)):
        path = tmp_path / f"{name}.tar"
        path.write_bytes(b"x" * 10)
        os.utime(path, (at, at))
    (tmp_path / "other.txt").write_bytes(b"x" * 100)
    (tmp_path / "dangling.tar").symlink_to(tmp_path / "removed meanwhile")  # gone between listing and reading
    assert archives.trim(tmp_path, 20) == 1
    assert sorted(path.name for path in tmp_path.glob("*.tar")) == ["dangling.tar", "mid.tar", "new.tar"]
    assert archives.trim(tmp_path, 20) == 0
    assert not archives._take(tmp_path / "gone.tar", tmp_path / "into.tar")


def test_a_rewritten_archive_over_the_limit_is_too_large(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    packed = tmp_path / "archive.tar.gz"
    with tarfile.open(packed, "w:gz") as out:
        info = tarfile.TarInfo("top/a.txt")
        info.size = 3
        out.addfile(info, io.BytesIO(b"abc"))
    monkeypatch.setattr(archives, "ARCHIVE_LIMIT", 10)
    with pytest.raises(snapshot.TooLarge):
        archives._repack(packed, tmp_path / "plain.tar")
    assert not packed.exists()


# -- the steps of the sessions ---------------------------------------------------------------------------------------

LIMITED = {"kind": "primary_rate_limit", "reset_in": 600, "times": 1}


async def processed(r: R10, op_id: str) -> records.Operation:
    await r.ok.pipeline.process(op_id)
    return await r.ok.op(op_id)


def test_a_check_waits_for_the_quota_and_goes_on_by_itself(store_dsn: str, github: GitHub, tmp_path: Path) -> None:
    async def body(r: R10) -> None:
        sid = await r.session()
        github.faults({"route": "GET /repos/{owner}/{repo}", **LIMITED})
        op = await r.run(sid, "github.checkout", {"repo": REPO})
        assert (op.state, op.held_reason, op.held_ended_at) == ("received", "github_quota", None)
        assert op.held_until is not None
        assert op.answer is None  # no upstream_error for the session
        assert any(f"held operation_id={op.id} reason=github_quota" in line for line in r.ok.lines)
        assert not any(f"waiting operation_id={op.id}" in line for line in r.ok.lines)  # nobody is asked
        asked = len(r.journal())
        assert (await processed(r, op.id)).state == "received"  # before the reset: not even a request
        assert len(r.journal()) == asked
        github.clock.now += 601  # GitHub's window ended
        r.ok.pipeline._quota_until[op.id] = ("github_quota", 0.0, sid)  # the pipeline's clock passed the reset too
        op = await processed(r, op.id)
        assert op.state == "succeeded", op.answer
        assert op.held_ended_at is not None

    run10(store_dsn, github, tmp_path, body)


def test_a_check_held_longer_than_half_an_hour_still_runs_at_the_reset(
    store_dsn: str, github: GitHub, tmp_path: Path
) -> None:
    """ADR-798: on 2026-12-07 operations held for the quota from 21:17 were registered at the reset (21:56) and then
    expired at once as `timeout`, because the 29 min of an `accepted` operation were counted from the request."""

    async def body(r: R10) -> None:
        sid = await r.session()
        github.faults({"route": "GET /repos/{owner}/{repo}", **LIMITED})
        op = await r.run(sid, "github.checkout", {"repo": REPO})
        assert op.held_reason == "github_quota"
        async with r.ok.env.pool.connection() as conn:  # the request was 40 min ago
            await conn.execute(
                "UPDATE runner.operation SET created_at = created_at - interval '40 minutes' WHERE id = %s", (op.id,)
            )
        github.clock.now += 601
        r.ok.pipeline._quota_until[op.id] = ("github_quota", 0.0, sid)
        op = await processed(r, op.id)
        assert op.state == "succeeded", op.answer
        assert op.age > pipeline_module.ACCEPTED_EXPIRY_S

    run10(store_dsn, github, tmp_path, body)


def test_a_check_that_waits_too_long_for_the_quota_is_rejected(store_dsn: str, github: GitHub, tmp_path: Path) -> None:
    async def body(r: R10) -> None:
        sid = await r.session()
        github.faults({"route": "GET /repos/{owner}/{repo}", **LIMITED})
        op = await r.run(sid, "github.checkout", {"repo": REPO})
        assert op.held_reason == "github_quota"
        async with r.ok.env.pool.connection() as conn:
            await records.update(conn, op.id, held_until=datetime(2000, 1, 1, tzinfo=UTC))
        op = await processed(r, op.id)
        assert op.answer is not None
        assert op.answer["status"] == "rejected"
        assert op.answer["error"] == {"code": "upstream_error", "message": pipeline_module.QUOTA_TIMEOUT}

    run10(store_dsn, github, tmp_path, body)


def test_a_held_step_that_meets_the_quota_gets_the_longer_limit(store_dsn: str, github: GitHub, tmp_path: Path) -> None:
    async def body(r: R10) -> None:
        sid = await r.session()
        pipeline = r.ok.pipeline
        op_id = await r.ok.request(sid, "github.checkout", {"repo": REPO})
        soon = pipeline.now() + timedelta(seconds=60)
        async with r.ok.env.pool.connection() as conn:
            await records.update(conn, op_id, held_reason="github_connection", held_until=soon)
        op = await r.ok.op(op_id)
        async with r.ok.env.pool.connection() as conn:
            found = await session_records.get(conn, sid)
        assert found is not None
        pipeline._quota_until[op_id] = ("github_quota", pipeline.env.wall() + 600, sid)
        assert await pipeline._hold(op, found, {"code": "upstream_error"}, None) is None
        op = await r.ok.op(op_id)
        assert op.held_reason == "github_quota"
        assert op.held_until is not None
        assert op.held_until > soon + timedelta(seconds=3600)

    run10(store_dsn, github, tmp_path, body)


def test_an_executor_waits_for_the_quota_without_using_an_attempt(
    store_dsn: str, github: GitHub, tmp_path: Path
) -> None:
    async def body(r: R10) -> None:
        sid = await r.session()
        r.ok.env.clock.on_sleep = lambda seconds: setattr(github.clock, "now", github.clock.now + seconds)
        github.faults({"route": "GET /repos/{owner}/{repo}/tarball/{ref}", **LIMITED})
        op = await r.run(sid, "github.checkout", {"repo": REPO})
        assert op.state == "succeeded", op.answer
        assert op.attempt == 1
        waits = [line for line in r.ok.lines if f"quota_wait operation_id={op.id}" in line]
        assert len(waits) == 1
        assert "seconds=60" in waits[0]  # 600 s to the reset and the margin

    run10(store_dsn, github, tmp_path, body)


def test_an_executor_ends_retryable_when_the_quota_stays_used_up(
    store_dsn: str, github: GitHub, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pipeline_module, "QUOTA_HOLD_S", 5.0)

    async def body(r: R10) -> None:
        sid = await r.session()
        github.faults({"route": "GET /repos/{owner}/{repo}/tarball/{ref}", **LIMITED})
        op = await r.run(sid, "github.checkout", {"repo": REPO})
        assert op.state == "failed"
        assert op.answer is not None
        assert op.answer["error"]["code"] == "upstream_error"
        assert op.answer["error"]["retryable"] is True

    run10(store_dsn, github, tmp_path, body)


def test_a_second_checkout_of_a_commit_downloads_nothing(store_dsn: str, github: GitHub, tmp_path: Path) -> None:
    async def body(r: R10) -> None:
        first, second = await r.session(1), await r.session(2)
        for sid in (first, second):
            op = await r.run(sid, "github.checkout", {"repo": REPO})
            assert op.state == "succeeded", op.answer
            assert op.result is not None
            assert op.result["files"] == 2
        assert sum("/tarball/" in path for path in r.journal()) == 1
        assert any("cached=1" in line for line in r.ok.lines if "runner.github checkout" in line)
        assert r.scratch() == []
        assert (r.guest.work(second) / "repos" / "octo-org" / "hello" / "README.md").read_text() == "hello\nworld\n"
        meter = r.ok.env.context.github_settings.meter
        counted = {key: value for key, value in meter.calls.items() if key[2] == "counted"}
        # the second checkout: the repository was fresh (ADR-798: not even asked), the branch answered 304, the
        # archive was kept
        assert counted[("github.checkout", "GET /repos/{r}/tarball/*", "counted")] == 1
        assert meter.calls[("github.checkout", "GET /repos/{r}", "fresh")] >= 1
        assert set(meter.sessions) == {first}  # the second checkout cost the account nothing
        snap = SimpleNamespace(github=sampler.github_sample(r.ok.env.context))
        lines = textfile.render(textfile._github(snap))  # type: ignore[arg-type]
        assert 'agent_runner_github_requests_total{type="github.checkout",endpoint="GET /repos/{r}"' in lines
        assert 'agent_runner_github_session_requests_total{session="' in lines
        assert 'agent_runner_github_rate_remaining{account="account:101",resource="core"}' in lines
        assert 'agent_runner_github_rate_reset_timestamp_seconds{account="account:101",resource="core"}' in lines
        # before the daemon's first GitHub request: no samples, and a budget without a reset leaves that out
        assert textfile.render(textfile._github(SimpleNamespace(github=None))) == "\n"  # type: ignore[arg-type]
        bare = quota.Sample((), (), (("account:1", "core", 5000, 5000, None),))
        assert "reset_timestamp" not in textfile.render(textfile._github(SimpleNamespace(github=bare)))  # type: ignore[arg-type]

    run10(store_dsn, github, tmp_path, body)


def test_a_failing_candidate_does_not_stop_the_round(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agent_runner.operations.extensions import OperationFailed  # noqa: PLC0415

    github = start_github(world=world())
    files = guest(tmp_path)

    async def failing(*_args: Any) -> None:
        raise OperationFailed("timeout")

    async def body(r: R10) -> None:
        _sid, deliverer = await ready(r)
        monkeypatch.setattr(keeper, "keep", failing)
        await keeper.run_once(deliverer)
        assert any("keeper failed" in line and "error=OperationFailed" in line for line in r.ok.lines)

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


def test_a_merge_with_many_missing_contents_takes_the_kept_base_archive(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    github = start_github(world=world())
    advance(github, "main", {f"docs/{n:02d}.md": f"{n}\n" for n in range(merge_base.BLOB_READS_CHEAP + 5)})

    async def body(r: R10) -> None:
        sid = await r.session()
        assert (await r.run(sid, "github.checkout", {"repo": REPO, "ref": "feature"})).state == "succeeded"
        op = await r.run(sid, "github.merge_base", {"repo": REPO, "number": 1})
        assert op.state == "succeeded", op.answer
        assert not any("/git/blobs/" in path for path in r.journal())  # one archive instead of 25 reads
        assert any("source=archive" in line for line in r.ok.lines)
        assert (root_of(r, sid) / "docs" / "07.md").read_text() == "7\n"
        # a second session merging the same base tip downloads nothing more
        other = await r.session(2)
        assert (await r.run(other, "github.checkout", {"repo": REPO, "ref": "feature"})).state == "succeeded"
        tarballs = sum("/tarball/" in path for path in r.journal())
        op = await r.run(other, "github.merge_base", {"repo": REPO, "number": 1})
        assert op.state == "succeeded", op.answer
        assert sum("/tarball/" in path for path in r.journal()) == tarballs

    run10(store_dsn, github, tmp_path, body)


def test_more_contents_than_any_merge_reads_are_size_exceeded(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    github = start_github(world=world())
    advance(github, "main", {"docs/a.md": "a\n", "docs/b.md": "b\n"})
    monkeypatch.setattr(merge_base, "BLOB_READS_CHEAP", 0)
    monkeypatch.setattr(merge_base, "MAX_BLOB_READS", 0)
    monkeypatch.setattr(merge_base, "_archive", empty_archive)

    async def body(r: R10) -> None:
        sid = await r.session()
        assert (await r.run(sid, "github.checkout", {"repo": REPO, "ref": "feature"})).state == "succeeded"
        op = await r.run(sid, "github.merge_base", {"repo": REPO, "number": 1})
        assert op.state == "failed"
        assert op.error_code == "size_exceeded"

    run10(store_dsn, github, tmp_path, body)


# -- the branch keeper -----------------------------------------------------------------------------------------------


def test_the_keeper_leaves_a_low_quota_to_the_steps_people_wait_for(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    github = start_github(world=world(**{MINE: "mine\n"}))
    advance(github, "main", {**THEIRS, "docs/new.md": "new\n"})  # a clean base the keeper merges (ADR-497)
    files = guest(tmp_path)

    async def body(r: R10) -> None:
        sid, deliverer = await ready(r)
        budget = r.ok.env.context.github_settings.gate("account:101").budget("core")
        budget.limit, budget.remaining, budget.reset = 5000, 999, github.clock() + 3600
        with pytest.raises(keeper.Skip, match="quota_low"):
            await keeper.keep(deliverer, item(sid))
        await keeper.run_once(deliverer)
        assert any("keeper skipped" in line and "reason=quota_low" in line for line in r.ok.lines)
        assert files.prompts == []
        budget.remaining = 5000
        assert await keeper.keep(deliverer, item(sid)) == keeper.MERGED

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


def test_a_told_conflict_costs_one_free_ref_read_per_round(store_dsn: str, start_github: Any, tmp_path: Path) -> None:
    github = start_github(world=world())
    advance(github, "main", {"src/app.py": "x = 3\n"})
    files = guest(tmp_path)

    async def body(r: R10) -> None:
        sid, deliverer = await ready(r)
        assert await keeper.keep(deliverer, item(sid)) == keeper.CONFLICT
        assert await keeper.keep(deliverer, item(sid)) is None  # told: remembered with its base tip
        meter = r.ok.env.context.github_settings.meter
        before = dict(meter.calls)
        asked = len(r.journal())
        for _ in range(3):
            assert await keeper.keep(deliverer, item(sid)) is None
        assert len(r.journal()) == asked + 3  # one ref read per round
        new = {key: value - before.get(key, 0) for key, value in meter.calls.items() if value != before.get(key, 0)}
        assert new == {("keeper", "GET /repos/{r}/git/ref/heads/*", "not_modified"): 3}  # none of them counted
        assert len(files.prompts) == 1

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


def test_a_round_names_a_github_refusal(store_dsn: str, start_github: Any, tmp_path: Path) -> None:
    github = start_github(world=world())
    advance(github, "main", {"docs/new.md": "new\n"})
    files = guest(tmp_path)

    async def body(r: R10) -> None:
        _sid, deliverer = await ready(r)
        # the round's GraphQL query fails, so the REST read of the pull request (the fallback) meets the refusal
        unbatched = {"route": "POST /graphql", "kind": "error", "status": 502, "times": 1}
        github.faults(unbatched, {"route": "GET /repos/{owner}/{repo}/pulls/{number}", **LIMITED})
        await keeper.run_once(deliverer)
        refused = {"route": "GET /repos/{owner}/{repo}/pulls/{number}", "kind": "error", "status": 502, "times": 1}
        github.faults(unbatched, refused)
        github.clock.now += 601
        await keeper.run_once(deliverer)
        skipped = [line for line in r.ok.lines if "keeper skipped" in line]
        assert any("reason=rate_limited" in line for line in skipped)
        assert any("reason=github_server_error" in line for line in skipped)
        assert files.prompts == []

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


def test_the_keeper_merges_many_base_files_from_the_kept_archive(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    github = start_github(world=world(**{MINE: "mine\n"}))
    many = {f"docs/{n:02d}.md": f"{n}\n" for n in range(merge_base.BLOB_READS_CHEAP + 5)}
    advance(github, "main", {**THEIRS, **many})
    files = guest(tmp_path)

    async def body(r: R10) -> None:
        sid, deliverer = await ready(r)
        assert await keeper.keep(deliverer, item(sid)) == keeper.MERGED
        # none of the many base files is read one by one (only the few files of the migration finding are)
        objects = repo(github).objects
        docs = {e.sha for path, e in objects.files(objects.commit(repo(github).refs["refs/heads/main"]).tree).items()
                if path.startswith("docs/")}  # fmt: skip
        read = {path.rsplit("/", 1)[1] for path in r.journal() if "/git/blobs/" in path}
        assert docs
        assert not read & docs
        assert (root_of(r, sid) / "docs" / "07.md").read_text() == "7\n"
        assert repo(github).refs["refs/heads/feature"] != repo(github).refs["refs/heads/main"]

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


async def empty_archive(*args: Any, task_id: Any = None) -> Path:
    """An archive without any content (stands in for `merge_base._archive`): in the plain folder `repository` of the
    scratch directory, where the real one keeps the archive GitHub serves (ADR-776 section 2b)."""
    folder = snapshot.repository(Path(args[-1]))
    folder.mkdir(exist_ok=True)
    path = folder / "empty.tar"
    with tarfile.open(path, "w"):
        pass
    return path


def test_the_keeper_does_not_merge_what_it_cannot_read(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    github = start_github(world=world(**{MINE: "mine\n"}))
    advance(github, "main", {**THEIRS, "docs/a.md": "a\n", "docs/b.md": "b\n"})
    files = guest(tmp_path)

    async def body(r: R10) -> None:
        sid, deliverer = await ready(r)
        monkeypatch.setattr(merge_base, "BLOB_READS_CHEAP", 0)
        monkeypatch.setattr(merge_base, "MAX_BLOB_READS", 0)
        monkeypatch.setattr(merge_base, "_archive", empty_archive)
        # nothing both sides changed, but the base's new files can be read neither from an archive nor one by one
        assert await keeper.keep(deliverer, item(sid)) == keeper.BEHIND

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


def test_the_keeper_skips_a_merge_with_more_contents_than_it_reads(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    github = start_github(world=world())
    advance(github, "main", {"src/app.py": "x = 1\n# base\n"})
    files = guest(tmp_path)

    async def body(r: R10) -> None:
        sid, deliverer = await ready(r)
        monkeypatch.setattr(merge_base, "BLOB_READS_CHEAP", 0)
        monkeypatch.setattr(merge_base, "MAX_BLOB_READS", 0)
        # the common ancestor's version of the file both sides changed is in neither the workspace nor the base
        with pytest.raises(keeper.Skip, match="too_many_blobs"):
            await keeper.keep(deliverer, item(sid))

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)
