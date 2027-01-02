# The calls that can wait for the audit lock

Every writing call of the contract ([`INDEX.json`](../../../../contracts/api/INDEX.json), 2027-01-02) whose audit row is appended while the call runs.
Each can wait for the lock of the audit chain as the registrations and the pushes did ([ADR-5802](../../adr/5802-every-wait-for-the-audit-lock-stays-within-the-maximum.md)).
Left out are `POST /v1/device/outbox`, the registrations, and the calls whose audit row waits in `hub.audit_read_wait` while the lock is held (`agent_hub.audit.readwait`).
Of `POST /v1/device/pr-watch`, which is one of these, the rows `pr.conflict` and `pr.auto_merge` of a report are still appended while the call runs.
The list follows from the contract and the code, not from a measurement of each call.

## `agent`

- `POST /v1/agent/claim`
- `POST /v1/agent/identity`

## `agent-accounts`

- `POST /v1/agent-accounts`

## `agent-pairings`

- `POST /v1/agent-pairings/{pairing_id}/orchestrator-handover`
- `POST /v1/agent-pairings`

## `community`

- `DELETE /v1/community/messages/{id}`
- `DELETE /v1/community/mutes/{user}`
- `POST /v1/community/epochs`
- `POST /v1/community/join`
- `POST /v1/community/messages`
- `POST /v1/community/moderators`
- `POST /v1/community/request/reject`
- `POST /v1/community/requests/wraps`
- `POST /v1/community/wraps`
- `PUT /v1/community/mutes/{user}`
- `PUT /v1/community/read`
- `PUT /v1/community/request`

## `deploy-targets`

- `POST /v1/deploy-targets/{id}/proposals`
- `POST /v1/deploy-targets/{id}/retire`
- `POST /v1/deploy-targets/{id}/signatures`
- `PUT /v1/deploy-targets/{id}/ask`
- `PUT /v1/deploy-targets/{id}/status`

## `device`

- `POST /v1/device/auto-merge-attempts`
- `POST /v1/device/central-builds/reports`
- `POST /v1/device/central-builds/steps`
- `POST /v1/device/central-checks/route`
- `POST /v1/device/central-checks`
- `POST /v1/device/central-transfers/answer`
- `POST /v1/device/central-transfers/peek`
- `POST /v1/device/central-transfers/redeliver`
- `POST /v1/device/central-transfers/take`
- `POST /v1/device/ci-starts/{start}`
- `POST /v1/device/contexts/{object}/commit`
- `POST /v1/device/enroll`
- `POST /v1/device/fix-orders/{id}`
- `POST /v1/device/github-budgets`
- `POST /v1/device/host/request`
- `POST /v1/device/loki/claim`
- `POST /v1/device/mailboxes/{id}/use`
- `POST /v1/device/mailboxes/{id}/write-use`
- `POST /v1/device/minted-handovers/confirm`
- `POST /v1/device/minted-handovers`
- `POST /v1/device/notices/{id}`
- `POST /v1/device/orchestrator-pairings`
- `POST /v1/device/platform-join`
- `POST /v1/device/platform-key/wraps`
- `POST /v1/device/pr-involvement`
- `POST /v1/device/pr-links`
- `POST /v1/device/pr-outcomes`
- `POST /v1/device/relay-grants`
- `POST /v1/device/renewal-claims`
- `POST /v1/device/renewal-handovers/confirm`
- `POST /v1/device/renewal-handovers`
- `POST /v1/device/requests/{id}/github-account`
- `POST /v1/device/requests/{id}/person-act`
- `POST /v1/device/requests/{id}/picture`
- `POST /v1/device/requests/{id}/release-review`
- `POST /v1/device/requests/{id}/responses`
- `POST /v1/device/run-relay-grants`
- `POST /v1/device/sessions/{session}/browser/live`
- `POST /v1/device/vault/items/{id}/use`
- `POST /v1/device/wraps`
- `PUT /v1/device/credentials/{owner}/{kind}`
- `PUT /v1/device/github-identities/{id}`
- `PUT /v1/device/mailboxes/{id}`
- `PUT /v1/device/model-credentials/{owner}/{kind}`
- `PUT /v1/device/subscriptions/{id}/addresses`
- `PUT /v1/device/subscriptions/{id}`
- `PUT /v1/device/tasks/{task}/modes/{mode}/driver`
- `PUT /v1/device/tasks/{task}/modes/{mode}`
- `PUT /v1/device/tasks/{task}/monitor/check`
- `PUT /v1/device/tasks/{task}/monitor/interval`
- `PUT /v1/device/tasks/{task}/monitor/mutes/{digest}`
- `PUT /v1/device/tasks/{task}/monitor/runs/{run}`
- `PUT /v1/device/tasks/{task}/monitor/turns/{ref}`
- `PUT /v1/device/tasks/{task}/monitor/wakes/{wake}`
- `PUT /v1/device/telegram/{owner}`

## `device-requests`

- `POST /v1/device-requests`

## `direct-messages`

- `POST /v1/direct-messages`
- `PUT /v1/direct-messages/read`

## `events`

- `POST /v1/events`

## `github`

- `POST /v1/github/webhooks`

## `github-defaults`

- `PUT /v1/github-defaults/{scope}/{scope_id}`

## `github-identities`

- `DELETE /v1/github-identities/{id}`
- `PUT /v1/github-identities/{id}/primary`
- `PUT /v1/github-identities/{id}/workgroups`
- `PUT /v1/github-identities/{id}`

## `invites`

- `POST /v1/invites/lookup`

## `mailboxes`

- `DELETE /v1/mailboxes/{id}`
- `PUT /v1/mailboxes/{id}/write`
- `PUT /v1/mailboxes/{id}`

## `me`

- `DELETE /v1/me/agents/{agent_id}`
- `DELETE /v1/me/agents`
- `DELETE /v1/me/approval-passkeys/{credential_id}`
- `DELETE /v1/me/credentials/{kind}`
- `DELETE /v1/me/model-credentials/{kind}`
- `DELETE /v1/me/push-subscriptions/{id}`
- `DELETE /v1/me/registration`
- `POST /v1/me/agents`
- `POST /v1/me/approval-passkeys/register/begin`
- `POST /v1/me/approval-passkeys/register/finish`
- `POST /v1/me/credentials/rotate`
- `POST /v1/me/host/answer`
- `POST /v1/me/host/poll`
- `POST /v1/me/orchestration/claim`
- `POST /v1/me/orchestration/leads`
- `POST /v1/me/orchestration/passes`
- `POST /v1/me/orchestration/watched`
- `POST /v1/me/push-subscriptions`
- `POST /v1/me/recovery/begin`
- `POST /v1/me/step-confirmations/{confirmation_id}/confirm`
- `POST /v1/me/step-confirmations/{confirmation_id}/decline`
- `POST /v1/me/telegram/test`
- `PUT /v1/me/bundles/{slot}`
- `PUT /v1/me/credentials/{kind}`
- `PUT /v1/me/github-account`
- `PUT /v1/me/host`
- `PUT /v1/me/model-credentials/{kind}`
- `PUT /v1/me/settings`

## `notifications`

- `POST /v1/notifications/read`

## `ops`

- `POST /v1/ops/reports`

## `orgs`

- `DELETE /v1/orgs/{org}/agent-profiles/{name}`
- `DELETE /v1/orgs/{org}/github-owners/{owner}`
- `DELETE /v1/orgs/{org}/kas`
- `POST /v1/orgs/{org}/boards/{board}/archive`
- `POST /v1/orgs/{org}/boards/{board}/unarchive`
- `POST /v1/orgs/{org}/credentials/rotate`
- `POST /v1/orgs/{org}/credentials/rotations/{id}/finish`
- `POST /v1/orgs/{org}/credentials/rotations/{id}/records`
- `POST /v1/orgs/{org}/invites/{id}/revoke`
- `POST /v1/orgs/{org}/invites`
- `POST /v1/orgs/{org}/issue-types/{type_id}/archive`
- `POST /v1/orgs/{org}/issue-types/{type_id}/unarchive`
- `POST /v1/orgs/{org}/kas/move`
- `POST /v1/orgs/{org}/kas/reveal`
- `POST /v1/orgs/{org}/log`
- `POST /v1/orgs/{org}/measuring-runs/{id}/stop`
- `POST /v1/orgs/{org}/measuring-runs`
- `POST /v1/orgs/{org}/merge-managers/{manager}/end`
- `POST /v1/orgs/{org}/merge-managers`
- `POST /v1/orgs/{org}/milestones/{milestone}/cancel`
- `POST /v1/orgs/{org}/milestones/{milestone}/items/{item}/end`
- `POST /v1/orgs/{org}/milestones/{milestone}/items`
- `POST /v1/orgs/{org}/milestones/{milestone}/prs/{link}/end`
- `POST /v1/orgs/{org}/milestones/{milestone}/prs`
- `POST /v1/orgs/{org}/milestones/{milestone}/tasks/{link}/end`
- `POST /v1/orgs/{org}/milestones/{milestone}/tasks`
- `POST /v1/orgs/{org}/milestones`
- `POST /v1/orgs/{org}/person-acts`
- `POST /v1/orgs/{org}/person-pulls`
- `POST /v1/orgs/{org}/pulls/ignores/{id}/remove`
- `POST /v1/orgs/{org}/pulls/ignores`
- `POST /v1/orgs/{org}/pulls/{owner}/{name}/{number}/rules-release`
- `POST /v1/orgs/{org}/repo-watches/{id}/remove`
- `POST /v1/orgs/{org}/repo-watches`
- `POST /v1/orgs/{org}/resolutions/{resolution}/archive`
- `POST /v1/orgs/{org}/resolutions/{resolution}/unarchive`
- `POST /v1/orgs/{org}/rules/{rule}/archive`
- `POST /v1/orgs/{org}/rules/{rule}/switch`
- `POST /v1/orgs/{org}/sprints/{sprint}/archive`
- `POST /v1/orgs/{org}/sprints/{sprint}/complete`
- `POST /v1/orgs/{org}/sprints/{sprint}/start`
- `POST /v1/orgs/{org}/sprints/{sprint}/unarchive`
- `POST /v1/orgs/{org}/subscription-transfers`
- `POST /v1/orgs/{org}/topics/{topic}/keys/start`
- `POST /v1/orgs/{org}/topics/{topic}/workflow/move/retry`
- `POST /v1/orgs/{org}/workflow-run-requests`
- `POST /v1/orgs/{org}/workflows/{workflow}/archive`
- `POST /v1/orgs/{org}/workflows/{workflow}/unarchive`
- `POST /v1/orgs`
- `PUT /v1/orgs/{org}/agent-profiles/{name}`
- `PUT /v1/orgs/{org}/boards/{board}`
- `PUT /v1/orgs/{org}/costs/value/settings`
- `PUT /v1/orgs/{org}/devices/{device}/operator-root`
- `PUT /v1/orgs/{org}/github-owners/{owner}`
- `PUT /v1/orgs/{org}/issue-types/{type_id}`
- `PUT /v1/orgs/{org}/kas`
- `PUT /v1/orgs/{org}/measuring-setting`
- `PUT /v1/orgs/{org}/merge-freeze`
- `PUT /v1/orgs/{org}/milestones/{milestone}/items/{item}/done`
- `PUT /v1/orgs/{org}/milestones/{milestone}`
- `PUT /v1/orgs/{org}/pulls/{owner}/{name}/{number}/auto-fix`
- `PUT /v1/orgs/{org}/repair-owner`
- `PUT /v1/orgs/{org}/resolutions/{resolution}`
- `PUT /v1/orgs/{org}/rules/{rule}`
- `PUT /v1/orgs/{org}/sprints/{sprint}`
- `PUT /v1/orgs/{org}/subscription-transfers/{id}/items/{subscription}`
- `PUT /v1/orgs/{org}/task-handling`
- `PUT /v1/orgs/{org}/topics/{topic}/types`
- `PUT /v1/orgs/{org}/topics/{topic}/workflow`
- `PUT /v1/orgs/{org}/workflows/{workflow}`

## `passkeys`

- `DELETE /v1/passkeys/{credential_id}`
- `POST /v1/passkeys/login/begin`
- `POST /v1/passkeys/login/finish`
- `POST /v1/passkeys/register/begin`
- `POST /v1/passkeys/register/finish`

## `personal-rules`

- `DELETE /v1/personal-rules/{id}`
- `PUT /v1/personal-rules/{id}`

## `platform`

- `POST /v1/platform/build-rules`
- `POST /v1/platform/central-secrets`
- `POST /v1/platform/central`
- `POST /v1/platform/devices/{device}/retire`
- `POST /v1/platform/github-hooks/{id}/retire`
- `POST /v1/platform/github-hooks`
- `POST /v1/platform/github-owners/{owner}/confirm`
- `POST /v1/platform/invites/{id}/revoke`
- `POST /v1/platform/invites`
- `POST /v1/platform/key`
- `POST /v1/platform/log`
- `POST /v1/platform/ops-sources/{id}/retire`
- `POST /v1/platform/ops-sources`
- `PUT /v1/platform/decisions`
- `PUT /v1/platform/devices/{device}/pause`
- `PUT /v1/platform/devices/{device}/vm-class`
- `PUT /v1/platform/support/{user}`

## `recovery`

- `POST /v1/recovery/begin`
- `POST /v1/recovery/finish`

## `session`

- `POST /v1/session/end`
- `POST /v1/session/renew`

## `sessions`

- `POST /v1/sessions/{session}/control`
- `POST /v1/sessions/{session}/orchestrator`

## `subscriptions`

- `DELETE /v1/subscriptions/{id}`
- `PUT /v1/subscriptions/{id}/addresses`
- `PUT /v1/subscriptions/{id}`

## `tasks`

- `DELETE /v1/tasks/{task}/links/{link}`
- `DELETE /v1/tasks/{task}/modes/{mode}`
- `DELETE /v1/tasks/{task}/pin`
- `DELETE /v1/tasks/{task}/watch`
- `POST /v1/tasks/rank`
- `POST /v1/tasks/{task}/close`
- `POST /v1/tasks/{task}/follow/retry`
- `POST /v1/tasks/{task}/links`
- `POST /v1/tasks/{task}/mentions`
- `POST /v1/tasks/{task}/model-consent`
- `POST /v1/tasks/{task}/offers/{offer}/answer`
- `POST /v1/tasks/{task}/prompts/{event}/withdraw`
- `POST /v1/tasks/{task}/prompts`
- `POST /v1/tasks/{task}/todos/{todo}/done`
- `POST /v1/tasks/{task}/todos/{todo}/drop`
- `POST /v1/tasks/{task}/todos/{todo}/reopen`
- `POST /v1/tasks/{task}/todos`
- `POST /v1/tasks/{task}/watchers`
- `POST /v1/tasks/{task}/worklogs/{worklog}/void`
- `POST /v1/tasks/{task}/worklogs`
- `POST /v1/tasks`
- `PUT /v1/tasks/{task}/agent-profile`
- `PUT /v1/tasks/{task}/fields`
- `PUT /v1/tasks/{task}/github-identity`
- `PUT /v1/tasks/{task}/handling`
- `PUT /v1/tasks/{task}/model`
- `PUT /v1/tasks/{task}/modes/{mode}`
- `PUT /v1/tasks/{task}/monitor`
- `PUT /v1/tasks/{task}/pin`
- `PUT /v1/tasks/{task}/placement`
- `PUT /v1/tasks/{task}/watch`

## `telemetry`

- `POST /v1/telemetry/ui`

## `vault`

- `POST /v1/vault/items/{id}/revoke`
- `PUT /v1/vault/items/{id}/confirmations/{operation}`
- `PUT /v1/vault/items/{id}/policy`
- `PUT /v1/vault/items/{id}/send`
- `PUT /v1/vault/items/{id}/vm/sessions/{session}`
- `PUT /v1/vault/items/{id}/vm`
- `PUT /v1/vault/items/{id}`

## `vnc`

- `POST /v1/vnc/{request}/passes`

## `workgroups`

- `DELETE /v1/workgroups/{wg}/agent-profiles/{name}`
- `DELETE /v1/workgroups/{wg}/pr-links/{epoch}/{tag}`
- `POST /v1/workgroups/{wg}/attachments/{object}/commit`
- `POST /v1/workgroups/{wg}/ci-starts`
- `POST /v1/workgroups/{wg}/coordinator-figures`
- `POST /v1/workgroups/{wg}/deploy-targets`
- `POST /v1/workgroups/{wg}/mac-booking/end`
- `POST /v1/workgroups/{wg}/mac-booking`
- `POST /v1/workgroups/{wg}/merge-grants/{grant}/revoke`
- `POST /v1/workgroups/{wg}/merge-grants`
- `POST /v1/workgroups/{wg}/merge-orders/{order}/end`
- `POST /v1/workgroups/{wg}/merge-orders`
- `POST /v1/workgroups/{wg}/merge-requests/{request}/cancel`
- `POST /v1/workgroups/{wg}/merge-requests`
- `POST /v1/workgroups/{wg}/pr-involvement`
- `POST /v1/workgroups/{wg}/pr-links/pulls`
- `POST /v1/workgroups/{wg}/pr-links/same`
- `POST /v1/workgroups/{wg}/pr-links`
- `POST /v1/workgroups/{wg}/release-approvals`
- `POST /v1/workgroups/{wg}/vms/{vm}/switch`
- `PUT /v1/workgroups/{wg}/agent-default`
- `PUT /v1/workgroups/{wg}/agent-profiles/{name}`
- `PUT /v1/workgroups/{wg}/auto-merge`
- `PUT /v1/workgroups/{wg}/host`
- `PUT /v1/workgroups/{wg}/hub-leads`
- `PUT /v1/workgroups/{wg}/logs`
- `PUT /v1/workgroups/{wg}/mac-booking/holder`
- `PUT /v1/workgroups/{wg}/merge-constraints`
- `PUT /v1/workgroups/{wg}/placement`
- `PUT /v1/workgroups/{wg}/pr-links/{epoch}/{tag}/assignee`
- `PUT /v1/workgroups/{wg}/pr-links/{epoch}/{tag}/auto-merge`

## `wraps`

- `POST /v1/wraps`
