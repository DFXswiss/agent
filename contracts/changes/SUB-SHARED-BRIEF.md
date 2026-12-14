# SUB-SHARED-BRIEF – contract changes

ADR-027 section 3 (additive).
Owner rule 2026-12-12 ("Ich möchte alles auf Agent immer innerhalb von 100 Millisekunden
geladen haben."): the page "My subscriptions" reads none of the caller's own use (`mine`) and tasks (`tasks`) of the
subscriptions of other owners - they are on "Who used how much" (rule E-61) -, while the hub reads them for every one of
them (hundreds in a large organization) and they made up about a third of the list's time.

## API
- `GET /v1/me/subscriptions` (`api/subscriptions-list.request.json`): the optional query parameter `shared` with the one
  value `brief`.
  With it every row of `shared` leaves out `mine`, `tasks` and `tasks_truncated`, and the hub does not
  read them; without it the answer is the one of before.
  Any other value is `400 request_invalid` with the pointer
  `/shared`.
  Fixtures `valid/shared-brief.json` and `invalid/shared-unknown.json` of the request.
- `objects.json#/$defs/shared_subscription_row`: `mine` and `tasks` are no longer required - every row carries them
  unless the request asked for `shared=brief` (fixture `valid/shared-brief.json` of the response).
  A client that never
  sends `shared` (the agent tool) keeps getting them and may keep requiring them.
- The web client sends `shared=brief` for every read of the list.
  An older hub refuses the unknown parameter
  (`request_invalid`); the hub delivers the web client itself (`src/agent_hub/static`), so both change together.
