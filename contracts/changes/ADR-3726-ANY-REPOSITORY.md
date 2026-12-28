# ADR-3819 – contract changes (every repository, the command line, the failed jobs)

ADR-027 section 3 (additive).
Decision: [ADR-3819](../../docs/platform/adr/3819-a-person-acts-on-github-in-every-repository-and-from-the-command-line.md), which extends ADR-3726; the changes of that decision are in [ADR-3726.md](ADR-3726.md).

## Device requests (`requests/`)

- `github.person_act` takes the optional `failed_only`, only `true` and only with `rerun`: the failed jobs of the run alone.
- `github.person_act` names `node_id`, the pull request's node ID the person signs: always there with `ready`, null allowed with `merge`, null with every other act.
- `credential.check` takes the kind `github`: the central executor asks GitHub whose account the person's record holds.

## API (`api/`)

- New route `POST /v1/orgs/{org}/person-pulls` (`org-person-pulls-post.{request,response}.json`): the caller names a pull request of a repository the hub does not keep, and the hub reads it in the background.
  The answer is that of `GET /v1/orgs/{org}/person-acts`.
- New route `GET /v1/orgs/{org}/person-acts/{act}` (`org-person-act.{request,response}.json`): one act of the caller and what came of it.
- New route `POST /v1/device/requests/{id}/github-account` (`device-request-github-account.{request,response}.json`): the central executor hands in the account GitHub named for a `credential.check` of the kind `github`.
- `GET /v1/orgs/{org}/person-acts` answers `node_id` and `outside` `{outcome, waiting, asked_at, read_at, methods, method}`, null for a pull request the hub keeps.
  `state`, `draft`, `base`, `head`, `head_sha` and `node_id` are null while such a pull request is not read.
- New codes there: the refusal `release_base`, the conditions `github_unread` and `run_unread`, and the reason `account_unconfirmed` of the right.
- `POST /v1/orgs/{org}/person-acts` takes `failed_only` with `rerun`, `node_id` with `merge` and `ready`, and `request` null from an agent of the person, which needs the person's step confirmation of exactly that request.
  New refusals `nothing_failed`, `node_mismatch` and `method_not_allowed`, the last with `detail.allowed_methods`; `403 forbidden` with the reason `human_only` for an agent without a confirmation.
- `POST /v1/device/requests/{id}/person-act` names `failed_only` in `act` only when it is true, and may answer `ended` with the reason `read_awaited`: the hub reads the pull request anew, and the executor asks again.
- `own` of `GET /v1/workgroups/{wg}/release-overview` names `node_id`.
- Each `step_confirmation` answers `act` (`objects.json` `person_act_asked`), null for every other step.
- `POST /v1/me/step-confirmations/{confirmation_id}/confirm` takes `request`, required for a confirmation with an `act` and refused for every other one (`400 request_invalid`).
- `PUT /v1/me/github-account` is open to the person's own agents; a session is refused (`mode_needs_instruction`).

## Rollout

Hub migration `20261228164500_person_acts_any_repository` before the hub; the previous hub code neither reads nor writes the new table and columns.
The central executor is updated after the hub and the web client.
Until then it refuses every act whose body names `node_id` (`act_invalid`, nothing written) and answers the check of the kind `github` `failed`, so no repository outside the kept ones opens.
A request an older browser sealed within the 15 minutes before that update names no `node_id` and ends `act_invalid` as well; the person orders it again.
An older browser leaves out `outside` and shows an agent's request without its act; its confirmation is refused, so nothing is confirmed unseen.
A newer browser gets `404 not_found` for the new routes from an older hub and shows nothing, as before.
A person confirmed before this change is asked for the proof once; the page and the command line make it by themselves.
There is no feature switch.
