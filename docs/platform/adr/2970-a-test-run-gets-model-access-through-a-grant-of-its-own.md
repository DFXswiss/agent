# ADR-2970: A test run gets model access through a relay grant of its own

Status: Proposed (2026-12-26); amends [ADR-538](538-a-runner-is-only-hardware.md) section 3a, [ADR-080](080-test-runs-as-operations.md) and [ADR-1776](1776-placed-test-runs.md).

- [KONZEPT](../KONZEPT.md): [E-62](../KONZEPT.md#e-62), [E-66](../KONZEPT.md#e-66), [E-76](../KONZEPT.md#e-76), [E-87](../KONZEPT.md#e-87), [E-92](../KONZEPT.md#e-92)
- Deviates from DESIGN.md: no
- Summary: A `test.run` names up to four models and a token limit (`model`).
  A central executor issues a grant of the central model relay for exactly that run, sealed to a key its VM made, and the job of the run finds the relay's address and the token in its environment.
  The provider's credential reaches neither the runner devices nor the VM.

(Numbered after its pull request, `adr/README.md`.)

## Context

The eval set of the session harness starts sessions of an agent program in a test VM and judges what they do, so its test run has to reach a model.
Until now a test VM had no model access.
A vault item would put a provider's credential into the VM, and the grant of the session belongs to the gateway of its guest, whose token a test must not take.
The central model relay ([ADR-538](538-a-runner-is-only-hardware.md) section 3a) already gives a session access without its runner or its VM holding a credential.

## Decision

1. **The run asks, the hub decides.**
   `model` is `{models, max_tokens}`: 1 to 4 model IDs and 1 to 20,000,000 tokens.
   The hub cannot read the sealed parameters of an operation, so both travel in clear with the run ticket.
   The hub judges them against the current access of the session and binds them to the operation with the first ticket (`hub.run_relay_ask`); every later ticket must name the same.
   A first ticket without `model` binds as well: no later ticket brings model access to that run.
   An ask it refuses ends the ticket `impossible` with the reason `model` and a sentence, and the operation fails `params_invalid` before any VM is used.
2. **Only placed runs, only platform devices.**
   The grant hangs on the attempt of a run the hub placed ([ADR-1776](1776-placed-test-runs.md)): an attempt has one target, a lease and an end the hub knows.
   A run the hub does not place is refused `params_invalid`, and a run with `model` goes to platform devices only, as the relay serves no device of an organization (D-538-1).
3. **The VM makes the key.**
   After the workspace arrived, the helper of the run's VM makes an X25519 key; its private half stays in a file in the VM's memory that only root reads, and is removed when the grant was opened.
   The target of the attempt names the public key with its report `alive` (`run_key`); the hub takes it from no other device and only one per attempt (`hub.run_relay_key`).
   A target that restarted after it named a key has a new VM with another key: the hub refuses that key, and the target gives the attempt back `refused` with the reason `run_key_taken` before its start.
   The hub then places the run again, with a key and a grant of its own.
4. **One grant per attempt, for good.**
   The hub lists the attempt to the central executors in `central.relay.runs`, with the models, the limit and the current access order of the session, only while its lease holds.
   The lease counts by itself, because an attempt whose source and target both went silent keeps its state; a hub that was away judges no lease before it served a whole one.
   One device state lists at most 100 attempts, those with a grant first, then the oldest: as many as one post of grants takes.
   An executor issues one grant, sealed to the run's key, and posts it (`POST /v1/device/run-relay-grants`, `hub.run_relay_grant`).
   The tables are the run's own, so the grant of a session is never replaced by one of its runs.
5. **The answer to the report carries the ciphertext.**
   The target repeats its report every 3 seconds, which also renews its lease, and gets the sealed grant in the answer; it is in no device state.
   It waits at most 90 seconds: a report still being retried then is cut off, and a grant that comes later is not used.
   Without a grant the run ends `error` with the reason `start_failed` before its command starts, and its tail says what was missing: no executor online, no grant in time, or a work image that is too old.
   It is not placed on another device, because the relay would be the same.
6. **The relay holds the run to its ask.**
   It serves a run on the wire of the first agent program only, refuses a model that is not listed (400), a used-up limit (403), an ended run (401) and a fifth request at once (429).
   It resolves the credential of the session's current access order as it does for a session: in every pass, so after each desired state and every 30 seconds, never inside a request.
   A pass first withdraws what the hub took away - a run no longer listed, or listed with another access - and a later failure of the pass brings none of it back.
   It does so for the desired state its round began with, before it asks the hub for anything: a hub that hangs does not delay that withdrawal, but one that arrives while the round waits for the hub is applied with the next round.
   Right after the withdrawal it ends the grant of a run that is gone or has another key in its store, so neither a failed pass nor a restart brings it back.
   A run that was missing in a list the executor began a round with gets no access again when it is listed later; a list that a newer one replaced before a round began was never seen.
   A request is checked again after its body arrived and once more right before it is sent, so one that spans a withdrawal is not sent.
   A grant ends when the hub no longer lists its attempt, and 90 minutes after its issue in any case.
7. **What a run used belongs to its session.**
   The executor reports it as an outbox item of its own (`run_usage`).
   The hub takes it only from the executor that issued the grant, also after the run ended, and counts it once per item: in the session's counters and its split by model, in the cost of the hour, in the day and the charge of the organization for platform access.
   The session's own context figures, its provider and its cost basis stay as its own requests say.
8. **The job gets two variables.**
   `ANTHROPIC_BASE_URL` is the relay's address and `ANTHROPIC_AUTH_TOKEN` the token, which the helper masks in the output like a vault value.

## Security

- The root of the VM can read the token until the run ends, and the command of a test run is root.
  Whoever controls the command can use the token also from outside the VM, because the relay checks the token and not where a request comes from.
- The limits bound the cost of that and do not prevent it: only the listed models, no new request once the limit is reached, at most 4 at once, at most 90 minutes, and an end with the run.
- The limit is judged before a request, so the requests that run at that moment, at most four, may exceed it.
  A request that was sent and whose use stays unknown - no answer, one that broke off, a count that cannot be read, or a successful one that does not name its input tokens, or not its output tokens at its end - counts as the rest of the limit.
  The counters of the cache may be missing or null.
  Only the route that counts tokens is free, and an error answer uses none.
- A withdrawal reaches the relay with the next pass, and a request already sent to the provider then is finished.
- The store of the executor holds a run's whole limit as used before the run is served (`runner.run_grant.used_tokens`).
  So every request is recorded before it is sent, without a write of its own that it would wait for.
  An executor that stops in order puts the real count in its place, for each run without a request under way.
- The masking covers the output of the job, not a file it writes or a request it sends.
- The runner device and the hub see ciphertext only.
  The credential of the provider stays with the central executor.

## Before the first use

- **An operator switches the relay on.**
  Production runs no relay today ([ADR-1882](1882-review-2-prefers-the-accepted-second-program-model.md)).
  Switching it on is not limited to test runs: it changes the model access of every session of the platform with a boot key, whose start then fails without a grant ([central-executor.md section 13.8](../runbooks/central-executor.md)).
- **The hub places the test runs.**
  It does so where the switch `placed_test_runs` of `src/agent_hub/features.json` is on; ADR-1776 section 9 names what has to be shown before it is switched on.
  This decision adds no switch and changes none.
- **The streams of the providers end as expected.**
  An operator checks with real streams of every provider that each names its input tokens and ends with `message_stop` ([central-executor.md section 13.8](../runbooks/central-executor.md)): an answer without them uses up the limit of its run.
- **Hub, runners and work image are of this release**: the hub first, then every platform device and the central executor, then the work image with helper version 10.

Until the relay is on, the hub places the test runs and the release is everywhere, a run that names `model` fails with a sentence that says which part is missing, and every other run is as before.
Nothing in the platform checks the streams of the providers: a run then works, but its limit may be used up by its first answer.

## Differences from the plan of the change

- The ciphertext comes with the answer to the target's report, not in the device state: the device state gets no slower (violation V1 of the [hub call inventory](../hub-call-inventory.md)), and no device but the target ever sees it.
- A third table binds the ask to the operation, because a run may have several attempts and its limit must not grow with them.
  Each attempt has a grant and a count of its own, but at most one attempt of an operation ever starts its command.
- The private key lies in a file in memory instead of a process, because the helper's commands are processes of their own.
- The helper opens the seal with a small implementation of its own: the library of the distribution has X25519 and the cipher but no HPKE.
  Its tests open what the library of the runner sealed.

## Rejected

- A vault item with a provider's key: the credential would be in the VM, without a limit.
- The session's own grant: a test could use the session's access without a limit of its own, and the newest key of a session replaces its grant.
- A record written for each request before it is sent: every request of a run would wait for the executor's store, and a store that is slow would hold up the threads all sessions share.
- A withdrawal kept in memory until the pass settles its grants: a restart before that forgot it, and the way there may wait for the hub for a minute.
- A withdrawal written before the relay drops the run: a slow store would delay it.
- A gateway in the test VM: it would hold the same token under the same root and add a program to every work image.
- Taking a run over by another executor when the first one goes away: the token would have to be replaced in a running job.

## Limits

- An executor that ends or restarts keeps the grants it posted (it stores their hashes), but a grant whose post got no answer before a restart is lost: that run waits 90 seconds and ends `error`.
- A target that was silent for longer than its lease and reports again before its source asked keeps its attempt; before the start only while the source's ticket has not run out as well.
  Its grant has ended when the executor saw the list without it meanwhile, and the run then goes on without model access.
- A withdrawal is forgotten when the executor ends before its store took it - in the moment between the two steps, or while the store takes no write - and the hub lists the attempt with the same key again before the next round.
  The grant is then served again; after a crash its limit is used up, so its requests are refused, but after a stop in order it has what it had left.
- After a restart a run goes on with what it had left only if the executor stopped in order and no request of that run was under way.
  Otherwise its limit is used up and its next request is refused (403): after a crash this holds for every run, also for one that had sent nothing.
- What a run used in the last two seconds before a crash, and what a request used that was under way when the executor stopped, counts against the limit but is not reported to the session's figures.
- What a run used counts for the session and, since the amendment of 2026-12-29, for the subscription that served it; an executor or a hub from before counts it for the session alone.
- A run is served on the wire of the first agent program; sessions of other programs get no model access for their runs.

## Amendment of 2026-12-29: the use of a run counts for its subscription

- The executor names the subscription record that served the requests in `run_usage.subscription_id`, whoever owns it and whichever program it belongs to, towards a hub that takes it (`subscriptions.run_usage_records`).
- The hub adds them to the use of that subscription per session by the rule of the item `usage`: only a record that may serve the run's session counts, and nobody but the session's owner is named for them.
- The run itself is still never told the record: its program calls the relay without a gateway that would keep it back.
- A hub from before refuses the field; the executor then sends the same item once more without it, so the session's figures stay whole.
