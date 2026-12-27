# ADR-3033: A platform device is named by its host name

Status: Accepted (2026-12-26), on the owner's order of that day for the page Platform > Fleet.
It amends the naming of devices without a label in [06-web.md](../spec/06-web.md) §7.3: the first label names the host name as well; a label that exists is never replaced.

- [KONZEPT](../KONZEPT.md): [E-76](../KONZEPT.md#e-76), [E-78](../KONZEPT.md#e-78), [E-91](../KONZEPT.md#e-91)
- Deviates from DESIGN.md: no
- Summary: The runner names the first label of its host name on every connect, the hub keeps it for platform devices only, the admin's client writes it into the first label of a device without one, and the screens name a device by it where the label is missing or only hardware; a label that exists is never replaced.

(Numbered after its pull request, `adr/README.md`.)

## Context

- Several platform devices of one model showed only their hardware name with a number on the fleet page, for example "Mac mini M4 · no. 2".
- The runner proposes the hardware name (`Agent-Device-Name`), and an admin's client wrote it as the first label of every device without one.
- The host name, the name the operators use for a device, reached the hub only for a computer without a model, as the hardware name.
- Nobody should have to type a name for each device to repair this.

## Decision

1. **The runner names its host name.**
   Every upgrade request carries `Agent-Host-Name`, the first label of the host name, percent-encoded, read again on every connect.
   It is left out for `localhost`, an empty name and a name the runner cannot read; `name_hint` keeps its meaning, and the VM class is still derived from it.
2. **The hub keeps it for platform devices only.**
   The newest well-formed value is stored in `hub.device.host_name`; for an organization's own device the header is dropped, and a database check holds that.
   A missing or malformed header keeps the stored value, and the row history keeps the overwritten ones.
   The host name of a platform device is operational metadata of the platform's own hardware ([04-crypto.md](../spec/04-crypto.md) §7).
   The label stays sealed in `device.profile`, and the hub never writes one.
3. **The API serves it.**
   `GET /v1/orgs/{org}/devices` and `GET /v1/platform/fleet` carry the optional `host_name` beside `name_hint` (`contracts/changes/DEVICE-HOST-NAME.md`).
   Both read it in their existing device read: no statement, join or row more ([V43](../hub-call-inventory/V43.md)).
4. **The admin's client writes it into the first label.**
   A device without a label gets "<host name> · <hardware>", the host name alone without a hardware name, and the hardware name alone while no host name is known or the two together exceed the label limit.
   A label that exists is never replaced automatically, also one that is only the hardware name (an earlier proposal) and one that is unverifiable or pending: a device with any `device.profile` event counts as labelled, and directly before each write the client reads the labels again and writes only while the device still has none.
   A rename in the short moment between that read and the write is not excluded, as with the first label before.
   A device labelled by its hardware name reads by its host name on the screens instead (point 5), so no write is needed for it, and no write can race with a person's rename.
   A computer without a model proposes its host name as its hardware name, so when the hardware name is the host name (equal but for case and surrounding space, or the full host name whose first label it is) the first label is the host name alone, and the fleet page shows that name once and not again as hardware.
   The web client and `agent-platform device list` do the same (E-91), and the web also runs it when an admin opens the full device list `/platform/fleet/all` (until 2026-12-27 any page of the fleet overview): the job reads an organization's whole device list, which a landing page does not ask for (ADR-796).
5. **The fleet page names the device by it.**
   A platform device whose label is missing or only hardware reads by the hub's host name, at the first visit and without any write; a label that names more than hardware reads as before.
   "· no. n" remains only for names that are truly equal, and the search and the order by name use the shown name.
   The device list of an organization does the same for a label that is missing or exactly the hardware name.
6. **Display only.**
   No placement, assignment or other decision reads the host name: a runner decides nothing (E-76), and devices stay interchangeable (E-78).
7. **Runner version.**
   A runner raise of kind `rule` (`runner_raises/ADR-3033.json`) marks the runner that names its host name; the minimum version is not raised, so an older runner keeps working and only shows no host name.

## Consequences

- After the release of the hub and the runner, each platform device names its host name with its next connect, and the fleet page shows it with the next build of the stored answer.
- The first admin who opens the organization's device page or the full device list of the fleet afterwards (until 2026-12-27 any page of the organization) labels the devices of that organization that have no label yet; no command per device is needed.
- A device already labelled by its hardware name keeps that label; the screens name it by its host name, and a person may rename it.
- A host name changed on the device shows with its next connect; a label is never changed by it.
- This change keeps no host name for organizations' own devices, which the platform does not operate; the hardware name of such a computer without a model may still be its host name, as before.
