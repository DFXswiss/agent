# SUB-VARIANT – contract changes

ADR-027 section 3 (additive).
Owner order 2026-12-14 ("alle seiten auf agent sollen innert 100 ms geladen werden", 06-web.md section 12.2a): the page "My subscriptions" shows one variant of the switch "Fable" at a time, while the answer of the summary held both, about half of its 755 KB of JSON for the volume tester of the web suite's volume data set (567 KB as the browser received it).

## API
- `GET /v1/me/subscriptions/summary` (`api/subscriptions-summary.request.json`): the optional query parameter `variant` with the values `general` and `fable`.
  With it the hub computes only that variant, its course included, and the other one is null in the answer; without it the answer is the one of before.
  Any other value is `400 request_invalid` with the pointer `/variant`.
  Fixtures `valid/variant.json` and `invalid/variant-unknown.json` of the request.
- `api/subscriptions-summary.response.json`: `general` and `fable` may be null, each only when the request asked for the other variant (fixture `valid/variant-general.json` of the response).
  A client that never sends `variant` (the agent tool) keeps getting both.
- The web client sends `variant` for every read of the page "My subscriptions": the variant of its switch "Fable" first and the other one right after it, so a change of the switch shows it at once and reads it again.
  The hub delivers the web client itself (`src/agent_hub/static`), so both change together.
