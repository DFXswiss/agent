"""The path under which the agent program of a session sees its session directory (ADR-072 amendment of 2027-01-02,
ADR-5806 step 5; 05-runner.md sections 4.3 and 6.3).

A session's directory on disk is ``<sessions root>/<session id>`` and stays that: every file of a session lies there,
and no two sessions share a directory. The session's unit sees an empty sessions root with that one directory bound
into it (``sandbox.unit``). A session that was created from a context archive gets the directory bound under the name
the archive's conversation was written with - the ID of the session the conversation's paths come from, its *root* -
so the work directory, ``HOME`` and the transcript's location key are the same texts before and after the restore, the
restore leaves them as they are in the transcript, and the model provider's prompt cache of the conversation still
matches its requests (a text that names the archived session's own directory instead is replaced once,
``contexts._rewrite``). A session that was not restored is shown under its own ID, as before.

The root is recorded in the root-only file ``conversation-root`` of the session directory: ``contexts.stage`` writes it
into the staging beside the transcript it belongs to, and ``contexts.restore`` moves it in with that transcript.
Without the file (a session that was never restored, a staging of a guest before this change, a folder whose key is
not loaded) the session is shown under its own ID. The session directory is root's (``sessions.BASE_MODE``), so a
session cannot write the file.

Two texts therefore name one place, and each side uses its own: the control process (root, outside the unit) works on
the directory on disk (``Session.workspace`` and everything derived from it), the program names the shown one.
A path the program hands over is mapped before root code judges it (``disk_path``), and the program is started with
the shown texts (``base``, ``work``). A path that was not mapped does not point into the session's directory on disk,
so the checks that keep root code inside the workspace refuse it: a forgotten mapping is a refusal, never a way into
another session. An absolute path in a journal record is the one the program names (``seen_path``): the records of its
tools hold the program's own text, and the record's session ID says whose directory it is.

Interface:

* ``ROOT_FILE`` - the name of the record in a session directory and in a staging
* ``root_of(cwd, sessions_root) -> str | None`` - the session ID a work directory of the form
  ``<sessions_root>/<uuid>/work`` names, None for any other text
* ``write_root(directory, root)`` - the record in ``directory`` (new file, root 0600)
* ``read_root(directory) -> str | None`` - the recorded root, None without a readable, well-formed record
* ``base(directory) -> str`` - the session directory ``directory`` as its program sees it
* ``work(workspace) -> str`` - the same for a session's work directory ``<directory>/work``
* ``on_disk(path, seen, disk) -> str`` - ``path`` with the leading directory ``seen`` replaced by ``disk``; any other
  path unchanged
* ``disk_path(workspace, path) -> str`` - a path the program of the session with ``workspace`` names, as the control
  process finds it
* ``seen_path(workspace, path) -> str`` - the inverse: a path on disk as that program names it
"""

from __future__ import annotations

import os
import re

ROOT_FILE = "conversation-root"
WORK = "work"
_UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_READ = 64
"""More than the record holds: a canonical UUID and a line feed are 37 bytes."""


def root_of(cwd: str, sessions_root: str) -> str | None:
    """The session ID whose directory the work directory ``cwd`` names (``<sessions_root>/<uuid>/work``); None for a
    text of any other form, which no session of this guest can be shown under."""
    directory, _, last = cwd.rpartition("/")
    parent, _, name = directory.rpartition("/")
    if last != WORK or parent != sessions_root or not _UUID_RE.fullmatch(name):
        return None
    return name


def write_root(directory: str, root: str) -> None:
    """Record ``root`` in ``directory`` (a new file, root 0600, never through a link)."""
    descriptor = os.open(f"{directory}/{ROOT_FILE}", os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(descriptor, "w", encoding="ascii") as handle:
        handle.write(f"{root}\n")


def read_root(directory: str) -> str | None:
    """The root recorded in ``directory``; None without a record, and for one that cannot be read or is no session
    ID."""
    try:
        descriptor = os.open(f"{directory}/{ROOT_FILE}", os.O_RDONLY | os.O_NOFOLLOW)
    except OSError:
        return None
    try:
        data = os.read(descriptor, _READ)
    except OSError:
        return None
    finally:
        os.close(descriptor)
    text = data.decode("ascii", "replace").removesuffix("\n")
    return text if _UUID_RE.fullmatch(text) else None


def base(directory: str) -> str:
    """The session directory ``directory`` as the session's program sees it: beside it, under the recorded root; the
    directory itself without a record."""
    root = read_root(directory)
    return directory if root is None else f"{os.path.dirname(directory)}/{root}"


def work(workspace: str) -> str:
    """The work directory ``workspace`` (``<session directory>/work``) as the session's program sees it."""
    return f"{base(os.path.dirname(workspace))}/{WORK}"


def on_disk(path: str, seen: str, disk: str) -> str:
    """``path`` below the directory ``seen`` as the same place below ``disk``; every other path as it is. Only the
    text is compared: a path that reaches ``seen`` another way is left alone and so stays outside ``disk``."""
    if seen == disk:
        return path
    if path == seen:
        return disk
    return disk + path[len(seen) :] if path.startswith(f"{seen}/") else path


def disk_path(workspace: str, path: str) -> str:
    """A path the program of the session with the work directory ``workspace`` names, as the control process finds
    it: one below the shown session directory becomes the same place below the directory on disk."""
    directory = os.path.dirname(workspace)
    return on_disk(path, base(directory), directory)


def seen_path(workspace: str, path: str) -> str:
    """The inverse of ``disk_path``: a path below the directory on disk of the session with the work directory
    ``workspace`` as its program names it, for a journal record; every other path as it is."""
    directory = os.path.dirname(workspace)
    return on_disk(path, directory, base(directory))
