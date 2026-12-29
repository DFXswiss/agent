# Quotas by record – contract changes

ADR-027 section 3 (additive); ADR-1892 section 6i.
Without a feature switch.

`GET /v1/me/quotas` and the part `own` of `GET /v1/orgs/{org}/quotas` showed one subscription of the caller: the primary one of the first program.
Both now name every own subscription by its record ID, of either program, in one form.

## Changed

- `objects.json#/$defs/own_subscription_quota`: new, `{subscription_id, provider, windows, unreadable, limited}` of one record.
- `api/me-quotas.response.json`: optional `subscriptions` (at most 401) and `subscriptions_total`.
- `api/org-quotas.response.json`: optional `own.subscriptions` and `own.subscriptions_total`, in the same form.

## What a client must know

- The list holds the records "My subscriptions" lists, by ID; a person without one gets an empty list.
- `windows` is empty while nothing is read of the record; `unreadable` says since when its provider refuses the read.
- `quotas`, `unreadable` and `own.windows`, `own.unreadable`, `own.limited` keep their meaning: they are those of the one record a form without an ID means.
- `limit` gives at most that many rows with `subscriptions_total`; without it the list is whole.
  A later page of `GET /v1/me/quotas` (`before`) pages the windows alone and has no `subscriptions`.

## Compatibility

- An older client ignores the new fields.
- An older hub sends none of them: the web and the agent tool then show the one subscription of the former fields.
