# LISTS-MONITORING – pages of the runner usage and of the unassigned monitoring entries

Additive contract change (ADR-027 section 3) for the rule that a list on a page with other content has at most 10 entries and a list page loads the rest while scrolling.

- `GET /v1/monitoring/runner-usage`: optional `before` and `limit` (default 50, max 200).
  With one of them `people` holds one page in the same order and the answer adds `next_before`; `total` stays the total of everybody.
- `GET /v1/monitoring/overview`: optional `part=unassigned` with `before` and `limit`.
  The answer then holds one page of the VMs of an unlisted device and of the sessions without a listed VM, `total` (the same number as `summary.unassigned`) and `next_before`.
  `devices` is empty, and `summary`, `sessions_total` and `devices_truncated` are left out.
- The response schema of the overview requires `summary` or `total` with `next_before`: the answer without `part` still always carries `summary`.
- The order of both lists follows live values: between two pages an entry that moves up can be on neither page and one that moves down on both.
  A client keeps one row per ID and reads the first page again for the present order.

Without the new parameters both routes answer as before, so an older client works with a newer hub.
A hub older than the parameters refuses them with `400 request_invalid`.
