# Runner logic inventory: additions for an admin's private organization

Pull request #1907 ([ADR-1907](../adr/1907-an-admins-private-organization-uses-the-organizations-accesses.md)) lets the runner and the central relay admit an order of an admin's private organization on a subscription of an organization its owner is an active admin of, behind the switch `admin_private_accesses`.
A review counted that check as a new admission rule on the device under rule E-76 (`REVIEW.md`, "A device decides nothing").
The owner decided on 2026-12-22, verbatim: "agent#1907: yes, runner and central relay keep their admission check of a private-organization order, as a check against a dishonest hub; record it."
It is recorded here with the verdict `stays` under [ADR-820](../adr/820-a-device-decides-nothing.md) section 3 point 3.
Line numbers refer to the head of #1907 that adds this file.

## Modules

`src/agent_runner/orgs/book.py` | AP-01
`src/agent_runner/model/hosted.py` | AP-01
`src/agent_runner/model/ordered.py` | AP-01
`src/agent_runner/relay/resolver.py` | AP-01
`src/agent_runner/relay/tasks.py` | AP-01

## Items

### AP-01  The admission of an order of an admin's private organization
- where: `src/agent_runner/orgs/book.py` `admin_member` (411); `src/agent_runner/model/hosted.py` `admin_private_on` (89), `admin_orgs` (96), `private_served` (116), read by `served_for` (130) for the runner's check of an order.
  The device's direct path of the organization's subscription of the second program: `src/agent_runner/model/ordered.py` `_program_org` (171), which asks `_served_opened` (221) after the session's own organization.
  The relay: `src/agent_runner/relay/resolver.py` `ExecutorResolver.served` (81), used in `ExecutorResolver._ordered_shared` (149) for the organization's subscription of the second program and in `ExecutorResolver._shared` (199) for a further subscription; `src/agent_runner/relay/tasks.py` (88) binds `served` to `private_served`.
- names: none the guard's scan flags (`admin_member`, `admin_private_on`, `admin_orgs`, `private_served`, `_served_opened` and `served` have no shape of a decision).
  So `tests/platform/runner_decisions/stays.json` holds no entry for them, and the module table names AP-01 for the five modules.
- kind: admit, policy-check
- decides: whether the runner and the central relay admit an order of a session of a private organization P on a record released for another organization X, or on X's own subscription of the second program (`openai_subscription`, ADR-1882 as amended), opened with X's credential key only when the opening device's cached record of X is exactly the ordered one.
  Only while the hub's device state names `subscriptions.admin_private` true and the device's verified logs make P private with the session's owner as its only active user member and the owner an active admin of X, which the device acts in.
  The hub's row must still release the record for X and the sealed use must still allow X (`sealed_allows`); otherwise the order is refused as before (`not_released`, `sealed_use`).
  X's subscription of the second program has no sealed use: the session's own organization is asked first, exactly as before, and X's record serves only while the opening device holds X's credential key and the cached record has the ordered ID; otherwise `unreadable` or `missing` as before.
  This part was added on 2026-12-23 on the same ground: the owner's decision of 2026-12-22 covers the admission check of a private-organization order, and the coordinating session extended the one rule to X's subscription of the second program by the owner's order of 2026-12-21 (ADR-1907).
  Develop's amendment of ADR-1882 of the same day moved the opening of that record from the relay to the session's device (`_program_org`), so the device's direct path carries the same check.
- inputs: the hub's device state (`subscriptions.admin_private`), the device's verified membership and platform logs (`OrgBook`), the hub's rows of the shared records, the record's sealed use; for X's subscription of the second program the opening device's cached record of X and X's credential key.
- hub knows today: everything it needs to decide; it chooses and orders the record by the same rule (`agent_hub.subscriptions.shared.PAIRS`, `ON_DEVICE`, `RELAY_ADMITS`), only to a device that announced `model.admin_private`.
  The device's check only refuses an order its verified logs do not entitle.
- two devices differ: only where their verified logs differ, which the hub's order already takes into account (`ASSIGNED`, `EXECUTOR_OUTSIDE`).
  A device that does not act in X, or an executor that is no member of P or X, refuses; it never admits what the hub did not order.
- verdict: stays
- why: a check that protects the device from a dishonest hub against its verified logs (ADR-820 section 3 point 3, zero trust), kept by the owner's decision of 2026-12-22.
  A hub that orders a record of an organization the owner is no admin of, or for a session that is not the owner's private one, gets a refusal instead of a use of a member's subscription.
  The relay's part runs on the central executor, which is central and no device in the sense of ADR-820 section 1; it is recorded here because its code is in `src/agent_runner` and shares `admin_orgs`.
- adr538: -
- risk: medium
