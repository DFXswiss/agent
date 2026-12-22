# ADR-1085 run disk – contract changes

ADR-027 section 3.
[ADR-1085 addendum of 2026-12-22](../../docs/platform/adr/1085-vm-sizes-are-cpu-packages.md#addendum-2026-12-22-a-test-or-ci-vm-has-a-capped-disk):
a test or CI work VM has the disk `run_disk_gib` of its device's class, whatever its cores, as a real cap of its disk.
Additive.

## The catalogue

- `vm/packages.json`: every class names `run_disk_gib` (15 on M6 and M5), the disk of every test and CI work VM of the
  class in GiB; the one place of that size (the hub's and the runner's copies are byte copies).
  The measured maximum of the test and CI VMs must confirm it; a larger measured value raises it here.

## The work start

- `api/device-work-start.request.json`: the optional `purpose` (`work`, `test_run`, `ci`, the purposes of ADR-1836).
  The hub's need of a `test_run` or `ci` start is the class's `run_disk_gib`, of every other start the disk of its
  cores; without `purpose` every start is a `work` start, also of the kind `ci`: an older runner sends none, and so
  does an image build (point 7 of the ADR-1085 addendum of 2026-12-22); both clone the disk of their cores, which the
  hub (deployed first) must reserve.
- An older hub refuses the field (the request takes no other field): the hub first, as with every change of the
  device API.

## The result of `test.run`

- `ops/objects.json#/$defs/test_run_reason`: the reason `disk_full` (state `failed` or `timed_out`): the job ended with
  no available block on its VM's root file system or task volume.
- A guest before the guest change `ADR-1085-RUN-DISK` gets the reason null instead (`without_disk_full`).

## The event `ci.check`

- `events/objects.json`: the reason `disk_full` of a check that ended `failed` or `timed_out` on its VM's full disk;
  the status of the check names it (`failed in 3m02s (disk_full)`), and so does the `ci.job` audit row of its end.
