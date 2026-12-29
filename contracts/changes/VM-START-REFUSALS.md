# VM-START-REFUSALS – why the hub gave a test VM or work VM none, for the sessions of the workgroup

Spec: `docs/platform/spec/03-api.md` sections 6.1 and 8.1, `docs/platform/spec/02-data-model.md` (`work_start`), `docs/platform/adr/097-process-analysis.md` section 3.

- `common.json#/$defs/refused_vm_start` and `test_vm_device`: a start of a VM that has none, with the hub's last reason and the figures of that judgement, and a device of the workgroup as a target of its test VMs.
  Every field is required; what the hub did not keep is null.
  The figures are those of the asking device alone, while the reason of a start the hub places covers every device that may take it; `cores.device` is the device's total.
  The name of a device is null once it serves the workgroup no more, also when the organization lost the platform access by which the device joined, or when the certification its membership rests on ended.
  `takes_test_vms` is null where a cut list leaves it unknown.
- `GET /v1/device/workgroups/{wg}/operations`: the optional query parameter `view` (`refused_starts`, `devices`) and two more alternatives of the answer.
  Both name the workgroup (`workgroup_id`), and the runner refuses an answer that names another one or none.
  A request without `view` is answered as before.
- Platform tool `list_workgroup_operations` (`mcp/objects.json`): the optional input `view` and the same two answers.
  `reason` is a code of any name in the contract, so a hub that learns another reason needs no new runner or guest.
- The guest change `src/agent_guest/contract_changes/VM-START-REFUSALS.json` gives the guest its new contract version; the runner needs no gate of it, because it answers the views only to a call that named `view`, which a guest without the change refuses to send.
- **Deploy order: any.**
  An older guest refuses `view` and an older runner answers it `params_invalid`.
  An older hub does not know `view` and answers operations: the runner sees that the view is missing and answers `unavailable`, never an empty list.
  Starts judged by an older hub have a reason but no figures.
