# HOT-60 – Decisions

Jobs in work VMs ended from outside without the session stopping them: a Vitest run ended after 75 s with `state:
killed` and no message, a second run started with `nohup` broke off with exit code 1, `workvm_exec` answered "The
work VM did not answer in time" without a job, and test runs of other tasks broke off after release 43.
The class:
the end of a job (of `workvm_exec`, of a test run, of a detached process) must depend on nothing but the job, and
every other end must say why.

1. **Finding (reproduced 2026-12-02 in a work VM of the current work image, built 2026-11-25).**
   - **The job does not depend on the connection or the login session.**
     Every job is a system unit of its own
     (`workvm-job-ID.service`).
     Ending every session of the slot account (`loginctl terminate-user`), stopping its
     user manager (`user@UID.service`), stopping every `sshd-vsock@` connection (what a restart of the runner does),
     restarting `systemd-logind` and `daemon-reload`/`daemon-reexec` left a foreground job and a `nohup` job running
     (heartbeat file every 0.5 s).
     The `Stopping user@….service` lines of the journal are the runner's SSH sessions
     ending; they end no job.
   - **Automatic package updates restarted the jobs.**
     The image keeps `apt-daily.timer`, `apt-daily-upgrade.timer`,
     `unattended-upgrades` and `needrestart` from the Ubuntu base image, and its last run from the day of the build.
     With `Persistent=true` every clone catches the missed run up soon after it starts: in the reproducing VM
     `apt-daily-upgrade` ran 7 minutes after the start and upgraded about 50 packages (libc6, python3.12, perl, the
     kernel, ...).
     After each package, `needrestart` restarted every service whose processes used an upgraded library -
     30 times, `systemd-logind` 28 times - and with them the units of jobs:
     `systemctl restart containerd.service ... systemd-journald.service ... workvm-job-j-….service`
     (`/var/log/unattended-upgrades/unattended-upgrades-dpkg.log`).
     A restart of a running job's unit sends SIGTERM to
     its supervisor: the job ends `killed` (exit 143) without a word, and the unit starts again, so the command runs a
     second time.
     A finished job that left a background process (`nohup ... &`) is started again by every later
     restart: its command ran again every 10 s while the first run's processes went on, and its state was overwritten.
     The same in a test run of another task (01:39-01:47 MEZ): the log held `Could not get lock
     /var/lib/dpkg/lock-frontend ... held by process ... (unattended-upgr)`, pytest broke off with "Session
     terminated, killing shell... ...killed." (the SIGTERM of the restarted unit reaching the command's process
     group), and the run reported 1,660 ms for about eight minutes: the restarted supervisor wrote a new state file
     with a new `started_at`, so the duration counted only the second run.
   - **A job that ended normally was answered `killed`.**
     `state_of` read `running` from the state file and then asked
     `systemctl is-active`; a job whose supervisor wrote `exited` and left between the two was answered `killed` with
     exit code `null` (reproduced: `sleep 25; tail ...` answered `killed` after 25.0 s, its state file `exited 0`).
     A single failed `systemctl` call did the same to a running job.
     The image's helper (before HOT-45) asked
     every 100 ms while it waited; HOT-45's helper asks once per answer - the race remains.
     `test.run` maps such an
     answer to `cancelled` (reason `cancelled`): a run nobody cancelled.
   - **HOT-45 never reached the VMs.**
     The work image is built by hand (`agent-runner workvm image build`); the image
     in use predates HOT-45, so its job helper has no `workvm-jobs.slice`, no priority and the 100 ms `systemctl`
     loop.
     Nothing compared the image with the runner (point 4).
   - **`workvm_exec` "did not answer in time" without a job.**
     The guest waits `wait_seconds` + 5 s, at most 33 s. The
     runner first mirrors the workspace, then starts the job.
     The first mirror of a large workspace (11,693 files)
     after an implicit VM start, and a mirror with `wait_seconds: 0` (5 s), outlasted that budget: the guest answered
     `timeout`, `workvm_status` showed no job - and the runner started the command afterwards all the same
     (reproduced twice: the job appeared 15 s after the timeout).
     A repetition runs the command twice.
     In another
     task the first command of every fresh work VM timed out for about two minutes while the workspace's
     ~11,700 files were copied in.
   - **A restart of the runner** keeps the VMs of sessions and their jobs (HOT-42); the runner forgets which jobs it
     had started, so their final `workvm.run` event is not written - their result stays readable with
     `workvm_output`.
     Test runs end `error` with reason `restart` and their log (ADR-087 section 5; unchanged).
2. **No automatic package update (both images).**
   The work image and the golden image stop and **mask**
   `apt-daily.timer`, `apt-daily-upgrade.timer`, `apt-daily.service`, `apt-daily-upgrade.service` and
   `unattended-upgrades.service`, set `APT::Periodic` to 0 and remove `unattended-upgrades` and `needrestart`
   (the golden image removed both packages before; it now masks the units as well).
   Should a session install
   `needrestart` again, `/etc/needrestart/conf.d/90-workvm.conf` keeps it away from jobs, the control channel and
   the platform browser.
   In `images/workvm/provision.sh` this is one block of its own (`log "no automatic package
   updates (HOT-60)"`, before the packages) and one line that runs the check after the job helper's self-test, so it
   merges with other changes of that file (HOT-61).
   `images/no-auto-updates-check.sh` checks the **built** image at the
   smoke step of both builds
   (work image `SMOKE_SCRIPT`, from `/usr/local/sbin/no-auto-updates-check` where the provisioning installs it, since
   the work image's reboot before the smoke step empties `/tmp` with the bundle; golden step `updates`); a unit that is not masked or absent, an installed package or
   `APT::Periodic` asking for updates fails the build.
3. **A job ends by itself, by `workvm_kill`, by its time limit - or says why.**
   - Its unit refuses a manual stop and so a restart (`RefuseManualStop=yes`); `workvm_kill` signals the process
     group as before, a shutdown still stops it.
     A start cannot be refused (systemd-run's own start would be, checked
     in a work VM), so the supervisor runs a job once (file `supervised`): a second start of its unit runs nothing
     and leaves state file and output alone, so `started_at` and the duration stay those of the job.
   - The answers decide from the state file and the supervisor's PID with its start time (`/proc/PID/stat`), recorded
     in the state file - no `systemctl` call for a job of this helper.
     A `running` state whose supervisor is gone is
     read once more (the supervisor writes its final state before it exits) and only then recorded `killed` with
     reason `supervisor_lost`, once.
     A waiting `wait` sees a vanished supervisor at once.
   - Every end that is not the job's own gets `reason` in the state file and one last line of output
     `[workvm-job] ...`: `kill`, `timeout`, `stopped` (SIGTERM to the supervisor: `systemctl kill`, a shutdown),
     `out_of_memory` (`oom_kill` of the job's cgroup rose; also for an exit code the command chose after losing a
     worker), `signal`, `supervisor_lost`, `not_started`.
     The unit runs with `OOMPolicy=continue`: with systemd's
     default `stop`, an OOM kill of one worker stopped the unit, the supervisor got SIGTERM and the job ended
     `stopped` (Review 2, reproduced under systemd 255); now the command goes on and decides, and a later
     `systemctl kill` or shutdown is still `stopped`.
     The note of `out_of_memory` says only what the kernel did, since
     the command may have ended by itself.
     The line reaches the session, `workvm_output`, the
     `workvm.run` event and the test run's tail and log without a contract change (the answers' schemas are closed and
     older guests validate them).
   - The supervisor survives a SIGHUP (a handler that does nothing, not `SIG_IGN`, which the command would inherit
     through exec and then ignore `workvm_kill` with `HUP`) and lowers its own OOM score to -900; the command keeps
     the unit's 500.
4. **An outdated work image is noticed and rebuilt (class).**
   Confirmed in operation (2026-12-02, 02:20 MEZ):
   `runner.workvm_image` knew only the image of 2026-11-25; a fresh VM had the helper of that day and no
   `workvm-jobs.slice`, `workvm-control.slice` or `workvm-vnc`.
   Four commits had changed the image since (HOT-45 #374,
   the VNC helper #276, ...).
   The release rebuilds the golden (`install.root.ensure_golden`), never the work image.
   - **The image carries its state:** its name is `wimg-<yyyymmdd>-<source tag>`, the source tag the first 12 hex
     digits of SHA-256 over `images/workvm.yaml`, everything below `images/workvm/`, `images/no-auto-updates-check.sh`
     and the pins of `images/versions.json` the provisioning reads (`node`, `node_tarball_url`,
     `node_tarball_sha256`) - the rule of the golden's cache tag (`workvm.image.source_tag`).
     What only the golden is
     made of (`images/golden.yaml`, `images/provision/`, other pins) changes nothing.
     No migration: the name is
     already stored; an image before HOT-60 (random suffix) or a `--name` build has no tag and counts as outdated.
   - **It is reported:** the daemon compares the newest `ready` image with the tag of its own `images/` at its start
     (`reconcile`) and with every look at the slots: log line `runner.alert workvm_image_outdated image=...
     image_tag=... source_tag=...` once per image, gauge `agent_runner_workvm_image_outdated`; `agent-runner doctor`
     warns `workvm_image outdated` (or `no_image`); `workvm image list` prints `runner.workvm.image.source tag=...
     ready=... state=current|outdated|missing enabled=yes|no`.
     The VMs keep using the old image until a new one is
     `ready`.
   - **The update path builds it:** the root maintenance (`install.root.maintain`, every run and after every update)
     runs `ensure_work_image` next to `ensure_golden`: on a device with work VMs it builds the work image as the owner
     when the ready one is not `current` (`built`, `build_failed`; `off` without work VMs) and returns `work_image`.
   - The helper keeps `HELPER_VERSION` (2) and `workvm-job version`; the work image's smoke step checks it, so an image
     with the source tag of a stand also has that stand's helper.
   - **The earlier findings against this cause.**
     The outdated image explains only part: its helper polled
     `systemctl` every 100 ms (more false `killed` answers) and ran jobs without priority (the control channel starved
     under load, so more "did not answer in time").
     Independent of the image's age and still present in a freshly
     built image of develop: automatic package updates with `needrestart` restarting job units (a fresh build only
     postpones the first catch-up run by a day), the race of `state_of` (2 of 40 normal ends also with the HOT-45
     helper), the mirror that outlasts the guest's budget and the `from_vm` return path.
     To be reproduced again with the
     rebuilt image once it is in operation.
5. **`workvm_exec` answers in time and says whether to repeat.**
   The mirror before the command is waited for only
   within the guest's budget.
   When it takes longer, the call answers `unavailable` ("the command was not started.
   Call workvm_exec again") in time and starts nothing; the mirror goes on in the background, so the repetition finds
   it done or joins it (`push` runs the mirrors of a VM and session one after the other).
   For a call the runner does
   not answer at all, the guest's `timeout` now says: do not repeat yet, look with `workvm_status` whether the command
   started, repeat only when it did not (a text of the guest, no contract change: no change file of ADR-491).
6. **`workvm_sync from_vm` times out by the size of the target directory (finding, not changed here).**
   Another task
   (2026-12-02, 01:19 and 01:20 MEZ) brought one new file back into a workspace directory of 7,380 files: twice
   `timeout`, the workspace unchanged; a small new directory came back at once.
   The return path copies the whole
   target directory four times, whatever changed:
   - `workvm-job pack ROOT` (`images/workvm/files/usr/local/sbin/workvm-job`, `pack`) packs every file of
     `/workspace/ROOT` - after a `to_vm` mirror the VM holds all 7,380 - and the runner reads it into a tar
     (`WorkVms._sync`, `src/agent_runner/workvm/manager.py`, `pack`, `SYNC_TIMEOUT` 600 s);
   - the guest exports the whole directory again, without `known` (`_export(env, session, root, workspace,
     missing_ok=True)` in `_sync`), unlike `to_vm`, which sends only changed files (FIX-02);
   - `sync.merge_from_vm` writes the whole merged directory as one tar (`src/agent_runner/workvm/sync.py`);
   - `_import` gives it to the guest with `replace=True`, which installs the directory as a whole
     (`src/agent_guest/files.py`, module docstring: `replace=true` swaps the directory, `replace=false` needs it
     absent or empty).
     `workvm_sync` has no `wait_seconds`; the guest waits at most 33 s (`MAX_WAIT_SECONDS`,
     `src/agent_guest/mcp_tools/_forward/__init__.py`).
     The runner does not stop the call when the guest gives up
     (`Calls._answer`, `src/agent_runner/workvm/journal.py`): it goes on and answers a pending call nobody waits for -
     a failure on the way (each of the four steps is bound by `MAX_BYTES` 512 MiB and `MAX_ENTRIES`; a directory of
     screenshot baselines can pass that) is never seen, and a successful import lands after the session looked.
     A
     repetition runs a second `from_vm` of the same directory at the same time (no lock for `from_vm`; `push` has
     one), both importing with `replace=true`.
     Fix (a change of its own: it needs a new guest import mode, so a guest version and contract change): (1) `pack`
     with the last mirror manifest (`runner.workvm_mirror`) on stdin packs only files whose SHA-256 differs and lists
     the rest; (2) the workspace export with `known`, as `to_vm`; (3) a guest import that writes the changed files and
     deletes the named ones below the directory instead of swapping it, then updates the mirror manifest so the next
     `to_vm` does not send them back; (4) `from_vm` under the mirror lock of the VM and session, waited for within the
     guest's budget like `workvm_exec`'s mirror here (answer in time that it goes on, the next call joins it).
     Until then: bring back a small directory (`path` of the new files only), not a large tree.
     A second case (2026-12-02, 06:06-06:08 MEZ): 32 PNG files (1.05 MB; 24 changed, 8 new) into a directory of 7,380
     files: `from_vm` of the directory timed out and nothing arrived; `from_vm` of one file as `path` answered
     `unavailable` "did not answer as expected" twice; the same 32 files as a small directory came back at once (03:04).
     The file path fails in the helper: `pack ROOT` opens ROOT as a directory (`open_root` -> `SyncError("root not a
     directory")`, exit 2), the runner reads `workvm_sync_failed` and answers `unavailable`; and a file could not be
     imported either, the guest import always installs a directory.
     Expected and part of the change of its own above:
     only what differs crosses (7,380 files in seconds), a single file is a valid `path` in both directions, and a
     `from_vm` that outlasts the call answers in time what has arrived so far and goes on.
     It lands in the follow-up of
     this pull request (a guest and contract change), not here.
     The nesting the same task saw on the way there
     (`baselines-new/baselines-new`) is point 7, fixed here.
7. **Two defects found by other tasks (HOT-59, 2026-12-02).**
   - **Self-test jobs in the image.**
     Even the image rebuilt at 02:25 MEZ carried two `killed` jobs of its own build
     (`echo selftest-$((6*7)); sleep 30`): `workvm-job selftest` (run by the provisioning and again by the smoke step)
     killed its probe and left its directory, so every VM of the image listed them in `workvm_status`.
     Now the
     self-test waits for the probe's recorded end and removes its directory, and the smoke step checks that a VM of
     the image knows no job (`workvm-job list` = `[]`).
   - **`workvm_sync to_vm` with `path` nested the files twice.**
     The runner wrote the push tar with `path` as the
     prefix of every name and had the helper apply it below `/workspace/<path>` (`apply ROOT`): the files landed in
     `/workspace/<path>/<path>/...` while the answer counted them as transferred (`WorkVms._mirror`,
     `src/agent_runner/workvm/manager.py`; the same in `Macs.push`, `src/agent_runner/mac/manager.py`).
     The names are
     now relative to ROOT (prefix empty); the manager tests check the applied root and the member names.
     A `path`
     mirrored before this fix left its doubled copy in the VM; a later `to_vm` of the whole workspace does not remove
     it (it is outside the mirror manifest of that path).
     Reproduced live (05:15 MEZ, a runner without this fix):
     `workvm_sync to_vm path=repos/dfxswiss/agent/src/agent_runner/workvm` produced
     `.../src/agent_runner/workvm/repos/dfxswiss/agent/src/agent_runner/workvm/...` in the VM.
8. **A subagent released the task VM (HOT-58, 2026-12-02 03:24-03:27 MEZ).**
   Two review subagents requested
   `workvm.release` at 03:24:20 and 03:25:24; the task VM went with the main session's running test, a new one
   started at 03:27, and the second reviewer got `released: false`.
   `WorkVms.release` released the scope `task` by
   default for every session, a subagent included, whatever ran in it.
   The answers fit this and not the reload of the
   runner at 03:21: a restart keeps the VMs of sessions (HOT-42), and had it taken the VM the first release would have
   found none either; the second `false` is the VM the first release had already deleted.
   The results of the other
   task's operations and the runner log are not readable from here, so this rests on the code and those answers.
   The fix is not in this change: pull request #604 (task 01a24053) carries it - a subagent's release reaches only
   its own VM, and the task VM stays while another session holds it (a call in progress, which includes a mirror of
   `workvm_exec` that outlasts its call, point 5; a start in flight; a job of another session), checked under the VM's
   lock and answered `in_use`.
   An earlier state of this change had a simpler guard of its own (`SUBAGENT_RELEASE`,
   `IN_USE`, checked without the lock); it was taken out so that the same thing is not built twice.
9. **The mirror in the first minutes of a VM, and a mirror that deleted everything (measured 2026-12-02, 05:10-05:19
   MEZ in a fresh work VM, 12,092 files).**
   - The VM answered at once, yet its first `workvm-job apply` arrived at 05:13:32, about two minutes after the first
     call; three calls timed out meanwhile and none reached the VM.
     The time goes before the VM, in the full guest
     export of a fresh VM (no `known`) and its checks on the runner.
     With this change the call says so in time and
     the mirror goes on (point 5); making the first export faster belongs to the follow-up of point 6.
     Every call that
     timed out started its command later all the same (four jobs, the old runner) - point 4, observed again.
   - The `apply .` of 05:16:36 deleted every mirrored file (7,965 left, all made in the VM: `__pycache__`, `egg-info`);
     a command that started at once found its sources missing; the next mirror (05:18:39) wrote them again.
     The
     runner deletes what the last mirror had and the new export does not list (`sync.plan_push`).
     At that minute a
     `github.merge_base` of this task rewrote the repository directory of the workspace: the export ran while the
     directory was being replaced and listed almost nothing.
     Any platform operation that rewrites the workspace
     (checkout, merge, from_vm import) during a mirror can do this.
     Found on the way and fixed: a path the guest
     **skipped** (`unreadable`: another owner or a read error; a link; a directory too deep) was deleted in the VM as
     if gone; now it keeps its entry and is never deleted (`plan_push`).
     A guard against a workspace rewritten during
     an export belongs to the follow-up as well.
10. **Review of `1e826d0` (passed; run tr-b221de67c820).**
    Fixed after it: the supervisor installs its signal
    handlers before the command starts and forwards a SIGTERM that came meanwhile, and a `kill` that came before the
    `running` state (no process group yet) is kept with its signal in the file `kill` and sent by the supervisor; the
    mirror of `workvm_exec` counts as a call in progress of its VM until it ends (no idle stop under it; with #604 no
    release of the task VM either), and a repetition during it joins it instead of queueing another full export; the
    guest's timeout text speaks of
    jobs only for `workvm_exec`.
    Left open, minor: a rebuild of a source tag already built the same day fails with
    `workvm_image_exists`, and a failing work image build is retried by every maintenance run without backoff; a file
    the workspace replaced by a symlink keeps its old copy in the VM (`plan_push` keeps skipped paths).
    The release no longer fails on the first of these when the ready image is the one of its sources (16.).
11. **Review 1 of `c33aa8c` (rejected; run tr-e3be3566298f), both findings fixed.**
    A repetition of `workvm_exec`
    that joined the running mirror then started a full export of its own, and when every export outlasted the budget
    the command never started; now the repetition starts its command on the mirror it joined, or on one that ended
    after its call answered (at most `UNCLAIMED_SECONDS`, 300 s, old) - a file changed in between follows with the
    next mirror.
    `kill` could lose its signal when it read `running` without a process group just before the
    supervisor named the group and looked for the kill file; now `kill` writes the file first and reads the state
    again, so one of the two sends it.
    (`test_sampling_goes_on_without_hub_textfile_or_lima` fails on develop as well,
    not only as root.)
12. **Review 2 of `c42937d` (rejected; run tr-cc6bfe8152c9), findings fixed.**
    The ended mirror served any later
    `workvm_exec` for 300 s, so another command could run on files older than the session's edits: now only a
    repetition (the same command of the same session) joins a running mirror or takes an ended one (at most 120 s),
    any other command gets a mirror of its own, and `MIRRORING` and spec 13 say that the repetition runs on the
    workspace as it was at the first call.
    The kill request is written through a temporary name (the supervisor never
    reads it empty and sends SIGTERM for KILL).
    Tests for the join path, the expiry and another command; the release
    refusal named a mirror in progress (that guard went to #604, point 8); two comments corrected.
13. **Follow-up of review 2 on `7192f10` (rejected; run tr-e1ab73cb0b5e), fixed.**
    The kept result was not bound to
    the command of its own mirror: after `make test` answered `MIRRORING` and `make lint` began a later mirror, the
    older mirror's result could serve a later `make lint`.
    Now every mirror carries the command of the call that began
    it, a joining or later call takes it only for that command, and an ended mirror's result is kept only while no
    later mirror of the VM and session began (test `test_an_older_mirror_never_serves_another_command`).
14. **First PR review with Claude Opus 5.5 of `01fa821` (develop merged; 7 defects, fixed).**
    The changed functions
    of the job helper and `WorkVms.reconcile` were not fully covered: tests for a PID that is gone, `memory.events`
    without `oom_kill`, the supervisor's own OOM score, `kill` with an unknown signal or of an ended job, `wait` of an
    unknown job, `start` with an invalid spec or with stdin, and a VM beyond the slot count whose take-up fails.
    The
    purge of `unattended-upgrades`/`needrestart` ran before the repair of a half-configured dpkg: `dpkg --configure -a`
    now runs right after the stop of the catch-up run.
    Superseded work images were never removed now that the
    maintenance builds one per change: `image build` keeps the two newest `ready` images and retires the older ones
    (`image.retire_superseded`: instance, exported disk, clone template, state `retired`).
    Since 2026-12-26 it keeps only the newest (rule E-96, amendment of that day; `image.KEEP_READY`).
    Pass 2 of that review
    (`b4d56af`): each slot's clone base `wbase-<hash>` of a retired image stayed in the slot account's Lima home, one per
    slot and build; now the daemon's orphan pass (`WorkVms._delete_orphans`, at every reconciliation and sweep) deletes
    it through the slot's own Lima, unless a live VM or pool entry still names that image (`base_deleted`,
    `base_delete_failed` and again in the next pass); `image.base_suffix` is the one naming rule of `service.Bases` and
    that pass.
    The reason `stopped` named `systemctl stop`, which the
    unit refuses; it names `systemctl kill` or a shutdown.
    The open point (now 15) asked for a rebuild by hand against 4.; the PR text's lists are completed.
    Second PR review with Claude Fable 5.2 of `3faff05`: the help of `workvm image build --name` still named
    `<yyyymmdd>-<6 hex>` (now `<source tag>`), and the PR text's Added list lacked the helper's windows
    `START_GRACE_MS` and the self-test's deadline for the probe's end.
    First PR review with Claude Opus 5.5 of `4e979ec` (develop merged, the release guard left to #604; 4 defects,
    fixed): two texts still said a mirror keeps the VM from a release, the PR text lacked the Deviation of `MIRRORING`
    against the existing `starting` answer and the 1 s wait of `lost()` for another reader, and ADR-074's maintenance
    steps did not name the work image (amendment HOT-60 there).
    Pass 2 (`ae3987a`): that amendment said `unknown`
    meant no answer of the runner; it is a failed or sourceless `workvm image list`, an unreadable answer is its code.
    Second PR review with Claude Fable 5.2 of `570101b` (1 defect, fixed): the supervisor set SIGHUP to `SIG_IGN`,
    which the command inherited through exec, so `workvm_kill` with `HUP` left the job running (reproduced under
    systemd; develop: `killed` 129).
    Now a handler that does nothing; a test runs the supervisor as a real process.
    First PR review with Claude Opus 5.5 of `eed8c99` (2 defects, fixed): the work image's smoke step ran the update
    check from the bundle below `/tmp`, which the step `reboot` before it empties (Ubuntu's `tmp.conf`), so every work
    image build would have failed there; the provisioning now installs the check into the image and the smoke step
    runs it from `/usr/local/sbin`.
    Four helper line numbers of the PR text were off by the new handler.
    Second PR review with Claude Fable 5.2 of `ea27346` (3 defects, fixed): an OOM kill of one worker ended a job
    `stopped` (systemd's default `OOMPolicy=stop` sent SIGTERM; reproduced under systemd 255): the unit now runs with
    `OOMPolicy=continue`; spec 05 §3.1 and the golden runbook name the golden's step `updates` and its masked units;
    `doctor` answers `workvm_image` `unknown` when the store cannot be read instead of `no_image`.
    First PR review with Claude Opus 5.5 of `a9a31b5` (2 defects, fixed): `end_of` had put `out_of_memory` before
    `stopped`, so a `systemctl kill` after a survived OOM kill was named `out_of_memory`; and the note of
    `out_of_memory` said "ended from outside" also for a command that ended by itself.
    Both reproduced under systemd.
15. **Open, outside this change.**
    The work image needs no step by hand: the root maintenance builds it after the
    merge (4.), and 2.–4. reach the VMs with it.
    The golden image is rebuilt as usual for the guest message and its
    masked units.
    A restart of the runner still leaves
    the final `workvm.run` event of a job that ran across it unwritten, and a test run still ends with it (`restart`).
16. **Follow-up of 2026-12-21: a release counts an image of its source tag built the same day as built (#1978).**
    The production release of `c58d5db` planned `workvm=build` because builder modules changed, while the source tag of the work image was unchanged and an image of that tag had been built the same day.
    The runner refused the build with `workvm_image_exists` on all twelve devices, so the release ended red `image_workvm_failed` (exit 4), cleanup did not run and `components.json` kept the old `workvm` commit, which made every later release plan the same build and fail the same way.
    `doctor` reported `workvm_image ok current` on every device, so the image in service was the right one.
    Decision: the release script (`scripts/release/runner_update.py`, `work_image_current`) treats that refusal as built only when `workvm image list` of the release, with the release's templates, says `state=current` for a ready image that carries the release's source tag.
    It then prints `release.images.workvm state=current build=exists image=<name>`, records the release in `components.json` and goes on green.
    Every other refusal, and `workvm_image_exists` with a ready image of other sources, without a ready image or with an unreadable list, stays red as before.
    The runner's build itself is unchanged (`agent_runner/workvm/image.py` still refuses an existing name), so `workvm image build` by hand and the root maintenance, which reads `workvm image list` before it builds, behave as before.
    The golden needs no such rule: the release builds it without `--tag`, and `golden.Builder._version` then takes the next free version instead of refusing (`golden_exists` applies only to a `--tag` cache build).
    The retry of a failing work image build without backoff by the root maintenance stays open.
