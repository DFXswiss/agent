# HOT-55: memory of the guest services (measurement, 2026-12-01/02)

## Observation in operation

All session VMs of one runner device (8 GiB each) at 21:53 UTC: `agent-guest-control` and `agent-guest-api` together
needed about 50 MB in a fresh VM and up to 1.87 GiB after a few hours with many sessions (999 + 871 MB at 14
sessions, 93 and 27 threads).
VMs with 4 to 6 sessions still held 560 to 870 MB (control) and 400 to 630 MB (api)
after 6 to 12 hours.
The size followed the number of sessions and requests a VM had seen, not its running time, and
it did not go down when sessions ended.

## Reproduction

A load harness (`docs/platform/measurements/hot-55/`, a one-off measurement tool, not product code; `run.sh <label>
<seconds> [src]` runs it, `ab.sh` ran runs 3 and 4, `wakeups.sh` the wake-up measurement below) ran the real
processes of the guest (`ControlService` of `agent_guest.control`, `agent_guest.server.main`) on Ubuntu 24.04 with
Python 3.12.3 (the golden image's) in a work VM (4 vCPU, 8 GiB):

- sessions with churn: up to 14 at once, each living 2 to 10 minutes, each with a checkout of 1500 text files
  (about 33 MB) watched by the real capture (workspace scanner and transcript follower), a transcript that grows
  by assistant texts and tool results of 5 to 200 KB, and edits in the workspace;
- per session, through the real API process: model requests through the gateway (bodies growing to 3 MB, streamed
  answers of a local upstream), `PreToolUse` and `PostToolUse` hooks with tool responses of 5 KB to 2 MB, and `Write`
  hooks with file hints;
- the runner's side on the control socket: journal long polls with acknowledgements, `GET /v1/metrics` every 15 s;
- every 10 s the resident size (`VmRSS`) and threads of both processes.

Runs 3 and 4 lowered the sessions to 2 after 8 minutes; run 2 ran both processes under `tracemalloc` and wrote the
largest live allocations at the end of each phase.

## What grows (measured)

**Run 1 (develop, 14 sessions, 12 minutes, 36 sessions started):** control 66 MB at the start, 305 MB after 10 s
with 14 sessions, then 370 to 412 MB; api between 55 and 156 MB, 60 / 25 threads.

**Run 2 (develop under `tracemalloc`, 14 sessions, then 2):** the live Python objects (`tracemalloc` current) against
the resident size:

| | live objects, 14 sessions | of which | live objects, 2 sessions | resident, 2 sessions |
|---|---|---|---|---|
| control | 258 MB | **235 MB file contents of the workspace scanner** (`scanner.read_file` kept in `WorkspaceScanner._texts`) | 45 MB (34 MB scanner contents of 2 sessions) | 621 MB* |
| api | 23 MB (peak 50 MB) | 13 MB request bodies in flight | 9 MB | 420 MB* |

\* includes the bookkeeping of `tracemalloc` itself; runs 3 and 4 measure without it.

Two causes, both measured:

1. **The scanner's text cache had no total.**
   Each session's scanner kept up to 16 MiB of the file contents it read
   (to diff the next change): 14 sessions = 224 MiB, filled at once by the baseline of a checkout.
   It was given back
   only when the scanner was dropped.
2. **Freed memory never went back to the kernel.**
   After the sessions ended, the control process held 45 MB of
   objects but stayed resident at its high-water mark; the api process holds almost nothing between requests (9 to
   23 MB) and still stayed at hundreds of MB.
   Both processes run a thread per connection, per handler and per
   session watcher; glibc gives every allocating thread its own arena (up to 8 per CPU) and keeps what is freed in it.
   The peaks come from large bodies (model requests up to 32 MiB and hook bodies up to 16 MiB are parsed whole, in
   up to 32 threads at once) and from the scanner reading files in 1 MiB chunks.

Not the cause (checked): journal records (SQLite on disk, pruned), pending calls, session state of ended sessions
(a few hundred bytes each), hook summaries (per active session), threads that never end (the counts follow the
sessions: control 21 threads at 2 sessions, 55 to 64 at 14; api 1 to 28, back to 1 to 5 when idle).

## Fix and A/B measurement

- `scanner.py`: one budget for all scanners of the process (`TEXT_CACHE_BUDGET`, 32 MiB), each session at most an
  equal share of it and at most 4 MiB (`TEXT_CACHE_TOTAL`); a scanner whose capture ends gives its share back
  (`release`).
  A file beyond its session's share is reported without a patch on its next change, as a file beyond
  `TEXT_CACHE_FILE` always was.
  *Status 2026-12-12:* the text cache is removed: a `session.file` carries no patch any
  more, so the scanner keeps no file contents at all, only mtime, size and digest (ADR-025 addendum, ADR-057).
- `memory.py`: `malloc_trim(0)` every 60 s in both processes; the units set `MALLOC_ARENA_MAX=2`.
- `routing.parse_json`: model bodies above 1 MiB are parsed at most two at a time; hook bodies never wait for that
  gate (their decision is due within the hook timeout).

**Runs 3 and 4 (without `tracemalloc`, same load, 14 sessions for 8 minutes, then 2 for 7 minutes).**
Ranges and
sums are taken from the samples listed below; "together" is the largest sum of both processes in one sample:

| | develop: 14 sessions | develop: 2 sessions | fix: 14 sessions | fix: 2 sessions |
|---|---|---|---|---|
| control (MB) | 285 - 412 | 371 - 372 (stays) | 77 - 99 | 63 - 64 |
| api (MB) | 24 - 106 | 97 - 117 (stays) | 25 - 63 | 39 |
| together (MB) | 513 | 489 | 157 | 103 |

Samples of runs 3 and 4 (every 10 s, about every 100 s listed; `t` seconds, sessions active, MB resident):

| t | develop: sessions | control | api | fix: sessions | control | api |
|---|---|---|---|---|---|---|
| 0 | 14 | 285.3 | 23.8 | 14 | 77.2 | 24.7 |
| 100 | 14 | 314.8 | 54.8 | 14 | 93.1 | 63.4 |
| 200 | 14 | 356.7 | 83.4 | 14 | 96.9 | 50.3 |
| 301 | 14 | 366.2 | 80.1 | 14 | 89.9 | 44.7 |
| 401 | 14 | 407.9 | 105.5 | 14 | 99.3 | 39.3 |
| 451 | 14 | 411.9 | 81.3 | 14 | - | - |
| 552 | 2 | 371.3 | 114.5 | 2 | 63.2 | 39.0 |
| 652 | 2 | 371.6 | 97.4 | 2 | 63.5 | 39.0 |
| 893 | 2 | 371.6 | 117.2 | - | - | - |

The fix run ended at t = 652 s, when the platform removed the work VM; its phase with 2 sessions was flat from
t = 552 s on.
Model requests in the same time: develop 8663 in 893 s, fix 7555 in 652 s (the fix serves at least as
many requests).

## CPU of the control process (follow-up, 2026-12-02)

**Observation in operation:** `agent-guest-control` used about 1.6 cores in each VM with active sessions, 36 % of a
core in a VM with a single session.

**Measurement:** the real `ControlService` with the real capture, a session-manager watcher per session against a
real tmux session and the metrics collector every 15 s; 12 sessions that wait for a prompt (state `idle`, nothing
writes), each with a checkout of this repository (11 733 files) and a transcript of 200 records; work VM with 4 vCPU,
Python 3.12.3.
CPU of the process every 10 s for 180 s, 20 s after the start-up; a `py-spy` profile of 60 s in between.

| 12 idle sessions | develop | fix |
|---|---|---|
| CPU (cores, mean of 18 samples) | 1.143 (1.02 - 1.29) | 0.012 (0.010 - 0.014) |
| threads | 41 | 42 |
| profile samples in 60 s (50 per second and thread) | 9437 | 75 |

Where develop spends it (`py-spy`, leaf functions): 88.5 % in `WorkspaceScanner._walk_dir` and 2.9 % in `open_dir`
(the workspace scanner walks every file of every workspace every 5 s, also while the session waits), 2.1 % in
`TranscriptFollower._candidates` (every follower lists the transcript directory every 0.2 s), the rest in waits and
the watcher's `tmux has-session` every 2 s. In the fix the profile holds almost only waits (`Condition.wait`,
`select`) and the watcher's `tmux` call.

What grew with the number of sessions: the scanner's walk (per session, proportional to its file count) and the
follower's poll.
What grew with the running time: every acknowledgement of the journal updated with
`WHERE seq <= ? AND acked_at IS NULL`, which visits every retained record (24 hours of records) each time.

**Fix:**

- `control_routes/capture.py`: a session that waits for a prompt (`idle`) is scanned once after its turn ended and
  then not again until it works again; the agent's end makes the last pass as before, so nothing written in between
  is lost, it is reported at the next turn or at the end.
  A walk that takes t seconds makes the next pass wait at
  least `10 t` (`SCAN_SHARE`), so a large workspace takes at most a tenth of a core while the agent works.
- `transcript.py`: the follower polls every 0.2 s while the transcript grows or a record waits for its hook, and
  doubles its wait up to 2 s after 10 s without new data (`QUIET_POLL_SECONDS`, `ACTIVE_SECONDS`).
- `metrics.py`: the workspace size of a session with a running capture is the size its scanner's last walk found
  (`walked_bytes`) instead of a walk of its own every 60 s.
- `journal.py`: an acknowledgement updates only the records after the last acknowledged one; one at or behind it
  does nothing.

Still per session and not changed here: the session manager's watcher (status file every 0.25 s, `tmux has-session`
every 2 s, about 0.1 % of a core per session in the fix run).

## Wake-ups of the control process (second follow-up, 2026-12-02)

**Observation in operation** (`/proc` only, 6 s): in session VMs with 12 vCPUs and 16 or 17 open sessions (7 or 8
working) `agent-guest-control` made about 31 000 voluntary context switches per second with 1.6 cores and 117 to 362
threads; the VM had 68 000 context switches, 47 000 interrupts, 35 000 `IPI1` (function call interrupts between
vCPUs) and 12 000 `arch_timer` interrupts per second. 95 % of the VM's voluntary switches were the control process.

**Measurement** (`hot-55/wakeups.sh`, `measure.py`): the real `ControlService` with the real capture and the real
session manager's watcher (a tmux server of the harness with one `sleep` session per session), 16 sessions each with
a copy of this repository (11 753 files), 8 of them working (transcript lines with tool results of 5 to 200 KB every
0.5 to 1.5 s, an edit every third round, a `PreToolUse` and `PostToolUse` through the real API process every 2 s per
tool call, one to three calls per round), 8 waiting for a prompt; the runner's journal long poll with
acknowledgements and `GET /v1/metrics` every 15 s. Once every session ran and 60 s passed: 60 s of `/proc/stat`
(`ctxt`, `intr`, CPU shares), `/proc/interrupts` (`IPI*`, `arch_timer`), `voluntary_ctxt_switches` and
`utime + stime` of every thread of the process (grouped by the Python thread name; the harness's own threads, the
simulated agents, left out), and every hook decision of the window (`PreToolUse` through the API process and
`api.sock`).
Work VM with 4 vCPUs (aarch64), Python 3.12.3; the harness ran at `nice 10` and sets the switch interval
the way `control.main` does (`REPRO_SWITCH`).

| 16 sessions, 8 working, 60 s | develop | #394 | this change |
|---|---|---|---|
| voluntary context switches of the service | 54 382/s | 1 080/s | 533/s |
| CPU of the service | 1.169 cores | 0.230 cores | 0.200 cores |
| threads: scanner / transcript / watcher | 16 / 16 / 16 | 16 / 16 / 16 | 1 / 1 / 1 |
| VM `ctxt` / `intr` | 82 012 / 27 973 per s | 3 872 / 3 148 per s | 2 704 / 2 265 per s |
| VM `IPI1` / `arch_timer` | 22 441 / 4 009 per s | 1 647 / 1 406 per s | 1 164 / 1 032 per s |
| hook decisions in the window | 194 | 484 | 461 |
| hook decision median / p95 / longest | 390 / 582 / 904 ms | 3.4 / 5.8 / 24.6 ms | 3.9 / 8.3 / 34.7 ms |

(This change with the interpreter's default switch interval of 5 ms: 540 switches per second, 0.204 cores, hook
decisions 4.0 / 8.2 / 50.9 ms.) What is left is the scanner thread walking the workspaces of the 8 working sessions
(0.167 cores, 122 switches per second) and the connection threads of the three servers.
The runs were made before
the reviews of this change: since then the tmux listing is reused for half a check instead of a whole one (one tmux
call a second instead of one every two seconds), and the end of a run gets a thread of its own.

| 4 sessions, 1 working, 60 s | develop | #394 | this change |
|---|---|---|---|
| voluntary context switches of the service | 260/s | 118/s | 50/s |
| CPU of the service | 0.089 cores | 0.028 cores | 0.023 cores |

Where the wake-ups came from on develop: the 16 scanner threads made 44 906 of the 54 382 switches per second and
used 0.875 cores - CPU-bound walks of every workspace every 5 s that handed the interpreter lock (GIL) to each other
every 5 ms, each hand-over to another vCPU an `IPI1`; the transcript followers 3 375/s (a directory listing every
0.2 s each), the watchers 975/s (a status file every 0.25 s and `tmux has-session` every 2 s each), the connection
threads of the servers 4 719/s. #394 removed the walks of waiting sessions.
What was left was polling: 16 threads
each for scanner, follower and watcher, and the three servers' `serve_forever` looking twenty times a second.

**The change:**

- `ticker.py` (new): one thread runs the periodic jobs of all sessions; a job says when it wants to run again, and the
  thread sleeps until then, until a job is woken, or until a directory a job watches changes (inotify).
- `control_routes/capture.py`: the scans of all sessions are jobs of one scanner thread, the transcript followers jobs
  of one follower thread (a walk of seconds never delays a transcript line).
- `transcript.py`: the follower watches its project directory; a new line wakes it at once (at most every 0.2 s),
  between turns it looks every 30 s only; without inotify it polls as before.
- `sessions.py`, `tmux.py`: the watchers of all running agents are jobs of one thread, woken when a status file
  appears in the launch directory; one `tmux list-sessions` - at most once a second, a listing is reused for half a check - answers for all panes (a name it does not list
  is asked once more with `has-session`).
  The end of a run (stopping its unit, the capture's last read and scan) runs
  in a short thread of its own, so one slow end never holds up the watchers of the other sessions.
- `delivery.py`: a prompt queued while its session works looks every 50 ms at first and then every second at most.
- `control.py`: the servers look for a stop every 0.5 s instead of every 50 ms; the process runs with a switch
  interval of 1 ms. `apisock.py`: an `api.sock` line (a hook decision of up to 4 MiB) is parsed without the gate for
  large bodies, so it never waits for other parses (Review 2 of #394).
  Without the gate several lines can be parsed at
  once, but only one per connection and each at most `MAX_LINE` (4 MiB): the API process holds 8 pooled connections
  plus the calls in flight, which is the same bound the hook bodies of the API process have.

One step of a transcript follower that finds nothing new (`step_cost.py`, 2000 steps): 12 µs at 0.5 MB, 10 µs at 5 MB,
12 µs at 50 MB - it does not grow with the length of the transcript (only the first read does: 4, 18, 189 ms).

The 0.75 cores of the small VM in operation with only 174 switches per second fit one scanner that walks a large
workspace without pause on develop (one thread computing, hardly waiting); in the harness a session with 8 copies of
the checkout (94 000 files) walked for 0.104 cores on develop and 0.089 with this change, where `SCAN_SHARE` (#394)
caps the walks of one session at a tenth of the time.

**Binding the service to two vCPUs** (`taskset`, as `CPUAffinity=0 1` would): 16/8, 60 s.

| | #394 | #394 on 2 vCPUs | this change (5 ms) | this change (5 ms) on 2 vCPUs |
|---|---|---|---|---|
| VM `IPI1` | 1 647/s | 1 216/s | 1 211/s | 1 050/s |
| VM `ctxt` | 3 872/s | 3 440/s | 2 792/s | 2 587/s |
| CPU of the service | 0.230 | 0.215 | 0.204 | 0.194 |
| hook decision median / longest | 3.4 / 24.6 ms | 3.7 / 25.0 ms | 4.0 / 50.9 ms | 3.7 / 38.1 ms |

With this change the binding saves 161 `IPI1` per second (13 %) at the same throughput; the image does not take it
over: the gain is small next to the change itself, and a bound service would share its two vCPUs with the agents of
the VM instead of taking an idle one when a burst of hooks comes.

**Import of a checkout under the same load** (`import_cost.py`: `POST /v1/sessions/{id}/files/import` of this
repository, 11 762 regular files, into a waiting session after the window, as `github.checkout` does; the runner
side of the slow imports is HOT-52's):

| 16 sessions, 8 working | develop | #394 | this change, switch interval 5 ms | this change (1 ms) |
|---|---|---|---|---|
| import of 11 762 files (runs) | 206.8 s | 12.5 s | 5.8 / 2.2 / 4.0 s | 1.3 / 3.3 / 1.6 s |
| per file (median) | 17.6 ms | 1.07 ms | 0.34 ms | 0.13 ms |
| hook decisions during the import: longest | 4 814 ms | 22.1 ms | 15.3 / 5.0 / 26.2 ms | 8.7 / 16.8 / 12.6 ms |

No lock of the control process holds the import back: every file is a handful of system calls (`walk` of its parent
directories, create, `fchown`, `fchmod`, write, close), and after each call the import's thread needs the GIL again.
A thread that computes - on develop sixteen scanner threads, after #394 those of the working sessions, with this
change the one scanner thread - keeps it until the switch interval (5 ms) ends.
With 16 sessions that was 35 to 50 ms
per file in operation and 17.6 ms here.
How long the import takes depends on whether the scanner walks meanwhile, so
the runs vary; the median of three fell from 4.0 s to 1.6 s with a shorter interval.
The control process therefore
runs with a switch interval of 1 ms
(`control.SWITCH_SECONDS`): the same load cost no more CPU or switches (16/8: 533 against 540 per second, 0.200 against
0.204 cores) and the longest hook decision of the window fell from 50.9 to 34.7 ms.

## Tests that guard it

`tests/platform/guest/test_memory_bound.py`: the scanners of 30 sessions with 1.4 MiB each stay within the budget and
the Python heap does not grow over four rounds of sessions coming and going; 600 hook calls (after 100 for warm-up)
with bodies up to 1.5 MiB through the real API server and control process do not grow the heap by more than 1 MiB
(the measurement's own allocations, coverage and tracemalloc, are left out); 16 threads parsing 4 MiB bodies with
`MALLOC_ARENA_MAX=2` are back within 40 MiB of their start after the trim.
`tests/platform/guest/test_memory.py`
checks the budget's shares, the parse gate (hook bodies pass it) and the trimmer.
