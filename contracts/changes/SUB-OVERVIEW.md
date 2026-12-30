# SUB-OVERVIEW – contract changes

ADR-027 section 3, additive.
A small view of the platform, such as the menu bar app of ADR-4509, shows the next releases, the paused urgencies, the tokens of the day and the distribution of a person's subscriptions.
The hub keeps these figures in its database before anybody asks (KONZEPT E-101, ADR-4570), and a client shows them as they are.
No route and no parameter is new.

- `api/subscriptions-summary.response.json`: the optional field `overview`:
  - `at`: when the hub computed the figures;
  - `releases [{at, gain_percent, free_percent}]`: the next five rises of the mean over the subscriptions of `workspace` of every provider, null without a figure;
  - `tenths`: ten numbers, how many of these subscriptions stand in each tenth of the scale;
  - `urgency {paused, lowest_free_percent, low_runs_again_at}`: the urgencies the hub pauses now for the caller's organizations, the lowest share that decides it and when `low` runs again for all of them;
  - `tokens {zone, day, prepared, providers [{provider, today, average}]}`: the tokens of the hub's day and the average per day of the seven days before it, `provider` null for all of them, then one entry per provider of which the caller has a listed subscription or use.

A moment of `releases` and `low_runs_again_at` was ahead at `at`; it can be past when the answer is read.

The field is optional: an answer of an older hub has none, and neither has one without a kept row younger than five minutes, one with `order` and a page of one list (`part`).
A client then leaves these figures out and computes none in their place.
A web client or an agent tool that does not know the field works as before; the web client shows none of these figures in this change.

Fixtures: `fixtures/api/subscriptions-summary.response/valid/overview.json` and `overview-no-figure.json`; `fixed-readings.json` stays the answer of a hub without the field.
