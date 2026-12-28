# `POST /v1/device/outbox`: where the time of a push goes, at a volume like production's

[ADR-1191](../adr/1191-every-hub-api-call-answers-within-100-ms.md) bounds every single push at 100 ms and asks for its figures at a volume like production's (section 6).
Known before this measurement: one push of 8 items took 123.1 ms on 2 cores, 93.0 ms of it in 46 statements; the time of the single statements was never recorded.
That push ran beside a busy interpreter, by the code that measured it: `scripts/measure_response_time.py` enters the newest answer of `test_early_items.py`'s timing test, which ends with the busy thread on.

## Figures before the repair

Two runs on 2026-12-25, both on 2 cores with the hub code of `develop` and all 11,765,396 events seeded.
Both stand; neither replaces the other.

### Run 1

Run `tr-30a8840f9091`.
Every push of it, slowest first in each case: [outbox-push/before-2026-12-25.txt](outbox-push/before-2026-12-25.txt).

| Case | Pushes | Over 100 ms | Slowest (ms) | In statements | Outside | Wait for a connection | Wait for a thread | Collector | Largest statement |
|---|---|---|---|---|---|---|---|---|---|
| 8 items, idle | 40 | 0 | 40.7 | 34.5 | 6.2 | 0.1 | 0.3 | 0.1 | 13.4 |
| 8 items, busy interpreter | 40 | 27 | 161.6 | 131.0 | 30.5 | 0.1 | 10.7 | 0.5 | 21.2 |
| 24 items, idle | 20 | 0 | 86.9 | 78.9 | 7.9 | 0.1 | 0.4 | 14.5 | 19.5 |
| 24 items, busy interpreter | 20 | 20 | 189.1 | 162.7 | 26.5 | 0.1 | 2.3 | 17.0 | 36.7 |
| Copy of 24 items, idle | 20 | 0 | 17.6 | 1.7 | 15.9 | 0.0 | 6.7 | 0.1 | 0.5 |
| Copy of 24 items, busy interpreter | 20 | 0 | 77.5 | 12.4 | 65.1 | 0.1 | 30.8 | 0.1 | 8.7 |

- Each row shows one push, the slowest of its case; the waits and the collector lie inside its two parts and are not added to them.
- No single statement took over 100 ms; the largest of all pushes took 42.1 ms.
- Every push that is no copy runs 46 statements, with 8 items and with 24.
- Beside the busy interpreter the statements alone take over 100 ms in 10 of the 40 pushes of 8 items and in all 20 of 24 items.
  The time outside them reaches at most 48.6 ms.
- On an idle hub none of the 60 pushes took over 100 ms at this volume.
- Both statements on `hub.event` keep one plan at 2.9, 5.9 and 11.8 million rows; the last is the full number, so no estimate is needed for it.

This run does not show which statement and which gap took the time, nor PostgreSQL's own times.
The script took every push for a copy, because it looked for the receipts' insert at the start of a statement that begins with `WITH`.
So its file calls all pushes `copy`; a push with 46 statements is an original, one with 6 a copy.
The script was corrected for run 2.

### Run 2

Run `tr-22da173c8498`, the same script corrected.
Every push of it, and every statement of the slowest original of each case: [outbox-push/before-2026-12-25-run-2.txt](outbox-push/before-2026-12-25-run-2.txt).

| Case | Pushes | Over 100 ms | Slowest (ms) | In statements | Outside | Wait for a connection | Wait for a thread | Collector | Largest statement |
|---|---|---|---|---|---|---|---|---|---|
| 8 items, idle | 40 | 0 | 38.4 | 30.5 | 7.9 | 0.1 | 1.2 | 0.3 | 9.3 |
| 8 items, busy interpreter | 40 | 36 | 186.5 | 153.9 | 32.6 | 0.1 | 0.6 | 0.3 | 20.1 |
| 24 items, idle | 20 | 0 | 91.1 | 81.6 | 9.5 | 0.1 | 0.7 | 9.8 | 17.4 |
| 24 items, busy interpreter | 20 | 20 | 214.2 | 192.3 | 22.0 | 0.1 | 6.1 | 18.3 | 27.8 |
| Copy of 24 items, idle | 20 | 0 | 19.7 | 2.7 | 17.1 | 0.1 | 1.6 | 0.1 | 0.7 |
| Copy of 24 items, busy interpreter | 20 | 0 | 91.4 | 19.3 | 72.1 | 0.1 | 0.6 | 0.1 | 8.9 |

- No single statement took over 100 ms; the largest of all pushes took 51.0 ms.
- Beside the busy interpreter the statements alone take over 100 ms in 19 of the 40 pushes of 8 items and in all 20 of 24 items.
  The time outside them reaches at most 64.4 ms.

### Without the repair, at two switch intervals

Run `tr-1784e9018b98` of #2708 on 2 cores, with this script on the tree of #2708, so without the four steps below.
It ran the turns 5, 0.2, 0.2 and 5 ms of the interpreter's switch interval; each cell is the slowest push in ms and how many of all took over 100 ms:

| Load | Push | Turn 1, 5 ms | Turn 2, 0.2 ms | Turn 3, 0.2 ms | Turn 4, 5 ms |
|---|---|---|---|---|---|
| Idle | 8 items | 20.8 (0 of 40) | 19.3 (0 of 40) | 31.4 (0 of 40) | 20.2 (0 of 40) |
| Idle | 24 items | 68.9 (0 of 20) | 52.3 (0 of 20) | 62.0 (0 of 20) | 70.5 (0 of 20) |
| Bursts, first form | 8 items | 162.8 (38 of 1,378) | 166.0 (50 of 1,292) | 181.6 (52 of 1,192) | 181.4 (36 of 1,222) |
| Bursts, first form | 24 items | 213.4 (33 of 253) | 190.9 (20 of 239) | 185.2 (20 of 238) | 244.9 (33 of 212) |
| Bursts, first form | Copy of 24 items | 164.4 (3 of 253) | 64.0 (0 of 239) | 88.3 (0 of 238) | 155.5 (4 of 212) |
| Permanently busy | 8 items | 123.2 (10 of 40) | 53.9 (0 of 40) | 52.7 (0 of 40) | 121.4 (8 of 40) |
| Permanently busy | 24 items | 147.7 (20 of 20) | 89.5 (0 of 20) | 93.2 (0 of 20) | 159.5 (20 of 20) |

- The burst rows are **harder than production's figures**: they come from the first form of that load, [corrected since](#how-the-bursts-are-built).
  They are not comparable with a run of the corrected form.
- The other rows are not touched by that correction.

### After the four steps

Run `tr-92386ad4553b` on b9bc9962, on 2 cores with all 11,765,396 events, before the scope head was taken later.
The whole report as it left the run: [outbox-push/after-four-steps-2026-12-25.txt](outbox-push/after-four-steps-2026-12-25.txt).
Each cell is the slowest push in ms and how many of all took over 100 ms:

| Load | Push | Turn 1, 5 ms | Turn 2, 0.2 ms | Turn 3, 0.2 ms | Turn 4, 5 ms |
|---|---|---|---|---|---|
| Idle | 8 items | 37.3 (0 of 40) | 28.1 (0 of 40) | 40.0 (0 of 40) | 40.6 (0 of 40) |
| Idle | 24 items | 80.0 (0 of 20) | 53.7 (0 of 20) | 50.9 (0 of 20) | 82.2 (0 of 20) |
| Idle | Copy of 24 items | 16.6 (0 of 20) | 7.3 (0 of 20) | 12.2 (0 of 20) | 16.3 (0 of 20) |
| Bursts by the clock | 8 items | 66.1 (0 of 96) | 124.5 (16 of 96) | 129.0 (8 of 100) | 59.0 (0 of 96) |
| Bursts by the clock | 24 items | 111.2 (2 of 44) | 109.9 (1 of 45) | 78.5 (0 of 45) | 105.5 (1 of 44) |
| Bursts by the clock | Copy of 24 items | 42.1 (0 of 44) | 19.1 (0 of 45) | 12.8 (0 of 45) | 24.4 (0 of 44) |
| Permanently busy | 8 items | 154.2 (26 of 40) | 58.3 (0 of 40) | 67.2 (0 of 40) | 130.3 (18 of 40) |
| Permanently busy | 24 items | 186.5 (20 of 20) | 94.3 (0 of 20) | 92.2 (0 of 20) | 179.3 (20 of 20) |
| Permanently busy | Copy of 24 items | 85.7 (0 of 20) | 16.6 (0 of 20) | 14.1 (0 of 20) | 83.7 (0 of 20) |

- **The pushes do not all stay within 100 ms.**
  Beside the bursts pushes went over at both intervals; beside the permanently busy interpreter they did at 5 ms and none did at 0.2 ms.
- No single statement took over 100 ms.
- **Most burst rows say little:** hardly a push of them met a burst.
  Of the pushes of 8 items 3, 69, 68 and 6 ran beside one in the four turns, of the originals of 24 items 6, 7, 3 and 3.
  So only 8 items at 0.2 ms were really measured beside bursts, and the better figures of 8 items at 5 ms do not show that this interval is better there.
  The load was [corrected after this run](#how-the-bursts-are-built).
- With 8 items, 0.2 ms and a burst beside most pushes, two devices push into one scope and one waits for the other's scope head: up to 37.6 ms ([the proof](#the-proof)).
- One check of this run was red, the layout of two Markdown files; the tests of the change therefore did not run in it.

An earlier run, `tr-3f40ab42caaa` on 145d27cc, ended after 70 seconds at lint and types, before any push.

### After the scope head was taken later

Run `tr-6cac97bb2871` on 7e8ed977, on 2 cores: the four steps and [the scope head taken later](#the-scope-head-is-taken-later).
What left the run: [outbox-push/after-scope-head-2026-12-25.txt](outbox-push/after-scope-head-2026-12-25.txt).
Each cell is the slowest push in ms and how many of all took over 100 ms:

| Load | Push | Turn 1, 5 ms | Turn 2, 0.2 ms | Turn 3, 0.2 ms | Turn 4, 5 ms |
|---|---|---|---|---|---|
| Idle | 8 items | 32.9 (0 of 40) | 31.5 (0 of 40) | 34.3 (0 of 40) | 33.9 (0 of 40) |
| Idle | 24 items | 80.1 (0 of 20) | 49.7 (0 of 20) | 52.7 (0 of 20) | 84.6 (0 of 20) |
| Idle | Copy of 24 items | 14.2 (0 of 20) | 5.6 (0 of 20) | 12.1 (0 of 20) | 18.0 (0 of 20) |
| Bursts at a push | 8 items | 174.4 (72 of 100) | 133.3 (13 of 98) | 141.2 (14 of 98) | 172.8 (72 of 102) |
| Bursts at a push | 24 items | 235.9 (47 of 47) | 168.0 (25 of 45) | 170.3 (26 of 44) | 221.4 (44 of 44) |
| Bursts at a push | Copy of 24 items | 44.0 (0 of 47) | 13.9 (0 of 45) | 16.4 (0 of 44) | 52.0 (0 of 44) |
| Permanently busy | 8 items | 103.8 (2 of 40) | 48.3 (0 of 40) | 59.2 (0 of 40) | 109.4 (3 of 40) |
| Permanently busy | 24 items | 178.2 (20 of 20) | 83.1 (0 of 20) | 76.5 (0 of 20) | 165.8 (20 of 20) |
| Permanently busy | Copy of 24 items | 73.2 (0 of 20) | 24.0 (0 of 20) | 14.8 (0 of 20) | 65.9 (0 of 20) |

**These figures are no proof; the whole run was [repeated](#the-repeat-before-and-after-in-one-run).**
Other test runs of the same task ran at the same time, from about 05:33 to 05:39 and from about 05:55 to 06:05 UTC.
Only the endpoint's line carries a time (06:00:06 UTC).
The rest is calculated from the length of the steps, for the turns to about half a minute:

| Part of this run | UTC, calculated | Beside another run |
|---|---|---|
| Checks and the named tests, the two red ones too | 05:34 to 05:38:30 | Yes |
| Seeding, plans and the load alone | 05:38:30 to 05:44:30 | The first half minute |
| Turn 1 | 05:44:30 to 05:48:20 | No |
| Turn 2 | 05:48:20 to 05:52:10 | No |
| Turn 3 | 05:52:10 to 05:56 | The last minute, bursts with 24 items |
| Turn 4 | 05:56 to 05:59:45 | Yes, all of it |
| The endpoint alone | 06:00 | Yes |
| hub/billing and costs, hub/dates and events | 06:00 to 06:05:45 | Yes |
| The other five heavy test runs | 06:05:45 to 06:19 | No |

What the run showed:

- Beside the bursts pushes went over at both intervals; beside the permanently busy interpreter they did at 5 ms and none did at 0.2 ms.
- The endpoint measured alone took 106.8 ms, 78.0 ms of it in 41 statements; the run before had 92.4 ms.
- 64 statements took over 100 ms, none in the run before.
  The one whose text left the run is the read of the stream position with 169.1 ms, beside the bursts at 5 ms.
- With 8 items beside the permanently busy interpreter at 5 ms, 5 of 80 pushes went over, in the run before 44 of 80.
  That fits the later scope head, but it is one run each.
- The burst rows are not comparable with those of the run before, because the load was [corrected](#how-the-bursts-are-built) between them.
- Two burst turns of 8 items missed the load's own check: 18.0 % (turn 2) and 18.1 % (turn 4) of the windows were busy, and at most 18 % are allowed.
  The other six burst turns passed it, and pushes of both sizes went over in them, at 0.2 ms too.

**The waits for the scope head did not end.**
The insert had 33 waits of 5 ms and more, in the run before 103, but the longest took 125.5 ms, before 37.6 ms.
All 33 were for the row held by a push of the other device; `pg_locks` showed 24 of them with the transaction ID waited for.
In 56 % of 283 looks the holder stood between two statements, each time after the insert into `usage_daily`: PostgreSQL waited for the hub.
That fits the one wait of the holder's process that is left under the lock, between its last pipeline and its commit; beside a burst that one is long.
One insert took 134.4 ms without such a wait; why is not known.

**What this run does not show:** its packed report was cut off.
The times of the single pushes, the list of the 64 statements and the number of pushes that met a burst are lost.
The same holds for the result lines of the seven heavy test runs, so their rows are not entered.

**Tests of this run:** no test failed, but `test_push_start.py` and `test_ci_check.py` each had one error beside passed tests.
Five of the seven heavy test runs were red in the same way, with 1 to 4 errors; hub/dates and events and hub/devices were green.
The cause of these errors did not leave the run.
In two runs before, `tr-5489cae7542f` and `tr-f2fe6cace745`, such an error was a statement that sets up a pool connection, with 105.2 and 101.2 ms; that it is the same here is assumed.

### The repeat, before and after in one run

Run `tr-b93de4b2165f` on aaf23c28, 2026-12-25 from 09:24 to 10:46 UTC, on 2 cores with all 11,765,396 events.
The branch was measured first, then `develop` (81a742b6), with the same script and the same bursts.
No other test run of this task ran beside it; other tasks ran some, and whether they shared its machine is not known.
What left the run: [outbox-push/repeat-2026-12-25.txt](outbox-push/repeat-2026-12-25.txt).
Each cell is the slowest push in ms and how many of all took over 100 ms.

**After, the branch:**

| Load | Push | Turn 1, 5 ms | Turn 2, 0.2 ms | Turn 3, 0.2 ms | Turn 4, 5 ms |
|---|---|---|---|---|---|
| Idle | 8 items | 33.1 (0 of 40) | 25.5 (0 of 40) | 28.1 (0 of 40) | 25.8 (0 of 40) |
| Idle | 24 items | 68.4 (0 of 20) | 40.8 (0 of 20) | 44.4 (0 of 20) | 68.0 (0 of 20) |
| Bursts at a push | 8 items | 170.1 (65 of 92) | 147.0 (14 of 86) | 134.6 (11 of 92) | 168.2 (74 of 92) |
| Bursts at a push | 24 items | 224.6 (40 of 40) | 139.5 (12 of 41) | 162.8 (11 of 41) | 207.6 (42 of 42) |
| Permanently busy | 8 items | 102.1 (1 of 40) | 52.4 (0 of 40) | 42.8 (0 of 40) | 110.9 (1 of 40) |
| Permanently busy | 24 items | 141.7 (20 of 20) | 79.7 (0 of 20) | 79.4 (0 of 20) | 152.3 (20 of 20) |

**Before, `develop`:**

| Load | Push | Turn 1, 5 ms | Turn 2, 0.2 ms | Turn 3, 0.2 ms | Turn 4, 5 ms |
|---|---|---|---|---|---|
| Idle | 8 items | 32.4 (0 of 40) | 32.6 (0 of 40) | 27.3 (0 of 40) | 36.1 (0 of 40) |
| Idle | 24 items | 75.1 (0 of 20) | 59.8 (0 of 20) | 57.0 (0 of 20) | 80.8 (0 of 20) |
| Bursts at a push | 8 items | 184.7 (85 of 90) | 175.4 (49 of 84) | 186.1 (48 of 88) | 196.5 (84 of 94) |
| Bursts at a push | 24 items | 227.0 (42 of 42) | 212.1 (40 of 40) | 198.6 (43 of 43) | 246.8 (41 of 41) |
| Permanently busy | 8 items | 128.9 (21 of 40) | 59.5 (0 of 40) | 69.9 (0 of 40) | 184.5 (33 of 40) |
| Permanently busy | 24 items | 166.2 (20 of 20) | 102.1 (2 of 20) | 101.2 (1 of 20) | 180.3 (20 of 20) |

All 16 burst turns were valid, with 13.0 to 14.9 % of the windows busy.
Of 8 items 73 to 87 pushes of a turn met a burst, of 24 items every push did.

- **Not every push stays within 100 ms.**
  Beside the bursts pushes go over at both intervals; beside the permanently busy interpreter they do at 5 ms, and at 0.2 ms none does after the repair.
- **The repair alone helps, but is not enough.**
  Beside the bursts at 5 ms 139 of 184 pushes of 8 items still go over, before 169 of 184, and with 24 items all do.
- **The interval of 0.2 ms alone is not enough either:** on `develop` 97 of 172 pushes of 8 items go over beside the bursts, and all with 24.
- **Both together are the best of the four, and still not enough:** 25 of 178 pushes of 8 items and 23 of 82 of 24 items go over beside the bursts.
- **0.2 ms against 5 ms, on the branch:** better in every turn beside the bursts and beside the permanently busy interpreter.
  Idle it is better with 24 items; with 8 items the turns overlap (25.5 and 28.1 against 33.1 and 25.8 ms).
- **What holds the interpreter here is the load itself:** three threads of 30 to 44 ms each, by construction.
  Which function does it in production is not measured.

**The scope head:** its insert had 31 waits of 5 ms and more, before the repair 179; the longest took 129.6 ms, before 159.8 ms.
One insert took 127.2 ms without such a wait, on `develop` one took 145.3 ms, so that is not an effect of the repair; its cause is not shown.

**Statements over 100 ms:** 65 on the branch, 77 on `develop`.
This makes both measurements red.

**Tests of this run:** the checks and all 15 named test files were green, `test_push_start.py` and `test_ci_check.py` too.
Of the seven heavy test runs hub/dates and events and hub/usage were green, five were red with 8 errors.
No assertion of a test failed: each error is the check after a test that a statement of the hub took over 100 ms.

| Test | Statement (ms) | Garbage collector inside it (ms) |
|---|---|---|
| `billing/test_credit.py`, exhausted organizations | 108.5 | 107.6 |
| `costs/test_costs_read.py`, who reads the costs | 107.1, a `COMMIT` | 0 |
| `costs/test_value_read.py`, more than a thousand tasks | 166.4, an insert of the test's tasks | 0 |
| `device/test_enroll.py`, platform enrollment | 100.4 and 100.6 | 99.8 in the first |
| `device/test_state.py`, limits section | 117.8 | 116.6 |
| `model_credentials/test_store.py`, write out of form | 102.4 | 100.8 |
| `outbox/test_runtime_batch.py`, rows one by one, M5 | 138.0 | 86.3 |
| `subscriptions/test_org_program_manage.py`, older runner | 103.5, the pool's reset | 0 |

- Five of the eight are one pause of the garbage collector in the test process, in four of them nearly the whole statement.
- **Whether `develop` has these errors too is not proven.**
  The red tests were to run alone three times on both, but each of the six repetitions reached its limit of 150 seconds.
  Only hub/billing and costs had time to run whole on `develop`, and it was green there.

**Lost, because the output of a run is cut:** the endpoint's own figure, the time of every single push, the texts of the statements over 100 ms and the statements of the lock's holders.
The endpoint's step was green, which does not say that it stayed within 100 ms.

### The last run: the served hub, the endpoint and the heavy test runs

Run `tr-a38782310ece` on dc562f27, 2026-12-25 from 18:22 UTC, on 2 cores, with #2708 and #2769 in it.
What left the run: [outbox-push/last-run-2026-12-25.txt](outbox-push/last-run-2026-12-25.txt).

**Pull and push on the hub as it serves**, with the full repair, [by the plan fixed before](#the-served-hub-pull-and-push-at-both-intervals).
Each cell is the slowest request in ms by the hub's own time and how many of all took over 100 ms:

| Load | Route | Turn 1, 5 ms | Turn 2, 0.2 ms | Turn 3, 0.2 ms | Turn 4, 5 ms |
|---|---|---|---|---|---|
| Without a burst | Pull | 69.3 (0 of 192) | 68.9 (0 of 192) | 68.3 (0 of 192) | 66.4 (0 of 192) |
| Without a burst | Push | 32.7 (0 of 192) | 32.2 (0 of 192) | 34.7 (0 of 192) | 31.5 (0 of 192) |
| Bursts by the clock | Pull | 215.4 (57 of 864) | 147.9 (74 of 864) | 157.8 (75 of 864) | 207.2 (55 of 864) |
| Bursts by the clock | Push | 163.9 (23 of 864) | 127.3 (14 of 864) | 143.9 (17 of 864) | 151.7 (23 of 864) |

- All four turns were valid (13.9, 14.5, 14.1 and 13.9 % of the windows busy), so none was repeated.
- **Neither route stays within 100 ms beside the bursts, at either interval.**
- **0.2 ms is worse for the number of slow pulls:** 149 of 1,728 go over, at 5 ms 112 of 1,728.
  Its slowest pull is faster: 157.8 against 215.4 ms.
- **0.2 ms is better for the pushes in both:** 31 against 46 of 1,728 go over, the slowest takes 143.9 against 163.9 ms.
- The hub's CPU time is nearly the same (27.7 s against 27.3 and 27.4 s in 90 s), with about 1.7 times the voluntary context switches.
- At 5 ms 12 statements took over 100 ms, at 0.2 ms none.
  Six of the 12 left the run: two of the push (101.9 and 119.9 ms), three resets of a pool connection (113.8 to 116.0 ms) and one read for the notifications (102.5 ms).
- The client's slowest times are up to 49 ms longer than the hub's own (turn 4, push), so a request can also wait before the hub counts it.
- These pushes are not comparable with those of [the repeat](#the-repeat-before-and-after-in-one-run): small tables, another client, and there a burst began with most pushes.

**The endpoint's own figure is 110.9 ms**, 83.9 ms of it in 41 statements, so over the bound.
[It does not measure the full repair](#what-the-row-of-the-endpoint-measures).

**The seven touched heavy test runs are all green**, also the five that were red in the repeat.
Two things changed since then, #2769 and [the place of the database](#where-the-databases-lay); which of them ended the errors without a pause of the collector is not measured.

**One check was red in this run:** `test_ci_plan.py` missed the measured seconds of the three new test files in `tests/platform/shard_seconds/`.
Run `tr-fe8e9456f8ad` on 4ae336c0 measured them alone: `test_heads_last.py` 30.4 s, `test_push_end.py` 8.8 s and `test_push_start.py` 3.2 s.
With these entries `test_ci_plan.py` was green in the same run.
No repeat of this run was made.

## Where the time goes

From the slowest original of each case in run 2 (ms):

| | 8 items, idle | 8 items, busy | 24 items, idle | 24 items, busy |
|---|---|---|---|---|
| The push | 38.4 | 186.5 | 91.1 | 214.2 |
| Its 46 statements, as the hub waited for them | 30.5 | 153.8 | 81.6 | 192.5 |
| Of these, the statements of 5 ms and more | 2 with 14.4 | 14 with 135.6 | 6 with 62.7 | 14 with 171.7 |
| PostgreSQL's own time, at most | 17.6 | 41.0 | 8.4 | 10.0 |
| The same without the scope heads' `INSERT` | 6.5 | 10.1 | 8.3 | 9.9 |
| Spent outside PostgreSQL's planning and execution, at least | 8.8 | 114.3 | 72.2 | 175.0 |

- "At most" adds PostgreSQL's largest time of each statement in the whole case.
  "At least" adds, for each statement, the hub's time beyond that largest one.
  Both leave out the commits, whose flush PostgreSQL does not report, and the two statements of the first column without a figure.
- The sums come from the rounded lines of the report, so they can differ from its first row by 0.2 ms.

What this shows:

- **The database is not what is slow beside the busy interpreter.**
  Of the 153.8 and 192.5 ms, at least 114.3 and 175.0 ms passed outside PostgreSQL's planning and execution.
- **The assumption of run 1 holds: the extra time is the hub's wait after a statement.**
  Of the 28 statements of 5 ms and more, 16 took between 8.6 and 10.2 ms where PostgreSQL needed at most 1.5 ms: about one turn of the busy thread (8.5 ms).
  The same happens to statements that do next to nothing: `SAVEPOINT` took 14.3 ms, and a `COMMIT` after reads only, which flushes nothing, 10.1 and 10.2 ms.
  That the hub waits for the interpreter, and not for a core or the transport, is read from these lengths, not measured by itself.
- **The core the busy thread takes costs PostgreSQL little while it executes.**
  Without the scope heads its own time grows from at most 6.5 to 10.1 ms with 8 items and from 8.3 to 9.9 ms with 24.
  What a missing core delays before PostgreSQL begins a statement is not in its figures and stays unseparated.
- **One statement really waits in PostgreSQL: the `INSERT` of the scope heads**, 20.1 ms in the slowest push of 8 items, at most 30.9 ms in PostgreSQL itself.
  Two devices push into the same scope there; with one device it takes at most 0.07 ms.
  So it most likely waits for the row the other push holds until its commit, and that push is slow for the reason above (assumed, the wait's kind is not recorded).
- **The idle case of 24 items has the same cause.**
  Six statements before the first write take 62.7 of its 91.1 ms, though PostgreSQL needs at most 2.3 ms for them.
  In that time the copy arrives and is checked in the same process, the test client works there too, and the collector pauses for 9.8 ms; the shares are not separated.

## The repair

Built in four steps, each a commit of its own, and measured [above](#after-the-four-steps); the scope head was moved after that.
The savings are the measured times of what each step removes in the two slowest pushes of run 2; that they are really saved is assumed, because a later statement can meet the wait instead.

| Step as built | 8 items, busy | 24 items, busy |
|---|---|---|
| Step 1: the six statements of the `session` frame leave the request: the notification worker runs them after the answer | up to 29.7 | up to 40.9 |
| Step 2: seven writes of the end of a push (receipts, counters, hours, days, tokens) go out in one pipeline | up to 34.0 | up to 10.1 |
| Step 3: the lock of the stream position and the three reads after it go out in one pipeline and are waited for once | up to 9.3 | up to 45.2 |
| Step 4: the sign-in's read has no `COMMIT` of its own | up to 10.2 | up to 0.1 |
| All four | up to 83.2 | up to 96.3 |
| What these two pushes would then take, at least | 103.3 | 117.9 |

- **By this estimate the four steps are not enough beside the busy thread.**
  About 30 of the 46 waits stay (counted in the code; the next run counts them), and each can cost a turn of that thread.
- Items, receipts and stream position stay in one transaction, committed before the push is answered.
- The stream row stays the first lock of a push, and the reads behind it take none.
- A value the database refuses still rejects its item alone: the push is rolled back and runs once more, item by item.
  Since #3627 it runs again with half of its new items instead, until the item at fault is alone ([HUB-10](../decisions/HUB-10.md), decision 7).
- Step 4 changes the sign-in of every device route.
  The nonce does not rest on that `COMMIT`: it is recorded after the signature check in a transaction of its own.

### What is left

- **The cause itself.**
  Fewer round trips mean fewer waits; what one wait costs beside a busy thread stays the same.
  Which function runs in production's bursts is not known; [outbox-push/interpreter-holders.md](outbox-push/interpreter-holders.md) lists the candidates from the code and what would name it.
  Since #2708 the hub that serves has a switch interval of 0.2 ms, as the guest and the runner (ADR-414), instead of 5 ms.
- **Eight savepoint commands**, 1.5 ms in the slowest push of 8 items and 34.8 ms in that of 24.
  psycopg's own savepoint waits at its begin and at its end also inside a pipeline, so a pipeline around it saves nothing.
- **Two writes of a `metrics` item**: the answer of the first decides which work VMs count, and a later item of the same push reads the rows of the second.
- **The reads of each `usage` item**, about two per item; they could be read once per push.
- **The scope head.**
  Its row stays locked until the commit, so that `scope_seq` has no gap and commits in its order.
  Two pushes into one scope therefore wait for each other; only a shorter time from that statement to the commit shortens the wait.
  Step 2 does that by six waits at most, and [taking it later](#the-scope-head-is-taken-later) by more.
  Pushes that take another shared lock keep the earlier order and the longer wait.
- **These changes and the switch interval of 0.2 ms together are not enough beside the bursts** ([the repeat](#the-repeat-before-and-after-in-one-run)).

### The scope head is taken later

Built after run `tr-92386ad4553b` had [proven](#the-proof) that the wait is the row lock of another push into the same scope; [measured above](#after-the-scope-head-was-taken-later).

**Before.**
The insert into `hub.scope_head` is number 22 of the 46 statements of run 2 (`_lock_heads` in `src/agent_hub/events/store.py`, called from `store_events` in `src/agent_hub/outbox/process.py`).
Its row was held during the 18 statements after it, up to the commit, number 40:

| Number | Statement |
|---|---|
| 23, 24 | The second look for events stored meanwhile, the insert of the events |
| 25, 26 | Two savepoints released |
| 27, 28 | Two reads of the platform's and the organization's log |
| 29, 30, 34, 36 | Savepoint and reads of the `usage` item |
| 31, 32, 33, 35 | Its counters, hour, day and tokens |
| 37, 38, 39 | Receipts with the stream position, the reserved capacity and its hours |
| 40 | The commit |

- In the slowest push of 8 items these 18 took 63.7 ms in the hub, but at most 6.3 ms in PostgreSQL, the flush of the commit not included.
  Another push into the scope waited for all of it.
- After step 2 of the repair twelve waits for the interpreter were left under the lock, counted in the code: ten statements, the pipeline and the commit.

**Why it was taken there.**

- The number: each event stores its `scope_seq`, and the locked row gives it.
- The order of the commits: readers go on from the last number they saw, so a lower one must never commit later.
  Only the lock held to the commit guarantees that.
- The second look for the same event under the lock.
- The order of the locks.

There is no hash chain per scope: the audit chain is one for the whole hub, and the events a runner sends most write no audit row of their own.
The key epoch does not need the row either; it is guarded by the lock of the organization's row, which stays where it is.

**The order of the locks** is organization rows, scope heads, the global audit lock, task rows, session rows.
It is written in `src/agent_hub/events/store.py`, in [HUB-06](../decisions/HUB-06.md) (11a) and, since #2562, in `src/agent_hub/sessions/taskstate.py`.
The device's stream row comes before all of them (`outbox/process.py`, rule 1); only pushes of the same device take it.

Since #3075 the order is another one: organization rows, the global audit lock, scope heads.
No transaction waits for the audit lock while it holds a scope head, because the audit lock is held by the writers of every scope.
The two ways below describe the order before #3075; the first of them is gone with it.

**As the very last statement it would make deadlocks possible**, in two ways:

- Behind the audit lock: such a push holds the audit lock and waits for the head, while `POST /v1/events` or the registration of an operation holds the head and waits for the audit lock.
- Behind the consumption rows (`cost_hour`): their key names no device, so a push of another device that took the head first can wait for the same row.

**What is built** is therefore the first statement of the last pipeline, not the last statement of all (`outbox/process.py`, rule 2a):

1. The checks of the events stay early, with the organization's row; they decide a refusal or a new sealing, as before.
2. The items run, without the head.
3. One pipeline sends the head together with the events, then the receipts, then the consumption rows.
4. The commit.

The order of the locks stayed the one of that time; since #3075 the audit rows of refused items come before the head in this pipeline.

It applies only to a push that takes no other shared lock before its end: events without an audit row of their own, `metrics`, `runtime` items that run no statement, and `usage` items that book no charge.
Every other push keeps the earlier order, because its items need the audit lock or write rows that others write under the head.
Since #3075 such a push is split where an event meets such an item: it runs in consecutive parts, each complete in one transaction, so no item whose handler may wait shares a transaction with the head (`outbox/process.py`, rule 2).
The consumption rows of step 3 still stand behind the head, so a push may wait there for another device's push that writes the same row.

**What must be true for the events:**

- They cannot be written before the head, because the number is part of the row and of its notification.
  Head and events become one statement, which computes both from the row it just raised.
- There is no second look in the pipeline.
  A push whose event was stored meanwhile fails at the unique ID, is rolled back and runs once more in the earlier order, as `RowsRefused` already does for a refused value.
- Nothing before the commit needs the stored event; the live frame does, and it is sent after the commit.

**What two pushes into one scope then wait for:** the statements of the other's last pipeline, at most 4.9 ms in PostgreSQL by the figures of run 2, two waits of its process for the interpreter in place of twelve, and the flush of its commit.
The wait does not disappear: beside the bursts it took up to 125.5 ms.

## Method

[outbox-push/measure_outbox_push.py](outbox-push/measure_outbox_push.py) with the rows of [outbox-push/outbox_push_seed.py](outbox-push/outbox_push_seed.py), measured at the largest number of events:

- The hub's own recording (`agent_hub.http.timing`): each request to the last body message of its answer, each statement with its begin and end under the request that owns it.
- So each push splits without a remainder into its statements and the gaps before, between and after them; the gaps are the hub's process.
- Also per push: its wait for a connection, its wait for a worker thread and the pauses of the garbage collector inside it.
- Beside the hub's time of a statement stands PostgreSQL's own largest time for that statement in the same case (`pg_stat_statements`, planning included; the flush of a commit is not in it).
  A statement that is slow in the hub and fast in PostgreSQL waited in the hub's process, for its transport or for PostgreSQL to begin, not for the work of the database.
- The served hub's pools (`open_served_pool`, 10 warmed connections for device calls) and its executor (`TimedExecutor`).
- The test client runs in the hub's process and shares its interpreter, as in `scripts/measure_response_time.py`.
- Since the repair the rounds run with the hub's real notification worker, so the frames a push leaves behind are built beside the next pushes, as in production.
  Their statements belong to the worker, not to a push.
- A statement sent in a pipeline shows only the time of its sending; the wait for all of them stands in its own line, `PIPELINE WAIT`.
- Every push is reported, slowest first; beside the bursts the slowest 40 in full and all others by their time alone, with the number of pushes that met a burst.

### How the wait for the scope head is proven

[outbox-push/outbox_push_waits.py](outbox-push/outbox_push_waits.py) lets PostgreSQL name every wait for a lock of 5 ms and more:

- For the measured turns it sets `log_lock_waits=on`, `deadlock_timeout=5ms` (1 s by default) and a log line that begins with the time and the backend; afterwards the server gets its former settings back.
  This changes only the log and when the check for a deadlock begins: no statement gets a lock sooner or later by it.
- The server's log then gives the waiting statement, the lock and its row, the backend that holds it and the length of the wait.
- From that line to the end of the wait, a process of its own asks `pg_stat_activity` for the holder's state, its current or last statement and the begin of its transaction, and `pg_locks` whether the holder has the transaction ID waited for.
- The hub's process notes which backend ran which device's push, so it is not guessed whether the holder is a push.
- Each insert of the scope heads of 5 ms and more is laid beside these waits: the report counts those with such a wait inside and names the longest without one.
- The report ends with this proof and the longest waits in full.

#### The proof

Run `tr-92386ad4553b`, all four turns; the waits stand in full length in [the report](outbox-push/after-four-steps-2026-12-25.txt):

- The insert of the scope heads had 103 waits of 5 ms and more, the longest 37.6 ms; no other statement had one.
- All 103 were for a `ShareLock` on the transaction that holds the row of `scope_head`, and in all 103 that transaction was a push of the other device into the same scope.
  In 86 of them `pg_locks` showed the holder with exactly the transaction ID waited for; for the other 17 no look caught it.
- Of 286 looks at the holder 81 % found it between two statements, so PostgreSQL had nothing to do and waited for the hub.
  Its last statement then was most often the insert into `usage_daily` (30 %), the read of `session_access` (13 %) or a savepoint command.
  In 7 % it was in its `COMMIT`.
- In the hub 140 of these inserts took 5 ms and more, and 90 of them hold such a wait; the longest without one took 18.4 ms.

So the wait is the row lock of the other push, and that push holds it mostly while it waits for the interpreter.

## Cases

Each case runs under three loads:

1. **Idle interpreter**, 20 rounds.
2. **Bursts as measured in production at night**, at least 20 rounds and at least 90 seconds (below).
   Before it the same pushes run for 20 seconds at the same pace on an idle interpreter; they are reported as well.
   The two runs before the repair did not have this load yet.
3. **Permanently busy interpreter, the hard limit**, 20 rounds: one thread computes 8.5 of every 10 ms by the clock and pauses for the rest.
   In the sum it is above production at night.
   The time it waits for the lock counts as well: beside the pushes it really computed only 41 to 71 % of the time (run `tr-1784e9018b98` of #2708).

| Case | Items of a push | Why |
|---|---|---|
| Two devices at once | 2 events, 4 `runtime`, 1 `metrics`, 1 `usage` | The push `scripts/measure_response_time.py` measures |
| One device and its copy | The same and 16 `runtime` items | The slowest before these runs: 205.8 ms beside a busy interpreter |

### The interpreter in production at night

Measured on the production hub on 2026-12-25 at 03:36 CET, read-only from `/proc`, under night load, on 8 cores; the figures as reported:

> 30 s: all 57 threads together 9.47 s of CPU, about 32 % of one core.
> Main thread (event loop) 2.08 s, the next threads 0.83, 0.64, 0.45 s, the rest at most 0.27 s each.
> 32 s in 615 windows of about 50 ms: in 90 windows (15 %) the threads together used more than 80 % of one core.
> The longest stretch in which a single thread took more than 60 % of a window was 44 ms; one pool thread returns with 30 to 44 ms about every 1.4 s.
> The main thread never appeared among them.

- At night no thread is busy permanently, so the permanently busy interpreter is harder than this load.
- Many threads compute at once in short bursts.
- Not shown: the load by day, and which function runs in a burst.

### One push in production with 219 statements

Seen on 2026-12-25 between 05:31 and 05:57 UTC: a push took 144.1 ms with 219 statements, 34.2 ms of it in them.

- **How many items it had is not recorded**, so this is counted from the code and assumes the mix of the measured push.
  Its 46 statements do not grow with `event` or `runtime` items: 8 and 24 items both ran 46.
  Each further `usage` item adds 8 statements before the repair, 9 when it names its model.
  If all 173 statements above the 46 came from `usage` items, they were about 19 to 22 more, so the push had about 27 to 30 items.
  Other kinds of items run other statements, so with them the number differs.
- **What the four steps make of it, under the same assumption:** the hub would wait about 105 to 120 times in place of 219.
  About 30 waits stay for the push itself, and 4 for each further `usage` item: two for its savepoint, two for its reads.
  Its writes go into the common pipeline.
- **The round trips are not what made this push slow.**
  The 219 statements took 0.16 ms each on average; 109.9 of the 144.1 ms passed in the hub's process outside them.
  In the measured pushes beside a busy interpreter most of the time was inside the statements.
  If the statements left out cost the same average, the four steps save about 16 to 18 ms of the 34.2 ms, and the work of the process for them, which is not measured.
  By this alone the push would stay over 100 ms.

### How the bursts are built

[outbox-push/outbox_push_bursts.py](outbox-push/outbox_push_bursts.py), all of it plain Python code that holds the interpreter lock:

- One thread computes 30 to 44 ms alone, about every 1.4 s.
- Three threads begin together and compute 30 to 44 ms each, about every 0.55 s (0.28 to 0.83 s).
  They take turns at the lock, so a group keeps the interpreter busy for about 90 to 132 ms.
- The lengths are CPU time of the thread, as `/proc` counts it; lengths and pauses come from a fixed seed.
- That three threads form a group is assumed; production's figures say several.
  Single bursts of 30 to 44 ms cannot give the 15 %: a window of 50 ms is over 80 % only while a burst covers 40 ms of it, so more than 20 such bursts a second would be needed.

The script checks the load itself:

- A process of its own reads the CPU time of every thread of the test process from `/proc` in windows of 50 ms, as production was read.
- First the load runs alone for 32 s.
  The run ends red when not 12 to 18 % of the windows are over 80 % of a core, when a burst is not 30 to 44 ms long, or when the single thread does not return every 1.3 to 1.5 s.
- Then the same is checked for the bursts and the pushes together; here, too, the run ends red when not 12 to 18 % of the windows are over 80 % of a core.
- Tried alone on a work VM with one core: 14.8 % of 608 windows, bursts of 30.0 to 44.0 ms, the single thread every 1.41 s, all threads 22 % of a core.
- Production's threads together used 32 % of a core.

**Corrected on 2026-12-25: the first form of this load was harder than production.**
It let the pushes follow each other without a pause, about 1,200 to 1,400 of 8 items in 32 seconds, and added them to bursts that filled the 15 % alone.
Production's 15 % already hold the hub's own work, its pushes included.
In run `tr-1784e9018b98` of #2708, which used that form, 34 to 47 % of the windows were over 80 % of a core with 8 items and 76 to 81 % with 24.
Since then:

- A round of pushes comes about every 1.8 s, and the report counts the pushes that met a burst.
  The share of pushes over 100 ms is therefore not the share in production.
- The groups come as much more seldom as the pushes fill windows themselves, so that both together fill about 15 %.
  The client's threads run in the same process and count as well.

**Corrected once more after run `tr-92386ad4553b`: at 5 ms, and with 24 items at both intervals, hardly a push met a burst.**
The round and its group both came by the clock, the round between 20 ms before and 110 ms after the group's begin.
The client runs in the hub's process, so a group held it up as well; most likely its push reached the hub only once the group was over (read from the counts above, not measured by itself).
Since then the group of a round waits until the round's first push has reached the hub, and begins 0 to 20 ms later.
That makes the burst rows harder than those of that run, at 5 ms above all; the two forms are not comparable.

**For the repeat after run `tr-6cac97bb2871`:**

- The bursts stay the same and meet the pushes the same way, now for the code before and after the repair in one run.
- Only the groups between the rounds come more seldom: they are laid out for 12.5 % of the windows in place of 15 %.
  Bursts and pushes lengthen each other, so all six turns of 8 items had 16.9 to 18.1 % and two of them missed the limit of 18 %.
- Each turn names its share of busy windows and how many of its pushes met a burst.
- A turn outside 12 to 18 % is marked `INVALID`, is not used and runs once more, whatever its pushes took.

**Why a push is slower beside a burst than beside the permanently busy interpreter:**

- A burst has three threads that want the lock, so after a round trip a push can wait for three turns in place of one.
- The threads of a burst compute a fixed CPU time without a pause; the busy thread pauses 1.5 ms after every 8.5 ms.
- In the sum the bursts compute less, but inside a burst they are the harder neighbour.

What stays unlike production:

- The hub and PostgreSQL share 2 cores here, 8 there.
  Python code of one process uses one core at a time on both, but here PostgreSQL has only the other one left.
- That three threads compute at once for 90 to 132 ms is assumed: production's figures give the share of the windows, not how many threads compute in one or how long such a stretch lasts.

### Small statements beside a computing thread

A load of its own, without a push, for one question: does the wait for the interpreter lock explain what production's hub counts per statement?

Read in production on 2026-12-25 at about 07:25 UTC, 8 cores, load 0.80; the figures as reported:

- Opening a connection to the database took 0.106 ms (median), at most 0.498 ms.
- In the database itself `SELECT 1` took 0.051 ms and a key read on `hub.usage_counter` 0.068 ms (medians), at most 3.165 ms in 100 reads.
- The hub's own count, `db_ms` divided by `statements`, for requests of at least 10 statements from 06:26 to 06:55 UTC:

| Route | Median (ms) | 90th percentile (ms) | 99th percentile (ms) |
|---|---|---|---|
| Task | 0.29 | 0.86 | 2.12 |
| Outbox | 0.30 | 0.86 | 2.62 |
| Device state | 0.80 | 1.16 | 2.02 |
| Events of a scope | 0.39 | 1.73 | 9.38 |
| Task of a device | 0.39 | 1.18 | 3.47 |
| Device pull | 2.36 | 3.07 | 4.58 |

[outbox-push/small_statements.py](outbox-push/small_statements.py) sends requests of 100 and of 10 key reads in turns, at chance moments, first alone, then beside one thread.
That thread computes a third of the time in pieces of 5 to 40 ms, from a fixed seed; the lengths are in the report.

- **The way of a statement is that of a served request:** uvicorn, the hub's middleware that times the request, a thread of the hub's executor, the served hub's pool with its timed connection and cursor.
- The route is the script's own, because no route of the hub runs many equal small reads and nothing else.
  It has no sign-in and no work between its reads.
- The client is a process of its own, so it does not hold the lock.
- The report gives each statement by itself and `db_ms` per statement of each request.
  Only the second can be laid beside production's figures, and it depends on the number of statements: one wait weighs more in a short request.
- Percentiles serve this comparison alone; the limit of 100 ms stays one for every single request.

**Tried by hand on a work VM with one core, no proof:**

| Interval, load, reads of a request | `db_ms` per statement: median / 90th / 99th / slowest (ms) |
|---|---|
| 5 ms, idle, 100 | 0.072 / 0.088 / 0.119 / 0.119 and 0.082 / 0.124 / 0.136 / 0.136 |
| 5 ms, computing, 100 | 0.026 / 0.173 / 0.270 / 0.335 and 0.027 / 0.190 / 0.301 / 0.368 |
| 0.2 ms, computing, 100 | 0.029 / 0.071 / 0.089 / 0.107 and 0.031 / 0.078 / 0.096 / 0.123 |
| 5 ms, computing, 10 | 0.031 / 0.497 / 0.935 / 0.988 and 0.030 / 0.492 / 0.936 / 0.974 |
| 0.2 ms, computing, 10 | 0.032 / 0.109 / 0.162 / 0.243 and 0.035 / 0.110 / 0.157 / 0.220 |

- **On one core this load does not give production's figures.**
  The slow end grows with the interval as expected: a statement that waited for the lock took about 5.7 ms at 5 ms and about 0.8 ms at 0.2 ms.
  The median does not move: it stays about a tenth of production's.
- A median of 0.3 ms needs a delay in more than half of the requests, and most requests here meet no piece.
- One core hides most of the waits: PostgreSQL usually answers before the computing thread gets the core back, so few of the statements beside a piece waited at all.
  On two cores the thread computes on while PostgreSQL answers, so it was measured there too.
- A statement took longer in the idle process than beside the computing thread.
  That the idle core has to wake up first is assumed; it would add to every statement of a quiet hub without any lock.

**Measured on 2 cores in run `tr-b93de4b2165f`:**

| Interval, load, reads of a request | `db_ms` per statement: median / 90th / 99th / slowest (ms) |
|---|---|
| 5 ms, idle, 100 | 0.066 / 0.154 / 0.287 / 0.287 and 0.069 / 0.175 / 0.261 / 0.261 |
| 0.2 ms, idle, 100 | 0.059 / 0.162 / 0.197 / 0.197 and 0.091 / 0.191 / 0.257 / 0.257 |
| 5 ms, computing, 100 | 0.039 / 0.208 / 0.407 / 0.417 and 0.063 / 0.258 / 0.435 / 0.442 |
| 0.2 ms, computing, 100 | 0.068 / 0.286 / 0.365 / 0.410 and 0.069 / 0.284 / 0.414 / 0.426 |
| 5 ms, computing, 10 | 0.043 / 0.359 / 2.631 / 2.990 and 0.065 / 0.470 / 2.247 / 2.450 |
| 0.2 ms, computing, 10 | 0.068 / 0.720 / 0.894 / 0.944 and 0.067 / 0.692 / 0.938 / 1.105 |

| Interval, load, reads of a request | A single statement: median / 90th / 99th / slowest (ms) |
|---|---|
| 5 ms, idle, 100 | 0.063 / 0.146 / 0.424 / 1.186 and 0.071 / 0.138 / 0.347 / 2.290 |
| 0.2 ms, idle, 100 | 0.059 / 0.127 / 0.404 / 1.041 and 0.089 / 0.205 / 0.403 / 1.716 |
| 5 ms, computing, 100 | 0.032 / 0.065 / 0.100 / 22.195 and 0.062 / 0.071 / 0.114 / 26.286 |
| 0.2 ms, computing, 100 | 0.064 / 0.111 / 1.187 / 3.358 and 0.063 / 0.099 / 1.214 / 3.037 |
| 5 ms, computing, 10 | 0.038 / 0.074 / 6.083 / 18.921 and 0.064 / 0.080 / 6.466 / 20.378 |
| 0.2 ms, computing, 10 | 0.068 / 0.747 / 1.554 / 2.418 and 0.067 / 0.710 / 1.480 / 2.890 |

- **The cause of production's figures is not proven by it.**
  At 5 ms only the slow end of the short requests fits production (99th percentile 2.2 to 2.6 ms).
  The median stays at 0.04 to 0.07 ms against 0.29 ms and more, and the 90th percentile at 0.47 ms or less against 0.86 ms and more.
- So the wait for one computing thread can explain production's slow requests, not what every statement costs there.
- At 0.2 ms the slowest waits are far shorter, but the 90th percentile of the short requests is higher (0.69 and 0.72 against 0.36 and 0.47 ms): more statements wait, each for less.
- No request took over 100 ms; the slowest took 46.3 ms, at both intervals.
- The idle requests of 10 reads were measured, but their lines did not leave the run.

### What the row of the endpoint measures

`POST /v1/device/outbox` has one row in [response-times.csv](response-times.csv); `scripts/measure_response_time.py` enters it from the last push of the timing test in `test_early_items.py`.
**It does not measure the full repair:**

- That test switches off [taking the scope heads last](#the-scope-head-is-taken-later), because it compares two earlier orders.
- Its last push runs beside a thread that is busy about 85 % of the time.
- The interpreter's switch interval is 5 ms there and the client shares the hub's process; the hub that serves runs at 0.2 ms (#2708).

### The served hub: pull and push at both intervals

[outbox-push/served_routes.py](outbox-push/served_routes.py) measures `GET /v1/device/pull` and `POST /v1/device/outbox` on the hub as it serves, with the full repair and the client in a process of its own.
It repeats the first measurement of #2708, which ran each interval once, 5 ms always first, beside another load.

Fixed on 2026-12-25, before the measuring run:

- **Turns:** 5, 0.2, 0.2 and 5 ms, each with a hub and a database of its own.
- **Requests of a turn:** 12 devices in 72 rounds, so 864 pulls and 864 pushes of 8 items; before them 16 rounds without a burst.
- **Pace:** a round every 1.25 s; all pulls of a round within 30 ms, its pushes spread over it.
- **Bursts:** [those above](#how-the-bursts-are-built), by the clock and from the same seed in every turn.
  A push does not start them: the client has its own interpreter, so a group cannot hold it up.
  The first turn's rounds without a burst decide how often the groups come, for all turns alike.
- **Valid** is a turn with 12 to 18 % of the windows of the hub's process over 80 % of a core.
  After all turns each invalid one is run once more; both are reported.
- **Counted:** every request by the hub's own time and by the client's, the CPU of the hub with and without the load, the waits for a connection.

Its tables are small, unlike production's.

The pace comes from a trial with one full turn at 5 and one at 0.2 ms.
Both were valid (15.3 and 15.7 % of the windows), each took under two minutes, and no round fell behind.
The trial ran on one core, once per interval, so its times are no evidence for the comparison and are not used.
The results are [above](#the-last-run-the-served-hub-the-endpoint-and-the-heavy-test-runs).

### Where the databases lay

A test VM has a small real disk (about 1.4 GB free) and a large encrypted volume under `/tmp`, on which an fsync was seen to stall for up to 89.8 ms under heavy writing (another run of the same task).

| Run | Data | Write-ahead log |
|---|---|---|
| The runs with all 11,765,396 events | The volume under `/tmp` | The volume under `/tmp` |
| `tr-a38782310ece` | The volume under `/tmp` | The real disk |

- For the first row the place is concluded, not recorded: a database of 12.7 GB does not fit on the real disk, and the script took the volume with more room.
- So a `COMMIT` or a full table write in those runs can hold a stall of that volume.
  Whether one of their slow requests does is not known; the branch and `develop` were measured on the same volume.
- In the last run the real disk had at least 1,599 MB free, the volume under `/tmp` 16,392 MB.

## Volume

Production's row counts, read on 2026-12-25 at 01:38 CET.
They are planner estimates (`reltuples`), not exact counts:

| Table | Rows |
|---|---|
| `hub.event` | 11,765,396 (31 GB) |
| `hub.session` | 42,192 |
| `hub.usage_counter` | 39,710 |
| `hub.session_access` | 22,550 |
| `hub.task` | 3,004 |
| `hub.reservation_counter` | 475,742 |
| `hub.cost_hour` | 617,333 |
| `hub.token_usage` | 242,185 |
| `hub.usage_daily` | 31 |
| `hub.outbox_receipt` | 72,325 |
| `hub.request_nonce` | 22,522 |
| `hub.metric_sample` | 404,161 |
| `hub.metric_latest` | 29,593 |
| `hub.market_price` | never analysed, 48 kB in total, so very few |

- The largest single scope holds about 99.5 % of the events by production's statistics (`pg_stats`), so about 11.7 million.
  The scene gives this scope to the measured workgroup.
- Every table but `hub.event` is seeded with exactly these counts; `hub.market_price` keeps the rows of the migrations.
- All events are seeded where the disk holds them, as in both runs above; else `BENCH_EVENT` lowers their number.
  The report prints the number used.

How the scene differs from production:

- Fewer events where the disk does not hold all; each session that has events has as many as production has on average (278), so fewer sessions have some.
- The sealed text and the header of the seeded events are minimal: about 0.75 kB an event with its indexes, against about 2.6 kB in production (31 GB over all rows; assumed to include the indexes).
- So more of the table fits into memory than in production; what a read from the disk costs there is not shown.
- The kinds of the events, the 100 devices, the 60 further scopes and the times of all rows are assumed.
- The measured session has no row in `hub.session_access`, as in the test the route's figure comes from.
- The tables of devices, organizations and rights hold the few rows of the test's scene.

## Plans of the statements on `hub.event`

Because fewer events may be seeded than production has, [outbox-push/outbox_push_plans.py](outbox-push/outbox_push_plans.py) shows for every statement of a push that reads or writes `hub.event` which plan it gets, seeded and at full size, side by side.

1. **Run at three sizes** - a quarter, a half and all of the seeded events, `VACUUM (ANALYZE)` after each.
   Each statement runs under `EXPLAIN (ANALYZE, BUFFERS)` with its real parameters, on the push's own connection and in its transaction, and is undone before the push goes on.
   These pushes are not part of the measured ones.
2. **Estimated for the full size** - the same statement under `EXPLAIN` with the statistics raised to 11,765,396 rows: `reltuples` of the table and its indexes and the distinct sessions in `pg_statistic`, in a transaction that is rolled back.
   The share of the largest scope needs no change, it is seeded as in production.
3. **Without parameter values** - `EXPLAIN (GENERIC_PLAN)` at both sizes, because PostgreSQL may use that plan for a statement the hub has prepared.
4. **The distance to the next plan** - the cost of the cheapest plan without an index, for a read.

What this proves:

- The plan each statement really had at three sizes, and how its cost and its pages grow between them.
- That the planner keeps the plan when it expects production's number of rows.

What it does not prove:

- Step 2 is an approximation.
  PostgreSQL takes the pages of a table and the height of its indexes from the files, not from the catalog, so both stay those of the seeded size.
  The table is then priced too small, which favours a scan of the whole table; an index plan that wins all the same wins at full size as well.
  An index can be one level higher at full size, one more page per lookup; the report prints the levels at each seeded size.
- Between two indexes of the table the choice rests on estimates alone, because neither the pages nor the levels are those of the full size.
- Production's own statistics of the other columns are not copied, so a plan that depends on them can differ there.
- A plan says which pages are read, not whether they lie in memory.

## Run it

Start PostgreSQL 16 with `shared_preload_libraries=pg_stat_statements` and `pg_stat_statements.track_planning=on`, then copy the five files and run `measure_outbox_push.py`.
Its copy must be named `test_*.py`: `tests/platform/timing_guard.py` stops a run whose tests marked `timing` lie in another file.

```bash
cp docs/platform/measurements/outbox-push/outbox_push_*.py tests/platform/hub/outbox/
cp docs/platform/measurements/outbox-push/measure_outbox_push.py tests/platform/hub/outbox/test_measure_outbox_push.py
python -m pytest -c tests/platform/pytest.ini --confcutdir=tests/platform --import-mode=importlib \
  -p no:cacheprovider -n 0 -s -m timing tests/platform/hub/outbox/test_measure_outbox_push.py
```

`BENCH_ROUNDS` sets the rounds, `BENCH_BURST_SECONDS` the seconds beside the bursts, `BENCH_REPEATS` how many invalid turns run once more, `BENCH_OUT` the file of the report and `BENCH_<TABLE>` the rows of a table.
`BENCH_PG_LOG` names the log of that PostgreSQL on the same machine; without it the waits stay unproven, and the report says so.

**Two switch intervals in one run:** `BENCH_SWITCH_MS=5,0.2` sets the interpreter's switch interval to 5 ms, runs every case under every load, and does the same at 0.2 ms, on the same rows.
An interval may stand there twice, as in `5,0.2,0.2,5`; before each turn come a checkpoint and three rounds that are not measured, of which the slowest push is named.
Without it the interval stays the one the process has.
That is not the interval of `agent-hub serve`: the script starts the hub's app inside the test process, not by that command, so an interval set there has to be named here.
The report names the interval it ran at.

`python docs/platform/measurements/outbox-push/outbox_push_bursts.py` runs the load of the bursts alone and checks it, without the hub and without a database.

`python docs/platform/measurements/outbox-push/small_statements.py report.txt` runs the small statements in about two minutes.
It needs `AGENT_HUB_TEST_POSTGRES` alone, makes a database of its own and drops it; `BENCH_SWITCH_MS` names the intervals, without it `5,0.2,0.2,5`.

`python docs/platform/measurements/outbox-push/served_routes.py` measures both routes on the served hub in about eight minutes, each repeated turn two more.
It needs `AGENT_HUB_TEST_POSTGRES` and the free port 8788, and ends with 1 when a turn is invalid again or no time was left to repeat it; `--out` keeps every request.

The measurement above ends red when a statement of the hub took longer than 100 ms (`statement_budget.py`); the report is written before that.
Its last lines hold a summary, every such statement with its time, load and owner, why the run is red, and the proof of the waits.
