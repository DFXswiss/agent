# CI-START – The start of heavy checks as a platform action

Since the last addendum below ([ADR-4552](../../docs/platform/adr/4552-no-heavy-check-runs-in-the-ci.md)) a start names light checks only, whatever an earlier section says.

Additive contract changes (ADR-027 section 3) of the start of heavy checks ([pull-request-records.md](../../docs/platform/pull-request-records.md), "The comments end").
A member with write rights starts the checks of `.agent/ci.json` of the current head of an open pull request through the Agent API, as the comment `/agent-ci run <head sha> [<check> ...]` starts them (ADR-889).
It works the same in the web, a local agent and the hosted orchestrator.
Everything belongs to the switch `ci_start_action` of `src/agent_hub/features.json`, off: while it is off the four routes answer `404 not_found` like an unknown path, the agent tool's `pr ci-start` and `pr ci-starts` end as `hub_refused` `ci_start_action_off` before any other request, the web shows no control, and the comment command is the only way, as before.
The comment command is unchanged in either state.

An older client never names a new route or field.
An older hub has none of them: the runner reads `404` as switched off and asks again after five minutes; an older runner answers the controller's new operations `unknown_op`, and the controller then reads no starts.
New refusals reach only a request that names a new route.
They use existing codes (`400 request_invalid`, `403 forbidden`, `403 mode_needs_instruction`, `404 not_found`, `409 conflict` with the `detail.reason` values `not_open`, `not_the_head` and `duplicate` of the comment command and the merge requests, `review1_missing` of the review rule, and for the device's end `ended`, `expired`, `not_open` and `not_the_head`).
A start names checks, light or heavy, as the comment command does (ADR-889 section 2 point 5); the controller refuses one only with `unknown_check`, and the hub decides from the pull request it keeps whether the start's head is still the open pull request's head (the states `not_open`, `not_the_head` and `expired`, read at once and then stored as the start's end, addendum 2026-12-28).

## Endpoints (`api/INDEX.json`, owner `CI-START`)

| Endpoint | Name | Right |
|---|---|---|
| `GET /v1/workgroups/{wg}/ci-starts` | `workgroup-ci-starts` | wg:read |
| `POST /v1/workgroups/{wg}/ci-starts` | `workgroup-ci-starts-post` | wg:write |
| `GET /v1/device/ci-starts` | `device-ci-starts` | device:wg |
| `POST /v1/device/ci-starts/{start}` | `device-ci-start-post` | device:wg |

- `api/workgroup-ci-starts.request.json` / `.response.json`: query `repo`, `number`, `before` → `{starts, cut}`, a page of at most 20 `ci_start`, newest first, the next page before the last start.
- `api/workgroup-ci-starts-post.request.json` / `.response.json`: `{repo, number, head_sha, checks}` (0 to 20 names) → `ci_start`.
- `api/device-ci-starts.request.json` / `.response.json`: → `{starts, cut}`, at most 20 open starts of the device's workgroups whose head is current, oldest first (one line of the runner's socket).
- `api/device-ci-start-post.request.json` / `.response.json`: `{outcome, reason}` → `{state}`.
- `api/config.response.json`: `features.ci_start_action`.
- `enums/ui-views.json`: the pattern `/github/:owner/:repo/pull/:number/ci-starts/:wg` of the view type `other`, the full list of the starts of one pull request in one workgroup (the hub serves the page as a route of `SPA_ROUTES`).
- Fixtures: `valid` and `invalid` of every new request and response.

## Audit

- New audit action `pr.ci_start` (`{event, state, reason, checks}`: `requested`, `refused` (result `denied`, a refusal of the hub) or `taken` / `refused` by the device; `checks` the number of names, never a name or the repository) and the reads `read.workgroup.ci_starts` and `read.device.ci_starts`, each with fixtures.

## Storage

- New table `hub.ci_start` (migration `20261223180000_ci_start`), its row history kept per workgroup, in the workgroup's backup; the hub deletes no row.

## Addendum 2026-12-27: a start the hub orders itself (ADR-3419)

- `api/workgroup-ci-starts.response.json`: `actor_id` may be `null`, which means the hub ordered the start itself.
  The answer of `POST` keeps a member there, since only a member asks through it.
- `audit/pr.ci_start.json`: `requested` also comes with the actor kind `hub`; its fields are unchanged.
- `hub.ci_start.actor_id` (uuid) may be null (migration `20261227174500_ci_start_by_hub`).
- `api/device-ci-starts.response.json`: the hub's own starts come in the new required list `automatic` (`{id, repo, number, head_sha, created_at}`), apart from the members' `starts`; both together hold at most 20.
  The members' starts come first, and the hub's own fill the places that are left, each list oldest first.
  Each orders every light check of the base's definition and never a heavy one, so it names none.
  An older runner or controller does not read the list; since the addendum of 2026-12-28 below, such a start stands in `starts` for it as well.
- A member's start is no `duplicate` of an open start the hub ordered.
- A web client from before this change reads a page with such a start as unavailable until it is loaded again.

## Addendum 2026-12-28: every open start is taken or ends (ADR-3419)

- `api/device-ci-starts.response.json`: a start the hub ordered itself stands in `starts` as well, with the same `id` and with the names the hub knows the light checks by.
  A controller from before the list `automatic` reads only `starts`, so it takes the hub's starts again, under those names.
  A controller that reads `automatic` starts the light checks of the base's definition for it, once, whatever `starts` names.
  Both lists together still hold at most 20 entries, so such a start takes two of them.
  When more of the hub's own wait than fit, they take turns every five minutes; with many waiting at once, one may still expire before its turn, and the hub then orders it again.
- `api/workgroup-ci-starts.response.json`: the states `not_open`, `not_the_head` and `expired` are read at once as before, and the hub then ends the start with that state.
  `ended_at` names the time of that end and `device_id` stays `null`; no field and no value is new.
- `audit/pr.ci_start.json`: the new event `ended` with the actor kind `hub`, whose `state` is `not_open`, `not_the_head` or `expired` and whose `reason` is `null`.
- `hub.ci_start.state` (text) takes these three values, and `device_id` is set exactly for `taken` and `refused` (migration `20261228104500_ci_start_ended`).
- A device's end of such a start stays `409 conflict` with the same `detail.reason` as before.
- A start whose head was pushed over stays ended when that head becomes the head again; a new one may be asked, and the hub orders its own again.

## Addendum 2026-12-28: the end says whose start it was (ADR-3419 point 6)

- `api/device-ci-start-post.response.json`: new required field `automatic` (boolean), true when the hub ordered the start itself, also on the repeat of an end.
  An older runner does not read it.
  From an older hub it is missing, and a newer controller then holds only a start with names whose list did not tell the hub's own starts apart: one it saved before it knew the list `automatic`, or one of a hub from before that list.

## Addendum 2026-12-29: a session runs ended checks again (ADR-889)

- `ops/ci.rerun.params.json` and `ops/ci.rerun.result.json`: the new operation type `ci.rerun` with its entries in `ops/INDEX.json`, `ops/classes.json` (`write`), `ops/objects.json` and `events/objects.json`.
- `api/device-operations.request.json`: new optional field `ci_rerun` (`{repo, number, head_sha, checks}`), exactly for a `ci.rerun` that passed the local checks.
- `api/device-operations.response.json`: new optional field `ci_start` of an accepted `ci.rerun`: the stored start, or `{error, reason?}`.
- `audit/pr.ci_start.json`: new `reason` `not_ended`: a session named a check without a final result `agent/<name>` on the head, which it may not start for the first time; a member's rerun is never refused for it.
- Platform tool `get_task`: the optional input `ci_run` (the `run` of an entry of `ci`) reads the events of that run alone; the device route `GET /v1/device/tasks/{task}/ci` takes the run as `ref` for it.
  The runner checks the signed `ref` of each event itself, so an answer of a hub that does not know the parameter holds no event of another run.
- An older runner refuses the type as unknown; an older hub refuses the registration, so the hub is deployed first.
- `api/device-ci-starts.response.json`: new required list `session_reruns` in the form of `reruns`: the starts of `ci.rerun`, which stand in no other list; the four lists together hold at most 20.
  An older runner or controller does not read it, so a controller from before the rule that a rerun never starts a heavy check for the first time takes no session's rerun: it stays open for a newer one or expires after an hour.

## Addendum 2026-12-29: ended checks run again (ADR-889)

- `api/workgroup-ci-starts-post.request.json`: new optional field `rerun` (boolean); true needs at least one name in `checks` (`400 request_invalid` otherwise, a rule of the hub's model, not of the schema) and runs each named check again on the same head whatever its end was.
  An older hub refuses the field with `400 request_invalid`, so nothing else starts.
- `api/workgroup-ci-starts-post.response.json` and `api/workgroup-ci-starts.response.json`: new optional field `rerun` (boolean) of a start; an older client does not read it.
- `api/device-ci-starts.response.json`: new required list `reruns` (`{id, wg_id, repo, number, head_sha, checks, created_at}`), the members' reruns, which stand in no other list; the three lists together hold at most 20.
  An older runner or controller does not read it, so a rerun stays open for a newer one of the workgroup or expires after an hour.
- `hub.ci_start.rerun` (boolean, default false; migration `20261228231658_ci_start_rerun`).
- A rerun needs write rights and the current head of the open pull request.
  It is never refused `review1_missing`, needs no linked task for a release pull request of the repository's own branches that no task leads (one that only tasks of other workgroups lead is `404 not_found`), and is a `duplicate` only of an open rerun of the same workgroup that names one of its checks.
  The controller takes it only for the workgroup that bears the head's run and refuses every other one `other_workgroup`, and `unknown_check` a rerun that names a heavy check without a run on the head under its current definition.

## Addendum 2026-12-30: pull requests outside the core repositories and an admin's start (ADR-4463)

- `api/workgroup-ci-starts-post.request.json`: new optional field `past_review` (boolean): an admin of the organization starts the checks of a head without its Review 1.
  Anybody else gets `403 forbidden` reason `org_admin`, a session `403 mode_needs_instruction`, and with `rerun` it is `400 request_invalid`.
  An older hub refuses the field with `400 request_invalid`, so nothing starts.
- `api/workgroup-ci-starts-post.response.json`, `api/workgroup-ci-starts.response.json`: new optional fields of a start.
  `past_review` is true when the Review 1 was missing and passed over, `unserved` when a CI controller of the workgroup does not serve the repository.
  `waiting` names what an open start waits for (`head_not_synced`: the controller's poll does not follow the head), else null.
- `POST /v1/workgroups/{wg}/ci-starts`: `403 forbidden` names its `reason` (`wg_write`, `org_admin`, `wg_archived`).
  A pull request the hub keeps is `409 conflict` with `not_coordinated`, `no_task` or `other_workgroup` instead of `404 not_found`.
  That holds for a member's rerun too: one of a release that only tasks of other workgroups lead is `other_workgroup`, no longer `404` as the addendum of 2026-12-29 says.
- `common.json`: new reasons `wg_archived`, `not_coordinated`, `no_task` and `other_workgroup` of an error.
- `common.json`: new optional error detail `wg_id`: the workgroup that bears the checks, beside `other_workgroup`, and the one whose open start is repeated, beside `duplicate`, only for whoever may read it.
- `api/device-ci-starts.response.json`: new required lists `past_review` and `poll_only` in the form of `reruns`, whose `checks` may be empty (every heavy check), `poll_only` with `rerun`, `outside` and `by_admin`; each start stands in no other list, and the six lists together hold at most 20.
  An older runner or controller does not read them, so such a start waits for a newer one or expires after an hour.
  `outside` (required, since the follow-up #4503) is true for a pull request outside the core repositories, and `by_admin` is false for each of those, whoever gave the start.
  The controller compares the workgroup of every start of the list but one with `outside` false and `by_admin` true; without the field, from an older hub or runner, it compares that one too.
- `api/device-ci-starts.response.json`: each start of `past_review` has the new required field `age_ms` (integer or null, since #4562): how long before the answer the hub took it, by the hub's clocks alone.
  Since #4658 it is the larger of what the hub's wall clock and a clock nobody sets back say, and null also for a start that process did not take, as after a restart of the hub.
  Until then it was the wall clock's alone.
  Before and after, it is null while the wall clock is behind the start.
  The form of the field did not change, so every runner and controller that knows it reads both.
  The controller tells by it whether the pull request left the head after the start was given, and reads no clock of its device for that.
  An older runner does not relay the field and an older hub does not say it; the controller then ends every start past the review rule `pull_request_left`.
  An older controller does not read it and keeps judging by `created_at`.
  Rollout order of this field: the hub, then the runner with or before its CI controller.
- `POST /v1/workgroups/{wg}/ci-starts`: `duplicate` counts no open start this change admits (past the review rule, or by the admin role alone) against a start or rerun with write rights in the workgroup.
- `api/device-ci-start-post.request.json`, `audit/pr.ci_start.json`: the new reasons `other_workgroup`, `not_from_session` and `repository_not_served`; the last one ends nothing.
  `pull_request_left` ends an admin's start past the review rule whose pull request the controller saw closed or with another head, or which it cannot prove to stand, as after its restart.
  `head_not_synced` ends nothing and is shown as `waiting`.
  The reason `archive_not_synced` of the first form is taken back: `400 request_invalid`, which a controller of that form only logs; `audit/pr.ci_start.json` keeps it for older rows.
  Towards an older hub or runner, which refuses them, the controller ends a start of the first two `unknown_check` and reports nothing else.
- `api/device-ci-start-post.response.json`: the `state` `open`, the answer to `repository_not_served` and `head_not_synced` alone.
- `audit/pr.ci_start.json`: new reasons `not_coordinated` and `no_task`, new optional details `passed_over` (`review1_missing`) and `by_admin` (`true`: given by the admin role alone).
- The routes serve a pull request of a repository the organization does not list from its row of `hub.pull_record_pull`, and an admin in every workgroup of the organization that is not archived.
- `hub.ci_start.past_review` (boolean, default false), `by_admin` (boolean, default false), `unserved_by` (uuid, null) and `waiting` (text, null); migration `20261230054312_ci_start_past_review`.
- Rollout order: the hub before the runners and the CI controllers.

## Addendum 2026-12-30: a start names light checks only (ADR-4552)

This addendum replaces every sentence above that starts a heavy check: no heavy check runs in the CI, on no order either.

- `api/workgroup-ci-starts-post.request.json`: `checks` is required and holds 1 to 20 names; a request without a name is `400 request_invalid`.
  This narrows the request on purpose: the start it asked for no longer exists, and a client from before this change that sends no name gets the refusal instead of a start.
- A start that names a heavy check, or a stored one that names none, ends `refused` with the reason `unknown_check` of the controller.
- Where the hub's kept facts of the head name the check heavy, the hub stores no such start: `409 conflict` with the reason `unknown_check`, new in `common.json` for an error, audited `refused` like every other refusal.
  For a session's `ci.rerun` the reason is `not_ended`, because what an earlier controller left for a heavy check is no result.
  Without such facts the start goes to the controller, and one from before this change still runs the check.
- The answers keep their form: an empty `checks` still stands on the starts of before this change and meant every heavy check of the base's definition.
- The hub's own starts (`automatic`) are unchanged: they always ordered light checks only.
