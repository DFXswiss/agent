# Runbook: production release of the hub without SSH

Scope: how a person releases the production hub (`agent.dfx.swiss`, device `agent-core`, gate target `agent-core/agent-hub`) after a merged release pull request `staging` -> `main` of DFXswiss/agent, with nothing but the web client and an approval key, and with no session or agent in the path ([ADR-849](../adr/849-deploy-approval-by-link-confirmed-with-a-passkey.md)).
The manual release by an operator with SSH stays as [platform-release.md §0](platform-release.md#0-the-hubs-release-step-by-step) says until the device side of section 5 is switched on.
The one-step release of [ADR-1821](../adr/1821-one-step-production-release-of-dfxswiss-agent.md) (one approval before the merge, the hub merges) is a separate path, described in [one-step-release.md](one-step-release.md); this runbook does not switch it on.
A release of that path that was merged on GitHub is rolled out there as well, by an approval given after the merge within the 24 hours of its text ([one-step-release.md §3a](one-step-release.md#3a-the-release-through-the-persons-own-github-account)).

## 1. The path

1. A person merges the release pull request `staging` -> `main` on GitHub as today.
2. The gate on the device (the deploy gate of ADR-849, which lives outside this repository, its timer every two minutes) reads `main` into its own mirror and, when the head is not deployed, proposes it.
   The proposal is a text `dfx-deploy-approval-v1` naming the commit and the deployed `base`, valid for 24 hours, signed with the device key (namespace `dfx-deploy-proposal`) and sealed for the target's reader key into the target's mailbox on the hub.
3. The request appears on the platform by itself: the workgroup's settings show, at the deploy target, "The device proposes a deploy that waits for approval" and the link "Review and approve" to the approval page `/deploy/<target>/<request ID>`.
4. The approval page opens the proposal, checks the device's signature, parses the text with the gate's rules and shows every line; the person approves with one of their approval keys: a passkey they sign in with, or a dedicated approval passkey (either also on a security key such as a YubiKey).
   The page stores the signature, sealed for the device, in the mailbox.
5. The gate's next run takes the signature and verifies it itself against its own allowlist (namespace `dfx-deploy-prd`).
   Once as many distinct allowlisted keys signed as its `REQUIRED_KEYS` names, it starts its hook for exactly that commit; on `agent-core` that is one key, owner decision of 2026-12-21 ([ADR-758](../adr/758-three-environments-each-follows-its-branch.md#correction-2026-12-21-one-valid-approval-from-an-allowlisted-key)).
6. The hook on the device (`agent-hub/bin/deploy-gate-hook.sh` of the infrastructure repository, mode `approved-commit`) runs the stack's `auto-release.sh` with backup; a commit that does not contain the running one is refused (`release-blocked`), each request ID runs once.
7. The release is done when `GET https://agent.dfx.swiss/v1/health` answers `commit` = the approved commit (platform-release.md §0.1); the device's signed status on the approval page names it deployed.

Nothing in the path is a session or an agent: the merge and the approval are a person's, the proposal and the release the device's.
The hub only carries sealed entries and never decides a release.

The runner package of own devices belongs to the same release ([ADR-2207](../adr/2207-one-approved-release-publishes-the-hub-and-its-runner-package.md)):
a holder of a release key builds and notarises it from exactly the approved commit on a Mac and uploads its four files
(package, `release.json`, `latest.json`, `latest.json.sig`) as the GitHub release `runner-<version>` of DFXswiss/agent;
once the hub runs that commit and no release runs, a timer of the device (`agent-hub-runner-publish`) publishes them
into the hub's download area when the feed's signature verifies with a key `release_keys.py` of that commit lists and
the feed, manifest and package name that commit.
A commit that raises the minimum runner version publishes its package by hand before the hub (ADR-2207 §4a).
The approval never signs the package, and the release key never decides when a commit goes live.
Until the publication timer runs on the device, the package is published by hand
([own-device-release.md §4](own-device-release.md#4-publish)).

## 2. What an approver needs, in order

1. Membership with read access in the workgroup that holds the deploy target: the hub stores a signature only from a member who reads the workgroup, and the page opens the target with the workgroup key.
2. An approval key: since 2026-12-26 every passkey the person signs in with is one, so nothing has to be set up.
   A dedicated approval passkey stays possible and is never needed: it is created inline (a fresh sign-in passkey assertion, then the new key's own gesture) on the approval page of a deploy request.
   A person with a release grant of DFXswiss/agent into `main` can also create it in the production release card on the workgroup's pull request page and in the release section of the release pull request.
   `agent-platform release keys` shows each key's kind, fingerprint and allowed-signers line.
3. The key on the device's allowlist: an operator compares the fingerprint with the person outside the platform and adds the key's line (`<principal> namespaces="dfx-deploy-prd" sk-ecdsa-sha2-nistp256@openssh.com ...`, application `agent.dfx.swiss`) to the gate's `allowed_signers` on the device.
   The list lives only on the device, never in a repository, so no pull request makes anyone an approver; neither signing in with a passkey nor registering a key ever allowlists it.
   When a person removes a listed sign-in passkey from their account or retires a listed approval passkey, an operator removes its line from the gate's list and from the hub's copy by hand ([release-gate-trust.md](release-gate-trust.md)).
4. Optional: be one of the people the target asks: `agent-platform deploy target-ask --wg <wg> --id <target> --ask <user_id> [--ask <user_id>]...` replaces the list at the version read; every member with write access to the workgroup may run it.
   The list decides nobody's right to approve: the allowlist on the device does.

The gate counts any key type of its allowlist (an SSH key, also one on a YubiKey, or a passkey); the web page signs with passkeys only, the person's sign-in passkeys and dedicated approval passkeys.

## 3. Reading what the device did

- The deploy target in the workgroup's settings: "No deploy waits for approval" or the link; "could not be read" with the hub's code.
- The approval page: the device's newest signed status (deployed commit, what its last run said about the request, the keys it counted).
- The device uploads a status only when it changed, so the mailbox grows by a few entries per release; the agent tool reads it from its first entry and stops after 40 pages of 50 (`cut`), and then refuses to decide.
  The page reads it from its newest entry back, ten at a time, until it has everything of its request, and refuses to decide when 40 such pages are not enough.
- `agent-platform release request --wg <wg> --pull <n>` reads the same mailbox for the release texts of ADR-1821; for this path its answer is `none` with the reason `other_text` once the device proposed, and `no_entries` while the device never wrote.

## 4. Known limits

- The approval page counts "signatures on the platform" against two; the device counts against its own `REQUIRED_KEYS` and says in its status what it counted.
- Signing with an SSH key (for example a YubiKey's PIV key) needs the agent tool's signing command of ADR-849, which does not exist yet; until then an SSH key approves through the operator's manual path.

## 5. The device side, once

The operator's steps on the production device stand in the order to run them in the stack's README of the infrastructure repository (`agent-hub/README.md`, its section on switching on the production release without SSH).
They are: the gate with its keys and its mirror, its configuration with `REQUIRED_KEYS=1`, the target and reader key, the allowlist, the hook and `release-gated` with `mode approved-commit`, then the gate's timer and the publication timer of the runner package (`agent-hub-runner-publish`).
Each is a change of a running system with its own go of the owner.
