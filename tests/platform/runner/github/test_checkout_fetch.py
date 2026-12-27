"""`github.checkout` through the session VM (ADR-2020 ML-06, guest change `GUEST-FILES-FETCH`, the hand-over of ML-20's
`ci.github.archive_url`): the runner resolves the commit, asks GitHub for the tarball without following its redirect and
hands the guest only the short-lived codeload link; the guest (the real `agent_guest.fetch` on a temporary workspace)
downloads, repacks and imports it and answers the listing, which the runner records exactly as its own way does. A
guest without the change, another web host, a link the guest would refuse, a download the guest could not make or an
answer over the runner's bound keep or fall back to the runner's way; the guest's refusals of the archive keep the
runner's codes, and an answer outside its contract records nothing."""

from __future__ import annotations

import io
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
import pytest

import agent_guest
from agent_guest import fetch, files
from agent_runner.contexts import gittree
from agent_runner.github import checkout, merge_prep, tarsafe
from agent_runner.guestlink import client as guest_client
from agent_runner.guestlink.errors import GuestRefused, GuestUnreachable
from agent_runner.subagents import guest_features

from .conftest import PUBLIC, REPO, GitHub
from .run10_kit import BINARY, R10, STATUS, FilesGuest, PublicHost, run10, world

DIR = "repos/octo-org/hello"
CODELOAD_STATUS = {**STATUS, "unavailable": 503}


@dataclass
class FetchGuest(FilesGuest):
    """A guest whose `files/fetch` downloads the link from the GitHub double (through its public host) and imports it
    with the real `agent_guest.fetch.install`, as the control process does."""

    origin: str = ""
    """The address of the GitHub double whose public host serves the codeload links."""
    fetched: list[tuple[str, str, str, str]] = field(default_factory=list)

    async def fetch_files(self, sid: str, directory: str, url: str, object_format: str) -> bytes:
        self._call("fetch_files", (sid, directory, url, object_format))
        self.fetched.append((sid, directory, url, object_format))
        transport = PublicHost(self.origin)
        try:
            async with httpx.AsyncClient(transport=transport, follow_redirects=False) as client:
                response = await client.get(url)
        finally:
            await transport.close()
        if response.status_code != 200:
            raise GuestRefused("files_fetch", 503, "unavailable", cause="fetch_refused")
        try:
            return fetch.install(self.session(sid), directory, io.BytesIO(response.content), object_format)
        except files.FilesError as error:
            raise GuestRefused("files_fetch", CODELOAD_STATUS[error.code], error.code, cause=error.cause) from None


@pytest.fixture
def guest_web(monkeypatch: pytest.MonkeyPatch) -> None:
    """The double's public host stands for GitHub's web host and its `/codeload/` links for the codeload host (what
    `checkout.guest_fetches` and `checkout.guest_link` accept) - the double serves codeload under its own origin."""
    monkeypatch.setattr(checkout, "GUEST_WEB", PUBLIC)
    monkeypatch.setattr(checkout, "CODELOAD", str(urlsplit(PUBLIC).hostname))


async def golden_changes(r: R10, *changes: str) -> None:
    """The golden of the kit's VM holds a guest with exactly these changes (`guest_features.Change`)."""
    async with r.ok.env.pool.connection() as conn:
        cursor = await conn.execute(
            "UPDATE runner.golden SET guest_version = %s, guest_changes = %s",
            (agent_guest.__version__, list(changes)),  # this tree's version (`contract_version.version`)
        )
        assert cursor.rowcount >= 1  # the golden of the kit's VM exists (`r.session` made the VM)


FETCHING = (guest_features.FILES_FETCH.name,)
"""A guest of this tree's version (it keeps file modes, `guest_features.FILE_MODES`) with the change of ML-06."""


def head(github: GitHub) -> str:
    found = github.double.world.repo("octo-org", "hello")
    assert found is not None
    sha: str = found.refs["refs/heads/main"]
    return sha


async def recorded(r: R10, sid: str) -> tuple[Any, list[Any]]:
    """What the runner recorded of the directory: the workspace state (`merge_prep`) and the git base (`gittree`)."""
    async with r.ok.env.pool.connection() as conn:
        known = await merge_prep.remembered(conn, sid, DIR)
        bases = await gittree.bases(conn, sid)
    return known, [(base.dir, base.repo, base.commit, base.branch, base.files) for base in bases]


def test_the_guest_fetches_the_checkout_and_the_runner_records_what_its_own_way_records(
    store_dsn: str, start_github: Any, tmp_path: Path, guest_web: None
) -> None:
    github = start_github(world=world())
    sha = head(github)
    guest = FetchGuest(root=tmp_path / "guest", origin=github.url)

    async def body(r: R10) -> None:
        own = await r.session(1)
        await golden_changes(r)  # a guest without the change: the runner's way
        before = await r.run(own, "github.checkout", {"repo": REPO})
        assert before.state == "succeeded", before.answer
        assert (guest.fetched, guest.imports) == ([], [(own, DIR, True)])
        await golden_changes(r, *FETCHING)
        start = len(r.journal())
        sid = await r.session(2)
        op = await r.run(sid, "github.checkout", {"repo": REPO})
        assert op.state == "succeeded", op.answer
        assert op.result == before.result
        assert op.result is not None
        assert op.result["files"] == 4
        assert op.result["bytes"] == len(b"hello\nworld\n") + len(b"x = 1\n") + len(b"echo run\n") + len(BINARY)
        ((fetched_sid, directory, url, fmt),) = guest.fetched
        assert (fetched_sid, directory, fmt) == (sid, DIR, "sha1")
        assert url.split("?")[0] == f"{PUBLIC}/codeload/{REPO}/legacy.tar.gz/{sha}"
        assert guest.imports == [(own, DIR, True)]  # the runner streamed nothing into the second session
        # the runner resolved the ref over the Git protocol (`objects.commit_sha`; the repository itself it knows from
        # the first checkout) and asked for the redirect only; the archive was downloaded by the guest (its request to
        # codeload)
        assert [path for path in r.journal()[start:] if path != "GET /user"] == [
            f"POST /{REPO}.git/git-upload-pack",
            f"GET /repos/{REPO}/tarball/{sha}",
            f"GET /codeload/{REPO}/legacy.tar.gz/{sha}",
        ]
        assert f"runner.github checkout operation_id={op.id} files=4 skipped=1 fetched=guest" in r.ok.lines
        mine, theirs = await recorded(r, own), await recorded(r, sid)
        assert mine[0] is not None
        assert mine == theirs
        root = guest.work(sid) / DIR
        assert sorted(str(p.relative_to(root)) for p in root.rglob("*")) == [
            "README.md",
            "logo.bin",
            "run.sh",
            "src",
            "src/app.py",
        ]
        assert (root / "logo.bin").read_bytes() == BINARY
        assert r.scratch() == []

    run10(store_dsn, github, tmp_path, body, guest=guest)


def test_another_web_host_or_an_older_guest_keeps_the_runners_way(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    """Without the `guest_web` fixture the double's host is no GitHub: the guest is never asked, also when it has the
    change."""
    github = start_github(world=world())
    guest = FetchGuest(root=tmp_path / "guest", origin=github.url)

    async def body(r: R10) -> None:
        sid = await r.session()
        await golden_changes(r, *FETCHING)
        op = await r.run(sid, "github.checkout", {"repo": REPO})
        assert op.state == "succeeded", op.answer
        assert (guest.fetched, guest.imports) == ([], [(sid, DIR, True)])
        assert f"runner.github checkout operation_id={op.id} files=4 skipped=1" in r.ok.lines

    run10(store_dsn, github, tmp_path, body, guest=guest)


@pytest.mark.parametrize("cause", ["fetch_failed", "fetch_refused", "answer_too_large"])
def test_a_download_the_guest_could_not_make_falls_back_to_the_runners_way(
    store_dsn: str, start_github: Any, tmp_path: Path, guest_web: None, cause: str
) -> None:
    github = start_github(world=world())
    guest = FetchGuest(root=tmp_path / "guest", origin=github.url)
    guest.fail["fetch_files"] = GuestRefused("files_fetch", 503, "unavailable", cause=cause)

    async def body(r: R10) -> None:
        sid = await r.session()
        await golden_changes(r, *FETCHING)
        op = await r.run(sid, "github.checkout", {"repo": REPO})
        assert op.state == "succeeded", op.answer
        assert guest.imports == [(sid, DIR, True)]
        assert f"runner.github checkout_fetch operation_id={op.id} state=runner cause={cause}" in r.ok.lines
        assert f"runner.github checkout operation_id={op.id} files=4 skipped=1" in r.ok.lines

    run10(store_dsn, github, tmp_path, body, guest=guest)


def test_a_listing_over_the_answer_bound_moves_nothing_and_the_runner_checks_out_itself(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, guest_web: None
) -> None:
    """Review 2 of #2902: a valid repository whose listing exceeds the runner's answer bound (many files under long
    paths) - the real guest refuses before anything moves, and the runner's own way checks it out and records the
    base."""
    github = start_github(world=world())
    guest = FetchGuest(root=tmp_path / "guest", origin=github.url)
    monkeypatch.setattr(fetch, "ANSWER_MAX_BYTES", 200)  # the listing of the double's four files takes more

    async def body(r: R10) -> None:
        sid = await r.session()
        await golden_changes(r, *FETCHING)
        op = await r.run(sid, "github.checkout", {"repo": REPO})
        assert op.state == "succeeded", op.answer
        assert len(guest.fetched) == 1
        assert guest.imports == [(sid, DIR, True)]  # the runner's own import after the guest's refusal
        assert f"runner.github checkout_fetch operation_id={op.id} state=runner cause=answer_too_large" in r.ok.lines
        known, bases = await recorded(r, sid)
        assert known is not None
        assert [base[:3] for base in bases] == [(DIR, REPO, head(github))]

    run10(store_dsn, github, tmp_path, body, guest=guest)


def test_a_link_the_guest_would_refuse_keeps_the_runners_way(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, guest_web: None
) -> None:
    github = start_github(world=world())
    guest = FetchGuest(root=tmp_path / "guest", origin=github.url)
    monkeypatch.setattr(checkout, "LINK_MAX", 10)

    async def body(r: R10) -> None:
        sid = await r.session()
        await golden_changes(r, *FETCHING)
        op = await r.run(sid, "github.checkout", {"repo": REPO})
        assert op.state == "succeeded", op.answer
        assert (guest.fetched, guest.imports) == ([], [(sid, DIR, True)])
        assert f"runner.github checkout_fetch operation_id={op.id} state=runner cause=link_refused" in r.ok.lines

    run10(store_dsn, github, tmp_path, body, guest=guest)


@pytest.mark.parametrize(
    "case",
    [
        (GuestRefused("files_fetch", 413, "size_exceeded"), "size_exceeded", 1),
        (GuestRefused("files_fetch", 400, "path_invalid"), "path_invalid", 1),
        (GuestRefused("files_fetch", 400, "request_invalid", cause="archive_invalid"), "upstream_error", 1),
        (GuestRefused("files_fetch", 409, "state_conflict"), "not_found", 1),
        (GuestUnreachable("files_fetch"), "upstream_error", 4),
    ],
)
def test_the_guests_refusals_keep_the_runners_codes(
    store_dsn: str, start_github: Any, tmp_path: Path, guest_web: None, case: tuple[BaseException, str, int]
) -> None:
    refusal, code, attempt = case
    github = start_github(world=world())
    guest = FetchGuest(root=tmp_path / "guest", origin=github.url)
    guest.fail["fetch_files"] = refusal

    async def body(r: R10) -> None:
        sid = await r.session()
        await golden_changes(r, *FETCHING)
        op = await r.run(sid, "github.checkout", {"repo": REPO})
        assert (op.state, op.error_code, op.attempt) == ("failed", code, attempt)
        assert guest.imports == []

    run10(store_dsn, github, tmp_path, body, guest=guest)


def test_a_too_large_archive_is_refused_by_the_guest(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, guest_web: None
) -> None:
    github = start_github(world=world())
    guest = FetchGuest(root=tmp_path / "guest", origin=github.url)
    monkeypatch.setattr(fetch, "MAX_ARCHIVE_BYTES", 100)

    async def body(r: R10) -> None:
        sid = await r.session()
        await golden_changes(r, *FETCHING)
        op = await r.run(sid, "github.checkout", {"repo": REPO})
        assert (op.state, op.error_code) == ("failed", "size_exceeded")
        assert not (guest.work(sid) / DIR).exists()

    run10(store_dsn, github, tmp_path, body, guest=guest)


def answer(**overrides: Any) -> bytes:
    base: dict[str, Any] = {
        "files": 2,
        "bytes": 3,
        "skipped": 1,
        "listing": [
            {"path": "a", "blob": "1" * 40, "mode": "100644"},
            {"path": "b/c", "blob": "2" * 40, "mode": "100755"},
        ],
    }
    return json.dumps({**base, **overrides}).encode()


def two(**first: object) -> bytes:
    """An answer of two files whose first entry has `first` instead of its valid fields."""
    item = {"path": "a", "blob": "1" * 40, "mode": "100644", **first}
    return answer(listing=[item, {"path": "b", "blob": "2" * 40, "mode": "100644"}])


MALFORMED: list[bytes] = [
    answer(extra=1),  # a field the contract does not name
    json.dumps({"files": 0, "bytes": 0, "skipped": 0}).encode(),  # no listing
    answer(files=2**53),  # above the contract's largest count
    two(path="/etc/passwd"),
    two(path="../x"),
    two(path="a/./b"),
    two(path="a//b"),
    two(path="src/.GIT/config"),
    two(path="a\x01b"),
    two(path="x" * 4097),
    two(path=["a"]),
    two(mode=["100644"]),  # a list: no TypeError, a refusal
    two(mode={"m": 1}),
    two(blob=None),
    two(note="x"),  # a field of an entry the contract does not name
    answer(listing=[{"path": "a", "blob": "1" * 40}, {"path": "b", "blob": "2" * 40, "mode": "100644"}]),
]


@pytest.mark.parametrize("raw", MALFORMED)
def test_an_answer_outside_its_contract_is_refused(raw: bytes) -> None:
    """Review 2 of #2902: the listing is held to `guest/session-files-fetch.response.json` before it is recorded."""
    with pytest.raises(ValueError, match=r"."):
        checkout.answer_of(raw, "sha1")


def test_a_listing_of_more_entries_than_an_archive_holds_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    item = {"path": "a", "blob": "1" * 40, "mode": "100644"}
    monkeypatch.setattr(checkout, "CONTENT_LIMITS", tarsafe.Limits(max_bytes=1, max_entries=2))
    three = [{**item, "path": name} for name in ("a", "b", "c")]
    with pytest.raises(ValueError, match="listing"):
        checkout.answer_of(answer(files=3, listing=three), "sha1")
    assert checkout.answer_of(answer(files=2, listing=three[:2]), "sha1")[0] == {"files": 2, "bytes": 3}
    longest = {**item, "path": "/".join(["x" * 99] * 40) + "/" + "y" * 95}  # 4095 characters
    assert len(longest["path"]) == 4095
    assert checkout.answer_of(answer(files=1, listing=[longest]), "sha1")[1] == {longest["path"]: "1" * 40}


def test_the_answer_of_the_guest_is_checked() -> None:
    imported, found, executable, skipped = checkout.answer_of(answer(), "sha1")
    assert (imported, found, executable, skipped) == (
        {"files": 2, "bytes": 3},
        {"a": "1" * 40, "b/c": "2" * 40},
        frozenset({"b/c"}),
        1,
    )
    item = {"path": "a", "blob": "1" * 64, "mode": "100644"}
    assert checkout.answer_of(answer(files=1, listing=[item]), "sha256")[1] == {"a": "1" * 64}
    wrong: list[bytes] = [
        b"[]",
        b"{",
        b"[" * 100_000,
        answer(listing=None),
        answer(files=-1),
        answer(bytes="3"),
        answer(skipped=True),
        answer(files=3),
        two(mode="120000"),
        answer(listing=[{"path": "a", "blob": "1" * 40, "mode": "100644"}] * 2),
        two(path=""),
        two(blob="1" * 64),
        two(blob="G" * 40),
        answer(listing=["a", "b"]),
    ]
    for raw in wrong:
        with pytest.raises(ValueError, match=r"."):
            checkout.answer_of(raw, "sha1")


def test_the_guest_keeps_the_runners_bounds_of_the_call() -> None:
    """The guest refuses an answer the runner would refuse (`answer_too_large`, before anything moves), and its one
    deadline ends the request before the runner's read timeout of the call, with room for the move and the answer."""
    assert fetch.ANSWER_MAX_BYTES == guest_client.FETCH_ANSWER_MAX_BYTES
    assert fetch.DEADLINE_S + 60 <= guest_client.FILES_TIMEOUT_S
    assert fetch.READ_TIMEOUT_S < fetch.DEADLINE_S
    assert "answer_too_large" in checkout.FALLBACK_CAUSES


@pytest.mark.parametrize(
    ("url", "ok"),
    [
        (f"https://{checkout.CODELOAD}/o/r/legacy.tar.gz/{'a' * 40}?token=x", True),
        (f"https://{checkout.CODELOAD}:443/o/r", False),
        (f"https://user@{checkout.CODELOAD}/o/r", False),
        (f"http://{checkout.CODELOAD}/o/r", False),
        ("https://github.com/o/r", False),
        (f"https://{checkout.CODELOAD}.example/o/r", False),
        (f"https://{checkout.CODELOAD}/" + "x" * checkout.LINK_MAX, False),
        ("https://[::1/x", False),
        (f"https://{checkout.CODELOAD}/o r", False),
        (f"https://{checkout.CODELOAD}/o\\r", False),
        (f"https://{checkout.CODELOAD}/\u00e4", False),
        (f"https://{checkout.CODELOAD}/o\x7f", False),
    ],
)
def test_the_runner_hands_over_only_a_link_the_guest_accepts(url: str, ok: bool) -> None:
    assert checkout.guest_link(url) is ok
    assert fetch.link_ok(url) is ok
