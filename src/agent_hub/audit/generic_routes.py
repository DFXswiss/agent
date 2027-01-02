"""Write routes whose audit is the request pipeline's generic row `request.write` (ADR-063 section 1).

A route belongs here only when a success may leave nothing worth a row of its own:

* it creates a short-lived challenge: the WebAuthn `begin` ceremonies and `POST /v1/recovery/finish` (the proof opens
  the registration ceremony; the recovery itself is audited when that registration finishes, `auth.recovery finish`),
  and `POST /v1/vnc/{request}/passes` (a pass to one screen, valid for one minute and one use; its use is audited as
  `vnc.connect` and `vnc.close`, ADR-106 section 3a);
* it takes a short-lived claim: `POST /v1/device/renewal-claims`, a device's word before it renews a subscription login
  at the provider, good for 15 minutes and asked for about once per renewal (ADR-092 section 2); the renewal itself is a
  new version of the record and writes `credential.put`;
* it reports what the device holds and asks what may run: `POST /v1/device/sign-in-places`, the automatic sign-ins of a
  device and its free memory, every 15 seconds while there are any (05-runner.md section 11.3); the transitions of a
  login's request and the write of its record are the trace;
* it carries data whose own records are their trace: `POST /v1/device/outbox` (telemetry items - usage, metrics,
  quotas, VM states - stored with the outbox receipt; events, transitions and audit items write their own rows) and
  `POST /v1/device/requests/{id}/responses` (encrypted response parts; the state changes write `device_request.*`), and
  `PUT /v1/device/contexts/{object}/chunks/{index}` (sealed chunks of a context checkpoint, 128 for one of 32 MiB; the
  commit writes `session.context_saved`, a quota refusal `session.context_refused`, ADR-072; the accepted
  chunks of a window are one generic row that names them all, `agent_hub.audit.pieces`),
  `PUT /v1/subscriptions/{id}/addresses` and `PUT /v1/device/subscriptions/{id}/addresses` (the sealed address of
  a subscription for the members of its organizations, ADR-1892 section 6c: each write
  appends its rows to `hub.subscription_address` - its own record, append-only for the writer, with the record, the
  organization, the epoch, the author and the time -, and the measuring device or a client that opens the record writes
  it again where it is due),
  `POST /v1/orgs/{org}/credentials/rotations/{id}/records` (one part of the records of a rotation of an organization's
  key, sealed again and kept beside the stored ones; the end of the rotation writes `credential.rotate`, ADR-1882),
  `PUT /v1/workgroups/{wg}/attachments/{object}/chunks/{index}` (sealed chunks of a file attached to a prompt, up to
  32 per file; the commit writes `attachment.stored`, ADR-109; its row as for a checkpoint),
  `POST /v1/device/sessions/{session}/browser/live` (the latest live frame of a watched platform browser, up to five
  per second and replaced by the next; who watches is audited as `read.stream.browser`, KOR-44), and
  `POST /v1/device/requests/{id}/picture` (the newest picture of a check for humans of a login, relayed only and
  replaced by the next, at most 80 per login; the `verify` response that follows and the request's transitions are the
  trace, ADR-100 amendment of 2026-12-12), and
  `POST /v1/device/requests/{id}/release-review` (the central executor's question whether it may write the GitHub
  approval of a release, asked every few seconds while it waits; a permission is kept in `hub.release_review`, its
  own record with every change in `hub.row_history`, and its outcome comes with the response, ADR-1821 section 7),
  and `POST /v1/device/requests/{id}/person-act` (the same question before an act of a person on GitHub; the permission
  is kept in `hub.person_act`, and the order and the outcome write `pr.person_act`, ADR-3726);
* it only marks the caller: joining the community and its read position (`POST /v1/community/join`,
  `PUT /v1/community/read`, KOR-26), and the read time of direct messages (`PUT /v1/direct-messages/read`, ADR-1050;
  a send writes its own `direct_message.send` row); the posts, deletions, keys and moderation write their own
  `community.*` rows; the
  laptop bridge's long poll (`POST /v1/me/host/poll`, ADR-904 stage S4a), which marks the bridge seen about every 20
  seconds while it runs - a request it takes writes its own `host.use` row; and the number of the caller's own GitHub
  account (`PUT /v1/me/github-account`, ADR-3726), kept in `hub.github_account` with every change in
  `hub.row_history`; and the pull request a person asks the hub to read for an act of their own
  (`POST /v1/orgs/{org}/person-pulls`, ADR-3819), kept with what was read in `hub.person_pull` in the same way, whose
  later `GET` and act write their own rows; and the figures of named tasks a reader of a workgroup asks for
  (`POST /v1/workgroups/{wg}/coordinator-figures`), kept with who asked and the answer in `hub.coordinator_figures`;
* it is anonymous UI health telemetry: `POST /v1/telemetry/ui` adds to daily counters that name nobody (ADR-086
  section 5); a row of its own would add nothing but a trace of the sender;
* it is a GitHub webhook delivery: `POST /v1/github/webhooks` stores the verified delivery's routed fields in
  `hub.github_delivery` (its own record, append-only) and counts it; GitHub sends one for every job of every CI run
  (ADR-798 A1), so an audit row each would only repeat that table;
* it is a central executor's report of its GitHub budgets: `POST /v1/device/github-budgets` stores the report in
  `hub.github_budget_word`, `hub.github_budget_count` and `hub.github_budget_window` (its own record) and answers the
  shared view; every executor reports every ten seconds (ADR-1051), so an audit row each would only repeat them;
* it is a poll of the central admission of a VM start: `POST /v1/device/work-start` (WORK-START) keeps each ticket,
  its order, lease, retry time, grant and close in `hub.work_start` (its own record, never deleted), and a runner polls
  every waiting ticket every two seconds, so an audit row each would only repeat that table; a release of the session
  it asks for is recorded on the session as every release of ADR-631 is (`hub.session.release_*`, the mark
  `release_requested` of `agent_hub.capacity.marks`). Its write log row waits for its place in the chain while another
  transaction holds the audit lock (`agent_hub.audit.readwait.WORK_START_ROUTES`), so no request waits for it;
* it is the periodic report of the minimal VM launcher of a runner device: `POST /v1/device/launcher/report`
  (ADR-2020 section 3 point 4, ML-03) stores the newest report of the device in `hub.launcher_report` (its own record,
  the changes of the device's state kept by its history trigger), and a launcher reports every 15 seconds, so an audit
  row each would only repeat that table; the result of an order writes its own `device.launcher_order` row;
* it is a report or the end of a placed work VM (ML-18, switch `work_vm_anywhere`): `POST
  /v1/device/work-placements/report` and `POST /v1/device/work-placements/cancel` keep each placement's state, lease
  and reason in `hub.work_placement` (its own record, never deleted, every change of state kept by its history
  trigger), and a target reports every live placement every 30 seconds, so an audit row each would only repeat that
  table;
* it is a report of a build of an image of the VMs or the operator's order of one (ADR-2020 D-2020-8, ML-05, switch
  `central_images`): `POST /v1/device/image-builds/{id}/report` and `POST /v1/platform/image-builds` keep each build's
  order, state, device, executor, digest and size in `hub.vm_image_build` and each published image in `hub.vm_image`
  (their own record, never deleted, every change of a build's state and placement and of an image's retirement kept by
  their history triggers), so an audit row each would only repeat those tables. Their write log rows wait for their
  place in the chain while another transaction holds the audit lock (`agent_hub.audit.readwait.IMAGE_ROUTES`);
* it is a step of the operation protocol of a handed-over operation (ADR-538 section 4b): the route of a pre-check, the
  pre-check request, a value of the central executor, a receiver's read and take of it and a request for re-delivery
  (`POST /v1/device/central-checks/route`, `POST /v1/device/central-checks`, `POST /v1/device/central-transfers/answer`,
  `/peek`, `/take`, `/redeliver`) are recorded as metadata in `hub.central_route` and `hub.central_transfer` (their own
  record, append-only), several per operation, and the operation itself is audited by its registration and steps;
* it is a step of a placed run (rule E-92, ADR-1776): a target's report of an attempt and a source's cancel of it
  (`POST /v1/device/run-placements/report`, `/cancel`) are recorded in `hub.run_placement` (its own record, never
  deleted) with every change of state kept in `hub.row_history`, and a target renews its attempt's lease every thirty
  seconds, so an audit row each would only repeat that table; the `test.run` itself is audited by its registration.
  Their write log rows wait for their place in the chain the same way as the work start's (`WORK_START_ROUTES`);
* it is a step of a CI check the hub placed on another device (ML-20, `agent_hub.ciplace`): the question for room, the
  placement, the controller's poll and cancel and the target's report (`POST /v1/device/ci-placements`, `/room`,
  `/poll`, `/cancel`, `/report`) are kept in `hub.ci_placement` (its own record, never deleted, every change of its
  target, state, cancel, claim time, placement time or VM size in `hub.row_history`), and the controller polls a
  placement every few seconds, so an audit row each would only repeat that table. Their write log rows wait for their
  place in the chain while another transaction holds the audit lock (`agent_hub.audit.readwait.CI_PLACEMENT_ROUTES`), so
  no request of them waits;
* it is a step of the guest's own link to the hub (ML-06, switch `guest_hub_link`, `agent_hub.guestlink`): a device's
  request for the link of a work VM it started and its end of the links of a VM it deleted, the guest's one sign-in
  with its single-use code and its health report (`POST /v1/device/guest-links`, `.../end`, `POST /v1/guest/enroll`,
  `POST /v1/guest/health`) are kept in `hub.guest_link` (its own record, never deleted, the enrollment and the end
  kept in `hub.row_history`), and every work VM reports every 30 seconds, so
  an audit row each would only repeat that table. Their write log rows wait for their place in the chain while another
  transaction holds the audit lock (`agent_hub.audit.readwait.GUEST_LINK_ROUTES`), so no request of them waits;
* it is a report of a registered operations source: `POST /v1/ops/reports` (ADR-4755) overwrites the one row of its
  source and kind in `hub.ops_report`, whose replaced values stay in `hub.row_history` but for a host's figures
  without a change of state and the passed single tests of a run (`agent_hub.storage.history`), and a host reports
  every minute, so an audit row each would only repeat that table;
* it is the start or the end of a VM of a measuring run on its device (ADR-2852, `agent_hub.measuring`): `POST
  /v1/device/measuring-jobs/{id}/start` and `.../end` are kept in `hub.measuring_job` and `hub.measuring_row`
  (their own record, never deleted, every change in `hub.row_history`), and a night has hundreds
  of such VMs, so an audit row each would only repeat those tables; the start and the stop of a run write their own
  rows. Their write log rows wait for their place in the chain (`agent_hub.audit.readwait.MEASURING_ROUTES`);
* it reads: `POST /v1/me/pr-involvement` answers the page of the `GET` of its path for more tags than an address carries
  and stores nothing (LISTS-TOOK-PART-MADE). Its write log row waits for its place in the chain while another
  transaction holds the audit lock (`agent_hub.audit.readwait.PR_INVOLVEMENT_ROUTE`), so no request of it waits. So do
  the searches of a list, whose text no address may carry (`agent_hub.events.views`, LISTS-VIEWS): `POST
  /v1/workgroups/{wg}/logs/search`, `POST /v1/me/step-confirmations/search`, `POST /v1/platform/invites/search` and
  `POST /v1/platform/operations/search` (ADR-4753) answer a page of the `GET` of the list
  (`agent_hub.audit.readwait.SEARCH_ROUTES`);
* it is the question of a device's CI controller for its check runs (ADR-4550, `agent_hub.ghmirror.cireports`): `POST
  /v1/device/github-mirror/{owner}/{name}/ci-reports` keeps the controller's creations without an answer and what the
  hub authorized in `hub.ci_creation` (its own record, never deleted, every change in `hub.row_history`), and the
  controller asks again every few seconds while one waits. Its write log rows wait for their place while another
  transaction holds the audit lock (`agent_hub.audit.readwait.CI_REPORTS_ROUTE`);
* it asks for the decision of a registration the hub answered `queued`: `POST /v1/device/operations/answer`
  (`agent_hub.operations.later`, ADR-5802) stores nothing, and the registration writes its own row when it is decided.
  Its write log rows wait for their place the same way (`agent_hub.audit.readwait.REGISTRATION_ROUTES`).

An idempotent repeat of any other route is declared by its handler (`agent_hub.audit.recorder.unchanged`). For every
other successful write a request without a row of its own is a defect (`agent_hub.http.writelog`); the pipeline's
generic row still records it.
"""

from __future__ import annotations

GENERIC: frozenset[tuple[str, str]] = frozenset(
    {
        ("POST", "/v1/passkeys/register/begin"),
        ("POST", "/v1/passkeys/login/begin"),
        ("POST", "/v1/recovery/finish"),
        ("POST", "/v1/vnc/{request}/passes"),
        ("POST", "/v1/device/outbox"),
        ("POST", "/v1/device/renewal-claims"),
        ("POST", "/v1/device/sign-in-places"),
        ("POST", "/v1/device/work-start"),
        ("POST", "/v1/device/launcher/report"),
        ("POST", "/v1/device/work-placements/report"),
        ("POST", "/v1/device/work-placements/cancel"),
        ("POST", "/v1/device/guest-links"),
        ("POST", "/v1/device/guest-links/end"),
        ("POST", "/v1/guest/enroll"),
        ("POST", "/v1/guest/health"),
        ("POST", "/v1/device/image-builds/{id}/report"),
        ("POST", "/v1/platform/image-builds"),
        ("POST", "/v1/device/requests/{id}/responses"),
        ("POST", "/v1/community/join"),
        ("PUT", "/v1/community/read"),
        ("PUT", "/v1/direct-messages/read"),
        ("PUT", "/v1/device/contexts/{object}/chunks/{index}"),
        ("PUT", "/v1/workgroups/{wg}/attachments/{object}/chunks/{index}"),
        ("PUT", "/v1/subscriptions/{id}/addresses"),
        ("PUT", "/v1/device/subscriptions/{id}/addresses"),
        ("POST", "/v1/orgs/{org}/credentials/rotations/{id}/records"),
        ("POST", "/v1/device/sessions/{session}/browser/live"),
        ("POST", "/v1/device/requests/{id}/picture"),
        ("POST", "/v1/device/requests/{id}/release-review"),
        ("POST", "/v1/device/requests/{id}/person-act"),
        ("PUT", "/v1/me/github-account"),
        ("POST", "/v1/orgs/{org}/person-pulls"),
        ("POST", "/v1/workgroups/{wg}/coordinator-figures"),
        ("POST", "/v1/telemetry/ui"),
        ("POST", "/v1/github/webhooks"),
        ("POST", "/v1/device/github-budgets"),
        ("POST", "/v1/ops/reports"),
        ("POST", "/v1/me/host/poll"),
        ("POST", "/v1/me/pr-involvement"),
        ("POST", "/v1/workgroups/{wg}/logs/search"),
        ("POST", "/v1/me/step-confirmations/search"),
        ("POST", "/v1/platform/invites/search"),
        ("POST", "/v1/platform/operations/search"),
        ("POST", "/v1/device/central-checks/route"),
        ("POST", "/v1/device/central-checks"),
        ("POST", "/v1/device/central-transfers/answer"),
        ("POST", "/v1/device/central-transfers/peek"),
        ("POST", "/v1/device/central-transfers/take"),
        ("POST", "/v1/device/central-transfers/redeliver"),
        ("POST", "/v1/device/run-placements/report"),
        ("POST", "/v1/device/run-placements/cancel"),
        ("POST", "/v1/device/ci-placements"),
        ("POST", "/v1/device/ci-placements/room"),
        ("POST", "/v1/device/ci-placements/poll"),
        ("POST", "/v1/device/ci-placements/cancel"),
        ("POST", "/v1/device/ci-placements/report"),
        ("POST", "/v1/device/measuring-jobs/{id}/start"),
        ("POST", "/v1/device/measuring-jobs/{id}/end"),
        ("POST", "/v1/device/github-mirror/{owner}/{name}/ci-reports"),
        ("POST", "/v1/device/operations/answer"),
    }
)
