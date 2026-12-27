# Runbook: prove that a VM left nothing on a runner device

Scope: the measured proof of rule [E-96](../KONZEPT.md#e-96) (amendment of 2026-12-26): a runner device looks the same after every VM.
`scripts/device_state.py` records the state of a device before a VM and after it ended and compares both; any difference fails.
Every step below only reads the device, and nothing is installed or left on it.

## 1. Before

1. Take a device that gets no other work during the measurement, else the difference belongs to the other VMs as well.
2. Read at the hub what it holds for the device (`<device>` is its ID).
   The figures are those the hub reserves by (`agent_hub.scheduler.diskroom`): the growth the device reported, its VMs, the disk of the starts granted in the last ten minutes, of the placed test runs, work VMs and image builds that still live, its sessions without a VM, and the disk of the stopped VMs a session starts again.
   The session VMs that the sessions without a VM still need are given in cores, from which their disk follows.
   The CI checks placed on the device reserve no disk and are counted, because their VMs run there.

   ```sql
   SELECT 'growth_mib=' || (d.capacity->>'disk_container_growth_mib')
     || ',vms=' || (SELECT count(*) FROM hub.vm v WHERE v.device_id = d.id AND v.state <> 'deleted')
     || ',starts_mib=' || (SELECT coalesce(sum(w.disk_mib), 0) FROM hub.work_start w
          WHERE w.caller = d.id AND w.granted_at > now() - interval '10 minutes')
     || ',runs_mib=' || (SELECT coalesce(sum(r.disk_mib), 0) FROM hub.run_placement r
          WHERE r.target = d.id AND r.state IN ('placed', 'accepted', 'running'))
     || ',work_vms_mib=' || (SELECT coalesce(sum(p.disk_mib), 0) FROM hub.work_placement p
          WHERE p.target = d.id AND p.state IN ('placed', 'accepted', 'running'))
     || ',images_mib=' || (SELECT coalesce(sum(b.disk_mib), 0) FROM hub.vm_image_build b
          WHERE b.device_id = d.id AND b.state IN ('placed', 'started', 'built'))
     || ',sessions_without_vm=' || (SELECT count(*) FROM hub.session s
          WHERE s.device_id = d.id AND s.vm_id IS NULL AND s.state IN ('requested', 'vm_assigning', 'vm_ready',
          'sandbox_ready', 'agent_starting', 'prompt_delivering', 'working', 'idle', 'resuming', 'stopping'))
     || ',pending_vm_cores=' || (SELECT coalesce(sum(p.cores), 0) FROM (
          SELECT g.session_vm_cpus * CASE WHEN coalesce((d.capacity->>'sessions_per_vm')::int, 0) <= 0 THEN 1
            ELSE ceil(count(*)::numeric / (d.capacity->>'sessions_per_vm')::int) END AS cores
          FROM hub.session s JOIN hub.wg g ON g.id = s.wg_id
          WHERE s.device_id = d.id AND s.vm_id IS NULL AND s.state IN ('requested', 'vm_assigning', 'vm_ready',
          'sandbox_ready', 'agent_starting', 'prompt_delivering', 'working', 'idle', 'resuming', 'stopping')
          GROUP BY s.wg_id, g.session_vm_cpus) p)
     || ',restarts_mib=' || (SELECT coalesce(sum(v.disk_gib), 0) * 1024 FROM hub.vm v
          WHERE v.device_id = d.id AND v.state = 'stopped' AND EXISTS (SELECT 1 FROM hub.session s
          WHERE s.vm_id = v.id AND s.state IN ('requested', 'vm_assigning', 'vm_ready',
          'sandbox_ready', 'agent_starting', 'prompt_delivering', 'working', 'idle', 'resuming', 'stopping')))
     || ',ci_checks=' || (SELECT count(*) FROM hub.ci_placement p
          WHERE p.target_id = d.id AND p.state IN ('placed', 'running'))
   FROM hub.device d WHERE d.id = '<device>';
   ```

   A device that reports no growth gives an empty answer; the script refuses it, and the measurement waits for a device that reports it.

3. Record the device with that answer as `<figures>`; the script goes through standard input:

   ```sh
   ssh <device> 'sudo /usr/bin/python3 - record --hub <figures>' < scripts/device_state.py > before.json
   ```

   `/usr/bin/python3` belongs to the Command Line Tools; on a device without them name the Python 3.12 of the runner by its full path.

## 2. The VM

Start one VM on the device, let it work, and end it.
Wait eleven minutes: a granted start counts at the hub for ten.

## 3. After

Repeat steps 2 and 3 of section 1 into `after.json` and compare:

```sh
python3 scripts/device_state.py compare before.json after.json
```

The exit code is 0 without a difference, 1 with one and 2 when a record is unusable.
Each line names the volume, entry, process, account, mount or figure of the hub that differs, with both values.

macOS writes to its own volumes at any time.
Take two records without a VM between them first; the largest change of a volume in them is the drift, which `--drift-mib <n>` allows for the volumes alone.
Use the second of them as `before.json`, so whatever the sign-in itself starts on the device is in both records.
The update service starts once a minute and ends again: a record taken in that moment names its process as a difference; take that record again.
Report the drift together with the result.

## 4. What still differs today

- The runner's PostgreSQL and its logs lie below the runner's home and grow while it runs; they are open deviations that ML-11 and ML-12 of [runner-host-inventory.md](../runner-host-inventory.md) remove.
- A stopped VM is a VM that has not ended (ADR-2020, O-2020-5): delete it before the second record.
