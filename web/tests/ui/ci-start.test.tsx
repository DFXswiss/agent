// "Start checks" of a pull request and the sub-page of every start in jsdom (docs/platform/pull-request-records.md,
// "The comments end"; `ui/cistart`): a writer names light checks, at least one, of exactly the head the hub keeps and the
// stored start comes first; the section shows the newest five with their state in words - the derived states of the
// hub too - and "Show all {n}" with the hub's number once it holds more; a person without write access gets no control; the switch
// hides the section and the sub-page reads nothing while it is off; the sub-page pages with `before` while the hub says
// `cut`, and a malformed address says that it is none. Every call is one of the hub's routes - never GitHub.
import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import type { PlatformConfig } from '../../src/core/config/check';
import { HubError } from '../../src/core/net/signedFetch';
import { setConfig } from '../../src/core/store/slices/config';
import { CiStartSection } from '../../src/ui/cistart/CiStartSection';
import { CiStartsAllScreen } from '../../src/ui/cistart/CiStartsAll';
import { CiStartSections } from '../../src/ui/screens/github-pull/PullDeepLinkScreen';
import { taskWorld, type TaskWorld } from '../core/tasks/world';
import { mount } from './chat-world';
import { explained } from './explained';
import { readOn } from './reach';

const HEAD = 'a'.repeat(40);
const NEW_HEAD = 'b'.repeat(40);
const TIME = '2026-12-23T18:00:00.000Z';
const PULL = '/github/DFXswiss/agent/pull/42';
const ALL_ROUTE = '/github/:owner/:repo/pull/:number/ci-starts/:wg';
const OTHER_WG = '0193002d-0000-7000-8000-0000000000ff';

let seq = 0;
/** A start as the hub answers it, each newer than the one before; `changes` replace its fields. */
const start = (changes: Record<string, unknown> = {}) => {
  seq += 1;
  return {
    id: `0193002d-0000-7000-8000-${String(seq).padStart(12, '0')}`,
    repo: 'dfxswiss/agent',
    number: 42,
    head_sha: HEAD,
    checks: [],
    actor_id: '0193002d-0000-7000-8000-0000000000a1',
    state: 'taken',
    reason: null,
    created_at: TIME,
    ended_at: TIME,
    device_id: '0193002d-0000-7000-8000-0000000000d1',
    ...changes,
  };
};

const row = () => ({
  repo: 'dfxswiss/agent',
  number: 42,
  base: 'develop',
  head: 'feature/x',
  head_sha: HEAD,
  state: 'open',
  draft: false,
  read_at: TIME,
});

const startsPath = (wg: string) => `/v1/workgroups/${wg}/ci-starts`;
const onlyHub = (t: TaskWorld) => t.client.calls.every((call) => call.target.startsWith('/v1/'));
const switchOn = (t: TaskWorld, on: boolean) =>
  act(() => setConfig(t.store, { features: { ci_start_action: on } } as unknown as PlatformConfig));

/** Name a light check and start it. */
const ask = () => {
  fireEvent.change(screen.getByTestId('ci.start.names'), { target: { value: 'lint' } });
  fireEvent.click(screen.getByTestId('ci.start.ask'));
};

/** The section of the world's workgroup on a page of its own, the hub answering the head (`pull`) and `listed`. */
function section(t: TaskWorld, listed: () => unknown, wg = t.wg, pull: () => unknown = row) {
  t.client.on(`GET /v1/orgs/${t.org}/pulls/DFXswiss/agent/42`, pull);
  t.client.on(`GET ${startsPath(wg)}`, listed);
  return mount(
    t,
    [
      { path: '/', element: <CiStartSection org={t.org} wg={wg} repo="DFXswiss/agent" number={42} /> },
      { path: ALL_ROUTE, element: <p data-testid="all-page">all</p> },
    ],
    '/',
  );
}

describe('the section "Start checks"', () => {
  it('starts the named checks, at least one, of exactly the head the hub keeps', async () => {
    const t = await taskWorld();
    const stored: unknown[] = [];
    t.client.on(`POST ${startsPath(t.wg)}`, (body) => {
      const sent = body as { checks: string[] };
      // the hub stores the names sorted
      stored.unshift(start({ state: 'open', ended_at: null, device_id: null, checks: [...sent.checks].sort() }));
      return stored[0];
    });
    section(t, () => ({ starts: [...stored], cut: false, total: stored.length }));
    expect(await screen.findByTestId('ci.start.none')).toBeVisible();
    const form = await screen.findByTestId('ci.start.form');
    expect(within(form).getByTestId('ci.start.head')).toHaveAttribute('data-sha', HEAD);
    expect(explained('ci.start.info')).toContain('for exactly the head shown here');
    expect(explained('ci.start.names.info')).toContain('Heavy checks never run in the CI.');
    // without a name there is nothing to start: it once meant every heavy check
    expect(screen.getByTestId('ci.start.ask')).toBeDisabled();
    fireEvent.submit(form);
    // a name the comment command would not read is refused before anything is sent
    fireEvent.change(screen.getByTestId('ci.start.names'), { target: { value: 'Bad Name' } });
    expect(screen.getByTestId('ci.start.ask')).toBeDisabled();
    fireEvent.submit(form);
    expect(t.client.of(`POST ${startsPath(t.wg)}`)).toHaveLength(0);
    // two checks, as the comment `/agent-ci run <head> lint format` names them
    fireEvent.change(screen.getByTestId('ci.start.names'), { target: { value: 'lint  format' } });
    fireEvent.click(screen.getByTestId('ci.start.ask'));
    await waitFor(() => expect(screen.getAllByTestId('ci.start.row')).toHaveLength(1));
    const [sent] = t.client.of(`POST ${startsPath(t.wg)}`);
    expect(sent!.body).toEqual({ repo: 'dfxswiss/agent', number: 42, head_sha: HEAD, checks: ['lint', 'format'] });
    expect(screen.getByTestId('ci.start.state')).toHaveAttribute('data-state', 'open');
    expect(screen.getByTestId('ci.start.row')).toHaveTextContent('format, lint');
    expect(screen.getByTestId('ci.start.names')).toHaveValue('');
    expect(onlyHub(t)).toBe(true);
  });

  it('names the number of starts only as the hub counts them, also after a new one', async () => {
    const t = await taskWorld();
    const stored = Array.from({ length: 5 }, () => start());
    let answers = true;
    t.client.on(`POST ${startsPath(t.wg)}`, () => {
      stored.unshift(start({ state: 'open', ended_at: null, device_id: null }));
      return stored[0];
    });
    section(t, () => {
      if (!answers) throw new HubError('unavailable', 503);
      return { starts: stored.slice(0, 5), cut: stored.length > 5, total: stored.length };
    });
    await waitFor(() => expect(screen.getAllByTestId('ci.start.row')).toHaveLength(5));
    expect(screen.queryByTestId('ci.start.overview.show-all')).toBeNull();
    // the hub cannot be read after the start: the way to all of them has no number
    answers = false;
    await screen.findByTestId('ci.start.form');
    ask();
    const all = await screen.findByTestId('ci.start.overview.show-all');
    expect(all).toHaveTextContent(/^Show all$/);
    expect(screen.getAllByTestId('ci.start.row')[0]).toHaveAttribute('data-start', stored[0]!.id);
    expect(screen.queryByTestId('ci.start.list.failed')).toBeNull();
    answers = true;
    await waitFor(() => expect(screen.getByTestId('ci.start.ask')).toHaveTextContent('Start checks'));
    ask();
    await waitFor(() => expect(screen.getByTestId('ci.start.overview.show-all')).toHaveTextContent('Show all 7'));
    expect(screen.getAllByTestId('ci.start.row')).toHaveLength(5);
  });

  it('shows the newest five with their state in words and "Show all {n}" once the hub holds more', async () => {
    const t = await taskWorld();
    const starts = [
      start({ state: 'not_the_head' }),
      start({ state: 'not_open' }),
      start({ state: 'refused', reason: 'unknown_check', checks: ['nope'] }),
      start({ state: 'expired', ended_at: null, device_id: null }),
      start({ state: 'open', waiting: 'head_not_synced', ended_at: null, device_id: null }),
      start(),
    ];
    const { router } = section(t, () => ({ starts, cut: true, total: 1234 }));
    await waitFor(() => expect(screen.getAllByTestId('ci.start.row')).toHaveLength(5));
    const states = screen.getAllByTestId('ci.start.state').map((item) => item.getAttribute('data-state'));
    expect(states).toEqual(['not_the_head', 'not_open', 'refused', 'expired', 'open']);
    expect(screen.getByText('Not started: the head was pushed over')).toBeVisible();
    expect(screen.getByText('Not started: the pull request is closed')).toBeVisible();
    const reasons = screen.getAllByTestId('ci.start.row.reason').map((item) => item.getAttribute('data-reason'));
    expect(reasons).toEqual(['unknown_check', 'head_not_synced']);
    // the section asks for the five it shows
    expect(t.client.of(`GET ${startsPath(t.wg)}`)[0]!.target).toMatch(/&limit=5$/);
    const all = screen.getByTestId('ci.start.overview.show-all');
    expect(all).toHaveTextContent('Show all 1,234');
    expect(all).toHaveAttribute('href', `${PULL}/ci-starts/${t.wg}`);
    fireEvent.click(all);
    expect(await screen.findByTestId('all-page')).toBeVisible();
    expect(router.state.location.pathname).toBe(`${PULL}/ci-starts/${t.wg}`);
  });

  it('leads to every start also when the first page of the hub is cut', async () => {
    const t = await taskWorld();
    section(t, () => ({ starts: [start(), start()], cut: true }));
    await waitFor(() => expect(screen.getAllByTestId('ci.start.row')).toHaveLength(2));
    // a hub that names no number: the link stands without one
    expect(screen.getByTestId('ci.start.overview.show-all')).toHaveTextContent(/^Show all$/);
  });

  it('shows no way to every start while the section shows them all', async () => {
    const t = await taskWorld();
    section(t, () => ({ starts: [start(), start()], cut: false }));
    await waitFor(() => expect(screen.getAllByTestId('ci.start.row')).toHaveLength(2));
    expect(screen.queryByTestId('ci.start.overview.show-all')).toBeNull();
  });

  it('shows the reason of a refused start and, after a moved head, the head the hub keeps now', async () => {
    const t = await taskWorld();
    let head = HEAD;
    t.client.on(`POST ${startsPath(t.wg)}`, () => {
      head = NEW_HEAD; // pushed meanwhile: the hub refuses the old head and keeps the new one
      throw new HubError('conflict', 409, { reason: 'not_the_head' });
    });
    section(
      t,
      () => ({ starts: [], cut: false }),
      t.wg,
      () => ({ ...row(), head_sha: head }),
    );
    expect(await screen.findByTestId('ci.start.head')).toHaveAttribute('data-sha', HEAD);
    ask();
    const refusal = await screen.findByTestId('ci.start.refusal');
    expect(refusal).toHaveTextContent('This is not the current head of the pull request.');
    expect(within(refusal).getByTestId('ci.start.refusal.reason')).toHaveAttribute('data-reason', 'not_the_head');
    // the section read the hub's state again: the form now names the new head, and a start asks for exactly it
    await waitFor(() => expect(screen.getByTestId('ci.start.head')).toHaveAttribute('data-sha', NEW_HEAD));
    expect(t.client.of(`GET ${startsPath(t.wg)}`)).toHaveLength(2);
    t.client.on(`POST ${startsPath(t.wg)}`, () => start({ state: 'open', head_sha: NEW_HEAD, ended_at: null }));
    ask();
    await waitFor(() => expect(screen.queryByTestId('ci.start.refusal')).toBeNull());
    const sent = t.client.of(`POST ${startsPath(t.wg)}`).map((call) => (call.body as { head_sha: string }).head_sha);
    expect(sent).toEqual([HEAD, NEW_HEAD]);
    expect(onlyHub(t)).toBe(true);
  });

  it('says that the head or the starts could not be read, and reads them again on request', async () => {
    const t = await taskWorld();
    let failing = true;
    section(
      t,
      () => {
        if (failing) throw new HubError('unavailable', 503);
        return { starts: [start()], cut: false };
      },
      t.wg,
      () => {
        if (failing) throw new HubError('unavailable', 503);
        return row();
      },
    );
    expect(await screen.findByTestId('ci.start.target.failed')).toBeVisible();
    expect(await screen.findByTestId('ci.start.list.failed')).toBeVisible();
    expect(screen.queryByTestId('ci.start.form')).toBeNull();
    expect(screen.queryByTestId('ci.start.row')).toBeNull();
    failing = false;
    fireEvent.click(screen.getByTestId('ci.start.read'));
    expect(await screen.findByTestId('ci.start.form')).toBeVisible();
    await waitFor(() => expect(screen.getAllByTestId('ci.start.row')).toHaveLength(1));
    expect(screen.queryByTestId('ci.start.target.failed')).toBeNull();
    expect(screen.queryByTestId('ci.start.list.failed')).toBeNull();
  });

  it('shows a new start alone while the earlier ones could not be read', async () => {
    const t = await taskWorld();
    const made = start({ state: 'open', ended_at: null, device_id: null });
    t.client.on(`POST ${startsPath(t.wg)}`, () => made);
    section(t, () => {
      throw new HubError('unavailable', 503);
    });
    expect(await screen.findByTestId('ci.start.list.failed')).toBeVisible();
    await screen.findByTestId('ci.start.form');
    ask();
    expect(await screen.findByTestId('ci.start.row')).toHaveAttribute('data-start', made.id);
    expect(screen.queryByTestId('ci.start.list.failed')).toBeNull();
    expect(screen.queryByTestId('ci.start.overview.show-all')).toBeNull();
  });

  it('offers no control in a workgroup the person cannot write', async () => {
    const t = await taskWorld();
    section(t, () => ({ starts: [], cut: false }), OTHER_WG);
    expect(await screen.findByTestId('ci.start.no_write')).toBeVisible();
    expect(screen.queryByTestId('ci.start.form')).toBeNull();
    expect(t.client.of(`POST ${startsPath(OTHER_WG)}`)).toHaveLength(0);
  });

  it('is shown only while the hub has the switch on', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/orgs/${t.org}/pulls/DFXswiss/agent/42`, () => row());
    t.client.on(`GET ${startsPath(t.wg)}`, () => ({ starts: [], cut: false }));
    const hits = [
      { org: t.org, link: { wg: t.wg } },
      { org: t.org, link: { wg: t.wg } },
    ] as never;
    const element = <CiStartSections pull={{ repo: 'DFXswiss/agent', number: 42 }} hits={hits} />;
    mount(t, [{ path: '/', element }], '/');
    await waitFor(() => expect(screen.queryByTestId('ci.start.section')).toBeNull());
    expect(t.client.of(`GET ${startsPath(t.wg)}`)).toHaveLength(0);
    switchOn(t, true);
    // one section per workgroup that links the pull request
    await waitFor(() => expect(screen.getAllByTestId('ci.start.section')).toHaveLength(1));
    expect(screen.getByTestId('ci.start.section')).toHaveAttribute('data-wg', t.wg);
  });
});

describe('the sub-page of every start', () => {
  const open = (t: TaskWorld, path: string) =>
    mount(
      t,
      [
        { path: ALL_ROUTE, element: <CiStartsAllScreen /> },
        { path: '/github/:owner/:repo/pull/:number', element: <p data-testid="pull-page">pull</p> },
      ],
      path,
    );

  it('lists every start, 20 a page from the hub, and asks for the next page before the last one', async () => {
    const t = await taskWorld();
    switchOn(t, true);
    const first = Array.from({ length: 20 }, () => start());
    const second = [start({ state: 'refused', reason: 'unknown_check', checks: ['nope'] }), start()];
    t.client.on(`GET ${startsPath(t.wg)}`, (_body, target) =>
      target.includes('before=') ? { starts: second, cut: false } : { starts: first, cut: true },
    );
    open(t, `${PULL}/ci-starts/${t.wg}`);
    await waitFor(() => expect(screen.getAllByTestId('ci.start.row')).toHaveLength(20));
    expect(screen.getByTestId('ci.starts.all.title')).toHaveTextContent('DFXswiss/agent#42');
    readOn('ci.starts.all.rows');
    await waitFor(() => expect(screen.getAllByTestId('ci.start.row')).toHaveLength(22));
    const targets = t.client.of(`GET ${startsPath(t.wg)}`).map((call) => call.target);
    expect(targets).toEqual([
      `${startsPath(t.wg)}?repo=dfxswiss%2Fagent&number=42&limit=20`,
      `${startsPath(t.wg)}?repo=dfxswiss%2Fagent&number=42&limit=20&before=${first[19]!.id}`,
    ]);
    // the hub said that nothing older follows: no further page is read
    expect(screen.queryByTestId('ci.starts.all.rows.older')).toBeNull();
    fireEvent.click(screen.getByTestId('ci.starts.all.back'));
    expect(await screen.findByTestId('pull-page')).toBeVisible();
    expect(onlyHub(t)).toBe(true);
  });

  it('says that the first page could not be read', async () => {
    const t = await taskWorld();
    switchOn(t, true);
    t.client.on(`GET ${startsPath(t.wg)}`, () => {
      throw new HubError('unavailable', 503);
    });
    open(t, `${PULL}/ci-starts/${t.wg}`);
    expect(await screen.findByTestId('ci.starts.all.failed')).toBeVisible();
    expect(screen.queryByTestId('ci.start.row')).toBeNull();
    expect(screen.queryByTestId('ci.starts.all.empty')).toBeNull();
  });

  it('keeps the starts when the next page could not be read, and reads it again on request', async () => {
    const t = await taskWorld();
    switchOn(t, true);
    const first = Array.from({ length: 20 }, () => start());
    let fail = true;
    t.client.on(`GET ${startsPath(t.wg)}`, (_body, target) => {
      if (!target.includes('before=')) return { starts: first, cut: true };
      if (fail) throw new HubError('unavailable', 503);
      return { starts: [start()], cut: false };
    });
    open(t, `${PULL}/ci-starts/${t.wg}`);
    await waitFor(() => expect(screen.getAllByTestId('ci.start.row')).toHaveLength(20));
    readOn('ci.starts.all.rows');
    const retry = await screen.findByTestId('ci.starts.all.rows.retry');
    expect(screen.queryByTestId('ci.starts.all.failed')).toBeNull();
    expect(screen.getAllByTestId('ci.start.row')).toHaveLength(20);
    expect(t.client.of(`GET ${startsPath(t.wg)}`)).toHaveLength(2);
    fail = false;
    fireEvent.click(retry);
    await waitFor(() => expect(screen.getAllByTestId('ci.start.row')).toHaveLength(21));
    expect(screen.queryByTestId('ci.starts.all.rows.retry')).toBeNull();
  });

  it('shows the oldest start first on request', async () => {
    const t = await taskWorld();
    switchOn(t, true);
    const old = start({ created_at: '2026-12-22T18:00:00.000Z' });
    const young = start();
    t.client.on(`GET ${startsPath(t.wg)}`, () => ({ starts: [young, old], cut: false }));
    open(t, `${PULL}/ci-starts/${t.wg}`);
    await waitFor(() => expect(screen.getAllByTestId('ci.start.row')).toHaveLength(2));
    const order = () => screen.getAllByTestId('ci.start.row').map((item) => item.dataset.start);
    expect(order()).toEqual([young.id, old.id]);
    fireEvent.change(screen.getByTestId('ci.starts.all.sort'), { target: { value: 'oldest' } });
    expect(order()).toEqual([old.id, young.id]);
  });

  it('reads the earlier starts by itself when the oldest come first', async () => {
    const t = await taskWorld();
    switchOn(t, true);
    const old = start({ created_at: '2026-12-22T18:00:00.000Z' });
    const young = start();
    t.client.on(`GET ${startsPath(t.wg)}`, (_body, target) =>
      target.includes('before=') ? { starts: [old], cut: false } : { starts: [young], cut: true },
    );
    open(t, `${PULL}/ci-starts/${t.wg}?sort=oldest`);
    await waitFor(() =>
      expect(screen.getAllByTestId('ci.start.row').map((item) => item.dataset.start)).toEqual([old.id, young.id]),
    );
    expect(t.client.of(`GET ${startsPath(t.wg)}`)).toHaveLength(2);
  });

  it('asks for no further page when the hub names more starts but answered none', async () => {
    const t = await taskWorld();
    switchOn(t, true);
    t.client.on(`GET ${startsPath(t.wg)}`, () => ({ starts: [], cut: true }));
    open(t, `${PULL}/ci-starts/${t.wg}`);
    // the hub names more starts: the page neither loads nor says that there is none
    await waitFor(() => expect(screen.queryByTestId('ci.starts.all.empty')).toBeNull());
    readOn('ci.starts.all.rows');
    expect(t.client.of(`GET ${startsPath(t.wg)}`)).toHaveLength(1);
    expect(screen.queryByTestId('ci.starts.all.failed')).toBeNull();
  });

  it.each(['answers', 'fails'])('takes no list of a workgroup the page left before its read %s', async (end) => {
    const t = await taskWorld();
    switchOn(t, true);
    const late = start();
    let settle!: () => void;
    t.client.on(
      `GET ${startsPath(t.wg)}`,
      () =>
        new Promise((resolve, reject) => {
          settle = () =>
            end === 'answers' ? resolve({ starts: [late], cut: false }) : reject(new HubError('unavailable', 503));
        }),
    );
    const shown = start();
    t.client.on(`GET ${startsPath(OTHER_WG)}`, () => ({ starts: [shown], cut: false }));
    const { router } = open(t, `${PULL}/ci-starts/${t.wg}`);
    await waitFor(() => expect(t.client.of(`GET ${startsPath(t.wg)}`)).toHaveLength(1));
    await act(() => router.navigate(`${PULL}/ci-starts/${OTHER_WG}`));
    await waitFor(() => expect(screen.getByTestId('ci.start.row')).toHaveAttribute('data-start', shown.id));
    await act(async () => settle());
    expect(screen.getAllByTestId('ci.start.row').map((item) => item.dataset.start)).toEqual([shown.id]);
    expect(screen.queryByTestId('ci.starts.all.failed')).toBeNull();
  });

  it('says that the action is off and reads nothing while the switch is off', async () => {
    const t = await taskWorld();
    t.client.on(`GET ${startsPath(t.wg)}`, () => ({ starts: [start()], cut: false }));
    open(t, `${PULL}/ci-starts/${t.wg}`);
    expect(await screen.findByTestId('ci.starts.off')).toHaveAttribute('data-state', 'off');
    expect(screen.queryByTestId('ci.start.row')).toBeNull();
    expect(t.client.of(`GET ${startsPath(t.wg)}`)).toHaveLength(0);
    switchOn(t, true);
    await waitFor(() => expect(screen.getAllByTestId('ci.start.row')).toHaveLength(1));
  });

  it('says that a malformed address is none and reads nothing', async () => {
    const t = await taskWorld();
    switchOn(t, true);
    for (const path of [`${PULL}/ci-starts/not-a-workgroup`, `/github/DFXswiss/agent/pull/0/ci-starts/${t.wg}`]) {
      open(t, path);
      expect(await screen.findByTestId('ci.starts.off')).toHaveAttribute('data-state', 'invalid');
      cleanup();
    }
    expect(t.client.calls.filter((call) => call.target.includes('ci-starts'))).toEqual([]);
  });
});
