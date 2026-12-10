# ADR-626: Device placement follows the real CPU load

Status: Superseded by [ADR-819](819-one-load-score-per-device.md) (2026-12-08, rule E-71): the order of §1, the
placement log of §2, "no stored figure" of §3, the note and the addendum of 2026-12-07 (the runner's refusal, the last
resort) and the simulation no longer apply - a new session goes to the eligible device with the lowest stored load
score, the smallest device ID among equal scores. §4 (the size of a session VM on a small device) stays as
information. The text below is kept as the record of the decision of 2026-12-04. Was: Accepted (2026-12-04), amending
ADR-471 §4 and ADR-075 §3 (the order of the devices).

- [KONZEPT](../KONZEPT.md): [E-50](../KONZEPT.md#e-50), [§3](../KONZEPT.md#k-3), [§7 b6](../KONZEPT.md#k-7-b6)
- Deviates from DESIGN.md: no
- Summary: The hub ranks a device whose CPU load, counted with the sessions it placed there that do not work yet, is over its admission's bound after every device that is not (the last resort and a device catching up still go last; since the note of 2026-12-07 also a device whose work starts wait, between the two), then a device short of memory, and orders the rest by CPU headroom in steps of 20 points before the free RAM, so no device runs far over its bound while another has headroom, without an operator closing VMs; every placement logs why

## Context

Three platform devices on 2026-12-04 (36, 36 and 12 cores; names left out):

| Time | Device A (36 cores) | Device B (36 cores) | Device C (12 cores, 32 GB) |
|---|---|---|---|
| 15:39 | 97 % (bound 94 %), 47 sessions, 26 work VMs | 72 % | 12 %, 0 sessions |
| A's VMs closed by hand | 27 % | 140 %, 107 sessions, 0 free slots, 13 minutes later | 17-20 sessions at 20-31 %, 3 VMs, no slot |

The load is the runner's `cpu_load_pct`, the 1-minute load average per core; the bound `cpu_load_max_pct` is the
admission's (`vm.capacity.host_cpu_ratio`: 34 of 36 cores = 94 %, 11 of 12 = 92 %). Work VMs and test runs - the main
consumers of CPU - run on the device of their session (13-work-vm.md), so the session's placement decides where the
CPU is spent. An operator balanced the devices by hand with `agent-runner vm cordon`: all of A's VMs closed, then part
of them opened again and all of B's closed.

The order of `agent_hub.scheduler.core.ranked` before this ADR: last resort, catching up, the capacity warning
(`capacity_low`: CPU over the bound **or** memory short), the free RAM in steps of 8 GiB from the best device, then
the level (a running VM of the workgroup first), slots, VM memory, device ID. Three faults follow from it:

1. **One bit for two causes, at the bound only.** Below its bound a device's CPU does not count at all: A at 93 % with
   a running VM of the workgroup (level 1) wins against B at 72 % whenever their free RAM is within one VM. Above it,
   A ties with every device that carries the warning for the *memory* - as B does while it has a queue of work VMs
   (`memory_free_mib` less the queued RAM, 2026-12-03) and C with its three VMs - and among those the RAM and the
   level decide again, where A wins (most RAM, a running VM of nearly every workgroup). The 1-minute load of a device
   near its bound also crosses it back and forth between heartbeats, and each crossing below gives A the level-1 win.
2. **The load lags the placements.** The 1-minute load holds a session only once it works and its work VMs run; the
   sessions placed in the last minutes are not in it. A burst of placements on the device that ranks first all lands
   there before its load says it is full: B went from 72 % to 140 % in 13 minutes.
3. **RAM before CPU.** C (32 GB) is always several VM steps behind A and B (hundreds of GB) in free RAM, so it ranks
   last even while idle; it only took sessions once A and B were closed by hand.

## Which signal (analysis)

| Signal | A / B / C at 15:39 | Verdict |
|---|---|---|
| `cpu_load_pct` against `cpu_load_max_pct` | 97/94, 72/94, 12/92 | **Used.** Per core and against each device's own bound, so a 12-core and a 36-core device compare directly; it is the admission's own verdict (`cpu_percents`). |
| Sessions working (`sessions_active`) | 47 / about 35 / 0 | Not as a load: a session costs 0.17 cores on C (about 3.1 cores for 18 sessions, no room for work VMs) and 0.74 on A (34.9 cores for 47 sessions with 26 work VMs); 107 sessions on B were 0.47 each. A count is no load. |
| Work VMs running (`work_vms_running`) | 26 on A | Not as a load: an idle work VM uses next to nothing and a test run all its vCPUs. Their CPU is in the load average. |
| Sessions placed that do not work yet | (hub: `hub.session` states `requested` … `prompt_delivering`, `resuming`) | **Used** for what the load does not hold yet: each counts 0.75 cores (`SESSION_LOAD_PCT`, A's measured 0.74 rounded up) over the device's `cpus`: 2.1 points on 36 cores, 6.3 on 12. They are the hub's own rows, so a placement counts at once - within a re-scheduling round as well (`reschedule.booked`). A main session that started without a first prompt and waits in `prompt_delivering` for the person ([KONZEPT E-56](../KONZEPT.md#e-56), the watchdog's `at_terminal`) is left out: its start is done, however long the person takes to type; it counts again once a prompt waits for its delivery (`load.starting`). |
| A longer smoothing (e.g. 5 minutes) | - | **Not used.** The 1-minute load is already an exponential average over about a minute; a longer one reacts later and lets more placements land on a device that is already full - the lag of fault 2 grows. A smoothing at the hub needs a history across heartbeats, which a restart of the hub loses and two hubs would hold differently: the order would no longer follow from the current inputs alone. |

What jitters is held off by steps, not by a time average: the headroom counts in steps of 20 points measured from the
best device - the device with the most headroom among those that tie on the keys before the step (last resort,
catching up, CPU over, memory short; section 1; the RAM step likewise among those that also share the CPU step), so a
device that already lost on such a key, such as an idle small
device short of memory, never moves the steps of the others. A device within 20 points of the best one ranks alike
with it, and there the RAM and the level decide (a running VM of the workgroup, no new VM elsewhere), as with the RAM
step of ADR-471. One session moves a device of 36 cores by about 2 points, so a device in the best step leaves it only
after about ten sessions more than the best device. Two devices further down can still sit a few points apart on either
side of a step boundary and rank one step apart; that only orders devices that already lost to the best step.

**Where.** In the hub's order, which knows every candidate; the runner knows only itself. Since the addendum of
2026-12-07 (below) the runner also refuses a new main session while its host is over its CPU bound or short of really
free memory, also into a running VM, and admits the task's attempt that the hub sends back as its last resort: the
hub's view lags a heartbeat, and a running VM's room check measures that VM only.

## Decision

### 1. The order

`ranked` sorts the usable candidates by, the first key that differs deciding:

1. last resort (level 4) after all others - unchanged;
2. catching up after not - unchanged;
3. **CPU over the bound** with the starts in flight (`Candidate.cpu_over`) after not;
4. **memory short** (`Capacity.memory_short`, the memory half of the warning: one of its memory reasons `memory`,
   `promised`, `queued` or `slots` of `Capacity.reasons`) after not;
5. **CPU headroom** (`cpu_load_max_pct - cpu_load_pct - ceil(starting x 75 / cpus)`) below the best device's, in
   steps of 20 points (`CPU_STEP_PCT`);
6. free host RAM below the best device's in steps of 8 GiB (ADR-471);
7. level, free slots, free VM memory, device ID - unchanged.

Each step is measured from the best device among the candidates that tie on every key before it, not among all of
them (`core._keyed`): key 5 within those that tie on keys 1-4 (`core._group`), key 6 within those that tie on keys 1-5.
A step only ever compares such devices. For the RAM step of ADR-471 this changes the reference when a device that is
the last resort, catching up, over its CPU bound, short of memory or a CPU step behind has the most free RAM; before,
such a device could split two devices within a few GiB of each other into two steps, and a new VM started for them.

A runner that does not report its load and bound counts as on its bound (headroom 0, not over); one without `cpus`
adds nothing for its starts. A device a person chose (`placement`) is the only candidate, so the order does not apply;
the reasons for waiting, the refusal path (level 4, `refused`), the keys rule (`keys_pending`) and the inbox catch-up
are unchanged, and the result still follows from the inputs alone (no clock, no randomness).

So among the devices that are not the last resort and not catching up (and, since the note of 2026-12-07, whose work
starts do not wait), level 1 never wins on a device over its CPU
bound while another such device is under its own. When every such device is over its bound, the CPU step still
applies among them: the device with the most headroom (the least over its own bound) and every device within 20 points
of it rank alike, and among those the RAM and the level decide. Keys 1 and 2 stay first on purpose (the catch-up rule is kept unchanged; since the note of 2026-12-07 the
key of a device whose work starts wait stands between them): a device that is catching up goes after every device with
room that is not and whose work starts do not wait, also one over its CPU bound, and is still chosen when no other such
device has room; that window ends with the device's next pull after it connects.

### 2. The placement log

Every placement writes `scheduler.placed session=<id> device=<id> level=<n> new_vm=yes|no
cpu=<reported>+<starts_pct>/<bound> starting=<n> memory_free_mib=<n> passed_over=<device>:<key>,...`
(`Placement.detail`, `agent_hub.sessions.lifecycle.place`): `<starts_pct>` is the percentage points the device's starts
in flight add (`starting` is their number), `memory_free_mib` the free host RAM the order uses
(`Capacity.host_free_mib`: the reported `memory_free_mib` less `memory_queued_mib`), and for every other usable device the first key of section 1 it lost on
(`cpu_over`, `memory_short`, `cpu_step`, `ram_step`, `level`, ...). The text is not part of the decision. The line
is written at INFO on the logger `agent_hub.scheduler`; uvicorn's logging configuration sets up only its own loggers,
so the hub adds that logger at INFO on uvicorn's `default` handler (stderr) to the configuration it passes to uvicorn
(`agent_hub.cli.log_config`). Every other logger of the hub keeps Python's default (warnings and errors only).

### 3. No stored figure changes

The order is computed at every placement from the current capacity and session rows; nothing is stored under the old
order (no samples, no history), so nothing needs converting. The device lists keep `capacity_low` as before
(`Capacity.low`, the runner's rule).

### 4. The size of a session VM on small devices

A session VM serves one workgroup. C (32 GB) holds three VMs of 8 GiB (budget 28 GiB above the 4 GiB reserve, 8.2 GiB
per VM with its host share), so it serves three workgroups at once whatever its CPU: on 2026-12-04 it took 17-20
sessions at 20-31 % of its cores with no slot free. Measured use: about 11 GB on the host for a VM of about 17
sessions (0.65 GB per session with the guest's own share), 0.35-0.51 GB per session in the guest (2026-11-26,
05-runner.md §3.3.1). A VM of 2 vCPUs takes 4-5 sessions at 85 % (0.39 cores per session, §3.3.2), about 3 GB - a VM
of 4 GiB holds them. So the VM could be smaller on a small device: 2 vCPUs and 4 GiB on C give six VMs, six
workgroups at once with the same sessions per core.

This ADR does not derive the size from the device: the size is one runner setting per device (`VM_CPUS`,
`VM_MEMORY_MIB`), a change applies to new VMs only (05-runner.md §3.3.2), and the client decided on one small size
(2026-11-27). An operator may set 2 vCPUs and 4 GiB on a device whose RAM holds fewer than six VMs of the default size;
05-runner.md §3.3.2 says so. A size the runner derives itself stays open until measurements of such a device show the
sessions per VM.

## Simulation

`tests/platform/hub/scheduler/test_balance.py` runs the case above through the real `choose`: A 47 sessions, B 35, C
none; each session 0.74 cores once it works, two ticks after its placement; one new session of the next of 14
workgroups per tick and the oldest session ending; a runner that takes a session on a VM of its workgroup with room
(9 sessions per VM) or starts a VM in a free slot under its CPU bound, else refuses (the hub then places the attempt
elsewhere); the free host RAM is what the VMs really use (512 MiB per VM and 640 MiB per session, the measurement of
section 4), not what they were given; 120 ticks. The same world placed by the order before this ADR (the `core.py` of
develop at the base of this change, run with the same script) and by the order of this ADR:

| Figure (ticks 30-119 unless named) | Order before | This ADR |
|---|---|---|
| Worst load over the bound, any device | +3 points (B at 97 %) | -9 points (none over) |
| Ticks in which a device was over its bound while another had 20 points of headroom | 43 | 0 |
| Highest load A / B / C | 81 / 97 / 0 % | 81 / 85 / 56 % |
| Sessions placed on A / B / C (all 120 ticks) | 45 / 75 / 0 | 44 / 60 / 16 |
| First three sessions (A over its bound at 95 %) | B, B, B | C, C, C |
| VM starts / refusals / sessions left waiting | 2 / 0 / 0 | 7 / 0 / 0 |

Before, C (32 GB) never got a session: it is several VM steps behind in free RAM, and A and B never carried the
warning long enough to fall behind it. With this ADR C takes work while it has the most headroom, and the seven VM
starts (five more than the two of the order before, both on A) are four on C and three on A, each for a workgroup that
had no VM on that device - the trade of section "Consequences". The test
asserts the result of this ADR (no imbalanced tick and at most 2 points over a bound from tick 30, the first sessions
on C, nothing waiting, the same trace on every run) and that an order without the CPU has more imbalanced ticks.

## Consequences

- No operator step balances the devices any more; `vm cordon` stays for a VM that must drain.
- A workgroup may get a VM on a second device when the first device is a step of CPU headroom behind: one VM of 8 GiB
  for at least 20 points of CPU, the same trade as the RAM step of ADR-471.
- The hub reads the starts in flight of the candidate devices with one more query each time it reads the candidates
  (`load.candidates` calls `load.starting`),
  and routes the prompts of the tasks whose main session waits in `prompt_delivering` to leave out one waiting at its
  terminal.
- A lag remains after the start: a session counts as starting only until it reaches `working`; the 1-minute load
  average shows it about one to three minutes later, and its work VMs start later still. In that window the session is
  counted nowhere. It is bounded: 0.75 cores is about 2 points on 36 cores, so it takes about ten sessions in that
  window to move a device by one step, and the runner's admission still starts no VM over the CPU bound (05-runner.md
  §3.8). The simulation makes the load appear when a session starts working, so it does not model this window. Counting
  a session for a fixed time after `working` would close it with the hub's `now` as an input; it is left out until
  the placement log shows such a burst.

## Not chosen

- **The load alone, without the starts in flight:** fault 2 stays (B: 72 % to 140 %).
- **A per-session figure from each device** (its load over its sessions): C's 0.17 cores per session would make it look
  cheap because it has no room for work VMs, not because its sessions are.
- **A weighted sum of CPU and RAM:** a weight is a number without a measured reason; the steps keep each resource
  explainable in the log.

## Note (2026-12-07): a device whose work starts wait

[ADR-471](471-platform-devices-serve-every-organization.md) addendum of 2026-12-07 adds one key right after the last
resort: a device whose fresh VM start queue holds a work start that had waited longer than 60 s (`work_waits`) goes
after every other device with room. The first keys are therefore last resort, work starts wait, catching up, CPU over,
memory short, and the CPU and RAM steps are measured among the devices that tie on all of them; where this ADR says
"the last resort and a device catching up" go last, a device whose work starts wait goes with them, between the two.

## Addendum (2026-12-07): no new session on a device over its capacity, also not into a running VM

**Finding.** At 17:15 UTC a platform device of 12 cores and 32 GB reported `cpu_load_pct` 95 over its bound of 92,
`memory_free_mib` 0, `vm_slots_free` 0 of 3 and `capacity_low` - and ran 55 sessions, while two larger devices ran 33
and 87 sessions at 36-38 %. Tasks restarted that day landed on it three times.

**Hub.** This ADR's order (section 1, with the key of the note above) already ranks such a device after every usable
device that is not over its capacity, whatever their levels: `cpu_over` and `memory_short` (keys 4 and 5) come before
the level, so a running VM of the workgroup (level 1, whose room the hub counts as unbounded) does not win on a device
over its capacity. It still ranks before a device that is the last resort (key 1, level 4: it refused the workgroup
and has no free slot), whose work starts wait (key 2) or that catches up on its inbox (key 3), so it wins when every
other usable device is over its capacity too or is one of these, when it is the only candidate, and when it is chosen
(`placement`). Every path that chooses a device for a main session uses this order (`core.choose`): a new
task, a follow-up after a stop, the next attempt after a refusal (`sessions.retry`), re-scheduling
(`scheduler.reschedule`, which books its starts in flight) and the device failover (`failover.sweep.target`); a
subagent follows its parent's device and is not placed by it. `tests/platform/hub/scheduler/test_over_capacity.py`
pins this with the finding's figures. Before this ADR the order ranked by the warning and the free RAM, where a running
VM of the workgroup could still win on such a device; this ADR was merged at 16:49 UTC of the same day, so the
restarts of the finding were placed by the old order or by the new one within a heartbeat's lag.

*Changed 2026-12-08 by ADR-631 section 7 (implementation step 4, #675): with `AGENT_HUB_CAPACITY_MOVE` on, a new
subagent is placed by `agent_hub.operations.placement.device_for` from this order's candidates: its parent's device
while it is not short and has room, else the first other device with room, else its parent's device.*

**Runner.** What the hub cannot see, the runner refuses: the hub's view lags the device's heartbeat (15 s), and a
running VM's room check measures that VM only (05-runner.md §3.3.1), never the host. So a new
main session (not a subagent, not a resume, not the restart of a failed start, not a test task's own VM) passes the
host's check before any VM is chosen (`vm.lifecycle.VmManager._host_gate`, 05-runner.md §3.3): while the admission
would refuse a session's VM for the CPU (`Admission.cpu_ok`, the verdict the heartbeat reports as `cpu_load_pct` over
`cpu_load_max_pct`) or less than a tenth of the RAM above the reserve is really free (`Capacity.measured_short`, the
hub's reason `memory`), it is refused `capacity_exhausted` (`host_cpu`, `host_memory`) with the hold of every refusal.
The hub then places the next attempt as after any refusal (ADR-049): the device counts as `refused` for the workgroup,
so it is level 4 or needs a free slot. The promise (`promised`) and the queue (`queued`) do not refuse a session into a
running VM: they bound new VMs only, which the admission already judges. A start placed on a running VM holds a core
like a boot (`Admission.booting`, `START_S`), so the check of the next new session counts it as a start in flight.

**Every device over its capacity.** The hub still places the session (keys 4-6 rank the devices that are least over
first), and the runner refuses the task once per device. When the hub sends the attempt right after such a refusal
back to that device, the hub found no better device: that is the last resort, and the runner places it as without the
check and logs `vm.host_last_resort`. "Right after" is read from facts that exist (`vm.records.refused_before`): the
task's newest other main session on the device ended `failed` without a VM, and the hub's `resume_from` of the new
session - the newest earlier main session of the task that was not refused for capacity before it worked - is absent
or older than that refusal (session IDs are the hub's UUIDv7, ordered by creation). Every attempt of a row of
refusals carries the same `resume_from`, because the hub leaves refused attempts out of it; a session that ran after
the refusal - on any device, a follow-up days later - is newer, so an old refusal lets no later session through. No
age and no hold in memory decide: the hold (`REFUSAL_HOLD_S`, 120 s) could run out before the hub's next attempt
(`AGENT_HUB_REFUSAL_HOLD_SECONDS`, after three refusals in a row, may be set up to a day) or end with a restart of the
runner. With every device over its capacity the hub tries three attempts at once and then one per hold; each device
refuses the task once, and the first attempt that comes back to a device that refused it is admitted, however long
the hub waited - so no task is refused for ever, and a device back under its bound takes the task at once. One case
stays open: the hub names no `resume_from` while the task's previous main session had not ended when the new one was
created (a failover successor); then an older refusal of the task on that device would admit it once. A chosen device (`placement`) is the only candidate: a device over its
capacity refuses its task once, and the next attempt the hub places there (at once as level 4 with a running VM of the
workgroup, else after the device's next heartbeat) is admitted. An organization's own devices follow the same rule.

**Not changed.** A running session, a follow-up prompt to a live session, the resume of a suspended session on its own
VM and the subagents of a running parent are not refused: they are tied to their VM or device (05-runner.md §3.3
step 1, ADR-075 addendum 9), and moving them off a device short of room is ADR-631's subject. The hub's order is
unchanged, so this addendum works with every pending change to its keys.
