// The chat line of the hub's order "fix merge conflicts" (ADR-1088 section 10): the contract check of the
// `pr.fix_instruction` body, the parts the line names, the chat item and the item of the tab "Claude Code" with a
// valid and an invalid body, in both languages, and the chat's pull naming the kind only to a hub with the feature on.
import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { chatKinds, chatQuery, CHAT_KINDS } from '../../src/core/chat/timeline';
import { fixInstructionParts, parseFixInstruction, PR_FIX_INSTRUCTION } from '../../src/core/chat/fixInstruction';
import type { PlatformConfig } from '../../src/core/config/check';
import { createI18n } from '../../src/core/i18n';
import { chatItem } from '../../src/ui/chat-items/pr.fix_instruction';
import { claudeItem } from '../../src/ui/claude-items/pr.fix_instruction';
import { I18nProvider } from '../../src/ui/i18n';
import { MAIN } from './chat-world';

const AT = Date.parse('2026-12-14T10:02:00.000Z');
const HEAD = 'abc1230000000000000000000000000000000002';
const TIP = 'def4560000000000000000000000000000000001';

const body = (overrides: Record<string, unknown> = {}) => ({
  order_id: '0190f000-0000-7000-8000-0000000000f1',
  repo: 'Org/App',
  number: 7,
  head_sha: HEAD,
  base_ref: 'develop',
  base_sha: TIP,
  instruction_version: 3,
  priority: 1,
  session_id: MAIN,
  ...overrides,
});

const LINE =
  "agent.dfx.swiss sent the instruction 'fix merge conflicts' (priority 1) for Org/App#7: head abc123000000, base " +
  'develop at def456000000';

function renderItem(item: typeof chatItem, value: unknown, locale: 'en' | 'de' = 'en') {
  const { Component } = item;
  return render(
    <I18nProvider value={createI18n(locale)}>
      <Component
        item={{ key: 'k', kind: PR_FIX_INSTRUCTION, at: AT, seq: 1, sessionId: MAIN, author: null, body: value }}
      />
    </I18nProvider>,
  );
}

describe('the pr.fix_instruction body', () => {
  it('takes the contract’s body and nothing else', () => {
    expect(parseFixInstruction(body())).toEqual(body());
    expect(parseFixInstruction(body({ head_sha: 'a'.repeat(64), base_sha: 'b'.repeat(64) }))).not.toBeNull();
    const { session_id: _dropped, ...withoutSession } = body();
    for (const wrong of [
      null,
      'x',
      withoutSession,
      body({ extra: 1 }),
      body({ order_id: 'x' }),
      body({ repo: 'no-slash' }),
      body({ repo: 'a/b/c' }),
      body({ number: 0 }),
      body({ number: 2 ** 31 }),
      body({ number: 1.5 }),
      body({ head_sha: HEAD.slice(0, 12) }),
      body({ head_sha: HEAD.toUpperCase() }),
      body({ base_sha: 'x'.repeat(40) }),
      body({ base_ref: '' }),
      body({ base_ref: 'a b' }),
      body({ base_ref: 'x'.repeat(256) }),
      body({ instruction_version: 1 }),
      body({ instruction_version: 4 }),
      body({ priority: 2 }),
      body({ session_id: null }),
    ]) {
      expect(parseFixInstruction(wrong), JSON.stringify(wrong)).toBeNull();
    }
  });

  it('reads a line sent before version 3 as well', () => {
    expect(parseFixInstruction(body({ instruction_version: 2 }))).not.toBeNull();
  });

  it('names the pull request, the head, the base branch and its tip by their first 12 characters', () => {
    expect(fixInstructionParts(parseFixInstruction(body())!)).toEqual({
      pull: 'Org/App#7',
      head: 'abc123000000',
      base: 'develop',
      tip: 'def456000000',
    });
  });
});

describe('the chat line', () => {
  it('shows the one line in the chat and in the tab "Claude Code", in both languages', () => {
    for (const item of [chatItem, claudeItem]) {
      const view = renderItem(item, body());
      expect(screen.getByTestId('chat.fix-instruction')).toHaveAttribute('data-order', body().order_id);
      expect(screen.getByTestId('chat.fix-instruction.text').textContent).toBe(LINE);
      view.unmount();
    }
    renderItem(chatItem, body(), 'de');
    expect(screen.getByTestId('chat.fix-instruction.text').textContent).toBe(
      'agent.dfx.swiss hat die Anweisung „fix merge conflicts“ (Priorität 1) für Org/App#7 gesendet: Head ' +
        'abc123000000, Basis develop bei def456000000',
    );
  });

  it('shows a neutral row with the code for a body that does not follow the contract', () => {
    for (const item of [chatItem, claudeItem]) {
      const view = renderItem(item, body({ priority: 2 }));
      expect(screen.queryByTestId('chat.fix-instruction')).toBeNull();
      expect(screen.getByTestId('chat.workvm.invalid')).toHaveTextContent('body_invalid');
      view.unmount();
    }
  });

  it('is named in the chat’s pull only to a hub that has the feature on', () => {
    const on = { features: { auto_fix_conflicts: true } } as unknown as PlatformConfig;
    const off = { features: { auto_fix_conflicts: false } } as unknown as PlatformConfig;
    expect(chatKinds(on)).toEqual([...CHAT_KINDS, PR_FIX_INSTRUCTION]);
    for (const config of [off, null, {} as PlatformConfig]) {
      expect(chatKinds(config)).toBe(CHAT_KINDS);
      expect(CHAT_KINDS).not.toContain(PR_FIX_INSTRUCTION);
    }
    expect(chatQuery('t', 's', on)).toEqual({ kinds: [...CHAT_KINDS, PR_FIX_INSTRUCTION], task: 't', session: 's' });
    expect(chatQuery('t')).toEqual({ kinds: CHAT_KINDS, task: 't' });
  });
});
