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
