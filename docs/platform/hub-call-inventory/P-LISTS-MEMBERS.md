# P-LISTS-MEMBERS

- The file takes the name of its pull request once there is one.
- Calls: `GET /v1/orgs/{org}/access` with `members` and `detail=false`, and `GET /v1/orgs/{org}/tasks/counts?people=1` with `members`.
- Measured: 2026-12-27 on a scratch PostgreSQL 16.16 of a work VM with 1 core that also ran the client, in the hub's process around the whole ASGI stack, 1,010 requests per cell, the start's heap frozen as the hub freezes it.
  No figure of a test VM yet.
- Access, 1,001 members and 3,000 accounts of other organizations (the volume of `test_access_timing.py`, 500 of the passkeys removed), ms:

| Request | Median | Slowest | Slowest statement | Over 100 ms |
|---|---|---|---|---|
| `members` (50) | 8.0 | 46.5 | 11.8 | 0 |
| `members` (50), `detail=false` | 5.8 | 24.3 | 7.4 | 0 |
| first page of 50, `detail=false` | 5.5 | 13.8 | 5.9 | 0 |
| next page of 50, `detail=false` | 5.3 | 18.7 | 8.1 | 0 |
| first page of 200, with the items | 16.9 | 86.0 | 26.4 | 0 |

- The page of `detail=false` holds at most 50 members: with 200, one request of 1,010 took 102.2 ms on the first page and one 104.4 ms on the next.
- The ask of the totals (`access_totals.request`) on a fresh row, 1,000 reads: before, each locked the row (96,288 bytes of write-ahead log in all, slowest read 26.5 ms); now 0 bytes, the row version unchanged, slowest read 4.3 ms.
  Two readers at once, 100 rounds from a stale row: renewed once per round, every answer with the right totals, slowest 16.4 ms.
  Two readers beside the job's count: 138 reads, 46 with the old and 92 with the new totals, none mixed, slowest 19.4 ms.
- Counts, 100,000 tasks of 1,000 people in one workgroup, ms:

| Request | Median | Slowest | Slowest statement | Over 100 ms |
|---|---|---|---|---|
| `people=1&members` (50) | 15.5 | 54.2 | 28.7 | 0 |
| `people=1&members&status=todo` | 11.2 | 73.2 | 13.3 | 0 |
| `people=1`, as before | 16.5 | 42.5 | 16.0 | 0 |
| `people=1&members` while the kept counts are built (`counting`) | 3.4 | 11.1 | 3.3 | 0 |

- An earlier run of 310 requests had one of 112.4 ms for `people=1&members&status=todo` while another process of the measurement took CPU time; the repeat above without it had none.
- `members` with `mine=1` read every task (V67) and took up to 121.6 ms, 4 of 1,010 over 100 ms; therefore `members` is refused with `assignee`, `topic`, `mine`, `query` and `group`.
