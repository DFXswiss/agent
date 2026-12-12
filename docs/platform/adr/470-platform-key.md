# ADR-470: A platform key gives every platform device the credentials of every person, the hub stays blind

Status: Accepted (2026-12-02; rule E-50 of the owner, way A chosen by the implementation and reported to the owner)
Superseded in part by [ADR-538](538-a-runner-is-only-hardware.md) (2026-12-03, rule E-62): §2 and §3: from step P5 new secrets go to a second key family, the central platform key, wrapped only for central executors (ADR-538 §5); its epoch, usable and sealing rules are those of §2 and §3 unchanged, and from P5 nobody seals a `CK` for an epoch of this platform key.
Runner devices keep this platform key for reading until the strip (P6); from P6 on only devices named in a central certificate are recipients of its wraps.

- [KONZEPT](../KONZEPT.md): [E-50](../KONZEPT.md#e-50), [E-31](../KONZEPT.md#e-31), [§1](../KONZEPT.md#k-1), [§5](../KONZEPT.md#k-5), [Idee 30](../KONZEPT.md#k-idee-30)
- Deviates from DESIGN.md: no
- Summary: A key of the whole platform, `PK_e`, is derived by the operator CLI from the platform root seed per epoch, certified by the root and wrapped for every certified platform device; it is renewed after every decertification.
  Every user's credential key `CK` is additionally sealed for the platform key, by any platform device that holds it (and, in a later step, by the person's own browser or agent tool).
  Every platform device can then open the credentials of every person at once - also of members admitted with `admit` - without anybody acting per device; devices of an organization never get the platform key.
  Supersedes ADR-060 decision 3 for platform devices and the per-device delivery of `CK` of 04-crypto.md §5.2a/§6.3 W2 for platform devices.

Supersedes in part: [ADR-060](060-direct-admission-of-existing-accounts.md) decision 3 ("no consent, no credentials")
for **platform devices**; it stays for devices of organizations.

## Context

- Rule E-50 (2026-12-02): everything a session needs is stored centrally on agent.dfx.swiss and is usable on every
  device of the platform without a step per device.
  Encryption stays (idea 30), but must not cost a step per device.
- On 2026-12-02 a second platform device served the organization DFX.
  The GitHub operations of the tasks of two people
  admitted with `admit` waited for hours on it: the device held no `CK` of theirs and the hub refused it their records
  (`identity_list_failed`, `github_not_connected` after the hold), because
  - a device receives `CK` only when a holder wraps it for that device on a later sync (04-crypto.md §5.2a, §6.3 W2),
    and only for devices assigned to a workgroup in which the person is an explicit member;
  - and never in an organization the person entered by `admit` (ADR-060 decision 3: no consent, no credentials).
- The operator's own secrets (token files of the operator subscriptions, the operator GitHub token, the model-access
  keys) are files that were copied by hand from device to device ([KONZEPT part D](../KONZEPT.md#d-offen)).
  They need the same shared key (a
  later step of this decision, section 6).
- The platform devices are run by DFX, certified by the operator with the platform root (04-crypto.md §4.8, §5.9).
  The persons using the platform already trust every platform device that runs their task with the plaintext of the
  task, the credentials it uses and the model login (§9 "compromised runner device").
  Devices of an organization are a
  customer's own hardware and stay outside.

## Decision

1. **The platform key.**
   `PK_e` (32 bytes, epoch e ≥ 1) is derived by the operator CLI from the root seed it already
   keeps offline: `PK_e = HKDF(root_seed, info = P‖"platform-key\0"‖ascii(e))`.
   The operator keeps nothing else, and a
   decertified device that held every earlier epoch cannot compute the next one.
   The X25519 key of the epoch is
   `HKDF(PK_e, info = P‖"platform-kem")`.
   Its public half is published in a **certificate**
   `{cert: {epoch, kem, seq, v: 1}, sig}` signed by the root under `P‖"platform-key-cert\0"`; `seq` is the head of the
   platform log the root saw.
   Not a new platform-log entry type: an older runner or browser verifies the whole
   platform log and would stop at an unknown type (ADR-060 §7), so the certificate is an object of its own that only
   the new code reads.
2. **Who holds it.**
   The epoch is one more than the number of device decertifications in the operator's **verified**
   platform log - never taken from the hub's list, so a hub that hides certificates can never get an epoch a
   decertified device held certified again under a later `seq`.
   `agent-hub platform key` certifies that epoch when the
   hub does not list it (the hub takes any epoch above its stored ones) and wraps it (HPKE, `P‖"platform-wrap\0"`,
   signed by the root) for every device the verified platform log certifies now - the device keys come from that log,
   never from the hub.
   `certify-pending` and `decertify` run it by themselves.
   Every platform device
   that holds an epoch also wraps it for the certified platform devices the hub lists as missing (the key again from
   its own verified log).
   A recipient takes a wrap only from the root or a device its verified log certifies now and
   only when the opened key's public half equals the certificate's `kem` (key confirmation): nobody but the root can
   give a device a key of its choice.
   Devices of an organization are never recipients (the hub refuses, the runner of
   an organization device never asks).
3. **`CK` for the platform key.**
   A user's `CK_c` sealed by HPKE to the `kem` of epoch p
   (`P‖"platform-cred\0"`, bound to user, `c` and `p`), signed by its wrapper.
   The only wrapper the readers accept is
   a platform device the verified platform log certifies now.
   A user's key from a membership log is no wrapper: the
   key one organization's log names counts only inside that organization, while a sealed `CK` reaches every platform
   device.
   Only a row of such a device counts as sealed; the hub replaces a row whose wrapper is no active platform
   device any more.
   Every platform device seals every `CK` it holds from its own source (a wrap or a package, from any
   organization; never one it took through the platform key, so every sealed row's wrapper holds the key itself) for the
   newest **usable**
   epoch (the verified log reaches the certificate's `seq`, has no device decertification after it, and the epoch is one
   more than the device decertifications of the log) - automatically, on its reconcile run, without anybody's step.
   Every platform device reads the sealed `CK` of every user and stores it like a wrapped one, together with its
   wrapper and the wrapper's certification; once its verified log no longer holds that certification valid (a
   decertification, also one followed by a new certification of the same device, ADR-471) it drops the key and never
   seals it again, and takes the user's `CK` again from a certified device's row.
   The simplest secure way to reach the users whose `CK` no platform device holds yet (for example a person
   admitted with `admit` whose own organizations have no platform device): the person's own browser seals it on the
   next unlock and the agent tool on its next start, as the user (section 6, next step); the readers then take the
   user's key from the identity anchor of the platform log (`user_certify` or the invitation proof of ADR-060), never
   from a membership log.
   Nothing changes for org devices: their `CK` arrives as before (W2) and only with consent.
4. **The hub stays blind.**
   It stores the certificates, the wraps and the signatures (`hub.platform_key`,
   `hub.platform_key_wrap`, `hub.platform_cred_wrap`, migration `0071_platform_key`) and checks signatures with public
   keys; it never holds `PK` or `CK` (04-crypto.md §7 gains the rows' metadata: epochs, devices, users, wrappers).
   An
   active platform device may **read** the records of every user it shares an organization with - with ADR-471 every
   organization with platform access - (`GET /v1/device/credentials`, the GitHub identities and subscription reads of
   a device), and gets such a user's change notices once that user's `CK` is sealed for the platform key; writes,
   device requests and the devices a user may address stay with the eligibility of §4.10.
   A
   runner accepts a record authored by a platform device its verified platform log certifies now (records of a user,
   never of an organization).
5. **Revocation.**
   `decertify` ends the device at the hub at once (as before) and creates the next epoch without it;
   no new secret is sealed for an epoch a decertified device held (the usable rule of section 3).
   What the device read
   or could open before stays read - as for every decertified device.
   Stated plainly: a decertification rotates **no**
   user's `CK`.
   A person's browser rotates `CK` only when a device it knows as a holder leaves (§5.10), and a `CK` that
   reached a platform device through the platform key is not among them; the decertified device therefore keeps every
   `CK` epoch it held, of every user, and only the hub's refusal stands between it and the records until each user's
   next rotation (a rotation of the affected users after a decertification is a later step).
6. **Steps.** (a) this decision with the platform key, the sealing of `CK` by platform devices and the reads of
   platform devices (first pull request); (b) the browser and the agent tool seal the person's `CK` for the platform
   key (`PUT /v1/me/platform-cred-wraps`); (c) the operator's secrets become records under the platform key, taken over
   once from the files of a device; (d) a device that lacks a key says so at the task with the reason instead of
   holding an operation silently.

## Why this is acceptable against ADR-060 and the threat model

- ADR-060 decision 3 protects a person admitted without consent against **an unknown admin's devices**: devices of an
  organization are hardware of its admins.
  Platform devices are not: DFX runs them, the operator certifies them with
  the root, and the hub cannot add one (the certification is root-signed and every reader verifies it).
  The admitted
  person's credentials therefore go to no device that the admitting admin controls; ADR-060 stays in force for every
  device of an organization (`cred_readers`, W2, `org_member.consented` unchanged).
- Threat table (04-crypto.md §9):
  - *Passive hub / database theft*: only ciphertext and public keys are added; `PK` and `CK` never reach the hub.
  - *Active hub*: it cannot certify an epoch (root signature), cannot give a device a key of its choice (key
    confirmation against the certificate), cannot add a recipient (device keys from the verified platform log), and
    cannot inject a `CK` (the only wrappers are certified platform devices, their keys from the verified platform log,
    signatures checked by the readers).
    It
    can withhold certificates or wraps (denial) and serve an older certificate list; withholding a newer epoch after a
    decertification does not let new secrets reach the decertified device, because a usable epoch needs a log with no
    decertification after its `seq`, and hiding the certificates from the operator cannot get an old epoch certified
    again, because the operator takes the epoch from the decertifications of its verified log and the readers check the
    same (a hub that also withholds the decertification from the readers is the residual risk of §9 for decertified
    devices).
  - *Compromised platform device*: before, it held the credentials of the persons of the organizations assigned to it;
    now it can open the credentials of **every** person of the platform, as long as it is certified.
    That is the price
    of E-50 and is stated here plainly.
    Mitigation: decertification (ends hub access at once, next epoch without the
    device), the hardening of the platform devices, and that org devices never hold the platform key.
    A decertified
    device keeps the `CK` epochs it held (section 5).
    A certified device that seals a wrong `CK` first can block that
    user's slot on the platform devices until it is decertified - then the hub replaces its row and every platform
    device drops the `CK` it took from it and never seals it again - or the user rotates `CK`; there is no commitment to
    `CK` that would let a reader detect it earlier.
  - *Compromised operator root*: unchanged in kind - it could already certify a rogue device; it can now also derive
    every `PK_e`.
    The root stays offline.

## Rollout on running devices

Hub first (new tables, nothing existing changes; an older runner never calls the new routes), then
`agent-hub platform key` once by the operator (the epoch the log calls for, for every certified device), then the
runners.
A runner that holds `CK` of persons seals them for the platform key on its first run; every other platform
device opens them on its next run.
Existing wraps, records and epochs are untouched.
Way back: an older runner ignores
the platform key; emptying the three tables removes it completely.

The first release of this decision numbered epochs `newest + 1`; the epoch rule of section 2 (one more than the device
decertifications of the log) came with the next one.
An epoch certified under the first rule while the log already held
decertifications is not usable for the runners of the next release, so they seal nothing new for it: after that release
the operator runs `agent-hub platform key` once, which certifies the epoch the log calls for (the hub accepts the gap)
and wraps it for every certified device.
Until then nothing that was sealed is lost; only new sealing waits.

## Consequences

- Contracts: four endpoints (03-api.md §4.16), shared rows in `api/objects.json`, audit actions `platform_key.put`,
  `platform_key.wraps` and two read resources (`contracts/changes/ADR-470.md`).
- Migrations `0071_platform_key` (hub), `0063_platform_key` (runner: scope `platform`, source `platform`) and
  `0065_scope_key_wrapper` (runner: the wrapper of a `CK` taken through the platform key).
- Specs: 04-crypto.md §2, §3, §4.15, §6.3, §7, §9; 05-runner.md; 11-agent-access.md; [KONZEPT part D](../KONZEPT.md#d-offen).
