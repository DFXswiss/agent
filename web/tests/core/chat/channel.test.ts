// The channel of a prompt (`channel` of the `prompt` body): only `"telegram"` of a prompt an agent signed names one; a
// prompt without the field, any other value, an odd body and every author kind but `agent` name none.
import { describe, expect, it } from 'vitest';
import { CHANNELS, promptChannel } from '../../../src/core/chat/channel';

const TELEGRAM = { text: 'hi', attachments: [], channel: 'telegram' };

describe('promptChannel', () => {
  it('names the channel telegram only', () => {
    expect(CHANNELS).toEqual(['telegram']);
    expect(promptChannel(TELEGRAM, 'agent')).toBe('telegram');
    expect(promptChannel({ text: 'hi', attachments: [] }, 'agent')).toBeNull();
    for (const channel of ['web', 'Telegram', '', null, 7, ['telegram']])
      expect(promptChannel({ text: 'hi', channel }, 'agent'), String(channel)).toBeNull();
    expect(promptChannel('telegram', 'agent')).toBeNull();
    expect(promptChannel(null, 'agent')).toBeNull();
  });

  it('names no channel unless the verified author is an agent', () => {
    for (const kind of ['user', 'support', 'device', 'Agent', '', undefined])
      expect(promptChannel(TELEGRAM, kind), String(kind)).toBeNull();
  });
});
