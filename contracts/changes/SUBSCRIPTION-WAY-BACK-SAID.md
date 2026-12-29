# SUBSCRIPTION-WAY-BACK-SAID – the way back of a login says what becomes of the own sessions

The decision is [ADR-1882](../../docs/platform/adr/1882-review-2-prefers-the-accepted-second-program-model.md), "The login of the own sessions moves for both programs", point 2.
ADR-027 section 2: additive, on top of [SUBSCRIPTION-LOGINS-CONTINUE](SUBSCRIPTION-LOGINS-CONTINUE.md), for both subscription kinds.

## Changed

- `PUT /v1/orgs/{org}/subscription-transfers/{id}/items/{subscription}` takes the optional field `own_words`: whether the sealed body holds a name, a note or a use.
  It goes only with `record` (`400 request_invalid`, pointer `/own_words`).
- A record that comes back to a person is a further one because of an outdated device when the item does not say `own_words`, and for a `claude_subscription` record also when it says `true`.
  An `openai_subscription` record whose item says `own_words` asks no device any more: no runner misread its primary record.
- The answer has the optional field `own_sessions` with the one value `false`: the record came back as a further one and the person holds no other login of its kind, so the person's own sessions have none.

## Compatibility

- An older hub refuses `own_words` (`400 request_invalid`, pointer `""`); the web and the agent tool write once more without it.
- An older client sends no `own_words`: its record of either kind stays a further one while a device is outdated, as before.
  It ignores `own_sessions`.

## Fixtures

- `api/org-subscription-transfer-item.request`: `valid/own-words.json` and `invalid/own-words-null.json`.
- `api/org-subscription-transfer-item.response`: `valid/own-sessions.json` and `invalid/own-sessions-true.json`.
