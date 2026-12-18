# ADR-1684: Two-key release approvals in the hub

Status: Proposed (2026-12-18), on the owner's word "ich will das vollständig umgesetzt haben" for the hub-only merge series; staged behind the switch `merge_requests` of `features.json`, whose values this decision does not change.
Extends [ADR-1660](1660-merge-requests-merge-grants-and-one-merge-executor.md) (merge requests, merge grants, one merge executor) without editing it.
Applies the owner's production rule of exactly two valid approvals of whitelisted keys ([ADR-758](758-three-environments-each-follows-its-branch.md), its correction) and the approval passkeys of [ADR-849](849-deploy-approval-by-link-confirmed-with-a-passkey.md) section 5.
Every route answers within 100 ms at the hub ([ADR-1191](1191-every-hub-api-call-answers-within-100-ms.md)), and so does each of its statements.

- [KONZEPT](../KONZEPT.md): [E-66](../KONZEPT.md#e-66), [E-88](../KONZEPT.md#e-88)
- Deviates from DESIGN.md: no
- Summary: A merge into a release base (`staging`, `main`) by the merge executor of ADR-1660 needs two valid approvals of exactly the request's pinned head, made with two distinct approval passkeys.
  An approval counts only while its passkey is active and its person holds an open release grant of the workgroup for the repository and base.
  One person with two passkeys gives two approvals.

(Numbered after its pull request, `adr/README.md`.)

## Context

- ADR-1660 lets a person with a release grant ask the hub to merge into `staging` or `main`, and its executor revalidates the person, the grant, the freeze, the policy version and the pull request's facts right before the single write.
- The owner's production rule asks for exactly two valid approvals from whitelisted keys before a release; ADR-758 as corrected names it, and ADR-849 section 5 gave every person dedicated approval passkeys (`hub.approval_passkey`) whose WebAuthn assertions verify as OpenSSH `webauthn-sk` signatures.
- The orchestrator of the series decided on 2026-12-18 that the release approvals of the hub are such two approvals with keys, kept in the hub.
- A grant of ADR-1660 is one person's right for one repository and base; nothing else names who may release, so the release grants are the whitelist.

## Decision

### 1. An approval is a passkey signature over one head

- A release approval signs the text `dfx-release-approval/v1\nrepo <owner/name in lower case>\npull <number>\nbase <base>\nhead <head_sha>\n` (`agent_hub.merging.release_approvals.message`) in the SSHSIG namespace `dfx-release`.
- The approval passkey's WebAuthn assertion over the SSHSIG signed-data blob of that text is wrapped as a `webauthn-sk-ecdsa-sha2-nistp256@openssh.com` signature, exactly as a deploy approval of ADR-849 section 1 is.
- `agent_hub.deploy.sshsig.verify_webauthn` and `wrap_assertion` take the namespace as a keyword, `dfx-deploy-prd` by default; they take only `dfx-deploy-prd` and `dfx-release`, so a deploy approval never counts as a release approval nor the other way round, and the deploy vectors stay unchanged.

### 2. The routes

- `POST /v1/workgroups/{wg}/release-approvals` (`wg:write`, never a session: `403 mode_needs_instruction`) takes `{repo, number, base, head_sha, credential_id, signature}`.
  The base must be a release base (`400 request_invalid` at `/base`); the pull request must be one the hub's reader keeps for the organization and a task of the workgroup is linked to (`404 not_found`), open, into exactly `base` and at exactly `head_sha` (`409 conflict` with `not_open`, `base_mismatch`, `stale_head`).
  The credential must be an active approval passkey of the caller (`403 forbidden`), the caller must hold an open release grant for the repository and base (`403 forbidden` with `no_grant`), and the signature must verify against that passkey's key on the platform's RP ID and origin (`400 request_invalid` at `/signature`).
- The hub's code `signature_invalid` answers `401`, which a browser client reads as a lost sign-in; a signature that does not verify is therefore a `400` at `/signature`.
- The same passkey's approval of the same head again changes nothing; a new approval is audited `workgroup.release_approval {passkey_id}`, the passkey named as `auth.passkey_add` names it, and no repository or branch name (02-data-model.md section 2.9).
- The answer is the approval, `valid` (the approvals that count now, as the executor counts them) and `required` (2).
- `GET /v1/workgroups/{wg}/release-approvals?repo=&number=` (`wg:read`) answers the pull request as the reader keeps it, the namespace and the text an approval of its current head signs, so the browser builds the challenge with `web/src/core/deploy/sshsig.ts`, the newest 100 approvals of that head with `counts` each, `cut`, `valid` and `required`.
- Both routes are behind the switch `merge_requests` and read and write the hub's own tables only.

### 3. What counts

- An approval counts for a merge of a workgroup at a time while its passkey is not retired and belongs to its approver, the approver holds an open release grant of that workgroup for the repository and base (`hub.merge_grant`, `release` true, not revoked, not ended), and the approver is an active member of the organization.
- There is no further whitelist table: revoking the grant or retiring the passkey takes the approval out of the count at once, without touching the approval.
- Distinct passkeys count, not distinct persons; the owner's rule names keys, not people.
- An approval names its head: after a push the new head has no approval, and an approval of an older head never counts for it.

### 4. The executor refuses a release merge without two approvals

- In `revalidate` of `agent_hub.merging.executor`, after the pull request's facts, a request into a release base whose pinned head has fewer than two counting approvals ends `refused` with the reason `release_approvals_missing`.
- The reasons of ADR-1660 section 4 thus become `rights_lost`, `grant_revoked`, `order_ended`, `switch_off`, `pull_unknown`, `not_open`, `base_mismatch`, `stale_head`, `release_approvals_missing`, `assessment_unavailable`, `policy_changed`, `assessment_failed`, in this order.
- The check runs both times the executor revalidates, before the assessment and right before the write, as every other check does.
- The count is one statement keyed by the unique index `release_approval_once` (`org_id, repo, number, head_sha, credential_id`).

### 5. Storage

- `hub.release_approval` (migration `20261218190614_release_approvals`) keeps each approval with its organization, workgroup, repository (one of the eight of ADR-1660), number, release base, head, credential, approver, armored signature and time.
- The writer may only read and insert: an approval is never changed or deleted (rule E-66), and the history trigger keeps a row an owner's statement would change.
- The table is in the backup of its workgroup, in `storage/bounds.py` (an entity: at most one per passkey and head) and `storage/history.py`.

## Consequences

- A release merge of the hub now needs a person's release request, two approvals with keys of whitelisted people, and every check of ADR-1660 on exactly one head.
- The agent tool shows the text to sign and the count (`merge approvals`) and hands the hub a signature a person's passkey made (`merge approve`, refused in session mode); it never signs.
- The web client's view of the approvals comes with its own pull request; this decision changes no web code.
- Both routes are measured at volume in `tests/platform/hub/merging/test_release_approvals_timing.py` (entry M50 of `hub-call-inventory.md`).

## Alternatives considered

- A whitelist table of keys: rejected, the release grants already name exactly who may release, and a second list could disagree with them.
- Two distinct persons: rejected, the owner's rule asks for two keys and does not ask for two persons.
- Verifying with `ssh-keygen` on a device: rejected, the hub alone coordinates merges (ADR-1316, rule E-88), and the hub verifies the same signature bytes the gate would.
