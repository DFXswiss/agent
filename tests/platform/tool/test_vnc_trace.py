"""The diagnosis of a screen connection (`agent_platform.vnctrace`, ADR-106 section 4c): every message of both
directions with its type, size and time, however the bytes arrive; nothing of a content; a message it cannot read ends
only the reading, and a file it cannot write changes nothing for the viewer."""

from __future__ import annotations

import json
import os
import shutil
import struct
import tempfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from agent_platform import vnctrace
from agent_platform.errors import PlatformError
from agent_platform.vnctrace import SCREEN, VIEWER, Trace, create

SECRET = b"s3cret-text"
NOBODY = 65534
INIT = struct.pack(">HH", 20, 10) + bytes([32, 24, 0, 1]) + bytes(12) + struct.pack(">I", 4) + b"desk"


def _rectangle(width: int, height: int, encoding: int, data: bytes = b"") -> bytes:
    return struct.pack(">HHHHi", 0, 0, width, height, encoding) + data


def _update(*rectangles: bytes, count: int | None = None) -> bytes:
    return struct.pack(">BxH", 0, len(rectangles) if count is None else count) + b"".join(rectangles)


class Traced:
    """A trace into a file of the test with a clock the test sets."""

    def __init__(self, path: Path) -> None:
        self.path = path / "trace"
        self.now = 100.0
        self.descriptor = create(str(self.path))
        self.trace = Trace(self.descriptor, clock=lambda: self.now)

    def lines(self) -> list[dict[str, Any]]:
        return [json.loads(line) for line in self.path.read_text(encoding="utf-8").splitlines()]

    def messages(self, source: str) -> list[tuple[str, int]]:
        return [(line["type"], line["size"]) for line in self.lines() if line["from"] == source]


@pytest.fixture
def traced(tmp_path: Path) -> Traced:
    return Traced(tmp_path)


SCREEN_SAYS = [
    (INIT, "ServerInit"),
    (_update(_rectangle(2, 3, 0, bytes(24)), _rectangle(5, 5, 1, bytes(4))), "FramebufferUpdate"),
    (_update(_rectangle(9, 9, 6, struct.pack(">I", 7) + bytes(7))), "FramebufferUpdate"),
    (_update(_rectangle(9, 9, 16, struct.pack(">I", 0))), "FramebufferUpdate"),
    (_update(_rectangle(9, 2, -239, bytes(9 * 2 * 4 + 2 * 2))), "FramebufferUpdate"),
    (_update(_rectangle(9, 2, -240, bytes(6 + 2 * 2 * 2)), _rectangle(0, 0, -240)), "FramebufferUpdate"),
    (_update(_rectangle(20, 10, -223), _rectangle(0, 0, -232)), "FramebufferUpdate"),
    (_update(_rectangle(0, 0, -224), count=0xFFFF), "FramebufferUpdate"),
    (_update(), "FramebufferUpdate"),
    (struct.pack(">BxHH", 1, 0, 2) + bytes(12), "SetColourMapEntries"),
    (b"\x02", "Bell"),
    (struct.pack(">BxxxI", 3, 0), "ServerCutText"),  # the empty clipboard of x11vnc
    (struct.pack(">BxxxI", 3, len(SECRET)) + SECRET, "ServerCutText"),
]
VIEWER_SAYS = [
    (b"\x01", "ClientInit"),
    (b"\x00" + bytes(3) + bytes([16]) + bytes(15), "SetPixelFormat"),
    (struct.pack(">BxHii", 2, 2, 0, 1), "SetEncodings"),
    (struct.pack(">BxH", 2, 0), "SetEncodings"),
    (struct.pack(">BBHHHH", 3, 1, 0, 0, 20, 10), "FramebufferUpdateRequest"),
    (struct.pack(">BBxxI", 4, 1, 0x73), "KeyEvent"),
    (struct.pack(">BBHH", 5, 0, 3, 4), "PointerEvent"),
    (struct.pack(">BxxxI", 6, len(SECRET)) + SECRET, "ClientCutText"),
    (struct.pack(">Bxxxi", 6, -len(SECRET)) + SECRET, "ClientCutText"),  # the extended form
]


@pytest.mark.parametrize("piece", [1, 5, 10_000])
@pytest.mark.parametrize(("source", "said"), [(SCREEN, SCREEN_SAYS), (VIEWER, VIEWER_SAYS)])
def test_every_message_is_one_line_with_its_type_and_size(
    source: str, said: list[tuple[bytes, str]], piece: int, traced: Traced
) -> None:
    stream = traced.trace.screen if source == SCREEN else traced.trace.viewer
    whole = b"".join(message for message, _name in said)
    for start in range(0, len(whole), piece):
        stream.passed(whole[start : start + piece], traced.now)
    traced.trace.end("local_closed")
    assert traced.messages(source) == [(name, len(message)) for message, name in said]
    assert traced.lines()[-1] == {"ms": 0, "from": "tool", "type": "local_closed", "size": 0}


def test_nothing_of_a_content_is_written_and_only_its_user_reads_the_file(traced: Traced) -> None:
    for stream, said in ((traced.trace.screen, SCREEN_SAYS), (traced.trace.viewer, VIEWER_SAYS)):
        for message, _name in said:
            stream.passed(message, traced.now)
    text = traced.path.read_text(encoding="utf-8")
    assert SECRET.decode() not in text
    assert "desk" not in text
    assert all(set(line) == {"ms", "from", "type", "size"} for line in traced.lines())
    assert traced.path.stat().st_mode & 0o777 == 0o600


def test_a_picture_is_measured_in_the_pixels_the_viewer_asked_for(traced: Traced) -> None:
    traced.trace.screen.passed(INIT, traced.now)
    traced.trace.viewer.passed(VIEWER_SAYS[0][0] + VIEWER_SAYS[1][0], traced.now)  # 16 bits
    traced.trace.screen.passed(_update(_rectangle(2, 3, 0, bytes(12))) + b"\x02", traced.now)
    assert traced.messages(SCREEN)[1:] == [("FramebufferUpdate", 28), ("Bell", 1)]


REQUEST = VIEWER_SAYS[4][0]
BITS_16, BITS_32 = (b"\x00" + bytes(3) + bytes([bits]) + bytes(15) for bits in (16, 32))


@pytest.mark.parametrize(("encoding", "mask"), [(0, 0), (-239, 3)])
def test_a_picture_that_may_still_have_the_old_pixels_is_not_measured(encoding: int, mask: int, traced: Traced) -> None:
    """The viewer asks for 16 bits after it asked for a picture; the update on its way has 32. Measured with 16, its
    second half would be read as messages, here as a clipboard of 43981 bytes."""
    traced.trace.screen.passed(INIT, traced.now)
    traced.trace.viewer.passed(b"\x01" + REQUEST + BITS_16, traced.now)
    header = _update(_rectangle(2, 3, encoding))
    traced.trace.screen.passed(header + bytes(12 + mask) + struct.pack(">BxxxI", 3, 0xABCD) + b"\xab" * 4, traced.now)
    traced.trace.screen.passed(struct.pack(">BxxxI", 3, 0), traced.now)
    assert traced.messages(SCREEN)[1:] == [
        (f"FramebufferUpdate, encoding {encoding}", len(header)),
        ("unread", 24 + mask),
        ("unread", 8),
    ]


@pytest.mark.parametrize("before", [b"", REQUEST])
def test_after_a_viewers_message_it_does_not_know_no_picture_is_measured(before: bytes, traced: Traced) -> None:
    """The change to 8 bits behind the unknown message is not seen; measured with 32, the bell and the clipboard behind
    the picture would be taken for its pixels, and the next byte for a type."""
    bits_8 = b"\x00" + bytes(3) + bytes([8]) + bytes(15)
    traced.trace.screen.passed(INIT, traced.now)
    traced.trace.viewer.passed(b"\x01" + before + b"\x0a" + bits_8 + REQUEST, traced.now)
    header = _update(_rectangle(2, 3, 0))
    traced.trace.screen.passed(header + bytes(6) + b"\x02" + struct.pack(">BxxxI", 3, 0) + b"\xab" * 12, traced.now)
    assert traced.messages(SCREEN)[1:] == [("FramebufferUpdate, encoding 0", len(header)), ("unread", 27)]


def test_an_update_begun_before_the_pixels_changed_is_measured_to_the_next_picture(traced: Traced) -> None:
    traced.trace.screen.passed(INIT, traced.now)
    traced.trace.viewer.passed(b"\x01" + REQUEST, traced.now)
    begun = _update(_rectangle(2, 3, 0, bytes(24)), count=2)
    traced.trace.screen.passed(begun[:20], traced.now)
    traced.trace.viewer.passed(BITS_16, traced.now)
    traced.trace.screen.passed(begun[20:] + _rectangle(1, 1, 0, SECRET), traced.now)
    assert traced.messages(SCREEN)[1:] == [
        ("FramebufferUpdate, encoding 0", len(begun) + 12),
        ("unread", len(SECRET)),
    ]


def test_pictures_stay_measured_where_their_pixels_are_certain(traced: Traced) -> None:
    """The format before the first request, also before the screen's own, the same size again, and after a change the
    messages whose length names itself."""
    update = _update(_rectangle(2, 3, 0, bytes(12)))
    packed = _update(_rectangle(9, 9, 6, struct.pack(">I", 7) + bytes(7)))
    traced.trace.viewer.passed(b"\x01" + BITS_16, traced.now)
    traced.trace.screen.passed(INIT, traced.now)
    traced.trace.viewer.passed(REQUEST + BITS_16, traced.now)
    traced.trace.screen.passed(update, traced.now)
    traced.trace.viewer.passed(BITS_32, traced.now)
    traced.trace.screen.passed(packed + b"\x02", traced.now)
    assert traced.messages(SCREEN)[1:] == [
        ("FramebufferUpdate", len(update)),
        ("FramebufferUpdate", len(packed)),
        ("Bell", 1),
    ]


def test_a_message_is_dated_by_its_first_byte(traced: Traced) -> None:
    traced.trace.screen.passed(INIT, 100.0)
    traced.trace.screen.passed(b"\x03", 115.44)
    traced.trace.screen.passed(bytes(7), 115.5)
    assert traced.lines()[1] == {"ms": 15440, "from": "screen", "type": "ServerCutText", "size": 8}


@pytest.mark.parametrize(
    ("source", "first", "strange", "name"),
    [
        (SCREEN, INIT, b"\x99", "type 153"),
        (SCREEN, INIT, _update(_rectangle(9, 9, 7)), "FramebufferUpdate, encoding 7"),
        (VIEWER, b"\x01", b"\x0a", "type 10"),
    ],
)
def test_after_a_message_it_does_not_know_only_the_chunks_are_noted(
    source: str, first: bytes, strange: bytes, name: str, traced: Traced
) -> None:
    stream = traced.trace.screen if source == SCREEN else traced.trace.viewer
    stream.passed(first + strange + SECRET, traced.now)
    stream.passed(b"\x03" + bytes(7), traced.now)
    traced.trace.end("peer_closed")
    assert traced.messages(source)[1:] == [(name, len(strange)), ("unread", len(SECRET)), ("unread", 8)]


def test_a_message_the_end_cuts_off_is_named(traced: Traced) -> None:
    traced.trace.screen.passed(INIT + b"\x03\x00", traced.now)
    traced.trace.end("local_closed")
    assert traced.messages(SCREEN) == [("ServerInit", len(INIT)), ("incomplete", 2)]


def test_a_line_that_cannot_be_written_is_left_out(traced: Traced) -> None:
    os.close(traced.descriptor)
    traced.trace.screen.passed(INIT, traced.now)
    traced.trace.end("local_closed")
    assert traced.lines() == []


def test_an_earlier_file_is_replaced_by_a_new_one_of_its_user_alone(tmp_path: Path) -> None:
    """The earlier file itself keeps its contents; the trace is another file at the same path."""
    path = tmp_path / "trace"
    path.write_text("older", encoding="utf-8")
    path.chmod(0o644)
    with path.open("rb") as earlier:
        fresh = Traced(tmp_path)
        fresh.trace.screen.passed(INIT, fresh.now)
        os.close(fresh.descriptor)
        assert earlier.read() == b"older"
        assert os.fstat(earlier.fileno()).st_ino != path.stat().st_ino
    assert fresh.messages(SCREEN) == [("ServerInit", len(INIT))]
    assert path.stat().st_mode & 0o777 == 0o600
    assert os.listdir(tmp_path) == ["trace"]


@pytest.mark.parametrize("closes", [True, False])
@pytest.mark.parametrize(("older", "fails"), [(["trace"], "replace"), (["trace"], "fchmod"), ([], "fchmod")])
def test_a_file_that_cannot_be_put_in_place_leaves_everything_as_it_was(
    older: list[str], fails: str, closes: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Also when closing the new file fails too, its name goes."""
    path = tmp_path / "trace"
    for name in older:
        (tmp_path / name).write_text("older", encoding="utf-8")
    made: list[int] = []
    close = os.close

    def mode_set(descriptor: int, mode: int) -> None:
        made.append(descriptor)
        if fails == "fchmod":
            raise PermissionError("no modes here")

    def not_replaced(source: str, target: str) -> None:
        raise PermissionError("another user's file")

    def closed(descriptor: int) -> None:
        close(descriptor)
        if descriptor in made and not closes:
            raise OSError("a late write error")

    with monkeypatch.context() as patched:
        patched.setattr(os, "fchmod", mode_set)
        patched.setattr(os, "replace", not_replaced)
        patched.setattr(os, "close", closed)
        with pytest.raises(PlatformError) as refused:
            create(str(path))
    assert refused.value.fields["reason"] == "output_unwritable"
    assert os.listdir(tmp_path) == older
    assert [(tmp_path / name).read_text(encoding="utf-8") for name in older] == ["older"] * len(older)
    with pytest.raises(OSError, match="Bad file descriptor"):
        os.fstat(made[0])


@pytest.mark.parametrize("older", [True, False])
def test_a_system_that_removes_no_name_leaves_no_second_one(
    older: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "trace"
    if older:
        path.write_text("older", encoding="utf-8")

    def kept(name: str) -> None:
        raise PermissionError(name)

    with monkeypatch.context() as patched:
        patched.setattr(os, "unlink", kept)
        os.close(create(str(path)))
    assert os.listdir(tmp_path) == ["trace"]
    assert path.stat().st_nlink == 1


def test_a_refused_file_whose_name_stays_is_closed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "trace"
    made: list[int] = []

    def mode_set(descriptor: int, mode: int) -> None:
        made.append(descriptor)
        raise PermissionError("no modes here")

    def kept(name: str) -> None:
        raise PermissionError(name)

    with monkeypatch.context() as patched:
        patched.setattr(os, "fchmod", mode_set)
        patched.setattr(os, "unlink", kept)
        with pytest.raises(PlatformError) as refused:
            create(str(path))
    assert refused.value.fields == {"reason": "output_unwritable", "file": str(path)}
    assert path.read_bytes() == b""
    with pytest.raises(OSError, match="Bad file descriptor"):
        os.fstat(made[0])


@pytest.mark.parametrize("interrupted", [False, True])
def test_a_file_that_takes_the_free_temporary_name_stays(
    interrupted: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The replacement gives the temporary name free, and another program uses it at once."""
    path = tmp_path / "trace"
    path.write_text("older", encoding="utf-8")
    replace = os.replace
    names: list[Path] = []

    def taken(source: str, target: str) -> None:
        replace(source, target)
        names.append(Path(source))
        names[0].write_text("another's", encoding="utf-8")
        if interrupted:
            raise KeyboardInterrupt

    monkeypatch.setattr(os, "replace", taken)
    if interrupted:
        with pytest.raises(KeyboardInterrupt):
            create(str(path))
    else:
        os.close(create(str(path)))
    assert names[0].read_text(encoding="utf-8") == "another's"
    assert path.read_bytes() == b""


def test_a_refused_file_takes_no_other_programs_file_along(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Another program replaced the new file before its mode could not be set."""
    path, other = tmp_path / "trace", tmp_path / "other"
    other.write_text("another's", encoding="utf-8")

    def replaced(descriptor: int, mode: int) -> None:
        other.replace(path)
        raise PermissionError("no modes here")

    monkeypatch.setattr(os, "fchmod", replaced)
    with pytest.raises(PlatformError):
        create(str(path))
    assert path.read_text(encoding="utf-8") == "another's"


@pytest.fixture
def unprivileged() -> Iterator[Path]:
    """A folder of a user without root's rights, whom the test acts as; root itself may write every file."""
    folder = Path(tempfile.mkdtemp())
    root = os.geteuid() == 0
    if root:
        os.chown(folder, NOBODY, -1)
        os.seteuid(NOBODY)
    try:
        yield folder
    finally:
        if root:
            os.seteuid(0)
        shutil.rmtree(folder)


def test_a_file_its_user_may_not_write_is_refused_and_stays(unprivileged: Path) -> None:
    """The folder would let it be replaced."""
    path = unprivileged / "trace"
    path.write_text("older", encoding="utf-8")
    path.chmod(0o400)
    before = path.stat()
    with pytest.raises(PlatformError) as refused:
        create(str(path))
    assert refused.value.fields == {"reason": "output_unwritable", "file": str(path)}
    assert path.read_text(encoding="utf-8") == "older"
    assert (path.stat().st_ino, path.stat().st_mode) == (before.st_ino, before.st_mode)
    assert os.listdir(unprivileged) == ["trace"]


@pytest.mark.parametrize("appears", ["link", "pipe", "file"])
def test_what_appears_at_a_free_name_meanwhile_stays(
    appears: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another program takes the name after the look at it and before the trace's file is put there."""
    path = tmp_path / "trace"
    look = vnctrace._replaceable

    def meanwhile(name: str) -> bool:
        earlier = look(name)
        if appears == "link":
            path.symlink_to("elsewhere")
        elif appears == "pipe":
            os.mkfifo(path)
        else:
            path.write_text("another's", encoding="utf-8")
        return earlier

    monkeypatch.setattr(vnctrace, "_replaceable", meanwhile)
    with pytest.raises(PlatformError) as refused:
        create(str(path))
    assert refused.value.fields["reason"] == "output_unwritable"
    assert os.listdir(tmp_path) == ["trace"]
    assert (path.is_symlink(), path.is_fifo()) == (appears == "link", appears == "pipe")
    assert appears != "file" or path.read_text(encoding="utf-8") == "another's"


@pytest.mark.parametrize("older", [True, False])
def test_the_umask_takes_nothing_from_the_files_mode(older: bool, tmp_path: Path) -> None:
    path = tmp_path / "trace"
    if older:
        path.write_text("older", encoding="utf-8")
    mask = os.umask(0o400)
    try:
        os.close(create(str(path)))
    finally:
        os.umask(mask)
    assert path.stat().st_mode & 0o777 == 0o600
    assert path.stat().st_nlink == 1
    assert path.read_bytes() == b""


def test_a_name_without_a_folder_is_made_where_the_command_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    os.close(create("trace"))
    assert os.listdir(tmp_path) == ["trace"]


def test_a_file_that_cannot_be_made_is_refused_by_name(tmp_path: Path) -> None:
    link, folder, pipe = tmp_path / "link", tmp_path / "folder", tmp_path / "pipe"
    link.symlink_to(tmp_path / "other")
    folder.mkdir()
    os.mkfifo(pipe)
    for path in (tmp_path / "none" / "trace", link, folder, pipe):
        with pytest.raises(PlatformError) as refused:
            create(str(path))
        assert refused.value.code == "invalid_argument"
        assert refused.value.fields == {"reason": "output_unwritable", "file": str(path)}
