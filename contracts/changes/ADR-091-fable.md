# ADR-091 §3a (the switch "Fable", 2026-11-30) – contract changes

ADR-027 section 3 (additive). Decision: ADR-091 section 3a (the page "My subscriptions" counts, on request, as if only
Fable were used).

## API (`api/objects.json`)
`subscription_row` (`GET /v1/me/subscriptions`) adds the optional `fable_state` (null without a reading; absent from an
older hub); new object `subscription_fable_state {usable, binding, release}`: the rule of `subscription_state` over the
5 hours, the week and the week of Fable (a `weekly:<model>` window whose model names Fable), the week of Fable binding on
a tie; `binding` may name that window.

## API (`api/org-quotas.response.json`)
An operator subscription adds the optional `fable {used_percent, resets_at, release}`: the fullest of its 5 hours, week
and week of Fable, and the reset of the last of them at 100 % or more (null while none is).
