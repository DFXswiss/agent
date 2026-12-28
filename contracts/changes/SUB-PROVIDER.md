# SUB-PROVIDER – contract changes

ADR-027 section 3 (additive); ADR-1882 as amended on 2026-12-27.
Every list of subscriptions names the provider of each entry in the one field `provider`, as the summary and `shared` of `GET /v1/me/subscriptions` already did.

The value is a provider family (`objects.json#/$defs/provider_family`).
A subscription has one of two: `claude` for a `claude_subscription` record, `openai` for an `openai_subscription` record.

- `objects.json#/$defs/subscription_row`: optional `provider`, in every row of `subscriptions` of `GET /v1/me/subscriptions` and of `GET /v1/orgs/{org}/subscriptions`.
- `api/org-subscriptions.response.json`: optional `provider` in every row of `program_records` that is a subscription; the `kas` record is none and has no provider.
- `objects.json#/$defs/session_subscriptions`: optional `provider` in every entry of `served` and in `current`, so in `GET /v1/sessions/{session}` and in every session row of `GET /v1/tasks/{task}/consumption`.
- `api/org-subscription-transfer-create.response.json` and `api/org-subscription-transfer-get.response.json`: optional `provider` in every entry of `items`, null when the record no longer exists.
- `api/subscriptions-usage.response.json`: optional `provider` in every entry of `subscriptions`, also of another owner's subscription.
- `objects.json#/$defs/subscription_meta`: optional `provider`, in every row of `GET /v1/device/subscriptions`.
- `api/org-costs-value.response.json`: optional `provider` in every entry of `subscriptions`.
- `api/org-costs-value-settings.response.json` and `api/org-costs-value-settings-put.response.json`: optional `provider` in every entry of `assignments`, null when the record no longer exists.
- `api/subscriptions-usage.response.json`: optional `provider` in every subscription of a person (`people[].subscriptions[]`), as in its entry of `subscriptions`.
- `objects.json#/$defs/session_access_candidate`: optional `provider` in `chosen` and in every entry of `candidates` of `subscriptions.decision` of `GET /v1/sessions/{session}`, also of one listed without a name, null when the record no longer exists.
- `objects.json#/$defs/operator_subscription`: optional `provider`, in every entry of `operator.subscriptions` of `GET /v1/orgs/{org}/quotas`, always `claude`, from a hub that still lists token files (`contracts/changes/ADR-538-no-token-files.md`: that list is always empty now); the `entry` of an account of the summary has none, since the account names its provider beside it.
- `api/subscriptions-summary.response.json`: optional `provider` in every entry of `subscriptions` of a category (`sections[].subscriptions[]`) and of a provider in it (`sections[].groups[].subscriptions[]`), in both variants, as in the entry of the same `key` in the variant's `subscriptions`.
  The lists of bare keys (`orders`, `held`, `owner_requests`) stay as they are: they order or name entries of that list.
- The usage page and the AI value overview of the web say "Provider not reported" when an older hub names none: they guess no provider.

The agent tool's own answers name it as well, without a further field of the hub:

- `subscriptions summary`: every subscription of `accounts`, of `not_recovering` and of `owner_requests`, and of `held` of `subscriptions history --preview`, by the `provider` of its item of the hub's summary, else of its entry in `subscriptions list`.
- `subscriptions mailbox --from-kas`: new `unverifiable_subscriptions` (`{id, provider}`), the subscriptions among the record IDs of `unverifiable`, which stays as it is.
- `subscriptions addresses`: every entry of `written` and `skipped`, by the `kind` the hub names for the record, null for a kind the tool does not know.
- `subscriptions add-many`: every result, by the provider its entry chose (`contracts/changes/PR-3379.md`; before that change always `claude`).

The web names it in the list "Needs a decision" of the subscriptions that need their owner and in the progress of "Add several subscriptions".

An older hub sends none of them.
The agent tool then names `claude` for an own row, whose list holds records of the first program only, and `null` for a shared one; the web shows `Claude`, as before.
For a subscription that served a session the tool then names `null`, whoever owns it, and the web says that the provider is not reported: an older hub counts the use of both programs' subscriptions, so neither guesses one.
The same holds for the subscriptions a decision looked at, for the entries of `subscriptions usage` and those of a person, and for `moved` and `items` of `subscriptions transfer`, which name the provider of the hub's items.
Older clients and runners ignore the field: every agent tool since `shared` exists (ADR-703) checks named fields of a row only, so it takes a row with `provider`.
So neither side has to be updated first.
