"""Test kit of the context suites (KOR-33): archives as the guest exports them, a guest that exports and stages them,
the hub's context endpoints on the rig's hub (contract-checked like every rig answer), a hub client wrapper that
injects transport failures, and `ckit(env)` = the RUN-05 prompt kit plus an installed `ContextEnv`.

Everything below the runner code is real: the store, the verified logs and keys of the rig's world, the signed hub
client and the hub's signature gate.
"""

from __future__ import annotations

import atexit
import io
import json
import shutil
import tarfile
import tempfile
import uuid
from collections.abc import AsyncIterable, Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from agent_guest import contexts as guest_contexts
from agent_guest.files import FilesError
from agent_runner.contexts import involvement
from agent_runner.contexts.cache import Cache
from agent_runner.contexts.env import ContextEnv, install
from agent_runner.guestlink.errors import GuestRefused
from agent_runner.sync.http import HubTransportError

from ..prompts.kit import CLAUDE_ID, PKit, PromptGuest, setup
from ..reconcile.rig import Env, device_keys
from ..sessions.kit import TASK, Kit, session_id
from ..sync.fakehub import utc_ms

CLAUDE_VERSION = "2.1.330"
CWD = "/srv/sessions/01930005-0000-7000-8000-000000000001/work"
SLUG = "-srv-sessions-01930005-0000-7000-8000-000000000001-work"


def context_json(**overrides: Any) -> dict[str, Any]:
    value: dict[str, Any] = {
        "v": 1,
        "agent_kind": "claude-code",
        "agent_version": CLAUDE_VERSION,
        "claude_session_id": CLAUDE_ID,
        "session_id": session_id(1),
        "task_id": TASK,
        "cwd": CWD,
        "created_at": "2026-11-21T12:00:00.000Z",
        "transcript_files": [f"projects/{SLUG}/{CLAUDE_ID}.jsonl"],
        "workspace": "included",
        "workspace_files": 1,
        "workspace_bytes": 5,
    }
    value.update(overrides)
    return value


TURN = (
    b'{"type":"user","cwd":"' + CWD.encode() + b'","message":{"role":"user","content":"hello"}}\n'
    b'{"type":"assistant","message":{"role":"assistant","content":[{"type":"text","text":"hi"}]}}\n'
)
"""A complete turn: the conversation file of every checkpoint holds at least one (`archive.inspect`)."""
CONVERSATION = f"transcript/projects/{SLUG}/{CLAUDE_ID}.jsonl"


def bulky(content: bytes, **overrides: Any) -> bytes:
    """A context archive whose conversation carries `content` (a large tool result of its companion directory): a
    checkpoint holds no workspace, so a large checkpoint is a large conversation (ADR-072 addendum 2026-12-12)."""
    extra: list[tuple[str, bytes | None]] = [(f"transcript/projects/{SLUG}/{CLAUDE_ID}/tool-results/blob.bin", content)]
    return archive(extra=extra, **overrides)


def tar_bytes(members: list[tuple[str, bytes | None]]) -> bytes:
    """A PAX tar of `(path, content)`; content None is a directory."""
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w", format=tarfile.PAX_FORMAT) as archive:
        for path, content in members:
            info = tarfile.TarInfo(path)
            if content is None:
                info.type = tarfile.DIRTYPE
                info.mode = 0o755
                archive.addfile(info)
            else:
                info.size = len(content)
                info.mode = 0o644
                archive.addfile(info, io.BytesIO(content))
    return out.getvalue()


def archive(
    *,
    context: dict[str, Any] | None = None,
    work: dict[str, bytes] | None = None,
    transcript: bytes = TURN,
    extra: list[tuple[str, bytes | None]] | None = None,
    **overrides: Any,
) -> bytes:
    """A context archive as an older guest exports it (ADR-072 section 2): with its workspace below `work/`, which the
    runner leaves out before it seals anything (`gitpart.strip`, ADR-072 addendum 2026-12-12). By default the
    workspace holds nothing git does not hold: the checkpoint is complete (`git`)."""
    files = {} if work is None else work
    members: list[tuple[str, bytes | None]] = [
        ("context.json", json.dumps(context if context is not None else context_json(**overrides)).encode()),
        ("transcript", None),
        (CONVERSATION, transcript),
        ("work", None),
    ]
    members += [(f"work/{path}", content) for path, content in files.items()]
    return tar_bytes(members + (extra or []))


@dataclass
class ContextGuest(PromptGuest):
    archives: dict[str, bytes] = field(default_factory=dict)
    staged: dict[str, bytes] = field(default_factory=dict)
    folder_keys: dict[str, str | None] = field(default_factory=dict)
    """The folder key each stage named (`taskwipe.folders`, ADR-776 section 4)."""
    export_keys: dict[str, str | None] = field(default_factory=dict)
    """The folder key each export named."""
    export_rules: dict[str, Mapping[str, Any] | None] = field(default_factory=dict)
    """The rule of what stays out each export named (the hub's `contexts.exclude`, as a field or inside the body; None
    for an older guest)."""
    trees: dict[str, list[dict[str, Any]] | None] = field(default_factory=dict)
    """The `trees` each export named (a guest with `CONTEXT-NO-WORKSPACE`, ADR-072 addendum 2026-12-12)."""
    bodies: dict[str, bytes | None] = field(default_factory=dict)
    """The request body each export sent as bytes (built once in the worker process, `offload.export_body`)."""

    async def export_context(
        self,
        sid: str,
        write: Callable[[bytes], Awaitable[object]],
        *,
        workspace_max_bytes: int,
        transcript_max_bytes: int,
        exclude: Mapping[str, Any] | None = None,
        folder_key: str | None = None,
        body: bytes | None = None,
    ) -> None:
        self._call("export_context", (sid, workspace_max_bytes, transcript_max_bytes))
        self.export_keys[sid] = folder_key
        self.bodies[sid] = body
        sent = None if body is None else json.loads(body)
        self.trees[sid] = None if sent is None else sent["trees"]
        self.export_rules[sid] = exclude if sent is None else sent.get("exclude")
        data = self.archives[sid]
        for start in range(0, len(data), 65536):
            await write(data[start : start + 65536])

    async def stage_context(
        self, sid: str, data: AsyncIterable[bytes], size: int, *, folder_key: str | None = None
    ) -> dict[str, Any]:
        self._call("stage_context", (sid, size))
        self.folder_keys[sid] = folder_key
        body = b"".join([piece async for piece in data])
        assert len(body) == size
        done = real_stage(sid, body)
        self.staged[sid] = body
        return done


def real_stage(sid: str, body: bytes) -> dict[str, Any]:
    """The guest's own stage of an archive (`agent_guest.contexts.stage`) in a scratch directory: the double refuses
    what the guest refuses (REVIEW.md "a double that drifts" - review 1 of #1042 found a top-level `git.json` the
    double took and the guest refused), with the guest's code as `GuestRefused`."""
    root = Path(tempfile.mkdtemp(prefix="ctx-stage-"))
    try:
        return guest_contexts.stage(str(root), sid, io.BytesIO(body), now=0.0)
    except FilesError as error:
        raise GuestRefused("context_stage", 400, error.code) from None
    finally:
        shutil.rmtree(root, ignore_errors=True)


@dataclass
class HubContexts:
    """`/v1/device/contexts/...` and `/v1/device/pr-links` of the hub (ADR-072 sections 5 and 8), in memory."""

    hub: Any
    chunks: dict[tuple[str, int], str] = field(default_factory=dict)
    committed: dict[str, dict[str, Any]] = field(default_factory=dict)
    links: list[dict[str, Any]] = field(default_factory=list)
    refuse: dict[str, tuple[int, str]] = field(default_factory=dict)
    """Operation name (`put`, `commit`, `get`, `chunk`, `link`) -> refusal `(status, code)`."""
    refuse_detail: dict[str, dict[str, Any]] = field(default_factory=dict)
    """Operation name -> the `detail` of its refusal in `refuse` (for example `quota` of `quota_exceeded`)."""
    link_pointers: list[str] | None = None
    """A hub that refuses a registration with `request_invalid` at these pointers when it carries `sealed` (an older
    hub names `/sealed`, ADR-084 section 1)."""
    stored: dict[tuple[int, str], dict[str, Any]] = field(default_factory=dict)
    """The links as the hub keeps them, by epoch and tag (`GET /v1/device/pr-links/{wg}/{epoch}/{tag}`)."""
    before_ci_02: bool = False
    """A hub from before CI-02: a replay keeps the stored body, and the device read route does not exist (404)."""
    involved: dict[str, dict[str, Any]] = field(default_factory=dict)
    """`POST /v1/device/pr-involvement` (ADR-650) by operation: the first body is kept, a repeat with the same tag and
    role is replayed, `created` after `adopted` takes its place, another one is `409 id_conflict` (`refuse["involve"]`
    refuses before that)."""
    put_bodies: list[dict[str, Any]] = field(default_factory=list)
    """Every body of `PUT /v1/device/contexts/{object}/chunks/{index}`, in order."""
    core_repos: list[str] = field(default_factory=list)
    """`GET /v1/device/core-repos` (ADR-1137 section 6): the core repositories the hub names (`refuse["core"]` refuses
    the read)."""
    core_org: str | None = None
    """The core organization of that answer (None: none for this device)."""
    all_repositories: bool = False
    """That answer names `all_repositories: true` (switch `pull_records_all_repositories`); False: absent, as an older
    hub answers."""
    reached: list[str] = field(default_factory=list)
    """That answer's `reached` (ADR-1316 D-2): the repositories of `core_repos` the installation only reaches; empty:
    absent."""
    without_aliases: bool = False
    """A hub from before PR-LINK-SAME: it refuses a registration that carries `aliases` as the real hub refuses an
    unknown top-level field, `request_invalid` at the body's own pointer `""` (`agent_hub.http.handlers.pointers`)."""
    aliases_pointer: str = ""
    """The pointer of that refusal (`/aliases`, or another one the runner must not take for it)."""

    def _older(self, body: Any) -> tuple[int, dict[str, Any]] | None:
        if self.without_aliases and "aliases" in body:
            return 400, {"error": "request_invalid", "detail": {"pointers": [self.aliases_pointer]}}
        return None

    def install(self) -> HubContexts:
        original = self.hub.route

        def route(method: str, target: str, body: Any) -> tuple[int, dict[str, Any]]:
            path = urlsplit(target).path
            core = (method, path) == ("GET", involvement.CORE_TARGET)
            answer = self._core() if core else self.route(method, path, body)
            return answer if answer is not None else original(method, target, body)

        self.hub.route = route
        return self

    def _core(self) -> tuple[int, dict[str, Any]]:
        """`GET /v1/device/core-repos` (ADR-1137 section 6)."""
        refused = self._refused("core")
        if refused is not None:
            return refused
        listed: dict[str, Any] = {"org_id": self.core_org, "repositories": list(self.core_repos)}
        if self.all_repositories:
            listed["all_repositories"] = True
        if self.reached:
            listed["reached"] = list(self.reached)
        self.hub.check("api/device-core-repos.response.json", listed)
        return 200, listed

    def _refused(self, name: str) -> tuple[int, dict[str, Any]] | None:
        found = self.refuse.get(name)
        if found is None:
            return None
        detail = self.refuse_detail.get(name)
        return found[0], {"error": found[1]} if detail is None else {"error": found[1], "detail": detail}

    def _link(self, body: Any) -> tuple[int, dict[str, Any]]:
        self.hub.check("api/device-pr-links-post.request.json", body)
        refused = self._refused("link") or self._older(body)
        if refused is not None:
            return refused
        if self.link_pointers is not None and "sealed" in body:
            return 400, {"error": "request_invalid", "detail": {"pointers": self.link_pointers}}
        self.links.append(body)
        key = (body["epoch"], body["tag"])
        replayed = key in self.stored
        same = replayed and self.stored[key]["session_id"] == body["session_id"]
        if not replayed or (same and not self.before_ci_02):  # since CI-02 the registering session replaces the body
            self.stored[key] = dict(body)
        return 200, {"replayed": replayed}

    def _stored(self, parts: list[str]) -> tuple[int, dict[str, Any]]:
        found = None if self.before_ci_02 else self.stored.get((int(parts[5]), parts[6]))
        if found is None:
            return 404, {"error": "not_found"}
        answer = {
            "task_id": TASK,
            "session_id": found["session_id"],
            "linked_by": None,
            "sealed": found.get("sealed"),
            "created_at": utc_ms(self.hub.wall()),
            "outcome": None,
            "outcome_at": None,
        }
        self.hub.check("api/device-pr-link.response.json", answer)
        return 200, answer

    def _involve(self, body: Any) -> tuple[int, dict[str, Any]]:
        self.hub.check("api/device-pr-involvement-post.request.json", body)
        refused = self._refused("involve") or self._older(body)
        if refused is not None:
            return refused
        stored = self.involved.setdefault(body["operation_id"], body)
        if (stored["tag"], stored["role"], body["role"]) == (body["tag"], "adopted", "created"):
            stored = self.involved[body["operation_id"]] = body
        if stored is not body and (stored["tag"], stored["role"]) != (body["tag"], body["role"]):
            return 409, {"error": "id_conflict"}
        answer = {"replayed": stored is not body}
        self.hub.check("api/device-pr-involvement-post.response.json", answer)
        return 200, answer

    def route(self, method: str, path: str, body: Any) -> tuple[int, dict[str, Any]] | None:  # noqa: PLR0911
        parts = path.split("/")
        if method == "POST" and path in {"/v1/device/pr-links", "/v1/device/pr-involvement"}:
            return self._link(body) if path.endswith("pr-links") else self._involve(body)
        if parts[:4] == ["", "v1", "device", "pr-links"] and len(parts) == 7 and method == "GET":
            return self._stored(parts)
        if parts[:4] != ["", "v1", "device", "contexts"] or len(parts) < 5:
            return None
        object_id = parts[4]
        if len(parts) == 7 and parts[5] == "chunks" and method == "PUT":
            self.hub.check("api/device-context-chunk-put.request.json", body)
            self.put_bodies.append(dict(body))
            refused = self._refused("put")
            if refused is not None:
                return refused
            self.chunks[(object_id, int(parts[6]))] = body["ct"]
            return 200, {"replayed": False}
        if len(parts) == 6 and parts[5] == "commit" and method == "POST":
            self.hub.check("api/device-context-commit.request.json", body)
            refused = self._refused("commit")
            if refused is not None:
                return refused
            now = utc_ms(self.hub.wall())
            self.committed[object_id] = {**body, "created_at": now, "completed_at": now}
            answer = {"completed_at": now, "replayed": False}
            self.hub.check("api/device-context-commit.response.json", answer)
            return 200, answer
        if len(parts) == 5 and method == "GET":
            refused = self._refused("get")
            if refused is not None:
                return refused
            if object_id not in self.committed:
                return 404, {"error": "not_found"}
            self.hub.check("api/device-context-get.response.json", self.committed[object_id])
            return 200, dict(self.committed[object_id])
        if len(parts) == 7 and parts[5] == "chunks" and method == "GET":
            refused = self._refused("chunk")
            if refused is not None:
                return refused
            found = self.chunks.get((object_id, int(parts[6])))
            return (404, {"error": "not_found"}) if found is None else (200, {"ct": found})
        return None


@dataclass
class FlakyHub:
    """The signed hub client; `errors` are raised by the next requests (one each) before they reach the hub, and
    `answers` (target -> list of answers, one per request) stand in for the hub's answer to a target."""

    inner: Any
    errors: list[BaseException] = field(default_factory=list)
    targets: list[tuple[str, str]] = field(default_factory=list)
    answers: dict[str, list[dict[str, object]]] = field(default_factory=dict)
    target_errors: dict[str, list[BaseException]] = field(default_factory=dict)
    """Target -> errors raised by its next requests (one each). The read of the core repositories that opens an
    involvement round (`involvement.CORE_TARGET`, ADR-1137 section 6) fails only through these, never through
    `errors`, which stay the failures of the registrations themselves."""

    async def request(self, method: str, target: str, body: object | None = None) -> dict[str, object]:
        self.targets.append((method, target))
        own = self.target_errors.get(target)
        if own:
            raise own.pop(0)
        if self.errors and target != involvement.CORE_TARGET:
            raise self.errors.pop(0)
        queued = self.answers.get(target)
        if queued:
            return queued.pop(0)
        answer: dict[str, object] = await self.inner.request(method, target, body)
        return answer


def transport_error() -> HubTransportError:
    return HubTransportError("hub_unreachable")


def install_contexts(env: Env, found: Kit, **settings: Any) -> ContextEnv:
    """A `ContextEnv` over the kit's session environment and the rig's hub, installed on the daemon context."""
    root = Path(tempfile.mkdtemp(prefix="ctx-test-"))
    atexit.register(shutil.rmtree, root, True)
    (root / "tmp").mkdir()
    built = ContextEnv(
        sessions=found.session_env,
        hub=FlakyHub(env.sync.client),
        signing_key=device_keys().signing_key(),
        cache=Cache(root / "contexts"),
        scratch=root / "tmp",
        sleep=env.clock.sleep,
        clock=env.clock,
        **settings,
    )
    return install(env.context, built)


@dataclass
class CKit:
    pk: PKit
    contexts: ContextEnv
    store: HubContexts

    @property
    def guest(self) -> ContextGuest:
        guest = self.pk.guest
        assert isinstance(guest, ContextGuest)
        return guest

    @property
    def hub(self) -> FlakyHub:
        hub = self.contexts.hub
        assert isinstance(hub, FlakyHub)
        return hub

    @property
    def lines(self) -> list[str]:
        return self.pk.lines

    async def audits(self, action: str) -> list[dict[str, Any]]:
        return [item for item in await self.pk.env.audits() if item["action"] == action]


async def ckit(env: Env, **settings: Any) -> CKit:
    pk = await setup(env, guest=ContextGuest())
    existing = getattr(env.context, "context_env", None)
    contexts = existing if existing is not None and not settings else install_contexts(env, pk.kit, **settings)
    return CKit(pk=pk, contexts=contexts, store=HubContexts(env.hub).install())


async def accept(env: Env, sid: str, count: int = 1) -> None:
    """`count` prompts accepted for the session on this device: it worked (HOT-24)."""
    async with env.pool.connection() as conn:
        for _ in range(count):
            await conn.execute(
                "INSERT INTO runner.prompt_delivery (event_id, session_id, state) VALUES (%s, %s, 'accepted')",
                (str(uuid.uuid4()), sid),
            )
