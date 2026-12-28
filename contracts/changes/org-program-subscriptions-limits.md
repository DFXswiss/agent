# A limit of further subscriptions per agent program

The owner decision of 2026-12-24 (ADR-1882, "Design" point 1): an organization holds at most 200 further subscriptions of each agent program, counted apart, instead of 200 of both together.
The primary record of the second program is not counted, and a person's limit is unchanged.

- `common.json`, `error`: the reasons `first_program_full` and `second_program_full` of `size_exceeded` name the program whose limit is reached: `PUT /v1/subscriptions/{id}`, `PUT /v1/device/subscriptions/{id}`, `POST /v1/device-requests` with the `slot` of a new subscription, and the start and the item of a transfer.
  Before, `size_exceeded` came without a reason there.
- `api/org-credentials-rotation-records` and `api/org-credentials-rotation-finish` (new): `POST /v1/orgs/{org}/credentials/rotations/{id}/records` takes one part of at most 100 records, `POST .../finish` switches the key and every uploaded record at once.
  An organization with both programs full has 422 records: 200 further subscriptions of each program, 20 company GitHub records, the primary record of the second program and the KAS login.
  A part's body holds at most 1 MiB, the default of every route, and one rotation at most 4 MiB of ciphertext over all of its parts: the part that passes this is `size_exceeded` with the new reason `rotation_too_large` of `common.json`, and neither the upload nor the organization changes.
  That is more than the rotation in one request ever took: its body of 4 MiB held about 3 MiB of ciphertext.
- `api/org-credentials-rotate.request.json`: `records` kept its 222 (`maxItems`) at first; more are `size_exceeded` with the new reason `rotation_in_parts` of `common.json`, and more than the 422 an organization can hold `request_invalid`.
  Since 2026-12-27 the records of one request hold at most 1 MiB of ciphertext together (characters of base64url); more is `size_exceeded` with the same reason, since a body of 4 MiB took over 100 ms.
  Since the same day one request holds at most 100 records (`maxItems`), as many as a part: with 222 it still took up to 122.3 ms.
- `api/org-subscriptions.response.json`: `addresses` names up to 401 subscriptions (`maxItems`, 201 before).
  `subscriptions`, `records` (200 each) and `program_records` (202) list one program each and stay.
- `subscription_transfer_item.further_kind` (hub migration `20261224204425_transfer_item_program`) is no part of an answer, and neither is `org_rotation_record` (`20261225014115_org_rotation_record`), the table of the uploaded records.

Roll-out: the hub first, then the agent tool and the web client; the switch `org_program_subscriptions` goes on in no staging or production environment before both.
It also waits until #2714, the rotation in parts, is in `develop` and a run with 422 records shows the rotation and the list right after a restart within 100 ms (ADR-1882, point "The switch").
A third condition was the change `org-subscriptions-unchecked.md`: with it the list checks no signature in the request any more, also not for records beyond the 8,192 checks the hub keeps or right after an author's signing key changed (ADR-1882, "Built: a limit per program" point 7).
The owner lifted it on 2026-12-26 for the activation of #2800, which came before that change; `src/agent_hub/features.json` holds the current values of the switch.
Wherever the switch is on, an organization can reach that volume, and until #2714 is in, the rotation (up to 117.9 ms) and the list right after a restart (up to 125.7 ms, test run tr-935344490aab) can exceed 100 ms there.

- An older agent tool rotates an organization with at most 100 records and 1 MiB of ciphertext as before.
  With more of either it gets `size_exceeded` `rotation_in_parts`, or its own contract check refuses the body, and nothing changes: update the agent tool.
  An older tool or web client also fails to read more than 201 addresses.
- A newer agent tool uploads in parts only above 100 records or 900 KiB of ciphertext, so it works with an older hub up to there; an older hub does not know the new routes (`404`).
- The web client rotates no records of an organization; it makes only the first epoch.
- An older client shows `size_exceeded` without naming the program.
- An older hub counts both programs together and refuses earlier; after a rollback the stored records stay and are read, and a rotation the agent tool sends in parts waits there until the hub is updated again.
- The runner needs no change for the limit: it counts no records, and its bound of open login flows is per person and kind already (200).
