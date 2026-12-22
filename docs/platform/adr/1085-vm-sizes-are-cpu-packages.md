# ADR-1085: VM sizes are CPU packages - 1 core and 2 GiB, offered as 1, 2, 4, 8 or 12 cores, and every request names the cores

Status: Accepted (2026-12-14; rule E-84 of the owner, the details decided by the coordinator of the task on the owner's order „eigenständig arbeiten und selber entscheiden“).
Amends ADR-390, ADR-364, ADR-080, ADR-062, ADR-085, ADR-817, ADR-1010, ADR-059, ADR-538 and ADR-820 where they state a VM size as a rule (section "Amended decisions").

- [KONZEPT](../KONZEPT.md): [E-84](../KONZEPT.md#e-84), [E-79](../KONZEPT.md#e-79), [E-78](../KONZEPT.md#e-78), [E-15](../KONZEPT.md#e-15), [Idee 46](../KONZEPT.md#k-idee-46), [A25](../KONZEPT.md#a-25)
- Deviates from DESIGN.md: no
- Summary: Every Lima VM the hub hands out has N packages of 1 CPU core and 2 GiB RAM, taken from the size table of its device class (sold class M6: N = 1, 2, 4, 8 or 12; operator's class M5: 1, 2, 4, 8 or 16); every request states the integer `cpus` (API, guest tools, CLI `--cpus`, web, `.agent/ci.json`, `agent-resources` declarations),
  memory follows as 2048·N MiB (in class M6 the 12-core size gets all the RAM of the device's VM budget) and disk as 15·N GiB, given free with every core and never overbooked on a device of class M6.
  Any other input is refused with `vm_size_invalid` and one fixed sentence; the size names `standard`, `large`, `xlarge` and `session` remain only in stored history and in the translation of old device settings.
  The session VM takes the cores of its workgroup (`session_vm_cpus`, 4 for every existing workgroup); a price list of 0.072 USD per package and hour (with 10 % referral included) is added but not put in force.
  The one catalogue of the offered sizes is `contracts/vm/packages.json`, read by hub, runner, CLI, web and the public page; this pull request adds the public hub route `GET /v1/public/vm-offers` with the offers, their prices and the cost calculation, and a separate pull request builds the page, which sells autonomous agents in high numbers.
  These figures are those of device class M6, the only class sold; the operator's own devices form class M5 with its own size table (1-8 cores at 2 GiB per core, 16 cores with 48 GiB, disk 15 GiB per core since the addendum of 2026-12-19, 15-240 GiB, handed out several times over as today, without the disk-sum check), never charged and never offered to other organizations,
  but its consumption is computed in USD with the hub's market prices like every consumption, and the hub derives the class from the device the work runs on (D15).

(Numbered after its pull request, `adr/README.md`.)

## Context

The owner, 2026-12-14 ([E-84](../KONZEPT.md#e-84), quoted there in full): the money is earned by renting Lima VM capacity, the central hub is free of charge, RAM and CPU are coupled, the largest package sold is 12 cores and 24 GB, and „agent hub soll nur noch diese 12 Möglichkeiten anbieten […] auch alle LIM VM die Agent Hub vergibt“.
„neu muss beim anfordern einer vm immer angegeben werden wieviel cpu man will, der rest ergibt sich dann von selbst, Session-VM , Arbeits-VM, oder CI Läufe für Github wird alles identisch behandelt, keine unterschiede in diesem Punkt!“
The price is 0.072 USD per package and hour, calculated as the owner ordered: „ich will keinen überschuss im ersten jahr, ich will es so kalkuliert dass die geräteb beschaffung plus verbrauchter strom 1 jahr = einnahmen bei 25% auslastung verkauft“, and „wir zahlen 10% Refferal“; asked how the price should deal with the 10 % leaving the revenue, the owner chose 0.072 USD (D11).
Overbooking is explicitly not yet ordered.
The disk, the same day: „der festplattenplatz wird analog dem ram gratis zur cpu dazugegeben“ (D3).
The offered sizes, the same day (D1): „sowas wie 11 CPU oder 9 wird eh niemand kaufen, bitte das angebotauf die sinnvollen grössen reduzieren.“
The public page, the same day: „bitte auch die agent.dfx.swiss page so ergänzen mit diesen 12 Angeboten und schreiben was man bekommt ans CPU, RAM und Speicher“ (D14).
On the sentence „Das Verkaufsargument ist Parallelität, nicht der Preis.
Auf einem Laptop laufen eine Handvoll Agenten, auf der Plattform Dutzende gleichzeitig und rund um die Uhr, vom Handy aus steuerbar und für das Team sichtbar.
Wer so arbeiten will, hat lokal keine Alternative.“ the owner wrote: „das hast du korrekt erkannt! wichtig: stell sicher dass agent.dfx.swiss auf der website exakt das als vorteil verkauft und präsentiert“; and: „das können wir im marketing nutzen! bereits ab 0.065 USD pro Stunde nutzbar, im sekundentakt abgerechnet“ (D14).
On the Mac mini: „ein macMini kostet gleich viel wie das 12 Kern CPU VM“ (D11).
On the calculator: „wir sollten auf der webiste auch einen kleinen rechner haben wo man auswählen kann wieviel ram ein agent braucht und dann kann man sich ausrechnen was es kostet welche anzahl von ki agenten autonom laufen zu lassen. wichtig: wir vermarkten vor allem autonome agenten die man in hoher stückzahl laufen lassen kann“ (D14).
On what the page sells (verbatim in [E-84](../KONZEPT.md#e-84)): AI agents in the cloud that can use a whole Mac mini, rented as a Mac mini, or request an Ubuntu VM, so they work autonomously with the environment they need and scale beyond local hardware (D14):
„Es geht hier darum, Agenten einfach laufen lassen zu können in hoher Zahl mit hoher Zuverlässigkeit, die alles besitzen, was sie brauchen, um arbeiten zu können.“
On device classes (D15): „ok, klarer Plan: wir machen verschiedene M Klassen.
Bei M6 ist es wie bereits besprochen.
Bei M5 machen wir ein anderes Ratio das auf unsere geräte optimiert ist“ and „für andere Teams verkaufen wir ausschliesslich M6 Leistung, die M5er bleiben dfx workspace geräte die nicht verrechnet werden“.
Corrected the same day: „doch preis musst du trotzdem setzen, jedes mal wenn Leistung verbraucht wird muss immer ein Verbrauch erreichnet werden! auch wenn er nicht bezahlt erden muss, es muss immer ein Verbrauch mit USD Equivalent errechnet werden“; asked with which price, the owner chose the market prices already stored in the hub.

What was built before this decision:

- Work VMs, test runs and CI checks knew three named sizes, `standard` 4 cores / 8 GiB / 50 GiB disk, `large` 8 / 16 / 100 and `xlarge` 16 / 32 / 200 (ADR-390 §3, ADR-364);
  `xlarge` does not fit on an M6 Mac mini with 32 GB ([E-79](../KONZEPT.md#e-79) point 2), and the `platform` check of this repository ordered it.
- A request without `size`, every implicit start of `workvm_exec` and `workvm_browse`, every browser VM and every login VM was `standard` (ADR-390 §5, runner-logic-inventory WV-01).
- A device capped work VMs with `WORKVM_MAX_SIZE` (default `large`, WV-02, MI-06).
- The session VM of a workgroup had the size of the device's settings `VM_CPUS`, `VM_MEMORY_MIB` and `VM_DISK_GIB` (default 4 / 8192 / 20, MI-01, VM-14), whatever the workgroup needed.
- The price list of 2026-11-24 priced runtime per hour and size name (`session`, `standard`, `large`, `xlarge`, `default`; [ADR-062](062-prepaid-credit-and-usage-billing.md)).

So the customer could not order a size outside three names, a VM without a request got a size nobody chose, and two devices with different settings gave the same workgroup different session VMs.

## Decision

Each decision names its reason.

### D1 - The only size input is the integer `cpus`, a size of the class table

The sizes are one table per device class in the catalogue `contracts/vm/packages.json`, which the owner can change; no other place keeps its own list.
Class M6, the only class sold, has N = 1, 2, 4, 8 and 12 cores, nothing else on any path; class M5 has 1, 2, 4, 8 and 16 (D15).
Reason: the owner's order („sowas wie 11 CPU oder 9 wird eh niemand kaufen, bitte das angebotauf die sinnvollen grössen reduzieren.“); 4, 8 and 16 cores are the sizes used today (16 becomes 12, the largest that fits the device), measured standard CI runs need 2 cores, and 1 core is the entry size for „ab 0.072 USD pro Stunde“.
This replaces the first version of D1, which offered every N from 1 to 12.

Every place that asks for a VM takes the number of CPU cores N as the integer `cpus`, a size of the table of the device's class: the API (`workvm.request` and `test.run` field `cpus`), the guest tools of a session, the CLI (`--cpus`), the web, the checks of `.agent/ci.json` (key `cpus`) and the declarations of ADR-390 (`agent-resources: cpus=N [memory=<2N>GiB] [disk=<15N>GiB]`).
The names `standard`, `large`, `xlarge` and `session` are removed from every input.
Where memory or disk is still an input (a declaration), it must be exactly the memory and disk of that size in the class table; the disk is never chosen on its own (D3).
There is no rounding, no fallback and no default for a request.
Reason: the owner's words („immer angegeben werden wieviel cpu man will, der rest ergibt sich dann von selbst“); one input in one unit cannot be misread, and a rounding or default would hand out a size nobody ordered.

### D2 - One error code with one fixed sentence

Every refused size answers `vm_size_invalid` with one fixed sentence that names the offered sizes, followed by exactly one reason (a missing size, a number of cores that is not offered, RAM or disk that does not belong to the size, or a size name).
The sentence is the `message` of the catalogue `contracts/vm/packages.json` and the `SENTENCE` of hub, runner, guest, CLI and web, word for word the same in all of them; it names the size table of class M6, the class sold.
Where the device's class is known (the runner), a number its class does not offer is `cores not offered on class <class>: <value> (offered: <sizes of the class>)`, so a member of the operator's organization on a device of class M5 learns its real sizes.
The reasons are `cores missing`, `cores not offered: <value>`, `RAM <value> does not follow from the cores`, `disk <value> does not follow from the cores` and `size names are gone: <name>`; the hub's API names them as `detail.reason` `cores_missing`, `cores_not_offered` and `size_name` (it takes no RAM or disk as an input).
It reads „A VM size is one of 1, 2, 4, 8 or 12 CPU cores; RAM is 2 GiB per core: 1/2, 2/4, 4/8, 8/16 or 12/24 (cores/GiB).“ and names only what a VM gets today; the RAM of the device's VM budget for 12 cores enters it with the follow-up that builds it ("What stays open").
Until 2026-12-14 the sentence was „A VM size is the number of CPU cores, 1 to 12; RAM is twice the cores in GiB: 1/2, 2/4, 3/6, 4/8, 5/10, 6/12, 7/14, 8/16, 9/18, 10/20, 11/22 or 12/24 (cores/GiB).“
with the reasons `cores out of range: <value>`, `RAM <value> is not twice the cores` and `disk <value> is not 15 GiB per core`, which no longer fit the size tables of D15.
It names no disk on purpose: the disk is never an input of its own (D3), so only a declaration that names a disk other than that of its size can be wrong about it, and a reason says so.
Reason: the same mistake gives the same answer in API, tools, CLI, web and CI, and the sentence lists the whole offer, so the caller corrects the request in one step.

### D3 - Memory, disk and price follow from N

In class M6 a package is 1 core, 2 GiB RAM and 15 GiB disk: `memory_mib` = 2048·N for N = 1, 2, 4 and 8 (2, 4, 8 and 16 GiB RAM), and `disk_gib` = 15·N (15, 30, 60, 120, 180 GiB).
Class M5 has its own table (D15).
The one exception, in class M6 only: the 12-core size gets all the RAM of the device that is available to VMs, taken from the device's real VM budget (a Mac mini M6 has 28 GiB today), and occupies a whole device; its disk stays 15·12 = 180 GiB and its price 12 × `per_package_hour`.
The owner's words: „wir sollten die regel ändern, wer 12 Kerne kauft bekommt allen RAM“.
Reason: a customer who buys all the cores of a device gets the device, and RAM no other VM can use is not left idle; the sizes 1, 2, 4 and 8 keep 2 GiB per core, so the price of 0.072 USD per core and hour and the rest of the offer do not change.
The disk follows from the cores, is never chosen on its own and has no price of its own.
Disk is not overbooked on a device of class M6: the sum of the disks of the VMs such a device hands out must fit on the device (class M5: D15).
A clone never has less disk than the base it is cloned from, because Lima can grow the disk of a clone but cannot shrink it (13-work-vm.md §2).
The owner ordered on 2026-12-15: „eine bestehende Platte nie verkleinern (Grösse = max(vorhandene, verlangte))“.
So the clone base of a work VM has the smallest disk of the device class's table, and each clone grows it to exactly the disk of its cores.
A base cannot be smaller than the exported disk of its work image, because Lima creates no disk smaller than its source image.
A work image built with 50 GiB (before the addendum of 2026-12-19, which builds it with 15 GiB) gives a work VM whose cores give less its 50 GiB.
That larger disk is the owner's decision for this case, not a deviation: „eine bestehende Platte nie verkleinern (Grösse = max(vorhandene, verlangte))“.
With the 15 GiB work image of that addendum the bases follow the class minimum, so every clone gets exactly the disk of its row.
The disk checks reserve the disk a clone really gets, and its row records it.
Reason: the owner's order „der festplattenplatz wird analog dem ram gratis zur cpu dazugegeben“.

Why 15 GiB per package (measurements on the platform's Mac mini M6 on 2026-12-14):

- the device's 256 GB SSD gives about 245 GB = 228 GiB;
- session VMs used 8.5 to 12.4 GB of their 20 GiB disks, and work VMs had 50 GiB;
- 12 packages × 15 GiB = 180 GiB leave 48 GiB (about 52 GB) for macOS, the images and the runner;
- 15 is the largest whole number with a safe margin: 16 GiB per package would leave 36 GiB, no room for a macOS update;
- 20 GiB per package (240 GiB) would not fit.

Consequence: a session VM, which had 20 GiB, now gets 15 GiB per core (4 cores = 60 GiB), and a work VM of 4 cores gets 60 GiB instead of 50, one of 8 cores 120 instead of 100, and the largest 180 instead of the 200 of the former `xlarge`.
So the sum of the disks on a device grows, and fewer VMs may fit on a device than before.
That is the owner's rule, not overbooking.

Addendum of 2026-12-15 (task 01a27a11): the booking follows the real disk of the VM volume.
The defect: after the runner update to 248559d9 every VM of guest 0.69.0 counted as unsupported, so every new session needed a new VM.
On the platform's Mac mini (228 GiB volume) the booking left 8 GiB for a new VM of 60 GiB, although 119 GiB were really free (`vm.slot_refused ... reason=disk`).
The stopped VMs of the unsupported guest are never started again, yet each kept its whole nominal disk booked.
The owner's words: „Plattenbuchung an der realen freien Platte ausrichten, abgelehnte Kinder auf ein anderes Gerät legen bzw. erneut versuchen, und der Session einen klaren Grund melden“.
The rule: a VM that may grow - in the pool, assigning, running or stopping - books its whole disk, as before.
A stopped workgroup VM cannot grow, so it books only the GiB its instance really allocated on the volume (the blocks of its sparse disk, `vm.capacity.booked_disk_gib`), never more than its disk.
Its restart books the rest of its disk and is checked against the room like the disk of a new VM (`VmManager._restart_disk`), so a running VM always has room to grow to its whole disk.
The sum of what every VM books therefore stays within the volume less `HOST_DISK_RESERVE_GIB`, and the device is never filled beyond its volume.
A VM whose instance cannot be measured books its whole disk.
The check that the volume really has the new VM's disk free (`disk_free_mib`) stays as it is.
Work VMs, which the work VM area stops and starts itself, keep booking their whole disk.
Reason: the device measures what it really holds (ADR-820), and a disk nobody can ever use again no longer refuses a new VM.
D3 and this addendum are replaced on every class by the addendum of 2026-12-19 on the measured disk (#1855).

### D4 - Old names only for history and device configuration

The old names are read in two ways, never as a request.

Stored history keeps what a VM of the name really had: `standard` 4 cores / 8 GiB / 50 GiB disk, `large` 8 / 16 / 100, `xlarge` 16 / 32 / 200 (`agent_hub.vm_size.HISTORY_CAPACITY`, `agent_runner.vm_size.history_cpus`).
An old device setting (`WORKVM_MAX_SIZE`) and, during the transition, a check of `.agent/ci.json` (D10) are translated into a size of today by the `legacy_names` of the device's class:

- class M6: `standard` = 4 cores, `large` = 8, `xlarge` = 12 (the largest size of M6; 16 cores give no size there);
- class M5: `standard` = 4, `large` = 8, `xlarge` = 16.

This repository's checks keep their names in this pull request; its CI device is of class M5, so `xlarge` stays 16 cores (D10).
Note of 2026-12-14: since #1173 the checks name `cpus` (`platform` 8, `legacy` 8, `static` 4, `web` 8), sizes every class offers ([E-78](../KONZEPT.md#e-78)).
Reason: stored records and device files written before this change must stay readable with what they had, and a translated name gives the nearest size its class allows.

### D5 - The session VM takes the cores of its workgroup

The hub keeps the workgroup field `session_vm_cpus`, a size its organization may order: one of the class sold (M6) for every organization, and for an organization that owns devices of another class (the operator's workspace) also that class's sizes (D15).
The scheduler places the workgroup only on a device whose class offers that size (D12, whatever the switch `vm_classes`).
The migration sets 4 for every existing workgroup (today's device default 4 / 8); creating a workgroup requires it, the web form is prefilled with 4, and a workgroup admin can change it.
The hub sends `vm_cpus` with each session placement, and the runner creates a new workgroup VM with exactly that size.
A running workgroup VM keeps its size until it is replaced.
Reason: the session VM is shared by the sessions of a workgroup, so the workgroup is the requester that states the cores; a size from the device's settings would let a device decide (E-76) and give one workgroup different sizes on different devices (E-78).

### D6 - Warm pools are prepared at a fixed N

A request takes a pool VM only when the pool VM has the same N; otherwise it gets a fresh clone.
The session pool and the golden image use the device setting `VM_POOL_CPUS` (default 4), which replaces `VM_CPUS` and `VM_MEMORY_MIB`.
An old `VM_CPUS` / `VM_MEMORY_MIB` pair is translated when it is a size of a class table (cores and memory of one row).
Otherwise (for example the 12 cores with 8 GiB of the Mac Studios) the runner starts all the same with `VM_POOL_CPUS` = 4 and warns at every start (`runner.config_size_replaced`) until the operator sets `VM_POOL_CPUS`.
No runner refuses to start at the update (owner's order of 2026-12-14); this replaces the first version of D6, which refused the start.
The work VM pool keeps the constant 4.
Reason: a pool is prepared before any request exists, so its size is no request; a pool VM of another size would hand out a size the requester did not state.

### D7 - `WORKVM_MAX_SIZE` becomes `WORKVM_MAX_CPUS`

The device's cap of work VMs is `WORKVM_MAX_CPUS` (default 8, today's default `large`).
Admission, capacity and slots are unchanged.
Reason: a cap in the unit of the input; the default keeps today's behaviour, and the change of admission and placement is not part of the order (out of scope: overbooking, capacity, placement).

### D8 - Agent VMs: the request or its declaration names the cores

`workvm.request` and `test.run` require `cpus` unless the command's declaration names `cpus`.
The implicit start of `workvm_exec` and `workvm_browse` needs `cpus` or a declaration; without either it is refused with `vm_size_invalid` (D2).
This replaces ADR-390 §5 („no declaration -> standard“).
When both are given, the larger counts and is recorded with its reason.
A VM never shrinks; a declaration larger than the VM replaces it as ADR-390 §4 describes.
Reason: the owner's rule that every request states the cores; a silent `standard` was exactly the default the rule removes.

### D9 - Browser VM and login VM: 4 cores, named at the request site

The platform browser VM and the login VM are requested with N = 4, written at the place that requests them.
Reason: they are requested by the platform for itself, and naming N there makes them requests like every other one, with today's size.

### D10 - CI names the cores of every check

Every check of `.agent/ci.json` names `cpus`, a size of the table of the class of the device that runs it.
During the transition a check may still name a former size `size`: the runner reads it by the `legacy_names` of its device's class (class M6: `standard` 4, `large` 8, `xlarge` 12; class M5: `standard` 4, `large` 8, `xlarge` 16), and the controller logs a deprecation notice for it (`ci.definition_deprecated`).
A check names cores that the class of the device running the CI offers: a refused size names that class and its sizes (`cores not offered on class M5: 12 (offered: 1, 2, 4, 8, 16)`), while the fixed sentence of D2 stays the offer of the class sold.
This repository's own `.agent/ci.json` keeps its former names in this pull request (on M5 `xlarge` is 16).
Note of 2026-12-14: pull request #1173 switches it to `platform` 8, `legacy` 8, `static` 4, `web` 8, sizes every class offers, so every check runs on any runner device ([E-78](../KONZEPT.md#e-78)).
The CI controller's keys are `cpus` and `build_cpus`; old names in a device's controller file are translated with a warning (D4).
The RAM of a handover is 2048·N MiB, and the hub's memory hint `HINT_MIB` is 24576 (the largest package).
Reason: a CI run is treated like every other VM („CI Läufe für Github wird alles identisch behandelt“).

### D11 - Price per package and hour

The price list format gets `runtime` = `{"per_package_hour": {"M6": 0.072}, "mac_packages": 12, "mac_minimum_hours": 24}`: the package price is keyed by device class and names only a class sold (D16); a bare number is read as the price of M6.
The dedicated Mac ([ADR-325](325-dedicated-mac.md)), a whole Mac mini, costs per hour exactly what a VM of 12 packages costs: `mac_packages` × `per_package_hour` = 12 × 0.072 = 0.864 USD.
Its price is derived from the package price and is never a second number in the list; the former 1.44 USD per hour is gone.
A charge is packages × hours × `per_package_hour`, with packages = `cpus` of the VM.
Price lists with prices per size name stay valid for stored history.
The new list is `docs/platform/billing/price-list-2026-12-14.json`; it is not in force, and billing is not switched on.

Origin of 0.072 USD, the owner's rule: the purchase of one device plus its electricity for one year equals the income of one year at 25 % utilisation after the 10 % referral; taxes and all other charges are left out.

- Device: one Mac mini M6 (12 cores, 32 GB, 256 GB), CHF 1'299 (Swiss list price including VAT) = USD 1'511.78 at 1 CHF = 1.1638 USD (rate of 2026-12-11).
- Electricity for one year: 613.2 kWh (70 W maximum draw, continuous) at 26.5 Rp./kWh (ElCom household median 2027) = CHF 162.50 = USD 189.12.
- Together: USD 1'700.89.
- Package-hours a year at 25 % utilisation: 12 packages × 8'760 h × 0.25 = 26'280.
- Cost per package-hour: 1'700.89 / 26'280 = 0.0647 USD.
- 10 % referral leaves the revenue: 0.0647 / 0.9 = 0.0719 USD, rounded up to 0.072 USD so the income after the referral is not below the cost.
- Check: 26'280 × 0.072 × 0.9 = USD 1'702.94.

This replaces the earlier 0.065 USD (the same calculation without the referral).
How the referral is paid is not part of this decision: it is rule E-85 ([ADR-1104](1104-referral-credit.md), pull request #1104).
How a whole Mac mini is booked (for 24 hours) is rule E-86, pull request #1106; this decision sets only its price.

Reason: the owner's orders quoted in the context, and for the Mac „ein macMini kostet gleich viel wie das 12 Kern CPU VM“; deriving the Mac price from the package price keeps the two from ever drifting apart when the package price changes.

### D12 - One feature switch, only for the organization rule of the classes

The sizes have no feature switch.
The switches of this repository are hub-only ([ADR-906](906-work-management.md) §11) and cannot switch runner, guest, CLI or CI.
The size rule restricts the input and applies at once, as the addendum of 2026-12-12 to [ADR-025](025-interactive-tui-with-gateway-metrics.md) did („No feature switch: the rule applies at once.“); switching billing on is a separate order of the owner.
Reason: a switch that cannot reach the device would leave hub and device with different rules.

The organization rule of the device classes (D15) is behind the hub switch `vm_classes` (`src/agent_hub/features.json`, [ADR-906](906-work-management.md) §11), because it is a decision of the hub alone.
While it is on, a device of a class that is not sold serves only the workgroups of the organization that owns it (`agent_hub.scheduler.load.class_allows`, also for the choice of a platform operator).
While it is off, such a device serves every workgroup assigned to it, as before the classes.
Whatever the switch, a workgroup's session VM size is placed only on a device whose stored class offers it, and a device without a class takes nothing (`SIZE_ALLOWS`): that moves no organization, because every existing device keeps a class (D15).
The classes themselves - the class of a device, its size table, RAM and disk, the device state, the disk-sum check and the prices - are not behind the switch.
Reason: the owner moves the other organizations off the Mac Studios on the live hub as an operation of the owner's own (D15); switching the placement on before that would stop serving them there at once.

### D13 - Records and database

Records carry `cpus`, `memory_mib` and `disk_gib`; stored history keeps its old names.
The database changes in seven migrations, all additive:

- series `runner` (`src/agent_runner/store/migrations`):
  - `20261214120000_vm_size_cores`: `runner.workvm.size` may be NULL, and a row without a size name must have 1 to 12 `cpus`; `runner.test_run` gets `cpus`, and a new run names no size name; rows from before keep their names;
  - `20261214120001_vm_disk`: `runner.vm.disk_gib`, the disk of every workgroup VM, so the disk-sum check of D3 can add up the disks of a device (a row from before counts with the former 20 GiB);
  - `20261214163001_vm_size_class_tables`: the CHECKs of `20261214120000_vm_size_cores` become the outer bound 1 to 16, so a 16-core VM of class M5 can be recorded (D15);
- series `hub` (`src/agent_hub/db/migrations`):
  - `20261214082227_session_vm_cpus`: `hub.wg.session_vm_cpus`, 4 for every existing workgroup (D5);
  - `20261214092727_device_vm_class`: `hub.device.vm_class`, a class name of the catalogue, M6 for every existing device (D15);
  - `20261214122510_unheld_cost_hour`: `hub.unheld_cost_hour`, the consumption of VMs no session held (an idle workgroup VM, a pool VM, a dedicated Mac between tasks) per hour, device, bearer and VM with its market price and the device's stored class, NULL for a device without one, so every consumption is computed (D15); no row is a charge;
  - `20261214163000_device_class_from_chip`: the class of every existing device whose hardware name names a chip of a class (M6 or M5) is stored once from that chip, and every other existing device keeps M6 as the operator's choice, so no existing device is left without a class.
    `hub.device.vm_class` may be NULL from now on (a new device whose first hardware name names no chip of a class); the CHECK of `hub.wg.session_vm_cpus` becomes the outer bound 1 to 16;
  - the CHECKs of these migrations are only the outer bound or the form of a value (a class name is an upper-case letter and up to 15 upper-case letters or digits); which classes exist and whether a value is a size of a class is checked against the catalogue (D1, D15, D16), so a new class or a change of a table needs no migration.

Reason: a record must say what was handed out in the unit that is billed; history is not rewritten ([E-66](../KONZEPT.md#e-66)).

### D14 - One catalogue, one public route, the page in its own pull request

`contracts/vm/packages.json` is the single source of the offered sizes (`sizes`) and of what each gives: its cores, `memory_mib` and `disk_gib` (D3).
Hub, runner, CLI, web and the public page read it; no other place keeps its own list or table of the sizes.

This pull request adds the public hub route `GET /v1/public/vm-offers`, without sign-in.
It answers the offered sizes with cores, RAM, disk and price per hour from the catalogue and the price list `docs/platform/billing/price-list-2026-12-14.json` (D11), and the cost calculation of the page's calculator: from the RAM one agent needs and the number of agents, the packages and their cost.
The calculator rounds up to the next offered size and says so.
The hub computes that result, not the page ([E-58](../KONZEPT.md#e-58)).
The RAM it states is what a VM really gets: 2 GiB per core, 24 GiB for 12 cores, until the 12-core VM gets the device's VM budget ("What stays open").

The public page agent.dfx.swiss is built in a separate pull request; it reads only that route.
What it must present (rule E-84 point 8):

- above all autonomous AI agents that run in high numbers with high reliability, each with everything it needs: an Ubuntu VM on request, a whole Mac mini as a dedicated Mac ([ADR-325](325-dedicated-mac.md)), scalable beyond local hardware;
- parallelism as the main advantage: many agents at once, around the clock, steerable from the phone and visible to the team;
- the offered sizes (1, 2, 4, 8 and 12 cores) with cores, RAM, disk and price, „ab 0.072 USD pro Stunde“ with the billing granularity as really built;
- the calculator;
- the granularity of billing as it is really built.

So the page advertises a price while billing is still off and no price list is in force; switching billing on stays a separate decision of the owner.
The route and the page also show the price of the whole Mac mini, 12 packages per hour (D11).
This replaces the earlier versions of this decision (first no price on the page, then the page inside this pull request).
Reason: the owner's orders to show the offers, to sell parallelism and autonomous agents in high numbers, to use the entry price per hour in marketing (now 0.072 USD, D11) and to offer a calculator;
one catalogue and one price list keep the route, the page, the refusal sentence of D2, what a device creates and what is charged from ever differing, and the separate page pull request keeps this one to the sizes.

### D15 - Device classes: sizes, RAM and disk belong to the class of the device

Sizes, RAM and disk belong to a device class: one size table per class in the catalogue `contracts/vm/packages.json`.
The input stays the same in every class: the number of cores N, a size of the class table (D1); RAM and disk follow from the table.

- **Class M6** is everything D1 to D14 say: sizes 1, 2, 4, 8 and 12, 2 GiB RAM per core (the 12-core size gets all the RAM of the device's VM budget, D3), 15 GiB disk per core (15, 30, 60, 120, 180 GiB), 0.072 USD per package and hour.
  It is the only class sold to other teams and the only one on the public route and page, in the offers, the calculator and the price list.
  It is to be sold without handing out more cores than a device has; that is decided, not built: the device admission counts RAM and disk, not cores, and this change leaves it as it is ("What stays open").
- **Class M5** is the operator's own devices: a MacBook Pro M5 Max with 18 cores and about 124 GiB for VMs, and two Mac Studio M5 Ultra with 36 cores each and about 232 and 488 GiB.
  Class M5 is never charged, never offered to another organization, has no customer price and is not on the public route or page.

**The table of class M5** was decided by the local session on the owner's behalf; the owner can change it.
The owner's order: „bei den M-Klassen analog dem, was wir für die M6 entschieden haben, auch auf M5 anwenden, so dass es Sinn macht.
Nicht gleich machen, sondern so, dass es Sinn macht.
Das kannst du selber entscheiden, musst du nicht nachfragen.“
Each point with its reason:

1. A request names only the cores; RAM and disk follow from the class.
   Reason: the same rule as in M6 (D1).
2. Sizes 1, 2, 4, 8 and 16 cores.
   Reason: 4, 8 and 16 are the sizes used today; 16 fits every M5 device; 12 as "a whole Mac mini" has no meaning on M5.
3. 2 GiB RAM per core for 1 to 8 cores.
   Reason: today's shapes 4/8 and 8/16 stay, and the devices keep as many VMs as now (measured about 152 and 248 vCPU on 36 cores).
4. 16 cores get 48 GiB RAM.
   Reason: the analogue of "the largest size gets the RAM the device has to spare"; the memory load of the M5 devices is about 41 %, and heavy tests are bound by RAM (about 6 GiB per Jest worker, about 44 GiB for 8 workers).
   If 48 GiB would reduce how many such VMs fit at once, it stays at 32 GiB; this is being verified.
5. Disk 15, 30, 60, 120 and 240 GiB for 1, 2, 4, 8 and 16 cores: 15 GiB per core, as on class M6.
   Replaced by the owner's decision of 2026-12-19 (addendum of that day); before, 25, 25, 50, 100 and 200 GiB.
6. Session VMs on M5 have 4 cores and 8 GiB.
   Reason: the same RAM as now; sessions use about 245 of the 49'932 reserved core-hours.
7. Deliberately different from M6: class M5 is handed out several times over as today, never charged, not offered to others or on the page, and valued at market prices; M6 is to be sold without handing out more cores than a device has (decided, not built: "What stays open").
   Reason: the operator's devices must hold no fewer VMs than today (below), and nothing of M5 is sold.
8. The heavy backend test keeps a place without change: 16 cores on M5; on M6 it runs with 12 cores and 28 GiB.

Whether the largest size gets all the RAM of the device is a property of the class table: M6 gives it to its 12-core size, M5 gives its 16-core size the fixed 48 GiB of point 4.
Reason: the owner's rule "who buys 12 cores gets all the RAM" is about the Mac mini a customer buys whole; "all the RAM" of a Mac Studio is not meant.

**Earlier versions of D15, replaced.**
The first version gave class M5 6 GiB RAM and 24 GiB disk per core; the second an interim 2 GiB RAM and 15 GiB disk per core for every size.
The 6 GiB of the first version were derived from physical cores and RAM only, were wrong against how the devices really run, and were never implemented.
Measurements on the live platform, 2026-12-14 about 09:10 UTC:

- session VMs: 12 vCPU / 8 GiB on the two Mac Studio M5 Ultra, 4 vCPU / 8 GiB on the Mac mini M6;
- work VMs: mostly 4 vCPU / 8 GiB, otherwise 8/16 or 16/32;
- running at that time: the Mac Studio with 256 GB 3 session and 18 work VMs (about 152 vCPU on 36 cores), the one with 512 GB 6 and 41 (about 248 vCPU on 36 cores), the Mac mini 2 and 4 (24 vCPU on 12 cores);
- over 1'392 tasks since 2026-12-02: 49'932 reserved vCPU-hours and 71'039 GiB-hours, about 1.4 GiB per vCPU;
- with 6 GiB per vCPU the Mac Studio with 512 GB would have held only about 81 vCPU, the one with 256 GB about 38.

Rule: the change must not reduce how many VMs the operator's own devices hold at once.
Therefore the disk-sum check of D3 (no disk overbooking) applies only to class M6; class M5 keeps today's runtime check of free disk.

Consequences, stated plainly:

- Session VMs have 4 cores and 8 GiB by default (D5): fewer vCPU than the 12 they have on the Mac Studios today, with the same RAM.
- Work VMs with 16 cores remain on class M5; on class M6 the largest has 12 (D4).

Every consumption is computed, in every class and on every device, also on own devices that are never charged: each is recorded with its USD equivalent, and "not charged" never means "not computed".
The valuation uses the market prices the hub already stores ([ADR-477](477-what-every-task-has-consumed.md) §7): vCPU-hour 0.02290217 USD, GiB-hour 0.003069707 USD, plus disk and network egress as today.
Side by side, per package and hour, before disk and egress: 1 vCPU + 2 GiB is computed at about 0.0290 USD; in class M6 it is priced at 0.072 USD, in class M5 the same amount is computed and never charged (the M5 size of 16 cores and 48 GiB: about 0.514 USD per hour).

Real costs (charged against the credit, class M6 only) and computed costs (the USD equivalent) stay apart, as [ADR-1010](1010-cost-monitoring.md) shows them.
Reason: the owner's correction quoted in the context; choosing the stored market prices adds no second price list for a class that is never sold.

The class is a property of the device, stored on the hub (`hub.device.vm_class`) and decided by the operator, not by the device.
The hub derives it only once from the chip: the class whose `chips` (catalogue) name the chip family of the hardware name the runner reports (`name_hint`, "Mac mini M6" → M6, "Mac Studio M5 Ultra" → M5) - for every existing device in the migration `20261214163000_device_class_from_chip`, for a new device at its first hardware report (enrolment carries no hardware name).
A later hardware name never changes it; a platform operator sets another class (`PUT /v1/platform/devices/{device}/vm-class`).
Reason: a hardware name is an unsigned proposal of the runner that may change or be a host name, so letting it decide the class again would let the device decide (E-76).
A device without a class (a new device whose first hardware name names no chip of a class) gets no new VM (fail closed, never a fallback class) until an operator sets one; its running VMs are untouched, and its consumption is recorded with no class.
The migration keeps M6 as the operator's choice of every existing device whose hardware name names no known chip, so no existing device is left without a class or loses its VMs with this change.
A platform device is charged unless its stored class is a class that is not sold.
The hub derives the class of a VM from the device the work runs on and names it with every order; the runner sizes the VM by its class's table.
No member names a class, and no input other than the cores exists.
Reason: the owner's wording ties the class to the devices („die M5er bleiben dfx workspace geräte“), and a device decides nothing ([E-76](../KONZEPT.md#e-76)): the device does not choose its own ratio, the hub sends it.

Consequences for [E-79](../KONZEPT.md#e-79): class M5 runs only on the operator's own devices, and its largest size (16 cores, 48 GiB) does not fit the minimum hardware (point 3); capacity is now tied to a class (point 4).
The catalogue `contracts/vm/packages.json` (D14) carries the classes and their size tables; the price list prices class M6 only.

The two Mac Studios are assigned to other organizations too today.
Once the hub knows them as class M5 (by their chip) and the switch `vm_classes` is on (D12), the scheduler takes for them only the workgroups of the organization that owns them; the assignments of other organizations stay as they are and are simply no longer served there, and a platform device of class M5 serves no organization.
Removing those assignments, or choosing M6 for a device that is to serve other organizations for a while (`PUT /v1/platform/devices/{device}/vm-class`), is an operation of the owner.

### D16 - A class is a configured entry; new classes need no code

The owner's outlook: „mehrere M6 hinzufügen, damit wir mehr Leistung haben, und werde […] aus dem Pool entfernen.
Zusätzlich wird es einige M3 geben.“ and „[…] werde ich herausnehmen und einen KI Modell Runner draus machen für ein locales KI Modell, das nur zur Info für später“ (the device named is the Mac Studio with 512 GB).
From it follow these design requirements:

- A class is one configured entry of the catalogue `contracts/vm/packages.json`: its size table with RAM and disk per size, whether it is sold, and whether it is handed out several times over; its price is in the price list, keyed by class.
- Exactly one class is sold today (M6).
  A new class that is not sold (M3 later, if it is not sold) needs no code change, only its entry; M3 is not defined now.
  A second sold class needs a code change in `agent_hub.vm_size`, the refusal sentence of D2 and the contract `vm_cpus_sold`; until then the hub refuses to start with a catalogue that names no class sold or more than one (`vm_size.sold_class`, `CatalogueInvalid`).
- A device of a class that is not defined gets no VM until the operator sets a defined class; it is never counted silently as another class.
- Class M5 does not depend on the Mac Studio with 512 GB: without it, M5 consists of the MacBook Pro M5 Max (18 cores) and the Mac Studio with 256 GB (36 cores), and the M5 sizes fit both.
- Nothing in class M6 assumes a single device; more M6 devices only add capacity.

No device is removed, added or reassigned by this change.
Reason: the owner plans to change the fleet (more M6, some M3, the 512 GB Mac Studio out of the pool); classes that live in configuration let that happen without another change of code, and a device of an unknown class must not be sized by a guess.

## Running VMs

A running VM keeps its size until it is replaced: a workgroup VM until the next VM of its workgroup is created, a work VM until a larger declaration replaces it (D8) or it ends.
A running `xlarge` work VM of 16 cores / 32 GiB is billed and recorded as it was started and is not resized.
A running VM keeps its disk (a session VM its 20 GiB, a work VM its 50, 100 or 200 GiB); only a VM created after the release gets 15·N GiB (D3).
A pool VM of another N than the request is not taken (D6) and is replaced when the pool refills.

## Deploy order

Hub and runners go out in the same release.
A runner of this change needs `vm_cpus` with each session placement (D5), and the hub of this change sends sizes only as `cpus`; an older device would read neither.
The guest tools change with the runner, because the guest is part of the runner's release.

## Amended decisions

- [ADR-390](390-work-vm-size-from-the-script.md): §3 chooses no named size, the VM has the declared or requested cores; §5 is replaced by D8 (no declaration and no `cpus` is refused).
- [ADR-364](364-vms-on-demand-the-real-host-is-the-only-limit.md): its sketch of free sizes is replaced by the size tables of the classes (M6: 1, 2, 4, 8 and 12 cores; M5: 1, 2, 4, 8 and 16); `VM_CPUS` and `VM_MEMORY_MIB` are replaced by D5 and D6, `WORKVM_MAX_SIZE` by `WORKVM_MAX_CPUS` (D7); the disk of every VM, the session VM's former `VM_DISK_GIB` 20 included, is 15·N GiB (D3).
- [ADR-080](080-test-runs-as-operations.md): `test.run` takes `cpus` instead of `size` (D1, D8).
- [ADR-062](062-prepaid-credit-and-usage-billing.md): runtime is priced per package and hour (D11).
- [ADR-085](085-browser-as-platform-operation.md): the browser VM is requested with 4 cores (D9).
- [ADR-817](817-ci-never-queues-for-hours.md): the checks name `cpus` of the CI device's class, former names are read by its `legacy_names` during the transition (D10; this repository's checks name sizes every class offers, `platform` 8, E-78).
- [ADR-1010](1010-cost-monitoring.md): the rate of a VM hour is packages × `per_package_hour` for a price list in the new format (D11).
- [ADR-059](059-work-vm-on-request.md): the implicit start has no standard size (D8).
- [ADR-538](538-a-runner-is-only-hardware.md) and [ADR-820](820-a-device-decides-nothing.md): the device cap is `WORKVM_MAX_CPUS` (D7).

## What stays open

What this pull request builds:

- the catalogue with one size table per class (`sold`, `overcommit`, `chips`, `sizes`, `legacy_names`) and its copies in hub, runner, guest, CLI and web, each compared with it by a test;
- the refusal `vm_size_invalid` with the fixed sentence and its reasons;
- the class of a device from its chip or the operator's choice;
- the sizes an organization may order, the placement only on a device whose class offers the size, and behind the switch `vm_classes` (D12) the organization rule of the classes;
- the session VM size per workgroup, `VM_POOL_CPUS` and `WORKVM_MAX_CPUS`;
- the disk-sum check on M6 only, the price list keyed by class, every consumption computed and the public route;
- the former size names of `.agent/ci.json` read by the class with a deprecation notice.

Not built, each a follow-up:

- **The 12-core VM of class M6 does not yet get all the VM memory of its device, nor the device to itself.**
  The runner creates it with 2 GiB per core (24 GiB) and admits it like every other VM (RAM admission and disk-sum check), so it can start next to other VMs and others can start next to it.
  Giving it the whole VM budget needs an admission of its own - the real-room floor of `vm.capacity` counts the host's measured use and its reserve, so a VM of the whole budget would never be admitted - and a rule that nothing else starts beside it; both change the device's admission, which this change leaves as it is (D7).
  So the public route `GET /v1/public/vm-offers` states 24 GiB (2 GiB per core) for 12 cores, what a VM gets today; the RAM of the device's VM budget for 12 cores (the promise of D3) comes to the route with that follow-up, never before the runner delivers it.
- **A device of class M6 may still hand out more cores than it has.**
  D15 decides that M6 is sold without handing out more cores than a device has; the device admission counts RAM (with its reserve) and disk, not cores, and this change leaves it as it is (D7), so the VMs of an M6 device can together have more cores than the device.
  Holding the cores needs a core count in the admission of every VM kind and its own refusal; that is the follow-up, until then the rule is decided, not built.
- **A `VM_POOL_CPUS` that is no size of the device's class warns until the operator changes it.**
  A value within 1 to 16 that no class table holds, or that the device's class lacks (16 on M6, 12 on M5), gives a pool of 4 cores and the warning `runner.config_size_replaced` at every start (D6), as for the former settings below.
- **The runner itself does not refuse a new VM on a device without a class.**
  The hub names such a device `vm_class` null and places no session on it; the runner keeps the class it had (`runner.vm_class unknown`), so a work VM, test run or CI check that a session already on it asks for, or a CI check of its own controller, is still sized by that class.
- **The CLI and the web offer only the sizes of the class sold.**
  An organization that owns M5 devices sets a 16-core session VM through `PUT /v1/workgroups/{wg}/placement`; the hub checks it against the organization's devices.
- **A runner whose former size settings are no size warns until the operator renames them.**
  `VM_CPUS` and `VM_MEMORY_MIB` that are no row of a class table (for example the 12 cores with 8 GiB of the Mac Studios today) give a pool of 4 cores and the warning `runner.config_size_replaced` at every start (D6); the operator sets `VM_POOL_CPUS` instead.
- Switching billing on and putting the price list of 2026-12-14 in force: a separate order of the owner.
- The public page itself: a separate pull request (D14).
- Removing the assignments of other organizations from the devices of class M5, which the scheduler no longer serves there once the switch `vm_classes` is on (D12, D15): an operation of the owner on the live hub, and switching it on in an environment is a one-line change of `src/agent_hub/features.json`.
- The table of class M5 was decided by the local session on the owner's behalf; the 48 GiB of its 16-core size is being verified (its disks follow the 15 GiB per core of the addendum of 2026-12-19), and the owner can change the table (D15).
- A price by chip generation ([E-79](../KONZEPT.md#e-79) point 5): the package price is the same on every generation for now.
- The check of a device's minimum hardware ([E-79](../KONZEPT.md#e-79) point 3).
- Overbooking: not ordered (for the disk it is excluded by D3).
- The 15 GiB per package rest on the measurements of one device on 2026-12-14 (D3); the runner's implementation verifies them.
- The pool sizes and the device cap are still device settings (D6, D7); they move to the hub with the work packages of [ADR-820](820-a-device-decides-nothing.md) (runner-logic-inventory WV-01, WV-02, MI-01, MI-06, VM-14).

The rows of [KONZEPT part D](../KONZEPT.md#d-offen) name these points.

## Alternatives considered

- **Keep the three names and add more names.**
  Names do not say what the VM has, and the owner asked for sizes by cores.
- **Every N from 1 to 12.**
  The first version offered it; the owner reduced the offer to the sizes that are bought, because a size like 9 or 11 cores is not.
- **Cores and RAM as two inputs.**
  The owner coupled them; a second input only adds a way to ask for a size that does not exist.
- **Round an invalid request to the next package.**
  The caller would get and pay for a size it did not ask for; the refusal names the offer instead.
- **A default for a request without cores.**
  That is the silent `standard` the rule removes.
- **The session VM's size per device or per task.**
  Per device lets the device decide; per task does not fit a VM that the sessions of a workgroup share.

## Deviation from DESIGN.md

None.

## Addendum 2026-12-15: sessions of an older guest

The deploy order above assumed that the guest changes with the runner.
It did not: the golden image build failed since this change (#1283 fixes it), so every session VM still ran a guest without the contract change `ADR-1085-vm-cpus`.
Such a guest cannot name cores: its `workvm_exec` and `workvm_browse` have no `cpus`, its `workvm.request` and `test.run` offer only `size` (`standard`, `large`, `xlarge`), and its harness rules promise "without a declaration you get standard (4 CPU / 8 GiB)".
Two failures followed in production.

1. Every work VM start of such a session without a resource declaration ended `cores missing`, a refusal the session cannot fix (task 01a27997, the owner's report of 2026-12-15).
2. A `workvm.request` with `size` stayed `pending` for good: the runner refused it with `vm_size_invalid` (`checks._size_check`), and the guest refused that answer.
   The operation error codes of its contracts have no `vm_size_invalid`, and `guest_features.answer_for` had no older form for it.
   The hub recorded the operation `rejected` while the session waited (operation 01a27998-181c-7a29-a5e4-90dfeda03181, and 01a27999-c017-749a-9353-fde3ffdad4b5 on a device with 45 of 59 slots free).

The owner decided on 2026-12-15, confirmed through the orchestrator in the owner's words: „wenn man nichts mitgibt bekommt man 1 Kern“.
The owner recorded it in rule [E-84](../KONZEPT.md#e-84) point 2, with the same meaning in `CONTRIBUTING.md` and `REVIEW.md`: default = 1 core when no size is given.
This replaces the "no default" of D1, D2 and D8 and an earlier transition idea of the same day (a default of 4 cores for older guests only); this addendum carries out the rule and grants no exception of its own.

Decision, for every guest:

- A `workvm.request`, a `test.run` or the implicit start of `workvm_exec` / `workvm_browse` that names no size - no `cpus` and no resource declaration - gets 1 core.
- The hub decides the default (ADR-820, rule E-76): every device state names `default_cpus` (1; null for a device without a class; `agent_hub.vm_size.default_cpus`, `agent_hub.sessions.device_state`).
- The runner carries it out (`WorkVms.default_cpus`, `Deps.default_cpus`): it never replaces a VM the scope already has, so the default never enlarges anything.
  Without the hub's value (an older hub) the start fails visibly with `vm_size_invalid` and the reason `vm_size.DEFAULT_MISSING`; the runner chooses no size itself.
- An invalid size stays refused at once as D1 and D2 say: cores that are no size of the class table, a RAM or disk that does not follow from the cores, and a size name (`size names are gone`).
- A guest without the contract change `ADR-1085-vm-cpus` knows no error code `vm_size_invalid`: the runner gives it `params_invalid` with the same message, in the operation answer, `get_operation`, `list_operations` and `list_workgroup_operations` (`guest_features.without_size_codes`, `code_for`), so every refusal reaches it at once and nothing hangs.
  Its `size` is refused like every size name; it asks again without a size and gets 1 core.
  A session whose VM or golden the runner does not know counts as such an older guest, as for every gate of `guest_features`.

## Addendum 2026-12-19: 15 GiB of disk per vCPU on every class

The owner's decision, in the owner's words: "15 GiB per vCPU for M5 (15/30/60/120/240) and M6 (15/30/60/120/180), all
VM kinds", confirmed the same evening: "The owner explicitly confirms implementation now of the 15 GiB per vCPU rule as
evaluated."

1. Every newly provisioned VM - session, pool, work, test and every other kind - gets exactly 15 GiB of disk per vCPU on
   class M5 as on class M6 (`contracts/vm/packages.json`); CPU, RAM, pricing and eligibility stay as they are.
   Point 5 of D15 is replaced.
2. The images (`images/workvm.yaml`, `images/golden.yaml`) are built at 15 GiB, the smallest disk of every class, so a
   clone of 1 vCPU gets exactly 15 GiB and every larger size grows to exactly 15 GiB per vCPU.
3. Lima grows a clone's disk and never shrinks it: a clone of an older, larger base keeps that base's disk, and every
   booking and every recorded disk names that larger disk, never the smaller one of the cores (pull request #1858).
   No existing VM is shrunk or recreated.
4. A one-core work VM of 15 GiB holds the measured workloads because what a task installs lies on its encrypted task
   volume as overlays and the reserve beside it is 1.5 GiB (`workvm-job crypt`, 13-work-vm.md).

## Addendum 2026-12-19: the disk is measured, the hub alone allocates (#1855)

The owner's order of 2026-12-19: no aggregate disk quota of the work VMs, the runners report every usable disk to the
hub as measured, and the hub alone allocates (rule E-76).
Production showed why: on the six M6 devices (APFS container 228.225 GiB) only 110.2 to 133.4 GiB were really free, while
the booking of D3 (the volume less `HOST_DISK_RESERVE_GIB` less the nominal disks) promised 188 GiB.

1. D3 and its addendum of 2026-12-15 are replaced on every class: no `HOST_DISK_RESERVE_GIB`, no class exception of M5,
   no `WORKVM_DISK_QUOTA_GIB` and no APFS quota of the work volume.
2. The runner reports per volume the measured free space and what every VM disk that is not deleted may still take:
   its nominal size less what it provably wrote on its own (its allocated blocks less those of its base), so a written
   block counts once (`agent_runner.vm.diskfit`, `contracts/changes/DISK-MEASURED.md`).
3. The hub grants a work start or places a session only where the disk fits by those figures less what it granted on the
   device since they were measured (`agent_hub.scheduler.diskroom`); the runner keeps only the last physical check of a
   clone, by the same figures.
4. A work volume made with a quota keeps it until `workvm unquota` moves its content to a volume without one; nothing
   deletes the old volume (runbook work-vms.md).

## Addendum 2026-12-22: every work VM has one core while the hub says so (#2054)

The owner's decision of 2026-12-22, in the owner's words: "das ist ein problem, es sollen nur 1 core arbeits vm erlaubt sein" ([KONZEPT E-97](../KONZEPT.md#e-97)).
While the switch `work_vm_one_core_all` is on, every work VM - the test VM of `test.run` included - has exactly one core, and a larger request or declaration is refused ([ADR-2054](2054-every-work-vm-has-one-core-test-run-included.md)).
The size tables of this decision do not change: the cap is a rule of the hub, and it does not touch the VM of a CI check (which keeps its cores), the Claude session hosts or the login VMs.

## Addendum 2026-12-22: the VM of a CI check has a capped disk

The cap applies to the VM of a CI check only; a test run and an image build keep the disk of their cores.
How it relates to the addendum above (#2054): while the switch `work_vm_one_core_all` is on, a test VM has one core and so already 15 GiB by point 1 of the addendum of 2026-12-19; with the switch off a test VM of more cores gets the disk of its cores by the same point.
So only the VM of a CI check, which keeps its cores under #2054, needs an exception to [KONZEPT E-84](../KONZEPT.md#e-84), and this addendum makes it as small as that.

This addendum amends an owner decision: point 1 of the addendum "15 GiB of disk per vCPU on every class" of 2026-12-19,
for the VM of a CI check only.
It was decided by the person who instructed task 01a29da8 on 2026-12-22, not by the owner; the owner confirms it at the
merge of its pull request, and until then it is no decision.
The instruction: "CI and test work VMs get a real disk cap sized by kind from measured use, no M5 exemption, never
overbook, room for session VMs and work VMs both covered, named error when a disk is full."
The same person narrowed it later that day to the VM of a CI check, because [KONZEPT E-84](../KONZEPT.md#e-84) gives every VM 15 GiB per core and only the owner makes an exception, and a test VM needs none (above).

Production showed why on 2026-12-22.
Since the measured disk (#1855) counts every VM disk with its nominal size less what it wrote, the CI device
01a20903 had 1362174 MiB free and a growth of 1314720 MiB at 13:51 UTC - about 11 CI VMs of 8 cores at 120 GiB each -,
so less than the 15 GiB of a one-core work VM was left once the hub's reservations were subtracted: work VMs and CI checks
waited 300 s and ended `workvm_unavailable` although the disk was nearly empty.
A 120 GiB disk follows only from the cores of a check, not from what a check writes.

1. The VM of a CI check gets the disk `run_disk_gib` of its device's class, whatever its cores
   (`contracts/vm/packages.json`, the one place of that size): 15 GiB on M6 and M5.
   The test VM of `test.run` keeps the disk of its cores (point 6).
   15 GiB is the physical floor, no estimate: the work image's clone base is built at 15 GiB (point 2 of the addendum of
   2026-12-19) and Lima never shrinks a clone, so no clone has less; and point 4 of that addendum measured that a one-core
   work VM of 15 GiB holds the measured workloads, with a reserve of 1.5 GiB beside the task volume (`workvm-job crypt`).
2. It is a real cap: the clone is made at exactly that disk (`limactl clone --set .disk`), so the VM can never write more
   and the measured growth counts no more; the real disk is never overbooked, on any class (no exception of M5).
   A clone of an older, larger base keeps the base's disk (Lima never shrinks it); its row books that disk, the growth
   counts it, and the runner reports it once per base (`runner.alert workvm_disk_over_cap`), never silently.
3. The hub's need of such a start is the same disk: the work start names its purpose (`test_run` or `ci`, ADR-1836), and
   for `ci` the hub judges `run_disk_gib` instead of the disk of the cores (`agent_hub.capacity.disk.need_mib`); for
   `test_run` it judges the disk of the cores, as the runner clones it.
   A CI VM never takes a warm pool entry, which holds the disk of the pool's cores; a test VM may, as before.
   Both rooms get the disk back: the work starts (`judge`) and the session placement (`Candidate.fit`), since both
   subtract the same measured growth.
4. A job that ends `failed` or `timed_out` while its VM's root file system or task volume has no block available ends
   with the reason `disk_full` on the check's status, its `ci.check` event, the `ci.job` audit row and the `test.run`
   result (`agent_runner.workvm.jobs.disk_full`): never silently.
   This holds for a test run and a CI check alike; it needs no exception, since every disk is finite.
5. The measured maximum of the disk the CI VMs wrote must confirm the size: the read of the hub's
   `hub.metric_sample.disk_used_bytes` of the VMs `hub.test_vm` names with the purpose `ci`, per cores.
   A larger measured value raises `run_disk_gib` in the catalogue, in that one place, with the measured figure and its
   reserve named in the change.
6. The test VM of `test.run`, ordinary work VMs, session VMs, browser and login VMs keep the disk of their cores (point 1
   of the addendum of 2026-12-19 stays for them).
7. An image build keeps the disk of its cores, because a build rule's `max_bytes` may reach 64 GiB and its VM holds the
   OCI archive, the builder's layers and, for an external rule, a second copy of the archive.
   Its VM is of scope `ci` like a check's, but it is sized apart (`agent_runner.workvm.manager.BUILD_DISK`): the clone gets
   the disk of its cores, and its work start names no purpose, so the hub needs the disk of its cores as well.
   The build of a build rule and the central build (spec 16 section 18.8) both take this path; the cap of point 1 stays
   for every CI check.
