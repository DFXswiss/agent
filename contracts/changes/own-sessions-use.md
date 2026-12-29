# The own sessions as a use

Owner decision of 2026-12-27: there is no primary subscription, every subscription of an owner is an equal record (ADR-1882, "Built: the own sessions as a use (2026-12-28)").

- `PUT /v1/subscriptions/{id}`: `use.orgs` may name the caller itself, a person.
  Such a record of either program serves every session of its owner, in whatever organization, and nobody else's.
- New optional field `use.own` (boolean): true on the write that adds this use, and on no other one.
  `400 request_invalid` at `/use/own` answers it when `orgs` does not name the caller, or for a record of an organization.
  It is no part of the mirror and is never answered.
- `subscriptions.shared` of the device state: to a device that announced `subscriptions.own`, `orgs` of a row may name the owner of the record, and records of a person that no organization may use are listed for it.
- New announced feature `subscriptions.own`: the runner opens such a record for a session of its owner.
  A fully configured central executor then announces 72 tokens; the hub now keeps up to 80 ([AGENT-FEATURES-BOUND](AGENT-FEATURES-BOUND.md)).

An older hub refuses `use.own` as an unknown field and stores nothing.
An older runner gets neither such a row nor such an order; the owner's marked record and the organizations' subscriptions serve there as before.
An older client that writes such a record without choosing a use sends the stored one again, which stays accepted without `own`.
