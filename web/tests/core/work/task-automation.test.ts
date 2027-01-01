// U-WEB-task-automation (ADR-906 section 8; WM-15b): the runs of the rules on a task and the offer to start an agent,
// read and answered through the routes of WM-14 - the answers checked against their contracts (the fixtures), every run
// and offer of the task asked for, the answer the hub confirmed, the refusals of an answer in their kinds and who may
// answer an offer.
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';
import { HubError } from '../../../src/core/net/signedFetch';
import {
  agentStartedAfter,
  answerOffer,
  automationSignal,
  mayAnswer,
  type Offer,
  OFFER_STATES,
  offerRefusal,
  parseOffer,
  parseOffers,
  parseTaskRuns,
  readNewestOffer,
  readTaskRuns,
  ruleOfDetail,
  TASK_RUNS_PAGE,
  TASK_RUNS_SHOWN,
} from '../../../src/core/work/task-automation';

const FIXTURES = join(import.meta.dirname, '../../../../contracts/fixtures/api');
const fixture = (path: string): unknown => JSON.parse(readFileSync(join(FIXTURES, path), 'utf8'));

const RULE = '0193a000-0000-7000-8000-000000001401';
const PERSON = '0193a000-0000-7000-8000-000000001403';
const RUN = '0193a000-0000-7000-8000-000000001404';
const TASK = '0193a000-0000-7000-8000-000000001405';
const OFFER = '0193a000-0000-7000-8000-000000001406';
const OTHER = '0193a000-0000-7000-8000-000000001407';

const offer = (extra: Record<string, unknown> = {}) => ({
  offer_id: OFFER,
  rule_id: RULE,
  run_id: RUN,
  task_id: TASK,
  offered_to: PERSON,
  created_at: '2026-12-19T10:00:01.000Z',
  state: 'open',
  answered_by: null,
  answered_at: null,
  ...extra,
});

/** A client that answers `answer` and records every request it was handed. */
function recording(answer: unknown) {
  const asked: { method: string; path: string; body: unknown }[] = [];
  const client = {
    request: async (method: string, path: string, options?: { body?: unknown }) => {
      asked.push({ method, path, body: options?.body });
      if (answer instanceof Error) throw answer;
      return answer;
    },
  };
  return { asked, context: { client } as never };
}

describe('the bounds of the task page', () => {
  it('shows five runs and reads the full list in the pages of the hub', () => {
    expect(TASK_RUNS_SHOWN).toBe(5);
    // the hub's largest page of the runs of a task (`RUNS_MAX` of `agent_hub.automation.store`)
    expect(TASK_RUNS_PAGE).toBe(200);
    expect(OFFER_STATES).toEqual(['open', 'taken', 'dismissed', 'lapsed']);
  });
});

describe('the answers of the offers', () => {
  it('takes the contract valid answers and refuses the invalid ones', () => {
    expect(parseOffers(fixture('task-offers.response/valid/basic.json'))).toEqual({
      items: [
        {
          id: OFFER,
          rule: RULE,
          run: RUN,
          task: TASK,
          offeredTo: PERSON,
          createdAt: '2026-12-19T10:00:01.000Z',
          state: 'open',
          answeredBy: null,
          answeredAt: null,
        },
      ],
      next: null,
    });
    expect(parseOffers(fixture('task-offers.response/invalid/state-unknown.json'))).toBeNull();
    const answered = fixture('task-offer-answer.response/valid/basic.json') as { offer: unknown };
    expect(parseOffer(answered.offer)?.state).toBe('dismissed');
    expect(parseOffer(answered.offer)?.answeredBy).toBe(PERSON);
  });

  it('refuses an offer out of its form', () => {
    for (const bad of [
      null,
      'offer',
      offer({ offer_id: 'x' }),
      offer({ rule_id: 7 }),
      offer({ run_id: null }),
      offer({ task_id: undefined }),
      offer({ offered_to: 'someone' }),
      offer({ created_at: '' }),
      offer({ state: 'taken-over' }),
      offer({ answered_by: 'x' }),
      offer({ answered_at: 5 }),
    ]) {
      expect(parseOffer(bad)).toBeNull();
    }
    // an offer to nobody (no person of the task wrote it then) is in form
    expect(parseOffer(offer({ offered_to: null }))?.offeredTo).toBeNull();
  });

  it('refuses a page out of its form', () => {
    for (const bad of [
      null,
      { offers: 'none', next_before: null },
      { offers: [offer()], next_before: 7 },
      { offers: [offer(), { offer_id: OFFER }], next_before: null },
      { offers: Array.from({ length: 201 }, () => offer()), next_before: null },
    ]) {
      expect(parseOffers(bad)).toBeNull();
    }
  });
});

describe('the answers of the runs of a task', () => {
  it('takes the contract valid answer and refuses the invalid one', () => {
    const page = parseTaskRuns(fixture('task-rule-runs.response/valid/basic.json'));
    expect(page?.items.map((run) => [run.id, run.outcome, run.depth])).toEqual([
      [RUN, 'done', 0],
      ['0193a000-0000-7000-8000-000000001408', 'loop', 2],
    ]);
    expect(page?.next).toBe('0193a000-0000-7000-8000-000000001408');
    expect(parseTaskRuns(fixture('task-rule-runs.response/invalid/outcome-unknown.json'))).toBeNull();
  });

  it('takes the cursor of the order it asked for: a run for the newest first, the text of the hub for the oldest', () => {
    const newest = fixture('task-rule-runs.response/valid/basic.json');
    const oldest = fixture('task-rule-runs.response/valid/oldest.json') as { next_before: string };
    expect(parseTaskRuns(oldest, 'oldest')?.next).toBe(oldest.next_before);
    expect(parseTaskRuns(oldest, 'newest')).toBeNull();
    expect(parseTaskRuns(newest, 'oldest')).toBeNull();
    expect(parseTaskRuns({ ...oldest, next_before: 'not a cursor' }, 'oldest')).toBeNull();
    // the last page names none in either order
    expect(parseTaskRuns({ ...oldest, next_before: null }, 'oldest')?.next).toBeNull();
  });
});

describe('the reads', () => {
  it('reads one page of the runs of a task, with the position of the next', async () => {
    const answer = fixture('task-rule-runs.response/valid/basic.json');
    const { asked, context } = recording(answer);
    const page = await readTaskRuns(context, TASK, TASK_RUNS_SHOWN);
    expect(page.items).toHaveLength(2);
    expect(asked).toEqual([{ method: 'GET', path: `/v1/tasks/${TASK}/rule-runs?limit=5`, body: undefined }]);
    await readTaskRuns(context, TASK, TASK_RUNS_PAGE, RUN);
    expect(asked[1]!.path).toBe(`/v1/tasks/${TASK}/rule-runs?limit=200&before=${RUN}`);
  });

  it('takes no run of another task and no answer out of form', async () => {
    const answer = fixture('task-rule-runs.response/valid/basic.json');
    await expect(readTaskRuns(recording(answer).context, OTHER, 5)).rejects.toBeInstanceOf(HubError);
    await expect(readTaskRuns(recording({ runs: 'x' }).context, TASK, 5)).rejects.toBeInstanceOf(HubError);
  });

  it('reads the newest offer only, and none of another task', async () => {
    const { asked, context } = recording({ offers: [offer()], next_before: OFFER });
    expect((await readNewestOffer(context, TASK))?.id).toBe(OFFER);
    expect(asked).toEqual([{ method: 'GET', path: `/v1/tasks/${TASK}/offers?limit=1`, body: undefined }]);
    expect(await readNewestOffer(recording({ offers: [], next_before: null }).context, TASK)).toBeNull();
    await expect(readNewestOffer(recording({ offers: [offer()], next_before: null }).context, OTHER)).rejects.toThrow();
    await expect(readNewestOffer(recording({ offers: 1 }).context, TASK)).rejects.toBeInstanceOf(HubError);
  });
});

describe('the answer of an offer', () => {
  it('sends the answer and takes it only when the hub confirms that answer', async () => {
    const { asked, context } = recording({ offer: offer({ state: 'taken', answered_by: PERSON, answered_at: 'x' }) });
    const answered = await answerOffer(context, TASK, OFFER, 'taken');
    expect(answered.state).toBe('taken');
    expect(asked).toEqual([
      { method: 'POST', path: `/v1/tasks/${TASK}/offers/${OFFER}/answer`, body: { answer: 'taken' } },
    ]);
    // another state, another offer or no offer at all is no confirmation
    for (const body of [
      { offer: offer({ state: 'dismissed' }) },
      { offer: offer({ offer_id: OTHER, state: 'taken' }) },
      { offer: offer({ task_id: OTHER, state: 'taken' }) },
      {},
      null,
    ]) {
      await expect(answerOffer(recording(body).context, TASK, OFFER, 'taken')).rejects.toBeInstanceOf(HubError);
    }
  });

  it('names the refusals of an answer in their kinds', () => {
    expect(offerRefusal(new HubError('conflict', 409, { reason: 'state' }))).toBe('answered');
    expect(offerRefusal(new HubError('forbidden', 403))).toBe('forbidden');
    expect(offerRefusal(new HubError('not_found', 404))).toBe('gone');
    expect(offerRefusal(new HubError('unavailable', 503))).toBe('failed');
    expect(offerRefusal(new Error('network'))).toBe('failed');
  });
});

describe('who answers an offer', () => {
  const open = parseOffer(offer()) as Offer;
  it('is the person it was made to, while it is open and that person may write the task', () => {
    expect(mayAnswer(open, PERSON, true)).toBe(true);
    expect(mayAnswer(open, OTHER, true)).toBe(false);
    expect(mayAnswer(open, PERSON, false)).toBe(false);
    expect(mayAnswer(open, null, true)).toBe(false);
    for (const state of ['taken', 'dismissed', 'lapsed'] as const) {
      expect(mayAnswer({ ...open, state }, PERSON, true)).toBe(false);
    }
  });

  it('is whoever may write the task for an offer made to nobody', () => {
    const nobody: Offer = { ...open, offeredTo: null };
    expect(mayAnswer(nobody, OTHER, true)).toBe(true);
    expect(mayAnswer(nobody, OTHER, false)).toBe(false);
  });
});

describe('what makes the section read again, and an agent started after an offer', () => {
  const note = (id: string, kind: string, task: string | null, created: string) => ({
    notification_id: id,
    kind,
    org_id: OTHER,
    wg_id: null,
    task_id: task,
    ref: null,
    detail: null,
    target: { kind: 'task', org: OTHER, task: task ?? TASK },
    created_at: created,
    read_at: null,
  });

  it('is the newest notification of an offer or a rule notice of the task, and nothing else', () => {
    const rows = {
      a: note('a', 'task.agent_offer', TASK, '2026-12-19T10:00:01.000Z'),
      b: note('b', 'automation.notice', TASK, '2026-12-19T10:00:03.000Z'),
      c: note('c', 'automation.notice', OTHER, '2026-12-19T10:00:09.000Z'),
      d: note('d', 'task.status', TASK, '2026-12-19T10:00:09.000Z'),
    };
    expect(automationSignal(rows, TASK)).toBe('b');
    expect(automationSignal({ c: rows.c, d: rows.d }, TASK)).toBe('');
    expect(automationSignal({}, TASK)).toBe('');
    // two of the same time: the one with the higher ID, whatever their order
    const [e, f] = ['e', 'f'].map((id) => note(id, 'automation.notice', TASK, '2026-12-19T10:00:09.000Z'));
    expect(automationSignal({ e: e!, f: f! }, TASK)).toBe('f');
    expect(automationSignal({ f: f!, e: e! }, TASK)).toBe('f');
  });

  it('is a main session of the task created after the offer, as the hub names it', () => {
    const open = parseOffer(offer()) as Offer;
    const LATE = '2026-12-19T10:05:00.000Z';
    const sessions = (created: string, extra: Record<string, unknown> = { agent_path: null }) =>
      ({
        [RUN]: { row: { session_id: RUN, created_at: created, ...extra }, transitions: [], estimatedAt: null },
      }) as never;
    expect(agentStartedAfter(open, { main_session_id: RUN }, sessions(LATE))).toBe(true);
    // a session from before the offer, none, one the store does not hold, a subagent, or an older hub's row
    expect(agentStartedAfter(open, { main_session_id: RUN }, sessions('2026-12-19T09:00:00.000Z'))).toBe(false);
    expect(agentStartedAfter(open, { main_session_id: null }, sessions(LATE))).toBe(false);
    expect(agentStartedAfter(open, { main_session_id: OTHER }, sessions(LATE))).toBe(false);
    expect(agentStartedAfter(open, { main_session_id: RUN }, sessions(LATE, { agent_path: '1' }))).toBe(false);
    expect(agentStartedAfter(open, { main_session_id: RUN }, sessions(LATE, {}))).toBe(false);
  });
});

describe('the rule of a change', () => {
  it('is the rule an audit row of the hub names, else none', () => {
    expect(ruleOfDetail({ status: 'completed', rule_id: RULE, run_id: RUN }, null)).toBe(RULE);
    // a person's or an agent's row is never a rule's, and a rule ID out of form names none
    expect(ruleOfDetail({ rule_id: RULE }, PERSON)).toBeNull();
    expect(ruleOfDetail({ rule_id: 'rule' }, null)).toBeNull();
    expect(ruleOfDetail({ rule_id: 7 }, null)).toBeNull();
    expect(ruleOfDetail({}, null)).toBeNull();
  });
});
