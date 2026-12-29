# The name of a model beside its figures and in the sessions of a pull request

Additive: one optional field in the rows that named a model by its ID alone.

- `api/objects.json` `pr_involvement_session`: optional `model_label`, in the answers of `GET /v1/me/pr-involvement` and of `GET /v1/workgroups/{wg}/pr-involvement/{epoch}/{tag}`.
- `api/task-consumption.response.json`: optional `model_label` in `models` and in a session, also in `api/task-consumption-sessions.response.json`.
- `api/org-costs.response.json`, `api/org-costs-person.response.json` and `api/org-costs-value.response.json`: optional `model_label` in `models`.

`model_label` is the name of `model_id` in the hub's model catalog, the same field for a model of every provider.
It is null without a model and for a model the catalog never named.
The hub keeps the names in its database (`hub.model_name`, filled from the catalog at its start) and reads each with the row that names the model, so the field costs no statement of its own.
A model that left the catalog keeps its name.

A client shows the name and falls back to the ID without one, also with an older hub, which sends no such field.
Keys, orders and cursors stay the ID.
An older client ignores the field.
The agent tool names it as `model_label` in the sessions of `pr show`, null from an older hub.
