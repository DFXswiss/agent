# Runner logic inventory: additions for device code develop changed up to ffdd2a3

Every hunk of the diff fc9d22e..ffdd2a3 of the device packages (`src/agent_runner`, `src/agent_guest`; `src/agent_cli` is unchanged) outside `src/agent_runner/telegram/` was read: 24 code files, two contract notes and one migration.
Of the six pull requests in that range only two touch these files: #791 (one model and provider binding per session, ADR-791) and #706 (the Telegram channel of the hosted orchestrator, whose own package is recorded as TG-01 to TG-14). #791 brought five decisions no existing item covers:
the device prefers its own stored binding to the hub's and binds a session itself, keeps a second table of provider families with a fallback order of its own, ends sessions it judges served across families, refuses restores whatever the hub offered, and gives a subagent its parent's binding. #706 brought one outside its package:
the guest's admission of a Telegram text. #791 also removed the model switch of a running session, so the code of SE-28 and the name `Provisions.models` of MQ-43 no longer exist (both items say so).
Line numbers refer to ffdd2a3, except those in modules the pull request of the ADR-072 addendum of 2026-12-12 changed, which refer to its head (see the inventory's status line).

## Modules

`src/agent_runner/model/access.py` | DV-01, DV-02, DV-03
`src/agent_runner/model/gateways.py` | DV-03
`src/agent_runner/model/usage.py` | DV-03
`src/agent_runner/contexts/restore.py` | DV-04
`src/agent_runner/contexts/store.py` | DV-04
`src/agent_runner/sessions/events.py` | DV-04
`src/agent_runner/sessions/desired.py` | DV-02
`src/agent_runner/subagents/controller.py` | DV-05
`src/agent_guest/orchestrator.py` | DV-06

## Items

### DV-01  The device binds a session to a provider family and model and prefers its own binding to the hub's
- where: `src/agent_runner/model/access.py` `binding` (319), `bound` (331), `_remember` (706), `walk` (597), `BINDING_SQL` (295)
- names: `agent_runner.model.access:binding`, `agent_runner.model.access:bound`, `agent_runner.model.access:_remember`, `agent_runner.model.access:BINDING_SQL`
- kind: local-state, choose, fallback
- decides: that a session's binding is what this device stored at its first resolution (`runner.session.bound_family`, `bound_model_id`) and only otherwise the binding the hub sent (`Desired.bound_family`); that the first resolution binds the session to the family of the access the device's own walk picked and to the model it chose;
  and that a bound session runs that model as a required model whatever its entry says now.
- inputs: the local session row, the hub's `binding` of the desired entry, the result of the device's walk (MQ-21) and model choice (MQ-30).
- hub knows today: it keeps a binding per session (hub migration `0099_session_model_binding`, derived from the transitions in `src/agent_hub/sessions/transitions.py`) and sends it as `binding`; it does not learn that the device used a different local one.
- two devices differ: the device that started a session keeps its own row even when the hub's binding says otherwise, while a device that takes the session over uses the hub's; an unbound session is bound by whichever device resolves it first, from that device's caches and catalog.
- verdict: moves
- why: the hub chooses the access and model of a session (MQ-21, MQ-30) and so sets the binding; the device carries out the binding it is sent, keeps no binding of its own and refuses a start without one with `decision_missing`.
- adr538: P3
- risk: high

### DV-02  A second table of provider families on the device, with its own fallback order inside a family
- where: `src/agent_runner/model/access.py` `FAMILY_OF` (287), `KINDS_OF` (290), `family_serves` (298), `foreign` (303), `family_kinds` (310), `serves` (533-534); `src/agent_runner/sessions/desired.py` `FAMILIES` (72)
- names: `agent_runner.model.access:FAMILY_OF`, `agent_runner.model.access:KINDS_OF`, `agent_runner.model.access:family_serves`, `agent_runner.model.access:foreign`, `agent_runner.model.access:family_kinds`, `agent_runner.sessions.desired:FAMILIES`
- kind: policy-check, fallback, rank
- decides: which access kind belongs to which provider family, whether a model is one of another family (the device's catalog allows it only for access kinds of other families), that a bound session walks only the kinds of its family, and that when the owner's preference names no kind of that family the session walks every kind of the family in the device's own `AUTO_ORDER`.
- inputs: the constant tables, the device's model catalog, the owner's preference, the binding of DV-01.
- hub knows today: it holds the same table and test (`_FAMILY_OF` in `src/agent_hub/sessions/transitions.py`, `foreign` in `src/agent_hub/models/families.py`) against its own catalog; it does not know the device's catalog or which kinds the device walked.
- two devices differ: two releases or catalogs class the same model differently, so one device serves a session another refuses; the fallback order serves a session from an access the owner's preference does not name, with another cost class.
- verdict: removed
- why: once the hub names the access of a session (MQ-21) there is no walk to filter and no order to fall back on; the family rule then exists once, at the hub.
- adr538: P3
- risk: high

### DV-03  The device ends sessions it judges served across provider families
- where: `src/agent_runner/model/gateways.py` `misbound` (518), `_ended_misbound` (531), `check_binding` (547), `refresh` (555), `refresh_all` (596, 600), `CHECKED` (125); `src/agent_runner/model/usage.py` `_foreign` (185), `REFUSED_MODEL` (181); `src/agent_runner/model/access.py` `Provisions.refused` (168), `bound` (339), `NOT_ALLOWED` (74)
- names: `agent_runner.model.gateways:misbound`, `agent_runner.model.gateways:_ended_misbound`, `agent_runner.model.gateways:check_binding`, `agent_runner.model.gateways:CHECKED`, `agent_runner.model.usage:_foreign`, `agent_runner.model.usage:REFUSED_MODEL`, `agent_runner.model.access:Provisions.refused`, `agent_runner.model.access:NOT_ALLOWED`
- kind: policy-check, admit, local-state, schedule
- decides: at every renewal run, also for suspended sessions, that a session fails with `model_not_allowed` and its guest session is stopped when its gateway answered `400` for a model the device's catalog classes as another family, when its binding names another family than its access, or when its bound model is of the other family; a start or resume with such a binding is refused the same way.
- inputs: the gateway's usage records, a set in the daemon's memory, the binding of DV-01, the local session row, the device's catalog.
- hub knows today: the failure reason in the transition; it holds the binding and the access of the session and could make the same judgement, but does not order the end.
- two devices differ: the mark from a gateway refusal lives in one daemon's memory, so after a restart the session stays until the next refusal; devices with different catalogs end or keep the same session.
- verdict: moves
- why: ending a session is the hub's order (WP-22): the device reports the gateway's refusal as a fact, and the hub, which holds binding, access and the one catalog, ends the session; with ADR-538 the relay refuses the request centrally.
- adr538: P3
- risk: high

### DV-04  The device refuses a restore for provider-family reasons, whatever the hub offered
- where: `src/agent_runner/contexts/restore.py` `Restorer._refuse` (799), `Restorer.restore` (821), `Restorer.amend` (576-668), `Restorer.fallback` (688-705), `_family` (1054), `_crossed_unbound` (1063), `refused_reason` (1091), `MODEL_FAMILY_LINE` (172); `src/agent_runner/contexts/store.py` `crossed` (463), `access_of` (449);
  `src/agent_runner/sessions/events.py` `fail` (64-65), `CROSSED_REASON` (33)
- names: `agent_runner.contexts.restore:Restorer._refuse`, `agent_runner.contexts.restore:_family`, `agent_runner.contexts.restore:_crossed_unbound`, `agent_runner.contexts.restore:refused_reason`, `agent_runner.contexts.restore:MODEL_FAMILY`, `agent_runner.contexts.restore:MODEL_FAMILY_CHANGED`, `agent_runner.contexts.restore:MODEL_FAMILY_LINE`, `agent_runner.contexts.store:crossed`,
  `agent_runner.contexts.store:access_of`, `agent_runner.sessions.events:CROSSED_REASON`
- kind: admit, policy-check, local-state, fallback
- decides: that a checkpoint is not restored when its session failed with `model_not_allowed` on this device (the local mark `model_crossed`), when that session ran before the binding existed on a model of the other family than its access, or when its family (the local row, else the family the hub named) differs from the restoring session's;
  that after the hub's `context_refused` with reason `model_family` a cached checkpoint may still be chosen; and that the session then starts a new conversation with a harness line worded on the device.
- inputs: the local rows of both sessions, the mark `model_crossed`, the device's catalog, `context.family` and `context_refused.reason` of the desired entry.
- hub knows today: it applies the same rule to the checkpoints it holds (`conversation` in `src/agent_hub/contexts/start_failures.py`) and sends the refusal and the family; it does not know the device's mark or its cached checkpoints, and sees only the audit `session.context_fallback` with `model_family_changed`.
- two devices differ: the mark exists only on the device that ended the session, so another device with a cached copy would restore the conversation; the same checkpoint is restored on one device and refused on another whose catalog or rows differ.
- verdict: removed
- why: the hub names the object to restore (CT-15) and already holds the family rule; the device restores what is named, and the text of the harness line arrives with the start.
- adr538: none
- risk: high

### DV-05  A subagent takes its parent's binding as the device knows it
- where: `src/agent_runner/subagents/controller.py` `inherited` (236), `Subagents` start of a child (346-348)
- names: `agent_runner.subagents.controller:inherited`
- kind: choose, fallback, local-state
- decides: that a child which names no model, in a task without a required model, is bound to its parent's family and model, read from the device's row of the parent and only otherwise from the hub's binding of the parent; a child of an unbound parent is left to bind itself at its first resolution (DV-01).
- inputs: the child's request, the desired entry and the local row of the parent.
- hub knows today: the parent's binding; the child's only after its first transition.
- two devices differ: the device's own row of the parent wins over the hub's binding, so the same request yields a child of another family or model on another device.
- verdict: moves
- why: the same choice as SE-53: the hub sends the child's access, model and binding with its start.
- adr538: P3
- risk: medium

### DV-06  The guest admits a Telegram text from its own view of the orchestrator and classes the tool's refusals
- where: `src/agent_guest/orchestrator.py` `Orchestrator.telegram` (520), `TELEGRAM_COMMAND` (104), `TELEGRAM_REFUSALS` (105), `CAUSE_RE` (112); `src/agent_guest/control_routes/orchestrator.py` `telegram` (87)
- names: `agent_guest.orchestrator:Orchestrator.telegram`, `agent_guest.orchestrator:TELEGRAM_REFUSALS`, `agent_guest.orchestrator:TELEGRAM_COMMAND`
- kind: admit, policy-check
- decides: that a text is handed to the orchestrator's tool only for the session the guest holds as claimed orchestrator, in a running state and with a known task; and which control code each refusal of the tool becomes (`state_conflict`, `request_invalid`, `id_conflict`, everything else `unavailable` = outcome unknown), which the runner uses to keep, drop or repeat the text (TG-07).
- inputs: the guest's orchestrator record, its session state, the tool's exit code.
- hub knows today: the tool asks the hub whether the session is the user's hosted orchestrator before it signs the prompt, so the admission proper is the hub's; the guest's own refusals reach only the runner.
- two devices differ: little: a guest of another release classes a tool code differently, so the runner keeps a text another would drop.
- verdict: stays
- why: the guest only refuses what it cannot carry out (no claimed, running orchestrator in this VM), loudly and with the tool's code passed on as `cause`; the admission is the hub's. The route itself leaves the device when the bridge moves to the central executor (WP-34).
- adr538: P4
- risk: low
