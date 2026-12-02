# VM-QUEUE – the VM start queue of a device for platform admins

Additive changes (ADR-027 section 3). Work in progress: this note grows with the pull request that adds the device
utilization page for platform admins (RAM | CPU per device and the VM start queue, 06-web.md, 08-monitoring.md).

- The runner reports the requests that wait in its VM start queue (work VMs and session VMs) with the device sample:
  kind, task, requested size, the time each entered the queue and the reason it waits. No name, no title, no text.
- The hub stores the newest queue of every device with that sample and serves it to platform admins only, together with
  the device utilization; a device without a report reads "not available", never an empty queue.
