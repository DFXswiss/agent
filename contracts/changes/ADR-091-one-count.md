# ADR-091 §3b (one count of the subscriptions, 2026-12-01) – contract changes

ADR-027 section 3 (defect fix; breaking for the removed field). Decision: ADR-091 section 3b (the platform has exactly
one statement of how many subscriptions there are and how many are usable now).

## API (`api/org-quotas.response.json`)
`summary {usable, exhausted, next_release}` is removed. It counted only the caller's own subscription and the token
files of the platform devices (`hub.operator_quota`), never the further subscriptions the operator's pool uses
(`sub-<record ID>`, ADR-090 §3), and stood on the home page right above the provider line of "My subscriptions", which
counts every subscription – two different figures under the same name ("Subscriptions: 1 available · 1 used up" above
"Claude 14 subscriptions, usable now: 12 of 13"). The one count is that provider line (`providerGroups` of
`web/src/core/subscriptions/subscriptions.ts`) over `GET /v1/me/subscriptions` and the token files of this answer;
each token file keeps its `state` and `until` here.

A client of an older release requires `summary` and treats the answer as unavailable: the web client of this release
no longer reads it (a page loaded before the update shows the section "Model access and quotas" as not loadable until
it is reloaded), and `agent-platform quotas --org` of this release neither requires nor prints it. Fixtures:
`invalid/summary-present.json` (the former `valid/basic.json`) pins the removal; `invalid/missing-summary.json` and
`invalid/negative-usable.json` are gone with the field.
