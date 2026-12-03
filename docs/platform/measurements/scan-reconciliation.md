# Workspace scan as a rare reconciliation: measurements (ADR-468)

## Production evidence (before)

A runner VM of a platform device on 2026-12-02 (guest 0.21.0, 37 sessions): `agent_guest.control` at 1.9 cores.
`py-spy record -d 30 -r 100` (9 556 samples): 52.9 % inclusive in the scanner's walk (`_scan_loop` → `Capture.scan` →
`scanner._scan` → `_walk` → `_walk_dir`; self time 37.1 % in `sorted(os.listdir(fd))`, 20.7 % in `os.stat`), about
80 % of the process's CPU in system time, more than 30 000 context switches per second. The VM held 88 workspace
trees with 736 829 walked entries (median 5 909, at most 31 550). Every running session had the tools `Read`, `Glob`,
`Grep`, `Edit`, `Write` and `WebSearch` only, so every workspace change arrived through PostToolUse or a platform
import; the 5 s walks found nothing.

That guest still had one scanner thread per session; develop already runs the walks of all sessions on one thread
(HOT-55). The comparison below is develop against this change.

## Setup

A work VM (Ubuntu 24.04, 4 vCPUs, 8 GiB, Python 3.12.3). `cpu.sh` (this directory) runs the real `ControlService`
with the real capture through the HOT-55 harness (`../hot-55/control_proc.py`): 16 concurrent sessions, each with a
copy of a real checkout as its workspace (this repository at develop `8e64cd79`, 15 836 entries per workspace,
253 376 in all), all `working` for the whole run (a transcript that grows every 0.5 to 1.5 s, an edit of a file every
third round and a new file every tenth, written directly, without a hint). After all sessions started and 30 s more,
utime and stime of the process are read from `/proc/<pid>/stat` over the window, the context switches of all its
threads from `/proc/<pid>/task/*/status`; then `py-spy record -d 30 -r 100 -f raw` (without `--locals`).

This is the synthetic measurement in a work VM with 16 sessions, not a production runner VM with 37.

## Results

| Run | Window | user | sys | cores | switches/s | threads |
|---|---|---|---|---|---|---|
| develop `8e64cd79` (walk every 5 s, stretched to 10× its CPU time) | 60 s | 13.29 s | 5.69 s | 0.316 | 329 | 24 |
| this change, between two reconciliations | 60 s | 1.11 s | 0.39 s | 0.025 | 79 | 25 |
| this change, one reconciliation of every session inside the window | 330 s | 7.24 s | 2.76 s | 0.030 | 86 | 25 |

The process uses about 90 % less CPU (0.316 → 0.030 cores including the reconciliations). In the develop profile
44.0 % of the samples are inside `Capture._scan_pass` and 38.8 % inside `WorkspaceScanner._walk_dir`; in both
profiles of this change no sample is inside `_walk_dir` (the 30 s profile follows the window, between
reconciliations). The one thread more is the hint thread (`agent-guest-hints`).

Reproduce: `bash cpu.sh <label> <src dir> <checkout dir>` as root; `REPRO_ACTIVE`, `WARM`, `MEASURE` and `PROFILE` set the
number of sessions and the seconds.
