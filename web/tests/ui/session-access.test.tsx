// U-WEB-session (KONZEPT E-73, ADR-818 section 8): the session detail says why the session runs on its model access -
// the chosen subscription with the figure "net free" the hub decided with, written as "My subscriptions" writes it;
// the sessions it counted, and which of the two decided, by the hub's word alone; a kept subscription, the owner's own access, DFX access, a wait and a session
// without an access with their own sentences; the other candidates only counted, with a link to "My subscriptions".
// An older hub and a malformed decision show nothing while the rest of the detail stays.
import { screen, waitFor } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { accessDecision, sessionSubscriptions } from '../../src/core/consumption/consumption';
import shell from '../../src/core/i18n/catalog/shell.en.json';
import errors from '../../src/core/i18n/errors.en.json';
import german from '../../src/core/i18n/lazy/consumption.de.json';
import consumption from '../../src/core/i18n/lazy/consumption.en.json';
import { setPhase } from '../../src/core/store/slices/session';
import { loadSession } from '../../src/core/store/slices/sessions';
import { putTasks, type TaskRow } from '../../src/core/store/slices/tasks';
import { KIND } from '../../src/core/credentials/subscriptions';
import { SessionAccess } from '../../src/ui/screens/session/SessionAccess';
import { SessionScreen } from '../../src/ui/screens/session/SessionScreen';
import { credWorld, storedRecord, SUBSCRIPTION } from '../core/credentials/world';
import { actor } from '../core/log/world';
import { sessionRow, taskRow, type TaskWorld, taskWorld } from '../core/tasks/world';
import { MAIN, mount, TASK } from './chat-world';
import shared from './session-access.cases.json';

const SUB = '0190f000-0000-7000-8000-000000000801';
const SERVED = { access: 'subscription', current: null, served: [], unattributed_tokens: 0 };

function candidate(free: number | null, more: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    source: 'shared',
    eligible: true,
    reason: null,
    free_percent: free,
    measured_at: free === null ? null : '2026-12-04T09:55:00.000Z',
    placements: 0,
    rank: free,
    until: null,
    ...more,
  };
}

function decision(chosen: unknown, more: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    seq: 2,
    trigger: 'reading',
    decided_at: '2026-12-04T10:00:00.000Z',
    applied: true,
    kind: 'subscription',
    source: chosen === null ? null : 'file',
    wait: null,
    reason: null,
    chosen,
    most_free: chosen !== null,
    in_flight: false,
    candidates: [],
    ...more,
  };
}

const EMPTY = (): unknown => ({ subscriptions: [], shared: [] });

async function page(found: unknown, list = EMPTY): Promise<TaskWorld> {
  const t = await taskWorld();
  putTasks(t.store, [taskRow(t) as TaskRow]);
  t.client.on(`GET /v1/tasks/${TASK}`, () => ({ task: taskRow(t), sessions: [] }));
  t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_after: null }));
  t.client.on('GET /v1/me/subscriptions', list);
  t.client.on(`GET /v1/sessions/${MAIN}`, () => ({
    session: sessionRow(t, { session_id: MAIN, state: 'working' }),
    subscriptions: found === undefined ? SERVED : { ...SERVED, decision: found },
  }));
  mount(t, [{ path: '/o/:org/s/:session', element: <SessionScreen /> }], `/o/${t.org}/s/${MAIN}`);
  return t;
}

async function line(found: unknown, list = EMPTY): Promise<HTMLElement> {
  await page(found, list);
  return screen.findByTestId('session.access');
}

describe('why a session runs on its subscription', () => {
  it('names the chosen token file with the figure of the decision and counts the others', async () => {
    const others = [
      candidate(40, { subscription_id: SUB }),
      candidate(null),
      candidate(0, { source: 'file', label: 'max-02', eligible: false, reason: 'used_up' }),
    ];
    const found = await line(
      decision(candidate(72.46, { source: 'file', label: 'max-01', placements: 1, rank: 62.46 }), {
        candidates: others,
      }),
    );
    // the figures as the hub sent them, the quota written as "My subscriptions" writes it; what decided is its statement
    expect(found).toHaveTextContent(
      'Runs on max-01 – 72.5% free, other sessions counted: 1. No other subscription it may use had more free quota.',
    );
    expect(found).toHaveTextContent('Other subscriptions it may use: 2 usable, 1 not usable right now.');
    expect(found).toHaveTextContent('Chosen ');
    expect(found).toHaveAttribute('data-most-free', 'true');
    expect(found).toHaveAttribute('data-kind', 'subscription');
    expect(found).not.toHaveTextContent('does not carry out');
    // no second list: the candidates are not named, the line leads to the list of the subscriptions
    expect(found).not.toHaveTextContent('max-02');
    expect(found).not.toHaveTextContent(SUB);
    const link = screen.getByTestId('session.access.link');
    expect(link).toHaveAttribute('href', '/subscriptions/all');
    // the link the home screen and the settings have, not a second wording
    expect(shell['link.subscriptions']).toBe('Go to your AI subscriptions');
    expect(link).toHaveTextContent(shell['link.subscriptions']);
    expect(Object.keys(consumption)).not.toContain('decision.link');
  });

  it('says that a session keeps its subscription when the hub does not call it the freest', async () => {
    const kept = decision(candidate(12, { subscription_id: SUB }), { most_free: false, applied: false });
    const found = await line(kept, () => new Promise(() => undefined));
    // while the list of "My subscriptions" is read the chosen one is named by its ID, never by a name
    expect(found).toHaveTextContent(
      `Runs on ${SUB} – 12% free, other sessions counted: 0. It keeps the subscription it runs on while that stays`,
    );
    expect(found).toHaveAttribute('data-most-free', 'false');
    expect(found).toHaveTextContent("The device of this session does not carry out the hub's choice yet.");
    expect(found).not.toHaveTextContent('Other subscriptions');
  });

  it('says nothing of a subscription without an address, and the rest of the line stays', async () => {
    // the known list does not hold it (ADR-1892 section 6e)
    const found = await line(decision(candidate(12, { subscription_id: SUB }), { candidates: [candidate(null)] }));
    await waitFor(() => expect(found).not.toHaveTextContent('Runs on'));
    expect(found).not.toHaveTextContent(SUB);
    expect(found).toHaveTextContent(/^Other subscriptions it may use: 1 usable, 0 not usable right now\. Chosen /);
  });

  it.each([
    [
      'one without a reading',
      decision(candidate(null, { source: 'file', label: 'max-03' }), { most_free: false }),
      'Runs on max-03 – no figure of its quota.',
    ],
    [
      'one the reader may not see by name',
      decision(candidate(55)),
      'Runs on a subscription of the organization – 55% free, other sessions counted: 0. No other subscription it may',
    ],
    ['DFX access', decision(null, { kind: 'platform' }), 'Runs on DFX platform access.'],
    ['an own API key', decision(null, { kind: 'api_key', source: 'own' }), "Runs on the owner's own API key."],
    ['an own subscription', decision(null, { source: 'own' }), "Runs on the owner's own subscription."],
    [
      // the text the error catalog has for the hub's reason (`errors.en.json`), not a second wording
      'no access',
      decision(null, { kind: null, reason: 'model_access_unavailable' }),
      errors.model_access_unavailable.body,
    ],
    [
      'a reason the error catalog does not know',
      decision(null, { kind: null, reason: 'something_new' }),
      'No model access: no subscription was eligible.',
    ],
    ['no reason', decision(null, { kind: null }), 'No model access: no subscription was eligible.'],
  ])('writes the sentence of %s', async (_name, found, text) => {
    expect(await line(found)).toHaveTextContent(text);
  });

  it('names the wait with its end and the DFX choice', async () => {
    const wait = { until: '2026-12-04T14:05:00.000Z', dfx_choice: true };
    const found = await line(decision(null, { kind: null, reason: 'model_quota_exhausted', wait }));
    expect(errors.model_quota_exhausted.body).toBe('Every model access this session may use is used up for now.');
    expect(found).toHaveTextContent(errors.model_quota_exhausted.body);
    expect(found).not.toHaveTextContent('No model access:');
    expect(found).toHaveTextContent(/Waits for model quota until .+; DFX access could serve it with your consent\./);
    expect(found).toHaveAttribute('data-kind', '');
  });

  // the hub's shape of a session that waits on a subscription (`agent_hub.models.explain`, `test_explain.py`): the
  // chosen one is not eligible and carries the reason and its release, the order has a wait, `most_free` is false
  const WAIT = { until: '2026-12-04T14:05:00.000Z', dfx_choice: false };
  const waitsOn = (reason: string, free: number): Record<string, unknown> =>
    decision(candidate(free, { source: 'file', label: 'max-01', eligible: false, reason, until: WAIT.until }), {
      wait: WAIT,
      most_free: false,
    });

  it.each([
    ['used_up', 0, 'The subscription it waits on, max-01, is used up.'],
    ['refuses_model', 40, 'The subscription it waits on, max-01, does not cover its model right now.'],
    ['blocked', 40, 'The subscription it waits on, max-01, cannot be used right now.'],
  ])('says why a session waits on a subscription that is %s', async (reason, free, text) => {
    const found = await line(waitsOn(reason, free));
    expect(found).toHaveTextContent(text);
    // it does not run on it, and it does not keep it
    expect(found).not.toHaveTextContent('Runs on');
    expect(found).not.toHaveTextContent('keeps the subscription');
    expect(found).toHaveTextContent(/Waits for model quota until [^;]+\. Chosen/);
    expect(found).toHaveAttribute('data-most-free', 'false');
  });

  it('says that the counted sessions decided when the hub says so', async () => {
    const behind = candidate(80, { subscription_id: SUB, placements: 1, rank: 40 });
    const chosen = candidate(75, { source: 'file', label: 'max-01' });
    const found = await line(decision(chosen, { most_free: false, in_flight: true, candidates: [behind] }));
    expect(found).toHaveTextContent(
      'Runs on max-01 – 75% free, other sessions counted: 0. Another subscription it may use had no less free quota,' +
        ' but more sessions.',
    );
    expect(found).not.toHaveTextContent('No other subscription');
    // nothing is compared here: what decided is the hub's statement alone, whatever the figures
    const plain = accessDecision(decision(chosen, { candidates: [behind] }))!;
    expect(plain.inFlight).toBe(false);
  });

  it.each([
    ['an older hub', undefined],
    ['a session the hub never decided for', null],
    ['a malformed decision', { candidates: 'x' }],
  ])('shows nothing for %s and keeps the rest of the detail', async (_name, found) => {
    const t = await page(found);
    await waitFor(() => expect(t.store.getState().sessions.details[MAIN]?.status).toBe('ready'));
    expect(screen.queryByTestId('session.access')).toBeNull();
    expect(screen.getByTestId('session.subscriptions')).toBeInTheDocument();
  });

  it('keeps the decision while the session is read again and after a failed read', async () => {
    const t = await page(decision(candidate(72.46, { source: 'file', label: 'max-01' })));
    await waitFor(() => expect(t.store.getState().sessions.details[MAIN]?.subscriptions?.decision?.seq).toBe(2));
    t.client.on(`GET /v1/sessions/${MAIN}`, () => {
      throw new Error('offline');
    });
    await loadSession(t.context, MAIN);
    expect(t.store.getState().sessions.details[MAIN]).toMatchObject({ status: 'error' });
    expect(t.store.getState().sessions.details[MAIN]?.subscriptions?.decision?.chosen?.label).toBe('max-01');
  });
});

// The tool says the same line (`session show`, `decision.text`): `session-access.cases.json` holds one decision of the
// hub per branch with the sentence both must say; `tests/platform/tool/test_session_decision_text.py` reads the same
// file for the tool and holds its sentences equal to the catalogs of this client.
describe('the line of every branch, as the tool says it too', () => {
  const escaped = (text: string): string => text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  const texts = consumption as Record<string, string>;

  it.each(shared.cases)('says the sentence of $name', async (item) => {
    const chosen = item.chosen === null ? null : { ...shared.candidate, ...item.chosen };
    const raw: Record<string, unknown> = { ...shared.decision, chosen, ...item.more };
    const found = await line(raw);
    // the whole line in its order: the access, the wait, the device that does not carry it out, when it was chosen
    const wait = item.wait === null ? '' : ` ${escaped(texts[item.wait]!).replace('\\{at\\}', '.+')}`;
    const unapplied = raw.applied === false ? ` ${escaped(texts['decision.unapplied']!)}` : '';
    const whole = new RegExp(`^${escaped(item.text)}${wait}${unapplied} Chosen .+\\. Go to your AI subscriptions$`);
    expect(found).toHaveTextContent(whole);
    // a session that waits never says that it runs on the access it waits on
    if (item.wait !== null) expect(found).not.toHaveTextContent('Runs on');
  });

  it('names a subscription without a name in the case each German sentence asks for', () => {
    const texts = german as Record<string, string>;
    const unnamed = texts['decision.unnamed']!;
    // "auf" and "von" both take the dative the name is written in
    expect(unnamed).toBe('einem Abo der Organisation');
    for (const key of ['most', 'kept', 'flight', 'unread'])
      expect(texts[`decision.chosen.${key}`]).toMatch(/^Läuft auf \{name\} – /);
    for (const key of ['used_up', 'refuses_model', 'other'])
      expect(texts[`decision.chosen.waits.${key}`]).toMatch(/^Wartet auf Kontingent von \{name\}; das Abo /);
  });
});

/** A case of the name of a record: what it is, the fields of its body, the name the line shows, written by a stranger. */
type NameCase = [string, Record<string, unknown>, string, boolean];

const NAME_CASES: NameCase[] = [
  [
    'by its address, its name beside it',
    { email: SUBSCRIPTION.email, name: 'Team' },
    'claude@example.com (Team)',
    false,
  ],
  // a record from before without an address: its ID, its name beside it
  ['by its record ID when it has no address', { email: null, name: 'Team' }, `${SUB} (Team)`, false],
  // the address once, without brackets
  ['by its address when it has no name', { email: SUBSCRIPTION.email }, 'claude@example.com', false],
  // one that does not verify is never named by what it claims
  ['by its record ID when it does not verify', { name: 'Team' }, SUB, true],
];

describe('a record of the reader', () => {
  it.each(NAME_CASES)('is named as "My subscriptions" names it, %s', async (_case, fields, name, stranger) => {
    const t = await credWorld();
    setPhase(t.store, 'unlocked');
    const at = '2026-12-04T09:00:00.000Z';
    const row = { id: SUB, owner_id: t.me.id, primary: false, version: 1, epoch: 1, reading: null };
    t.client.on('GET /v1/me/subscriptions', () => ({ subscriptions: [{ ...row, created_at: at, updated_at: at }] }));
    const author = stranger ? { author: await actor('no writer') } : {};
    const record = await storedRecord(t, KIND, { ...SUBSCRIPTION, ...fields }, { id: SUB, ...author });
    t.client.on(`GET /v1/subscriptions/${SUB}`, () => ({ owner_id: t.me.id, primary: false, record }));
    const block = { ...SERVED, decision: decision(candidate(40, { subscription_id: SUB })) };
    const detail = { status: 'ready' as const, code: null, children: [], subscriptions: sessionSubscriptions(block)! };
    t.store.update('sessions', () => ({ details: { [MAIN]: detail } }));
    mount(t, [{ path: '/', element: <SessionAccess session={MAIN} /> }], '/');
    await waitFor(() =>
      expect(screen.getByTestId('session.access')).toHaveTextContent(
        `Runs on ${name} – 40% free, other sessions counted: 0. No other subscription it may use had more free quota.`,
      ),
    );
  });
});

describe('the decision of the hub as the client reads it', () => {
  it('reads every field and keeps the figure as the hub sent it', () => {
    const wait = { until: '2026-12-04T14:05:00.000Z', dfx_choice: true };
    const found = accessDecision(
      decision(candidate(72.46, { source: 'file', label: 'max-01', placements: 1, rank: 62.46 }), {
        wait,
        candidates: [candidate(0, { subscription_id: SUB, eligible: false, reason: 'used_up', until: wait.until })],
      }),
    );
    expect(found).toMatchObject({
      seq: 2,
      trigger: 'reading',
      applied: true,
      kind: 'subscription',
      source: 'file',
      reason: null,
      mostFree: true,
      inFlight: false,
      wait: { until: Date.parse(wait.until), dfxChoice: true },
      chosen: { source: 'file', label: 'max-01', subscriptionId: null, freePercent: 72.46, placements: 1, rank: 62.46 },
      candidates: [
        { subscriptionId: SUB, label: null, eligible: false, reason: 'used_up', until: Date.parse(wait.until) },
      ],
    });
    expect(found?.decidedAt).toBe(Date.parse('2026-12-04T10:00:00.000Z'));
    expect(found?.chosen?.measuredAt).toBe(Date.parse('2026-12-04T09:55:00.000Z'));
  });

  it("reads the owner's own subscription as a candidate without a name (ADR-818 amendment 2026-12-16)", () => {
    const refused = candidate(null, { source: 'own', eligible: false, reason: 'blocked' });
    const competed = candidate(32.5, { source: 'own' });
    const found = accessDecision(decision(candidate(36), { candidates: [competed, refused] }))!;
    expect(
      found.candidates.map((item) => [item.source, item.subscriptionId, item.label, item.eligible, item.reason]),
    ).toEqual([
      ['own', null, null, true, null],
      ['own', null, null, false, 'blocked'],
    ]);
    expect(found.candidates[0]!.freePercent).toBe(32.5);
  });

  it('answers null without a decision', () => {
    expect(accessDecision(undefined)).toBeNull();
    expect(accessDecision(null)).toBeNull();
  });

  it.each([
    ['no object', 'x'],
    ['no candidates', decision(null, { candidates: null })],
    ['a negative seq', decision(null, { seq: -1 })],
    ['no time', decision(null, { decided_at: 'today' })],
    ['a wait that is no object', decision(null, { wait: 'soon' })],
    ['a wait without its end', decision(null, { wait: { dfx_choice: true } })],
    ['a wait without the choice', decision(null, { wait: { until: '2026-12-04T14:05:00.000Z' } })],
    ['no trigger', decision(null, { trigger: 7 })],
    ['a kind that is no text', decision(null, { kind: 7 })],
    ['a source that is no text', decision(null, { source: 7 })],
    ['a reason that is no text', decision(null, { reason: 7 })],
    ['a chosen one that is no object', decision('max-01')],
    ['applied that is no flag', decision(null, { applied: 'yes' })],
    ['most_free that is no flag', decision(null, { most_free: null })],
    ['in_flight that is no flag', decision(null, { in_flight: 'yes' })],
    ['a candidate that is no object', decision(null, { candidates: ['x'] })],
    ['a candidate of another source', decision(candidate(1, { source: 'pool' }))],
    ['a record ID that is no text', decision(candidate(1, { subscription_id: 7 }))],
    ['a label that is no text', decision(candidate(1, { label: 7 }))],
    ['a candidate reason that is no text', decision(candidate(1, { reason: 7 }))],
    ['placements below zero', decision(candidate(1, { placements: -1 }))],
    ['a figure that is no number', decision(candidate(1, { free_percent: 'half' }))],
    ['a rank that is no number', decision(candidate(1, { rank: 'first' }))],
    ['a reading time that is no time', decision(candidate(1, { measured_at: 'today' }))],
    ['a release that is no time', decision(candidate(1, { until: 7 }))],
    ['eligible that is no flag', decision(candidate(1, { eligible: 'yes' }))],
  ])('refuses %s', (_name, found) => {
    expect(accessDecision(found)).toBeUndefined();
  });
});
