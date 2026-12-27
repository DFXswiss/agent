// The short sign of a sender in the conversation (`src/ui/task-tabs/chat/MessageBubble.tsx`).
import { describe, expect, it } from 'vitest';
import { initials } from '../../src/ui/task-tabs/chat/MessageBubble';

describe('the short sign of a sender', () => {
  it('is the first letters of the first two words, and a question mark for a name without one', () => {
    expect(initials('Ada Lovelace King')).toBe('AL');
    expect(initials('  émile  ')).toBe('É');
    expect(initials('')).toBe('?');
    expect(initials('   ')).toBe('?');
  });
});
