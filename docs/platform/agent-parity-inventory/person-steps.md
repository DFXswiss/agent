# Inventory: where the hub asks for the person

This part lists every place of the hub's source that asks for a confirmation, a passkey or an approval of the person, or that answers by who asks.
Each place names the row of section 4 of [ADR-4749](../adr/4749-a-full-access-agent-is-never-restricted-compared-with-its-person.md) it belongs to, its state and who opens it for the agent with full access.

The register behind it is `tests/platform/hub/agents/person_steps.py`.
The light check `tests/platform/test_person_steps.py` reads the source of the hub and holds this document, the register and the request gate (`agent_hub.agents.scope`) to each other.
A place added in the code alone fails the check, and so does a row whose place is gone or whose state no longer fits the gate.

## How a place is found

The check reads every module of `src/agent_hub` and finds a place by one of four signs:

- **code**: an answer with the error code `confirmation_required` or `pairing_gesture_required`.
- **reason**: a refusal with the reason `human_only`, `personal_agent_only` or `release_approval_required`.
- **passkey**: a call that starts or verifies a ceremony of a passkey.
- **caller**: a branch on whether the caller is an agent or a session.

Every name of an error code or reason that speaks of a person, a passkey, a gesture, a confirmation or an approval is judged once: it is one of the signs above, or the register says why it asks for nobody.

## The states

- **open**: the agent with full access takes the step with the proof of its own key.
- **own form**: the step has a form of its own for an agent, written in the decision named beside it, and the gesture stays the person's own way.
- **opens**: the step is kept for the person today, and the pull request named beside it opens it.
- **not full access**: the place limits only a caller that was not given full access, or a revoked agent.
- **sign-in**: the place is the sign-in of a person with a passkey; an agent signs in with its own key.
- **open work**: the row has no pull request yet, and the table of the open work below names the written reason and what follows.
- **stays with the person**: a standing rule keeps the step with the person, and the table of these rows below names the rule.

Every row that is still open names the pull request that opens it, or it is open work with its reason.
Only a standing rule keeps a step with the person, and no place of the hub's source is in that state.
A place that asks for a confirmation, a passkey or an approval is never open work: it is open, or it names the pull request that opens it.

## What a person can do directly on github.com

What a person can do directly on github.com is possible for that person, and so for the person's agent with full access through the platform.
The platform is never stricter than GitHub for them.
The platform's ban on deleting binds what the built software does by itself, not what a user or an administrator orders.
A merge into a production branch keeps its normal way.

## The pull requests that open steps

- #5003: group A: agents, sign-in and keys
- #5312: group B: approval keys, deploy devices, deploy signatures and the release approval
- #4990: group C: acts on GitHub with the person's own account
- #5610: group C: deleting a branch on GitHub
- #5429: group D: screens, and the switch and the release of the laptop bridge
- #5546: group D: opening a screen from the hosted orchestrator
- #5552: group D: serving the laptop bridge from the hosted orchestrator
- #5576: group D: the protection level of the person's own laptop
- #5813: group D: the mail provider login and the personal vault
- #5505: group D: the mail provider login inside a session
- #5431: group D: the terminal of a session and a task another orchestrator of the person leads
- #5556: group D: the messages of the linked Telegram account
- #5430: group D: the sign-in pages the tool opens and waits for

A pull request that opens a step changes the row of its place in the same change: the state becomes **open**, and the route leaves the table of the gate.

## The places

| Place | Found by | Asks for | Row | State | By |
|---|---|---|---|---|---|
| `stepconfirm/gate.py::_admit` | code | confirmation | A10 | opens | #5312 |
| `stepconfirm/person.py::confirm` | passkey | passkey | A10 | own form | ADR-5003 section 8 |
| `stepconfirm/routes.py::post_step_confirmation_confirm` | caller | caller | A10 | own form | ADR-5003 section 8 |
| `stepconfirm/agent.py::open_ask` | reason | confirmation | A10 | opens | #5312 |
| `agents/store.py::gesture_session` | code | passkey | A1 | open | ADR-5003 |
| `agents/store.py::approval_session` | passkey | passkey | A1 | open | ADR-5003 |
| `agents/store.py::_admit` | passkey | passkey | A1 | open | ADR-5003 |
| `agents/routes.py::_confirm` | caller | caller | A1 | not full access | ADR-5003 |
| `agents/routes.py::_session_user` | caller | caller | A2 | not full access | ADR-5003 |
| `agents/fullaccess.py::require_active_full` | caller | caller | A10 | not full access | ADR-4880 |
| `agents/passkeys.py::begin` | passkey | passkey | A4 | own form | ADR-5003 section 8 |
| `auth/passkeys_manage.py::begin_add` | passkey | passkey | A4 | own form | ADR-5003 section 8 |
| `auth/register.py::begin` | caller | caller | A4 | own form | ADR-5003 section 8 |
| `auth/register.py::_shape_check.check` | caller | caller | A4 | own form | ADR-5003 section 8 |
| `auth/register.py::finish` | passkey | passkey | A4 | own form | ADR-5003 section 8 |
| `auth/register.py::begin_invited` | passkey | passkey | sign-in | sign-in | ADR-071 |
| `auth/login.py::begin` | passkey | passkey | sign-in | sign-in | ADR-056 |
| `auth/login.py::finish` | passkey | passkey | sign-in | sign-in | ADR-056 |
| `auth/ceremonies.py::create_ceremony` | passkey | passkey | sign-in | sign-in | ADR-056 |
| `auth/recovery.py::finish` | passkey | passkey | A6 | sign-in | ADR-5003 section 8 |
| `me/recovery_code.py::begin` | passkey | passkey | A6 | open | ADR-5003 |
| `me/recovery_code.py::take` | passkey | passkey | A6 | own form | ADR-5003 section 8 |
| `me/recovery_code.py::verify_assertion` | passkey | passkey | A6 | own form | ADR-5003 section 8 |
| `me/routes.py::put_bundle` | passkey, reason | passkey | A6 | own form | ADR-5003 section 8 |
| `orgs/routes.py::person_steps` | reason | caller | A8 | not full access | rule E-72 |
| `http/pipeline.py::check_auth` | caller | caller | gate | not full access | ADR-056 |
| `auth/approval_passkeys.py::begin` | passkey | passkey | B2 | opens | #5312 |
| `auth/approval_passkeys.py::finish` | passkey | passkey | B2 | opens | #5312 |
| `release/approvals.py::approve` | passkey | passkey | B1 | opens | #5312 |
| `release/gate.py::verify_approval` | passkey | passkey | B1 | opens | #5312 |
| `release/gate.py::_verified` | passkey | approval | B1 | opens | #5312 |
| `release/text.py::refuse_unapproved` | reason | approval | B1 | opens | #5312 |
| `personacts/store.py::create` | reason | approval | B1 | opens | #5312 |
| `release/canary.py::require` | reason | approval | B5 | opens | #5312 |
| `deploy/approval.py::verify_approval` | passkey | passkey | B4 | opens | #5312 |
| `deploy/approval.py::read` | passkey | approval | B4 | opens | #5312 |
| `personacts/routes.py::_sealed` | reason | confirmation | C1 | opens | #4990 |
| `vnc/routes.py::require_computer` | reason | computer | D3 | opens | #5546 |
| `hostbridge/service.py::require_personal` | reason | computer | D4 | opens | #5552 |
| `credentials/routes.py::reveal_org_kas.work` | reason | caller | D5 | opens | #5813 |
| `credentials/orgkas.py::admit` | reason | caller | D6 | opens | #5813 |
| `subscriptions/orgowned.py::_open_rotation` | reason | caller | D6 | opens | #5813 |

## The routes of the request gate

The request gate answers these routes to an agent before their handler runs.
The table follows `ORCHESTRATOR_EXCEPTIONS`, `EXCEPTIONS` and `AGENT_PROVEN_STEPS` of `agent_hub.agents.scope`.

| Route of the gate | Row | The person | Opened by |
|---|---|---|---|
| `POST /v1/workgroups/{wg}/release-approvals` | B1 | approves a release with a passkey | #5312 |
| `POST /v1/me/approval-passkeys/register/begin` | B2 | starts the registration of an approval key | #5312 |
| `POST /v1/me/approval-passkeys/register/finish` | B2 | finishes the registration of an approval key | #5312 |
| `DELETE /v1/me/approval-passkeys/{credential_id}` | B2 | removes an approval key | #5003 |
| `POST /v1/workgroups/{wg}/deploy-targets` | B3 | registers a deploy device | #5312 |
| `POST /v1/deploy-targets/{id}/signatures` | B4 | signs a deploy | #5312 |
| `POST /v1/orgs/{org}/person-acts` | C1 | acts on GitHub with their own account | #4990 |
| `POST /v1/vnc/{request}/passes` | D1 | takes the pass to a screen | #5429 |

## The rows beyond the hub's source

These rows of section 4 of ADR-4749 have no place the check finds in the hub's source, because they lie in the tool, in the runner or in a row of the parity matrix.
Each names the pull request that opens it, or it is open work, or a standing rule keeps it with the person.

| Row | What | By |
|---|---|---|
| C2 | deleting a branch on GitHub | #5610 |
| C2 | the other acts a person does directly on github.com | open work |
| D4 | the protection level of the person's own laptop | #5576 |
| D6 | the mail provider login inside a session | #5505 |
| D7 | showing a value of the personal vault | #5813 |
| D8 | the terminal of a session | #5431 |
| D9 | acting as support | stays with the person |
| D12 | the messages of the linked Telegram account | #5556 |
| D13 | a task or pull request another orchestrator of the person leads | #5431 |
| D15 | the sign-in of a mailbox and of the Telegram account of the vault | open work |

## The open work

A row that is open work has no pull request yet.
It carries a written reason and what follows, and the check fails when one of them is missing.

| Row | Why it has no pull request yet | What follows |
|---|---|---|
| C2 | the general request for what a person does directly on github.com builds on #5610 | pull requests of their own after #5610, each named here with its number |
| D15 | #5430 brings the sign-in pages of the other commands first | a pull request of its own after #5430 |

## The rows that stay with the person

A standing rule keeps such a row with the person, and no pull request opens it.
The row names the rule, and the check fails when the rule is missing.

| Row | The rule that keeps it with the person |
|---|---|
| D9 | the DFX credentials stay protected with the person's hardware key, which is the standing rule on secrets, so no pull request opens the step |
