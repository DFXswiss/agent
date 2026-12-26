# ADR-2880: The token use per hour is read from stored day rows

Status: Accepted (2026-12-26), on the owner's order that the endpoint of the bar chart and each of its statements stay within 100 ms on every single request, for the longest range too.
It amends [ADR-896](896-workspace-members-see-the-use-of-the-workspace.md) §6 and §8 in how the figures are read; the figures stay the same.

- [KONZEPT](../KONZEPT.md): [E-66](../KONZEPT.md#e-66)
- Deviates from DESIGN.md: no
- Summary: `GET /v1/orgs/{org}/usage/hours` and `GET /v1/me/subscriptions/usage/hours` read one stored row per day instead of the five-minute rows of the span.
  A job sums each hour once it ended; a write that comes later is appended as a late row, so no push waits for another one.

(Numbered after its pull request, `adr/README.md`.)

## Context

- Both routes summed the rows of `hub.token_usage` and `hub.subscription_usage` per hour on every request, over a span of up to 92 days.
- Measured on test VMs for 90 days, with the client in the process of the hub: at 242,000 rows the workspace's route took up to 320 ms (statement 216 ms) and the caller's up to 187 ms (162 ms); at 1.27 million rows and 40 people up to 1,190 ms (954 ms) and 862 ms (845 ms).
- [ADR-1191](1191-every-hub-api-call-answers-within-100-ms.md) allows 100 ms for every single request and statement, with no cut answer and no longer limit.
- An hour of the answer begins at one of twelve minutes after the full UTC hour (`minute`, 0 to 55 in steps of 5), so sums per UTC hour do not fit the zones at :30 and :45.
- A trial with sums per hour held the workspace's route within the bound, but the caller's took 105.6 ms with six readers at once: a row per hour is still too many rows.

## Decision

1. **Day rows.**
   Four tables hold the tokens of 24 hours in one row (`h0` to `h23`), for each of the twelve minutes an hour can begin at (migration `20261226115432_usage_day`).
   They are `token_usage_person_day` and `token_usage_access_day` per organization and person or access kind, `subscription_usage_org_day` per subscription and organization, `subscription_usage_person_day` per person, subscription and organization.
   90 days of a workspace with 40 people are 3,600 rows of its people and at most 540 of its access kinds.
2. **One writer.**
   The job `subscriptions.sum_usage_days` alone writes them, one finished UTC hour per transaction, forward as hours end and backward to the oldest stored slot.
   `usage_day_fill` names per source the hours that are summed, and moves in the same transaction.
3. **Late rows.**
   A write of an hour that is summed already is appended as its difference to `token_usage_late` or `subscription_usage_late` by a trigger, for every writer, also the previous hub code; the job moves these rows into the day rows.
4. **No row twice, none left out.**
   A writer holds the shared transaction lock of its slot's hour and reads the mark after it; the job sums an hour only under the exclusive lock, which it only tries.
   A step also leaves an hour, or the late rows, when a request holds one of their subscriptions: the job waits for nobody.
5. **One statement reads everything**: the day rows, the five-minute rows of the hours that are not summed, the late rows, and the five-minute rows of the hour the span's end cuts.
   So the answer equals the sum of the five-minute rows before, during and after the back-fill.
6. **Nothing received is deleted** ([E-66](../KONZEPT.md#e-66)): the five-minute rows stay, and a late row is a derived difference that goes once it is in the day rows.
   A subscription's day rows and late rows go with its record, as its five-minute rows do.
7. No export carries the seven tables: a restored hub has no mark, reads the five-minute rows and sums them again.
8. **The workspace's answer is put together from the days' text.**
   40 people over 90 days are 86,400 figures; reading, adding and writing them one by one held the hub's process so long that six requests at once took up to 170 ms while no statement took over 57 ms.
   So the database writes the 24 figures of a person's day as text and their sum, and the hub reads only the days as numbers that the span cuts or that a single hour is added to (`usagedays.Line`).
   Both answers are made off the event loop.

## Rejected

- **Each push adds to a sum row**, as `subscription_usage_hour` does per session ([ADR-103](103-subscription-usage-per-person.md) §6): the row of a person or an organization is shared by all of its sessions, so unrelated pushes would wait for each other and could deadlock.
- **Sums per hour or per quarter of an hour**: too many rows for the caller's route (Context).
- **Day rows of the full hour alone**: a zone at :30 or :45 would read the five-minute rows again.
- **A covering index**: the read still grows with every session.
- **Summing the past in the migration or before the hub serves**: the hub would stand still for as long as the sums take, and a failed health check after a migration restores the database.
- **A shorter span, a timeout or an answer in parts**: the owner's order rules them out.

## Consequences

- Each five-minute row costs one more trigger call per write; a write of a summed hour also inserts one row.
- The day tables hold up to twelve rows per day and line, whatever the number of sessions.
- At the first start of the release the job sums the past in steps with pauses.
  By its schedule 90 days are 2,160 steps per source in 22 passes: less than 13 minutes even if each step took the allowed 100 ms (calculated, not measured).
  Until it is done, a long span costs what it did before for the part that is not summed.
- While the job stands still, the hours that end stay in the five-minute rows and leave no late row; only a write of an hour summed before does, one row per write.
- The migration takes `SHARE ROW EXCLUSIVE` on `token_usage`, `subscription_usage` and `credential`: it waits for their open writers and holds new ones until it commits, never a reader.
- A hub rolled back to the code before keeps the triggers: its writes are appended as late rows, and the next start of this code sums on.
