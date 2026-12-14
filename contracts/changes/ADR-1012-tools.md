# ADR-1012-tools – the hub decides what the orchestrator session withholds

Contract change after the second review of #1012 (rule E-76 of the concept; ADR-027 section 3, additive): the guest and
the runner no longer recognise the built-in profile `task_orchestrator` by its name; the hub sends what they apply.

## Added

- Contract: `common.json#/$defs/device_agent_profile`
  - Added: a session's effective profile as a device gets it - `agent_profile` with the optional `withheld_tools`
    (`Edit`, `NotebookEdit`, `Write`: the agent's own tools the guest neither offers nor allows), `brief`
    (`orchestrator_session`: the brief of the section "Orchestrator session" of the rules for a main session) and
    `children_at_hub` (`true`: the runner leaves the check of a child profile to the hub; never sent to a guest).
- Contract: `api/device-state.response.json` (`agent_profiles.sessions`, `agent_profiles.workgroups`) and
  `api/device-operations.response.json` (`child_profile`)
  - Changed: the profiles are `device_agent_profile`. The hub adds the new fields only for a device that announced the
    feature `profile.tools` (`agent_hub.profiles.device_state.device_json`), because the parser of an older runner
    refuses unknown fields of a profile; for the computed `task_orchestrator` only, so only the main session of a task
    handled by an orchestrator session gets them, never one of its children.
- Contract: `guest/sessions-create.request.json` (`profile`)
  - Changed: the profile is `device_agent_profile`. Guest change `src/agent_guest/contract_changes/ADR-1012-tools.json`
    (ADR-491): the runner sends `withheld_tools` and `brief` only to a guest with the change or a new VM
    (`agent_runner.profiles.session_request.PROFILE_TOOLS`), never `children_at_hub`.

Every new field is optional: a profile of the form before stays valid everywhere.

## Older devices

A runner without `profile.tools` gets the profile without the fields and its guest decides as its golden was built: a
guest with `ADR-1012-guest` withholds the file tools of `task_orchestrator` by name and gives the brief, a guest before
it does neither. A guest without `ADR-1012-tools` behind a new runner gets the profile without the fields as well. Such
a session may write files in its own workspace, but nothing leaves it: commit, push, test runs and the work VM are
refused by hub and runner.

## Fixtures

- `guest/sessions-create.request/valid/profile-withheld-tools.json`,
  `invalid/profile-withheld-unknown-tool.json`.
