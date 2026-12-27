# A wait for a person stands only in the hub

ADR-1517 section 8.

- `api/device-operations.request.json`: `label_ci` gains the optional `person`.
  It is true when the labels of the operation name `waits-for:<login>`; a runner sends it only to a hub with `limits.api` 19 or later.
  The hub refuses such an operation with `label_forbidden`.
- `api/device-operations.request.json`: `notice_record.waits_for` is always null from a runner of this version.
  A hub of this version stores no notice that names a login (`notice_facts`); the field stays, since older runners send it.
- `ops/objects.json#/$defs/pull_notice` and the parameters of `github.update_pull_request`: `notice` goes only with a `github.update_issue` that closes a pull request.
- `api/device-operations.response.json`: the reason `waits_for` keeps its name and names the hub's own row.

A runner of this version leaves `person` out toward an older hub, so both sides may be updated in either order.
