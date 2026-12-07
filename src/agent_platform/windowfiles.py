"""Files into the window of a cloud task (KONZEPT E-56, ADR-544 section "Files into the window"): an image or a file the
person drags into the window, or an image on this computer's clipboard pasted with Ctrl+V, reaches the session's Claude
Code in its VM as it would a local Claude Code.

The window passes the person's keys to `ssh` through its own pseudo terminal (`agent_platform.ptyrelay`) and looks at
them on the way (`Filter`), only for a device that announced `FEATURE`; nothing of the terminal is stored or sent
anywhere else (KONZEPT E-46):

1. **A drag.** macOS Terminal types the dropped files' paths, shell-escaped or quoted and followed by a space - inside
   the bracketed-paste markers (`ESC[200~ ... ESC[201~`) when the program in the pane asked for them (Claude Code does,
   and tmux passes it on), else as one read of plain text. A paste whose whole text is one or more absolute paths of
   regular files on this computer (`dropped`) is such a drag. Anything else - a path that does not exist, a directory,
   text around the path, a path typed key by key - goes on unchanged; so does the first plain read after the window
   waited for an upload or the clipboard, because the keys typed meanwhile arrive in it together.
2. **A pasted image.** Cmd+V of an image types nothing in Terminal; Claude Code's own key for pasting an image is
   Ctrl+V, which reaches the window as the byte 0x16. With an image on this computer's clipboard (`clipboard_png`,
   `osascript`, PNG) the image is written to a private temporary file and handled like a dragged one; without one the
   0x16 goes on unchanged (Claude Code reads the VM's clipboard then, as before).
3. **Upload** (`Place`): the files are sealed and uploaded as prompt attachments of the task's workgroup
   (`agent_platform.attachments`, ADR-109: the hub sees ciphertext only and checks `task:write` as for
   `task prompt --file`; the same count and size limits), then named in the follow-up `{session, files}` of the
   window's own `terminal.attach` request, sealed to the session's device and signed like every request. The device
   puts them into `attachments/window-<follow-up id>/` of the session's workspace for a connection with write access
   only and answers their paths in the session's sandbox (`agent_runner.terminal.requests`, point 6).
4. **The pane** gets those paths instead of the Mac paths, as a bracketed paste, so Claude Code takes an image as an
   image (`[Image #1]`) and any other file by its path. While the upload runs, the window says so on the terminal's
   last line; a refusal (too many, too large, unreadable, a reader's window, a device that did not answer) is one plain
   line there, and nothing is typed. Keys typed meanwhile wait and follow in their order.

Nothing is uploaded without the person's own drag or Ctrl+V, and only the files go through the attachment path, never
the terminal's bytes.
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from agent_platform import attachments
from agent_platform.account import Account, unverified
from agent_platform.devicereq import TERMINAL_KIND, Keys, submit, wait
from agent_platform.errors import PlatformError
from agent_platform.orgs import find_org

FEATURE = "terminal.files"
"""The device feature of the follow-up that places files (`agent_runner.sync.ws.FEATURES`)."""
PASTE_START = b"\x1b[200~"
PASTE_END = b"\x1b[201~"
CTRL_V = b"\x16"
PASTE_MAX = 64 * 1024
"""A bracketed paste longer than this is no drag: it goes on unchanged as soon as it is that long."""
PLACED = frozenset({"files", "failed"})
PLACE_WAIT_S = 120
"""How long the window waits for the device's answer to a follow-up."""
OSASCRIPT = "/usr/bin/osascript"
CLIPBOARD_SCRIPT = "the clipboard as «class PNGf»"
_CLIPBOARD_RE = re.compile(r"«data PNGf((?:[0-9A-Fa-f]{2})+)»\s*")
CLIPBOARD_SECONDS = 10
_PLAIN_RE = re.compile(rb"[^\x00-\x1f\x7f]+[ \t]*")
"""One read of plain text, as a drag into a terminal without bracketed paste types it."""

Say = Callable[[str], None]


def dropped(text: str, is_file: Callable[[str], bool] = os.path.isfile) -> list[str] | None:
    """The paths of a drag (module docstring, 1): every word of `text` (shell-escaped or quoted) an absolute path of a
    regular file on this computer; None for any other text."""
    if "\n" in text or "\r" in text:
        return None
    try:
        words = shlex.split(text)
    except ValueError:
        return None
    if not words or not all(word.startswith("/") and is_file(word) for word in words):
        return None
    return words


def pasted(paths: list[str], trailing: str) -> bytes:
    """What the pane gets for the files: their paths in the session's sandbox as one bracketed paste (they hold no
    space, quote or control character: `devicereq.TERMINAL_PATH_RE`)."""
    return PASTE_START + (" ".join(paths) + trailing).encode() + PASTE_END


def clipboard_png(run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run) -> bytes | None:
    """The image on this computer's clipboard as PNG (macOS `osascript`), None when there is none or no `osascript`."""
    try:
        done = run(
            [OSASCRIPT, "-e", CLIPBOARD_SCRIPT],
            capture_output=True,
            text=True,
            check=False,
            timeout=CLIPBOARD_SECONDS,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    found = _CLIPBOARD_RE.fullmatch(done.stdout) if done.returncode == 0 else None
    return None if found is None else bytes.fromhex(found.group(1))


def refusal(error: PlatformError) -> str:
    """Why the files did not reach the session, in one plain line that starts with what matters (the terminal's last
    row cuts it to its width): as the window says every failure (`window.problem` with the next steps of `errors`),
    with the name of the file it concerns."""
    from agent_platform.window import problem  # noqa: PLC0415 - the window imports this module (through `terminal`)

    file = error.fields.get("file")
    named = f"{os.path.basename(file)}: " if isinstance(file, str) else ""
    return f"Nothing was put into the session. {named}{problem(error)}"


@dataclass
class Place:
    """Where the files of one connection go (module docstring, 3): the task's workgroup, the session, its device and the
    connection's own `terminal.attach` request; the organization is looked up at the first drop."""

    account: Account
    wg: str
    session: str
    target: tuple[str, Keys]
    root: str
    org: str | None = None

    def __call__(self, paths: list[str]) -> list[str]:
        """The paths of `paths` in the session's sandbox, once the device put them there (`PlatformError` otherwise)."""
        if self.org is None:
            self.org = find_org(self.account, self.wg)
        sealed = attachments.seal(self.account, self.org, self.wg, paths)  # all of them, before anything is sent
        attachments.send(self.account, self.wg, sealed)
        body = {"session": self.session, "files": [ref for ref, _object, _chunks in sealed]}
        prepared = submit(self.account, self.target, TERMINAL_KIND, body, self.root)
        found = wait(self.account, prepared, PLACE_WAIT_S, PLACED)
        if found["step"] != "files":
            failure = found.get("code", "timeout")
            if failure == "forbidden":
                raise PlatformError("no_write_access")  # a window of a person who may only read the task
            raise PlatformError("device_request_failed", failure=failure, reason=failure, request_id=prepared["id"])
        if len(found["paths"]) != len(paths):
            raise unverified("response_invalid")
        return list(found["paths"])


@dataclass
class Filter:
    """The person's keys on their way to `ssh` (module docstring): `feed` takes what was read from the terminal and
    returns what goes on; a drag or a pasted image is placed first (`place`, which blocks while it uploads)."""

    place: Callable[[list[str]], list[str]]
    say: Say = lambda _line: None
    clipboard: Callable[[], bytes | None] = clipboard_png
    is_file: Callable[[str], bool] = os.path.isfile
    clock: Callable[[], float] = time.time
    temporary: Callable[[], str] = lambda: tempfile.mkdtemp(prefix="dfx-paste-")
    """A private (0700) temporary directory for the clipboard's image."""
    pasting: bytearray | None = None
    """A bracketed paste being collected (from its start marker on), None outside one."""
    waited: bool = False
    """The last `feed` blocked (an upload, the clipboard): keys typed meanwhile come in the next read together."""
    placed: list[list[str]] = field(default_factory=list)
    """The paths in the sandbox of every drop of this connection, for the record of the tests."""

    def feed(self, data: bytes) -> bytes:
        """What goes on to `ssh` for one read of the terminal. A read right after the window waited is no plain drag
        (the keys typed meanwhile arrive in it together, also a path typed key by key); should the filter fail
        unexpectedly, every byte not passed on yet goes on as typed (also the start of a paste it held)."""
        held = b"" if self.pasting is None else bytes(self.pasting)
        merged, self.waited = self.waited, False
        try:
            return self._feed(data, merged)
        except Exception:
            self.pasting = None
            return held + data

    def _feed(self, data: bytes, merged: bool) -> bytes:
        out = bytearray()
        rest = data
        while rest:
            if self.pasting is not None:
                self.pasting += rest
                rest = b""
                end = self.pasting.find(PASTE_END)
                if end >= 0:
                    whole = bytes(self.pasting[: end + len(PASTE_END)])
                    rest = bytes(self.pasting[end + len(PASTE_END) :])
                    self.pasting = None
                    out += self._paste(whole)
                elif len(self.pasting) > PASTE_MAX:
                    out += self.pasting  # far too long for a drag: it goes on as it is
                    self.pasting = None
                continue
            start = rest.find(PASTE_START)
            if start < 0:
                out += self._typed(rest, merged)
                break
            out += self._typed(rest[:start], merged)
            self.pasting = bytearray()
            rest = rest[start:]
        return bytes(out)

    def _paste(self, whole: bytes) -> bytes:
        """A complete bracketed paste: the session's paths for a drag, else the paste unchanged."""
        found = self._drop(whole[len(PASTE_START) : -len(PASTE_END)])
        return whole if found is None else found

    def _typed(self, chunk: bytes, merged: bool) -> bytes:
        """Keys outside a bracketed paste: a drag typed as plain text (not in a read that `merged` keys typed while
        the window waited), Ctrl+V with an image, all else as it is."""
        if not merged and len(chunk) > 1 and _PLAIN_RE.fullmatch(chunk):
            found = self._drop(chunk)
            if found is not None:
                return found
        if CTRL_V not in chunk:
            return chunk
        parts = chunk.split(CTRL_V)
        out = bytearray(parts[0])
        for part in parts[1:]:
            found = self._clipboard()
            out += CTRL_V if found is None else found  # b"" after a refusal: nothing is typed
            out += part
        return bytes(out)

    def _drop(self, text: bytes) -> bytes | None:
        """The session's paths for a drag of local files (as a bracketed paste); None when `text` is no drag."""
        try:
            decoded = text.decode()
        except UnicodeDecodeError:
            return None
        paths = dropped(decoded, self.is_file)
        if paths is None:
            return None
        trailing = decoded[len(decoded.rstrip(" \t")) :]
        return self._placed(paths, trailing)

    def _clipboard(self) -> bytes | None:
        """The session's path of the clipboard's image (Ctrl+V); None without an image (the key goes on); b"" when
        this computer cannot write it into a private temporary file (said like any refusal, nothing is typed)."""
        self.waited = True  # `osascript` takes its time
        image = self.clipboard()
        if image is None:
            return None
        try:
            directory = self.temporary()
        except OSError:
            return self._unprepared()
        try:
            path = os.path.join(directory, time.strftime("clipboard-%Y%m%d-%H%M%S.png", time.localtime(self.clock())))
            try:
                descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(descriptor, "wb") as handle:
                    handle.write(image)
            except OSError:
                return self._unprepared()
            return self._placed([path], " ")
        finally:
            shutil.rmtree(directory, ignore_errors=True)

    def _unprepared(self) -> bytes:
        """The clipboard's image could not be written on this computer (a full or closed temporary directory)."""
        self.say(refusal(PlatformError("internal")))
        return b""

    def _placed(self, paths: list[str], trailing: str) -> bytes:
        """The files placed in the session and their paths for the pane; b"" after a refusal (nothing is typed)."""
        count = f"{len(paths)} files" if len(paths) > 1 else os.path.basename(paths[0])
        self.say(f"Putting {count} into the session on agent.dfx.swiss ...")
        self.waited = True  # the upload and the device's answer take their time
        try:
            found = self.place(paths)
        except PlatformError as error:
            self.say(refusal(error))
            return b""
        self.placed.append(found)
        self.say(f"Put {count} into the session.")
        return pasted(found, trailing)
