# ADR-5505: Taking mailboxes over from the mail provider from inside a session

Status: Accepted (implements [ADR-4749](4749-a-full-access-agent-is-never-restricted-compared-with-its-person.md) section 4, step D6, on the base of ADR-4880 and ADR-5437); amends [ADR-418](418-subscription-mailboxes-from-kas.md), section "Never to a session", and [ADR-5437](5437-the-mail-provider-login-for-the-agent-with-full-access.md), section 3.

- [KONZEPT](../KONZEPT.md): [E-107](../KONZEPT.md#e-107), [E-72](../KONZEPT.md#e-72), [E-04](../KONZEPT.md#e-04)
- Deviates from DESIGN.md: no
- Summary: `subscriptions mailbox --from-kas` runs inside a session for the person's hosted orchestrator with full access.
  A device makes the calls of the mail provider as the sealed device request `kas.call`; the hub decides inside the transaction that stores the request who may send it.
  The agent of an ordinary session stays barred.

(Numbered after its pull request, `adr/README.md`.)

## The rule

An agent to which its person has given full access can do on the platform what its person can, with exactly its person's rights.
An ordinary session and its subagents keep their limits.
A command of the agent tool that calls an external provider works from every place the agent runs in; where the agent's computer reaches the hub alone, a device of the platform makes the call for it.

## Decision

### 1. Where the call of the provider runs

1. The hub never makes the call: it holds the KAS login only sealed and cannot open it ([E-04](../KONZEPT.md#e-04)).
2. A session's guest reaches the hub alone (`agent_platform.relay`), so the tool in a session cannot make the call itself.
3. The call runs on the device that checks the mailboxes of the same command (`mailbox.check`, `subscriptions._device`).
   For the person's own login that is a device eligible for the person's credential key; for the organization's login a device that holds the organization's credential key (`ORG_KINDS`, ADR-1892).
   Such a device can open the records of that key already and receives the new mailbox password in `mailbox.check` of the same command, so the call widens the reach of no secret to a further party.
4. The platform's central executor gets no login of an organization sealed for it: the request goes to a key holder of the owner, by the rule of the hub's purposes that every device request of a subscription follows.
5. The device stores nothing: the KAS login, its password and the new mailbox password come sealed in the request (HPKE, as every device request), exist in the runner's memory for the one call, and are never written to a record, a log line or an answer.
   ADR-418's rule that the hub serves the `kas` record to no device holds unchanged: the sender opens the record and seals the login for the one call.

### 2. The device request `kas.call`

1. One request is one call of the provider's KAS API (`contracts/requests/kas.call.request.json`):
   `mail_accounts` (`get_mailaccounts`) or `set_password` (`update_mailaccount` with the mail account's login, the new password and the account's own `webmail_autologin` as it was read).
   No other action and no other setting of a mail account is part of the contract.
2. The answer (`contracts/requests/kas.call.response.json`) is `done` (for the list: each mail account with its login, its addresses and its `webmail_autologin`, nothing else of the provider's answer), `fault` with the code of the provider's refusal, or `failed` with a failure code of a device request.
   `done` and `fault` carry `delay`, the time the provider asks to wait before the next call of the login, which the sender keeps.
3. A provider that cannot be reached, answers with a server error or answers in a form the client does not read is `fault` with `unreachable`, `response_invalid` or `fault`: the provider's own failure, never a refusal of the platform and never a failure of the request.
4. The runner's handler (`agent_runner.login.kas_call`) checks the opened body against the contract, asks the hub once more whether it still serves the request directly before the call (`Flow.confirm`), and makes the call with the tool's client (`agent_platform.kas`), so the person's computer and the device send the same calls.
   A hub that gives no answer to that question (`429`, a `5xx`, no answer or one that does not verify) refused nobody: the device makes no call, sends nothing to the provider and answers `failed` with `upstream_unreachable`.
   The tool reads that failure as nothing sent (`kas_device.NOT_SENT`), so `password_replaced` is false for it.
5. The request travels on the routes of every device request, `POST /v1/device-requests` and `GET /v1/device-requests/{id}`.
   No route is added, so the list of the response times and the hub call inventory get no row: the hub stores and relays the sealed request within the maximum of these routes, and the call of the provider runs outside every request of the hub, with its status read through `GET /v1/device-requests/{id}`.
6. One call of a person is open on a device at a time, like every device request without a subject: the command sends its calls one after the other and waits for each answer.

### 3. Who may send it

1. A `kas.call` is an act of the person.
   The person's own identity sends it, and the agent the person connected, as they run the command on the person's computer.
2. The agent of an ordinary session - an agent paired to a platform session that is not its person's hosted orchestrator, a subagent's session included - is `403 forbidden` with reason `human_only`, before anything is stored (`credentials.orgkas.limited`).
3. The person's hosted orchestrator sends it only while it is active and has full access.
   The hub decides that with the one check of ADR-4880 (`agents.fullaccess.require_active_full` through `orgkas.allow`) inside the transaction that stores the request, after every row of a device request the transaction locks and before the request is written, so a revocation either came first (`401 key_revoked`) or waits for the commit.
   A repeated identical request is judged the same way before it is answered.
4. With `org_id` the request is the organization's: the sender is an active admin of it and the device holds its credential key, by the rule of the organization's subscriptions (`ORG_KINDS`, behind the existing switch `org_subscriptions`).
5. The request is audited as `device_request.pending` with the person as the actor and the agent in `agent_id`, and the person is told with the notification `device_request` after the commit, as for every device request an agent sends.
6. A revocation of the agent ends its open requests (`agents.revocation`), the hub serves a revoked agent's request to no device, and the device asks the hub directly before the call, so a request of an agent revoked meanwhile changes nothing at the provider.
7. The envelope is signed by its sender over its header and sealed body: a request with another kind, device, time or body, or one signed by another key, is refused as every device request is.

### 4. The tool

1. `subscriptions mailbox --from-kas` is no option of `relay.LOCAL_OPTIONS`: in a session the request reaches the hub, which decides.
2. In a session the command works with `agent_platform.kas_device.DeviceKas` in place of the local client: the same two calls, each sent as a `kas.call` and waited for.
   The device is chosen before anything else on every path, the dry run included (`no_device` before any call).
3. A refusal or a failure of the provider is what it is on the person's computer: `kas_refused` with the provider's code before any change, a row `failed` `kas_<code>` afterwards.
4. Everything else is no answer of the provider and is reported as what it is: a refusal or a failure of the hub with the hub's code (`hub_refused`, `hub_unreachable`, `hub_timeout`), a device that did not finish the request as `device_request_failed` with its `failure` and the request's ID.
   For a password change such an outcome is the row `failed` `call_failed` with these codes; `password_replaced` is `"unknown"` when the call may have reached the provider all the same and false when nothing was sent.
5. Outside a session the command calls the provider from the computer it runs on, unchanged.

## What does not change

- No plain secret reaches the hub, and no audit row, notification, log line, command argument or answer holds the KAS password or a mailbox password.
- The agent of an ordinary session gets nothing of the KAS login (ADR-418 as amended, ADR-5437 section 2).
- No switch is added; the organization's path stays behind the existing switches `org_kas` and `org_subscriptions`.
- What a provider demands of a human stays as ADR-4749 section 6 says.

## Rollout

- The migration `20270102003953_device_request_kas_call` widens the kinds of `hub.device_request`.
- A runner of this release handles the kind (runner raise `PR-5505`); a runner of an earlier release answers the request as `failed` or does not answer it, which the command reports as `device_request_failed`, with nothing sent to the provider.
- The hub and the runners of the devices that check mailboxes are deployed together before the command is used in a session.

## Tests

- `tests/platform/tool/test_kas_in_session.py`: the takeover from inside a session end to end through the device, the dry run, the refusal of the hub for an ordinary session, the provider that cannot be reached, a hub that cannot be reached or answers 429 or 5xx, a device that fails, and that no output holds a secret.
- `tests/platform/tool/test_org_kas.py`, `test_session.py`: the tool refuses the option in no session by itself.
- `tests/platform/runner/login/test_kas_call.py`: the handler's two calls, the provider's refusal and its failure to answer, a body outside the contract, a request the hub no longer serves, and that no log line or answer holds a secret.
- `tests/platform/hub/subscriptions/test_kas_call.py`: the hosted orchestrator with full access for the person's own and the organization's login, the audit row and the notification, and those who do not pass: the agent of an ordinary session, a subagent's agent, another person's agent, a revoked agent and its stored request, an altered request.
