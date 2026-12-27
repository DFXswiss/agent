# LISTS-WAITING-TASKS – the tasks that wait for a person, without the deploy requests

Additive contract change (ADR-027 section 3) without a feature switch.
`needs_decision_mine` counts the tasks that wait for the caller and the caller's open deploy requests.
A list of these tasks leads with its number to the full list, and that number must not count what the list does not hold.

## Changed
- `api/objects.json#/$defs/attention_summary`: optional `needs_decision_mine_tasks`, the tasks of `needs_decision_mine` alone.
  It is the number of the list `category=needs_decision&mine=1` and stands in `GET /v1/orgs/{org}/attention/summary`, and in `total` and every `summary` of `GET /v1/me/attention/summary`.
- Every other counter keeps its meaning; no further statement is run.

## Compatibility
- Optional in the contract, because an older hub does not send it; the web client and the agent tool of before ignore it.

## Fixtures
- `orgs-attention-summary.response`: `valid/waiting-tasks.json`, `invalid/negative-waiting-tasks.json`.
- `me-attention-summary.response`: `valid/two-orgs.json`, `valid/no-org.json`.
