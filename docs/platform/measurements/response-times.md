# Notes on the response times

[response-times.csv](response-times.csv) holds one row per endpoint with the duration and the time of its newest measurement, and until when the row is ignored.
This page says what a row means where the row alone does not tell it; a note holds until the endpoint's next measurement replaces the row.

## The call is refused in production

`PUT /v1/device/model-credentials/{owner}/{kind}` answers no request with success today: it takes only the subscription login of one model provider, and the hub refuses that login until the owner decides (ADR-1027 section 12).
Its value of 2026-12-26 comes from a test that lifts the refusal in the test hub, so it shows the endpoint's own work and not a call of production.
