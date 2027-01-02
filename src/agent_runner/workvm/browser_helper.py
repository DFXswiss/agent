"""The runner's side of the browser helper in the VM (docs/platform/spec/13-work-vm.md section 13.3).

The runner runs `sudo -n /usr/local/bin/workvm-browser call|selftest|stream ...` over Lima's SSH. The VM belongs to the
session and its root may have replaced the helper, so every answer is untrusted: a `call` answer is one JSON line of at
most `ANSWER_LIMIT` bytes with exactly the keys of `ANSWER_KEYS` and their types (`parse_answer`; the picture key
`PICTURE_KEY` is dropped unread, so a platform browser answer carries no picture; only the login sandbox asks for and
reads one, `picture_request`, `parse_picture`), a screencast frame is
a header line of at most `HEADER_LIMIT` bytes with exactly `{bytes, width, height}` followed by at most `FRAME_LIMIT`
JPEG bytes (`parse_header`); JSON nested too deeply for the parser is invalid too. Anything else raises
`WorkVmError("workvm_answer_invalid")`, which the caller treats as a failed helper (`vm_lost`). Texts are cut to the
limits of the answer and the event (never rejected for their length; the byte cap bounds them), NUL and lone surrogates
become U+FFFD.
"""

from __future__ import annotations

import base64
import binascii
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from agent_runner.workvm import jobs, sync
from agent_runner.workvm.jobs import ShellResult, WorkVmError

HELPER = "/usr/local/bin/workvm-browser"
STATE_DIR = "/var/lib/workvm-browser/"
UPLOADS = STATE_DIR + "uploads"
UPLOAD_SCRIPT = 'umask 022 && mkdir -p "$1" && exec tar -x --no-same-owner -f - -C "$1"'
_UPLOAD = re.compile(re.escape(UPLOADS) + r"/[0-9a-f]{16}")
ANSWER_LIMIT = 4 * 1024 * 1024
HEADER_LIMIT = 4096
FRAME_LIMIT = 512 * 1024
SNAPSHOT_LIMIT = 24000
RESULT_LIMIT = 24000
TRUNCATED = "[…truncated]"
URL_LIMIT = 8192
TITLE_LIMIT = 1024
ERROR_LIMIT = 2048
NOTICE_LIMIT = 1024
MAX_TABS = 64
MAX_SAFE = 2**53 - 1
STREAM_FPS = 5
STREAM_QUALITY = 60
STREAM_WIDTH = 1280
ANSWER_KEYS = frozenset(
    {"ok", "error", "notice", "url", "title", "tab", "tabs", "snapshot", "masked", "result", "file"}
)
PICTURE_KEY = "image"
"""The viewport JPEG `{width, height, jpeg}` in an answer: only when the request asks for it (`"picture": true`,
`picture_request`) - the check for humans of a login sandbox, whose picture the hub relays and never stores (ADR-100
amendment of 2026-12-12) -, and in every answer of a helper of a work image built before 2026-12-12. `parse_answer`
drops it unread, so no call of the platform browser ever carries a picture (ADR-085 amendment of 2026-12-12);
`parse_picture` reads it."""
IMAGE_SIDE = 16384
HUMAN_CHECK_KEY = "human_check"
"""The check for humans on the active page (ADR-5285): in every answer of a work image that looks for one, absent in
the answer of an older one."""
HUMAN_CHECKS = ("page", "widget")


def call_argv() -> list[str]:
    return ["sudo", "-n", HELPER, "call"]


def selftest_argv() -> list[str]:
    return ["sudo", "-n", HELPER, "selftest"]


def stream_argv() -> list[str]:
    return ["sudo", "-n", HELPER, "stream", str(STREAM_FPS), str(STREAM_QUALITY), str(STREAM_WIDTH)]


def upload_argv(destination: str) -> list[str]:
    """Unpack the tar on stdin (the files of `browser_upload`) into the new directory `destination`."""
    return ["sudo", "-n", "/bin/sh", "-c", UPLOAD_SCRIPT, "sh", destination]


def is_upload(argv: Sequence[str]) -> bool:
    """Whether `argv` is `upload_argv` of a directory of `browser_upload` (`UPLOADS/<16 hex digits>`)."""
    return bool(argv) and list(argv) == upload_argv(argv[-1]) and _UPLOAD.fullmatch(argv[-1]) is not None


def picture_request(tool: str, arguments: Mapping[str, Any]) -> bytes:
    """The `call` request of a tool whose answer carries the viewport JPEG (`PICTURE_KEY`)."""
    return json.dumps({"tool": tool, "arguments": dict(arguments), "picture": True}).encode()


@dataclass(frozen=True)
class Image:
    width: int
    height: int
    jpeg: bytes


@dataclass(frozen=True)
class File:
    path: str
    name: str
    bytes: int


@dataclass(frozen=True)
class Answer:
    ok: bool
    error: str | None
    notice: str | None
    url: str
    title: str
    tab: int
    tabs: list[dict[str, Any]]
    snapshot: str
    masked: bool
    result: str | None
    file: File | None
    human_check: str | None = None
    """`page` or `widget` while the active page shows a check for humans, which nothing here answers (ADR-100)."""


@dataclass(frozen=True)
class Header:
    bytes: int
    width: int
    height: int


def _invalid() -> WorkVmError:
    return WorkVmError("workvm_answer_invalid")


def clean(value: str, limit: int) -> str:
    """`value` without NUL and lone surrogates (U+FFFD), at most `limit` characters."""
    return jobs.text(value.encode("utf-8", errors="surrogatepass"))[:limit]


def cut(value: str, limit: int) -> str:
    """`value` cleaned; longer than `limit` it ends with `TRUNCATED` within the limit."""
    text = clean(value, len(value))
    return text if len(text) <= limit else text[: limit - len(TRUNCATED)] + TRUNCATED


def _string(value: object) -> str:
    if not isinstance(value, str):
        raise _invalid()
    return value


def _optional(value: object, limit: int) -> str | None:
    return None if value is None else clean(_string(value), limit)


def _integer(value: object, low: int, high: int) -> int:
    if type(value) is not int or not low <= value <= high:
        raise _invalid()
    return value


def _boolean(value: object) -> bool:
    if not isinstance(value, bool):
        raise _invalid()
    return value


def _object(value: object, keys: frozenset[str]) -> Mapping[str, Any]:
    if not isinstance(value, dict) or set(value) != keys:
        raise _invalid()
    return value


def _tabs(value: object) -> list[dict[str, Any]]:
    if not isinstance(value, list) or len(value) > MAX_TABS:
        raise _invalid()
    tabs: list[dict[str, Any]] = []
    for item in value:
        tab = _object(item, frozenset({"index", "url", "title", "active"}))
        tabs.append(
            {
                "index": _integer(tab["index"], 0, MAX_TABS - 1),
                "url": clean(_string(tab["url"]), URL_LIMIT),
                "title": clean(_string(tab["title"]), TITLE_LIMIT),
                "active": _boolean(tab["active"]),
            }
        )
    return tabs


def _file(value: object) -> File | None:
    if value is None:
        return None
    found = _object(value, frozenset({"path", "name", "bytes"}))
    path, name = _string(found["path"]), _string(found["name"])
    below = path[len(STATE_DIR) :]
    if not path.startswith(STATE_DIR) or not sync.valid_path(below) or len(path) > 4096:
        raise _invalid()
    if "/" in name or len(name) > 255 or not sync.valid_path(name):
        raise _invalid()
    return File(path, name, _integer(found["bytes"], 0, MAX_SAFE))


def parse_answer(result: ShellResult) -> Answer:
    """The checked answer of `workvm-browser call` (module docstring)."""
    if result.returncode != 0 or result.truncated or len(result.stdout) > ANSWER_LIMIT:
        raise _invalid()
    try:
        data = json.loads(result.stdout.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise _invalid() from None
    if isinstance(data, dict) and PICTURE_KEY in data:  # dropped unread (`PICTURE_KEY`)
        data = {key: value for key, value in data.items() if key != PICTURE_KEY}
    human_check = None
    if isinstance(data, dict) and HUMAN_CHECK_KEY in data:
        human_check = data.pop(HUMAN_CHECK_KEY)
        if human_check is not None and human_check not in HUMAN_CHECKS:
            raise _invalid()
    answer = _object(data, ANSWER_KEYS)
    result_text = answer["result"]
    return Answer(
        ok=_boolean(answer["ok"]),
        error=_optional(answer["error"], ERROR_LIMIT),
        notice=_optional(answer["notice"], NOTICE_LIMIT),
        url=clean(_string(answer["url"]), URL_LIMIT),
        title=clean(_string(answer["title"]), TITLE_LIMIT),
        tab=_integer(answer["tab"], 0, MAX_TABS - 1),
        tabs=_tabs(answer["tabs"]),
        snapshot=cut(_string(answer["snapshot"]), SNAPSHOT_LIMIT),
        masked=_boolean(answer["masked"]),
        result=None if result_text is None else cut(_string(result_text), RESULT_LIMIT),
        file=_file(answer["file"]),
        human_check=human_check,
    )


def parse_picture(result: ShellResult) -> Image | None:
    """The viewport JPEG of a checked `call` answer to a `picture_request` (`parse_answer` first), None when the helper
    could take none; a malformed picture raises `WorkVmError("workvm_answer_invalid")`."""
    value = json.loads(result.stdout.decode("utf-8")).get(PICTURE_KEY)  # an object: `parse_answer` checked it
    if value is None:
        return None
    image = _object(value, frozenset({"width", "height", "jpeg"}))
    try:
        jpeg = base64.b64decode(_string(image["jpeg"]), validate=True)
    except (binascii.Error, ValueError):
        raise _invalid() from None
    if not jpeg:
        raise _invalid()
    return Image(_integer(image["width"], 1, IMAGE_SIDE), _integer(image["height"], 1, IMAGE_SIDE), jpeg)


def selftest_ok(result: ShellResult) -> bool:
    """`workvm-browser selftest` printed exactly `{"ok": true}`."""
    if result.returncode != 0 or result.truncated:
        return False
    try:
        data = json.loads(result.stdout.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        return False
    return isinstance(data, dict) and set(data) == {"ok"} and data["ok"] is True


def parse_header(line: bytes) -> Header:
    """The header line of one screencast frame (without its newline)."""
    if len(line) > HEADER_LIMIT:
        raise _invalid()
    try:
        data = json.loads(line.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise _invalid() from None
    header = _object(data, frozenset({"bytes", "width", "height"}))
    return Header(
        _integer(header["bytes"], 1, FRAME_LIMIT),
        _integer(header["width"], 0, STREAM_WIDTH),  # 0: the helper could not read the JPEG's size
        _integer(header["height"], 0, 16384),
    )
