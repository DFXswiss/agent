// The channel a prompt came in through (`channel` of the `prompt` body, `contracts/events/objects.json` `body_prompt`):
// absent for a prompt written in the web or the agent tool, `"telegram"` for a Telegram text the hosted orchestrator's
// agent signed as a prompt of its task. Only that value is a channel; any other value names none (the chat shows the
// prompt without a mark, as for a prompt without the field). The body alone never names a channel: only a prompt whose
// verified author is an agent (`CheckedEvent.authorKind`) is marked - the rule of the runner's sender line, which names
// Telegram only when the hub reports the prompt came through the person's agent (`via_agent`). A person who writes the
// field into a prompt of their own gets no mark.
import { AGENT } from '../log/state';
import { isRecord } from '../registry';

export const CHANNELS = ['telegram'] as const;
export type Channel = (typeof CHANNELS)[number];

/** The channel of a verified prompt body whose verified author is of `authorKind`, or null. */
export function promptChannel(body: unknown, authorKind: string | undefined): Channel | null {
  if (authorKind !== AGENT || !isRecord(body)) return null;
  return (CHANNELS as readonly unknown[]).includes(body.channel) ? (body.channel as Channel) : null;
}
