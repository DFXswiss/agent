"""`agent-runner mac ...`: the operator's stock of dedicated Macs (ADR-325; 17-dedicated-mac.md section 9).

| Command | Effect |
|---|---|
| `mac key` | create the runner's SSH key `<home>/mac/id_ed25519` once and print its public half |
| `mac add --name --host --serial --model --chip --cpus --memory-gib --disk-gib --erase [--port]` | add a box |
| `mac ready NAME --host-key SHA256:...` | verify a box in `setup` or `failed` with the fingerprint of its host key read on the box; free when the check of ADR-325 section 7 holds |
| `mac erase NAME` | erase a box that is not assigned |
| `mac retire NAME` | take a box that is not assigned out of the stock |
| `mac restore NAME` | the emergency path: DFU restore of a box from this controller (the daemon runs it) |
| `mac list` | one fact per box: state, since, the task that holds it, the last erase and its seconds, a problem |
| `mac devices` | the MDM's device list and status (`MAC_MDM_COMMAND`), with the box of each serial |

Facts: `runner.mac.box name= state= since= model= chip= erase= task= problem= last_erase= erase_seconds=`, then
`runner.mac.stock total= free= assigned= erasing= failed=`.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import secrets
import subprocess
from collections.abc import AsyncIterator, Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psycopg

from agent_runner.config import Config
from agent_runner.errors import RunnerError
from agent_runner.identity import ensure_private_dir
from agent_runner.mac import records
from agent_runner.mac.box import FINGERPRINT_RE, SshControl
from agent_runner.mac.erase import Eraser
from agent_runner.mac.manager import Deps, Macs, Settings
from agent_runner.mac.mdm import CommandMdm, MdmEraser, StoreState, device_facts
from agent_runner.mac.records import Box
from agent_runner.mac.restore import Handover
from agent_runner.mac.service import directory
from agent_runner.vm import cli as vm_cli

EXIT_OK = 0


class DsnDb:
    """The `db` of the records over one DSN (a connection per use; the CLI runs beside the daemon)."""

    def __init__(self, dsn: str) -> None:
        self.dsn = dsn

    @contextlib.asynccontextmanager
    async def connection(self) -> AsyncIterator[psycopg.AsyncConnection[Any]]:
        async with await psycopg.AsyncConnection.connect(self.dsn, autocommit=True) as conn:
            yield conn


def _time(value: datetime | None) -> str:
    return "-" if value is None else value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def operator_macs(config: Config, db: Any, log: Callable[[str], None]) -> Macs:
    """A `Macs` for the operator's commands (no events: nothing of a task changes here); a DFU restore is left to
    the daemon (`restore.Handover`)."""

    def now() -> datetime:
        return datetime.now(UTC)

    erasers: dict[str, Eraser] = {
        "mdm": MdmEraser(CommandMdm(config.mac_mdm_command), StoreState(db), now),
        "restore": Handover(),
    }
    return Macs(
        Deps(
            db=db,
            settings=Settings(config.mac_idle_seconds, config.mac_queue_seconds, config.mac_lost_seconds),
            now=now,
            control=SshControl(directory(config)),
            shell_for=SshControl(directory(config)).shell,
            erasers=erasers,
            log=log,
        )
    )


Keygen = Callable[[Sequence[str]], int]


def keygen(argv: Sequence[str]) -> int:
    try:
        return subprocess.run(list(argv), capture_output=True, check=False, timeout=60).returncode
    except (OSError, subprocess.TimeoutExpired):
        return 1


def cmd_key(_args: argparse.Namespace, ctx: Any, generate: Keygen | None = None) -> int:
    config: Config = ctx.config(require=frozenset())
    folder = directory(config)
    ensure_private_dir(config.home)  # the runner home keeps its own mode (0700) when the key comes first
    ensure_private_dir(folder)
    key = folder / "id_ed25519"
    argv = ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "agent-runner-mac", "-f", str(key)]
    if not key.exists() and (generate or keygen)(argv) != 0:
        raise RunnerError("mac_key_failed")
    public = Path(str(key) + ".pub").read_text(encoding="utf-8").strip()
    ctx.out.fact("mac.key", {"path": str(key) + ".pub", "public": public})
    return EXIT_OK


def _run(config: Config, ctx: Any, work: Callable[[Macs], Any]) -> Any:
    with vm_cli.store(config, ctx) as dsn:
        macs = operator_macs(config, DsnDb(dsn), lambda line: ctx.out.fact("mac.log", {"line": line}))
        return asyncio.run(work(macs))


def cmd_add(args: argparse.Namespace, ctx: Any) -> int:
    config: Config = ctx.config(require=frozenset())
    now = datetime.now(UTC)
    box = Box(
        id="mb-" + secrets.token_hex(4),
        name=args.name,
        host=args.host,
        ssh_port=args.port,
        serial=args.serial,
        model=args.model,
        chip=args.chip,
        cpus=args.cpus,
        memory_gib=args.memory_gib,
        disk_gib=args.disk_gib,
        erase_method=args.erase,
        state="setup",
        state_since=now,
        host_key=None,
        generation=None,
        problem="set the box up, then run agent-runner mac ready " + args.name,
        added_at=now,
        ecid=args.ecid,
    )
    added = _run(config, ctx, lambda macs: records.add_box(macs.deps.db, box))
    ctx.out.fact("mac.added", {"name": added.name, "id": added.id, "state": added.state})
    return EXIT_OK


def _box_fact(ctx: Any, box: Box) -> None:
    ctx.out.fact("mac.box", {"name": box.name, "state": box.state, "problem": box.problem or "-"})


def cmd_ready(args: argparse.Namespace, ctx: Any) -> int:
    box = _run(ctx.config(require=frozenset()), ctx, lambda macs: macs.ready(args.name, args.host_key))
    _box_fact(ctx, box)
    return EXIT_OK if box.state == "free" else 1


def cmd_erase(args: argparse.Namespace, ctx: Any) -> int:
    _box_fact(ctx, _run(ctx.config(require=frozenset()), ctx, lambda macs: macs.erase(args.name)))
    return EXIT_OK


def cmd_retire(args: argparse.Namespace, ctx: Any) -> int:
    _box_fact(ctx, _run(ctx.config(require=frozenset()), ctx, lambda macs: macs.retire(args.name)))
    return EXIT_OK


def cmd_restore(args: argparse.Namespace, ctx: Any) -> int:
    """The emergency path: a DFU restore from this controller; the daemon runs it (`restore.Handover`)."""
    _box_fact(ctx, _run(ctx.config(require=frozenset()), ctx, lambda macs: macs.restore(args.name)))
    return EXIT_OK


async def _devices(macs: Macs, mdm: CommandMdm) -> list[dict[str, object]]:
    stock = {box.serial: box.name for box in await records.boxes(macs.deps.db)}
    return device_facts(await mdm.devices(), stock)


def cmd_devices(_args: argparse.Namespace, ctx: Any) -> int:
    """The MDM's device list with the box of the stock each serial belongs to."""
    config: Config = ctx.config(require=frozenset())
    facts = _run(config, ctx, lambda macs: _devices(macs, CommandMdm(config.mac_mdm_command)))
    for fact in facts:
        ctx.out.fact("mac.device", fact)
    ctx.out.fact("mac.devices", {"count": len(facts)})
    return EXIT_OK


async def _listing(macs: Macs) -> list[tuple[Box, records.Mac | None, dict[str, Any] | None]]:
    db = macs.deps.db
    return [
        (box, await records.holder(db, box.id), await records.last_erase(db, box.id)) for box in await records.boxes(db)
    ]


def cmd_list(_args: argparse.Namespace, ctx: Any) -> int:
    rows = _run(ctx.config(require=frozenset()), ctx, _listing)
    counts = dict.fromkeys(records.BOX_STATES, 0)
    for box, holder, erase in rows:
        counts[box.state] += 1
        seconds = "-"
        if erase is not None and erase["ended_at"] is not None:
            seconds = str(int((erase["ended_at"] - erase["started_at"]).total_seconds()))
        ctx.out.fact(
            "mac.box",
            {
                "name": box.name,
                "state": box.state,
                "since": _time(box.state_since),
                "model": box.model,
                "chip": box.chip,
                "erase": box.erase_method,
                "task": "-" if holder is None else holder.task_id,
                "problem": box.problem or "-",
                "last_erase": "-" if erase is None else _time(erase["started_at"]),
                "erase_seconds": seconds,
            },
        )
    ctx.out.fact(
        "mac.stock",
        {
            "total": len(rows) - counts["retired"],
            "free": counts["free"],
            "assigned": counts["assigned"],
            "erasing": counts["erasing"] + counts["setup"],
            "failed": counts["failed"],
        },
    )
    return EXIT_OK


def register(subparsers: Any) -> None:
    mac = subparsers.add_parser("mac", help="the stock of dedicated Macs (ADR-325)")
    actions = mac.add_subparsers(dest="mac_command", metavar="ACTION", required=True)
    key = actions.add_parser("key", help="create the runner's SSH key for the boxes and print its public half")
    key.set_defaults(handler=cmd_key)
    add = actions.add_parser("add", help="add a box to the stock (state setup)")
    add.add_argument("--name", required=True)
    add.add_argument("--host", required=True, help="address of the box on the controller's private link")
    add.add_argument("--port", type=int, default=22)
    add.add_argument("--serial", required=True, help="serial number (the MDM's and Apple Configurator's handle)")
    add.add_argument("--model", required=True)
    add.add_argument("--chip", required=True)
    add.add_argument("--cpus", type=int, required=True)
    add.add_argument("--memory-gib", type=int, required=True)
    add.add_argument("--disk-gib", type=int, required=True)
    add.add_argument("--erase", choices=("mdm", "restore"), required=True)
    add.add_argument("--ecid", type=_ecid, help="ECID of the box when it is cabled for a DFU restore (0x...)")
    add.set_defaults(handler=cmd_add)
    ready = actions.add_parser("ready", help="verify a box after its set-up; free it when the check holds")
    ready.add_argument("name")
    ready.add_argument(
        "--host-key",
        type=_fingerprint,
        required=True,
        help="fingerprint of the box's host key read on the box (ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub)",
    )
    ready.set_defaults(handler=cmd_ready)
    for name, handler, text in (
        ("erase", cmd_erase, "erase a box that no task holds"),
        ("retire", cmd_retire, "take a box that no task holds out of the stock"),
        ("restore", cmd_restore, "DFU restore of a box from this controller (the emergency path)"),
    ):
        action = actions.add_parser(name, help=text)
        action.add_argument("name")
        action.set_defaults(handler=handler)
    listing = actions.add_parser("list", help="the boxes of the stock")
    listing.set_defaults(handler=cmd_list)
    devices = actions.add_parser("devices", help="the devices of the MDM and their status")
    devices.set_defaults(handler=cmd_devices)


def _fingerprint(value: str) -> str:
    """A host-key fingerprint as `ssh-keygen -lf` prints it (`SHA256:` and 43 base64 characters)."""
    if FINGERPRINT_RE.fullmatch(value) is None:
        raise argparse.ArgumentTypeError("a host-key fingerprint is SHA256: and 43 base64 characters")
    return value


def _ecid(value: str) -> str:
    """An ECID as `cfgutil list` prints it (`0x` and upper-case hex)."""
    text = value.upper().replace("0X", "0x", 1)
    if not text.startswith("0x") or not 2 < len(text) <= 18 or any(c not in "0123456789ABCDEF" for c in text[2:]):
        raise argparse.ArgumentTypeError("an ECID is 0x and up to 16 hex digits")
    return text
