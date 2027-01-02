"""Test kit of the RUN-04 suites: a fake guest, fake VMs and a `SessionEnv` over the RUN-03 rig.

- `FakeGuest` answers the control calls the session area makes (health, sessions, credential, control, journal
  long poll, ack) and records them; `emit(...)` appends journal records like the guest's control process does.
  Failures are injected per operation (`fail`).
- `FakeVms` stands in for `VmManager`: `ensure_vm` takes exactly the VM the order names (rule E-110) - its `runner.vm`
  row, else a new one under the ordered ID (golden `g1`, Claude Code 2.1.330) -, books it for the session, records the
  call (`calls`) or raises the configured `RunnerError`; like the manager it refuses an order without a VM, a VM that
  is gone, another workgroup's and one set aside after a failed restart (`runner.vm_broken`, HOT-34). `live` is the
  workgroup's VM for a test that writes its rows itself.
- `named_for` is the VM the kit's hub names for every session of a workgroup, unless a test names another one.
- `Kit` (from `kit(env)`) runs the RUN-03 reconcile steps 1-3 once against the rig's hub, so the verified logs and
  the workgroup and org keys of org `a` are in the store, and builds a `SessionEnv` with the rig's real sync runtime
  (outbox, sealer, pusher against the contract-checking fake hub).
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from types import TracebackType
from typing import Any

import agent_guest
from agent_hub.contexts.device_state import EXCLUDE
from agent_runner.crypto.encoding import parse_json
from agent_runner.crypto.event import open_event
from agent_runner.encoding import b64u_decode
from agent_runner.errors import RunnerError
from agent_runner.guestlink.client import Health, JournalPage, JournalRecord, SessionState
from agent_runner.guestlink.errors import GuestError
from agent_runner.model.orders import API, Order
from agent_runner.model.selection import BUILTIN, load_catalog
from agent_runner.orgs.book import book_for
from agent_runner.reconcile import logs, state, wraps
from agent_runner.reconcile.engine import Engine
from agent_runner.registry import ReconcileStep
from agent_runner.sessions.desired import Desired
from agent_runner.sessions.env import SessionEnv
from agent_runner.sessions.extensions import InitialPrompt
from agent_runner.sessions.records import LocalSession
from agent_runner.sync.outbox import open_plain as opened
from agent_runner.vm import records as vm_records
from agent_runner.vm.named import MISSING, NamedVm
from agent_runner.vm.records import VmRow

from ..named_vms import SIZE, vm_wire
from ..reconcile.rig import DEVICE, Env, pid, scope_key

KEY = "test-platform-key-SECRETMARKER-0123456789abcdef"
PLATFORM_ONLY = object()
"""`kit(key=...)` default: the platform key on a platform device, none on an org device."""
GOLDEN = "g1"
CLAUDE = "2.1.330"
GUEST_VERSION = agent_guest.__version__
"""The guest of the test golden is the current one (ADR-088: `subagents.guest_features`)."""
NOW = datetime(2026, 11, 21, 12, 0, tzinfo=UTC)
ORG = pid("a/org")
WG = pid("a/wg/default")
WG_OTHER = pid("a/wg/one")
OWNER = pid("alice")
TASK = "01930004-0000-7000-8000-000000000001"


def session_id(n: int = 1) -> str:
    return f"01930005-0000-7000-8000-{n:012d}"


PLATFORM = Order(1, "platform")
"""The access order of a session of the kit unless a test names another one: DFX platform access, which the kit's
platform device serves with its key (ADR-818 section 5: a session without an order gets no model access)."""
OWN_ORDERS = {"subscription": Order(1, "subscription", "own"), "api_key": Order(1, "api_key", "own")}
"""The order of a session whose test names an explicit preference of the owner and no order: the hub orders exactly
that kind for such a preference (ADR-818 section 2: `api_key` and `platform` only themselves; the own subscription
for `subscription`), so the kit does."""
DECIDING = {"api": API, "shared": [], "duplicates": []}
"""`subscriptions` of the device state of a hub that decides the model access."""


EXCLUDING = {"exclude": dict(EXCLUDE)}
"""`contexts` of the device state as far as the runner needs it for a checkpoint: the hub's rule of what it leaves out
(ADR-072 addendum 2026-12-12), without `api` (so no chunk declares its `size`, `checkpoint.declares_size`)."""


def deciding(state: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """`state` as the device state of a hub that decides the model access (`subscriptions.api` 6) and what a checkpoint
    leaves out (`contexts.exclude`), unless it names `subscriptions` or `contexts` itself."""
    return {"subscriptions": dict(DECIDING), "contexts": dict(EXCLUDING), **(state or {})}


def named_for(wg_id: str) -> NamedVm:
    """The VM the kit's hub names for the sessions of a workgroup: one of its own, made when the device lacks it."""
    return NamedVm("vm-00000001" if wg_id == WG else "vm-00000002", SIZE)


OTHER_VM = NamedVm("vm-0000000b", SIZE)
"""Another new VM the hub names for a session of the default workgroup."""
VM_MISSING = {
    "step": "vm",
    "decision_missing": "sessions.vm",
    "cause": "The hub named no VM for this session (decision_missing sessions.vm).",
}
"""What a session refused without a named VM tells the hub and its chat."""


def desired(n: int = 1, **overrides: Any) -> Desired:
    fields: dict[str, Any] = {
        "session_id": session_id(n),
        "task_id": TASK,
        "org_id": ORG,
        "wg_id": WG,
        "state": "requested",
        "parent_session_id": None,
        "depth": 0,
        "owner_id": OWNER,
        "model_access_pref": "auto",
        "model_id_pref": None,
    }
    fields.update(overrides)
    fields.setdefault("vm", named_for(fields["wg_id"]))  # the hub's decision (rule E-110); `vm=None`: it named none
    # the order the hub of the kit sends for the session, unless the test names one (or none: `access=None`)
    fields.setdefault("access", OWN_ORDERS.get(fields["model_access_pref"], PLATFORM))
    return Desired(**fields)


def order_wire(order: Order) -> dict[str, Any]:
    """An access order as the hub sends it (`contracts/common.json#/$defs/access_order`; no wait, no former access)."""
    found: dict[str, Any] = {
        "seq": order.seq,
        "kind": order.kind,
        "wait": None,
        "cause": {"trigger": "start", "reason": order.reason},
    }
    if order.source is not None:
        found["source"] = order.source
    if order.subscription_id is not None:
        found["subscription_id"] = order.subscription_id
    if order.file is not None:
        found["file"] = order.file
    return found


def wire(item: Desired) -> dict[str, Any]:
    """The desired session as `GET /v1/device/state` lists it (`resume_from` only when set; `model_required` only when
    true: the hub names the task's model so, ADR-641 section 2, and an older hub never sends the field; `access` as
    the hub sends an order, left out without one; the binding as `binding` only when the session is bound,
    ADR-791; `agent_program` only for a pinned task, ADR-1027; `guest_change` only for a session whose VM must hold
    one)."""
    found = {
        key: value
        for key, value in item.__dict__.items()
        if (key != "model_required" or value)
        and (key not in ("resume_from", "access", "agent_program", "guest_change") or value is not None)
        and key not in ("bound_family", "bound_model_id", "program", "vm")
    }
    found["vm_cpus"] = 4  # what the hub still sends for older runners
    if item.vm is not None:
        found["vm"] = vm_wire(item.vm)
    if item.access is not None:
        found["access"] = order_wire(item.access)
    if item.program is not None:
        # the hub's decision for a further program (rule E-76)
        found["program"] = {
            "model_id": item.program.model_id,
            "models_allowed": item.program.models(),
            **item.program.tools(),
        }
    if item.bound_family is not None:
        found["binding"] = {"family": item.bound_family, "model_id": item.bound_model_id}
    # the hub names the class of the device with every session (ADR-1085 D15, required by the contract); the runner
    # sizes the VM by its own device's class
    found["vm_class"] = "M6"
    return found


@dataclass
class FakeGuest:
    org_id: str | None = ORG
    wg_id: str | None = WG
    state: str = "assigned"
    calls: list[tuple[str, Any]] = field(default_factory=list)
    fail: dict[str, BaseException] = field(default_factory=dict)
    create_answer: dict[str, Any] = field(default_factory=lambda: {"state": "sandbox_ready"})
    records: list[JournalRecord] = field(default_factory=list)
    acked: int = 0
    head_offset: int = 0
    poll_wait: float = 0.01
    on_credential: Callable[[str], None] | None = None
    closed: int = 0
    cpu_usec: dict[str, int] | None = None
    """The CPU time per session `GET /v1/metrics` reports (HOT-42); None: the guest does not answer it."""

    async def __aenter__(self) -> FakeGuest:
        return self

    async def __aexit__(
        self, kind: type[BaseException] | None, exc: BaseException | None, traceback: TracebackType | None
    ) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        self.closed += 1

    def _call(self, name: str, value: Any = None) -> None:
        self.calls.append((name, value))
        failure = self.fail.get(name)
        if failure is not None:
            raise failure

    def names(self) -> list[str]:
        return [name for name, _ in self.calls]

    async def health(self, *, timeout: float | None = None) -> Health:
        self._call("health")
        return Health(
            state=self.state,
            guest_version="0.1.0",
            claude_version=CLAUDE,
            landlock_abi=4,
            boot_id="b",
            org_id=self.org_id,
            wg_id=self.wg_id,
            sessions=(SessionState("x", "working"),),
        )

    async def create_session(self, request: Mapping[str, Any]) -> dict[str, Any]:
        self._call("create_session", dict(request))
        return dict(self.create_answer)

    async def put_credential(self, sid: str, credential: Mapping[str, Any]) -> None:
        self._call("put_credential", (sid, dict(credential)))
        if self.on_credential is not None:
            self.on_credential(sid)

    async def control(self, sid: str, action: str) -> None:
        self._call("control", (sid, action))

    async def metrics(self) -> dict[str, Any]:
        """`GET /v1/metrics` with the sessions of `cpu_usec`."""
        if self.cpu_usec is None:
            raise guest_unreachable()
        vm: dict[str, Any] = dict.fromkeys(("cpu_usage_usec", "uptime_seconds"), 1)
        vm |= {"mem_used_bytes": 2 * 1024**3, "mem_total_bytes": 8 * 1024**3, "load1": 0.4}
        vm |= {"disk_used_bytes": 10 * 1024**3, "disk_total_bytes": 40 * 1024**3}
        vm |= {"net_rx_bytes": 0, "net_tx_bytes": 0}
        sessions = []
        for sid, used in self.cpu_usec.items():
            counts = dict.fromkeys(("tasks_current", "io_read_bytes", "io_write_bytes", "workspace_bytes"), 1)
            counts["cpu_usage_usec"] = used
            sessions.append({"session_id": sid, "state": "agent_starting", "mem_current_bytes": 1, **counts})
        return {"vm": vm, "sessions": sessions}

    def emit(self, sid: str | None, kind: str, body: Mapping[str, Any], ts: str = "2026-11-21T12:00:01.000Z") -> int:
        seq = (self.records[-1].seq if self.records else 0) + 1
        self.records.append(JournalRecord(seq=seq, ts=ts, session_id=sid, kind=kind, body=dict(body)))
        return seq

    async def journal(self, after: int, *, limit: int = 200, wait: int = 25) -> JournalPage:
        self._call("journal", after)
        found = [record for record in self.records if record.seq > after][:limit]
        if not found:
            await asyncio.sleep(self.poll_wait)
        head = (self.records[-1].seq if self.records else 0) - self.head_offset
        return JournalPage(records=tuple(found), head=head)

    async def ack(self, through: int) -> None:
        self._call("ack", through)
        self.acked = through


@dataclass
class FakeVms:
    db: Any
    guest: FakeGuest
    error: RunnerError | Exception | None = None
    client_error: RunnerError | None = None
    created: int = 0
    touched: list[str] = field(default_factory=list)
    on_ensure: Callable[[], None] | None = None
    calls: list[dict[str, Any]] = field(default_factory=list)
    tasks: list[str | None] = field(default_factory=list)
    """The task each order named for the VM start queue (VM-QUEUE)."""
    arrivals: list[str] = field(default_factory=list)
    """The sessions whose resume ended (`arrived`)."""

    async def ensure_vm(
        self,
        org_id: str,
        wg_id: str,
        *,
        vm: NamedVm | None,
        session_id: str,
        task_id: str | None = None,
        dedicated: str | None = None,
        book: bool = True,
    ) -> VmRow:
        call: dict[str, Any] = {"session_id": session_id, "vm": None if vm is None else vm.id}
        if dedicated is not None:
            call["dedicated"] = dedicated  # a session of a test workgroup (ADR-112)
        if not book:
            call["book"] = False  # a resume: the session row keeps its VM until the guest took the request
        self.calls.append(call)
        self.tasks.append(task_id)
        if self.on_ensure is not None:
            self.on_ensure()
        if self.error is not None:
            raise self.error
        if vm is None:
            raise RunnerError("vm_start_failed", MISSING)
        row = await vm_records.get(self.db, vm.id)
        if (row is None and vm.create is None) or (row is not None and row.state == "deleted"):
            raise RunnerError("vm_start_failed", "instance_missing")
        if row is None:
            row = await self._insert(org_id, wg_id, vm.id)
        elif row.wg_id != wg_id:
            raise RunnerError("vm_start_failed", "vm_foreign")
        elif await vm_records.is_broken(self.db, row.id):
            raise RunnerError("vm_set_aside", "named")
        row = await vm_records.update(self.db, row.id, state="running")
        if book:
            await vm_records.assign_session(self.db, session_id, row.id)
        return row

    def arrived(self, session_id: str) -> None:
        self.arrivals.append(session_id)

    async def live(self, org_id: str = ORG, wg_id: str = WG) -> VmRow:
        """The workgroup's VM, running: its first row, else the one the kit's hub names."""
        rows = await vm_records.of_workgroup(self.db, wg_id)
        if rows:
            return await vm_records.update(self.db, rows[0].id, state="running")
        return await self._insert(org_id, wg_id, named_for(wg_id).id)

    async def _insert(self, org_id: str, wg_id: str, vm_id: str) -> VmRow:
        self.created += 1
        return await vm_records.insert(
            self.db,
            vm_id=vm_id,
            lima_name=f"wp-test-arp-{vm_id.removeprefix('vm-')}",
            golden_version=GOLDEN,
            state="running",
            token_sha256="0" * 64,
            cpus=SIZE.cpus,
            memory_mib=SIZE.memory_mib,
            created_at=NOW,
            org_id=org_id,
            wg_id=wg_id,
        )

    async def client(self, row: VmRow) -> Any:
        if self.client_error is not None:
            raise self.client_error
        return self.guest

    async def touch(self, vm_id: str) -> None:
        self.touched.append(vm_id)

    async def wait_reconciled(self) -> None:
        return None

    def handles_unhealthy(self, vm_id: str) -> bool:
        return False


async def add_golden(env: Env, version: str = GOLDEN, claude: str = CLAUDE, guest: str = GUEST_VERSION) -> None:
    async with env.pool.connection() as conn:
        await conn.execute(
            "INSERT INTO runner.golden (version, lima_name, claude_version, guest_version, image_digest, built_at,"
            " state) VALUES (%s, %s, %s, %s, 'sha256:x', %s, 'ready') ON CONFLICT DO NOTHING",
            (version, f"wp-test-golden-{version}", claude, guest, NOW),
        )


async def verify_world(env: Env) -> None:
    """Reconcile steps 1-3: verified logs, wraps (keys) of the rig's world."""
    engine = Engine(
        env.context,
        [
            ReconcileStep(10, "state", state.fetch_state),
            ReconcileStep(20, "logs", logs.sync_logs),
            ReconcileStep(30, "wraps", wraps.step),
        ],
    )
    run = await engine.run_once()
    assert run is not None
    assert run.halted is None, env.log()


@dataclass
class Kit:
    env: Env
    guest: FakeGuest
    vms: FakeVms
    session_env: SessionEnv
    lines: list[str]
    first_prompts: list[str] = field(default_factory=list)

    async def outbox(self) -> list[tuple[str, dict[str, Any]]]:
        """`(item_kind, body)` of every local outbox item, opened with the storage key (an event draft's body with its
        task's key as well, `taskseal`)."""
        rows = await self.env.rows("SELECT origin_seq, item_kind, body_ct FROM runner.outbox ORDER BY origin_seq")
        return [(kind, opened(self.env.sync.storage_key, seq, kind, bytes(blob))) for seq, kind, blob in rows]

    async def transitions(self, sid: str | None = None) -> list[tuple[str, str | None]]:
        found = [(b["state"], b["reason"]) for k, b in await self.outbox() if k == "session_transition"]
        if sid is None:
            return found
        return [
            (b["state"], b["reason"])
            for k, b in await self.outbox()
            if k == "session_transition" and b["session_id"] == sid
        ]

    async def of_kind(self, kind: str) -> list[dict[str, Any]]:
        return [body for k, body in await self.outbox() if k == kind]

    async def stored(self, sid: str) -> LocalSession:
        from agent_runner.sessions import records  # noqa: PLC0415

        async with self.env.pool.connection() as conn:
            found = await records.get(conn, sid)
        assert found is not None
        return found

    async def pushed_events(self) -> list[tuple[dict[str, Any], dict[str, Any]]]:
        """Push the outbox to the hub, then `(header, body)` of every event the hub stored, decrypted."""
        await self.env.sync.pusher.drain()
        found = []
        for item in self.env.hub.items():
            if item["item_kind"] != "event":
                continue
            event = item["body"]["event"]
            header = event["header"]
            key = scope_key(header["scope"], header["scope_id"], header["epoch"])
            device_sig = b64u_decode(_device_sig_public())
            opened = parse_json(open_event(key, event, device_sig))
            assert isinstance(opened, dict)
            found.append((header, opened))
        return found


def _device_sig_public() -> str:
    from ..reconcile.rig import device_keys  # noqa: PLC0415

    return device_keys().sig_public


async def kit(
    env: Env,
    *,
    device_kind: str = "platform",
    key: str | object | None = PLATFORM_ONLY,
    guest: FakeGuest | None = None,
    prompt: InitialPrompt | None = None,
    desired_state: Mapping[str, Any] | None = None,
    refresh: Callable[[], Any] | None = None,
) -> Kit:
    await verify_world(env)
    await add_golden(env)
    # the platform key of a platform device; an org device has none unless a test gives it one (its DFX key)
    platform_key = (KEY if device_kind == "platform" else None) if key is PLATFORM_ONLY else key
    assert platform_key is None or isinstance(platform_key, str)
    guest = guest or FakeGuest()
    vms = FakeVms(db=env.pool, guest=guest)
    lines: list[str] = []
    asked: list[str] = []

    async def first_prompt(_context: Any, session: LocalSession) -> InitialPrompt | None:
        asked.append(session.id)
        return prompt

    async def refresh_profiles() -> None:
        if refresh is not None:
            await refresh()

    session_env = SessionEnv(
        db=env.pool,
        outbox=env.sync,
        vms=vms,
        book=book_for(env.context),
        device_id=pid(DEVICE),
        device_kind=device_kind,
        catalog=load_catalog(None),
        strategies=BUILTIN,
        storage_key=env.sync.storage_key,
        platform_key=lambda *_: platform_key,
        upstream_openrouter="https://openrouter.ai/api",
        context=env.context,
        notify=env.sync.pusher.notify,
        first_prompt=first_prompt,
        refresh_profiles=refresh_profiles,
        log=lines.append,
        clock=env.clock,
        wall=NOW.timestamp,
        # the hub of the kit decides the model access of every session (ADR-818), unless a test says otherwise
        desired=deciding(desired_state),
    )
    return Kit(env=env, guest=guest, vms=vms, session_env=session_env, lines=lines, first_prompts=asked)


def guest_unreachable() -> GuestError:
    from agent_runner.guestlink.errors import GuestUnreachable  # noqa: PLC0415

    return GuestUnreachable("x")


def new_id() -> str:
    return str(uuid.uuid4())
