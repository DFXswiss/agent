# The organization's subscription of the second agent program

ADR-1882 as amended on 2026-12-21 (owner decision: the subscription of the second program is held by the organization like its first-program subscriptions, ADR-1892).
An organization holds one primary `openai_subscription` record under its credential key; every session of the organization pinned to the second program's family runs on it before its owner's own record.

- `requests/program.login.request.json`: optional `owner`, the organization whose subscription an admin logs in (as `owner` of `claude.login`); the device stores the result as the organization's record under the organization's credential key.
- `api/org-subscriptions.response.json`: optional `program_records`, the organization's primary records of the second program's subscription kind (at most one, `{kind, record}`), which every admin's client lists and seals again with every rotation of the organization's key.
- No new form of the access order: the organization's record is ordered as a subscription of the organization (`access_order` with `source` `shared` and its `subscription_id`), which `common.json` already admits.
- `PUT /v1/device/credentials/{owner}/{kind}` and `GET /v1/device/credentials/{owner}/{kind}` take the organization as `owner` for that kind only, for a device that holds the organization's credential key; their bodies are unchanged.

Roll-out: update the hub first, then the runners, then the agent tool.

- An older hub answers no `program_records`; the tool reads the field only when it is there.
- An older agent tool's `subscriptions org-rotate` does not read `program_records`: once the organization holds the record, the hub refuses its rotation with `409 version_conflict` (all or nothing), and the admin rotates with an updated tool.
- `GET /v1/orgs/{org}/models` counts the organization's record of the subscription kind for the models of the second program (one indexed probe); its answer's form is unchanged.
- An older hub refuses `program.login` with an `org_id` (`403 forbidden`): the admin's login waits for the update of the hub.
- An older runner refuses an order `shared` for a session of the second program (`order_invalid`) and the session takes the hub's next order; the owner's own record still serves it there.
- An older runner ends a `program.login` whose body names `owner` with `upstream_error` before anything starts: the admin's login goes to an updated device.
- The runner version rises to 9 (`agent_runner.sync.ws.RUNNER_VERSION`, recorded in `agent_hub.device.runner_version.RAISES` with the kind `rule`): a runner of version 8 refuses both forms above.
  The hub's `MINIMUM` stays 6 (ADR-1932: the minimum rises for VM operation only), so an older runner keeps its work and the two refusals above hold for it.
