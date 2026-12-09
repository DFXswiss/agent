"""Voice messages and files of a linked account (ADR-835, Telegram step 2; 05-runner.md section 17.8).

The deviation from E-62 / ADR-538 named in ADR-706 (the owner's open decision of ADR-706, options A or B, where the
token is opened): the runner device holds the bot token and handles the chat texts, which are session content under
ADR-538 §4a / P7 (D-538-3). ADR-835 widens it: the same device downloads a linked account's voice messages with the
token (`getFile` and the download) and carries the audio in memory, for the one hand-over only, to the orchestrator's
guest, which transcribes it offline; the transcript becomes the prompt. This module holds that step's part (ADR-835
section 6).

- `voice_of(message)`: the voice message of a message (`voice` with a `file_id` and a `duration`), else None. Its
  caption is not read: the transcript is the prompt's text.
- `has_file(message)`: a document, a photo or an audio file (`FILE_KINDS`). These wait for the owner's decision D-835-2
  (the sealed attachment upload of the orchestrator's agent): until then they get the fixed text that files are not
  accepted yet and become no prompt.
- `too_long_or_large(voice)`: the fixed text for a voice message that is longer than `VOICE_MAX_SECONDS` or larger than
  Telegram's download bound by the size Telegram names, else None - checked before anything is downloaded.
- `fetch(client, voice)`: its bytes (`getFile`, then the download with the bound `client.FILE_MAX_BYTES`); a file that
  is larger by `getFile`'s size, by the download's `Content-Length` (refused before any of its body is read) or by the
  download's cap that counts the bytes as they arrive is `FileTooLarge`. Held in memory for the one hand-over only,
  never written to a disk or a log.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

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


def too_long_or_large(voice: Voice) -> str | None:
    """The fixed text for a voice message that is not transcribed by what Telegram names (module docstring)."""
    if voice.duration > VOICE_MAX_SECONDS:
        return texts.VOICE_TOO_LONG
    if voice.size is not None and voice.size > FILE_MAX_BYTES:
        return texts.FILE_TOO_LARGE
    return None


async def fetch(client: TelegramClient, voice: Voice) -> bytes:
    """The voice message's bytes (module docstring): `TelegramError` as the client raises it, `FileTooLarge` for a file
    over `FILE_MAX_BYTES` - by `getFile`'s size, by a `Content-Length` of the download over it (refused before any of
    its body is read, `client.download`) or by the cap that counts the download's bytes as they arrive."""
    found = await client.get_file(voice.file_id)
    if found.size is not None and found.size > FILE_MAX_BYTES:
        raise FileTooLarge
    return await client.download(found.path)
