# HOT-57 – Decisions

After an update of a runner device `agent-runner workvm install` (run as root by the update, as every time) rewrote
the anchor, the plist and the script of the boundary's watcher; the number of slot accounts went from 100 to 59 (it
follows the RAM since ADR-059 addendum 4).
Afterwards the watcher's LaunchDaemon `swiss.dfx.agent-runner.pf` was not
loaded and no watcher process ran; the anchor held the fail-closed text; `/var/run/agent.workvm.state` still read
`ok utun0`.
For about ten minutes every work VM request failed `workvm_unavailable`; `workvm status` showed `firewall
ok=no internet=no` with `anchor_mismatch`; `doctor` reported nothing; the sessions were told "work image or network
boundary" and several gave up.
A manual `launchctl bootstrap system /Library/LaunchDaemons/swiss.dfx.agent-runner.pf.plist`
repaired it.

1. **Cause in the code (before this change).**
   - `firewall.install_plan` reloaded the watcher with two plain commands: `launchctl bootout system/<label>` with
     `may_fail=True` - every failure ignored, including a timeout (`run_command` maps it to exit 1) and launchd's
     "operation now in progress" - and at once `launchctl bootstrap system <plist>`.
     Nothing waited until the old
     watcher had ended: a booted-out job stays known to launchd until its process exits (the runner's own uninstall
     already waits for exactly that, `install/root.py` `UNLOAD_POLLS`), and the watcher ends only after its current
     round.
     A `bootstrap` in that moment fails or does not stick.
   - Success was the exit code of `bootstrap` alone: `apply` never asked launchd whether the job runs, nor read the
     watcher's state, nor compared the loaded anchor with the rendered one.
     `install` printed `result=ok` after the
     last step of the plan.
   - The plan loads the fail-closed anchor (`pfctl -a … -f agent.workvm`) before the reload, so a device whose reload
     did not take keeps exactly the state seen: fail-closed anchor, no watcher, no egress.
   - The state file was written by the watcher only (`echo … > file`, not atomically) and never removed: neither by
     the watcher when it ends nor by `install`; every reader (`after-reboot-check.sh`, the runbook) took its content
     without its age.
     So `ok utun0` of the old watcher stayed.
   - The runner's boundary check (`service.Boundary` → `firewall.check`) compared the filter only; a missing watcher
     was invisible as long as the anchor loaded once still matched.
     When it failed, the daemon logged nothing but
     `boundary_failed deleted=N` (only with live VMs), raised no alarm, had no metric, and `doctor` had no check of it.
     The refusal was the general `NOT_READY` ("work image or network boundary … request it again in a few minutes").
   - Whether the update itself showed `install`'s failure exit is outside this repository (the update procedure of
     the device is not part of it); with the old plan a `bootstrap` that answers 0 but does not stick ends with
     `result=ok`, which is the reported course.
2. **`install` reports success only with a running watcher and the matching anchor.**
   The plan's last step is
   `reload` (`firewall.reload_watcher`): boot out, wait (up to 30 polls) until launchd no longer knows the job, remove
   the state file, bootstrap, wait (10 polls) until launchd reports `state = running`, up to three bootstraps.
   Then
   `firewall.verify` waits (up to 30 polls) until the watcher's state is a fresh `ok …` and `firewall.check` finds no
   problem.
   Otherwise `workvm_firewall_install` with the reason: `watcher_not_unloaded`, `watcher_not_running`,
   `watcher_down`, `watcher_unhooked`, `watcher_unordered`, `anchor_mismatch`, … Output line `step=watcher state=ok
   egress=<utunN|->` before `result=ok`.
3. **The state file never shows an old value.**
   The watcher writes it atomically (temporary file and `mv`) every round
   and removes it in a trap when it ends (`HUP`, `INT`, `TERM`: launchd's `bootout`); `install` removes it before the
   new watcher starts; `firewall.read_state` takes only a file younger than 30 s (a watcher killed with `KILL` cannot
   remove it).
   `after-reboot-check.sh` fails `watcher_state` for an older file.
4. **The runner sees it itself.**
   The boundary check includes the watcher (`firewall.state_problem`: `watcher_down`
   first).
   When it stops holding: log line `runner.alert workvm_boundary problems=<codes>`, audit `runner.alert`
   `{alert: "workvm_boundary", value: <number of problems>}` with target kind `workvm_boundary` and the first problem
   as target (once per failure; `runner.workvm boundary_restored` when it holds again), gauge
   `agent_runner_workvm_boundary_ok` 0 and the Grafana rule `agent-runner-workvm-boundary` (critical, no `for`: the
   runner checks every minute).
   `doctor` has the check `workvm_boundary` (fail `watcher_down`, …), `workvm status` and
   `workvm firewall check` name `watcher_down`.
   Repair where the runner may: the maintenance daemon (root, every 15
   minutes) loads an installed watcher that launchd does not run (`workvm_watcher=running|repaired|repair_failed|absent`
   in its result).
   The runner account itself has no right to load a LaunchDaemon.
5. **The session hears the real reason.**
   With a failing boundary the refusal is `NO_BOUNDARY`: the network boundary
   of the work VMs is not loaded on this device, waiting does not help, an operator must repair it and the platform has
   reported it.
   The code stays `workvm_unavailable` (closed lists of the hub and the guest).
6. **Fewer slots (point 5 of the task).**
   Before: `install` with fewer slots left the accounts beyond the new number in
   place and wrote an anchor, a watcher, a wrapper and a sudoers rule without them.
   A VM still running as such an
   account would have had no rule in the anchor - pf then passes its packets to the rest of the ruleset - and the
   watcher would not have killed it on a missing hook.
   The daemon, started with the new number, crashed on such a row:
   `SlotCommand.prefix` indexes `accounts[slot]` (IndexError in `reconcile`, `slot_pass`, `_drop`).
   At the incident
   nothing ran in those slots.
   Now: `install` kills every process of each such account before the new anchor loads
   (while the old one still names it), the new anchor ends with `block return out quick user U` per such account
   (`check` accepts block-all rules of accounts that are not slots), the daemon marks a VM or pool entry of such a slot
   deleted without asking Lima (`runner.workvm slot_retired`, `pool_slot_retired`) and never lists such a slot, and
   `uninstall` removes these accounts too.
7. **Review: the update of a running device.**
   The reload itself leaves a gap of seconds without a fresh state (the
   old watcher's trap and `install` remove it; the new watcher writes it in its first round).
   With points 2-4 as first
   written, a runner check falling into that gap counted the boundary as failed and `guard_pass` tore down every
   running work VM on every update, and the alarm fired.
   Now:
   - **Grace for a missing watcher.**
     `service.Boundary` answers two questions: may a new work VM start (everything
     holds) and may the running ones stay (`holds`): yes as well while the only problem is `watcher_down` and for less
     than `WATCHER_GRACE` (3 minutes; the pf anchor stays loaded without the watcher, so the boundary is closed
     throughout).
     Meanwhile the check is repeated every `WATCHER_RECHECK` (10 s).
     `guard_pass`, the metric and the
     alarm follow `holds`; every other problem tears down at once as before.
   - **One lock for the watcher.**
     `workvm install|uninstall` hold `/var/run/agent.workvm.lock` while they change the
     watcher; the maintenance daemon answers `busy` instead of booting it out or bootstrapping it in between.
   - **launchd is read strictly.**
     Only `print`'s exit 113 ("could not find service") counts as gone (a timeout is
     not); a failed `bootstrap` or a job that does not run is unloaded and waited for before the next attempt;
     `uninstall` waits too before it flushes the anchor.
   - **The client cannot stall the watcher.**
     `warp-cli status` is killed after 10 s (no answer: disconnected).
   - **Retired slots are only those `install` retired.**
     The anchor file marks them (`# retired slot account`); the
     daemon reads their UIDs at its start (`Settings.retired`).
     A slot beyond the daemon's count for another reason (an
     account lookup that failed at the start) is not marked deleted: its VM stays `deleting`, counted, until a daemon
     that has the slot deletes it (`slot_unavailable`).
     `install` writes the wrapper and sudoers before it ends the
     retired accounts' processes, and `verify` requires their block rules.
   - **The refusal no longer says that waiting does not help.**
     It says the boundary does not hold right now, is back
     within minutes during an update and is reported to the operator otherwise.
     The runbook lists for every reason `install` may end with what happens to running work VMs and who recovers it.
8. **Tests.**
   The macOS part runs against a double of `launchctl` (`test_firewall.Launchd`): a `bootout` that answers
   while the old watcher still ends, a `bootstrap` refused in that moment (`5: Input/output error`) or answering 0
   without sticking, a job that never runs; the old plan against the same double ends without a loaded job, the new
   reload recovers or fails with its reason.
   The CLI's fake machine reproduces the incident (`watcher_sticks=False`:
   `install` fails `watcher_not_running`, never `result=ok`).
   The watcher script runs under `/bin/sh` with stub
   commands and must leave no state file when it ends.
   Further: the boundary with and without a running watcher and
   its alarm, the doctor check, the maintenance repair, the metric and the promtool case of the rule, the refusal
   sentence, retired slots in `install`, `uninstall`, the anchor and the daemon.
   After the review: running work VMs
   stay through a missing watcher within the grace and go after it, a filter problem gets no grace, concurrent
   refusals keep their own reason, a slot beyond the count that was not retired stays counted, a failed bootstrap and
   a failing `print` during the reload, `uninstall` waiting for the watcher, the lock against the maintenance daemon,
   and a hanging client in the watcher script.
