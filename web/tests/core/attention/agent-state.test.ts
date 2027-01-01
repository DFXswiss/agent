// U-WEB-core-attention-agent-state: the one state of a card of the start page (`core/attention/agent-state.ts`,
// 06-web.md section 4.0). The hub derives the state word and the kind of its "since" line of every record
// (contracts/changes/ATTENTION-STATE.md; `tests/platform/hub/attention/test_served.py` proves every record of the
// contracts); the client has the words of the whole vocabulary and shows the reason beside the word only where it says
// more.
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';
import { AGENT_STATES, agentDetail, type AgentState } from '../../../src/core/attention/agent-state';
import { PULL_LACKS, SINCE_KINDS } from '../../../src/core/store/slices/attention';
import { WEB_DIR } from '../../helpers';

const catalog = (locale: string) =>
  JSON.parse(readFileSync(join(WEB_DIR, `src/core/i18n/catalog/attention.${locale}.json`), 'utf8')) as Record<
    string,
    string
  >;
const de = catalog('de');
const en = catalog('en');

const record = (category: string, reason: string) => ({ category, reason });

describe('the one state of a card', () => {
  it('has the words of every "since" kind the hub names', () => {
    for (const kind of SINCE_KINDS) {
      expect(en[`since.${kind}`], kind).toBeDefined();
      expect(de[`since.${kind}`], kind).toBeDefined();
    }
    expect(en['since.paused']).toBe('Paused for {duration}');
  });

  it('says "Waiting for the merge" and "Result ready" in the words of HOT-53 and of the owner', () => {
    expect(de['state.merge']).toBe('Wartet auf Merge');
    expect(en['state.assigned.name']).toBe('Waiting for {name}');
    expect(en['state.result']).toBe('Result ready – waiting for you');
    expect(de['state.result']).toBe('Ergebnis liegt vor – wartet auf dich');
  });

  it('has one text per thing a pull request lacks in both languages, and none says it waits for a merge', () => {
    const texts = (words: Record<string, string>) => PULL_LACKS.map((reason) => words[`reason.${reason}`]);
    for (const words of [de, en]) {
      expect(texts(words)).not.toContain(undefined);
      expect(new Set(texts(words)).size).toBe(PULL_LACKS.length);
      expect(texts(words)).not.toContain(words['state.merge']);
      expect(words['state.pull']).not.toBe(words['state.merge']);
    }
  });

  it('shows the reason beside the word only where it says more', () => {
    const detail = (category: string, reason: string, state: AgentState) =>
      agentDetail(record(category, reason), state);
    expect(detail('needs_decision', 'question', 'question')).toBe(false);
    expect(detail('needs_decision', 'assigned', 'assigned')).toBe(false);
    expect(detail('needs_decision', 'merge', 'merge')).toBe(false);
    expect(detail('needs_decision', 'approval', 'question')).toBe(true);
    expect(detail('done', 'pull_review_missing', 'pull')).toBe(true);
    expect(detail('needs_decision', 'connection_missing', 'question')).toBe(true);
    expect(detail('blocked', 'device_unreachable', 'failed')).toBe(true);
    // a wait and a device that does not answer say what they wait for (ADR-4759)
    expect(detail('pending', 'queued', 'starting')).toBe(true);
    expect(detail('pending', 'starting', 'starting')).toBe(false);
    expect(detail('pending', 'checks', 'waits')).toBe(true);
    expect(detail('unknown', 'device_silent', 'unknown')).toBe(true);
    expect(detail('working', 'working', 'working')).toBe(false);
    expect(detail('working', 'subagents', 'working')).toBe(true);
    expect(detail('blocked', 'quota_wait', 'paused')).toBe(true);
    // the wait for an agent's wake names its cause (KONZEPT E-106)
    expect(detail('blocked', 'wake_pending', 'paused')).toBe(true);
    expect(detail('blocked', 'wake_unknown', 'paused')).toBe(true);
    // an older hub's `working/quota_wait` names when it continues like `blocked/quota_wait`
    expect(detail('working', 'quota_wait', 'paused')).toBe(true);
    expect(detail('done', 'idle', 'result')).toBe(false);
    expect(detail('done', 'unstarted', 'none')).toBe(false);
    expect(detail('done', 'closed', 'closed')).toBe(false);
    // never on a closed task
    expect(detail('blocked', 'device_unreachable', 'closed')).toBe(false);
    // an unknown reason or category has no words of its own beyond the state word
    expect(detail('blocked', 'mystery', 'failed')).toBe(false);
    expect(detail('future', 'x', 'none')).toBe(false);
    expect(agentDetail(null, 'none')).toBe(false);
  });

  it('has the words of the whole vocabulary in German and English', () => {
    for (const state of AGENT_STATES) {
      expect(en[`state.${state}`], state).toBeTruthy();
      expect(de[`state.${state}`], state).toBeTruthy();
    }
    expect(en['state.working']).toBe('Agent is working');
    expect(de['state.working']).toBe('Agent arbeitet');
    expect(de['state.question']).toBe('Frage an dich');
    expect(de['state.starting']).toBe('Startet');
    expect(de['state.failed']).toBe('Fehlgeschlagen');
  });
});
