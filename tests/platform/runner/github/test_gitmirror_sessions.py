"""U-RUN-github (ADR-5951): the commits of a session on their way into the Git mirror - what waits on the device and how
it is sealed, each outcome of a flush, and that nothing of it ever fails the operation."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import httpx
import pytest

from agent_runner.github import gitmirror, gitmirror_facts, gitmirror_sessions, gitobj, gitsend, gitwire, signing
from agent_runner.github.gitmirror import MirrorFailed
from agent_runner.github.gitmirror_sessions import Outbox, Sender
from agent_runner.taskwipe import wipe
from tests.platform.gitmirror.kit import Made, commit_of

TASK, SESSION = "01a2d7f0-9fbb-7571-a61f-f90947da5e2d", "01a2d80a-60d4-73cc-8688-b914d2aa2af2"
REPO = "Octo-Org/Hello"
GRANTED = {"url": "http://mirror.example", "ticket": "cGF5bG9hZA.c2ln"}
WHO = signing.Person("Test", "test@example.com", 1_800_000_000)
Answer = Callable[[httpx.Request], httpx.Response]


def box_of(tmp_path: Path) -> Outbox:
    return Outbox(gitmirror_sessions.directory(tmp_path / "tmp"), TASK, SESSION, REPO)


def named(made: Made) -> dict[str, tuple[str, bytes]]:
    return dict(zip(made.ids, made.objects, strict=True))


# -- what waits -------------------------------------------------------------------------------------------------------


def test_a_waiting_commit_is_sealed_and_read_back_in_its_order(tmp_path: Path) -> None:
    box = box_of(tmp_path)
    assert box.waiting() == []
    first, second = commit_of({"a.txt": "a secret of the work\n"}), commit_of({"b.txt": "b\n"})
    box.add(first.sha, first.objects)
    box.add(second.sha, second.objects)
    waiting = box.waiting()
    assert [(item.number, item.sha, item.lost) for item in waiting] == [(1, first.sha, None), (2, second.sha, None)]
    assert box.read(waiting[0]) == named(first)
    raw = waiting[0].path.read_bytes()
    assert not raw.startswith(b"PACK")
    assert waiting[0].path.stat().st_mode & 0o777 == 0o600
    assert box.path == tmp_path / "git-unsent" / f"{TASK}.{SESSION}" / "octo-org/hello"
    (box.path / "00000003.half.new").write_bytes(b"")  # a write the daemon's end cut short
    assert box.waiting() == waiting


def test_a_commit_that_cannot_be_kept_still_counts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    box, made = box_of(tmp_path), commit_of({"a.txt": "a\n"})
    box.add("1" * 40, (), gitmirror_sessions.LARGE)
    box.add("2" * 40, (), gitmirror_sessions.UNREADABLE)
    monkeypatch.setattr(gitmirror_sessions, "WAITING_BYTES", 10)
    box.add(made.sha, made.objects)
    assert [item.lost for item in box.waiting()] == ["large", "unreadable", "large"]
    assert all(item.path.stat().st_size == 0 for item in box.waiting())


def test_the_wipe_of_a_task_removes_what_waits_of_it_alone(tmp_path: Path) -> None:
    root = gitmirror_sessions.directory(tmp_path / "tmp")
    other = "01a2d7f0-9fbb-7571-a61f-f90947da5e2e"
    made = commit_of({"a.txt": "a\n"})
    for task in (TASK, other):
        Outbox(root, task, SESSION, REPO).add(made.sha, made.objects)
    wipe.remove_files([root], frozenset({TASK}))
    assert [entry.name for entry in root.iterdir()] == [f"{other}.{SESSION}"]


# -- the bytes of a commit --------------------------------------------------------------------------------------------


def body_of(**more: Any) -> dict[str, Any]:
    return {"message": "Work.", "tree": "a" * 40, "parents": ["b" * 40], **more}


def test_the_commit_this_device_described_is_made_again() -> None:
    text = signing.commit_text("a" * 40, ["b" * 40], WHO, WHO, "Work.")
    plain = body_of(author=WHO.api(), committer=WHO.api())
    assert gitmirror_sessions.commit_object(signing.object_id(text), plain, {}) == text
    signature = signing.sign(bytes(32), text)
    signed = signing.with_signature(text, signature)
    found = gitmirror_sessions.commit_object(signing.object_id(signed), {**plain, "signature": signature}, {})
    assert found == signed
    assert gitmirror_sessions.commit_object("c" * 40, plain, {}) is None


@pytest.mark.parametrize("ended", ["", "\n "])
def test_a_commit_github_signed_comes_from_its_answer(ended: str) -> None:
    """GitHub's own signature may end with one more, empty line in the commit than in the answer."""
    text = signing.commit_text("a" * 40, ["b" * 40], WHO, WHO, "Work.\n\nMore.")
    head, _, message = text.partition(b"\n\n")
    signed = head + b"\ngpgsig -----BEGIN-----\n abc\n -----END-----" + ended.encode() + b"\n\n" + message
    checked = {"payload": text.decode(), "signature": "-----BEGIN-----\nabc\n-----END-----\n"}
    found = gitmirror_sessions.commit_object(signing.object_id(signed), body_of(), {"verification": checked})
    assert found == signed


@pytest.mark.parametrize("answer", [{}, {"verification": None}, {"verification": {"payload": "x", "signature": None}}])
def test_an_answer_without_a_signature_gives_no_commit(answer: dict[str, Any]) -> None:
    assert gitmirror_sessions.commit_object("c" * 40, body_of(), answer) is None


# -- one commit to the mirror -----------------------------------------------------------------------------------------


class Mirror:
    """A mirror behind a mock transport: it lacks `lacks` of the named objects (None: all) and keeps every pack."""

    def __init__(self, lacks: list[str] | None = None) -> None:
        self.lacks = lacks
        self.kept: dict[str, list[str]] = {}
        self.asked: list[httpx.Request] = []
        self.failing: dict[str, Answer] = {}
        """Another answer, by the last part of the path."""

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.asked.append(request)
        action = request.url.path.rpartition("/")[2]
        if action in self.failing:
            return self.failing[action](request)
        if action == "missing":
            asked = json.loads(request.content)["objects"]
            return httpx.Response(200, json={"missing": asked if self.lacks is None else self.lacks})
        found = [(sha, kind) for sha, kind, _ in gitwire.entries(memoryview(request.content), limit=10**7)]
        commit = next(sha for sha, kind in found if kind == "commit")
        self.kept[commit] = [sha for sha, _ in found]
        return httpx.Response(200, json={"commit": commit})


def sender(mirror: Answer) -> Sender:
    return Sender(GRANTED["url"], GRANTED["ticket"], REPO, transport=httpx.MockTransport(mirror))


def test_only_what_the_mirror_lacks_is_sent_and_always_the_commit() -> None:
    made = commit_of({"a.txt": "a\n", "b.txt": "b\n"})
    a, b, tree, sha = made.ids
    for lacks, sent in ((None, [a, b, tree, sha]), ([b, tree], [b, tree, sha]), ([], [sha])):
        mirror = Mirror(lacks)
        asyncio.run(sender(mirror).keep(sha, named(made)))
        assert mirror.kept == {sha: sent}
        paths = [request.url.path for request in mirror.asked]
        assert paths == [f"/octo-org/hello.git/session/{action}" for action in ("missing", "keep")]
        assert {request.headers["Authorization"] for request in mirror.asked} == {f"Bearer {GRANTED['ticket']}"}


def raising(error: type[httpx.RequestError]) -> Answer:
    def fail(request: httpx.Request) -> httpx.Response:
        raise error("no", request=request)

    return fail


@pytest.mark.parametrize(
    ("action", "answer", "outcome"),
    [
        *(
            ("keep", lambda _request, status=status: httpx.Response(status), outcome)
            for status, outcome in (
                (401, "refused"),
                (403, "refused"),
                (404, "invalid"),
                (413, "rejected"),
                (422, "rejected"),
                (500, "invalid"),
                (503, "busy"),
                (507, "full"),
                (302, "invalid"),
            )
        ),
        ("missing", raising(httpx.ConnectError), "unreachable"),
        ("missing", raising(httpx.ConnectTimeout), "unreachable"),
        ("keep", raising(httpx.ReadTimeout), "slow"),
        ("keep", raising(httpx.ReadError), "invalid"),
        ("missing", lambda _request: httpx.Response(200, content=b"no json"), "invalid"),
        ("missing", lambda _request: httpx.Response(200, json=["a"]), "invalid"),
        ("missing", lambda _request: httpx.Response(200, json={"missing": "a"}), "invalid"),
        ("keep", lambda _request: httpx.Response(200, json={"commit": "0" * 40}), "invalid"),
        ("missing", lambda _request: httpx.Response(200, content=b" " * 2000), "invalid"),
    ],
)
def test_every_failure_of_the_mirror_has_its_outcome(
    action: str, answer: Answer, outcome: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(gitmirror_sessions, "ANSWER_LIMIT", 1000)
    mirror, made = Mirror(), commit_of({"a.txt": "a\n"})
    mirror.failing[action] = answer
    with pytest.raises(MirrorFailed) as failed:
        asyncio.run(sender(mirror).keep(made.sha, named(made)))
    assert failed.value.outcome == outcome
    assert mirror.kept == {}


# -- a flush ----------------------------------------------------------------------------------------------------------


class Scene:
    """An operation of the session, with a mirror in place of the network."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, hub: str = "http://hub.example") -> None:
        self.mirror, self.lines = Mirror(), list[str]()
        self.calls: list[tuple[str, str]] = []
        self.box = box_of(tmp_path)
        self.checked: dict[str, Any] = {gitmirror_facts.SESSION_DATA: GRANTED}
        identity = SimpleNamespace(device=SimpleNamespace(hub_url=hub))
        self.ctx = cast(
            Any,
            SimpleNamespace(
                operation=SimpleNamespace(id="op", type="github.commit", checked=self.checked),
                session=SimpleNamespace(id=SESSION, task_id=TASK),
                params={"repo": REPO},
                context=SimpleNamespace(config=SimpleNamespace(tmp_dir=tmp_path / "tmp"), identity=identity),
                env=SimpleNamespace(log=self.lines.append),
            ),
        )
        meter = SimpleNamespace(count=lambda label, outcome: self.calls.append((label, outcome)))
        self.github = cast(Any, SimpleNamespace(meter=meter))
        transport = httpx.MockTransport(self.mirror)
        monkeypatch.setattr(
            gitmirror_sessions, "Sender", lambda url, ticket, repo: Sender(url, ticket, repo, transport=transport)
        )

    def add(self, count: int = 1) -> list[Made]:
        made = [commit_of({"a.txt": f"{number}\n"}) for number in range(count)]
        for item in made:
            self.box.add(item.sha, item.objects)
        return made

    def flush(self) -> dict[str, Any]:
        return asyncio.run(gitmirror_sessions.flush(self.ctx, self.github))

    def outcomes(self) -> list[str]:
        assert {label for label, _ in self.calls} <= {gitmirror_sessions.LABEL}
        return [outcome for _, outcome in self.calls]


@pytest.fixture
def scene(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Scene:
    return Scene(tmp_path, monkeypatch)


def test_what_waits_is_sent_once_and_removed(scene: Scene) -> None:
    made = scene.add(2)
    assert scene.flush() == {"session_mirror": {"behind": 0}}
    assert list(scene.mirror.kept) == [item.sha for item in made]
    assert scene.box.waiting() == []
    assert scene.outcomes() == ["kept", "kept"]
    assert len(scene.lines) == 1
    assert scene.lines[0].startswith(
        f"runner.github session_mirror operation_id=op session={SESSION} repo={REPO} outcome=kept kept=2 behind=0 ms="
    )
    assert GRANTED["ticket"] not in scene.lines[0]
    asked = len(scene.mirror.asked)
    assert scene.flush() == {"session_mirror": {"behind": 0}}  # nothing waits: no request and no line
    assert (len(scene.mirror.asked), len(scene.lines)) == (asked, 1)


def test_without_a_ticket_nothing_is_kept_or_sent(scene: Scene) -> None:
    scene.checked.clear()
    made = commit_of({"a.txt": "a\n"})
    options = {"body": body_of(), "answer": {}, "content": made.objects[:-1]}
    found = asyncio.run(gitmirror_sessions.made(scene.ctx, scene.github, made.sha, **options))
    assert (found, scene.flush()) == ({}, {})
    assert (scene.box.waiting(), scene.mirror.asked, scene.lines) == ([], [], [])


def test_a_mirror_that_fails_ends_the_flush_and_the_next_ticket_sends_the_rest(scene: Scene) -> None:
    made = scene.add(3)
    scene.mirror.failing["missing"] = lambda _request: httpx.Response(503)
    assert scene.flush() == {"session_mirror": {"behind": 3, "reason": "busy"}}
    assert (len(scene.mirror.asked), scene.outcomes()) == (1, ["busy"])
    scene.mirror.failing.clear()
    assert scene.flush() == {"session_mirror": {"behind": 0}}
    assert list(scene.mirror.kept) == [item.sha for item in made]


def test_a_commit_the_mirror_rejects_does_not_hold_up_the_next(scene: Scene) -> None:
    bad, good = scene.add(2)
    answers = iter([httpx.Response(422)])

    def once(request: httpx.Request) -> httpx.Response:
        found = next(answers, None)
        if found is None:
            del scene.mirror.failing["keep"]
            return scene.mirror(request)
        return found

    scene.mirror.failing["keep"] = once
    assert scene.flush() == {"session_mirror": {"behind": 1, "reason": "rejected"}}
    assert scene.outcomes() == ["rejected", "kept"]
    assert list(scene.mirror.kept) == [good.sha]
    assert [item.sha for item in scene.box.waiting()] == [bad.sha]


def test_a_commit_that_is_not_here_any_more_stays_counted(scene: Scene) -> None:
    scene.box.add("1" * 40, (), gitmirror_sessions.LARGE)
    scene.add()
    assert scene.flush() == {"session_mirror": {"behind": 1, "reason": "large"}}
    assert scene.outcomes() == ["kept"]


def test_a_slow_mirror_ends_the_flush_at_its_bound(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    scene.add(2)
    monkeypatch.setattr(gitmirror_sessions, "TOTAL_S", 0.05)

    async def slow(*_args: Any) -> None:
        await asyncio.sleep(5)

    monkeypatch.setattr(Sender, "keep", slow)
    assert scene.flush() == {"session_mirror": {"behind": 2, "reason": "slow"}}
    assert scene.outcomes() == ["slow"]


def test_a_device_that_reaches_its_hub_over_tls_sends_nothing_without_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scene = Scene(tmp_path, monkeypatch, hub="https://hub.example")
    scene.add()
    assert scene.flush() == {"session_mirror": {"behind": 1, "reason": "invalid"}}
    assert scene.mirror.asked == []


def test_an_error_on_the_device_itself_never_reaches_the_operation(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(_self: Outbox) -> Any:
        raise OSError(28, "a path of the device")

    monkeypatch.setattr(Outbox, "waiting", broken)
    assert scene.flush() == {"session_mirror": {"behind": 1, "reason": "invalid"}}
    assert any("session_mirror_failed" in line and line.endswith("error=OSError") for line in scene.lines)
    assert not any("a path of the device" in line for line in scene.lines)


def test_a_file_that_does_not_open_does_not_hold_up_the_next(scene: Scene) -> None:
    _, good = scene.add(2)
    first = scene.box.waiting()[0].path
    first.write_bytes(first.read_bytes()[:-1])
    assert scene.flush() == {"session_mirror": {"behind": 1, "reason": "unreadable"}}
    assert list(scene.mirror.kept) == [good.sha]


# -- a new commit -----------------------------------------------------------------------------------------------------


def handed(scene: Scene, sha: str, body: dict[str, Any], content: Any, answer: object = None) -> dict[str, Any]:
    return asyncio.run(
        gitmirror_sessions.made(scene.ctx, scene.github, sha, body=body, answer=answer, content=content)
    )


def test_a_new_commit_goes_with_the_objects_it_brought(scene: Scene) -> None:
    tree = (b"tree", b"")
    sha_of_tree = gitobj.object_sha("tree", tree[1])
    text = signing.commit_text(sha_of_tree, [], WHO, WHO, "Work.")
    sha = signing.object_id(text)
    body = {"message": "Work.", "tree": sha_of_tree, "parents": [], "author": WHO.api(), "committer": WHO.api()}
    assert handed(scene, sha, body, [("tree", b"")]) == {"session_mirror": {"behind": 0}}
    assert scene.mirror.kept == {sha: [sha_of_tree, sha]}
    assert handed(scene, sha, body, None) == {"session_mirror": {"behind": 1, "reason": "large"}}
    assert handed(scene, "c" * 40, body, []) == {"session_mirror": {"behind": 2, "reason": "large"}}
    assert [item.lost for item in scene.box.waiting()] == ["large", "unreadable"]


def test_a_repository_of_sha256_is_left_out(scene: Scene) -> None:
    assert handed(scene, "a" * 64, body_of(), []) == {}
    assert scene.box.waiting() == []


def test_the_writes_are_counted_apart_from_the_reads() -> None:
    assert len({gitmirror.LABEL, gitmirror.OWN_LABEL, gitmirror_sessions.LABEL}) == 3
    assert gitmirror_sessions.PACK_LIMIT > gitsend.CONTENT_LIMIT
