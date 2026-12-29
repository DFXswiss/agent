# ML-16-WORK-START-HELD-BACK – a waiting work start names why it waits

Spec: `docs/platform/spec/03-api.md` section 6.1, `docs/platform/spec/13-work-vm.md` section 2, `contracts/changes/WORK-DISK.md`, ADR-2020 (package ML-16 of `docs/platform/runner-host-inventory.md`, defect c of its section "Placement of work on any device").

- `POST /v1/device/work-start` (`api/device-work-start.response.json`): the answer `waiting` of a judgement of a start of the kind `work` or `ci` gains the optional added field `held_back` (a new last branch of the answer's `oneOf`, which takes the state `waiting` from the first branch, so every answer valid before stays valid and nothing else is new):
  - `reason`: the reason the hub records on the ticket (`hub.work_start.reason`: `turn`, `busy`, `disk` or `refused`);
  - `disk`, `memory`, `cores`: the start's need and what the caller's device has by the figures the judgement read - the disk a new work VM may still be promised there less what the hub granted since its measurement (`need_mib`, `free_mib`), the free RAM (`need_mib`, `free_mib`), and the cores asked and those of the device (`need`, `device`); a figure the device does not report is null;
  - `short`: those of `disk`, `memory` and `cores` whose figure is below the need, `disk` also whenever the reason is `disk`;
  - `message`: one sentence for the session, at most 400 characters.
- The answer `moving` and the answers of a `test.run` carry no `held_back`, as before.
  A poll answered before the ticket's retry time carried none either; since #4170 it carries that of the ticket's last judgement (`ML-19-WORK-START-POLL-AFTER.md`).
- A placed start (ML-18, `agent_hub.workplace.store.dispatch`) carries it as well since the follow-up of the reviews of #2233.
  Its `reason` (`turn`, `busy`, `disk`, `refused` or `ineligible`) was judged over every eligible device of the workgroup, and the sentence says so.
  `disk`, `memory`, `cores` and `short` stay the caller's device's, each figure null where the judgement read none of the caller (its `turn`, or a caller that is no candidate of its workgroup).
  The field is the same optional one, so no answer valid before becomes invalid; while `work_vm_anywhere` is off no answer takes this path.
- The figures come from the rows the judgement read already: no statement more on the route (ADR-1191).
- The runner passes it on and judges nothing (rule E-76): it keeps the last `held_back` of its ticket, writes its reason as `held_back=<reason>` into `runner.workvm start_phases` and `runner.alert workvm_start_wait` (the hub's `refused` keeps the reason of the device's own check), and shows the sentence to the session in place of "Waiting for central VM assignment".
  A reason outside `^[a-z][a-z0-9_]{0,63}$` is not written into a log line.
- **Deploy order: the hub first, then the runners.**
  An older runner ignores the field (it reads only `state`) and logs and shows as before; a new runner with an older hub gets no field and logs and shows as before.
  The runner part raises the runner version (`runner_raises/PR-2233.json`, kind `rule`); the minimum does not rise.
