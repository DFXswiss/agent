# One notification for several subscriptions of an organization – contract changes

ADR-027 section 3.
An admin whose organization has several subscriptions that need a person at the same time gets one notification `subscription.attention` instead of one per subscription.

## API (`api/objects.json`)
- `notification_ref`: `subscription.attention` also has the form `several:<organization ID>:logins`; the pattern admitted it already.
- `notification_detail`: new form `{several}`, the ID of that organization.
- `notification_target`: kind `subscriptions` may name `org`; it opens the list of the organizations' subscriptions that wait for a person.
- No new kind, and the forms of one subscription stay as they are.

## Stream (`ws/sse/objects.json`)
- `data_notification` carries the same row.

## Older clients and hubs
- A web client of before shows the sentence of a needed login and opens the subscriptions.
- A hub of before reads a stored row of the new form as one about a subscription with the organization's ID: its link names that ID as a subscription, so it opens the list of the subscriptions and no login.

## Fixtures
- `api/notifications-list.response/valid/every-kind.json`: a row of the new form.
- `ws/sse/notification/valid/subscription-attention-several.json`.
