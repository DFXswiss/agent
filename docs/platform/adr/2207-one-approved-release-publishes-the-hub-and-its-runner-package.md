# ADR-2207: One approved production release publishes the hub and its runner package

Status: Proposed (2026-12-23), on the owner side's requirements of 2026-12-23 (a person presses a button on agent.dfx.swiss, approves with an allowlisted key, and the release runs to its end without a session or an agent; one release of the platform publishes the hub and the matching runner package of own devices).
Amends [ADR-074](074-own-device-without-terminal.md) section 1 (several holders of release keys side by side, and how a device comes to trust a new holder's key) and section 7 (the production device itself, not only an operator, places a release into the download area).
Builds on [ADR-849](849-deploy-approval-by-link-confirmed-with-a-passkey.md) (deploy targets, the sealed mailbox, the approval page, the receiving device's gate) and on the correction of 2026-12-21 of [ADR-758](758-three-environments-each-follows-its-branch.md#correction-2026-12-21-one-valid-approval-from-an-allowlisted-key) (one valid approval from an allowlisted key releases production).
It does not switch on [ADR-1821](1821-one-step-production-release-of-dfxswiss-agent.md) (two approvals before the merge, the hub merges); that path stays as proposed.

- [KONZEPT](../KONZEPT.md): [E-11](../KONZEPT.md#e-11), [E-50](../KONZEPT.md#e-50), [E-66](../KONZEPT.md#e-66)
- Deviates from DESIGN.md: no
- Summary: After the merge into `main` the production device proposes the new commit, one allowlisted key approves it on agent.dfx.swiss, the device's gate releases the hub of exactly that commit, and the device then publishes the runner package built and signed for exactly that commit.
  The approval decides that a commit goes live, the release key decides which code own devices may run, and neither private key is ever on the hub or the device.

## Context

- The production hub (`agent.dfx.swiss`, VM `agent-core`) is released by hand over SSH after a signature of an allowlisted key ([platform-release.md](../runbooks/platform-release.md) §0).
- The receiving device's gate of ADR-849 (DFXServer/server `infrastructure/deploy-gate/`) proposes a commit of `main`, takes the approvals from the sealed mailbox, verifies them against its own allowlist and runs a hook; DFXServer/server#4279 lets a device count one key (`REQUIRED_KEYS=1`), and a pull request of the infrastructure repository adds the hook mode `approved-commit` for `agent-core`.
- The runner package of own devices (ADR-074) is published by hand with the hub's release (platform-release.md step 2); a hub release that skips it leaves own devices on an older runner.
- The package is built with macOS tools (`pkgbuild`, `codesign`) and notarised with an Apple Developer ID; its feed and manifest are signed with a release key (Ed25519) whose public half `src/agent_runner/install/release_keys.py` lists.
  A device trusts only the keys of its installed release.
- ADR-074 says a new release key is added by a release signed with an existing key; it does not describe two holders side by side.

## Decision

### 1. Two signatures with two meanings

- The **approval** is a person's signature with a key of the device's allowlist (namespace `dfx-deploy-prd`) over the device's request for one commit of `main`; it decides *that* this commit goes live now.
- The **release-key signature** is made once per build by the holder of a release key, offline on the holder's Mac; it decides *which code* own devices may run, for every device independently of the hub.
- Neither replaces the other, and no private key of either kind is ever on the hub, on the device of the gate, in a task, a pull request or a log.
  The gate and the devices verify; they never sign.

### 2. The flow of one release

1. A person merges the release pull request `staging` -> `main`.
2. The gate on the production device proposes the head `C` of `main` (`dfx-deploy-approval-v1`); the workgroup's deploy target shows the request with its approval page.
3. A holder of a release key builds the runner package from exactly `C` on a Mac (`agent_runner.install.build --commit C`), notarises it, and uploads the build's four outputs - `DFX-Agent-Runner-<version>.pkg`, `release.json`, `latest.json`, `latest.json.sig` - as the assets of the GitHub release `runner-<version>` of DFXswiss/agent.
   This step may come before or after step 4.
4. A person with a key of the allowlist approves the request on agent.dfx.swiss.
5. The gate releases the hub of `C` (hook mode `approved-commit`, `auto-release.sh` with backup); the hub reports `C` in `/v1/health`.
6. Then a timer of the same device (`agent-hub-runner-publish`, `agent-hub/bin/publish-runner-package.py` of the infrastructure repository) publishes the runner package of `C` (section 3) into the hub's download area, package first, feed last.

The hub of a release comes before its runners (platform-release.md §0.2); outside the case of section 4a the device publishes a package of `C` only while the hub runs `C`.

### 3. What the device checks before it publishes a package

The publication runs as root on the production device, beside the gate, every ten minutes.
It reads the four assets of the GitHub release for `C` anonymously and publishes them only when all of this holds, else nothing:

- `C` is the commit the hub's release wrote (`RELEASE_COMMIT` of the stack), no release runs (it holds the release's lock while it works), and `GET /v1/health` of the hub names `C`: a release that is still building, or one that failed and went back, publishes nothing;
- `latest.json.sig` verifies over the exact bytes of `latest.json` with a key that `release_keys.py` of `C` lists, read from the source of `C` the hub's release fetched onto the device (`<stack>/src/<C>`), never from the hub or the GitHub release;
- the SHA-256 of `release.json` is the feed's `manifest_sha256`, and `release.json` names `commit` = `C` and `hub` = the production origin;
- the SHA-256 of the package is the feed's `package_sha256`, and its name is the feed's `package`;
- the feed has not expired and its `version` is newer than the published one.

The check needs no secret, and a device verifies the same signature again with the keys of its installed release (ADR-074 section 2): the publication only keeps a package of another commit or a broken upload out of the download area.

### 4. A package that is not there yet

- When the hub release of `C` ends before a verified package of `C` exists, the request is done for the hub; the publication's journal names it (`missing <version>`), and the timer publishes the package of `C` as soon as its assets verify, without a second approval: the approval covered `C`, and the package is bound to `C` by a release key.
- A package of a commit other than the one the hub runs is never published by the device.

### 4a. A release that raises the runner minimum

- A commit that raises the hub's minimum runner version (`MINIMUM`, ADR-1299, ADR-1932) releases its runners before its hub (platform-release.md §1.2); its own-device package must reach the devices first, or they get no work until they install it.
- For such a commit an operator with the deployment access to the device publishes the package of `C`, which a holder of a release key built and uploaded, by hand while the hub still runs the previous commit ([own-device-release.md §4](../runbooks/own-device-release.md#4-publish), with the owner's go for that step on the device).
  This one step is outside the path without SSH.
  The approver approves the request only once `agent-platform device list` shows the own devices on the new version, or their owners accepted the wait.
- The timer then finds the package of `C` published (`current`) and does nothing.

### 5. Several holders of release keys

- `release_keys.py` may list the keys of several holders; each holder builds, signs and publishes alone, and any listed key is enough.
- A device trusts a newly listed key only once it runs a release that lists it.
  Either a release signed with a key the device already trusts brings the new key along, or the device's owner installs a release that lists it once by hand.
  The second way needs no other key holder, but it needs a trust root of ADR-074 section 2 the device does not get from the hub: the feed comes from the hub and is signed with the key the device does not trust yet, so its digest alone proves nothing.
  The owner therefore installs the package only after one of these holds on the device itself:
  - Apple's check of the download way: `pkgutil --check-signature` names the Developer ID Installer of the DFX team (`DFX AG (Y4QBY6387T)`) and `spctl --assess --type install` accepts the notarised package;
  - or the new key's fingerprint, compared with its holder outside the platform, verifies the feed's signature, and the package's digest is the feed's.
  Then `installer -pkg`.
- Removing a key from the list revokes it for every device that runs a release without it (ADR-074 section 1).

### 6. Who does what

- A person: the merge of the release pull request, and the approval with an allowlisted key.
- A holder of a release key: the build, the notarisation and the upload of the assets (section 2 step 3).
- The production device: the proposal and the hub release (the gate and its hook), and the publication (its timer); nothing else.
- An operator, once and with the owner's go for each step on the device: the gate, its configuration, the allowlist, the hook, the publication timer (`agent-hub/README.md` of the infrastructure repository, "Einschalten: PRD-Release ohne SSH").

## Consequences

- One approval releases the hub and, with the assets of its commit, the runner package; no session, agent or SSH connection is in the path.
- A release key holder can publish a package without the other holder, and own devices move to a new holder's key once.
- The hub stays a store of release files that it never signs or changes (ADR-074 section 7); the device's publication is a second writer of the download area beside the operator.
- Until the publication timer runs on the device, the package of a released commit is published by hand as [own-device-release.md](../runbooks/own-device-release.md) §4 says.

## Alternatives considered

- **The gate builds and signs the package:** the device of the hub would hold the release key and need macOS tools and the Developer ID; both contradict ADR-074 (keys outside the hub) and the device is a Linux VM.
- **The approval key signs the package:** an approval key is a person's key for one moment of one commit; devices would have to trust every approver as a code signer, and approvals could not be withdrawn without revoking code.
- **The hub publishes the package:** the hub would decide which code own devices run (ADR-074, "Updates through the hub's signature", rejected).
- **A transition release signed by the first key's holder:** possible, but it makes the new holder depend on the first one; the manual install of section 5 does not.

## Deviation from DESIGN.md

None.
