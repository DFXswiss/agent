// The channel of a prompt (`channel` of the `prompt` body): only `"telegram"` names one; a prompt without the field, any
// other value and an odd body name none.
import { describe, expect, it } from 'vitest';
import { CHANNELS, promptChannel } from '../../../src/core/chat/channel';

describe('promptChannel', () => {
  it('names the channel telegram only', () => {
    expect(CHANNELS).toEqual(['telegram']);
    expect(promptChannel({ text: 'hi', attachments: [], channel: 'telegram' })).toBe('telegram');
    expect(promptChannel({ text: 'hi', attachments: [] })).toBeNull();
    for (const channel of ['web', 'Telegram', '', null, 7, ['telegram']])
      expect(promptChannel({ text: 'hi', channel }), String(channel)).toBeNull();
    expect(promptChannel('telegram')).toBeNull();
    expect(promptChannel(null)).toBeNull();
  });
});
