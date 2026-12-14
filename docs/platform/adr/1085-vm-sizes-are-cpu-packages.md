# ADR-1085: VM sizes are CPU packages - 1 core and 2 GiB, 1 to 12, and every request names the cores

Status: Accepted (2026-12-14; rule E-83 of the owner, the details decided by the coordinator of the task on the owner's order „eigenständig arbeiten und selber entscheiden“).
Amends ADR-390, ADR-364, ADR-080, ADR-062, ADR-085, ADR-817, ADR-1010, ADR-059, ADR-538 and ADR-820 where they state a VM size as a rule (section "Amended decisions").

- [KONZEPT](../KONZEPT.md): [E-83](../KONZEPT.md#e-83), [E-79](../KONZEPT.md#e-79), [E-78](../KONZEPT.md#e-78), [E-15](../KONZEPT.md#e-15), [Idee 46](../KONZEPT.md#k-idee-46), [A25](../KONZEPT.md#a-25)
- Deviates from DESIGN.md: no
- Summary: Every Lima VM the hub hands out has N packages of 1 CPU core and 2 GiB RAM, N = 1 to 12, exactly 12 sizes; every request states the integer `cpus` (API, guest tools, CLI `--cpus`, web, `.agent/ci.json`, `agent-resources` declarations), memory follows as 2048·N MiB and disk as 15·N GiB, given free with every core and never overbooked.
  Any other input is refused with `vm_size_invalid` and one fixed sentence; the size names `standard`, `large`, `xlarge` and `session` remain only in stored history and in the translation of old device settings.
  The session VM takes the cores of its workgroup (`session_vm_cpus`, 4 for every existing workgroup); a price list of 0.072 USD per package and hour (with 10 % referral included) is added but not put in force.
  The one catalogue of the 12 sizes is `contracts/vm/packages.json`, read by hub, runner, CLI, web and the public page; this pull request adds the public hub route `GET /api/public/vm-offers` with the offers, their prices and the cost calculation, and a separate pull request builds the page, which sells autonomous agents in high numbers.

(Numbered after its pull request, `adr/README.md`.)

## Context

The owner, 2026-12-14 ([E-83](../KONZEPT.md#e-83), quoted there in full): the money is earned by renting Lima VM capacity, the central hub is free of charge, RAM and CPU are coupled, the largest package sold is 12 cores and 24 GB, and „agent hub soll nur noch diese 12 Möglichkeiten anbieten […] auch alle LIM VM die Agent Hub vergibt“.
„neu muss beim anfordern einer vm immer angegeben werden wieviel cpu man will, der rest ergibt sich dann von selbst, Session-VM , Arbeits-VM, oder CI Läufe für Github wird alles identisch behandelt, keine unterschiede in diesem Punkt!“
The price is 0.072 USD per package and hour, calculated as the owner ordered: „ich will keinen überschuss im ersten jahr, ich will es so kalkuliert dass die geräteb beschaffung plus verbrauchter strom 1 jahr = einnahmen bei 25% auslastung verkauft“, and „wir zahlen 10% Refferal“; asked how the price should deal with the 10 % leaving the revenue, the owner chose 0.072 USD (D11).
Overbooking is explicitly not yet ordered.
The disk, the same day: „der festplattenplatz wird analog dem ram gratis zur cpu dazugegeben“ (D3).
The public page, the same day: „bitte auch die agent.dfx.swiss page so ergänzen mit diesen 12 Angeboten und schreiben was man bekommt ans CPU, RAM und Speicher“ (D14).
On the sentence „Das Verkaufsargument ist Parallelität, nicht der Preis.
Auf einem Laptop laufen eine Handvoll Agenten, auf der Plattform Dutzende gleichzeitig und rund um die Uhr, vom Handy aus steuerbar und für das Team sichtbar.
Wer so arbeiten will, hat lokal keine Alternative.“ the owner wrote: „das hast du korrekt erkannt! wichtig: stell sicher dass agent.dfx.swiss auf der website exakt das als vorteil verkauft und präsentiert“; and: „das können wir im marketing nutzen! bereits ab 0.065 USD pro Stunde nutzbar, im sekundentakt abgerechnet“ (D14).
On the Mac mini: „ein macMini kostet gleich viel wie das 12 Kern CPU VM“ (D11).
On the calculator: „wir sollten auf der webiste auch einen kleinen rechner haben wo man auswählen kann wieviel ram ein agent braucht und dann kann man sich ausrechnen was es kostet welche anzahl von ki agenten autonom laufen zu lassen. wichtig: wir vermarkten vor allem autonome agenten die man in hoher stückzahl laufen lassen kann“ (D14).
On what the page sells (verbatim in [E-83](../KONZEPT.md#e-83)): AI agents in the cloud that can use a whole Mac mini, rented as a Mac mini, or request an Ubuntu VM, so they work autonomously with the environment they need and scale beyond local hardware (D14):
„Es geht hier darum, Agenten einfach laufen lassen zu können in hoher Zahl mit hoher Zuverlässigkeit, die alles besitzen, was sie brauchen, um arbeiten zu können.“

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

### D1 - The only size input is the integer `cpus`, 1 to 12

Every place that asks for a VM takes the number of CPU cores N as the integer `cpus`, 1 to 12: the API (`workvm.request` and `test.run` field `cpus`), the guest tools of a session, the CLI (`--cpus`), the web, the checks of `.agent/ci.json` (key `cpus`) and the declarations of ADR-390 (`agent-resources: cpus=N [memory=<2N>GiB] [disk=<15N>GiB]`).
The names `standard`, `large`, `xlarge` and `session` are removed from every input.
Where memory or disk is still an input (a declaration), it must be exactly 2·N GiB of memory and 15·N GiB of disk; the disk is never chosen on its own (D3).
There is no rounding, no fallback and no default for a request.
Reason: the owner's words („immer angegeben werden wieviel cpu man will, der rest ergibt sich dann von selbst“); one input in one unit cannot be misread, and a rounding or default would hand out a size nobody ordered.

### D2 - One error code with one fixed sentence

Every refused size answers `vm_size_invalid` with the sentence „A VM size is the number of CPU cores, 1 to 12; RAM is twice the cores in GiB: 1/2, 2/4, 3/6, 4/8, 5/10, 6/12, 7/14, 8/16, 9/18, 10/20, 11/22 or 12/24 (cores/GiB).“ and one reason: the cores are missing, out of range, the RAM is not twice the cores, or a size name was used (the size names are gone).
Reason: the same mistake gives the same answer in API, tools, CLI, web and CI, and the sentence lists the whole offer, so the caller corrects the request in one step.

### D3 - Memory, disk and price follow from N

A package is 1 core, 2 GiB RAM and 15 GiB disk: `memory_mib` = 2048·N and `disk_gib` = 15·N.
The disk follows from the cores, is never chosen on its own and has no price of its own.
Disk is not overbooked: the sum of the disks of the VMs a device hands out must fit on the device.
Reason: the owner's order „der festplattenplatz wird analog dem ram gratis zur cpu dazugegeben“.

Why 15 GiB per package (measurements on the platform's Mac mini M6 on 2026-12-14):

- the device's disk limit is about 245 GB;
- session VMs used 8.5 to 12.4 GB of their 20 GiB disks, and work VMs had 50 GiB;
- 12 packages × 15 GiB = 180 GiB leave about 65 GB for macOS, the images and the runner;
- 20 GiB per package (240 GiB) would not fit.

Consequence: a session VM, which had 20 GiB, now gets 15 GiB per core (4 cores = 60 GiB), and a work VM of 4 cores gets 60 GiB instead of 50, one of 8 cores 120 instead of 100, and the largest 180 instead of the 200 of the former `xlarge`.
So the sum of the disks on a device grows, and fewer VMs may fit on a device than before.
That is the owner's rule, not overbooking.

### D4 - Old names only for history and device configuration

The old names map to cores as follows, and only for stored history and for reading old device configuration:

- `standard` = 4 cores / 8 GiB / 60 GiB disk
- `large` = 8 cores / 16 GiB / 120 GiB disk
- `xlarge` = 12 cores / 24 GiB / 180 GiB disk

`xlarge` was 16 cores / 32 GiB, which no package gives; it maps to the largest package.
The `platform` check of this repository moves to 12 cores / 24 GiB.
Reason: stored records and device files written before this change must stay readable, and the largest package is the nearest size the rule allows.

### D5 - The session VM takes the cores of its workgroup

The hub keeps the workgroup field `session_vm_cpus`, 1 to 12.
The migration sets 4 for every existing workgroup (today's device default 4 / 8); creating a workgroup requires it, the web form is prefilled with 4, and a workgroup admin can change it.
The hub sends `vm_cpus` with each session placement, and the runner creates a new workgroup VM with exactly that size.
A running workgroup VM keeps its size until it is replaced.
Reason: the session VM is shared by the sessions of a workgroup, so the workgroup is the requester that states the cores; a size from the device's settings would let a device decide (E-76) and give one workgroup different sizes on different devices (E-78).

### D6 - Warm pools are prepared at a fixed N

A request takes a pool VM only when the pool VM has the same N; otherwise it gets a fresh clone.
The session pool and the golden image use the device setting `VM_POOL_CPUS` (default 4), which replaces `VM_CPUS` and `VM_MEMORY_MIB`.
An old `VM_CPUS` / `VM_MEMORY_MIB` pair is translated when it is a package (memory = 2048·cores, cores 1 to 12); otherwise the runner refuses to start and names both settings.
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

Every check of `.agent/ci.json` names `cpus`: `platform` 12, `legacy` 8, `static` 4, `web` 8.
The CI controller's keys are `cpus` and `build_cpus`; old names in a device's controller file are translated with a warning (D4).
The RAM of a handover is 2048·N MiB, and the hub's memory hint `HINT_MIB` is 24576 (the largest package).
Reason: a CI run is treated like every other VM („CI Läufe für Github wird alles identisch behandelt“).

### D11 - Price per package and hour

The price list format gets `runtime` = `{"per_package_hour": 0.072, "mac_packages": 12}`.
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
The referral itself is not built: no payment path exists, and on what the 10 % are paid, to whom and for how long the owner has not decided.

Reason: the owner's orders quoted in the context, and for the Mac „ein macMini kostet gleich viel wie das 12 Kern CPU VM“; deriving the Mac price from the package price keeps the two from ever drifting apart when the package price changes.

### D12 - No feature switch

The change has no feature switch.
The switches of this repository are hub-only ([ADR-906](906-work-management.md) §11) and cannot switch runner, guest, CLI or CI.
The change restricts the input and applies at once, as the addendum of 2026-12-12 to [ADR-025](025-interactive-tui-with-gateway-metrics.md) did („No feature switch: the rule applies at once.“); switching billing on is a separate order of the owner.
Reason: a switch that cannot reach the device would leave hub and device with different rules.

### D13 - Records and database

Records carry `cpus`, `memory_mib` and `disk_gib`; stored history keeps its old names.
The database changes in two migrations, named in the pull request with their stems:

- one migration of the series `runner` (`src/agent_runner/store/migrations`) relaxes the CHECK on the size name of `runner.workvm`, so a row carries the cores instead of a name;
- one migration of the series `hub` (`src/agent_hub/db/migrations`) adds `workgroup.session_vm_cpus` with a CHECK of 1 to 12 and sets 4 for every existing workgroup.

Reason: a record must say what was handed out in the unit that is billed; history is not rewritten ([E-66](../KONZEPT.md#e-66)).

### D14 - One catalogue, one public route, the page in its own pull request

`contracts/vm/packages.json` is the single source of the 12 packages: for each N its cores, `memory_mib` and `disk_gib` (D3).
Hub, runner, CLI, web and the public page read it; no other place keeps its own list or table of the sizes.

This pull request adds the public hub route `GET /api/public/vm-offers`, without sign-in.
It answers the 12 offers with cores, RAM, disk and price per hour from the catalogue and the price list `docs/platform/billing/price-list-2026-12-14.json` (D11), and the cost calculation of the page's calculator: from the RAM one agent needs and the number of agents, the packages and their cost.
The hub computes that result, not the page ([E-58](../KONZEPT.md#e-58)).

The public page agent.dfx.swiss is built in a separate pull request; it reads only that route.
What it must present (rule E-83 point 8):

- above all autonomous AI agents that run in high numbers with high reliability, each with everything it needs: an Ubuntu VM on request, a whole Mac mini as a dedicated Mac ([ADR-325](325-dedicated-mac.md)), scalable beyond local hardware;
- parallelism as the main advantage: many agents at once, around the clock, steerable from the phone and visible to the team;
- the 12 offers with cores, RAM, disk and price, „ab 0.072 USD pro Stunde“ with the billing granularity as really built;
- the calculator;
- the granularity of billing as it is really built.

So the page advertises a price while billing is still off and no price list is in force; switching billing on stays a separate decision of the owner.
The route and the page also show the price of the whole Mac mini, 12 packages per hour (D11).
This replaces the earlier versions of this decision (first no price on the page, then the page inside this pull request).
Reason: the owner's orders to show the 12 offers, to sell parallelism and autonomous agents in high numbers, to use the entry price per hour in marketing (now 0.072 USD, D11) and to offer a calculator;
one catalogue and one price list keep the route, the page, the refusal sentence of D2, what a device creates and what is charged from ever differing, and the separate page pull request keeps this one to the sizes.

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
- [ADR-364](364-vms-on-demand-the-real-host-is-the-only-limit.md): its sketch of free sizes is replaced by the 12 packages; `VM_CPUS` and `VM_MEMORY_MIB` are replaced by D5 and D6, `WORKVM_MAX_SIZE` by `WORKVM_MAX_CPUS` (D7); the disk of every VM, the session VM's former `VM_DISK_GIB` 20 included, is 15·N GiB (D3).
- [ADR-080](080-test-runs-as-operations.md): `test.run` takes `cpus` instead of `size` (D1, D8).
- [ADR-062](062-prepaid-credit-and-usage-billing.md): runtime is priced per package and hour (D11).
- [ADR-085](085-browser-as-platform-operation.md): the browser VM is requested with 4 cores (D9).
- [ADR-817](817-ci-never-queues-for-hours.md): the `platform` check takes 12 cores / 24 GiB, the checks name `cpus` (D10).
- [ADR-1010](1010-cost-monitoring.md): the rate of a VM hour is packages × `per_package_hour` for a price list in the new format (D11).
- [ADR-059](059-work-vm-on-request.md): the implicit start has no standard size (D8).
- [ADR-538](538-a-runner-is-only-hardware.md) and [ADR-820](820-a-device-decides-nothing.md): the device cap is `WORKVM_MAX_CPUS` (D7).

## What stays open

- Switching billing on and putting the price list of 2026-12-14 in force: a separate order of the owner.
- The 10 % referral (D11): no payment path exists; on what it is paid, to whom and for how long is a decision of the owner; not built in this task.
- The public page itself: a separate pull request (D14).
- A price by chip generation ([E-79](../KONZEPT.md#e-79) point 5): the package price is the same on every generation for now.
- The check of a device's minimum hardware ([E-79](../KONZEPT.md#e-79) point 3).
- Overbooking: not ordered (for the disk it is excluded by D3).
- The 15 GiB per package rest on the measurements of one device on 2026-12-14 (D3); the runner's implementation verifies them.
- The pool sizes and the device cap are still device settings (D6, D7); they move to the hub with the work packages of [ADR-820](820-a-device-decides-nothing.md) (runner-logic-inventory WV-01, WV-02, MI-01, MI-06, VM-14).

The rows of [KONZEPT part D](../KONZEPT.md#d-offen) name these points.

## Alternatives considered

- **Keep the three names and add more names.**
  Names do not say what the VM has, and the owner asked for exactly the 12 sizes by cores.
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
