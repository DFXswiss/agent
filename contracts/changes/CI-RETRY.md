# CI-RETRY – contract changes

ADR-027 section 3 (additive: every message that was valid stays valid).

A check of the platform's CI controller (spec 16 section 18.1) that ends `error` because of a fault of the platform's
infrastructure - no CI VM (`workvm_unavailable`, `upstream_error`, `device_short`, `volume_failed`, the queue's
`timeout`), a VM that was lost (`vm_lost`), the transfer or start in the VM (`transfer_failed`, `start_failed`), a
runner restart (`runner_restarted`) - runs again, if it is a light check (a heavy check starts only by a person's
hand, ADR-902, also again: by a new command), by a schedule the hub decides and sends; the controller on the pool device only carries it out
(KONZEPT E-76, ADR-820 section 4: "the retry schedule of an operation as a field", "the thresholds as fields of the
device's desired state").

## `ci_retry` of `GET /v1/device/state`

- `api/device-state.response.json`, active device: the optional object `ci_retry` with `api` (1), `attempts` (runs of
  one check at most, the first included, 1-10), `backoff_s` (the seconds before the second run and every later one, 1-9
  values of 0-3600; the last value for every later run) and `reasons` (the closed codes after which a check that ended
  `error` runs again, 1-32 codes `^[a-z][a-z0-9_]{0,39}$`).
- The hub sends it to every device (`agent_hub.capacity.ci_retry.policy`, provided by `agent_hub.capacity`): 3 runs,
  60 s and then 300 s, the reasons listed above. The end of a check's own command - `failed` (its exit code) or
  `timed_out` (its own time limit) - is no `error` and never runs again by itself; nor does `passed` or `cancelled`.
- An older hub sends no `ci_retry`: the device repeats nothing, as before (no default of the device).

## The runner's CI area (local socket, not a contract of the hub)

- Op `retry`: answers `{"retry": {attempts, backoff_s, reasons}}` from the latest device state once its shape fits the
  contract, else `{"retry": null}`; before the first device state after a start of the runner it refuses `not_ready`
  (not known yet), and the controller then judges no `error` end of a light check until the answer is known - its
  status meanwhile `pending` "ended (REASON), waiting for the retry schedule", at most 300 s (`UNJUDGED_KEEP_S`),
  then it is judged as without a schedule; a person's new command that names such a check meanwhile audits the held
  end as it ended and runs the check again under its next key; a newer head, a closed pull request or a pause on a
  draft audits the held end once as it ended and cancels nothing; a restart of the controller keeps the check open in
  its ledger and reads the end from the runner again. An older runner answers `unknown_op`; the controller then repeats nothing.
- The controller queues such a light check again under a new key and posts `pending` "retry N/M after REASON" on its
  status; after the last run its `error` names the attempts ("... after M attempts"). The ledger keeps the count of
  each open check (`tries`), the end of its wait on the wall clock (`waits`, at most the contract's 3600 s from a
  restart on) and the reason with the schedule's `attempts` (`again`), all absent in a ledger of an older start, so a
  restart of the controller keeps the bound, the wait and the status. Of a run that ended under a later key than its
  first, or ended `error`, the ledger keeps the key and the end (`ended`, absent in a ledger of an older start), with
  the schedule's count (`tries`) and whether the `error` was judged for good (`final`: the bound reached, a reason
  not listed, no schedule, a heavy check), and the description of its status (`status`); it keeps every ended run of
  a heavy or ordered check as well. A restarted controller never gives a check a fresh budget of runs and never joins
  an old key: without a new command nothing runs again - a check that ended for good (`success`, `failure`, a final
  `error`; a success after a retry stays a success) is restored as ended with its status and starts nothing, also
  when the runner no longer keeps the key. A new command after a restart runs a heavy check again whatever its end,
  under its next key (the escape hatch of ADR-889).

## A person's new command after an `error`

Not a contract change: the manual command `/agent-ci run <sha> <check> ...` (ADR-889) now also runs a check again
whose run on that head ended `error` when a new comment names it; within one run of the controller never one that
ended `failure` or `success`. After a restart of the controller a new command runs a heavy check again whatever its
end (the escape hatch of ADR-889: its red status otherwise keeps blocking the merge). A handled comment is never
applied again, and nothing runs again by itself except a light check by the retry schedule.
