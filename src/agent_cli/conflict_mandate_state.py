"""Atomic local state and fixed comment text for the conflict worker."""
from __future__ import annotations

import json
import os
import re
import shutil
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .conflict_mandate_config import ConflictWorker
from .coordinator_common import redact
from .store import StoreError, utcnow
from . import object_ids


CONTROL_DIR = ".conflicts-control"
CHECKPOINT_OVERLAP = timedelta(minutes=5)
INITIAL_LOOKBACK = timedelta(hours=24)
TRANSIENT_BLOCK_AFTER = timedelta(hours=24)
COMMENT_LIMIT = 8000
FAILURE_TAIL_LIMIT = 1500
NO_CONFLICTS = "no conflicts"
SESSION_COMPONENT = re.compile(r"[A-Za-z0-9_-]+")
LOCAL_PATH = re.compile(
    r'(?<![\w./\]~\-])/(?:[^\s/"\']+/)+[^\s/"\']+'
)
HOME_PATH = re.compile(r'(?<![\w./\]\-])~/[^\s"\']+')

STATE_PHASES = (
    "discovered",
    "read",
    "prepared",
    "rebasing",
    "checking",
    "pushing",
    "result-pending",
    "blocker-pending",
    "transient",
    "finished",
    "blocked",
)
TERMINAL_PHASES = ("finished", "blocked")
FACT_LABELS = (
    "Repository",
    "Pull request",
    "Old head",
    "New head",
    "Base",
    "Head",
    "Replayed commits",
    "Files resolved by the lane",
    "Checks",
    "Mergeable",
    "Lane note",
    "Failed verification",
)
TIMESTAMP_KEYS = ("created_at", "first_seen", "transient_start", "updated_at")
SHA_KEYS = ("observed_head", "observed_base", "old_head", "new_head", "base_sha")
REQUIRED_STATE_KEYS = (
    "repo",
    "number",
    "comment_id",
    "created_at",
    "phase",
    "first_seen",
    "transient_start",
    "worker_session_id",
    "worker_login",
    "updated_at",
)
STATE_KEY_TYPES: dict[str, tuple[type[Any], ...]] = {
    "repo": (str,),
    "number": (int,),
    "comment_id": (int,),
    "created_at": (str,),
    "phase": (str,),
    "first_seen": (str,),
    "transient_start": (str, type(None)),
    "worker_session_id": (str,),
    "worker_login": (str,),
    "updated_at": (str,),
    "observed_head": (str,),
    "observed_base": (str,),
    "head_ref": (str,),
    "base_ref": (str,),
    "conflict_stops": (int,),
    "rebase_stops": (int,),
    "old_head": (str,),
    "new_head": (str,),
    "base_sha": (str,),
    "replayed_commits": (int,),
    "resolved_files": (list,),
    "check_result": (str,),
    "mergeable": (str,),
    "result_body": (str,),
    "blocker": (str, type(None)),
    "blocker_facts": (list,),
    "blocker_skip_git": (bool,),
    "finished_by": (str,),
}


@dataclass(frozen=True)
class Request:
    repo: str
    number: int
    comment_id: int
    created_at: str


@dataclass
class Context:
    worker: ConflictWorker
    request: Request
    control: Path
    worktree: Path
    state_path: Path
    state: dict[str, Any] = field(default_factory=dict)
    git_runner: Any = None
    foreign_state: bool = False
    mandated_head: str | None = None  # set for a request the script mandated itself: no comment exists, and the request holds for this head only
    rebase_when_mergeable: bool = False  # script-mandated request: rebase even when GitHub reports the pull request mergeable


class StateUnreadable(StoreError):
    """A local state file exists but cannot be used safely."""

    def __init__(self, path: Path, reason: str) -> None:
        super().__init__(f"state unreadable: {path.name} ({reason})")
        self.path = path
        self.reason = reason


def _type_name(value: object) -> str:
    return type(value).__name__


def _has_type(key: str, value: object) -> str:
    return f"key {key} has type {_type_name(value)}"


def parse_time(value: object) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    raw = value.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def iso_ceiling(value: datetime) -> str:
    """Whole-second timestamp that is not earlier than value."""
    if value.microsecond:
        value = value.replace(microsecond=0) + timedelta(seconds=1)
    return iso(value)


def _mask(value: str) -> str:
    """Mask the complete value without shortening it."""
    cleaned = redact(value, limit=max(1, len(value) * 4 + 100))
    cleaned = HOME_PATH.sub("[local path]", cleaned)
    return LOCAL_PATH.sub("[local path]", cleaned)


def safe(worker: ConflictWorker, value: object) -> str:
    cleaned = str(value)
    replacements = (
        (str(worker.workspace_root / CONTROL_DIR), "<control>"),
        (str(worker.workspace_root), "<workspace>"),
        (str(Path.home()), "<home>"),
    )
    for path, replacement in sorted(
        replacements, key=lambda item: len(item[0]), reverse=True
    ):
        if path in ("", ".", "/"):
            continue
        cleaned = cleaned.replace(path, replacement)
    return redact(_mask(cleaned), limit=COMMENT_LIMIT)


def bounded_tail(value: str, *, limit: int = FAILURE_TAIL_LIMIT) -> str:
    masked = _mask(value or "")
    candidate = masked[-(limit * 2):] if len(masked) > limit * 2 else masked
    return candidate if len(candidate) <= limit else "…" + candidate[-(limit - 1):]


def _comment_text(value: str) -> str:
    characters: list[str] = []
    for character in value:
        if character == "\n":
            characters.append(character)
        elif character == "\t":
            characters.append(" ")
        elif (
            unicodedata.category(character).startswith("C")
            or unicodedata.category(character) in ("Zl", "Zp")
        ):
            continue
        else:
            characters.append(character)
    return "".join(characters)


def _comment_value(worker: ConflictWorker, value: object, *, limit: int) -> str:
    """Render one dynamic value as inert Markdown code after redaction."""
    cleaned = _comment_text(redact(safe(worker, value), limit=limit))
    if "\n" not in cleaned:
        single_line = cleaned.replace("`", "'")
        return f"`{single_line}`"
    longest = max((len(run) for run in re.findall(r"`+", cleaned)), default=0)
    fence = "`" * max(3, longest + 1)
    return f"{fence}\n{cleaned}\n{fence}"


def _comment_line(
    worker: ConflictWorker, prefix: str, value: object, *, limit: int
) -> str:
    rendered = _comment_value(worker, value, limit=limit)
    if rendered.startswith("```"):
        return f"{prefix}\n{rendered}"
    return f"{prefix} {rendered}"


def atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    temporary.write_text(text, encoding="utf-8")
    os.replace(temporary, path)


def read_json(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, UnicodeError) as exc:
        raise StateUnreadable(path, "not readable") from exc
    except ValueError as exc:
        raise StateUnreadable(path, "not valid JSON") from exc
    if not isinstance(data, dict):
        raise StateUnreadable(path, "not an object")
    return data


def read_state_json(
    path: Path,
    *,
    worker_session_id: str,
    worker_login: str,
) -> tuple[dict[str, Any] | None, bool]:
    data = read_json(path)
    if data is None:
        return None, True
    if "worker_session_id" not in data:
        raise StateUnreadable(path, "key worker_session_id is missing")
    recorded_session_id = data["worker_session_id"]
    if not isinstance(recorded_session_id, str):
        raise StateUnreadable(path, _has_type("worker_session_id", recorded_session_id))
    if "worker_login" not in data:
        raise StateUnreadable(path, "key worker_login is missing")
    recorded_login = data["worker_login"]
    if not isinstance(recorded_login, str):
        raise StateUnreadable(path, _has_type("worker_login", recorded_login))
    if recorded_session_id != worker_session_id or not _same_login(
        recorded_login, worker_login
    ):
        return data, False
    _validate_owned_state(path, data)
    return data, True


def _matches_state_type(value: object, allowed: tuple[type[Any], ...]) -> bool:
    if value is None:
        return type(None) in allowed
    return any(type(value) is candidate for candidate in allowed)


def _state_identity(path: Path, data: dict[str, Any]) -> tuple[str, int, int]:
    repository_dir = path.parent.parent.name
    request_dir = path.parent.name
    repo = data.get("repo")
    number = data.get("number")
    comment_id = data.get("comment_id")
    if (
        not isinstance(repo, str)
        or repo.count("/") != 1
        or not all(repo.split("/"))
        or repository_dir != repo.replace("/", "__", 1)
    ):
        raise StateUnreadable(path, "key repo does not match the request directory")
    match = re.fullmatch(r"pr-(\d+)-c(\d+)", request_dir)
    if match is None or number != int(match.group(1)):
        raise StateUnreadable(path, "key number does not match the request directory")
    if comment_id != int(match.group(2)):
        raise StateUnreadable(path, "key comment_id does not match the request directory")
    return repo, number, comment_id


def _validate_owned_state(path: Path, data: dict[str, Any]) -> None:
    for key, value in data.items():
        allowed = STATE_KEY_TYPES.get(key)
        if allowed is None:
            raise StateUnreadable(path, f"unknown key {key}")
        if not _matches_state_type(value, allowed):
            raise StateUnreadable(path, _has_type(key, value))
    missing = next((key for key in REQUIRED_STATE_KEYS if key not in data), None)
    if missing is not None:
        raise StateUnreadable(path, f"key {missing} is missing")
    _state_identity(path, data)
    phase = data["phase"]
    if phase not in STATE_PHASES:
        raise StateUnreadable(path, "phase is not known")
    if "blocker" in data and data["blocker"] is None and phase != "finished":
        raise StateUnreadable(path, _has_type("blocker", data["blocker"]))
    for key in TIMESTAMP_KEYS:
        value = data.get(key)
        if value is not None and parse_time(value) is None:
            raise StateUnreadable(path, _has_type(key, value))
    for key in SHA_KEYS:
        value = data.get(key)
        if value is not None and (
            not isinstance(value, str)
            or object_ids.FULL_ANY_CASE_RE.fullmatch(value) is None
        ):
            raise StateUnreadable(path, _has_type(key, value))
    for key in ("conflict_stops", "rebase_stops", "replayed_commits"):
        value = data.get(key)
        if value is not None and value < 0:
            raise StateUnreadable(path, _has_type(key, value))
    resolved_files = data.get("resolved_files")
    if resolved_files is not None:
        for item in resolved_files:
            if not isinstance(item, str):
                raise StateUnreadable(path, _has_type("resolved_files", item))
    blocker_facts = data.get("blocker_facts")
    if blocker_facts is not None:
        for item in blocker_facts:
            if not isinstance(item, list) or len(item) != 2:
                raise StateUnreadable(path, _has_type("blocker_facts", item))
            for value in item:
                if not isinstance(value, str):
                    raise StateUnreadable(path, _has_type("blocker_facts", value))
            if item[0] not in FACT_LABELS:
                raise StateUnreadable(path, "key blocker_facts has an unknown label")


def session_component(worker: ConflictWorker) -> str:
    if SESSION_COMPONENT.fullmatch(worker.session_id) is None:
        raise StoreError("session id must be a safe single path component")
    return worker.session_id


def control_dir(worker: ConflictWorker, request: Request) -> Path:
    owner, name = request.repo.split("/", 1)
    return (
        worker.workspace_root
        / CONTROL_DIR
        / session_component(worker)
        / f"{owner}__{name}"
        / f"pr-{request.number}-c{request.comment_id}"
    )


def worktree_path(worker: ConflictWorker, request: Request) -> Path:
    owner, name = request.repo.split("/", 1)
    return (
        worker.workspace_root
        / session_component(worker)
        / f"{owner}__{name}"
        / f"pr-{request.number}-c{request.comment_id}"
    )


def _same_login(left: object, right: object) -> bool:
    return (
        isinstance(left, str)
        and isinstance(right, str)
        and left.casefold() == right.casefold()
    )


def context(
    worker: ConflictWorker,
    request: Request,
    *,
    worker_login: str,
) -> Context:
    control = control_dir(worker, request)
    state_path = control / "state.json"
    stored, owned = read_state_json(
        state_path,
        worker_session_id=worker.session_id,
        worker_login=worker_login,
    )
    state = stored if stored is not None and owned else {}
    state.setdefault("repo", request.repo)
    state.setdefault("number", request.number)
    state.setdefault("comment_id", request.comment_id)
    state.setdefault("created_at", request.created_at)
    state.setdefault("phase", "discovered")
    state.setdefault("first_seen", utcnow())
    state.setdefault("transient_start", None)
    state.setdefault("worker_session_id", worker.session_id)
    state["worker_login"] = worker_login
    return Context(
        worker=worker,
        request=request,
        control=control,
        worktree=worktree_path(worker, request),
        state_path=state_path,
        state=state,
        foreign_state=not owned,
    )


def save_state(ctx: Context, phase: str | None = None, **extra: Any) -> None:
    if ctx.foreign_state:
        return
    if phase is not None:
        ctx.state["phase"] = phase
    ctx.state.update(extra)
    ctx.state["updated_at"] = utcnow()
    atomic_write(ctx.state_path, json.dumps(ctx.state, sort_keys=True, indent=2) + "\n")


def checkpoint_path(worker: ConflictWorker) -> Path:
    return worker.workspace_root / CONTROL_DIR / session_component(worker) / "checkpoint.json"


def read_checkpoint(worker: ConflictWorker) -> dict[str, str]:
    path = checkpoint_path(worker)
    data = read_json(path) or {}
    for key, value in data.items():
        if not isinstance(key, str):
            raise StateUnreadable(path, f"unknown key {key}")
        if not isinstance(value, str) or parse_time(value) is None:
            raise StateUnreadable(path, _has_type(key, value))
    return dict(data)


def advance_checkpoint_time(worker: ConflictWorker, repo: str, created_at: str) -> None:
    if created_at == "":
        return
    current = read_checkpoint(worker)
    previous = parse_time(current.get(repo))
    candidate = parse_time(created_at)
    if candidate is not None and (previous is None or candidate > previous):
        current[repo] = iso(candidate)
        atomic_write(
            checkpoint_path(worker),
            json.dumps(current, sort_keys=True, indent=2) + "\n",
        )


def advance_checkpoint(worker: ConflictWorker, request: Request) -> None:
    advance_checkpoint_time(worker, request.repo, request.created_at)


def request_from_state(
    worker: ConflictWorker,
    data: dict[str, Any],
    worker_login: str,
) -> Request | None:
    repo = data.get("repo")
    number = data.get("number")
    comment_id = data.get("comment_id")
    created_at = data.get("created_at")
    if (
        not isinstance(repo, str)
        or repo not in worker.repositories
        or data.get("worker_session_id") != worker.session_id
        or not _same_login(data.get("worker_login"), worker_login)
        or isinstance(number, bool)
        or not isinstance(number, int)
        or isinstance(comment_id, bool)
        or not isinstance(comment_id, int)
        or not isinstance(created_at, str)
    ):
        return None
    return Request(repo=repo, number=number, comment_id=comment_id, created_at=created_at)


def unfinished_requests(
    worker: ConflictWorker,
    worker_login: str,
    *,
    clean_terminal: bool = True,
) -> list[tuple[Request, dict[str, Any]]]:
    root = worker.workspace_root / CONTROL_DIR / session_component(worker)
    if not root.is_dir():
        return []
    candidates: list[tuple[datetime, Request, dict[str, Any]]] = []
    for path in root.glob("*/*/state.json"):
        data, owned = read_state_json(
            path,
            worker_session_id=worker.session_id,
            worker_login=worker_login,
        )
        if not owned or data is None:
            continue
        if data.get("phase") in TERMINAL_PHASES:
            if clean_terminal:
                request = Request(
                    repo=data["repo"],
                    number=data["number"],
                    comment_id=data["comment_id"],
                    created_at=data["created_at"],
                )
                _remove_repository_direct(worktree_path(worker, request))
                _remove_repository_direct(path.parent / "git")
            continue
        request = request_from_state(worker, data, worker_login)
        if request is None:
            continue
        first = parse_time(data.get("first_seen")) or datetime.max.replace(tzinfo=timezone.utc)
        candidates.append((first, request, data))
    candidates.sort(key=lambda item: item[0])
    return [(request, data) for _, request, data in candidates]


def _remove_repository_direct(path: Path) -> None:
    target = Path(path)
    if target.is_symlink() or target.is_file():
        target.unlink(missing_ok=True)
        return
    shutil.rmtree(target, ignore_errors=True)


def comment_body(
    worker: ConflictWorker,
    kind: str,
    reason: str,
    facts: list[tuple[str, str]],
) -> str:
    if kind == "blocker":
        en = "Conflict resolution is blocked. A new comment is required to try again."
        de = "Die Konfliktlösung ist blockiert. Ein neuer Kommentar ist erforderlich."
    elif kind == "no-conflicts":
        reason = f"GitHub reports {NO_CONFLICTS} for this pull request."
        en = "No merge conflicts were found."
        de = "Es wurden keine Merge-Konflikte gefunden."
    else:
        en = "Conflict resolution completed and the rebased branch was pushed with a lease."
        de = (
            "Die Konfliktlösung ist abgeschlossen und der rebasierte "
            "Branch wurde mit Lease gepusht."
        )
    lines = [f"EN: {en}", f"DE: {de}", "", "<details>", "<summary>Facts</summary>", ""]
    if kind == "blocker":
        lines.append(
            _comment_line(worker, "- Result: blocked. Reason:", reason, limit=1500)
        )
    else:
        lines.append(_comment_line(worker, "- Result:", reason, limit=500))
    for label, value in facts:
        if label not in FACT_LABELS:
            raise ValueError("fact label is not known")
        lines.append(_comment_line(worker, f"- {label}:", value, limit=1000))
    lines.extend(["", "</details>"])
    return "\n".join(lines)


__all__ = [
    "CHECKPOINT_OVERLAP",
    "COMMENT_LIMIT",
    "CONTROL_DIR",
    "Context",
    "FACT_LABELS",
    "FAILURE_TAIL_LIMIT",
    "INITIAL_LOOKBACK",
    "NO_CONFLICTS",
    "REQUIRED_STATE_KEYS",
    "Request",
    "STATE_KEY_TYPES",
    "STATE_PHASES",
    "TRANSIENT_BLOCK_AFTER",
    "advance_checkpoint",
    "advance_checkpoint_time",
    "atomic_write",
    "bounded_tail",
    "comment_body",
    "context",
    "iso",
    "iso_ceiling",
    "parse_time",
    "read_checkpoint",
    "read_json",
    "request_from_state",
    "safe",
    "save_state",
    "session_component",
    "unfinished_requests",
]
