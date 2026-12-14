# ADR-091 §3a (the switch "Fable", 2026-11-30) – contract changes

ADR-027 section 3 (additive).
Decision: ADR-091 section 3a (the page "My subscriptions" counts, on request, as if only
Fable were used).

## API (`api/objects.json`)
`subscription_row` (`GET /v1/me/subscriptions`) adds the optional `fable_state` (null without a reading; absent from an
older hub); new object `subscription_fable_state {usable, binding, release}`: the rule of `subscription_state` over the
5 hours, the week and the week of Fable (a `weekly:<model>` window whose model names Fable), the week of Fable binding on
a tie; `binding` may name that window.

## API (`api/org-quotas.response.json`)
An operator subscription adds the optional `fable {used_percent, resets_at, release}`: `used_percent` / `resets_at` of
the fullest of its 5 hours and week of Fable (never the week of all models – correction of the review, 2026-11-30), and
`release`, the reset of the last of its 5 hours, week and week of Fable at 100 % or more (one without a known reset as
the time of the answer; null while none is).
`fable_state` likewise counts a used-up window without a known reset as
blocking (release null).
The form is unchanged; `contracts/fixtures/api/*/valid/fable*.json` show both.

## Correction of 2026-12-02 (the owner's report: the Fable total freer than the general one)
`fable.used_percent` / `resets_at` of an operator subscription are the fullest of its 5 hours, its week **and** its
week of Fable: Fable use counts in all three, and the week of Fable (`limits[kind=weekly_scoped]`) is a cap inside the
week, so the Fable value is never freer than the general `used_percent`.
The form is unchanged; the fixture
`org-quotas.response/valid/fable.json` shows values the hub produces (`fable.used_percent` at least `used_percent`).
