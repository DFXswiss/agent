"""Voice messages and files of a linked account (ADR-835, Telegram step 2; 05-runner.md section 17.8).

The deviation from E-62 / ADR-538 named in ADR-706 (the owner's open decision of ADR-706, options A or B, where the
token is opened): the runner device holds the bot token and handles the chat texts, which are session content under
ADR-538 §4a / P7 (D-538-3). ADR-835 widens it: the same device downloads a linked account's voice messages with the
token (`getFile` and the download) and carries the audio in memory, for the one hand-over only, to the orchestrator's
guest, which transcribes it offline; the transcript becomes the prompt. This module holds that step's part (ADR-835
section 6).

- `voice_of(message)`: the voice message of a message (`voice` with a `file_id` and a `duration`), else None. Its
  caption is not read: the transcript is the prompt's text.
- `has_file(message)`: a document, a photo or an audio file (`FILE_KINDS`). Since ADR-908 (the owner's decision of
  D-835-2, option F1) such a file becomes a prompt with the file attached (`file_of`); a guest without the change
  `ADR-908` still answers it with the fixed text that files are not accepted yet.
- `file_of(message)`: the file of a message (`File`: Telegram's file ID, a file name, a media type, the size Telegram
  names and the kind), else None. A photo is the largest size Telegram offers within `FILE_MAX_BYTES` (Telegram sends
  each photo in several sizes, smallest first); its name is `photo.jpg`. A name or a media type Telegram names that the
  attachment contract does not allow (`agent_runner.crypto.attachment.check_name`, `TYPE_RE`) is replaced by a fixed
  one, never refused: the name and the type are the sender's words, untrusted, and only label the file.
- `caption_of(message)`: the caption of a file (the text the person wrote with it), else "".
- `too_long_or_large(voice)`: the fixed text for a voice message that is longer than `VOICE_MAX_SECONDS` or larger than
  Telegram's download bound by the size Telegram names, else None - checked before anything is downloaded;
  `file_too_large(file)` the same for a file (only the size).
- `fetch(client, media)`: the bytes of a voice message or a file (`getFile`, then the download with the bound
  `client.FILE_MAX_BYTES`); a file that is larger by `getFile`'s size, by the download's `Content-Length` (refused
  before any of its body is read) or by the download's cap that counts the bytes as they arrive is `FileTooLarge`. Held
  in memory for the one hand-over only, never written to a disk or a log.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from agent_runner.crypto import attachment
from agent_runner.crypto.errors import CryptoError
from agent_runner.telegram import texts
from agent_runner.telegram.client import FILE_ID_MAX_CHARS, FILE_MAX_BYTES, FileTooLarge, TelegramClient, integer

VOICE_MAX_SECONDS = 600
"""The longest voice message that is transcribed (10 minutes; ADR-835 section 5, decision D-835-3 of the coordinator,
2026-12-09): 20 MiB of Opus are many hours of speech, and the transcription costs the CPU of the orchestrator's VM. The
guest checks the decoded audio against the same bound (`agent_guest.transcribe.MAX_SECONDS`)."""
FILE_KINDS = ("document", "photo", "audio")
"""The message fields of a file (an audio file is a file: only a voice message is transcribed)."""
ANIMATION = "animation"
"""The field of an animation, which Telegram also names a `document` (for older clients): no file (`has_file`)."""


@dataclass(frozen=True)
class Voice:
    """A voice message: Telegram's file ID, its duration in seconds and its size in bytes (None: not named)."""

    file_id: str
    duration: int
    size: int | None


def voice_of(message: Mapping[str, Any]) -> Voice | None:
    """The message's voice message (module docstring); None without one or for one of another form."""
    found = message.get("voice")
    if not isinstance(found, Mapping):
        return None
    file_id, duration, size = found.get("file_id"), integer(found.get("duration")), integer(found.get("file_size"))
    if not isinstance(file_id, str) or not 1 <= len(file_id) <= FILE_ID_MAX_CHARS or duration is None or duration < 0:
        return None
    return Voice(file_id=file_id, duration=duration, size=size if size is not None and size >= 0 else None)


def has_file(message: Mapping[str, Any]) -> bool:
    """Whether the message carries a document, a photo or an audio file. An animation (a GIF) is none, although
    Telegram sends it with a `document` field as well: it gets the text-only answer like a video or a sticker."""
    return ANIMATION not in message and any(kind in message for kind in FILE_KINDS)


PHOTO_NAME = "photo.jpg"
PHOTO_TYPE = "image/jpeg"
"""The name and media type of a photo: Telegram sends every photo as a JPEG and names neither."""
DEFAULT_NAMES = {"document": "file", "audio": "audio"}
"""The name of a document or an audio file whose name Telegram does not give or the contract does not allow."""
DEFAULT_TYPE = "application/octet-stream"


@dataclass(frozen=True)
class File:
    """A file of a message (module docstring): Telegram's file ID, its name and media type (labels, never checked
    against the content), the size Telegram names in bytes (None: not named) and its kind (`FILE_KINDS`)."""

    file_id: str
    name: str
    type: str
    size: int | None
    kind: str


def _file_id(found: Mapping[str, Any]) -> str | None:
    file_id = found.get("file_id")
    return file_id if isinstance(file_id, str) and 1 <= len(file_id) <= FILE_ID_MAX_CHARS else None


def _size(found: Mapping[str, Any]) -> int | None:
    size = integer(found.get("file_size"))
    return size if size is not None and size >= 0 else None


def file_name(value: object, kind: str) -> str:
    """The sender's file name when the attachment contract allows it, else the fixed name of the kind."""
    try:
        return attachment.check_name(value)
    except CryptoError:
        return DEFAULT_NAMES[kind]


def media_type(value: object) -> str:
    """The sender's media type in lower case without parameters when the contract allows it, else the default."""
    if not isinstance(value, str):
        return DEFAULT_TYPE
    found = value.split(";", 1)[0].strip().lower()
    return found if len(found) <= attachment.TYPE_MAX and attachment.TYPE_RE.fullmatch(found) else DEFAULT_TYPE


def _photo(sizes: object) -> File | None:
    """The largest size of a photo within `FILE_MAX_BYTES` (or the smallest when every named size is larger)."""
    if not isinstance(sizes, list):
        return None
    found = [(file_id, _size(size)) for size in sizes if isinstance(size, Mapping) and (file_id := _file_id(size))]
    if not found:
        return None
    within = [entry for entry in found if entry[1] is None or entry[1] <= FILE_MAX_BYTES]
    file_id, size = within[-1] if within else found[0]
    return File(file_id=file_id, name=PHOTO_NAME, type=PHOTO_TYPE, size=size, kind="photo")


def file_of(message: Mapping[str, Any]) -> File | None:
    """The message's file (module docstring); None without one, for an animation or for one of another form."""
    if not has_file(message):
        return None
    if "photo" in message:
        return _photo(message["photo"])
    kind = "document" if "document" in message else "audio"
    found = message[kind]
    if not isinstance(found, Mapping):
        return None
    file_id = _file_id(found)
    if file_id is None:
        return None
    name, kind_type = file_name(found.get("file_name"), kind), media_type(found.get("mime_type"))
    return File(file_id=file_id, name=name, type=kind_type, size=_size(found), kind=kind)


CAPTION_MAX = 4096
"""The longest caption handed over (Telegram allows 1024 characters; the guest's contract 4096): a longer one is cut."""
ALBUM_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")
"""An album's `media_group_id` as the guest's contract admits it (Telegram sends digits)."""


def caption_of(message: Mapping[str, Any]) -> str:
    """The caption the person wrote with a file (at most `CAPTION_MAX` characters), else ""."""
    caption = message.get("caption")
    return caption[:CAPTION_MAX] if isinstance(caption, str) else ""


def album_label(album: str | None) -> str | None:
    """The album a handed-over file names: its `media_group_id` when it has the contract's form, else None."""
    return album if album is not None and ALBUM_RE.fullmatch(album) else None


def too_long_or_large(voice: Voice) -> str | None:
    """The fixed text for a voice message that is not transcribed by what Telegram names (module docstring)."""
    if voice.duration > VOICE_MAX_SECONDS:
        return texts.VOICE_TOO_LONG
    if voice.size is not None and voice.size > FILE_MAX_BYTES:
        return texts.FILE_TOO_LARGE
    return None


def file_too_large(file: File) -> str | None:
    """The fixed text for a file larger than Telegram's download bound by the size Telegram names, else None."""
    return texts.ATTACHMENT_TOO_LARGE if file.size is not None and file.size > FILE_MAX_BYTES else None


async def fetch(client: TelegramClient, media: Voice | File) -> bytes:
    """The bytes of a voice message or a file (module docstring): `TelegramError` as the client raises it,
    `FileTooLarge` for a file over `FILE_MAX_BYTES` - by `getFile`'s size, by a `Content-Length` of the download over it
    (refused before any of its body is read, `client.download`) or by the cap that counts the download's bytes as they
    arrive."""
    found = await client.get_file(media.file_id)
    if found.size is not None and found.size > FILE_MAX_BYTES:
        raise FileTooLarge
    return await client.download(found.path)
