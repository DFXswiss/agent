// The shared fixture of the move of the agent state into the hub (contracts/changes/ATTENTION-STATE.md):
// `contracts/fixtures/api/orgs-attention.response/valid/agent-states.json` names every state word with written-out
// values. `tests/platform/hub/attention/test_served.py` proves the hub produces exactly them and
// `tests/platform/tool/test_attention.py` that the tool prints them; this suite renders them: every record is taken as
// the hub sent it, the card shows the hub's word with the words of its "since" line, the list of its overview and of
// its situation holds it, and the filter "mine" follows the person the hub names.
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import { createI18n } from '../../src/core/i18n';
import { createStore } from '../../src/core/store';
import {
  AGENT_STATES,
  type AttentionRow,
  attentionGroup,
  groupPage,
  isAttentionRow,
  matches,
  NEXT_ACTIONS,
  situationKind,
} from '../../src/core/store/slices/attention';
import { I18nProvider } from '../../src/ui/i18n';
import { AgentStateLine } from '../../src/ui/screens/home/AgentStateLine';
import { WEB_DIR } from '../helpers';

interface Item {
  readonly task: { readonly task_id: string; readonly owner_id: string };
  readonly attention: AttentionRow;
}

const SHARED = join(WEB_DIR, '../contracts/fixtures/api/orgs-attention.response/valid/agent-states.json');
const items = (JSON.parse(readFileSync(SHARED, 'utf8')) as { items: Item[] }).items;
const catalog = JSON.parse(readFileSync(join(WEB_DIR, 'src/core/i18n/catalog/attention.en.json'), 'utf8')) as Record<
  string,
  string
>;
const EN = createI18n('en');
const NOW = Date.parse('2026-11-21T13:00:00.000Z');

afterEach(cleanup);

describe('the shared fixture of the hub, the web client and the tool', () => {
  it('holds a record of every state word, each a valid record of the hub', () => {
    expect([...new Set(items.map((item) => item.attention.agent_state))].sort()).toEqual([...AGENT_STATES].sort());
    for (const { attention } of items) expect(isAttentionRow(attention), attention.task_id).toBe(true);
  });

  it('shows the hub’s word and the words of its "since" line on every card', () => {
    for (const { attention } of items) {
      render(
        <I18nProvider value={EN}>
          <AgentStateLine attention={attention} now={NOW} testId="card" />
        </I18nProvider>,
      );
      const line = screen.getByTestId('card.state');
      expect(line).toHaveAttribute('data-state', attention.agent_state);
      expect(line.textContent!.startsWith(EN.t(`attention.state.${attention.agent_state}`))).toBe(true);
      expect(catalog[`since.${attention.since_kind}`], attention.since_kind).toBeDefined();
      if (attention.next_action !== null) expect(NEXT_ACTIONS).toContain(attention.next_action);
      cleanup();
    }
  });

  it('says that it does not know the state of an agent whose computer takes no reminder', () => {
    const attention = items.find((item) => item.attention.reason === 'pulls_unheard')!.attention;
    for (const [locale, word, since] of [
      ['en', 'Unknown', 'Computer silent for 2 h'],
      ['de', 'Unbekannt', 'Rechner still seit 2 h'],
    ] as const) {
      const i18n = createI18n(locale);
      render(
        <I18nProvider value={i18n}>
          <AgentStateLine attention={attention} now={NOW} testId="card" />
        </I18nProvider>,
      );
      expect(screen.getByTestId('card.state')).toHaveTextContent(
        `${word} · ${i18n.t('attention.reason.pulls_unheard')}`,
      );
      expect(i18n.t(`attention.since.${attention.since_kind}`, { duration: '2 h' })).toBe(since);
      cleanup();
    }
  });

  it('says beside the failure of an agent that the reminders of the platform are used up, and only then', () => {
    const failed = items.filter((item) => item.attention.agent_state === 'failed').map((item) => item.attention);
    expect(failed.some((attention) => attention.pulls_unfinished === true)).toBe(true);
    expect(failed.some((attention) => attention.pulls_unfinished === undefined)).toBe(true);
    for (const attention of failed) {
      render(
        <I18nProvider value={EN}>
          <AgentStateLine attention={attention} now={NOW} testId="card" />
        </I18nProvider>,
      );
      expect(screen.getByTestId('card.reason')).toHaveTextContent(
        EN.t(`attention.reason.${attention.reason}` as never),
      );
      const pulls = screen.queryByTestId('card.pulls');
      if (attention.pulls_unfinished === true)
        expect(pulls).toHaveTextContent(EN.t('attention.reason.pulls_unfinished'));
      else expect(pulls).toBeNull();
      cleanup();
    }
    expect(isAttentionRow({ ...failed[0], pulls_unfinished: false })).toBe(false);
  });

  it('puts every record into the lists of the overview and the situation the hub names, and "mine" by its person', () => {
    const store = createStore();
    for (const { attention } of items) {
      for (const kind of ['no_agent', ...(attention.situation === null ? [] : [situationKind(attention.situation)])])
        groupPage(store, { org: 'o', category: kind as never, rows: [attention], nextBefore: null, first: false });
      const own = attention.situation === null ? null : situationKind(attention.situation);
      if (own !== null)
        expect(attentionGroup(store.getState().attention, 'o', own).ids, attention.task_id).toContain(
          attention.task_id,
        );
      const noAgent = attentionGroup(store.getState().attention, 'o', 'no_agent').ids.includes(attention.task_id);
      expect(noAgent, attention.task_id).toBe(attention.overview === 'no_agent');
      const mine = attentionGroup(store.getState().attention, 'o', 'needs_decision', {
        owner: attention.waits_for,
        after: null,
      });
      expect(matches(mine, attention)).toBe(attention.category === 'needs_decision');
    }
  });
});
