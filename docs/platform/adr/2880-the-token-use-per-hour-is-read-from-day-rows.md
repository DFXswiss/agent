# ADR-2880: The token use per hour is read from stored day rows

Status: Accepted (2026-12-26), on the owner's order that the endpoint of the bar chart and each of its statements stay within 100 ms on every single request, for the longest range too.
It amends [ADR-896](896-workspace-members-see-the-use-of-the-workspace.md) §6 and §8 in how the figures are read; the figures stay the same.
Amended by #3097 (2026-12-27): the first pass tries again what is held, beside requests a step sums one hour of the past, and a request reads a bounded number of hours that are not summed and says when others are missing.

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
   The limit is a choice, because the release turns red when a new hub does not answer `GET /v1/health` ([platform-release.md](../runbooks/platform-release.md#0-the-hubs-release-step-by-step) §0 step 6), and the hub answers only after this pass.
   How long that check waits is set in the hub stack of the operator's infrastructure repository, not here, so this decision relies on no figure for it.
   The one container health check of this repository belongs to the image of `agent_core` (`Dockerfile`: start period 15 s, interval 30 s, three failures) and could give up 75 seconds after the start at the earliest.
   The larger measured volume took 12.1 to 13.1 seconds on one kind of machine and 18.3 to 25.6 seconds on a slower one (Measured).
3. **Late rows.**
   A write of an hour that is summed already is appended as its difference to `token_usage_late` or `subscription_usage_late` by a trigger, for every writer; the job moves these rows into the day rows.
4. **No row twice, none left out.**
   A writer holds the shared transaction lock of its slot's hour and reads the mark after it; the job sums an hour only under the exclusive lock, which it only tries.
   A step also leaves an hour, or the late rows, when a request holds one of their subscriptions: the job waits for nobody.
5. **One statement reads everything**: the day rows, the five-minute rows of the hours that are not summed, the late rows, and the five-minute rows of the hour the span's end cuts.
   So the answer equals the sum of the five-minute rows of one moment.
   Of the past that is not summed and of the hours after the summed ones it reads only the newest six each (`usagedays.RAW_HOURS`), whatever the volume and the span.
   When others are left, their tokens are missing in every figure, and the answer says so: `prepared` is false (`contracts/changes/SUB-HOURS-PREPARED.md`), as the course of "net free" says it ([ADR-2721](2721-read-the-course-from-prepared-rows-only.md)).
   The web names it above the bars, the command line adds a note, and the state ends by itself with the passes of the job.
6. **Nothing received is deleted** ([E-66](../KONZEPT.md#e-66)): the five-minute rows stay, and a late row is a derived difference that goes once it is in the day rows.
   A subscription's day rows and late rows go with its record, as its five-minute rows do.
7. No export carries the seven tables: a restored hub has no mark and sums the five-minute rows again at its first start.
8. **The workspace's answer is put together from the days' text.**
   40 people over 90 days are 86,400 figures; reading, adding and writing them one by one held the hub's process so long that six requests at once took up to 170 ms while no statement took over 57 ms.
   So the database writes the 24 figures of a person's day as text and hands over all days of a person in one row with their sum; the hub reads only the days as numbers that the span cuts or that a single hour is added to (`usagedays.Line`).
   Both answers are made off the event loop.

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
  This decision first ruled out every answer in parts; #3097 allows the one that names itself (`prepared` false), only while the past is not summed, because no whole answer over that state stays within 100 ms.
- **Reading all that is not summed**, as this decision first had it: it kept the figures whole after a first pass that was cut off, but such a request took up to 6,128.7 ms (Measured), and the bound holds for every single request.

## Consequences

- Each five-minute row costs one more trigger call per write; a write of a summed hour also inserts one row.
- The day tables hold up to twelve rows per day and line, whatever the number of sessions.
- The first start of the release takes longer by the first pass (Measured).
  Only a hub whose past takes more than 30 seconds, or of which something stays held that long, serves requests before it is summed; until then an answer over a span that reaches into the older part lacks tokens and says so.
  Every step is kept, so each later pass and each later start has less to sum, and that state ends by itself.
- While the job stands still, the hours that end stay in the five-minute rows and leave no late row; only a write of an hour summed before does, one row per write.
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

A third measurement holds for the bounded reads and the steps of one hour of #3097: on 2026-12-27 with the hub code of commits 27d84820 and 5ac23b79, on a work VM of the same size that needed about 1.8 times as long for the same first pass.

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
- The cells still over 100 ms stand as open in [V-PR2880-b](../hub-call-inventory/V-PR2880-b.md).
