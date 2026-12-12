# PR-LIST-OPEN – the open pull requests answer from the hub's stored state

Owner order of 2026-12-12: "Das Abrufen der offenen PR hat viel zu lange gedauert, das darf nicht mehr als 100 ms
benötigen." `agent-platform pr list --org <DFX> --limit 2000 --wait 60` had not answered after more than four minutes.

Cause: the hub's list had no open filter, so a client read every link a workgroup ever had (thousands, most of them
ended) page by page; and `pr list` read the state of every link whose kept state (`watch`, ADR-608) the hub did not call
current through a device, one request of at most 50 pull requests after the other, each waiting up to `--wait` seconds
and a `checking` one ten seconds more, before it printed anything. `--limit` cuts only the printed result.

## API (`api/workgroup-pr-links.request.json`)
- `GET /v1/workgroups/{wg}/pr-links` takes the optional query parameter `state`, whose only value is `open`: only the
  links the hub keeps as open - no `outcome` and no kept `watch` state `merged` or `closed` -, newest first, with the
  same rows, cursor, task filter and rights as before. Any other value is `400 request_invalid` at `/state`. Without
  it the list is unchanged.
- Fixtures: `workgroup-pr-links.request/valid/open.json`, `valid/all.json` (with `state`),
  `invalid/state-unknown.json`.

## Hub
- Migration `20261212090638_pr_link_open`: the partial index `pr_link_open` of the rows without an outcome in the order
  of the list. `tests/platform/hub/contexts/test_pr_links_timing.py` (marked `timing`) holds the whole open list of a
  workgroup of 6000 links with 400 open ones to 100 ms at the 95th percentile.

## Rollout
The hub is released before the clients that send `state=open`; an older hub refuses the unknown parameter
(`request_invalid`), which the clients report as the hub's refusal.
