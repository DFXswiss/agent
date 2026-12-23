# ADR-2240: A macOS VM as a further VM kind, for iOS release builds on any runner device

Status: Proposed (2026-12-23).
A concept only: nothing is built and no rule changes until the owner takes the decisions of section "Decisions the owner must take".

- [KONZEPT](../KONZEPT.md): [E-78](../KONZEPT.md#e-78), [E-92](../KONZEPT.md#e-92), [E-96](../KONZEPT.md#e-96), [E-84](../KONZEPT.md#e-84), [E-97](../KONZEPT.md#e-97), [E-86](../KONZEPT.md#e-86), [E-88](../KONZEPT.md#e-88), [E-62](../KONZEPT.md#e-62), [E-76](../KONZEPT.md#e-76), [E-89](../KONZEPT.md#e-89), [E-34](../KONZEPT.md#e-34), [E-93](../KONZEPT.md#e-93)
- Deviates from DESIGN.md: no
- Summary: A release tag of an allowed app repository becomes an order "iOS build" at the hub, which places it on any runner device with room; the launcher starts a macOS VM from one central image with Xcode, and the VM builds, signs, uploads to TestFlight and is deleted.
  The VM receives the signing secrets for this one order only; their private keys stay in its memory, never on the device's disk or in the image; no device is prepared for iOS and none has a role; pull request code never runs in such a VM; a failed device only means the hub orders the same build on another one.
  Delivering the signing key into the VM contradicts [E-78](../KONZEPT.md#e-78) point 5 and [ADR-538](538-a-runner-is-only-hardware.md) section 4c, so it is built only after the owner's change of E-78 point 5 in [KONZEPT](../KONZEPT.md#e-78) (E-78 point 8) and the amendment of ADR-538 section 4c (D-2240-2); no ADR text grants an exception.
  Where the secrets are kept is open in D-2240-2; E-92 and E-93 point 10 point to the per-device secrets socket of the central executor's own device, the socket ADR-538 section 4c point 11 uses for the external image rules, not to a central record.
  The ADR answers the technical, licence and resource questions from sources and lists what only the owner decides, above all that rule change and the conflict with E-96 if Lima cannot run macOS guests unattended.

(Numbered after its pull request, `adr/README.md`.)

## The owner's words of 2026-12-23

The owner's words, binding, said about a proposal of one Mac dedicated to iOS builds:

- „das verstösst gegen das agent prinzip, auf agent hosten die runner nur vm, jeder runner muss mit jedem runner austauschbar sein“

And as the order for this document:

- „das kontept bitte als konzept im agent repo dokumentieren“

The owner has also ruled out Intel Macs for these builds.

Meaning for this concept:

1. An iOS build runs in a VM like every other work of a runner device, never on the macOS of a device and never on a Mac kept for it.
2. Every runner device can take an iOS build; none is prepared, configured or named for it ([E-78](../KONZEPT.md#e-78) points 1, 4 and 6, [E-92](../KONZEPT.md#e-92)).
3. Only Apple silicon devices take part; both device classes of the platform are Apple silicon already: class M6 with chips M6, the class sold, and class M5 with chips M5, the operator's own devices ([E-84](../KONZEPT.md#e-84) point 11, `contracts/vm/packages.json`).

## Context

- GitHub's hosted Apple silicon macOS runners are short.
  Two iOS release jobs of DFXswiss/btc-wallet (`runs-on: macos-26`) were cancelled after about 15 minutes without ever getting a runner: run 44148068260 of 2026-11-17 and run 51316287943, attempt 1, of 2026-12-23, with the annotation "The job was not acquired by Runner of type hosted even after multiple attempts" (the run numbers and the annotation as given by the task that ordered this concept).
- The same failure is reported by many projects since 2026-11-02 in GitHub's community discussion 211885 ("macos-latest ARM64 jobs cancelled with zero steps after hosted-runner acquisition failures", found through a search on 2026-12-23); no source read names an end of the shortage.
- DFX wants to build its iOS apps on its own runner devices.
- What exists:
  - [spec 16 section 8](../spec/16-ci-runners.md#8-macos-ci-profile) researched macOS VMs for CI on 2026-11-25 (licence 8.1, tools 8.2, technique 8.3, the licence limit counter 8.4, the recommendation 8.6, not decided, D-19) and [section 9](../spec/16-ci-runners.md#9-security) the security of CI VMs.
  - [Spec 16 section 13](../spec/16-ci-runners.md#13-open-decisions) (read 2026-12-23) records the owner's change of D-2 of 2026-11-30, which moved all CI to agent.dfx.swiss and away from GitHub Actions.
    Its text reads: "CI runs entirely on agent.dfx.swiss: no GitHub Actions workflow runs any more, neither self-hosted nor GitHub-hosted.
    GitHub is only the place of the code and of the pull requests."
    For D-2 itself it records "no scale set, no runner registration, no JIT configuration", and the platform starts its own check runs as `test.run` on a new pull request head.
    So section 13 excludes GitHub-hosted workflows in its own words, not only self-hosted runners.
  - Spec 16 section 18.2 (read 2026-12-23): the release pull request `develop` → `main` that the platform opens by itself "replaces the release workflows the repositories ran on GitHub Actions before D-2 (e)".
  - Spec 16 section 18.8 (read 2026-12-23), on the image builds of product repositories: "GitHub Actions stays off (D-2 (e))".
  - Spec 16 section 9.1 (read 2026-12-23) names DFX's "no hosted" rule, there for fork pull requests of the private product repository on GitHub-hosted runners, which it leaves to D-6.
  - So the spec applies D-2 (e) to the release workflows of the repositories it configures and to product repositories.
    Open is only whether this also covers the iOS release workflow DFXswiss/btc-wallet still runs on GitHub-hosted runners, so that it is already a deviation; the owner confirms that in D-2240-4.
  - The dedicated Mac of `mac.request` ([ADR-325](325-dedicated-mac.md), [ADR-1106](1106-whole-mac-mini-booked-24-hours-per-workgroup.md), [E-86](../KONZEPT.md#e-86), [spec 17](../spec/17-dedicated-mac.md), [runbook](../runbooks/dedicated-mac.md)) is a whole Mac mini of a separate stock, booked for at least 24 hours.
  - [ADR-2020](2020-a-runner-device-runs-only-a-minimal-vm-launcher-on-macos.md) and [E-96](../KONZEPT.md#e-96): on the macOS of a runner device runs only the launcher, which starts, stops and deletes Lima VMs for the hub.
  - [ADR-538](538-a-runner-is-only-hardware.md) section 4c: a build VM the hub orders receives no credential; the central executor fetches the code and pushes the image, and statuses are coordination that goes to the hub (point 5).
  - [E-78](../KONZEPT.md#e-78) point 5 keeps all private keys and the whole key management central on the hub, never on a runner device, and point 8 says only the owner changes the rule; no task order, ADR, runbook or review grants an exception.
    REVIEW.md makes a private key placed on a runner device a blocking defect, except a key created inside a VM that ends with it; the app's signing key is not created in the VM.

## Decision (proposed)

1. **A release tag becomes an order.**
   A tag of an allowed app repository that matches the repository's release pattern becomes one order "iOS build" at the hub, recorded with the repository, the tag, its commit, the version and the build number (point 5).
   The hub learns of the tag from the webhook delivery it stores anyway ([E-94](../KONZEPT.md#e-94), [ADR-1937](1937-the-hub-takes-every-github-webhook-event-and-stores-every-delivery.md), [ADR-2032](2032-webhook-deliveries-replace-github-reads.md)), never by reading GitHub outside the central synchronization ([E-93](../KONZEPT.md#e-93)).
   A delivery can be missing: GitHub sends no event for a tag pushed together with more than two others (ADR-2032 section 5), and the release order never uses the direct read of an operation that ADR-2032 leaves open as O-8.
   - **Requirement on the app repositories.**
     A release tag is pushed alone, one tag per push; this is a condition of the release list (section "Security"), stated in each listed repository's release instructions.
   - **The synchronizer's reconciliation.**
     The central synchronization also compares the release tags of every repository on the release list in its periodic anchor reconciliation (ADR-2032 section 7), which today compares branches and pull requests, not tags; adding tags there is part of MV-04.
     A release tag the reconciliation finds without a stored delivery becomes an order like a delivered one, and the missing delivery is recorded and shown.
   - **The tag's commit is pinned.**
     The order pins the commit the tag names when the order is created, also for a tag the reconciliation found; a tag that later names another commit stops the order for a person (section "Security").
2. **Any device with room.**
   The hub places the order on any runner device with free capacity, by the same placement as every VM ([E-71](../KONZEPT.md#e-71), [ADR-1774](1774-every-vm-is-self-contained-and-placed-independently.md), D-2020-15), plus the licence counter of point 7.
   No device is prepared for iOS and none has a role ([E-78](../KONZEPT.md#e-78), [E-92](../KONZEPT.md#e-92), ADR-1774).
3. **The launcher starts a macOS VM like any VM.**
   The launcher ([E-96](../KONZEPT.md#e-96), ADR-2020 section 3) starts a macOS VM from one central image with Xcode, named by its address and SHA-256, with a size of the class table ([E-84](../KONZEPT.md#e-84)).
   Nothing else is added to the macOS of the host: no Xcode, no keychain, no account, no certificate, no cache.
4. **The VM builds, signs, uploads to TestFlight and is deleted.**
   The central executor fetches the tag's commit as an archive (ADR-538 section 4c) and hands it to the VM; the VM builds the app with Xcode, signs it with Apple's own tools, uploads it to TestFlight and is deleted with everything in it.
   The VM receives the signing secrets for this one order only, from the place D-2240-2 decides (section "Security"); their private keys and other confidential parts are never stored on the device's disk, in the image or in GitHub.
   The delivery:
   - **Per-order release.**
     The hub orders the release of the repository's signing secrets to exactly this order and this VM, and only after the VM signed in with its own key created at its first boot (D-2020-9); a second VM, a repeated attempt or another order gets its own release, and every release is audited with its order.
   - **Directly into the VM.**
     The central executor sends them over the guest's own connection to the hub (D-2020-7), end to end encrypted to a key the VM created for this order; the launcher and the host see ciphertext only, as for the relay of D-2020-13.
   - **Confidential material never on a disk.**
     The confidential material is the signing private key (with its certificate as a `.p12` while it is imported), the App Store Connect API private key and the password of the temporary keychain.
     The guest keeps it only on a RAM disk of its own: the private key in a temporary keychain on that RAM disk, the `.p12` and the API key as files on it, and every intermediate or output path that holds the unencrypted key or the `.p12` on it as well.
     None of it is written to the VM's disk, which lies on the device's disk.
   - **Public signing material.**
     The provisioning profile and the certificates are public signing material: the signed app carries its profile as `embedded.mobileprovision`, and every profile holds the certificates of the developers who may sign under it (`DeveloperCertificates`; Apple, TN3125, read 2026-12-23).
     So they are part of the archive, the exported `.ipa` and the uploaded build, and the no-disk rule above does not cover them.
   - **As late as possible.**
     The release follows the build step, so the secrets are present only for signing, export and upload; the build scripts of the tagged commit run before them (section "Security" names what remains).
   - **Gone with the VM.**
     After the upload the guest deletes the keychain and the RAM disk, and the hub orders the VM's deletion; a VM that fails takes them with it, and its disk never held the confidential material.
   - **The rule change it needs.**
     This delivery puts a private key into a VM on a runner device, which [E-78](../KONZEPT.md#e-78) point 5 forbids and [ADR-538](538-a-runner-is-only-hardware.md) section 4c excludes for a build VM the hub orders.
     It is built only after the owner's change of E-78 point 5 in [KONZEPT](../KONZEPT.md#e-78) (E-78 point 8) and the amendment of ADR-538 section 4c, never as an exception of an ADR text, the same standard D-2240-1 applies to E-96.
     That change, and the alternative of signing at the central executor that needs none, are D-2240-2.
5. **A failed device repeats the build; a confirmed upload is never repeated.**
   The hub fixes the version and the build number of the order before the first attempt and never changes them for that order.
   If the device or the VM fails, the hub orders the same build again on another device ([E-78](../KONZEPT.md#e-78) point 6, [E-92](../KONZEPT.md#e-92) point 4).
   Before every attempt after the first, and before the VM of any attempt uploads, the state of the build in App Store Connect is read by bundle ID, version and build number: by the central executor before a repeated attempt is ordered, by the VM right before its upload.
   Before a VM may transmit, the hub records that attempt's authorization to upload, with the identity of its archive (its SHA-256 and the UUIDs of its binaries); every authorized attempt counts as one that may have transmitted.
   Checking the earlier attempts and recording the new authorization are one atomic step per order: the hub authorizes an attempt only while every other, previously authorized attempt of the same order has a confirmed terminal failure, so the first authorized attempt transmits and a competing attempt cannot.
   After the upload the order records the identifiers App Store Connect returns for the delivery (Q-open 7 settles which); a response that is lost, for example because the device died, leaves the attempt unresolved.
   An attempt is resolved only by a terminal state of its own delivery, Complete or Failed of Apple's build upload statuses, or by a person's audited confirmation after the bound of the case Unknown; Processing is not terminal (Q6).
   A build with the same bundle ID, version and build number is no proof by itself that this order uploaded it.
   Below, a build is a delivery with that triple that is Processing or Complete; a Failed delivery of an authorized attempt of this order is that attempt's terminal failure, not a build.
   The cases are checked in this order, and the first that holds applies, so exactly one applies:
   - **This order's build.**
     A build exists, is Complete, and matches an authorized attempt of this order by its delivery identifier or its archive identity: the order is done; no further attempt and no second upload.
     Only Complete finishes the order successfully.
   - **Another build.**
     A build exists but matches no authorized attempt, or the match cannot be shown, or the upload was refused as a duplicate (ITMS-90189, "Redundant Binary Upload"): the hub stops the order for reconciliation by a person and uploads nothing.
   - **Unknown.**
     The read failed, or an authorized attempt has no terminal state yet: its response was lost, its delivery is not visible yet, or its matching build is still Processing.
     The order stays pending without another upload: the hub waits and reads again and never takes this as absence, because a build is processed before it appears in App Store Connect and Processing can still end in Failed (Q6).
     A matching build that turns from Processing to Complete moves the order to the first case; one that turns to Failed resolves its attempt as failed.
     An unresolved later attempt takes precedence over an earlier failure: a Failed first attempt never frees an upload while a later one is unresolved.
     The wait is bounded: when an authorized attempt shows no visible delivery, its build stays Processing, or the reads keep failing for longer than a stated limit, the hub stops the order for a person and still uploads nothing.
     The limit is the one Q-open 7 measures, and never less than the 24 hours after which Apple calls a build still Processing a possible issue (Q6).
     Only that person, by an audited confirmation, may mark such an attempt as not transmitted or as failed; that confirmation counts as the attempt's terminal failure for the case Free to upload.
     A device that died after the authorization and before Apple registered any delivery thus ends in this stop, never in an endless wait and never in an automatic upload.
   - **Free to upload.**
     The read succeeded, and every authorized attempt of this order has a confirmed terminal failure (Failed, or a person's confirmation after the bound), or there is none: the hub authorizes the next attempt, which uploads with the same number, which App Store Connect allows after a failed upload (Q6).
   The hub never raises the number by itself.
   The attempts of an order are bounded too: after a stated number of failed attempts, set with MV-04, the hub stops the order for a person instead of authorizing another one.
   Every stop for a person ends only by that person's audited act: the order is ended, or the attempt in question is confirmed and the order goes on in the case that then applies.
6. **Only a release tag of an allowed repository reaches a release build.**
   App repositories may be public; code of a pull request, of a fork or of any branch never runs in a VM of a release order, and a release order never runs code that is not the tagged commit (section "Security").
7. **At most two macOS VMs per device.**
   The admission of a device counts every macOS VM, the image builds included, and admits no third (spec 16 section 8.4; Q2).
8. **The dedicated Mac stays as it is.**
   This concept complements `mac.request` and replaces nothing of it; `mac.request` is the interim way for an urgent release build (section "Relation to mac.request"), not used before the owner decided where its signing secrets come from (D-2240-2).

## How a GitHub workflow uses it

The ways compared:

- **A. A just-in-time GitHub runner inside the VM.**
  The workflow names a self-hosted label (`runs-on: [self-hosted, macos]`); the platform creates a single-use runner configuration (`generate-jitconfig`, [GH-REST] of spec 16) and starts it in a fresh macOS VM.
  - Against it: it contradicts D-2 as changed on 2026-11-30 directly, because spec 16 section 13 records "no runner registration, no JIT configuration" for the self-hosted jobs of the DFX organisations (section "Context").
  - Against it: every workflow of the repository can ask for the label, also one of a pull request from the same repository, and on a public repository GitHub itself advises against self-hosted runners ([GH-SECURE] of spec 16 section 9.1).
  - Against it: the signing secrets would sit in GitHub's repository secrets and reach the VM through the workflow, and the platform would have to learn of queued jobs from GitHub.
  - For it: the workflow stays as it is, with GitHub's log view.
- **B. A tag order at the hub, no workflow at all (recommended).**
  The hub reads the tag from the stored webhook delivery or from the synchronizer's reconciliation (Decision point 1), runs the order of section "Decision" and reports the result as a commit status at the tag's commit.
  The hub writes that status from its own process through the one App "DFX Agent" and the scoped credential provider of [ADR-1759](1759-one-github-app-for-dfx-agent.md), under the role `coordinator`, with `status.hub` or a new narrow release-status operation of that role (D-2240-4).
  That hub writer is a central writing service in the sense of [E-93](../KONZEPT.md#e-93) point 7; statuses are coordination and go to the hub ([ADR-538](538-a-runner-is-only-hardware.md) section 4c point 5, ADR-1316 P11a).
  The central executor of ADR-538 holds no token of the provider, which is the only holder of the hub's key (ADR-1759 sections 2 and 5); it keeps the code archive, the release of the secrets and the reads of App Store Connect.
  No second App is created, and no check is written, because only the role `approval` writes checks (ADR-1759 section 3).
  - For it: no GitHub runner, no label to hijack, no queue to poll, no secret in GitHub and no path by which a pull request reaches a VM that receives the secrets.
  - For it: it uses no GitHub Actions workflow, so it holds under D-2 as changed and its D-2 (e), and it fits [E-34](../KONZEPT.md#e-34) (every self-hosted run through agent.dfx.swiss), E-93 (only the central synchronization reads GitHub) and [E-88](../KONZEPT.md#e-88) (the hub coordinates).
  - Against it: the release job leaves the repository's workflow file; its log is served by the Agent API instead of GitHub; the repository needs the installation of "DFX Agent", its webhook and an operation that writes the release status (Q-open 9).
  - Against it: the existing operation `status.hub` writes only the status `agent/hub` (ADR-1759 section 3); if it does not cover a release status, a distinct, narrow release-status operation of the role `coordinator` is needed, for the owner and the reviewers to decide (D-2240-4).
- **C. A workflow that asks the hub.**
  A GitHub-hosted workflow on the tag (or a `workflow_dispatch`) calls the Agent API to order the build and waits for it.
  - Against it: a token of the hub in GitHub's secrets and a hosted runner that waits; it adds nothing that B lacks.
  - Against D-2: it runs a GitHub Actions workflow, which spec 16 section 13 excludes ("neither self-hosted nor GitHub-hosted") and sections 18.2 and 18.8 exclude as D-2 (e) for the repositories they name (section "Context").
- **D. Keep GitHub-hosted runners and retry.**
  - For it: nothing to build; it is what DFXswiss/btc-wallet runs today.
  - Against it: the failure of the context is GitHub's capacity, which a retry does not create.
  - Against D-2: it keeps a GitHub Actions workflow on GitHub-hosted runners, which D-2 (e) excludes as for C; whether the existing workflow of DFXswiss/btc-wallet is already a deviation is the owner's confirmation in D-2240-4.

Recommendation: B.
Reasons: it is the only way in which no code but the tagged commit can reach a VM that receives the signing secrets, and the secrets are never held by GitHub; it adds no GitHub read, no runner registration and no GitHub Actions workflow, so it holds under D-2 as changed on 2026-11-30 and its D-2 (e) whatever the owner confirms in D-2240-4; and it needs nothing on a device beyond a VM.

## Answers from sources

Each answer names its source and the date it was read.
Facts taken from spec 16 name its source key; spec 16 says it retrieved its sources on 2026-11-25, and it was read from this repository on 2026-12-23.
Assumptions are marked as such.

### Q1 Can Lima run macOS guests unattended, with Xcode?

- **Since when and how mature.**
  "Running macOS guests is experimentally supported since Lima v2.1"; requirement "Lima >= 2.1, macOS (same or newer than the guest OS), ARM" (lima-vm.io, macOS guests page, last modified 2026-12-14, read 2026-12-23).
  The newest release is v2.3.1 of 2026-12-07 (Lima releases page, read 2026-12-23).
- **First-login screens.**
  `osOpts.Darwin.suppressFirstLoginSetup` skips the Setup Assistant from Lima 2.3 (same page; release notes of v2.3.0, 2026-11-06).
- **Without a display window (issue 4614).**
  Closed as completed by pull request 5987, which adds `video.display: headless`; the documentation requires Lima 2.4 for it, a release that does not exist on 2026-12-23 (issue 4614 and the releases page, read 2026-12-23).
  The same page says macOS 15 and macOS 26.6.2 guests need the display device (without it "the installer fails and an installed guest does not answer SSH"), while a macOS 27.2.1 guest works with or without it.
  A comment in issue 4614 says that with the display a guest can only be created from a local desktop session, not over SSH; whether a VM with `headless` starts from a LaunchDaemon without any login session, as the launcher is (ADR-2020 L1, L7), is **open** (Q-open 1).
- **Provisioning (issue 5516).**
  Open on 2026-12-23: Lima prepares a macOS guest by patching its disk; the use of `VZMacGuestProvisioningOptions` for macOS 27 guests is worked on in a contributor's branch, not released (issue 5516, read 2026-12-23).
  How the launcher's boot data (ADR-2020 section 3 point 1, cloud-init user data for Linux guests) reach a macOS guest is **open** (Q-open 2).
- **Other limits.**
  No automatic port forwarding, no custom CA certificates, password-less `sudo` disabled except for shutdown, a random password in the guest (macOS guests page, read 2026-12-23).
  Lima's macOS guest agent is removed by the own-device package ([HOT-20](../decisions/HOT-20.md), spec 16 section 8.3); a device with macOS VMs needs a Lima build that keeps it.
- **Login keychain.**
  [TART-FAQ] of spec 16: since macOS 15 a VM started without a login needs an unlocked login keychain; whether this binds a Lima guest started by the launcher is M-12 of spec 16, **open**.
  The concept signs with a temporary keychain on a RAM disk of the guest, created and unlocked by the order's own commands (Decision point 4); whether `codesign` uses it in a guest without a login session is **open** (Q-open 3).
- **Xcode in the guest.**
  Xcode 27.3 needs macOS Tahoe 26.6 or later (Apple, Xcode system requirements page, read 2026-12-23); App Store Connect takes iOS apps built with Xcode 26 or later (Apple, App Store Connect Help "Upload builds", read 2026-12-23).
  So the guest runs macOS 26.6 or later, and the host is the same or newer.
  That Xcode builds a release archive inside a Lima macOS guest is **not proven by any source read**: an assumption to be checked by MV-01.
- **What it means for the launcher rule.**
  E-96 and ADR-2020 speak of Lima VMs.
  As long as Lima can start, stop and delete macOS guests unattended, a macOS VM is a Lima VM and the rule holds unchanged.
  On 2026-12-23 Lima cannot yet be shown to do that: the headless mode is unreleased and the start from a LaunchDaemon is unproven.
  If Lima cannot do it reliably, the launcher may not start macOS VMs through another tool (Tart, or the Virtualization framework directly) without the owner's change of E-96; this concept does not weaken the rule and lists the choice as D-2240-1.

### Q2 What does Apple's macOS licence allow?

Source: macOS 27 software licence agreement, EA2005, 07/11/2026, https://www.apple.com/legal/sla/docs/macOS27.pdf, linked from https://www.apple.com/legal/sla/ (read 2026-12-23).
This is a reading of the text, **no legal advice**; the legal reading is open for the owner (D-2240-3).

- **Number.**
  2B(iii): "to install, use and run up to two (2) additional copies or instances of the Apple Software … within virtual operating system environments on each Apple-branded computer you own or control that is already running the Apple Software".
  So at most two macOS VMs per device, the image builds included; the Virtualization framework enforces the same limit ([APPLE-FORUM] of spec 16).
- **Purposes.**
  2B(iii): "(a) software development; (b) testing during software development; (c) using macOS Server; or (d) personal, non-commercial use".
- **Services.**
  After 2B(iii): "Except as expressly permitted in Section 3, the grant set forth in Section 2B(iii) above does not permit you to use the virtualized copies or instances of the Apple Software in connection with service bureau, time-sharing, terminal sharing, relay service or other similar types of services."
- **Where 2B(iii) stands.**
  It is part of 2B, the licence for software "obtained … from the Mac App Store or through an automatic download"; preinstalled software falls under 2A (one copy).
  Whether 2B(iii) covers the installation type of each device is D-21 of spec 16, **open**.
- **The 24 hours.**
  Section 3A(ii), "each lease period must be for a minimum period of twenty-four (24) consecutive hours", binds only a lease of the Apple Software to a lessee for "Permitted Developer Services".
  A build of DFX's own apps on DFX's own devices is no lease, so the 24 hours do not apply to it (reading, not legal advice).
  A build for another organization on a shared runner device would be a service to it: 2B(iii) excludes services, and section 3 allows them only as a lease of at least 24 hours with "sole and exclusive use and control of the Apple Software and the Apple-branded hardware", which a shared, interchangeable device cannot give.
  So under this reading the macOS VM kind serves DFX's own apps only; whether group companies count as DFX is D-16 of spec 16, **open**.
- **Release builds and TestFlight.**
  Spec 16 section 8.1 assessed "Production deployments, continuous services in macOS VMs" as not covered.
  A release build compiles DFX's own source and hands the result to Apple for testing and distribution; the VM itself serves nobody and runs no service.
  Section 3 counts "building software from source" among "Permitted Developer Services", which suggests that Apple sees building as developer activity, but that sentence defines leasing, not 2B(iii).
  Whether a release build, its signing and its upload from the VM count as "software development" under 2B(iii) is **open** for the legal review (D-2240-3).

### Q3 May Xcode be in VM images on DFX's Macs, and how is it obtained?

Source: Xcode and Apple SDKs Agreement, EA2002, 06/08/2026, https://www.apple.com/legal/sla/docs/xcode.pdf (read 2026-12-23).
No legal advice.

- 2.2A allows to "Install a reasonable number of copies of the Apple Software on Apple-branded computers that are owned or controlled by You to be used internally".
  The agreement does not mention VMs; a VM on a DFX device runs on an Apple-branded computer DFX owns, which the wording plausibly covers (reading, **open** for D-2240-3, as in spec 16 section 8.1).
- The head of the agreement: use is "AUTHORIZED ONLY FOR EXECUTION ON AN APPLE-BRANDED PRODUCT RUNNING MACOS"; 2.7 forbids to "install, use or run the Apple Software … on any non-Apple-branded computer".
  The concept signs inside the macOS VM with Apple's own tools, which this allows; the alternative of signing at the central executor (D-2240-2) may run no part of Xcode or an Apple SDK on its Linux host and must use a tool that is no Apple software (Q7).
- 2.7 forbids to "rent, lease, lend, upload to or host on any website or server, sell, redistribute, or sublicense the Apple Software".
  Whether keeping the image with Xcode, or the Xcode archive, in the platform's internal image store for DFX's own devices is "host on any … server" is **open** for the legal review; the image is never public (spec 16 section 8.1).
- The archive format changes, in the words of Apple's Xcode 27.3 release notes (section "Xcode AEA", read 2026-12-23): "Xcode is now available as an Apple Encrypted Archive (.aea).
  If you're installing Xcode from the command line, use archiveutil extractXcodeAEA to extract the Xcode archive."
  The same section: "Xcode 27.3 is the final release supporting the .xip format."
  So Xcode up to 27.3 comes as a `.xip`, Xcode 27.3 also as an `.aea`, and every release after 27.3 only as an `.aea`, extracted with `archiveutil extractXcodeAEA`; the concept takes the `.aea` and keeps the `.xip` only for an image of Xcode 27.3 or older.
- How Xcode is obtained: as an archive from Apple's developer downloads, signed in with an Apple Account; the command-line tool `xcodes` downloads Xcode with an Apple Account and asks for the second factor interactively (XcodesOrg/xcodes on GitHub, read 2026-12-23).
  Whether `xcodes` downloads the `.aea` of a release after 27.3 is **open** (Q-open 14); without it, the person downloads the `.aea` from Apple's developer downloads in a browser.
  So a person with a DFX Apple Account downloads each Xcode release once, the archive is pinned by its SHA-256 and goes into the image build; no Apple Account and no password enter an image or a device.
  The SHA-256 pins the archive the person downloaded, not its origin: how the integrity and the origin of an `.aea` are checked against Apple before the image build is **open** (Q-open 13).
- Sizes (The Apple Wiki, Xcode page, a secondary source, read 2026-12-23): Xcode 27.3 (27C47) of 2026-12-14 is 2,072,504,600 bytes as `.xip`; the size of its `.aea` is not in a source read; the iOS 27.1 simulator runtime is a separate download of 7,851,737,088 bytes.

### Q4 What resources does a macOS build VM need?

- **Which kind of VM.**
  A macOS build VM is no work VM: no session starts it, so [E-97](../KONZEPT.md#e-97) and [ADR-2054](2054-every-work-vm-has-one-core-test-run-included.md) (one core) do not apply.
  It is a build VM the hub orders, like the image build VM of ADR-538 section 4c, and it takes a size of the class table of [E-84](../KONZEPT.md#e-84) and [ADR-1085](1085-vm-sizes-are-cpu-packages.md), with no size of its own.
- **The table** (`contracts/vm/packages.json`, read 2026-12-23), one per device class:
  - Class M6, sold: 1, 2, 4, 8 and 12 cores with 2 GiB of RAM and 15 GiB of disk per core; 12 cores get the memory budget of the device; the disks of all VMs of a device must fit on it (`overcommit` false).
  - Class M5, the operator's own devices, never sold: 1, 2, 4, 8 and 16 cores; 1 to 8 cores with 2 GiB of RAM and 15 GiB of disk per core, 16 cores with 48 GiB of RAM and 240 GiB of disk; handed out several times over (`overcommit` true, [E-84](../KONZEPT.md#e-84) point 11 g).
  - Both classes have 4 and 8 cores with the same RAM and disk, so the sizes this concept considers exist on every runner device.
- **The devices.**
  The hub places an order on any runner device (Decision point 2), so a macOS VM may run on a device of either class.
  - Class M6 ([E-84](../KONZEPT.md#e-84) points 1, 7 and 12): a Mac mini M6 with 12 cores, 32 GB and a 256 GB SSD of about 228 GiB; 12 × 15 = 180 GiB for VMs leave 48 GiB for macOS, images and the platform; the VM memory budget of the device is 28 GiB today.
  - Class M5 ([E-84](../KONZEPT.md#e-84) point 11): the operator's own devices with 18 and 36 cores and about 124, 232 and 488 GiB of memory for VMs.
    E-84 names no disk size of them, and the check that all VM disks fit on the device applies only to class M6 (point 11), so the disk left on an M5 device for macOS images is in no source read: **open** (Q-open 4).
  - The licence limit of two macOS VMs per device (Q2) binds both classes alike.
- **What a build needs.**
  [OPS] figures of spec 16 section 8.3: Xcode about 30 GB, DerivedData 20 to 30 GB, simulators 50 GB and more; section 10.2 takes as a pilot value (an assumption) 4 to 5 cores, 16 GiB and 100 GiB of logical disk per macOS VM.
  A release archive needs no simulator runtime (assumption: an archive for a device targets the iOS SDK that ships in Xcode; to be checked with MV-01).
  With the table, in both classes, 4 cores give 8 GiB and 60 GiB, 8 cores 16 GiB and 120 GiB; which of them a release build of DFX's apps needs, in time and disk, is **to be measured** (MV-01).
- **The image on the device.**
  A macOS image with Xcode stays on every device that took an order, outside the disks of the VMs.
  On an M6 device two generations of it must fit into the reserve of 48 GiB beside the 180 GiB of the VMs, with macOS and the Linux images.
  On an M5 device the VM disks are handed out several times over, so no rule fixes a reserve; whether two generations fit beside the VMs depends on the device's free disk, which no source read names.
  The image's size and the free disk of a device of each class are **to be measured** (Q-open 4, MV-01); if it does not fit on M6, the reserve of E-84 point 1 or the class table needs the owner's change, which this concept does not assume.
- **Effect on Linux VMs on the same device.**
  The licence limit binds macOS VMs only; Linux VMs have no fixed limit ([APPLE-FORUM] of spec 16).
  On an M6 device two macOS VMs of 4 cores take 8 of 12 packages and 16 GiB of RAM, so the device keeps 4 packages for Linux VMs while they run.
  Two macOS VMs of 8 cores do not fit on an M6 device: 16 packages exceed its 12, 32 GiB exceed its VM budget of 28 GiB ([E-84](../KONZEPT.md#e-84) point 12), and 240 GiB of disk exceed its 180 GiB for VMs (point 1).
  So on M6 a second macOS VM is admitted only within 12 packages, the 28 GiB budget and 180 GiB of disk together, that is 4 + 4 or 4 + 8 cores.
  On an M5 device the same two VMs take 8 of 18 or 36 cores and 16 GiB of about 124 to 488 GiB of memory for VMs, and the class is handed out several times over (E-84 point 11 g), so its room for Linux VMs is not fixed by packages.
  On both, the admission counts them like any VM and adds the counter of Decision point 7.

### Q5 How is the image built, updated and distributed?

- **Built.**
  From Apple's restore image (IPSW) with `VZMacOSInstaller` ([APPLE-INSTALL] of spec 16); Lima's template names the IPSW with its SHA-256 ([LIMA-MACOS-TPL] of spec 16), and the concept pins it.
  Xcode comes from the pinned archive of Q3, extracted and installed in the guest during the image build, never on the host: an `.aea` with `archiveutil extractXcodeAEA` for every Xcode after 27.3, a `.xip` only for Xcode 27.3 or older.
  The image build checks the archive's integrity and origin by the method Q-open 13 settles before it extracts it.
  The build runs in a build VM the hub orders on any device, by the way of [ADR-538](538-a-runner-is-only-hardware.md) section 4c and package ML-05 of [runner-host-inventory.md](../runner-host-inventory.md) (images built once by the hub's order and fetched by their digest); the open pull request #2231 builds that way for Linux images and is not changed by this concept.
  The image build is one of the two macOS VMs a device may run (Decision point 7).
- **Updated.**
  For every macOS release the guest needs and every Xcode release the apps need, at the latest when App Store Connect raises its minimum Xcode (Q1), as a new image with a new digest; the old one stays until no order names it.
  An image of an Xcode release after 27.3 takes its `.aea`, because Apple names Xcode 27.3 the final release supporting the `.xip` format (Q3).
  The guest is never newer than the host (Q1), so a new guest version waits until every runner device runs a host macOS of at least that version.
- **Interchangeable devices.**
  E-78 point 1 asks that all devices carry the same installation; this concept relies on it: every device runs the same host macOS release, kept current by the operator's base operation (A25 point 4), and the newest image's guest version is never above it.
  During a rollout of a new host macOS, the hub places an order only on a device whose reported host version is at least the image's guest version, as it places a VM only where it has room; that is a fact of the device, not a role, and it ends when the rollout ends (D-2240-6).
- **Distributed.**
  Fetched by its address and SHA-256 as part of a start (ADR-2020 section 3 point 1, D-2020-8).
  The size and the time of a transfer to every device, and where the image is kept within the Xcode agreement (Q3), are **open** (Q-open 8).

### Q6 How does App Store Connect treat a repeated upload of the same build number?

- "The build string is used to uniquely identify the build throughout the system" (Apple, App Store Connect Help "Upload builds", read 2026-12-23); "A build is uniquely identified by the combination of the bundle ID, version number, and build string" (Apple, App Store Connect Help "App and compliance information", seen through a search on 2026-12-23).
- Processing comes before visibility: "the build needs to be processed in Apple's system before it appears in App Store Connect" (Apple, App Store Connect Help "Upload builds", read 2026-12-23): a build that is not visible yet may still be processing, so a read that finds nothing right after an upload proves no absence.
- A build upload has the states Processing, Failed and Complete; "If the build upload fails, you can reuse the same build number for your next upload", and one still Processing after more than 24 hours "may be an issue" (Apple, App Store Connect Help "Build upload statuses", read 2026-12-23).
- "You'll be able to reuse a build number should your app delivery fail with an error" (Apple, WWDC25 session 328 "What's new in App Store Connect", transcript at 3:16, read 2026-12-23): reuse is allowed only after a failed delivery.
- Builds can be uploaded with Xcode, `altool`, Transporter or the App Store Connect API (Help "Upload builds"; WWDC25 sessions 324 and 328); the VM uses one of them with the API key of its order, and the API also lets the central executor read a build's state without a Mac.
- A second upload of a number App Store Connect already holds is refused as ITMS-90189 "Redundant Binary Upload" (secondary sources found by a search on 2026-12-23; Apple's own error list was not read).
- Upload needs the role Account Holder, Admin, App Manager or Developer (Help "Upload builds").
- Hence Decision point 5: the number is fixed per order, every upload is authorized and recorded before it transmits, and a build counts as this order's only with a match to an authorized attempt; only Complete finishes the order, and a matching Processing build keeps it pending.
  A new upload needs a confirmed Failed for every attempt that may have transmitted, an unknown state is waited out and never taken as absence, and a build of the same number that is not shown to be this order's, or a refusal as a duplicate, goes to a person, never to a new number chosen by the hub.
  The wait has an exit: past the limit Q-open 7 measures, at least the 24 hours of the statuses page, the order stops for a person, and only that person's audited confirmation that an attempt did not transmit, or failed, counts as its terminal failure.
  Which identifiers of a delivery or a build the API returns, and whether they match a recorded archive with certainty, is **open** (Q-open 7).

### Q7 Could the app be signed outside macOS (the alternative of D-2240-2)?

- `rcodesign` (apple-codesign, Apache-2.0 or MIT, written in Rust, "doesn't require any 3rd party or proprietary software") signs directory bundles such as `.app` on Linux with a certificate from a PKCS#12 file, a PEM file or a smartcard (its documentation 0.29.0, read 2026-12-23).
- Its author wrote that iOS app bundles are reported to sign correctly, but "we don't yet have good end-user documentation for signing iOS apps", and its documentation lists a "Long Tail of Random Discrepancies from Apple's Tooling" (blog post of 2022-04-25 and documentation, read 2026-12-23).
- Several open projects package and upload iOS apps from Linux with it (found by a search on 2026-12-23); none of them is a source for DFX's apps.
- So signing at the central executor is plausible but **unproven** for DFX's apps: Q-open 6 and the check of option (b) in MV-01b decide it.
  Apple supports only its own `codesign`; a rejection by App Store Connect would show at the first upload, never in production, because TestFlight processes and checks every build first (assumption from the upload flow of Q6).

## Security

- **Which code runs.**
  A release order runs exactly the tagged commit of an allowed repository, fetched by the central executor (ADR-538 section 4c).
  No pull request, fork, branch or workflow can start a release order: the order comes from the hub's own rule on a tag, not from anything the repository's code asks for (way B).
  A tag counts only when the repository is on the release list the owner keeps, the tag matches its pattern, the tag is protected by a ruleset of the repository, and its commit is contained in the repository's release branch (`main`), all read from the Agent database ([E-93](../KONZEPT.md#e-93)).
  A repository joins the release list only with the rule that its release tags are pushed one at a time (Decision point 1); a tag that still arrives without a delivery is caught by the synchronizer's reconciliation, never by a read of the order.
  The ruleset of a listed repository restricts creation, update and deletion of tags matching the release pattern to the authorized release actors, its bypass list; GitHub rulesets offer "Restrict creations", "Restrict updates" and "Restrict deletions" for tags as separate rules (GitHub Docs, "Available rules for rulesets", read 2026-12-23).
  The hub pins the tag's commit when it creates the order.
  A delivery or a reconciliation that shows the tag at another commit, or the tag deleted, stops the order for a person; it is never treated as a fresh tag or a duplicate delivery, and no build of the new target starts.
- **Where the secrets live.**
  The secrets are the signing private key and the App Store Connect API private key, DFX's own credentials; the provisioning profile and the certificates are public signing material that the signed product embeds (Decision point 4), kept beside them but not secret.
  Where they are kept is **open** and part of D-2240-2.
  [E-92](../KONZEPT.md#e-92) (its closing paragraph "Es bleibt") and [E-93](../KONZEPT.md#e-93) point 10 keep DFX's own credentials only in the per-device process: age files for the device's YubiKey behind its secrets socket, no vault; [ADR-538](538-a-runner-is-only-hardware.md) section 4c point 11 does the same for the credentials of the external image rules.
  Point 11 takes those values only from the secrets socket of the executor's own device and never falls back to a central secret.
  The branch rules of its point 1 still use central secrets sealed to the executor, whose ciphertext the hub stores.
  By E-92 and E-93 point 10 the signing secrets, being DFX's own credentials, would sit in that socket, not in a central record.
  That socket does not exist yet: section 4c point 11 records the gap that the executor's device has no per-device secrets entry, no ciphertexts and no socket (runbooks/central-executor.md section 9a; Q-open 15).
  At rest the secrets are never on a runner device, never in an image and never in GitHub.
  They leave that place only by the per-order release of Decision point 4, into the memory of one VM for the time of one order; [ADR-101](101-agent-vault.md) as amended by ADR-904 decision 3 is the precedent of a secret delivered into one VM for one job.
  That precedent is no exception for a private key: the release of the signing key into a VM on a runner device is built only after the owner's change of E-78 point 5 in [KONZEPT](../KONZEPT.md#e-78) (E-78 point 8) and the amendment of ADR-538 section 4c (D-2240-2).
  [E-95](../KONZEPT.md#e-95) concerns subscriptions and does not apply to them.
  E-92 words it as "die eigenen Zugangsdaten von DFX allein nach dem Verfahren je Gerät (age-Dateien für den YubiKey des Geräts hinter seinem Secrets-Socket); DFX braucht keinen Tresor"; the signing key of DFX's apps is such a credential.
- **Who releases them.**
  The owner, or a person the owner names, adds a repository to the release list; an admin adds its secrets to the per-device secrets repository for the executor's device, as section 9a of central-executor.md does for the image rules, if D-2240-2 confirms that place.
  The hub holds no secret: it orders a release per order, only to the VM of that order, the executor reads the secrets from its socket for that release, and each release is audited with the order.
  The first release of each repository waits for a person's approval in the web before the secrets are released (D-2240-7).
- **What stays a risk.**
  While the secrets are in the VM, a compromised host can read the VM's memory, because the host controls its VMs (ADR-538 section 8); this is why the release is per order, as late as possible and never to the disk.
  The tagged commit's build scripts and dependencies run in the same VM before the release; code they leave running in the guest could read the secrets once they arrive, so the release follows the build step and the order's own commands, not the repository's, do the signing and the upload.
  The owner accepts this risk only by changing E-78 point 5 with D-2240-2 (a); a leaked signing certificate or API key is revoked at Apple and replaced where it is kept.
  Pull request code never runs in such a VM (way B and "Which code runs"), the property public app repositories require.
- **Isolation.**
  Spec 16 section 9.3 applies unchanged: no shared folders, no SSH agent, no clipboard, no USB in a macOS guest; the network boundary of the VMs is O-2020-2 of ADR-2020 and package ML-07.
  Dependencies the build fetches (Swift packages, CocoaPods, a Flutter SDK) are the repository's supply chain; caches follow spec 16 section 9.5 (no writable cache shared with other VMs).

## Relation to mac.request

- **What it is.**
  A whole Mac mini of a separate stock, steered by one execution device, booked by a workgroup for at least 24 hours (the leasing minimum of the macOS licence that [E-86](../KONZEPT.md#e-86) and ADR-1106 cite), for interactive work of the workgroup's agents ([spec 17](../spec/17-dedicated-mac.md)).
- **Decision: it stays, as a complement.**
  It serves what a VM does not: interactive Xcode, the simulator with the hardware a session needs, a real device, work for a customer on a booked Mac (section 3 of the licence).
  The macOS VM kind serves the unattended release build on the shared runner devices, which a 24-hour booking of a whole Mac per release cannot serve and which the owner's words of 2026-12-23 exclude from a Mac kept for it.
  Neither replaces the other; once the macOS VM kind runs in production, release builds of DFX's apps no longer use a dedicated Mac.
- **Interim for an urgent build.**
  A member with write access, or an agent of the workgroup with `mac.request`, books the Mac; the agent builds, signs and uploads there.
  - Cost: at least 24 hours at the price of 12 packages, 12 × 0.072 = 0.864 USD per hour, so at least 20.74 USD per booking once billing is switched on ([E-84](../KONZEPT.md#e-84) points 5 and 10, [E-86](../KONZEPT.md#e-86)).
  - Who acts: a person or agent of the workgroup that holds the booking; a box must be free in the stock, and the requesting session must run on the box's controller device ([spec 17](../spec/17-dedicated-mac.md) section 2a, today's state, itself an open deviation of E-78 point 6).
  - Secrets: where the signing secrets of the interim come from is **open**.
    Agent vault items the owner released for that task would be one way, but [E-92](../KONZEPT.md#e-92) keeps DFX's own credentials in DFX's process per device ("DFX braucht keinen Tresor"), and the signing key is such a credential, so vault items would need the owner's decision in D-2240-2.
    The interim is therefore not used until the owner decides it with D-2240-2.
    Whatever the source, the secrets are never typed into a prompt and never stored on the Mac.
    They would go into a temporary keychain and files on a RAM disk, deleted when the build ends.
    That is needed because the Mac is erased only at the end of the booking, not when another agent of the workgroup takes it.
    Whether `workvm_exec` delivers vault items on the target `mac` is **open** (Q-open 11).
  - It is an interim only, and it is no runner device: nothing of it is set up on a runner device.

## What this confirms or changes in spec 16

- Confirms: Lima as the first choice (section 8.6), the licence way 2B(iii) for DFX's own software only and the hard counter of two macOS VMs per device (sections 8.1 and 8.4), the IPSW pinned by digest and an image rebuilt with every macOS and Xcode release (section 8.3), signing keys never in pull request VMs and signed releases on a separate way (section 9.6).
- Updates facts: issue 4614 is closed and the headless display is in Lima's documentation for the unreleased 2.4 (section 8.3 still says open); Lima 2.3.1 is the newest release; Xcode 27.3 needs macOS 26.6 or later; Xcode ships as an `.aea`, and 27.3 is the final release supporting the `.xip` format (Q3).
- Changes: section 8.6 recommends a pilot on one pool device; this concept places macOS VMs on any runner device, as the owner's words of 2026-12-23 and E-78 point 6 require, and section 10.2's "pool device with macOS VMs" becomes every runner device.
- Changes: section 10.2 asks for RAM for two macOS VMs above the host reserve ("32 + 2 × 16 = 64 GiB", with the default reserve of 32 GiB of section 10.1), which a class M6 device with 32 GB and a VM budget of 28 GiB cannot give (E-84 points 1 and 12).
  This concept replaces that RAM figure with the class table of [E-84](../KONZEPT.md#e-84) and the device's VM budget (28 GiB on M6, Q4).
  Section 10.2's disk figure of about 100–110 GB counts IPSW, two image generations and clones with Xcode and simulators (section 8.3); this concept replaces it with the class-table disks (60 or 120 GiB per VM) and, on M6, the reserve of 48 GiB for the images, the fit being checked by Q-open 4 in MV-01.
  The figures of section 10.2 are updated when the kind is built (MV-08).
- Changes: the trigger is a tag order at the hub (way B), not a GitHub runner; it needs no GitHub Actions workflow, so it holds under D-2 as changed on 2026-11-30 and its D-2 (e) (section "Context").
- Adds: the per-order delivery of the signing secrets into the memory of one VM (Decision point 4), built only after the owner's change of E-78 point 5 and of ADR-538 section 4c, the secrets kept in the executor device's secrets socket, and the alternative of signing at the central executor as an owner decision (D-2240-2).

## Consequences

- A runner device gains no software, file, account or role: a macOS VM is one more kind of VM the launcher starts from an image, and the signing secrets pass through it only in the memory of one VM.
- With D-2240-2 (a), E-78 point 5 changes in [KONZEPT](../KONZEPT.md#e-78) and ADR-538 section 4c is amended by the owner before the kind is built; with (b), neither changes.
- With D-2240-2 (c), the signing secrets live in the secrets socket of the central executor's device, which needs that device's enrollment first (Q-open 15); the hub holds none of them.
- The launcher's start order gets a second kind of guest, and its boot data take another way into a macOS guest (Q-open 2); that is VM operation, so the runner (launcher) version rises with the kind `vm` ([ADR-1932](1932-the-minimum-runner-version-rises-for-vm-operation-only.md), [ADR-1299](1299-no-work-for-a-device-below-the-minimum-runner-version.md)).
  Because every device must be able to take an order, the minimum rises with it when the kind ships, instead of a per-device capability (D-2240-5).
- The macOS VM kind is built in the launcher only: adding it to today's runner would extend an open deviation that [E-96](../KONZEPT.md#e-96) point 4 forbids to extend; so it comes after ML-04 and ML-05 of ADR-2020 unless the owner decides otherwise (D-2240-5).
- [E-88](../KONZEPT.md#e-88) names "Ubuntu-VMs" among the three things a runner device does; a macOS build VM fits there as the execution of a build, a CI-like job, but the wording does not name it (D-2240-5).
- The hub's work for an order (the tag rule, the build number, the placement, the retry, the status) runs on the hub ([E-88](../KONZEPT.md#e-88), [ADR-1316](1316-hub-work-runs-only-on-the-hub.md)); the code archive, the release of the secrets and the state checks in App Store Connect run at the central executor; build, signing and upload run in the VM.
- The licence limit lowers the macOS parallelism to two per device and binds the image builds too; Linux VMs keep their room except for the packages a macOS VM takes.
- The release job of DFXswiss/btc-wallet leaves GitHub-hosted runners once the kind runs.
  Until then its GitHub-hosted workflow and GitHub's queue remain, and whether that workflow is already a deviation of D-2 (e) is the owner's confirmation in D-2240-4; the interim of `mac.request` comes in only once the owner decided its secrets (D-2240-2).

## Decisions the owner must take

- **D-2240-1 The tool that starts a macOS VM.**
  - Option (a): Lima only, and the macOS VM kind waits until Lima starts macOS guests headless from the launcher, proven by MV-01.
  - Option (b): the owner changes E-96 so that the launcher may also start macOS VMs of the Virtualization framework through another tool (Tart, under its FSL-1.1-ALv2 licence of spec 16 section 8.2), with the same hard limits of ADR-2020 section 6.
  - Option (c): the launcher calls the Virtualization framework itself, which also needs the owner's change of E-96.
  - Recommendation: (a), because it keeps E-96 as it is; (b) only if MV-01 shows that Lima cannot do it, and then as the owner's change of E-96, never as an exception of a text.
- **D-2240-2 Where the app is signed.**
  Two questions: where the app is signed, (a) or (b), and where the secrets are kept, (c); (c) goes with either.
  - Option (a), the concept of Decision point 4: the VM signs and uploads with Apple's own tools, the secrets released for this one order into its memory.
    For it: Apple's supported tool chain, the way every iOS release is built today, so no new acceptance risk at App Store Connect; within the Xcode agreement, which allows Xcode only on Apple hardware running macOS (Q3).
    Against it: for the time of one order a private key is in the memory of a VM on a runner device, which [E-78](../KONZEPT.md#e-78) point 5 ("nie auf einem Runner-Gerät") forbids and ADR-538 section 4c excludes for a build VM; the host and code left running in the guest could read it (section "Security").
    Against it: it needs the owner's change of E-78 point 5 in [KONZEPT](../KONZEPT.md#e-78) (E-78 point 8) and the amendment of ADR-538 section 4c before it is built; no ADR text, task order or review can grant it as an exception.
  - Option (b): the VM builds an unsigned archive; the central executor signs it with `rcodesign`, a tool that is no Apple software, and uploads it with the App Store Connect API.
    For it: no secret ever reaches a runner device, which keeps E-78 point 5 literally and follows ADR-538 section 4c (a build VM without credentials).
    Against it: `rcodesign` is not Apple's tool, its iOS signing is not documented by its author and differs from Apple's tooling in details (Q7); no part of Xcode may run on the executor's Linux host (Q3), so every step there must do without Apple's tools.
    Open check: Q-open 6 in MV-01b, one TestFlight upload of a DFX app signed this way, with its extensions and frameworks.
  - Option (c), where the secrets are kept: the secrets stay in the central executor's per-device secrets socket, the one [ADR-538](538-a-runner-is-only-hardware.md) section 4c point 11 uses for the external image rules; the hub orders a per-order release from there.
    For it: it is the place [E-92](../KONZEPT.md#e-92), [E-93](../KONZEPT.md#e-93) point 10 and ADR-538 section 4c point 11 name for DFX's own credentials, and the hub holds no secret.
    For it: it keeps the runner devices interchangeable, because the socket is on the central executor's device, not on a runner device, and any runner device can take the order.
    Against it: the socket does not exist yet (the gap of section 4c point 11, Q-open 15), and point 11 serves only the external image rules today, so the signing secrets would be a new use of it.
    With (a) the key still enters a VM on a runner device, so (c) does not replace the owner's change of E-78 point 5 and of ADR-538 section 4c; with (b) the executor signs from the socket and no rule changes.
  - Recommendation for the owner: (c) in every case, once the executor's device is enrolled (Q-open 15).
    With it, (a) as ordered, for the first releases, because it works with Apple's tools today, together with the owner's change of E-78 point 5 and of ADR-538 section 4c that (a) needs.
    And the check of (b) in MV-01b, which needs this decision and the place of the secrets but no rule change: if App Store Connect accepts it, (b) removes the key from the runner devices entirely.
    Without that change, only (b) can be built.
  - Also for the interim of `mac.request` (section "Relation to mac.request"): do its signing secrets come from agent vault items released for the task, or from DFX's per-device process of E-92?
    Until the owner decides this, the interim is not used.
- **D-2240-3 The licence reading.**
  - Question: does 2B(iii) cover release builds of DFX's own apps on DFX's devices, with signing and upload in the VM, for the installation type of each device (D-21 of spec 16), and does keeping Xcode in the internal image store fit 2.7 of the Xcode agreement?
  - Recommendation: a legal review on the original texts before the first production build; until it answers, only DFX's own apps, never another organization's (D-16 of spec 16).
- **D-2240-4 The trigger.**
  - Options: A, B, C or D of section "How a GitHub workflow uses it".
  - C and D run a GitHub Actions workflow, which D-2 as changed on 2026-11-30 excludes in spec 16 section 13 and, as D-2 (e), in sections 18.2 and 18.8 (section "Context"); A contradicts D-2 itself.
  - Confirmation asked of the owner: does D-2 (e) also cover the iOS release workflow DFXswiss/btc-wallet still runs on GitHub-hosted runners, so that it is already a deviation until way B replaces it?
  - Recommendation: B, which runs no GitHub Actions workflow and so holds whatever the owner confirms.
  - With B, the hub writes the release status from its own process through the one App "DFX Agent" and the provider of [ADR-1759](1759-one-github-app-for-dfx-agent.md) under the role `coordinator` ([ADR-1937](1937-the-hub-takes-every-github-webhook-event-and-stores-every-delivery.md) section 4.1, [ADR-538](538-a-runner-is-only-hardware.md) section 4c point 5).
    Never a second App, never a check through the role `approval`, never a token at the central executor.
  - Decision with it, for the owner and the reviewers: if the existing `status.hub` (the status `agent/hub` only) does not cover a release status, a distinct, narrow release-status operation of the role `coordinator` is added.
  - Also with B: the requirement that release tags are pushed one at a time, and the synchronizer's reconciliation of release tags (Decision point 1).
- **D-2240-5 The VM kind in the rules and its release.**
  - Questions: does a macOS build VM count as one of the things a runner device does under E-88 (which names Ubuntu VMs), and is it built in the launcher only (after ML-04 and ML-05) with the minimum version raised when it ships?
  - Recommendation: yes to both; no interim in today's runner, because E-96 point 4 forbids to extend it; the interim is `mac.request`, once D-2240-2 decided its secrets.
- **D-2240-6 Host macOS on the devices.**
  - Options: (a) every runner device on the same host macOS release, updated together, and the image's guest version never above it; (b) devices on different releases, with the hub matching guest and host versions.
  - Recommendation: (a); (b) makes some devices unable to take an order, which comes close to the device binding E-78 excludes.
- **D-2240-7 Who may release a release build.**
  - Options: (a) the release list of the owner alone; (b) plus a person's approval of each first release of a repository; (c) plus a person's approval of every release.
  - Recommendation: (b).
- **D-2240-8 The size of a macOS build VM.**
  - Options: (a) a size of the class table (4 or 8 cores), its disk following; (b) a new row of the catalogue for macOS VMs.
  - Recommendation: (a) if MV-01 shows a release build fits; (b) only on the owner's change of E-84.
  - Either way the sizes replace the RAM figure of spec 16 section 10.2, and its disk figure gives way to the class-table disks and the image reserve, whose fit Q-open 4 checks in MV-01; on an M6 device two macOS VMs fit only as 4 + 4 or 4 + 8 cores (Q4).

## Open questions

Each with the check that settles it.

1. Does a Lima macOS guest with `video.display: headless` start, run and stop from a LaunchDaemon without any login session, also while the directory service stalls (ADR-2020 L10)?
   Check: MV-01 on a test device with the Lima release that ships the headless mode.
2. How do the launcher's boot data and the guest's single-use enrollment code (D-2020-9) reach a macOS guest, which has no cloud-init?
   Check: MV-01, with Lima's provisioning of issue 5516 or a file on a second disk the guest reads at its first boot.
3. Do build, signing and upload in the guest work without a login session, with only a temporary keychain on a RAM disk (M-12 of spec 16)?
   Check: an unattended `-exportArchive` and upload of the MV-01 archive in MV-01b, with a test identity in a keychain created and unlocked over SSH on a RAM disk, and a look at the guest's disk afterwards for any trace of its private key.
4. Size of the image (macOS, Xcode, tools) and of DerivedData of a release build, whether a release archive needs a simulator runtime, and whether two image generations fit beside the VMs on a device of each class.
   Check: MV-01 measures each with the release of one DFX app, and records the free disk of one M6 and one M5 device with two image generations on it.
5. Cores, RAM and time a release build needs.
   Check: MV-01 builds the same tag on 4 and on 8 cores and records the duration and the peak memory.
6. For the alternative (b) of D-2240-2: does App Store Connect accept an app built unsigned in the guest and signed with `rcodesign` at the executor, with its extensions and frameworks?
   Check: one TestFlight upload of a test build of one DFX app in MV-01b, signed at the central executor.
7. Which identifiers does the App Store Connect API return for a delivery and a build, and does one of them, or the archive's SHA-256 or binary UUIDs, tie a build to a recorded attempt of an order with certainty, as Decision point 5 needs; and how long does a delivery stay invisible, and a build Processing, after an upload?
   Check: MV-05 with a test app: record an archive, upload it, read during processing and after, upload the same number again, fail a delivery on purpose, and record each answer and identifier.
   The longest time measured, with a margin and never below 24 hours, becomes the limit of the case Unknown in Decision point 5.
8. Transfer time and storage of the image to every device, and where it is kept within the Xcode agreement.
   Check: MV-02 records the image's size and its transfer time to one device on the network of the devices; D-2240-3 answers the place.
9. Is the one App "DFX Agent" (ADR-1759) installed on each app repository and authorized for it in the organization's company record, are its webhook deliveries of a tag push stored (E-94), and does an existing operation of the role `coordinator` cover a release status, or is a new release-status operation of that role needed (D-2240-4)?
   Check: MV-04 reads the App's installation and the organization's choice for the app repository, `hub.github_delivery_raw` for one single tag push, and the provider's operation catalogue of the role `coordinator`.
10. What the release job of DFXswiss/btc-wallet does today (its tool chain, its signing, its secrets).
    Check: MV-08 reads its workflow file and its last successful release run before the move.
11. Does `workvm_exec` hand a vault item to a job on the target `mac`?
    Check: one job on the target `mac` with a test item, needed only if D-2240-2 chooses vault items for the interim.
    No work package holds it, because the interim of `mac.request` builds nothing; the check runs before the interim's first use (section "Relation to mac.request").
12. Which installation type each device has, for 2A against 2B (D-21 of spec 16).
    Check: MV-08 records it from the operator's records of each device before the first production build.
13. How are the integrity and the origin of an Xcode `.aea` checked against Apple before the image build, beyond the SHA-256 of the downloaded file?
    Check: MV-02 extracts one `.aea` with `archiveutil extractXcodeAEA`, records which signature or key check it offers and what it reports for a changed byte, and checks the code signature of the extracted Xcode.
14. Does `xcodes` download the `.aea` of an Xcode release after 27.3?
    Check: MV-02 downloads the first Xcode release after 27.3 with `xcodes` and records the format it receives; if it gets none, the person downloads it in a browser.
15. Is the central executor's device enrolled with a per-device secrets entry, the age ciphertexts of the signing secrets and a secrets socket, the gap ADR-538 section 4c point 11 records for the external image rules?
    Check: the hub host's enrollment by the steps of section 9a of [central-executor.md](../runbooks/central-executor.md), and its read-only check there listing the names of the values on the socket, required in MV-05 (and before MV-01b with option (c)).

## Work packages for a later implementation

Each package is one pull request; none starts before the owner's decisions it depends on.

- **MV-01 Feasibility spike on test devices, without credentials.**
  - Depends on: D-2240-1 (a) as the default; a Lima release with the headless mode.
  - No signing key, certificate, profile or API key enters the VM or the device in this stage.
  - Acceptance:
    - a macOS guest of the pinned IPSW starts, runs and is deleted from a LaunchDaemon without a login session, also while `opendirectoryd` is stopped (ADR-2020 L10; Q-open 1);
    - the boot data and the single-use enrollment code (D-2020-9) reach the macOS guest by the way that answers Q-open 2, and the guest signs in to the hub with its own key;
    - Xcode from the pinned archive (an `.aea` extracted with `archiveutil extractXcodeAEA`, or a `.xip` for Xcode 27.3 or older) is installed in the guest only, and nothing is added to the host;
    - the spike runs on one device of class M6 and one of class M5 and records the figures of Q-open 4 for each;
    - one release tag of one DFX app builds an unsigned archive in the guest, with code signing switched off, once on 4 and once on 8 cores; the figures of Q-open 4 and the duration and peak memory of Q-open 5 are recorded.
- **MV-01b Signing and upload stage.**
  - Depends on: MV-01 and the owner's D-2240-2, including the place of the secrets (option (c) needs the enrollment of Q-open 15).
  - Depends on: an authorized delivery of a test identity and a test API key, released by the owner for this stage and kept like the real secrets.
  - Depends on, for option (a) only: the owner's change of E-78 point 5 and the amendment of ADR-538 section 4c, because a test signing private key delivered into a runner VM is still a private key under E-78 point 5.
  - Acceptance:
    - for option (a): the archive of MV-01 is signed in the guest with the test identity in a temporary keychain on a RAM disk and reaches TestFlight; Q-open 3 is answered;
    - for option (a): after the VM's deletion no trace of a private key, the `.p12` or the keychain password is on the VM's disk or the device's disk;
    - for option (b): the unsigned archive of MV-01 is signed with `rcodesign` at the central executor and uploaded from there, with no key in any VM, and its acceptance by TestFlight is recorded (Q-open 6); this needs no rule change.
- **MV-02 The macOS image, built centrally.**
  - Depends on: MV-01, ML-05, D-2240-3.
  - Acceptance:
    - a build VM the hub orders on any device builds the image from the pinned IPSW and Xcode archive digests, an `.aea` for every Xcode after 27.3 extracted with `archiveutil extractXcodeAEA`, and publishes it by its SHA-256;
    - it checks the integrity and origin of the Xcode archive before the extraction, by the method that answers Q-open 13, and refuses an archive that fails it;
    - Q-open 14 is answered: whether `xcodes` downloads the `.aea` is recorded, and the download way of the runbook follows from it;
    - a device fetches it by its digest as part of a start and refuses a wrong digest;
    - the size of the image and the time of its transfer to one device are recorded (Q-open 8);
    - the image holds no Apple Account, no password, no signing private key, no API key and no other credential, checked by a scan of the image for private keys and credentials; the root and intermediate certificates that macOS and Xcode ship are public and expected.
- **MV-03 The launcher starts macOS VMs.**
  - Depends on: ML-04, MV-01, D-2240-5.
  - Acceptance:
    - the start order names the guest kind; the schema stays closed and every limit of ADR-2020 section 6 holds, each with its test;
    - the admission counts every macOS VM and refuses a third on a device, image builds included;
    - the launcher version rises with the kind `vm`, and the hub's minimum rises when the kind ships.
- **MV-04 The release order at the hub.**
  - Depends on: D-2240-4, D-2240-7.
  - Acceptance:
    - Q-open 9 is answered: "DFX Agent" is installed on and authorized for the app repository, one single tag push of it is stored in `hub.github_delivery_raw`, and the hub writes the release status under the role `coordinator`, with `status.hub` or the new release-status operation D-2240-4 decided;
    - no release status is written through a second App, as a check through the role `approval`, or by the central executor, which holds no token of the provider;
    - a release tag pushed together with more than two other tags, for which GitHub sends no event, is found by the synchronizer's reconciliation of release tags and becomes exactly one order, with the missing delivery recorded and shown;
    - no part of the release order reads GitHub itself to find a tag;
    - a stored tag delivery of an allowed repository makes exactly one order; a second delivery of the same tag makes none;
    - a tag that fails a condition of section "Security" makes no order and is shown with its reason;
    - version and build number are fixed in the order before its first attempt;
    - a failed device or VM leads to the same order on another device, never to a second upload of a build App Store Connect already holds, and an unknown state never leads to an upload;
    - a build of the same number that matches no recorded attempt of the order stops the order for a person;
    - the number of attempts per order is bounded by a stated setting, and the attempt after the last allowed one is a stop for a person, not a new authorization;
    - every stop for a person ends only by that person's audited act, which ends the order or confirms the attempt in question;
    - every request and statement stays within 100 ms ([E-87](../KONZEPT.md#e-87)).
- **MV-05 Code, secrets and upload state through the central executor.**
  - Depends on: D-2240-2, MV-01, MV-01b, the enrollment of the central executor's device of Q-open 15 (for D-2240-2 (c)), and the owner's change of E-78 point 5 and of ADR-538 section 4c (only for D-2240-2 (a)).
  - Acceptance:
    - the executor fetches the tagged commit and hands it to the VM;
    - the executor reads the signing secrets from the place D-2240-2 decided (with (c) its device's secrets socket, into memory only) and releases them to exactly the VM of the order, after its build step, end to end encrypted to the VM's key; a second VM, a repeated attempt and another order each need their own release;
    - the guest keeps the private keys, the `.p12` and the keychain password on a RAM disk only, every intermediate or output path that holds them unencrypted is RAM-backed, and it signs, uploads and deletes them;
    - a test shows that neither the VM's disk nor the device's disk nor the image holds a private key, the `.p12` or the keychain password; the profile and certificates embedded in the signed product are expected there;
    - the state check before a repeated attempt and before an upload follows Decision point 5, with a test for each of its four cases, including a read that fails and a build still processing;
    - a test of the sequence "attempt 1 Failed, attempt 2 authorized, its device dies before the response is recorded, only attempt 1's failure is visible" ends in the case Unknown, never in Free to upload, until attempt 2 reaches a terminal state;
    - every upload has a recorded authorization before it transmits, and no upload starts while any other, previously authorized attempt of the same order lacks a confirmed terminal failure, that is Failed or a person's audited confirmation after the bound;
    - a test "attempt authorized, its device dies before transmitting, no delivery ever appears" ends after the limit of the case Unknown in a stop for a person, never in an endless wait and never in an automatic upload; only the person's audited confirmation frees the next attempt;
    - a build that stays Processing past the limit, and reads that keep failing past it, end in the same stop for a person;
    - checking the earlier attempts and recording the new authorization are one atomic step per order: of two competing attempts, the first authorized one transmits and the other is refused;
    - a matching build that is Processing keeps the order pending without another upload, and the transition Processing to Failed resolves that attempt as failed and only then frees the next upload, while Processing to Complete finishes the order;
    - the identifiers of the delivery and of the build that App Store Connect returns are recorded, and their match to a recorded upload attempt is shown or refuted (Q-open 7);
    - with D-2240-2 (c): the read-only check of section 9a of central-executor.md lists the names of the signing secrets on the executor's socket (Q-open 15);
    - with D-2240-2 (b) instead: the executor signs with `rcodesign` and uploads, and no secret reaches a runner device or a VM.
- **MV-06 Security tests.**
  - Depends on: MV-04, MV-05.
  - Acceptance:
    - a pull request, a fork, a branch and an unprotected or unlisted tag never start a release order;
    - a listed repository without a ruleset that restricts creation, update and deletion of its release tags starts no release order;
    - a release tag moved to another commit, or deleted, after its order was created stops that order for a person, whether the change arrives by a delivery or by the reconciliation; it is never taken as a new tag or a duplicate delivery, and the new commit is not built;
    - a release order never receives code other than its tagged commit;
    - no VM but the one of a release order ever receives a release of the secrets, and none before its build step;
    - the audit names every release of the signing secrets with its order and VM.
- **MV-07 Status and log through the Agent API.**
  - Depends on: MV-04.
  - Acceptance:
    - the order's state, attempts, device and log are served by the Agent API only, each request within 100 ms; the web reads nothing else;
    - the hub writes the result to the tag's commit as a status from its own process through "DFX Agent", under the role `coordinator` and the operation of D-2240-4.
- **MV-08 Documents and the move of the first app.**
  - Depends on: MV-01 to MV-07.
  - Acceptance:
    - spec 16 section 8 and section 10.2 and spec 17 name the macOS VM kind; a runbook covers the image release and a failed upload;
    - section 10.2's RAM requirement (host reserve plus two VMs of 16 GiB) is replaced by the class table and the device's VM budget, and its disk figure by the class-table disks and the image reserve as measured for Q-open 4 (Q4);
    - before the move, the tool chain, signing and secrets of the release job of DFXswiss/btc-wallet are recorded from its workflow file and its last successful release run (Q-open 10);
    - before the first production build, the installation type of each runner device (2A or 2B) is recorded from the operator's records for the legal review of D-2240-3 (Q-open 12);
    - DFXswiss/btc-wallet releases one tag through the order, and its GitHub-hosted iOS release job is removed in its own pull request.

## Sources

Read on 2026-12-23 unless a date is named.

- GitHub community discussion 211885: https://github.com/orgs/community/discussions/211885
- Lima, macOS guests: https://lima-vm.io/docs/usage/guests/macos/
- Lima releases: https://github.com/lima-vm/lima/releases
- Lima issue 4614: https://github.com/lima-vm/lima/issues/4614
- Lima issue 5516: https://github.com/lima-vm/lima/issues/5516
- Apple software licence agreements: https://www.apple.com/legal/sla/
- macOS 27 licence, EA2005: https://www.apple.com/legal/sla/docs/macOS27.pdf
- Xcode and Apple SDKs Agreement, EA2002: https://www.apple.com/legal/sla/docs/xcode.pdf
- Xcode system requirements: https://developer.apple.com/xcode/system-requirements/
- Xcode 27.3 release notes, section "Xcode AEA": https://developer.apple.com/documentation/xcode-release-notes/xcode-27_3-release-notes
- App Store Connect Help, Upload builds: https://developer.apple.com/help/app-store-connect/manage-builds/upload-builds/
- GitHub Docs, Available rules for rulesets: https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-rulesets/available-rules-for-rulesets
- App Store Connect Help, Build upload statuses: https://developer.apple.com/help/app-store-connect/reference/app-uploads/build-upload-statuses
- TN3125, Inside Code Signing: Provisioning Profiles: https://developer.apple.com/documentation/technotes/tn3125-inside-code-signing-provisioning-profiles
- App Store Connect Help, App and compliance information (through a search): https://developer.apple.com/help/app-store-connect/reference/app-information/app-and-compliance-information/
- WWDC25 session 328, What's new in App Store Connect: https://developer.apple.com/videos/play/wwdc2025/328/
- WWDC25 session 324, the App Store Connect API (through a search): https://developer.apple.com/videos/play/wwdc2025/324/
- The Apple Wiki, Xcode (secondary): https://theapplewiki.com/wiki/Xcode
- xcodes: https://github.com/XcodesOrg/xcodes
- apple-codesign documentation: https://gregoryszorc.com/docs/apple-codesign/stable/
- apple-codesign, the post of 2022-04-25: https://gregoryszorc.com/blog/2022/04/25/expanding-apple-ecosystem-access-with-open-source,-multi-platform-code-signing/
- ITMS-90189 (secondary, through a search): https://ptkd.com/app-store/errors/itms-90189
- Spec 16 section 16 (retrieved 2026-11-25, read from this repository on 2026-12-23): the keys GH-REST, GH-SECURE, LIMA-MACOS, LIMA-MACOS-TPL, TART-FAQ, TART-LICENSE, APPLE-FORUM, APPLE-INSTALL and OPS of [16-ci-runners.md](../spec/16-ci-runners.md#16-sources).
- This repository: the ADRs and specifications linked above, [runner-host-inventory.md](../runner-host-inventory.md) and `contracts/vm/packages.json`.
