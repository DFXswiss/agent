# PR-3021-WORK-START-ROLLOUT – a start that waits during a rollout is not ended for it

Spec: `docs/platform/spec/03-api.md` section 6.1, `docs/platform/spec/13-work-vm.md` section 2, ADR-075 addendum 12.

- `POST /v1/device/work-start` (`api/device-work-start.response.json`): the answers `waiting`, `unplaced` and `moving` gain the optional added field `rollout`, always `true` when present.
  The hub sends it with a judgement of the ticket while a release request holds the caller's device closed, for at most 60 minutes of that pause.
- The hub does not end such a ticket; its backstop (300 s) counts anew from the last answer of that kind.
- The runner counts its own queue deadline (`decisions.queue.workvm_s`) from the last answer that carries the field.
  It judges nothing itself (rule E-76).
- **Deploy order: the hub first, then the runners.**
  An older runner ignores the field and keeps its deadline; a new runner with an older hub gets no field and behaves as before.
