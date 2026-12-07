// The channel a prompt came in through (`channel` of the `prompt` body, `contracts/events/objects.json` `body_prompt`):
// absent for a prompt written in the web or the agent tool, `"telegram"` for a Telegram text the hosted orchestrator's
// agent signed as a prompt of its task. Only that value is a channel; any other value names none (the chat shows the
// prompt without a mark, as for a prompt without the field).
import { isRecord } from '../registry';

export const CHANNELS = ['telegram'] as const;
export type Channel = (typeof CHANNELS)[number];

/** The channel of a verified prompt body, or null. */
export function promptChannel(body: unknown): Channel | null {
  if (!isRecord(body)) return null;
  return (CHANNELS as readonly unknown[]).includes(body.channel) ? (body.channel as Channel) : null;
}
