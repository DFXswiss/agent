"""The jobs of the models area (ADR-027 section 4 `<area>/jobs.py:JOBS`, ADR-081 section 7, ADR-818 section 6).

`models.dfx_keys` runs every 10 s: one pass of `agent_hub.models.dfx.plan` (revoke the keys of org devices that left,
request keys for the serving org devices while billing is active). After the commit it sends the content-free hint
`reconcile {}` to the elected issuer when something changed (it then creates or deletes keys at once instead of at its
next fetch of the device state) and to every org device whose key was revoked (it drops the envelope).

`models.access_review` runs every 60 s: the hub decides the model access again for the sessions whose wait has ended,
for the live sessions on a subscription of the organization and for those whose order names an access with a limit
that is not older than the order (`agent_hub.models.occasions.review`): release times pass, and releases end, without
any event, and the decision after a reported observation or refusal may have failed.

`models.access_pending` runs every 30 s: the open rows of `hub.access_pending` older than ten seconds, whose decision
the notification worker did not make right after the answer (a hub process that stopped after the commit), are decided
now (`agent_hub.models.pending.left_over`). These two jobs wait for a lock only for a moment and come back soon for what
they left over (`agent_hub.jobs.turns`, ADR-4716 section 7). A missing first decision of a subagent is the job
`sessions.first_start`'s (`agent_hub.sessions.first_start`).

`models.refusal_wake` runs every 15 s: the main sessions the model provider refused and no runner continues are
continued by the hub, and the devices are told of the continuations that are due
(`agent_hub.sessions.model_wake.run`, ADR-4686). `models.refused_logins` runs every 300 s: the safety net of the event
that continues the sessions a refused login stopped, and the notice to the person who can renew it
(`agent_hub.sessions.model_wake.logins`). It looks at one page of tasks per pass and is woken again after a second until
it saw them all. Both wait for a lock only for a moment, as the jobs above.

`access.candidate_rows` runs at start, before the hub serves its first request (`at_start`), and every minute (ADR-1963
section 2): the prepared candidate lists of the access decision whose rows do not hold any more - versions moved, a log
entry appended, a MAC that does not verify after a rotation of the hub's key, no list yet after a deploy or a restore -
are built again outside any request (`candidate_rows.rebuild`). At start no request has to judge an organization's
candidates itself: a first `POST /v1/tasks` that built three lists of 60 candidates in the request took 97 to 123 ms,
the requests after it 54 to 91 ms (tr-a09b0f6ef0fb). A failure of one organization is logged and leaves the others to
the pass (`rebuild`); only a pass that cannot read which lists exist stops the start, as every `at_start` job does.

`models.names` runs at start and every hour: the names of the model catalog are kept in `hub.model_name`, from which
every answer that names a model reads them (`agent_hub.models.names`).

`models.lists_named` and `models.lists` keep the model list of each organization for each of its members in
`hub.org_model_list`, which `GET /v1/orgs/{org}/models` answers as it is (`agent_hub.models.lists`, KONZEPT E-101 and
E-105, ADR-5092). `models.lists_named` is woken by every committed write that changes what a list shows, with the rows
it concerns, and computes them at once (a burst of wakes is one pass every 0.2 s); it wakes itself at the earliest time
a stored row names. `models.lists` computes every row after the start of the hub and after a write that may concern
every row (wakeable, at least 2 s after its last pass), and every 60 s the rows older than that: the safety net of the
events, which logs what it finds changed. A DFX key that `models.dfx_keys` revokes names its device to the first one.
Each pass of `models.lists` also stores that the jobs live (`hub.org_model_list_alive`): a list is answered while they
do, whatever the age of its row, as long as the row was computed for the membership the pair has now and no
computation of the pair failed since. At the commit of a row that names an earlier time than any the jobs know,
`models.lists` wakes `models.lists_named`, which never pauses past that time.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from agent_hub.billing import binding
from agent_hub.db.pool import transaction
from agent_hub.jobs import Job
from agent_hub.models import candidate_rows, dfx, listnames, lists, names, occasions, pending, verdict_key
from agent_hub.sessions import model_wake
from agent_hub.stream.publish import hint

INTERVAL_SECONDS = 10.0


def keys_pass(context: Any) -> list[UUID]:
    """One pass (module docstring); the devices that were hinted."""
    binding.bind(context.config)
    now = context.clock()
    with transaction(context.pool) as connection:
        done = dfx.plan(connection, now)
        elected = dfx.issuer(connection, now, context.config.device_online_seconds)
    hinted = list(done.revoked)
    if elected is not None and (done.requested or done.revoked):
        hinted.append(elected)
    for device in hinted:
        hint(device, "reconcile")
    # a revoked key may end the DFX access of its organization: the stored model lists follow now (ADR-5092)
    listnames.named(devices=done.revoked)
    return hinted


def candidate_rows_pass(context: Any) -> int:
    """One pass of the job `access.candidate_rows` (module docstring, `candidate_rows.rebuild`) on the hub clock; the
    number of lists read."""
    config = context.config
    key = verdict_key.derive(config.signing_key, config.hub_key_id)
    return candidate_rows.rebuild(lambda: transaction(context.pool), config.platform_root_key, key, context.clock())


JOBS = (
    Job(
        "access.candidate_rows",
        candidate_rows.JOB_SECONDS,
        candidate_rows_pass,
        initial_delay_seconds=candidate_rows.JOB_SECONDS,
        at_start=True,
    ),
    Job(
        "models.names",
        names.FILL_SECONDS,
        names.fill_pass,
        initial_delay_seconds=names.FILL_SECONDS,
        at_start=True,
    ),
    Job(
        lists.NAME,
        lists.INTERVAL_SECONDS,
        lists.Pass(),
        wakeable=True,
        spacing_seconds=lists.SPACING_SECONDS,
    ),
    Job(
        lists.NAMED_NAME,
        lists.INTERVAL_SECONDS,
        lists.Named(),
        wakeable=True,
        spacing_seconds=lists.NAMED_SPACING_SECONDS,
    ),
    Job("models.dfx_keys", INTERVAL_SECONDS, keys_pass, initial_delay_seconds=5.0),
    Job("models.access_review", occasions.REVIEW_SECONDS, occasions.review, initial_delay_seconds=20.0, wakeable=True),
    Job("models.access_pending", pending.JOB_SECONDS, pending.left_over, initial_delay_seconds=15.0, wakeable=True),
    Job(model_wake.JOB, model_wake.JOB_SECONDS, model_wake.run, initial_delay_seconds=15.0, wakeable=True),
    Job(
        model_wake.LOGIN_JOB,
        model_wake.LOGIN_JOB_SECONDS,
        model_wake.logins,
        initial_delay_seconds=30.0,
        wakeable=True,
    ),
)
