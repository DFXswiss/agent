"""Production wiring of the dedicated Macs (ADR-325; 17-dedicated-mac.md).

`macs_for(context)` builds the daemon's `Macs` once (None before enrollment). The stock lives in the runner store, so
a device without boxes simply answers `workvm_unavailable`. The runner's SSH key and the pinned host keys are in
`<home>/mac/`; the erasers are the MDM erase over the operator's MDM connector (`MAC_MDM_COMMAND`) and the DFU
restore from this controller (`build_erasers`). Events are written like
the work VM's (`session_event` of the session that the Mac belongs to); long outputs are kept as encrypted logs
(`agent_runner.contexts.logs`), like a work VM job's.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from agent_runner.billing import state as billing_state
from agent_runner.mac.box import BoxShell, SshControl, run_command, spawn_process
from agent_runner.mac.erase import Eraser
from agent_runner.mac.manager import Deps, Macs, Settings
from agent_runner.mac.mdm import CommandMdm, MdmEraser, StoreState
from agent_runner.mac.records import Box, Mac
from agent_runner.mac.restore import DfuRestore, spawn_quiet
from agent_runner.mac.screen import MacScreen
from agent_runner.sessions.events import session_event
from agent_runner.sessions.records import LocalSession
from agent_runner.workvm.jobs import Shell
from agent_runner.workvm.manager import Identity
from agent_runner.workvm.testrun import read_output

ATTRIBUTE = "_macs"
MIB = 1024 * 1024


def existing(context: Any) -> Macs | None:
    found = getattr(context, ATTRIBUTE, None)
    return found if isinstance(found, Macs) else None


def install(context: Any, macs: Macs) -> Macs:
    setattr(context, ATTRIBUTE, macs)
    return macs


def directory(config: Any) -> Path:
    """The runner's SSH key and the pinned host keys of the boxes."""
    return Path(config.home) / "mac"


def build_erasers(config: Any, db: Any, now: Any, sleep: Any) -> dict[str, Eraser]:
    """The erasers of both methods: the MDM erase over the operator's MDM connector (`MAC_MDM_COMMAND`, the adapter
    `mdm.CommandMdm`), and the DFU restore from this controller, which an MDM - when there is one - follows up."""
    mdm = MdmEraser(CommandMdm(config.mac_mdm_command), StoreState(db), now)
    follow = mdm if config.mac_mdm_command is not None else None
    return {"mdm": mdm, "restore": DfuRestore(run_command, spawn_quiet, now, sleep, follow=follow)}


def _logger(context: Any) -> Any:
    def line(text: str) -> None:
        context.log.write(text + "\n")
        context.log.flush()

    return line


class Capturer:
    """Stores the output of a job on a Mac as an encrypted log (`agent_runner.contexts.logs.store_log`)."""

    def __init__(self, context: Any) -> None:
        self.context = context

    async def __call__(
        self, _mac: Mac, shell: Shell, identity: Identity, job_id: str, output_bytes: int
    ) -> dict[str, Any] | None:
        from agent_runner.contexts.env import contexts_for  # noqa: PLC0415 - the context area imports the sessions
        from agent_runner.contexts.logs import Owner, store_log  # noqa: PLC0415

        env = contexts_for(self.context)
        if env is None:
            return None
        owner = Owner(identity.org_id, identity.wg_id, identity.task_id, identity.session_id)
        pieces = read_output(shell, job_id, total=output_bytes, keep=int(self.context.config.log_max_mib) * MIB)
        return await store_log(env, owner, ref=job_id, total=output_bytes, pieces=pieces)


def macs_for(context: Any) -> Macs | None:
    """The daemon's dedicated Macs; None before enrollment."""
    found = existing(context)
    if found is not None:
        return found
    from agent_runner.sessions.service import service_for  # noqa: PLC0415 - the service imports the extension points

    service = service_for(context)
    if service is None:
        return None
    config = context.config
    control = SshControl(directory(config))
    wall = service.env.wall

    def shell_for(box: Box) -> BoxShell:
        return control.shell(box)

    def screen_for(box: Box) -> MacScreen:
        shell = control.shell(box)
        return MacScreen(shell, shell.argv, spawn_process)

    async def emit(identity: Identity, kind: str, body: Mapping[str, Any]) -> None:
        local = LocalSession(
            id=identity.session_id,
            task_id=identity.task_id,
            org_id=identity.org_id,
            wg_id=identity.wg_id,
            vm_id=None,
            parent_id=None,
            depth=0,
            state="working",
            claude_session_id=None,
            model_access=None,
            model_id=None,
            owner_id=None,
            created_at=datetime.fromtimestamp(0, UTC),
            ready_at=None,
            ended_at=None,
        )
        async with service.env.transaction() as conn:
            await session_event(conn, service.env.outbox, local, kind=kind, body=body, ts=service.env.at())

    def now() -> datetime:
        return datetime.fromtimestamp(wall(), UTC)

    deps = Deps(
        db=service.env.db,
        settings=Settings(
            idle_seconds=config.mac_idle_seconds,
            queue_seconds=config.mac_queue_seconds,
            lost_seconds=config.mac_lost_seconds,
        ),
        now=now,
        control=control,
        shell_for=shell_for,
        erasers=build_erasers(config, service.env.db, now, context.host.sleep),
        log=_logger(context),
        emit=emit,
        sleep=context.host.sleep,
        scratch=config.home / "tmp",
        exhausted=lambda org_id: (
            service.env.device_kind == "platform" and billing_state.exhausted(service.env.desired, org_id)
        ),
        capture=Capturer(context),
        screen_for=screen_for,
    )
    return install(context, Macs(deps))
