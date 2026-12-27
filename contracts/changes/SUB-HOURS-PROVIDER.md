# SUB-HOURS-PROVIDER – contract changes

ADR-027 section 3 (additive); [ADR-896](../../docs/platform/adr/896-workspace-members-see-the-use-of-the-workspace.md) section 6 as amended on 2026-12-27.
The token use per hour names the provider of the subscriptions it counts: before, the hub wrote `claude` on every line, also on the tokens of an `openai_subscription`.

- `api/subscriptions-usage-hours.response.json`: `lines[].provider` is a provider family (`objects.json#/$defs/provider_family`) instead of the one value `claude`.
  Every category has one line per provider, so `workspace`, `view` and `other` can each stand there more than once.
- The order: the categories as before (`workspace`, `view`, `other`), in each the providers by their ID, as the lines of the summary (`subscriptions-summary.response.json`).
- `lines.maxItems` grows from 3 to 16, the bound of the summary's lines: three categories with up to five providers each, so a further provider needs no change here.
- The sums stay: the lines of an hour add up to its `hours[].tokens`, as before.

A web page or agent tool from before this change takes any number of lines and any provider, and names the provider each line carries, so it shows the new lines correctly.
An older hub sends one line per category with `claude`; the clients show it as sent, since the answer does not say what it mixes, and every sum is right.
So neither side has to be updated first.

## Fixtures (`fixtures/api/`)

- `subscriptions-usage-hours.response`: new valid `two-providers`, new invalid `line-provider-unknown`.

No request, event, outbox or device-state change.
