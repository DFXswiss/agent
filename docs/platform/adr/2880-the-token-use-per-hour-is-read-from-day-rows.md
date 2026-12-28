# ADR-2880: The token use per hour is read from stored day rows

Status: Accepted (2026-12-26), on the owner's order that the endpoint of the bar chart and each of its statements stay within 100 ms on every single request, for the longest range too.
It amends [ADR-896](896-workspace-members-see-the-use-of-the-workspace.md) §6 and §8 in how the figures are read; the figures stay the same.
Amended by #3097 (2026-12-27): the first pass tries again what is held, beside requests a step sums one hour of the past, use reported long after its time is summed as well, and a request that asks for it gets an answer from a bounded read, which says when hours are missing.
Amended by #3305 (2026-12-27): the figures are ordered and fetched (point 9), every answer comes from bounded statements, and only a past that is not summed is left out (point 5).
Amended by PR-3672 (2026-12-28): a page from before point 9 gets its figures with a repetition, and the first request of an order waits for no disk (point 10).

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
   The job `subscriptions.sum_usage_days` alone writes them, every second: each UTC hour that ended, one per transaction, and before that the past.
   `usage_day_fill` names per source the hours that are summed, and moves in the same transaction.
   The past, back to the oldest stored slot, is summed by the job's first pass before the hub serves a request (`at_start`), as `subscriptions.fill_usage_hours` does ([ADR-103](103-subscription-usage-per-person.md) §6): six hours per transaction, without a pause.
   Every later start does the same with what is not summed then: the hours that ended while the hub stood still, or what a start that was cut off left.
   Neither a new mark nor a step waits for the disk at its commit (`usagedays.NO_DISK_WAIT`): a crash of the database forgets it as a whole, and the job does it again.
   That pass takes no new step after 30 seconds (`DAY_START_SECONDS`); what is left then follows in the passes beside the requests or at the next start.
   Beside requests a step takes one hour of the past, not six (`usagedays.BESIDE_HOURS`), so a request waits less for the processor; the rest takes longer to sum that way.
   Both sources take turns, each from its newest hours back, so the newest hours of both are summed first.
   A mark, an hour or a subscription somebody holds costs a source only its turn: the pass goes on with the other source and tries the held one again, after a pause of 50 ms when nothing else is left.
   So does a mark that another hub process is about to enter: only the holder of an advisory lock per source inserts it, and the lock is only tried, so no statement waits for that process's transaction (`usagedays.enter`).
   A device may report use long after its time.
   Once the past is summed, the job moves its end back to the oldest stored slot (`fill_to`) and sums down to it; a week without a slot is passed over in one step (`usagedays.EMPTY`).
   The limit is a choice, because the release turns red when a new hub does not answer `GET /v1/health` ([platform-release.md](../runbooks/platform-release.md#0-the-hubs-release-step-by-step) §0 step 6), and the hub answers only after this pass.
   How long that check waits is set in the hub stack of the operator's infrastructure repository, not here, so this decision relies on no figure for it.
   The one container health check of this repository belongs to the image of `agent_core` (`Dockerfile`: start period 15 s, interval 30 s, three failures) and could give up 75 seconds after the start at the earliest.
   The larger measured volume took 12.1 to 13.1 seconds on one kind of machine and 18.3 to 25.6 seconds on a slower one (Measured).
3. **Late rows.**
   A write of an hour that is summed already is appended as its difference to `token_usage_late` or `subscription_usage_late` by a trigger, for every writer; the job moves these rows into the day rows.
4. **No row twice, none left out.**
   A writer holds the shared transaction lock of its slot's hour and reads the mark after it; the job sums an hour only under the exclusive lock, which it only tries.
   A step also leaves an hour, or the late rows, when a request holds one of their subscriptions: the job waits for nobody.
5. **Every statement is bounded, and all of them read one moment.**
   One statement reads the day rows, the five-minute rows of the hour the span's end cuts, at most the newest three hours after the summed ones (`RAW_HOURS`) and at most 1,000 late rows (`LATE_READ`, `usagedays.BOUNDED`); while the job keeps up, that is everything.
   When the job left more, further statements read the rest, each three hours or 10,000 late rows (`LATE_PAGE`, `usagedays.rest`), in the same `REPEATABLE READ` snapshot: what the job sums between two of them counts once.
   Until #3305 such a rest was left out and made `prepared` false for every reader, so another organization's late rows changed an answer that held none of them.
   The read lies outside the request (point 9), so it may take several statements; it is longer the more the job left (Measured), and the orders behind it wait that long.
   Only a past that is not summed is still left out, because a whole one can hold millions of rows.
   Only use that counts in the answer itself decides that, by the rule of its sums ([ADR-896](896-workspace-members-see-the-use-of-the-workspace.md) §2); neither other use nor how far back the job has still to sum does.
   When the past holds such use, the answer says so: `prepared` is false (`contracts/changes/SUB-HOURS-PREPARED.md`), as the course of "net free" says it ([ADR-2721](2721-read-the-course-from-prepared-rows-only.md)).
   Otherwise it equals the sum of the five-minute rows of that moment.
   The web names the state above the bars and `agent-platform` in a `note`; it ends by itself with the passes of the job.
   Until #3305 only a request with `partial=true` was read this way, and every other one read all that was not summed, however long that took, because a client from before the field would have shown a part as the whole.
   Since point 9 such a client gets no figure at all, so it cannot do that; `partial=true` changes nothing, and any other value is refused as before.
6. **Nothing received is deleted** ([E-66](../KONZEPT.md#e-66)): the five-minute rows stay, and a late row is a derived difference that goes once it is in the day rows.
   A subscription's day rows and late rows go with its record, as its five-minute rows do.
7. No export carries the seven tables: a restored hub has no mark and sums the five-minute rows again at its first start.
8. **The workspace's answer is put together from the days' text.**
   40 people over 90 days are 86,400 figures; reading, adding and writing them one by one held the hub's process so long that six requests at once took up to 170 ms while no statement took over 57 ms.
   So the database writes the 24 figures of a person's day as text and hands over all days of a person in one row with their sum; the hub reads only the days as numbers that the span cuts or that a single hour is added to (`usagedays.Line`).
   Both answers are made off the event loop.
9. **The figures are ordered, and their answer is fetched** (#3305, `contracts/changes/SUB-HOURS-ORDER.md`), as [ADR-2721](2721-read-the-course-from-prepared-rows-only.md) point 10 does it for the summary.
   An answer over 90 days costs the hub's process and the database about 10 ms of processor time for the workspace, so ten made inside their requests at once wait for each other past 100 ms on one core, although no single one is slow.
   So a request reads no figure: it leaves an order in the same place (`agent_hub.subscriptions.orders`), under the same limits and for the same thread, and answers at once with `order {id, state}` and null figures.
   The client asks again with that ID until the figures are there.
   - An order belongs to its user, its route and its organization (`orders.Scope`); named anywhere else it is unknown, and that request leaves an order of its own.
   - The membership in the organization is checked in every request, when it orders and when it fetches.
   - What the workspace's answer shows depends on nothing but that membership, because it counts every session whatever it ran on.
     The caller's answer holds other people's use of the listed subscriptions, so an order keeps which ones it shows (`hours.Shown`).
     Before a made answer is handed out, `hours.still_shown` checks them again: the records are still the caller's, and each shared one still counts for its organization by the one rule of the workspace (`shared.STILL_USABLE`, beside the rule and held to it by a test).
     When one is lost, the request leaves a new order, and the figures made before are given to nobody; one that came on top needs none, because the figures are those of the time the work began.
     That is one statement over the subscriptions shown, which hands over two numbers and no figure, and the head of the platform log before it when a shared one is among them.
     It runs like the check of the membership on a connection without a transaction around it (`db.pool.single`): ten fetches at once wait for each other at every round trip, and `BEGIN`, `COMMIT` and the reset of the connection are one each (Measured).
   - An order is one for its span as well: `since`, `until` and `minute` as the request names them.
     The span is checked when the order is left, and its fetch goes by that check: a start exactly 92 days back would otherwise be too long ago at the first fetch.
     The same ID with another span is unknown, and that span is checked as any other.
   - In the read log a fetch repeats the read that left its order (`orders.FETCH`, [ADR-063](063-audit-completeness-and-volume.md) §3, addendum of 2026-12-27), so it stores no audit row and waits for no disk.
   - The figures are those of the time the work begins; a span without an end ends then.
   - The statements of the work count under the read's own name (`task org.usage.hours`, `task me.subscriptions.usage.hours`) and hold the same bound of 100 ms.
   - A reader whose order was dropped or is no longer kept gets a new one and ends with figures.
   - A web page from before this change reads the null figures as an unreadable answer and shows its error with "reload"; an agent tool from before it reports `response_invalid`.
     Such a page may keep the bars it already shows beside the error.
     Neither shows an empty chart, and neither waits.
     Point 10 replaces this for the page: it is never answered with null figures again.
   - The kept answers lie in the memory of the hub: at most 64, over 90 days of 40 people about 1 MB each.
10. **A page from before point 9 gets its figures, and no first request waits for the disk** (PR-3672, 2026-12-28).
   - On 2026-12-28 the owner saw the bars replaced by the error `unavailable` while the course above them was drawn.
     The likeliest cause, inferred and not proven, is a page loaded before point 9: the hub's log of that time is gone, and the connector logged no failed request of these routes.
     Such a page asks with `partial=true` and without `order`, and reads every answer with null figures as malformed, on every read until it is loaded again.
     Point 9 accepted that; it is repaired as SUB-USAGE-ORDER repairs it for the agent tool.
   - A request with `partial=true` and without `order` comes only from such a page; the current web client and agent tool never send `partial`.
     It is told to repeat its read (`429 rate_limited` with `Retry-After`) and leaves an order for its span; its repetition takes the made answer (`routes._unnamed`, `orders.unnamed`).
     Such a page shows the refusal as its error until its next read, a minute later, and draws the bars from then on.
   - The page repeats its read every 60 s, or on "reload", with a new `until`, while `since` and `minute` stay the same within the hour.
     So the repetition finds the order by the user, the route, the organization, `since` and `minute`, and by an `until` at most 300 s from its own (`orders.PAGE_KEPT_SECONDS`); a span that differs more is another read.
     The answer names its own `until`, so it stays true; each repetition that takes an answer leaves the order of its own span, so the next read gets figures of at most about a minute before.
   - Such an answer is kept 300 s after it was made, not the 60 s of point 9: a page whose timer is a little late, or whose tab is in the background, would otherwise come after it is gone, and every second read would be refused.
     It stays for every repetition while it is the newest made one, so a page open in two tabs gets figures in both; at most 64 of them are kept beside the 64 of all other orders.
     Only these orders are marked so (`orders.PAGE`); those of the agent tool's repetitions (SUB-USAGE-ORDER) are kept 60 s among the 64, as before.
     While the newest one still waits for the disk (below), the repetition takes the newest older one whose reads are on the disk (`orders.first_durable`, from memory).
   - The membership, and for the caller's route `hours.still_shown`, are checked before such an answer is handed out, as at a fetch; an answer that fails it is no longer kept, and the request leaves a new order.
     A failure of the work is the answer of the one request that takes it, which takes the order out of the kept ones in the same step (`orders.taking`): another request, also one at the same time, is answered as for an order no longer kept, and a repetition that takes a failure leaves no order, so the next read of the page leaves one and gets its bars with its repetition.
     A request that left an order and whose read is not recorded drops it, unless another request is about to record a read for it or has, so such an order never holds up the next read.
   - The first answer of an order holds no figure, so its audit row commits without waiting for the disk, and the order hands out its figures only once a thread of the orders found the rows of the reads that ordered them and committed that with a commit that waited for the disk ([ADR-063](063-audit-completeness-and-volume.md) §3, amendment of 2026-12-28).
     The same holds for the summary and for an ordered span of `GET /v1/me/subscriptions/usage` (SUB-USAGE-ORDER), also for its agent tool that names no order: its made answer stays kept until it may leave.
     A failure of the work holds no figure and leaves at once; the read of the request that takes it commits without waiting for the disk too (`orders.failed`).
     A fetch reads whether that is done from memory (`orders.durable`), with no statement and no hand-over to a worker thread; until it is done, it answers that the order is `working`.
     The thread (`orders._confirm_off`) runs right after such a row is recorded, outside every request: one transaction that finds the rows by what only each of them is and commits with a record of its own, so everything it saw is on the disk when its commit returns.
     It compares no position in the log, since a crash of the database while the hub lives on gives the positions of lost rows to new ones; a lost row drops its order, and the next request leaves a new one.
     It also confirms the rows of the reads that leave and share no order and commit without waiting (a fetch, a repetition told to repeat again while the answer waits for the disk, a request that takes a failure; `orders.unordered`), so the read log forgets a lost one of them too.
     A failed transaction of the thread is tried again after 0.5 s for every row recorded less than 300 s ago (`orders.PENDING_SECONDS`), so at most 600 times.
     That repairs what the seventh measurement names as not repaired: the one commit of the first request that waited for the disk.
     With every flush of the log 200 ms late, the first request of the summary took up to 845.7 ms before and no request of the three routes over 25.4 ms after, at 1,270,080 rows per source over every range of the page ([V-PR2880-b.PR3672](../hub-call-inventory/V-PR2880-b.PR3672.md)).
   - Follow-up of PR-3672 (2026-12-28): the ordered span of `GET /v1/me/subscriptions/usage` with its agent tool, the read of the request that takes a failure (`orders.failed`) and the failure taken in one step (`orders.taking`), as written above.
     Its figures are in the section "Follow-up of PR-3672" of [V-PR2880-b.PR3672](../hub-call-inventory/V-PR2880-b.PR3672.md).
   - PR-3797 (2026-12-28): the row of the `429` that tells such a page or agent tool to repeat its read records the result `ok`, since the hub accepted the read and ordered its figures, so the figures leave only through durable `ok` rows of the user, the route and the organization.
     A repeat row is written only when the transaction that writes it finds the window's first row there; a row that waits for the thread holds no answer, at most 1000 of them wait (`orders.PENDING_MOST`) and the order of a row beyond is dropped; a stop waits for the order being made also when it was dropped meanwhile ([ADR-063](063-audit-completeness-and-volume.md) §3, amendment of 2026-12-28).

## Rejected

- **Each push adds to a sum row**, as `subscription_usage_hour` does per session ([ADR-103](103-subscription-usage-per-person.md) §6): the row of a person or an organization is shared by all of its sessions, so unrelated pushes would wait for each other and could deadlock.
- **Sums per hour or per quarter of an hour**: too many rows for the caller's route (Context).
- **Day rows of the full hour alone**: a zone at :30 or :45 would read the five-minute rows again.
- **A covering index**: the read still grows with every session.
- **Summing the past in the migration**: its transaction would hold the writers of three tables for as long as the sums take.
- **Summing the past beside the requests**, as this decision first had it: at 259,200 rows it took 144 s on the measured machine, and until 140 s of it had passed a request over 90 days took up to 826 ms.
- **No end of the first pass**: a hub with far more rows than measured would not serve for an unknown time, and the deploy would take it for a failed one.
- **Holding up a start only for the hours a request can name** (92 days back): a request may name any end of its span, so older hours count as well.
- **Removing the day rows of a deleted subscription after the request**: without the foreign key a request would have to leave out the rows of deleted subscriptions in every line, and so would the job, the late rows and the withdrawal of a registration; the deletion would still be far over 100 ms (Measured).
- **A shorter span, a timeout, an error, a raised limit or an answer in parts that does not say so**: the owner's order rules them out.
  This decision first ruled out every answer in parts; #3097 allows the one that names itself (`prepared` false), only while hours are not summed, because no whole answer over that state stays within 100 ms.
- **An answer in parts to a client from before the field `prepared`**, as #3097 first had it: such a client ignores the field and shows partial totals as complete.
- **Only the lines the chart draws**, with the others left to a request of their own: the answer fell from 970 to 330 KB, but six and more requests at once still took up to 113.1 ms.
- **A second thread for the hours**: the interpreter runs one thread at a time, so the answers are there no sooner, and the requests beside them wait longer (ADR-2721, Rejected).
- **Reading all that is not summed for the web too**, as this decision first had it: it kept the figures whole after a first pass that was cut off, but such a request took up to 6,128.7 ms (Measured), and the bound holds for every single request.
- **Reading the newest hours of a past that is not summed**, as #3097 first had it: they fill none of the gap, and cost every request in that state several ms.

## Consequences

- Each five-minute row costs one more trigger call per write; a write of a summed hour also inserts one row.
- The day tables hold up to twelve rows per day and line, whatever the number of sessions.
- The first start of the release takes longer by the first pass (Measured).
  Only a hub whose past takes more than 30 seconds, or of which something stays held that long, serves requests before it is summed; until then an answer over a span that reaches into the older part lacks tokens and says so.
  Every step is kept, so each later pass and each later start has less to sum, and that state ends by itself.
- While the job stands still, the hours that end stay in the five-minute rows and leave no late row; only a write of an hour summed before does, one row per write.
  The answers stay whole then, and each takes longer to make the longer the job stands still.
- The migration takes `SHARE ROW EXCLUSIVE` on `token_usage`, `subscription_usage` and `credential`: it waits for their open writers and holds new ones until it commits, never a reader.
- The way back to the code before restores the restore point the release took before the migration, and only then starts the previous image ([platform-release.md](../runbooks/platform-release.md#0-the-hubs-release-step-by-step) §0 step 6).
  That database has neither the day tables nor the triggers, and the next release of this code migrates it and sums the whole past again.
  The previous image is never started on the new schema.
- The deletion of a subscription also removes its day rows, which makes it longer, up to about twice as long once the job has rewritten them many times (Measured).
  It is over 100 ms without this change too, because the history of its five-minute rows is written row by row (E-66); moving the day rows alone out of the request would not bring it under 100 ms.
  A repair moves the whole deletion out of the request ([V-PR2880](../hub-call-inventory/V-PR2880.md)); it is not part of this decision.

## Measured

Run tr-f9856391d9b1 on 2026-12-26 with the hub code of commit f06ab300, by [measure.py](../measurements/usage-days/measure.py): one test VM with one core for the database, the hub and the client, PostgreSQL 16, the client in a process of its own.
90 days of 40 people on 40 subscriptions of the caller, the hours beginning at :00, :30 and :45.

Slowest single request / slowest single statement in ms at the hub, over three states: after the first pass, with late rows, and beside the job's passes and a writer of late rows (30 requests per state with one reader, 60 with six).

| Route | Readers | Five-minute rows per source | 24 h | 7 days | 30 days | 90 days |
|---|---|---|---|---|---|---|
| workspace | 1 | 259,200 | 4.3 / 1.2 | 6.2 / 2.0 | 6.4 / 3.6 | 9.3 / 5.5 |
| workspace | 6 | 259,200 | 13.3 / 3.7 | 16.3 / 4.8 | 28.8 / 13.5 | 71.5 / 29.7 |
| caller | 1 | 259,200 | 5.2 / 1.6 | 3.1 / 1.0 | 4.0 / 1.4 | 5.9 / 2.3 |
| caller | 6 | 259,200 | 17.4 / 5.3 | 20.2 / 4.0 | 24.2 / 7.3 | 39.2 / 12.9 |
| workspace | 1 | 1,270,080 | 21.3 / 6.0 | 5.9 / 1.9 | 7.5 / 4.7 | 15.6 / 11.0 |
| workspace | 6 | 1,270,080 | 18.7 / 5.1 | 28.1 / 9.8 | 34.9 / 13.1 | 76.0 / 28.9 |
| caller | 1 | 1,270,080 | 6.9 / 3.7 | 3.4 / 1.4 | 8.9 / 3.5 | 8.6 / 5.2 |
| caller | 6 | 1,270,080 | 19.5 / 4.0 | 21.7 / 4.5 | 32.1 / 10.5 | 42.5 / 15.6 |

- **Same figures**: the answers without a day row and after the first pass were equal byte for byte (24 questions per volume).
- **Without a day row**, a state no request meets, on the same machine: 90 days with one reader at 1,270,080 rows 1,159.9 / 1,068.1 ms for the workspace and 519.4 / 512.9 ms for the caller.
- **First pass**: 4.4 s at 259,200 rows and 12.1 s at 1,270,080, 720 steps each; slowest statement 55.2 and 66.5 ms.
- **Migration**: 56.9 and 43.6 ms in all, slowest statement 11.6 and 9.2 ms; a writer beside it waited at most 47.3 and 34.4 ms.
- **A push** (one row of `token_usage`): at most 0.9 ms alone and 7.3 ms with eight at once with the trigger, 0.7 and 7.0 ms without it.
  `POST /v1/device/outbox` took at most 12.4 and 89.4 ms (60 pushes each), its slowest statement 3.1 and 14.7 ms.
- **Late rows**: a step of the job that moves them took at most 2.0 ms, a write of a summed hour at most 2.0 and 17.1 ms.
- **Deletion of a subscription** (three each): with its day rows at most 170.4 ms at 259,200 rows and 940.6 ms at 1,270,080, without them 149.9 and 878.3 ms.

A second measurement holds for the first pass as it is now: runs tr-cca713177abb (259,200 rows per source) and tr-d22bdc6a031f (1,270,080 rows) on 2026-12-26 with the hub code of commit 5225452f, on the same kind of machine.

- **The first pass again**: 4.6 s at 259,200 rows and 13.1 s at 1,270,080, 720 steps each.
  Its slowest statement took 13.8 and 418.3 ms; no request waits for it, because the hub does not serve yet.
- **A later start** with the past summed: 0.6 ms for this job.
- **A first pass that is cut off**: the measurement ends the pass after 2 seconds instead of 30, which left 51 days of 90 unsummed at 259,200 rows and 75 days at 1,270,080.
  At 1,270,080 rows a span that is summed stays fast: 24 hours and 7 days took at most 19.0 / 6.7 ms.
  A span that reaches into the rest does not: 90 days took 1,027.1 / 946.0 ms for the workspace and 305.7 / 301.3 ms for the caller with one reader, 6,128.7 / 4,839.8 ms and 1,727.8 / 1,370.2 ms with six at once.
  30 days took up to 977.9 / 738.1 ms.
  At 259,200 rows, with the job at rest, only 90 days with six readers was over 100 ms: 445.9 / 240.6 ms and 253.5 / 193.1 ms.
- **How that state ends**: with requests over 90 days running beside it, the job had summed the rest after 12.9 s and 29.4 s, and the last request over 100 ms came after 0.6 s and 24.5 s.
  A new start instead summed the rest in 2.6 s and 9.2 s before it served.
- **Same figures there too**: all 24 questions per volume were answered alike in every one of these states.
- **Not measured**: the start of the production hub itself, and a first pass that runs into its 30 seconds; at the rate of the larger volume that takes about 2.9 million rows per source, on the slower machine below about 1.5 million.

A third measurement holds for the first form of the bounded reads (six hours on either side of the summed ones, for every client) and the steps of one hour of #3097: on 2026-12-27 with the hub code of commits 27d84820 and 5ac23b79, on a work VM of the same size that needed about 1.8 times as long for the same first pass.

- **A first pass that is cut off** after 2 seconds, with 80 of 90 days unsummed at 1,270,080 rows: over every span up to 90 days at most 9.8 / 5.3 ms with one reader and 53.8 / 26.2 ms with six at once; two runs before had at most 67.8 / 27.3 ms.
  At 259,200 rows it was at most 11.4 / 4.1 and 73.9 / 22.7 ms; a run disturbed by other commands on the same machine had up to 137.8 / 33.0 ms with six readers.
- **Beside the job that sums the rest**, 90 days with one reader at 1,270,080 rows: one of 2,068 requests was over 100 ms (102.1 ms), the next took 69.0 ms, and the rest was summed after 124.2 s.
  As many requests with nothing beside them took at most 51.7 / 22.7 ms; with steps of six hours the slowest took 230.8 ms, and the rest was summed after 50.7 s.
  At 259,200 rows one of 1,268 was over 100 ms beside the job (113.3 ms) and two of 1,268 at rest (125.6 ms).
- **The same with the merged code**, 24399cf0, whose sum counts from the first day a time can name, at 1,270,080 rows: with the pass cut every request took at most 80.2 / 26.9 ms, and beside the job none of 2,030 was over 100 ms (68.7 / 54.8 ms).
- **The past is summed**, 90 days with six readers at once: up to 102.5 / 36.2 ms at 1,270,080 rows and 126.4 / 43.2 ms at 259,200, so on this slower machine that cell of the table above is over the bound; with one reader every request took at most 68.1 ms.
- **The most hours a request can read** from the five-minute rows, set by hand at 1,270,080 rows: 90 days with six readers up to 161.3 / 61.5 ms.
- **The first pass again**: 7.3 to 9.1 s at 259,200 rows and 18.3 to 25.6 s at 1,270,080.
- **Deletion of a subscription** with 31,752 five-minute rows: 2,945.6 to 3,482.7 ms with its day rows and 1,339.7 to 1,704.1 ms without them.
- **Withdrawal of a registration**: [V-PR3097](../hub-call-inventory/V-PR3097.md).

A fourth measurement holds for the reads as they are now: on 2026-12-27 with the hub code of commit e26f2c5c, on a work VM of the same size and speed as the third, 1,270,080 rows per source, one core for the database, the hub and the client.
Slowest single request / slowest single statement in ms over both routes and every measured span up to 90 days.

| State | `partial`, 1 reader | `partial`, 6 readers | whole, 1 reader | whole, 6 readers |
|---|---|---|---|---|
| no hour summed | 58.7 / 3.4 | 50.5 / 15.9 | not measured | not measured |
| first pass cut after 2 s, 82 of 90 days not summed | 11.4 / 3.2 | 69.3 / 18.4 | 3,574.5 / 3,423.1 | 21,624.3 / 7,653.5 |
| use of 30 days reported after its time was summed | 17.8 / 6.6 | 89.5 / 39.5 | 640.2 / 633.7 | 3,822.9 / 2,231.5 |
| all summed | 63.5 / 55.8 | 124.5 / 42.8 | 19.9 / 11.7 | 177.9 / 52.4 |
| late rows | 67.6 / 57.4 | 109.3 / 44.2 | not measured | not measured |
| a job that is late on both ends | 17.8 / 7.9 | 141.0 / 61.9 | not measured | not measured |
| beside the job and a writer of late rows | 18.5 / 8.1 | 200.6 / 92.5 | 19.0 / 6.4 | 141.7 / 43.6 |

- **Beside the job that sums the rest**, 90 days with one reader and `partial`: one of 2,078 requests was over 100 ms (199.4 ms, slowest statement 34.5 ms), the next took 80.9 ms; the rest was summed after 142.5 s.
  As many with nothing beside them: one over 100 ms (127.3 ms, slowest statement 72.9 ms), the next 96.0 ms.
- **At 259,200 rows**, with `partial`: with one reader at most 34.6 / 22.2 ms in every state, and beside the job that sums the rest none of 1,414 requests over 100 ms (89.3 ms).
  With six readers over 90 days the workspace's route was over 100 ms with all summed (161.3 / 94.6 ms), with late rows (112.0 / 42.7 ms) and beside the job (133.5 / 44.5 ms); every other cell took at most 90.7 / 44.8 ms.
  Without `partial`: up to 978.3 / 967.9 ms with one reader and 1,225.0 / 478.0 ms with six after a cut pass.
- **Same figures**: 48 questions per volume were answered alike in every state in which the answer is whole, and 12 of 12 equal the sums of the five-minute rows.
- **What the time over 100 ms consists of**: measured again with the merged code of 44c7595a and `measure.py` in its mode `profile`, 90 days with `partial`, 1,270,080 rows per source, the same kind of work VM with one core.
  The columns of processor time are ms per request of the hub, the database and the client.

  | State | Route | Readers | Slowest request / statement | Wall time per request | Hub + database + client | Idle |
  |---|---|---|---|---|---|---|
  | all summed | workspace | 1 | 26.8 / 16.1 | 20.4 | 7.9 + 6.0 + 6.1 | 0 % |
  | all summed | workspace | 6 | 143.3 / 56.1 | 17.2 | 6.8 + 5.3 + 4.8 | 0 % |
  | all summed | caller | 1 | 30.7 / 24.7 | 9.1 | 4.0 + 3.8 + 0.8 | 0 % |
  | all summed | caller | 6 | 104.1 / 56.6 | 9.7 | 4.3 + 4.2 + 0.7 | 0 % |
  | use of 30 days reported late | workspace | 1 | 21.9 / 7.6 | 17.9 | 6.6 + 5.6 + 4.9 | 0 % |
  | use of 30 days reported late | workspace | 6 | 104.7 / 57.0 | 16.7 | 6.0 + 5.7 + 4.8 | 0 % |
  | use of 30 days reported late | caller | 1 | 22.7 / 9.1 | 9.8 | 4.5 + 4.2 + 1.0 | 0 % |
  | use of 30 days reported late | caller | 6 | 106.5 / 33.7 | 12.5 | 6.2 + 5.3 + 0.9 | 0 % |
  | beside the job that sums the past | workspace | 1 | 7.5 / 1.6 | 9.3 | 4.1 + 1.8 + 3.6 | 0 % |
  | beside the job that sums the past | workspace | 6 | 69.4 / 21.0 | 12.4 | 4.4 + 4.2 + 3.5 | 0 % |
  | beside the job that sums the past | caller | 1 | 14.6 / 5.3 | 9.5 | 4.3 + 4.2 + 0.8 | 0 % |
  | beside the job that sums the past | caller | 6 | 85.7 / 21.0 | 9.3 | 4.2 + 4.3 + 0.7 | 0 % |

  A request costs the same processor time with six readers as with one, the core is never idle, and of all looks at a running statement none found it waiting for a lock, and a few for a read or write of a file, only beside the job.
  So six requests at once share one core: at 17.2 ms each their answers take 103 ms together, which is why this cell lies around the bound on this machine.
  No read of rows that are not summed is part of it.
- **The same without this change**: a request without `partial` runs the statement of #2880, so its cells are those of the code before #3097 on that machine, except the cell "beside the job and a writer of late rows": there the job ran with the one-hour steps of #3097.
- The cells still over 100 ms in this measurement are those point 9 repairs, as the fifth one shows.

A fifth measurement holds for the figures that are ordered and fetched (point 9): on 2026-12-27 with the hub code of commit e43b2a8e, on a work VM of the same size, 1,270,080 rows per source, one core for the database, the hub and the client.
Slowest single request / slowest single statement in ms over both routes and 24 hours, 7, 30 and 90 days, the statements of the thread that makes the figures among them.

| State | 1 reader | 6 readers | 10 readers | Longest time until the figures, 10 readers |
|---|---|---|---|---|
| no hour summed | 7.4 / 2.8 | 27.4 / 10.7 | 35.2 / 28.9 | 298 |
| first pass cut after 2 s, 78 of 90 days not summed | 8.2 / 7.1 | 23.2 / 9.3 | 31.2 / 12.1 | 303 |
| all summed | 18.4 / 13.1 | 21.0 / 13.0 | 33.5 / 23.2 | 299 |
| a job that is late on both ends | 25.8 / 21.1 | 33.6 / 24.5 | 26.9 / 23.8 | 288 |
| use of 30 days reported after its time was summed | 10.0 / 11.3 | 29.9 / 20.6 | 36.0 / 24.3 | 295 |
| late rows | 7.2 / 5.3 | 19.1 / 14.9 | 38.5 / 27.4 | 304 |
| beside the job and a writer of late rows | 9.3 / 7.7 | 28.3 / 22.2 | 30.9 / 19.1 | 295 |

- **Until the figures are there**: 104 to 127 ms at the median in every cell; 100 ms of it are the client's first pause.
  A client that just misses them asks once more after 150 ms, which is the longest time above.
- **Beside the job that sums the rest**, 90 days with one reader: none of 9,745 requests over 100 ms (42.1 ms, slowest statement 31.5 ms), and as many with nothing beside them at most 31.9 / 23.8 ms.
  The 199.4 ms of the fourth measurement did not come back; its cause was not found.
- **Ten readers of the hours and one of the summary at once**, 90 days, three rounds of 150 requests per route, the same on the code before (99722cfa) and after:

  | | Before | After |
  |---|---|---|
  | workspace, slowest request; over 100 ms | 130.4 ms; 37 of 450 | 51.9 ms; none |
  | caller, slowest request; over 100 ms | 141.5 ms; 89 of 450 | 46.0 ms; none |
  | summary, slowest request | 68.0 ms | 50.5 ms |
  | slowest statement | 35.8 ms | 34.5 ms |
  | figures of the hours, median | 82 to 95 ms | 110 to 121 ms |
  | figures of the hours, longest | 143 ms | 548 ms |
  | figures of the summary, median | 128 to 135 ms | 110 to 112 ms |
  | figures of the summary, longest | 187 to 220 ms | 263 to 286 ms |

  The one thread is no bottleneck of the summary: its figures come sooner at the median, and the longest time is the second question of a client.
  The longest time of the hours belongs to readers of one user whose order was dropped, because more than eight waited (ADR-2721 point 10); they left a new one and got their figures.
  With only two readers of the hours their figures were there after 15 to 23 ms at the median before and after 106 to 110 ms now: the chart pays the client's first pause, and no request waits.
- **The first pass**: 15.5 s, slowest statement 60.2 ms.
- **Same figures**: 240 questions were answered alike in every state in which the answer is whole, and 6 of 6 equal the sums of the five-minute rows.

A sixth measurement holds for the answers that read all a late job left (point 5): on 2026-12-27 with the hub code of commit 81fdb1cc, by the mode `behind` of `measure.py`, on a work VM of the same size, 1,270,080 rows per source, one core for the database, the hub and the client.
Slowest single request / slowest single statement in ms over both routes and 24 hours, 7, 30 and 90 days.

| State | 1 reader | 6 readers | 10 readers | Time until the figures, 10 readers, largest median / longest |
|---|---|---|---|---|
| all summed | 61.0 / 57.9 | 51.5 / 36.4 | 35.6 / 25.6 | 132 / 310 |
| a job that is late on both ends | 9.0 / 6.2 | 28.5 / 16.8 | 56.0 / 19.6 | 271 / 1,446 |
| use of 30 days reported after its time was summed | 8.1 / 6.8 | 38.7 / 16.7 | 53.9 / 25.5 | 134 / 315 |
| a job that stood still for 30 hours | 5.2 / 6.3 | 20.7 / 18.6 | 38.2 / 23.5 | 279 / 931 |
| a job that stood still for 7 days | 8.0 / 8.7 | 25.1 / 13.5 | 29.1 / 15.8 | 934 / 3,485 |
| 422,184 late rows per source of another organization | 10.3 / 16.7 | 18.4 / 15.2 | 37.9 / 19.1 | 1,462 / 4,987 |

- **None of the 14,664 requests over the bound**, nor of 13,153 at 259,200 rows, at most 94.8 / 67.1 ms there (a job that stood still for 30 hours, ten readers).
- **What the check at the fetch costs** (point 9): while it read the whole list of the shared subscriptions (commit e55fb7a7), 9 of 29,330 requests at 259,200 rows took up to 106.1 ms, all of the caller's route over 30 days with ten readers at once.
  With the check of the shown pairs alone, that case again, 16,137 requests: none over 73.2 ms.
- **No answer lacks what the job left**: in the last two states and after 30 hours all 1,392 answers were whole; beside the other organization's late rows all 240 questions were answered with the bytes from before.
- **What it costs**: the longer the job is behind, the longer the one thread reads, and the orders behind it wait: a reader of the summary beside two of the hours had its figures after 261 ms at the median and 269 ms at most behind a job that stood still for 7 days, 106 and 110 ms at rest.
  The job moves late rows in steps of 500, so that state ends by itself.
- **At rest nothing changes**: one statement, as before.
- **A fetch waited for the disk**: in an earlier run three requests of one moment (the summary and both routes) waited 117.6, 102.0 and 108.7 ms, each at its `COMMIT`.
  The one commit of these requests that waits for the disk is the audit row of the read log ([ADR-063](063-audit-completeness-and-volume.md) §3), and the name of the order was a part of the read's key, so the first fetch of every order stored a row of its own.
  Requests beside it waited as long for a connection of the pool.
  The timing test's case of ten readers at once, repeated on a test VM with 4 cores (run tr-8cd52f0a48b8): 14 of 2,551 requests over 100 ms, up to 140.1 ms, the slowest statements that `COMMIT` with 104.5 and 102.2 ms.
  With `order` left out of the key (run tr-25f2d4ee0987): none of 5,096 over 100 ms, at most 80.3 / 31.5 ms.
  The first request of a read still commits its audit row before its answer leaves, as every read of the hub does, so a stall of the disk can still hold that one.
- **Same figures**: 6 of 6 answers over 90 days equal the sums of the five-minute rows.

A seventh measurement holds for the whole read together with the check of an answer at its fetch (points 5 and 9): on 2026-12-27 with the hub code of commit 81fdb1cc, on a work VM of the same size, 1,270,080 rows per source, one core for the database, the hub and the client, and 200 subscriptions of another member that the caller's answer shows.
The disk of that VM stood still again and again, for up to 2.9 s, so all of it ran twice: as it is, and with `fsync = off`, where the database never waits for the disk.
The sixth measurement ran the same code on another VM and had no request over the bound.
Slowest single request / slowest single statement in ms over both routes and every measured span up to 90 days, and how many requests took over 100 ms.

| State | With the disk, 1 reader | 6 readers | 10 readers | Without its waits, 1 reader | 6 readers | 10 readers |
|---|---|---|---|---|---|---|
| no hour summed | 2,938.3 / 2,931.7, 10 of 481 | 736.5 / 724.8, 6 of 963 | 2,096.2 / 1,776.2, 67 of 1,648 | 6.1 / 21.2 | 39.3 / 16.7 | 102.1 / 34.2, 1 of 1,622 |
| first pass cut after 2 s | 178.8 / 175.4, 1 of 480 | 48.2 / 13.4 | 55.7 / 37.2 | 7.5 / 7.6 | 17.2 / 5.9 | 48.6 / 18.8 |
| all summed | 145.7 / 142.4, 2 of 480 | 230.7 / 225.8, 6 of 960 | 583.2 / 580.3, 2 of 1,632 | 18.9 / 14.6 | 21.1 / 20.1 | 51.4 / 26.7 |
| a job that is late on both ends | 104.5 / 100.0, 1 of 481 | 197.6 / 193.2, 6 of 1,038 | 663.1 / 657.5, 10 of 2,086 | 6.9 / 7.8 | 44.1 / 38.9 | 54.9 / 39.6 |
| use of 30 days reported after its time was summed | 15.1 / 8.0 | 24.2 / 18.8 | 56.4 / 28.0 | 4.9 / 5.8 | 42.1 / 30.1 | 53.7 / 34.2 |
| a job that stood still for 30 hours | 23.6 / 50.0 | 33.4 / 23.1 | 49.6 / 44.7 | 7.6 / 5.7 | 54.1 / 40.9 | 35.6 / 18.6 |
| a job that stood still for 7 days | 9.2 / 25.8 | 32.5 / 16.3 | 280.9 / 274.5, 1 of 1,019 | 10.1 / 11.0 | 21.8 / 16.1 | 49.0 / 29.8 |
| 422,184 late rows per source of another organization | 14.6 / 75.5 | 229.9 / 223.7, 6 of 635 | 70.9 / 39.7 | 8.5 / 63.1 | 25.4 / 22.3 | 73.5 / 41.5 |
| late rows | 154.6 / 152.1, 1 of 480 | 91.9 / 87.4 | 38.9 / 20.4 | 28.7 / 24.3 | 40.7 / 17.7 | 44.0 / 25.9 |
| beside the job and a writer of late rows | 649.9 / 645.3, 3 of 480 | 28.0 / 20.8 | 96.1 / 56.1 | 9.5 / 5.3 | 24.3 / 15.3 | 38.1 / 28.2 |

- **Over the bound**: 122 of 27,289 requests with the disk and 1 of 27,000 without its waits.
  That one took 102.1 ms with ten readers at once, its slowest statement 34.2 ms; its cause was not found.
- **What waited**: the first row of a read in the read log, which its request commits before the answer leaves ([ADR-063](063-audit-completeness-and-volume.md) §3), and once the row of the request's signature.
  Outside the requests one statement that makes the figures took 119.5 ms, with no hour summed.
  No statement of the check at the fetch was over the bound.
- **The check at the fetch alone**, 24 rounds each with it and without it in turns, without the disk's waits, the caller's route over 24 hours and 90 days with ten readers at once: the slowest request of a round took 41.0 ms at the median with it and 29.5 ms without, at most 171 and 69 ms.
  The check takes 1.35 ms, of which 0.59 ms are processor time of the hub.
- **What is repaired of it**: in this measurement the name of an order was part of the read's key, so a chart had two such commits where it had one before #3305.
  Since then a fetch repeats the read that left its order (point 9; the sixth measurement above gives the figures), so a chart has one again.
- **Not repaired here**: that one commit, which every read of the hub has.
- **Beside the job that sums the rest**, 90 days with one reader: with the disk 10 of 11,890 requests over 100 ms (799.3 / 796.6 ms) and 14 of 11,070 at rest (624.0 / 621.0 ms).
  Without its waits 1 of 11,079 (158.7 ms, of which the row of the read log 154.6 ms) and none of 9,895 at rest (33.5 / 29.5 ms).
- **Ten readers of the hours and one of the summary at once**, 90 days: with the disk 11 of 2,099 requests over 100 ms (470.4 / 464.5 ms), without its waits none of 2,131 (58.6 / 35.6 ms).
- **Same figures**: 240 questions were answered alike in every state in which the answer is whole, and 6 of 6 equal the sums of the five-minute rows.
