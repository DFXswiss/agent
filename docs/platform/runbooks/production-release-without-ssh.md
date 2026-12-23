# Runbook: production release of the hub without SSH (ADR-1821)

Scope: how a person releases the production hub (`agent.dfx.swiss`, device `agent-core/agent-hub`) after a release pull request `staging` -> `main` of DFXswiss/agent, with nothing but the web client, and what must be in place for that ([ADR-1821](../adr/1821-one-step-production-release-of-dfxswiss-agent.md), [ADR-849](../adr/849-deploy-approval-by-link-confirmed-with-a-passkey.md)).
The manual release by an operator with SSH stays as [platform-release.md §0](platform-release.md#0-the-hubs-release-step-by-step) says until the device side below is switched on.

## 1. The path

1. The release automation opens the release pull request `staging` -> `main` (`.github/workflows/auto-release-pr.yaml`).
2. The gate on the production device proposes the release, never the hub: its timer runs `deploy_hub.py` every two minutes (DFXServer/server `infrastructure/deploy-gate/`).
   It reads `main` and `staging` into its mirror, computes the merge tree, reads the number of the one open pull request `staging` -> `main` with that head read-only from GitHub, signs the text `dfx-agent-release-v1` with its device key (namespace `dfx-deploy-proposal`), seals it for the target's reader key and stores it as a proposal entry of the target's mailbox.
3. A person with a live release grant of `DFXswiss/agent` into `main` opens the release pull request on agent.dfx.swiss (`https://agent.dfx.swiss/github/DFXswiss/agent/pull/<n>`).
   The page opens the proposal with the reader key, checks the device's signature, shows every line and offers the approval: 0/2, 1/2, 2/2.
   Each approval is one gesture with one of the person's approval keys; the page stores its signature in the device's mailbox and gives it to the hub, which checks it against the device's allowlist (the trusted configuration of [release-gate-trust.md](release-gate-trust.md)).
4. The second approval with a second, distinct key is the merge order: the hub's merge executor merges exactly that pull request with a merge commit `M`.
   GitHub's ruleset of `main` still requires one approving review of a person with write access on the head; without it nothing is written.
5. The gate's next run reads both signature entries, verifies them itself against its own allowlist, fetches `main`, takes only `M` with the parents `[base, head]` and the approved tree, and starts its hook of the target with `DFX_GATE_KIND=release-merge` (DFXServer/dfxstuff `agent-hub/bin/deploy-gate-hook.sh`, which runs the stack's `auto-release.sh` for `M` with backup).
6. The release is done when `GET https://agent.dfx.swiss/v1/health` answers `commit` = `M` (platform-release.md §0.1).

The approvals come before the merge.
A release pull request merged on GitHub by hand never takes this path: the gate then proposes the ordinary post-merge text `dfx-deploy-approval-v1` for the head of `main`, which the release page does not show and which the production hook refuses (a commit approval is never a merge approval).
Such a merge is released by the operator's manual path.

## 2. Why a release pull request has no proposal

`agent-platform release request --wg <wg> --pull <n>` reads the target's mailbox like the page and says why it finds nothing:

- `proposal.reason`: `no_entries`
  - Meaning: the mailbox holds no entry at all
  - Cause: the gate on the device does not run against the hub (timer off, not installed, its keys or `hub-targets` missing)
- `proposal.reason`: `no_proposal`
  - Meaning: only statuses, or entries that do not open with the reader key or carry another device signature
  - Cause: the gate runs, but its `hub-targets` names another reader key, or its device key is not the target's
- `proposal.reason`: `other_text`
  - Meaning: the newest proposal is no release text
  - Cause: `AGENT_RELEASE_TARGET` is not set in the gate's `gate.conf`, or the release pull request was merged outside this path (section 1)
- `proposal.reason`: `other_pull`
  - Meaning: the newest release text names another pull request (`proposal.pull`)
  - Cause: a newer release pull request replaced it

`device.entries` and `device.last_received` tell a gate that never wrote apart from one that stopped.

Measured on 2026-12-23 for the target `01a298e6-292c-7574-aa6f-e8189590b2b0` ("DFX Agent PRD", created 2026-12-21): the workgroup's audit holds its `deploy.target` row and no `deploy.entry` and no `deploy.auth_refused` row since, so the gate never wrote to the hub and never tried; the release pull requests #2112 and #2199 had no proposal for that reason, and #2199 was merged by hand 70 seconds after it was opened.

## 3. What an approver needs, in order

1. A live release grant of `DFXswiss/agent` into `main` in the workgroup: `agent-platform merge grants --wg <wg>` shows it.
   A merge manager of the organization gives it: `agent-platform merge grant-set --wg <wg> --person <user_id> --repo DFXswiss/agent --base main --release`; an admin makes a person a merge manager with `agent-platform merge manager-set --org <org> --person <user_id>` (ADR-1660).
   Without it the page shows no release action and the hub refuses an approval (`no_grant`).
2. Two approval keys: on the workgroup's pull request page (`https://agent.dfx.swiss/o/<org>/w/<wg>/pulls`) the card of the production release opens the dialog of the approval keys; each key asks for a fresh sign-in passkey assertion and then the new key's own gesture.
   One person on one device may hold both keys; they must be two distinct keys.
   `agent-platform release keys` shows `registered` and each key's fingerprint and allowed-signers line.
3. Both keys on the device's allowlist: an operator compares each fingerprint with the person outside the platform and adds the two allowed-signers lines (`sk-ecdsa-sha2-nistp256@openssh.com`, application `agent.dfx.swiss`, `namespaces="dfx-deploy-prd"`) to the gate's `allowed_signers` on the device, the same file the hub reads as `allowed_signers` of its trusted configuration.
   The list lives only on the device, never in a repository, so no pull request can make anyone an approver; registering a key never allowlists it.
4. Optional: be one of the people the target asks: `agent-platform deploy target-ask --wg <wg> --id <target> --ask <user_id> [--ask <user_id>]...` replaces the list at the version read; every member with write access to the workgroup may run it.
   The list does not decide who may approve: the grant and the allowlist do.
5. The approving GitHub review of a person with write access on the release pull request's head (section 1, step 4).

## 4. Two approvals, not one

The hub (`agent_hub.release.gate.REQUIRED`), the gate (`deploy_gate.py` `REQUIRED_KEYS`) and the web client count two distinct keys for this path.
The owner's correction of 2026-12-21 lowered the manual release to one approval and kept two for this design ([ADR-758](../adr/758-three-environments-each-follows-its-branch.md#correction-2026-12-21-one-valid-approval-from-an-allowlisted-key)); one person with two keys on one device meets it.
One approval for this path is a new owner decision and changes the hub, the gate and the web client together.

## 5. The device side, once

The operator's steps on the production device - the gate installed with its device keys, `gate.conf` with `AGENT_RELEASE_TARGET=agent-core/agent-hub`, `hub-targets` with the target and its reader key, the hook and `release-gated`, the trusted configuration of the hub, the allowlist and then the timer - stand in the order to run them in the stack's README of the infrastructure repository (DFXServer/dfxstuff `agent-hub/README.md`, "Einschalten: PRD-Release ohne SSH").
Each is a change of a running system with its own go of the owner.
