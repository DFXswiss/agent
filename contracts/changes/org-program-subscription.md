# The organization's subscription of the second agent program

ADR-1882 as amended on 2026-12-21 (owner decision: the subscription of the second program is held by the organization like its first-program subscriptions, ADR-1892).
An organization holds one primary `openai_subscription` record under its credential key; every session of the organization pinned to the second program's family runs on it before its owner's own record.

Under [KONZEPT E-95](../../docs/platform/KONZEPT.md#e-95) (ADR-1892 section 6 as amended on 2026-12-21) only central executors read the organization's key: the login, the renewal, the re-reading and the opening of the record are a central executor's, and a session gets it only in the relay form.

- `requests/program.login.request.json`: optional `owner`, the organization whose subscription an admin logs in (as `owner` of `claude.login`); the hub sends it only to a central executor that holds the organization's credential key, which stores the result as the organization's record under that key.
- `api/org-subscriptions.response.json`: optional `program_records`, the organization's primary records of the second program's subscription kind (at most one, `{kind, record}`), which every admin's client lists and seals again with every rotation of the organization's key.
- `api/org-credentials-rotate.request.json`: `records` admits one record more (`maxItems` 220 to 221), the organization's primary record of each kind of the second program's subscription, which every rotation carries with its subscriptions and `github` records; an older client sends no more than before.
- No new form of the access order: the organization's record is ordered as a subscription of the organization (`access_order` with `source` `shared` and its `subscription_id`), which `common.json` already admits.
- `PUT /v1/device/credentials/{owner}/{kind}` and `GET /v1/device/credentials/{owner}/{kind}` take the organization as `owner` for that kind only, for a central executor that holds the organization's credential key; their bodies are unchanged.

Roll-out: update the hub first, then the runners, then the agent tool.

- An older hub answers no `program_records`; the tool reads the field only when it is there.
- An older agent tool's `subscriptions org-rotate` does not read `program_records`: once the organization holds the record, the hub refuses its rotation with `409 version_conflict` (all or nothing), and the admin rotates with an updated tool.
- `GET /v1/orgs/{org}/models` counts the organization's record of the subscription kind for the models of the second program (one indexed probe); its answer's form is unchanged.
- An older hub refuses `program.login` with an `org_id` (`403 forbidden`): the admin's login waits for the update of the hub.
- The hub orders the organization's record only to a session in the relay form; an older central executor's relay answers that order `order_invalid` and the session takes the hub's next order; the owner's own record still serves it there (the hub counts a refusal by an executor that serves the relay for the organization's record, `access.org_program_step`).
  A runner device's direct path refuses such an order (`order_invalid`) in every version.
- An older central executor ends a `program.login` whose body names `owner` with `upstream_error` before anything starts: the admin's login waits for the executor's update.
- The runner version rises by one raise file (`agent_runner.sync.ws.RUNNER_VERSION`, recorded as `runner_raises/PR-1979.json` of both packages with the kind `rule`, ADR-1299 amendment of 2026-12-22): a central executor of the version before refuses both forms above.
  The hub's `MINIMUM` stays 6 (ADR-1932: the minimum rises for VM operation only), so an older runner keeps its work and the two refusals above hold for it.
- A central executor of the runner version before this raise that holds the organization's key gets the change notice of the organization's record, but never reads the record, and repeats its refresh until it is updated; this ends with the roll-out.
