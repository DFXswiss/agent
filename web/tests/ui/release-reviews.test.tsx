// "Release-Review" and "Security-Review" on the page of a release pull request in jsdom (`ui/release/ReleaseReviews.tsx`):
// every state in words with its links, the button only where the hub offers a start, a double click, a refusal, a lost
// answer, the refresh, several organizations and a failed read. What the page of a pull request shows of them, linked by
// a task or not, is tested with the page (`github-pull.test.tsx`). Every call is one of the hub's routes - never GitHub.
import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { useEffect } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { HubError } from '../../src/core/net/signedFetch';
import { OPERATION_PARAMS } from '../../src/core/records/sealed';
import type { ReleaseReview, ReleaseReviews as Answer } from '../../src/core/release/reviews';
import { frames } from '../../src/core/store/slices/repos';
import { type Granted, ReleaseReviews } from '../../src/ui/release/ReleaseReviews';
import { ReleaseReviewsAll } from '../../src/ui/release/ReleaseReviewsAll';
import { useRelease } from '../../src/ui/release/useRelease';
import { PullDeepLinkAllScreen } from '../../src/ui/screens/github-pull/PullDeepLinkScreen';
import {
  AT,
  eventsRoute,
  findingsAnswer,
  HEAD,
  NO_EVENTS,
  NUMBER,
  OLD,
  otherRecord,
  putVerified,
  R1,
  REPO,
  SESSION,
  TASK,
} from '../core/records/fixtures';
import { answer, MINE, mine, OUTDATED } from '../core/release/reviews-hub';
import { sessionRow, taskRow, taskWorld, type TaskWorld } from '../core/tasks/world';
import { mount } from './chat-world';

const PULL = { repo: REPO, number: NUMBER };
const LATER = AT.replace(/^\d{4}/, '2027');
const WG = '0190f000-0000-7000-8000-0000000000e1';
const OTHER_ORG = '0190f000-0000-7000-8000-0000000000f2';
const REPORT = 'https://github.com/example-org/reports/blob/main/report.md';

const profile = (t: TaskWorld, orgs: readonly string[]) =>
  act(() =>
    t.store.update('me', (me) => ({
      ...me,
      profile: { orgs: orgs.map((org_id) => ({ org_id, role: 'member', private: false, default_wg: t.wg })) },
    })),
  );

/** What the hub answers: for the organization of the world `now` (null: it keeps no release), behind the organizations
 *  `others`. A test replaces both between two reads. */
interface Given {
  now: (query: URLSearchParams) => unknown;
  others: readonly (readonly [string, Answer])[];
}

const serve = (t: TaskWorld, given: Given) =>
  t.client.on(MINE, async (_body, target) => {
    const now = (await given.now(new URLSearchParams(target.split('?')[1]))) as Answer | null;
    return mine([...given.others, ...(now === null ? [] : [[t.org, now] as const])], target);
  });

/** The section with the hub's answer `given`. */
async function section(
  build: (t: TaskWorld) => Answer | null,
  {
    orgs,
    locale,
    release = false,
    onPlaces,
  }: {
    orgs?: (t: TaskWorld) => string[];
    locale?: 'en' | 'de';
    release?: boolean;
    onPlaces?: (granted: Granted) => void;
  } = {},
) {
  const t = await taskWorld();
  profile(t, orgs?.(t) ?? [t.org]);
  const given: Given = { now: () => build(t), others: [] };
  serve(t, given);
  t.client.on(`GET /v1/workgroups/${t.wg}`, () => ({ devices: [{}] }));
  t.client.on('POST /v1/tasks', (body) => {
    const { task_id } = body as { task_id: string };
    return { task: taskRow(t, { task_id }), session: sessionRow(t, { task_id }), events: [] };
  });
  const element = <ReleaseReviews pull={PULL} release={release} {...(onPlaces === undefined ? {} : { onPlaces })} />;
  mount(t, [{ path: '/', element }], '/', locale);
  return { t, given, posts: () => t.client.of('POST /v1/tasks') };
}

/** No workgroup of a grant. */
const NONE: Granted = { places: [], total: 0 };

const rows = () => screen.findAllByTestId('release.reviews.row');
const again = () => act(() => void document.dispatchEvent(new Event('visibilitychange')));
/** The hub's live frame `pulls`: a pull request of `org` changed. */
const frame = (t: TaskWorld, org = t.org) => act(() => frames.pulls(t.store, { org_id: org }));
const settled = (t: TaskWorld, reads: number) => waitFor(() => expect(t.client.of(MINE)).toHaveLength(reads));

afterEach(() => void vi.useRealTimers());

describe('the reviews of a release', () => {
  it('shows each state in words, with its findings, time, head and task', async () => {
    const task = (t: TaskWorld) => ({ id: TASK, wg_id: t.wg });
    const cases: [Partial<ReleaseReview>, string, string, string | null, boolean][] = [
      [{}, 'Not started', 'Nicht gestartet', null, true],
      [{ state: 'running', at: AT, can_start: false }, 'Running', 'Läuft', null, false],
      [{ state: 'passed', findings: 0, at: AT, can_start: false }, 'Passed', 'Bestanden', null, false],
      [{ state: 'failed', findings: 3, at: AT }, 'Not passed', 'Nicht bestanden', '3', true],
      [{ state: 'unfinished', at: AT }, 'Not finished', 'Nicht abgeschlossen', null, true],
      [{ ...OUTDATED, findings: 0 }, 'Outdated', 'Veraltet', '0', true],
    ];
    for (const [changes, english, german, findings, button] of cases) {
      for (const [locale, words] of [
        ['en', english],
        ['de', german],
      ] as const) {
        await section((t) => answer(t.wg, {}, { ...changes, task: changes.at === undefined ? null : task(t) }), {
          locale,
        });
        const [row, security] = await rows();
        expect(row).toHaveAttribute('data-state', changes.state ?? 'not_started');
        expect(row).toHaveTextContent('Release-Review');
        expect(security).toHaveTextContent('Security-Review');
        const inRow = within(row!);
        expect(inRow.getByTestId('release.reviews.state')).toHaveTextContent(words);
        expect(inRow.queryByTestId('release.reviews.findings')?.getAttribute('data-count') ?? null).toBe(findings);
        expect(inRow.queryAllByTestId('release.reviews.at')).toHaveLength(changes.at === undefined ? 0 : 1);
        expect(inRow.queryAllByTestId('release.reviews.task')).toHaveLength(changes.at === undefined ? 0 : 1);
        expect(inRow.queryAllByTestId('release.reviews.start')).toHaveLength(button ? 1 : 0);
        expect(inRow.queryAllByTestId('release.reviews.head')).toHaveLength(changes.state === 'outdated' ? 1 : 0);
        expect(screen.getByTestId('release.reviews.gate')).toBeVisible();
        cleanup();
      }
    }
  });

  it('links the older head and the task', async () => {
    const { t } = await section((w) => answer(w.wg, {}, { ...OUTDATED, task: { id: TASK, wg_id: w.wg } }));
    const link = await screen.findByTestId('release.reviews.head');
    expect(link).toHaveTextContent(OLD.slice(0, 12));
    expect(link).toHaveAttribute('href', `https://github.com/dfxswiss/agent/commit/${OLD}`);
    expect(screen.getByTestId('release.reviews.task')).toHaveAttribute('href', `/o/${t.org}/t/${TASK}`);
  });

  it('shows the states without a button to a person without a grant', async () => {
    const without = { can_start: false };
    // the hub does not name the task of the earlier run to a member who neither reads it nor may start
    const adds = { from_sha: OLD, builds_on: { task_id: null, head_sha: OLD } };
    await section((t) =>
      answer(t.wg, { start_in: [] }, without, { ...without, ...adds, state: 'failed', findings: 2 }),
    );
    expect((await rows()).map((row) => row.getAttribute('data-state'))).toEqual(['not_started', 'failed']);
    expect(screen.queryByTestId('release.reviews.unread')).toBeNull();
    expect(screen.queryByTestId('release.reviews.start')).toBeNull();
  });

  it('says that the commit of main is not known, and offers no start then', async () => {
    await section((t) => answer(t.wg, { base_sha: null }));
    expect(await screen.findByTestId('release.reviews.no_base')).toHaveTextContent('does not know the state of main');
    expect(screen.queryByTestId('release.reviews.start')).toBeNull();
  });

  it('starts one task on a double click and shows the running review', async () => {
    const { t, given, posts } = await section((w) => answer(w.wg));
    const [, security] = await rows();
    const button = within(security!).getByTestId('release.reviews.start');
    expect(button).toHaveTextContent('Start Security-Review');
    given.now = () => answer(t.wg, {}, {}, { state: 'running', can_start: false, at: AT });
    fireEvent.click(button);
    fireEvent.click(button);
    expect(button).toBeDisabled();
    expect(button).toHaveTextContent('Starting…');
    await waitFor(() => expect(security).toHaveAttribute('data-state', 'running'));
    await waitFor(() => expect(within(security!).queryByTestId('release.reviews.start')).toBeNull());
    expect(posts()).toHaveLength(1);
    expect(posts()[0]!.body).toMatchObject({ release_review: { type: 'security_review', head_sha: HEAD } });
    expect(t.client.calls.every((call) => call.target.startsWith('/v1/'))).toBe(true);
  });

  it('shows the running review, no error, when another person was faster', async () => {
    const { t, given } = await section((w) => answer(w.wg));
    t.client.on('POST /v1/tasks', () => {
      given.now = () => answer(t.wg, {}, { state: 'running', can_start: false });
      throw new HubError('conflict', 409, { reason: 'exists' });
    });
    const [row] = await rows();
    fireEvent.click(within(row!).getByTestId('release.reviews.start'));
    await waitFor(() => expect(row).toHaveAttribute('data-state', 'running'));
    expect(screen.queryByTestId('release.reviews.failed')).toBeNull();
  });

  it('says why a start was refused, with the states the hub knows now', async () => {
    const refusals: [HubError, string, Partial<Answer>][] = [
      [new HubError('conflict', 409, { reason: 'stale_head' }), 'The release has a new head.', { head_sha: OLD }],
      [new HubError('conflict', 409, { reason: 'stale_base' }), 'The state of main or the earlier', { base_sha: OLD }],
      [new HubError('conflict', 409, { reason: 'records_off' }), 'The hub takes no results of reviews', {}],
      [new HubError('forbidden', 403, { reason: 'no_grant' }), 'You have no release grant', { start_in: [] }],
      [new HubError('conflict', 409, { reason: 'not_open' }), 'no longer open', { open: false }],
    ];
    for (const [error, words, changes] of refusals) {
      const { t, given } = await section((w) => answer(w.wg));
      t.client.on('POST /v1/tasks', () => {
        given.now = () => answer(t.wg, changes);
        throw error;
      });
      const [row] = await rows();
      fireEvent.click(within(row!).getByTestId('release.reviews.start'));
      expect(await screen.findByTestId('release.reviews.failed')).toHaveTextContent(words);
      expect(t.client.of(MINE)).toHaveLength(2);
      expect(row).toBeInTheDocument(); // the section never leaves the page between the read and the reason
      expect(within(row!).queryAllByTestId('release.reviews.start')).toHaveLength(
        changes.start_in || changes.open === false ? 0 : 1,
      );
      expect(screen.queryAllByTestId('release.reviews.gate')).toHaveLength(changes.open === false ? 0 : 1);
      cleanup();
    }
  });

  it('sends the same task again after a lost answer, and says the catalog text of an unknown reason', async () => {
    const { t, posts } = await section((w) => answer(w.wg));
    const errors = [new HubError('unavailable', 0), new HubError('conflict', 409, { reason: 'something_new' })];
    t.client.on('POST /v1/tasks', () => {
      throw errors.shift()!;
    });
    const [row] = await rows();
    const button = () => within(row!).getByTestId('release.reviews.start');
    fireEvent.click(button());
    const failure = await screen.findByTestId('release.reviews.failed');
    expect(failure).toHaveAttribute('data-code', 'unavailable');
    expect(button()).toHaveTextContent('Try again');
    fireEvent.click(button());
    await waitFor(() =>
      expect(screen.getByTestId('release.reviews.failed')).toHaveAttribute('data-reason', 'something_new'),
    );
    expect(screen.getByTestId('release.reviews.failed').textContent).not.toContain('something_new');
    expect(JSON.stringify(posts()[1]!.body)).toBe(JSON.stringify(posts()[0]!.body));
  });

  it('says why a start was refused also when the read after it fails', async () => {
    const { t, given } = await section((w) => answer(w.wg));
    t.client.on('POST /v1/tasks', () => {
      given.now = () => {
        throw new HubError('unavailable', 503);
      };
      throw new HubError('conflict', 409, { reason: 'stale_head' });
    });
    const [row] = await rows();
    fireEvent.click(within(row!).getByTestId('release.reviews.start'));
    expect(await screen.findByTestId('release.reviews.unread')).toBeVisible();
    await settled(t, 2);
    // the reason stands at the review, so it is there as soon as the reviews are
    given.now = () => answer(t.wg);
    fireEvent.click(screen.getByTestId('release.reviews.unread.retry'));
    expect(await screen.findByTestId('release.reviews.failed')).toHaveTextContent('The release has a new head.');
  });

  it('forgets a lost answer for good once a read shows what became of the start', async () => {
    const lost = { state: 'failed', findings: 1, at: AT } as const;
    const cases: Partial<ReleaseReview>[][] = [
      [
        { state: 'running', can_start: false, at: LATER },
        { state: 'passed', findings: 0, can_start: false, at: LATER },
      ],
      [{ state: 'passed', findings: 0, can_start: false, at: LATER }],
      // a newer run that did not pass either, seen only after it ended
      [{ ...lost, at: LATER }],
      [{ state: 'running', can_start: false }, lost],
    ];
    for (const steps of cases) {
      const { t, given } = await section((w) => answer(w.wg, {}, lost));
      t.client.on('POST /v1/tasks', () => {
        throw new HubError('unavailable', 0);
      });
      const [row] = await rows();
      fireEvent.click(within(row!).getByTestId('release.reviews.start'));
      await screen.findByTestId('release.reviews.failed');
      // a read that shows the same run again answers nothing
      again();
      await settled(t, 3);
      await act(async () => undefined);
      expect(screen.getByTestId('release.reviews.failed')).toBeVisible();
      for (const step of steps) {
        given.now = () => answer(t.wg, {}, step);
        again();
        await waitFor(() => expect(row).toHaveAttribute('data-state', step.state));
        await waitFor(() => expect(screen.queryByTestId('release.reviews.failed')).toBeNull());
      }
      cleanup();
    }
  });

  it('says a failed first read only where the page knows that it is a release', async () => {
    const fails = (): Answer => {
      throw new HubError('unavailable', 503);
    };
    await section(fails, { release: true });
    expect(await screen.findByTestId('release.reviews.unread')).toBeVisible();
    cleanup();
    const { t, given } = await section(fails);
    await settled(t, 1);
    await act(async () => undefined);
    expect(screen.queryByTestId('release.reviews')).toBeNull();
    // it is asked again all the same
    given.now = () => answer(t.wg);
    again();
    expect(await rows()).toHaveLength(2);
  });

  it('reads again while visible, drops the old answer after a failed read and recovers', async () => {
    const { t, given } = await section((w) => answer(w.wg));
    await rows();
    given.now = () => {
      throw new HubError('unavailable', 503);
    };
    again();
    expect(await screen.findByTestId('release.reviews.unread')).toBeVisible();
    expect(screen.queryByTestId('release.reviews.row')).toBeNull();
    given.now = () => answer(t.wg, {}, { state: 'running', can_start: false });
    again();
    const [row] = await rows();
    expect(row).toHaveAttribute('data-state', 'running');
    expect(screen.queryByTestId('release.reviews.unread')).toBeNull();
  });

  it('reads again at once with "Try again" after a failed read', async () => {
    const { t, given } = await section(
      () => {
        throw new HubError('unavailable', 503);
      },
      { release: true },
    );
    fireEvent.click(await screen.findByTestId('release.reviews.unread.retry'));
    await settled(t, 2);
    expect(await screen.findByTestId('release.reviews.unread')).toBeVisible();
    given.now = () => answer(t.wg);
    fireEvent.click(screen.getByTestId('release.reviews.unread.retry'));
    expect(await rows()).toHaveLength(2);
    expect(screen.queryByTestId('release.reviews.unread')).toBeNull();
    expect(t.client.of(MINE)).toHaveLength(3);
  });

  it('keeps the newest answer when an older one arrives late', async () => {
    const { t, given } = await section((w) => answer(w.wg));
    const [row] = await rows();
    let late: (value: unknown) => void = () => undefined;
    given.now = () => new Promise((resolve) => (late = resolve));
    again();
    await settled(t, 2);
    given.now = () => answer(t.wg, {}, { state: 'passed', findings: 0 });
    again();
    await waitFor(() => expect(row).toHaveAttribute('data-state', 'passed'));
    await act(async () => late(answer(t.wg)));
    expect(row).toHaveAttribute('data-state', 'passed');
  });

  it('shows the answer that is on its way although a new frame asks again before it arrives', async () => {
    const { t, given } = await section((w) => answer(w.wg));
    const [row] = await rows();
    let first: (value: unknown) => void = () => undefined;
    given.now = () => new Promise((resolve) => (first = resolve));
    frame(t);
    await settled(t, 2);
    given.now = () => new Promise(() => undefined);
    frame(t);
    await settled(t, 3);
    await act(async () => first(answer(t.wg, {}, { state: 'running', can_start: false })));
    await waitFor(() => expect(row).toHaveAttribute('data-state', 'running'));
  });

  it('keeps the release when an older read answers late that no organization keeps it', async () => {
    const { t, given } = await section((w) => answer(w.wg));
    const [row] = await rows();
    let late: (value: null) => void = () => undefined;
    given.now = () => new Promise((resolve) => (late = resolve));
    again();
    await settled(t, 2);
    given.now = () => answer(t.wg, {}, { state: 'running', can_start: false });
    again();
    await waitFor(() => expect(row).toHaveAttribute('data-state', 'running'));
    await act(async () => late(null));
    given.now = () => answer(t.wg, {}, { state: 'passed', findings: 0 });
    again();
    await settled(t, 4);
    await waitFor(() => expect(row).toHaveAttribute('data-state', 'passed'));
    expect(row).toBeInTheDocument();
  });

  it('shows nothing for a closed pull request, without an organization, and where no organization keeps it', async () => {
    const closed = await section((t) => answer(t.wg, { open: false }));
    await settled(closed.t, 1);
    expect(screen.queryByTestId('release.reviews')).toBeNull();
    const none = await section((t) => answer(t.wg), { orgs: () => [] });
    expect(none.t.client.calls).toEqual([]);
    const { t } = await section(() => null, { orgs: () => [OTHER_ORG] });
    await settled(t, 1);
    // it is asked again when the page becomes visible and on the frame of one of the person's organizations, and still
    // shows nothing; a frame of another organization asks for nothing
    again();
    await settled(t, 2);
    frame(t, OTHER_ORG);
    await settled(t, 3);
    frame(t);
    await act(async () => undefined);
    expect(t.client.of(MINE)).toHaveLength(3);
    expect(screen.queryByTestId('release.reviews')).toBeNull();
  });

  it('shows a release the hub learned of after the page opened by its live frame alone', async () => {
    const told: Granted[] = [];
    const { t, given } = await section(() => null, { onPlaces: (granted) => void told.push(granted) });
    await waitFor(() => expect(told).toEqual([NONE]));
    expect(screen.queryByTestId('release.reviews')).toBeNull();
    given.now = () => answer(t.wg);
    frame(t);
    expect(await rows()).toHaveLength(2);
    expect(t.client.of(MINE)).toHaveLength(2);
    expect(told).toEqual([NONE, { places: [{ org: t.org, wg: t.wg }], total: 1 }]);
  });

  it('reads on the timer only while the release is known or the read failed, and never beside another read', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const { t, given } = await section(() => null);
    await settled(t, 1);
    await act(async () => undefined);
    const tick = () => act(async () => vi.advanceTimersByTimeAsync(30_000));
    const reads = () => t.client.of(MINE).length;
    // only the frame brings a release nobody kept before
    given.now = () => answer(t.wg);
    await tick();
    expect(reads()).toBe(1);
    frame(t);
    const [row] = await rows();
    expect(reads()).toBe(2);
    let end: (value: unknown) => void = () => undefined;
    given.now = () => new Promise((resolve) => (end = resolve));
    await tick();
    expect(reads()).toBe(3);
    // that read still runs: the timer starts no other
    await tick();
    expect(reads()).toBe(3);
    await act(async () => end(answer(t.wg, {}, { state: 'running', can_start: false })));
    await waitFor(() => expect(row).toHaveAttribute('data-state', 'running'));
    // a read that hangs stops the timer only until a newer one is shown
    given.now = () => new Promise(() => undefined);
    frame(t);
    await waitFor(() => expect(reads()).toBe(4));
    given.now = () => {
      throw new HubError('unavailable', 503);
    };
    frame(t);
    expect(await screen.findByTestId('release.reviews.unread')).toBeVisible();
    given.now = () => answer(t.wg);
    await tick();
    expect(reads()).toBe(6);
    expect(await rows()).toHaveLength(2);
  });

  it('asks once for several organizations and tells them apart by their name, in the order of the hub', async () => {
    const { t, given } = await section((w) => answer(w.wg), { orgs: (w) => [w.org, OTHER_ORG] });
    const shown = await screen.findByTestId('release.reviews.org');
    expect(within(shown).queryByRole('heading')).toBeNull();
    given.others = [[OTHER_ORG, answer(t.wg)]];
    again();
    await waitFor(() => expect(screen.getAllByTestId('release.reviews.org')).toHaveLength(2));
    expect(t.client.of(MINE)).toHaveLength(2);
    expect(t.client.calls.filter(({ target }) => target.startsWith('/v1/orgs/'))).toEqual([]);
    const orgs = screen.getAllByTestId('release.reviews.org');
    expect(orgs.map((item) => item.getAttribute('data-org'))).toEqual([OTHER_ORG, t.org]);
    for (const item of orgs) expect(within(item).getByRole('heading')).not.toBeEmptyDOMElement();
    expect(screen.getAllByTestId('release.reviews.gate')).toHaveLength(1);
    expect(screen.queryByTestId('release.reviews.orgs.show-all')).toBeNull();
  });

  /** The section and its list page for a release that `count` other organizations keep beside the one of the world. */
  async function many(count: number, at = '/', now?: Given['now']) {
    const t = await taskWorld();
    const others = Array.from({ length: count }, (_, n) => `0190f000-0000-7000-8000-00000000f${100 + n}`);
    profile(t, [t.org, ...others]);
    const given: Given = {
      now: now ?? (() => answer(t.wg)),
      others: others.map((org) => [org, answer(t.wg)] as const),
    };
    serve(t, given);
    const routes = [
      { path: '/', element: <ReleaseReviews pull={PULL} release={false} /> },
      { path: '/github/:owner/:repo/pull/:number/all', element: <PullDeepLinkAllScreen /> },
    ];
    const { router } = mount(t, routes, at);
    const shown = () => screen.queryAllByTestId('release.reviews.org').map((item) => item.getAttribute('data-org'));
    const asked = () => t.client.of(MINE).map(({ target }) => new URLSearchParams(target.split('?')[1]));
    return { t, given, others, router, shown, asked };
  }
  const ALL = `/github/${REPO}/pull/${NUMBER}/all?list=reviews`;
  const count = () => screen.queryByTestId('release.reviews.all.count')?.getAttribute('data-count') ?? null;

  it('loads and shows ten of twelve organizations and leads to the list page with the total of the hub', async () => {
    const { t, others, router, shown, asked } = await many(11);
    const all = await screen.findByTestId('release.reviews.orgs.show-all');
    expect(shown()).toEqual(others.slice(0, 10));
    expect(asked().map((query) => [query.get('limit'), query.get('part')])).toEqual([['10', null]]);
    expect(all).toHaveTextContent(/^Show all 12$/);
    expect(all).toHaveAttribute('href', ALL);
    fireEvent.click(all);
    const page = await screen.findByTestId('release.reviews.all');
    expect(page).toHaveAttribute('data-calm-page', 'full-list');
    await waitFor(() => expect(count()).toBe('12'));
    // the order by name needs the whole list: every further page is read
    fireEvent.change(screen.getByTestId('release.reviews.all.sort'), { target: { value: 'name' } });
    expect(router.state.location.search).toBe('?list=reviews&sort=name');
    await waitFor(() => expect([...shown()].sort()).toEqual([...others, t.org].sort()));
    expect(count()).toBe('12');
    for (const item of screen.getAllByTestId('release.reviews.org'))
      expect(within(item).getByRole('heading')).not.toBeEmptyDOMElement();
    for (const query of asked()) expect(query.get('limit')).toBe('10');
  });

  it('searches on the list page only the whole list, and names no number then', async () => {
    let broken = true;
    const { shown } = await many(11, ALL, (query) => {
      if (broken && query.get('part') !== null) throw new HubError('unavailable', 503);
      return answer(WG);
    });
    await waitFor(() => expect(count()).toBe('12'));
    const field = () => screen.getByTestId('calm.filter.search');
    fireEvent.change(field(), { target: { value: 'no such organization' } });
    // a page that fails leaves the list partly read: nothing is said of a match
    expect(await screen.findByTestId('release.reviews.unread')).toBeVisible();
    expect(screen.queryByTestId('release.reviews.all.none')).toBeNull();
    expect(screen.queryByTestId('release.reviews.all.none-loaded')).toBeNull();
    broken = false;
    fireEvent.click(screen.getByTestId('release.reviews.unread.retry'));
    expect(await screen.findByTestId('release.reviews.all.none')).toBeInTheDocument();
    expect(shown()).toEqual([]);
    expect(count()).toBeNull();
    fireEvent.click(screen.getByTestId('calm.filter.reset'));
    await waitFor(() => expect(shown()).toHaveLength(12));
    expect(count()).toBe('12');
  });

  it('keeps the pages read so far on the list page when it reads again', async () => {
    const { t, given, others, shown, asked } = await many(11, `${ALL}&sort=name`);
    await waitFor(() => expect(shown()).toHaveLength(12));
    const before = asked().length;
    given.now = () => answer(t.wg, {}, { state: 'running', can_start: false });
    again();
    await waitFor(() => expect(asked()).toHaveLength(before + 2));
    await waitFor(() =>
      expect(screen.getAllByTestId('release.reviews.row').some((row) => row.dataset.state === 'running')).toBe(true),
    );
    expect(shown()).toHaveLength(12);
    // an organization that keeps the release no more leaves the list and the total
    given.others = others.slice(0, 3).map((org) => [org, answer(t.wg)] as const);
    frame(t);
    await waitFor(() => expect(shown()).toHaveLength(4));
    expect(count()).toBe('4');
  });

  it('leads to the whole list and reads it on without a number while the hub counts anew', async () => {
    const { t, given, router, shown } = await many(11);
    const uncounted = (target: string) => {
      const entries = [...given.others, [t.org, answer(t.wg)] as const];
      const body = mine(entries, target);
      return { ...body, ...('total' in body ? { total: null } : { reviews_total: null, places_total: null }) };
    };
    t.client.on(MINE, (_body, target) => uncounted(target));
    again();
    await waitFor(() => expect(screen.getByTestId('release.reviews.orgs.show-all')).toHaveTextContent(/^Show all$/));
    act(() => void router.navigate(`${ALL}&sort=name`));
    await waitFor(() => expect(shown()).toHaveLength(12));
    expect(count()).toBeNull();
  });

  it('shows the number by the frame of the count when the frame of the change came before it', async () => {
    // the page's timer of 30 s never runs out here: the whole test may take 5 s, and no time is advanced
    const { t, given } = await many(11);
    expect(await screen.findByTestId('release.reviews.orgs.show-all')).toHaveTextContent(/^Show all 12$/);
    const all = () => screen.getByTestId('release.reviews.orgs.show-all');
    const entries = () => [...given.others, [t.org, answer(t.wg)] as const];
    // the change: its frame asks before the hub counted
    t.client.on(MINE, (_body, target) => ({ ...mine(entries(), target), reviews_total: null, places_total: null }));
    frame(t);
    await waitFor(() => expect(all()).toHaveTextContent(/^Show all$/));
    const reads = t.client.of(MINE).length;
    // the count: its own frame names one organization of the person
    given.others = [...given.others, ['0190f000-0000-7000-8000-00000000f200', answer(t.wg)] as const];
    t.client.on(MINE, (_body, target) => mine(entries(), target));
    frame(t);
    await waitFor(() => expect(all()).toHaveTextContent(/^Show all 13$/));
    expect(t.client.of(MINE)).toHaveLength(reads + 1);
  });

  /** The list page with its first page shown; a refresh asked before the second page and that page wait for their
   *  answers, which the test gives in its order. */
  async function racing() {
    const made = await many(11, ALL);
    await waitFor(() => expect(made.shown()).toHaveLength(10));
    const held: { readonly part: string | null; readonly go: (fails?: boolean) => void }[] = [];
    let holds = true;
    made.given.now = (query) =>
      !holds
        ? answer(made.t.wg)
        : new Promise((resolve, reject) => {
            const go = (fails = false) =>
              fails ? reject(new HubError('unavailable', 503)) : resolve(answer(made.t.wg));
            held.push({ part: query.get('part'), go });
          });
    again();
    await waitFor(() => expect(held).toHaveLength(1));
    fireEvent.change(screen.getByTestId('release.reviews.all.sort'), { target: { value: 'name' } });
    await waitFor(() => expect(held).toHaveLength(2));
    holds = false;
    const [refresh, page] = held as [(typeof held)[0], (typeof held)[0]];
    expect([refresh.part, page.part]).toEqual([null, 'reviews']);
    return { ...made, refresh, page };
  }
  const answered = async (go: () => void) =>
    act(async () => void (go(), await new Promise((done) => setTimeout(done, 20))));

  it('keeps a page that came while a refresh of the pages before it was on its way', async () => {
    const { refresh, page, shown } = await racing();
    await answered(() => page.go());
    expect(shown()).toHaveLength(12);
    await answered(() => refresh.go());
    expect(shown()).toHaveLength(12);
  });

  it('says the failure when a refresh cannot read as far as a page that came meanwhile, and reads all of it again', async () => {
    const { t, given, refresh, page, shown } = await racing();
    await answered(() => page.go());
    given.now = () => {
      throw new HubError('unavailable', 503);
    };
    await answered(() => refresh.go());
    expect(await screen.findByTestId('release.reviews.unread')).toBeVisible();
    // states nobody knows now are not shown
    expect(shown()).toEqual([]);
    given.now = () => answer(t.wg);
    fireEvent.click(screen.getByTestId('release.reviews.unread.retry'));
    await waitFor(() => expect(shown()).toHaveLength(12));
  });

  it('asks for one further page at a time, and reads as far again as is shown or asked for', async () => {
    type Read = ReturnType<typeof useRelease>;
    function Probe({ report }: { readonly report: (read: Read) => void }) {
      const read = useRelease(PULL, 'reviews');
      useEffect(() => report(read));
      return null;
    }
    const t = await taskWorld();
    const others = Array.from({ length: 11 }, (_, n) => `0190f000-0000-7000-8000-00000000f${100 + n}`);
    profile(t, [t.org, ...others]);
    let go: (() => void) | null = null;
    const given: Given = {
      now: (query) =>
        query.get('part') === null || go !== null
          ? answer(t.wg)
          : new Promise((resolve) => (go = () => resolve(answer(t.wg)))),
      others: others.map((org) => [org, answer(t.wg)] as const),
    };
    serve(t, given);
    const seen: Read[] = [];
    mount(t, [{ path: '/', element: <Probe report={(read) => void seen.push(read)} /> }], '/');
    const now = () => seen.at(-1)!;
    const count = () => now().last?.reviews.rows.length;
    act(() => now().more.loadMore()); // nothing is read yet
    await waitFor(() => expect(count()).toBe(10));
    expect(t.client.of(MINE)).toHaveLength(1);
    act(() => {
      now().more.loadMore();
      now().more.loadMore();
    });
    await settled(t, 2);
    // the page on its way belongs to what a new read covers
    await act(async () => void (await now().reload()));
    expect(count()).toBe(12);
    await act(async () => go!());
    const asked = t.client.of(MINE).length;
    act(() => now().more.loadMore()); // the last page is read
    expect(count()).toBe(12);
    expect(t.client.of(MINE)).toHaveLength(asked);
  });

  it.each([false, true])('reads on behind a refresh that answers before the page (fails: %s)', async (fails) => {
    const { refresh, page, shown } = await racing();
    await answered(() => refresh.go());
    await answered(() => page.go(fails));
    await waitFor(() => expect(shown()).toHaveLength(12));
    expect(screen.queryByTestId('release.reviews.unread')).toBeNull();
  });

  it('says on the list page that there is none only when the read did not fail', async () => {
    const { t, given } = await section((w) => answer(w.wg, { open: false }));
    await settled(t, 1);
    cleanup();
    const page = () => mount(t, [{ path: '/', element: <ReleaseReviewsAll pull={PULL} /> }], '/');
    page();
    expect(screen.getByTestId('release.reviews.all.empty')).toHaveAttribute('data-status', 'loading');
    await waitFor(() =>
      expect(screen.getByTestId('release.reviews.all.empty')).toHaveAttribute('data-status', 'ready'),
    );
    cleanup();
    given.now = () => {
      throw new HubError('unavailable', 503);
    };
    page();
    expect(await screen.findByTestId('release.reviews.unread')).toBeInTheDocument();
    expect(screen.queryByTestId('release.reviews.all.empty')).toBeNull();
    expect(count()).toBeNull();
    // the failed first read is read again from the alert
    given.now = () => answer(t.wg);
    fireEvent.click(screen.getByRole('button', { name: 'Try again' }));
    expect(await rows()).toHaveLength(2);
    expect(screen.queryByTestId('release.reviews.unread')).toBeNull();
    expect(count()).toBe('1');
  });

  it('hands on the workgroups of the grants when they change, and keeps them after a failed read', async () => {
    const told: Granted[] = [];
    const { t, given } = await section((w) => answer(w.wg, { start_in: [] }), {
      onPlaces: (granted) => void told.push(granted),
    });
    await rows();
    expect(told).toEqual([NONE]); // no grant: the page learns that the hub answered
    given.now = () => answer(t.wg);
    again();
    await waitFor(() => expect(told).toEqual([NONE, { places: [{ org: t.org, wg: t.wg }], total: 1 }]));
    given.now = () => {
      throw new HubError('unavailable', 503);
    };
    again();
    await screen.findByTestId('release.reviews.unread');
    // a closed release names them too: its page still shows what became of the approval
    given.now = () => answer(t.wg, { open: false });
    again();
    await waitFor(() => expect(screen.queryByTestId('release.reviews')).toBeNull());
    expect(told).toHaveLength(2);
    given.now = () => answer(t.wg, { start_in: [] });
    again();
    await waitFor(() => expect(told).toHaveLength(3));
    expect(told[2]).toEqual(NONE);
  });

  it('names no workgroup after a first read that failed', async () => {
    const told: Granted[] = [];
    const fails = (): Answer => {
      throw new HubError('unavailable', 503);
    };
    const { t } = await section(fails, { release: true, onPlaces: (granted) => void told.push(granted) });
    await screen.findByTestId('release.reviews.unread');
    expect(t.client.of(MINE)).toHaveLength(1);
    expect(told).toEqual([NONE]);
  });

  it('links the report once its record opens, and not after a read that failed', async () => {
    const result = (t: TaskWorld) =>
      ({ state: 'failed', findings: 2, at: AT, record_id: R1, task: { id: TASK, wg_id: t.wg } }) as const;
    const { t, given } = await section((w) => answer(w.wg));
    await rows();
    const read = `GET /v1/orgs/${t.org}/records/${R1}/findings`;
    given.now = () => answer(t.wg, {}, {}, result(t));
    again();
    await waitFor(() => expect(t.client.of(read)).toHaveLength(1));
    expect(screen.queryByTestId('release.reviews.report')).toBeNull();

    const facts = { type: 'security_review', outcome: 'fail', findings: 2 };
    t.client.on(read, () => findingsAnswer(otherRecord(R1, 'release', { release: { ...facts, base: 'main' } }), []));
    t.client.on(eventsRoute(t.wg), () => NO_EVENTS);
    putVerified(
      t,
      OPERATION_PARAMS,
      { session: SESSION, task: TASK },
      {
        type: 'github.comment',
        params: { ...PULL, body: `Not passed.\nReport: ${REPORT}`, release_record: { ...facts, head_sha: HEAD } },
      },
    );
    cleanup();
    mount(t, [{ path: '/', element: <ReleaseReviews pull={PULL} release={false} /> }], '/');
    const link = await screen.findByTestId('release.reviews.report');
    expect(link).toHaveAttribute('href', REPORT);
    expect(link).toHaveAttribute('rel', 'noopener noreferrer');
  });
});
