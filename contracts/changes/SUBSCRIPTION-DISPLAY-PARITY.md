# The quotas and the model figures of every provider

Additive change of two answers and the meaning of three fields of a third.
Every registered kind of subscription (`contracts/subscriptions/kinds.json`) is shown with the same fields.

- `api/objects.json` `own_quota`: the quotas of the caller's own subscription of one provider: `provider`, `windows`, `unreadable`, `limited`.
- `api/me-quotas.response.json`: optional `providers`, one `own_quota` per registered kind.
- `api/org-quotas.response.json`: the same optional `providers` in `own`.
- `api/org-models.response.json`: `label`, `retires` and `max_output` come from the model catalog for a model of every provider family.
  A model the catalog does not name keeps its id as its name and null for the two others.
- `model-catalog.example.json`: the models of the family `openai` have a label, and `gpt-5.2-codex` its end date.
- `api/org-models.response.json` and `api/config.response.json`: from its end day (`retires`) on a model of any provider is no longer among the models; the first names it under `withheld` with the reason `retired`.
- `api/objects.json` `session_row`, `session_binding` and `start_session`, and `totals.models` of `api/session-starts.response.json`: optional `model_label`, the name of the model in the hub's catalog, for a model of every provider; null for one the catalog does not name.
- `api/device-state.response.json`: `model_id_pref`, `binding.model_id` and `program.model_id` never name a model its provider retired.
  The `binding` of a session of a further agent program names the model of `program.model_id`, whatever model its first report bound it to.

`providers` is whole in every answer, also in one page of `quotas` or with `limit`.
The fields beside it stay as they were: they name the one kind whose reading is kept with its owner, for the clients of before this change.
An older client ignores `providers`; a newer one reads its absence as an answer of an older hub.
The subscription-only field `limited` is new for `GET /v1/me/quotas` and has the form it has in `GET /v1/orgs/{org}/quotas`.
`unreadable.since` in `providers` is the first refused reading in a row for every kind; until now it was the newest one for a kind whose reading is kept with its record.
In `providers` `limited` names only a limit that still holds, for every kind alike.
Without a current primary record of a kind `providers` names no window, no refusal and no limit for it, also when a reading of a deleted one is still kept with its owner; the fields beside it are unchanged there.

A device that announces the feature `login.program_options` without `login.program` lacks the login program of the second agent program.
The clients name the cause `login_cli_missing` for it, as for a device that announces `login.cli_missing`; no feature is new, and an older runner, which announces neither, reads as outdated as before.
