# Model access: fallback, quotas and DFX access on own hardware

Used-up subscriptions are passed over within their cost class, waits name their release time, quotas are visible per
organization, and organization devices can use DFX model access through a limited key of the model provider
([ADR-081](../adr/081-model-access-fallback-and-dfx-access-on-own-hardware.md), [05 §10.7–§10.9](../spec/05-runner.md#107-fallback-exhaustion-and-waits-adr-081-sections-15),
[12-billing.md §4a](../spec/12-billing.md#4a-case-3-the-provider-key-of-an-org-device-adr-081-7)).
Devices are named
by role only: hub device, platform device (a runner device of kind `platform`), organization device.

## 1. Release order

Everything is additive; an older runner keeps working against the new hub and a new runner sends nothing new to an
older hub (it waits for `model_fallback.api` in the device state).

1. **Hub** of this release: `agent-hub migrate` (migration `0025_model_fallback` adds columns with defaults and new
   tables only), then restart.
   From now on the device state carries `model_fallback: {api: 1}`, every user's settings
   carry `fallback` (own subscription → DFX access off, operator subscriptions → DFX access over OpenRouter on), and
   `GET /v1/orgs/{org}/quotas` answers.
2. **Runners** of this release on every **platform device** first (since ADR-818 the hub decides exhaustion, moves and pauses and the runner carries its access
   orders out, so a hub with `subscriptions.api >= 6` is released before its runners), then on the organization devices (they accept a DFX
   key and pause their `platform` sessions when the credit is used up).
   The runner migrations `0023_model_fallback`
   and `0024_dfx_key` run at start.
3. **Web client**: comes with the hub; nothing to do.
4. Optional, only for DFX access on own hardware: the management key (section 2).
   Without it organization devices
   simply have no DFX access, as before.

Rollback: stop at the step that misbehaves.
A runner of the previous release ignores the new fields; the hub's new
columns and tables stay unused.

## 1a. The operator's secrets at the central executor (ADR-538 step P3)

Once a central executor runs with `RELAY_URL` and `RELAY_LISTEN` and a central certificate names it, the operator
imports the secrets that so far lay in files on runner devices - once, from the files, on the operator's own machine
(never on a device), with the root key file:

```
agent-hub platform secret --key-file root.key --hub https://<hub> --kind platform-key --file <platform key file>
agent-hub platform secret --key-file root.key --hub https://<hub> --kind management-key --file <management key file>
```

Each command seals the secret to every valid central executor (the device keys from the platform log the CLI
verifies) and prints the result per executor (`stored`, `kept`, `not_central`, ...).
The central executor reads them
within a minute: the relay serves DFX access with the platform key, the DFX key issuer and the spend measurement run
there.
The operator's subscriptions are not imported from files: log each one in as a further subscription with the use `pool` ([operator-subscriptions.md](operator-subscriptions.md)).
A token without a login brings no mail address, and an entry without one is no subscription (ADR-538 section 5a), so do not use the kind `pool` of this command.
Only once
an online central executor holds the newest version of both the platform key and the management key does the hub
name the function `secrets`, and only then do the runner devices stop issuing DFX keys and measuring the spend: until
both are imported (and while no executor that holds them is online) the runner devices go on with their own files, so
import the platform key and the management key first.
Run the
commands again after a new central executor is named (it gets the newest value) and when a key is renewed;
`--remove` ends a secret.
The key files on the runner devices stay until the strip (P6), for the sessions whose guest has
no boot key.

## 2. The provider's management key (DFX access on own hardware)

> **Set this up on no further device** (rule [E-78](../KONZEPT.md#e-78), 2026-12-11): the steps only keep the devices
> already in service running until the central path replaces them.

**Central procedure (rule [E-62](../KONZEPT.md#e-62), [ADR-538](../adr/538-a-runner-is-only-hardware.md)).**
The
management key and the platform key of the provider do not belong on a runner device: they become records sealed to
the central executor (ADR-538 §1, never to the platform key of ADR-470, which every runner device holds until P6), the DFX key issuer runs in the central executor, and no key file and no setting exists on any device.
The steps below are the **legacy path** until the central executor runs the issuer (ADR-538 P3); a device installed
from the release of step P6 on refuses them, and the strip
([runner-installation.md §7](runner-installation.md#7-strip-an-existing-runner-device)) removes the files and settings.

Billing must be active (a price list in force, [credit.md](credit.md)), so that every key's spend can be booked.

1. In the model provider's account of the **organization** kind (a personal account's management key is refused by
   the key routes), create a **management key**.
   It can only create, read, change and delete keys; it is never sent
   anywhere and never leaves the platform device.
2. On **one or more platform devices** (the hub elects the online one with the smallest device ID as issuer; a second
   one takes over on failover), as the runner account:

   ```sh
   umask 077
   printf '%s\n' "$MANAGEMENT_KEY" > "$HOME/openrouter-management.key"   # the value from the provider, not typed on a shared screen
   chmod 0600 "$HOME/openrouter-management.key"
   ```

   and set in the runner's environment `AGENT_RUNNER_OPENROUTER_MANAGEMENT_KEY_FILE=<that path>`.
   Optional:
   `AGENT_RUNNER_DFX_KEY_MAX_HEADROOM_USD` (default 5) – the most any key may spend beyond its reported spend, a cap
   the hub cannot raise; `AGENT_RUNNER_DFX_KEY_MAX_USD_PER_DAY` (default 500) – the room this device grants
   all its keys together per UTC day (set it above the expected daily spend on own hardware; when it is used up, the
   log shows `day_limit` and the keys get no more room until the next day; each device with the management key has
   its own); `AGENT_RUNNER_DFX_KEY_MAX_KEYS` (default 1000) and `AGENT_RUNNER_DFX_KEY_MAX_PER_ORG` (default 50) – the
   keys in total and the live keys per organization.
   Restart the runner.
   A `day_limit` at the start of a day with
   nothing granted means the day's record in the runner's store is unreadable: delete the row
   `dfx_key_granted` of `runner.sync_state`.
   An organization device refuses to start with
   `AGENT_RUNNER_OPENROUTER_MANAGEMENT_KEY_FILE`.
3. On the hub, optional: `AGENT_HUB_DFX_KEY_HEADROOM_USD` (default 5) – the headroom per key; the hub divides each
   organization's balance over its keys and never gives a key more than this.
   Restart the hub after a change.

Within a minute the issuer announces itself; for every active organization device of an organization with credit the
hub lists a request, the issuer creates one limited key per device (name `dfx-<request ID>`), seals it to that
device and forgets it.
The organization device then offers `platform` access.
Every minute the issuer reads each key's
spend; the hub books the difference to what it booked before as a `tokens` charge with the factor `platform`.

Replace the management key: write the new value to the same file atomically (temporary file in the same directory,
then `mv -f`), restart the runner, then delete the old key at the provider.
Existing per-device keys stay valid.

Withdraw DFX access on own hardware: remove the variable and restart the issuing runners.
Keys already issued keep
working until their limit; to stop them at once, delete the `dfx-…` keys at the provider – the organization devices
then answer `402` and their sessions wait for model access.

## 3. Checks

- `agent-platform quotas --org <org_id>` shows the own subscription with state and next release,
  "not readable" with the last observed limit, whether the organization may use the operator's pool (the permission alone, which says nothing of a released subscription), and whether DFX access is available.
  In the web the own subscription's
  windows are in its row of "All subscriptions" (`/subscriptions/all`), as are those of the shared subscriptions; its last observed limit, the permission to use the operator's pool and DFX
  access are in the section "Model access and quotas" of the page "Model access" (`/subscriptions/access`, ADR-642).
- A used-up operator subscription: the hub orders the session onto the organization's subscription
  [KONZEPT E-73](../KONZEPT.md#e-73) names, and its runner provisions it within one reconcile (about 5 s) after the order; with every
  subscription used up and `operator_to_platform` on, the hub orders DFX access; the task view shows "Model switched".
- A used-up own subscription without the setting: the situation view shows "Your subscription is used up until
  14:05 – continue with DFX access?" (or "Waiting for model quota – continues at 14:05" without DFX access); the task
  continues by itself at that time.
- DFX access on own hardware: the organization's consumption grows with token charges of the organization device
  (`agent-hub billing show --org <org_id>`); the provider's key list shows one `dfx-…` key per organization device,
  each with a limit a few dollars above its spend.
- The hub keeps used-up, blocked and deferred accesses (`hub.access_limit`, ADR-818 §6), so a runner restart loses
  nothing and a second device knows them as well.
  The runner's table `runner.access_limit` is neither read nor
  written any more; its rows stay until the runner's tables are stripped (ADR-538 §6).
- Why a session runs on its subscription: the hub decided it (ADR-818).
  Every decision is a row of
  `hub.access_decision` with all candidates and the hub's log line `access.chosen`; no runner log names a choice.
  People read it on the session: one line on the session's page of the web client ("Runs on <name> – 72.5% free,
  other sessions counted: 2.", what decided, and a link to "My subscriptions") and `subscriptions.decision` of
  `agent-platform session show --session <id>`, both from `GET /v1/sessions/{session}` (ADR-818 §8 and §14 step 6).
- A session that fails with `access_order_missing`: its runner got no access order for it - the hub is older than
  the runner (`subscriptions.api` below 6) or sent the session without `access`.
  A runner never chooses an access
  itself (ADR-818 §7): release the hub first, then start the session again.
  Sessions that already ran keep what
  they hold.
