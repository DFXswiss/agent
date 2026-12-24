# An organization's subscriptions of the second agent program by ID

ADR-1882 as amended on 2026-12-24: an organization may hold several `openai_subscription` records, and each is managed by its ID with the rights and forms of its first-program subscriptions.
The feature switch `org_program_subscriptions` (`dev` and `local` on, `stg` and `prd` off) guards one act alone, the creation of a further record.

- `GET`, `PUT` and `DELETE /v1/subscriptions/{id}` and `GET /v1/subscriptions/{id}/limits` take an organization's `openai_subscription` record, the primary one included, for every active admin of it; a person's own one stays behind `/v1/me/credentials`.
  A `PUT` that creates a further one is `400 request_invalid` at `/record/header/kind` while the switch is off, and at `/org_id` without an organization; it takes no `use`.
  A `DELETE` is possible at any time, whatever a switch says.
- `api/org-subscriptions.response.json`: `program_records` lists every record of the kind, at most 201, the primary one first, and after them the organization's KAS login (`maxItems` 2 to 202); each row of a subscription keeps `kind` and `record` and adds the optional fields of a first-program row.
- `credentials/openai_subscription.json`: optional `name`, `note` and `email`, and the value `logged_out` of `relogin`, the form of a record an admin logged out.
- `requests/program.login.request.json`: optional `subscription_id`, `name` and `note`; without `subscription_id` the login is the owner's primary record's, as before.
- `api/requests-create.request.json`: the `slot` of a `program.login` that names a subscription is that subscription's ID (no field changes).
- `api/device-subscriptions-list.request.json`: optional `kind`, `claude_subscription` without it; its response lists up to 201 rows.
- `GET` and `PUT /v1/device/subscriptions/{id}` take a further `openai_subscription` record of an organization; the primary one stays behind `/v1/device/credentials/{owner}/{kind}`, which refuses a `program.login` whose `slot` names another record (`400 request_invalid`, `/record/header/id`).
- `api/config.response.json`: the feature `org_program_subscriptions`.

Roll-out: update the hub first, then the runners, then the agent tool and the web.
The switch goes on in an environment only once every device that holds an organization's credential key announces `model.program_records`.

- An older hub answers `404 not_found` for an `openai_subscription` record at the routes by ID and one row of `program_records` without metadata; it refuses the query field `kind` with `400 request_invalid`.
  A runner that asks for the kind therefore needs a hub it knows to serve it; the runner's part raises the announced level for that ([org-program-records-runner.md](org-program-records-runner.md), `subscriptions.api` 9).
- An older runner keeps the primary record alone, through the routes it knows, and is unchanged by this; its list of subscriptions, without `kind`, names no record of the second program.
- An older runner would store a login that names a subscription in the primary record: the hub refuses such a login for a device that does not announce `model.program_records` with `409 peer_outdated` and the device in `detail.devices`, before anything is stored or sent.
  The runner of [org-program-records-runner.md](org-program-records-runner.md) announces it.
- An older runner that writes a new login of the primary record drops its `name`, `note` and `email`, which it does not know; a renewal keeps the fields it read.
- An older agent tool, web client or runner checks a body against its own contract: a record with `name`, `note`, `email` or `relogin` `logged_out` does not pass there.
  It shows such a record as one that cannot be read and serves nothing from it; no client writes these fields yet, and the tool and the web that write them come after the runners.
- An older agent tool reads `kind` and `record` of each row of `program_records`, so its rotation of the organization's key carries every record, and its list shows each one.
- After a rollback the previous hub code keeps the further records untouched; it cannot remove them, and a rotation of the organization's key is refused with `409 version_conflict` there while one exists, because its list does not name it.
