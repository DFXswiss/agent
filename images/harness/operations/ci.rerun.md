<!-- when: to run ended CI checks of the platform (agent/*) again on the same head -->
- `ci.rerun` – run ended checks of the platform's own CI (`agent/<check>`) again on the current head of an open pull
  request, whatever their end was, as "Re-run jobs" does on GitHub; also on a release pull request of the repository's
  own branches.
  Read first which check ended how and why with `get_task` and `ci` of the task that bears the run, and name only the
  checks that must run again (`checks`, 1 to 20 names without `agent/`):
  `{"type": "ci.rerun", "params": {"repo": "example-org/example-repo", "number": 42, "head_sha": "4c1f0e6a9b2d3c5e7f8091a2b3c4d5e6f7a8b9c0", "checks": ["coverage"]}}`
  A check your change made red you repair instead; the order of the runs (topic `run-order`) holds for a rerun too.
  It needs the write right of the task's owner, and every named check must have a final result `agent/<check>` on the
  head: a check that never ran is refused (`not_ended`), because a session starts no heavy check itself.
  Outside the listed repositories only the workgroup whose session created the pull request runs them
  (`other_workgroup`).
  The CI controller takes the order with its next poll, and the new run shows in `get_task` with `ci` and on the head.
  An order no controller took within an hour lapses and one it refused starts nothing: then no new run shows.
  A check a runner restart cut before it ended is started again once by the platform itself.
