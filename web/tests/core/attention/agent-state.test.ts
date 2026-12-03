// U-WEB-core-attention-agent-state: the one state of a card of the start page (`core/attention/agent-state.ts`,
// 06-web.md section 4.0) – derived from the attention record, the main session and the task row, never from the ticket
// status; "Agent is working" only while a session really works; the reason beside the word only where it says more.
// The records cover every category and reason of contracts/enums/attention.json.
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';
import {
  AGENT_STATES,
  agentDetail,
  agentState,
  type AgentState,
  overviewHint,
  SINCE,
} from '../../../src/core/attention/agent-state';
import { WEB_DIR } from '../../helpers';

const catalog = (locale: string) =>
  JSON.parse(readFileSync(join(WEB_DIR, `src/core/i18n/catalog/attention.${locale}.json`), 'utf8')) as Record<
    string,
    string
  >;
const de = catalog('de');
const en = catalog('en');

const ENUMS = JSON.parse(readFileSync(join(WEB_DIR, '../contracts/enums/attention.json'), 'utf8')) as {
  readonly categories: readonly { readonly category: string; readonly reasons: readonly string[] }[];
};

const task = (state: string, main: string | null = 'm') => ({ state, main_session_id: main });
const record = (category: string, reason: string) => ({ category, reason });

/** The state of every record of the contracts while the task row and its main session are not known. */
const BY_RECORD: Readonly<Record<string, AgentState>> = {
  'needs_decision/question': 'question',
  'needs_decision/approval': 'question',
  'needs_decision/connection_missing': 'question',
  'needs_decision/credit_empty': 'question',
  'needs_decision/device_missing': 'question',
  'needs_decision/quota_choice': 'question',
  'needs_decision/assigned': 'assigned',
  'needs_decision/merge': 'merge',
  'blocked/session_failed': 'failed',
  'blocked/guest_error': 'failed',
  'blocked/device_unreachable': 'failed',
  'blocked/model_access_missing': 'failed',
  'blocked/no_capacity': 'failed',
  'blocked/operation_refused': 'failed',
  'blocked/device_failed': 'failed',
  'blocked/limit_reached': 'failed',
  'blocked/vm_set_aside': 'failed',
  'blocked/quota_wait': 'paused',
  'blocked/skills_unavailable': 'failed',
  'working/queued': 'starting',
  'working/starting': 'starting',
  'working/working': 'working',
  'working/operation': 'working',
  'working/subagents': 'working',
  'working/github_wait': 'working',
  'done/idle': 'result',
  'done/closed': 'closed',
  'done/unstarted': 'none',
};

describe('the one state of a card', () => {
  it('names every record of the contracts with exactly one word of the vocabulary', () => {
    const all = ENUMS.categories.flatMap(({ category, reasons }) => reasons.map((reason) => `${category}/${reason}`));
    expect(all.sort()).toEqual(Object.keys(BY_RECORD).sort());
    for (const key of all) {
      const [category, reason] = key.split('/') as [string, string];
      expect(agentState({ attention: record(category, reason), task: null, session: null }), key).toBe(BY_RECORD[key]);
    }
  });

  it('never says "Result ready" for a captured task whose agent never started (the hub derives done/idle)', () => {
    expect(agentState({ attention: record('done', 'idle'), task: task('idle', null), session: null })).toBe('none');
    expect(agentState({ attention: record('done', 'idle'), task: task('idle'), session: null })).toBe('result');
    // assigned to a person, never started: the person is awaited
    expect(
      agentState({ attention: record('needs_decision', 'assigned'), task: task('idle', null), session: null }),
    ).toBe('assigned');
  });

  it('reads an older hub’s working/quota_wait like blocked/quota_wait: paused, with the time it continues', () => {
    const old = record('working', 'quota_wait');
    const state = agentState({ attention: old, task: task('working'), session: 'working' });
    expect(state).toBe('paused');
    expect(agentDetail(old, state)).toBe(true);
  });

  it('keeps a list row filtered by an overview in that counter’s words without its record', () => {
    const row = (state: string, main: string | null = 'm', assignee: string | null = null) =>
      agentState({
        attention: overviewHint(OVERVIEW, { ...task(state, main), assignee_id: assignee }),
        task: task(state, main),
        session: null,
      });
    let OVERVIEW: string | null = 'waiting';
    // the row alone says "idle"; the hub listed it under "Needs a decision": a question, never "Result ready"
    expect(row('idle')).toBe('question');
    // a captured task of a person waits for that person
    expect(row('idle', null, 'p')).toBe('assigned');
    expect(row('idle', 'm', 'p')).toBe('question');
    // a row of an older hub carries no person at all
    expect(overviewHint('waiting', task('idle', null))).toEqual({ category: 'needs_decision', reason: '' });
    OVERVIEW = 'working';
    expect(row('working')).toBe('working');
    // still waiting for a computer or starting: "Starting", never "Agent is working"
    expect(row('scheduling')).toBe('starting');
    expect(row('starting')).toBe('starting');
    OVERVIEW = 'no_agent';
    expect(row('idle')).toBe('result');
    expect(row('idle', null)).toBe('none');
    // a device that is not reachable: the row says "scheduling", the counter "No agent" – failed, never "Starting"
    expect(row('scheduling')).toBe('failed');
    expect(row('failed')).toBe('failed');
    OVERVIEW = null;
    expect(overviewHint(OVERVIEW, task('idle'))).toBeNull();
    expect(overviewHint('other', task('idle'))).toBeNull();
    expect(agentDetail(overviewHint('no_agent', task('failed')), 'failed')).toBe(false);
  });

  it('keeps a list row filtered by a situation (HOT-53) in the words of that tile', () => {
    const row = (situation: string, state = 'idle', main: string | null = 'm') =>
      agentState({ attention: overviewHint(situation, task(state, main)), task: task(state, main), session: null });
    expect(row('answer')).toBe('question');
    expect(row('decision')).toBe('question');
    expect(row('person', 'idle', null)).toBe('assigned');
    expect(row('merge')).toBe('merge');
    expect(row('stuck', 'failed')).toBe('failed');
    expect(row('paused', 'scheduling')).toBe('paused');
    expect(row('result')).toBe('result');
    expect(row('todo', 'idle', null)).toBe('none');
    expect(row('working', 'starting')).toBe('starting');
    expect(row('working', 'working')).toBe('working');
  });

  it('says "Waiting for the merge" and "No agent started" for the reasons of HOT-53', () => {
    expect(agentState({ attention: record('needs_decision', 'merge'), task: task('idle'), session: 'idle' })).toBe(
      'merge',
    );
    expect(agentState({ attention: record('done', 'unstarted'), task: task('idle', null), session: null })).toBe(
      'none',
    );
    expect(SINCE.merge).toBe('needs_decision');
    // the word says it all: no reason beside it
    expect(agentDetail(record('needs_decision', 'merge'), 'merge')).toBe(false);
    expect(agentDetail(record('done', 'unstarted'), 'none')).toBe(false);
    expect(de['state.merge']).toBe('Wartet auf Merge');
    expect(en['state.assigned.name']).toBe('Waiting for {name}');
  });

  it('lets an open row overtake a done/closed record (a reopened task before the next frame)', () => {
    expect(agentState({ attention: record('done', 'closed'), task: task('idle'), session: 'idle' })).toBe('result');
    expect(agentState({ attention: record('done', 'closed'), task: task('idle', null), session: null })).toBe('none');
    expect(agentState({ attention: record('done', 'closed'), task: task('closed'), session: null })).toBe('closed');
  });

  it('gives every state the words of its "since" line, never those of the list it stands in', () => {
    expect(Object.keys(SINCE).sort()).toEqual([...AGENT_STATES].sort());
    for (const state of AGENT_STATES) {
      expect(en[`since.${SINCE[state]}`], state).toBeDefined();
      expect(de[`since.${SINCE[state]}`], state).toBeDefined();
    }
    expect(SINCE.result).toBe('done');
    expect(SINCE.paused).toBe('paused');
    expect(en['since.paused']).toBe('Paused for {duration}');
  });

  it('is the owner’s case: idle after a turn reads "Result ready – waiting for you", never "working"', () => {
    const state = agentState({ attention: record('done', 'idle'), task: task('idle'), session: 'idle' });
    expect(state).toBe('result');
    expect(en['state.result']).toBe('Result ready – waiting for you');
    expect(de['state.result']).toBe('Ergebnis liegt vor – wartet auf dich');
    expect(agentDetail(record('done', 'idle'), state)).toBe(false);
  });

  it('says "Agent is working" only while a session really works', () => {
    const working = record('working', 'working');
    expect(agentState({ attention: working, task: task('working'), session: 'working' })).toBe('working');
    expect(agentState({ attention: working, task: task('working'), session: null })).toBe('working');
    // the record still says "working", the main session already ended its turn, failed or starts again
    expect(agentState({ attention: working, task: task('working'), session: 'idle' })).toBe('result');
    expect(agentState({ attention: working, task: task('working'), session: 'failed' })).toBe('failed');
    expect(agentState({ attention: working, task: task('working'), session: 'agent_starting' })).toBe('starting');
    expect(agentState({ attention: working, task: task('working'), session: 'suspended' })).toBe('paused');
    // a session state this release does not know leaves the record's word
    expect(agentState({ attention: working, task: task('working'), session: 'mystery' })).toBe('working');
    // helpers or an action of the platform work while the main session waits for them
    expect(agentState({ attention: record('working', 'subagents'), task: task('working'), session: 'idle' })).toBe(
      'working',
    );
    expect(agentState({ attention: record('working', 'operation'), task: task('working'), session: 'idle' })).toBe(
      'working',
    );
  });

  it('is "Closed" for a closed task whatever its record says', () => {
    expect(agentState({ attention: record('needs_decision', 'question'), task: task('closed'), session: null })).toBe(
      'closed',
    );
    expect(agentDetail(record('blocked', 'device_unreachable'), 'closed')).toBe(false);
  });

  it('without a record follows the main session, then the task row', () => {
    const none = { attention: null };
    expect(agentState({ ...none, task: null, session: null })).toBe('none');
    // a captured task without a main session (E-41)
    expect(agentState({ ...none, task: task('idle', null), session: null })).toBe('none');
    expect(agentState({ ...none, task: task('starting'), session: 'working' })).toBe('working');
    expect(agentState({ ...none, task: task('idle'), session: 'stopped' })).toBe('result');
    expect(agentState({ ...none, task: task('idle'), session: 'stopping' })).toBe('result');
    expect(agentState({ ...none, task: task('starting'), session: 'resuming' })).toBe('starting');
    for (const state of ['requested', 'vm_assigning', 'vm_ready', 'sandbox_ready', 'prompt_delivering'])
      expect(agentState({ ...none, task: task('starting'), session: state })).toBe('starting');
    // the session is not known (or its state is not): the task row's state
    expect(agentState({ ...none, task: task('scheduling'), session: null })).toBe('starting');
    expect(agentState({ ...none, task: task('starting'), session: 'mystery' })).toBe('starting');
    expect(agentState({ ...none, task: task('working'), session: null })).toBe('working');
    expect(agentState({ ...none, task: task('idle'), session: null })).toBe('result');
    expect(agentState({ ...none, task: task('failed'), session: null })).toBe('failed');
    expect(agentState({ ...none, task: task('mystery'), session: null })).toBe('none');
    // a category this release does not know is read like no record
    expect(agentState({ attention: record('future', 'x'), task: task('idle'), session: 'idle' })).toBe('result');
  });

  it('shows the reason beside the word only where it says more', () => {
    const detail = (category: string, reason: string) => {
      const attention = record(category, reason);
      return agentDetail(attention, agentState({ attention, task: task('idle'), session: null }));
    };
    expect(detail('needs_decision', 'question')).toBe(false);
    expect(detail('needs_decision', 'assigned')).toBe(false);
    expect(detail('needs_decision', 'approval')).toBe(true);
    expect(detail('needs_decision', 'connection_missing')).toBe(true);
    expect(detail('blocked', 'device_unreachable')).toBe(true);
    expect(detail('working', 'queued')).toBe(true);
    expect(detail('working', 'starting')).toBe(false);
    expect(detail('working', 'working')).toBe(false);
    expect(detail('working', 'subagents')).toBe(true);
    expect(detail('blocked', 'quota_wait')).toBe(true);
    expect(detail('done', 'idle')).toBe(false);
    expect(detail('done', 'closed')).toBe(false);
    // an unknown reason or category has no words of its own beyond the state word
    expect(detail('blocked', 'mystery')).toBe(false);
    expect(detail('future', 'x')).toBe(false);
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
