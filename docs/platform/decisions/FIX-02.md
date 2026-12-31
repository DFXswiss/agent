# FIX-02 – decisions: a finished review comment reaches GitHub in seconds

A session that had finished an A38 review text needed minutes to post it: its work VM calls timed out again and
again, before posting it rebuilt the A38 format check by hand, its posting step was then refused because the turn had
no acting user, and a model rate limit stopped it until the person wrote again.
Two further defects of the same issue:
most task commits were pushed unsigned, and a task could not rebase its pull-request branch.
All are closed as classes
([KONZEPT.md E-19](../KONZEPT.md#e-19)); the check is a platform operation that needs no VM
([KONZEPT.md E-37](../KONZEPT.md#e-37)).

## 1. Cause of the work VM timeouts

Every `workvm_exec` (default `sync: to_vm`) and every `workvm_sync to_vm` mirrored the workspace before it did
anything else, and that mirror cost grew with the size of the whole workspace, not with what changed:

1. The runner asked the guest for `files/export` of `.` - the guest read, hashed, spooled and tarred **every** file and
   streamed the whole archive through the forwarded control socket of the session's VM.
2. The runner then checked that archive twice (`read_export`, then `write_push_tar` scans it again) by hashing every
   member, synchronously on its event loop, and only then compared it with the mirror manifest to find the changes.
3. The guest waits for a work VM answer at most `GUEST_MAX` = 33 s (`agent_guest.mcp_tools._forward`).
   A mirror that
   takes longer ends the tool call with `timeout` although the work goes on; the repetition of the session started a
   second full export of the same workspace next to the first one (nothing serialised the mirrors of a session).

A task that checks out several repositories passes this limit quickly.
Measured on the work VM of the task that
changed this (one checkout, 10 731 files, 68 MB), from the call to the start of the job: first mirror 49 s, a call
with **no** changed file 37.9 s, then 22.6 s and 62.9 s (a few changed files), every one of them answered `timeout`;
the same tool with `sync: none` answered at once.
The CPU part of the same mirror on that VM is small (guest export
0.34 s, runner check 0.27 s, push tar 0.52 s), so the time is the transfer of the full archive over the guest link,
on every call.

## 2. What changed

- `files/export` takes `known` (keys of the files of the last mirror) and leaves out the content of every file whose
  key is known; the manifest still lists every file with its SHA-256 and names the left-out ones in `omitted`
  (contracts: [changes/FIX-02](../../../contracts/changes/FIX-02.md)).
  After the first mirror only changed files cross
  the link; an unchanged workspace is a manifest.
- The runner sends `known` only to guests from 0.12.0 (`guest_features.KNOWN_EXPORT`, the HOT-23 rule), asks again
  without it when a guest refuses the field all the same, and exports again in full when an export left out a file
  the plan needs (`PushPlan.incomplete`).
- The mirrors of one work VM and session run one after the other (`WorkVms.mirror_locks`), so a repeated call waits
  for the running mirror and then sends only what is left.
- The archive checks (`read_export`, `write_push_tar`, `merge_from_vm`) run in a worker thread, so a large mirror no
  longer stalls the runner's other calls (status and output calls of the same device timed out during a mirror).
- Every mirror logs `runner.workvm push ... transferred=<bytes> export_ms= apply_ms= total_ms=`.

## 3. The A38 check as one operation

`github.comment` takes `a38_review: true`.
The runner reads the posting account (`GET /user`) and asks the guard's own
parser whether the guard would count the comment if it were posted now by that account:
`agent_cli.a38_review.check_comment` runs the guard's selection (`select_review_comment` for a first run,
`second_run_status` for a second run) on that one comment with the facts the guard reads (pull request, `REVIEW.md`
at the base, head commit time, changed files, a declared ancestor's history).
Only then is the comment posted;
otherwise the operation fails `params_invalid` with the guard's reasons, and nothing is posted.

- The parser is the one shipped with the runner, the guard code of this repository; it is not copied, so the check and
  the guard cannot drift apart (00-overview section 5 lists the import).
  A consumer repository that pins an older
  guard revision may judge a new schema field differently; its guard comment stays the final word.
- The check does not judge the rest of the pull request (a second review run, the local CI report, open threads).
- A GitHub failure where a retry may succeed (network, 5xx, rate limits) stays a retryable failure of the operation
  instead of becoming a wrong "unavailable" reason; an account the token cannot read (`GET /user` refused) fails closed.
- The harness rules tell sessions to use it and to put the finished text into `body` directly instead of a file of
  the work VM.

## 4. The posting step lost the person (`github_not_connected`)

Same task, 17:01:21 UTC: `github.comment` of the main session was rejected `github_not_connected` with
`acting.NO_ACTOR` - the operation was stamped without an acting user.
What the platform recorded: the person's prompt
"done" at 16:53:52 opened the turn (`session.working` 16:53:54); the session did not become `idle` before 17:04:31, it
journaled two `session.error` events at 16:56:13 and 16:56:17, and the rejected request came in that same stretch.
The
event bodies are sealed, so which record left `runner.session.turn_actor` empty cannot be read back; the pipeline only
logged `no_acting_user operation_id=...`.

The acting user belongs to a turn and is taken only from the verified author of an accepted prompt.
Every turn the
platform starts by itself has no such author, and its operations are refused although they continue a person's
instruction: the continuation after credit (`billing.pause`) and after a model pause (`model.fallback`) - and, with
this change, after a model rate limit.
Changed:

- HOT-28 (merged meanwhile, migration `0040`, table `runner.platform_prompt`) already keeps the person for the
  continuations after credit and after a model pause: `credentials.acting.continuation` stores the prompt before it is
  registered with the acting user its pause recorded, and when the guest accepts it, that person acts in the new turn
  (`prompt_accepted`), once and only in that session; another person's open turn still makes it unknown.
  The
  continuation after a model rate limit (section 5) uses the same path with the cause `retry`; it has no pause row, so
  it takes the session's `turn_actor` when it is handed over (`acting.turn_actor`; the person of the interrupted turn,
  it stays after `idle`).
  Migration `0041` allows the cause `retry`.
- A refusal for a missing acting user now logs why: `no_acting_user operation_id= session_id= turn_open=<bool>
  last_prompt=<author|no_author|none>` (`acting.unknown_cause`), so the next case names its cause.

## 5. The model rate limit stopped the session (`429`)

17:02:29 UTC: `API Error: Request rejected (429)`.
Claude Code ends such a turn with the hook `StopFailure`, whose body
names the error class (`error`: `rate_limit`, `overloaded`, `server_error`, ...).
The guest made the session `idle` and
dropped the class; the model fallback acts only on used-up quota readings, so nothing continued the turn and the
posting waited for a new prompt (the person wrote twice, 17:04:39 and 17:06:04).
Changed:

- The guest journals the class with the `idle` state (`stop_error`, guest 0.12.0; `hook_addons.idle`,
  `control_routes.control.turn_ended`).
- `model.retry`: an `idle` with `rate_limit`, `overloaded` or `server_error` of a main session is continued by the
  platform after 1, 3 and 10 minutes (the first wait 10 s or the provider's `Retry-After` since 2026-12-11, below; at
  most three continuations until a turn ends normally), with the platform's
  sender line and the person of the interrupted turn (section 4).
  It does nothing when a person's prompt waits, the
  session ended, or a credit or model pause holds the session (that pause continues it).
  Migration `0041`, table
  `runner.turn_retry`; run by the daemon task `model_fallback`.

Later change (#613, ADR-070 addendum): the person of the interrupted turn that sections 4 and 5 take over is checked
again when the continuation is stored (`credentials.acting.still_acting`); a person whom the verified log no longer
gives `wg:write` on the session's workgroup is not taken over, and the continuation acts for nobody.

Later change ([ADR-636](../adr/636-the-agent-acts-as-the-agent-of-its-task.md), [KONZEPT E-72](../KONZEPT.md#e-72)):
no person acts in a turn any more.
A continuation keeps the person of the interrupted turn (and whether that turn was
typed) for the audit only (`credentials.acting.continue_turn`, migration `20261210131328_continuation_actor_typed`); its access
comes from the task, so a continuation without a person keeps the same access.
The same holds for section 7: the
signing key is one of a record of the same account that the task owner may use (`commit.account_signer`), not one
the acting user may use.

Later change (2026-12-08, production 2026-12-07/08: most subscriptions at their five-hour or weekly limit, tasks idle
after "API Error: Request rejected (429)" until a person wrote, reviewer subagents failed): "that pause continues it"
did not hold.
The model pause recorded a session that was already `idle` after the refused turn as not interrupted
(`model.fallback.check`: `interrupted` only for `working`) and ended at the release without a continuation, while
`model.retry` dropped its row because the pause held the session; and three continuations cover about 14 minutes, far
less than a subscription's limit.
A credit pause did the same to such a session.
Changed: an `idle` session whose
continuation is due counts as interrupted, so the model pause continues it (and marks the retry handed over, so the
turn is not continued twice); `model.retry` keeps its row due while a credit or model pause holds the session and
continues it after a credit pause itself; a `rate_limit` is tried again every 15 minutes (`limits.PROBE_S`) after the three
continuations, for up to 8 days; the task list shows the wait through the model pause's `session_wait` with its release
time (until 2026-12-11 the retry reported no wait of its own: at the hub a `wait_until` means the session holds its
prompts, which a retry does not; since then it reports its own time apart from that wait, below); subagents are continued the same way instead of being stopped (`model_quota_exhausted`) or failed
(`agent_exited`) - their continuation waits while their access is used up and is due at once when it is free again
(`retry.align`, every run of the model fallback), their turn stays their instruction's turn, the continued turn's
answer is its result, and the parent's next instruction waits for that turn as behind any running turn
(`subagent.stop` ends the wait).

Later change (2026-12-11, owner 2026-12-10: a session ended its turn with "API Error: Request rejected (429) · This
request would exceed your account's rate limit" and sat idle until someone prompted it; a rate limit must never need a
person or an agent to push).
What the code did: the guest classed that `StopFailure` by the body's `error`
(`rate_limit` for a `429`), `model.retry` recorded the turn and continued it 60 s later, and a prompt of a person
(or of the platform) that the guest accepted first dropped the continuation - that prompt starts a turn anyway, and a
refusal of that turn records a new one.
Nothing showed the hub, the task list or an orchestrator that a continuation
was due, so the idle session looked stuck and was pushed by hand.
Changed:

- **Shown** - `model.retry` reports its continuation's time to the hub as the item `session_wait` with the cause
  `model_retry` (only to a hub with `model_fallback.api` 4 or more; `contracts/changes/FIX-02-retry.md`), and `null` once
  nothing is due any more (continued, handed over to another continuation, dropped for a prompt, a normal end or a
  give-up).
  The hub keeps it apart from the model-quota and GitHub waits (`hub.session.retry_wait_until`, migration
  `20261210235036_retry_wait`; a report holds no prompt) and the task shows `working/model_retry` with that time
  ("continues by itself at 14:05"; `agent_hub.attention.derive` rule 3d), in the web and in `task overview` of the
  agent tool, until it has passed.
  The device decides nothing new: it reports the time of the schedule it already
  had (E-71; that schedule itself is item MQ-37 of the inventory, moved to the hub by WP-22).
- **The provider's time** - the guest's gateway journals the provider's `Retry-After` of an error answer (whole
  seconds, `retry_after` of `usage`, guest change `RETRY-AFTER`; counted for at most 8 days, `model.retry.LIMIT_WAIT_S`,
  the same bound as the hub's mark), and the first wait is that time, at least
  `BACKOFF_S[0]` = 10 s (60 s before) instead of a fixed minute; the later waits are unchanged and never shorter than
  the provider's time either (`runner.turn_retry.not_before`, migration `20261210235037_retry_not_before`).
  Only the
  turn's last refusal counts: a later answered request of the session (status below 400, no `Retry-After`) forgets
  the noted wait (`model.retry.answered`); otherwise it is kept in memory until the turn ends.
  After a daemon
  restart the continuation follows its own wait alone.
- **The next subscription** (review 2 of #903) - a continuation that waits for a `Retry-After` longer than the hub's
  streak window (3 × `429` within 300 s) never lets such a streak come together, so the hub would mark the access
  used up only through its next quota reading (every 900 s) and the session would move to the next subscription
  much later than before.
  The `access_observation` of a `429` therefore carries the provider's wait (`retry_after`,
  to a hub with `model_fallback.api` 4 or more), and the hub marks the access used up until `at + retry_after` - at most
  8 days (`limits.LONGEST_WAIT`, the longest limit of a subscription; the wait is the untrusted guest's word, and a
  later reading that shows the access free ends the mark) - when that is longer than the window (`agent_hub.models.limits`, `hub.access_observation.retry_after`): the hub decides
  again at once, and the next continuation runs on the next subscription.
  A shorter wait counts towards the
  streak as before.
  The hub decides; the device only reports the provider's value (E-71).
- **The class** - a `StopFailure` without a known `error` class is `rate_limit` as well when the body names an HTTP
  `429`: a status field (`status`, `status_code`) of 429, or `HTTP 429`, `(429)` or `429 Too Many` in
  `error_details` or `last_assistant_message` (the text above) - never the digits inside another token - so the
  continuation never depends on the class alone.
- **The provider's time belongs to its access** (review 2 of #903) - the runner keeps the order the refused request
  was sent under with `not_before` (`runner.turn_retry.not_before_seq`: the order the gateway holds, else the
  newest one the device state lists); only a known, newer order without a wait (the hub moved the session to another
  subscription, also in place for a main session) releases it - never the same, an older or an unknown order -, so the continuation
  is due at its own time on the new access and its new time goes to the hub (`model.retry.align`, called for
  subagents and for main sessions whose order the gateway takes in place).
  Amended 2026-12-31 (ADR-818 §6, pull request #4704): a newer order that waits releases it too, to that order's own wait.
  A refusal under an order the runner did not know takes the first order it learns of as its own, so the next newer one releases it.
  A suspended session with a waiting continuation is aligned as well.
- **A platform prompt** that takes the turn on (the wake of a finished subagent) and ends on the rate limit again is
  continued like any other turn: the test `test_a_platform_prompt_that_hits_the_rate_limit_again_is_continued_as_well`
  feeds that order.

## 6. Measurement

The result's `a38.timings_ms` and the log line `runner.github a38_review` record every step from the operation
reaching the runner ("comment text ready") to the posted comment: `queued`, `account`, `check`, `post`, `total`; a
refused check logs the same steps with `posted=false`.
Before: several minutes from the finished text to the first
comment (several timed-out work VM calls of about a minute each, the hand-written format check, then `github.comment`).
After: one operation whose duration is the sum of a handful of GitHub requests; the values of a real run are in the
result and the log.

## 7. Task commits pushed unsigned

Observed: four pull requests of a private product repository, DFXswiss/app #1703 and DFXswiss/packages #270 carry commits with
`verification.verified == false`; DFXswiss/app #1706 is verified.
`github.commit` signed only when the record the
operation acts with holds a signing key (`signing_key`, created at connection time with `POST /user/ssh_signing_keys`).
The acting identity is usually the person's own primary record, connected without a key; the key lives on another
record of the **same GitHub account** (the one #1706 was committed with).
So most commits went out unsigned, and the
default `signing: none` hid it.

Changed (`commit.account_signer`): when the committer record has no key, the commit is signed with the key of another
record of the same account (`user_id` equal) that the acting user may use - the own primary record, or a record of
the user, the task organization or the operator organization (the user's membership checked).
The cached records are
looked at first; only when none of them holds a key are the owners' lists read again at the hub, so a key added after
the cache was filled is found too, and a signed commit costs no extra request.
The key is registered at that account,
so GitHub verifies the commit as the committer's. A key of another account is never used; `signing: none` still turns
signing off; only when no record of the account holds a key does the commit stay unsigned, as before.
A hub that does
not answer leaves a commit without `signing` unsigned rather than refused.
`github.rebase` signs every commit it writes the same way.

Guest version 0.18.0: the bundled `ops/objects.json` gains `github.rebase` (an older guest refuses the type locally).

## 8. A task could not rebase its pull-request branch

`github.push` only fast-forwards, and `github.merge_base` needed the pull request's head in the base repository (a
fork's head was `merge_unsupported` until it merged into the task's own fork branch, 2026-12-09), so on a fork - the
usual case without write access to the base repository - a task could not bring its branch up to date.
New type
`github.rebase` (`github/rebase.py`): only a fork, only a branch whose head this task created (`github.commit` or an earlier rebase), replayed commit by commit onto a branch of the fork's
upstream with the three-way merge of `merge3` (no `git` binary, ADR-015); any conflict stops it and moves nothing; every
new commit keeps its author and message and is signed by the committer identity; the branch is moved with
`force: true` only while it is still at the head the pre-check read (a lease, optionally pinned by `expected_sha`).
Merge commits on the branch and more than 100 commits are refused.
Its new head counts as a commit of the task, so the
next push or rebase of the branch is allowed - only the head of a rebase that wrote commits: a rebase that writes none
(every change on the upstream already) leaves the branch where it is and names its old head, so an upstream commit
never becomes a commit of the task.
The committer time and the upstream tip are fixed by the pre-check and the
signature is deterministic, so a repeated attempt after a lost answer writes the same commits, also when the upstream
moved meanwhile, and finds the branch at them (success).

The signing key: `commit.account_signer` takes another record only when it names the committer's account and its
token is that account's at GitHub (`identity.check_account`); at execution `signing_seed` opens the record again and
uses its key only when it still names the committer's account (pre-check data `account`), else `identity_unavailable`.
