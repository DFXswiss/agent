"""What the CI area keeps of a controller's check, so a restart of the runner hands it over instead of ending it
(ADR-1929, amendment of 2026-12-30; the same way as a test run, ADR-3021).

The record is one sealed file per check beside the kept files of the test runs (`workvm.runkeep`, kind `CHECK`), named
by the task and the check's ID, so the task's wipe removes it. `record` writes it, `check_of` reads it back:

- a check that waits for its VM, or whose head is still being unpacked, keeps its order: nothing of its command ran, so
  the next runner starts it under the same ID;
- a check whose job is about to start keeps its job as well (`Begun`): the job in its VM with its start and time limit
  and the VM's lifetime as it was fixed, so the next runner follows it to the same deadline;
- a check that ended keeps its end, written before its VM goes, so no result is lost with the process;
- a check on another device (`agent_runner.ci.placed`) keeps its placement at the hub, which the next runner follows.

The short-lived download link of a head or of its merge base is never kept: `check_of` marks a check that was
handed to the hub with an empty one (`HANDED`), and the area asks the hub for a placement that was not known yet
(`Area._asked_again`).

The areas of the runner share the files. Of several records of one run, one VM or one placement (`holds`), also of
different queues, only one is taken up (`rank`, `Area.take_up`)."""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

from agent_runner.crypto.encoding import format_time
from agent_runner.workvm import lifetime
from agent_runner.workvm.checkkeep import moment
from agent_runner.workvm.testrun import LOST_SECONDS

if TYPE_CHECKING:
    from agent_runner.ci.area import Check

HANDED = ""
"""The link of a check taken up again that the area had handed to the hub (`Check.url`)."""
QUEUED = "hub:"
"""What the `order` of a check of the hub's own queue begins with (`agent_runner.ci.hub_checks`), before the placement:
its area takes up these alone, and the area of the checks other controllers placed here none of them."""
SCALARS = ("placement", "order", "nonce", "cancel", "ready_ms", "started", "workvm_id")
"""The fields of a check that its record holds as they are."""
END = ("state", "reason", "exit_code", "duration_ms", "output_bytes", "summary", "log", "tail", "job_id")
"""The fields of an ended check that its record holds as they are, beside `finished`."""


@dataclass(frozen=True)
class Begun:
    """The job of a check, as it was fixed right before it started."""

    job_id: str
    at: datetime
    """When it started, on the runner's wall clock."""
    seconds: int
    """Its time limit."""
    by_life: bool
    """The lifetime of its VM, not the check's own limit, gives `seconds`."""
    life: lifetime.Lifetime | None

    def until(self) -> datetime:
        """The end of the VM's time, for a VM no area takes up (`workvm.checkkeep.untaken_pass`): the deadline of its
        lifetime, without one the job's limit and the silence a VM is allowed."""
        if self.life is not None:
            return self.life.allocated_at + timedelta(seconds=self.life.limit)
        return self.at + timedelta(seconds=self.seconds + LOST_SECONDS)

    def left(self, now: datetime) -> float:
        """The seconds of the limit that are left; the time without a runner counts."""
        return self.seconds - max(0.0, (now - self.at).total_seconds())


def record(found: Check, now: datetime, *, ended: bool) -> dict[str, Any]:
    """The record of a check as it is `now`; `ended`: its state is final."""
    begun = found.begun
    return {
        "check_id": found.check_id,
        "key": found.key,
        "owner": found.owner.body(),
        "spec": dataclasses.asdict(found.spec),
        "archive": None if found.archive is None else found.archive.name,
        "env": [list(pair) for pair in found.env],
        "handed": found.url is not None,
        **{name: getattr(found, name) for name in SCALARS},
        "begun": None
        if begun is None
        else {
            "workvm_id": found.workvm_id,
            "job_id": begun.job_id,
            "at": begun.at.isoformat(),
            "seconds": begun.seconds,
            "by_life": begun.by_life,
            "life": lifetime.kept(begun.life),
            "until": begun.until().isoformat(),
        },
        "ended": None
        if not ended
        else {**{name: getattr(found, name) for name in END}, "finished": found.finished or format_time(now)},
    }


def holds(found: Check) -> set[str]:
    """What at most one kept check may hold, whatever queue it is of: its ID, its run (the key and the run nonce), the
    VM it was left in, the placement it follows and the placement it was started for. The VM an ended check on another
    device names is that device's, which may be this one; and the source and the target of a placement may be the same
    device, so both may name it."""
    held = {f"check {found.check_id}", f"run {found.nonce} {found.key}"}
    if found.placement is not None:
        held.add(f"placement {found.placement}")
    elif found.workvm_id is not None:
        held.add(f"vm {found.workvm_id}")
    if found.order is not None:
        held.add(f"order {str(found.order).removeprefix(QUEUED)}")
    return held


def rank(found: Check) -> int:
    """Which of several records that hold the same is taken, the lowest first: one that ended, one whose job began, one
    on another device, one of which nothing ran. So no copy starts a run that another record goes on with."""
    if found.finished is not None:
        return 0
    if found.begun is not None:
        return 1
    return 2 if found.placement is not None else 3


def check_of(kept: Mapping[str, Any], spool: Path | None, now: datetime, clock: float) -> Check:
    """The check of a record on this process's clock (`clock` at the moment `now`), its archive in `spool`; `KeyError`,
    `TypeError`, `ValueError` or `LinkRefused` for a record of another form."""
    from agent_runner.ci.area import CHECK_ID, FINAL, Check, Spec, owner_of  # noqa: PLC0415 - the area imports this

    if CHECK_ID.fullmatch(kept["check_id"]) is None:
        raise ValueError("check_id")
    archive, begun, ended = kept["archive"], kept["begun"], kept["ended"]
    found = Check(
        kept["check_id"],
        str(kept["key"]),
        owner_of(kept["owner"]),
        Spec(**kept["spec"]),
        None if archive is None or spool is None else spool / Path(archive).name,
        tuple((str(name), str(value)) for name, value in kept["env"]),
        hub_placed=kept["order"] is not None,
        url=HANDED if kept["handed"] else None,
        kept=True,
        **{name: kept[name] for name in SCALARS},
    )
    if begun is not None:
        if not isinstance(begun["workvm_id"], str) or begun["workvm_id"] != kept["workvm_id"]:
            raise ValueError("workvm_id")
        found.begun = Begun(
            str(begun["job_id"]),
            moment(begun["at"]),
            int(begun["seconds"]),
            bool(begun["by_life"]),
            lifetime.taken_up(begun["life"], now, clock),
        )
        found.state, found.job_id, found.job_started_at = "running", found.begun.job_id, found.begun.at
    if ended is not None:
        if ended["state"] not in FINAL:
            raise ValueError("state")
        for name in (*END, "finished"):
            setattr(found, name, ended[name])
    return found
