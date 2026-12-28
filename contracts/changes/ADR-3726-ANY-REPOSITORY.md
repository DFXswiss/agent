# ADR-3726, amendment – contract changes (every repository, the command line, the failed jobs)

ADR-027 section 3 (additive).
Decision: [ADR-3726, amendment](../../docs/platform/adr/3726-what-a-person-may-do-on-github-works-on-the-platform.md#amendment-2026-12-28-every-repository-and-the-command-line).

## Device requests (`requests/`)

- `github.person_act` takes the optional `failed_only`, only `true` and only with `rerun`: the failed jobs of the run alone.

## API (`api/`)

- New route `POST /v1/orgs/{org}/person-pulls` (`org-person-pulls-post.{request,response}.json`): the caller names a pull request of a repository the hub does not keep, and the hub reads it in the background; the answer is that of `GET /v1/orgs/{org}/person-acts`.
- `GET /v1/orgs/{org}/person-acts` answers `outside` `{outcome, waiting, asked_at, read_at}`, null for a pull request the hub keeps.
  `state`, `draft`, `base`, `head` and `head_sha` are null while such a pull request is not read.
- New codes there: the refusal `release_base` and the condition `github_unread`.
- `POST /v1/orgs/{org}/person-acts` takes `failed_only` with `rerun`, and `request` null from an agent of the person, which needs the person's step confirmation of exactly that request.
  New refusal `nothing_failed`; `403 forbidden` with the reason `human_only` for an agent without a confirmation.
- `POST /v1/device/requests/{id}/person-act` names `failed_only` in `act` only when it is true.
- Each `step_confirmation` answers `act` (`objects.json` `person_act_asked`), null for every other step.
- `POST /v1/me/step-confirmations/{confirmation_id}/confirm` takes `request`, required for a confirmation with an `act` and refused for every other one (`400 request_invalid`).
- `PUT /v1/me/github-account` is open to the person's own agents; a session is refused (`mode_needs_instruction`).

## Rollout

Hub migration `20261228164500_person_acts_any_repository` before the hub; the previous hub code neither reads nor writes the new table and columns.
The central executor is updated after the hub: an older one refuses only an act with `failed_only` (`act_invalid`).
An older browser leaves out `outside` and shows an agent's request without its act; its confirmation is refused, so nothing is confirmed unseen.
A newer browser gets `404 not_found` for the new route from an older hub and shows nothing, as before.
There is no feature switch.
