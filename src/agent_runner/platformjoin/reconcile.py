"""Reconcile step `platformjoin` (order 85; ADR-471, rule E-50): a certified platform device joins every
organization with platform access by itself.

For every item `{org_id, platform_seq, log_head}` of `platform_join` in the desired state (at most `MAX_JOINS` per run)
the device signs `device_assign_org {device, platform_seq}` with `by` = its own ID at `log_head` (`seq` = head + 1,
`prev` = head hash) and sends it to `POST /v1/device/platform-join`. It signs only

- on a platform device whose verified platform log certifies its own keys now (`OrgBook.certified`),
- for the `platform_seq` of exactly that certification (anything else the hub names is skipped), and
- for an organization whose verified copy (if it has one) allows its own join (`verify.platform_join`: it is not
  assigned there, not removed, and no admin assigned it there).

The entry adds nothing but this device to the organization (the log rules allow it only for a device that was never a
principal there or that joined by itself and is no longer assigned, ADR-471), so a head the hub names wrongly only
gets the entry refused. A refusal (`seq_conflict`
after a concurrent append, `peer_outdated` while a device of the organization runs an older release,
`platform_access_denied`, a log code) is logged and the item skipped; the next state names it again while it is
still joinable. Transport errors fail the step (logged by the engine; the next run tries again).
"""

from __future__ import annotations

import time
from datetime import UTC, datetime
from typing import Any

from agent_runner.crypto.log.entries import sign_log_entry
from agent_runner.crypto.log.verify import platform_join
from agent_runner.reconcile.engine import Run
from agent_runner.registry import ReconcileStep
from agent_runner.sync.http import HubRefusal

TARGET = "/v1/device/platform-join"
MAX_JOINS = 50
"""Joins per run (the hub names at most 50 organizations per state)."""


def _line(run: Run, text: str) -> None:
    run.context.log.write(f"runner.platform_join {text}\n")
    run.context.log.flush()


def _time(seconds: float) -> str:
    value = datetime.fromtimestamp(seconds, UTC)
    return value.strftime("%Y-%m-%dT%H:%M:%S.") + f"{value.microsecond // 1000:03d}Z"


def join_entry(item: dict[str, Any], device: str, signing: Any, ts: str) -> dict[str, Any]:
    """The device's own `device_assign_org` for the item `{org_id, platform_seq, log_head}`, signed with its key."""
    head = item["log_head"]
    body = {
        "org": str(item["org_id"]),
        "seq": int(head["seq"]) + 1,
        "prev": str(head["hash"]),
        "type": "device_assign_org",
        "by": device,
        "ts": ts,
        "v": 1,
        "device": device,
        "platform_seq": int(item["platform_seq"]),
    }
    return sign_log_entry(body, signing)


def items(run: Run) -> list[dict[str, Any]]:
    """The well-formed items of `platform_join` this device signs for (module docstring)."""
    desired = run.desired or {}
    book = run.book
    found = desired.get("platform_join")
    if not isinstance(found, list) or book.org_device or not book.certified:
        return []
    cert = book.certification()
    if cert is None:
        return []
    me = book.device_id
    chosen: list[dict[str, Any]] = []
    for item in found[:MAX_JOINS]:
        if not isinstance(item, dict):
            continue
        org, head = item.get("org_id"), item.get("log_head")
        if not isinstance(org, str) or not isinstance(head, dict) or item.get("platform_seq") != cert.seq:
            continue
        seq = head.get("seq")
        if isinstance(seq, bool) or not isinstance(seq, int) or not isinstance(head.get("hash"), str):
            continue  # a malformed item never stops the joins of the others
        log = book.logs.get(org)
        if log is not None and not platform_join(log.state, {"type": "device_assign_org", "by": me, "device": me}):
            continue  # its verified copy does not allow its own join (assigned, removed, or assigned by an admin)
        chosen.append(item)
    return chosen


async def step(run: Run) -> None:
    if run.desired is None:
        return
    keys = run.context.identity.keys
    device = run.book.device_id
    joined = refused = 0
    for item in items(run):
        org = str(item["org_id"])
        entry = join_entry(item, device, keys.signing_key(), _time(time.time()))
        try:
            await run.sync.client.request("POST", TARGET, {"org_id": org, "entry": entry})
        except HubRefusal as refusal:
            refused += 1
            _line(run, f"refused org={org} code={refusal.code}")
            continue
        joined += 1
        _line(run, f"joined org={org}")
    # the hub's `log` hint of each join starts the next run, which fetches the new logs (the keys follow by catch-up)
    if joined or refused:
        _line(run, f"done joined={joined} refused={refused}")


STEPS = [ReconcileStep(85, "platformjoin", step)]
