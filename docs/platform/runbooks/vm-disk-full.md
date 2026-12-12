# Runbook: a workgroup VM short of disk (ADR-539)

A running workgroup VM whose root file system has less than `VM_DISK_FREE_MIN_MIB` (default 5120, root's 5 % included)
free takes no new session and no resume that may go elsewhere: the placement passes it over as `disk`
(`runner.vm.placement … passed_over=<vm>:disk`, `runner.vm.session_room … disk=low`) and the runner logs `runner.alert
vm_disk_low vm_id= wg_id= disk_free_mib= disk_total_mib= min_mib=`.
What exists on that VM alone - a resumed subagent, a
resume without a complete checkpoint - waits for it (`code=vm_full` with `stay=`, `runner.alert vm_full_wait`, ADR-364
addendum 1): moving it would lose its work, and its sandbox could not start there.
Its guest frees space by itself: an ended session whose final state the host holds leaves an hour after that,
and while the disk is short already 15 minutes after it, oldest first (05-runner.md §6.3).
The VM takes sessions again
as soon as its free disk is above the minimum - no step is needed, and no cordon to lift.

The alert `agent-runner-vm-disk-low` fires when the VM stayed below the minimum for 5 minutes.
What is left on its
disk is then live (running or suspended sessions), saved less than 15 minutes ago, or not saved on the host yet (an
ended main session whose final checkpoint is still due) - or the VM runs a guest from before ADR-539, which keeps
ended sessions for seven days.

## 1. Look

On the runner device, the VM's Lima name `<vm>` (`agent-runner status`, `runner.status.vm`):

```sh
limactl shell <vm> sudo df -h /
limactl shell <vm> sudo sh -c 'du -sh /srv/sessions/* 2>/dev/null | sort -h | tail -20'
limactl shell <vm> sudo journalctl -u agent-guest-control --since -1h | grep -E 'disk short|No space left'
```

A guest of ADR-539 logs `disk short after cleanup: removed=<n> not_saved=<n>` while it cannot free enough:
`not_saved` ended sessions wait for their final checkpoint.
Check the runner log for `context_` lines of the VM's
sessions (05-runner.md §6.6): a checkpoint that cannot be written because the guest's disk is full is retried.

## 2. A VM of a guest from before ADR-539 (once, until those VMs are gone)

Such a guest keeps every ended session seven days and does not clean up by disk pressure.
The runner still keeps new
sessions away from it (the placement reads the disk of every guest), and the VM moves to the newest golden once its
sessions are paused with complete checkpoints (ADR-093) - which a full disk can prevent.
Free it by hand, with a rule
stricter than the new guest's: only ended sessions that ended more than an hour ago and whose final state the host
holds completely - subagents (they have no checkpoint) and main sessions whose newest checkpoint is not due and has the
state `full`, `empty` or `nothing`.
The new guest also releases a session whose final export left part of its
workspace out (`partial`, `omitted`); by hand those stay for their seven days.

1. List them from the runner store (the runner's own PostgreSQL on the loopback, port in `<runner home>/pg/port`,
   role `agent` with the password file `<runner home>/pg/pgpass`, database `agent_runner`; as the runner account),
   with the VM's ID `<vm_id>`:

   ```sh
   PGPASSFILE="<runner home>/pg/pgpass" psql -h 127.0.0.1 -p "$(cat <runner home>/pg/port)" -U agent -d agent_runner -At -c "
     SELECT s.id FROM runner.session s
       LEFT JOIN runner.context_session c ON c.session_id = s.id
      WHERE s.vm_id = '<vm_id>' AND s.state IN ('stopped', 'failed')
        AND s.ended_at < now() - interval '1 hour'
        AND (s.depth > 0 OR (c.due_at IS NULL AND c.checkpoint_state IN ('full', 'empty', 'nothing')))
      ORDER BY s.ended_at" > /tmp/released.txt
   ```

2. Remove their directories in the guest (the guest's own cleanup removes user and harness file later, and its
   seven-day rule finds the directories gone):

   ```sh
   while read -r id; do limactl shell <vm> sudo rm -rf "/srv/sessions/$id"; done < /tmp/released.txt
   limactl shell <vm> sudo df -h /
   ```

Never remove a directory of a session that is not in that list: a running or suspended session needs it, and an ended
main session without a complete checkpoint would lose the work since its last checkpoint.

## 3. A VM of a current guest that stays short

Only live data or data the host can still save is left.
Let the VM drain: it takes no new session, its sessions end or move with their next
prompt (a resume leaves a VM without room when its checkpoint is complete, 05-runner.md §3.3.1), and once a final
checkpoint is written the guest frees that session's directory.
If a single session fills the disk (a large build in
its workspace), that session's work is the cause - tell its owner.
`agent-runner vm replace <vm_id>` replaces the VM
once its sessions may move (ADR-093 rules).

## 4. Settings

`VM_DISK_FREE_MIN_MIB` (05-runner.md §1.3) is the line no new session crosses; keep it below 30 % of the VM's disk
plus root's 5 %, where the guest starts to free space.
`VM_DISK_GIB` (20) applies with the next golden build; raise it
for a device whose VMs run short with live data only (large workspaces) - it also raises the disk the hub's scheduler
and the billing count for each VM (ADR-539 §5).
