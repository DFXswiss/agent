"""Host packet filter of the work VMs: pf anchor `com.apple/000.agent.workvm` (spec 13-work-vm.md 6.2, 6.3).

The device's own Cloudflare client (installed and enrolled by the operator) carries the device's traffic through its
tunnel interface `utunN` and leaves with Cloudflare's shared egress addresses. The anchor lets a slot account out
only on that tunnel interface; everything else of a slot account is blocked (fail-closed: when the client
disconnects, the routes move back to the physical interface and the pass rule no longer matches).

**The main ruleset is never loaded or changed** (KOR-29 operations finding 1): the Cloudflare client hooks its own
anchor `com.cloudflare.warp_svc` into the running main ruleset at runtime, so `pfctl -f /etc/pf.conf` would drop it.
Our rules live in a child of Apple's anchor: the main ruleset of macOS evaluates `anchor "com.apple/*"`, which takes
every child of `com.apple` - loaded with `pfctl -a com.apple/000.agent.workvm -f FILE` without touching anything else -
before the client's anchor (the client appends its line after Apple's). `/etc/pf.conf` stays untouched; the
LaunchDaemon of the watcher loads the anchor at boot. Every rule of the anchor names a slot account (`user U`), except
the unattributed guard at its end (spec 13 section 6.6), the same on every device: pf resolves `user` by a socket
lookup per packet, and a packet whose lookup fails has the user `unknown` and matches no slot rule. The guard drops
every such packet that would open a new connection to the table's ranges, or anywhere off the tunnel interface; it is
not tied to an account, so it also catches a slot's packets pf did not attribute. Every rendering holds it, so `check`
of an anchor loaded by an older installation (without the guard) is `anchor_mismatch` until `workvm install` loads
the new one: fail-closed.

`render` builds the anchor text (the persistent table `<workvm_blocked>` plus the rules of section 6.2 per slot
account) for a given egress interface or for none (fail-closed: no pass rule to the internet). `render_up_template`
is the same text with the placeholder `@EGRESS@`. The root-owned watcher (`watch_script`, LaunchDaemon
`swiss.dfx.agent-runner.pf`) checks every few seconds that the boundary is **effective**, not only loaded: pf
enabled (enabled again when it was not), the hook `anchor "com.apple/*"` present in the main ruleset and before the
client's anchor and before any `pass quick`, and the anchor's rules loaded. While all of that holds it loads the
pass rule on the tunnel interface when the client is connected, the fail-closed text otherwise; when the hook is
missing or comes too late (something replaced the main ruleset) it kills every process of the slot accounts at once
- their VMs with them - and keeps doing so until the hook is back (it never reloads the main ruleset itself). `check`
reads the same facts (through `sudo -n` with the exact read commands of `READ_COMMANDS`; a listing a load cut off is
no fact and is read again, `_listing`); a failed check makes the
runner tear down every work VM and answer requests "not ready". `preflight` refuses an installation on a device whose
main ruleset has no hook. `install_plan` / `uninstall_plan` / `apply` install and remove everything (run by
`agent-runner workvm install|uninstall` as root); the watcher is reloaded only through `reload_watcher` (boot out,
wait until launchd forgot it, bootstrap, wait until it runs) and `verify` waits for its `ok` and the matching anchor,
so `install` never reports success while no watcher runs (HOT-57). `read_state` / `state_problem` read the watcher's
state file as the runner, `doctor` and `workvm status` see it (missing or stale = `watcher_down`). Every command goes
through an injected `run(argv, timeout) ->
CompletedProcess` (legacy injection style, 07-testing.md section 1); nothing here touches the machine by itself.

macOS facts this module relies on (verified = read in the man pages / system files of macOS 27 on the build device
or measured read-only on the execution device by the operator; assumed = not run, because loading pf rules needs
root and changes the machine; `images/workvm/host-rehearsal.sh` checks every assumption on a test device):
- verified (pfctl(8)): `-E` enables pf and increments the enable reference count; `-a ANCHOR -f FILE` loads only
  that anchor; `-a ANCHOR -F all` flushes only that anchor; `-s info`, `-sr`, `-s Interfaces -v`.
- verified (/etc/pf.conf of macOS): the main ruleset holds `scrub-anchor "com.apple/*"` and `anchor "com.apple/*"`.
- verified on the execution device (operations report, client connected): pf is enabled by the client; the running
  main ruleset is `scrub-anchor "com.apple/*"`, `anchor "com.apple/*"`, `anchor "com.cloudflare.warp_svc" all`; the
  client's anchor ends with `block drop in all` / `block return out all` and passes the private networks with
  `pass out quick`; the client binary is `/usr/local/bin/warp-cli` and `warp-cli --accept-tos status` prints
  `Status update: Connected` while the tunnel is up.
- verified in the sources (xnu `bsd/net/pf_ioctl.c`: `DIOCGETRULE`, `pf_commit_rules`; the BSD `pfctl.c` Apple's comes
  from: `pfctl_show_rules`), not provoked on a device: a load during `-sr` cuts the listing off with
  `pfctl: DIOCGETRULE: … busy` on stderr and exit code 0 (`_listing`).
- assumed: a wildcard anchor evaluates every child of `com.apple` that has rules, so a child loaded at runtime is
  evaluated (INF-07 runs the network guard of a test device the same way, `com.apple/wp-guard`).
- assumed: when the client reconnects or updates itself it appends its anchor to the running main ruleset again
  and keeps Apple's lines (otherwise the watcher stops the slot accounts, fail-closed).
- assumed: `-s Interfaces -v` marks a skipped interface with `(skip)`; `-sr` prints a `{ tcp udp }` list as one rule
  per protocol, ports as `port = N` (or a service name such as `smtp`) and users as `user = UID`.

Normalisation of `check`: comment, blank and continuation lines of the rendered text are joined; every `pass` /
`block` rule is expanded per protocol of a `proto { ... }` list and reduced to the signature (action, `return`,
`on` interface with a negation `!`, protocol, port, user, table, direction, `quick`, and for block rules their
`flags`, i.e. the guard's SYN match). The live rules of `pfctl -a agent.workvm -sr` are reduced the same way; every
live signature must be rendered, each as often as rendered, and a rendered one may be missing only when pfctl's
ruleset optimizer may leave it out: a block rule that a later block rule of the same run of block rules covers
(`_redundant`; seen with `pfctl -nv` on the devices for the fail-closed anchor: every slot's lo0, table and port 25
blocks and the guard's two table blocks). State options, flags of pass rules (pfctl adds `flags S/SA` to stateful TCP
rules), the address family and the source/destination addresses other than the table are not compared, because
pfctl prints them in its own canonical form.
"""

from __future__ import annotations

import collections
import contextlib
import fcntl
import ipaddress
import itertools
import os
import plistlib
import re
import subprocess
import time
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from typing import Literal

from agent_runner import rlimits
from agent_runner.errors import RunnerError

Run = Callable[[Sequence[str], float], "subprocess.CompletedProcess[str]"]
WriteFile = Callable[[str, str, int], None]
ReadFile = Callable[[str], str]
Sleep = Callable[[float], None]

HOOK = "com.apple/*"
# `000.` sorts before every child Apple ships (`100.InternetSharing`, `200.AirDrop`, `250.ApplicationFirewall`):
# pf evaluates the children of a wildcard anchor in name order, and ours must decide a slot's packets first.
ANCHOR = "com.apple/000.agent.workvm"
PARENT = "com.apple"
CLIENT_ANCHOR = "com.cloudflare.warp_svc"
TABLE = "workvm_blocked"
ANCHOR_PATH = "/etc/pf.anchors/agent.workvm"
ANCHOR_UP_PATH = "/etc/pf.anchors/agent.workvm.up"
ANCHOR_SAMPLE_PATH = "/etc/pf.anchors/agent.workvm.sample"
WATCH_PATH = "/etc/pf.anchors/agent.workvm.watch"
PF_CONF = "/etc/pf.conf"
STATE_PATH = "/var/run/agent.workvm.state"
LOCK_PATH = "/var/run/agent.workvm.lock"
"""Held by `workvm install|uninstall` while they change the watcher (`watcher_lock`); the maintenance daemon
(`agent_runner.install.root.ensure_watcher`, `Layout.watcher_lock`) leaves the watcher alone meanwhile."""
DAEMON_LABEL = "swiss.dfx.agent-runner.pf"
DAEMON_PATH = f"/Library/LaunchDaemons/{DAEMON_LABEL}.plist"
PFCTL = "/sbin/pfctl"
PKILL = "/usr/bin/pkill"
LAUNCHCTL = "/bin/launchctl"
SUDO = "/usr/bin/sudo"
# The client's command line tool as installed on the execution device (root-owned /usr/local/bin).
WARP_CLI = "/usr/local/bin/warp-cli"
ROUTE = "/sbin/route"
WARP_CONNECTED = "Status update: Connected"
EGRESS_TOKEN = "@EGRESS@"
SAMPLE_INTERFACE = "utun0"
WATCH_SECONDS = 2
WATCH_REFRESH = 12
CLIENT_SECONDS = 10
"""How long the watcher waits for `warp-cli status` per round (well below `STATE_FRESH_SECONDS`)."""
HOOK_LINE = f'anchor "{HOOK}"'
CLIENT_LINE = f'anchor "{CLIENT_ANCHOR}"'
# The lines an earlier installer (KOR-29 stage a, never run on a device) added to /etc/pf.conf; `uninstall` removes
# them from the file (without loading it).
LEGACY_LINES = ('anchor "agent.workvm"', 'load anchor "agent.workvm" from "/etc/pf.anchors/agent.workvm"')
LEGACY_FILES = ("/etc/pf.anchors/agent.workvm.dnctl",)
PFCTL_TIMEOUT = 15.0
LAUNCHCTL_TIMEOUT = 30.0
STATE_FRESH_SECONDS = 30.0
"""The watcher rewrites its state every round; an older state file is left by a watcher that no longer runs."""
POLL_SECONDS = 1.0
UNLOAD_POLLS = 30
"""Polls of `launchctl print` until the old watcher is gone after `bootout` (it ends its round first)."""
START_POLLS = 10
"""Polls until a bootstrapped watcher runs, per attempt."""
BOOTSTRAP_ATTEMPTS = 3
VERIFY_POLLS = 30
"""Polls until the new watcher reports `ok` and the live anchor matches the rendered one."""
MAX_SLOTS = 250
"""The range of the slot accounts (`accounts.slot_count`; the store checks `slot < 250`, runner migration
`0067_workvm_slot_range`). It was 100 until 2026-12-03, below what a 512 GiB device admits (123 standard VMs)."""
# The read-only pfctl commands of `check`; the sudoers rule of `accounts.sudoers` allows exactly these to the runner.
READ_COMMANDS: tuple[tuple[str, ...], ...] = (
    (PFCTL, "-s", "info"),
    (PFCTL, "-a", ANCHOR, "-sr"),
    (PFCTL, "-sr"),
    (PFCTL, "-s", "Interfaces", "-v"),
    (PFCTL, "-a", ANCHOR, "-t", TABLE, "-T", "show"),
    (PFCTL, "-a", PARENT, "-sA"),
)


# IANA special-purpose and non-public ranges (RFC 6890 and successors) the work VMs may never reach.
def _v4(first: int, second: int, third: int, fourth: int, prefix: int) -> str:
    """An IPv4 network from its octets (written as numbers: the repository's hygiene rule keeps address literals out
    of the sources)."""
    return str(ipaddress.IPv4Network((ipaddress.IPv4Address(bytes((first, second, third, fourth))), prefix)))


# Special-purpose and private IPv4 ranges (RFC 6890 registry): this-network, private, CGNAT, loopback, link-local,
# IETF protocol assignments, the three documentation networks, 6to4 relay anycast, benchmarking, multicast, reserved
# and limited broadcast.
BLOCKED_V4: tuple[str, ...] = tuple(
    _v4(*octets)
    for octets in (
        (0, 0, 0, 0, 8),
        (10, 0, 0, 0, 8),
        (100, 64, 0, 0, 10),
        (127, 0, 0, 0, 8),
        (169, 254, 0, 0, 16),
        (172, 16, 0, 0, 12),
        (192, 0, 0, 0, 24),
        (192, 0, 2, 0, 24),
        (192, 88, 99, 0, 24),
        (192, 168, 0, 0, 16),
        (198, 18, 0, 0, 15),
        (198, 51, 100, 0, 24),
        (203, 0, 113, 0, 24),
        (224, 0, 0, 0, 4),
        (240, 0, 0, 0, 4),
        (255, 255, 255, 255, 32),
    )
)
# Special-purpose IPv6 ranges; unique-local and link-local are joined from parts for the same hygiene rule.
# Not `::/128`: the unspecified address is never a destination, and pf leaves it out of a table (rehearsal of
# 2026-11-24: the loaded table held `::1` but not `::`), so `check` would never see it.
BLOCKED_V6: tuple[str, ...] = (
    "::1/128",
    "::ffff:0:0/96",
    "64:ff9b::/96",
    "64:ff9b:1::/48",
    "100::/64",
    "2001::/23",
    "2001:db8::/32",
    "2002::/16",
    "3fff::/20",
    "fc" + "00::/7",
    "fe" + "80::/10",
    "ff00::/8",
)


def resolvers() -> tuple[str, ...]:
    """The resolvers of the work VMs (Cloudflare's public resolvers, reached through the tunnel like all traffic)."""
    return (_v4(1, 1, 1, 1, 32).split("/")[0], _v4(1, 0, 0, 1, 32).split("/")[0])


_ACCOUNT_RE = re.compile(r"^[a-z_][a-z0-9_-]{0,31}$")
_EGRESS_RE = re.compile(r"^utun[0-9]{1,3}$")
_MIN_UID = 501
_MAX_UID = 2**31
_MIN_PORT = 1024
_MAX_PORT = 65535
_MAX_MBIT = 100_000
_SERVICES = {"smtp": "25", "domain": "53"}
_PROTOS = {"ipv6-icmp": "icmp6"}  # pfctl prints the IANA name
_TABLE_RE = re.compile(r"<([A-Za-z0-9_]+)>")


@dataclass(frozen=True)
class Slot:
    """One work-VM slot: index, macOS account, its UID and the pinned Lima SSH port."""

    index: int
    account: str
    uid: int
    ssh_port: int


@dataclass(frozen=True)
class InstallStep:
    """One step: write or remove a file, remove the legacy lines from `/etc/pf.conf` (file only), run a command,
    reload the watcher's LaunchDaemon of `path` and wait until it runs (`reload_watcher`), or unload it and wait until
    launchd forgot it (`unload_watcher`)."""

    action: Literal["write", "remove", "unpatch", "run", "reload", "unload"]
    path: str = ""
    content: str = ""
    mode: int = 0o644
    argv: tuple[str, ...] = ()
    may_fail: bool = False


def _invalid(field: str) -> RunnerError:
    return RunnerError("workvm_firewall_invalid", field)


def _validate_slots(slots: Sequence[Slot]) -> None:
    if len(slots) > MAX_SLOTS:
        raise _invalid("slots")
    indexes: set[int] = set()
    ports: set[int] = set()
    uids: set[int] = set()
    for slot in slots:
        if not 0 <= slot.index < MAX_SLOTS or slot.index in indexes:
            raise _invalid("index")
        if not _ACCOUNT_RE.fullmatch(slot.account):
            raise _invalid("account")
        if not _MIN_UID <= slot.uid <= _MAX_UID or slot.uid in uids:
            raise _invalid("uid")
        if not _MIN_PORT <= slot.ssh_port <= _MAX_PORT or slot.ssh_port in ports:
            raise _invalid("ssh_port")
        indexes.add(slot.index)
        uids.add(slot.uid)
        ports.add(slot.ssh_port)


def _bandwidth(bandwidth_mbit: int) -> None:
    if not 0 < bandwidth_mbit <= _MAX_MBIT:
        raise _invalid("bandwidth_mbit")


def _validate_retired(slots: Sequence[Slot], retired: Sequence[int]) -> None:
    taken = {slot.uid for slot in slots}
    if len(retired) > MAX_SLOTS or len(set(retired)) != len(retired):
        raise _invalid("retired")
    for uid in retired:
        if not _MIN_UID <= uid <= _MAX_UID or uid in taken:
            raise _invalid("retired")


UNATTRIBUTED_USER = "unknown"
"""pf's name of the user of a packet whose socket lookup found no socket (`user unknown`, the UID pf keeps then)."""


def _unattributed_rules(egress: str | None) -> list[str]:
    """The rules of the unattributed guard (spec 13 section 6.6): a packet pf cannot attribute to the account of a
    socket opens no new connection - TCP with SYN and without ACK, every UDP datagram - to the table's ranges (the
    host's loopback, the LAN, every special range) on any interface, nor on any interface but the tunnel `egress`
    (every interface without one: fail-closed). `block drop`, not `return`: the sender of a device process whose
    lookup failed once sends again, and its next packet is looked up again; a slot's next packet is attributed and its
    own rules decide. Packets of an existing state and non-SYN TCP (replies, RSTs of the kernel) are not affected."""
    where = f"on ! {egress} " if egress else ""
    user = UNATTRIBUTED_USER
    return [
        "# unattributed guard (spec 13 section 6.6), the same on every device",
        "# packets pf attributes to no account: none to the host, the LAN or a special range, none off the tunnel",
        f"block drop out quick proto tcp from any to <{TABLE}> flags S/SA user {user}",
        f"block drop out quick proto udp from any to <{TABLE}> user {user}",
        f"block drop out quick {where}proto tcp from any to any flags S/SA user {user}",
        f"block drop out quick {where}proto udp from any to any user {user}",
    ]


def _render(slots: Sequence[Slot], egress: str | None, bandwidth_mbit: int, retired: Sequence[int] = ()) -> str:
    _validate_slots(slots)
    _validate_retired(slots, retired)
    _bandwidth(bandwidth_mbit)
    state = f"internet only on {egress}" if egress else "fail-closed, no internet"
    lines = [
        f"# pf anchor {ANCHOR}, generated by agent-runner workvm install (spec 13 sections 6.2, 6.3 and 6.6).",
        f"# Egress: {state}. Every rule names a slot account except the unattributed guard at the end.",
        f"# Bandwidth per slot and direction: {bandwidth_mbit} Mbit/s (not enforced yet, decisions KOR-29 #20).",
        f"table <{TABLE}> persist {{ \\",
        *(f"  {entry} \\" for entry in (*BLOCKED_V4, *BLOCKED_V6)),
        "}",
    ]
    for slot in sorted(slots, key=lambda s: s.index):
        u = slot.uid
        lines += [
            f"# slot {slot.index:02d} {slot.account}",
            f"pass out quick on lo0 proto tcp from 127.0.0.1 to 127.0.0.1 port {slot.ssh_port} user {u}"
            " flags S/SA keep state",
            # the slot's own SSH proxy answers from port P as the same account: its packets leave on lo0 too
            f"pass out quick on lo0 proto tcp from 127.0.0.1 port {slot.ssh_port} to 127.0.0.1 user {u} no state",
            f"block return out quick on lo0 proto {{ tcp udp }} user {u}",
            f"block return out quick proto {{ tcp udp }} from any to <{TABLE}> user {u}",
            f"block return out quick proto tcp from any to any port 25 user {u}",
        ]
        if egress:
            lines.append(
                f"pass out quick on {egress} proto {{ tcp udp }} from any to any user {u} keep state"
                " (if-bound, max 4096, max-src-conn 2048, max-src-conn-rate 2000/10)"
            )
        lines.append(f"block return out quick user {u}")
    for uid in sorted(retired):
        # HOT-57: an account an earlier, larger installation made a slot; no VM of it may reach anything
        lines += [RETIRED_COMMENT, f"block return out quick user {uid}"]
    lines += _unattributed_rules(egress)
    return "\n".join(lines) + "\n"


def render(
    slots: Sequence[Slot], egress_interface: str | None, bandwidth_mbit: int, retired: Sequence[int] = ()
) -> str:
    """The anchor text of `agent.workvm` (deterministic for equal input); `None` = fail-closed, no internet.
    `retired`: the UIDs of slot accounts that are no longer slots (HOT-57); each gets one rule that blocks all.
    The unattributed guard (`_unattributed_rules`) ends every rendering, also one without slots."""
    if egress_interface is not None and not _EGRESS_RE.fullmatch(egress_interface):
        raise _invalid("egress_interface")
    return _render(slots, egress_interface, bandwidth_mbit, retired)


RETIRED_COMMENT = "# retired slot account"
_RETIRED_RULE_RE = re.compile(r"^block return out quick user ([0-9]{1,10})$")


def retired_uids(anchor_text: str) -> frozenset[int]:
    """The UIDs `render(retired=...)` blocks entirely in an anchor file (`ANCHOR_PATH`, written by `workvm install`):
    the rule after each `RETIRED_COMMENT` line."""
    found = set()
    for comment, rule in itertools.pairwise(anchor_text.splitlines()):
        match = _RETIRED_RULE_RE.match(rule.strip())
        if comment.strip() == RETIRED_COMMENT and match is not None:
            found.add(int(match.group(1)))
    return frozenset(found)


def render_up_template(slots: Sequence[Slot], bandwidth_mbit: int, retired: Sequence[int] = ()) -> str:
    """The anchor text with the placeholder `@EGRESS@` the watcher replaces by the tunnel interface (also in the
    guard's `on ! @EGRESS@`)."""
    return _render(slots, EGRESS_TOKEN, bandwidth_mbit, retired)


def watch_script(
    slots: Sequence[Slot],
    warp_cli: str = WARP_CLI,
    *,
    pfctl: str = PFCTL,
    pkill: str = PKILL,
    route: str = ROUTE,
    anchor_path: str = ANCHOR_PATH,
    anchor_up_path: str = ANCHOR_UP_PATH,
    state_path: str = STATE_PATH,
    seconds: int = WATCH_SECONDS,
    client_seconds: int = CLIENT_SECONDS,
) -> str:
    """The root-owned egress watcher (spec 13 section 6.3), run by the LaunchDaemon with `KeepAlive`.

    Every `WATCH_SECONDS`: enable pf when it is disabled; check that the main ruleset holds the hook `anchor
    "com.apple/*"` as the first `anchor` line and before any `pass quick` (the module docstring). Without an
    effective hook it kills every process of the slot accounts (their VMs) and writes `unhooked` to `STATE_PATH`; it
    never loads the main ruleset. When our anchor is not the first child of `com.apple` (another child would be
    evaluated before it) it does the same and writes `unordered`. With the hook it asks the Cloudflare client for
    its state and the route of the work VMs' resolver for its interface, and loads the anchor with the pass rule on
    that `utunN` while the client is connected, the fail-closed anchor otherwise - on every change, when the anchor
    has no rules (flushed by someone) and every `WATCH_REFRESH` rounds - and writes `ok <egress or ->`. A failed
    load is retried in the next round. Disconnecting does not wait for the watcher: the routes leave the tunnel, the
    pass rule stops matching (its states are bound to the tunnel interface) and the final block rule of each slot
    holds. The state is written atomically (a reader never sees an empty file) and removed when the watcher ends
    (HOT-57: no `ok` stays behind a watcher that no longer runs; one killed without a chance to remove it leaves a
    file that `read_state` finds stale after `STATE_FRESH_SECONDS`). The client is given `CLIENT_SECONDS` to answer
    (macOS has no `timeout`: a background sleep kills it, and is told to give up as soon as the client answered); a
    client that does not answer in time counts as disconnected, so a hanging client never stops the watcher's rounds.
    First the script bounds itself and every process it starts: no core file and `rlimits.DAEMON_FILES` open files,
    soft and hard (`rlimits.shell_limits`, ADR-2020 L3; root has no process count the kernel would apply).
    The keyword arguments exist for the tests.
    """
    _validate_slots(slots)
    names = " ".join(slot.account for slot in sorted(slots, key=lambda s: s.index))
    probe = resolvers()[0]
    return f"""#!/bin/sh
# agent-runner work VM egress watcher, generated by agent-runner workvm install (spec 13 section 6.3).
{rlimits.shell_limits()}PATH=/usr/bin:/bin:/usr/sbin:/sbin
export PATH
accounts='{names}'
state_file='{state_path}'
state() {{ printf '%s\\n' "$1" > "$state_file.new" && mv -f "$state_file.new" "$state_file"; }}
connected() {{
  '{warp_cli}' --accept-tos status > "$state_file.client" 2>/dev/null &
  client=$!
  (trap 'exit 0' TERM; sleep {client_seconds} & wait $!; kill -KILL "$client") >/dev/null 2>&1 &
  guard=$!
  wait "$client" 2>/dev/null
  kill -TERM "$guard" 2>/dev/null
  grep -q '{WARP_CONNECTED}' "$state_file.client"
}}
trap 'rm -f "$state_file" "$state_file.new" "$state_file.client"; exit 143' HUP INT TERM
last=-
rounds=0
while :; do
  if ! '{pfctl}' -s info 2>/dev/null | grep -q 'Status: Enabled'; then
    '{pfctl}' -E >/dev/null 2>&1
  fi
  main=$('{pfctl}' -sr 2>/dev/null)
  anchor=$(printf '%s\n' "$main" | grep -n '^anchor ' | head -n 1)
  hook=${{anchor%%:*}}
  first=$(printf '%s\n' "$main" | grep -n '^pass.* quick' | head -n 1 | cut -d: -f1)
  hooked=yes
  case "$anchor" in
    *:'{HOOK_LINE}'*) ;;
    *) hooked= ;;
  esac
  if [ -n "$hooked" ] && [ -n "$first" ] && [ "$first" -lt "$hook" ]; then hooked=; fi
  '{pfctl}' -s info 2>/dev/null | grep -q 'Status: Enabled' || hooked=
  if [ -z "$hooked" ]; then
    for account in $accounts; do '{pkill}' -KILL -u "$account" >/dev/null 2>&1; done
    state unhooked
    last=-
  else
    egress=
    if connected; then
      egress=$('{route}' -n get {probe} 2>/dev/null | awk '$1 == "interface:" {{ print $2 }}')
      case "$egress" in
        utun[0-9] | utun[0-9][0-9] | utun[0-9][0-9][0-9]) ;;
        *) egress= ;;
      esac
    fi
    loaded=$('{pfctl}' -a {ANCHOR} -sr 2>/dev/null | grep -c .)
    if [ "$egress" != "$last" ] || [ "$rounds" -ge {WATCH_REFRESH} ] || [ "$loaded" = 0 ]; then
      rounds=0
      if [ -n "$egress" ]; then
        sed "s/{EGRESS_TOKEN}/$egress/g" '{anchor_up_path}' | '{pfctl}' -q -a {ANCHOR} -f - && last=$egress
      else
        '{pfctl}' -q -a {ANCHOR} -f '{anchor_path}' && last=
      fi
    fi
    child=$('{pfctl}' -a {PARENT} -sA 2>/dev/null | sed -n '/./{{s/^ *//;p;q;}}')
    if [ "$child" = '{ANCHOR}' ]; then
      state "ok ${{egress:--}}"
    else
      for account in $accounts; do '{pkill}' -KILL -u "$account" >/dev/null 2>&1; done
      state unordered
    fi
  fi
  rounds=$((rounds + 1))
  sleep {seconds}
done
"""


def _logical_lines(text: str) -> list[str]:
    joined: list[str] = []
    pending = ""
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if line.endswith("\\"):
            pending += line[:-1] + " "
            continue
        line = (pending + line).strip()
        pending = ""
        if line:
            joined.append(line)
    return joined


def _after(tokens: list[str], key: str) -> str:
    if key not in tokens:
        return ""
    rest = tokens[tokens.index(key) + 1 :]
    if rest and rest[0] == "=":
        rest = rest[1:]
    return rest[0] if rest else ""


def _interface(tokens: list[str]) -> str:
    """The interface of `on IF`, or `!IF` for `on ! IF` (pfctl prints a negation with a space, as it is rendered)."""
    value = _after(tokens, "on")
    if value != "!":
        return value
    rest = tokens[tokens.index("on") + 2 :]
    return "!" + rest[0] if rest else "!"


Signature = tuple[str, ...]


def _signatures(line: str) -> list[Signature]:
    """The normalised signatures of one pf rule line (one per protocol), see the module docstring."""
    spaced = line.replace("{", " { ").replace("}", " } ").replace(",", " ")
    tokens = spaced.split()
    protos = [""]
    if "proto" in tokens:
        start = tokens.index("proto") + 1
        if tokens[start : start + 1] == ["{"]:
            end = tokens.index("}", start)
            protos = tokens[start + 1 : end]
        else:
            protos = tokens[start : start + 1]
    protos = [_PROTOS.get(proto, proto) for proto in protos]
    port = _after(tokens, "port")
    port = _SERVICES.get(port, port)
    table = _TABLE_RE.search(line)
    base = (
        tokens[0],
        "return" if "return" in tokens else "",
        _interface(tokens),
        port,
        _after(tokens, "user"),
        table.group(1) if table else "",
    )
    head = tokens[1:4]
    direction = next((word for word in head if word in ("in", "out")), "")
    # pfctl adds `flags S/SA` to a stateful TCP pass rule by itself and prints it; a block rule carries flags only
    # where they are written (the guard's SYN match), so only block rules compare them
    flags = _after(tokens, "flags") if tokens[0] == "block" else ""
    tail = (direction, "quick" if "quick" in head else "", flags)
    return [(*base[:3], proto, *base[3:], *tail) for proto in protos]


def _rule_signatures(text: str) -> list[Signature]:
    result: list[Signature] = []
    for line in _logical_lines(text):
        if line.split()[0] in ("pass", "block"):
            result += _signatures(line)
    return result


_SAME = (0, 1, 5, 7, 8)
"""The fields a covering block rule shares with the rule it covers: action, `return`, user, direction, `quick`."""
_WIDER = (2, 3, 4, 6, 9)
"""The fields where a covering block rule is the same or empty (any): interface, protocol, port, table, flags."""


def _covers(later: Signature, earlier: Signature) -> bool:
    """Whether the block rule `later` matches every packet `earlier` matches, with the same action. Sound for the
    rendered anchor only, whose block rules name no address but `any` or the table (a signature keeps no address)."""
    if later[0] != "block" or any(later[i] != earlier[i] for i in _SAME):
        return False
    return all(later[i] in ("", earlier[i]) for i in _WIDER)


def _redundant(rendered: Sequence[Signature]) -> collections.Counter[Signature]:
    """The rendered block rules pfctl's ruleset optimizer may leave out: a block rule that a later block rule of the
    same run of consecutive block rules covers (`_covers`). Leaving it out changes no decision: its packets go on
    through blocks only and reach the covering rule. A `pass` between them ends the run, so a block before the tunnel's
    pass rule always stays. On the fail-closed anchor that is every slot's lo0, table and port 25 block (covered by the
    slot's final block) and the guard's two table rules (covered by its rules for every interface)."""
    found: collections.Counter[Signature] = collections.Counter()
    for index, signature in enumerate(rendered):
        if signature[0] != "block":
            continue
        for later in rendered[index + 1 :]:
            if later[0] != "block":
                break
            if _covers(later, signature):
                found[signature] += 1
                break
    return found


Rules = collections.Counter[Signature]


def _deviation(live: Sequence[Signature], rendered: Sequence[Signature]) -> tuple[Rules, Rules]:
    """The rendered rules the live ones lack and the live rules that are not rendered, each counted; a rendered rule
    the optimizer may leave out (`_redundant`) is not missing. Both empty: the live filter decides as rendered."""
    have, want = collections.Counter(live), collections.Counter(rendered)
    return (want - have) - _redundant(rendered), have - want


DEVIATION_KINDS = 6
"""How many kinds of rules `Status.anchor_missing` and `Status.anchor_additional` name each; the rest is counted."""


def _kind(signature: Signature, slots: Sequence[Slot]) -> str:
    """A rule for a log line: what it does, never an address, an interface's number, an account, a UID or a port of
    the device (`pass-out-quick-tunnel-tcp-slot`)."""
    action, answer, interface, proto, port, user, table, direction, quick, flags = signature
    negated, name = interface.startswith("!"), interface.lstrip("!")
    where = "" if not name else "lo0" if name == "lo0" else "tunnel" if _EGRESS_RE.fullmatch(name) else "interface"
    if port and port != "25":
        port = "ssh" if port in {str(slot.ssh_port) for slot in slots} else "other"
    if user and user != UNATTRIBUTED_USER:
        user = "slot" if user in {str(slot.uid) for slot in slots} else "other"
    words = (
        action,
        answer,
        direction,
        quick,
        f"not_{where}" if negated and where else where,
        proto if proto in ("", "tcp", "udp") else "proto",
        f"port_{port}" if port else "",
        ("blocked_table" if table == TABLE else "other_table") if table else "",
        ("syn" if flags == "S/SA" else "flags") if flags else "",
        user or "any_user",
    )
    return "-".join(word for word in words if word)


def _kinds(rules: Rules, slots: Sequence[Slot]) -> tuple[str, ...]:
    """`<count>*<kind>` of the rules, the most frequent kinds first, at most `DEVIATION_KINDS` and the count of the
    rules beyond them (`<count>*more`)."""
    counted: collections.Counter[str] = collections.Counter()
    for signature, count in rules.items():
        counted[_kind(signature, slots)] += count
    ordered = sorted(counted.items(), key=lambda item: (-item[1], item[0]))
    named = [f"{count}*{kind}" for kind, count in ordered[:DEVIATION_KINDS]]
    rest = sum(count for _kind_name, count in ordered[DEVIATION_KINDS:])
    return (*named, f"{rest}*more") if rest else tuple(named)


def egress_of(live_rules: str) -> str | None:
    """The interface of the live internet pass rule (`pass ... on utunN`), None when the anchor is fail-closed."""
    for signature in _rule_signatures(live_rules):
        if signature[0] == "pass" and signature[2] != "lo0" and _EGRESS_RE.fullmatch(signature[2]):
            return signature[2]
    return None


def _table_entries() -> set[ipaddress.IPv4Network | ipaddress.IPv6Network]:
    return {ipaddress.ip_network(entry) for entry in (*BLOCKED_V4, *BLOCKED_V6)}


def _live_entries(output: str) -> set[ipaddress.IPv4Network | ipaddress.IPv6Network]:
    """The networks of `pfctl -t … -T show` (one per line, indented; a host without a prefix length; other lines such
    as pfctl's notices are skipped)."""
    entries: set[ipaddress.IPv4Network | ipaddress.IPv6Network] = set()
    for raw in output.splitlines():
        try:
            entries.add(ipaddress.ip_network(raw.strip().lstrip("!").split()[0], strict=False))
        except (ValueError, IndexError):
            continue
    return entries


Network = ipaddress.IPv4Network | ipaddress.IPv6Network


def _missing(expected: set[Network], live: set[Network]) -> list[Network]:
    """The expected networks no live entry covers (pf may print an entry in another but equal form)."""
    return [
        entry
        for entry in expected
        if not any(entry.version == found.version and entry.subnet_of(found) for found in live)  # type: ignore[arg-type]
    ]


def hooked(main_rules: str) -> bool:
    """True when `anchor "com.apple/*"` is the first `anchor` line of the main ruleset (before the client's and any
    other anchor) and no `pass ... quick` rule comes before it."""
    lines = [line.strip() for line in main_rules.splitlines()]
    first_anchor = next((i for i, line in enumerate(lines) if line.startswith("anchor ")), None)
    if first_anchor is None or not lines[first_anchor].startswith(HOOK_LINE):
        return False
    first_pass = next((i for i, line in enumerate(lines) if line.startswith("pass") and " quick" in line), len(lines))
    return first_anchor < first_pass


def first_child(listing: str) -> bool:
    """True when our anchor is the first child of `com.apple` (`pfctl -a com.apple -sA`), i.e. evaluated first."""
    names = [line.strip() for line in listing.splitlines() if line.strip()]
    return bool(names) and names[0] == ANCHOR


def _skips_lo0(interfaces: str) -> bool:
    return any(line.split()[:1] == ["lo0"] and "(skip)" in line for line in interfaces.splitlines())


@dataclass(frozen=True)
class Status:
    """The result of `check`: problem codes (empty = the boundary holds) and the live egress interface."""

    problems: tuple[str, ...]
    egress: str | None
    table_missing: tuple[str, ...] = ()
    """With `table_stale`: the blocked networks the live table does not cover (`unreadable`: no table output)."""
    anchor_missing: tuple[str, ...] = ()
    """With `anchor_mismatch`: the rendered rules the live anchor lacks, as `<count>*<kind>` (`_kinds`)."""
    anchor_additional: tuple[str, ...] = ()
    """With `anchor_mismatch`: the live rules that are not rendered, in the same form."""

    @property
    def internet(self) -> bool:
        return not self.problems and self.egress is not None


def sudo_run(run: Run) -> Run:
    """`run` with `sudo -n` in front: the runner reads the filter through the exact `READ_COMMANDS` of sudoers."""

    def wrapped(argv: Sequence[str], timeout: float) -> subprocess.CompletedProcess[str]:
        return run([SUDO, "-n", *argv], timeout)

    return wrapped


def _without_retired(live: list[Signature], slots: Sequence[Slot]) -> list[Signature]:
    """The live signatures without the block-all rules of accounts that are not slots (`render(retired=...)`): such a
    rule only takes traffic away, so the check needs no list of the retired accounts."""
    uids = {str(slot.uid) for slot in slots}
    return [
        sig
        for sig in live
        if not (sig[:5] == ("block", "return", "", "", "") and sig[6] == "" and sig[5] and sig[5] not in uids)
    ]


LISTING_READS = 5
"""How often `_listing` reads the rules until a listing is whole; a load is one commit, so the next read is whole
unless another load falls into it as well."""
_CUT_RE = re.compile(r"^pfctl: DIOCGET[A-Z]+: .*\bbusy\s*$", re.IGNORECASE | re.MULTILINE)


def _listing(
    run: Run, command: Sequence[str], refuted: Callable[[str], bool]
) -> tuple[subprocess.CompletedProcess[str], bool]:
    """The rules `command` (`pfctl … -sr`) prints, and whether that listing decides: it is whole, or already shows a
    rule that must not be there (`refuted`).

    pfctl asks the kernel for one rule after the other. The kernel swaps a loaded ruleset in one commit under pf's
    lock, so every packet is decided by the old rules or by the new ones, never by a part; but it refuses the next
    rule of a listing begun before the commit (`DIOCGETRULE`: EBUSY). pfctl then prints only this error, ends the
    listing there and still exits 0 (`_CUT_RE`). The watcher loads the anchor every `WATCH_REFRESH` rounds and on
    every change of the tunnel, and the Cloudflare client changes the main ruleset. Such a cut listing says nothing
    about the rules after the cut, so the rules in effect are read again at once: nothing is passed over, the filter
    holds only by a whole listing. A listing cut `LISTING_READS` times decides nothing (fail-closed)."""
    for _read in range(LISTING_READS):
        done = run(command, PFCTL_TIMEOUT)
        if _CUT_RE.search(done.stderr or "") is None or refuted(done.stdout):
            return done, True
    return done, False


def _unhooked_so_far(main_rules: str) -> bool:
    """Whether a cut listing of the main ruleset already shows that the hook does not come first (`hooked`)."""
    lines = [line.strip() for line in main_rules.splitlines()]
    decides = any(line.startswith("anchor ") or (line.startswith("pass") and " quick" in line) for line in lines)
    return decides and not hooked(main_rules)


def check(run: Run, slots: Sequence[Slot], bandwidth_mbit: int, retired: Sequence[int] | None = None) -> Status:
    """The live filter against the rendered anchor for the live egress interface (or none), fail-closed. Without
    `retired` the block-all rules of other accounts are left out of the comparison (`_without_retired`); with it (the
    install's own check, `verify`) they must be exactly the rendered ones. The unattributed guard is part of every
    rendering: an anchor without it (loaded by an older installation) is `anchor_mismatch`.

    A listing a load cut off is read again (`_listing`); one that stays cut is `anchor_unread` or `main_unread`. A
    whole listing that deviates fails at once, and so does a cut one with a rule that is not rendered."""

    def compared(listing: str) -> tuple[list[Signature], list[Signature], str | None]:
        tunnel = egress_of(listing)
        found = _rule_signatures(listing)
        text = render(slots, tunnel, bandwidth_mbit, () if retired is None else retired)
        return (_without_retired(found, slots) if retired is None else found), _rule_signatures(text), tunnel

    def foreign(listing: str) -> bool:
        live, expected, _tunnel = compared(listing)
        return bool(_deviation(live, expected)[1])

    info = run(READ_COMMANDS[0], PFCTL_TIMEOUT)
    if info.returncode != 0:
        return Status(("pfctl_failed",), None)
    problems: list[str] = []
    if "Status: Enabled" not in info.stdout:
        problems.append("pf_disabled")
    anchor, decided = _listing(run, READ_COMMANDS[1], foreign)
    live, expected_rules, egress = compared(anchor.stdout if anchor.returncode == 0 else "")
    # pfctl's ruleset optimizer regroups the rules of a slot (by protocol) and leaves out block rules a later block
    # covers, without changing what they decide: the live rules are compared as signatures, each exactly as often as
    # rendered, less only what the optimizer may leave out (`_deviation`)
    lacking, additional = _deviation(live, expected_rules)
    deviation: tuple[tuple[str, ...], tuple[str, ...]] = ((), ())
    if not decided:
        egress = None
        problems.append("anchor_unread")
    elif anchor.returncode != 0 or (expected_rules and not live):
        problems.append("anchor_missing")
    elif lacking or additional:
        problems.append("anchor_mismatch")
        deviation = (_kinds(lacking, slots), _kinds(additional, slots))
    main, decided = _listing(run, READ_COMMANDS[2], _unhooked_so_far)
    if not decided:
        problems.append("main_unread")
    elif main.returncode != 0 or not hooked(main.stdout):
        problems.append("not_hooked")
    children = run(READ_COMMANDS[5], PFCTL_TIMEOUT)
    if children.returncode != 0 or not first_child(children.stdout):
        problems.append("not_first")
    interfaces = run(READ_COMMANDS[3], PFCTL_TIMEOUT)
    if interfaces.returncode != 0 or _skips_lo0(interfaces.stdout):
        problems.append("skip_lo0")
    table = run(READ_COMMANDS[4], PFCTL_TIMEOUT)
    missing = tuple(sorted(str(entry) for entry in _missing(_table_entries(), _live_entries(table.stdout))))
    if table.returncode != 0 or missing:
        problems.append("table_stale")
    return Status(tuple(problems), egress, missing if table.returncode == 0 else ("unreadable",), *deviation)


def without_legacy_lines(current: str) -> str:
    """`current` without the lines an earlier installer added (`LEGACY_LINES`); unchanged when there are none."""
    lines = current.splitlines()
    kept = [line for line in lines if line.strip() not in LEGACY_LINES]
    return current if kept == lines else "\n".join(kept) + "\n"


def preflight(run: Run) -> list[str]:
    """Problems that forbid an installation (read-only): the main ruleset must already hold the hook, because the
    installer never loads the main ruleset."""
    main = run((PFCTL, "-sr"), PFCTL_TIMEOUT)
    if main.returncode != 0:
        return ["pfctl_failed"]
    return [] if hooked(main.stdout) else ["not_hooked"]


def daemon_plist() -> str:
    """The LaunchDaemon of the egress watcher (pipes, one pf enable reference, egress anchor; kept alive). It names no
    resource limit (launchd.plist(5): such keys of a system-wide daemon also set the machine's `kern.max*`); the
    script bounds itself (`watch_script`, `rlimits.shell_limits`)."""
    data = {"Label": DAEMON_LABEL, "ProgramArguments": [WATCH_PATH], "RunAtLoad": True, "KeepAlive": True}
    return plistlib.dumps(data).decode()


def install_plan(
    slots: Sequence[Slot], bandwidth_mbit: int, warp_cli: str = WARP_CLI, retired: Sequence[int] = ()
) -> list[InstallStep]:
    """The installation steps; each check runs before the step that would make a broken file live. Only the anchor
    `com.apple/000.agent.workvm` is loaded (fail-closed first); the main ruleset and `/etc/pf.conf` are not touched.
    The last step reloads the watcher and waits until it runs (`reload_watcher`, HOT-57); `verify` then waits for its
    `ok` and the matching anchor. `retired`: UIDs of former slot accounts, blocked entirely (`render`). Every anchor
    file carries the unattributed guard; pfctl's syntax check (`-n`) of the fail-closed file and of the sample with a
    tunnel refuses a guard rule the device's pfctl does not take before anything loads."""
    fail_closed = render(slots, None, bandwidth_mbit, retired)
    sample = render(slots, SAMPLE_INTERFACE, bandwidth_mbit, retired)
    up = render_up_template(slots, bandwidth_mbit, retired)
    return [
        InstallStep("write", ANCHOR_PATH, fail_closed),
        InstallStep("run", argv=(PFCTL, "-a", ANCHOR, "-n", "-f", ANCHOR_PATH)),
        InstallStep("write", ANCHOR_SAMPLE_PATH, sample),
        InstallStep("run", argv=(PFCTL, "-a", ANCHOR, "-n", "-f", ANCHOR_SAMPLE_PATH)),
        InstallStep("write", ANCHOR_UP_PATH, up),
        InstallStep("write", WATCH_PATH, watch_script(slots, warp_cli), mode=0o755),
        InstallStep("write", DAEMON_PATH, daemon_plist()),
        InstallStep("run", argv=(PFCTL, "-a", ANCHOR, "-f", ANCHOR_PATH)),
        InstallStep("reload", DAEMON_PATH),
    ]


_LAUNCHD_STATE_RE = re.compile(r"^\s*state = (\S+)\s*$", re.MULTILINE)


LAUNCHD_NOT_FOUND = 113
"""The exit code of `launchctl print` for a service launchd does not know."""


def watcher_daemon(run: Run) -> str:
    """The watcher's LaunchDaemon as launchd reports it: `running`, `waiting`, ...; `absent` only when launchd does not
    know it (`LAUNCHD_NOT_FOUND`), `unknown` when `print` fails otherwise (a timeout) or names no state."""
    done = run((LAUNCHCTL, "print", f"system/{DAEMON_LABEL}"), LAUNCHCTL_TIMEOUT)
    if done.returncode == LAUNCHD_NOT_FOUND:
        return "absent"
    match = _LAUNCHD_STATE_RE.search(done.stdout) if done.returncode == 0 else None
    return match.group(1) if match is not None else "unknown"


def until(predicate: Callable[[], bool], polls: int, sleep: Sleep) -> bool:
    """Whether `predicate` holds within `polls` polls `POLL_SECONDS` apart (also the wait of `ci.install` for its
    LaunchDaemon after `bootout`)."""
    for poll in range(polls):
        if predicate():
            return True
        if poll + 1 < polls:
            sleep(POLL_SECONDS)
    return False


@contextlib.contextmanager
def watcher_lock(path: str = LOCK_PATH) -> Iterator[None]:
    """Hold the watcher's lock (`LOCK_PATH`, root only), waiting for a repair of the maintenance daemon to end."""
    descriptor = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        yield
    finally:
        os.close(descriptor)


def unload_watcher(run: Run, sleep: Sleep) -> bool:
    """Boot the watcher out (an answer "not loaded" is fine) and wait until launchd no longer knows the job: a booted
    out watcher still ends its round. Whether it is gone."""
    run((LAUNCHCTL, "bootout", f"system/{DAEMON_LABEL}"), LAUNCHCTL_TIMEOUT)
    return until(lambda: watcher_daemon(run) == "absent", UNLOAD_POLLS, sleep)


def reload_watcher(run: Run, remove_file: Callable[[str], None], sleep: Sleep) -> None:
    """Replace the running watcher by the one of the plist (HOT-57). `launchctl bootout` of a running job may return
    while the old watcher still ends its round, and a `bootstrap` in that moment does not stick; so: unload it
    (`unload_watcher`), remove the state file of the old one, bootstrap, and wait until the job runs - with a few
    attempts; an attempt whose bootstrap fails or whose job does not run is unloaded again before the next one.
    Raises `workvm_firewall_install` with `watcher_not_unloaded` or `watcher_not_running`; never reports success for
    a watcher that does not run."""
    if not unload_watcher(run, sleep):
        raise RunnerError("workvm_firewall_install", "watcher_not_unloaded")
    remove_file(STATE_PATH)
    for _attempt in range(BOOTSTRAP_ATTEMPTS):
        done = run((LAUNCHCTL, "bootstrap", "system", DAEMON_PATH), LAUNCHCTL_TIMEOUT)
        if done.returncode == 0 and until(lambda: watcher_daemon(run) == "running", START_POLLS, sleep):
            return
        if not unload_watcher(run, sleep):
            raise RunnerError("workvm_firewall_install", "watcher_not_unloaded")
    raise RunnerError("workvm_firewall_install", "watcher_not_running")


def state_problem(state: str | None) -> str | None:
    """The problem of the watcher's state line (`read_state`): None for `ok …`; `watcher_down` without a fresh state
    (no watcher runs), `watcher_unhooked` / `watcher_unordered` for the watcher's own findings."""
    if state is None:
        return "watcher_down"
    word = state.split()[0] if state.split() else ""
    if word == "ok":
        return None
    return f"watcher_{word}" if word in ("unhooked", "unordered") else "watcher_state"


def read_state(path: str = STATE_PATH, now: Callable[[], float] = time.time) -> str | None:
    """The watcher's state line; None when the file is missing, unreadable or older than `STATE_FRESH_SECONDS`."""
    try:
        with open(path, encoding="utf-8") as handle:
            modified = os.fstat(handle.fileno()).st_mtime
            text = handle.read(256)
    except (OSError, UnicodeError):
        return None
    return text.strip() if now() - modified <= STATE_FRESH_SECONDS else None


def verify(
    run: Run,
    watcher_state: Callable[[], str | None],
    slots: Sequence[Slot],
    bandwidth_mbit: int,
    sleep: Sleep,
    *,
    retired: Sequence[int] = (),
) -> Status:
    """Wait until the new watcher reports `ok` and the live filter matches the rendered anchor - the unattributed guard
    and the block rules of the `retired` accounts included (`check`); raises `workvm_firewall_install` with the
    remaining problem (`watcher_down`, `anchor_mismatch`, ...) otherwise. The egress the watcher reports is not
    compared with the anchor's: the anchor it loaded is the one `check` reads."""
    problems: tuple[str, ...] = ()
    status = Status((), None)

    def holds() -> bool:
        nonlocal problems, status
        status = check(run, slots, bandwidth_mbit, retired)
        problem = state_problem(watcher_state())
        problems = (*((problem,) if problem else ()), *status.problems)
        return not problems

    if until(holds, VERIFY_POLLS, sleep):
        return status
    raise RunnerError("workvm_firewall_install", problems[0])


def uninstall_plan() -> list[InstallStep]:
    """The steps removing the filter part of an installation: the watcher first (it would load the anchor again; it is
    unloaded and waited for, `unload_watcher`), then the anchor's rules and tables, the files, and the lines of an
    earlier installer in `/etc/pf.conf` (the file only; the main ruleset is never loaded)."""
    return [
        InstallStep("unload", DAEMON_PATH),
        InstallStep("remove", DAEMON_PATH),
        InstallStep("remove", WATCH_PATH),
        InstallStep("run", argv=(PFCTL, "-a", ANCHOR, "-F", "all"), may_fail=True),
        *(InstallStep("remove", path) for path in (ANCHOR_PATH, ANCHOR_SAMPLE_PATH, ANCHOR_UP_PATH, STATE_PATH)),
        *(InstallStep("remove", path) for path in LEGACY_FILES),
        InstallStep("unpatch", PF_CONF),
    ]


RemoveFile = Callable[[str], None]


def apply(
    plan: Sequence[InstallStep],
    run: Run,
    write_file: WriteFile,
    read_file: ReadFile,
    remove_file: RemoveFile,
    *,
    sleep: Sleep = time.sleep,
) -> None:
    """Execute `plan` through the injected callables; a failing command raises `workvm_firewall_install`."""
    for step in plan:
        if step.action == "reload":
            reload_watcher(run, remove_file, sleep)
        elif step.action == "unload":
            if not unload_watcher(run, sleep):
                raise RunnerError("workvm_firewall_install", "watcher_not_unloaded")
        elif step.action == "write":
            write_file(step.path, step.content, step.mode)
        elif step.action == "remove":
            remove_file(step.path)
        elif step.action == "unpatch":
            current = read_file(step.path)
            cleaned = without_legacy_lines(current)
            if cleaned != current:
                write_file(step.path, cleaned, step.mode)
        else:
            result = run(step.argv, PFCTL_TIMEOUT)
            if result.returncode != 0 and not step.may_fail:
                raise RunnerError("workvm_firewall_install", step.argv[0].rsplit("/", 1)[-1])
