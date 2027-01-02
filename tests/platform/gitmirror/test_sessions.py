"""The git data of sessions in the Git mirror (ADR-5951) against the real `git`: what a session writes is read back from
its own namespace alone, nothing is stored twice, and no maintenance drops what a session still needs."""

from __future__ import annotations

import json
import os
import shutil
import threading
import time
import uuid
from collections.abc import Mapping
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_gitmirror import pack, server, sessions, store, ticket
from agent_gitmirror.git import Done, GitStopped
from agent_gitmirror.sessions import Scope
from agent_runner.github import gitsend, gitwire
from tests.platform.gitmirror.conftest import Start
from tests.platform.gitmirror.kit import (
    REPO,
    SIGNING_KEY,
    Answer,
    Bench,
    Made,
    Upstream,
    commit_of,
    git,
    objects,
    payload,
    until,
)

NAMES = ("org", "wg", "task", "session")
Ids = dict[str, Any]


def ids(**same: str) -> Ids:
    """The IDs of a new session, `same` taken over."""
    return {name: same.get(name, str(uuid.uuid4())) for name in NAMES}


def scope(who: Mapping[str, str]) -> Scope:
    return Scope.of({**who, "repo": REPO})


def post(bench: Bench, action: str, body: bytes, who: Mapping[str, str], **more: Any) -> Answer:
    use = more.pop("use", ticket.SESSION_WRITE)
    signed = ticket.sign(SIGNING_KEY, payload(use, **{"repo": REPO, **who, **more}))
    headers = {"Git-Protocol": "version=2", "Content-Type": "application/x-git-upload-pack-request"}
    return bench.post(f"/{REPO}.git/session/{action}", body, signed, headers)


def keep(bench: Bench, made: Made, who: Mapping[str, str]) -> Answer:
    return post(bench, "keep", made.pack, who)


def read(bench: Bench, sha: str, who: Mapping[str, str], *, depth: int | None = 1, **more: Any) -> Answer:
    body = gitwire.fetch_request([sha], depth=depth)
    return post(bench, "git-upload-pack", body, who, **{"use": ticket.SESSION_READ, **more})


def missing(bench: Bench, shas: list[str], who: Mapping[str, str]) -> list[str]:
    answer = post(bench, "missing", json.dumps({"objects": shas}).encode(), who)
    assert answer.status == 200, answer.body
    found: list[str] = json.loads(answer.body)["missing"]
    return found


def refusal(answer: Answer) -> tuple[int, object]:
    return answer.status, answer.error


def own(path: Path) -> set[str]:
    """Every object a session repository holds itself, without what it borrows."""
    borrowed = path / "objects/info/alternates"
    kept = borrowed.read_text("utf-8")
    borrowed.unlink()
    try:
        out = git("cat-file", "--batch-check=%(objectname)", "--batch-all-objects", cwd=path)
    finally:
        borrowed.write_text(kept, "utf-8")
    return set(out.split())


def whole(path: Path) -> None:
    git("fsck", "--full", "--strict", "--no-dangling", cwd=path)


@pytest.fixture
def first(upstream: Upstream) -> str:
    return upstream.create()


def test_a_commit_is_read_back_before_it_is_on_github(
    first: str, start: Start, upstream: Upstream, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("INFO", "agent_gitmirror")
    bench, who = start(), ids()
    made = commit_of({"README.md": "first\n", "new.txt": "new\n"}, first)
    assert missing(bench, made.ids, who) == made.ids[1:]  # the unchanged file is there already
    answer = keep(bench, made, who)
    assert (answer.status, json.loads(answer.body)) == (200, {"commit": made.sha})
    assert set(objects(read(bench, made.sha, who))) == set(made.ids)
    with pytest.raises(Exception, match="returned non-zero exit status"):
        git("cat-file", "-e", made.sha, cwd=upstream.path())
    # a commit on it, which only names what the first one brought, and the same write once more
    second = commit_of({"README.md": "first\n", "new.txt": "new\n", "b.txt": "b\n"}, made.sha)
    only = Made(second.sha, [item for item in second.objects if item != ("blob", b"new\n")])
    for _ in range(2):
        assert keep(bench, only, who).status == 200
    found = objects(read(bench, second.sha, who, depth=None))
    assert {made.sha, second.sha, first, *second.ids} <= set(found)
    path = bench.service.scheduler.sessions.path(scope(who))
    refs = git("for-each-ref", "--format=%(refname)", cwd=path).split()
    assert sorted(refs) == sorted(scope(who).refs + sha for sha in (made.sha, second.sha))
    whole(path)
    until(lambda: "route=session-git-upload-pack" in caplog.text, "the log line")
    assert f"session={who['session']}" in caplog.text
    count = bench.service.metrics.value
    assert count("gitmirror_session_requests_total", repo=REPO, action="keep", result="ok") == 3
    assert count("gitmirror_session_bytes_received_total", repo=REPO) >= len(made.pack)


def test_the_route_of_the_mirrored_repository_never_gives_an_object_of_a_session(first: str, start: Start) -> None:
    bench, who = start(), ids()
    made = commit_of({"secret.txt": "of a session\n"}, first)
    assert keep(bench, made, who).status == 200
    for sha in (made.sha, *made.ids):
        assert refusal(bench.fetch([sha])) == (404, "commit_missing")
    found = objects(bench.fetch([first], depth=None))
    assert not set(made.ids) & set(found)
    assert not any("sessions" in name for name in bench.refs())
    assert bench.service.store.maintain(REPO)
    assert refusal(bench.fetch([made.sha])) == (404, "commit_missing")


def test_a_session_reads_its_own_namespace_alone(first: str, start: Start) -> None:
    bench, who = start(), ids()
    made = commit_of({"a.txt": "a\n"}, first)
    assert keep(bench, made, who).status == 200
    others = [
        ids(org=who["org"], wg=who["wg"], task=who["task"]),
        ids(org=who["org"], wg=who["wg"], session=who["session"]),
        ids(org=who["org"], task=who["task"], session=who["session"]),
        ids(wg=who["wg"], task=who["task"], session=who["session"]),
    ]
    for other in others:
        assert refusal(read(bench, made.sha, other)) == (404, "commit_missing")
    # nor what is there but is no commit of the session: a tree, or the commit it stands on
    for sha in (made.ids[1], first):
        assert refusal(read(bench, sha, who)) == (404, "commit_missing")


def test_an_object_of_another_session_is_not_taken_as_there(first: str, start: Start) -> None:
    """Naming an object is no proof of having it: the client learns nothing, and the write is refused."""
    bench, who = start(), ids()
    other = ids(org=who["org"], wg=who["wg"])
    theirs = commit_of({"a.txt": "theirs\n"}, first)
    assert keep(bench, theirs, other).status == 200
    assert missing(bench, theirs.ids, who) == theirs.ids
    bare = Made("", [theirs.objects[1], ("commit", commit_of({"a.txt": "theirs\n"}, first).objects[-1][1])])
    assert refusal(post(bench, "keep", gitsend.pack(bare.objects), who)) == (422, "incomplete")
    assert refusal(keep(bench, commit_of({"b.txt": "b\n"}, theirs.sha), who)) == (422, "incomplete")


def test_nothing_is_stored_twice_in_a_workgroup(first: str, start: Start) -> None:
    bench, who = start(), ids()
    made = commit_of({"README.md": "first\n", "shared.txt": "shared\n"}, first)
    assert keep(bench, made, who).status == 200
    path = bench.service.scheduler.sessions.path(scope(who))
    assert own(path) == set(made.ids[1:])  # sent whole, and the file the mirrored repository has was left out
    before = sum(store.sizes(path / "objects"))
    beside = ids(org=who["org"], wg=who["wg"])
    assert keep(bench, made, beside).status == 200
    assert (own(path), sum(store.sizes(path / "objects"))) == (set(made.ids[1:]), before)
    assert set(objects(read(bench, made.sha, beside))) == set(made.ids)
    elsewhere = ids(org=who["org"])  # another workgroup shares nothing
    assert keep(bench, made, elsewhere).status == 200
    assert own(bench.service.scheduler.sessions.path(scope(elsewhere))) == set(made.ids[1:])


def old(path: Path) -> None:
    """Every object of the repository as if written long before `KEEP_DAYS`."""
    past = time.time() - 40 * 86400
    for file in (path / "objects").rglob("*"):
        if file.is_file():
            os.utime(file, (past, past))
    for file in path.glob("objects/pack/*.mtimes"):
        file.unlink()


def gone(bench: Bench, sha: str) -> bool:
    return bench.service.store.kinds(REPO, [sha], time.monotonic() + store.READ_SECONDS)[sha] is None


def test_the_maintenance_keeps_what_a_session_needs(first: str, start: Start, upstream: Upstream) -> None:
    """The branch a session's commit stands on is deleted at GitHub: the mirrored repository drops its commits, and the
    session's commit stays whole, also after the next rounds of both maintenances."""
    left = upstream.branch("topic", {"README.md": "first\n", "left.txt": "left\n"}, first)
    bench, who = start(), ids()
    kept = bench.service.scheduler.sessions
    made = commit_of({"README.md": "first\n", "left.txt": "left\n", "new.txt": "new\n"}, left)
    assert keep(bench, made, who).status == 200
    path = kept.path(scope(who))
    assert left not in own(path)  # on a branch of the mirrored repository: borrowed
    upstream.ref("refs/heads/topic", None)
    bench.signal()
    for _ in range(2):
        old(bench.service.store.path(REPO))
        assert bench.service.store.maintain(REPO)
        assert gone(bench, left)
        kept.pack(REPO)
        whole(path)
    assert {left, made.sha, first} <= set(objects(read(bench, made.sha, who, depth=None)))
    assert left in own(path)


def test_a_commit_on_an_object_no_ref_reaches_is_secured_at_once(first: str, start: Start, upstream: Upstream) -> None:
    bench, who = start(), ids()
    loose = upstream.commit({"loose.txt": "loose\n"}, first)  # on no ref: the mirror fetches it for the write
    made = commit_of({"loose.txt": "loose\n", "new.txt": "new\n"}, loose)
    assert keep(bench, made, who).status == 200
    assert loose in own(bench.service.scheduler.sessions.path(scope(who)))


def test_without_the_copy_nothing_is_dropped(
    first: str, start: Start, upstream: Upstream, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    left = upstream.branch("topic", {"left.txt": "left\n"}, first)
    bench, who = start(), ids()
    kept = bench.service.scheduler.sessions
    assert keep(bench, commit_of({"new.txt": "new\n"}, left), who).status == 200
    upstream.ref("refs/heads/topic", None)
    bench.signal()
    old(bench.service.store.path(REPO))
    run = bench.service.git.run

    def full(args: Any, **more: Any) -> Done:
        return Done(128, b"", b"fatal: no space\n") if "pack-objects" in args else run(args, **more)

    with monkeypatch.context() as patch:
        patch.setattr(bench.service.git, "run", full)
        assert not bench.service.store.maintain(REPO)
        assert "cannot be secured" in caplog.text
        assert "skipped: the data of sessions is not secured" in caplog.text
        late = upstream.commit({"late.txt": "late\n"}, first)
        # a write that cannot be secured is not confirmed, and nothing says it was kept
        made = commit_of({"late.txt": "late\n", "x": "x\n"}, late)
        assert refusal(keep(bench, made, who)) == (500, "internal")
        assert refusal(read(bench, made.sha, who)) == (404, "commit_missing")
    assert not gone(bench, left)
    assert keep(bench, made, who).status == 200
    assert bench.service.store.maintain(REPO)
    assert gone(bench, left)
    whole(kept.path(scope(who)))


def test_an_object_that_is_nowhere_is_named(first: str, start: Start, monkeypatch: pytest.MonkeyPatch) -> None:
    bench, who = start(), ids()
    kept = bench.service.scheduler.sessions
    assert keep(bench, commit_of({"new.txt": "new\n"}, first), who).status == 200
    monkeypatch.setattr(kept, "_reached", lambda *_args: {"1" * 40})
    assert not kept.secure(REPO)
    with pytest.raises(OSError, match="an object of a session is missing"):
        kept._secure(kept.path(scope(who)), REPO, ["--all"])


def test_the_pack_of_session_data_that_fails_is_logged(
    first: str, start: Start, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    bench, who = start(), ids()
    assert keep(bench, commit_of({"new.txt": "new\n"}, first), who).status == 200
    half = bench.service.scheduler.sessions.root / who["org"] / who["wg"] / "acme/half.git"
    half.mkdir()  # a repository whose creation was cut off is no session data yet

    def stopped(*_args: Any, **_more: Any) -> Done:
        raise GitStopped

    monkeypatch.setattr(bench.service.git, "run", stopped)
    bench.service.scheduler.sessions.pack(REPO)
    assert "cannot be packed: GitStopped" in caplog.text


@pytest.mark.parametrize(
    "objects_of",
    [
        lambda made: [*made.objects, *made.objects[-1:]],
        lambda made: made.objects[:-1],
        lambda made: [("blob", b"")],
        # a commit without an author, and a tree that names `.git`: the strict checks of `git` refuse both
        lambda made: [*made.objects[:-1], ("commit", made.objects[-1][1].partition(b"\nparent")[0] + b"\n\nx")],
        lambda made: [("blob", b"x"), *_dotgit()],
        # the tree of the commit is a blob of the pack
        lambda made: [("blob", b"x"), ("commit", _on_a_blob())],
    ],
)
def test_a_broken_or_hostile_pack_is_refused(first: str, start: Start, objects_of: Any) -> None:
    bench, who = start(), ids()
    made = commit_of({"a.txt": "a\n"}, first)
    assert refusal(post(bench, "keep", gitsend.pack(objects_of(made)), who)) == (422, "pack_invalid")
    path = bench.service.scheduler.sessions.path(scope(who))
    assert not path.exists() or (git("for-each-ref", cwd=path), own(path)) == ("", set())


def _dotgit() -> list[tuple[str, bytes]]:
    made = commit_of({".git": "x"})
    return made.objects[1:]


def _on_a_blob() -> bytes:
    blob = commit_of({"a": "x"}).ids[0].encode()
    text = commit_of({"a": "x"}).objects[-1][1]
    return b"tree " + blob + text[45:]


def test_a_commit_that_names_something_absent(first: str, start: Start) -> None:
    bench, who = start(), ids()
    made = commit_of({"a.txt": "a\n"}, first)
    assert refusal(post(bench, "keep", gitsend.pack(made.objects[1:]), who)) == (422, "incomplete")  # no blob
    assert refusal(keep(bench, commit_of({"a.txt": "a\n"}, "1" * 40), who)) == (422, "incomplete")  # no parent
    tree = git("rev-parse", f"{first}^{{tree}}", cwd=bench.upstream.path()).strip()
    assert refusal(keep(bench, commit_of({"a.txt": "a\n"}, tree), who)) == (422, "incomplete")  # a tree as parent


def test_a_ref_that_cannot_be_written(first: str, start: Start, monkeypatch: pytest.MonkeyPatch) -> None:
    bench, who = start(), ids()
    run = bench.service.git.run

    def refused(args: Any, **more: Any) -> Done:
        return Done(0, b"000eunpack ok\n0000", b"") if "receive-pack" in args else run(args, **more)

    monkeypatch.setattr(bench.service.git, "run", refused)
    assert refusal(keep(bench, commit_of({"a.txt": "a\n"}, first), who)) == (500, "internal")


def test_a_full_volume_refuses_a_write_and_removes_nothing(
    first: str, start: Start, monkeypatch: pytest.MonkeyPatch
) -> None:
    bench, who = start(), ids()
    made = commit_of({"a.txt": "a\n"}, first)
    assert keep(bench, made, who).status == 200
    usage = SimpleNamespace(free=sessions.RESERVE_BYTES, total=1)
    with monkeypatch.context() as patch:
        patch.setattr(shutil, "disk_usage", lambda _path: usage)
        assert refusal(keep(bench, commit_of({"b.txt": "b\n"}, first), who)) == (507, "no_space")
    assert made.sha in objects(read(bench, made.sha, who))


def test_the_tickets_of_the_routes(first: str, start: Start) -> None:
    """Each route takes its own use alone, for its repository, and says nothing before."""
    bench, who = start(), ids()
    made = commit_of({"a.txt": "a\n"}, first)
    assert keep(bench, made, who).status == 200
    for action in ("missing", "keep", "git-upload-pack"):
        right = ticket.SESSION_READ if action == "git-upload-pack" else ticket.SESSION_WRITE
        for use in ticket.KEYS.keys() - {right}:
            plain = {} if use in (ticket.FETCH, ticket.SYNC) else who
            assert refusal(post(bench, action, b"", plain, use=use)) == (403, "ticket_repo")
        assert refusal(post(bench, action, b"", who, use=right, repo="acme/other")) == (403, "ticket_repo")
        assert refusal(post(bench, action, b"", who, use=right, life=-60)) == (401, "ticket_expired")
        assert refusal(bench.post(f"/{REPO}.git/session/{action}", b"", None)) == (401, "ticket_missing")
        signed = ticket.sign(SIGNING_KEY, payload(right, "acme/no", **who))
        assert refusal(bench.post(f"/acme/no.git/session/{action}", b"", signed)) == (404, "not_covered")
    for use in (ticket.SESSION_READ, ticket.SESSION_WRITE):  # nor does one of them open the mirrored repository
        signed = ticket.sign(SIGNING_KEY, payload(use, **who))
        assert refusal(bench.fetch([first], signed=signed)) == (403, "ticket_repo")
    assert refusal(bench.ask("POST", f"/{REPO}.git/session/other")) == (404, "not_found")


def test_a_repository_before_its_first_fetch(upstream: Upstream, start: Start) -> None:
    bench, who = start(synced=False), ids()
    until(lambda: bench.synced("start", result="failed"), "the failed first fetch")
    for action in ("missing", "keep"):
        assert refusal(post(bench, action, b"", who)) == (503, "not_ready")
    assert refusal(read(bench, "1" * 40, who)) == (503, "not_ready")


@pytest.mark.parametrize(
    "body",
    [
        b"{",
        b"[]",
        b"{}",
        b'{"objects":[],"more":1}',
        b'{"objects":1}',
        b'{"objects":[]}',
        b'{"objects":[1]}',
        b'{"objects":["x"]}',
    ],
)
def test_a_list_of_objects_of_another_form(first: str, start: Start, body: bytes) -> None:
    assert refusal(post(start(), "missing", body, ids())) == (400, "request_invalid")


def test_the_bounds_of_a_write(first: str, start: Start, monkeypatch: pytest.MonkeyPatch) -> None:
    bench, who = start(), ids()
    # more than any other request may send
    large = commit_of({"large.txt": os.urandom(1_500_000).hex()}, first)
    assert len(large.pack) > server.BODY_BYTES + server.HEAD_BYTES
    assert keep(bench, large, who).status == 200
    assert large.sha in objects(read(bench, large.sha, who))
    monkeypatch.setattr(pack, "PACK_BYTES", server.BODY_BYTES + 1)
    assert refusal(keep(bench, large, who)) == (413, "too_large")
    writes = bench.service.main.site.writes
    for _ in range(server.WRITES):
        assert writes.acquire(blocking=False)
    assert refusal(keep(bench, large, who)) == (503, "busy")
    for _ in range(server.WRITES):
        writes.release()


def test_writes_of_one_workgroup_at_once(first: str, start: Start) -> None:
    """The first ones create the repository together; each commit is there afterwards."""
    bench, base = start(), ids()
    who = [ids(org=base["org"], wg=base["wg"]) for _ in range(server.WRITES)]
    made = [commit_of({"same.txt": "same\n", "n.txt": str(number)}, first) for number in range(len(who))]
    answers: dict[int, int] = {}
    threads = [
        threading.Thread(target=lambda n=number: answers.update({n: keep(bench, made[n], who[n]).status}))
        for number in range(len(who))
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert set(answers.values()) == {200}
    for commit, session in zip(made, who, strict=True):
        assert commit.sha in objects(read(bench, commit.sha, session))
    whole(bench.service.scheduler.sessions.path(scope(base)))


def test_the_size_of_a_workgroups_data(first: str, start: Start) -> None:
    bench, who = start(), ids()
    assert keep(bench, commit_of({"a.txt": "a\n" * 5000}, first), who).status == 200
    bench.service.scheduler.sessions.measure()
    size = bench.service.metrics.value("gitmirror_session_disk_bytes", org=who["org"], wg=who["wg"])
    assert size > 0
    lines = bench.service.main.site.figures().splitlines()
    assert f'gitmirror_session_disk_bytes{{org="{who["org"]}",wg="{who["wg"]}"}} {size:.15g}' in lines
    assert any(line.startswith("gitmirror_disk_size_bytes ") for line in lines)


def test_the_data_survives_a_restart(first: str, start: Start) -> None:
    bench, who = start(), ids()
    made = commit_of({"a.txt": "a\n"}, first)
    assert keep(bench, made, who).status == 200
    bench.service.stop()
    again = start()
    assert made.sha in objects(read(again, made.sha, who))
    path = again.service.scheduler.sessions.path(scope(who))
    assert not (path / "objects/info/alternates").read_text("utf-8").startswith("/")
