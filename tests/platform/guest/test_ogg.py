"""U-GST-ogg: the length of a Telegram voice message from its Ogg data (ADR-835 section 3, `agent_guest.ogg`) - only a
valid last page counts (header fields, length to the end of the data, CRC), an `OggS` inside the audio is passed over,
and the file runs as the script the transcription unit calls."""

from __future__ import annotations

import base64
import runpy
import struct
import subprocess
import sys
from pathlib import Path

import pytest

from agent_guest import ogg, transcribe

REAL_LAST_PAGE = base64.b64decode("T2dnUwAEOHgBAAAAAAA4gMJ8BAAAAGviNM8BBggIrLMOxg==")
"""The last page of a real voice file (2 s, end of stream) as an encoder wrote it: its CRC is the encoder's."""


def page(granule: int, payload: bytes = b"\x08\x0b\xe6", *, flags: int = 0, version: int = 0) -> bytes:
    """One Ogg page with a correct CRC, its payload in one segment (at most 255 bytes)."""
    header = b"OggS" + bytes([version, flags]) + struct.pack("<qII", granule, 0x7CC28038, 3) + b"\0\0\0\0"
    data = bytearray(header + bytes([1, len(payload)]) + payload)
    struct.pack_into("<I", data, 22, ogg.crc(bytes(data)))
    return bytes(data)


def test_the_crc_is_the_ogg_crc() -> None:
    assert ogg.crc(b"123456789") == 0x89A1897F  # polynomial 0x04C11DB7, initial 0, unreflected
    assert ogg.crc(b"") == 0


def test_a_real_last_page_names_its_seconds() -> None:
    assert ogg.last_granule(REAL_LAST_PAGE) == 96312
    assert ogg.seconds(page(48000 * 5) + REAL_LAST_PAGE) == 2


def test_the_last_valid_page_counts_and_a_negative_granule_is_none() -> None:
    assert ogg.seconds(page(48000) + page(48000 * 601)) == 601
    assert ogg.seconds(page(48000 * 3) + page(-1)) == 0


def test_an_oggs_inside_the_audio_is_passed_over() -> None:
    """The last page's payload ends with `OggS` and a header that names an hour and seems to end the data: its CRC
    does not hold, so it is no page and the real one counts."""
    crafted = b"OggS\x00\x00" + struct.pack("<q", 48000 * 3600) + b"\x00" * 13
    assert ogg.seconds(page(48000 * 2) + page(48000 * 12, crafted)) == 12
    # the same bytes at the very end of the data, after the real last page: no page ends the data at all
    assert ogg.seconds(page(48000 * 12) + crafted) is None


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"no ogg at all",
        page(48000)[:-1],  # cut: the segment table names more than there is
        page(48000) + b"\x00",  # a byte after the page: it does not end the data
        page(48000, version=1),
        page(48000, flags=0x08),
        page(48000)[:26],  # the header without its segment count
        page(48000)[:22] + b"\x00\x00\x00\x00" + page(48000)[26:],  # a wrong CRC
    ],
    ids=["empty", "no_page", "cut", "trailing", "version", "flag", "short_header", "crc"],
)
def test_data_without_a_valid_last_page_has_no_length(data: bytes) -> None:
    assert ogg.seconds(data) is None


def test_only_the_largest_page_size_at_the_end_is_searched() -> None:
    """A page ends the data within `MAX_PAGE_BYTES`: a valid page farther back is never reached."""
    valid = page(48000 * 9)
    assert ogg.seconds(valid + b"\x00" * ogg.MAX_PAGE_BYTES) is None
    assert ogg.seconds(b"\x00" * ogg.MAX_PAGE_BYTES + valid) == 9
    assert ogg.MAX_PAGE_BYTES == 65307


def test_the_script_prints_the_seconds_or_exits_two(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    voice, broken = tmp_path / "voice.oga", tmp_path / "broken.oga"
    voice.write_bytes(page(48000 * 42))
    broken.write_bytes(b"no ogg")
    assert ogg.main(["ogg.py", str(voice)]) == 0
    assert capsys.readouterr().out == "42\n"
    assert ogg.main(["ogg.py", str(broken)]) == ogg.NO_PAGE
    assert ogg.main(["ogg.py"]) == ogg.NO_PAGE
    assert capsys.readouterr().out == ""
    # as the unit runs it: a file of its own, isolated, the standard library only
    done = subprocess.run(
        [sys.executable, "-I", ogg.__file__, str(voice)], capture_output=True, check=False, timeout=30
    )
    assert (done.returncode, done.stdout) == (0, b"42\n")


def test_run_as_main_it_exits_with_its_code(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "argv", ["ogg.py", str(tmp_path / "voice.oga"), "one argument too many"])
    with pytest.raises(SystemExit) as ended:
        runpy.run_path(ogg.__file__, run_name="__main__")
    assert ended.value.code == ogg.NO_PAGE


def test_the_reader_is_where_the_image_installs_the_guest_package() -> None:
    assert transcribe.OGG_READER == "/opt/agent-guest/agent_guest/ogg.py"
    assert Path(ogg.__file__).parent.name == "agent_guest"
