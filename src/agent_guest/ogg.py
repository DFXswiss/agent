"""The length of a Telegram voice message from its Ogg data, before anything is decoded (ADR-835 section 3).

The transcription unit runs this file as a script (`python3 -I /opt/agent-guest/agent_guest/ogg.py <file>`,
`transcribe.OGG_READER`): it prints the whole seconds of audio, or exits 2 when the data has no valid last page. It
imports nothing but the standard library, as the unit's dynamic user runs it without the guest's package path.

The length is the granule position of the last Ogg page, which counts samples at 48 kHz (the rate of every Telegram
voice message; a negative one - `-1`, no packet ends on the page - counts as 0). Only a real page counts: the last page
is searched from the end (`last_granule`) within the largest size a page can have (`MAX_PAGE_BYTES`), and a candidate
`OggS` counts only when its header fields are those of a page (version 0, no unknown header flag), its length from the
segment table ends exactly at the end of the data, and its CRC (`crc`, the Ogg CRC-32: polynomial 0x04C11DB7, initial
value 0, unreflected, over the page with its CRC field zero) is the stored one. So an `OggS` the audio itself contains
is passed over. The length is still the sender's word: the unit checks the decoded length again (`transcribe.sh`).
"""

from __future__ import annotations

import struct
import sys

CAPTURE = b"OggS"
HEADER_BYTES = 27
"""The fixed part of a page header; the segment table follows it."""
MAX_PAGE_BYTES = HEADER_BYTES + 255 + 255 * 255
"""The largest page: the header, 255 segment entries and 255 segments of 255 bytes."""
GRANULE_RATE = 48000
NO_PAGE = 2
"""The exit code for data without a valid last page."""


def _crc_table() -> tuple[int, ...]:
    table = []
    for index in range(256):
        value = index << 24
        for _ in range(8):
            value = ((value << 1) ^ 0x04C11DB7) if value & 0x80000000 else (value << 1)
        table.append(value & 0xFFFFFFFF)
    return tuple(table)


CRC_TABLE = _crc_table()


def crc(data: bytes) -> int:
    """The Ogg CRC-32 of `data` (module docstring)."""
    value = 0
    for byte in data:
        value = ((value << 8) & 0xFFFFFFFF) ^ CRC_TABLE[((value >> 24) ^ byte) & 0xFF]
    return value


def page_granule(data: bytes, start: int) -> int | None:
    """The granule position of the page at `start` when `data[start:]` is exactly one valid page, else None."""
    if len(data) - start < HEADER_BYTES or data[start + 4] != 0 or data[start + 5] & ~0x07:
        return None
    body = start + HEADER_BYTES + data[start + 26]
    if body > len(data) or body + sum(data[start + HEADER_BYTES : body]) != len(data):
        return None
    page = bytearray(data[start:])
    page[22:26] = bytes(4)
    if crc(bytes(page)) != struct.unpack_from("<I", data, start + 22)[0]:
        return None
    return int(struct.unpack_from("<q", data, start + 6)[0])


def last_granule(data: bytes) -> int | None:
    """The granule position of the valid page that ends the data (module docstring), or None."""
    floor, end = max(0, len(data) - MAX_PAGE_BYTES), len(data)
    while (start := data.rfind(CAPTURE, floor, end)) >= 0:
        granule = page_granule(data, start)
        if granule is not None:
            return granule
        end = start + len(CAPTURE) - 1  # the next candidate starts before this one
    return None


def seconds(data: bytes) -> int | None:
    """The whole seconds of audio the data names, or None without a valid last page."""
    granule = last_granule(data)
    return None if granule is None else max(granule, 0) // GRANULE_RATE


def main(argv: list[str]) -> int:
    """`ogg.py <file>`: print the seconds (exit 0), or exit `NO_PAGE`."""
    if len(argv) != 2:
        return NO_PAGE
    with open(argv[1], "rb") as handle:
        found = seconds(handle.read())
    if found is None:
        return NO_PAGE
    print(found)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
