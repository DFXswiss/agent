# ADR-5858: An upkeep step never holds the command

Status: Accepted (2027-01-02).
It amends [ADR-1750](1750-full-parity-of-local-agents-and-the-hosted-orchestrator.md) (section 5, how the agent tool waits for a step confirmation) and the epoch start of the credential-key check in the agent tool ([spec-deviations.md](../spec-deviations.md), 06 §11 job 5).
It keeps [ADR-4749](4749-a-full-access-agent-is-never-restricted-compared-with-its-person.md) section 1 point 6: an answer never says success while a part of the effect was refused.

- [KONZEPT](../KONZEPT.md): [E-04](../KONZEPT.md#e-04), [E-107](../KONZEPT.md#e-107)
- Deviates from DESIGN.md: no
- Summary: A step of the agent tool's own upkeep that needs the person's confirmation is reported at once and holds no command, an expired confirmation is never followed by a second request, repeated commands leave one confirmation per owed step, and a rotation another client already made settles the loss it handled.

(Numbered after its pull request, `adr/README.md`.)

## Context

The agent tool runs upkeep around every command that writes: owed key rotations before it, catch-up wrapping after it (11-agent-access.md section 8.4).
One of these steps, the rotation of the credential key (`POST /v1/me/credentials/rotate`), is a step of the person while the feature `step_confirmation` is on.
Two incidents showed what that did to ordinary commands:

- On 2027-01-02, within 17 minutes, one agent shared by five local sessions left 34 confirmations for that one rotation, and nobody decided any of them.
  A `task start` ran five minutes late, because the tool waited for the decision before it ran the command; callers that gave up and repeated the command delivered twice.
- On 2027-01-01 the browser rotated the key 25 and 84 seconds after the loss, and the tool went on asking for a rotation for almost nine hours.

Four causes stood behind them.
The wait for the person was the same for a step of the upkeep as for a command whose own act is the step.
The tool sent the request again once the confirmation had left the open list, which an expired one does as well, so every expiry left one more confirmation.
Every attempt of the rotation draws a fresh key, so every attempt had another body and another confirmation.
The check counted a loss as owed while it was not at least 300 seconds older than the newest epoch, so a rotation another client made soon after the loss never settled it.

## Decision

### 1. An upkeep step is reported and not waited for

- The writes of `upkeep.prepare`, `upkeep.follow_up` and `upkeep.sync` run within `Account.unattended`: a `403 confirmation_required` is the step's failure at once.
- So does the automatic credential-key check that follows a membership change (`credkey.rotate_if_owed`, for example after `device unassign`): the change is the command's act, the rotation is not.
- The command still answers `ok: false` with `partly_refused` and the step in `refused`.
  The step's `next` says not to repeat the command and names what completes the step.
- A command whose own act is the step (`credentials rotate`, `deploy sign`, `agents revoke`) waits as before.

### 2. Only a confirmed step is sent again

- The tool reads the state of the one confirmation it waits for: `GET /v1/me/step-confirmations/{confirmation_id}`.
- `confirmed` leads to exactly one repetition of the same body.
  A declined one ends as `confirmation_declined`; an expired or used one, an unknown state and the end of the wait end with the first refusal.
- A hub from before that read answers `404 not_found`.
  The tool then waits by the open list and sends the request again only when the confirmation left the list before its `expires_at` by the local clock.

### 3. One open confirmation per owed step

- The pairing remembers the confirmation of a refused rotation of the credential key in `steps.json` of its home, by method and route path, because every attempt has another body.
  While the hub says it is open, no further command sends that request; the step fails with the same refusal.
- Every other upkeep write is always sent.
  The hub binds a confirmation to the exact body, so the same request meets the confirmation that is open already, and a write with another body to the same path is never held back.
- The memory ends with the confirmation by the hub's state.
  By the local clock it ends at `expires_at`, 300 seconds after it was stored, and when it was stored in the future, so a wrong clock never suppresses a step for longer than a confirmation lives.
- The check and the request hold a file lock of the home, so several sessions that share a pairing leave one confirmation.
  The rotation also reads the wraps and the confirmation's state and seals its body under that lock, which is never held around the command.
  A process waits at most 10 seconds for it and then goes on without: one confirmation too many is better than a command that hangs.
- The exact body of a refused rotation is kept, so a confirmation the person gave is not lost.
  The next check sends it only when it would make the same rotation itself: a rotation is still owed, and the epoch, the recipients the verified logs entitle now and the signatures of the replaced records are the same.
  It is no second path: every check of a rotation runs before it, and only the key material is the one the person confirmed.
  The body holds wraps and sealed records and no plain key; its file has the mode `0600`.
  A body over 1 MiB is not kept, so no later command completes that rotation; the step's `next` then names `credentials rotate`.
- `credentials rotate` ignores the memory.

### 4. A rotation another client made settles the loss

The 300 seconds are a margin between two clocks, and the question behind them is whether the device that lost access can read the newest epoch.
`cred_holders` of `GET /v1/me` names every recipient of a wrap of that epoch; the hub deletes no wrap of a credential key while the account exists, so a device that ever got the key stays in the list.
Within the margin, from 300 seconds before the start of the epoch to 300 seconds after it, a loss is therefore settled when all of this holds:

- the start of the newest epoch is known and not in the future;
- the user or the tool's own agent wrapped that epoch to the agent (any other epoch owes a rotation by itself, ADR-082 section 9.5);
- the holders are known, name exactly that epoch and are not cut at the limit of the list (10,000);
- the lost device is not among them.

Everything else stays owed as before, and a loss more than 300 seconds after the start is owed whatever the holders say.
The same rule settles the loss of a device that never got the key of the newest epoch, also when nobody rotated: there is no key to take away from it.

What bounds the attempts:

- A loss that the newest epoch already excludes causes no attempt at all.
- A loss of a device that holds the newest epoch causes attempts until any client of the user makes an epoch without it.
- While the person has not decided, those attempts leave one confirmation at a time.

What a hub gains: nothing.
It can withhold a rotation today by dating the self-wrap later than the loss, for a loss of any age, or by refusing the request.
Leaving a device out of the holders withholds a rotation within the margin alone.
No holder list and no start makes a key reach a device, because the recipients of every rotation come from the verified logs.

A loss settled this way is not written to `handled_losses`.
The evidence is read with every check and costs no request of its own, so a device that turns up among the holders later is owed again.

## Rejected

- **A shorter margin.**
  It would trade a rotation too many for one that is missing whenever two clocks differ.
- **Settling a loss of any age by the holders.**
  After the margin the times decide without doubt, and the web client judges them the same way.
- **The memory in `state.json`.**
  Every process writes that file whole from what it read at its start, so parallel sessions would lose each other's entry.
- **A wait for the lock without a bound.**
  A process that hangs would hold every command of the computer.

## Consequences

- A confirmation the person gives to an upkeep step takes effect with the next command that writes before it expires; a rotation over 1 MiB needs `credentials rotate`.
- The web client keeps its rule for the epoch start; it remembers the losses it handled itself.
