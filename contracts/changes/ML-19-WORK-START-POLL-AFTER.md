# ML-19-WORK-START-POLL-AFTER – a waiting work start names when to ask again

Spec: `docs/platform/spec/03-api.md` section 6.1, `docs/platform/spec/13-work-vm.md` section 2, ADR-1191 (every hub call within 100 ms), `docs/platform/hub-call-inventory/V23.md`, package ML-19 of `docs/platform/runner-host-inventory.md`.

- `POST /v1/device/work-start` (`api/device-work-start.response.json`): the answers `waiting` and `unplaced` gain the optional added field `poll_after_ms`, an integer from 50 to 60,000.
  Every answer valid before stays valid, and nothing else is new.
- The hub sends it when the request was to be judged: since #4170 always, before that only while another transaction held the placement lock or a row of the start (its task, its session, its ticket).
  The request waits for neither and answers no `503` for it: it answers that the ticket waits, and the hub judges the ticket right after the answer (`agent_hub.capacity.later`), so the next poll finds the grant.
- A `close` that meets its ticket's held row gets the same answer: the hub ends the ticket and its placement right after that transaction, and the runner, which reads no answer to its `close`, asks nothing more.
- A `refuse` that meets its ticket's held row gets the same answer, and the hub, or the next `poll` that gets the row, gives exactly that grant back.
  The hub remembers which grant was refused, so no later `poll` renews it and no newer grant is given back for it; a hub that restarts meanwhile renews the grant with the next `poll`, and the device refuses it again.
- A `poll` that meets its ticket's held row gets no grant, because it could not renew it, and no placement whose lease or transfer window ran out: it gets the same answer, and the hub's worker or the next poll renews the grant (`grant_yield` again as `grant_yield`) or settles the placement.
- A `poll` that meets the held row of its task or its session gets neither a grant nor a live placement, because the holder may be the stop of the session: it gets the same answer, and the hub's worker or the next poll renews the grant or the placement, or ends the ticket.
- With the switch `work_vm_anywhere` off, the `poll` of a closed ticket whose VM started on a placement gets `waiting` with `poll_after_ms` 250 while another transaction holds the ticket's row, and the hub's worker or the next poll settles the placement.
- The answer `waiting` with `poll_after_ms` is no judgement: it carries the `held_back` (ML-16) of the ticket's last judgement when the hub made that one after an answer, so no answer gave it yet; else it carries none and the runner keeps the last one it got.
  Since #4170 the answer `waiting` of a `poll` before the ticket's retry time carries it in the same way.
- While a release request holds the caller's device closed, this answer to an open ticket whose row is free, or to the first poll that opens it, carries `rollout` as a judgement does (`PR-3021-WORK-START-ROLLOUT.md`), so a start whose polls meet a held lock is not ended for the rollout either.
- A final answer the hub found after an answer (`impossible`) comes with one of the next polls, in its form of before.
- A `poll` of a run ticket whose operation another ticket carries answers that ticket's attempt (`placed` with `duplicate` true) also while another transaction holds the placement lock, before the ticket's retry time as after it.
- The hub decides the time (rule E-76): today 250 ms for a new ticket, then as long again as the ticket is old, and 2,000 ms from that age on.
  A ticket that was judged before got 2,000 ms at once; since #4170 it gets 250 ms from the `poll` on that asks for its next judgement, growing in the same way.
  The runner asks the same ticket again after that time, never later than after its usual interval of 2 s and never sooner than after 50 ms.
- **Deploy order: the hub first, then the runners.**
  An older runner ignores the field and asks again after 2 s, so it collects the grant then; a new runner with an older hub gets no field and polls as before.
  The runner part raises the runner version (`runner_raises/PR-2805.json`, kind `rule`); the minimum does not rise.
