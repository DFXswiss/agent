# Operator subscriptions: setting them up

Sessions of approved organizations use the operator's subscriptions without any user connecting an account ([ADR-538](../adr/538-a-runner-is-only-hardware.md), rule [E-62](../KONZEPT.md#e-62)).
Such a subscription is a further subscription of the operator's account with the use `pool`, logged in at the platform ([ADR-090](../adr/090-every-subscription-logged-in-centrally.md) §1–§3).
The central executor logs it in, renews and measures it; the hub decides which session runs on it ([ADR-818](../adr/818-the-hub-chooses-the-subscription-of-a-session.md)).

**A token file on a device is no subscription** (ADR-538, amended 2026-12-27).
An entry that counts as a subscription always has a mail address, and a token file can have none.
No device reads, measures or reports one, the hub lists, counts and orders none, and no session gets model access from one.
No directory, no setting and no renewal tool belongs on any device.
**Set this up on no further device** (rule [E-78](../KONZEPT.md#e-78)): a directory of token files that was set up on a device earlier has no effect any more.

Responsibility: the subscriptions are personal.
Approve only organizations of the operator itself; whether a subscription may be used for them under its terms of use is the operator's decision.

## 1. Log a subscription in and put it into the pool

1. Log the account in as a further subscription of an account that holds the platform role `operator`: in the web client on "Manage subscriptions" of "My subscriptions", or with `agent-platform subscriptions add --name <name>`.
   The login is the central login every subscription uses; the record keeps the account's mail address.
2. Set its use to `pool`: in the web client on the same page, or with `agent-platform subscriptions use --id <subscription ID> --pool`.
   A new subscription is measured only until its use says otherwise.

An account that has a token file on a device is logged in the same way: nothing is taken over from the file.

## 2. Approve organizations

The organizations that may use the pool are the root-signed entries `org_operator_subscriptions` of the platform log ([ADR-079](../adr/079-no-approval-as-precondition.md)); nothing else grants it, neither a setting nor a list on a device.
The operator grants it, or takes it back, with the root key on the operator's own machine:

```
agent-hub platform grant-operator-subscriptions --org <org id>            # grant
agent-hub platform grant-operator-subscriptions --org <org id> --revoke   # take back
```

The organization ID is `org_id` of `agent-platform org list`.
The part after `/o/` in the address of the organization in the web client is that ID only while the organization has no unique name (ADR-2813), so take the ID from the command.
A change needs no restart: it holds once the devices and the central executor have read the new entry of the log (seconds).
After `--revoke` a running session loses its access on the pool at the next renewal, and the hub orders another access by its order of the kinds (ADR-818 §2).

## 3. Check that it serves

1. `agent-platform subscriptions list` shows the subscription as logged in, with its address, its use `pool` and a reading.
2. `agent-platform quotas --org <org_id>` and the section "Model access and quotas" of the web client say whether the organization may use the operator's pool (the grant of section 2); they list no subscription.
   This permission does not prove that the pool serves, since the pool can be empty; steps 3 and 4 prove it.
3. A new session of an approved organization starts with the access of its provider, `claude_subscription` or `openai_subscription`; the task page names the subscription the hub chose and why.
4. The runner log of the session's device shows `runner.model operator_subscription session_id=… file=sub-<record ID>`: the entry the session's access was provisioned from.

Without a usable subscription in the pool the hub orders the next kind of access, or the session waits for model access.

## 4. Move a device away from its token files

The files of a device that still holds some serve nobody any more.
Per account:

1. Log the account in and put it into the pool (section 1), and check that it serves (section 3).
2. Stop the tool outside the platform that renews the tokens and copies them to the device.
   Two holders that renew one login end each other's.

Then per device:

3. Remove the two settings `AGENT_RUNNER_OPERATOR_SUBSCRIPTION_DIR` and `AGENT_RUNNER_OPERATOR_SUBSCRIPTION_ORGS` from the service configuration: install the service again with every other setting of the device ([runner-installation.md](runner-installation.md) §3 step 3).
   The command rewrites the plist and restarts the daemon.
   Check before that no subscription login runs (a restart ends it with `device_shutdown`).
4. Delete the directory with the files.
   The runner deletes no file of yours: the tokens stay on the disk until a person removes them.

An organization that only the setting `AGENT_RUNNER_OPERATOR_SUBSCRIPTION_ORGS` named has no access to the pool any more: grant it in the platform log (section 2).

What the runner says while a setting is still there:

| Where | Line | Meaning |
|---|---|---|
| log at the start | `config_ignored name=<setting> reason=replaced_by_further_subscription_use_pool` | the setting has no effect; the daemon starts |
| `agent-runner doctor` | warn `operator_subscriptions`: `token_files_ignored` | at least one of the two settings is still set |
| `agent-runner doctor` | ok `operator_subscriptions`: `off` | neither setting is set |

The value of the warning is `replaced_by_further_subscription_use_pool`; neither line shows a path, a file name, an organization or a token.

## 5. Operation

- **Who chooses the subscription** (KONZEPT E-73, ADR-818): the hub.
  It sends the choice as the session's access order; the runner provisions the ordered subscription after its own check and chooses none.
  Why a session runs on its subscription is in the hub's log line `access.chosen` and its table `hub.access_decision`, not in the runner log.
  The hub keeps every block and every exhaustion (`hub.access_limit`), from what the gateway observed (`401`, `403`, `429`) and from the quota readings.
- **Log** (`$AGENT_RUNNER_HOME/log/runner.err.log`, never a token): `operator_subscription session_id=… file=sub-<record ID>` (the entry a session's gateway was provisioned from).
  `order_refused session_id=… seq=… reason=…`: the runner's check refused the ordered access; nothing is provisioned, the hub is told and decides again.
  `shared_release_ended session_id=… file=sub-<record ID>`: the subscription is no longer released for the session's organization, and the access of a running session is withdrawn.
- **An older hub that still orders a token file** gets `access_refused` with the reason `missing` and decides again; no session starts on the file.
- **Renewal and measurement**: the central executor does both; a subscription that asks for a new login says so on "My subscriptions" ([subscription-relogin.md](subscription-relogin.md)).
- **Turning it off**: set the use of the subscription to "measure only", or take the grant of the organization back (section 2).
