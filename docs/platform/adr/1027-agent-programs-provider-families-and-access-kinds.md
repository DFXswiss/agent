# ADR-1027: Agent programs, provider families and access kinds – one combination per task

Status: Accepted (2026-12-12, owner decision 12.12.2026 on pull request #1027, decisions 1 to 7 below). Amends
[ADR-538](538-a-runner-is-only-hardware.md) §3, [ADR-021](021-single-agent-software-v1.md),
[ADR-791](791-one-model-and-provider-family-per-session.md) §1 and
[ADR-818](818-the-hub-chooses-the-subscription-of-a-session.md) §2; supersedes the draft ADR-431 of pull request #431,
which never landed. Built behind the feature switch `multi_agent` (section 8); the runtime of the new programs needs
the relay part of ADR-538 P3 (section 7), which is not in `develop` yet.

- [KONZEPT](../KONZEPT.md): [§4 Punkt B1](../KONZEPT.md#k-4-b1), [E-62](../KONZEPT.md#e-62), [E-65](../KONZEPT.md#e-65), [E-73](../KONZEPT.md#e-73), [§5](../KONZEPT.md#k-5)
- Deviates from DESIGN.md: no
- Summary: Next to Claude Code two further agent programs are allowed: Codex (`codex-app-server`, provider family `openai`) and the Antigravity CLI `agy` (`antigravity-cli`, provider family `google`, model Gemini 4 Neon), each by a subscription login of the owner or an API key of the owner. A task is pinned at its creation to one combination of agent program, provider family and access kind (taken from the workgroup's default when the creator names none) and keeps it for its whole life - every session, resume, restart, re-placement, failover successor and subagent - without any fallback; a combination that cannot run fails visibly with `combination_unavailable`. The keys and logins of the new families never touch a runner device: the central model relay of ADR-538 §3 carries them, so the feature runs only once that relay is deployed.

Decision of the owner, numbered after its pull request (`adr/README.md`).

## Context

- [KONZEPT §4 Punkt B1](../KONZEPT.md#k-4-b1) and [ADR-021](021-single-agent-software-v1.md) allowed Claude Code as
  the only agent software of version 1; [§4 Punkt B6](../KONZEPT.md#k-4-b6) left other agent software optional.
- [ADR-791](791-one-model-and-provider-family-per-session.md) binds every session to one provider family (`claude`,
  `openrouter`) and one model; [ADR-818](818-the-hub-chooses-the-subscription-of-a-session.md) lets the hub decide the
  model access of every session; [ADR-538](538-a-runner-is-only-hardware.md) (rule [E-62](../KONZEPT.md#e-62)) takes
  every credential off the runner devices and routes model requests through a central model relay (§3, package P3).
- Pull request #431 by joshuakrueger-dfx (head `7848aa0893e97a51454bbd44c1b212715333da0a`) integrated Codex and a
  Gemini runtime into the guest and the runner. It provisioned the provider keys on the runner device, which E-62
  forbids, and its draft ADR-431 never landed. Pull request #1027 replaces it; section 10 lists what was carried over.
- On 2026-12-12 the owner decided the seven points of the next section.

## Decision

### 1. The owner decisions of 12.12.2026

1. **No exception to E-62** (owner decision 12.12.2026, [ADR-538](538-a-runner-is-only-hardware.md)). OpenAI and
   Google keys and logins never go through a runner device. They are carried by the central model relay of ADR-538 §3
   (package P3). The runner never opens, checks, stores or provisions them.
2. **Further agent programs** (owner decision 12.12.2026, [KONZEPT §4 Punkt B1](../KONZEPT.md#k-4-b1),
   [ADR-021](021-single-agent-software-v1.md), R-4.1). Codex (OpenAI) and the Antigravity CLI `agy` (Google, model
   Gemini 4 Neon) are allowed agent programs next to Claude Code.
3. **New provider families** (owner decision 12.12.2026, [ADR-791](791-one-model-and-provider-family-per-session.md)).
   `openai` and `google` are provider families separated exactly like `claude` and `openrouter`: disjoint models, a
   binding that never crosses families, `model_not_allowed` for a session served across families.
4. **Google** (owner decision 12.12.2026). Gemini 4 Neon runs through `agy`; access by a Google AI Pro/Ultra login
   (`subscription`) or a Gemini API key (`api_key`).
5. **OpenAI** (owner decision 12.12.2026). Codex runs by a ChatGPT plan login (`subscription`) or an OpenAI API key
   (`api_key`).
6. **One combination for the task's whole life** (owner decision 12.12.2026). A task keeps its combination - agent
   program, provider family, access kind - for its whole life: every session, resume, restart, re-placement, failover
   successor and subagent. There is no fallback; the existing fallback settings (`fallback_own_to_dfx`,
   `fallback_operator_to_platform`, the task's consent `model_consent`) do not apply to it. A combination that cannot
   run fails visibly with the reason `combination_unavailable`, naming what is missing (section 6).
7. **A default per workgroup** (owner decision 12.12.2026). Each workgroup has a default combination (agent program,
   provider family, access kind, model), editable by workgroup admins in the dashboard and by CLI and API. A new task
   without an explicit choice takes it at its creation and keeps it. The migration gives every existing workgroup
   `claude-code` / `claude` / its current access kind / model null.

### 2. Identifiers (the specification the code follows)

| Name | Values |
|---|---|
| Feature switch | `multi_agent` in `src/agent_hub/features.json`: `dev` true, `local` true, `stg` false, `prd` false |
| `agent_program` | `claude-code`, `codex-app-server`, `antigravity-cli` |
| Device runtime feature | `agent.codex-app-server`, `agent.antigravity-cli` - announced by a device only with an attested golden that contains the program |
| `provider_family` | `claude`, `openrouter`, `openai`, `google` |
| `access_kind` | `subscription`, `api_key`, `platform` |
| Credential kinds | `openai_api_key`, `openai_subscription`, `google_api_key`, `google_subscription` |
| Failure reason | `combination_unavailable` with `detail` one of `relay`, `device_runtime`, `credential`, `feature_off` |
| Conflict | `409 combination_fixed` |

**The allowed combinations** are one table, `agent_hub.agents.combinations`, the single source for the hub, the API,
the CLI and the web:

| `agent_program` | `provider_family` | `access_kind` |
|---|---|---|
| `claude-code` | `claude` | `subscription`, `api_key` |
| `claude-code` | `openrouter` | `platform` |
| `codex-app-server` | `openai` | `subscription`, `api_key` |
| `antigravity-cli` | `google` | `subscription`, `api_key` |

Every other triple is refused (`400 request_invalid`).

### 3. Credentials

- The four credential kinds are records of the owner like the Claude records, **sealed only to the central
  executor's key** (ADR-538 §1, "sealed to the central executor"), never to the platform key of ADR-470 and never to a
  runner device.
- The check of a record, the subscription login and the renewal of its token are **device requests the hub offers
  only to a central executor** (ADR-538 §2, as `credential.check` and `claude.login`). A runner device never receives
  them.
- The subscription logins run in the login VMs of the central executor (ADR-538 §2); the login of `agy` and of Codex
  takes the program's own headless or device-code flow where the provider offers one (sources, section 11).

### 4. Contract: API and CLI

- `POST /v1/tasks` takes the optional fields `agent_program`, `provider_family`, `access_kind` and `model_id`. Absent:
  the workgroup's default (section 5) is taken at creation. A triple outside the table of section 2, or a model that
  does not belong to the family: `400 request_invalid`.
- Every task answer carries `combination {agent_program, provider_family, access_kind, model_id}`.
- `agent_program`, `provider_family` and `access_kind` never change after creation: a write that would change one is
  refused with `409 combination_fixed`. The model may change only inside the pinned family (ADR-791 §8: it serves the
  next main session).
- `GET /v1/workgroups/{wg}` carries `agent_default {agent_program, provider_family, access_kind, model_id}` and
  `agent_combinations` (the rows of the table of section 2).
- `PUT /v1/workgroups/{wg}/agent-default` sets the default; only a workgroup admin; audited.
- Agent tool: `agent-platform workgroup agent-default show|set --program <p> --family <f> --access <k> [--model <m>]`.

### 5. The workgroup default and its migration

- Every workgroup has exactly one default combination. A hub migration adds it and sets every existing workgroup to
  `claude-code` / `claude` / the access kind it runs on today / model null, so the behaviour of existing workgroups
  does not change. A new workgroup gets the same default.
- A task takes the default at its creation and stores it; a later change of the default changes no existing task.

### 6. Pinned for the task's whole life, and placement

- The combination is stored with the task and copied to every session of it: main sessions, resumes, restarts,
  re-placements, failover successors (`failover_of`) and subagents. A subagent request that names another program,
  family or access kind is refused; a model of the pinned family is allowed (ADR-791 §2).
- ADR-791's binding holds as before; the pinned family is the family it binds to, and the hub's decision of ADR-818
  walks only the pinned access kind.
- **Placement rule.** A session of a task whose program is not `claude-code` is placed only on a device that announces
  the runtime feature of that program (`agent.codex-app-server`, `agent.antigravity-cli`). This holds at every place
  that places a session: creation, retry, follow-up prompt, transition, reschedule, wake, the failover sweep and
  subagents. A device announces the feature only with an attested golden that contains the program.
- **No fallback.** When the combination cannot run, the session fails with `combination_unavailable` and its `detail`:
  `feature_off` (the switch `multi_agent` is off), `device_runtime` (no device announces the program's runtime
  feature), `credential` (the owner has no record of the pinned kind for the family), `relay` (the relay of section 7
  is not deployed). The task page and `agent-platform task show` name the missing part. Nothing is tried on another
  program, family or access kind.

### 7. Access order of the new families and the relay dependency

- For `openai` and `google` the access order of [ADR-818](818-the-hub-chooses-the-subscription-of-a-session.md) §2 has
  exactly one route: `relay`, with the pinned access kind and the owner's credential record of the matching kind. No
  own key on a device, no organization subscription, no operator pool, no platform access.
- **The relay is not in `develop`.** The central model relay with session grants (ADR-538 §3) is part of package P3.
  Pull request #944 builds package P2 and pull request #945 the first part of P3; neither carries the relay of a model
  key. The relay part of ADR-538 P3 that carries a model key must land before this feature can run a session of the
  new families. Until then the hub fails every start of such a session with `combination_unavailable`, `detail`
  `relay`.

### 8. The feature switch

`multi_agent` in `src/agent_hub/features.json` (`dev` true, `local` true, `stg` false, `prd` false). Off: everything
behaves as before this decision: a request that names a combination other than `claude-code` with `claude` or
`openrouter` is refused with `combination_unavailable` `feature_off` (never silently changed), a task of such a
combination that exists already fails its next start the same way, and no device is asked for a runtime feature.

### 9. The runtimes in the guest

- Codex runs as its app server (`codex app-server`), `agy` in its non-interactive mode, each in the session sandbox of
  [ADR-021](021-single-agent-software-v1.md) under the same acceptance as Claude Code (amended there): its own Linux
  account, no root, the work VM's network rules, the session's workspace only, no credential in the VM.
- Each program's model endpoint is the session gateway of the guest (05-runner.md §10.2), whose upstream is the
  central model relay; the gateway's allow-list holds the pinned family's models only.

### 10. Carried over from #431

Pull request #431 by joshuakrueger-dfx (head `7848aa0893e97a51454bbd44c1b212715333da0a`) is closed by #1027. Its draft
ADR-431 never landed and is superseded by this decision. Carried over, each named in its commit ("Carried over from
#431 by joshuakrueger-dfx."): the guest-side adapters that drive the Codex app server and the Gemini runtime and map
their events onto the session's event stream, and their tests. Not carried over: the provisioning of provider keys on
the runner device (against E-62), the fallback between programs, and the Gemini CLI as the Google runtime (section 11).

### 11. Sources and open points

The official sources and what they say are recorded in the section "Sources" below; the open points are the owner's
and are not decided here.

## Sources

Collected 2026-12-12 from the providers' official pages; see the amendment of this section in the same pull request.

## Alternatives

- **Provision the provider keys on the runner device, as #431 did.** Rejected by the owner (decision 1): no exception
  to E-62.
- **Fall back to Claude Code when a new program cannot run.** Rejected (decision 6): a task keeps its combination; a
  fallback would mix families (ADR-791) and spend another access than the one the owner chose.
- **A combination per session instead of per task.** Rejected (decision 6): resumes, failovers and subagents would
  each need their own choice, and a task's conversation would cross programs.
- **Gemini CLI for the Google family.** Not taken: Google states that the Gemini CLI no longer serves consumer plans
  (section 11); `agy` runs Gemini 4 Neon with both access kinds.

## Consequences

- Three agent programs, four provider families; one combination per task, visible on every task answer.
- No credential of the new families reaches a runner device or a VM; the feature depends on the relay of ADR-538 P3.
- A golden that should run the new programs must contain and attest them; devices without it get no such session.
- The fallback settings stay meaningful for `claude` and `openrouter` only.
