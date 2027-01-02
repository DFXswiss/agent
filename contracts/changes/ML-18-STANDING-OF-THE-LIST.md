# ML-18 – the list of the held placements answers how each stands

Spec: `docs/platform/spec/03-api.md` section 6.1, `docs/platform/spec/13-work-vm.md` section 8.

- The answer to the body `{held}` of `POST /v1/device/work-placements/cancel` gains `standing`: `[{placement_id, placement_state, reason}]`, the word the poll of the closed work start gives on each named placement.
- It leaves out a placement whose poll has something to judge: its VM starts or resumes, its target fell silent past its lease, or its session or task is over.
- A runner sends the list at the beginning of its round and polls only the placements the answer left out, and those whose VM it stopped or resumed meanwhile.
  Before, it polled every placement it held once a minute, one request each.
- A runner of an older release ignores the field and polls as before; an older hub answers without it, and the runner polls every placement.
