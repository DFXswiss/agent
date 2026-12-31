r"""`agent-runner workvm install|status` and `workvm firewall render|check` (docs/platform/spec/13-work-vm.md 6.1-6.4).

| Command | Effect |
|---|---|
| `workvm install --runner-account NAME [--plan]` | volume, accounts, sudoers, filter; `--plan` dry |
| `workvm uninstall [--keep-volume]` | remove everything `install` created, then report what is left (root) |
| `workvm unquota [--run \| --rollback]` | the homes from a volume with a quota to one without (`unquota`, root) |
| `workvm firewall render [--egress utunN] [--bandwidth-mbit M]` | print the anchor text for the slot accounts |
| `workvm firewall check` | compare the live filter with the rendered anchor; exit 1 on a problem |
| `workvm idle --from N` | read-only: `workvm_slots_busy` while a slot account beyond the first N runs a VM (root) |
| `workvm prove` | the running daemon proves its boundary and starts a real work VM (`proof`, runner account) |
| `workvm status` | slots, self mode and the boundary as in `check` (read-only) |
| `workvm image build [--name NAME]` | build and register the work image (`image.Builder`, runner account) |
| `workvm image list` | one fact per row of `runner.workvm_image` |

`install` (root) builds everything from the pure functions of `accounts` and `firewall`: the APFS volume
`accounts.VOLUME_NAME` at `accounts.HOME_ROOT` (skipped when that path is already a mount point or the volume exists
elsewhere), its `/etc/fstab` entry and its mount point (`volume.repair`, HOT-25; `uninstall` removes the entry with
the volume), the slot group and
the slot accounts `<prefix>wvm00` ... (when present, only their `lima/_config` is given back to them; new IDs are
the smallest free UID/GID from `dscl`), the `limactl` wrapper (0755), the sudoers rule (0440, checked by `visudo`
before it is written; it also names the two commands by which the daemon mounts the volume back by its UUID,
`volume.daemon_commands`) and the host filter (`firewall.install_plan` / `firewall.apply`: anchor files, the root egress
watcher and its LaunchDaemon, the fail-closed anchor `com.apple/000.agent.workvm` loaded alone - the main ruleset and
`/etc/pf.conf` are never touched).
`install` and `install --plan` first run `firewall.preflight`: without Apple's hook in the running main ruleset the
installation is refused (`workvm_firewall_unhooked`). Egress is the device's own Cloudflare client (see `firewall`).
Every written file belongs to root:wheel. One fact per step: `runner.workvm.install step=<step> ...`, then
`runner.workvm.install result=ok slots=<n>`. The number of slot accounts is what the device's RAM could ever hold
in the smallest work VMs - the RAM above `MEMORY_RESERVE_MIB` times the overcommit, at most 250 (`accounts.slot_count`,
ADR-059 addendum 4; no setting): the accounts are isolation
units, not a limit; the free resources decide how many VMs run. After more RAM or a smaller reserve, `install` again
adds the missing accounts; with fewer, the accounts beyond the new number (`step=retired count=<n>`) have every process
killed before the new anchor loads, and the anchor blocks them entirely (HOT-57). `install` reports success only after
`firewall.verify`: the reloaded watcher runs, reports `ok` and the live anchor is the rendered one
(`step=watcher state=ok egress=<utunN|->`); otherwise it ends with `workvm_firewall_install <reason>`
(`watcher_not_unloaded`, `watcher_not_running`, `watcher_down`, `anchor_mismatch`, ...). `status` and `firewall check`
name a watcher without a fresh state first (`watcher_down`; `watcher_unhooked`, `watcher_unordered`).

`render`, `check` and `status` read the slot UIDs with `/usr/bin/id -u`; `check` and `status` read the filter through
`sudo -n` (the exact read commands of the sudoers rule) unless run as root and print
`runner.workvm.firewall ok=yes|no internet=yes|no egress=<utunN|->` plus `runner.workvm.firewall.problem code=<code>`
per problem. `status` prints `runner.workvm.status slots=<n> self=yes|no accounts=<present> missing=<missing>` first,
then (with slot accounts) `runner.workvm.volume name=<name> mountpoint=<where it hangs|-> ok=yes|no`;
in self mode (TEST_MODE, no host filter) and without slots it prints no boundary.

`image build` needs configured slots. It builds from `WORKVM_TEMPLATE` (default `images/workvm.yaml`) in the
runner's own Lima home (`image_lima`, replaced by tests) as `<prefix>wimg-<yyyymmdd>-<source tag>` (`image.source_tag`,
HOT-60; `--name` replaces `<yyyymmdd>-<source tag>`), exports the disk to `service.IMAGES_DIR` unless in self mode, and
records the image `ready` in
the runner store (started for the command when it does not run, like `agent-runner image build`). One fact per step
`runner.workvm.image step=<step> name=<instance> seconds=<s>`, then `runner.workvm.image.retired name=<name>` (or
`runner.workvm.image.retire_failed name=<name>`) per superseded image (`image.retire_superseded`: only the
`image.KEEP_READY` newest stay `ready`), then `runner.workvm.image name=<name> state=ready seconds=<s>`; Lima's
stderr tail of a failed step goes to `$AGENT_RUNNER_HOME/log/image.log` (0600). `image list` prints
`runner.workvm.image.source tag=<the runner's source tag> ready=<newest ready image|-> state=current|outdated|
missing|unknown enabled=yes|no` first (HOT-60; the root maintenance builds a new image when it is not `current` on a
device with work VMs), then `runner.workvm.image name=<name> state=<state> built_at=<UTC>` per row and
`runner.workvm.images count=<n>`.

A device that updates itself runs `install` through `main`, as root and from the approved commit's own source tree
(`scripts/release/runner_update.py` `own_workvm`): this module and what `install` needs import only the standard
library and the runner's own modules, never a package of the runner account's environment.

Commands and file writes go through `Machine` (`default_machine()`, replaced by tests; legacy injection style,
07-testing.md section 1); the effective UID comes from `Host.geteuid`.
"""

from __future__ import annotations

import argparse
import contextlib
import dataclasses
import hashlib
import os
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from agent_runner.config import Config, load_config
from agent_runner.errors import RunnerError
from agent_runner.vm.capacity import physical_memory_mib
from agent_runner.workvm import accounts, firewall, unquota, volume

EXIT_OK = 0
EXIT_FAILURE = 1
BANDWIDTH_MBIT = 500
ID = "/usr/bin/id"
LOOKUP_TIMEOUT = 10.0
ROOT_UID = 0
WHEEL_GID = 0


def run_command(argv: Sequence[str], timeout: float, text: str | None = None) -> subprocess.CompletedProcess[str]:
    """Run `argv` (no shell), optionally with `text` on standard input; a tool that cannot start counts as failed."""
    try:
        return subprocess.run(list(argv), input=text, capture_output=True, text=True, timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return subprocess.CompletedProcess(list(argv), 1, "", "")


def run_input(argv: Sequence[str], text: str, timeout: float) -> subprocess.CompletedProcess[str]:
    return run_command(argv, timeout, text)


def file_writer(uid: int, gid: int) -> firewall.WriteFile:
    """A writer that replaces `path` atomically with `content`, owned by `uid:gid` with `mode`."""

    def write(path: str, content: str, mode: int) -> None:
        target = Path(path)
        target.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
        descriptor, temporary = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}.")
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                handle.write(content)
            os.chown(temporary, uid, gid)
            os.chmod(temporary, mode)
            os.replace(temporary, target)
        except BaseException:
            Path(temporary).unlink(missing_ok=True)
            raise

    return write


def read_file(path: str) -> str:
    return Path(path).read_text(encoding="utf-8")


def remove_file(path: str) -> None:
    Path(path).unlink(missing_ok=True)


def remove_empty_dir(path: str) -> None:
    """Remove `path` when it is an empty directory; anything else stays (and `uninstall` reports it)."""
    with contextlib.suppress(OSError):
        Path(path).rmdir()


@dataclass(frozen=True)
class Machine:
    """What the commands touch on the host."""

    run: firewall.Run
    run_input: accounts.RunInput
    write_file: firewall.WriteFile
    read_file: firewall.ReadFile
    is_mount: Callable[[str], bool]
    remove_file: firewall.RemoveFile
    exists: Callable[[str], bool]
    remove_dir: Callable[[str], None]
    give_lima_config: Callable[[str, int, int], str]
    sleep: Callable[[float], None] = time.sleep
    watcher_state: Callable[[], str | None] = firewall.read_state
    """The watcher's fresh state line (`firewall.read_state`; None: no watcher runs)."""
    watcher_lock: Callable[[], contextlib.AbstractContextManager[object]] = contextlib.nullcontext
    """Held while the watcher is changed (`firewall.watcher_lock` on the host)."""


def default_machine() -> Machine:
    """The real host (tests replace this function)."""
    return Machine(
        run=run_command,
        run_input=run_input,
        write_file=file_writer(ROOT_UID, WHEEL_GID),
        read_file=read_file,
        is_mount=os.path.ismount,
        remove_file=remove_file,
        exists=os.path.lexists,
        remove_dir=remove_empty_dir,
        give_lima_config=accounts.give_lima_config,
        watcher_lock=firewall.watcher_lock,
    )


def image_lima(config: Config, env: Any) -> Any:
    """The runner's own Lima (tests replace it)."""
    from agent_runner.vm import cli as vm_cli  # noqa: PLC0415 - `main` runs without the runner's packages

    return vm_cli.make_lima(config, env)


def register(subparsers: Any) -> None:
    workvm = subparsers.add_parser("workvm", help="install and check the work VM slots and host filter")
    actions = workvm.add_subparsers(dest="workvm_command", metavar="ACTION", required=True)
    install = actions.add_parser("install", help="create the volume, slot accounts, sudoers and host filter (root)")
    install.add_argument("--runner-account", required=True, help="unprivileged account that runs the daemon")
    # retired (#1855): the volume has no quota; accepted so an older call still runs, and ignored
    install.add_argument("--quota-gib", type=int, default=None, help=argparse.SUPPRESS)
    install.add_argument("--bandwidth-mbit", type=int, default=BANDWIDTH_MBIT, help="per slot and direction")
    install.add_argument("--plan", action="store_true", help="print what would change, change nothing")
    install.set_defaults(handler=cmd_install, keep_running=False)
    uninstall = actions.add_parser("uninstall", help="remove everything install created and check it is gone (root)")
    uninstall.add_argument("--keep-volume", action="store_true", help="keep the APFS volume of the slot homes")
    uninstall.set_defaults(handler=cmd_uninstall)
    unq = actions.add_parser("unquota", help="move the homes from a volume with a quota to one without (root)")
    mode = unq.add_mutually_exclusive_group()
    mode.add_argument("--run", action="store_true", help="copy, check and swap (only when the plan is ready)")
    mode.add_argument("--rollback", action="store_true", help="serve the kept volume with the quota again")
    unq.set_defaults(handler=cmd_unquota)
    status = actions.add_parser("status", help="slots, self mode and the boundary (read-only)")
    status.set_defaults(handler=cmd_status)
    prove = actions.add_parser("prove", help="let the running daemon check the boundary and start a real work VM")
    prove.set_defaults(handler=cmd_prove)
    idle = actions.add_parser("idle", help="whether the slot accounts beyond the first N run no VM (root, read-only)")
    idle.add_argument("--from", dest="first", type=int, required=True, metavar="N", help="the slots that stay")
    idle.set_defaults(handler=cmd_idle)
    fw = actions.add_parser("firewall", help="render or check the pf anchor com.apple/000.agent.workvm")
    fw_actions = fw.add_subparsers(dest="workvm_firewall_command", metavar="ACTION", required=True)
    render = fw_actions.add_parser("render", help="print the anchor text for the slot accounts")
    render.add_argument("--egress", metavar="utunN", help="tunnel interface of the internet pass rule (default none)")
    render.add_argument("--bandwidth-mbit", type=int, default=BANDWIDTH_MBIT, help="per slot and direction")
    render.set_defaults(handler=cmd_firewall_render)
    check = fw_actions.add_parser("check", help="compare the live filter with the rendered anchor")
    check.set_defaults(handler=cmd_firewall_check)
    images = actions.add_parser("image", help="build and list the work images")
    image_actions = images.add_subparsers(dest="workvm_image_command", metavar="ACTION", required=True)
    build = image_actions.add_parser("build", help="build the work image from images/workvm.yaml (runner account)")
    build.add_argument("--name", help="name suffix instead of <yyyymmdd>-<source tag>")
    build.set_defaults(handler=cmd_image_build)
    listing = image_actions.add_parser("list", help="list the registered work images")
    listing.set_defaults(handler=cmd_image_list)


def _root(ctx: Any) -> bool:
    return bool(ctx.host.geteuid() == ROOT_UID)


def _require_slots(config: Config) -> None:
    if config.workvm_slots_self:
        raise RunnerError("workvm_slots_self", "WORKVM_SLOTS_SELF")


def _slot_count(config: Config) -> int:
    """The slot accounts the device's RAM asks for (`accounts.slot_count`: the RAM above the reserve times the
    overcommit in the smallest work VMs; ADR-059 addendum 4, no fixed number)."""
    return accounts.slot_count(physical_memory_mib(), config.memory_reserve_mib)


def _slot_accounts(config: Config) -> list[tuple[int, str, int]]:
    return accounts.slot_accounts(config.vm_prefix, _slot_count(config), config.workvm_ssh_port_base)


def _uid(run: firewall.Run, account: str) -> int | None:
    result = run([ID, "-u", account], LOOKUP_TIMEOUT)
    text = result.stdout.strip()
    return int(text) if result.returncode == 0 and text.isdigit() else None


def _lookup(config: Config, run: firewall.Run) -> tuple[list[firewall.Slot], list[str]]:
    """The slots whose account exists and the names of the missing accounts."""
    found: list[firewall.Slot] = []
    missing: list[str] = []
    for index, account, port in _slot_accounts(config):
        uid = _uid(run, account)
        if uid is None:
            missing.append(account)
        else:
            found.append(firewall.Slot(index=index, account=account, uid=uid, ssh_port=port))
    return found, missing


def _slots(config: Config, run: firewall.Run) -> list[firewall.Slot]:
    found, missing = _lookup(config, run)
    if missing:
        raise RunnerError("workvm_account_missing", missing[0])
    return found


def _boundary(ctx: Any, machine: Machine, slots: Sequence[firewall.Slot], problems: Sequence[str] = ()) -> int:
    """Print the boundary facts; `problems` given = not checked (fail-closed). A watcher that does not run (no fresh
    state, HOT-57) or reports a problem of its own is the first problem. Returns the exit code."""
    if problems:
        status = firewall.Status(tuple(problems), None)
    else:
        run = machine.run
        status = firewall.check(run if _root(ctx) else firewall.sudo_run(run), slots, BANDWIDTH_MBIT)
        watcher = firewall.state_problem(machine.watcher_state())
        if watcher is not None:
            status = dataclasses.replace(status, problems=(watcher, *status.problems))
    ctx.out.fact(
        "workvm.firewall",
        {"ok": not status.problems, "internet": status.internet, "egress": status.egress or "-"},
    )
    for code in status.problems:
        ctx.out.fact("workvm.firewall.problem", {"code": code})
    if status.table_missing:
        ctx.out.fact("workvm.firewall.table_missing", {"entries": ",".join(status.table_missing)})
    if status.anchor_missing or status.anchor_additional:
        ctx.out.fact(
            "workvm.firewall.anchor_mismatch",
            {
                "missing": ",".join(status.anchor_missing) or "-",
                "additional": ",".join(status.anchor_additional) or "-",
            },
        )
    return EXIT_FAILURE if status.problems else EXIT_OK


def cmd_firewall_render(args: argparse.Namespace, ctx: Any) -> int:
    config: Config = ctx.config(require=frozenset())
    _require_slots(config)
    text = firewall.render(_slots(config, default_machine().run), args.egress, args.bandwidth_mbit)
    if ctx.out.json_mode:
        ctx.out.fact("workvm.firewall.anchor", {"text": text})
    else:
        ctx.host.stdout.write(text)
        ctx.host.stdout.flush()
    return EXIT_OK


def cmd_firewall_check(_args: argparse.Namespace, ctx: Any) -> int:
    config: Config = ctx.config(require=frozenset())
    _require_slots(config)
    machine = default_machine()
    return _boundary(ctx, machine, _slots(config, machine.run))


def cmd_status(_args: argparse.Namespace, ctx: Any) -> int:
    config: Config = ctx.config(require=frozenset())
    machine = default_machine()
    run = machine.run
    count = _slot_count(config)
    found, missing = ([], []) if config.workvm_slots_self else _lookup(config, run)
    ctx.out.fact(
        "workvm.status",
        {
            "slots": count,
            "self": config.workvm_slots_self,
            "accounts": len(found),
            "missing": len(missing),
        },
    )
    if not config.workvm_slots_self:
        _volume_status(ctx, run)
        _boundary(ctx, machine, found, ("accounts_missing",) if missing else ())
    return EXIT_OK


def _volume_status(ctx: Any, run: firewall.Run) -> None:
    """`runner.workvm.volume name=<name> mountpoint=<where it hangs|-> ok=yes|no` (HOT-25)."""
    try:
        found = volume.find(run)
    except RunnerError as error:
        ctx.out.fact("workvm.volume", {"name": accounts.VOLUME_NAME, "mountpoint": "-", "ok": "no"})
        ctx.out.fact("workvm.volume.problem", {"code": error.name or error.code})
        return
    where = found.mountpoint if found is not None and found.mountpoint else "-"
    ok = found is not None and volume.same_place(found.mountpoint)
    ctx.out.fact("workvm.volume", {"name": accounts.VOLUME_NAME, "mountpoint": where, "ok": "yes" if ok else "no"})


def _run_all(run: firewall.Run, commands: Sequence[Sequence[str]]) -> None:
    for argv in commands:
        if run(argv, accounts.COMMAND_TIMEOUT).returncode != 0:
            raise RunnerError("workvm_install_failed", argv[0].rsplit("/", 1)[-1])


def _ids(run: firewall.Run, path: str, key: str) -> set[int]:
    """The IDs of `dscl . -list <path> <key>` (lines `name id`)."""
    result = run([accounts.DSCL, ".", "-list", path, key], accounts.COMMAND_TIMEOUT)
    if result.returncode != 0:
        raise RunnerError("workvm_install_failed", "dscl")
    ids: set[int] = set()
    for line in result.stdout.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[1].lstrip("-").isdigit():
            ids.add(int(parts[1]))
    return ids


def _group_gid(run: firewall.Run, group: str) -> int | None:
    """The GID of the slot group, None when the group does not exist."""
    result = run([accounts.DSCL, ".", "-read", f"/Groups/{group}", "PrimaryGroupID"], accounts.COMMAND_TIMEOUT)
    if result.returncode != 0:
        return None
    value = result.stdout.split(":", 1)[-1].strip()
    if not value.isdigit():
        raise RunnerError("workvm_install_failed", "dscl")
    return int(value)


def _install_volume(machine: Machine) -> tuple[str, volume.Repair]:
    """Create the volume unless it exists (also when it hangs elsewhere after a restart), then make its `fstab` entry
    and its mount point right (`volume.repair`)."""
    action = "present"
    if not machine.is_mount(accounts.HOME_ROOT) and volume.find(machine.run) is None:
        container = accounts.apfs_container(machine.run)
        _run_all(machine.run, accounts.apfs_volume_commands(container))
        action = "created"
    repaired = volume.repair(machine.run, machine.read_file, machine.write_file)
    if repaired is None:
        raise RunnerError("workvm_volume", "missing")
    return action, repaired


def _install_group(run: firewall.Run, prefix: str, used: set[int]) -> tuple[str, int, str]:
    """The slot group's name and GID and whether it was created."""
    group = accounts.group_name(prefix)
    gid = _group_gid(run, group)
    if gid is not None:
        return group, gid, "present"
    gid = accounts.free_uid(used)
    _run_all(run, accounts.group_commands(prefix, gid))
    return group, gid, "created"


def _install_accounts(
    machine: Machine,
    planned: Sequence[tuple[int, str, int]],
    group: str,
    gid: int,
    used: set[int],
    *,
    known: Mapping[str, int],
) -> tuple[list[firewall.Slot], int]:
    """The slots (present accounts kept, missing ones created) and the number created. An account of `known` is there
    with that UID (`_proven`) and never looked up again, so no lookup that fails makes it anew. A present account's
    `lima/_config` is given to the account again (`accounts.give_lima_config`, installations before HOT-18)."""
    run = machine.run
    slots: list[firewall.Slot] = []
    created = 0
    for index, account, port in planned:
        uid = known[account] if account in known else _uid(run, account)
        home = f"{accounts.HOME_ROOT}/{account}"
        if uid is None:
            uid = accounts.free_uid(used)
            _run_all(run, accounts.create_commands(account, uid, gid, group, home))
            created += 1
        else:
            machine.give_lima_config(home, uid, gid)
        used.add(uid)
        slots.append(firewall.Slot(index=index, account=account, uid=uid, ssh_port=port))
    return slots, created


def _plan_slots(run: firewall.Run, planned: Sequence[tuple[int, str, int]], used: set[int]) -> list[firewall.Slot]:
    """The slots as `install` would set them up (present accounts with their UID, missing ones with the UID they
    would get), without creating anything."""
    slots: list[firewall.Slot] = []
    for index, account, port in planned:
        uid = _uid(run, account)
        if uid is None:
            uid = accounts.free_uid(used)
        used.add(uid)
        slots.append(firewall.Slot(index=index, account=account, uid=uid, ssh_port=port))
    return slots


def _step_fact(step: firewall.InstallStep) -> dict[str, object]:
    if step.action == "run":
        return {"action": "run", "argv": " ".join(step.argv), "may_fail": step.may_fail}
    fact: dict[str, object] = {"action": step.action, "path": step.path}
    if step.action == "write":
        fact |= {"mode": f"{step.mode:04o}", "sha256": hashlib.sha256(step.content.encode()).hexdigest()[:16]}
    return fact


def _print_plan(args: argparse.Namespace, ctx: Any, config: Config, machine: Machine, problems: Sequence[str]) -> int:
    """`install --plan`: what `install` would change, read-only."""
    run, out = machine.run, ctx.out
    planned = _slot_accounts(config)
    if machine.is_mount(accounts.HOME_ROOT):
        planned_volume = "present"
    else:
        planned_volume = "create" if volume.find(machine.run) is None else "remount"
    out.fact(
        "workvm.plan",
        {"step": "volume", "action": planned_volume, "path": accounts.HOME_ROOT, "quota": "none"},
    )
    out.fact("workvm.plan", {"step": "images", "path": f"{accounts.HOME_ROOT}/images"})
    used = _ids(run, "/Users", "UniqueID") | _ids(run, "/Groups", "PrimaryGroupID")
    group = accounts.group_name(config.vm_prefix)
    gid = _group_gid(run, group)
    out.fact("workvm.plan", {"step": "group", "action": "present" if gid is not None else "create", "name": group})
    used.add(gid if gid is not None else accounts.free_uid(used))
    slots = _plan_slots(run, planned, used)
    missing = sum(1 for _, account, _ in planned if _uid(run, account) is None)
    out.fact("workvm.plan", {"step": "accounts", "count": len(slots), "create": missing})
    out.fact("workvm.plan", {"step": "wrapper", "path": accounts.WRAPPER_PATH})
    out.fact("workvm.plan", {"step": "sudoers", "path": accounts.SUDOERS_PATH})
    for step in firewall.install_plan(slots, args.bandwidth_mbit):
        out.fact("workvm.plan.firewall", _step_fact(step))
    out.fact(
        "workvm.plan",
        {
            "main_ruleset": "untouched",
            "pf_conf": "untouched",
            "anchor": firewall.ANCHOR,
            "hook": "ok" if not problems else "missing",
        },
    )
    for code in problems:
        out.fact("workvm.plan.problem", {"code": code})
    return EXIT_FAILURE if problems else EXIT_OK


def cmd_install(args: argparse.Namespace, ctx: Any) -> int:
    if not _root(ctx):
        raise RunnerError("workvm_root_required")
    config: Config = ctx.config(require=frozenset())
    _require_slots(config)
    machine = default_machine()
    run, out = machine.run, ctx.out
    planned, known = _proven(machine, config) if args.keep_running else (_slot_accounts(config), {})
    names = [account for _, account, _ in planned]
    sudoers_text = accounts.sudoers(args.runner_account, names)
    firewall.render([], None, args.bandwidth_mbit)  # validates the bandwidth before anything changes
    if _uid(run, args.runner_account) is None:
        raise RunnerError("workvm_account_missing", "runner_account")
    problems = firewall.preflight(run)
    if args.plan:
        return _print_plan(args, ctx, config, machine, problems)
    if problems:
        raise RunnerError("workvm_firewall_unhooked", problems[0])

    if args.quota_gib is not None:  # an older call: the quota is retired and never set (#1855)
        out.fact("workvm.install", {"step": "quota", "action": "ignored", "quota_gib": args.quota_gib})
    action, repaired = _install_volume(machine)
    # the daemon may mount this volume back itself (`volume.keep_in_place`): its two commands, by this volume's UUID
    sudoers_text = accounts.sudoers(args.runner_account, names, volume_commands=volume.daemon_commands(repaired.uuid))
    out.fact(
        "workvm.install",
        {
            "step": "volume",
            "action": action,
            "path": accounts.HOME_ROOT,
            "fstab": repaired.fstab,
            "mount": repaired.mount,
        },
    )
    images = f"{accounts.HOME_ROOT}/images"  # service.IMAGES_DIR: the runner writes clone templates, slots read
    owner = ["/usr/sbin/chown", args.runner_account, images]
    _run_all(run, [["/bin/mkdir", "-p", images], owner, ["/bin/chmod", "0755", images]])
    out.fact("workvm.install", {"step": "images", "path": images})

    used = _ids(run, "/Users", "UniqueID") | _ids(run, "/Groups", "PrimaryGroupID")
    group, gid, action = _install_group(run, config.vm_prefix, used)
    used.add(gid)
    out.fact("workvm.install", {"step": "group", "action": action, "name": group, "gid": gid})

    slots, created = _install_accounts(machine, planned, group, gid, used, known=known)
    out.fact("workvm.install", {"step": "accounts", "count": len(slots), "created": created})

    if not accounts.sudoers_check(machine.run_input, sudoers_text):
        raise RunnerError("workvm_sudoers_invalid")
    # HOT-57: accounts an earlier install made slots and this one no longer names (fewer slots, e.g. after the slot
    # number followed the RAM). The wrapper and sudoers first stop letting the runner act as them (no new VM can
    # start there), then their processes - their VMs - end, while the old anchor still names them; the new anchor
    # blocks them entirely. The running daemon keeps its slot number until it restarts: starts there fail meanwhile.
    retired = _retired(config, run, len(planned))
    wrapped = {slot.account: slot.uid for slot in slots}  # the UIDs written in: no lookup per call
    if args.keep_running:
        _refuse_retiring(machine, wrapped, retired)
    machine.write_file(accounts.WRAPPER_PATH, accounts.wrapper_script(wrapped), 0o755)
    out.fact("workvm.install", {"step": "wrapper", "path": accounts.WRAPPER_PATH})
    machine.write_file(accounts.SUDOERS_PATH, sudoers_text, 0o440)
    out.fact("workvm.install", {"step": "sudoers", "path": accounts.SUDOERS_PATH})
    _stop_slots(run, [account for account, _ in retired])
    out.fact("workvm.install", {"step": "retired", "count": len(retired)})

    plan = firewall.install_plan(slots, args.bandwidth_mbit, retired=[uid for _, uid in retired])
    # the maintenance daemon leaves the watcher alone while it is reloaded and verified (`firewall.watcher_lock`)
    with machine.watcher_lock():
        firewall.apply(plan, run, machine.write_file, machine.read_file, machine.remove_file, sleep=machine.sleep)
        out.fact("workvm.install", {"step": "firewall", "steps": len(plan), "anchor": firewall.ANCHOR})
        # success only with a running watcher whose anchor is the rendered one (HOT-57); otherwise the error names
        # why; the retired accounts' block rules must be loaded too
        status = firewall.verify(
            run,
            machine.watcher_state,
            slots,
            args.bandwidth_mbit,
            machine.sleep,
            retired=[uid for _, uid in retired],
        )
    out.fact("workvm.install", {"step": "watcher", "state": "ok", "egress": status.egress or "-"})
    out.fact("workvm.install", {"result": "ok", "slots": len(slots)})
    return EXIT_OK


def _unquota_host(machine: Machine) -> unquota.Host:
    return unquota.Host(
        run=machine.run,
        read_file=lambda path: _read_or_none(machine, path),
        write_file=machine.write_file,
        repair=lambda: _repaired(machine),
    )


def _refuse_running(machine: Machine, retired: Sequence[str]) -> None:
    """An installation no person started ends no VM: `workvm_slots_busy` while a retired account runs one (or anything
    else but macOS's per-user services, `unquota.running`), also when that cannot be told."""
    try:
        busy = unquota.running(_unquota_host(machine), retired)
    except RunnerError:
        raise RunnerError("workvm_slots_busy", "unknown") from None
    if busy:
        raise RunnerError("workvm_slots_busy", busy[0])


def _served(
    machine: Machine, planned: Sequence[tuple[int, str, int]]
) -> tuple[Sequence[tuple[int, str, int]], dict[str, int]]:
    """The slots an installation no person started keeps, and the UIDs it saw while it looked, which are never looked up
    again: a later lookup without an answer would make the account anew. The slots are those of `planned` a runner
    counts at its start (`service.installed_slots`: from the first one on, as the installed wrapper names them). A
    slot more would load an anchor the runner that just started does not know (`anchor_mismatch`), and it would end
    every work VM; so more slots come only with `agent-runner workvm install`, before a restart. Without a wrapper
    those whose account exists, or all of `planned` on a device where none is installed yet. Beside a wrapper that
    names none of them (another `vm_prefix`) or that has no table (an older installation), or beside an installed
    boundary whose wrapper is gone, nobody can tell which slots serve: `workvm_slots_busy unknown`."""
    wrapper = _read_or_none(machine, accounts.WRAPPER_PATH)
    named = accounts.wrapper_accounts(wrapper or "")
    if named is None and (wrapper is not None or machine.exists(firewall.ANCHOR_PATH)):
        raise RunnerError("workvm_slots_busy", "unknown")
    kept: list[tuple[int, str, int]] = []
    seen: dict[str, int] = {}
    for slot in planned:
        account = slot[1]
        if named is None and (uid := _uid(machine.run, account)) is not None:
            seen[account] = uid
        if account not in (seen if named is None else named):
            break
        kept.append(slot)
    if not kept and wrapper is not None:
        raise RunnerError("workvm_slots_busy", "unknown")
    return kept or planned, seen


def _require_known(machine: Machine, found: Mapping[str, int]) -> None:
    """A lookup without an answer looks like a missing account. `workvm_slots_busy unknown` unless `found` (account:
    UID) holds every slot the installed wrapper names, with its UID, and every UID the installed anchor blocks: a slot
    left out would change the boundary without a word."""
    named = accounts.wrapper_accounts(_read_or_none(machine, accounts.WRAPPER_PATH) or "") or {}
    blocked = firewall.retired_uids(_read_or_none(machine, firewall.ANCHOR_PATH) or "")
    if any(found.get(account) != uid for account, uid in named.items()) or not blocked <= set(found.values()):
        raise RunnerError("workvm_slots_busy", "unknown")


def _there(
    machine: Machine, config: Config, planned: Sequence[tuple[int, str, int]], seen: Mapping[str, int]
) -> tuple[list[tuple[str, int]], list[tuple[str, int]]]:
    """The accounts (account, UID) that exist of `planned`, those of `seen` (`_served`) without another lookup, and
    beyond it (`_retired`), proven (`_require_known`)."""
    looked = [(account, seen.get(account) or _uid(machine.run, account)) for _, account, _ in planned]
    slots = [(account, uid) for account, uid in looked if uid is not None]
    retired = _retired(config, machine.run, len(planned))
    _require_known(machine, dict([*slots, *retired]))
    return slots, retired


def _proven(machine: Machine, config: Config) -> tuple[Sequence[tuple[int, str, int]], dict[str, int]]:
    """The slots of an installation no person started (`_served`) and the UIDs of those that are there, before it
    changes anything: a slot whose lookup gave no answer would be made anew."""
    planned, seen = _served(machine, _slot_accounts(config))
    slots, _ = _there(machine, config, planned, seen)
    return planned, dict(slots)


def _refuse_retiring(machine: Machine, slots: Mapping[str, int], retired: Sequence[tuple[str, int]]) -> None:
    """Right before the boundary changes: the accounts are looked at again, and none that goes runs a VM."""
    _require_known(machine, {**slots, **dict(retired)})
    _refuse_running(machine, [account for account, _ in retired])


def check_slots(ctx: Any, *, restarts: bool = True) -> int:
    """Read-only, before a device that updates itself restarts its runner: the new runner counts the installed slots
    the settings on disk allow (`_served`; a changed memory reserve counts from a restart), and with fewer slots, or
    with one the loaded anchor blocks as retired, it finds another boundary than its own (`anchor_mismatch`) and ends
    every work VM until `install` ran. `workvm_slots_busy` while any slot account runs one, also when that cannot be
    told. Settings that allow more slots than are installed change none (`_served`).

    Without a restart (`restarts` false: the runner already runs the release) `install` would load an anchor the
    runner, which still counts the slots of its start, does not know: it would end every work VM and start none until
    a restart. So another number of slots is `workvm_slots_changed` then, whether a VM runs or not."""
    if not _root(ctx):
        raise RunnerError("workvm_root_required")
    config: Config = ctx.config(require=frozenset())
    _require_slots(config)
    machine = default_machine()
    slots, retired = _there(machine, config, *_served(machine, _slot_accounts(config)))
    blocked = firewall.retired_uids(_read_or_none(machine, firewall.ANCHOR_PATH) or "")
    leaving = [account for account, uid in retired if uid not in blocked]
    changed = [*leaving, *(account for account, uid in slots if uid in blocked)]
    if changed and not restarts:
        raise RunnerError("workvm_slots_changed", changed[0])
    if changed:
        _refuse_running(machine, [*(account for account, _ in slots), *leaving])
    ctx.out.fact("workvm.check", {"result": "ok", "slots": len(slots), "leaving": len(leaving)})
    return EXIT_OK


def cmd_idle(args: argparse.Namespace, ctx: Any) -> int:
    """Read-only, before the release command installs with `--from` slots: `install` ends whatever runs in the slot
    accounts beyond them (`_retired`), so `workvm_slots_busy` while one of them runs a VM, also when that cannot be
    told (`_require_known`, `_refuse_running`)."""
    if not _root(ctx):
        raise RunnerError("workvm_root_required")
    config: Config = ctx.config(require=frozenset())
    _require_slots(config)
    machine = default_machine()
    kept = accounts.slot_accounts(config.vm_prefix, args.first, config.workvm_ssh_port_base)
    _, retired = _there(machine, config, kept, {})
    _refuse_running(machine, [account for account, _ in retired])
    ctx.out.fact("workvm.idle", {"result": "ok", "slots": args.first, "beyond": len(retired)})
    return EXIT_OK


def _retired(config: Config, run: firewall.Run, count: int) -> list[tuple[str, int]]:
    """The slot accounts beyond the first `count` that exist (account, UID): left by an earlier install with more."""
    found: list[tuple[str, int]] = []
    for _, account, _ in accounts.slot_accounts(config.vm_prefix, firewall.MAX_SLOTS, config.workvm_ssh_port_base)[
        count:
    ]:
        uid = _uid(run, account)
        if uid is not None:
            found.append((account, uid))
    return found


def cmd_unquota(args: argparse.Namespace, ctx: Any) -> int:
    """`workvm unquota` (`agent_runner.workvm.unquota`): the plan by default; `--run` and `--rollback` change the
    volumes. One fact `runner.workvm.unquota ...` each; then `workvm install` writes the sudoers rule for the serving
    volume's UUID."""
    if not _root(ctx):
        raise RunnerError("workvm_root_required")
    config: Config = ctx.config(require=frozenset())
    _require_slots(config)
    machine = default_machine()
    names = [account for _, account, _ in _slot_accounts(config)]
    host = _unquota_host(machine)
    out = ctx.out
    if args.rollback:
        uuid = unquota.rollback(host, names)
        out.fact("workvm.unquota", {"action": "rolled_back", "serving": uuid, "next": "workvm install"})
        return EXIT_OK
    if args.run:
        found, uuid = unquota.migrate(host, names)
        out.fact(
            "workvm.unquota",
            {
                "action": "moved",
                "serving": uuid,
                "kept": unquota.OLD_NAME,
                "kept_at": unquota.KEPT,
                "copied_bytes": found.allocated,
                "skipped": ",".join(found.skipped) or "none",
                "next": "workvm install",
            },
        )
        return EXIT_OK
    found = unquota.plan(host, names)
    volume_ = found.volume
    fact: dict[str, object] = {
        "action": found.action,
        "quota_bytes": 0 if volume_ is None else volume_.quota,
        "allocated_bytes": found.allocated,
        "free_bytes": found.free,
        "skipped": ",".join(found.skipped) or "none",
    }
    if found.reasons:
        fact["reasons"] = ",".join(found.reasons)
    out.fact("workvm.unquota.plan", fact)
    return EXIT_FAILURE if found.action == "blocked" else EXIT_OK


def _read_or_none(machine: Machine, path: str) -> str | None:
    try:
        return machine.read_file(path)
    except FileNotFoundError:
        return None


def _repaired(machine: Machine) -> volume.Repair:
    """The `fstab` entry and mount point of the volume named `accounts.VOLUME_NAME` (`volume.repair`); a repair that
    finds no such volume is an error of the swap (`unquota` then restores)."""
    found = volume.repair(machine.run, machine.read_file, machine.write_file)
    if found is None:
        raise RunnerError("workvm_unquota", "fstab")
    return found


def cmd_uninstall(args: argparse.Namespace, ctx: Any) -> int:
    """Remove everything `install` created and check that it is gone (the main ruleset is never loaded)."""
    if not _root(ctx):
        raise RunnerError("workvm_root_required")
    config: Config = ctx.config(require=frozenset())
    _require_slots(config)
    machine = default_machine()
    run, out = machine.run, ctx.out
    current = _slot_accounts(config)
    # with the accounts an earlier, larger install left (HOT-57): none of them keeps a VM or stays behind
    names = [account for _, account, _ in current] + [name for name, _ in _retired(config, run, len(current))]
    _stop_slots(run, names)  # while the filter still holds: no VM runs unfiltered after the flush
    plan = firewall.uninstall_plan()
    with machine.watcher_lock():  # the maintenance daemon must not load the watcher again in between
        firewall.apply(plan, run, machine.write_file, machine.read_file, machine.remove_file, sleep=machine.sleep)
    out.fact("workvm.uninstall", {"step": "firewall", "steps": len(plan), "anchor": firewall.ANCHOR})
    _stop_slots(run, names)  # whatever started in between
    removed = 0
    for account in names:
        if _uid(run, account) is not None:
            _run_all(run, [accounts.delete_command(account)])
            removed += 1
    out.fact("workvm.uninstall", {"step": "accounts", "count": len(names), "removed": removed})
    group = accounts.group_name(config.vm_prefix)
    group_action = "absent"
    if _group_gid(run, group) is not None:
        _run_all(run, [accounts.delete_group_command(group)])
        group_action = "removed"
    out.fact("workvm.uninstall", {"step": "group", "action": group_action, "name": group})
    for path in (accounts.WRAPPER_PATH, accounts.SUDOERS_PATH):
        machine.remove_file(path)
    out.fact("workvm.uninstall", {"step": "files", "wrapper": accounts.WRAPPER_PATH, "sudoers": accounts.SUDOERS_PATH})
    volume_action = "kept" if args.keep_volume else "absent"
    if not args.keep_volume and machine.is_mount(accounts.HOME_ROOT):
        _run_all(run, [accounts.delete_volume_command()])
        volume_action = "removed"
    if not args.keep_volume:
        machine.remove_dir(accounts.HOME_ROOT)  # the mount point `install` created (only when empty)
        _drop_fstab_entry(machine)
    out.fact("workvm.uninstall", {"step": "volume", "action": volume_action, "path": accounts.HOME_ROOT})
    left = _left_over(machine, names, group, with_volume=not args.keep_volume)
    for code in left:
        out.fact("workvm.uninstall.problem", {"code": code})
    out.fact("workvm.uninstall", {"result": "ok" if not left else "incomplete"})
    return EXIT_FAILURE if left else EXIT_OK


def _fstab(machine: Machine) -> str:
    try:
        return machine.read_file(volume.FSTAB)
    except FileNotFoundError:
        return ""


def _drop_fstab_entry(machine: Machine) -> None:
    """Remove the entry of the slot homes' mount point from `/etc/fstab` (the volume is gone)."""
    text = _fstab(machine)
    kept = volume.without_entry(text)
    if kept != text:
        machine.write_file(volume.FSTAB, kept, volume.FSTAB_MODE)


def _stop_slots(run: firewall.Run, names: Sequence[str]) -> None:
    """Kill every process of the slot accounts (their VMs); none running is fine."""
    for account in names:
        run([firewall.PKILL, "-KILL", "-u", account], accounts.COMMAND_TIMEOUT)


def _left_over(machine: Machine, names: Sequence[str], group: str, *, with_volume: bool) -> list[str]:
    """What an uninstall left behind (empty = the state before `install`)."""
    run = machine.run
    left: list[str] = []
    anchor = run((firewall.PFCTL, "-a", firewall.ANCHOR, "-sr"), firewall.PFCTL_TIMEOUT)
    if anchor.stdout.strip():
        left.append("anchor_rules")
    files = (
        firewall.DAEMON_PATH,
        firewall.WATCH_PATH,
        firewall.ANCHOR_PATH,
        firewall.ANCHOR_UP_PATH,
        firewall.ANCHOR_SAMPLE_PATH,
        firewall.STATE_PATH,
        accounts.WRAPPER_PATH,
        accounts.SUDOERS_PATH,
    )
    left += [f"file:{path}" for path in files if machine.exists(path)]
    left += [f"account:{name}" for name in names if _uid(run, name) is not None]
    if _group_gid(run, group) is not None:
        left.append(f"group:{group}")
    if firewall.without_legacy_lines(machine.read_file(firewall.PF_CONF)) != machine.read_file(firewall.PF_CONF):
        left.append("pf_conf")
    if with_volume and machine.is_mount(accounts.HOME_ROOT):
        left.append("volume")
    elif with_volume and machine.exists(accounts.HOME_ROOT):
        left.append(f"dir:{accounts.HOME_ROOT}")
    if with_volume and volume.without_entry(_fstab(machine)) != _fstab(machine):
        left.append("fstab")
    return left


def cmd_prove(_args: argparse.Namespace, ctx: Any) -> int:
    """`runner.workvm.proof state=proven|occupied|failed cause=<proof.CAUSES|proof.OCCUPIED|-> seconds=<n>`; exit 1 when
    failed. `occupied`: running test runs hold the room (`proof.OCCUPIED`)."""
    from agent_runner.operations.cli import connect  # noqa: PLC0415 - `main` runs without the runner's packages
    from agent_runner.vm import cli as vm_cli  # noqa: PLC0415 - as above
    from agent_runner.workvm import proof  # noqa: PLC0415 - as above

    config: Config = ctx.config(require=frozenset())
    started = time.monotonic()
    with vm_cli.existing_store(config, ctx) as dsn, connect(dsn) as conn:
        cause = proof.ask(conn, time.monotonic, time.sleep)
    state = {None: "proven", proof.OCCUPIED: "occupied"}.get(cause, "failed")
    fact = {"state": state, "cause": cause or "-", "seconds": int(time.monotonic() - started)}
    ctx.out.fact("workvm.proof", fact)
    return EXIT_FAILURE if state == "failed" else EXIT_OK


def _image_log(config: Config) -> Callable[[str], None]:
    from agent_runner.identity import ensure_private_dir  # noqa: PLC0415 - `main` runs without the runner's packages
    from agent_runner.vm import cli as vm_cli  # noqa: PLC0415 - as above

    def log(text: str) -> None:
        ensure_private_dir(config.log_dir)
        descriptor = os.open(
            config.log_dir / vm_cli.IMAGE_LOG, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600
        )
        with os.fdopen(descriptor, "a", encoding="utf-8") as handle:
            handle.write(text)

    return log


def cmd_image_build(args: argparse.Namespace, ctx: Any) -> int:
    from agent_runner.identity import ensure_private_dir  # noqa: PLC0415 - `main` runs without the runner's packages
    from agent_runner.vm import building  # noqa: PLC0415 - as above
    from agent_runner.vm import cli as vm_cli  # noqa: PLC0415 - as above
    from agent_runner.workvm import image, service  # noqa: PLC0415 - as above

    config: Config = ctx.config(require=frozenset())
    ensure_private_dir(config.home)
    ensure_private_dir(config.tmp_dir)

    def announce(name: str, fields: dict[str, str | int | bool]) -> None:
        ctx.out.fact(name, fields)

    with (
        building.building(config.home),
        vm_cli.store(config, ctx) as dsn,
        tempfile.TemporaryDirectory(dir=config.tmp_dir, prefix="workvm-image-") as scratch,
    ):
        lima = image_lima(config, ctx.host.env)
        export_dir = None if config.workvm_slots_self else service.IMAGES_DIR
        builder = image.Builder(
            lima=lima,
            template=config.workvm_template or service.default_template(),
            scratch=Path(scratch),
            register=lambda name, at: image.register_ready(dsn, name, at),
            export_dir=export_dir,
            announce=announce,
            log=_image_log(config),
        )
        built = builder.build(args.name)
        image.retire_superseded(dsn, lima, export_dir, announce)
    ctx.out.fact("workvm.image", {"name": built.name, "state": "ready", "seconds": f"{built.seconds:.3f}"})
    return EXIT_OK


def work_vms_enabled(config: Config) -> bool:
    """The device runs work VMs: self mode, or its slot accounts are installed (`doctor.cli.workvm_slots`)."""
    from agent_runner.doctor.cli import workvm_slots  # noqa: PLC0415 - the doctor imports this area

    return workvm_slots(config) > 0


def cmd_image_list(_args: argparse.Namespace, ctx: Any) -> int:
    from agent_runner.vm import cli as vm_cli  # noqa: PLC0415 - `main` runs without the runner's packages
    from agent_runner.workvm import image, service  # noqa: PLC0415 - as above

    config: Config = ctx.config(require=frozenset())
    with vm_cli.existing_store(config, ctx) as dsn:
        rows = [] if dsn is None else image.list_images(dsn)
    tag = image.own_tag(config.workvm_template or service.default_template())
    newest_first = sorted(rows, key=lambda row: row.built_at, reverse=True)
    ready = next((row.name for row in newest_first if row.state == "ready"), None)
    ctx.out.fact(
        "workvm.image.source",
        {
            "tag": tag or "unknown",
            "ready": ready or "-",
            "state": image.freshness(tag, ready) if tag is not None else "unknown",
            "enabled": work_vms_enabled(config),
        },
    )
    for row in rows:
        ctx.out.fact(
            "workvm.image",
            {
                "name": row.name,
                "state": row.state,
                "built_at": row.built_at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            },
        )
    ctx.out.fact("workvm.images", {"count": len(rows)})
    return EXIT_OK


def main(argv: Sequence[str]) -> int:
    """`install` alone, without the runner's command line and its packages (module docstring): the facts on stdout, a
    refusal as `runner.error code=<code> [name=<name>]` on stderr with exit 1. No person started it, so it ends no
    running VM (`_refuse_running`) and adds no slot (`_served`). With `--check`, or `--check-running` when the
    runner is not restarted, it changes nothing (`check_slots`), nor with `--idle`: no slot runs a VM (`cmd_idle`)."""
    parser = argparse.ArgumentParser(prog="workvm-install")
    parser.add_argument("--runner-account", required=True)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--check-running", action="store_true")
    parser.add_argument("--idle", action="store_true")
    given = parser.parse_args(argv)
    args = argparse.Namespace(
        runner_account=given.runner_account,
        quota_gib=None,
        bandwidth_mbit=BANDWIDTH_MBIT,
        plan=False,
        keep_running=True,
    )

    def fact(name: str, fields: dict[str, object]) -> None:
        print(f"runner.{name}", *(f"{key}={value}" for key, value in fields.items()), flush=True)

    ctx = SimpleNamespace(
        host=SimpleNamespace(geteuid=os.geteuid),
        out=SimpleNamespace(fact=fact),
        config=lambda require: load_config(os.environ, platform=sys.platform, require=require),
    )
    try:
        if given.check or given.check_running:
            return check_slots(ctx, restarts=not given.check_running)
        if given.idle:
            return cmd_idle(argparse.Namespace(first=0), ctx)
        return cmd_install(args, ctx)
    except RunnerError as error:
        print(f"runner.error code={error.code}" + (f" name={error.name}" if error.name else ""), file=sys.stderr)
        return EXIT_FAILURE
