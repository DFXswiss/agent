# ADR-2240: A macOS VM as a further VM kind, for iOS release builds on any runner device

Status: Proposed (2026-12-23).
A concept only: nothing is built and no rule changes until the owner takes the decisions of section "Decisions the owner must take".

- [KONZEPT](../KONZEPT.md): [E-78](../KONZEPT.md#e-78), [E-92](../KONZEPT.md#e-92), [E-96](../KONZEPT.md#e-96), [E-84](../KONZEPT.md#e-84), [E-97](../KONZEPT.md#e-97), [E-86](../KONZEPT.md#e-86), [E-88](../KONZEPT.md#e-88), [E-62](../KONZEPT.md#e-62), [E-76](../KONZEPT.md#e-76), [E-89](../KONZEPT.md#e-89), [E-34](../KONZEPT.md#e-34), [E-93](../KONZEPT.md#e-93)
- Deviates from DESIGN.md: no
- Summary: A release tag of an allowed app repository becomes an order "iOS build" at the hub, which places it on any runner device with room; the launcher starts a macOS VM from one central image with Xcode, and the VM builds, signs, uploads to TestFlight and is deleted.
  No device is prepared for iOS and none has a role; pull request code never runs in such a VM; a failed device only means the same build on another one.
  Signing in the VM needs the owner's change of [E-78](../KONZEPT.md#e-78) point 5 and of [ADR-538](538-a-runner-is-only-hardware.md) section 4c (D-2240-2), and the conflict with E-96 if Lima cannot run macOS guests unattended is D-2240-1; the ADR answers the technical, licence and resource questions from sources and lists what only the owner decides.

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
  - [Spec 16 section 8](../spec/16-ci-runners.md#8-macos-ci-profile) researched macOS VMs for CI on 2026-11-25 (licence 8.1, tools 8.2, technique 8.3, the licence limit counter 8.4, the recommendation 8.6, not decided, D-19) and [section 9](../spec/16-ci-runners.md#9-security) the security of CI VMs.
  - [Spec 16 section 13](../spec/16-ci-runners.md#13-open-decisions) (read 2026-12-23) records the owner's change of D-2 of 2026-11-30, which moved all CI to agent.dfx.swiss and away from GitHub Actions.
    Its text reads: "CI runs entirely on agent.dfx.swiss: no GitHub Actions workflow runs any more, neither self-hosted nor GitHub-hosted.
    GitHub is only the place of the code and of the pull requests."
    For D-2 itself it records "no scale set, no runner registration, no JIT configuration".
  - Spec 16 section 18.2 (read 2026-12-23): the release pull request the platform opens "replaces the release workflows the repositories ran on GitHub Actions before D-2 (e)"; section 18.8 (read 2026-12-23), on the image builds of product repositories: "GitHub Actions stays off (D-2 (e))".
  - Spec 16 section 9.1 (read 2026-12-23) names DFX's "no hosted" rule, there for fork pull requests of the private product repository on GitHub-hosted runners, which it leaves to D-6.
  - So the spec applies D-2 (e) to the release workflows of the repositories it configures and to product repositories; open is only whether this also covers the iOS release workflow DFXswiss/btc-wallet still runs, so that it is already a deviation (D-2240-4).
  - The dedicated Mac of `mac.request` ([ADR-325](325-dedicated-mac.md), [ADR-1106](1106-whole-mac-mini-booked-24-hours-per-workgroup.md), [E-86](../KONZEPT.md#e-86), [spec 17](../spec/17-dedicated-mac.md), [runbook](../runbooks/dedicated-mac.md)) is a whole Mac mini of a separate stock, booked for at least 24 hours.
  - [ADR-2020](2020-a-runner-device-runs-only-a-minimal-vm-launcher-on-macos.md) and [E-96](../KONZEPT.md#e-96): on the macOS of a runner device runs only the launcher, which starts, stops and deletes Lima VMs for the hub.
  - [ADR-538](538-a-runner-is-only-hardware.md) section 4c: a build VM the hub orders receives no credential; the central executor fetches the code and pushes the image, and statuses are coordination that goes to the hub (point 5).
  - [E-78](../KONZEPT.md#e-78) point 5 keeps all private keys and the whole key management central on the hub, never on a runner device, and point 8 says only the owner changes the rule; no task order, ADR, runbook or review grants an exception.
    REVIEW.md makes a private key placed on a runner device a blocking defect, except a key created inside a VM that ends with it; the app's signing key is not created in the VM.

## Decision (proposed)

1. **A release tag becomes an order.**
   A tag of an allowed app repository that matches its release pattern becomes exactly one order "iOS build" at the hub, with the repository, the tag, the commit it names, the version and the build number.
   The hub learns of the tag only from the central synchronization: the webhook deliveries it stores ([E-94](../KONZEPT.md#e-94), [ADR-1937](1937-the-hub-takes-every-github-webhook-event-and-stores-every-delivery.md)), never by a read an operation triggers ([E-93](../KONZEPT.md#e-93) point 3).
   A release tag must become an order also when its delivery is missing, which happens for a tag pushed together with more than two others ([ADR-2032](2032-webhook-deliveries-replace-github-reads.md) section 5); how is Q-open 16.
   The order pins the tag's commit; a tag moved or deleted afterwards stops the order for a person (section "Security").
2. **Any device with room.**
   The hub places the order on any runner device with free capacity, by the same placement as every VM ([E-71](../KONZEPT.md#e-71), [ADR-1774](1774-every-vm-is-self-contained-and-placed-independently.md), D-2020-15), plus the licence counter of point 7.
   No device is prepared for iOS and none has a role ([E-78](../KONZEPT.md#e-78), [E-92](../KONZEPT.md#e-92), ADR-1774).
3. **The launcher starts a macOS VM like any VM.**
   The launcher ([E-96](../KONZEPT.md#e-96), ADR-2020 section 3) starts a macOS VM from one central image with Xcode, named by its address and SHA-256, with a size of the class table ([E-84](../KONZEPT.md#e-84)).
   Nothing else is added to the macOS of the host: no Xcode, no keychain, no account, no certificate, no cache.
4. **The VM builds, signs, uploads to TestFlight and is deleted.**
   The central executor fetches the tag's commit as an archive (ADR-538 section 4c) and hands it to the VM; the VM builds the app with Xcode, signs it with Apple's own tools, uploads it to TestFlight and is deleted with everything in it.
   The VM receives the signing secrets for this one order only, from the place D-2240-2 decides, after its build step and encrypted end to end to the VM (MV-05).
   Private key material and other confidential credentials (the signing private key, the App Store Connect API private key, keychain passwords) never touch a disk of the VM or the device and go with the VM.
   The provisioning profile and the certificates are public signing material: the signed app carries its profile as `embedded.mobileprovision`, which holds the certificates of the developers who may sign under it (`DeveloperCertificates`; Apple, TN3125, read 2026-12-23).
   This delivery puts a private key into a VM on a runner device, which [E-78](../KONZEPT.md#e-78) point 5 forbids and [ADR-538](538-a-runner-is-only-hardware.md) section 4c excludes for a build VM the hub orders.
   It is built only after the owner's change of E-78 point 5 in [KONZEPT](../KONZEPT.md#e-78) (E-78 point 8) and the amendment of ADR-538 section 4c, never as an exception of an ADR text, the same standard D-2240-1 applies to E-96; that change, and the alternative of signing at the central executor that needs none, are D-2240-2.
5. **A failed device repeats the build; a build number is uploaded again only after Apple reported its earlier upload as Failed.**
   The build number is fixed per order before the first attempt; a device failure leads to the same build on another device ([E-78](../KONZEPT.md#e-78) point 6, [E-92](../KONZEPT.md#e-92) point 4).
   An order never stays pending forever and never uploads the same build number twice, except after Apple reported the earlier upload as Failed; an outcome the hub cannot attribute to the order stops the order for a person.
   The rules this follows are Apple's (Q6): bundle ID, version and build string identify a build, a build upload is Processing, Failed or Complete, and a build number may be reused only after a failed upload.
   How the hub decides this is Q-open 7; its test cases are MV-05.
6. **Only a release tag of an allowed repository reaches a release build.**
   App repositories may be public; code of a pull request, of a fork or of any branch never runs in a VM of a release order, and a release order never runs code that is not the tagged commit (section "Security").
7. **At most two macOS VMs per device.**
   The admission of a device counts every macOS VM, the image builds included, and admits no third (spec 16 section 8.4; Q2).
8. **The dedicated Mac stays as it is.**
   This concept complements `mac.request` and replaces nothing of it (section "Relation to mac.request").

## How a GitHub workflow uses it

The ways compared:

- **A. A just-in-time GitHub runner inside the VM.**
  The workflow names a self-hosted label; the platform creates a single-use runner configuration (`generate-jitconfig`, [GH-REST] of spec 16) and starts it in a fresh macOS VM.
  - Against it: it contradicts D-2 as changed on 2026-11-30 directly ("no runner registration, no JIT configuration", section "Context").
  - Against it: every workflow of the repository can ask for the label, also one of a pull request, and on a public repository GitHub itself advises against self-hosted runners ([GH-SECURE] of spec 16 section 9.1).
  - Against it: the signing secrets would sit in GitHub's repository secrets, and the platform would have to learn of queued jobs from GitHub.
  - For it: the workflow stays as it is, with GitHub's log view.
- **B. A tag order at the hub, no workflow at all (recommended).**
  The hub turns the tag into the order of section "Decision" and reports the result as a commit status at the tag's commit.
  The hub writes that status itself, through the one App "DFX Agent" and its credential provider ([ADR-1759](1759-one-github-app-for-dfx-agent.md)), as a central writing service ([E-93](../KONZEPT.md#e-93) point 7); statuses are coordination and go to the hub (ADR-538 section 4c point 5).
  No second App, no check (only the role `approval` writes checks that decide something, ADR-1759 section 3), and no token at the central executor; the operation that writes it is D-2240-4.
  - For it: no GitHub runner, no label to hijack, no queue to poll, no secret in GitHub and no path by which a pull request reaches a VM that receives the secrets.
  - For it: it uses no GitHub Actions workflow, so it holds under D-2 and D-2 (e), and it fits [E-34](../KONZEPT.md#e-34), E-93 and [E-88](../KONZEPT.md#e-88).
  - Against it: the release job leaves the repository's workflow file, its log is served by the Agent API, and the repository needs the installation of "DFX Agent" and its webhook (Q-open 9).
- **C. A workflow that asks the hub.**
  A GitHub-hosted workflow on the tag calls the Agent API to order the build and waits for it.
  - Against it: a token of the hub in GitHub's secrets and a hosted runner that waits; it adds nothing that B lacks.
  - Against D-2: it runs a GitHub Actions workflow, which spec 16 section 13 excludes and sections 18.2 and 18.8 exclude as D-2 (e) for the repositories they name.
- **D. Keep GitHub-hosted runners and retry.**
  - For it: nothing to build; it is what DFXswiss/btc-wallet runs today.
  - Against it: the failure of the context is GitHub's capacity, which a retry does not create.
  - Against D-2: it keeps a GitHub Actions workflow, as C; whether btc-wallet's existing workflow is already a deviation is D-2240-4.

Recommendation: B, the only way in which no code but the tagged commit can reach a VM that receives the signing secrets and the secrets are never held by GitHub; the release order triggers no GitHub read, and the additional tag reconciliation belongs to the central synchronizer (Q-open 16); it adds no runner registration and no GitHub Actions workflow, and needs nothing on a device beyond a VM.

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
  [TART-FAQ] of spec 16: since macOS 15 a VM started without a login needs an unlocked login keychain; whether this binds a Lima guest started by the launcher is M-12 of spec 16, and whether signing works with a temporary keychain in a guest without a login session is **open** (Q-open 3).
- **Xcode in the guest.**
  Xcode 27.3 needs macOS Tahoe 26.6 or later (Apple, Xcode system requirements page, read 2026-12-23); App Store Connect takes iOS apps built with Xcode 26 or later (Apple, App Store Connect Help "Upload builds", read 2026-12-23).
  So the guest runs macOS 26.6 or later, and the host is the same or newer.
  That Xcode builds a release archive inside a Lima macOS guest is **not proven by any source read**: an assumption to be checked by MV-01.
- **What it means for the launcher rule.**
  E-96 and ADR-2020 speak of Lima VMs: as long as Lima can start, stop and delete macOS guests unattended, a macOS VM is a Lima VM and the rule holds unchanged.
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
  Whether 2B(iii) covers the installation type of each device is D-21 of spec 16, **open** (Q-open 12).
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
  These are the two facts the source states: Xcode is available as an `.aea`, extracted with `archiveutil extractXcodeAEA`, and 27.3 is the final release supporting the `.xip` format.
  The image pipeline will use the `.aea` for later releases and keeps the `.xip` only for an image of Xcode 27.3 or older; whether an `.aea` is available is checked for each release (MV-02).
- How Xcode is obtained: as an archive from Apple's developer downloads, signed in with an Apple Account; the command-line tool `xcodes` downloads Xcode with an Apple Account and asks for the second factor interactively (XcodesOrg/xcodes on GitHub, read 2026-12-23).
  So a person with a DFX Apple Account downloads each Xcode release once, the archive is pinned by its SHA-256 and goes into the image build; no Apple Account and no password enter an image or a device.
  Whether `xcodes` downloads the `.aea` (Q-open 14), and how the integrity and the origin of an `.aea` are checked before the image build beyond its SHA-256 (Q-open 13), are **open**.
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
  - Class M6 ([E-84](../KONZEPT.md#e-84) points 1, 7 and 12): a Mac mini M6 with 12 cores, 32 GB and a 256 GB SSD of about 228 GiB; 12 × 15 = 180 GiB for VMs leave 48 GiB for macOS, images and the platform; the VM memory budget of the device is 28 GiB today.
  - Class M5 ([E-84](../KONZEPT.md#e-84) point 11): the operator's own devices with 18 and 36 cores and about 124, 232 and 488 GiB of memory for VMs; E-84 names no disk size of them, and the check that all VM disks fit applies only to class M6.
  - The licence limit of two macOS VMs per device (Q2) binds both classes alike.
- **What a build needs.**
  [OPS] figures of spec 16 section 8.3: Xcode about 30 GB, DerivedData 20 to 30 GB, simulators 50 GB and more; section 10.2 takes as a pilot value (an assumption) 4 to 5 cores, 16 GiB and 100 GiB of logical disk per macOS VM.
  A release archive needs no simulator runtime (assumption: an archive for a device targets the iOS SDK that ships in Xcode).
  With the table, 4 cores give 8 GiB and 60 GiB, 8 cores 16 GiB and 120 GiB; which a release build needs, in time and disk, is **to be measured** (Q-open 4 and 5).
- **The image on the device.**
  A macOS image with Xcode stays on every device that took an order, outside the disks of the VMs.
  On M6 two generations of it must fit into the reserve of 48 GiB, with macOS and the Linux images; on M5 no rule fixes a reserve, and the free disk is in no source read.
  Both are **to be measured** (Q-open 4); if it does not fit on M6, the reserve of E-84 point 1 or the class table needs the owner's change, which this concept does not assume.
- **Effect on Linux VMs on the same device.**
  The licence limit binds macOS VMs only; Linux VMs have no fixed limit ([APPLE-FORUM] of spec 16).
  On M6 two macOS VMs of 8 cores do not fit: 16 packages exceed its 12, 32 GiB exceed its VM budget of 28 GiB (E-84 point 12), and 240 GiB exceed its 180 GiB for VMs (point 1).
  So on M6 a second macOS VM is admitted only within 12 packages, 28 GiB and 180 GiB together, that is 4 + 4 or 4 + 8 cores, and two of 4 cores leave 4 packages for Linux VMs.
  On M5 the class is handed out several times over (point 11 g), so its room for Linux VMs is not fixed by packages; on both, the admission counts macOS VMs like any VM and adds the counter of Decision point 7.

### Q5 How is the image built, updated and distributed?

- **Built.**
  From Apple's restore image (IPSW) with `VZMacOSInstaller` ([APPLE-INSTALL] of spec 16); Lima's template names the IPSW with its SHA-256 ([LIMA-MACOS-TPL] of spec 16), and the concept pins it.
  Xcode comes from the pinned archive of Q3, checked and installed in the guest during the image build, never on the host.
  The build runs in a build VM the hub orders on any device, by the way of [ADR-538](538-a-runner-is-only-hardware.md) section 4c and package ML-05 of [runner-host-inventory.md](../runner-host-inventory.md); the open pull request #2231 builds that way for Linux images and is not changed by this concept.
  The image build is one of the two macOS VMs a device may run (Decision point 7).
- **Updated.**
  For every macOS release the guest needs and every Xcode release the apps need, at the latest when App Store Connect raises its minimum Xcode (Q1), as a new image with a new digest; the old one stays until no order names it.
  The guest is never newer than the host (Q1), so a new guest version waits until every runner device runs a host macOS of at least that version.
- **Interchangeable devices.**
  E-78 point 1 asks that all devices carry the same installation: every device runs the same host macOS release, kept current by the operator's base operation (A25 point 4), and the newest image's guest version is never above it.
  During a rollout of a new host macOS, the hub places an order only on a device whose reported host version is at least the image's guest version; that is a fact of the device, not a role, and it ends when the rollout ends (D-2240-6).
- **Distributed.**
  Fetched by its address and SHA-256 as part of a start (ADR-2020 section 3 point 1, D-2020-8); size, transfer time and the place within the Xcode agreement are **open** (Q-open 8).

### Q6 How does App Store Connect treat a repeated upload of the same build number?

- "The build string is used to uniquely identify the build throughout the system", and "the build needs to be processed in Apple's system before it appears in App Store Connect" (Apple, App Store Connect Help "Upload builds", read 2026-12-23).
- "A build is uniquely identified by the combination of the bundle ID, version number, and build string" (Apple, App Store Connect Help "App and compliance information", seen through a search on 2026-12-23).
- A build upload is Processing, Failed or Complete; "If the build upload fails, you can reuse the same build number for your next upload", and one still Processing after more than 24 hours "may be an issue" (Apple, App Store Connect Help "Build upload statuses", read 2026-12-23).
- "You'll be able to reuse a build number should your app delivery fail with an error" (Apple, WWDC25 session 328 "What's new in App Store Connect", transcript at 3:16, read 2026-12-23).
- A second upload of a number App Store Connect already holds is refused as ITMS-90189 "Redundant Binary Upload" (secondary sources found by a search on 2026-12-23; Apple's own error list was not read).
- Builds can be uploaded with Xcode, `altool`, Transporter or the App Store Connect API, which also reads a build's state without a Mac (Help "Upload builds"; WWDC25 sessions 324 and 328); upload needs the role Account Holder, Admin, App Manager or Developer.
- Hence Decision point 5; how the hub tells this order's build from another one and when it may upload again is Q-open 7.

### Q7 Could the app be signed outside macOS (the alternative of D-2240-2)?

- `rcodesign` (apple-codesign, Apache-2.0 or MIT, written in Rust, "doesn't require any 3rd party or proprietary software") signs directory bundles such as `.app` on Linux with a certificate from a PKCS#12 file, a PEM file or a smartcard (its documentation 0.29.0, read 2026-12-23).
- Its author wrote that iOS app bundles are reported to sign correctly, but "we don't yet have good end-user documentation for signing iOS apps", and its documentation lists a "Long Tail of Random Discrepancies from Apple's Tooling" (blog post of 2022-04-25 and documentation, read 2026-12-23).
- So signing at the central executor is plausible but **unproven** for DFX's apps (Q-open 6).
  Apple's guidance (Apple, TN3125, read 2026-12-23): "When signing code, use Xcode (all platforms) or the codesign tool (macOS only)."
  `rcodesign` is not among Apple's documented tools, so its acceptance stays unproven (Q-open 6); a rejection by App Store Connect would show at the first upload, never in production, because TestFlight processes and checks every build first (assumption from the upload flow of Q6).

## Security

- **Which code runs.**
  A release order runs exactly the tagged commit of an allowed repository, fetched by the central executor (ADR-538 section 4c).
  No pull request, fork, branch or workflow can start a release order: the order comes from the hub's own rule on a tag, not from anything the repository's code asks for (way B).
  A tag counts only when the repository is on the release list the owner keeps, the tag matches its pattern, its commit is contained in the repository's release branch (`main`), all read from the Agent database ([E-93](../KONZEPT.md#e-93)), and a ruleset of the repository restricts creation, update and deletion of release tags to the authorized release actors.
  GitHub offers "Restrict creations", "Restrict updates" and "Restrict deletions" for tags as separate rules (GitHub Docs, "Available rules for rulesets", read 2026-12-23).
  These conditions are mandatory for every release tag, also for one the reconciliation of Q-open 16 finds.
  This ADR recommends pushing release tags one at a time, which reduces missing deliveries (ADR-2032 section 5); a tag pushed with others is no less eligible.
  A release tag that names another commit than the one its order pinned, or is deleted, stops that order for a person; it is never a new tag or a duplicate delivery.
- **Where the secrets live.**
  The secrets are the signing private key and the App Store Connect API private key, DFX's own credentials; where they are kept is **open** and part of D-2240-2.
  [E-92](../KONZEPT.md#e-92) (its closing paragraph "Es bleibt", in its words "die eigenen Zugangsdaten von DFX allein nach dem Verfahren je Gerät (age-Dateien für den YubiKey des Geräts hinter seinem Secrets-Socket); DFX braucht keinen Tresor") and [E-93](../KONZEPT.md#e-93) point 10 keep such credentials only in the per-device process, no vault.
  [ADR-538](538-a-runner-is-only-hardware.md) section 4c point 11 does the same for the credentials of the external image rules: only from the secrets socket of the central executor's own device, never a central secret; the branch rules of its point 1 still use central secrets sealed to the executor, whose ciphertext the hub stores.
  So by E-92 and E-93 point 10 the signing secrets would sit in that socket, not in a central record; the socket does not exist yet (the gap of section 4c point 11, Q-open 15).
  At rest the secrets are never on a runner device, never in an image and never in GitHub; they leave their place only by the per-order release of Decision point 4.
  [ADR-101](101-agent-vault.md) as amended by ADR-904 decision 3 is the precedent of a secret delivered into one VM for one job, but no exception for a private key (Decision point 4); [E-95](../KONZEPT.md#e-95) concerns subscriptions and does not apply.
- **Who releases them.**
  The owner, or a person the owner names, adds a repository to the release list; an admin adds its secrets to the place D-2240-2 decides.
  The hub holds no secret: it orders a release per order, only to the VM of that order, and each release is audited with the order; the first release of each repository waits for a person's approval (D-2240-7).
- **What stays a risk.**
  While the secrets are in the VM, a compromised host can read the VM's memory, because the host controls its VMs (ADR-538 section 8); hence the release per order, after the build step and never to a disk.
  The tagged commit's build scripts and dependencies run in the same VM before the release; code they leave running could read the secrets once they arrive, so the order's own commands, not the repository's, do the signing and the upload.
  The owner accepts this risk only by changing E-78 point 5 with D-2240-2 (a); a leaked signing certificate or API key is revoked at Apple and replaced where it is kept.
- **Isolation.**
  Spec 16 section 9.3 applies unchanged: no shared folders, no SSH agent, no clipboard, no USB in a macOS guest; the network boundary of the VMs is O-2020-2 of ADR-2020 and package ML-07.
  Dependencies the build fetches (Swift packages, CocoaPods, a Flutter SDK) are the repository's supply chain; caches follow spec 16 section 9.5 (no writable cache shared with other VMs).

## Relation to mac.request

- **What it is.**
  A whole Mac mini of a separate stock, steered by one execution device, booked by a workgroup for at least 24 hours (the leasing minimum of the macOS licence that [E-86](../KONZEPT.md#e-86) and ADR-1106 cite), for interactive work of the workgroup's agents ([spec 17](../spec/17-dedicated-mac.md)).
- **It stays, as a complement.**
  It serves what a VM does not: interactive Xcode, the simulator with the hardware a session needs, a real device, work for a customer on a booked Mac (section 3 of the licence).
  The macOS VM kind serves the unattended release build on the shared runner devices, which a 24-hour booking of a whole Mac per release cannot serve and which the owner's words of 2026-12-23 exclude from a Mac kept for it; once it runs in production, release builds of DFX's apps no longer use a dedicated Mac.
- **Interim for an urgent build.**
  A member with write access, or an agent of the workgroup with `mac.request`, books the Mac and builds, signs and uploads there; it is no runner device, and nothing of it is set up on one.
  - Cost: at least 24 hours at the price of 12 packages, 12 × 0.072 = 0.864 USD per hour, so at least 20.74 USD per booking once billing is switched on ([E-84](../KONZEPT.md#e-84) points 5 and 10, [E-86](../KONZEPT.md#e-86)).
  - Who acts: a person or agent of the workgroup that holds the booking; a box must be free, and the requesting session must run on the box's controller device ([spec 17](../spec/17-dedicated-mac.md) section 2a, itself an open deviation of E-78 point 6).
  - Secrets: their source is **open**; agent vault items would be one way, but E-92 keeps DFX's own credentials in the per-device process, so the interim is not used until the owner decides it with D-2240-2 (Q-open 11).
    Whatever the source, the secrets are never typed into a prompt and never left on the Mac, which is erased only at the end of the booking.

## What this confirms or changes in spec 16

- Confirms: Lima as the first choice (section 8.6), the licence way 2B(iii) for DFX's own software only and the hard counter of two macOS VMs per device (sections 8.1 and 8.4), the IPSW pinned by digest and an image rebuilt with every macOS and Xcode release (section 8.3), signing keys never in pull request VMs and signed releases on a separate way (section 9.6).
- Updates facts: issue 4614 is closed and the headless display is documented for the unreleased Lima 2.4; Lima 2.3.1 is the newest release; Xcode 27.3 needs macOS 26.6 or later; Xcode is available as an `.aea`, and 27.3 is the final release supporting the `.xip` format (Q1, Q3).
- Changes: section 8.6 recommends a pilot on one pool device, and section 10.2 describes a "pool device with macOS VMs"; this concept places macOS VMs on any runner device, as the owner's words of 2026-12-23 and E-78 point 6 require.
- Changes: section 10.2's RAM requirement for two macOS VMs above the host reserve ("32 + 2 × 16 = 64 GiB", with the default reserve of 32 GiB of section 10.1) is one a class M6 device with 32 GB and a VM budget of 28 GiB cannot meet (E-84 points 1 and 12).
  This concept replaces it with the class table of [E-84](../KONZEPT.md#e-84) and the device's VM budget, and section 10.2's disk figure of about 100–110 GB with the class-table disks and the image reserve (Q4); section 10.2 is updated in MV-08.
- Changes: the trigger is a tag order at the hub (way B), not a GitHub runner.

## Consequences

- A runner device gains no software, file, account or role: a macOS VM is one more kind of VM the launcher starts from an image.
- The launcher's start order gets a second kind of guest whose boot data take another way in (Q-open 2); that is VM operation, so the runner (launcher) version rises with the kind `vm` ([ADR-1932](1932-the-minimum-runner-version-rises-for-vm-operation-only.md), [ADR-1299](1299-no-work-for-a-device-below-the-minimum-runner-version.md)).
  Because every device must take an order, the minimum rises when the kind ships (D-2240-5).
- The macOS VM kind is built in the launcher only: adding it to today's runner would extend an open deviation that [E-96](../KONZEPT.md#e-96) point 4 forbids to extend; so it comes after ML-04 and ML-05 of ADR-2020 unless the owner decides otherwise (D-2240-5).
- [E-88](../KONZEPT.md#e-88) names "Ubuntu-VMs" among the three things a runner device does; a macOS build VM fits there as the execution of a build, but the wording does not name it (D-2240-5).
- The hub's work for an order (the tag rule, the build number, the placement, the retry, the status) runs on the hub ([E-88](../KONZEPT.md#e-88), [ADR-1316](1316-hub-work-runs-only-on-the-hub.md)); the code archive, the release of the secrets and the reads of App Store Connect run at the central executor; build, signing and upload run in the VM.
- The licence limit lowers the macOS parallelism to two per device and binds the image builds too.
- The release job of DFXswiss/btc-wallet leaves GitHub-hosted runners once the kind runs; until then it stays as it is (D-2240-4).

## Decisions the owner must take

- **D-2240-1 The tool that starts a macOS VM.**
  - Option (a): Lima only, and the macOS VM kind waits until Lima starts macOS guests headless from the launcher, proven by MV-01.
  - Option (b): the owner changes E-96 so that the launcher may also start macOS VMs of the Virtualization framework through another tool (Tart, under its FSL-1.1-ALv2 licence of spec 16 section 8.2), with the same hard limits of ADR-2020 section 6.
  - Option (c): the launcher calls the Virtualization framework itself, which also needs the owner's change of E-96.
  - Recommendation: (a), because it keeps E-96 as it is; (b) only if MV-01 shows that Lima cannot do it, and then as the owner's change of E-96, never as an exception of a text.
- **D-2240-2 Where the app is signed and where its secrets are kept.**
  Two questions: where the app is signed, (a) or (b), and where the secrets are kept, (c); (c) goes with either.
  - Option (a), the concept of Decision point 4: the VM signs and uploads with Apple's own tools.
    For it: Apple's supported tool chain, so no new acceptance risk at App Store Connect; within the Xcode agreement, which allows Xcode only on Apple hardware running macOS (Q3).
    Against it: for the time of one order a private key is in the memory of a VM on a runner device, which [E-78](../KONZEPT.md#e-78) point 5 ("nie auf einem Runner-Gerät") forbids and ADR-538 section 4c excludes; the host and code left running in the guest could read it (section "Security").
    Against it: it needs the owner's change of E-78 point 5 in [KONZEPT](../KONZEPT.md#e-78) (E-78 point 8) and the amendment of ADR-538 section 4c before it is built; no ADR text, task order or review can grant it as an exception.
  - Option (b): the VM builds an unsigned archive; the central executor signs it with `rcodesign`, a tool that is no Apple software, and uploads it with the App Store Connect API.
    For it: no secret ever reaches a runner device, which keeps E-78 point 5 and ADR-538 section 4c as they are.
    Against it: `rcodesign` is not Apple's tool and its iOS signing is not documented by its author (Q7); no part of Xcode may run on the executor's Linux host (Q3); unproven for DFX's apps (Q-open 6).
  - Option (c), where the secrets are kept: in the central executor's per-device secrets socket, the one ADR-538 section 4c point 11 uses for the external image rules; the hub orders a per-order release from there.
    For it: it is the place E-92 and E-93 point 10 name for DFX's own credentials, the hub holds no secret, and the runner devices stay interchangeable, because the socket is on the executor's device, not on a runner device.
    Against it: the socket does not exist yet (Q-open 15), and the signing secrets would be a new use of it; with (a) the key still enters a VM on a runner device, so (c) does not replace the rule change of (a).
  - Recommendation for the owner: (c) in every case, once the executor's device is enrolled; with it (a) as ordered, for the first releases, together with the rule change (a) needs, and the check of (b) in MV-01b, which needs no rule change.
    Without that change, only (b) can be built.
  - Also for the interim of `mac.request`: do its signing secrets come from agent vault items released for the task, or from DFX's per-device process of E-92?
- **D-2240-3 The licence reading.**
  - Question: does 2B(iii) cover release builds of DFX's own apps on DFX's devices, with signing and upload in the VM, for the installation type of each device (D-21 of spec 16), and does keeping Xcode in the internal image store fit 2.7 of the Xcode agreement?
  - Recommendation: a legal review on the original texts before the first production build; until it answers, only DFX's own apps, never another organization's (D-16 of spec 16).
- **D-2240-4 The trigger and the release status.**
  - Options: A, B, C or D of section "How a GitHub workflow uses it"; A contradicts D-2 itself, and C and D run a GitHub Actions workflow, which D-2 and D-2 (e) exclude (section "Context").
  - Confirmation asked of the owner: does D-2 (e) also cover the iOS release workflow DFXswiss/btc-wallet still runs on GitHub-hosted runners, so that it is already a deviation until way B replaces it?
  - Recommendation: B, which runs no GitHub Actions workflow and so holds whatever the owner confirms.
  - With B, for the owner and the reviewers: the existing operation `status.hub` of the role `coordinator` writes only the status `agent/hub` (ADR-1759 section 3); if it does not cover a release status, a distinct, narrow release-status operation of that role is added, never a second App and never a check through the role `approval`.
    Since 2026-12-26 it also writes the status `agent/light-checks` ([ADR-2915](2915-the-state-of-the-light-checks-on-the-pull-page.md)), which is no release status either; since 2026-12-28 only on a head that has the entry as a status from before ([ADR-3794](3794-a-run-that-is-running-shows-as-running.md)).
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
  - Recommendation: (a) if MV-01 shows a release build fits; (b) only on the owner's change of E-84; either way the sizes replace spec 16 section 10.2's figures, and on M6 two macOS VMs fit only as 4 + 4 or 4 + 8 cores (Q4).

## Open questions

Each with the check that settles it and, where a work package needs its answer, the package whose acceptance requires it.

1. Does a Lima macOS guest with `video.display: headless` start, run and stop from a LaunchDaemon without any login session, also while the directory service stalls (ADR-2020 L10)?
   Check: MV-01 on a test device with the Lima release that ships the headless mode.
2. How do the launcher's boot data and the guest's single-use enrollment code (D-2020-9) reach a macOS guest, which has no cloud-init?
   Check: MV-01, with Lima's provisioning of issue 5516 or a file on a second disk the guest reads at its first boot.
3. Do signing and upload in the guest work without a login session, with only a temporary keychain on a RAM disk (M-12 of spec 16)?
   Check: MV-01b, an unattended export and upload of the MV-01 archive with a test identity, and a look at the guest's disk afterwards for any trace of its private key.
4. Size of the image and of DerivedData of a release build, whether a release archive needs a simulator runtime, and whether two image generations fit beside the VMs on a device of each class.
   Check: MV-01 measures each with the release of one DFX app on one M6 and one M5 device.
5. Cores, RAM and time a release build needs.
   Check: MV-01 builds the same tag on 4 and on 8 cores and records the duration and the peak memory.
6. Does App Store Connect accept an app built unsigned in the guest and signed with `rcodesign` at the executor, with its extensions and frameworks (D-2240-2 (b))?
   Check: MV-01b, one TestFlight upload of a test build of one DFX app signed that way.
7. How does the hub decide, for Decision point 5, whether a build in App Store Connect is this order's, whether an attempt may have transmitted, and when another upload is allowed?
   The proposal to check: the hub records each attempt's authorization and archive identity before it transmits, in one atomic step per order that admits no attempt while an earlier one lacks a terminal failure; only Complete of a matching build finishes the order, Failed frees the next attempt, and Processing, a lost response or a failed read wait.
   A wait past a stated limit, never below Apple's 24 hours (Q6), stops the order for a person, whose audited confirmation alone may mark an attempt as not transmitted; so does a build the hub cannot match, a refusal as a duplicate, and a stated number of failed attempts.
   Open within it: which identifiers the App Store Connect API returns for a delivery and a build, whether they or the archive's SHA-256 and binary UUIDs tie a build to an attempt with certainty, and how long a delivery stays invisible and a build Processing.
   Check: MV-05 with a test app (upload, read during processing and after, upload the same number again, fail a delivery on purpose), and its test cases.
8. Transfer time and storage of the image to every device, and where it is kept within the Xcode agreement.
   Check: MV-02 records the image's size and its transfer time to one device; D-2240-3 answers the place.
9. Is the App "DFX Agent" (ADR-1759) installed on each app repository and authorized for it in the organization's company record, are its webhook deliveries of a tag push stored (E-94), and does an existing operation of the role `coordinator` cover a release status (D-2240-4)?
   Check: MV-04 reads the installation and the organization's choice for the app repository, `hub.github_delivery_raw` for one tag push, and the provider's operation catalogue.
10. What the release job of DFXswiss/btc-wallet does today (its tool chain, its signing, its secrets).
    Check: MV-08 reads its workflow file and its last successful release run before the move.
11. Does `workvm_exec` hand a vault item to a job on the target `mac`?
    Check: one job on the target `mac` with a test item, needed only if D-2240-2 chooses vault items for the interim; no work package holds it, because the interim builds nothing, so it runs before the interim's first use.
12. Which installation type each device has, for 2A against 2B (D-21 of spec 16).
    Check: MV-08 records it from the operator's records before the first production build.
13. How are the integrity and the origin of an Xcode `.aea` checked against Apple before the image build, beyond the SHA-256 of the downloaded file?
    Check: MV-02 extracts one `.aea` with `archiveutil extractXcodeAEA`, records which signature or key check it offers and what it reports for a changed byte, and checks the code signature of the extracted Xcode.
14. Does `xcodes` download the `.aea` of an Xcode release after 27.3?
    Check: MV-02 downloads the first Xcode release after 27.3 with `xcodes` and records the format it receives; if it gets none, the person downloads it in a browser.
15. Is the central executor's device enrolled with a per-device secrets entry, the age ciphertexts of the signing secrets and a secrets socket, the gap ADR-538 section 4c point 11 records for the external image rules?
    Check: the enrollment by section 9a of [central-executor.md](../runbooks/central-executor.md) and its read-only check of the names on the socket, required in MV-05 (and before MV-01b with option (c)).
16. How does a release tag without a stored delivery still become an order, without a read an operation triggers (E-93 point 3; ADR-2032 leaves such reads open as O-8)?
    The proposal to check: the central synchronization compares the release tags of every listed repository in its periodic anchor reconciliation (ADR-2032 section 7), which today compares branches and pull requests, not tags; a tag found there becomes an order like a delivered one, with the missing delivery recorded and shown.
    Check: MV-04.

## Work packages for a later implementation

Each package is one pull request; none starts before the owner's decisions it depends on.

- **MV-01 Feasibility spike on test devices, without credentials.**
  - Depends on: D-2240-1 (a) as the default; a Lima release with the headless mode.
  - No signing key, certificate, profile or API key enters the VM or the device in this stage.
  - Acceptance:
    - a macOS guest of the pinned IPSW starts, runs and is deleted from a LaunchDaemon without a login session, also while `opendirectoryd` is stopped (Q-open 1);
    - the boot data and the enrollment code reach the guest by the way that answers Q-open 2, and the guest signs in to the hub with its own key;
    - Xcode from the pinned archive is installed in the guest only, and nothing is added to the host;
    - one release tag of one DFX app builds an unsigned archive on one M6 and one M5 device, on 4 and on 8 cores, and the figures of Q-open 4 and 5 are recorded.
- **MV-01b Signing and upload stage.**
  - Depends on: MV-01 and the owner's D-2240-2, including the place of the secrets (option (c) needs Q-open 15); an authorized delivery of a test identity and a test API key, released by the owner for this stage.
  - Depends on, for option (a) only: the owner's change of E-78 point 5 and the amendment of ADR-538 section 4c, because a test signing private key delivered into a runner VM is still a private key under E-78 point 5.
  - Acceptance:
    - for option (a): the archive of MV-01 is signed in the guest and reaches TestFlight, Q-open 3 is answered, and after the VM's deletion no private key, `.p12` or keychain password is on any disk;
    - for option (b): the archive is signed with `rcodesign` at the central executor and uploaded from there, with no key in any VM, and TestFlight's acceptance is recorded (Q-open 6).
- **MV-02 The macOS image, built centrally.**
  - Depends on: MV-01, ML-05, D-2240-3.
  - Acceptance:
    - a build VM the hub orders on any device builds the image from the pinned IPSW and Xcode archive digests and publishes it by its SHA-256; for every Xcode release after 27.3 it records that an `.aea` is available and uses it;
    - it checks the Xcode archive by the method that answers Q-open 13 and refuses one that fails; Q-open 14 is answered;
    - a device fetches the image by its digest as part of a start and refuses a wrong digest; size and transfer time are recorded (Q-open 8);
    - a scan of the image finds no Apple Account, password, signing private key, API key or other credential; the root and intermediate certificates that macOS and Xcode ship are public and expected.
- **MV-03 The launcher starts macOS VMs.**
  - Depends on: ML-04, MV-01, D-2240-5.
  - Acceptance:
    - the start order names the guest kind; the schema stays closed and every limit of ADR-2020 section 6 holds, each with its test;
    - the admission counts every macOS VM and refuses a third on a device, image builds included;
    - the launcher version rises with the kind `vm`, and the hub's minimum rises when the kind ships.
- **MV-04 The release order at the hub.**
  - Depends on: D-2240-4, D-2240-7.
  - Acceptance:
    - Q-open 9 is answered, and the hub writes the release status from its own process under the role `coordinator` with the operation D-2240-4 decided; no second App, no check, no token at the central executor;
    - a stored tag delivery makes exactly one order, and a second delivery of the same tag makes none;
    - an eligible release tag pushed with more than two others, for which GitHub sends no event, becomes exactly one order by the way that answers Q-open 16, and no part of the release order reads GitHub itself;
    - a tag that fails a mandatory condition of section "Security" (release list, pattern, release branch, ruleset) makes no order and is shown with its reason, whether it came by a delivery or by the reconciliation;
    - version and build number are fixed before the first attempt, a failed device leads to the same order on another device, and every stop for a person ends only by that person's audited act;
    - every request and statement stays within 100 ms ([E-87](../KONZEPT.md#e-87)).
- **MV-05 Code, secrets and upload state through the central executor.**
  - Depends on: D-2240-2, MV-01, MV-01b, Q-open 15 (for D-2240-2 (c)), and the owner's change of E-78 point 5 and of ADR-538 section 4c (only for D-2240-2 (a)).
  - Acceptance:
    - the executor fetches the tagged commit and hands it to the VM;
    - the executor reads the secrets from the place D-2240-2 decided into memory only and releases them, after the build step, end to end encrypted to a key the VM created for this order, only after the VM signed in with its own key (D-2020-9); the launcher and the host see ciphertext only;
    - a second VM, a repeated attempt and another order each need their own release, audited with the order;
    - in the guest every path that holds a private key, the `.p12` or the keychain password is RAM-backed; a test shows none of them on the VM's disk, the device's disk or the image afterwards;
    - with D-2240-2 (b) instead, the executor signs and uploads, and no secret reaches a runner device or a VM;
    - Q-open 7 is answered: its identifiers are recorded and their match to an attempt is shown or refuted;
    - test: a matching build Complete finishes the order; a matching build Processing waits, then Complete finishes and Failed frees the next attempt;
    - test: attempt 1 Failed, attempt 2 authorized, its device dies before the response, only attempt 1's failure visible: the order waits and never uploads;
    - test: attempt authorized, device dies before transmitting, no delivery ever appears: after the limit a stop for a person, never an endless wait or an automatic upload;
    - test: two competing attempts of one order: the first authorized transmits, the other is refused;
    - test: a build of the same number that matches no attempt, a refusal as a duplicate, a read that keeps failing and the last allowed failed attempt each stop the order for a person.
- **MV-06 Security tests.**
  - Depends on: MV-04, MV-05.
  - Acceptance:
    - a pull request, a fork, a branch and an unprotected or unlisted tag never start a release order, nor does a listed repository without the tag ruleset of section "Security";
    - a release tag moved or deleted after its order was created stops that order for a person, by a delivery or by the reconciliation, and the new commit is not built;
    - a release order never receives code other than its tagged commit;
    - no VM but the one of a release order ever receives the secrets, and none before its build step; the audit names every release with its order and VM.
- **MV-07 Status and log through the Agent API.**
  - Depends on: MV-04.
  - Acceptance:
    - the order's state, attempts, device and log are served by the Agent API only, each request within 100 ms; the web reads nothing else.
- **MV-08 Documents and the move of the first app.**
  - Depends on: MV-01 to MV-07.
  - Acceptance:
    - spec 16 sections 8 and 10.2 and spec 17 name the macOS VM kind, section 10.2's RAM and disk figures give way to those of Q4, and a runbook covers the image release and a failed upload;
    - Q-open 10 and 12 are answered before the move and the first production build;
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
- App Store Connect Help, Build upload statuses: https://developer.apple.com/help/app-store-connect/reference/app-uploads/build-upload-statuses
- App Store Connect Help, App and compliance information (through a search): https://developer.apple.com/help/app-store-connect/reference/app-information/app-and-compliance-information/
- WWDC25 session 328, What's new in App Store Connect: https://developer.apple.com/videos/play/wwdc2025/328/
- WWDC25 session 324, the App Store Connect API (through a search): https://developer.apple.com/videos/play/wwdc2025/324/
- TN3125, Inside Code Signing: Provisioning Profiles: https://developer.apple.com/documentation/technotes/tn3125-inside-code-signing-provisioning-profiles
- GitHub Docs, Available rules for rulesets: https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-rulesets/available-rules-for-rulesets
- The Apple Wiki, Xcode (secondary): https://theapplewiki.com/wiki/Xcode
- xcodes: https://github.com/XcodesOrg/xcodes
- apple-codesign documentation: https://gregoryszorc.com/docs/apple-codesign/stable/
- apple-codesign, the post of 2022-04-25: https://gregoryszorc.com/blog/2022/04/25/expanding-apple-ecosystem-access-with-open-source,-multi-platform-code-signing/
- ITMS-90189 (secondary, through a search): https://ptkd.com/app-store/errors/itms-90189
- Spec 16 section 16 (retrieved 2026-11-25, read from this repository on 2026-12-23): the keys GH-REST, GH-SECURE, LIMA-MACOS, LIMA-MACOS-TPL, TART-FAQ, TART-LICENSE, APPLE-FORUM, APPLE-INSTALL and OPS of [16-ci-runners.md](../spec/16-ci-runners.md#16-sources).
- This repository: the ADRs and specifications linked above, [runner-host-inventory.md](../runner-host-inventory.md) and `contracts/vm/packages.json`.
