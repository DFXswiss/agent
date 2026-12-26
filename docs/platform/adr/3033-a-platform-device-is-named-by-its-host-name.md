# ADR-3033: A platform device is named by its host name

Status: Accepted (2026-12-26), on the owner's order of that day for the page Platform > Fleet.
It amends the naming of devices without a label in [06-web.md](../spec/06-web.md) §7.3: one label that is only the hardware name is replaced once.

- [KONZEPT](../KONZEPT.md): [E-76](../KONZEPT.md#e-76), [E-78](../KONZEPT.md#e-78), [E-91](../KONZEPT.md#e-91)
- Deviates from DESIGN.md: no
- Summary: The runner names the first label of its host name on every connect, the hub keeps it for platform devices only, and the admin's client and the fleet page name a device by it where the label is missing or only hardware.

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
4. **The admin's client writes it into the label.**
   A device without a label gets "<host name> · <hardware>", the host name alone without a hardware name, and the hardware name alone while no host name is known.
   A device whose newest `device.profile` is verified and names exactly its hardware name gets "<host name> · <hardware>" once when the host name is known.
   Every other label stays, and so does a newest label that is unverifiable or pending; the new label no longer equals the hardware name, so the relabel cannot repeat.
   A computer without a model proposes its host name as its hardware name, so when the hardware name is the host name (equal but for case and surrounding space, or the full host name whose first label it is) the label is the host name alone, such a label is never relabelled, and the fleet page shows that name once and not again as hardware.
   The web client and `agent-platform device list` do the same (E-91), and the web also runs it when an admin opens `/platform/fleet`.
5. **The fleet page names the device by it.**
   A platform device whose label is missing or only hardware reads by the hub's host name; a label that names more than hardware reads as before.
   "· no. n" remains only for names that are truly equal, and the search and the order by name use the shown name.
6. **Display only.**
   No placement, assignment or other decision reads the host name: a runner decides nothing (E-76), and devices stay interchangeable (E-78).
7. **Runner version.**
   A runner raise of kind `rule` (`runner_raises/ADR-3033.json`) marks the runner that names its host name; the minimum version is not raised, so an older runner keeps working and only shows no host name.

## Consequences

- After the release of the hub and the runner, each platform device names its host name with its next connect, and the fleet page shows it with the next build of the stored answer.
- The first admin who opens an organization or the fleet page afterwards relabels the devices of that organization; no command per device is needed.
- A host name changed on the device shows with its next connect; a label a person wrote is never changed by it.
- Host names are not kept for organizations' own devices, which the platform does not operate.
