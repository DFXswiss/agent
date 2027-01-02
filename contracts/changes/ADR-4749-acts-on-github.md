# ADR-4749 – an agent with full access gives its person's acts on GitHub

[ADR-4749](../../docs/platform/adr/4749-a-full-access-agent-is-never-restricted-compared-with-its-person.md) section 4, group C; it builds on [ADR-4880.md](ADR-4880.md).
Additive: every request that was valid before is valid and means the same.

- `api/org-person-acts-post.request.json`: `request` may also be a `github.person_act` the person's agent with full access signed itself.
  Such an agent names `account_id`.
  Its refusals: `409 peer_outdated` (the executor does not announce the runner feature), `401 key_revoked`.
  With `request` null the person confirms the act, and an agent of a session is refused.
- `requests/github.person_act.request.json`: the form is unchanged; the hub sends an agent's signed act only to an executor that announced the runner feature.
  The executor takes the kind of access only from its own verified log.
- `api/device-request-person-act.request.json`: the optional `permitted` (true alone).
  With it the executor asks directly before its write whether the permission of the request still stands; the hub answers `write` with the stored act and gives no second permission, or `ended` with `rights_lost`, `written` or `not_permitted`.
  The executor asks so before every write, and for a request an agent signed it reads its own logs anew first.
  Without the hub's answer, or without logs read anew, it writes nothing and ends the act `act_unclear`.
  Only `403`, `404` and `key_revoked` of the hub are a refusal (`act_invalid`); a `429`, a `5xx` and every other status at any of its questions are `act_unclear`.
- `audit/pr.person_act.json`: the optional field that says an agent signed the act; the row names that agent.
- The notification `agent.account_change` with `agent_act` names the act as `github_<act>`.
- `api/me-agents-list.response.json`: the optional `full_access`; where it is absent the client offers nothing.
- `release_base` refuses an act on a pull request into `main`, `master` or `staging` of a repository the hub does not keep, unless that base is GitHub's default branch and neither `develop` nor `staging` exists; the codes stay.
- Hub migration `20270101061500_person_pull_working_base` adds the nullable column `hub.person_pull.working_base`, and `20270101150226_person_act_agent` the nullable column `hub.person_act.agent_id`.
- The web client writes the entry `agent_access` with `full` right after it confirmed a pairing at `/connect`, and an agent that converts itself (`POST /v1/agent/identity`) sends a certificate `v: 3` with `full`; both forms are of [ADR-4880.md](ADR-4880.md).
  Until every active device of the organization reads them the hub answers `409 peer_outdated`: the pairing stands without the entry, and the agent converts itself later.
- `label_forbidden` is the answer for the label `ci` before Review 1 to every session but the main session of a hosted orchestrator.

## Runner version

- Every runner announces `github.person_act_agent`; `runner_raises/PR-4990.json`.

Rollout: the hub first, then the central executor; in between an agent's own act is `peer_outdated` and the agent asks for the confirmation.
An executor of this version writes nothing at a hub that does not read `permitted` yet (`400 request_invalid`, the act ends `act_unclear`).
