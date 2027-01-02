"""The end of a measuring run (`agent_hub.measuring.publish`): its rows become one commit and one pull request, at a
stand-in for GitHub (`support.GitHub`), with a real PostgreSQL."""

from __future__ import annotations

import importlib
import math
import time
from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from itertools import pairwise
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.crypto.ids import uuid7
from agent_hub.dfx_app.pending import PENDING, SERVES, pending_of
from agent_hub.dfx_app.results import BRANCH
from agent_hub.http import maximum
from agent_hub.measuring import publish, renewal, rules, store, text, writer
from agent_hub.measuring.rows import carry
from agent_hub.pulls import lists, owner
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.measured import measured
from tests.platform.hub.measuring.support import CORE, TESTS, TIMES, GitHub, heard
from tests.platform.hub.quiet import quiet

SCRIPTS = Path(__file__).resolve().parents[4] / "scripts"
NOW = datetime(2026, 12, 27, 1, 0, tzinfo=UTC)
ORG, PERSON, DEVICE, SESSION = (UUID(uuid7()) for _ in range(4))
TEST, TIME = "test-results", "response-times"
AT, OLD = "2026-12-27T01:00:00Z", "2026-12-20T01:00:00Z"
NEWER = "2026-12-27T09:00:00Z"
SOON, LATER = "2026-12-30T00:00:00Z", "2027-01-10T00:00:00Z"
RUNS = "test,last_run,duration_seconds,cpu_cores,result,ignored_until\n"
ENDPOINTS = "endpoint,duration_ms,measured_at,ignored_until\n"
ENTRY = f"{TESTS.removesuffix('.csv')}/20261230T093856Z-e6d06af0.csv"


def ran(name: str, at: str, result: str) -> str:
    return f"{name},{at},1.5,2,{result},"


def took(name: str, at: str, milliseconds: str) -> str:
    return f"{name},{milliseconds},{at},"


def files(**results: str) -> dict[str, str]:
    """Develop's two lists, with the result of each test run and three endpoints."""
    tests = "".join(ran(name, OLD, result) + "\n" for name, result in results.items())
    times = "".join(
        took(name, OLD, ms) + "\n" for name, ms in (("GET /a", "10.0"), ("GET /b", "20.0"), ("GET /p", "664.0"))
    )
    return {TESTS: RUNS + tests, TIMES: ENDPOINTS + times}


class Scene:
    def __init__(self, connection: psycopg.Connection[Any], pool: Any, github: GitHub) -> None:
        self.connection, self.github, self.now = connection, github, NOW
        self.repo = UUID(uuid7())
        config = SimpleNamespace(features=SimpleNamespace(environment="prd"))
        self.context = SimpleNamespace(pool=pool, clock=lambda: self.now, config=config)
        connection.execute(
            "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at) VALUES (%s, %s, %s, %s)",
            (self.repo, ORG, CORE, NOW),
        )
        connection.execute(
            "INSERT INTO hub.core_list (org_id, repo_id, branch, list, path, seen_sha, seen_at, blob_sha, written_at)"
            " VALUES (%s, %s, 'develop', %s, %s, %s, %s, %s, %s)",
            (ORG, self.repo, TIME, TIMES, "e" * 40, NOW, "e" * 40, NOW),
        )
        connection.execute(
            "INSERT INTO hub.core_list_row (org_id, repo_id, branch, list, entry, state, at, duration)"
            " VALUES (%s, %s, 'develop', %s, 'GET /p', 'run', %s, 664)",
            (ORG, self.repo, TIME, NOW),
        )

    def reads(self) -> None:
        """The hub reads the files of both lists as develop has them now, so its rows are of them."""
        place = TESTS.rpartition("/")[0]
        found = self.github.request(
            "GET", f"/repos/{CORE}/contents/{place}", params={"ref": self.github.refs["develop"]}
        )
        named = {one["path"]: one["sha"] for one in found.data}
        for path in (TESTS, TIMES):
            production = named.get(f"{place}/production-values.csv") if path == TIMES else None
            read = lists.identity(named[path], named.get(path.removesuffix(".csv")), production)
            assert read is not None
            self.connection.execute(
                "UPDATE hub.core_list SET blob_sha = %s WHERE repo_id = %s AND path = %s",
                (lists.mark(read), self.repo, path),
            )

    def develop(self, entry: str, answer: str, until: str, at: str = OLD) -> None:
        """What develop's list of test runs says of a row with its entries."""
        self.connection.execute(
            "INSERT INTO hub.core_list (org_id, repo_id, branch, list, path, seen_sha, seen_at, blob_sha, written_at)"
            " VALUES (%s, %s, 'develop', %s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING",
            (ORG, self.repo, TEST, TESTS, "d" * 40, NOW, "d" * 40, NOW),
        )
        self.connection.execute(
            "INSERT INTO hub.core_list_row (org_id, repo_id, branch, list, entry, state, at, result, ignored_until)"
            " VALUES (%s, %s, 'develop', %s, %s, 'run', %s, %s, %s)",
            (ORG, self.repo, TEST, entry, at, answer, until or None),
        )

    def run(
        self,
        *results: tuple[store.Report, str | None, str | None],
        open_rows: Sequence[str] = (),
        renews: bool = False,
    ) -> UUID:
        """A run with these results, each with the line it changed in its list, up to the wait for its pull request;
        `open_rows` are test runs its VM did not finish, and `renews` a run of rows that were about to be too old."""
        self.now += timedelta(hours=1)
        rows = [(report.list, report.entry) for report, _was, _becomes in results]
        cause: dict[str, Any] = {"night": date(2026, 12, 27)} if self.now.hour == 2 else {"person": PERSON}
        cause = {} if renews else cause
        begun = store.start(
            self.connection,
            org_id=ORG,
            repo_id=self.repo,
            head="a" * 40,
            lists=["d" * 40, "e" * 40],
            now=self.now,
            **cause,
        )
        planned = store.Planned(rules.TEST, 2, 9, (*rows, *((TEST, entry) for entry in open_rows)))
        assert store.planned(self.connection, begun.run_id, [planned], self.now)
        assert store.finished(self.connection, self._vm(), [report for report, _was, _becomes in results], self.now)
        store.settle(self.connection, self.now)
        changes = [
            store.Change(report.list, report.entry, was, becomes)
            for report, was, becomes in results
            if was is not None and becomes is not None
        ]
        assert store.finished(self.connection, self._vm(), [], self.now, changes)
        store.settle(self.connection, self.now)
        return begun.run_id

    def _vm(self) -> store.Placement:
        [job] = store.waiting(self.connection, 5)
        placed = store.place(self.connection, job.id, DEVICE, self.now, SESSION)
        assert placed is not None
        assert store.claim(self.connection, placed, UUID(uuid7()), self.now) == "first"
        return placed

    def publish(self) -> int:
        return publish.publish_waiting(self.context)

    def pull(self, mergeable: str = "conflict") -> None:
        """The hub reads the open pull request of the branch, with what GitHub says of its merge."""
        head = self.github.refs[BRANCH]
        self.connection.execute(
            "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
            " created_at, updated_at, class, counted, merge_ready, release, read_at, written_by, mergeable,"
            " mergeable_current, mergeable_head_sha)"
            " VALUES (%s, %s, %s, 7, 'a run', 'app', false, 'open', 'develop', %s, %s, %s, %s, 'waiting', true, false,"
            " false, %s, 'reconcile', %s, true, %s)"
            " ON CONFLICT (repo_id, number) DO UPDATE SET head_sha = EXCLUDED.head_sha,"
            " mergeable = EXCLUDED.mergeable, mergeable_head_sha = EXCLUDED.mergeable_head_sha",
            (UUID(uuid7()), ORG, self.repo, BRANCH, head, NOW, NOW, NOW, mergeable, head),
        )

    def renewed(self) -> str:
        """Somebody renews the row `red` on develop."""
        lines = [ran("red", NEWER, "pass"), ran("green", OLD, "fail"), ran("open", OLD, "pass"), ""]
        return self.github.develop({**files(), TESTS: RUNS + "\n".join(lines)})

    def state(self, run: UUID) -> Any:
        return self.connection.execute(
            "SELECT state, reason, number, commit_sha FROM hub.measuring_run WHERE id = %s", (run,)
        ).fetchone()

    def refresh(self, run: UUID) -> Any:
        """The head the newest commit of the run follows, and the head of develop of a text that is still open."""
        return self.connection.execute(
            "SELECT follows_sha, text_base FROM hub.measuring_run WHERE id = %s", (run,)
        ).fetchone()

    def text(self, run: UUID) -> Any:
        """The commit of the text the run keeps until it was sent once more, and that text."""
        return self.connection.execute(
            "SELECT text_sha, open_text FROM hub.measuring_run WHERE id = %s", (run,)
        ).fetchone()

    def left(self, run: UUID) -> Any:
        """The rows the commit of the run does not hold, as the run keeps them."""
        [found] = self.connection.execute("SELECT left_out FROM hub.measuring_run WHERE id = %s", (run,)).fetchall()
        return found[0]

    def carried(self, *rows: tuple[str, str]) -> dict[tuple[str, str], int | None]:
        """Those of the rows an open pull request of a run holds."""
        since, merged = self.now - timedelta(hours=72), self.now - timedelta(hours=6)
        return publish.carried(self.connection, ORG, self.repo, rows, since=since, merged=merged)

    def body(self) -> list[str]:
        [pull] = self.github.pulls
        return str(pull["body"]).split("\n")


@pytest.fixture
def scene(writer: psycopg.Connection[Any], hub_pool: Any, monkeypatch: pytest.MonkeyPatch) -> Scene:
    github = GitHub(files(red="pass", green="fail", open="pass"))
    monkeypatch.setattr("agent_hub.measuring.writer.WRITER", [github])
    made = Scene(writer, hub_pool, github)
    # as the provider of the hub asks (`dfx_app.shared.build`), at the time of the scene
    github.pending = pending_of(hub_pool, clock=lambda: made.now)
    return made


def result(name: str, verdict: str, was: str) -> tuple[store.Report, str, str]:
    return store.Report(TEST, name, "a line", verdict), ran(name, OLD, was), ran(name, AT, verdict)


def duration(name: str, was: str, now: str, verdict: str) -> tuple[store.Report, str, str]:
    return store.Report(TIME, name, "a line", verdict, float(now)), took(name, OLD, was), took(name, AT, now)


KEPT = (store.Report(TIME, "GET /p", "a line", "pass", 12.0), None, None)
SLOW = (store.Report(TIME, "GET /p", "a line", "fail", 650.0), None, None)


def test_a_run_ends_with_its_pull_request(scene: Scene) -> None:
    run = scene.run(
        result("red", "fail", "pass"),
        result("green", "pass", "fail"),
        duration("GET /a", "10.0", "11.0", "pass"),
        duration("GET /b", "20.0", "630.0", "fail"),
        KEPT,
        open_rows=["open"],
    )
    assert scene.publish() == 1
    assert scene.state(run) == ("done", None, 7, scene.github.refs[BRANCH])
    assert scene.github.branch().files == {
        TESTS: RUNS + "\n".join([ran("red", AT, "fail"), ran("green", AT, "pass"), ran("open", OLD, "pass"), ""]),
        TIMES: ENDPOINTS
        + "\n".join([took("GET /a", AT, "11.0"), took("GET /b", AT, "630.0"), took("GET /p", OLD, "664.0"), ""]),
    }
    assert scene.github.pulls[0]["title"] == "aaaaaaaa - Nightly measuring run of develop of 2026-12-27"
    body = scene.body()
    for line in (
        "- Test runs: 1 green, 1 red",
        "- Endpoints and pages: 1 within their maximum, 1 over it",
        "**From good to bad: 2**",
        "| `GET /b` | 630.0 ms |",
        "**Slow value kept: 1**",
        "| `GET /p` | kept 664.0 ms, test VM 12.0 ms |",
        "**Not finished: 1**",
        "| `open` |",
    ):
        assert line in body
    assert scene.publish() == 0  # it has ended


def test_a_line_of_a_list_with_the_maxima_is_carried_with_them(scene: Scene) -> None:
    """The maximum and its reason stay as the repository's script wrote them."""
    header = ENDPOINTS.replace("\n", ",max_ms,max_reason\n")
    fast, slow = '900,"It waits, long."', "500,"
    was = [f"{took('GET /a', OLD, '10.0')},{fast}", f"{took('GET /b', OLD, '20.0')},{slow}"]
    becomes = [f"{took('GET /a', AT, '11.0')},{fast}", f"{took('GET /b', AT, '130.0')},{slow}"]
    other = f"{took('GET /p', OLD, '164.0')},{slow}"
    scene.github.develop({**files(), TIMES: header + "\n".join([*was, other, ""])})
    run = scene.run(
        (store.Report(TIME, "GET /a", "a line", "pass", 11.0), was[0], becomes[0]),
        (store.Report(TIME, "GET /b", "a line", "pass", 130.0), was[1], becomes[1]),
    )
    assert scene.publish() == 1
    assert scene.state(run)[0] == "done"
    assert scene.github.branch().files[TIMES] == header + "\n".join([*becomes, other, ""])
    assert "- Not finished: 0" in scene.body()


REASONED = ',900,"It waits, long."'


@pytest.mark.parametrize(
    ("was", "becomes", "sound"),
    [
        (REASONED, REASONED, True),
        (",900,It waits.", ',"900",It waits.', False),  # the same values, but some scripts read no maximum in quotes
        (",900,It waits.", ',900,"It waits."', False),
        (",,", ',"",', False),
        ("", ',"",', False),
        (",500,", ",500,", True),
        (REASONED, ',9000,"It waits, long."', False),
        (REASONED, ',900,"It waits, longer."', False),
        (REASONED, ",900,", False),
        (REASONED, ",,", False),
        (REASONED, "", False),  # six columns become four
        (",,", "", False),
        ("", "", True),  # a row without a maximum
        ("", ",,", True),
        (",,", ",,", True),
        ("", ",500,", False),
        (",,", ",500,", False),
        (",,", REASONED, False),
    ],
)
def test_a_line_that_changes_the_maximum_a_person_set_is_not_sound(was: str, becomes: str, sound: bool) -> None:
    """The measurement is the one the VM reported in every case, and the value of production a row takes back is over
    every maximum a sound line names here."""
    change = store.Change(TIME, "x", took("x", OLD, "10.0") + was, took("x", AT, "11.0") + becomes)
    assert publish.sound(change, "pass", 11.0) == sound
    back = store.Change(TIME, "x", took("x", "0", "0") + was, took("x", REAL, "953.4") + becomes)
    assert publish.sound(back, "pass", 20.0, None, NOW + timedelta(hours=1)) == sound


@pytest.mark.parametrize("end", ["\r", "\n", "\r\n", "\x0b", "\x0c", "\x1c", "\x85", "\u2028", "\x00"])
@pytest.mark.parametrize("place", ["before", "within", "after"])
def test_a_line_with_the_end_of_a_record_in_it_brings_no_maximum(end: str, place: str) -> None:
    """Before the row it makes an empty first record, which has no maximum to compare."""

    def put(line: str) -> str:
        return {"before": end + line, "within": line.replace(",", f",{end}", 1), "after": line + end}[place]

    for was, becomes in (("", REASONED), (REASONED, ',9000,"It waits, long."'), (REASONED, REASONED)):
        old, new = took("x", OLD, "10.0") + was, took("x", AT, "11.0") + becomes
        for change in (store.Change(TIME, "x", put(old), put(new)), store.Change(TIME, "x", old, put(new))):
            assert not rules.replaces(change.was, change.becomes)  # the hub does not keep it
            assert not publish.sound(change, "pass", 11.0)  # nor take one an earlier version kept


@pytest.mark.parametrize("becomes", ["", '"x"y,11.0,', '"x,11.0,'])
def test_a_line_without_a_readable_record_is_not_sound(becomes: str) -> None:
    good = took("x", OLD, "10.0")
    assert not publish.sound(store.Change(TIME, "x", good, becomes), "pass", 11.0)
    assert not publish.sound(store.Change(TIME, "x", becomes, good), "pass", 10.0)


def test_a_row_the_list_does_not_take_is_not_finished_and_not_entered() -> None:
    """A line in order whose maximum may not stand there; also one an earlier run of the pull request brought."""
    run = publish.Run(UUID(uuid7()), ORG, ORG, CORE, "a" * 40, False, NOW, NOW)
    rows = [
        (TIME, name, "pass", 11.0, took(name, "0", "0"), took(name, AT, "11.0"), True, *[None] * 8)
        for name in ("GET /in", "GET /out")
    ]
    said = publish.facts(run, rows, 0, {(TIME, "GET /out"): "", (TIME, "GET /earlier"): ""})
    assert (said.fast, [row.entry for row in said.unfinished]) == (1, ["GET /out", "GET /earlier"])
    body = text.body(said, []).split("\n")
    for line in (
        "- Endpoints and pages: 1 within their maximum, 0 over it",
        "**Not finished: 2**",
        "| `GET /out` |",
        "| `GET /earlier` |",
    ):
        assert line in body
    assert not any("Newer on develop" in line for line in body)


def test_a_new_row_with_a_higher_maximum_or_none_stays_out_and_is_not_finished(scene: Scene) -> None:
    header = ENDPOINTS.replace("\n", ",max_ms,max_reason\n")
    held = took("GET /a", OLD, "10.0") + ",500,"
    folder = TIMES.removesuffix(".csv")
    scene.github.develop({**files(), TIMES: f"{header}{held}\n", f"{folder}/README.md": "What these files are."})
    lines = {
        name: (took(name, "0", "0") + maximum, took(name, AT, "11.0") + maximum)
        for name, maximum in (("GET /in", ",500,"), ("GET /none", ",,"), ("GET /out", ",501,"))
    }
    scene.run(*((store.Report(TIME, name, "a line", "pass", 11.0), *pair) for name, pair in lines.items()))
    assert scene.publish() == 1
    assert scene.github.branch().files[TIMES] == f"{header}{held}\n{lines['GET /in'][1]}\n"
    body = scene.body()
    assert "- Endpoints and pages: 1 within their maximum, 0 over it" in body
    assert {"**Not finished: 2**", "| `GET /none` |", "| `GET /out` |"} <= set(body)
    assert not any("Newer on develop" in line for line in body)


def torn(line: str) -> str:
    """The line with a quote nobody closed, which no program reads as one record."""
    return f'"{line}'


def test_a_row_a_line_nobody_can_read_holds_back_is_not_finished_and_says_why(scene: Scene) -> None:
    """Its line on develop needs repair, and a reader learns so. Nobody renewed it, and it is not counted."""
    lists_now = files(red="pass", green="fail")
    lists_now[TESTS] = lists_now[TESTS].replace(ran("red", OLD, "pass"), torn(ran("red", OLD, "pass")))
    scene.github.develop(lists_now)
    scene.run(result("red", "fail", "pass"), result("green", "pass", "fail"))
    assert scene.publish() == 1
    held, green = torn(ran("red", OLD, "pass")), ran("green", AT, "pass")
    assert scene.github.branch().files[TESTS] == f"{RUNS}{held}\n{green}\n"
    body = scene.body()
    assert {
        "- Test runs: 1 green, 0 red",
        "**Not finished: 1**",
        "| Row | Why |",
        f"| `red` | {text.UNREADABLE} |",
    } <= set(body)
    assert not any("Newer on develop" in line or "From good to bad" in line for line in body)


MAXIMA = ENDPOINTS.replace("\n", ",max_ms,max_reason")


@pytest.mark.parametrize("end", ["\n", "\r\n"], ids=["LF", "CRLF"])
@pytest.mark.parametrize(
    ("header", "fixed", "known"),
    [
        (ENDPOINTS.strip(), "", True),
        (MAXIMA, ",500,", True),
        ("<<<<<<< HEAD", "", False),
        ("endpoint,duration_ms", "", False),
        (MAXIMA.replace("max_ms,max_reason", "max_reason,max_ms"), ",500,", False),
        (f'"{MAXIMA}', ",500,", False),
    ],
    ids=["four columns", "six columns", "conflict", "two columns", "other order", "quote"],
)
def test_only_below_a_header_of_the_list_its_rows_are_entered(
    scene: Scene, header: str, fixed: str, known: bool, end: str
) -> None:
    """Below another one each row is named as not finished with the reason, a new one as well as one that stands
    there."""
    was = [took("GET /a", OLD, "10.0") + fixed, took("GET /new", "0", "0") + fixed]
    becomes = [took("GET /a", AT, "11.0") + fixed, took("GET /new", AT, "11.0") + fixed]
    folder = TIMES.removesuffix(".csv")
    held = end.join([header, was[0], ""])
    scene.github.develop({**files(red="pass"), TIMES: held, f"{folder}/README.md": "What these files are."})
    scene.run(
        result("red", "fail", "pass"),
        *(
            (store.Report(TIME, name, "a line", "pass", 11.0), old, new)
            for name, old, new in zip(("GET /a", "GET /new"), was, becomes, strict=True)
        ),
    )
    assert scene.publish() == 1
    assert scene.github.branch().files[TIMES] == (end.join([header, *becomes, ""]) if known else held)
    body = scene.body()
    assert f"- Endpoints and pages: {2 if known else 0} within their maximum, 0 over it" in body
    named = {line for line in body if text.UNREADABLE in line}
    assert named == (set() if known else {f"| `{name}` | {text.UNREADABLE} |" for name in ("GET /a", "GET /new")})
    assert ("**Not finished: 2**" in body) != known
    assert not any("Newer on develop" in line for line in body)


@pytest.mark.parametrize("end", ["\n", "\r\n"], ids=["LF", "CRLF"])
def test_new_columns_on_develop_make_no_row_newer(scene: Scene, end: str) -> None:
    """Another change gave every line its maximum while the run went on; only the row somebody renewed stays."""
    names = ("GET /a", "GET /b", "GET /c")
    was, becomes = ([took(name, at, ms) for name in names] for at, ms in ((OLD, "10.0"), (AT, "11.0")))
    fixed = [",500,", ',900,"It waits, long."', ",500,"]
    renewed = took("GET /c", NEWER, "12.0") + fixed[2]
    held = [was[0] + fixed[0], was[1] + fixed[1], renewed]
    tests = end.join([RUNS.strip(), ran("red", OLD, "pass") + SOON, ran("green", NEWER, "pass"), ""])
    scene.github.develop({TIMES: end.join([MAXIMA, *held, ""]), TESTS: tests})
    scene.run(
        result("red", "fail", "pass"),
        result("green", "pass", "fail"),
        *(
            (store.Report(TIME, name, "a line", "pass", 11.0), old, new)
            for name, old, new in zip(names, was, becomes, strict=True)
        ),
    )
    assert scene.publish() == 1
    assert scene.github.branch().files == {
        TIMES: end.join([MAXIMA, becomes[0] + fixed[0], becomes[1] + fixed[1], renewed, ""]),
        TESTS: end.join([RUNS.strip(), ran("red", AT, "fail") + SOON, ran("green", NEWER, "pass"), ""]),
    }
    body = scene.body()
    assert {"**Newer on develop: 2**", "| `GET /c` |", "| `green` |", "- Not finished: 0"} <= set(body)
    # only what the commit holds counts
    assert {"- Test runs: 0 green, 1 red", "- Endpoints and pages: 2 within their maximum, 0 over it"} <= set(body)


@pytest.mark.parametrize("open_rows", [[], ["red"]])
def test_a_row_that_is_newer_on_develop_counts_in_no_total(scene: Scene, open_rows: list[str]) -> None:
    """Neither one of this run nor one of an earlier run of the pull request; a row this run did not finish is named as
    such all the same."""
    scene.run(result("red", "fail", "pass"), result("open", "pass", "pass"))
    assert scene.publish() == 1
    tests = [ran("red", NEWER, "pass"), ran("green", NEWER, "pass"), ran("open", OLD, "pass"), ""]
    scene.github.develop({**files(), TESTS: RUNS + "\n".join(tests)})
    run = scene.run(result("green", "pass", "fail"), duration("GET /a", "10.0", "11.0", "pass"), open_rows=open_rows)
    assert scene.publish() == 1
    assert {
        "- Test runs: 0 green, 0 red",
        "- Endpoints and pages: 1 within their maximum, 0 over it",
        "- Rows of earlier runs in this pull request that this run did not renew: 1",
        "**Newer on develop: 2**",
        "| `green` |",
        "| `red` |",
        "**Not finished: 1**" if open_rows else "- Not finished: 0",
    } <= set(scene.body())
    assert scene.left(run) == {TEST: ["green", "red"]}


@pytest.mark.parametrize("open_rows", [[], ["red"]])
def test_a_row_of_an_earlier_run_such_a_line_holds_back_is_not_finished_either(
    scene: Scene, open_rows: list[str]
) -> None:
    """Whether the newest run had the row and did not finish it, or did not have it at all."""
    scene.run(result("red", "fail", "pass"))
    assert scene.publish() == 1
    lists_now = files(red="pass", green="fail")
    lists_now[TESTS] = lists_now[TESTS].replace(ran("red", OLD, "pass"), torn(ran("red", OLD, "pass")))
    scene.github.develop(lists_now)
    scene.run(result("green", "pass", "fail"), open_rows=open_rows)
    assert scene.publish() == 1
    body = scene.body()
    assert {"**Not finished: 1**", f"| `red` | {text.UNREADABLE} |"} <= set(body)
    assert "- Rows of earlier runs in this pull request that this run did not renew: 0" in body
    assert not any("Newer on develop" in line for line in body)


def test_a_row_that_left_the_list_is_not_finished_and_says_so(scene: Scene) -> None:
    """Nobody renewed it on develop, and it is not counted as entered."""
    scene.github.develop(files(green="fail"))
    scene.run(result("red", "fail", "pass"), result("green", "pass", "fail"))
    assert scene.publish() == 1
    assert scene.github.branch().files[TESTS] == f"{RUNS}{ran('green', AT, 'pass')}\n"
    body = scene.body()
    assert {"- Test runs: 1 green, 0 red", "**Not finished: 1**", f"| `red` | {text.GONE} |"} <= set(body)
    assert not any("Newer on develop" in line or "From good to bad" in line for line in body)


@pytest.mark.parametrize("current", [True, False], ids=["current", "moved"])
def test_a_row_an_entry_took_out_of_the_list_is_not_finished_and_says_so(scene: Scene, current: bool) -> None:
    """Its line may still stand in the file. Until the hub has read develop's files of now the line enters, with the
    time of its run because it takes the place of a good one, and the entry keeps the row gone."""
    lists_now = {**files(red="pass", green="fail"), ENTRY: "a mark"}
    scene.github.develop(lists_now)
    scene.develop("red", "pass", "")
    scene.develop("green", "fail", "")
    scene.connection.execute("UPDATE hub.core_list_row SET gone_at = %s WHERE entry = 'red'", (NOW,))
    scene.reads()
    if not current:
        scene.github.develop({**lists_now, ENTRY.replace("e6d06af0", "00000000"): "another mark"})
    run = scene.run(result("red", "fail", "pass"), result("green", "pass", "fail"))
    assert scene.publish() == 1
    lines = ran("red", OLD, "pass") if current else ran("red", AT, "fail") + AT, ran("green", AT, "pass")
    assert scene.github.branch().files[TESTS] == RUNS + "\n".join([*lines, ""])
    body = scene.body()
    assert (f"| `red` | {text.GONE} |" in body, "**Not finished: 1**" in body) == (current, current)
    assert f"- Test runs: 1 green, {0 if current else 1} red" in body
    assert not any("Newer on develop" in line for line in body)
    assert scene.left(run) == ({TEST: ["red"]} if current else {})


@pytest.mark.parametrize("case", ["unreadable", "gone", "unsound"])
def test_a_run_none_of_whose_lines_can_be_entered_has_nothing_to_propose(scene: Scene, case: str) -> None:
    """Each line of develop needs repair or is gone, or none the VM brought says what it measured."""
    if case != "unsound":
        held = f"{torn(ran('red', OLD, 'pass'))}\n" if case == "unreadable" else ""
        scene.github.develop({**files(), TESTS: f"{RUNS}{held}"})
        run = scene.run(result("red", "fail", "pass"))
    else:
        was, becomes = ran("red", OLD, "pass"), ran("red", AT, "pass")
        run = scene.run((store.Report(TEST, "red", "a line", "fail"), was, becomes))
    assert scene.publish() == 1
    assert scene.state(run) == ("failed", writer.NOTHING_CHANGED, None, None)
    assert scene.github.pulls == []


def test_a_line_that_changes_a_maximum_stays_out_and_its_row_is_not_finished(scene: Scene) -> None:
    header = ENDPOINTS.replace("\n", ",max_ms,max_reason\n")
    was = [took(name, OLD, "10.0") + REASONED for name in ("GET /a", "GET /b", "GET /c")]
    kept, raised, dropped = (took(name, AT, "11.0") for name in ("GET /a", "GET /b", "GET /c"))
    becomes = [kept + REASONED, raised + REASONED.replace("900", "9000"), dropped]
    scene.github.develop({**files(), TIMES: header + "\n".join([*was, ""])})
    scene.run(
        *(
            (store.Report(TIME, line.split(",")[0], "a line", "pass", 11.0), line, new)
            for line, new in zip(was, becomes, strict=True)
        )
    )
    assert scene.publish() == 1
    assert scene.github.branch().files[TIMES] == header + "\n".join([becomes[0], *was[1:], ""])
    assert {"**Not finished: 2**", "| `GET /b` |", "| `GET /c` |"} <= set(scene.body())


def test_an_entered_response_time_counts_by_its_duration_whatever_its_verdict_says(scene: Scene) -> None:
    scene.run(duration("GET /a", "10.0", "630.0", "pass"), duration("GET /b", "20.0", "11.0", "fail"))
    assert scene.publish() == 1
    expected = ("- Endpoints and pages: 1 within their maximum, 1 over it", "**From good to bad: 1**")
    assert {*expected, "| `GET /a` | 630.0 ms |"} <= set(scene.body())
    assert not any("`GET /b`" in line for line in scene.body())


def test_a_value_over_its_maximum_that_is_faster_than_production_is_named_as_kept(scene: Scene) -> None:
    scene.run(result("red", "fail", "pass"), SLOW)
    assert scene.publish() == 1
    assert "| `GET /p` | kept 664.0 ms, test VM 650.0 ms |" in scene.body()


def test_a_value_is_judged_by_the_maximum_of_its_own_row() -> None:
    """Of a row that names none by the default, also for an endpoint this hub has another maximum for."""
    row = lists.Row("GET /a", lists.RUN, duration=700.0)
    assert not publish._good(row)
    assert publish._good(replace(row, maximum=900.0))
    assert not publish._good(replace(row, maximum=699.9))
    assert not publish._good(replace(row, entry="POST /v1/me/host/poll"))
    assert publish._good(replace(row, duration=maximum.DEFAULT_MS))


@pytest.mark.parametrize(
    ("now", "named", "value", "kept"),
    [
        ("500,", "500,", "653.4", True),
        ("900,It waits.", "500,", "653.4", False),
        ("500,", "10,", "20.0", False),
    ],
)
def test_a_value_of_production_enters_only_over_the_maximum_of_its_line(
    scene: Scene, now: str, named: str, value: str, kept: bool
) -> None:
    """The maximum beside the line on develop decides, whatever the VM names."""
    was, back = took("GET /n", "0", "0"), took("GET /n", REAL, value)
    scene.github.develop({**files(red="pass"), TIMES: f"{MAXIMA}\n{was},{now}\n"})
    report = store.Report(TIME, "GET /n", "a line", "pass", 12.0)
    scene.run(result("red", "pass", "pass"), (report, f"{was},{named}", f"{back},{named}"))
    assert scene.publish() == 1
    assert scene.github.branch().files[TIMES] == f"{MAXIMA}\n{back if kept else was},{now}\n"
    body = scene.body()
    assert ("**Slow value kept: 1**" in body, "**Not finished: 1**" in body) == (kept, not kept)
    assert "- Endpoints and pages: 0 within their maximum, 0 over it" in body


@pytest.mark.parametrize(
    ("now", "named", "value", "verdict", "enters"),
    [
        ("500,", "500,", "20.0", "pass", True),
        ("500,", "500,", "630.0", "fail", True),
        ("500,", "10,", "20.0", "fail", False),
        ("500,", "1,x", "300.0", "fail", False),
        ("500,", "900,It waits.", "630.0", "pass", False),
        ("900,It waits.", "500,", "630.0", "fail", False),
        ("900,It waits.", "500,", "20.0", "pass", True),  # the verdict holds by both
    ],
)
def test_a_verdict_without_a_duration_holds_by_the_maximum_of_the_line_it_enters(
    scene: Scene, now: str, named: str, value: str, *, verdict: str, enters: bool
) -> None:
    was, becomes = took("GET /a", OLD, "50.0"), took("GET /a", AT, value)
    scene.github.develop({**files(red="pass"), TIMES: f"{MAXIMA}\n{was},{now}\n"})
    report = store.Report(TIME, "GET /a", "a line", verdict)
    scene.run(result("red", "pass", "pass"), (report, f"{was},{named}", f"{becomes},{named}"))
    assert scene.publish() == 1
    assert scene.github.branch().files[TIMES] == f"{MAXIMA}\n{becomes if enters else was},{now}\n"
    assert ("**Not finished: 1**" in scene.body()) != enters


@pytest.mark.parametrize("end", ["\n", "\r\n"], ids=["LF", "CRLF"])
def test_the_header_of_a_list_is_no_row_of_a_test_of_its_name(scene: Scene, end: str) -> None:
    head, held = RUNS.strip(), ran("test", OLD, "fail")
    scene.github.develop({**files(), TESTS: end.join([head, ran("red", OLD, "pass"), held, ""])})
    passed = ran("test", AT, "pass")
    scene.run(result("red", "pass", "pass"), (store.Report(TEST, "test", "a line", "pass"), head, passed))
    assert scene.publish() == 1
    assert scene.github.branch().files[TESTS] == end.join([head, ran("red", AT, "pass"), held, ""])
    assert {"**Not finished: 1**", "| `test` |"} <= set(scene.body())
    # its own line is replaced like any other
    scene.run((store.Report(TEST, "test", "a line", "pass"), held, passed))
    assert scene.publish() == 1
    assert scene.github.branch().files[TESTS] == end.join([head, ran("red", AT, "pass"), passed, ""])


def test_a_value_within_the_maximum_of_develops_row_is_no_kept_value_of_production(scene: Scene) -> None:
    """Develop's row of 664 ms names a maximum of 700 ms, so production was not slow and the row is not finished."""
    scene.connection.execute("UPDATE hub.core_list_row SET maximum = 700 WHERE entry = 'GET /p'")
    scene.run(result("red", "fail", "pass"), SLOW)
    assert scene.publish() == 1
    assert "**Not finished: 1**" in scene.body()
    assert not [line for line in scene.body() if line.startswith("**Slow value kept")]


@pytest.mark.parametrize("verdict", ["fail", "pass"])
def test_a_value_slower_than_production_that_was_not_entered_is_not_finished(scene: Scene, verdict: str) -> None:
    """Also when the verdict beside the slower duration says otherwise."""
    scene.run(result("red", "fail", "pass"), (store.Report(TIME, "GET /p", "a line", verdict, 670.0), None, None))
    assert scene.publish() == 1
    assert "**Not finished: 1**" in scene.body()
    assert not any("Slow value kept" in line for line in scene.body())


REAL = "2026-12-21T11:37:19.982Z"
"""When production gave the value a row takes back, days before the run."""


def test_a_row_that_takes_its_value_of_production_back_is_carried(scene: Scene) -> None:
    """The script gives a row nobody measured its slow value of production, and the test VM was faster (ADR-2852 point
    18): without the line the row would hold no run every night anew. The next run of the pull request keeps it."""
    was, back = took("GET /n", "0", "0"), took("GET /n", REAL, "653.4")
    lists_now = files()
    lists_now[TIMES] += was + "\n"
    scene.github.develop(lists_now)
    scene.run((store.Report(TIME, "GET /n", "a line", "pass", 20.0), was, back))
    assert scene.publish() == 1
    assert back in scene.github.branch().files[TIMES].split("\n")
    body = scene.body()
    for line in (
        "**Slow value kept: 1**",
        "| `GET /n` | kept 653.4 ms, test VM 20.0 ms |",
        "- Endpoints and pages: 0 within their maximum, 0 over it",
        "- Not finished: 0",
    ):
        assert line in body
    scene.run(duration("GET /a", "10.0", "11.0", "pass"))
    assert scene.publish() == 1
    assert back in scene.github.branch().files[TIMES].split("\n")


@pytest.mark.parametrize(
    ("was", "becomes", "verdict", "milliseconds", "sound"),
    [
        (("0", "0"), (REAL, "653.4"), "pass", 20.0, True),
        (("0", "0"), (REAL, "653.4"), "pass", None, True),
        (("0", "0"), (REAL, "653.4"), "fail", 653.4, True),
        (("0", "0"), (REAL, "653.4"), "fail", 660.0, False),  # the VM was slower, so its value has to stand there
        (("0", "0"), (REAL, "653.4"), "pass", 660.0, False),  # whatever its verdict says beside the duration
        (("0", "0"), (REAL, "653.4"), "fail", None, True),  # a VM without a duration is compared by its verdict alone
        (("0", "0"), (REAL, "490.0"), "pass", 20.0, False),  # within its maximum no value of production stays
        (("0", "0"), (NEWER, "653.4"), "pass", 20.0, False),  # a time of the run or after it is no older value
        ((OLD, "20.0"), (REAL, "653.4"), "pass", 20.5, False),  # a row somebody measured takes none back
    ],
)
def test_only_an_older_slow_value_in_a_row_nobody_measured_is_one_of_production(
    was: tuple[str, str], becomes: tuple[str, str], verdict: str, milliseconds: float | None, sound: bool
) -> None:
    change = store.Change(TIME, "x", took("x", *was), took("x", *becomes))
    begun = NOW + timedelta(hours=1)
    assert publish.sound(change, verdict, milliseconds, None, begun) == sound
    ignored = store.Change(TIME, "x", change.was, change.becomes + SOON)  # it brings no ignore of its own
    assert not publish.sound(ignored, verdict, milliseconds, None, begun)
    other = store.Change(TIME, "y", change.was, change.becomes)
    assert not publish.sound(other, verdict, milliseconds, None, begun)


@pytest.mark.parametrize("end", ["\n", "\r\n"], ids=["LF", "CRLF"])
@pytest.mark.parametrize(
    ("was", "becomes", "verdict", "milliseconds", "own", "held", "enters"),
    [
        # a verdict alone
        ((OLD, "10.0"), (AT, "20.0"), "fail", None, ",10,", ",500,", False),
        ((OLD, "10.0"), (AT, "630.0"), "pass", None, ",900,It waits.", ",500,", False),
        ((OLD, "10.0"), (AT, "630.0"), "fail", None, ",10,", ",500,", True),
        ((OLD, "10.0"), (AT, "20.0"), "pass", None, ",900,It waits.", ",500,", True),
        # the duration the VM reported
        ((OLD, "10.0"), (AT, "20.0"), "fail", 20.0, ",10,", ",500,", True),
        ((OLD, "10.0"), (AT, "630.0"), "pass", 630.0, ",900,It waits.", ",500,", True),
        # a value of production
        (("0", "0"), (REAL, "20.0"), "pass", 5.0, ",10,", ",500,", False),
        (("0", "0"), (REAL, "653.4"), "pass", 5.0, ",500,", ",900,It waits.", False),
        (("0", "0"), (REAL, "953.4"), "pass", 5.0, ",900,It waits.", ",500,", True),
    ],
)
def test_a_sound_line_enters_while_its_row_says_the_same_below_the_maximum_of_develop(
    *,
    was: tuple[str, str],
    becomes: tuple[str, str],
    verdict: str,
    milliseconds: float | None,
    own: str,
    held: str,
    enters: bool,
    end: str,
) -> None:
    """`own` is the maximum of the VM's line and `held` that of develop's. One over it in the place of a good run says
    the time of its own run."""
    change = store.Change(TIME, "x", took("x", *was) + own, took("x", *becomes) + own)
    assert publish.sound(change, verdict, milliseconds, None, NOW + timedelta(hours=1))
    line = publish.judged(change, verdict, milliseconds, NOW + timedelta(hours=1), None)
    ends = AT if was[0] == OLD and float(becomes[1]) > 500 else ""
    before = end.join([MAXIMA, took("x", *was) + held, ""])
    after = end.join([MAXIMA, took("x", *becomes) + ends + held, ""])
    carried = carry(before, [line], entries=True, ended=NOW + timedelta(hours=1))
    assert (carried.text, carried.refused) == ((after, ()) if enters else (before, (line,)))


@pytest.mark.parametrize(("now", "kept"), [("500,", True), ("900,It waits.", False)])
def test_a_value_of_production_the_vm_measured_as_well_enters_only_over_the_maximum(
    scene: Scene, now: str, kept: bool
) -> None:
    """The VM reported the very duration of production, and somebody raised the maximum on develop meanwhile."""
    was, back = took("GET /n", "0", "0"), took("GET /n", REAL, "653.4")
    scene.github.develop({**files(red="pass"), TIMES: f"{MAXIMA}\n{was},{now}\n"})
    report = store.Report(TIME, "GET /n", "a line", "fail", 653.4)
    ident = scene.run(result("red", "pass", "pass"), (report, f"{was},500,", f"{back},500,"))
    run = publish.Run(ident, ORG, scene.repo, CORE, "a" * 40, False, scene.now, scene.now)
    [change] = publish.changes(scene.connection, run, None).lines[TIMES]
    assert change.judged == math.inf
    carried = carry(f"{MAXIMA}\n{was},{now}\n", [change], entries=True, ended=scene.now)
    assert (carried.refused, [one.becomes for one in carried.entered]) == (
        ((), [f"{back},{now}"]) if kept else ((change,), [])
    )
    assert scene.publish() == 1
    assert scene.github.branch().files[TIMES] == f"{MAXIMA}\n{back if kept else was},{now}\n"
    assert ("**Not finished: 1**" in scene.body()) != kept


@pytest.mark.parametrize(("reported", "written"), [(500.4, "500.0"), (500.0, "500.4")])
def test_a_duration_a_script_rounded_over_the_maximum_is_not_finished(
    scene: Scene, reported: float, written: str
) -> None:
    """In both directions; with a higher maximum the same line enters and counts."""
    fixed = {"GET /a": ",500,", "GET /b": ",900,It waits."}
    was = {name: took(name, OLD, "10.0") + end for name, end in fixed.items()}
    becomes = {name: took(name, AT, written) + end for name, end in fixed.items()}
    scene.github.develop({**files(), TIMES: "\n".join([MAXIMA, *was.values(), ""])})
    scene.run(
        *(
            (store.Report(TIME, name, "a line", "pass" if reported <= 500 else "fail", reported), was[name], new)
            for name, new in becomes.items()
        )
    )
    assert scene.publish() == 1
    assert scene.github.branch().files[TIMES] == "\n".join([MAXIMA, was["GET /a"], becomes["GET /b"], ""])
    body = scene.body()
    assert {"- Endpoints and pages: 1 within their maximum, 0 over it", "**Not finished: 1**", "| `GET /a` |"} <= set(
        body
    )


def test_the_text_judges_a_response_time_by_the_maximum_of_the_line_it_wrote(scene: Scene) -> None:
    """Somebody changed the maxima on develop while the run went on, and the VM saw the earlier ones."""
    names = ("GET /a", "GET /b", "GET /c")
    before, ms = ("10.0", "10.0", "640.0"), (630.0, 630.0, 630.0)
    saw, now = (",900,It waits.", ",500,", ",900,It waits."), (",500,", ",900,It waits.", ",500,")
    was = [took(name, OLD, value) for name, value in zip(names, before, strict=True)]
    becomes = [took(name, AT, str(value)) for name, value in zip(names, ms, strict=True)]
    held = [line + end for line, end in zip(was, now, strict=True)]
    scene.github.develop({**files(), TIMES: "\n".join([MAXIMA, *held, ""])})
    scene.run(
        *(
            (store.Report(TIME, name, "a line", "pass" if "900" in end else "fail", value), old + end, new + end)
            for name, value, old, new, end in zip(names, ms, was, becomes, saw, strict=True)
        )
    )
    assert scene.publish() == 1
    entered = [line + end for line, end in zip(becomes, now, strict=True)]
    assert scene.github.branch().files[TIMES] == "\n".join([MAXIMA, *entered, ""])
    body = scene.body()
    assert {"- Endpoints and pages: 1 within their maximum, 2 over it", "**From good to bad: 1**"} <= set(body)
    assert "| `GET /a` | 630.0 ms |" in body
    assert not any("`GET /b`" in line for line in body)


def test_a_result_without_a_duration_the_maximum_of_develop_changes_is_not_finished(scene: Scene) -> None:
    was, becomes = took("GET /a", OLD, "10.0") + ",10,", took("GET /a", AT, "20.0") + ",10,"
    held = f"{MAXIMA}\n{took('GET /a', OLD, '10.0')},500,\n"
    scene.github.develop({**files(red="pass"), TIMES: held})
    scene.run(result("red", "fail", "pass"), (store.Report(TIME, "GET /a", "a line", "fail"), was, becomes))
    assert scene.publish() == 1
    assert scene.github.branch().files[TIMES] == held
    assert {"**Not finished: 1**", "| `GET /a` |"} <= set(scene.body())


def test_a_row_that_came_back_takes_its_value_whatever_run_its_line_still_holds(scene: Scene) -> None:
    """The row left the list and came back by two entries (ADR-3245 point 3): the list says that nobody measured it,
    and its line in the file still holds the run from before. Without the line the row stays due every night."""
    was, back = took("GET /n", OLD, "20.0"), took("GET /n", REAL, "653.4")
    lists_now = files()
    lists_now[TIMES] += was + "\n"
    scene.github.develop(lists_now)
    scene.connection.execute(
        "INSERT INTO hub.core_list_row (org_id, repo_id, branch, list, entry, state)"
        " VALUES (%s, %s, 'develop', %s, 'GET /n', 'never')",
        (ORG, scene.repo, TIME),
    )
    scene.run((store.Report(TIME, "GET /n", "a line", "pass", 20.0), was, back))
    assert scene.publish() == 1
    assert back in scene.github.branch().files[TIMES].split("\n")
    body = scene.body()
    assert {"| `GET /n` | kept 653.4 ms, test VM 20.0 ms |", "- Not finished: 0"} <= set(body)


@pytest.mark.parametrize(
    ("state", "becomes", "milliseconds", "sound"),
    [
        ("never", (REAL, "653.4"), 20.0, True),
        ("run", (REAL, "653.4"), 20.0, False),  # a row somebody measured takes none back
        ("unreadable", (REAL, "653.4"), 20.0, False),
        ("never", (REAL, "653.4"), 660.0, False),
        ("never", (REAL, "490.0"), 20.0, False),
        ("never", (NEWER, "653.4"), 20.0, False),
        ("never", (AT, "20.0"), 20.0, True),  # the result of the run itself
    ],
)
def test_a_row_of_develop_nobody_measured_excuses_no_other_line(
    state: str, becomes: tuple[str, str], milliseconds: float, sound: bool
) -> None:
    develop = lists.Row("x", state, datetime.fromisoformat(OLD) if state == "run" else None)
    change = store.Change(TIME, "x", took("x", OLD, "20.0"), took("x", *becomes))
    verdict = "pass" if milliseconds <= maximum.DEFAULT_MS else "fail"
    assert publish.sound(change, verdict, milliseconds, develop, NOW + timedelta(hours=1)) == sound
    ignored = store.Change(TIME, "x", change.was, change.becomes + SOON)  # it brings no ignore of its own
    assert not publish.sound(ignored, verdict, milliseconds, develop, NOW + timedelta(hours=1))


def test_the_next_run_updates_the_same_pull_request_and_keeps_what_it_did_not_finish(scene: Scene) -> None:
    scene.run(result("red", "fail", "pass"), result("green", "pass", "fail"))
    assert scene.publish() == 1
    second = scene.run(result("red", "pass", "pass"), open_rows=["green"])
    assert scene.publish() == 1
    assert scene.state(second)[2] == 7
    lines = scene.github.branch().files[TESTS].split("\n")
    assert lines[1:3] == [ran("red", AT, "pass"), ran("green", AT, "pass")]
    assert "- Rows of earlier runs in this pull request that this run did not renew: 1" in scene.body()


def test_after_a_merge_the_next_run_opens_its_own_pull_request(scene: Scene) -> None:
    scene.run(result("red", "fail", "pass"))
    assert scene.publish() == 1
    scene.github.develop(scene.github.branch().files)
    scene.github.pulls[0]["state"] = "closed"
    run = scene.run(
        (
            store.Report(TEST, "red", "a line", "pass"),
            ran("red", AT, "fail"),
            ran("red", "2026-12-28T01:00:00Z", "pass"),
        )
    )
    assert scene.publish() == 1
    assert (scene.state(run)[2], len(scene.github.pulls)) == (8, 2)


def test_a_pull_request_in_conflict_is_written_anew_on_the_newest_develop(scene: Scene) -> None:
    """Somebody renewed one of its rows: that one stays, the others are proposed again, and the hub knows the head."""
    run = scene.run(result("red", "fail", "pass"), result("green", "pass", "fail"))
    assert scene.publish() == 1
    first, develop = scene.github.refs[BRANCH], scene.renewed()
    scene.pull()
    assert scene.publish() == 0  # no run ended
    head = scene.github.refs[BRANCH]
    assert scene.github.branch().parents == (first, develop)
    lines = scene.github.branch().files[TESTS].split("\n")
    assert lines[1:3] == [ran("red", NEWER, "pass"), ran("green", AT, "pass")]
    assert scene.state(run) == ("done", None, 7, head)
    assert len(scene.github.pulls) == 1


def test_the_refresh_keeps_the_rows_of_the_earlier_runs(scene: Scene) -> None:
    scene.run(result("green", "pass", "fail"))
    assert scene.publish() == 1
    for _again in range(publish.RUNS - 1):
        run = scene.run(result("open", "pass", "pass"))
        assert scene.publish() == 1
    scene.renewed()
    scene.pull()
    assert scene.publish() == 0
    assert ran("green", AT, "pass") in scene.github.branch().files[TESTS]
    assert scene.state(run)[3] == scene.github.refs[BRANCH]


def test_a_pull_request_does_not_stand_for_a_row_of_a_run_that_no_longer_counts(scene: Scene) -> None:
    """Six runs by hand or of a night, with a row only the first one has: the commit of the sixth does not hold it, nor
    does the one a refresh writes."""
    only, every = (TEST, "green"), (TEST, "open")
    run = scene.run(result("green", "pass", "fail"))
    assert scene.publish() == 1
    for _again in range(publish.RUNS):
        assert scene.carried(only) == {only: 7}
        assert scene.left(run) == {}
        run = scene.run(result("open", "pass", "pass"))
        assert scene.publish() == 1
    scene.renewed()
    scene.pull()
    for _refreshed in range(2):
        assert ran("green", AT, "pass") not in scene.github.branch().files[TESTS]
        assert scene.left(run) == {TEST: ["green"]}
        assert scene.carried(only, every) == {every: 7}
        assert scene.publish() == 0
    assert scene.github.branch().parents[1] == scene.github.refs["develop"]
    scene.connection.execute("UPDATE hub.measuring_run SET left_out = NULL")
    assert scene.carried(only, every) == {only: 7, every: 7}  # its result is new enough, so only the run says it


def test_runs_of_a_few_rows_push_no_row_of_a_whole_run_out(scene: Scene) -> None:
    scene.run(result("green", "pass", "fail"))
    assert scene.publish() == 1
    for _again in range(publish.RUNS + 1):
        scene.run(result("open", "pass", "pass"), renews=True)
        assert scene.publish() == 1
    assert ran("green", AT, "pass") in scene.github.branch().files[TESTS]


@pytest.mark.parametrize("stops", [f"PATCH git/refs/heads/{BRANCH}", "PATCH pulls/7"])
def test_the_hub_knows_its_commit_wherever_it_stopped_in_a_refresh(
    scene: Scene, monkeypatch: pytest.MonkeyPatch, stops: str
) -> None:
    """Before the branch moved or right after it, with no further answer of GitHub: a later conflict is refreshed."""
    run = scene.run(result("red", "fail", "pass"), result("green", "pass", "fail"))
    assert scene.publish() == 1
    first = scene.github.refs[BRANCH]
    scene.renewed()
    scene.pull()
    answers = scene.github.request
    stopped: list[str] = []

    def request(method: str, path: str, **sent: Any) -> Any:
        if stopped or f"{method} {path.removeprefix(f'/repos/{CORE}/')}" == stops:
            stopped.append(path)
            raise RuntimeError("the hub stops")
        return answers(method, path, **sent)

    with monkeypatch.context() as patched:
        patched.setattr(scene.github, "request", request)
        assert scene.publish() == 0
    head, kept = scene.github.refs[BRANCH], scene.state(run)[3]
    assert scene.github.commits[kept].parents[0] == first
    assert head == (kept if stops == "PATCH pulls/7" else first)
    assert scene.refresh(run) == (first, scene.github.refs["develop"])
    develop = scene.renewed()  # another renewal
    scene.pull()
    scene.now += publish.AGAIN
    scene.github.asked.clear()
    assert scene.publish() == 0
    if head == first:  # the pass finished the first refresh, and GitHub then reports its commit in conflict
        assert (scene.github.refs[BRANCH], scene.refresh(run)) == (kept, (first, None))
        scene.pull()
        scene.now += publish.AGAIN
        assert scene.publish() == 0
    assert scene.github.branch().parents == (kept, develop)
    assert scene.state(run) == ("done", None, 7, scene.github.refs[BRANCH])
    assert scene.refresh(run) == (kept, None)
    assert scene.text(run) == (scene.github.refs[BRANCH], scene.github.pulls[0]["body"])
    # the hub knows its head from its own rows and asks GitHub for no commit
    assert not [step for step in scene.github.asked if step.startswith("GET git/commits/")]


MOVE = f"PATCH git/refs/heads/{BRANCH}"


def stopped_before(scene: Scene, step: str) -> UUID:
    """A run whose refresh GitHub refused at this step, after a conflict in the row `red`; the pull request is clean by
    the next look, and develop moved on without a conflict."""
    run = scene.run(result("red", "fail", "pass"), result("green", "pass", "fail"))
    assert scene.publish() == 1
    scene.renewed()
    scene.pull()
    scene.github.refused[step] = 502
    assert scene.publish() == 0
    assert "**Newer on develop: 1**" not in scene.body()
    scene.pull("clean")
    scene.github.develop({**scene.github.commits[scene.github.refs["develop"]].files, "README.md": "moved on"})
    scene.now += publish.AGAIN
    return run


def test_a_text_that_was_not_written_follows_when_the_conflict_is_gone(scene: Scene) -> None:
    """The branch moved and the text did not: a later pass writes the text of exactly that commit, and no new commit,
    which would start the checks of the pull request again."""
    run = stopped_before(scene, "PATCH pulls/7")
    head = scene.github.refs[BRANCH]
    assert scene.state(run)[3] == head
    scene.github.writes.clear()
    scene.github.refused["PATCH pulls/7"] = 502  # and once more
    assert scene.publish() == 0
    assert (scene.github.writes, scene.refresh(run)[1] is None) == ([MOVE], False)
    scene.now += publish.AGAIN
    assert scene.publish() == 0
    assert (scene.github.writes, scene.github.refs[BRANCH]) == ([MOVE, MOVE, "PATCH pulls/7"], head)
    assert {"**Newer on develop: 1**", "| `red` |"} <= set(scene.body())
    assert (scene.refresh(run)[1], scene.text(run)[0]) == (None, head)
    for asked in ([MOVE, "PATCH pulls/7"], []):  # the text goes out once more, and then nothing is open any more
        scene.now += publish.AGAIN
        scene.github.asked.clear()
        assert scene.publish() == 0
        assert (scene.github.asked, scene.text(run)) == (asked, (None, None))


def test_a_text_is_written_although_the_hub_read_only_the_earlier_head(scene: Scene) -> None:
    """The synchronization still shows the head before the refresh, in conflict: that conflict is over."""
    run = stopped_before(scene, "PATCH pulls/7")
    head, first = scene.github.refs[BRANCH], scene.refresh(run)[0]
    scene.connection.execute(
        "UPDATE hub.core_pull SET head_sha = %s, mergeable = 'conflict', mergeable_head_sha = %s", (first, first)
    )
    for _again in range(3):  # the second pass sends the text once more, the third one finds nothing to do
        assert scene.publish() == 0
        assert (scene.github.refs[BRANCH], scene.refresh(run)[1]) == (head, None)
        scene.now += publish.AGAIN
    assert scene.github.writes.count("PATCH pulls/7") == 2
    assert "**Newer on develop: 1**" in scene.body()


def test_a_branch_that_did_not_move_follows_when_the_conflict_is_gone(scene: Scene) -> None:
    """Else the run would keep a commit that is no head, and the hub would not know the pull request as its own."""
    run = stopped_before(scene, MOVE)
    first, (develop, kept) = scene.github.refs[BRANCH], (scene.refresh(run)[1], scene.state(run)[3])
    assert kept != first
    scene.github.writes.clear()
    assert scene.publish() == 0
    assert scene.github.writes == [MOVE, "PATCH pulls/7"]  # the commit there is, no second one
    assert (scene.github.refs[BRANCH], scene.state(run)[3]) == (kept, kept)
    assert scene.github.branch().parents == (first, develop)
    assert "**Newer on develop: 1**" in scene.body()


@pytest.mark.parametrize("step", [MOVE, "PATCH pulls/7"])
def test_an_open_text_is_finished_while_github_answers_no_read(
    scene: Scene, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    """Only the central synchronization reads GitHub (E-93): the pass takes the head and the pull request from it, and
    the commit and the text from the run."""
    run = stopped_before(scene, step)
    kept, said = scene.text(run)
    assert (kept, "**Newer on develop: 1**" in said) == (scene.state(run)[3], True)
    answers = scene.github.request

    def request(method: str, path: str, **sent: Any) -> Any:
        assert method != "GET", path
        return answers(method, path, **sent)

    monkeypatch.setattr(scene.github, "request", request)
    scene.github.asked.clear()
    assert scene.publish() == 0
    assert scene.github.asked == [MOVE, "PATCH pulls/7"]
    assert (scene.github.refs[BRANCH], scene.github.pulls[0]["body"]) == (kept, said)
    assert (scene.refresh(run)[1], scene.text(run)) == (None, (kept, said))


@pytest.mark.parametrize("step", [MOVE, "PATCH pulls/7"])
def test_an_open_text_says_what_its_commit_holds_whatever_develop_says_since(scene: Scene, step: str) -> None:
    """The commit gives a row nobody measured its value of production back. Somebody measures it before the text is
    written, so develop's list no longer lets that line through; the commit has it all the same."""
    was, back = took("GET /n", "0", "0"), took("GET /n", REAL, "653.4")
    lists_now = files(red="pass")
    lists_now[TIMES] += was + "\n"
    scene.github.develop(lists_now)
    scene.connection.execute(
        "INSERT INTO hub.core_list_row (org_id, repo_id, branch, list, entry, state)"
        " VALUES (%s, %s, 'develop', %s, 'GET /n', 'never')",
        (ORG, scene.repo, TIME),
    )
    run = scene.run(result("red", "fail", "pass"), (store.Report(TIME, "GET /n", "a line", "pass", 20.0), was, back))
    assert scene.publish() == 1
    scene.github.develop({**lists_now, TESTS: RUNS + ran("red", NEWER, "pass") + "\n"})
    scene.pull()
    scene.github.refused[step] = 502
    assert scene.publish() == 0
    kept, said = scene.text(run)
    assert back in scene.github.commits[kept].files[TIMES].split("\n")
    scene.pull("clean")
    scene.connection.execute(
        "UPDATE hub.core_list_row SET state = 'run', at = %s, duration = 12 WHERE repo_id = %s AND entry = 'GET /n'",
        (NOW, scene.repo),
    )
    scene.connection.execute("UPDATE hub.core_list_row SET duration = 9 WHERE entry = 'GET /p'")
    scene.now += publish.AGAIN
    assert scene.publish() == 0
    assert (scene.github.refs[BRANCH], scene.github.pulls[0]["body"]) == (kept, said)
    for line in ("| `GET /n` | kept 653.4 ms, test VM 20.0 ms |", "**Newer on develop: 1**", "- Not finished: 0"):
        assert line in scene.body()


def test_a_text_an_earlier_version_of_the_hub_left_open_waits_for_the_next_commit(scene: Scene) -> None:
    """That version kept no text, or wrote another commit since: the hub makes none up and asks GitHub nothing."""
    run = stopped_before(scene, "PATCH pulls/7")
    scene.github.asked.clear()
    for columns in ("text_sha = follows_sha", "text_sha = NULL, open_text = NULL"):
        scene.connection.execute(f"UPDATE hub.measuring_run SET {columns} WHERE id = %s", (run,))
        assert scene.publish() == 0
        scene.now += publish.AGAIN
    assert scene.github.asked == []
    scene.renewed()
    scene.pull()
    assert scene.publish() == 0
    assert (scene.state(run)[3], scene.refresh(run)[1]) == (scene.github.refs[BRANCH], None)
    assert "**Newer on develop: 1**" in scene.body()


@pytest.mark.parametrize("left", [timedelta(hours=-1), timedelta(hours=1)])
def test_a_time_an_earlier_version_of_the_hub_left_changes_nothing_for_a_newer_text(
    scene: Scene, left: timedelta
) -> None:
    """Back after a rollback, that version keeps a newer commit with its text and leaves the time of the text before as
    it was. The newer text goes out at once, and once more when its own time has come."""
    run = stopped_before(scene, "PATCH pulls/7")
    scene.connection.execute("UPDATE hub.measuring_run SET text_again_at = %s WHERE id = %s", (scene.now + left, run))
    kept = scene.text(run)
    for asked, then in (([MOVE, "PATCH pulls/7"], kept), ([MOVE, "PATCH pulls/7"], (None, None)), ([], (None, None))):
        scene.github.asked.clear()
        assert scene.publish() == 0
        assert (scene.github.asked, scene.text(run)) == (asked, then)
        scene.now += publish.AGAIN


@pytest.mark.parametrize("case", ["read", "not read", "no branch"])
def test_an_open_text_is_never_written_for_another_head(scene: Scene, case: str) -> None:
    """Of a commit somebody added, whether the hub read it already or not, or of a branch that is gone."""
    run = stopped_before(scene, "PATCH pulls/7")
    head = scene.github.refs[BRANCH]
    scene.github.refs[BRANCH] = scene.github._commit(files(), (head,), "somebody")
    if case == "read":
        scene.pull("clean")
    if case == "no branch":
        del scene.github.refs[BRANCH]
    scene.github.asked.clear()
    assert scene.publish() == 0
    # the synchronized head alone says it, and else GitHub refuses to move the branch back to the hub's commit
    assert scene.github.asked == ([] if case == "read" else [MOVE])
    assert "**Newer on develop: 1**" not in scene.body()
    assert scene.github.refs.get(BRANCH) != head
    assert scene.refresh(run)[1] is not None


RETARGETED = "UPDATE hub.core_pull SET base = 'staging'"


@pytest.mark.parametrize("case", ["conflict", MOVE, "PATCH pulls/7"])
def test_a_pull_request_pointed_at_another_branch_is_left_alone(scene: Scene, case: str) -> None:
    """Somebody made it go into staging, and the synchronization read that: neither a conflict nor a refresh that broke
    off at either step brings a write, or even a question to GitHub."""
    if case == "conflict":
        run = scene.run(result("red", "fail", "pass"), result("green", "pass", "fail"))
        assert scene.publish() == 1
        scene.renewed()
        scene.pull()
    else:
        run = stopped_before(scene, case)
    scene.connection.execute(RETARGETED)
    before = scene.state(run), scene.text(run), dict(scene.github.refs), scene.body()
    scene.github.asked.clear()
    assert scene.publish() == 0
    assert scene.github.asked == []
    assert (scene.state(run), scene.text(run), scene.github.refs, scene.body()) == before


def test_the_provider_refuses_a_refresh_that_is_no_longer_open_when_it_asks(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The pull request is pointed elsewhere right after the job found it: the job's word is not enough."""
    run = stopped_before(scene, "PATCH pulls/7")
    held = scene.github.repository

    def repository(org: str, name: str) -> writer.Repository:
        scene.connection.execute(RETARGETED)
        return held(org, name)

    monkeypatch.setattr(scene.github, "repository", repository)
    scene.github.asked.clear()
    kept = scene.text(run)
    assert scene.publish() == 0
    assert (scene.github.asked, scene.text(run)) == ([], kept)


@pytest.mark.parametrize(
    ("changed", "change"),
    [
        ({"org": UUID(uuid7())}, ""),
        ({"repo": "invented-org/other"}, ""),
        ({"commit": "f" * 40}, ""),
        ({"number": 8}, ""),
        ({}, RETARGETED),
        ({}, "UPDATE hub.core_pull SET head = 'another'"),
        ({}, "UPDATE hub.core_pull SET state = 'closed', closed_at = updated_at"),
        ({}, "UPDATE hub.core_pull SET head_sha = repeat('f', 40)"),  # a commit of somebody else is the head
        ({}, "UPDATE hub.measuring_run SET text_base = NULL, text_sha = NULL, open_text = NULL"),  # it is finished
        ({}, "UPDATE hub.measuring_run SET text_sha = follows_sha"),  # the text is another commit's
        # GitHub took it; it goes out once more, but not yet
        ({}, "UPDATE hub.measuring_run SET text_base = NULL, text_again_at = '2027-01-10'"),
    ],
)
def test_only_the_refresh_the_hub_recorded_is_pending(scene: Scene, changed: dict[str, Any], change: str) -> None:
    run = stopped_before(scene, MOVE)
    asked = {"org": ORG, "repo": CORE, "commit": scene.state(run)[3], "number": 7}

    def pending(**other: Any) -> bool:
        said = {**asked, **other}
        return scene.github.pending(str(said["org"]), said["repo"], said["commit"], said["number"])

    assert (pending(), pending(repo=CORE.upper())) == (True, True)
    if change:
        scene.connection.execute(change)
    assert not pending(**changed)


def test_a_refresh_is_not_pending_any_more_once_a_newer_run_wrote_the_pull_request(scene: Scene) -> None:
    kept = scene.state(stopped_before(scene, "PATCH pulls/7"))[3]
    assert scene.github.pending(str(ORG), CORE, kept, 7)
    scene.run(result("open", "fail", "pass"))
    assert scene.publish() == 1
    assert not scene.github.pending(str(ORG), CORE, kept, 7)


def test_a_refresh_is_pending_as_long_as_the_job_looks_for_it(scene: Scene) -> None:
    """The job and the provider share the one limit of 72 hours after the run."""
    run = stopped_before(scene, "PATCH pulls/7")
    kept = scene.state(run)[3]
    row = scene.connection.execute("SELECT ended_at FROM hub.measuring_run WHERE id = %s", (run,)).fetchone()
    assert row is not None
    for left, open_ in ((timedelta(seconds=1), True), (timedelta(0), False)):
        scene.now = row[0] + SERVES - left
        asked = (scene.now, scene.now - SERVES, scene.now)
        found = scene.connection.execute(publish._CONFLICTS, asked).fetchall()
        assert (len(found) == 1, scene.github.pending(str(ORG), CORE, kept, 7)) == (open_, open_)


def overtaken(
    scene: Scene, monkeypatch: pytest.MonkeyPatch, name: str, step: str = "", moved: dict[str, str] | None = None
) -> list[str]:
    """Another whole pass runs once, right before the stand-in's `name` (and `step`) of the first one: develop moved on
    to the files `moved`, and the synchronization read the head there is, in conflict. Returns the text and the commit
    the other one left."""
    github, held, left = scene.github, getattr(scene.github, name), list[str]()

    def first(*args: Any, **sent: Any) -> Any:
        if not left and (not step or f"{args[0]} {args[1].removeprefix(f'/repos/{CORE}/')}" == step):
            left.append("")  # the other pass runs through
            github.develop({**github.commits[github.refs["develop"]].files, **(moved or {"README.md": "moved on"})})
            scene.pull()
            seen = github.seen
            publish.ASKED.clear()
            assert scene.publish() == 0
            github.seen = seen  # each pass has a client of its own
            left[:] = [github.pulls[0]["body"], github.refs[BRANCH]]
            github.writes.clear()
        return held(*args, **sent)

    monkeypatch.setattr(github, name, first)
    return left


def test_of_two_passes_only_the_first_that_keeps_its_commit_moves_the_branch(
    scene: Scene, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Both follow the same head. The later one keeps nothing over the commit that is the head by then."""
    run = scene.run(result("red", "fail", "pass"), result("green", "pass", "fail"))
    assert scene.publish() == 1
    first = scene.github.refs[BRANCH]
    scene.renewed()
    scene.pull()
    left = overtaken(scene, monkeypatch, "record")
    assert scene.publish() == 0
    assert "not_refreshed=refresh_superseded" in caplog.text
    assert (scene.github.writes, scene.github.refs[BRANCH]) == ([], left[1])
    assert left[1] != first
    assert (scene.state(run)[3], scene.refresh(run)) == (left[1], (first, None))
    scene.pull()  # the hub still knows the head as its own
    scene.now += publish.AGAIN
    assert scene.publish() == 0
    assert scene.github.branch().parents[0] == left[1]


@pytest.mark.parametrize("broke_off", [False, True])
def test_a_pass_that_was_overtaken_writes_no_text_over_that_of_the_newer_one(
    scene: Scene, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, broke_off: bool
) -> None:
    """Its branch moved, and before its text another pass wrote a newer commit and that one's text; also when the
    overtaken pass finishes one that broke off."""
    if broke_off:
        run = stopped_before(scene, "PATCH pulls/7")
    else:
        run = scene.run(result("red", "fail", "pass"), result("green", "pass", "fail"))
        assert scene.publish() == 1
        scene.renewed()
        scene.pull()
    left = overtaken(scene, monkeypatch, "request", "PATCH pulls/7")
    assert scene.publish() == 0
    assert "not_refreshed=recovery_refused" in caplog.text
    assert (scene.github.writes, scene.body()) == ([], left[0].split("\n"))
    assert (scene.state(run)[3], scene.text(run)) == (left[1], (left[1], left[0]))
    assert scene.github.refs[BRANCH] == left[1]


@pytest.mark.parametrize("dies", [False, True])
def test_an_older_text_that_arrives_last_is_replaced_by_the_newest_one(
    scene: Scene, monkeypatch: pytest.MonkeyPatch, dies: bool
) -> None:
    """The overtaken pass asked the record right before the other one, so its request leaves and arrives after the
    newest text was taken; also when it ends there and never learns of it. The pull request is clean, and still the hub
    writes the newest text again, once, and reads nothing at GitHub for it."""
    run = scene.run(result("red", "fail", "pass"), result("green", "pass", "fail"), result("open", "fail", "pass"))
    assert scene.publish() == 1
    scene.renewed()
    scene.pull()
    lines = [ran("red", NEWER, "pass"), ran("green", NEWER, "fail"), ran("open", OLD, "pass"), ""]
    with monkeypatch.context() as patched:
        left = overtaken(scene, patched, "_answer", "PATCH pulls/7", {TESTS: RUNS + "\n".join(lines)})
        told = store.told

        def dying(*args: Any) -> None:
            if args[2] != left[1]:  # what the overtaken pass would keep of its own commit
                raise RuntimeError("the hub stops")
            told(*args)

        if dies:
            patched.setattr(store, "told", lambda *args: dying(*args) if len(left) == 2 else told(*args))
        assert scene.publish() == 0
    assert "**Newer on develop: 2**" in left[0]
    assert "**Newer on develop: 1**" in scene.body()  # the older text arrived last
    assert (scene.state(run)[3], scene.github.refs[BRANCH], scene.text(run)) == (left[1], left[1], (left[1], left[0]))
    scene.pull("clean")
    scene.now += publish.AGAIN - timedelta(seconds=1)
    scene.github.asked.clear()
    assert scene.publish() == 0
    assert scene.github.asked == []  # a request of the overtaken pass could still be under way
    for asked in ([MOVE, "PATCH pulls/7"], []):
        scene.now += publish.AGAIN
        scene.github.asked.clear()
        assert scene.publish() == 0
        assert (scene.github.asked, scene.github.pulls[0]["body"]) == (asked, left[0])
        assert (scene.text(run), scene.github.refs[BRANCH]) == ((None, None), left[1])


def test_the_text_of_a_new_run_goes_out_once_more_as_well(scene: Scene) -> None:
    """A refresh of the run before may have its text under way while the new run writes the same pull request."""
    run = scene.run(result("red", "fail", "pass"))
    assert scene.publish() == 1
    said = scene.github.pulls[0]["body"]
    assert scene.text(run) == (scene.github.refs[BRANCH], said)
    scene.github.pulls[0]["body"] = "the text of an older pass"
    scene.pull("clean")
    for asked in ([MOVE, "PATCH pulls/7"], []):
        scene.now += publish.AGAIN
        scene.github.asked.clear()
        assert scene.publish() == 0
        assert (scene.github.asked, scene.github.pulls[0]["body"]) == (asked, said)
        assert scene.text(run) == (None, None)


def test_a_second_pass_with_the_same_text_does_not_end_the_wait(scene: Scene) -> None:
    """Two passes finish the same refresh: the text of the second one is taken before the time to send it once more."""
    run = scene.run(result("red", "fail", "pass"))
    assert scene.publish() == 1
    commit, kept = scene.state(run)[3], scene.text(run)
    for now, left in ((scene.now, kept), (scene.now + publish.AGAIN, (None, None))):
        store.told(scene.connection, run, commit, now, now + publish.AGAIN)
        assert scene.text(run) == left


def test_a_commit_of_somebody_else_the_hub_read_is_never_written_over(scene: Scene) -> None:
    scene.run(result("red", "fail", "pass"), result("green", "pass", "fail"))
    assert scene.publish() == 1
    scene.github.refs[BRANCH] = scene.github._commit(files(), (scene.github.refs[BRANCH],), "somebody")
    scene.renewed()
    scene.pull()
    before = dict(scene.github.refs), list(scene.github.writes)
    assert scene.publish() == 0
    assert (scene.github.refs, scene.github.writes) == before


@pytest.mark.parametrize("case", ["clean", "foreign", "closed", "old"])
def test_only_the_hubs_own_open_pull_request_in_conflict_is_written_anew(scene: Scene, case: str) -> None:
    run = scene.run(result("red", "fail", "pass"), result("green", "pass", "fail"))
    assert scene.publish() == 1
    scene.renewed()
    scene.pull("clean" if case == "clean" else "conflict")
    if case == "foreign":  # a commit the hub did not read yet
        scene.github.refs[BRANCH] = scene.github.refs["develop"]
    if case == "closed":
        scene.github.pulls[0]["state"] = "closed"
    if case == "old":
        scene.now += SERVES
    before = scene.state(run), dict(scene.github.refs), list(scene.github.writes)
    assert scene.publish() == 0
    assert (scene.state(run), scene.github.refs, scene.github.writes) == before


def test_a_refresh_that_broke_off_keeps_its_commit_and_waits_for_the_next_look(scene: Scene) -> None:
    run = scene.run(result("red", "fail", "pass"), result("green", "pass", "fail"))
    assert scene.publish() == 1
    first = scene.github.refs[BRANCH]
    scene.renewed()
    scene.pull()
    scene.github.refused["POST git/trees"] = 502
    assert scene.publish() == 0
    asked = len(scene.github.asked)
    scene.now += publish.AGAIN - timedelta(seconds=1)
    assert scene.publish() == 0
    assert (len(scene.github.asked), scene.github.refs[BRANCH]) == (asked, first)
    scene.now += timedelta(seconds=1)
    store.told(scene.connection, run, first, scene.now, scene.now)  # the first text went out once more already
    scene.github.refused["PATCH pulls/7"] = 502  # after the branch moved
    assert scene.publish() == 0
    assert scene.github.refs[BRANCH] != first
    assert scene.state(run) == ("done", None, 7, scene.github.refs[BRANCH])


def test_a_pull_request_whose_rows_are_all_newer_on_develop_stays_as_it_is(scene: Scene) -> None:
    run = scene.run(result("red", "fail", "pass"))
    assert scene.publish() == 1
    first = scene.github.refs[BRANCH]
    scene.renewed()
    scene.pull()
    assert scene.publish() == 0
    assert scene.state(run) == ("done", None, 7, first)
    assert scene.github.refs[BRANCH] == first


def test_an_unexpected_failure_of_a_refresh_holds_nothing(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    run = scene.run(result("red", "fail", "pass"))
    assert scene.publish() == 1
    scene.pull()

    def fails(*_args: Any) -> Any:
        raise RuntimeError("invented")

    monkeypatch.setattr(scene.github, "repository", fails)
    assert scene.publish() == 0
    assert scene.state(run)[0] == "done"


def test_a_failed_pass_is_repeated_and_a_run_that_cannot_be_written_ends(scene: Scene) -> None:
    run = scene.run(result("red", "fail", "pass"))
    scene.github.refused["POST pulls"] = 502
    assert scene.publish() == 0
    assert scene.state(run)[0] == "publishing"
    scene.now += publish.GIVE_UP - timedelta(seconds=1)
    scene.github.refused["POST pulls"] = 502
    assert scene.publish() == 0
    scene.now += timedelta(seconds=1)
    scene.github.refused["POST pulls"] = 502
    assert scene.publish() == 1
    assert scene.state(run) == ("failed", "github_pull_http_502", None, scene.github.refs[BRANCH])
    assert scene.github.writes.count("POST git/commits") == 1  # every pass took up the commit the hub kept


def test_a_commit_github_did_not_verify_ends_the_run_at_once(scene: Scene) -> None:
    """The next pass would only write another one."""
    run = scene.run(result("red", "fail", "pass"))
    scene.github.verified = False
    assert scene.publish() == 1
    assert scene.state(run) == ("failed", "github_commit_unverified", None, None)


@pytest.mark.parametrize(("environment", "ended"), [("dev", 1), ("stg", 1), ("prd", 0)])
def test_a_hub_without_the_app_waits_for_it_only_in_production(
    scene: Scene, monkeypatch: pytest.MonkeyPatch, environment: str, ended: int
) -> None:
    run = scene.run(result("red", "fail", "pass"))

    def refuses(*_args: Any) -> Any:
        raise writer.NotWritten("not_configured")

    monkeypatch.setattr(scene.github, "repository", refuses)
    scene.context.config.features.environment = environment
    assert scene.publish() == ended
    expected = ("failed", "github_not_configured") if ended else ("publishing", None)
    assert scene.state(run)[:2] == expected


def test_an_unexpected_failure_of_one_run_ends_only_that_one(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    run = scene.run(result("red", "fail", "pass"))

    def fails(*_args: Any) -> Any:
        raise RuntimeError("invented")

    monkeypatch.setattr(scene.github, "repository", fails)
    scene.now += publish.GIVE_UP
    assert scene.publish() == 1
    assert scene.state(run)[:2] == ("failed", "github_failed")


def test_a_run_that_changed_nothing_opens_no_pull_request(scene: Scene) -> None:
    run = scene.run(KEPT)
    assert scene.publish() == 1
    assert scene.state(run) == ("failed", writer.NOTHING_CHANGED, None, None)
    assert scene.github.pulls == []


@pytest.mark.parametrize(("ends", "state"), [(result("red", "fail", "pass"), "done"), (KEPT, "failed")])
def test_the_end_of_a_run_that_stands_still_reaches_the_page(
    scene: Scene, migrated_db: HubDatabase, ends: tuple[store.Report, str | None, str | None], state: str
) -> None:
    """With its pull request and without one: the transaction that ends the run tells every hub process, also when the
    job stops right after it, before its event."""
    run = scene.run(ends)
    scene.connection.execute(
        "UPDATE hub.measuring_run SET stands_since = %s, stands_at = %s, stands_why = 'not_published' WHERE id = %s",
        (scene.now, scene.now, run),
    )
    with heard(migrated_db.writer_url) as frames:
        assert scene.publish() == 1
        sent = [(str(item.audience.id), item.data) for item in frames.items() if item.frame == "pulls"]
    assert scene.state(run)[0] == state
    assert sent == [(str(ORG), {"org_id": str(ORG), "measuring": True})]


def test_a_repository_the_hub_knows_by_its_alias_alone_is_named(scene: Scene) -> None:
    run = scene.run(result("red", "fail", "pass"))
    scene.connection.execute(
        "UPDATE hub.core_repo SET full_name = NULL, alias = 'back', read_error = 'alias_unmapped' WHERE id = %s",
        (scene.repo,),
    )
    scene.now += publish.GIVE_UP
    assert scene.publish() == 1
    assert scene.state(run)[:2] == ("failed", "github_repository_unknown")


def test_a_line_the_hub_cannot_read_is_never_called_worse() -> None:
    run = publish.Run(UUID(uuid7()), ORG, ORG, CORE, "a" * 40, False, NOW, NOW)
    rows = [
        (TEST, "x", "fail", None, '"open', '"open', True, *[None] * 8),
        (TIME, "y", "fail", 630.0, '"open', '"open', True, *[None] * 8),
    ]
    said = publish.facts(run, rows, 0)
    assert ([*said.red, *said.slow, *said.worse], [row.entry for row in said.unfinished]) == ([], ["x", "y"])


def test_a_row_whose_vm_was_not_waited_for_any_longer_says_why(scene: Scene) -> None:
    """The reason of its job, as the statement reads it."""
    run = scene.run(result("red", "fail", "pass"), open_rows=["open"])
    scene.connection.execute(
        "UPDATE hub.measuring_job SET state = 'unfinished', reason = %s WHERE run_id = %s AND kind = 'test'",
        (rules.TOO_LATE, run),
    )
    assert scene.publish() == 1
    assert {"| Row | Why |", "| `open` | not measured within 20 hours after the start |"} <= set(scene.body())


@pytest.mark.parametrize(
    ("reason", "why"),
    [
        (rules.TOO_LATE, "not entered within 24 hours after the start"),
        (rules.NO_DEVICE, "no device had room within 12 hours"),
    ],
)
def test_a_measured_row_whose_entering_vm_was_given_up_says_why(scene: Scene, reason: str, why: str) -> None:
    """Of the two rows the VM left one without its line; the reason is that of the job that enters the row."""
    measured = store.Report(TEST, "open", "a line", "pass"), None, None
    run = scene.run(result("red", "fail", "pass"), measured)
    scene.connection.execute(
        "UPDATE hub.measuring_job SET state = 'unfinished', reason = %s WHERE run_id = %s AND kind = 'enter'",
        (reason, run),
    )
    assert scene.publish() == 1
    assert {"**Not finished: 1**", f"| `open` | {why} |"} <= set(scene.body())


@pytest.mark.parametrize(
    "change",
    [
        (TEST, "x", "pass", None, ran("other", OLD, "pass"), ran("x", AT, "pass")),
        (TEST, "x", "pass", None, ran("x", OLD, "pass"), ran("other", AT, "pass")),
        (TEST, "x", "fail", None, ran("x", OLD, "pass"), ran("x", AT, "pass")),
        (TEST, "x", "pass", None, ran("x", OLD, "pass"), ran("x", "0", "pass")),
        (TIME, "x", "fail", 630.0, took("x", OLD, "20.0"), took("x", AT, "13.0")),
        (TIME, "x", "fail", None, took("x", OLD, "20.0"), took("x", AT, "13.0")),
        (TIME, "x", "pass", None, took("x", OLD, "20.0"), took("x", AT, "630.0")),
        (TEST, "x", "fail", None, ran("x", OLD, "pass"), ran("x", AT, "fail") + SOON),
        (TEST, "x", "fail", None, ran("x", OLD, "fail") + SOON, ran("x", AT, "fail") + LATER),
        (TEST, "x", "fail", None, ran("x", OLD, "fail") + SOON, ran("x", AT, "fail")),
        (TEST, "x", "pass", None, ran("x", OLD, "fail") + SOON, ran("x", AT, "pass") + SOON),
        (TIME, "x", "fail", 630.0, took("x", OLD, "620.0"), took("x", AT, "630.0") + SOON),
        (TIME, "x", "fail", 630.0, took("x", OLD, "620.0"), took("x", AT, "630.0") + "soon"),
    ],
)
def test_a_line_that_is_not_the_row_its_vm_reported_is_not_finished(scene: Scene, change: tuple[Any, ...]) -> None:
    name, entry, verdict, milliseconds, was, becomes = change
    run = scene.run(
        result("red", "fail", "pass"), (store.Report(name, entry, "a line", verdict, milliseconds), was, becomes)
    )
    assert scene.publish() == 1
    assert scene.state(run)[0] == "done"
    assert becomes not in "".join(scene.github.branch().files.values())
    assert {"**Not finished: 1**", "| `x` |"} <= set(scene.body())


@pytest.mark.parametrize(
    ("change", "verdict", "milliseconds"),
    [
        (store.Change(TEST, "x", ran("x", OLD, "fail") + SOON, ran("x", AT, "pass")), "pass", None),
        (store.Change(TEST, "x", ran("x", OLD, "fail") + SOON, ran("x", AT, "fail") + SOON), "fail", None),
        (store.Change(TIME, "x", took("x", OLD, "620.0") + SOON, took("x", AT, "13.0")), "pass", 13.0),
        (store.Change(TIME, "x", took("x", OLD, "620.0") + SOON, took("x", AT, "630.0") + SOON), "fail", 630.0),
        (store.Change(TIME, "x", took("x", OLD, "620.0"), took("x", AT, "630.0")), "fail", None),
        (store.Change(TIME, "x", took("x", OLD, "620.0"), took("x", AT, "13.0")), "pass", None),
    ],
)
def test_a_good_result_ends_the_ignore_of_its_row_and_any_other_keeps_it(
    change: store.Change, verdict: str, milliseconds: float | None
) -> None:
    assert publish.sound(change, verdict, milliseconds)


@pytest.mark.parametrize(
    ("line", "at", "held", "kept"),
    [
        ("", OLD, SOON, {"", SOON}),  # an entry set the ignore, before the run or during it
        (SOON, OLD, SOON, {SOON}),  # no line loses the ignore of its row
        (SOON, OLD, "", {""}),  # an entry took it back
        ("", OLD, "", {""}),
        (SOON, OLD, LATER, {"", SOON, LATER}),  # an entry extended it, or one took it back and another set a new one
        (LATER, OLD, SOON, {"", SOON}),  # or shortened it
        ("", AT, SOON, {"", SOON}),  # develop has this run already
        (SOON, LATER, "", {"", SOON}),  # or a newer one
        ("", None, SOON, {"", SOON}),  # an ignored row that never ran
    ],
)
def test_the_ignore_of_a_row_is_the_one_of_the_list_with_its_entries(
    line: str, at: str | None, held: str, kept: set[str]
) -> None:
    def time(text: str | None) -> datetime | None:
        return datetime.fromisoformat(text) if text else None

    develop = lists.Row("x", "run" if at else "never", time(at), result="fail", ignored_until=time(held))
    was = ran("x", OLD, "fail") + line
    for until in ("", SOON, LATER):
        change = store.Change(TEST, "x", was, ran("x", AT, "fail") + until)
        assert publish.sound(change, "fail", None, develop) == (until in kept)
        change = store.Change(TEST, "x", was, ran("x", AT, "pass") + until)
        assert publish.sound(change, "pass", None, develop) == (until == "")


def test_a_red_result_of_a_row_whose_ignore_only_an_entry_changed_is_entered(scene: Scene) -> None:
    scene.develop("red", "fail", SOON)
    scene.develop("green", "pass", "")
    set_, back = ran("red", AT, "fail") + SOON, ran("green", AT, "fail")
    lines = ran("red", OLD, "fail"), ran("green", OLD, "fail") + SOON
    scene.github.develop({**files(), TESTS: RUNS + "\n".join([*lines, ""]), ENTRY: f"a mark,{SOON}"})
    scene.reads()
    scene.run(
        (store.Report(TEST, "red", "a line", "fail"), lines[0], set_),
        (store.Report(TEST, "green", "a line", "fail"), lines[1], back),
    )
    assert scene.publish() == 1
    assert scene.github.branch().files[TESTS] == RUNS + set_ + "\n" + back + "\n"
    body = scene.body()
    assert {"- Test runs: 0 green, 2 red", "**From good to bad: 1**", "| `green` |"} <= set(body)
    assert not any("Not finished: 1" in line for line in body)


TOOK_BACK = "2026-12-23T08:40:42Z"


@pytest.mark.parametrize("held", ["red", '"red"'], ids=["as it was", "changed"])
@pytest.mark.parametrize("was", ["", LATER], ids=["hidden", "told"])
@pytest.mark.parametrize("brings", ["", LATER], ids=["none", "its own"])
def test_an_ignore_an_entry_took_back_never_comes_back_with_a_new_failure(
    scene: Scene, held: str, was: str, brings: str
) -> None:
    """The line of the file still says it, and the VM that enters the results names it or not, as it was and as it is.
    The whole list decides, as its readers merge it: the failure enters and counts, or it stays out."""
    passed = f"e6d06af0,{TOOK_BACK},293.799,4,pass,,red\n"
    line, other = f"{held},{OLD},1.5,2,fail,{LATER}", ran("green", OLD, "fail")
    lists_now = {**files(), TESTS: f"{RUNS}{line}\n{other}\n", ENTRY: passed}
    scene.github.develop(lists_now)

    def red(text: str) -> tuple[str | None, datetime | None]:
        """The result and the ignore of the row in this file with the entry."""
        merged = lists.texts(TEST, text, {ENTRY.rpartition("/")[2]: passed})
        [row] = [row for row in lists.parse(TEST, merged) if row.entry == "red"]
        return row.result, row.ignored_until

    assert red(lists_now[TESTS]) == ("pass", None)
    scene.develop("red", "pass", "", TOOK_BACK)
    scene.reads()
    before, after = ran("red", OLD, "fail") + was, ran("red", AT, "fail") + brings
    scene.run((store.Report(TEST, "red", "a line", "fail"), before, after), result("green", "pass", "fail"))
    assert scene.publish() == 1
    written = scene.github.branch().files[TESTS]
    assert red(written) == ("pass" if brings else "fail", None)
    assert (line in written) == bool(brings)
    assert ("**Not finished: 1**" in scene.body()) == bool(brings)


@pytest.mark.parametrize("current", [True, False], ids=["current", "moved"])
def test_a_line_keeps_an_ignore_only_while_the_hub_knows_the_list_it_writes_to(scene: Scene, current: bool) -> None:
    """An entry the hub has not read yet may have taken the ignore back."""
    lines = ran("red", OLD, "fail") + SOON, ran("green", OLD, "fail") + SOON
    lists_now = {**files(), TESTS: RUNS + "\n".join([*lines, ""]), ENTRY: f"a mark,{SOON}"}
    scene.github.develop(lists_now)
    scene.develop("red", "fail", SOON)
    scene.develop("green", "fail", SOON)
    scene.reads()
    if not current:
        scene.github.develop({**lists_now, ENTRY.replace("e6d06af0", "00000000"): "another mark"})
    failed = ran("red", AT, "fail") + SOON
    scene.run((store.Report(TEST, "red", "a line", "fail"), lines[0], failed), result("green", "pass", "fail"))
    assert scene.publish() == 1
    entered = [failed if current else lines[0], ran("green", AT, "pass")]
    assert scene.github.branch().files[TESTS] == RUNS + "\n".join([*entered, ""])
    assert ("**Not finished: 1**" in scene.body()) != current
    assert (f"| `red` | {text.MOVED} |" in scene.body()) != current
    # the pull request stands only for the rows it holds
    assert scene.carried((TEST, "red"), (TEST, "green")) == dict.fromkeys(
        [*([(TEST, "red")] if current else []), (TEST, "green")], 7
    )


def maxima(scene: Scene, maximum: str) -> None:
    """Somebody gives both endpoints of develop's list this maximum in milliseconds."""
    held = [took(name, OLD, "50.0") + f",{maximum}," for name in ("GET /a", "GET /b")]
    scene.github.develop({**files(red="pass"), TIMES: "\n".join([MAXIMA, *held, ""])})


def refused_line(scene: Scene) -> UUID:
    """A published run: develop's list refuses its line for `GET /a` at a maximum of 500 ms and takes that for `GET /b`;
    at 10 ms it is the other way round."""
    maxima(scene, "500")
    lines = {
        name: (took(name, OLD, "50.0") + own, took(name, AT, "20.0") + own)
        for name, own in (("GET /a", ",10,"), ("GET /b", ",500,"))
    }
    run = scene.run(
        (store.Report(TIME, "GET /a", "a line", "fail"), *lines["GET /a"]),
        (store.Report(TIME, "GET /b", "a line", "pass"), *lines["GET /b"]),
        result("red", "pass", "pass"),
    )
    assert scene.publish() == 1
    return run


def test_a_pull_request_stands_only_for_the_rows_its_newest_commit_holds(scene: Scene) -> None:
    """A line the list refused is in no pull request, whichever run of it measured the row, and a refresh says it anew
    for its own commit."""
    run = refused_line(scene)
    rows = [(TIME, "GET /a"), (TIME, "GET /b"), (TEST, "red")]
    assert scene.left(run) == {TIME: ["GET /a"]}
    assert scene.carried(*rows) == {(TIME, "GET /b"): 7, (TEST, "red"): 7}
    # a later run of the pull request keeps the rows of the earlier one, and its commit does not hold that one either
    later = scene.run(result("red", "fail", "pass"))
    assert scene.publish() == 1
    assert scene.left(later) == {TIME: ["GET /a"]}
    assert scene.carried(*rows) == {(TIME, "GET /b"): 7, (TEST, "red"): 7}
    maxima(scene, "10")  # which puts the pull request into conflict
    scene.pull()
    scene.now += publish.AGAIN
    assert scene.publish() == 0
    assert scene.left(later) == {TIME: ["GET /b"]}
    assert scene.carried(*rows) == {(TIME, "GET /a"): 7, (TEST, "red"): 7}
    # an earlier version of the hub kept nothing of it
    scene.connection.execute("UPDATE hub.measuring_run SET left_out = NULL")
    assert set(scene.carried(*rows)) == set(rows)


@pytest.mark.parametrize("step", [MOVE, "PATCH pulls/7"])
def test_the_rows_of_a_new_commit_count_once_the_branch_moved_to_it(
    scene: Scene, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    """While GitHub did not move the branch, the pull request holds the rows of the commit before; a later pass that
    moves it makes those of the new one count, and the rows that need a person are stored in the same transaction. The
    text has no part in it."""
    run = refused_line(scene)
    stored: list[UUID] = []
    monkeypatch.setattr("agent_hub.measuring.renewal.keep", lambda _db, org, _now, **_named: stored.append(org))
    rows = [(TIME, "GET /a"), (TIME, "GET /b"), (TEST, "red")]
    before = {TIME: ["GET /a"]}, {(TIME, "GET /b"): 7, (TEST, "red"): 7}
    after = {TIME: ["GET /b"]}, {(TIME, "GET /a"): 7, (TEST, "red"): 7}
    maxima(scene, "10")
    scene.pull()
    scene.github.refused[step] = 502
    first = scene.github.refs[BRANCH]
    assert scene.publish() == 0
    assert (scene.github.refs[BRANCH] == first) == (step == MOVE)
    assert (scene.left(run), scene.carried(*rows)) == (before if step == MOVE else after)
    assert stored == ([] if step == MOVE else [ORG])
    for _again in range(2):  # the retry, and the send of the text once more
        scene.now += publish.AGAIN
        assert scene.publish() == 0
        assert scene.github.refs[BRANCH] == scene.state(run)[3] != first
        assert (scene.left(run), scene.carried(*rows)) == after
        assert stored == [ORG]
    assert scene.text(run) == (None, None)


def updated(scene: Scene) -> UUID:
    """A run of the row `open` that waits to update the pull request with the rows `red` and `green` of an earlier one;
    somebody renewed `red` on develop meanwhile, so the new commit does not hold that row."""
    for name in ("red", "green", "open"):
        scene.develop(name, "pass", "")
    scene.run(result("red", "fail", "pass"), result("green", "pass", "fail"), renews=True)
    assert scene.publish() == 1
    scene.pull("clean")
    scene.renewed()
    return scene.run(result("open", "pass", "pass"), renews=True)


def stands(scene: Scene) -> tuple[set[str], set[str]]:
    """The rows an open pull request holds, for the start of a renewal and for the tries of a row."""
    carried = scene.carried(*((TEST, name) for name in ("red", "green", "open")))
    tried = renewal.tried(scene.connection, ORG, scene.repo, timedelta(hours=24), scene.now)
    return {name for _list, name in carried}, {one.entry for one in tried.values() if one.pull == "open"}


BEFORE, AFTER = ({"red", "green"},) * 2, ({"green", "open"},) * 2
"""What `stands` says of the scene `updated` by the earlier commit and by the new one."""


def test_the_rows_of_a_new_run_count_once_the_branch_moved_to_its_commit(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Whatever becomes of the text: also when GitHub refuses it until the run fails. The next run keeps its rows."""
    run = updated(scene)
    stored: list[UUID] = []
    monkeypatch.setattr("agent_hub.measuring.renewal.keep", lambda _db, org, _now, **_named: stored.append(org))
    first = scene.github.refs[BRANCH]
    scene.github.refused[MOVE] = 502
    assert scene.publish() == 0
    assert (scene.state(run)[:3], scene.github.refs[BRANCH]) == (("publishing", None, None), first)
    assert (stands(scene), stored) == (BEFORE, [])
    scene.github.refused["PATCH pulls/7"] = 502
    assert scene.publish() == 0
    head = scene.github.refs[BRANCH]
    assert (scene.state(run), head != first) == (("publishing", None, 7, head), True)
    assert (stands(scene), scene.left(run), stored) == (AFTER, {TEST: ["red"]}, [ORG])
    scene.now += publish.GIVE_UP
    scene.github.refused["PATCH pulls/7"] = 502
    assert scene.publish() == 1
    assert scene.state(run) == ("failed", "github_pull_http_502", 7, head)
    assert (stands(scene), scene.left(run)) == (AFTER, {TEST: ["red"]})
    scene.run(result("red", "pass", "pass"))
    assert scene.publish() == 1
    assert ran("open", AT, "pass") in scene.github.branch().files[TESTS]


@pytest.mark.parametrize("ends", [False, True], ids=["next pass", "last pass"])
def test_a_commit_github_moved_the_branch_to_without_an_answer_counts_as_well(
    scene: Scene, monkeypatch: pytest.MonkeyPatch, ends: bool
) -> None:
    """The next pass sees it before it does anything else, and the last one looks once more."""
    run = updated(scene)
    scene.now += publish.GIVE_UP if ends else timedelta()
    answers = scene.github.request

    def request(method: str, path: str, **sent: Any) -> Any:
        answer = answers(method, path, **sent)
        if method == "PATCH" and path.endswith(f"git/refs/heads/{BRANCH}"):
            raise RuntimeError("no answer")
        return answer

    with monkeypatch.context() as patched:
        patched.setattr(scene.github, "request", request)
        assert scene.publish() == int(ends)
    head = scene.github.refs[BRANCH]
    if not ends:
        assert (scene.state(run), stands(scene)) == (("publishing", None, None, head), BEFORE)
        scene.github.refused["POST git/trees"] = 502
        assert scene.publish() == 0
    expected = ("failed", "github_failed") if ends else ("publishing", None)
    assert (scene.state(run), stands(scene)) == ((*expected, 7, head), AFTER)


def without_its_ignore(scene: Scene) -> UUID:
    """A run with a good row and a red one whose line lost the ignore the row has on develop, so it stays out."""
    scene.develop("red", "fail", SOON)
    lines = ran("red", OLD, "fail") + SOON, ran("red", AT, "fail")
    return scene.run((store.Report(TEST, "red", "a line", "fail"), *lines), result("green", "pass", "fail"))


def takes_back(scene: Scene) -> None:
    """Somebody takes the ignore of `red` back on develop, and the hub reads it."""
    scene.connection.execute("UPDATE hub.core_list_row SET ignored_until = NULL WHERE entry = 'red'")


def test_a_pull_request_never_stands_for_a_line_that_fits_only_after_its_commit(scene: Scene) -> None:
    run = without_its_ignore(scene)
    red, green = (TEST, "red"), (TEST, "green")
    assert scene.publish() == 1
    assert ran("red", AT, "fail") not in scene.github.branch().files[TESTS]
    for _looks in range(2):
        assert scene.left(run) == {TEST: ["red"]}
        assert scene.carried(red, green) == {green: 7}
        takes_back(scene)
    scene.connection.execute("UPDATE hub.measuring_run SET left_out = NULL")
    assert scene.carried(red, green) == {red: 7, green: 7}  # the line alone is sound by now


def test_the_text_and_the_commit_are_made_from_the_same_state_of_the_lists(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Somebody takes an ignore back between the two reads: the row stays out of the commit, and the text says so."""
    run = without_its_ignore(scene)
    read = publish.changes

    def meanwhile(*asked: Any) -> publish.Changes:
        found = read(*asked)
        takes_back(scene)
        return found

    monkeypatch.setattr(publish, "changes", meanwhile)
    assert scene.publish() == 1
    assert ran("red", AT, "fail") not in scene.github.branch().files[TESTS]
    assert {"- Test runs: 1 green, 0 red", "**Not finished: 1**", "| `red` |"} <= set(scene.body())
    assert scene.left(run) == {TEST: ["red"]}


def readers(path: str, found: dict[str, str]) -> lists.Row:
    """The one row of the list `path` among the files of a commit, as every reader merges it with its entries."""
    name, folder = (TEST if path == TESTS else TIME), path.removesuffix(".csv") + "/"
    entries = {one.removeprefix(folder): content for one, content in found.items() if one.startswith(folder)}
    [row] = lists.parse(name, lists.texts(name, found[path], entries))
    return row


TASK = "01a2b852-4481-792b-b74a-ad21e12f5c24"


@pytest.mark.parametrize("why", ["", TASK, "506.2 ms: SELECT 1"], ids=["none", "task", "overrun"])
def test_a_good_night_ends_an_ignore_for_the_next_failures_as_well(scene: Scene, why: str) -> None:
    """The entry still says the ignore, and the good run stands in the file alone, where the next night's failure takes
    its place: that failure counts, and so does the one after it."""
    entry = f"{TESTS.removesuffix('.csv')}/20261220T020000Z-e6d06af0.csv"
    said = f"{f'e6d06af0 {why}'.rstrip()},{OLD},1.5,2,fail,{LATER},red\n"
    develop = {**files(), TESTS: f"{RUNS}{ran('red', OLD, 'fail')}\n", entry: said}
    assert readers(TESTS, develop).ignored_until == datetime.fromisoformat(LATER)
    scene.develop("red", "fail", LATER)
    for day, verdict in ((25, "pass"), (26, "fail"), (27, "fail")):
        scene.github.develop(develop)
        scene.reads()
        at, was = f"2026-12-{day}T01:00:00Z", develop[TESTS].split("\n")[1]
        # a script keeps the time of the row with a run that is not good, whether it has come or not
        becomes = ran("red", at, verdict) + ("" if verdict == "pass" else was.rpartition(",")[2])
        scene.run((store.Report(TEST, "red", "a line", verdict), was, becomes))
        assert scene.publish() == 1
        develop = scene.github.branch().files
        scene.github.pulls[-1]["state"] = "closed"
        row = readers(TESTS, develop)
        assert (row.at, row.result, rules.ignored(row, scene.now)) == (datetime.fromisoformat(at), verdict, False)
        scene.connection.execute(
            "UPDATE hub.core_list_row SET at = %s, result = %s, ignored_until = %s WHERE entry = 'red'",
            (row.at, row.result, row.ignored_until),
        )


@pytest.mark.parametrize("why", [TASK, "506.2 ms: SELECT 1"], ids=["task", "overrun"])
def test_a_measured_failure_keeps_the_ignore_of_a_task_and_none_of_an_overrun(scene: Scene, why: str) -> None:
    """Also when the script of the repository carried the time onto its line, which says no reason."""
    entry = f"{TESTS.removesuffix('.csv')}/20261226T020000Z-e6d06af0.csv"
    at, was = "2026-12-26T01:00:00Z", ran("red", OLD, "pass")
    said = f"e6d06af0 {why},{at},1.5,2,fail,2026-12-28T00:00:00Z,red\n"
    scene.github.develop({**files(), TESTS: f"{RUNS}{was}\n", entry: said})
    scene.develop("red", "fail", "2026-12-28T00:00:00Z", at)
    scene.reads()
    failed = ran("red", AT, "fail") + "2026-12-28T00:00:00Z"
    scene.run((store.Report(TEST, "red", "a line", "fail"), was, failed))
    assert scene.publish() == 1
    row = readers(TESTS, scene.github.branch().files)
    assert (row.at, rules.ignored(row, scene.now)) == (NOW, why == TASK)


@pytest.mark.parametrize("beside", [True, False], ids=["entries", "the file alone"])
@pytest.mark.parametrize(("before", "holds"), [("185.5", False), ("620.0", True)])
def test_a_new_overrun_takes_no_ignore_of_one_it_left(scene: Scene, before: str, holds: bool, beside: bool) -> None:
    """185.5 ms was over the former 100 ms when somebody ignored the row, and is within its 500 ms now."""
    was, becomes = took("GET /a", OLD, before) + LATER, took("GET /a", AT, "630.0") + LATER
    folder = {f"{TIMES.removesuffix('.csv')}/README.md": "What these files are."} if beside else {}
    scene.github.develop({**files(), TIMES: f"{ENDPOINTS}{was}\n", **folder})
    scene.connection.execute(
        "INSERT INTO hub.core_list_row (org_id, repo_id, branch, list, entry, state, at, duration, ignored_until)"
        " VALUES (%s, %s, 'develop', %s, 'GET /a', 'run', %s, %s, %s)",
        (ORG, scene.repo, TIME, OLD, float(before), LATER),
    )
    scene.reads()
    scene.run((store.Report(TIME, "GET /a", "a line", "fail", 630.0), was, becomes))
    assert scene.publish() == 1
    row = lists.row_of(TIME, scene.github.branch().files[TIMES].split("\n")[1])
    assert row is not None
    assert (row.duration, rules.ignored(row, scene.now)) == (630.0, holds)
    assert "- Not finished: 0" in scene.body()


def test_an_overrun_enters_once_its_row_has_left_the_one_before(scene: Scene) -> None:
    """The hub writes the time of its run with the first overrun. Then a person raises the maximum, and the script of
    the repository leaves that time out of the line of the next one (`scripts/response_times.py`, `merged`)."""
    default, raised = ",500,", ",900,It waits."
    develop = {
        **files(),
        TIMES: f"{MAXIMA}\n{took('GET /a', OLD, '20.0')}{default}\n",
        f"{TIMES.removesuffix('.csv')}/README.md": "What these files are.",
    }
    scene.connection.execute(
        "INSERT INTO hub.core_list_row (org_id, repo_id, branch, list, entry, state, at, duration, maximum)"
        " VALUES (%s, %s, 'develop', %s, 'GET /a', 'run', %s, 20.0, 500)",
        (ORG, scene.repo, TIME, OLD),
    )
    first, second, third = (f"2026-12-{day}T01:00:00Z" for day in (24, 25, 26))
    for at, milliseconds, own, keeps, writes in (
        (first, "630.0", default, "", first),
        (second, "950.0", raised, "", second),
        (third, "960.0", raised, second, third),  # the row has not left this one, so the script keeps its time
    ):
        line = develop[TIMES].split("\n")[1]
        was = ",".join(line.split(",")[:4]) + own
        develop = {**develop, TIMES: f"{MAXIMA}\n{was}\n"}
        scene.github.develop(develop)
        scene.reads()
        limit = float(own.split(",")[1])
        scene.connection.execute("UPDATE hub.core_list_row SET maximum = %s WHERE entry = 'GET /a'", (limit,))
        becomes = took("GET /a", at, milliseconds) + keeps + own
        scene.run((store.Report(TIME, "GET /a", "a line", "fail", float(milliseconds)), was, becomes))
        assert scene.publish() == 1
        body = str(scene.github.pulls[-1]["body"]).split("\n")
        assert {"- Not finished: 0", "- Endpoints and pages: 0 within their maximum, 1 over it"} <= set(body)
        develop = scene.github.branch().files
        scene.github.pulls[-1]["state"] = "closed"
        assert develop[TIMES].split("\n")[1] == took("GET /a", at, milliseconds) + writes + own
        [row] = lists.parse(TIME, develop[TIMES])
        assert (row.duration, rules.good(row), rules.ignored(row, scene.now)) == (float(milliseconds), False, False)
        scene.connection.execute(
            "UPDATE hub.core_list_row SET at = %s, duration = %s, ignored_until = %s WHERE entry = 'GET /a'",
            (row.at, row.duration, row.ignored_until),
        )


@pytest.mark.parametrize(
    ("said", "held", "until", "maxima", "brings"),
    [
        # an entry of an older run says the time, and the file repeats it
        (("2026-12-19T01:00:00Z", "80.0"), "700.0", LATER, (500, 900), ""),
        (("2026-12-19T01:00:00Z", "80.0"), "700.0", LATER, (500, 900), LATER),
        (("2026-12-19T01:00:00Z", "920.0"), "700.0", LATER, (500, 900), ""),
        (("2026-12-19T01:00:00Z", "920.0"), "700.0", LATER, (500, 900), LATER),
        # only an entry says it
        ((OLD, "630.0"), "630.0", "", (500, 900), ""),
        ((OLD, "630.0"), "630.0", "", (500, 900), LATER),
        # the file has the time of its own run, which ended that of the entry
        (("2026-12-19T01:00:00Z", "920.0"), "700.0", OLD, (900, 500), ""),
    ],
)
def test_a_line_enters_and_counts_whatever_maximum_its_row_got_during_the_run(
    scene: Scene, *, said: tuple[str, str], held: str, until: str, maxima: tuple[int, int], brings: str
) -> None:
    """The VM measured with the maximum from before, and its script carried the time of the row or left it out."""
    before, now = maxima
    was = took("GET /a", OLD, held) + until
    entry = f"{TIMES.removesuffix('.csv')}/20261220T020000Z-e6d06af0.csv"
    develop = {
        **files(),
        TIMES: f"{MAXIMA}\n{was},{now},It waits.\n",
        entry: f"e6d06af0,{said[0]},{said[1]},{LATER},GET /a\n",
    }
    row = readers(TIMES, develop)
    assert (row.duration, row.ignored_until) == (float(held), datetime.fromisoformat(until or LATER))
    scene.github.develop(develop)
    scene.connection.execute(
        "INSERT INTO hub.core_list_row (org_id, repo_id, branch, list, entry, state, at, duration, ignored_until,"
        " maximum) VALUES (%s, %s, 'develop', %s, 'GET /a', 'run', %s, %s, %s, %s)",
        (ORG, scene.repo, TIME, row.at, row.duration, row.ignored_until, now),
    )
    scene.reads()
    becomes = took("GET /a", AT, "950.0") + f"{brings},{before},It waits."
    report = store.Report(TIME, "GET /a", "a line", "fail", 950.0)
    scene.run((report, f"{was},{before},It waits.", becomes))
    assert scene.publish() == 1
    assert "- Not finished: 0" in scene.body()
    found = scene.github.branch().files
    assert found[TIMES] == f"{MAXIMA}\n{took('GET /a', AT, '950.0')}{AT},{now},It waits.\n"
    row = readers(TIMES, found)
    assert (row.duration, rules.good(row), rules.ignored(row, scene.now)) == (950.0, False, False)


@pytest.mark.parametrize("beside", [True, False], ids=["entries", "the file alone"])
@pytest.mark.parametrize("name", [TEST, TIME])
def test_a_bad_run_counts_for_every_reader_whatever_time_it_names(
    scene: Scene, monkeypatch: pytest.MonkeyPatch, name: str, beside: bool
) -> None:
    """The clock of the VM is a day ahead of the hub's, and the run takes the place of a good one that ended what an
    entry still says. The readers are the page of the owner and the checks of the lists (`scripts/`)."""
    monkeypatch.syspath_prepend(str(SCRIPTS))
    checks = importlib.import_module("heavy_results_check")
    path, head = (TESTS, RUNS) if name == TEST else (TIMES, ENDPOINTS)
    at = "2026-12-28T01:00:00Z"
    if name == TEST:
        was, becomes = ran("x", OLD, "pass"), ran("x", at, "fail")
        report, said = store.Report(TEST, "x", "a line", "fail"), "2026-12-19T01:00:00Z,1.5,2,fail"
    else:
        was, becomes = took("x", OLD, "20.0"), took("x", at, "630.0")
        report, said = store.Report(TIME, "x", "a line", "fail", 630.0), "2026-12-19T01:00:00Z,630.0"
    entry = {f"{path.removesuffix('.csv')}/20261219T020000Z-e6d06af0.csv": f"e6d06af0,{said},{LATER},x\n"}
    scene.github.develop({**files(), path: f"{head}{was}\n", **(entry if beside else {})})
    scene.run((report, was, becomes))
    assert scene.publish() == 1
    found = scene.github.branch().files
    assert found[path] == f"{head}{becomes}{f'{scene.now:%Y-%m-%dT%H:%M:%SZ}' if beside else ''}\n"
    row = readers(path, found)
    assert (row.at, rules.good(row)) == (datetime.fromisoformat(at), False)
    # the checks read the time as it is written, from the moment of the commit on
    until = "" if row.ignored_until is None else f"{row.ignored_until:%Y-%m-%dT%H:%M:%SZ}"
    assert checks.results.times.ignored(until, scene.now) == (None, "")
    scene.connection.execute("UPDATE hub.core_repo SET coordinated = true WHERE id = %s", (scene.repo,))
    scene.connection.execute(
        "INSERT INTO hub.core_branch (id, org_id, repo_id, name, listed_at) VALUES (%s, %s, %s, 'develop', %s)",
        (UUID(uuid7()), ORG, scene.repo, NOW),
    )
    scene.develop("any", "pass", "")  # the list of the test runs is there
    scene.connection.execute(
        "INSERT INTO hub.core_list_row (org_id, repo_id, branch, list, entry, state, at, duration, result,"
        " ignored_until) VALUES (%s, %s, 'develop', %s, 'x', 'run', %s, %s, %s, %s)",
        (ORG, scene.repo, name, row.at, row.duration, row.result, row.ignored_until),
    )
    judged = scene.connection.execute(
        "WITH " + owner.LISTED + ", " + owner.JUDGED.replace("{where}", "AND e.entry = 'x'") + " SELECT verdict, slow"
        " FROM judged",
        owner._params(ORG, CORE.partition("/")[0], scene.now),
    ).fetchall()
    assert judged == [("red", False) if name == TEST else ("due", True)]


@pytest.mark.parametrize(
    ("line", "held", "at", "taken"),
    [
        ("630.0", ("630.0", 900.0), OLD, True),
        ("630.0", ("630.0", 500.0), OLD, False),  # still over the maximum of develop
        ("630.0", ("20.0", 900.0), OLD, False),  # never an overrun
        ("20.0", ("630.0", 900.0), OLD, True),  # the list with its entries decides, not the line of the file
        ("630.0", None, OLD, True),  # the hub holds no row
        ("20.0", None, OLD, False),
        ("630.0", ("950.0", 900.0), AT, True),  # develop has this run already
    ],
)
def test_a_line_leaves_out_an_ignore_only_when_its_row_has_left_the_overrun(
    line: str, held: tuple[str, float] | None, at: str, taken: bool
) -> None:
    own = ",900,It waits."
    until = datetime.fromisoformat(SOON)
    develop = None
    if held is not None:
        ran_at, (value, limit) = datetime.fromisoformat(at), held
        develop = lists.Row("x", "run", ran_at, float(value), ignored_until=until, maximum=limit)
    was = took("x", OLD, line) + SOON + own
    for brings, sound in (("", taken), (SOON, True), (LATER, False)):
        change = store.Change(TIME, "x", was, took("x", AT, "950.0") + brings + own)
        assert publish.sound(change, "fail", 950.0, develop) == sound


def test_a_red_result_stays_when_somebody_ignored_its_row_during_the_run(scene: Scene) -> None:
    """Also that of an earlier run in the same pull request."""
    scene.run(result("red", "fail", "pass"))
    assert scene.publish() == 1
    scene.develop("red", "pass", SOON)
    scene.develop("green", "fail", SOON)
    scene.run(result("green", "fail", "fail"))
    assert scene.publish() == 1
    lines = scene.github.branch().files[TESTS].split("\n")
    assert lines[1:3] == [ran("red", AT, "fail"), ran("green", AT, "fail")]


def test_a_line_that_is_not_sound_never_hides_the_result_of_an_earlier_run(scene: Scene) -> None:
    scene.run(result("red", "fail", "pass"))
    assert scene.publish() == 1
    scene.run(
        result("green", "pass", "fail"),
        (store.Report(TEST, "red", "a line", "pass"), ran("red", OLD, "pass"), ran("red", AT, "pass") + LATER),
    )
    assert scene.publish() == 1
    lines = scene.github.branch().files[TESTS].split("\n")
    assert lines[1:3] == [ran("red", AT, "fail"), ran("green", AT, "pass")]
    assert "- Rows of earlier runs in this pull request that this run did not renew: 1" in scene.body()


def test_a_row_was_before_the_run_what_the_list_said_with_its_entries() -> None:
    """An entry may be newer than the line of the file (ADR-3245)."""
    run = publish.Run(UUID(uuid7()), ORG, ORG, CORE, "a" * 40, False, NOW, NOW)
    earlier, later = NOW - timedelta(days=1), NOW + timedelta(days=1)

    def test(name: str, line: str, held: str, at: datetime | None) -> tuple[Any, ...]:
        return (
            TEST,
            name,
            "fail",
            None,
            ran(name, OLD, line),
            ran(name, AT, "fail"),
            True,
            None,
            "run",
            at,
            1.5,
            held,
            None,
            False,
            None,
        )

    def time(name: str, line: str, held: float) -> tuple[Any, ...]:
        lines = took(name, OLD, line), took(name, AT, "630.0")
        return TIME, name, "fail", 630.0, *lines, True, None, "run", earlier, held, None, None, False, None

    rows = [
        test("passed in an entry", "fail", "pass", earlier),
        test("failed in an entry", "pass", "fail", earlier),
        test("the list has this run", "pass", "fail", NOW),
        test("the list has a newer run", "fail", "pass", later),
        time("GET /fast", "650.0", 20.0),
        time("GET /slow", "20.0", 650.0),
    ]
    worse = [row.entry for row in publish.facts(run, rows, 0).worse]
    assert worse == ["passed in an entry", "the list has this run", "GET /fast"]


@pytest.mark.parametrize(("read", "written", "worse"), [(900.0, 500, []), (500.0, 900, ["GET /a"])])
def test_the_row_from_before_the_run_is_judged_by_the_maximum_of_the_written_line(
    read: float, written: int, worse: list[str]
) -> None:
    """The hub had `read` another maximum with develop's row, which held 650 ms."""
    run = publish.Run(UUID(uuid7()), ORG, ORG, CORE, "a" * 40, False, NOW, NOW)
    lines = took("GET /a", OLD, "650.0") + ",500,", took("GET /a", AT, "950.0") + ",500,"
    held = "run", NOW - timedelta(days=1), 650.0, None, None, False, read
    row = (TIME, "GET /a", "fail", 950.0, *lines, True, None, *held)
    entered = {(TIME, "GET /a"): took("GET /a", AT, "950.0") + f",{written},"}
    found = publish.facts(run, [row], 0, None, entered)
    assert ([one.entry for one in found.slow], [one.entry for one in found.worse]) == (["GET /a"], worse)


def test_the_largest_night_is_written_within_the_bound_of_a_statement(scene: Scene) -> None:
    """All the rows the run may enter in one VM; a statement over its maximum fails every hub test."""
    names = [f"run {number}" for number in range(rules.MAX_ROWS)]
    scene.github.develop(files(**dict.fromkeys(names, "pass")))
    run = scene.run(*(result(name, "pass", "pass") for name in names))
    assert scene.publish() == 1
    assert scene.state(run)[0] == "done"
    assert f"- Test runs: {rules.MAX_ROWS} green, 0 red" in scene.body()


def test_the_look_for_conflicts_finds_the_newest_run_among_thousands(scene: Scene, migrated_db: HubDatabase) -> None:
    """The hub deletes no run, so the statement reads past those of years: 1,000 nights of five repositories, each with
    an open pull request in conflict, and 200 runs by hand per repository within the last 72 hours. The provider's look
    for a refresh that is still open finds that of the newest run among the same rows, and a refresh keeps its commit
    there. GitHub takes the text for the first time beside the time an earlier text left, past or ahead, and then once
    more, which clears it. The slowest call of each is a row of the response times: `WORK measuring.conflicts`,
    `WORK measuring.pending`, `WORK measuring.refreshed` and `WORK measuring.told` (`tests.platform.hub.measured`)."""
    repos = [scene.repo, *(UUID(uuid7()) for _ in range(4))]
    for number, repo in enumerate(repos[1:]):
        scene.connection.execute(
            "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at) VALUES (%s, %s, %s, %s)",
            (repo, ORG, f"dfxswiss/volume-{number}", NOW),
        )
    seeds = (("make_interval(days => n)", 1000, True), ("make_interval(mins => 20 * n)", 200, False))
    for repo in repos:
        for ago, count, night in seeds:
            for first in range(1, count + 1, 200):  # each statement of the seed within the bound as well
                scene.connection.execute(
                    "INSERT INTO hub.measuring_run (id, org_id, repo_id, head, night, started_by, state, commit_sha,"
                    f" number, created_at, ended_at) SELECT gen_random_uuid(), %(org)s, %(repo)s, %(head)s,"
                    f" CASE WHEN %(night)s THEN date '2026-12-27' - n END, CASE WHEN NOT %(night)s THEN %(org)s END,"
                    f" 'done', %(head)s, 7, %(now)s - {ago}, %(now)s - {ago}"
                    " FROM generate_series(%(first)s::int, %(first)s::int + 199) AS n",
                    {"org": ORG, "repo": repo, "head": "a" * 40, "night": night, "now": NOW, "first": first},
                )
        scene.connection.execute(
            "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
            " created_at, updated_at, class, counted, merge_ready, release, read_at, written_by, mergeable,"
            " mergeable_current, mergeable_head_sha) VALUES (%s, %s, %s, 7, 'a run', 'app', false, 'open', 'develop',"
            " %s, %s, %s, %s, 'waiting', true, false, false, %s, 'reconcile', 'conflict', true, %s)",
            (UUID(uuid7()), ORG, repo, BRANCH, "a" * 40, NOW, NOW, NOW, "a" * 40),
        )
    quiet(migrated_db, "hub.measuring_run", "hub.core_pull", "hub.measuring_job")
    for _ in range(10):
        started = time.perf_counter()
        found = scene.connection.execute(publish._CONFLICTS, (NOW, NOW - SERVES, NOW)).fetchall()
        measured("measuring.conflicts", time.perf_counter() - started, "6,000 runs")
        assert len(found) == len(repos)
        assert {(row[2], row[6]) for row in found} == {(repo, NOW - timedelta(minutes=20)) for repo in repos}
    scene.connection.execute(
        "UPDATE hub.measuring_run SET follows_sha = %s, text_base = %s, text_sha = commit_sha, open_text = 'a text'"
        " WHERE created_at = %s",
        ("b" * 40, "c" * 40, NOW - timedelta(minutes=20)),
    )
    for _ in range(10):
        started = time.perf_counter()
        row = scene.connection.execute(PENDING, (ORG, CORE, "a" * 40, 7, NOW - SERVES, NOW)).fetchone()
        measured("measuring.pending", time.perf_counter() - started, "6,000 runs")
        assert row == (1,)
    newest, commits = found[0][0], ["a" * 40, *(f"{number:040x}" for number in range(10))]
    for follows, commit in pairwise(commits):
        started = time.perf_counter()
        kept = store.refreshed(
            scene.connection, newest, commit, "a text", follows=follows, base="c" * 40, left_out={TEST: [commit]}
        )
        measured("measuring.refreshed", time.perf_counter() - started, "6,000 runs")
        assert kept
        assert not store.on_branch(scene.connection, newest, follows, 7)  # the run has a newer commit
        assert scene.left(newest) != {TEST: [commit]}
        started = time.perf_counter()
        moved = store.on_branch(scene.connection, newest, commit, 7)
        measured("measuring.refreshed", time.perf_counter() - started, "on_branch, 6,000 runs")
        assert moved
        assert scene.left(newest) == {TEST: [commit]}
        assert not store.on_branch(scene.connection, newest, commit, 7)  # a pass before did it
    assert not store.refreshed(scene.connection, newest, "d" * 40, "a text", follows="a" * 40, base="c" * 40)
    due = NOW + publish.AGAIN
    for number in range(10):
        left = NOW + timedelta(hours=1 if number % 2 else -1)
        scene.connection.execute(
            "UPDATE hub.measuring_run SET text_base = %s, text_sha = commit_sha, open_text = 'a text',"
            " text_again_at = %s WHERE id = %s",
            ("c" * 40, left, newest),
        )
        for now, kept_text in ((NOW, (None, commits[-1], "a text", due)), (due, (None, None, None, None))):
            started = time.perf_counter()
            store.told(scene.connection, newest, commits[-1], now, now + publish.AGAIN)
            measured("measuring.told", time.perf_counter() - started, "6,000 runs")
            row = scene.connection.execute(
                "SELECT text_base, text_sha, open_text, text_again_at FROM hub.measuring_run WHERE id = %s", (newest,)
            ).fetchone()
            assert row == kept_text
    keeps_its_commits(scene, newest, commits)


def keeps_its_commits(scene: Scene, newest: UUID, commits: Sequence[str]) -> None:
    """The run has not ended and keeps one commit after the other; each call goes to `WORK measuring.refreshed`."""
    scene.connection.execute(
        "UPDATE hub.measuring_run SET state = 'publishing', ended_at = NULL, number = NULL, left_out = NULL"
        " WHERE id = %s",
        (newest,),
    )
    assert not store.on_branch(scene.connection, newest, commits[-1], 7)  # an earlier version kept nothing with it
    for commit in commits[1:]:  # the commits of a run that has not ended
        started = time.perf_counter()
        store.wrote(scene.connection, newest, commit, {TEST: [commit]})
        measured("measuring.refreshed", time.perf_counter() - started, "wrote, 6,000 runs")
        assert scene.left(newest) != {TEST: [commit]}
        assert store.on_branch(scene.connection, newest, commit, 7)
        assert (scene.state(newest), scene.left(newest)) == (("publishing", None, 7, commit), {TEST: [commit]})
    assert store.on_branch(scene.connection, newest, commits[-1], 8)  # another open pull request of the same branch
    assert (scene.state(newest)[2], scene.left(newest)) == (8, {TEST: [commits[-1]]})
