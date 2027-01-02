"""The local state of the agent tool (11-agent-access.md section 8.1).

`$AGENT_PLATFORM_HOME` (default `~/.agent-platform`) is a directory of mode `0700` owned by the user. It holds
`state.json` (`0600`): hub origin, pinned hub key, platform root key, agent and user ID, label, the sealed identity
and the handover secret `r`; and the agent's private keys: in the macOS login keychain (generic password, service
`agent-platform`, account = agent ID, through the `security` program of `AGENT_PLATFORM_SECURITY`) where one is
available, else in `agent.key` (`0600`). Over ssh (`SSH_CONNECTION`, `SSH_CLIENT` or `SSH_TTY` set) the keys go to
`agent.key` at once: there the login keychain is locked or cannot ask, and keys kept there while it was open could
not be read by a later ssh session (KOR-67, rule E-27). A `security` call that does not end within
`SECURITY_TIMEOUT_S` counts as failed. Keys in a keychain this session cannot read are `state_damaged` with the
reason `keychain_unreadable`; `keys_at` names where the keys are (the commands print it as `keys`). A directory or
file with another mode or owner, or a symlink, is refused (`state_damaged`). `delete` removes both (after
`key_revoked`).

A pending pairing from another computer (ADR-067, `agent_platform.remote`) keeps `pending.json` (`0600`) and its
private keys in the keychain item `agent-platform` / `<pairing id>` where available, else in `pending.key` (`0600`);
the paired state above stays untouched until the pairing completes.

`titles.json` (`0600`, PR-LIST-OPEN) keeps the task titles this computer verified, by the SHA-256 of the exact stored
`task.meta` event they came from (`pulls.title_key`), so `pr list` names its tasks without verifying an unchanged title
again; a changed event is a new key and is verified. It is a cache of what the hub keeps (KONZEPT E-50): losing it
costs only the next verification. It holds what the keys in this directory can open anyway.

`kept/` (`0700`, files `0600`) keeps what the hub answered to the reading commands (`agent_platform.kept`): logs,
sealed wraps and the hub's configuration, never an opened key. It is a cache like `titles.json`, and `delete` removes
it with the state.

`replacements.jsonl` (`0600`, ADR-082 section 9.14) keeps one line per pairing that replaced the state of this
computer and per state deleted after `key_revoked` or by `agents revoke` of this agent: when, the agent replaced, the
new agent (null for a deletion) and the reason - the one of `--replace --reason`, or a fixed one (`*_REASON`). A new
pairing and `delete` never remove it; it is checked like the other files.

The keychain is written with `security -i` and the command on standard input, so the private key never appears on a
command line.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from agent_platform.errors import PlatformError
from agent_runner.crypto.encoding import b64u_decode, b64u_encode, format_time
from agent_runner.crypto.keys import Identity, ed25519_seed, x25519_private_raw

STATE_FILE = "state.json"
KEY_FILE = "agent.key"
PENDING_FILE = "pending.json"
PENDING_KEY_FILE = "pending.key"
REPLACEMENTS_FILE = "replacements.jsonl"
TITLES_FILE = "titles.json"
PASSKEY_PREFIX = "passkey-"
"""`passkey-<credential_id>.json` (`0600`): the key of a passkey of the agent itself, deleted with the agent's keys."""
KEPT_DIR = "kept"
TITLES_MAX = 20_000
"""The most verified task titles `titles.json` keeps (the newest ones)."""
PARALLEL_REASON = "confirmed in the browser while another pairing completed on this computer (without --replace)"
"""The journaled reason of a pairing that replaces one stored here meanwhile (`Home.replace_state`)."""
REVOKED_REASON = "revoked at the hub (key_revoked): its state and keys were deleted on this computer"
"""The journaled reason of a revoked state deleted after `key_revoked` (`Home.revoked_state`)."""
SELF_REVOKED_REASON = "agents revoke: this agent revoked itself; its state and keys were deleted on this computer"
"""The journaled reason of the state an agent deletes when it revokes itself (`revoke.agents_revoke`)."""
KEYCHAIN_SERVICE = "agent-platform"
DEFAULT_SECURITY = "/usr/bin/security"
SECURITY_TIMEOUT_S = 30.0
STATE_VERSION = 1
KEYCHAIN = "keychain"
FILE = "file"
SSH_VARIABLES = ("SSH_CONNECTION", "SSH_CLIENT", "SSH_TTY")


def home_dir(environ: Mapping[str, str]) -> Path:
    """`$AGENT_PLATFORM_HOME`, else `~/.agent-platform`."""
    configured = environ.get("AGENT_PLATFORM_HOME", "")
    return Path(configured) if configured else Path.home() / ".agent-platform"


def security_program(environ: Mapping[str, str]) -> str:
    return environ.get("AGENT_PLATFORM_SECURITY", "") or DEFAULT_SECURITY


def run_security(program: str, args: list[str], stdin: str | None = None) -> subprocess.CompletedProcess[str]:
    """Run the `security` program; its output is returned to the caller and never logged. A call that does not end
    in time (a dialog nobody sees) is a failure (exit code 124)."""
    try:
        return subprocess.run(
            [program, *args], input=stdin, capture_output=True, text=True, timeout=SECURITY_TIMEOUT_S, check=False
        )
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess([program, *args], 124, "", "timeout")


def over_ssh(environ: Mapping[str, str]) -> bool:
    """A session over ssh (its login keychain is locked, or unlocked only for a while)."""
    return any(environ.get(name) for name in SSH_VARIABLES)


def keychain_available(program: str, platform: str = sys.platform) -> bool:
    """macOS with an executable `security` program."""
    return platform == "darwin" and os.path.isfile(program) and os.access(program, os.X_OK)


def _check(path: Path, *, directory: bool) -> None:
    info = path.lstat()
    kind_ok = stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode)
    mode = 0o700 if directory else 0o600
    if not kind_ok or stat.S_IMODE(info.st_mode) != mode or info.st_uid != os.geteuid():
        raise PlatformError("state_damaged")


def encode_keys(agent: Identity) -> str:
    """The private keys as one b64u text: X25519 private key (32 B) followed by the Ed25519 seed (32 B)."""
    return b64u_encode(x25519_private_raw(agent.kem) + ed25519_seed(agent.sig))


def decode_keys(text: str) -> Identity:
    try:
        raw = b64u_decode(text.strip(), 64)
    except Exception:
        raise PlatformError("state_damaged") from None
    return Identity.from_raw(raw[:32], raw[32:])


@dataclass
class Home:
    """The state directory and how the private keys are kept."""

    path: Path
    security: str
    keychain: bool

    @classmethod
    def from_env(cls, environ: Mapping[str, str]) -> Home:
        program = security_program(environ)
        return cls(home_dir(environ), program, keychain_available(program) and not over_ssh(environ))

    @property
    def state_file(self) -> Path:
        return self.path / STATE_FILE

    @property
    def key_file(self) -> Path:
        return self.path / KEY_FILE

    def check_dir(self) -> bool:
        """True when the directory exists and is sound; False when it does not exist; `state_damaged` otherwise."""
        try:
            _check(self.path, directory=True)
        except FileNotFoundError:
            return False
        return True

    def ensure_dir(self) -> None:
        if not self.check_dir():
            self.path.mkdir(mode=0o700, parents=True)
            os.chmod(self.path, 0o700)

    def _write(self, path: Path, text: str) -> None:
        temporary = path.with_name(path.name + ".tmp")
        with contextlib.suppress(FileNotFoundError):
            temporary.unlink()
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(temporary, path)

    def _read(self, path: Path) -> str:
        _check(path, directory=False)
        return path.read_text(encoding="utf-8")

    # --- state.json ---

    def load(self) -> dict[str, Any]:
        """The stored state; `not_paired` when there is none, `state_damaged` when it is unsound."""
        if not self.check_dir():
            raise PlatformError("not_paired")
        try:
            text = self._read(self.state_file)
        except FileNotFoundError:
            raise PlatformError("not_paired") from None
        try:
            data = json.loads(text)
        except ValueError:
            raise PlatformError("state_damaged") from None
        if not isinstance(data, dict) or data.get("v") != STATE_VERSION:
            raise PlatformError("state_damaged")
        return data

    def save(self, data: Mapping[str, Any]) -> None:
        self.ensure_dir()
        self._write(self.state_file, json.dumps({**data, "v": STATE_VERSION}, sort_keys=True, indent=1) + "\n")

    # --- titles.json (PR-LIST-OPEN) ---

    @property
    def titles_file(self) -> Path:
        return self.path / TITLES_FILE

    def load_titles(self) -> dict[str, str]:
        """The task titles this computer verified, by the key of the exact stored event (`pulls.title_key`); empty
        without the file or when it is not of that form - it is a cache, the hub keeps the events. A file with another
        mode or owner, or a symlink, is `state_damaged` like every file here."""
        try:
            text = self._read(self.titles_file)
        except FileNotFoundError:
            return {}
        try:
            data = json.loads(text)
        except ValueError:
            return {}
        found = data.get("titles") if isinstance(data, dict) else None
        if not isinstance(found, dict):
            return {}
        return {key: value for key, value in found.items() if isinstance(key, str) and isinstance(value, str)}

    def save_titles(self, titles: Mapping[str, str]) -> None:
        """Keep the newest `TITLES_MAX` verified titles (`0600`, written whole). Through a temporary file of its own
        name (not `_write`'s fixed one), so two `pr list` running at once never remove each other's file; the last
        one to finish wins, and a write that fails raises `OSError` for the caller, for whom it is only a cache loss."""
        kept = dict(list(titles.items())[-TITLES_MAX:])
        self.ensure_dir()
        self._replace(self.titles_file, json.dumps({"v": 1, "titles": kept}, sort_keys=True) + "\n")

    @staticmethod
    def _replace(path: Path, text: str) -> None:
        """Write `path` whole through a temporary file of its own name beside it, removed when the write fails."""
        fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)  # mode 0600
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(text)
            os.replace(temporary, path)
        except BaseException:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(temporary)
            raise

    # --- passkey-<credential_id>.json (ADR-5003) ---

    def save_passkey(self, credential_id: str, data: Mapping[str, Any]) -> Path:
        """Keep the key of a passkey of the agent itself (`agent_platform.ownpasskey`); its file."""
        self.ensure_dir()
        path = self.path / f"{PASSKEY_PREFIX}{credential_id}.json"
        self._write(path, json.dumps(data, sort_keys=True) + "\n")
        return path

    # --- kept/ (agent_platform.kept) ---

    @property
    def kept_dir(self) -> Path:
        return self.path / KEPT_DIR

    def load_kept(self, name: str) -> dict[str, Any]:
        """The kept file `name`; empty without it or when it is no JSON object (a cache, the hub answers it again). A
        file or directory with another mode or owner, or a symlink, is `state_damaged` like every file here."""
        try:
            _check(self.kept_dir, directory=True)
            text = self._read(self.kept_dir / name)
        except FileNotFoundError:
            return {}
        try:
            data = json.loads(text)
        except ValueError:
            return {}
        return data if isinstance(data, dict) else {}

    def save_kept(self, name: str, data: Mapping[str, Any]) -> None:
        """Keep `data` as the file `name`; the last of several commands at once wins. A write that fails raises
        `OSError` for the caller, for whom it is only a cache loss."""
        self.ensure_dir()
        try:
            _check(self.kept_dir, directory=True)
        except FileNotFoundError:
            # like `ensure_dir`: the mode is set after the creation, so no umask decides it. Only the directory this
            # command created gets its mode set: what another one put there meanwhile is checked, never changed.
            with contextlib.suppress(FileExistsError):
                self.kept_dir.mkdir(mode=0o700)
                os.chmod(self.kept_dir, 0o700)
            _check(self.kept_dir, directory=True)
        self._replace(self.kept_dir / name, json.dumps(data) + "\n")

    def drop_kept(self, name: str) -> None:
        """Remove the kept file `name`; nothing to do without it. The directory is checked like for a read and a
        write, so nothing is removed through a link or in a directory of another owner or mode (`state_damaged`)."""
        with contextlib.suppress(FileNotFoundError):
            _check(self.kept_dir, directory=True)
            (self.kept_dir / name).unlink()

    # --- private keys ---

    def store_keys(self, agent_id: str, agent: Identity, key_file: Path | None = None) -> str:
        """Keep the private keys (keychain where available, else the file `key_file`, by default `agent.key`);
        returns where."""
        self.ensure_dir()
        secret = encode_keys(agent)
        if self.keychain:
            command = f"add-generic-password -U -s {KEYCHAIN_SERVICE} -a {agent_id} -w {secret}\n"
            done = run_security(self.security, ["-i"], command)
            if done.returncode == 0:
                return KEYCHAIN
        self._write(key_file or self.key_file, secret + "\n")
        return FILE

    def load_keys(self, agent_id: str, where: object, key_file: Path | None = None) -> Identity:
        if where == KEYCHAIN:
            done = run_security(self.security, ["find-generic-password", "-s", KEYCHAIN_SERVICE, "-a", agent_id, "-w"])
            if done.returncode != 0:
                raise PlatformError("state_damaged", reason="keychain_unreadable")
            return decode_keys(done.stdout)
        if where != FILE:
            raise PlatformError("state_damaged")
        try:
            return decode_keys(self._read(key_file or self.key_file))
        except FileNotFoundError:
            raise PlatformError("state_damaged") from None

    def keys_at(self, where: object) -> str | None:
        """Where the private keys are, as the commands print it (`keys`)."""
        if where == KEYCHAIN:
            return f"login keychain, item {KEYCHAIN_SERVICE}"
        return str(self.key_file) if where == FILE else None

    # --- pending.json (a pairing from another computer) ---

    @property
    def pending_file(self) -> Path:
        return self.path / PENDING_FILE

    @property
    def pending_key_file(self) -> Path:
        return self.path / PENDING_KEY_FILE

    def load_pending(self) -> dict[str, Any] | None:
        """The pending pairing, None when there is none; `state_damaged` when it is unsound."""
        if not self.check_dir():
            return None
        try:
            text = self._read(self.pending_file)
        except FileNotFoundError:
            return None
        try:
            data = json.loads(text)
        except ValueError:
            raise PlatformError("state_damaged") from None
        if not isinstance(data, dict) or data.get("v") != STATE_VERSION:
            raise PlatformError("state_damaged")
        return data

    def save_pending(self, data: Mapping[str, Any]) -> None:
        self.ensure_dir()
        self._write(self.pending_file, json.dumps({**data, "v": STATE_VERSION}, sort_keys=True, indent=1) + "\n")

    def delete_pending(self, agent_id: str, where: object, *, keep_keychain: bool = False) -> None:
        """Remove `pending.json` and its private keys (the keychain item unless it now belongs to the state)."""
        if where == KEYCHAIN and not keep_keychain:
            run_security(self.security, ["delete-generic-password", "-s", KEYCHAIN_SERVICE, "-a", agent_id])
        for path in (self.pending_key_file, self.pending_file):
            with contextlib.suppress(FileNotFoundError):
                path.unlink()

    # --- replacements.jsonl (ADR-082 section 9.14) ---

    @property
    def replacements_file(self) -> Path:
        return self.path / REPLACEMENTS_FILE

    def stored_agent(self) -> str | None:
        """The agent of the state stored here (None when nothing is paired or the state is unsound)."""
        try:
            agent = self.load().get("agent_id")
        except PlatformError:
            return None
        return agent if isinstance(agent, str) else None

    def replace_state(self, agent_id: str, reason: str | None, replacing: str | None = None) -> None:
        """Right before the state of the new pairing `agent_id` is stored (ADR-082 section 9.14). Nothing paired here:
        nothing to do. Otherwise the replacement is journaled first (`note_replacement`) and only then are the previous
        private keys deleted, so no failure after it loses the line. A pairing started without `--replace` finds a
        stored pairing here only when another one completed on this computer while it waited (a parallel `pair` or
        `register`): the person has confirmed it in the browser by then (the stored agent stays connected at the hub
        until it is revoked, ADR-432), so its state is stored all the same - never silently: the line names
        `PARALLEL_REASON`. Nothing paired here any more although the pairing started with a reason while agent
        `replacing` was stored here, and the
        newest line is the one `revoked_state` wrote for that agent without a new agent (a command met `key_revoked`
        after the person confirmed): the reason is journaled all the same, once, naming that agent. Any other pairing
        that finds nothing paired - a first one, one of a session, one started after the agent went - journals
        nothing, since it replaced nobody here."""
        try:
            previous = self.load()
        except PlatformError as error:
            if error.code == "not_paired":
                if reason is not None and replacing is not None and self._revoked_without_successor() == replacing:
                    self.note_replacement({"agent_id": replacing}, agent_id, reason)
                return
            previous = {}  # damaged: its keys cannot be named
        self.note_replacement(previous, agent_id, PARALLEL_REASON if reason is None else reason)
        if previous:
            self.delete(str(previous.get("agent_id")), previous.get("key_store"))

    def revoked_state(self, previous: Mapping[str, Any], reason: str = REVOKED_REASON) -> None:
        """After `key_revoked`, or when the stored agent revokes itself with `agents revoke` (`SELF_REVOKED_REASON`)
        (ADR-082 section 9.14): the state and its keys go, and every such deletion is journaled first - the keys of the
        revoked agent are deleted on this computer, as by a replacement here. The line names no new agent and the
        reason: the hub revokes the stored agent on a Disconnect, `agents revoke` or a recovery (a confirmed pairing
        revokes nobody since ADR-432), so only the pairing that then stores its state here names itself and its reason
        (`replace_state`). The journal is the record of what happened on this computer; what is re-signed follows the
        logs and the hub alone (`resign`), so a Disconnect journaled here re-signs nothing. Only while that state is
        still the one stored here: a further `key_revoked` of the same command, or one after another pairing stored its
        state, deletes and journals nothing."""
        if self.stored_agent() != previous.get("agent_id"):
            return
        self.note_replacement(previous, None, reason)
        self.delete(str(previous.get("agent_id")), previous.get("key_store"))

    def check_journal(self) -> None:
        """`state_damaged` when `replacements.jsonl` exists but is unsound (another mode or owner, a symlink): checked
        before a step at the hub that cannot be undone - a pairing's start, its claim, `agents confirm`, `agents
        revoke` of the agent itself - so no pairing or revocation goes through and then fails to store or delete its
        state for the line it owes (`replace_state`, `revoked_state`)."""
        with contextlib.suppress(FileNotFoundError):
            _check(self.replacements_file, directory=False)

    def _journal_lines(self) -> list[str]:
        """The lines of `replacements.jsonl` (none without the directory or the file); the file is checked like every
        file of the state directory (`0600`, owned by the user, no symlink; `state_damaged` otherwise)."""
        if not self.check_dir():
            return []
        try:
            return self._read(self.replacements_file).splitlines()
        except FileNotFoundError:
            return []

    def _revoked_without_successor(self) -> str | None:
        """The agent of the newest line of `replacements.jsonl` when `revoked_state` wrote it without a new agent;
        otherwise (no journal, a line that does not parse, a line with a new agent) None."""
        lines = self._journal_lines()
        try:
            entry = json.loads(lines[-1]) if lines else None
        except ValueError:
            return None
        if not isinstance(entry, dict) or entry.get("agent_id") is not None:
            return None
        replaced = entry.get("replaced")
        return replaced if isinstance(replaced, str) else None

    def note_replacement(self, previous: Mapping[str, Any], agent_id: str | None, reason: str) -> None:
        """One line in `replacements.jsonl` (`0600`; `delete` never removes it): the replaced agent (null for a damaged
        state), the new one and the reason. An existing file is checked first and never followed as a symlink."""
        entry = {"at": format_time(datetime.now(UTC)), "replaced": previous.get("agent_id"), "agent_id": agent_id}
        self.ensure_dir()
        with contextlib.suppress(FileNotFoundError):
            _check(self.replacements_file, directory=False)
        flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW
        descriptor = os.open(self.replacements_file, flags, 0o600)
        with os.fdopen(descriptor, "a", encoding="utf-8") as handle:
            handle.write(json.dumps({**entry, "reason": reason}, sort_keys=True) + "\n")

    def delete(self, agent_id: str | None, where: object) -> None:
        """Remove the state and the private keys (after `key_revoked`, or before a new pairing)."""
        if where == KEYCHAIN and agent_id is not None:
            run_security(self.security, ["delete-generic-password", "-s", KEYCHAIN_SERVICE, "-a", agent_id])
        for path in (self.key_file, self.state_file, *self.path.glob(f"{PASSKEY_PREFIX}*.json")):
            with contextlib.suppress(FileNotFoundError):
                path.unlink()
        if self.kept_dir.is_symlink():
            # a link in its place is never followed: it goes, what it points to is not the state's
            with contextlib.suppress(FileNotFoundError):
                self.kept_dir.unlink()
        else:
            shutil.rmtree(self.kept_dir, ignore_errors=True)
