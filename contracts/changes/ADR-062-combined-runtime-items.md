# Combined `runtime` items (ADR-062 section 3, 2026-12-31)

ADR-027 section 3 (description only, no change of shape or values).

- `api/public-vm-offers.response.json`: the description of `vm_billing_granularity` said that a VM is charged by items every 5 seconds.
  The runner still measures every 5 seconds, but combines consecutive intervals that differ in nothing else into one item of about 120 seconds (`agent_runner.billing.meter`).
  A VM is still charged by its held milliseconds.
- The outbox body `runtime` (`outbox/objects.json`, `body_runtime`) is unchanged: it already takes an interval of up to one hour, so hub and runner may be updated in any order.
  Superseded before a release by [ADR-062-ticks-of-a-runtime-item.md](ADR-062-ticks-of-a-runtime-item.md): a combined item keeps its measurements, and only a hub that takes them gets one.
