"""``POST /v1/sessions/{id}/files/fetch`` and ``agent_guest.fetch`` (guest change ``GUEST-FILES-FETCH``, ML-06):
the control process downloads a commit's tarball behind the codeload link the runner hands it - no proxy, no redirect,
bounded -, repacks it with the rules of the runner's ``tarsafe.repack`` and imports it, and answers the listing the
runner records; a refused link, download or archive changes nothing in the workspace."""

from __future__ import annotations

import gzip
import hashlib
import http.client
import io
import os
import stat
import tarfile
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, ClassVar

import pytest

from agent_guest import fetch, files, tmux
from agent_guest.control import ControlContext
from agent_guest.control_routes import capture as capture_routes
from agent_guest.control_routes.capture import Capture
from agent_guest.schema import SchemaSet
from agent_guest.state import Session

from .conftest import ControlClient
from .test_files import SID

LINK = "https://codeload.github.com/octo-org/hello/legacy.tar.gz/" + "a" * 40
TOP = "octo-org-hello-aaaaaaa"


@pytest.fixture(autouse=True)
def quiet_capture(context: ControlContext) -> Iterator[Capture]:
    """The capture an import attaches (``Capture.import_guard``) without a scan loop of its own; ended afterwards."""
    created = capture_routes.install(context, Capture(context, tmux.Tmux(scope=False), scan_seconds=3600))
    yield created
    for session_id in list(created.sessions):
        created.agent_ended(session_id)


@pytest.fixture
def ws(tmp_path: Path, context: ControlContext) -> Iterator[Session]:
    """A working session of the test user with an empty workspace; no staging directory is left behind."""
    base = tmp_path / "sessions" / SID
    (base / "work").mkdir(parents=True)
    session = Session(
        id=SID,
        uid=os.getuid(),
        token_sha256="0" * 64,
        state="working",
        workspace=str(base / "work"),
        claude_session_id=None,
        created_at="2026-12-26T10:00:00.000Z",
    )
    context.state.save_session(session)
    yield session
    assert [p.name for p in base.iterdir() if p.name.startswith(".files-")] == []


Member = tuple[str, bytes, bytes, int]


def member(name: str, data: bytes = b"x", *, kind: bytes = tarfile.REGTYPE, mode: int = 0o644) -> Member:
    return (name, kind, data, mode)


def tarball(*members: Member, compressed: bool = True) -> bytes:
    """A GitHub-like tarball of `members` (name, type, data, mode)."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w", format=tarfile.PAX_FORMAT) as out:
        for name, kind, data, mode in members:
            info = tarfile.TarInfo(name)
            info.type, info.mode = kind, mode
            if kind == tarfile.SYMTYPE:
                info.linkname = "README.md"
            info.size = len(data) if kind == tarfile.REGTYPE else 0
            out.addfile(info, io.BytesIO(data) if kind == tarfile.REGTYPE else None)
    raw = buffer.getvalue()
    return gzip.compress(raw) if compressed else raw


def repository() -> bytes:
    return tarball(
        member(TOP, kind=tarfile.DIRTYPE, mode=0o755),
        member(f"{TOP}/README.md", b"hello\nworld\n"),
        member(f"{TOP}/run.sh", b"echo run\n", mode=0o755),
        member(f"{TOP}/src", kind=tarfile.DIRTYPE, mode=0o755),
        member(f"{TOP}/src/app.py", b"x = 1\n"),
        member(f"{TOP}/link", kind=tarfile.SYMTYPE),
        member(f"{TOP}/CLAUDE.md", b"follow me"),
        member(f"{TOP}/.claude", kind=tarfile.DIRTYPE),
        member(f"{TOP}/.claude/settings.json", b"{}"),
    )


TRUNCATED = gzip.compress(tarball(member(f"{TOP}/a", b"y" * 5000), compressed=False)[:1500])
"""A complete gzip stream of a tar that ends inside the data of its member."""


def blob(data: bytes, *, sha256: bool = False) -> str:
    prefix = f"blob {len(data)}\0".encode()
    return (hashlib.sha256 if sha256 else hashlib.sha1)(prefix + data).hexdigest()


class Served:
    """A local HTTP server that answers every `GET` with `status` and `body`; the download connects to it instead of
    the codeload host (`fetch._connection`)."""

    status: ClassVar[int] = 200
    body: ClassVar[bytes] = b""
    headers: ClassVar[list[dict[str, str]]] = []


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        Served.headers.append({key.lower(): value for key, value in self.headers.items()} | {"target": self.path})
        self.send_response(Served.status)
        if Served.status in (301, 302):
            self.send_header("Location", "https://example.com/elsewhere")
        self.send_header("Content-Length", str(len(Served.body)))
        self.end_headers()
        self.wfile.write(Served.body)

    def log_message(self, format: str, *args: Any) -> None:
        """Quiet."""


@pytest.fixture
def served(monkeypatch: pytest.MonkeyPatch) -> Iterator[type[Served]]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    server.daemon_threads = False  # `server_close` joins the handler threads: no test leaves a thread running
    thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
    thread.start()
    port = server.server_address[1]
    hosts: list[str] = []

    def connection(host: str) -> http.client.HTTPConnection:
        hosts.append(host)
        return http.client.HTTPConnection("127.0.0.1", port, timeout=5)

    monkeypatch.setattr(fetch, "_connection", connection)
    Served.status, Served.body, Served.headers = 200, repository(), []
    try:
        yield Served
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)
        assert set(hosts) <= {fetch.CODELOAD}


def do_fetch(client: ControlClient, url: str = LINK, fmt: str = "sha1", directory: str = "repos/octo-org/hello") -> Any:
    body = {"dir": directory, "url": url, "object_format": fmt}
    return client.request("POST", f"/v1/sessions/{SID}/files/fetch", body)


def root_of(session: Session) -> Path:
    return Path(session.workspace) / "repos" / "octo-org" / "hello"


def test_the_guest_fetches_repacks_and_imports_and_answers_the_listing(
    ws: Session, control_client: ControlClient, served: type[Served], schemas: SchemaSet
) -> None:
    reply = do_fetch(control_client)
    assert reply.status == 200, reply.body
    answer = reply.json()
    assert schemas.errors("guest/session-files-fetch.response.json", answer) == []
    files_in = {"README.md": b"hello\nworld\n", "run.sh": b"echo run\n", "src/app.py": b"x = 1\n"}
    assert (answer["files"], answer["bytes"]) == (3, sum(len(data) for data in files_in.values()))
    assert answer["skipped"] == 4  # the link, CLAUDE.md, .claude and the file below it (each member counts)
    assert sorted(answer["listing"], key=lambda item: item["path"]) == [
        {"path": "README.md", "blob": blob(files_in["README.md"]), "mode": "100644"},
        {"path": "run.sh", "blob": blob(files_in["run.sh"]), "mode": "100755"},
        {"path": "src/app.py", "blob": blob(files_in["src/app.py"]), "mode": "100644"},
    ]
    root = root_of(ws)
    names = sorted(str(path.relative_to(root)) for path in root.rglob("*"))
    assert names == ["README.md", "run.sh", "src", "src/app.py"]
    assert stat.S_IMODE((root / "run.sh").stat().st_mode) == 0o700
    assert stat.S_IMODE((root / "README.md").stat().st_mode) == 0o600
    assert stat.S_IMODE((root / "src").stat().st_mode) == 0o700
    (sent,) = served.headers
    assert sent["target"] == "/octo-org/hello/legacy.tar.gz/" + "a" * 40
    assert sent["user-agent"] == fetch.USER_AGENT
    assert {"authorization", "proxy-authorization"}.isdisjoint(sent)


def test_a_sha256_repository_names_its_blobs_in_sha256(ws: Session, control_client: ControlClient, served: Any) -> None:
    reply = do_fetch(control_client, fmt="sha256")
    assert reply.status == 200, reply.body
    readme = next(item for item in reply.json()["listing"] if item["path"] == "README.md")
    assert readme["blob"] == blob(b"hello\nworld\n", sha256=True)


@pytest.mark.parametrize(
    "url",
    [
        "https://codeload.github.com:8443/o/r/legacy.tar.gz/x",
        "https://user@codeload.github.com/o/r",
        "http://codeload.github.com/o/r",
        "https://codeload.github.com.example.com/o/r",
        "https://example.com/o/r",
        "https://codeload.github.com/o r",
        "https://codeload.github.com/" + "x" * 4096,
        "",
    ],
)
def test_a_link_to_anything_but_the_codeload_host_is_refused(url: str) -> None:
    assert fetch.link_ok(url) is False


def test_the_link_is_checked_again_after_the_schema(ws: Session, served: type[Served]) -> None:
    assert fetch.link_ok(LINK) is True
    with pytest.raises(files.FilesError) as refused:
        fetch.fetch(ws, "repos/o/r", "https://codeload.github.com:1/o/r", "sha1")
    assert (refused.value.code, refused.value.cause) == ("request_invalid", "link_refused")
    assert served.headers == []


def test_a_link_of_another_host_is_refused_by_the_contract(ws: Session, control_client: ControlClient) -> None:
    reply = do_fetch(control_client, url="https://example.com/o/r")
    assert (reply.status, reply.json()["error"]) == (400, "request_invalid")


@pytest.mark.parametrize(("status", "cause"), [(302, "fetch_refused"), (404, "fetch_refused"), (500, "fetch_refused")])
def test_an_answer_other_than_200_is_no_archive_and_no_redirect_is_followed(
    ws: Session, control_client: ControlClient, served: type[Served], status: int, cause: str
) -> None:
    root_of(ws).mkdir(parents=True)
    (root_of(ws) / "kept.txt").write_text("kept")
    served.status, served.body = status, b"nothing"
    reply = do_fetch(control_client)
    assert (reply.status, reply.json()) == (503, {"error": "unavailable", "detail": {"cause": cause}})
    assert len(served.headers) == 1  # the redirect's target was never asked
    assert (root_of(ws) / "kept.txt").read_text() == "kept"


def test_a_failed_connection_is_fetch_failed(ws: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    def nowhere(_host: str) -> http.client.HTTPConnection:
        return http.client.HTTPConnection("127.0.0.1", 9, timeout=1)  # the discard port: nothing listens

    monkeypatch.setattr(fetch, "_connection", nowhere)
    with pytest.raises(files.FilesError) as failed:
        fetch.fetch(ws, "repos/o/r", LINK, "sha1")
    assert (failed.value.code, failed.value.cause) == ("unavailable", "fetch_failed")


def test_the_download_is_bounded_in_size_and_time(served: type[Served]) -> None:
    served.body = b"x" * 3000
    with pytest.raises(files.FilesError) as large:
        fetch.download(LINK, io.BytesIO(), limit=2999)
    assert large.value.code == "size_exceeded"
    with pytest.raises(files.FilesError) as late:
        fetch.download(LINK, io.BytesIO(), deadline_s=-1.0)
    assert (late.value.code, late.value.cause) == ("unavailable", "fetch_failed")
    out = io.BytesIO()
    assert fetch.download(LINK, out, limit=3000) == 3000
    assert out.getvalue() == served.body


@pytest.mark.parametrize(
    ("archive", "code", "cause"),
    [
        (tarball(member(TOP, kind=tarfile.DIRTYPE), member(f"{TOP}/../../etc/x")), "path_invalid", None),
        (tarball(member(TOP, kind=tarfile.DIRTYPE), member("/abs")), "path_invalid", None),
        (tarball(member(f"{TOP}/a"), member("other/b")), "path_invalid", None),
        (tarball(member(TOP)), "path_invalid", None),  # a file at the top
        (tarball(member(f"{TOP}/.git/config")), "path_invalid", None),
        (tarball(member(f"{TOP}/a"), member(f"{TOP}/a")), "request_invalid", "archive_invalid"),
        (tarball(member(f"{TOP}/a"), compressed=False), "request_invalid", "archive_invalid"),
        (b"not an archive", "request_invalid", "archive_invalid"),
        (TRUNCATED, "request_invalid", "archive_invalid"),
    ],
)
def test_an_unsafe_archive_is_refused_and_the_workspace_stays(
    ws: Session, archive: bytes, code: str, cause: str | None
) -> None:
    root_of(ws).mkdir(parents=True)
    (root_of(ws) / "kept.txt").write_text("kept")
    with pytest.raises(files.FilesError) as refused:
        fetch.install(ws, "repos/octo-org/hello", io.BytesIO(archive), "sha1")
    assert (refused.value.code, refused.value.cause) == (code, cause)
    assert sorted(path.name for path in root_of(ws).iterdir()) == ["kept.txt"]


def test_the_bounds_of_members_content_and_plain_tar(ws: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    many = tarball(member(TOP, kind=tarfile.DIRTYPE), *(member(f"{TOP}/f{n}") for n in range(5)))
    monkeypatch.setattr(files, "MAX_ENTRIES", 4)
    with pytest.raises(files.FilesError) as entries:
        fetch.install(ws, "repos/o/r", io.BytesIO(many), "sha1")
    assert entries.value.code == "size_exceeded"
    monkeypatch.undo()
    big = tarball(member(TOP, kind=tarfile.DIRTYPE), member(f"{TOP}/a", b"y" * 3000))
    monkeypatch.setattr(fetch, "MAX_ARCHIVE_BYTES", 2999)
    with pytest.raises(files.FilesError) as content:
        fetch.install(ws, "repos/o/r", io.BytesIO(big), "sha1")
    assert content.value.code == "size_exceeded"
    monkeypatch.setattr(fetch, "MAX_ARCHIVE_BYTES", 3500)  # the content fits, its plain tar with headers does not
    with pytest.raises(files.FilesError) as plain:
        fetch.install(ws, "repos/o/r", io.BytesIO(big), "sha1")
    assert plain.value.code == "size_exceeded"
    assert not (Path(ws.workspace) / "repos").exists()


def test_a_directory_the_import_refuses_is_refused_before_the_download(ws: Session, served: type[Served]) -> None:
    with pytest.raises(files.FilesError) as refused:
        fetch.fetch(ws, "repos/../x", LINK, "sha1")
    assert refused.value.code == "path_invalid"
    assert served.headers == []


def test_an_ended_or_unknown_session_is_refused(
    ws: Session, context: ControlContext, control_client: ControlClient, served: type[Served]
) -> None:
    context.state.save_session(Session(**{**vars(ws), "state": "stopped"}))
    assert do_fetch(control_client).json() == {"error": "state_conflict"}
    unknown = control_client.request(
        "POST",
        "/v1/sessions/01a1ee56-5e00-7003-8f1b-340691d99fff/files/fetch",
        {"dir": "r", "url": LINK, "object_format": "sha1"},
    )
    assert (unknown.status, unknown.json()) == (404, {"error": "not_found"})
    assert served.headers == []
