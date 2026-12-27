# ORCHESTRATOR-CLAIM – a claim on the passes and a lead per task and pull request

ADR-2807; hub module `agent_hub.orchestration`, tool module `agent_platform.missionclaim`.
A user may run several orchestrators at once: local sessions of the agent tool and the hosted orchestrator.
They share one claim on the passes, leads per task and per pull request, and one list of watched tasks, all in the clear and per user.

## Who holds
- A holder is `{agent_id, name}`: a local agent with the name its session declares, or `{agent_id: null, name: "hosted"}` for the hosted orchestrator.
- A local agent declares its name with the header `Agent-Lead` (`[a-z][a-z0-9-]{0,31}`, never `hosted`; another value is `400 request_invalid`).
- The header is not signed: it keeps the sessions of one computer apart and is no boundary of security, since they share one agent key and all act for the same user.
- The hub ignores it for the hosted orchestrator, whose name it fixes itself, for the browser and for the agent of an ordinary session.

## Routes (`user`)
- `GET /v1/me/orchestration` answers `{caller, claim, leads, leads_cut, watched, watched_cut}`: the caller's own holder (null without a name), the live claim, the live leads and the watched tasks, at most 500 of each.
- With `repo` and `number` (both or neither) `leads` holds only the lead that decides for this pull request: its own, else that of its task; audit `read.me.orchestration`.
- `POST /v1/me/orchestration/claim` takes `{action: take|renew|handover|release, seconds, to}`; `seconds` 300 to 7200, default 2700; `to` exactly with `handover`.
- `POST /v1/me/orchestration/leads` takes `{action: set|handover|end, target, until, to, force}`; `target` is `{task_id}` or `{repo, number}`; `until` at most 14 days ahead, needed by `set`.
- `force` is the user's word against another orchestrator's lead and is audited as `forced`; the claim has none.
- `POST /v1/me/orchestration/watched` takes `{action: add|remove, task_id}`.
- The agent of an ordinary session is refused every write and read of them (`403 mode_needs_instruction`).

## Refusals
- `409 conflict` with `detail.reason` `claim_held`, `claim_not_held`, `led_by_other`, `lead_not_held` or `lead_name_missing`; `claim_held` and `led_by_other` name `holder` and `until`.
- Every write of an orchestrator on a task or a pull request the hub sees in the clear is refused `led_by_other` while another orchestrator leads it (`agent_hub.orchestration.gate`, called by the request pipeline).
- The hosted orchestrator is also refused these writes `claim_held` while it works in the turn of a pass and another orchestrator holds the claim, as after a pause for the model quota in which the claim expired; while nobody holds the claim it goes on.
- That ends when the session rests or a person begins a turn; [ORCHESTRATOR-PASSES](ORCHESTRATOR-PASSES.md) names its limits.
- A Telegram text of the user, which the orchestrator's agent sends to its own task with `running_only`, is refused for no claim, also in the turn of a pass; a lead on that task still refuses it, and a prompt without that mark is a write like any other.
- Both are judged before the write and once more in the write's own transaction under the audit lock, under which every lead and claim changes hands, so a handover in between refuses the write (`agent_hub.audit.chain.rechecked`).
- The person in the web, a local agent without a name and an ordinary session are never refused for a lead.

## Audit
- `orchestration.claim {step, holder, holder_agent, to, to_agent, until}`, `orchestration.lead {step, forced, holder, before, to, until}` with the agents, `orchestration.watch {step, holder}`.

## Tool
- `mission claim take|renew|handover|release|show`, `mission lead set|handover|end|list`, `mission watch add|remove|list`.
- `--as <name>` on every command, or `AGENT_PLATFORM_LEAD`, declares the name; an older hub ignores the header.
- The hub cannot read which pull request the sealed order of `pr ready` names, so the tool asks it for the lead first.
