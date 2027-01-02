# ADR-820: A device decides nothing - it carries out what the hub gives it

Status: Accepted (2026-12-08; rule E-76 of the owner).
Amends ADR-538 §1 (the role of a runner device), §4a (the checks
on content in the guest apply the rule and limits the hub sends) and §6 (what a runner device keeps after the strip); amends every decision that puts a choice, a schedule, a policy or a threshold
on the device, as section 7 lists.
Amended by [ADR-1085](1085-vm-sizes-are-cpu-packages.md) (2026-12-14, rule E-84): the size limit of work VMs is `WORKVM_MAX_CPUS` instead of `WORKVM_MAX_SIZE`, the size of a new session VM comes from the hub with each placement (`vm_cpus`), and a request without cores has no default.
Amended by [ADR-1316](1316-hub-work-runs-only-on-the-hub.md) (2026-12-15, rule E-88): the split "the hub decides, the device carries out" holds for execution only; coordination the hub decides and carries out itself (sections 4 and 7; the branch keeper's round leaves the runner as a whole).
Sharpened by [ADR-2020](2020-a-runner-device-runs-only-a-minimal-vm-launcher-on-macos.md) (2026-12-22, rule [E-96](../KONZEPT.md#e-96)): the physical necessities of section 3 stay in the launcher of ADR-2020 or inside a VM, never in a further program on the macOS of a runner device.
Amended by [ADR-4588](4588-resting-sessions-give-way-and-a-start-waits-for-room.md) (2026-12-30): the hub names shorter idle times of sessions and session VMs while other sessions wait for room.
Amended by [ADR-5856](5856-no-warm-vm-pool.md) (2027-01-02): the hub's decisions `pool.session` and `pool.workvm` of work package WP-00 are fixed at 0 for older runners and can no longer be set, because no device keeps a warm VM.
Sharpened by [ADR-5880](5880-a-runner-device-manages-lima-vms-and-nothing-inside-them.md) (2027-01-02, rule [E-113](../KONZEPT.md#e-113)): the last lock of section 3 refuses only an order about a VM that the hardware cannot hold; the device chooses, judges and refuses nothing about a session.

- [KONZEPT](../KONZEPT.md): [E-76](../KONZEPT.md#e-76), [E-62](../KONZEPT.md#e-62), [E-58](../KONZEPT.md#e-58)
- Deviates from DESIGN.md: no
- Summary: Rule E-62 took credentials and session content off the runner device; rule E-76 takes every decision off the device as well.
  A device of the platform - the runner on its host and the guest agent in each of its VMs - measures and reports, executes what the hub sends and reports back; every choice, ranking, estimate, fallback, retry policy, admission by a rule of its own, schedule, election and policy threshold is made centrally and sent as a result.
  What stays on the device is a closed list of physical necessities.
  Where the device cannot carry out an instruction it fails visibly instead of falling back on a rule of its own.
  The inventory `runner-logic-inventory.md` lists every decision the device makes today with its verdict and the work packages that move them; the guard `tests/platform/test_runner_decisions.py` fails on every new name of the device that has the shape of a decision, and the review rule covers what the scan cannot see.

The owner, 2026-12-08: „Stell bitte auch sicher, dass nicht andere Logik-Sachen, die ganz klar zum Hub gehören, auf dem
lokalen Gerät sind.
Bitte alles gründlich prüfen und sicherstellen, dass alles, was grundsätzlich zentral gehört, auch
zentral abläuft.
Die einzelnen Geräte sind eigentlich nur Runner, die sollten überhaupt keine Logik beinhalten, außer
das zu tun, was der Hub ihnen vorgibt.“
(Numbered after its pull request, `adr/README.md`.)

## Context

- [ADR-538](538-a-runner-is-only-hardware.md) (rule E-62) defines a runner device as hardware that "takes orders"
  and moves every credential function and, with P7, every piece of session content to the central executor.
  It says
  nothing about decisions: the runner still chooses VMs, subscriptions, models and accounts, admits and refuses work by
  rules of its own, retries, schedules its periodic jobs, elects itself for shared work and applies thresholds from its
  own constants and settings.
  Two devices with different settings, versions, clocks or local state therefore decide the
  same question differently, and the hub learns at most the outcome.
- [E-58](../KONZEPT.md#e-58) and `frontend-logic-inventory.md` did the same for the clients: a business figure, state
  or rule is computed once, by the hub.
  This decision is its counterpart for the devices.
- Two moves are already under way as their own tasks and are only referenced here: the hub chooses the subscription
  of a session (pull request #818) and one load score per device decides placement (pull request #819).

## Decision

### 1. Scope

- **Device** means the code that runs on a device of the platform: the runner (`src/agent_runner`, also the CI
  controller `agent-ci` of a pool device and the Mac controller) on its host, and the guest agent (`src/agent_guest`)
  in each of its VMs.
  The legacy modules the runner imports (`agent_cli.pg`, `keys`, `account_login`, `store`,
  `a38_review`, `a38_errors`, `local_ci`) and the two that `a38_review` and `local_ci` call (`readme_only`,
  `object_ids`) count with the runner, and so do the three the approval gate calls (`a38_guard`, `pr_guard_config`,
  `a38`, #871) and the six modules of the package `a38_job_adapters`, whose config parsers `a38.load_policy` runs.
  The modules `account_login` imports for its sign-in (`ai_accounts`, `drivers`,
  `private_file`, `token_keepalive`) are loaded with it but never called by the runner, which uses only `Mailbox` and
  its helpers; they do not count.
  The central executor of ADR-538 is not a device in this sense: it is central.
- The agent tool (`src/agent_platform`) is installed on the device as well: the golden copies it to `/opt/agent-orch`
  of each VM, where the guest runs it for a hosted orchestrator (`spec/05-runner.md` section 17.4).
  There it acts as
  the user's client of the hub, as on a laptop, not as logic of the device; it falls under the client rule
  [E-58](../KONZEPT.md#e-58) and `frontend-logic-inventory.md`, not under this decision.
  Whether its copy in the
  guest should count as device is open (section 8, D-820-6).
- **Centrally** means the hub.
  Where a decision needs content the hub must not read (zero-knowledge hub, ADR-003,
  [§5](../KONZEPT.md#k-5)) - for example the size declaration in a session's script or the text of a comment - it is made by the
  central executor of ADR-538, or, while ADR-538 §4a keeps a check on content in the session's guest, by the guest
  from a rule and parameters the hub sends; the guest never falls back on a rule of its own.
- Devices of an organization (a customer's own hardware) fall under the rule like platform devices: their settings
  that decide (limits, sizes, intervals) become settings of the device kept by the hub, which the organization's admin
  sets on the platform; the device carries them out.
  This is the simplest reading of the owner's words, listed under
  the open decisions (section 8).

### 2. What counts as a decision

A place where the device, instead of carrying out an instruction, decides one of: `choose` (one of several
alternatives), `rank`, `estimate` (a figure predicted for a decision), `fallback` (another path when the first fails,
also a default when the hub sent no value), `retry-policy` (a schedule or count of its own, not a transport
reconnect), `admit` (accept or refuse work by a rule of its own), `schedule` (when or how often, the order of a
queue, priorities), `measure-decide` (a measurement used locally for a decision), `local-state` (state only this
device holds that changes behaviour), `threshold` (a time limit or threshold that is policy), `elect` (which device
does a shared job), `policy-check` (a business rule applied to content).

### 3. What stays on the device

Only these, each named with its reason in the inventory:

1. the device's own hypervisor, hardware and processes (creating, starting and stopping VMs as ordered, reading the
   device's own measurements, killing a process that exceeds a bound the hub set);
2. the mechanics of reaching the hub, a VM or a process: connection and request timeouts, reconnecting with backoff,
   chunk sizes, buffer bounds that only protect the device's memory or disk;
3. a cryptographic check that protects the device from a dishonest hub (signatures, the verified log; zero trust);
4. a last-line physical interlock: the device refuses an instruction that is physically impossible at this moment
   (not enough free memory or disk for the VM the hub ordered), loudly, with a refusal code the hub records and
   reacts to - never by choosing another way itself.

Measuring and reporting the device's own state is not a decision and stays; using it locally to choose, refuse or
schedule is a decision and moves.
A name that decides nothing at all is no decision either: the name of a protocol,
a format or a parser, and a test vector (the reasons `format` and `test` of section 6).

### 4. How the hub gives the decision

- The hub sends the result, not a rule: the chosen VM, subscription, model, account or golden; the size; the time of
  the next run of a periodic job or the job itself; the retry schedule of an operation as a field of the operation;
  the thresholds as fields of the device's desired state (the flag of ADR-538 P1 is the existing place for the
  desired state of a device).
  A work package adds the field where it is missing and versions the contract as
  `contracts/` requires.
- A device that does not get the field it needs refuses the instruction with `decision_missing <field>` and reports
  it; it does not apply a default of its own.
  While a work package is not built, the device keeps today's behaviour
  (section 6); a package removes the default together with the device's rule.
- An election moves to the hub: the hub names the device for shared periodic work (the measuring device of ADR-090
  §4 and every other "one device per owner" job) and the device does it only when named.

### 5. No silent fallback

Where the device cannot carry out an instruction, it fails visibly: a refusal code in the answer of the instruction,
an event the hub stores and the person can see, and a metric.
A path that today silently takes another alternative
(another subscription, another model, another account, a smaller VM, a later time) is a fallback of section 2 and
moves; the package that moves it replaces the silent path by such a visible failure where the hub's instruction cannot
be carried out.

### 6. The guard

- `tests/platform/test_runner_decisions.py` scans the code of section 1 - `src/agent_runner`, `src/agent_guest` and
  the eighteen legacy modules of section 1 - for the shapes a decision takes: a function named after a choice,
  ranking, estimate, fallback, retry, admission, schedule, election or policy; a numeric module or class constant named
  after a time limit, interval, retry, hold, window, share or threshold (also in the plural), also one bound by tuple
  unpacking, one derived from other names (`3 * POLL_S`, `LINK_WAIT_S`, `math.ceil(...)`) and one that holds a
  schedule of them (a tuple, list, set or dict, or the `len` or `sum` of a name); a `min` or
  `max` with `key=`; a call of `random`, also through an alias or a function imported from it.
  It checks every runner
  setting (`agent_runner.config.NAMES`) as well.
- Every name it finds is listed in one file of `tests/platform/runner_decisions/`: `not-decisions.json` with one of
  the reasons of section 3 why it decides nothing (`transport`, `bound`, `physics`, `crypto` of its list, `format` and
  `test` of its last paragraph),
  `stays.json` with an inventory item of the verdict `stays`, or the file of the work package that holds its item
  (`WP-00.json`, ..., `WP-SUB.json`) for the verdicts `moves` and `removed`.
  A name no file holds fails the suite (a
  new decision); a listed name the scan no longer finds fails as well (a stale entry), so the lists shrink with every
  move.
- Each package file holds exactly as many entries as its `ceiling`, which may only go down: against the merge base
  with `origin/develop` the guard fails when an item has more entries in all package files together than before
  (renaming a name, moving it between packages, a stricter verdict for a name of `stays.json` or `not-decisions.json`
  keep the count; a new package file counts as well).
  Each work package edits
  only its own file, so parallel packages never touch the same file or line of the guard.
  A runner setting of a moved
  or removed item is listed in `WP-00.json`, the package that removes deciding settings from `config.py`, or in
  `WP-32.json` for the credential settings section 6 of ADR-538 refuses at the strip (or in the file of its own item's
  package); no other package edits `config.py`.
  Where an item's name lies in a file another package owns, the item's
  package edits it after the owner's package is merged (`work-packages.md` lists every such pair).
  The one exception to "only
  down" is a decision that exists on the base branch already and that the inventory missed: recording it raises the
  ceiling of its package, and the change names the base commit where it exists and adds nothing else to the device.
- Every module of section 1 has a line in the inventory's module table (an item or `none - <reason>`), and that line
  names every item the allow-lists give the module's names; a new module without a line fails.
- The scan is a net, not a proof: a decision with an innocent name is not found by it.
  The review rule of `REVIEW.md`
  ("A device decides nothing") covers what the scan cannot see.

### 7. Amended decisions

This decision amends every decision that puts a choice, schedule, policy or threshold on the device, in the part that
places it there; what is decided (the rule itself) stays, only where it is decided changes, with the work package of
the inventory that moves it.
This decision adds its status note to the three decisions below now; every other
decision whose placement on the device an item changes (for example ADR-364, ADR-084, ADR-062 and ADR-093, which the
device code cites) gets its note "Amended by ADR-820" from the work package that moves the item, in the same pull
request (an acceptance criterion of every package in `work-packages.md`).
In particular:

- ADR-538 §1: a runner device "takes orders" now also means it decides nothing of section 2; §6: what a runner keeps
  after the strip is limited to section 3 of this decision (the timing of the branch keeper's round, which §6 keeps on
  the runner, moves to the hub as well: the hub names the round, the runner reports when the session is idle).
- ADR-090 §4 (the election of the measuring device among devices): the hub names the device (section 4).
- ADR-390 (the size of a work VM from the script) and ADR-538 §4a (checks on content in the guest): the guest applies
  the rule the hub sends; the limits (`WORKVM_MAX_SIZE` and the defaults) come from the hub.

### 8. Open decisions for the owner

The simplest reading of the owner's words is applied; each can be changed by the owner.

- **D-820-1 The guest counts as the device.**
  The guest agent runs in the VMs of the device, so it is "on the local
  device" and falls under the rule.
- **D-820-2 Transport mechanics stay.**
  Connection timeouts, reconnect backoff, chunk sizes and memory bounds are the
  physics of reaching the hub and are not "logic" in the owner's sense.
- **D-820-3 A last-line interlock stays.**
  The device refuses a physically impossible instruction (section 3 item 4)
  loudly instead of executing it; the hub decides what happens next.
- **D-820-4 Devices of an organization included.**
  Their deciding settings move to the hub as device settings the
  organization's admin keeps there (section 1).
- **D-820-5 Content checks.**
  A decision that needs sealed content is made by the central executor or by the guest from
  a rule the hub sends, not by the hub application, which stays blind.
- **D-820-6 The agent tool in the guest is a client.**
  The copy of `src/agent_platform` the guest runs for a hosted
  orchestrator is the user's client of the hub and falls under E-58, not under this decision (section 1).

## Consequences

- The inventory and its work packages are the plan; each package is its own pull request, removes the entries of its
  own allow-list file and lowers that file's `ceiling`.
- A pull request that gives the device a new decision fails the guard; a reviewer treats a new allow-list entry with an
  item of verdict `moves` or `removed`, or a raised ceiling, as a defect (`REVIEW.md`).
- No behaviour changes with this decision itself.
