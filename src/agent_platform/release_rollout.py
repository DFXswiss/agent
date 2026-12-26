"""`release rollout --wg --pull`: the steps of a release's rollout as the receiving device reports them (ADR-1821
section 11), the agent tool's twin of the web client's `web/src/core/release/rollout.ts`; both read the shared cases of
`contracts/release/rollout-status.json` alike.

The newest release request of the pull request that the hub ordered and the production target an operator bound (`GET
/v1/workgroups/{wg}/release-approvals`; no other target is ever read), and the newest status of that target's mailbox
that opens with the reader key, carries the device's Ed25519 SSHSIG in `dfx-deploy-status` and names the target. The
records are the JSON lines after the five head lines of that status text: a later line with the same `n` replaces the
earlier one, a record of another request is ignored, and one that is not exactly of version 1 is answered as not
readable (`record` null under its `n`, else counted in `lost`), never guessed or skipped. `flow` says in one word what
the text says of the release (`report_of`), `why` the target's own reason beside it.
"""

from __future__ import annotations

import math
import re
import unicodedata
from datetime import UTC, datetime, timedelta
from typing import Any

from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from agent_platform import deploy
from agent_platform.account import Account
from agent_platform.commands import Context, Tree
from agent_platform.errors import PlatformError
from agent_platform.eventio import uuid_argument
from agent_platform.vault import _org_of
from agent_runner.crypto import fields, hpke
from agent_runner.crypto.encoding import (
    MAX_SAFE_INTEGER,
    P,
    b64u_decode,
    canonical,
    parse_json,
    parse_time,
    require_keys,
)
from agent_runner.crypto.errors import CryptoError, fail

NS_STATUS = "dfx-deploy-status"
STATUS_LINE = "dfx-deploy-status-v1"
MAX_STATUS_TEXT = 16384
HEAD = ("target", "time", "deployed", "request")
STEPS = frozenset({"pause", "backup", "hub", "canary", "device", "executor", "reopen", "done"})
STATES = frozenset({"running", "done", "failed", "not_permitted", "skipped"})
KEYS = frozenset({"v", "request", "n", "step", "device", "state", "started", "ended", "cause"})
MAX_N = 99
MAX_CAUSE = 200
DEVICE_RE = re.compile(r"runner-[1-9][0-9]{0,2}")
CAUSES = {"State unknown: ": "failed", "Not available: ": "not_permitted"}
INCOMPLETE = "Incomplete: "
FAULTS = ("failed", "not_permitted")
DEPLOYED_RE = re.compile(r"(?:[0-9a-f]{64})?")
USED = "nonce already used"
"""The end of the gate's reason for a request it tried to start once and does not start again."""
WAITING_RE = re.compile(
    r"(?:[^:]*: )?(?:[0-9]+ of [0-9]+ keys(?: \[[^\n]*)?"
    r"|approved, waiting for the merge of pull [0-9]+ into main|the rollout of request [0-9a-f]{64} still runs)"
)
"""The gate's reasons for a request it did not start yet and looks at again in its next run: signatures are missing,
the merge is missing, or another rollout runs. Every other reason of a `rejected` line is a refusal."""
GOING_ON = frozenset({"running", "running_faulty", "between", "begun", "waiting"})
STALE = timedelta(hours=5)
"""A flow that still goes on in a report older than this is `stale`: a gate at work reports again at the latest after
four hours without a new step."""
CUT_NOTE = (
    "The target holds more entries than one read follows: a newer report may exist, and this answer may be out of date."
)


def _is_number(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= MAX_N


def _is_device(value: object) -> bool:
    """Null or the device's number in the rollout; a host name is none."""
    return value is None or (isinstance(value, str) and DEVICE_RE.fullmatch(value) is not None)


def _is_cause(value: object, state: str) -> bool:
    """The cause `state` asks for: null while a step runs or when it did its work, else a text whose known begin fits
    the state, without a control character or a lone surrogate."""
    if state in ("running", "done"):
        return value is None
    if not isinstance(value, str) or not 1 <= len(value) <= MAX_CAUSE:
        return False
    if any(value.startswith(begin) and state != of for begin, of in CAUSES.items()):
        return False
    return all(unicodedata.category(char) not in ("Cc", "Cs") for char in value)


def _time(value: object) -> datetime | None:
    if not isinstance(value, str) or deploy.MS_TIME_RE.fullmatch(value) is None:
        return None
    try:
        return parse_time(value)
    except CryptoError:
        return None


def _is_span(started: object, ended: object, state: str) -> bool:
    """Whether the times are real, in order, and an end stands where `state` asks for one."""
    start, end = _time(started), _time(ended)
    if start is None or (end is None and ended is not None) or (end is not None and end < start):
        return False
    return end is None if state == "running" else end is not None or state not in ("done", "failed")


def _step(value: dict[str, Any]) -> dict[str, Any] | None:
    """The record of exactly version 1 without its version and request, or None."""
    if set(value) != KEYS or value["v"] != 1 or isinstance(value["v"], bool):
        return None
    step, state, ended = value["step"], value["state"], value["ended"]
    if not isinstance(step, str) or step not in STEPS or not isinstance(state, str) or state not in STATES:
        return None
    if not _is_device(value["device"]) or not _is_cause(value["cause"], state):
        return None
    # the end is written once it is known, and a reopen without a device says that none was paused
    begun_or_none = state in ("running", "skipped")
    if (step == "done" and begun_or_none) or (step == "reopen" and value["device"] is None and not begun_or_none):
        return None
    if not _is_span(value["started"], ended, state):
        return None
    return {name: value[name] for name in ("n", "step", "device", "state", "started", "ended", "cause")}


def _is_exact(value: object) -> bool:
    """Whether every number of `value` is one the web client reads as well: no integer beyond the safe range and no
    float with an integral or infinite value."""
    if isinstance(value, dict):
        return all(map(_is_exact, value.values()))
    if isinstance(value, list):
        return all(map(_is_exact, value))
    if isinstance(value, float):
        return math.isfinite(value) and not value.is_integer()
    return not isinstance(value, int) or abs(value) <= MAX_SAFE_INTEGER


def _object(line: str) -> dict[str, Any]:
    try:
        value = parse_json(line.encode("ascii"))
    except CryptoError:
        return {}
    return value if isinstance(value, dict) and _is_exact(value) else {}


def _tail(text: str) -> list[str]:
    """The lines of a status text after its head."""
    return text.split("\n")[1 + len(HEAD) :]


def parse_rollout(text: str, request_id: str) -> tuple[list[dict[str, Any]], int]:
    """The records of `request_id` in a status text, by `n`, and the count of those that name no usable `n`."""
    found: dict[int, dict[str, Any] | None] = {}
    lost = 0
    for line in _tail(text):
        if not line.startswith("{"):
            continue
        value = _object(line)
        request, n = value.get("request"), value.get("n")
        named = isinstance(request, str) and deploy.REQUEST_ID_RE.fullmatch(request) is not None
        if named and request != request_id:
            continue
        if named and isinstance(n, int) and _is_number(n):
            found[n] = _step(value)
        else:
            lost += 1
    return [{"n": n, "record": found[n]} for n in sorted(found)], lost


def _is_whole(rows: list[dict[str, Any]], lost: int) -> bool:
    """Whether every record is there and readable: numbers from 1 without a gap, `done` the last one, and no step twice
    for a device (the first device is the `canary` and never a `device` again)."""
    seen: set[tuple[str, str | None]] = set()
    for index, row in enumerate(rows, start=1):
        record = row["record"]
        if record is None or row["n"] != index or (record["step"] == "done" and index != len(rows)):
            return False
        seen.add(("canary" if record["step"] == "device" else record["step"], record["device"]))
    return lost == 0 and len(seen) == len(rows)


def _end_of(steps: list[dict[str, Any]], faulty: bool) -> str:
    """What a whole flow whose `done` is done says: finished only when every earlier step has ended and the hub was
    updated; `unclear` when the end contradicts the steps."""
    if any(step["state"] == "running" for step in steps):
        return "unclear"
    if faulty:
        return "ended_faulty"
    return "finished" if any((step["step"], step["state"]) == ("hub", "done") for step in steps) else "unclear"


def flow_of(rows: list[dict[str, Any]], lost: int) -> str:
    """What the records together say (at least one), the words of the web client's `flowOf`: the step `done` alone ends
    the flow, and one that was not permitted with a cause that begins with `Incomplete: ` is no success."""
    steps = [row["record"] for row in rows if row["record"] is not None]
    end = next((step for step in reversed(steps) if step["step"] == "done"), None)
    faulty = any(step["step"] != "done" and step["state"] in FAULTS for step in steps)
    if end is not None and end["state"] != "done":
        if end["state"] == "not_permitted" and end["cause"].startswith(INCOMPLETE):
            return "incomplete"
        alone = (end["state"], end["n"], len(rows), lost) == ("failed", 1, 1, 0)
        return "refused" if alone else "stopped"
    if not _is_whole(rows, lost):
        return "unclear"
    if end is not None:
        return _end_of(steps, faulty)
    runs = "running" if any(step["state"] == "running" for step in steps) else "between"
    return "running_faulty" if faulty else runs


def _results(text: str, request_id: str) -> dict[str, str | None]:
    """The first result line of each kind of `request_id` in a status text: its reason, None without one."""
    found: dict[str, str | None] = {}
    for line in _tail(text):
        kind, _, rest = line.partition(" ")
        ident, _, reason = rest.partition(" ")
        if ident == request_id:
            found.setdefault(kind, reason or None)
    return found


def _result_of(text: str, request_id: str) -> tuple[str, str | None]:
    """What a status text without a record of `request_id` says of it, by its head and its result lines, and the
    target's reason."""
    found = _results(text, request_id)
    if text.split("\n")[len(HEAD)] == f"request {request_id}":
        return "deployed", None
    if "failed" in found:
        return "failed", found["failed"]
    if "running" in found or "approved" in found:
        return "begun", found.get("running")
    if "rejected" in found:
        why = found["rejected"]
        if why is not None and why.endswith(USED):
            return "used", None
        return "waiting" if why is not None and WAITING_RE.fullmatch(why) else "rejected", why
    return ("other_release" if any(line.startswith("{") for line in _tail(text)) else "unnamed"), None


def report_of(text: str, request_id: str, now: datetime) -> dict[str, Any]:
    """What a status text of the release target (`_status_time`) says of the release `request_id` at `now`: its steps,
    the count of records that are not readable, `flow` and `why`. Records that say nothing clear beside a `running` line
    with a reason are `stuck`: the target itself cannot tell how the rollout stands, and says why."""
    steps, lost = parse_rollout(text, request_id)
    flow, why = (flow_of(steps, lost), None) if steps or lost else _result_of(text, request_id)
    stuck = _results(text, request_id).get("running") if flow == "unclear" else None
    if stuck is not None:
        flow, why = "stuck", stuck
    time = _status_time(text)
    if flow in GOING_ON and time is not None and now - deploy._second_time(time) > STALE:
        flow = "stale"
    return {"flow": flow, "why": why, "steps": steps, "lost": lost}


def _open_status(entry: object, target: str, reader: X25519PrivateKey) -> tuple[str, str]:
    """A status entry of `target` as the hub checks it, opened with the reader key: `(text, sig)`."""
    data = require_keys(entry, frozenset({"header", "boxes"}))
    header = fields.header_dict(data["header"], deploy.ENTRY_HEADER_KEYS)
    fields.literal(header["v"], 1)
    fields.literal(header["enc_alg"], deploy.ENC_ALG)
    fields.uuid(header["id"])
    fields.time(header["ts"])
    meta = require_keys(header["meta"], frozenset({"deployed"}))
    if header["kind"] != "status" or header["target"] != target:
        fail("header_invalid")
    if not isinstance(meta["deployed"], str) or DEPLOYED_RE.fullmatch(meta["deployed"]) is None:
        fail("header_invalid")
    boxes = require_keys(data["boxes"], frozenset({"reader"}))
    info = P + b"deploy-entry\0" + b"reader\0" + canonical(header)
    body = require_keys(
        parse_json(hpke.open_(reader, info, b64u_decode(boxes["reader"]))), frozenset({"sig", "text", "v"})
    )
    fields.literal(body["v"], 1)
    if not isinstance(body["sig"], str) or not deploy._is_gate_text(body["text"], MAX_STATUS_TEXT):
        fail("header_invalid")
    return str(body["text"]), body["sig"]


def _status_time(text: str) -> str | None:
    """The time of a status text of the release target; None for another text or target."""
    lines = text.split("\n")
    if lines[0] != STATUS_LINE or len(lines) < len(HEAD) + 2:
        return None
    values = {}
    for name, line in zip(HEAD, lines[1:], strict=False):
        if not line.startswith(name + " "):
            return None
        values[name] = line[len(name) + 1 :]
    for name, form in (("deployed", deploy.SHA_RE), ("request", deploy.REQUEST_ID_RE)):
        if values[name] != "none" and form.fullmatch(values[name]) is None:
            return None
    try:
        deploy._second_time(values["time"])
    except CryptoError:
        return None
    return values["time"] if values["target"] == deploy.RELEASE_TARGET else None


def _newest_status(
    target: deploy.Target, reader: X25519PrivateKey, entries: list[tuple[int, object]]
) -> tuple[str, str] | None:
    """The time and text of the newest status the device signed; an entry that does not open or verify is skipped."""
    for _, entry in reversed(entries):
        header = entry.get("header") if isinstance(entry, dict) else None
        if not isinstance(header, dict) or header.get("kind") != "status":
            continue
        try:
            text, sig = _open_status(entry, str(target.shown["id"]), reader)
            deploy.verify_device_signature(sig, text.encode("ascii"), NS_STATUS, target.device_key)
        except CryptoError:
            continue
        time = _status_time(text)
        if time is not None:
            return time, text
    return None


def release_rollout(account: Account, wg: str, pull: int, now: datetime | None = None) -> dict[str, Any]:
    """`release rollout` (module docstring): `request_id` null (`flow` `not_ordered`) while the hub ordered no release
    of the pull request, `target` null (`unbound`) while it names no bound target; `unopened` for one whose record does
    not open here or is not the release's, and `reported` null (`unreported`) while no status of the device is read.
    `device` says how many entries of its mailbox were read and when the newest of them arrived, as `release request`
    does (null while no mailbox was read). `before_approval`: the report is older than the newest approval, so the
    target did not count that one in it."""
    org = _org_of(account, wg)
    requests, bound = deploy.release_approvals(account, wg, pull)
    # the hub answers the newest request first
    ordered = next((item for item in requests if item["state"] == "ordered"), None)
    shown: dict[str, Any] = {"target": bound, "request_id": None, "reported": None, "flow": "not_ordered"}
    shown.update(why=None, steps=[], lost=0, cut=False, note=None, device=None, before_approval=False)
    if ordered is None:
        return shown
    shown["request_id"] = ordered["request_id"]
    if bound is None:
        return {**shown, "flow": "unbound"}
    target = deploy._target(account, org, wg, bound)
    if target.reader is None or not deploy.is_release(target.shown["repository"], target.shown["target"]):
        return {**shown, "flow": "unopened"}
    entries, cut, received = deploy._entries(account, bound)
    shown.update(flow="unreported", cut=cut, note=CUT_NOTE if cut else None)
    shown["device"] = {"entries": len(entries), "last_received": received}
    status = _newest_status(target, target.reader, entries)
    if status is not None:
        shown["reported"] = status[0]
        reported = deploy._second_time(status[0])
        shown["before_approval"] = any(parse_time(item["at"]) > reported for item in ordered["approvals"])
        shown.update(report_of(status[1], ordered["request_id"], now or datetime.now(UTC)))
    return shown


def _release_rollout(account: Account, args: Any, context: Context) -> dict[str, Any]:
    if args.pull < 1:
        raise PlatformError("invalid_argument", reason="pull")
    return release_rollout(account, uuid_argument(args.wg), args.pull)


def register(tree: Tree) -> None:
    group = tree.group("release", "the one-step production release of DFXswiss/agent (ADR-1821)")
    sub = tree.command(
        group,
        "rollout",
        _release_rollout,
        "the rollout steps of a pull request's ordered release as the device of the bound target signed them, with"
        " time, device, result and cause",
        example="agent-platform release rollout --wg <wg_id> --pull <n>",
        words="rollout schritte ausrollen release produktion status gerät steps rollout",
    )
    sub.add_argument("--wg", required=True, help="the workgroup with the release target")
    sub.add_argument("--pull", required=True, type=int, help="the number of the release pull request")
