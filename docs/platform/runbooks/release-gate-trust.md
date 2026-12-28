# The trusted configuration of the release gate of DFXswiss/agent

The hub counts a release approval of [ADR-1821](../adr/1821-one-step-production-release-of-dfxswiss-agent.md) only for keys the receiving device itself allowlists and only for the one production target an operator bound by hand.
It reads both from files on the hub's production host, never from the browser, the Agent API or its database (`agent_hub.release.trust`).
This runbook names the files and how an operator sets and changes them; it changes no live configuration by itself.
What a person does before and at the approval is in [one-step-release.md](one-step-release.md).

## The setting

- `AGENT_HUB_RELEASE_TRUST_DIR`: the absolute path of the directory in the environment of the hub process, for example `/etc/agent-hub/release-trust`.
- Without the setting no release ever counts (`trust_unavailable`, `release_untrusted`).
- The hub does not check the directory at start; the job `release.trust` reads it every 30 seconds into memory, and a request never reads it.
- The hub has no default path: it never reads a directory the setting does not name.
- `AGENT_HUB_RELEASE_TRUST_FIXTURE=1` is for a test hub only (the browser regression of the release gate): the directory and files its test wrote into a temporary directory are then owned by the hub process's own user instead of `root`; every other check stays, and the production hub refuses to start with it.
- The web suite's test hub gets both settings only from `scripts/hub_test_server.py --release-trust-fixture-dir <absolute directory>`, an existing directory made for that run; it never passes an inherited `AGENT_HUB_*` variable on.

## Before the setting is made

- The hub merges after one counting approval, so the target's own gate must accept one approval first (its `REQUIRED_KEYS` is 1 and its version counts release approvals by that setting).
- Otherwise the hub merges the release into `main` and the target refuses to deploy it: production then stays on the old commit until the gate accepts it.
- Check this on the target before setting `AGENT_HUB_RELEASE_TRUST_DIR`, and unset it again before the gate ever asks for more approvals than the hub does.

## The files

- `allowed_signers`: a byte-for-byte copy of the gate's `allowed_signers` of the target `agent-core/agent-hub` on its device.
- `device_sig.pub`: the device's public signing key line (`ssh-ed25519 ...`, the `device_ed25519.pub` the gate's installer printed).
- `target`: the hub's ID of the deploy target bound to that device, one UUID line, as the target's page of the hub shows it.

## Owner and mode

- The directory: owner `root`, mode `0755` (or `0750` with the hub's group), never writable by group or others.
- Each file: a regular file (no symbolic link), owner `root`, mode `0644` (or `0640` with the hub's group).
- The hub process runs as another user and only reads them; mount the directory read-only into the hub's container.

## What counts

- A line of `allowed_signers` counts when its key type is `sk-ecdsa-sha2-nistp256@openssh.com`, its application is the platform's RP ID and its options name `namespaces` containing `dfx-deploy-prd`.
- A `cert-authority` line, another key type or a line without that namespace never counts; principals are ignored.
- A release counts with one counting key, for exactly the configured target whose stored device key equals `device_sig.pub`.
- The hub checks this when the approval arrives and again right before the merge executor's write.

## Fail-closed

- A missing, unreadable, non-root-owned, group- or other-writable or linked file, an empty allowlist, an unparsable line or a malformed target or key leaves no trust in memory.
- The hub's log names the code (`release.trust untrusted code=...`: `not_configured`, `missing`, `unsafe`, `unreadable`, `invalid`, `empty`).
- Then every new approval is refused `trust_unavailable` and the executor refuses a waiting release `release_untrusted`.

## Changing it

- Adding or withdrawing a key: edit the gate's `allowed_signers` on the device first, compare each fingerprint outside the platform, then copy the file here as root.
- A key may be a passkey its person also signs in with (since 2026-12-26, [ADR-849](../adr/849-deploy-approval-by-link-confirmed-with-a-passkey.md) section 5): when the person removes it from their account, remove its line in both places by hand.
- A withdrawn key no longer counts from the next reload on, also for a release already ordered and not yet merged (`release_unapproved`).
- A new device key or a new target: replace `device_sig.pub` and `target` together; a release ordered for the old ones is refused `release_untrusted`.
- The device keeps its own verification at deployment unchanged; this configuration only keeps the hub from ordering a merge the device would never deploy.
