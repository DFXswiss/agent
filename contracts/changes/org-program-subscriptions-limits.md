# A limit of further subscriptions per agent program

The owner decision of 2026-12-24 (ADR-1882, "Design" point 1): an organization holds at most 200 further subscriptions of each agent program, counted apart, instead of 200 of both together.
The primary record of the second program is not counted, and a person's limit is unchanged.

- `common.json`, `error`: the reasons `first_program_full` and `second_program_full` of `size_exceeded` name the program whose limit is reached: `PUT /v1/subscriptions/{id}`, `PUT /v1/device/subscriptions/{id}`, `POST /v1/device-requests` with the `slot` of a new subscription, and the start and the item of a transfer.
  Before, `size_exceeded` came without a reason there.
- `api/org-credentials-rotate.request.json`: `records` takes up to 422 records (`maxItems`, 222 before): 200 further subscriptions of each program, 20 company GitHub records, the primary record of the second program and the KAS login.
- `api/org-subscriptions.response.json`: `addresses` names up to 401 subscriptions (`maxItems`, 201 before).
  `subscriptions`, `records` (200 each) and `program_records` (202) list one program each and stay.
- `subscription_transfer_item.further_kind` (hub migration `20261224204425_transfer_item_program`) is no part of an answer.

Roll-out: the hub first, then the agent tool and the web client; the switch `org_program_subscriptions` goes on in `stg` and `prd` only after both.
It also waits until #2714 is in `develop` and a rotation of 422 records and the list of 400 further subscriptions keep to 100 ms for every single request (ADR-1882, "Built: a limit per program" point 5).
Wherever the switch is on, an organization can reach that volume, and until #2714 is in, the rotation (up to 117.9 ms) and the list right after a restart (up to 125.7 ms, test run tr-935344490aab) can exceed 100 ms there.

- An older agent tool or web client checks a body against its own contract.
  While an organization holds more than 200 further subscriptions of both programs together, its rotation of the organization's key (more than 222 records) and its read of the addresses (more than 201) fail there; below that nothing changes for it.
- An older client shows `size_exceeded` without naming the program.
- An older hub counts both programs together and refuses earlier; after a rollback the stored records stay and are read, and a rotation of more than 222 records is refused there until the hub is updated again.
- The runner needs no change for the limit: it counts no records, and its bound of open login flows is per person and kind already (200).
