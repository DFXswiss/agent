"""The tests a repository skips by a marker in its code (ADR-3234, `agent_hub.pulls.skips`): which marker counts in each
convention the core repositories use, the archive of a commit read as a stream, and the job on a real PostgreSQL with
GitHub's archive host as a double. No repository here is real."""

from __future__ import annotations

import io
import logging
import tarfile
import time
from collections.abc import Callable
from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from agent_hub import github_access
from agent_hub.measuring import sources
from agent_hub.measuring.writer import NotWritten
from agent_hub.pulls import jobs, skips
from agent_hub.pulls.skips import FAILING, FIXME, SKIP, TODO
from agent_hub.registry import JOBS, concat_sequences
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.pulls.routes.support import SHA_A, SHA_B, Seed

SPEC, PY = "web/tests/a.test.ts", "tests/test_a.py"


def found(text: str, path: str = SPEC) -> list[tuple[int, str]]:
    return list(skips.markers(path, text.encode()))


# --- what counts ----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        ("it.skip('a', () => {});", SKIP),
        ('  test.skip("a", async () => {});', SKIP),
        ("describe.skip(`a`, () => {});", SKIP),
        ("it.skip(\n  'a long name',\n  () => {});", SKIP),
        ("it.skip.each([1, 2])('a %s', () => {});", SKIP),
        ("test.describe.skip('a', () => {});", SKIP),
        ("test.describe.parallel.skip('a', () => {});", SKIP),
        ("test.skip(true, 'why');", SKIP),
        ("xit('a', () => {});", SKIP),
        ("xdescribe('a', () => {});", SKIP),
        ("it.todo('a');", TODO),
        ("test.fixme('a', async () => {});", FIXME),
        ("it.failing('a', () => {});", FAILING),
        ("it.fails('a', () => {});", FAILING),
    ],
)
def test_a_marker_of_the_javascript_runners_counts(text: str, kind: str) -> None:
    assert found(f"import x from 'x';\n{text}\n") == [(2, kind)]


@pytest.mark.parametrize(
    "text",
    [
        "test.skip(!process.env.STACK, 'needs the stack');",
        "test.skip(({ browserName }) => browserName !== 'chromium', 'why');",
        "const run = ready ? describe : describe.skip;",
        "describe.skipIf(!ready)('a', () => {});",
        "it.runIf(ready)('a', () => {});",
        "it('a', () => {});",
        "// it.skip('a', () => {});",
        "expect('it.skip').toBe(1);",
        "context.fail('a');",
        "test.fail();",
    ],
)
def test_a_condition_a_comment_and_another_call_count_not(text: str) -> None:
    assert found(text) == []


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        ("@pytest.mark.skip\ndef test_a(): ...", SKIP),
        ('@pytest.mark.skip(reason="why")\ndef test_a(): ...', SKIP),
        ('    @pytest.mark.skip("why")\n    def test_a(self): ...', SKIP),
        ('pytestmark = pytest.mark.skip(reason="why")', SKIP),
        ("pytestmark = [pytest.mark.skip]", SKIP),
        ("@pytest.mark.xfail\ndef test_a(): ...", FAILING),
        ("@pytest.mark.xfail()\ndef test_a(): ...", FAILING),
        ('@pytest.mark.xfail(reason="why", strict=True)\ndef test_a(): ...', FAILING),
        ('@unittest.skip("why")\ndef test_a(self): ...', SKIP),
        ("@unittest.expectedFailure\ndef test_a(self): ...", FAILING),
    ],
)
def test_a_marker_of_the_python_runners_counts(text: str, kind: str) -> None:
    assert found(f"import pytest\n{text}\n", PY) == [(2, kind)]


@pytest.mark.parametrize(
    "text",
    [
        '@pytest.mark.skipif(sys.platform == "win32", reason="why")',
        '@pytest.mark.xfail(sys.platform == "win32", reason="why")',
        '    pytest.skip("no tool here")',
        '@unittest.skipIf(True, "why")',
        "@pytest.mark.parametrize('x', [1])",
        "# @pytest.mark.skip",
    ],
)
def test_a_python_condition_and_a_skip_at_run_time_count_not(text: str) -> None:
    assert found(text, PY) == []


def test_a_marker_in_a_branch_of_a_condition_counts_not() -> None:
    assert found("if (!ready) {\n\n  // why\n  it.skip('a', () => {});\n} else {\n  it.skip('b', () => {});\n}") == []
    assert found("if (ready) {\n  describe('group', () => {\n    it.skip('a', () => {});\n  });\n}") == []
    assert found("describe('group', () => {\n  if (x) y();\n  it.skip('a', () => {});\n});") == [(3, SKIP)]
    assert found("  it.skip('a', () => {});\n") == [(1, SKIP)]  # nothing stands above it


def test_a_marker_after_a_condition_over_several_lines_counts_not() -> None:
    assert found("if (\n  a &&\n  b\n) {\n  it.skip('a', () => {});\n}") == []
    other = "if (a) {\n} else if (\n  b\n) {\n  describe('g', () => {\n    it.skip('a', () => {});\n  });\n}"
    assert found(other) == []
    assert found("if (\n    a\n    and b\n):\n    @pytest.mark.skip\n    def test_a(): ...", PY) == []
    # another call over several lines is no condition, and neither is one that ended above
    assert found("describe(\n  'g',\n  () => {\n    it.skip('a', () => {});\n  },\n);") == [(4, SKIP)]
    ended = "if (\n  a\n) {\n  b();\n}\nit('a', ({\n  page,\n}) => {\n  it.skip('b', () => {});\n});"
    assert found(ended) == [(9, SKIP)]


def test_a_marker_in_a_comment_or_a_docstring_counts_not() -> None:
    assert found("/*\nit.skip('a', () => {});\n*/\nit.skip('b', () => {});") == [(4, SKIP)]
    assert found("/**\n  it.skip('a', () => {});\n */\nconst a = 'x /* y';\nit.skip('b', () => {});") == [(5, SKIP)]
    assert found("// don't /* open\nconst all = `src/*`;\nit.skip('b', () => {});") == [(3, SKIP)]
    for quote in ('"""', "'''"):
        text = f"def a():\n    {quote}Why.\n\n    @pytest.mark.skip\n    {quote}\n\n\n@pytest.mark.skip\n"
        assert found(text, PY) == [(8, SKIP)]
    assert found('A = \'"""\'  # it\'s """\n@pytest.mark.skip\n', PY) == [(2, SKIP)]


@pytest.mark.parametrize(
    ("path", "unit"),
    [
        (SPEC, " /* \n"),
        (SPEC, "\\'"),
        (SPEC, '\\"'),
        (SPEC, "\\`"),
        (SPEC, "\\' /**/ "),
        (SPEC, "don't\n"),
        (SPEC, "[=/]"),
        (SPEC, "=/["),
        (SPEC, "(\n"),
        (SPEC, "`"),
        (SPEC, "`${"),
        (SPEC, "`${`}"),
        (SPEC, "{"),
        (SPEC, "}"),
        (SPEC, "/*"),
        (SPEC, "x/*"),
        (SPEC, "x/**/"),
        (SPEC, "=/a//**/"),
        (PY, '\\"""\n'),
        (PY, "\\'''\n"),
        (PY, "\\'"),
    ],
)
def test_what_nothing_closes_is_read_once(path: str, unit: str) -> None:
    """E-87: the search holds the hub's other threads. Read anew from each opening, this file takes many seconds; the
    time of the second reading is printed and judged by no test (ADR-3753)."""
    marker = "it.skip('a', () => {});\n" if path == SPEC else "@pytest.mark.skip\n"
    kinds = found(marker + unit * 60_000 + "\\", path)
    began = time.thread_time()
    assert kinds == found(marker + unit * 60_000 + "\\", path) == [(1, SKIP)]
    print(f"the second reading of {unit!r}: {(time.thread_time() - began) * 1000:.1f} ms of thread time")


def test_what_nothing_closes_hides_neither_a_marker_nor_a_comment() -> None:
    marker = "\nit.skip('b', () => {});"
    assert found("const a = `src /* b`;" + marker) == [(2, SKIP)]
    assert found("const a = `one\n  /* two`;" + marker) == [(3, SKIP)]
    inside = "const a = `src /* b`;\nif (a) {\n// why\n  it.skip('b', () => {});\n}"
    assert found(inside) == []
    assert found(inside.replace("if (a)", "describe('c', () =>")) == [(4, SKIP)]
    for line in ("const a = /'/;", "<b>don't</b>", "const a = `one\n  two`;", r"const a = /\'/;"):
        assert found(line + marker) == [(line.count("\n") + 2, SKIP)], line
        # a backtick in the comment pairs with none before it
        assert found(f"{line} /* why `x`{marker}\n*/{marker}") == [(line.count("\n") + 4, SKIP)], line


@pytest.mark.parametrize(
    "line",
    [
        r"const a = /\'[^']+/;",
        r'const a = /\"[^"]+/;',
        "a.replace(/'/g, b);",
        "a.match(\n  /[/']/,\n);",
        "return /'/;",
        "const a = (b) => /'/;",
        r"const a = /https?:\/\/'/;",
        "const a = /[/;",  # nothing closes it, so the comment behind it is one
        "const a = b / c;",
        "const a = /'//* don't */;",
        "const a = /foo//*note*/;",
        "const a = /`/g;",
        "const a = b - /'/;",
        "f(/'/, b! / 3); /* c */ f(/'/);",
        "const a = `${/`/}'`;",
        "const a = `${{ b: `}` }.b}'` / 2;",
    ],
)
def test_a_quote_in_a_regular_expression_opens_no_string(line: str) -> None:
    marker = "\nit.skip('a', () => {});"
    text = f"{line} /* don't run{marker}\n*/{marker}"
    assert found(text) == [(line.count("\n") + 4, SKIP)]


@pytest.mark.parametrize(
    "line",
    [
        "await page.goto(`/login?next=/home`);",
        "const a = b! / 2;",
        "const a = b.return / 2;",
        "const a = $return / 2;",
        'const a = b.return / "/".length;',  # a property, so the `/` in the string closes nothing
        'const a = $return / "/".length;',
        "const a = `http://x`;",
        "const a = b/* ` */;",
        "const a = <p>src/*</p>;",
    ],
)
def test_a_comment_closes_no_regular_expression(line: str) -> None:
    marker = "\nit.skip('a', () => {});\n"
    assert found(f"{line} // see /* foo{marker}/** why */{marker}") == [(2, SKIP), (4, SKIP)]
    assert found(f'{line} /* "why{marker}*/{marker}') == [(4, SKIP)]


def test_a_comment_directly_behind_a_regular_expression_is_one() -> None:
    marker = "\nit.skip('a', () => {});"
    assert found(f"const a = /'/// don't /*{marker}\n/**/") == [(2, SKIP)]
    assert found(f"const a = /foo//*note*/; /*{marker}\n*/{marker}") == [(4, SKIP)]


def test_a_marker_in_a_template_literal_or_a_comment_of_jsx_counts_not() -> None:
    marker = "\nit.skip('a', () => {});"
    assert found(f"const a = `{marker}\n`;{marker}") == [(4, SKIP)]
    assert found(f"const a = `${{b(`x`)}}{marker}\n${{c}}{marker}`;{marker}") == [(5, SKIP)]
    assert found(f"const a = (\n  <p>\n    {{/* don't{marker}\n    */}}\n  </p>\n);{marker}") == [(8, SKIP)]


def test_the_lines_of_a_string_enclose_nothing() -> None:
    script = "describe('g', () => {\n  const a = `\nif (b) {\n`;\n  it.skip('a', () => {});\n});"
    assert found(script) == [(5, SKIP)]
    assert found(script.replace("describe('g', () =>", "if (c)")) == []
    text = 'if a:\n    B = """\nx\n"""\n\n    @pytest.mark.skip\n    def test_a(): ...'
    assert found(text, PY) == []
    assert found(text.replace("if a:", "class A:"), PY) == [(6, SKIP)]


def test_only_the_test_files_of_the_repository_are_read() -> None:
    line = "it.skip('a', () => {});"
    for path in ("src/a.spec.ts", "e2e/a.ts", "src/__tests__/a.tsx", "test/a.js", "a.node-test.cjs"):
        assert found(line, path) == [(1, SKIP)], path
    for path in ("src/latest.ts", "node_modules/x/a.test.js", "web/dist/a.test.js", "tests/a.md", "tests/noend"):
        assert found(line, path) == [], path


# --- the archive ----------------------------------------------------------------------------------------------------


def archive(files: dict[str, str]) -> bytes:
    """A commit's archive as GitHub makes it: everything below one directory."""
    made = io.BytesIO()
    with tarfile.open(fileobj=made, mode="w:gz") as packed:
        folder = tarfile.TarInfo("one-abc")
        folder.type = tarfile.DIRTYPE
        packed.addfile(folder)
        for name, text in files.items():
            member = tarfile.TarInfo(f"one-abc/{name}")
            member.size = len(text.encode())
            packed.addfile(member, io.BytesIO(text.encode()))
        link = tarfile.TarInfo("one-abc/tests/link.test.ts")
        link.type, link.linkname = tarfile.SYMTYPE, "a.test.ts"
        packed.addfile(link)
    return made.getvalue()


ONE = "it.skip('a', () => {});\n"
FILES = {"src/a.ts": ONE, SPEC: "\n" + ONE, PY: "@pytest.mark.xfail\ndef test_a(): ...\n"}
MARKERS = {(SPEC, 2): SKIP, (PY, 1): FAILING}


def scan(data: bytes) -> skips.Markers:
    return skips.scan(io.BytesIO(data), lambda: None)


def test_the_markers_of_an_archive_by_file_and_line() -> None:
    assert scan(archive(FILES)) == MARKERS
    assert scan(archive({})) == {}


@pytest.mark.parametrize(
    ("name", "value", "code"),
    [("MAX_FILE_BYTES", 5, "too_large"), ("MAX_MARKERS", 1, "too_large"), ("MAX_ENTRY_BYTES", 5, "unreadable")],
)
def test_an_archive_beyond_a_bound_is_refused_whole(
    monkeypatch: pytest.MonkeyPatch, name: str, value: int, code: str
) -> None:
    monkeypatch.setattr(skips, name, value)
    with pytest.raises(skips.Unread) as refused:
        scan(archive(FILES))
    assert refused.value.code == code


@pytest.mark.parametrize("data", [b"no archive", archive(FILES)[:-200], b""], ids=["text", "cut", "empty"])
def test_a_broken_archive_is_unreadable(data: bytes) -> None:
    with pytest.raises(skips.Unread) as refused:
        scan(data)
    assert refused.value.code == "unreadable"


def test_the_read_rests_after_each_slice_of_computing(monkeypatch: pytest.MonkeyPatch) -> None:
    """E-87: the requests of the hub get the interpreter between the files, however large the archive is."""
    now = [0.0]
    rests: list[float] = []
    monkeypatch.setattr(time, "thread_time", lambda: now[0])
    stopped: list[bool] = []
    pace = skips.Pace(lambda: bool(stopped), rests.append)
    pace()
    assert rests == []
    now[0] += skips.SLICE
    pace()
    pace()
    assert rests == [skips.REST]
    now[0] += skips.SLICE
    pace()
    assert rests == [skips.REST] * 2
    now[0] += skips.SLICE
    stopped.append(True)
    with pytest.raises(skips.Unread, match="stopped"):
        pace()


def test_the_body_of_a_response_is_read_once_and_within_its_bounds(monkeypatch: pytest.MonkeyPatch) -> None:
    body = skips._Body(iter([b"abc", b"", b"def"]))
    assert body.readable()
    assert [body.read(2), body.read(3), body.read(), body.read(1)] == [b"ab", b"cde", b"f", b""]
    monkeypatch.setattr(skips, "MAX_ARCHIVE_BYTES", 3)
    with pytest.raises(skips.Unread, match="too_large"):
        skips._Body(iter([b"abcd"])).read(1)
    late = skips._Body(iter([b"a"]))
    monkeypatch.setattr(time, "monotonic", lambda: late._until + 1)
    with pytest.raises(skips.Unread, match="timeout"):
        late.read(1)


# --- GitHub's archive host ------------------------------------------------------------------------------------------


class Host:
    """The archive host: the addresses asked and what it answers."""

    def __init__(self, answer: httpx.Response | Exception | None = None) -> None:
        self.asked: list[str] = []
        self.answer = answer

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.asked.append(str(request.url))
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer or httpx.Response(200, stream=httpx.ByteStream(archive(FILES)))

    def source(self) -> skips.Source:
        return skips.Source(httpx.MockTransport(self))


def wanted(private: bool | None = False) -> skips.Wanted:
    return skips.Wanted(None, "org", "invented/one", "hidden", private, "develop", SHA_A)  # type: ignore[arg-type]


def test_a_public_repository_is_read_without_a_request_of_the_api(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sources, "SOURCE", [None])  # nothing asks for a link
    host = Host()
    assert host.source().read(wanted(), bool) == MARKERS
    assert host.asked == [f"https://codeload.github.com/invented/one/tar.gz/{SHA_A}"]


@pytest.mark.parametrize("private", [True, None])
def test_a_private_repository_is_read_by_one_link(monkeypatch: pytest.MonkeyPatch, private: bool | None) -> None:
    links: list[sources.Commit] = []

    def link(commit: sources.Commit) -> str:
        links.append(commit)
        return "https://codeload.github.com/signed"

    monkeypatch.setattr(sources, "SOURCE", [SimpleNamespace(link=link)])
    host = Host()
    assert host.source().read(wanted(private), bool) == MARKERS
    assert links == [sources.Commit("org", "invented/one", "hidden", SHA_A)]
    assert host.asked == ["https://codeload.github.com/signed"]


@pytest.mark.parametrize(
    ("answer", "code"),
    [
        (httpx.Response(404), "http_404"),
        (httpx.Response(302, headers={"location": "https://elsewhere.test"}), "http_302"),
        (httpx.ReadTimeout("signed link"), "timeout"),
        (httpx.ConnectError("signed link"), "unreachable"),
    ],
)
def test_an_archive_host_that_does_not_answer_is_named_without_the_link(
    answer: httpx.Response | Exception, code: str
) -> None:
    with pytest.raises(skips.Unread) as refused:
        Host(answer).source().read(wanted(), bool)
    assert (refused.value.code, refused.value.__cause__) == (code, None)
    assert "signed" not in str(refused.value)


# --- the job --------------------------------------------------------------------------------------------------------


class Double:
    """The job's source: the markers it answers, or the error it raises."""

    def __init__(self) -> None:
        self.asked: list[tuple[str, str, str]] = []
        self.answer: skips.Markers | Exception = dict(MARKERS)

    def read(self, repo: skips.Wanted, stopped: Callable[[], bool]) -> skips.Markers:
        assert not stopped()
        self.asked.append((repo.name, repo.branch, repo.head))
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


@pytest.fixture
def source(scope: github_access.Scope, monkeypatch: pytest.MonkeyPatch) -> Double:
    double = Double()
    monkeypatch.setattr(skips, "SOURCE", [double])
    return double


@pytest.fixture
def seed(desk: Desk) -> Seed:
    return Seed(desk.hub.pool, desk.scene.org, desk.hub.clock())


@pytest.fixture
def scope(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> github_access.Scope:
    """The scope of the organization's installation, which reaches every repository named here."""
    made = github_access.Scope(str(desk.scene.org))
    names = ("one", "two", "three", "gone", "headless", "watched")
    made.set_installed(frozenset(f"invented/{name}" for name in names))
    monkeypatch.setattr(github_access, "scope_of", lambda _context: made)
    return made


def run(desk: Desk, after: timedelta = timedelta(0)) -> int:
    desk.hub.clock.advance(after.total_seconds())
    return skips.run_job(SimpleNamespace(pool=desk.hub.pool, clock=desk.hub.clock))


def head(desk: Desk, repo: str, sha: str) -> None:
    with desk.hub.pool.connection() as connection:
        connection.execute("UPDATE hub.core_branch SET head_sha = %s WHERE repo_id = %s", (sha, repo))


def rows(desk: Desk, query: str) -> list[Any]:
    with desk.hub.pool.connection() as connection:
        return list(connection.execute(query).fetchall())


def test_the_job_is_registered() -> None:
    assert skips.JOB in jobs.JOBS
    assert [job for job in concat_sequences(JOBS) if job.name == "pulls.skips"] == [skips.JOB]


def test_a_repository_is_read_once_per_commit_and_not_more_often_than_the_wait(
    desk: Desk, seed: Seed, source: Double
) -> None:
    one = seed.repo("invented/one", private=False)
    assert run(desk) == 0  # the hub knows no branch yet
    for name in ("staging", "develop", "main"):
        seed.branch(one, name, head_sha=SHA_A)
    assert [run(desk), run(desk, skips.WAIT)] == [1, 0]  # the head is the one read, however long ago
    assert source.asked == [("invented/one", "develop", SHA_A)]
    kept = "SELECT path, line, kind FROM hub.core_skip WHERE gone_at IS NULL ORDER BY path"
    assert rows(desk, kept) == [(PY, 1, FAILING), (SPEC, 2, SKIP)]
    head(desk, one, SHA_B)
    source.answer = {(SPEC, 2): TODO, (SPEC, 9): SKIP}
    assert [run(desk), run(desk)] == [1, 0]
    assert rows(desk, kept) == [(SPEC, 2, TODO), (SPEC, 9, SKIP)]
    assert rows(desk, "SELECT path FROM hub.core_skip WHERE gone_at IS NOT NULL") == [(PY,)]  # E-66: kept
    head(desk, one, SHA_A)
    source.answer = dict(MARKERS)
    assert [run(desk, skips.WAIT - timedelta(seconds=1)), run(desk, timedelta(seconds=1))] == [0, 1]
    assert rows(desk, kept) == [(PY, 1, FAILING), (SPEC, 2, SKIP)]  # a marker that came back
    [read] = rows(desk, "SELECT branch, head_sha, markers, failure FROM hub.core_skip_read")
    assert read == ("develop", SHA_A, len(MARKERS), None)


def test_one_pass_reads_one_repository_the_longest_unread_first(desk: Desk, seed: Seed, source: Double) -> None:
    repos: dict[str, dict[str, Any]] = {
        "one": {"default_branch": "main"},
        "two": {"default_branch": "trunk"},
        "three": {},
        "gone": {"unlisted_at": seed.now},
        "watched": {"coordinated": False},
    }
    for name, facts in repos.items():
        made = seed.repo(f"invented/{name}", **facts)
        seed.branch(made, "trunk", head_sha=SHA_A)
        seed.branch(made, "main", head_sha=SHA_B)
    seed.branch(seed.repo(None, alias="nameless"), "develop", head_sha=SHA_A)
    seed.branch(seed.repo("invented/headless"), "develop")
    assert [run(desk) for _ in range(4)] == [1, 1, 1, 0]
    # without `develop` the default branch, and the first listed one while the hub does not know it
    assert source.asked == [
        ("invented/one", "main", SHA_B),
        ("invented/two", "trunk", SHA_A),
        ("invented/three", "main", SHA_B),
    ]


@pytest.mark.parametrize("error", [skips.Unread("http_404"), NotWritten("no_app")], ids=["host", "link"])
def test_a_failed_read_keeps_the_markers_and_is_tried_again(
    desk: Desk, seed: Seed, source: Double, caplog: pytest.LogCaptureFixture, error: Exception
) -> None:
    one = seed.repo("invented/one", private=True)
    seed.branch(one, "develop", head_sha=SHA_A)
    assert run(desk) == 1
    head(desk, one, SHA_B)
    source.answer = error
    with caplog.at_level(logging.WARNING, "agent_hub.pulls"):
        assert run(desk, skips.WAIT) == 0
    assert "not_read=" in caplog.text
    assert "invented" not in caplog.text
    [read] = rows(desk, "SELECT head_sha, markers, failed_at, failure FROM hub.core_skip_read")
    assert read == (SHA_A, len(MARKERS), desk.hub.clock(), error.code)  # type: ignore[attr-defined]
    assert len(rows(desk, "SELECT 1 FROM hub.core_skip WHERE gone_at IS NULL")) == len(MARKERS)
    source.answer = {}
    assert [run(desk, skips.RETRY - timedelta(seconds=1)), run(desk, timedelta(seconds=1))] == [0, 1]
    assert rows(desk, "SELECT head_sha, markers, failure FROM hub.core_skip_read") == [(SHA_B, 0, None)]
    assert rows(desk, "SELECT 1 FROM hub.core_skip WHERE gone_at IS NULL") == []


def test_without_a_known_installation_no_read_begins(desk: Desk, seed: Seed, monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-1778: a public repository is not asked for either, and it is read as soon as GitHub answered."""
    host = Host()
    monkeypatch.setattr(skips, "SOURCE", [host.source()])
    seed.branch(seed.repo("invented/one", private=False), "develop", head_sha=SHA_A)
    unknown = github_access.Scope(str(desk.scene.org))
    scopes: list[github_access.Scope | None] = [None, unknown]
    for current in scopes:
        monkeypatch.setattr(github_access, "scope_of", lambda _context, made=current: made)
        assert run(desk) == 0
    assert host.asked == []
    assert rows(desk, "SELECT 1 FROM hub.core_skip_read") == []
    unknown.set_installed(frozenset({"invented/one"}))
    assert run(desk) == 1
    assert len(host.asked) == 1


@pytest.mark.parametrize("private", [False, True, None])
def test_a_repository_outside_the_scope_is_not_asked_for(
    desk: Desk, seed: Seed, scope: github_access.Scope, monkeypatch: pytest.MonkeyPatch, private: bool | None
) -> None:
    host, links = Host(), list[sources.Commit]()
    monkeypatch.setattr(skips, "SOURCE", [host.source()])
    monkeypatch.setattr(sources, "SOURCE", [SimpleNamespace(link=links.append)])
    seed.branch(seed.repo("invented/one", private=private), "develop", head_sha=SHA_A)
    scope.set_installed(frozenset({"invented/two"}))
    assert run(desk) == 0
    assert (host.asked, links) == ([], [])
    assert rows(desk, "SELECT head_sha, failure FROM hub.core_skip_read") == [(None, "not_permitted")]


def test_a_hub_that_stops_does_not_wait_for_the_read(
    desk: Desk, seed: Seed, source: Double, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its pool is closed then: the pass ends without a write, and a later one reads the repository anew."""
    seed.branch(seed.repo("invented/one"), "develop", head_sha=SHA_A)
    pool = SimpleNamespace(connection=desk.hub.pool.connection, closed=False)

    def read(_repo: skips.Wanted, stopped: Callable[[], bool]) -> skips.Markers:
        pool.closed = True
        assert stopped()
        raise skips.Unread("stopped")

    with monkeypatch.context() as patched:
        patched.setattr(source, "read", read)
        assert skips.run_job(SimpleNamespace(pool=pool, clock=desk.hub.clock)) == 0
    assert rows(desk, "SELECT read_at, failed_at FROM hub.core_skip_read") == [(None, None)]
    assert run(desk, skips.RETRY) == 1


def test_a_read_another_pass_began_meanwhile_is_left_to_it(desk: Desk, seed: Seed) -> None:
    one = seed.repo("invented/one")
    seed.branch(one, "develop", head_sha=SHA_A)
    with desk.hub.pool.connection() as connection:
        now = desk.hub.clock()
        real, asked = connection.execute, []

        class Late:
            """Between the question and the reservation another pass reserves the repository."""

            def execute(self, query: str, params: Any = None) -> Any:
                asked.append(query)
                answer = real(query, params)
                if len(asked) == 1:
                    real(
                        "INSERT INTO hub.core_skip_read (org_id, repo_id, branch, started_at)"
                        " VALUES (%s, %s, 'develop', %s)",
                        (seed.org, one, now),
                    )
                return answer

        assert skips.reserve(Late(), now) is None
        assert skips.reserve(connection, now) is None
