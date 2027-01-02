"""`agent-platform device profile`: a py-spy profile of a platform process for a platform operator (05-runner.md
section 5.6, ADR-465; twin of nothing in the web - the command line is the only way to ask for one).

The device request `process.profile` goes to the device (`devicereq.submit`); only a user with the platform role
`operator` is served, signing the request itself or through its agent with full access (ADR-5431; the device answers
anyone else `failed` `forbidden`). Targets:
`--target control|server --vm <VM ID or Lima name>` (the guest's control or API process of a running VM of the device)
or `--target runner` (the device's runner and its children). `--mode record` (default) samples `--seconds` (1-300,
default 30) at `--rate` (1-1000, default 100) with the flags `--threads`, `--gil`, `--idle`, `--native`,
`--subprocesses`; `--mode dump` takes all thread stacks once (`--native`, `--subprocesses`). `--native` pauses each
sampled thread for the moment of its sample (py-spy cannot unwind native stacks otherwise) and fails where py-spy has
no native unwinding. Local variables are never captured: the command has no option for them, and neither has the
device's side.

The request names its process as the hub's `slot` (`slot_of`): requests for different processes run side by side, a
newer one for the same process replaces the older. A capture that outlasts `--wait` is continued with `--request`
(the command's `then`).

The answer's `chunk` responses are joined, decompressed (at most `profiler.MAX_OUTPUT_BYTES`) and checked against the
`done` response's size and SHA-256. The command writes, into `--out` (default: the current directory),
`profile-<target>-<vm|runner>-<UTC time>.speedscope.json` and `.svg` (a record; `flamegraph.svg`) or `.txt` (a
dump), prints the paths on standard error and returns them with the 15 frames of most self time (`top`).
"""

from __future__ import annotations

import base64
import gzip
import hashlib
import io
import sys
import time
import uuid
from pathlib import Path
from typing import Any

from agent_guest import profiler
from agent_platform import flamegraph
from agent_platform.account import Account, unverified
from agent_platform.commands import Context, Tree
from agent_platform.devicereq import (
    PROFILE_KIND,
    PROFILE_TARGETS,
    WAIT_MAX_S,
    choose_device,
    finish,
    read,
    resume,
    submit,
    wait,
)
from agent_platform.errors import PlatformError

SLOT_NAMESPACE = uuid.UUID("01a23780-0000-7000-8000-00000000465a")
"""Namespace of the slot UUIDs of `process.profile` (`slot_of`)."""
WAIT_MARGIN_S = 120
"""What the device needs beyond the duration: py-spy's start and end, the transfer and the hub's relay."""


def request_body(args: Any) -> dict[str, Any]:
    """The request of the arguments, checked as the device checks it (`profiler.parse_options`); a combination the
    device would refuse is `invalid_argument`."""
    if (args.target == "runner") != (args.vm is None):
        raise PlatformError("invalid_argument", reason="vm")
    given: dict[str, Any] = {"mode": args.mode}
    if args.mode == "record":
        given.update(seconds=args.seconds, rate=args.rate)
    given.update({name: True for name in profiler.RECORD_FLAGS if getattr(args, name)})
    try:
        options = profiler.parse_options(given)
    except profiler.ProfileError:
        raise PlatformError("invalid_argument", reason="options") from None
    vm = {} if args.vm is None else {"vm": args.vm}
    return {"target": args.target, **vm, **profiler.options_body(options)}


def slot_of(body: dict[str, Any]) -> str:
    """The hub's slot of the request (the process it profiles): a newer request for the same process replaces an
    older one, requests for different processes run side by side (`requests.service.SLOTS` on the device)."""
    return str(uuid.uuid5(SLOT_NAMESPACE, f"{PROFILE_KIND}:{body.get('vm') or 'runner'}/{body['target']}"))


def collect(view: dict[str, Any], done: dict[str, Any]) -> bytes:
    """The profile of the verified `chunk` responses, checked against `done`."""
    parts: dict[int, bytes] = {}
    for item in view["responses"]:
        body = item.get("body") if item["status"] == "verified" else None
        if isinstance(body, dict) and body.get("step") == "chunk":
            parts[int(body["index"])] = base64.b64decode(body["data"])
    if sorted(parts) != list(range(int(done["chunks"]))):
        raise unverified("response_invalid")
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(b"".join(parts[i] for i in sorted(parts)))) as stream:
            data = stream.read(profiler.MAX_OUTPUT_BYTES + 1)
    except (OSError, EOFError):
        raise unverified("response_invalid") from None
    if len(data) != done["bytes"] or hashlib.sha256(data).hexdigest() != done["sha256"]:
        raise unverified("response_invalid")
    return data


def write(out: Path, stem: str, data: bytes, done: dict[str, Any]) -> tuple[dict[str, str], list[dict[str, Any]]]:
    """Write the files of the profile; their paths and the hottest frames (a record) or none (a dump)."""
    out.mkdir(parents=True, exist_ok=True)
    if done["format"] == "text":
        path = out / f"{stem}.txt"
        path.write_bytes(data)
        return {"dump": str(path)}, []
    try:
        document = flamegraph.load(data)
    except ValueError:
        raise unverified("response_invalid") from None
    json_path, svg_path = out / f"{stem}.speedscope.json", out / f"{stem}.svg"
    json_path.write_bytes(data)
    svg_path.write_text(flamegraph.svg(document, stem), encoding="utf-8")
    return {"speedscope": str(json_path), "flamegraph": str(svg_path)}, flamegraph.top(document)


def _capture(account: Account, args: Any, context: Context) -> dict[str, Any]:
    body = request_body(args)
    seconds = int(body.get("seconds", 0))
    waited = args.wait if args.wait is not None else min(WAIT_MAX_S, seconds + WAIT_MARGIN_S)
    if args.request is not None:
        prepared = resume(account, args.request, (PROFILE_KIND,))
    else:
        target = choose_device(account, args.device)
        prepared = submit(account, target, PROFILE_KIND, body, slot=slot_of(body))
    found = finish(prepared, wait(account, prepared, waited, frozenset({"done", "failed"})))
    if found["step"] != "done":
        return found  # still running: the command's `then` names the call that continues it (`--request`)
    data = collect(read(account, prepared), found)
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    stem = f"profile-{found['target']}-{found['vm'] or 'runner'}-{stamp}"
    files, hottest = write(Path(args.out), stem, data, found)
    for name, path in files.items():
        print(f"agent-platform: {name} written to {path}", file=sys.stderr)
    return {**found, "files": files, "top": hottest}


def register(tree: Tree) -> None:
    group = tree.group("device", "execution devices")
    sub = tree.command(
        group,
        "profile",
        _capture,
        "a py-spy profile of a guest's control or API process or of the device's runner (platform operators)",
        example="agent-platform device profile --device <device_id> --target control --vm <vm_id> --seconds 30",
        words="profil profiler py-spy pyspy flamegraph speedscope cpu last langsam control guest runner stacks dump",
        then="agent-platform device profile --target <target> [--vm <vm>] --request <request_id>  # still running",
    )
    sub.add_argument("--device", help="the device that runs the VM or the runner (default: the only eligible one)")
    sub.add_argument("--target", required=True, choices=PROFILE_TARGETS)
    sub.add_argument("--vm", help="the VM ID (vm-…) or Lima instance name (arp-…) for control and server")
    sub.add_argument("--mode", choices=profiler.MODES, default="record")
    sub.add_argument("--seconds", type=int, default=profiler.DEFAULT_SECONDS, help="record: duration, 1-300")
    sub.add_argument("--rate", type=int, default=profiler.DEFAULT_RATE, help="record: samples per second, 1-1000")
    for name in profiler.RECORD_FLAGS:
        sub.add_argument(f"--{name}", action="store_true", help=f"py-spy --{name}")
    sub.add_argument("--out", default=".", help="directory for the files (default: the current directory)")
    sub.add_argument("--wait", type=int, help="seconds to wait for the device's answer (default: duration + 120)")
    sub.add_argument("--request", help="continue a capture asked for earlier (its request_id)")
