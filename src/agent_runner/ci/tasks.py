"""Daemon task `ci` (spec 16 section 18.1): the CI area's socket for the CI controller, and the merge gate per
repository (section 18.5).

The area is switched on per device by the file `<HOME>/ci/area.json` (`agent-ci install` of the operator writes it):

```json
{"socket": "/var/run/agent-ci/ci.sock", "gid": 600, "spool": "/var/agent-ci/spool",
 "merge_gate": ["example-org/example-repo"], "checks_app": "example-agent-ci"}
```

- `socket`, `gid`: the socket the controller reaches and the group of the controller's account;
- `spool`: the directory of the controller's head archives (optional; without it the area runs no checks);
- `merge_gate`: the repositories whose `github.merge` needs green checks (`gated`, optional, default none). The gate
  is switched on per repository by the operator only once the checks carry it (stage R3); until then one review is
  enough and green checks are not required (rule of the owner);
- `checks_app`: the slug of the GitHub App "agent CI" that posts the checks' statuses (`checks_login`, optional): the
  gate counts only statuses its account `<slug>[bot]` created, and refuses every merge of a gated repository while
  it is not set. A value that is not a slug counts as not set: it never switches the gate off.

Settings in a file on a device's disk: Contradicts E-50 (everything stored centrally), open in KONZEPT part D.

Without the file, on a device without work VMs or before enrollment the task ends at once; a file that does not fit is
a log line and the task ends too. The socket lives while the daemon runs; at shutdown the server closes and the area
cancels its checks (each deletes its VM; what is left goes with the work VM reconciliation of the next start).
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from agent_runner.ci.area import Area
from agent_runner.ci.link import serve
from agent_runner.ci.repos import repo_name
from agent_runner.ci.setup import SLUG
from agent_runner.registry import TaskSpec
from agent_runner.workvm.service import Capturer, browsers_of, workvms_for

AREA_FILE = Path("ci") / "area.json"


@dataclass(frozen=True)
class AreaSettings:
    socket: Path
    gid: int
    spool: Path | None = None
    merge_gate: tuple[str, ...] = ()
    checks_app: str | None = None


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
    socket, gid, spool = data.get("socket"), data.get("gid"), data.get("spool")
    if not isinstance(socket, str) or not socket.startswith("/") or "\x00" in socket:
        return None
    if not isinstance(gid, int) or isinstance(gid, bool) or gid < 0:
        return None
    if spool is not None and (not isinstance(spool, str) or not spool.startswith("/") or "\x00" in spool):
        return None
    gate = _gate(data.get("merge_gate"))
    if gate is None:
        return None
    app = data.get("checks_app")
    named = app if isinstance(app, str) and SLUG.fullmatch(app) is not None else None  # unfit: not named, gate refuses
    return AreaSettings(Path(socket), gid, None if spool is None else Path(spool), gate, named)


def gated(home: Path, repo: str) -> bool:
    """`github.merge` of `repo` needs green checks (`merge_gate` of `area.json`); a missing or unfit file: off."""
    found = settings(home)
    return found is not None and repo.lower() in found.merge_gate


def checks_login(home: Path) -> str | None:
    """The account whose statuses the merge gate counts: `<checks_app>[bot]` of `area.json`, None without it."""
    found = settings(home)
    return None if found is None or found.checks_app is None else f"{found.checks_app}[bot]"


def _line(context: Any, text: str) -> None:
    context.log.write(text + "\n")
    context.log.flush()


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
        capture=Capturer(context, workvms.deps.shell_for),
        browsers=browsers_of(context, workvms),
        env=env,
    )
    server = await serve(found.socket, area.handle, gid=found.gid, failed=failed)
    _line(context, "runner.ci listening")
    try:
        await context.stopping.wait()
    finally:
        server.close()
        await area.close()


TASKS = (TaskSpec("ci", run_ci),)
