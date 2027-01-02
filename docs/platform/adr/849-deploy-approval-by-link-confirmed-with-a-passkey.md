# ADR-849: Deploy approvals in the hub – the receiving device proposes and fetches through a sealed mailbox, a person signs on agent.dfx.swiss with a dedicated approval passkey, and the device alone counts two whitelisted keys

Status: Proposed (2026-12-09); the owner decided Q1 to Q4 on 2026-12-12 and Q5 and Q6 on 2026-12-15 (section 10).
Reworked on 2026-12-15: the approval mailbox moves from a Git repository into the hub (Q4), the gate is for production only (Q5), and a person may hold several approval passkeys (Q6).
Amended on 2026-12-26: a person also approves with a passkey they sign in with, so no dedicated approval passkey is needed (sections 1, 2 and 5); where the title and older sentences say "dedicated approval passkey", read either kind of key.
Amended on 2026-12-28 by [ADR-3726](3726-what-a-person-may-do-on-github-works-on-the-platform.md), for the release of ADR-1821 only: where section 2 names the live release grant of the approving person, the right of the person's own GitHub account may stand in its place.
The device's own allowlist and its checks stay as they are ([ADR-1821](1821-one-step-production-release-of-dfxswiss-agent.md) section 16).
The request text and the gate's checks come from the two-key deploy gate of DFXServer/server (`docs/architecture/zwei-schluessel-deploy-gate.md`, `infrastructure/deploy-gate/deploy_gate.py`), which this decision follows and never redefines (section 6).
Amends [ADR-076](076-situation-view-and-attention-categories.md) with an attention record per deploy target and person (section 7).
Amended on 2026-12-28 by [ADR-3861](3861-start-page-overview-only.md) (section 7): the start page shows how many open requests wait for the reader as its first tile, also with 0; the requests themselves stand on `/o/:org/deploys`.
Does not change the corrections of 2026-12-14 and 2026-12-21 of [ADR-758](758-three-environments-each-follows-its-branch.md#correction-2026-12-21-one-valid-approval-from-an-allowlisted-key) for this platform's own production (section 2, "This platform's own production").
Amended by [ADR-3765](3765-the-platform-decides-who-reaches-a-repository.md) (2026-12-28, open for the owner's confirmation): a deploy target belongs to the repository at the level of the organization and is released per workgroup by an admin, no longer created by any member who writes to a workgroup (section 4).
Each released workgroup gets a copy of it sealed with its own key, never one sealed with the organization's key.
The mailbox, the keys and the approval stay as they are.
Amended on 2026-12-31 by [ADR-4749](4749-a-full-access-agent-is-never-restricted-compared-with-its-person.md): sections 1 to 6 and 10 are superseded where only a person's gesture approves; the hub and the receiving device also accept the own signature of an agent with full access, made with its own listed key and never recorded as the person's gesture.
Until the pull request that opens it lands, the code still behaves as described here, which is a known defect listed there (section 4, B1 to B4).

- [KONZEPT](../KONZEPT.md): [§5](../KONZEPT.md#k-5), [§10 Punkt 3](../KONZEPT.md#k-10-b3), [E-05](../KONZEPT.md#e-05), [E-11](../KONZEPT.md#e-11), [E-31](../KONZEPT.md#e-31), [E-50](../KONZEPT.md#e-50), [E-62](../KONZEPT.md#e-62), [E-66](../KONZEPT.md#e-66)
- Deviates from DESIGN.md: no
- Summary: A member registers a **deploy target** in the hub with only public values (the device's Ed25519 and X25519 keys and a reader key pair made in the browser).
  The receiving device itself proposes each production deploy as a request text it signed, and the hub stores proposals, approval signatures and the device's signed status as sealed, append-only **mailbox entries** with a sequence number per target.
  The device reads the mailbox through a small API it signs with `ssh-keygen -Y sign`, the people of the target are notified, and a person approves on a phone-sized page with a passkey they sign in with or with a dedicated approval passkey, whose WebAuthn assertion is unchanged a `webauthn-sk-ecdsa-sha2-nistp256@openssh.com` signature in the namespace `dfx-deploy-prd`.
  The hub never sees a request text or a signature in the clear, holds no credential and has no access to any target; the device deploys once two valid signatures by two distinct keys of its own allowed-signers list exist, whatever their kind or person.

## Context
- **The owner's order (2026-12-15):** the owner merges a release pull request into `main` and gives two signatures; the rollout of DFXswiss/wallet-api, front-api, backend and app to production then runs by itself.
  Signing works from any device, a phone included, without a bastion or a terminal.
- **The receiving device decides alone** (owner, 2026-12-12).
  A **gate**, a fixed program owned by root on the receiving device, is the only thing that starts a deploy; its allowed-signers list lives only there, owned by root and changed only by an operator at the device.
  Nothing from outside - GitHub, a registry, the platform or any other remote system - can change the list, override the check or switch it off.
  The gate is built in DFXServer/server (`infrastructure/deploy-gate/deploy_gate.py`); this decision builds only what the platform contributes.
- **The device fetches everything itself** (owner, 2026-12-12, „gerät holt selbst“): the code read-only from GitHub, the requests and signatures from a mailbox nobody has to trust.
  The first version of this decision put the mailbox into a Git repository; the owner decided on 2026-12-12 that requests live in the hub and are approved there (Q4).
- **The rule is exactly two whitelisted keys** (owner, 2026-12-15: „2 Schlüssel, die whitelistet sind“).
  This decision adds no rule about person, device, key type or origin; one person may give both signatures with two different keys.
- **Production only** (owner, 2026-12-15): DEV and STG roll out on merge without approval, so the platform knows only the environment `prd`, the branch `main` and the namespace `dfx-deploy-prd`.
- **Why the platform must not be able to approve.**
  Everything of a session, its work VM and the central executor of [ADR-538](538-a-runner-is-only-hardware.md) is automation, and the hub itself may run on a target whose deploys are approved this way.
  An approval therefore has to be made by a key only the person's authenticator holds, and be checked by the device, not by the platform.
  Sessions and automation never sign.
- **Approval rule.**
  [E-11](../KONZEPT.md#e-11) and [ADR-079](079-no-approval-as-precondition.md) forbid approvals the platform invents as a precondition.
  This is not one: the device demands it, and it protects third parties (the services the device runs); the platform makes the existing approval reachable without a terminal.
- **Verified on 2026-12-08** with OpenSSH 10.3 (`ssh-keygen -Y verify`), a software P-256 key standing in for the authenticator, and again on 2026-12-09 with OpenSSH 9.6:
  - A passkey with ES256 maps to an OpenSSH public key of type `sk-ecdsa-sha2-nistp256@openssh.com` whose `application` string is the WebAuthn RP ID.
  - The WebAuthn challenge is the exact SSHSIG signed-data blob `"SSHSIG" || string(namespace) || string("") || string("sha512") || string(SHA512(message))`.
  - The assertion is wrapped as an armored SSHSIG whose inner signature is `string(type) || string(mpint r || mpint s) || byte(flags) || uint32(counter) || string(origin) || string(clientDataJSON) || string(extensions = "")`, with the type `webauthn-sk-ecdsa-sha2-nistp256@openssh.com`.
  - `ssh-keygen -Y find-principals` and `-Y verify` accept it unchanged; another text fails, and an origin field that differs from the origin inside `clientDataJSON` fails.
  - The allowed-signers option `verify-required` is not accepted, so user verification (flag `0x04`) and the origin are checked by the gate from the signature fields, which the signature covers.

## Decision

### 1. The approval is a WebAuthn assertion that the device verifies itself
- A person's **approval passkey** (section 5) is an ES256 credential on the platform's RP ID `agent.dfx.swiss`: since 2026-12-26 a passkey the person signs in with, or a dedicated one.
  Its public key, written as `sk-ecdsa-sha2-nistp256@openssh.com` with `application` = the RP ID, is a line of a device's allowed-signers list once the device's operators install it there by hand.
- To approve, the browser runs one WebAuthn `get` ceremony whose `challenge` is the SSHSIG signed-data blob of the request text in the namespace `dfx-deploy-prd`, with `allowCredentials` naming only the one approval credential the person picked, `userVerification: "required"` and **no extensions**.
  The browser computes the blob itself from the text it shows, so the shown text and the signed text are the same bytes in the client.
- The browser wraps the assertion without changing a byte: `r` and `s` from the DER signature as `mpint`, the flags and the counter from `authenticatorData`, the page's origin, the `clientDataJSON` exactly as the browser produced it and empty extensions, inside an armored SSHSIG (version 1, the public key blob, the namespace, empty reserved, `sha512`), lines of 70 characters.
- The browser refuses, before anything is stored, an assertion whose `authenticatorData` is not exactly 37 bytes, carries the flag `0x40` or `0x80`, lacks `0x01` or `0x04` or names another RP ID hash, and a `clientDataJSON` that does not begin with `{"type":"webauthn.get","challenge":"<b64u of the blob>","origin":"https://agent.dfx.swiss"` or carries `"crossOrigin":true`.
  These are the checks of OpenSSH and of the gate, so a browser that writes another form fails with a clear text on the platform instead of a refusal on the device.
- **The format module** is pure and exists twice with shared vectors: `agent_hub.deploy.sshsig` (Python) and `web/src/core/deploy/sshsig.ts` (browser).
  Both build the signed-data blob, the public key blob, the allowed-signers line, the SHA-256 fingerprint as `ssh-keygen` prints it and the armored signature, and verify an Ed25519 SSHSIG (section 3, the device's own signatures).
- **What the platform can and cannot do.**
  The private key never leaves the authenticator.
  For a key that was enrolled honestly, the hub, the central executor, the runner devices and every session can carry, store and show an approval, never make one: without the authenticator and the person's gesture no signature exists, and the device accepts only what verifies against its own list.
  Two residuals remain, both stated in section 2.
- **Rejected:** an SSH approval key sealed under the passkey's PRF output ([ADR-006](006-passkey-prf-key-management.md)) and opened in the browser; the key would exist in the memory of a page the platform serves.

### 2. Blind signing and enrollment: the limits, stated openly
The gate's rule is the owner's (Q2 and Q5, section 10): a deploy needs two valid signatures by **two distinct keys** of the device's allowed-signers list, and every key counts the same, whatever its kind (approval passkey, SSH key of a person or of a device, hardware key), its origin or its person.
Which keys a device lists is the responsibility of the team that runs it (owner, 2026-12-12: „es liegt in der verantwortung des teams die schlüssel die whitelistet werden korrek und sinnvoll zu wählen“).
This section says plainly what that rule leaves open when the platform is compromised; the owner accepted these residuals, and this decision adds no limit of its own to the gate.

**Blind signing.**
The page that shows the request and the challenge it passes to the authenticator both come from the platform.
A compromised hub or web client release could show one request and have another signed; the authenticator shows the person no content, only which credential is used.
What the platform does against it:

- **Until 2026-12-26: dedicated approval passkeys only** (section 5), never used to sign in and never with PRF, so a sign-in credential produced nothing a device accepts.
  The amendment below gives this protection up for every sign-in passkey a device lists; for a person who uses only a dedicated one it stays, because the sign-in refuses that credential.
- **The device signed the proposal** (section 3), and the page shows its text only after checking that signature against the target's device key.
- **Every line of the request text** is on the page, above the confirm button, with nothing abbreviated: repository, environment, branch, target, the full commit, the base, the artifact, issue time, expiry and nonce, next to the GitHub compare `base...commit`.
- **The gate checks the branch itself** (T5): a compromised platform can only get a commit approved that is on `main` of the repository and descends from the deployed commit (or, for `rollback yes`, a request whose base is exactly the deployed commit).

What this leaves open: a compromised platform that gets two gestures with two listed keys - of two persons, or of one person with two keys - has two signatures for a request of its choice on `main`, and the gate deploys it.
Each gesture still gives at most one signature.

**Amendment of 2026-12-26: the sign-in passkey approves, and the residual that comes with it.**
A person approves with a passkey they already sign in with (section 5).
**Residual: a compromised hub or web client can serve a sign-in whose challenge is an approval blob, and so gets a release approved with an ordinary sign-in; the authenticator shows the person no difference.**
The owner accepted this residual on 2026-12-26.
What remains against it:

- the device's own allowlist: only a listed key counts, and an operator lists it by hand after comparing its fingerprint outside the platform;
- the proposal the device signed (section 3): the page of an honest client shows and signs only such a text, and for the release of ADR-1821 the hub accepts an approval of nothing else;
- the gate's own check of the branch (T5): only a commit of `main` is deployed, and for the release of [ADR-1821](1821-one-step-production-release-of-dfxswiss-agent.md) only the merge whose parents and tree the text names;
- the live release grant of the approving person, for the release of ADR-1821;
- the device's signed status (T4), which names every signature it counted, so an approval nobody meant to give is seen after the fact.

The hub checks the grant and the proposal, so they hold against a compromised web client only; a compromised hub can skip its own checks, never those of the device: its allowlist, the branch and the status.

In honest code the two uses of one credential never mix, in either direction:

- a sign-in and a fresh proof accept only the challenge of their own ceremony, always 32 bytes long, and compare it exactly: a fresh proof has the 32 random bytes the hub drew (a CHECK of the table holds the length), a sign-in the SHA-256 of its statement, which carries them; an approval blob is longer and begins with `SSHSIG`, so an approval assertion is never a sign-in;
- an approval is accepted only when its `clientDataJSON` carries exactly the blob of the request text, so a sign-in assertion is never an approval.

**The enrollment residual.**
It holds for a sign-in passkey as for a dedicated one, because the hub serves the public key of both.
The allowed-signers line and its fingerprint (section 5) are shown by a page the hub serves.
A compromised hub at enrollment can show the line of a key it holds itself; once the operators install that line, the hub signs without the person.
Under the two-key rule, **a compromised platform holding two listed keys approves alone**, without any person, for any request on `main`.
What remains against it, none of it a limit of the gate:

- **The team's choice of keys.**
  Guidance, not enforced: the residual is excluded only when a device lists **at most one** key enrolled through the platform; with two or more listed approval passkeys it stands, whatever other keys the list holds.
- **The fingerprint is compared outside the platform** (section 5), which narrows the window of a substitution, never closes it.
- **The device's own signed status** (T4) names every signature it counted with its fingerprint and principal; operators who see a signature nobody knows of remove the line, after the fact.

**Images built by CI.**
For `artifact image` the approvers confirm that a digest built by CI belongs to the commit, which a person in a browser cannot check.
The page shows the digest, the label `org.opencontainers.image.revision` the device read and a warning that the signature confirms both; it refuses nothing, because the owner decided that front-api and wallet-api are approved by the CI digest (DFXServer/server, owner decision of 2026-12-12).

**This platform's own production.**
Since the correction of 2026-12-21 of [ADR-758](758-three-environments-each-follows-its-branch.md#correction-2026-12-21-one-valid-approval-from-an-allowlisted-key), production of this platform is released only after one valid approval from an allowlisted key.
This decision does not change that text; whether that gate also lists approval passkeys is a change of those texts for the owner, named as a follow-up in the pull request of this rework.
From 2026-12-14 to 2026-12-21 this platform's production needed exactly two valid approvals.
The two keys of the gate this decision designs stay its design; they are not the rule of today's manual release of this platform.

### 3. The mailbox in the hub and the device API (wire format, version 1)
All formats here are exact; a device client and the hub implement them from this section and the vector cases of `agent_hub.deploy.vectors` (written to `contracts/vectors/deploy-mailbox.json` from step 5 on).
`P` is the domain prefix `agent.dfx.swiss/v1/` of [04-crypto.md](../spec/04-crypto.md) §1; b64u is base64url without padding, strictly decoded; canonical JSON is that of 04-crypto.md §1.

#### 3.1 Keys of a target
| Key | Type | Made by | Private half | At the hub |
|---|---|---|---|---|
| Device signing key | Ed25519 | the gate's installer | device only (root, 0600) | public, as one `ssh-ed25519` line |
| Device receive key | X25519 | the gate's installer | device only (root, 0600) | public, 32 bytes b64u |
| Reader key | X25519 | the browser of the member who creates the target | sealed under `WK` in the target (section 4) | public, 32 bytes b64u |

- The operator installs the reader's public key on the device as `/etc/dfx-deploy-gate/reader.pub` (one line, b64u of the 32 bytes).
- Fingerprints, shown at the device by the installer and on the target page, are compared by a person: the Ed25519 key's `SHA256:<b64 without padding>` as `ssh-keygen -l` prints it, and for an X25519 key `SHA256:` followed by standard base64 without padding of the SHA-256 of the 32 raw bytes.

#### 3.2 Signed texts of the device
The device signs three kinds of text with its signing key, each with `ssh-keygen -Y sign -f <key> -n <namespace>`, in a namespace of its own, so none can stand for another:

| Text | Namespace | Signed text |
|---|---|---|
| A hub request | `dfx-deploy-hub` | the request text of 3.6 |
| A proposal | `dfx-deploy-proposal` | the request text of the gate, byte for byte |
| A status | `dfx-deploy-status` | the status text of the gate (`dfx-deploy-status-v1`), byte for byte |

A reader of the mailbox accepts such a signature only when the public key inside it is exactly the target's device signing key, the namespace is the one of the table, the hash algorithm is `sha512` or `sha256` and the Ed25519 signature verifies over the SSHSIG signed-data blob of the text.

#### 3.3 The request text
The request text is the gate's (`dfx-deploy-approval-v1`, `deploy_gate.py` `parse_request`) and nothing else: these lines in this order, LF line ends, a final LF, printable ASCII, at most 1024 bytes, with `environment prd` and `branch main` for every target of this decision:

```
dfx-deploy-approval-v1
repository DFXswiss/backend
environment prd
branch main
target prd-host/api/dfx-api
commit 0123456789abcdef0123456789abcdef01234567
base fedcba9876543210fedcba9876543210fedcba98
rollback no
artifact source
issued 2026-12-15T09:00:00Z
not-after 2026-12-16T09:00:00Z
nonce 9f1c2a7e5b3d4c6a8e0f1a2b3c4d5e6f
```

- The **request ID** is the lower-case hex SHA-256 of the text's bytes, as the gate computes it.
- The hub never sees the text; the web client and the agent tool parse it with the gate's rules (an exact port of `parse_request`, `check_fields` and `check_time`, checked against the gate's own tests) and refuse every text the gate would refuse.

#### 3.4 Mailbox entries
An entry is `{"header": {...}, "boxes": {...}}`, stored append-only with a sequence number `seq` per target (1, 2, 3 … without gaps, assigned by the hub when it accepts the entry).
The header key set is exactly `{"v","id","target","kind","ts","meta","enc_alg"}`:

- `v` = `1`; `id` = a UUIDv7 made by the writer (the idempotency key of the entry); `target` = the target's ID; `kind` = `proposal`, `signature` or `status`; `ts` = the writer's time in the header form `YYYY-MM-DDTHH:MM:SS.mmmZ`; `enc_alg` = `HPKE-X25519-A256GCM`.
- `meta` is the plaintext metadata of the kind, with exactly these keys:

| Kind | Written by | `meta` | Boxes |
|---|---|---|---|
| `proposal` | device | `{"not_after": "<YYYY-MM-DDTHH:MM:SSZ>", "request": "<request ID>"}` | `reader` |
| `signature` | a person (page or agent tool) | `{"fingerprint": "SHA256:<43 characters>", "request": "<request ID>"}` | `device` and `reader` |
| `status` | device | `{"deployed": "<request ID or empty>"}` | `reader` |

- `boxes` maps each recipient of the kind to `b64u(enc || ct)`, the HPKE single-shot seal of 04-crypto.md §1 (base mode, DHKEM(X25519, HKDF-SHA256), HKDF-SHA256, AES-256-GCM) of the body JSON to that recipient's X25519 key with `info = P || "deploy-entry\0" || <recipient> || "\0" || canonical(header)` and empty AAD; `<recipient>` is the ASCII text `reader` or `device`.
- The body is body JSON (04-crypto.md §1) with exactly these keys:

| Kind | Body |
|---|---|
| `proposal` | `{"sig": "<armored SSHSIG, namespace dfx-deploy-proposal>", "text": "<request text>", "v": 1}` |
| `signature` | `{"sig": "<armored SSHSIG, namespace dfx-deploy-prd>", "v": 1}` |
| `status` | `{"sig": "<armored SSHSIG, namespace dfx-deploy-status>", "text": "<status text>", "v": 1}` |

- The status of the target `agent-core/agent-hub` may carry the steps of a release's rollout as JSON lines after its result lines ([ADR-1821](1821-one-step-production-release-of-dfxswiss-agent.md) section 11); a reader of the approvals skips a line it does not know.
  A reader of the rollout skips no line that starts with `{`: one that is no valid record, also the device's marker lines `{"cut":n}` and `{"unreadable":true}`, counts as not readable, and the rollout is then unclear.
- An entry carries **no envelope signature**: everything a reader relies on is signed inside the body (the device's SSHSIG over a proposal or a status, the approver's SSHSIG over the request text), and the `info` binds every box to its header.
  The hub can seal anything to the public keys, so a reader trusts no box for being there: it opens it, checks the signature inside and checks the header against the body.
- **Checks of a reader after opening**, each a refusal of the entry with its reason and never of the mailbox:
  - `proposal`: the device's signature (3.2), the text parses as a gate request (3.3), `meta.request` is its SHA-256 and `meta.not_after` its `not-after`, and its `repository`, `environment`, `branch` and `target` are those of the target.
  - `signature`: `meta.request` names a proposal the reader accepted, the armored signature parses, its namespace is `dfx-deploy-prd`, `meta.fingerprint` is the fingerprint of the key inside it, and it verifies over the proposal's text (the page verifies a passkey signature with WebCrypto, the device with `ssh-keygen` against its own list).
  - `status`: the device's signature (3.2) and the status text names the target; `meta.deployed` is informational only.
- **Sizes**: a proposal text at most 1024 bytes, an armored signature at most 16384 bytes (the gate's `MAX_SIGNATURE_BYTES`), a status text at most 16384 bytes; a request body at most 65536 bytes (`size_exceeded`, 413).
- **What the hub checks** (it opens nothing): the exact key sets of entry, header and `meta`, the value formats, the kind of the endpoint, the boxes of the kind and nothing else, every box at least 48 bytes, and for a `proposal` that `meta.not_after` lies after the hub's time and at most 24 hours and 5 minutes ahead of it.
  A string of the header or of `meta` outside printable ASCII is `non_ascii` (400), as canonical JSON of 04-crypto.md §1 refuses it; every other failure is `header_invalid` (400) unless named otherwise.
- **Texts**: a proposal text and a status text are printable ASCII with LF line ends and a final LF, as the gate requires; a reader refuses any other text with `header_invalid` when it opens the box.

#### 3.5 Endpoints
| Method and path | Caller | Answer |
|---|---|---|
| `GET /v1/deploy-targets/{id}/entries?after=<seq>&limit=<n>` | the device (3.6) or a member who reads the target's workgroup | `200 {"entries": [...], "more": <bool>, "next": <seq>}` |
| `POST /v1/deploy-targets/{id}/proposals` | the device | `201 {"seq": <seq>}` |
| `PUT /v1/deploy-targets/{id}/status` | the device | `201 {"seq": <seq>}` |
| `POST /v1/deploy-targets/{id}/signatures` | a member who reads the target's workgroup | `201 {"seq": <seq>}` |

- `after` is a decimal integer from `0` (default `0`), `limit` from `1` to `50` (default `20`).
  The answer holds the entries with `seq > after` in ascending order, each as `{"entry": <entry>, "received": "<hub time, header form>", "seq": <seq>}`; `next` is the highest `seq` returned (or `after` when none) and `more` says whether further entries exist.
  Since 2026-12-27 `before=<seq>` instead of `after` answers the entries with `seq < before`, the newest first, and `next` is then the lowest `seq` returned (or `before` when none); both together are `request_invalid` (400).
  The approval page reads this way, ten entries at a time, until it has everything of its request, and after a signature only the entries added since; the device keeps reading with `after`.
  The page is bounded so the call answers within the 100 ms of [ADR-1191](1191-every-hub-api-call-answers-within-100-ms.md).
- The body of a `POST`/`PUT` is one entry (3.4) whose `kind` is that of the endpoint and whose `target` is the path's.
- **Idempotency**: an entry whose `id` the hub already stored with the same bytes answers `200` with its `seq`; with other bytes `event_conflict` (409).
- `PUT .../status` appends like a `POST`; the name says that the newest status replaces the older ones for readers, nothing is overwritten ([E-66](../KONZEPT.md#e-66)).
- A retired or unknown target is `not_found` (404) for the device and for writers; a member still reads the entries of a retired target.
- **Rate limits** per target, refused with `rate_limited` (429) and `Retry-After` in seconds: entries reads 60 per minute, proposals 30 per hour, status 120 per hour, signatures 30 per hour per person.
- **No endpoint grants deploy power**: the hub stores and hands out sealed entries, and the device decides.

#### 3.6 Device authentication
A device request carries three headers; the hub refuses a device request without them (`signature_missing`, 401) and one whose header or request line breaks the forms below (`header_invalid`, 400):

- `X-Deploy-Time`: the device's UTC time, `YYYY-MM-DDTHH:MM:SSZ`;
- `X-Deploy-Nonce`: 32 lower-case hex characters, random per request;
- `X-Deploy-Signature`: the SSHSIG blob in standard base64 on one line, at most 16384 characters (the armored signature without its two armor lines and without line breaks), made with `ssh-keygen -Y sign -n dfx-deploy-hub` over this text:

```
dfx-deploy-hub-request-v1
method GET
path /v1/deploy-targets/0193d5c4-8f00-7000-8000-000000000001/entries?after=17&limit=20
target 0193d5c4-8f00-7000-8000-000000000001
time 2026-12-15T20:00:00Z
nonce 00112233445566778899aabbccddeeff
body-sha256 e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855
```

- Lines in this order with LF line ends and a final LF; `method` upper case; `path` exactly the request target as sent (path and query string, no scheme or host); `target` the target ID of the path; `body-sha256` the lower-case hex SHA-256 of the exact body bytes (of the empty string for a `GET`).
- The hub checks, in this order:
  1. the headers are present (`signature_missing`, 401) and the headers and the request line have their forms (`header_invalid`, 400), as `device_request_text` and the vector cases refuse them;
  2. the target exists and is not retired (`not_found`, 404);
  3. `|time − hub time| ≤ 300 s` (`time_skew`, 401);
  4. the signature verifies as in 3.2 with the target's device signing key and the namespace `dfx-deploy-hub` over the text rebuilt from the request it received (`signature_invalid`, 401);
  5. the nonce was not used for this target within the last 600 seconds (`nonce_replayed`, 401), after which the hub keeps it for 600 seconds.
- The authentication protects only against reading by others and against spam; the safety of a deploy never rests on it.

#### 3.7 What the device does each run
1. Read the entries after its last `seq` (several pages while `more`), keep the `seq` it reached.
2. Open every `signature` box addressed to `device` with its receive key; a box that does not open is dropped with a log line.
3. Give the gate each signature with the proposal it names, as the gate's inbox does today (`<request ID>/request.txt` and `*.sig`); the gate checks everything again against its own list.
4. Propose: when `main` has a new head, write the request text (base = the deployed commit, its own nonce, 24 hours of validity), keep it locally, sign it (3.2) and `POST` it.
   A newer proposal of the same target supersedes the older ones for the platform.
5. Write its status (3.2) after each run with `meta.deployed` = the request ID it deployed last, or empty.

### 4. The deploy target
- A **deploy target** belongs to a workgroup; a member with write access creates it on the page "Deploy targets" of the workgroup, and members who read the workgroup see it.
- **Plaintext at the hub** (`hub.deploy_target`): `id` (UUIDv7), `wg`, `device_sig` (the `ssh-ed25519` line), `device_kem` and `reader_kem` (32 bytes each), `ask` (the user IDs of the people to ask, members who read the workgroup), `created_by`, `created_at` and `retired_at`.
- **Sealed under the workgroup key** as a record of 04-crypto.md §4.4 form with the label `deploy-target`: `label`, `repository` (`owner/name`), `environment` (`prd`), `branch` (`main`), `target` (the gate's target string, its `TARGET_RE`) and `reader_sk` (the 32 bytes of the reader's private key).
  The hub never sees label, repository or target string.
- The page shows, before the target is stored, the three fingerprints of 3.1 next to the instruction to compare them with the output of the gate's installer at the device, and after it the reader's public key line for `reader.pub`.
- **It holds no credential and gives no access to any target.**
- **Retire instead of delete** (a choice of this design; [E-66](../KONZEPT.md#e-66) does not forbid a deletion by a person): retiring sets `retired_at` and changes nothing else; a retired target accepts no entry, its people leave the attention of section 7, and its entries stay readable for members.
  Changing the people to ask is a new version of the plaintext row with the audit item of section 8; changing a key or the sealed body means retiring the target and creating a new one.

### 5. Approval passkeys

**Amendment of 2026-12-26: a sign-in passkey is an approval key.**

- Every active sign-in passkey of a person (`hub.passkey`, `removed_at` not set) is an approval key of that person, next to their active dedicated ones (`hub.approval_passkey`, `retired_at` not set).
- Nothing is registered for it: the hub offers it and checks the approval with the public key it holds since the registration, and it adds no row to either table; a credential is still never in both.
- A dedicated approval passkey keeps working and can still be created as described below; nothing demands one.
- The approval stays the one ceremony of section 1, without extensions, so no PRF value is ever asked for with it; the sign-in and its counter stay as they are.
- A removed sign-in passkey is neither offered nor accepted, and an approval it gave stops counting while the release is not merged, as with a retired dedicated one.
- A sign-in passkey whose stored key is no point of P-256 is not offered either; each page of the listing says how many it left out for that reason.
  Only the point itself tells, so a number of all keys that can approve would need every active key of the person on every page, and nothing caps the sign-in passkeys: the listing names no such number, and the pages say "Show all" without one ([E-87](../KONZEPT.md#e-87)).
  A page reads and checks its own rows and one more, over an index in the order of the last use (`passkey_user_used`), which costs one index entry per sign-in.
- The listing answers pages over both kinds, the most recently used sign-in passkeys first, so every active key is reachable; the approval pages read the first ten and the key the person chose in the full list.
- **The operator's part:** an operator adds the line of a sign-in passkey only after comparing its fingerprint with the person outside the platform.
  When the person removes that passkey from their account, an operator also removes its line from every device by hand, because the platform cannot do it.

**The dedicated approval passkey (2026-12-15):**

- A section "Deploy approval keys" in the person's settings registers a dedicated credential with one WebAuthn `create` ceremony: `pubKeyCredParams` only ES256 (`-7`), `userVerification: "required"`, `residentKey: "required"` and **no extensions**.
  Each credential gets a user handle of its own (not the account's); the hub's `user.name`/`displayName` names the purpose ("agent.dfx.swiss deploy approval"), and the browser may add the person's name and a name of the person's choice before it calls the authenticator.
  Before the ceremony opens, the person gives a fresh assertion of a sign-in passkey, as for a further sign-in passkey (04-crypto.md section 5.6), so a stolen session alone adds no approval passkey.
- The hub verifies the attestation as for sign-in passkeys and refuses another algorithm (`credential_invalid`), a missing user-verification flag (`user_verification_missing`) and any extension output (`credential_invalid`).
  It stores the credential as an approval passkey in a table of its own (below; the audit detail names the purpose `approval`): the sign-in refuses it (`credential_invalid`), and only the approval page offers it.
- **A person may register several approval passkeys** (Q6), for example one synced passkey and one hardware key, at most 20 active ones.
  The hub stores no name for a key (it knows no names); the authenticator keeps the name the browser gave it, and the section lists the keys by fingerprint and date.
- The hub keeps them in a table of their own, `approval_passkey`, never among the sign-in passkeys, so the sign-in and a fresh proof never know them (03-api.md section 4.1b).
- For each approval passkey the section shows the **allowed-signers line** `<principal> namespaces="dfx-deploy-prd" sk-ecdsa-sha2-nistp256@openssh.com <base64 key blob>`, the principal left for the operators to fill, and its **SHA-256 fingerprint**; the operators install a line by hand after comparing the fingerprint with the person outside the platform.
  **The platform never writes an allowed-signers list.**
- Retiring an approval passkey is possible at any time; the hub keeps it marked retired and never offers it again, and the section says that its line must also be removed from every device, because the platform cannot do it.

### 6. Requirements on the device (the gate of DFXServer/server)
The gate meets these already or gets them in its own repository; this decision only names them, so the platform's side and the device's side fit:

- **T1** verifies every signature with `ssh-keygen -Y verify` against its own allowed-signers list, owned by root and changed only by an operator; the list accepts `sk-ecdsa-sha2-nistp256@openssh.com` lines.
- **T2** for a `webauthn-sk-ecdsa-sha2-nistp256@openssh.com` signature reads the flags and the origin from the signature and requires user verification (`0x04`), the origin `https://agent.dfx.swiss` (`WEBAUTHN_ORIGIN`) and no `crossOrigin` true; this decides whether one signature is valid, not which keys count.
- **T3** dropped by the owner decision Q2 of 2026-12-12: there is no cap on passkey signatures.
- **T4** writes its signed status after every run into the mailbox (3.7); the status informs the person and decides nothing.
- **T5** fetches `main` itself, read-only from GitHub, and deploys only a commit on it that fits `base` and `rollback`.
- **T6** verifies in the namespace `dfx-deploy-prd` and accepts only requests whose `repository`, `environment`, `branch` and `target` are in its own mapping.
- **T7** deploys only when two valid signatures by **two distinct keys** of its list verify over exactly the request text; it counts the fingerprint `ssh-keygen -Y verify` prints for the verified key, never a file name, an entry or a principal; a key that signed twice counts once, two keys of one principal count twice, certificates never count.
- **T8** refuses an `issued` more than 5 minutes in the future, an expired `not-after`, a validity above 24 hours and a nonce it saw before.

### 7. Approval page and notification
- **The page** `/deploy/<target>/<request ID>` (web client, signed in; a person who does not read the workgroup gets `forbidden`) is laid out for a phone first (one column from 360 px).
  It opens the target, the proposal, the signatures and the newest status with the reader key.
  It shows a production warning; repository, environment, branch and target; the **full** commit and the base with the link to the GitHub compare `base...commit`; the artifact (for an image also the digest and the revision label the status names).
  Below them it shows issue time, expiry and nonce, the device's status (its time, the deployed commit, what it counted) and how many of the two signatures exist.
- It refuses to offer signing when the device's signature over the proposal does not verify, when the text fails the gate's parser, when the request expired, or when a newer proposal or a deployed status superseded it, each with its reason.
- **Counting on the page** follows T7 as far as the page can see it: it counts distinct fingerprints among the signatures that verify over the text; the number it shows is "signatures on the platform", and the device's status shows what the device counted against its list.
  A key that already signed this request is shown as such and not offered again; the page never counts it twice.
- **Signing**: the person picks one of their approval passkeys that has not signed this request, the page runs the ceremony of section 1 over exactly the shown text, verifies the result itself (P-256 with WebCrypto), seals it (3.4) and stores it with `POST .../signatures`.
  Until 2026-12-26 it then offered a second signature with another of the person's approval passkeys; since then the page lists the person's sign-in passkeys first and their dedicated ones after them, asks nobody to create a key, and says that the second signature comes from another person or from another key.
- **`agent-platform deploy pending`** lists the open requests of the targets the person reads: target label, repository, commit, expiry and the signatures on the platform.
  **`agent-platform deploy sign <request ID> --key <file>`** opens the proposal, checks it as the page does, shows the text and the compare link, asks for confirmation, signs locally with `ssh-keygen -Y sign -f <file> -n dfx-deploy-prd` and stores the sealed signature; it never sends the key anywhere.
- **Notification, an amendment of [ADR-076](076-situation-view-and-attention-categories.md).**
  An open request is the newest `proposal` of a target that is not retired, whose `not_after` has not passed and whose request ID no newer `status` names in `meta.deployed`.
  For every open request the hub keeps one attention record per person to ask, `needs_decision/approval` with the reference `deploy:<target>:<request ID>`, shown in the situation view and in "Waiting for me" like a task's record, with the link to the page.
  It is notified like every decision (`deploy.attention`, the same channels as `task.attention`: the web client, Telegram and mail), once per request and person.
  The record ends when the request is superseded by a newer proposal, expires (a hub job checks every minute) or is deployed, and when the target is retired or the person no longer reads the workgroup.

### 8. Audit
The hub writes audit items without any text or repository name:

- `deploy.target` `{target, wg, action: created|people_changed|retired, by}`;
- `deploy.entry` `{target, seq, kind, request, fingerprint?, by}`, where `by` is the person for a signature and `device` for the device's entries;
- `deploy.auth_refused` `{target, reason}` at most once per target and minute.

Never a request text, a signature, a status text, a label or a repository.

### 9. Steps
Each step is one pull request, small enough for one worker, with its tests:

1. **This rework** and the reference functions of section 3: `agent_hub.deploy.mailbox` (entry seal and open, the hub's checks, the device request text and its verification) and `agent_hub.deploy.sshsig` (SSHSIG parsing, Ed25519 verification and signing for the vectors).
   The vector cases `agent_hub.deploy.vectors` and tests cross-check every device signature with the system's `ssh-keygen -Y verify`.
2. **Signature format** (section 1): the passkey part of `agent_hub.deploy.sshsig` and `web/src/core/deploy/sshsig.ts`.
   Tests build a software-key assertion, wrap it, verify it with `ssh-keygen -Y verify` and count keys as `deploy_gate.py` does, and show that two keys of one person count two, the same key twice one.
   Both implementations build the recorded assertion `contracts/vectors/deploy/passkey.json` byte for byte.
   The section `deploy-mailbox` is registered and its generated vectors file written with step 5, which builds the device API on it.
3. **Approval passkeys** (section 5), in two pull requests: 3a the hub (table, ceremony, the routes of 03-api.md section 4.1b, contracts and tests), 3b the settings section of the web client with each key's allowed-signers line and fingerprint.
4. **Deploy targets** (section 4).
5. **Mailbox and device API** (section 3) with its hub migration, and the section `deploy-mailbox` with its generated vectors file `contracts/vectors/deploy-mailbox.json`.
6. **Approval page** (section 7), with an end-to-end test using the Chromium virtual authenticator, a phone-sized viewport included.
7. **`agent-platform deploy pending` and `deploy sign`**.
8. **Notification** (section 7).
9. **Audit, spec and guide**: 03-api.md, 04-crypto.md, the guide and `agent-parity.md`.

Left out on purpose: npm and docs targets, DEV and STG, requests created by sessions or by members, and any operation of a session for deploys; sessions and automation never sign.

### 10. Questions for the owner
- **Q1** A person's passkey as an approver next to the device keys?
  **Decided 2026-12-12: yes.**
- **Q2** Passkey approvals count as at most one of the required approvals?
  **Decided 2026-12-12: no**, in the owner's words „nein 2 keys, egal von wo, alle keys sind gleichberechtigt“; two platform passkeys alone may approve.
- **Q3** A delivery credential of the platform for a target?
  **Decided 2026-12-12: no**, in the owner's words „gerät holt selbst, A“; the platform gets no credential and no access to any target.
- **Q4** Where do requests live?
  **Decided 2026-12-12: in the hub, approved there**, not in a Git repository; the device fetches everything itself, and a request is valid for at most 24 hours.
- **Q5** Which rule and which environments?
  **Decided 2026-12-15:** exactly „2 Schlüssel, die whitelistet sind“, no rule about person, device, key type or origin; DEV and STG roll out on merge without approval, the gate is for production only.
- **Q6** Several approval passkeys per person?
  **Decided 2026-12-15: yes**; one person may give both signatures with two different keys.

## Consequences
- A person approves a production deploy from any browser where an approval passkey is available, a phone included, without a terminal, an SSH key or a bastion; the rollout follows once the device holds two signatures of its list.
- The platform holds no credential of any target and has no way in; it stores sealed entries the device fetches.
  A compromised hub can withhold, replay or invent entries, never forge a signature the device accepts.
- For honestly enrolled keys the platform can carry and show signatures but not make them; a compromised platform can trick a person into one signature per gesture, or, by substituting a key at enrollment, sign under that person's principal.
  **A compromised platform holding two listed keys approves alone**; only a device that lists at most one key enrolled through the platform excludes it, which is the team's choice.
- A person with two listed keys approves a deploy alone, as the owner decided.
- Since 2026-12-26 a person needs no further passkey to approve; in return a compromised platform can turn an ordinary sign-in with a listed passkey into an approval (section 2).
- The hub learns from metadata and the audit that a target exists, when a proposal, a signature or a status arrived, the request IDs, the key fingerprints and which request was deployed; never the repository, the target string, the commit or a text.
- The device side - the gate, its installer, the proposals, the hub client and the hooks - is built outside this repository.

## Alternatives considered
- **A Git repository as mailbox (the version merged in #849, #1004, #1015):** rejected by the owner on 2026-12-12 (Q4); the platform would have needed the owner's GitHub identity to write it, and approvals would leave the hub.
- **Push delivery with a platform credential:** rejected by the owner on 2026-12-12 (Q3).
- **At most one passkey approval per deploy, two distinct principals:** rejected by the owner on 2026-12-12 and 2026-12-15 (Q2, Q5).
- **An envelope signature on every entry:** it would add nothing, because every body carries the signature a reader relies on, and the hub can seal to public keys anyway.
- **Device requests signed with a raw Ed25519 signature:** the gate then needs a crypto library for signing; `ssh-keygen -Y sign` in a namespace of its own needs nothing new on the device.
- **The device's requests and status as plaintext at the hub:** the hub would learn repositories, commits and approvers' keys per request; sealing to the reader key keeps them inside the workgroup.
- **An SSH approval key sealed under the passkey's PRF, or an approval key in the central executor:** the key would exist where the platform can take it.
- **Using the sign-in passkey:** rejected until 2026-12-26, because every sign-in is then a gesture of the key that approves; since then it is the decision, with the residual of section 2 accepted.
- **A copy of the sign-in passkey in `approval_passkey` (2026-12-26):** two rows of one credential would have to be removed together, and the rule that a credential is in one table only would be lost.

## Deviation from DESIGN.md
None.
