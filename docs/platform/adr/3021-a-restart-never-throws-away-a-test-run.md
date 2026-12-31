# ADR-3021: A restart of the runner never throws away a test run or a subagent's start

Status: Accepted (2026-12-26); amends [ADR-041](041-runner-operation-pipeline.md) ("No double execution"), [ADR-080](080-test-runs-as-operations.md), [ADR-087](087-device-failure.md) section 5, [ADR-618](618-platform-release-in-minutes.md) section 2, [ADR-1776](1776-placed-test-runs.md) section 6 and [ADR-1849](1849-a-test-or-ci-vm-lives-at-most-90-minutes.md).

- [KONZEPT](../KONZEPT.md): [E-76](../KONZEPT.md#e-76)
- Deviates from DESIGN.md: no
- Summary: The next runner process takes a `test.run`, `subagent.request` or `subagent.instruct` up again that the one before it was executing.
  A test run whose VM and job still run goes on; one that is really lost names the reason `restart`, keeps its output so far and is started again by the platform.
  A start that waits during a rollout is not ended for the wait.

(Numbered after its pull request, `adr/README.md`.)

## The defect

A release drained the operations of a device for five minutes, then restarted the runner whatever still executed.
The new process failed every operation it found `executing` with `timeout`, ended the test runs and deleted their VMs.
On 2026-12-26 the rollouts of the runner ended the test runs of many tasks in the same seconds on each device, in the first two 311 to 325 seconds after its drain began.
The same day a runner restarted itself without a release, because its own process had held more than 4 GiB for a minute (`selfcheck/check.py`, reason `memory`); no drain precedes such a restart, and it ended ten test runs and two instructions in one moment.
The answer named no true reason, and each task had to ask again.
Meanwhile starts that waited for disk ended after 300 seconds, although the closed devices could take no session that would have made room.

## Decision

1. **The drain does not wait for work that survives.**
   A test VM lives up to 90 minutes, a drain holds a device at most 20 (`MAX_DRAIN_S`): no wait that fits a release fits a test run.
   Moving the runs away first is no way either, since the VM and its job are on the device.
   So the drain neither waits for nor counts the types of `drain.RESUMABLE`; it waits for every other operation as before.
   Amended 2026-12-28: a new `test.run` is not held by the drain either (`drain.UNHELD`).
   Where `placed_test_runs` is off, the hub gives it a VM on its session's device during a rollout as well; where it is on, the hub places it on a device that takes starts.
   The restart ends neither, so holding it only made the session wait for up to 20 minutes.
   A new `subagent.request` or `subagent.instruct` is still held.
2. **The next process takes them up.**
   The pipeline calls the executor again with `resumed`, on the attempt it was in.
   This serves every restart alike: a release, every restart the runner asks for itself (`Supervisor.restart`: its self-check, new decisions of the hub), a crash.
   It reads only the state of the operation in the store, so it needs neither a drain nor an orderly stop.
   Every other type still ends as ADR-041 says, because its effect may have left the device.
3. **A test run goes on where it was.**
   Its VM is not deleted; the runner finds its job by the ID it noted when the job began, reads the output on and returns the result as if nothing had happened.
   The time limit of the command and the life of the VM keep counting over the restart.
   A test run requested after the restart waits until the runner has judged the runs of the process before it, so a task never gets a second heavy run next to one that goes on.
   That wait ends after 60 seconds per attempt, since the volume of the VMs may be away for hours; the answer then names the restart.
   Runs that go on may hold all the room of a device, so the proof after an update ([runbook](../runbooks/platform-release.md) section 2) then answers `occupied` instead of a fault, and the rollout goes on.
4. **A run that is lost says so and is started again.**
   When the VM or the job is gone, the run's record ends `error` with the reason `restart` and the output up to there.
   A run whose end was kept before its VM went is not lost: the operation is answered with that end.
   The next attempt runs on the workspace that was exported for the first one, never on a later state of the session, and its output begins with a note about the lost run and the end of its output.
   The attempts are those the pipeline already has (four), so a run that every restart kills still ends; its last answer names the reason and the output.
   Until then the operation keeps its turn: a heavy run requested meanwhile for the same pull request is refused as if the lost one still went.
5. **What is kept lies sealed on the device.**
   `<runner home>/run-files` holds, per operation and sealed with the task's key, the workspace with its digest, the note of the run that began, the end of its output, and the result or the lost output.
   The workspace is kept with the result files of earlier runs in it ([ADR-2488](2488-a-test-run-hands-over-result-files.md)), whose archives may go meanwhile; one that is gone or whose digest is not the kept one is exported anew, and the result says so when that is another state.
   Where the kept digest is gone, the record of the operation's first run names it.
   Whether the result says so follows from the state the answering run itself ran on, not from what is kept at the end.
   The end of the output is kept every 30 seconds and when the runner stops, so a lost run whose VM cannot be asked any more still tells its last lines.
   They go with the end of the operation, never before the runner has judged the runs of the process before it.
6. **A subagent's start and instruction are repeated.**
   Both are the same step when repeated: a child that started is answered, a start cut off goes on (on another VM when a guest may hold a half-made session), and an instruction is registered under the same prompt ID.
   The access of a child comes from the device state of the hub: the attempt waits for the first one after the restart, and one that does not name the child fails the attempt, which the pipeline repeats.
   An instruction to a child on another device waits for the first device state after the restart, and the hub's listing answers it, also when the child ended meanwhile; the hub keeps a repeated routing once.
7. **A start that waits during a rollout is not ended.**
   While a release request holds the caller's device closed, the hub's backstop does not end the ticket and counts anew from the last such judgement; the runner's queue deadline follows the field `rollout` of the answer.
   A pause older than 60 minutes no longer counts, so a rollout that ended early keeps nothing waiting.
8. **A placed run goes on over a restart of its session's device.**
   The runner keeps the ticket of a placed run ([ADR-1776](1776-placed-test-runs.md)) before it first asks the hub, and neither cancels the attempt nor closes the ticket when it stops.
   The next one asks with the same ticket, which the hub answers with the same attempt, also when the run ended meanwhile, and takes its result.
   A workspace that still has to be sent is sent only while its digest is the kept one; otherwise the attempt fails once its target asks for it, and the next one exports it anew.
   An attempt nobody can follow any more is cancelled at the hub and its ticket closed: the operation ended meanwhile, the record cannot be read, or the hub places no run of this device any more.
   In the last case a run the hub had named an attempt for ends `vm_lost` and is not started again, because its command may have run ([ADR-1776](1776-placed-test-runs.md) section 3).
   The same holds for every earlier run of an operation that the hub had named an attempt for, whatever its reason, unless it is proven that its command never started.
   The one that ended answers with its result, also when only its row still has it, then without its output; when none or several could answer, the hub decides whether the operation is placed again, and when it places no run of this device any more, the operation ends `vm_lost` instead of running the command here.
   No order of the runs is read from their times, because the clock of the device may be set back between two.
   Accepted limit: a run without a proof that the hub placed again, because it never started, still ends the operation `vm_lost` once the hub places no run of this device any more, also when the later run is proven unstarted; only the hub knows that the first one never started.
   The proofs are a closed list (`agent_runner.runplace.source.Source.unstarted`), written with the run's row; a reason such as `start_failed` alone is none.
9. **A placed run goes on over a restart of the device it runs on.**
   That device keeps the order, the VM and the job of a run it carries, sealed as in point 5 and named by the attempt, right before the job starts.
   A runner that stops leaves the VM and the job and renews the attempt's lease once more; the next one follows the job from there and seals its result as if nothing had happened.
   The hub needs no word of it: the attempt runs for it all the time, and a lease of 90 seconds covers a restart.
   So the next one renews that lease without waiting for its judgement of the device's own runs, which may take longer.
   A stopping runner leaves these runs in a shutdown hook, before its hub client closes, and settles there one whose command had ended.
   A run whose settling takes longer than the hook waits (3 seconds) is settled by the next runner: from the job while its VM is there, and from the end of the run, which is kept before that VM goes.
   A disk that does not answer holds that VM for 10 seconds at most, and never into the time its lifetime leaves for the deletion.
   A kept attempt no target takes up has its VM deleted by the end of its lifetime as well (ADR-1849).
   A run cut off before its command began ends `error` (`start_failed`) with a sentence that names the restart, also when the job was noted but never began.
   The end of its output is kept with the record as in point 5, for a VM that does not answer after the restart.
   A kept file that cannot be read is tried again for two seconds before the run is given up, here and in point 5; after the first one that stayed unreadable the others have a single try, so many runs on a broken disk do not add the seconds up.

## Rejected

- A longer drain: it would hold the device closed for up to 88 minutes per release.
- The hub starting lost runs again: it does not hold the command's workspace (E-67).

## Limits

- The first rollout of this release still ends the runs on each device, because the old process ends them when it stops; the new one starts them again.
- A placed run whose VM does not outlive the restart of its device, or whose device stays away longer than the lease, still ends `vm_lost` once it has started: the hub gives its one authorization to a run once (ADR-1776 section 3).
  In the first case its device reports that end at once, with the output kept last; in the second the hub ends it without output.
- A placed run cut off after the hub's authorization and before its job was noted also ends `vm_lost` when the deletion of its VM takes longer than the stop of the runner.
- A placed run settled by the next runner from its kept end has its result files only while its VM still runs; else the session's device says that there are none.
- The start of a child placed here for a parent on another device still fails `device_shutdown` when it is cut off, as the start of a main session does.
  Since the amendment of 2026-12-31 a restart the runner asks for itself because of the hub's decisions or class waits for starts and image builds first ([05-runner.md](../spec/05-runner.md) section 1.1); it does not drain the operations.
- A device that fails or is reinstalled loses its runs as before ([ADR-087](087-device-failure.md) section 3.3).
