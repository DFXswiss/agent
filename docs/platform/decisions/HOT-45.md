# HOT-45 – Decisions

Work VMs stopped answering during test runs, and test runs ended without a result.
Owner's rule (2026-12-01): "wir
haben genug speicher und rechenkapazität, es gibt keine knappheit, wenn es irgendwo zu überlastungen kommt dann ist es
ein bug" - every overload is a bug, and no limit may make work wait while the host has room.

1. **Finding (measured 2026-12-01).**
   - Operations of the workgroup since 12:00 UTC: 64 `test.run`; 3 ended `failed`/`timeout` after 18, 40 and 61
     minutes (two of them at the same second, 15:56:28 - the restart reconciliation of `executing` operations), and 4
     were still `executing`.
     The reasons inside the succeeded ones (`error`, `cancelled`) are not readable from the
     operation list.
   - A standard work VM of this task waited in the capacity queue at **position 7** (15:56:50 → running 15:58:03), the
     next one again at position 7 (16:05:34 → 16:06:30); the first one disappeared at about 16:05 while a load test
     ran in it, its files with it.
     Device metrics (`free_vm_slots`, `free_mem_bytes`, the VMs' `cpu_ratio`) carried no
     values in this period, so the queue's cause cannot be read from the monitoring.
   - Inside a standard work VM (4 vCPUs) with 16 busy processes (4 per vCPU: pytest-xdist workers with their
     PostgreSQL servers) the control path did not answer within the tool budget: `workvm_output` and `workvm_status`
     timed out for minutes, PSI `cpu some avg10` rose to 69-86 %.
     With the test processes at nice 10 the guest part of
     a runner call (`sudo workvm-job list`: sudo, `python3 -I`, one `systemctl` per job) took 41 ms (median, p90 50 ms,
     max 51 ms over 20 calls) at load 3.2 - while the tool calls of the same moment still took more than 13 s beyond
     their `wait_seconds`, and the hub's own reads (`list_tasks`, `list_audit`, `list_workgroup_operations`) timed out
     as well.
     The remaining latency is outside the VM.
   - `make platform-test` ran `-n 4` on a 4-vCPU VM: one xdist worker per vCPU plus a PostgreSQL server per worker.
   - Code: one poll of `test.run` without an answer within 15 s (`POLL_SECONDS + 10`) ended the run `error`
     (`vm_lost`) and deleted the VM - with it the output, since the log was read from the VM only afterwards.
     Every
     `workvm-job wait` called `systemctl is-active` every 100 ms while it waited (one process per 0.1 s per call).
     Nothing in the VM gave the control channel (sshd over vsock, the job helper) priority over the jobs.
     The daemon
     counted its slots from the RAM (`accounts.slot_count`) although only `workvm install` creates the accounts: a
     device installed with fewer accounts failed its boundary check for every missing one instead of using those it
     has.
     No alarm existed for a VM that stops answering.
2. **The control channel keeps priority (image).**
   `sshd-vsock@.service` and Lima's guest agent run in
   `workvm-control.slice` (CPU/IO weight 1000, nice -5, OOM score -900); every job runs in `workvm-jobs.slice`
   (weight 10) with nice 10, best-effort I/O priority 7 and OOM score 500, and the slice is capped at vCPU − 1
   (`CPUQuota`, runtime property at the first job start).
   Jobs get `PYTEST_XDIST_AUTO_NUM_WORKERS` = vCPU − 1 unless
   the session sets it.
   `wait` reads the state file while it waits and asks systemd once.
   The job keeps the whole VM
   when nothing else runs - weights and the cap only matter under contention, so nothing waits for nothing.
3. **Worker = vCPU − 1 (repository).**
   `PLATFORM_TEST_WORKERS` defaults to the cores − 1 (at least 1) instead of 4.
4. **A test run never ends without a result.**
   Every poll mirrors the new output to the host (`testrun.Spool`, at most
   1 MiB per poll, the last `decisions.log_max_mib` kept); the log is stored from the mirror (`Capturer.spooled`), from the VM
   only when the mirror is incomplete and from the mirror again when the VM cannot deliver.
   A poll without an answer
   (30 s) does not end the run; the runner asks again and gives up only after 15 minutes without any answer, with the
   contract's reason `vm_lost` ("the VM stopped answering"; log line `runner.testrun unresponsive`) and the mirrored
   output as tail and log.
   A job whose end was reported keeps its result when the rest of its output does not come
   over.
   No contract change: the reasons of `test.run` stay the closed set of `contracts/ops/objects.json`.
5. **Slots follow what is installed.**
   The daemon offers the slot accounts that exist (from `wvm00` on, up to the RAM's
   number) and logs `runner.workvm slots_short installed= possible=` when the installation has fewer; `workvm install`
   adds the missing accounts (as before).
   The accounts are isolation units; the admission (RAM, CPU, disk) decides how
   many VMs run.
   The queue keeps its bound (`decisions.queue.workvm_s`, then `timeout`, retryable) - no request stays
   pending without end.
6. **Alarm after 2 minutes.**
   The daemon task `workvm_health` (its own task, every 30 s) asks every running work VM's
   job helper; test runs report their polls.
   Two minutes of silence raise the alarm once per silence: log line
   `runner.alert workvm_unresponsive`, audit `runner.alert` `{alert: "workvm_unresponsive", value: seconds}` with
   target the work VM, gauge `agent_runner_workvm_unresponsive` and the Grafana rule
   `agent-runner-workvm-unresponsive` (critical, no `for`: the runner counts the two minutes).
   The teardown of a silent VM no longer asks it for its
   open runs (recorded `lost`), so a release does not wait for calls that time out.
7. **Open, outside this change.**
   The latency of the path hub → runner → `limactl shell` measured in point 1 (13 s and
   more per call while the VM itself answered in 41 ms, hub reads timing out) is not explained by the VMs; the runner
   host and the hub need their own measurement (runner log `runner.workvm start_phases`, `lima_failed` with "host
   agent process has exited: signal: killed" / "did not start up in 5s").
   The new gauge and the alarm make a silent
   VM visible; they do not speed up the host path.
