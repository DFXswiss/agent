"""The tests a core repository skips by a marker in its code (ADR-3234): the job `pulls.skips`.

A test left out by its code stands in no list (`agent_hub.pulls.lists`), so the hub counts the markers itself, on the
branch the changes go into (`BRANCH`: `develop`, else the default branch, else the first listed one). The number is kept
with the read (`hub.core_skip_read.markers`), so no request counts.

- **When.** A repository is read once its head differs from the commit read last. The hub knows the head from the
  webhook deliveries (`hub.core_branch.head_sha`), so nothing is polled. Two reads of a repository lie `WAIT` apart, or
  `RETRY` after a failed one; a pass reads one repository.
- **How.** The archive of the commit, streamed: a public repository's from GitHub's archive host, which is no request of
  the API and spends no quota; a private one's by the link of `agent_hub.measuring.sources.SourceReader`, one counted
  request. The code passes through memory file by file and is kept nowhere (rule E-67): the hub stores the path, the
  line and the kind of a marker, never a test's name.
- **What counts** (`markers`): a marker that always leaves a test out or takes its failure as expected, once per marker
  also where it stands on a group of tests. One that depends on a condition does not count, since its test runs where
  the condition holds: `skipif`, `test.skip(condition, …)`, `condition ? describe : describe.skip`, `pytest.skip()`
  while a test runs, and every marker inside an `if`. One in a comment, a docstring or a template literal is no code.
- **Which.** Only a repository in the current scope of the organization's own installation (`agent_hub.github_access`,
  ADR-1778), a public one too: while there is no installation, or GitHub has not answered yet, a pass begins no read,
  and a repository outside the scope is not asked for (`not_permitted`).
- **Beside the requests.** The hub is one process, so the read rests between two files once it computed for a `SLICE`
  (`Pace`, ADR-1191). A hub that stops does not wait for the read: it breaks off once the pool of connections is closed,
  and a later pass reads the repository anew.
"""

from __future__ import annotations

import io
import logging
import re
import tarfile
import time
import zlib
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, BinaryIO, LiteralString, cast
from uuid import UUID

import httpx

from agent_hub import github_access
from agent_hub.db.pool import transaction
from agent_hub.dfx_app.provider import DfxAppError
from agent_hub.jobs import Job
from agent_hub.measuring import sources
from agent_hub.measuring.writer import NotWritten
from agent_hub.pulls import frames
from agent_hub.pulls.derive import storable
from agent_hub.pulls.lists import BATCH, MAX_ENTRY_BYTES

LOG = logging.getLogger("agent_hub.pulls")
INTERVAL_SECONDS = 30.0
WAIT = timedelta(hours=3)
RETRY = timedelta(hours=1)
GIVE_UP = timedelta(minutes=20)
"""How long a read may take; one that began earlier and never ended broke off with its process."""
SKIP, TODO, FIXME, FAILING = "skip", "todo", "fixme", "failing"
KINDS = (SKIP, TODO, FIXME, FAILING)
MAX_MARKERS = 5000
MAX_FILE_BYTES = 4 * 1024 * 1024
MAX_ARCHIVE_BYTES = 1024 * 1024 * 1024
TIMEOUT = httpx.Timeout(30.0)
CHUNK = 256 * 1024
SLICE, REST = 0.002, 0.01
"""Seconds of computing after which the read rests, and for how long."""

_TEST_PATH = re.compile(r"(?:^|[/._-])(?:tests?|specs?|e2e)(?:[/._-]|$)")
_FOREIGN = re.compile(r"(?:^|/)(?:node_modules|vendor|dist)/")
_SCRIPT = re.compile(
    rb"^[ \t]*(?:(?:it|test|describe|suite)(?:\.(?:concurrent|describe|parallel|sequential|serial))*"
    rb"\.(?P<word>skip|todo|fixme|failing|fails)(?:\.each\b|\s*\(\s*(?:['\"`]|true\b))"
    rb"|x(?:it|test|describe|context)(?:\.each\b|\s*\(\s*['\"`]))",
    re.MULTILINE,
)
"""A marker of the JavaScript test runners at the start of a statement. Its first argument is the test's name; anything
else there is a condition, but for `true`."""
_PYTHON = re.compile(
    rb"^[ \t]*(?:@|pytestmark[ \t]*=[ \t]*\[?\s*)(?:pytest\.mark\.(?P<word>skip\b|xfail\b"
    rb"(?=[ \t]*(?:$|[\r,\]]|\(\s*(?:\)|(?:reason|strict|raises|run)[ \t]*=))))"
    rb"|unittest\.(?:skip\b|expectedFailure\b))",
    re.MULTILINE,
)
_GUARD = re.compile(rb"[ \t}]*(?:if|elif|else|case|switch|catch|except)\b")
_CLOSER = re.compile(rb"[ \t]*[)\]}]")
"""A line that ends what a line of the same indent above it began, as the last one of a condition over several lines."""
_STRING = rb"(?:\\.)++|'[^'\\\n]*+(?:\\.[^'\\\n]*+)*+'" + rb'|"[^"\\\n]*+(?:\\.[^"\\\n]*+)*+"'
_SCRIPT_TOKEN = re.compile(_STRING + rb"|//[^\n]*+|/\*|[/`{}]", re.DOTALL)
_REGEX = re.compile(rb"/(?![/*])(?:[^/\\\[\n]++|\\[^\n]|\[[^\]\\\n]*+(?:\\[^\n][^\]\\\n]*+)*+\])*+/\w*+")
_VALUE_FOLLOWS = re.compile(
    rb"(?:^|[(,=:\[&|?{;%*/^~]|=>|(?<!\+)\+|(?<!-)-|(?<![\w$)\]])!"
    rb"|(?<![\w$.])(?:return|typeof|case|do|else|in|instanceof|new|void|delete|throw)) ?$"
)
"""What stands before a `/` that begins a regular expression; behind anything else it is a division."""
_PATH = re.compile(rb"[\w$*]")
"""What stands directly before the `/*` of a path such as `src/*`."""
_TEMPLATE = re.compile(rb"[^`\\$]*+(?:(?:\\.|\$(?!\{))[^`\\$]*+)*+", re.DOTALL)
"""The text of a template literal, up to its end or the next `${`."""
_PYTHON_ASIDE = re.compile(
    rb"'''[^'\\]*+(?:(?:\\.|'(?!''))[^'\\]*+)*+(?:''')?|"
    + rb'"""[^"\\]*+(?:(?:\\.|"(?!""))[^"\\]*+)*+(?:""")?|'
    + _STRING
    + rb"|#[^\n]*+",
    re.DOTALL,
)
"""The comments and strings of a language. A string on one line stays; it is matched so that nothing in it looks like a
comment. A quote its line does not close opens nothing, such as an apostrophe in a text.

JavaScript is read token by token (`_Script`), because only what stands before a `/` says whether it begins a regular
expression, and only the backticks before one whether it opens a template literal. Three limits: the text between JSX
tags is read as code, so a single backtick there opens a literal; a regular expression behind a `)` or a `}` is read as
a division; a comment directly behind a name counts only where it ends in its line, since `src/*` in such a text is a
path.

A search holds every other thread of the hub (E-87), so these patterns never go back (`*+`): a line is read at most once
more for each kind of quote, because an escaped quote opens nothing. What is open to its end is looked for no further, a
comment and a template literal in the file and a regular expression in its line. `_PYTHON` has no such bound: its time
grows with the square of a run of blanks after `pytestmark =`."""
_BLANK, _CONTINUED = (bytes(byte if byte == 10 else fill for byte in range(256)) for fill in (32, 0))
"""Every byte but a line's end as a space, or as NUL."""
_KIND = {b"todo": TODO, b"fixme": FIXME, b"failing": FAILING, b"fails": FAILING, b"xfail": FAILING}

Markers = dict[tuple[str, int], str]
"""The kind of each marker by its file and line."""


class Unread(Exception):
    """The archive was not read; `code` says why."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Wanted:
    """A repository to read: the head of its branch, and whether GitHub calls it private (None: not known)."""

    repo_id: UUID
    org: str
    name: str
    alias: str | None
    private: bool | None
    branch: str
    head: str


# --- what the code says ---


def _indent(line: bytes) -> int:
    return len(line) - len(line.lstrip(b" \t"))


class _Script:
    """Reads a JavaScript file once, from its start to its end."""

    def __init__(self, text: bytes) -> None:
        self.text = text
        self.code = bytearray(text)
        self.at = self.after_regex = 0
        self.no_regex = self.line = 0
        """The ends of lines: of one whose rest has no regular expression, and of the last one looked up."""
        self.before = b""
        """The end of the code so far, a value as `)` and a comment as a space."""
        self.comments = self.templates = self.inline = True
        """False once one has no end; `inline` is a comment within `line`."""
        self.braces: list[int] = []
        """The open ones in each `${` around this place."""

    def read(self) -> bytes:
        while (match := _SCRIPT_TOKEN.search(self.text, self.at)) is not None:
            token, start = match[0], match.start()
            self.before = (self.before + self.text[self.at : start].rstrip())[-16:]
            self.at = match.end()
            if token[:2] in (b"//", b"/*"):
                self._comment(start, token)
            elif token == b"/":
                self._slash(start)
            elif token == b"`" or (token == b"}" and self.braces and not self.braces[-1]):
                self._template(token)
            elif token in (b"{", b"}"):
                self.before = token
                if self.braces:
                    self.braces[-1] += 1 if token == b"{" else -1
            else:
                self.before = b")"
        return bytes(self.code)

    def _comment(self, start: int, token: bytes) -> None:
        if token == b"/*":
            end = self._comment_end(start)
            if end < 0:
                self.before = b")"
                return
            self.at = end + 2
        self.code[start : self.at] = self.text[start : self.at].translate(_BLANK)
        self.before = self.before.rstrip() + b" "

    def _comment_end(self, start: int) -> int:
        if start == self.after_regex or _PATH.match(self.text, start - 1) is None:
            end = self.text.find(b"*/", self.at) if self.comments else -1
            self.comments = end >= 0
            return end
        if self.at > self.line:
            self.line, self.inline = self._line_end(self.at), True
        end = self.text.find(b"*/", self.at, self.line) if self.inline else -1
        self.inline = end >= 0
        return end

    def _line_end(self, at: int) -> int:
        end = self.text.find(b"\n", at)
        return len(self.text) if end < 0 else end

    def _slash(self, start: int) -> None:
        regex = None
        if start >= self.no_regex and _VALUE_FOLLOWS.search(self.before) is not None:
            regex = _REGEX.match(self.text, start)
            if regex is None:
                self.no_regex = self._line_end(start)
        self.before = b"/" if regex is None else b")"
        if regex is not None:
            self.at = self.after_regex = regex.end()

    def _template(self, token: bytes) -> None:
        """The text behind a backtick, or behind the `}` of a `${`."""
        self.before = b")"
        if token == b"}":
            self.braces.pop()
        if not self.templates:
            return
        end = cast(re.Match[bytes], _TEMPLATE.match(self.text, self.at)).end()
        self.templates = self.text[end : end + 1] in (b"`", b"$")  # else the file ends, at most with a backslash
        if self.templates:
            self.code[self.at : end + 1] = self.text[self.at : end + 1].translate(_CONTINUED)
            self.at = end + 1
            if self.text[end : end + 1] == b"$":
                self.at, self.before = end + 2, b"{"
                self.braces.append(0)


def _script(text: bytes) -> bytes:
    """JavaScript with its comments as spaces and the text of its template literals as NUL."""
    return _Script(text).read()


def _python(text: bytes) -> bytes:
    """Python with its comments as spaces and its strings over several lines as NUL."""

    def blank(match: re.Match[bytes]) -> bytes:
        token = match[0]
        if token[:1] == b"#":
            return token.translate(_BLANK)
        return token.translate(_CONTINUED) if token[:3] in (b"'''", b'"""') else token

    return _PYTHON_ASIDE.sub(blank, text)


Language = tuple[re.Pattern[bytes], Callable[[bytes], bytes]]
_LANGUAGES: Mapping[str, Language] = {
    **dict.fromkeys(("cjs", "cts", "js", "jsx", "mjs", "mts", "ts", "tsx"), (_SCRIPT, _script)),
    "py": (_PYTHON, _python),
}
"""The markers of the test files by their ending, and what leaves only the code there."""


def _guarded(text: bytes, start: int) -> bool:
    """Whether the statement at `start` stands in a branch of a condition, at any depth: one of the lines above it that
    enclose it by their indent opens one. `text` is the code as its language leaves it (`_LANGUAGES`); a line that
    begins with NUL continues a string."""
    end = text.find(b"\n", start)
    own = _indent(text[start : len(text) if end < 0 else end])
    while own and start > 0:
        begin = text.rfind(b"\n", 0, start - 1) + 1
        line = text[begin : start - 1]
        if line.strip() and line[:1] != b"\0" and _indent(line) < own:
            if _GUARD.match(line) is not None:
                return True
            own = _indent(line) + (_CLOSER.match(line) is not None)  # the line it closes stands at the same indent
        start = begin
    return False


def _language(path: str) -> Language | None:
    """The row of `_LANGUAGES` of a test file; None for every other file."""
    found = _LANGUAGES.get(path.rpartition(".")[2])
    return None if found is None or _TEST_PATH.search(path) is None or _FOREIGN.search(path) else found


def markers(path: str, text: bytes) -> Iterator[tuple[int, str]]:
    """The markers of a file with their lines (module docstring)."""
    language = _language(path)
    if language is None:
        return
    marker, code_of = language
    code = b""
    for match in marker.finditer(text):
        code = code or code_of(text)  # only here: most files hold no marker
        at = match.start() + _indent(match[0])
        if code[at] != text[at] or _guarded(code, match.start()):
            continue
        word = match["word"]
        kind = FAILING if match[0].endswith(b"expectedFailure") else _KIND.get(word, SKIP)
        yield text.count(b"\n", 0, match.start()) + 1, kind


# --- the archive ---


class Pace:
    """Rests after every `SLICE` of computing of this thread, so the interpreter is free for the requests; `Unread` once
    the hub `stopped`."""

    def __init__(self, stopped: Callable[[], bool], rest: Callable[[float], object] = time.sleep) -> None:
        self._stopped = stopped
        self._rest = rest
        self._since = time.thread_time()

    def __call__(self) -> None:
        if time.thread_time() - self._since >= SLICE:
            if self._stopped():
                raise Unread("stopped")
            self._rest(REST)
            self._since = time.thread_time()


class _Body(io.RawIOBase):
    """The bytes of a response as a file to read once, at most `MAX_ARCHIVE_BYTES` of them within `GIVE_UP`."""

    def __init__(self, chunks: Iterator[bytes]) -> None:
        self._chunks = chunks
        self._left = b""
        self._size = 0
        self._until = time.monotonic() + GIVE_UP.total_seconds()

    def readable(self) -> bool:
        return True

    def read(self, size: int = -1) -> bytes:
        parts, wanted = [], size
        while wanted:
            if not self._left:
                chunk = next(self._chunks, None)
                if chunk is None:
                    break
                self._size += len(chunk)
                if self._size > MAX_ARCHIVE_BYTES:
                    raise Unread("too_large")
                if time.monotonic() > self._until:
                    raise Unread("timeout")
                self._left = chunk
                continue
            part = self._left if wanted < 0 else self._left[:wanted]
            self._left = self._left[len(part) :]
            wanted -= len(part) if wanted > 0 else 0
            parts.append(part)
        return b"".join(parts)


def scan(archive: BinaryIO, pace: Callable[[], None]) -> Markers:
    """The markers of the test files of a commit's archive (`.tar.gz`, everything below one directory)."""
    found: Markers = {}
    try:
        with tarfile.open(fileobj=archive, mode="r|gz", bufsize=CHUNK) as files:
            while (member := files.next()) is not None:
                files.members.clear()  # type: ignore[attr-defined] # never read twice, and there are many files
                pace()
                path = member.name.partition("/")[2]
                if not member.isreg() or _language(path) is None:
                    continue
                if member.size > MAX_FILE_BYTES:
                    raise Unread("too_large")
                if not storable(path) or len(path.encode()) > MAX_ENTRY_BYTES:
                    raise Unread("unreadable")
                text = cast(BinaryIO, files.extractfile(member)).read()
                for line, kind in markers(path, text):
                    found[(path, line)] = kind
                if len(found) > MAX_MARKERS:
                    raise Unread("too_large")
    except (tarfile.TarError, zlib.error, EOFError, UnicodeEncodeError) as error:
        raise Unread("unreadable") from error
    return found


class Source:
    """The archives of the commits, from GitHub's archive host."""

    def __init__(self, transport: httpx.BaseTransport | None = None) -> None:
        self._transport = transport

    def _link(self, wanted: Wanted) -> str:
        if wanted.private is False:
            return sources.PUBLIC.format(repo=wanted.name, head=wanted.head)
        return cast(str, sources.SOURCE[0].link(sources.Commit(wanted.org, wanted.name, wanted.alias, wanted.head)))

    def read(self, wanted: Wanted, stopped: Callable[[], bool]) -> Markers:
        """`Unread`, `NotWritten` or `DfxAppError`, each with its `code`, when there is none."""
        link = self._link(wanted)
        try:
            with (
                httpx.Client(timeout=TIMEOUT, follow_redirects=False, transport=self._transport) as client,
                client.stream("GET", link, headers={"Accept-Encoding": "identity"}) as response,
            ):
                if response.status_code != 200:
                    raise Unread(f"http_{response.status_code}")
                return scan(cast(BinaryIO, _Body(response.iter_raw(CHUNK))), Pace(stopped))
        except httpx.TimeoutException:
            raise Unread("timeout") from None  # the link may open a private repository, so no log gets it
        except httpx.HTTPError:
            raise Unread("unreachable") from None


SOURCE: list[Any] = [Source()]
"""The job's source (tests set a double)."""


# --- the rows ---

BRANCH: LiteralString = (
    "(SELECT x.name, x.head_sha FROM hub.core_branch x WHERE x.repo_id = r.id AND x.unlisted_at IS NULL"
    " ORDER BY x.name <> 'develop', x.name IS DISTINCT FROM r.default_branch, x.listed_at, x.name LIMIT 1)"
)
"""The branch whose markers count, with its head, for the row `r` of `hub.core_repo`."""
_DUE = (
    "SELECT r.id, r.org_id::text, r.full_name, r.alias, r.private, b.name, b.head_sha, s.started_at"
    " FROM hub.core_repo r JOIN LATERAL " + BRANCH + " b"
    " ON b.head_sha IS NOT NULL LEFT JOIN hub.core_skip_read s ON s.repo_id = r.id"
    " WHERE r.unlisted_at IS NULL AND r.coordinated AND r.full_name IS NOT NULL"
    " AND s.head_sha IS DISTINCT FROM b.head_sha AND (s.started_at IS NULL OR s.started_at <= %(now)s"
    " - CASE WHEN s.read_at >= s.started_at THEN %(wait)s::interval ELSE %(retry)s::interval END)"
    " ORDER BY s.started_at NULLS FIRST, r.listed_at, r.id LIMIT 1"
)
_WRITE = (
    "INSERT INTO hub.core_skip AS k (org_id, repo_id, path, line, kind)"
    " SELECT %s, %s, n.* FROM unnest(%s::text[], %s::integer[], %s::text[]) AS n"
    " ON CONFLICT (repo_id, path, line) DO UPDATE SET kind = EXCLUDED.kind, gone_at = NULL"
    " WHERE k.kind <> EXCLUDED.kind OR k.gone_at IS NOT NULL"
)
_GONE = (
    "UPDATE hub.core_skip SET gone_at = %s WHERE ctid = ANY(ARRAY(SELECT (SELECT k.ctid FROM hub.core_skip k"
    " WHERE k.repo_id = %s AND k.path = n.path AND k.line = n.line)"
    " FROM unnest(%s::text[], %s::integer[]) AS n (path, line)))"
)
"""Each marker looked up by its key, as `agent_hub.pulls.lists` marks the rows of a list."""


def reserve(connection: Any, now: datetime) -> Wanted | None:
    """The repository to read next, its read begun; None while none is due."""
    row = connection.execute(_DUE, {"now": now, "wait": WAIT, "retry": RETRY}).fetchone()
    if row is None:
        return None
    wanted = Wanted(*row[:7])
    kept = connection.execute(
        "INSERT INTO hub.core_skip_read AS s (org_id, repo_id, branch, started_at) VALUES (%s, %s, %s, %s)"
        " ON CONFLICT (repo_id) DO UPDATE SET started_at = EXCLUDED.started_at WHERE s.started_at = %s",
        (wanted.org, wanted.repo_id, wanted.branch, now, row[7]),
    )
    return wanted if kept.rowcount else None


def write(connection: Any, wanted: Wanted, found: Markers, now: datetime) -> None:
    """Take over the markers of the commit `wanted`."""
    rows = sorted(found.items())
    for start in range(0, len(rows), BATCH):
        part = rows[start : start + BATCH]
        columns = ([key[0] for key, _ in part], [key[1] for key, _ in part], [kind for _, kind in part])
        connection.execute(_WRITE, (wanted.org, wanted.repo_id, *columns))
    held = connection.execute(
        "SELECT path, line FROM hub.core_skip WHERE repo_id = %s AND gone_at IS NULL", (wanted.repo_id,)
    ).fetchall()
    gone = sorted({(row[0], row[1]) for row in held} - found.keys())
    for start in range(0, len(gone), BATCH):
        part = gone[start : start + BATCH]
        connection.execute(_GONE, (now, wanted.repo_id, [path for path, _ in part], [line for _, line in part]))
    connection.execute(
        "UPDATE hub.core_skip_read SET branch = %s, head_sha = %s, markers = %s, read_at = %s, failed_at = NULL,"
        " failure = NULL WHERE repo_id = %s",
        (wanted.branch, wanted.head, len(found), now, wanted.repo_id),
    )


def fail(connection: Any, wanted: Wanted, code: str, now: datetime) -> None:
    """Keep that the read failed, and why; the markers of the one before stay."""
    connection.execute(
        "UPDATE hub.core_skip_read SET failed_at = %s, failure = %s WHERE repo_id = %s", (now, code, wanted.repo_id)
    )


def run_job(context: Any) -> int:
    """One pass of the job `pulls.skips` (module docstring); the number of repositories read."""
    scope = github_access.refresh_installed(context)  # GitHub's word on the installation, outside the transaction
    if scope is None or not scope.known:
        return 0  # nothing says which repositories the hub may read (ADR-1778)
    with transaction(context.pool) as connection:
        scope.refresh(connection)
        wanted = reserve(connection, context.clock())
    if wanted is None:
        return 0
    frames.send([wanted.org])  # the page says that the read runs
    found: Markers | None = None
    code = ""
    try:
        if not scope.permits(wanted.org, wanted.name):
            raise Unread("not_permitted")
        found = SOURCE[0].read(wanted, lambda: context.pool.closed)
    except (Unread, NotWritten, DfxAppError) as error:
        code = error.code
        LOG.warning("pulls.skips repo=%s not_read=%s", wanted.repo_id, code)
    if context.pool.closed:
        return 0
    with transaction(context.pool) as connection:
        if found is None:
            fail(connection, wanted, code, context.clock())
        else:
            write(connection, wanted, found, context.clock())
    frames.send([wanted.org])
    return int(found is not None)


JOB = Job("pulls.skips", INTERVAL_SECONDS, run_job, initial_delay_seconds=INTERVAL_SECONDS)
