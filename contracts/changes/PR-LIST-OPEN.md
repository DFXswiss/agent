# PR-LIST-OPEN – the open pull requests answer from the hub's stored state

Owner order of 2026-12-12: "Das Abrufen der offenen PR hat viel zu lange gedauert, das darf nicht mehr als 100 ms
benötigen."
`agent-platform pr list --org <DFX> --limit 2000 --wait 60` had not answered after more than four minutes.

Cause: the hub's list had no open filter, so a client read every link a workgroup ever had (thousands, most of them
ended) page by page; and `pr list` read the state of every link whose kept state (`watch`, ADR-608) the hub did not call
current through a device, one request of at most 50 pull requests after the other, each waiting up to `--wait` seconds
and a `checking` one ten seconds more, before it printed anything.
`--limit` cuts only the printed result.

## API (`api/workgroup-pr-links.request.json`)
- `GET /v1/workgroups/{wg}/pr-links` takes the optional query parameter `state`, whose only value is `open`: only the
  links the hub keeps as open - no `outcome` and no kept `watch` state `merged` or `closed` -, newest first, with the
  same rows, cursor, task filter and rights as before (since PR-LINK-SAME.md without `task` the counted link of each
  pull request only).
  Any other value is `400 request_invalid` at `/state`.
  Without
  it the list is unchanged.
- Fixtures: `workgroup-pr-links.request/valid/open.json`, `valid/all.json` (with `state`),
  `invalid/state-unknown.json`.

## Hub
- Migration `20261212090638_pr_link_open`: the partial index `pr_link_open` of the rows without an outcome in the order
  of the list.
  `tests/platform/hub/contexts/test_pr_links_timing.py` (marked `timing`) holds the whole open list of a
  workgroup of 6000 links with 400 open ones to 100 ms in every request (since #3334, before at the 95th percentile).
- Measured on a work VM (4 CPU, PostgreSQL 16, in-process hub, 6000 links of which 400 open): every link page by page
  (what the clients read before) p50 325.8 ms / p95 360.0 ms; the open list p50 20.7 ms / p95 26.9 ms; the query
  itself 0.56 ms on `pr_link_open`.

## Clients
- `agent-platform pr list` lists the open links (`state=open`; of a workgroup, since PR-LINK-SAME.md, the counted link
  of each pull request only); `--all` lists every link as before.
  It answers from
  the hub's stored state alone: the state the platform keeps (`watch`) is printed as it is, with `state_current` (the
  hub's `watch.current`; true for a link with an outcome and after a device read), and a link without one has
  `merge_state` null.
  Only `--fresh` reads the state through a device (`--wait` applies to it alone).
  `--task` reads
  only that task's title events.
  `pr show` and `pr fix-conflicts` are unchanged.
- The web client's workgroup view (`/o/:org/pulls`, `/o/:org/w/:wg/pulls`) lists the open links (`state=open`; since
  PR-LINK-SAME.md the counted link of each pull request only); the task tab and the situation view keep the task's own list.
  Every row shows the kept state at once (`watch`,
  `core/pulls/view.ts` `kept`); a device reads only a link whose kept state is not current, one without one and a kept
  conflict, in the background, and its answer replaces the kept state in the row as it arrives (a failed read leaves
  it, with the reason).
  A kept state of another `checked_at` that arrives later (`pr_watch`, a reloaded list) wins over
  that answer: the row shows it again and reads anew only as above (`superseded`, `core/store/slices/pulls.ts`).
  A row whose `watch` is not of the `pr_watch` form is refused like a malformed outcome.

## The titles of the listed tasks
`pr list` named its tasks by reading and verifying every title event of the workgroup (about 0.8 ms each in the tool:
450 ms of a 665 ms run with 400 tasks, growing with the workgroup's whole history).
- `GET /v1/workgroups/{wg}/pr-links` adds `titles` (`api/workgroup-pr-links.response.json`, optional for an older
  hub): per task of the page its newest `task.meta` event exactly as stored, or null; one indexed query
  (`agent_hub.contexts.store.titles`).
- `agent-platform` verifies only these, once: a verified title is kept in `titles.json` of the tool's state (`0600`,
  checked like `state.json`), keyed by the SHA-256 of the task and the exact stored event, so an unchanged title needs
  no verification and a changed or new one is verified; `--fresh` verifies every one again.
  Without `titles` (an older
  hub) it reads every title event as before.

## Live state of the rows
- New browser frame `pr_watch` `{wg_id, epoch, tag, watch}` (`ws/sse/pr_watch.json`, `objects.json#/$defs/
  frame_pr_watch`; fixtures `ws/sse/pr_watch/`, `ws/sse/frame/valid/pr-watch.json`, two invalid frames): sent after a
  device's watch report (`POST /v1/device/pr-watch`) that changed what a reader is shown of a link - a first report,
  another state, another conflict, or a state the hub no longer called current read again -, only to the readers of
  the link's workgroup; a `checking` of a stored state and a report that only confirms a current state send nothing.
  The hub job `contexts.pr_watch_outcomes` sends it as well, after its commit, for each closed task's link whose watch
  row it wrote from the hub's own reader (`watch.reader_ended`, ADR-608 amendment of 2026-12-22), with `untold` null.
- The web client applies it to a link it holds (`core/store/slices/pulls.ts` `frames`): the row of the open "Pull
  requests" view shows the new kept state at once.

## Who is responsible for a pull request
Owner addition of 2026-12-12: enter a pull request, get the responsible task (number, title, link) and person within
100 ms at the hub.
- `GET /v1/me/pr-involvement` (ADR-930; `api/me-pr-involvement.response.json`): every task row adds `assignee_id`
  (uuid or null) and `opened` (at most 3 stored `task.meta` events, oldest first), both optional for an older hub.
  Fixtures: `valid/responsible.json`, `invalid/opened-too-many.json`, `invalid/assignee-not-uuid.json`.
  The hub reads
  them with one extra indexed query (`agent_hub.contexts.who._OPENED`, the index `event (task_id, scope_seq)`).
- The rule, the same in `agent-platform pr responsible` (`prwho.pr_responsible`, `involvement.responsible`) and the web
  client (`core/pulls/responsible.ts`, shown first by "Who worked on a pull request?" from the same one read): the
  responsible task is the one whose session created or adopted the pull request first, else the task of a device's
  link, else of a person's link - among several links the oldest; the others follow.
  Both read every place: the web
  client names at most 200 per request and reads on, as the tool does.
  The responsible person is the
  task's assignee, else the first signed author of `opened` that is a person or an agent account (a device's title is
  skipped), an agent account resolved to its person through the verified log.
  When none resolves
  the answer names why (`older_hub`, `assignee_unresolved`, `opener_unresolved`, `task_unread`) and asks to report it;
  it never shows an unknown person.
  No linked task is said explicitly.
  Only workgroups the user reads are named; the
  hub answers no other.
  No device and no GitHub request.
- `tests/platform/hub/contexts/test_pr_who.py` (timing) holds the route to 100 ms at the 95th percentile with 6000
  links and 6000 involvement rows of other pull requests over 1000 other tasks.

## Rollout
The hub is released before the clients that send `state=open` (the web client comes with the hub).
An older hub
refuses the unknown parameter without a pointer (`request_invalid`, 03-api.md section 1): `agent-platform` then lists
every link as before.
