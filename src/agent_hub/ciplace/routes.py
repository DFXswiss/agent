"""The routes of a CI check the hub places on any device with room (ML-20, `agent_hub.ciplace.store`; 03-api.md
section 6.1). Only the two routes of a new placement, `room` and `place`, are behind the switch `ci_check_anywhere`;
`poll`, `cancel` and `report` are always served, so a placement made while the switch was on finishes and is reported
after it was switched off (`store` "The switch", Review 2 defect 3):

- `POST /v1/device/ci-placements/room` (the controller's device): `{session_id, cpus}` -> `{room}`, whether a device
  of the session's workgroup has room for the check now; decides nothing and keeps a check without room as waiting
  (`store.WAIT_LEASE`).
- `POST /v1/device/ci-placements` (the controller's device): `{session_id, ticket, cpus, epoch, order_sealed}` -> the
  request `{id, state, reason, target_id, result_sealed}`, stored `requested`; the job `ciplace.place` places it
  (`agent_hub.ciplace.jobs`). A repeated request of the same ticket answers its row as it stands.
- `POST /v1/device/ci-placements/poll` (the controller's device): `{ids}` -> `{placements}`, the states of its
  placements (`requested` until the job placed it); reads only.
- `POST /v1/device/ci-placements/cancel` (the controller's device): `{id, reason}` -> the placement. With
  `{ticket, session_id, cpus, reason}` it settles a request whose answer was lost (`store.withdraw`): only a check no
  device claimed ends, a claimed one is answered as it stands, and a ticket without a row gets one that ended.
- `POST /v1/device/ci-placements/report` (the device the check is placed on): `{id, state, result_sealed?}` with
  `running` (the claim, before the target obtains the VM), `ended` (with the sealed result), `refused` or `gone` (its
  result could not be sealed: ended `gone` `unsealed`) -> `{state, cancel, claimed}`; the target starts the command
  only after `claimed` true. A check of the hub's own queue (`ci_checks` of the device state, `agent_hub.cicontrol`)
  ends with the plain `result` instead of `result_sealed`.

`403 forbidden` for a session the caller may not ask for, `404 not_found` for a placement that is not the caller's.
Every device whose orders or answers changed is told to read its desired state (`reconcile`) after the commit. No
route takes or waits for the global audit lock (ADR-1191, `store` "Time"): the decisions are the job's, and the
routes' write log rows wait for their place instead (`agent_hub.audit.readwait.CI_PLACEMENT_ROUTES`).

The acceptance after the release (ML-20): `store.waited_with_room` over the placements since the release is zero - no
check waited more than 60 seconds for a device while one had room - and every request a device of the workgroup could
take was placed by the job's next round (tested in `tests/platform/hub/ciplace/test_routes.py`).
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr, model_validator

from agent_hub.cicontrol import STATUSES_JOB, waits
from agent_hub.ciplace import store
from agent_hub.db.pool import transaction
from agent_hub.device.keys import ActiveDevice, device_id
from agent_hub.features import CI_CHECK_ANYWHERE
from agent_hub.http.context import Context, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.jobs import wake
from agent_hub.stream.publish import hint

router = HubRouter()

UUID_PATTERN = r"^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$"
SEALED_PATTERN = r"^[A-Za-z0-9_-]+$"
BASE = "/v1/device/ci-placements"


class Closed(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Room(Closed):
    session_id: Annotated[StrictStr, Field(pattern=UUID_PATTERN)]
    cpus: Annotated[StrictInt, Field(ge=1, le=64)]


class Place(Room):
    ticket: Annotated[StrictStr, Field(pattern=r"^[0-9a-f]{32}$")]
    epoch: Annotated[StrictInt, Field(ge=1, le=2**31 - 1)]
    order_sealed: Annotated[StrictStr, Field(min_length=1, max_length=store.ORDER_MAX, pattern=SEALED_PATTERN)]


class Poll(Closed):
    ids: Annotated[
        list[Annotated[StrictStr, Field(pattern=UUID_PATTERN)]], Field(min_length=1, max_length=store.POLL_MAX)
    ]


class Cancel(Closed):
    """The placement by its `id`, or by the `ticket` of its request with the session and cores of that request."""

    id: Annotated[StrictStr, Field(pattern=UUID_PATTERN)] | None = None
    ticket: Annotated[StrictStr, Field(pattern=r"^[0-9a-f]{32}$")] | None = None
    session_id: Annotated[StrictStr, Field(pattern=UUID_PATTERN)] | None = None
    cpus: Annotated[StrictInt, Field(ge=1, le=64)] | None = None
    reason: Literal["superseded", "closed", "stopped"]

    @model_validator(mode="after")
    def _fits(self) -> Cancel:
        named = self.model_fields_set - {"reason"}
        if named not in ({"id"}, {"ticket", "session_id", "cpus"}) or None in (getattr(self, name) for name in named):
            raise ValueError("id")
        return self


Count = Annotated[StrictInt, Field(ge=0, le=2**31 - 1)] | None


class Counts(Closed):
    passed: Count = None
    failed: Count = None
    skipped: Count = None
    errors: Count = None


class Result(Closed):
    """The end of a check of the hub's own queue: metadata, never a line of its output."""

    state: Literal["passed", "failed", "timed_out", "cancelled", "error"]
    reason: Annotated[StrictStr, Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")] | None
    exit_code: Annotated[StrictInt, Field(ge=-(2**31), le=2**31 - 1)] | None
    duration_ms: Annotated[StrictInt, Field(ge=0, le=2**53 - 1)]
    counts: Counts | None
    check_id: Annotated[StrictStr, Field(pattern=r"^ck-[0-9a-f]{12}$")] | None
    job_id: Annotated[StrictStr, Field(pattern=r"^j-[0-9a-f]{12}$")] | None
    workvm_id: Annotated[StrictStr, Field(pattern=r"^wvm-[0-9a-f]{8}$")] | None


class Report(Closed):
    """`result_sealed`, or `result` for a check of the hub's own queue, comes with `ended` and only with it."""

    id: Annotated[StrictStr, Field(pattern=UUID_PATTERN)]
    state: Literal["running", "ended", "refused", "gone"]
    result_sealed: (
        Annotated[StrictStr, Field(min_length=1, max_length=store.RESULT_MAX, pattern=SEALED_PATTERN)] | None
    ) = None
    result: Result | None = None

    @model_validator(mode="after")
    def _fits(self) -> Report:
        if [self.result_sealed, self.result].count(None) != (1 if self.state == "ended" else 2):
            raise ValueError("result_sealed")
        return self


async def _run[T](context: HubContext, work: Callable[[Any], tuple[T, list[str]]]) -> T:
    """One transaction with its one commit; the devices it names are told to read their desired state afterwards."""

    def run() -> tuple[T, list[str]]:
        with transaction(context.pool) as connection:
            return work(connection)

    answer, told = await asyncio.to_thread(run)
    for device in dict.fromkeys(told):
        hint(UUID(device), "reconcile")
    return answer


@router.post(BASE + "/room", auth="device", right="device", feature=CI_CHECK_ANYWHERE)
async def post_room(context: Context, principal: ActiveDevice, body: Room) -> dict[str, Any]:
    """Whether a device of the session's workgroup has room for the check now (module docstring)."""
    now, online = context.clock(), context.config.device_online_seconds
    return await _run(
        context,
        lambda db: (
            store.room(db, device_id(principal), body.session_id, body.cpus, now=now, online_seconds=online),
            [],
        ),
    )


@router.post(BASE, auth="device", right="device", feature=CI_CHECK_ANYWHERE)
async def post_place(context: Context, principal: ActiveDevice, body: Place) -> dict[str, Any]:
    """Store the request of the check; the job places it (module docstring)."""
    now = context.clock()
    return await _run(context, lambda db: (store.place(db, device_id(principal), body.model_dump(), now), []))


@router.post(BASE + "/poll", auth="device", right="device")
async def post_poll(context: Context, principal: ActiveDevice, body: Poll) -> dict[str, Any]:
    """The states of the caller's placements (module docstring)."""
    return await _run(context, lambda db: ({"placements": store.poll(db, device_id(principal), body.ids)}, []))


@router.post(BASE + "/cancel", auth="device", right="device")
async def post_cancel(context: Context, principal: ActiveDevice, body: Cancel) -> dict[str, Any]:
    """The controller cancels its check, or settles one whose placement it does not know (module docstring)."""
    now, source = context.clock(), device_id(principal)

    def work(db: Any) -> tuple[dict[str, Any], list[str]]:
        if body.id is None:
            answer, target = store.withdraw(db, source, body.model_dump(), now)
        else:
            answer, target = store.cancel(db, source, body.id, body.reason, now)
        return answer, [] if target is None else [target]

    return await _run(context, work)


@router.post(BASE + "/report", auth="device", right="device")
async def post_report(context: Context, principal: ActiveDevice, body: Report) -> dict[str, Any]:
    """The target's report of a check placed on it (module docstring). The hub's CI controller shows on GitHub that the
    check began or ended: its pass begins after the commit and never in this request (KONZEPT E-105). A refused check
    is back in the queue, which the open pages of its task are told."""
    now = context.clock()
    answer = await _run(context, lambda db: store.report(db, device_id(principal), body.model_dump(), now))
    wake(STATUSES_JOB)
    if answer["state"] == store.REQUESTED:
        await asyncio.to_thread(waits.tell, context.pool, placements=[body.id])
    return answer
