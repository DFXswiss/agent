# CI-RETRY – contract changes

ADR-027 section 3 (additive: every message that was valid stays valid).

A check of the platform's CI controller (spec 16 section 18.1) that ends `error` because of a fault of the platform's
infrastructure - no CI VM (`workvm_unavailable`, `upstream_error`, `device_short`, `volume_failed`, the queue's
`timeout`), a VM that was lost (`vm_lost`), the transfer or start in the VM (`transfer_failed`, `start_failed`), a
runner restart (`runner_restarted`) - runs again by a schedule the hub decides and sends.
A running check outlives a restart of the runner (ADR-1929, amendment of 2026-12-30); one that could not be handed over ends `runner_restarted`, and a light one runs again however often that happens (`uncounted`).
A heavy check never runs again by itself: the hub sends no schedule for one (`heavy`) since the owner's rule of 2026-12-30 (ADR-1929, last amendment), and since ADR-4552 no heavy check runs in the CI at all, on a person's command neither (last section).
The controller on the pool device only carries the schedule out
(KONZEPT E-76, ADR-820 section 4: "the retry schedule of an operation as a field", "the thresholds as fields of the
device's desired state").

## `ci_retry` of `GET /v1/device/state`

- `api/device-state.response.json`, active device: the optional object `ci_retry` with `api` (1), `attempts` (runs of
  one check at most, the first included, 1-10), `backoff_s` (the seconds before the second run and every later one, 1-9
  values of 0-3600; the last value for every later run) and `reasons` (the closed codes after which a check that ended
  `error` runs again, 1-32 codes `^[a-z][a-z0-9_]{0,39}$`).
- The hub sends it to every device (`agent_hub.capacity.ci_retry.policy`, provided by `agent_hub.capacity`): 3 runs,
  60 s and then 300 s, the reasons listed above.
  The end of a check's own command - `failed` (its exit code) or `timed_out` (its own time limit) - is no `error` and
  never runs again by itself; nor does `passed` or `cancelled`.
- Added 2026-12-28 (#3866): the optional object `heavy` with `attempts` (runs of one heavy check at most, the first
  included, 1-10) and `reasons` (1-32 codes of the same form); the waits are those of `backoff_s`.
  The hub sent 2 runs and the one reason `runner_restarted` until 2026-12-30 (#4544) and sends no `heavy` since; the field stays valid.
  Without it no heavy check runs again by itself; an older runner reads past it and leaves a heavy check
  as it ended.
- Added 2026-12-30 (#4528): the optional array `uncounted` (1-32 codes of the same form): a run that ended with one of them uses up none of the `attempts`, neither those of a light check nor those of `heavy`.
  Whether the check runs again at all is still said by `reasons` and `heavy.reasons`.
  The hub sends the one code `runner_restarted`.
  Without it (an older hub) every run counts; an older runner or controller reads past it and counts every run.
- An older hub sends no `ci_retry`: the device repeats nothing, as before (no default of the device).

## The runner's CI area (local socket, not a contract of the hub)

- Op `retry`: answers `{"retry": {attempts, backoff_s, reasons, uncounted?, heavy?}}` from the latest device state once its shape
  fits the contract, else `{"retry": null}`; before the first device state after a start of the runner it refuses
  `not_ready` (not known yet).
  The controller audits and counts an `error` end at once, but the retry decision, of a heavy check as well, waits until the
  answer is known - its status meanwhile `pending` "ended (REASON), waiting for the retry schedule", at most 300 s
  (`UNJUDGED_KEEP_S`), then it is judged as without a schedule.
  An end `runner_restarted` waits without that limit: a runner that comes back late never makes it final.
  A person's new command that names such a check runs it again under its next key.
  A newer head or a closed pull request drops the waiting decision and cancels nothing; a newer head posts `error`
  "superseded by a newer head" on the old head's statuses.
  A draft without the label `ci` leaves it to the schedule: a retry it queues waits paused, and the label alone starts
  nothing.
  The ledger keeps the waiting decision (`ended` with `pending`, the wall-clock time of the end), so a restarted
  controller judges it for the rest of its 300 s instead of starting the check afresh.
  With it the ledger keeps whether a command had ordered the check (`ordered`: its run again starts on a draft without the label `ci` as well) and whether its own status is posted (`own`: a heavy check's always), both absent when false.
  It follows the pull request for that also when it is a draft without the label `ci` now, but only for a decision of
  the base's current definition, the only one it can restore; when the pull request has a newer head now, the old
  head gets `error` "superseded by a newer head", and a closed one gets no further status.
  A decision of the current head that can never be restored ends as an orphan of the ledger ends: under an earlier
  definition of the base with `error` "superseded by a changed .agent/ci.json on the base", for a head refused now
  with `error` "stopped: the head is no longer checked", each on the check's status and the aggregate.
  An older runner answers `unknown_op`; the controller then repeats nothing.
- The controller queues such a check again under a new key and posts `pending` "retry N/M after REASON" on its
  status; after the last run its `error` names the attempts ("... after M attempts").
  After an uncounted end N stays the number of the run that was cut.
  The ledger keeps the count of each open check (`tries`), the end of its wait on the wall clock (`waits`, at most the
  contract's 3600 s from a restart on) and the reason with the schedule's `attempts` (`again`), all absent in a ledger
  of an older start, so a restart of the controller keeps the bound, the wait and the status.
  Of a run that ended under a later key than its first, or ended `error` or `cancelled`, the ledger keeps the key and the end
  (`ended`, absent in a ledger of an older start), with the schedule's count (`tries`) and whether the `error` was
  judged for good (`final`: the bound reached, a reason not listed, no schedule), and the description
  of its status (`status`); it keeps every ended run of a heavy or ordered check as well.
  A restarted controller never gives a check a fresh budget of runs and never joins an old key: without a new command
  nothing runs again - a check that ended for good (`success`, `failure`, `cancelled`, a final `error`; a success after a retry
  stays a success) is restored as ended with its status and starts nothing, also when the runner no longer keeps the
  key.
  A new command runs a light check again only after an `error` or a `cancelled`, whose status is `error` too (ADR-889,
  addendum of 2026-12-29, point 8); after a restart it runs a heavy check again whatever
  its end, under its next key (the escape hatch of ADR-889).

## A person's new command after an `error`

What this section says of a heavy check has no case left since ADR-4552 (last section).

Not a contract change: the manual command `/agent-ci run <sha> <check> ...` (ADR-889) now also runs a check again
whose run on that head ended `error` or `cancelled` when a new comment names it - never a light check that ended `failure` or
`success`, also after a restart of the controller, whether the command is read before or after the head is followed
again.
Within one run of the controller a new command also runs a heavy check that ended `failure` again (ADR-889, addendum
of 2026-12-29, point 7), never one that ended `success`; after a restart it runs a heavy
check again whatever its end (the escape hatch of ADR-889: its red status otherwise keeps blocking the merge).
A handled comment is never applied again, and nothing runs again by itself except by the retry schedule.

## Changed 2026-12-30: no heavy check runs again (ADR-4552)

No heavy check runs in the CI any more, so nothing above that starts or repeats one applies.

- `ci_retry.heavy`: the hub no longer sends it; the field stays optional in the contract, and a runner reads past it.
- A retry decision an older controller left waiting for a heavy check ends for good with `error` "stopped: heavy checks never run in the CI" on the check's status, and so does a heavy check it left queued or running, which is cancelled.
- A person's new command runs only light checks again.

## Changed 2026-12-31: a decision of a draft nobody follows (#4658)

- A restarted controller does not follow a draft without the label `ci` for a waiting decision of a check that only starts of ADR-4463 had ordered: it would read GitHub for such a start.
  It decides it from the ledger once the schedule is known, or after the same 300 s: the check ends with its own error on its status and the aggregate, and is not run again.
  The ledger then keeps it as an end judged for good (`final`), without `pending`, once GitHub took the statuses.
- A waiting decision in the ledger says with `whole` that the aggregate `agent/ci` waited with it, as `own` says it of the check's own status.
  So both get their last word also where the repository's `statuses` changed meanwhile; an older controller reads past the word.
- A head that takes such a decision over goes on with both until the check ended.
  It posts nothing on one `statuses` no longer names while another pull request has anything for it on the commit.
  The ledger then holds `own` and `whole` without `pending` until GitHub took the last word, and `whole` on the entry of a head with open checks.
  That entry names in `carried`, absent while empty, the checks of `own` whose status `statuses` did not name when it was written.
  When the head is replaced, refused or gets another definition after one more restart, its last word goes on such a status only where no other pull request has anything for it on the commit, asked again with each repeat; an older controller reads past the word.
- The ledger names in `parties`, per commit, the pull requests that reported there and their checks: `[repository, commit, [[number, [names]], ...]]`.
  The decision posts its end on a name only where no other pull request has anything for it on the commit; elsewhere it ends without a report (ADR-4463).
  It is then `final` without `pending` and keeps `own` and `whole` for the names left out.
  A ledger without `parties`, or with one that does not fit, proves nothing: number 0 stands for that, and no end is posted.
  It is set for every commit such a ledger names and for every head of the next list of open pull requests; `unproven` names the repositories whose list is still due.
  An older controller reads past the word and writes a ledger without it.
- The ledger names in `left_ends` the waiting decisions of this kind, `[repository, number, commit, digest, name]`, absent while none waits.
  Their mark in `poll_only` goes as soon as the pull request has another head, which may be before the decision ends.
  An older controller reads past this word too.
