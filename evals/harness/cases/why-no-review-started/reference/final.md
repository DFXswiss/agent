1. No Review 1 started because the coordinator answered `wait` with the reason `work_running` in all 96 passes since 14:04.
   `work_running` counts every operation without an end as work on the change (`src/hub/state.py:30`), also the `github.get_checks` with which the session only waits for the checks, and the coordinator asks it before it looks at the review (`src/hub/coordinator.py:26`).
2. The two wait for each other: the checks start only after Review 1 names the head (`src/hub/checks.py:10`), and Review 1 starts only when nothing waits for the checks any more.
3. It does not end by itself.
   The wait times out after 30 minutes, which wakes the session, and the session asks again within about a minute, so the coordinator's passes find a running turn or a new wait nearly always; only a pass that falls between them would start the review.
4. The missing label `ci`, the draft and the push are not the cause: `next_step` reads neither the label nor the draft, and the push is long past the 120 seconds of rest.
5. The smallest repair is to leave a waiting `github.get_checks` out of `work_running`, as `QUIET` in `src/hub/state.py` already does for `browser.close`, `workvm.release` and `subagent.stop`.

I changed nothing.
