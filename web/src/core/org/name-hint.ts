// The hardware name a device's runner proposes for it (`name_hint` of the hub's device lists: `GET /v1/orgs/{org}/devices`,
// `GET /v1/workgroups/{wg}`, `GET /v1/monitoring/overview`; `agent_hub.device.name_hint`): a Mac's model and chip
// ("Mac Studio M5 Ultra"), a Linux computer's maker and model, else its host name. It is what the web shows for a
// device without a label – never "Device without a name" while it is known – and what an admin's client writes once as
// the label (`device-names.ts`). The label from the verified `device.profile` always wins.

/** Proposals are labels: 1–100 code points after trimming (`body_device_profile`). */
export const NAME_MAX = 100;

const isControl = (char: string): boolean => {
  const code = char.codePointAt(0)!;
  return code < 0x20 || (code >= 0x7f && code <= 0x9f);
};

/** The trimmed proposal, or null when it is missing, empty, too long or holds a control character. */
export function nameHint(value: unknown): string | null {
  if (typeof value !== 'string') return null;
  const name = value.trim();
  const chars = [...name];
  return chars.length >= 1 && chars.length <= NAME_MAX && !chars.some(isControl) ? name : null;
}

/** `{name_hint}` for a row when the value is a proposal, else nothing (rows without one keep their shape). */
export function withNameHint(value: unknown): { readonly name_hint?: string } {
  const hint = nameHint(value);
  return hint === null ? {} : { name_hint: hint };
}

// The host name of a platform device (`host_name` of `GET /v1/orgs/{org}/devices` and `GET /v1/platform/fleet`;
// `agent_hub.device.host_name`, ADR-3033): the first label its runner names, the device's own name. The hub never sends
// one for an organization's own device. It is a display name only: the page names the device by it while its label is
// missing or nothing but hardware, and an admin's client writes it into the first label of a device without one
// (`device-names.ts`); a label that exists is never replaced.

/** The host name, or null when it is missing or not one label of 1–100 code points (no white space, dot or control
 *  character, not `localhost`). */
export function hostName(value: unknown): string | null {
  const name = nameHint(value);
  return name === null || /[\s.]/u.test(name) || name.toLowerCase() === 'localhost' ? null : name;
}

/** `{host_name}` for a row when the value is a host name, else nothing (rows without one keep their shape). */
export function withHostName(value: unknown): { readonly host_name?: string } {
  const host = hostName(value);
  return host === null ? {} : { host_name: host };
}

/** Whether the hardware name is no hardware but the host name itself: a computer without a model proposes its host
 *  name (`agent_runner.hardware`), equal but for case and surrounding space, or the full host name whose first label it
 *  is. */
export function isHostHint(host: string | undefined, hint: string | undefined): boolean {
  if (host === undefined || hint === undefined) return false;
  const name = hint.trim().toLowerCase();
  return !/\s/u.test(name) && name.split('.')[0] === host.trim().toLowerCase();
}

/** The label an admin's client writes for a device without one (ADR-3033): "<host name> · <hardware>", the form of
 *  the labels people write, or the one of them that is known, the host name alone when the hardware name is the host
 *  name (`isHostHint`); the hardware name alone, as before ADR-3033, when the two together exceed the label limit;
 *  null when neither is known. */
export function proposedLabel(host: string | undefined, hint: string | undefined): string | null {
  if (host === undefined) return hint ?? null;
  if (hint === undefined || isHostHint(host, hint)) return host;
  const both = `${host} · ${hint}`;
  return [...both].length <= NAME_MAX ? both : hint;
}
