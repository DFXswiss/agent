"""Daemon task `ci` (spec 16 section 18.1): the CI area's socket for the CI controller, and the merge gate per
repository (section 18.5).

The area is switched on per device by the file `<HOME>/ci/area.json` (`agent-ci install` of the operator writes
`socket`, `gid`, `spool` and `images`, spec 16 section 18.7):

```json
{"socket": "/var/agent-ci/run/ci.sock", "gid": 601, "spool": "/var/agent-ci/spool",
 "images": "/var/agent-ci/images", "merge_gate": ["example-org/example-repo"]}
```

- `socket`, `gid`: the socket the controller reaches and the group of the controller's account;
- `spool`: the directory of the controller's head archives (optional; without it the area runs no checks);
- `images`: the directory where the area puts the image archive of a build (optional; without it the area runs no
  builds, ADR-865; `agent-ci install` writes it next to `spool`);
- `merge_gate`: the repositories whose `github.merge` needs green checks (`gated`, optional, default none). The gate
  is switched on per repository by the operator by hand (install never writes it) only once the checks carry it
  (stage R3); until then one review is enough and green checks are not required (rule of the owner).

The account whose statuses the gate counts is not a setting: the controller names its app to the area (op `app`,
`Area.app_login`), and the task keeps the area on the daemon's context (`AREA_ATTRIBUTE`) for the merge gate.

On an enrolled device the area also reads the hub's pull-request links of its workgroups (`pulls_for`, `ci.links`), so
pull requests other devices' sessions created are attributed too (spec 16 section 18.6), and writes the controller's
reports as events `ci.check` of the owner's session through the device's outbox (`emit`, ADR-691).

Without the file, on a device without work VMs or before enrollment the task ends at once; a file that does not fit is
a log line and the task ends too. The socket lives while the daemon runs, in a thread beside the daemon's main loop
(`ci.beside`), so a busy loop does not keep the controller from its answers about Review 1 and the hub's starts; at
shutdown the server closes and the area leaves its checks, their VMs and their jobs to the next start, which takes them
up before it serves the socket (`Area.close`, `Area.take_up`); a check that could not be kept is ended and its VM
deleted.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from agent_runner.ci.area import REPORT_KIND, Area, Owner, bearer
from agent_runner.ci.beside import answers, serve
from agent_runner.ci.links import HubPulls
from agent_runner.ci.placed import Placer, keys_of
from agent_runner.ci.reports import HubReports
from agent_runner.ci.repos import repo_name
from agent_runner.ci.starts import HubStarts
from agent_runner.github import budgets as github_budgets
from agent_runner.operations import creations
from agent_runner.registry import TaskSpec
from agent_runner.sessions.events import session_event
from agent_runner.workvm.service import browsers_of, kept_files, workvms_for

AREA_FILE = Path("ci") / "area.json"
Emit = Callable[[Owner, str, Mapping[str, Any]], Awaitable[None]]
Releases = Callable[[Owner, tuple[str, int], str], Awaitable[str | None]]
AREA_ATTRIBUTE = "ci_area"
"""The daemon context's attribute that holds the running `Area` (None while the task does not serve it)."""


@dataclass(frozen=True)
class AreaSettings:
    socket: Path
    gid: int
    spool: Path | None = None
    merge_gate: tuple[str, ...] = ()
    images: Path | None = None


def _read(home: Path) -> dict[str, Any] | None:
    try:
        data = json.loads((home / AREA_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _gate(value: object) -> tuple[str, ...] | None:
    if value is None:
        return ()
    if not isinstance(value, list):
        return None
    names = [repo_name(item) for item in value]
    return None if any(name is None for name in names) else tuple(str(name).lower() for name in names)


def settings(home: Path) -> AreaSettings | None:
    """The settings of `<home>/ci/area.json`, None when it is missing or does not fit."""
    data = _read(home)
    if data is None:
        return None
    socket, gid, spool, images = data.get("socket"), data.get("gid"), data.get("spool"), data.get("images")
    if not isinstance(socket, str) or not socket.startswith("/") or "\x00" in socket:
        return None
    if not isinstance(gid, int) or isinstance(gid, bool) or gid < 0:
        return None
    if any(value is not None and not _absolute(value) for value in (spool, images)):
        return None
    gate = _gate(data.get("merge_gate"))
    if gate is None:
        return None
    return AreaSettings(
        Path(socket),
        gid,
        None if spool is None else Path(spool),
        gate,
        None if images is None else Path(images),
    )


def _absolute(value: object) -> bool:
    """An absolute path without a NUL character."""
    return isinstance(value, str) and value.startswith("/") and "\x00" not in value


def gated(home: Path, repo: str) -> bool:
    """`github.merge` of `repo` needs green checks (`merge_gate` of `area.json`); a missing or unfit file: off."""
    found = settings(home)
    return found is not None and repo.lower() in found.merge_gate


def checks_login(context: Any) -> str | None:
    """The account whose statuses the merge gate counts: `<slug>[bot]` of the app the controller named to the running
    area (`Area.app_login`), None while no area runs or the controller has named none."""
    login = getattr(getattr(context, AREA_ATTRIBUTE, None), "app_login", None)
    return login if isinstance(login, str) else None


def _line(context: Any, text: str) -> None:
    context.log.write(text + "\n")
    context.log.flush()


def pulls_for(context: Any, env: Any) -> HubPulls | None:
    """The hub's pull-request links of the device's workgroups (`ci.links`, spec 16 section 18.6); None while the
    device is not enrolled (then only this device's records count)."""
    from agent_runner.contexts.env import contexts_for  # noqa: PLC0415 - the context area imports the session service

    contexts = contexts_for(context)
    if contexts is None:
        return None
    return HubPulls(contexts.hub, env.db, env.storage_key, env.book, lambda text: _line(context, text))


def placer_for(context: Any, env: Any) -> Placer | None:
    """The hub's placement of a check on another device with room (ML-20, `ci.placed`); None while the device is not
    enrolled (then every check runs here)."""
    from agent_runner.contexts.env import contexts_for  # noqa: PLC0415 - the context area imports the session service

    contexts = contexts_for(context)
    if contexts is None:
        return None
    return Placer(contexts.hub, keys_of(env.db, env.storage_key), lambda text: _line(context, text))


def starts_for(context: Any) -> HubStarts | None:
    """The hub's starts of checks of the device's organizations (`ci.starts`,
    docs/platform/pull-request-records.md "The comments end"); None while the device is not enrolled."""
    from agent_runner.contexts.env import contexts_for  # noqa: PLC0415 - the context area imports the session service

    contexts = contexts_for(context)
    if contexts is None:
        return None
    return HubStarts(contexts.hub, lambda text: _line(context, text))


def reports_for(context: Any) -> HubReports | None:
    """The hub's record of what the controller reported on a commit (`ci.reports`, ADR-4550); None while the device is
    not enrolled."""
    from agent_runner.contexts.env import contexts_for  # noqa: PLC0415 - the context area imports the session service

    contexts = contexts_for(context)
    if contexts is None:
        return None
    return HubReports(contexts.hub, lambda text: _line(context, text))


def releases_for(context: Any) -> Releases | None:
    """Registers the release pull requests the controller opened at the hub (`contexts.involvement.release`,
    ADR-4675); None while the device is not enrolled."""
    from agent_runner.contexts import involvement  # noqa: PLC0415 - the context area imports the session service
    from agent_runner.contexts.env import contexts_for  # noqa: PLC0415

    contexts = contexts_for(context)
    if contexts is None:
        return None

    async def register(owner: Owner, pull: tuple[str, int], head: str) -> str | None:
        return await involvement.release(contexts, owner.body(), pull, head)

    return register


def emitter(env: Any) -> Emit:
    """Writes an event `ci.check` of the owner's session, `ref` the run (ADR-691), through the device's outbox."""

    async def emit(owner: Owner, run: str, body: Mapping[str, Any]) -> None:
        async with env.transaction() as conn:
            await session_event(
                conn,
                env.outbox,
                bearer(owner, datetime.fromtimestamp(env.wall(), UTC)),
                kind=REPORT_KIND,
                body=body,
                ts=env.at(),
                ref=run,
            )

    return emit


async def run_ci(context: Any) -> None:
    found = settings(context.config.home)
    if found is None:
        return
    workvms = workvms_for(context)
    if workvms is None:
        _line(context, "runner.ci off reason=no_workvms")
        return
    from agent_runner.sessions.service import service_for  # noqa: PLC0415 - the service imports the extension points

    service = service_for(context)
    if service is None:
        return
    env = service.env

    async def enqueue_audit(item: Mapping[str, Any]) -> None:
        async with env.transaction() as conn:
            await env.outbox.enqueue(conn, "audit", dict(item))

    def failed(op: str, error: BaseException) -> None:
        _line(context, f"runner.ci request_failed op={op} error={type(error).__name__}")

    area = Area(
        workvms,
        enqueue_audit,
        lambda text: _line(context, text),
        spool=found.spool,
        images=found.images,
        browsers=browsers_of(context, workvms),
        env=env,
        pulls=pulls_for(context, env),
        emit=emitter(env),
        budgets=lambda body: github_budgets.exchange(context, body),  # ADR-1051: the controller's budgets
        placer=placer_for(context, env),  # ML-20: a check without room here goes to a device with room
        starts=starts_for(context),  # the hub's starts of checks (agent_hub.cistart)
        reports=reports_for(context),  # the controller's own reports as the hub holds them (agent_hub.ghmirror)
        releases=releases_for(context),  # ADR-4675: the hub keeps the release pull requests the controller opened
        decided=lambda: creations.told(context),  # the hub learns at once who opened a pull request `pull` decided
        keep=kept_files(context, workvms),  # a restart of the runner hands its checks over (ADR-1929)
    )
    await area.take_up()  # before the socket answers: a check asked for meanwhile would count as lost
    try:
        server = await serve(found.socket, area.handle, gid=found.gid, failed=failed, own=answers(area, context))
        setattr(context, AREA_ATTRIBUTE, area)
        _line(context, "runner.ci listening")
        try:
            await context.stopping.wait()
        finally:
            setattr(context, AREA_ATTRIBUTE, None)
            await server.close()
    finally:
        await area.close()


TASKS = (TaskSpec("ci", run_ci),)
