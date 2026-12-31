# ADR-4753: An operations page of stored items

Status: Accepted (2026-12-31), on the order of the platform's owner: the platform shows its own operation on one page, on top of the monitoring it has.

- [KONZEPT](../KONZEPT.md): [E-101](../KONZEPT.md#e-101), [E-105](../KONZEPT.md#e-105), [E-66](../KONZEPT.md#e-66)
- Deviates from DESIGN.md: no
- Summary: Every item of the operation is one stored row with its state, its colour and the end of its validity; one job collects what the hub knows already, one route reads the rows, one content-free frame tells an open page that something changed.

(Numbered after its pull request, `adr/README.md`.)

## Context

- What says whether the platform runs well is spread over the platform overview, two health routes, the alert rules and the log store.
- Each of these has a rule for its state already.
  A second monitoring beside them would soon contradict them.
- The repository is public: which devices and hosts exist may stand only in the hub's database.

## Decision

1. **One table for every kind of item.**
   `hub.ops_item` holds one row per item under the contract of [08-monitoring.md](../spec/08-monitoring.md) §8.1.
   `kind` and `state` are bound by their form only, so a further writer adds a kind without a migration and without a change of the page.
2. **The hub gives an existing state a colour and finds no state of its own.**
   A device has the state of the platform overview (`fleet_state`), the volume the thresholds of its alert rules, the backup and the waiting subscriptions the states of their health routes.
3. **The colour is stored with its end, and old data is never green.**
   The writers turn expired rows grey, the route serves an expired row grey, and a page that stays open turns it grey at its `stale_at`.
   E-101 forbids a request to work out a state.
   Comparing the stored end with the clock is none: the route of the platform overview does the same with the age of its stored answer (`outdated`).
4. **The numbers per colour and the order are stored.**
   The writers keep the row `summary` with the items in one transaction, under one advisory lock, and the rank of a colour is a generated column.
5. **A change is an event.**
   It wakes the collection after its commit, and the frame `platform_operations` goes to the people with a live platform role.
   The interval of 15 seconds only renews measurements.
   A renewed measurement of the same state sends no frame but moves the end of the colour, so a shown page reads once more five seconds before the first end it knows.
6. **Two pages.**
   The landing page shows the numbers and the ten worst items, the list page every item by kind, as the rules of the calm pages want it.
7. **No feature switch.**
   The page is on wherever the hub runs this version.

## Consequences

- Without a row the page shows its empty state; nothing in the repository fills the table.
- A stopped hub or database stores nothing, and what it stored turns grey within a minute.
- The rows are derived: a writer overwrites its item and removes the row of an item that is gone, no export carries the table, and the next passes fill it.
  What the states are derived from keeps its history where it is.
- The pause of a device by a production release is made by a command outside the hub's process and is shown up to 15 seconds later.

## Alternatives considered

- **Work the items out with the request**: E-101 forbids it, and a request would wait for the log store.
- **Keep the stored colour without an end**: a stopped job would leave its last green for good.
- **A row per colour count, counted by the page**: neither a request nor a client counts (E-101).
- **Let the page ask every few seconds, as the platform overview does**: E-105 wants the event.
- **One job for everything**: a log store that answers slowly would hold up the state of the devices for up to 20 seconds.
