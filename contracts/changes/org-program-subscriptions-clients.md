# An organization's subscriptions of both agent programs in the clients

ADR-1882 as amended on 2026-12-25: the agent tool and the web add, list, name, log out, move and remove an organization's subscriptions of both agent programs alike, each by its record ID.

- `POST /v1/orgs/{org}/subscription-transfers` and its items move a person's own `openai_subscription` login also to an organization that holds one already: it becomes a further record there, with the same ID.
  What it becomes is judged again when the item is written: the primary record while the organization holds none, else a further one.
- A further record counts against the 200 of its program, for the start with the pending items: `400 size_exceeded` with the reason `second_program_full`.
- While the switch `org_program_subscriptions` is off, a move to an organization that holds a login stays `409 conflict` with the reason `exists`, for the start and for the item.
- The way back takes a further record as well as the primary one, only from the person who moved it there; at the person it is the primary record again.
  A person holds one login of the kind: a job back beside an own one, or with two of them, is `409 conflict` with the reason `exists`.
- `objects.json#/$defs/shared_subscription_row`: optional `provider`, the provider family of the subscription's agent program, in every row of `shared` of `GET /v1/me/subscriptions`.

Roll-out: update the hub first, then the runners, then the agent tool and the web.

- An older hub answers `409 conflict` with the reason `exists` for a move to an organization that holds a login, and `400 request_invalid` for the way back of a further record; the clients show the refusal and nothing moves.
- An older hub names no `provider`; the web then shows such a row as one of the first program, as before.
- An older agent tool moves its caller's own login as before and may now make it a further record; it knows the organization's first record of the kind alone, so its way back of a further one ends without a move, and an updated tool moves it.
- A runner that does not announce `model.program_records` reads the primary record alone: a further record made by a move is served and renewed only by runners that announce it, as every further record.
