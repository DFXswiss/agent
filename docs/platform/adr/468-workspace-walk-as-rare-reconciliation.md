# ADR-468: The workspace walk is a rare reconciliation; one walk at a time per guest

Status: Accepted (2026-12-02)

- [KONZEPT](../KONZEPT.md): [§10](../KONZEPT.md#k-10)
- Deviates from DESIGN.md: no
- Summary: The guest's workspace scanner walks a session's workspace at the start from an index, every `AGENT_GUEST_RECONCILE_SECONDS` (default 300 s) and at the session's end, one walk at a time in the control process; file hints are checked every 5 s without waiting for a walk

## Context
- The control process of the guest (`agent-guest-control`) walked every session's workspace every `SCAN_SECONDS`
  (5 s, unchanged since GST-05), idle sessions once after their turn (HOT-55).
  A walk lists and stats every entry of
  the tree; in production a runner VM with 37 sessions and 88 workspace trees (736 829 entries) spent 1.9 cores in
  the control process, 52.9 % of it in that walk and about 80 % of it in system time.
- The walk finds nothing in normal operation.
  Every workspace change of a session arrives through its own reports
  (PostToolUse `capture.file_written` at once, the file hints of `FILE_HINTS`) or through a platform import, which is
  the scanner's baseline (ADR-057).
  Only what bypasses `Write`/`Edit` - a background job the agent started, a tool of
  a later Claude Code - and what changed while the control process was down needs the walk; with the tools of
  05 §5.3 that is rare.
- The walk is still the control process's own check: it must not rely only on the session's reports, and it is what
  reports the changes made while the control process was down (KOR-02).
- File hints were checked only at the start of a scan pass of the same session, so a hint could wait behind the walks
  of other sessions on the one scanner thread.

## Decision
1. **Full walks only at four points.**
   The start (baseline, or a first pass 5 s after a start from the index file:
   a restart of the control process, a resumed session), a reconciliation every `AGENT_GUEST_RECONCILE_SECONDS`
   (guest configuration, default 300, 5–86400), the last pass at `agent_ended`, and the pre-scan of an import
   (ADR-057, unchanged).
   A session waiting for a prompt is reconciled once after its turn and then only when its
   transcript grew or it works again (HOT-55, unchanged); a long walk still stretches the interval to ten times its
   CPU time.
2. **Hints have their own tick.**
   One job of the control process checks the file hints of all sessions every
   `SCAN_SECONDS` on a thread of its own (`agent-guest-hints`).
   A scanner that a walk or an import holds is not waited
   for: its hints stay queued for the next tick (`WorkspaceScanner.check_hints`).
   A session's last pass waits for a
   check of its hints that runs at its end, so the hints that check could not check are queued for that pass.
   `capture.file_written` reports at once as before.
3. **One walk at a time.**
   The reconciliations of all sessions are jobs of the one scan worker, run in the order they
   are due (no session is starved: a job that ran is due again only after the interval).
   Baselines and last passes
   run on the thread of their event and take the same turn (`WalkTurn`); they go before every reconciliation that
   waits, and a reconciliation of the ending session that waits gives up.
   So a session's last pass waits at most for
   the one walk running at that moment (with an import into that walk's session, which holds the session's scanner
   for its pre-scan and move) and for the last passes and baselines of sessions that end or start at the same time.
   Until its last pass is done, an ending session's index belongs to that pass: a start or an import of the session
   meanwhile waits for it.
   A start waits for its turn outside the capture lock: the events and ops of other sessions never wait
   for a walk.
   The pre-scan of an import (ADR-057) belongs to the import the platform requested and takes no turn;
   the baseline of an import into a session without capture does.
4. **The records do not change.**
   `session.file`, deletions only after a complete walk, bulk and window rules of
   ADR-057, the index file and `materializing` keep their behaviour; only when the walk runs changed.

## Consequences
- A change that bypasses `Write`/`Edit` and platform imports (a background job of the agent, a tool of a later Claude
  Code) is reported within the reconciliation interval or at the session's end, no longer within 5 s. A change made
  while the control process was down is still reported 5 s after its restart.
- The file hints of PostToolUse are bounded per session (`MAX_HINTS`); paths beyond that bound were found by the next
  5 s walk and are now found by the next reconciliation.
- `workspace_bytes` of the metrics (RUN-15 item 7) is the figure of the last walk (the baseline or the last
  reconciliation): for a working session at most one reconciliation interval old; a session that waits for a prompt
  is not walked again until it works, so its figure is as old as its last walk.
- Suites that seed files into a workspace without `Write`/`Edit` wait for the reconciliation (the ATK driver waits up
  to 360 s for the victim's index) or set `AGENT_GUEST_RECONCILE_SECONDS` low (the Linux rig: 5).
- A baseline or last pass on the thread of an event waits for a walk that runs; a starting session's capture can thus
  start up to one walk later than before (loading the index file walks nothing and does not wait).
- End-to-end tests that check that a platform import or a restore adds no `session.file` wait one reconciliation
  interval (E2E-40, E2E-55).
- No inotify or fanotify: the reconciliation stays a plain walk, and the cost scales with the interval.

## Alternatives considered
- inotify/fanotify on every workspace: watch limits per tree, overflow handling and a second source of truth; not in
  this change.
- Dropping the walk entirely: the control process would rely only on the session's reports and lose what changed
  while it was down.
