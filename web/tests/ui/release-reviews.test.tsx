// "Release-Review" and "Security-Review" on the page of a release pull request in jsdom (`ui/release/ReleaseReviews.tsx`):
// every state in words with its links, the button only where the hub offers a start, a double click, a refusal, a lost
// answer, the refresh, several organizations and a failed read. What the page of a pull request shows of them, linked by
// a task or not, is tested with the page (`github-pull.test.tsx`). Every call is one of the hub's routes - never GitHub.
import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { HubError } from '../../src/core/net/signedFetch';
import { OPERATION_PARAMS } from '../../src/core/records/sealed';
import type { ReleaseReview, ReleaseReviews as Answer } from '../../src/core/release/reviews';
import { frames } from '../../src/core/store/slices/repos';
import { type GrantPlace, ReleaseReviews } from '../../src/ui/release/ReleaseReviews';
import { ReleaseReviewsAll } from '../../src/ui/release/ReleaseReviewsAll';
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
import { answer, OUTDATED } from '../core/release/reviews-hub';
import { sessionRow, taskRow, taskWorld, type TaskWorld } from '../core/tasks/world';
import { mount } from './chat-world';

const PULL = { repo: REPO, number: NUMBER };
const LATER = AT.replace(/^\d{4}/, '2027');
const OTHER_ORG = '0190f000-0000-7000-8000-0000000000f2';
const REPORT = 'https://github.com/example-org/reports/blob/main/report.md';
const route = (org: string) => `GET /v1/orgs/${org}/release-reviews`;

const profile = (t: TaskWorld, orgs: readonly string[]) =>
  act(() =>
    t.store.update('me', (me) => ({
      ...me,
      profile: { orgs: orgs.map((org_id) => ({ org_id, role: 'member', private: false, default_wg: t.wg })) },
    })),
  );

/** The section with the hub's answer `given.now`, which a test replaces between two reads. */
async function section(
  build: (t: TaskWorld) => Answer,
  {
    orgs,
    locale,
    release = false,
    onPlaces,
  }: {
    orgs?: (t: TaskWorld) => string[];
    locale?: 'en' | 'de';
    release?: boolean;
    onPlaces?: (places: readonly GrantPlace[]) => void;
  } = {},
) {
  const t = await taskWorld();
  profile(t, orgs?.(t) ?? [t.org]);
  const given: { now: () => unknown } = { now: () => build(t) };
  t.client.on(route(t.org), () => given.now());
  t.client.on(`GET /v1/workgroups/${t.wg}`, () => ({ devices: [{}] }));
  t.client.on('POST /v1/tasks', (body) => {
    const { task_id } = body as { task_id: string };
    return { task: taskRow(t, { task_id }), session: sessionRow(t, { task_id }), events: [] };
  });
  const element = <ReleaseReviews pull={PULL} release={release} {...(onPlaces === undefined ? {} : { onPlaces })} />;
  mount(t, [{ path: '/', element }], '/', locale);
  return { t, given, posts: () => t.client.of('POST /v1/tasks') };
}

const rows = () => screen.findAllByTestId('release.reviews.row');
const again = () => act(() => void document.dispatchEvent(new Event('visibilitychange')));
/** The hub's live frame `pulls`: a pull request of `org` changed. */
const frame = (t: TaskWorld, org = t.org) => act(() => frames.pulls(t.store, { org_id: org }));
const settled = (t: TaskWorld, reads: number) => waitFor(() => expect(t.client.of(route(t.org))).toHaveLength(reads));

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
      expect(t.client.of(route(t.org))).toHaveLength(2);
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
    expect(t.client.of(route(t.org))).toHaveLength(3);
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

  it('keeps the release when an older read answers late that the organization keeps none', async () => {
    const { t, given } = await section((w) => answer(w.wg));
    const [row] = await rows();
    let late: (error: HubError) => void = () => undefined;
    given.now = () => new Promise((_, reject) => (late = reject));
    again();
    await settled(t, 2);
    given.now = () => answer(t.wg, {}, { state: 'running', can_start: false });
    again();
    await waitFor(() => expect(row).toHaveAttribute('data-state', 'running'));
    await act(async () => late(new HubError('not_found', 404)));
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
    const { t } = await section((w) => answer(w.wg), { orgs: () => [OTHER_ORG] });
    await waitFor(() => expect(t.client.of(route(OTHER_ORG))).toHaveLength(1));
    // it is asked again when the page becomes visible and on its own frame, and still shows nothing; a frame of another organization asks for nothing
    again();
    await waitFor(() => expect(t.client.of(route(OTHER_ORG))).toHaveLength(2));
    frame(t, OTHER_ORG);
    await waitFor(() => expect(t.client.of(route(OTHER_ORG))).toHaveLength(3));
    frame(t);
    await act(async () => undefined);
    expect(t.client.of(route(OTHER_ORG))).toHaveLength(3);
    expect(screen.queryByTestId('release.reviews')).toBeNull();
  });

  it('shows a release the hub learned of after the page opened by its live frame alone', async () => {
    const told: (readonly GrantPlace[])[] = [];
    const { t, given } = await section(
      () => {
        throw new HubError('not_found', 404);
      },
      { onPlaces: (places) => void told.push(places) },
    );
    await waitFor(() => expect(told).toEqual([[]]));
    expect(screen.queryByTestId('release.reviews')).toBeNull();
    given.now = () => answer(t.wg);
    frame(t);
    expect(await rows()).toHaveLength(2);
    expect(t.client.of(route(t.org))).toHaveLength(2);
    expect(told).toEqual([[], [{ org: t.org, wg: t.wg }]]);
  });

  it('leaves an organization without the release out of the timer, which starts no read beside another', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const { t, given } = await section((w) => answer(w.wg), { orgs: (w) => [OTHER_ORG, w.org] });
    const [row] = await rows();
    const reads = () => [t.client.of(route(OTHER_ORG)).length, t.client.of(route(t.org)).length];
    const tick = () => act(async () => vi.advanceTimersByTimeAsync(30_000));
    expect(reads()).toEqual([1, 1]);
    let end: (value: unknown) => void = () => undefined;
    given.now = () => new Promise((resolve) => (end = resolve));
    await tick();
    expect(reads()).toEqual([1, 2]);
    // that read still runs: the timer starts no other
    await tick();
    expect(reads()).toEqual([1, 2]);
    await act(async () => end(answer(t.wg, {}, { state: 'running', can_start: false })));
    await waitFor(() => expect(row).toHaveAttribute('data-state', 'running'));
    // only the frame brings the release of the other one
    given.now = () => answer(t.wg);
    t.client.on(route(OTHER_ORG), () => answer(t.wg));
    frame(t, OTHER_ORG);
    await waitFor(() => expect(screen.getAllByTestId('release.reviews.org')).toHaveLength(2));
    // a read that hangs stops the timer only until a newer one is shown
    given.now = () => new Promise(() => undefined);
    frame(t);
    const [other, own] = reads();
    given.now = () => answer(t.wg);
    frame(t);
    await waitFor(() => expect(reads()).toEqual([other! + 1, own! + 1]));
    await act(async () => undefined);
    await tick();
    expect(reads()).toEqual([other! + 2, own! + 2]);
  });

  it('tells several organizations apart by their name, in their order', async () => {
    const { t } = await section((w) => answer(w.wg), { orgs: (w) => [OTHER_ORG, w.org] });
    const shown = await screen.findByTestId('release.reviews.org');
    expect(within(shown).queryByRole('heading')).toBeNull();
    t.client.on(route(OTHER_ORG), () => answer(t.wg));
    cleanup();
    mount(t, [{ path: '/', element: <ReleaseReviews pull={PULL} release={false} /> }], '/');
    await waitFor(() => expect(screen.getAllByTestId('release.reviews.org')).toHaveLength(2));
    const orgs = screen.getAllByTestId('release.reviews.org');
    expect(orgs.map((item) => item.getAttribute('data-org'))).toEqual([OTHER_ORG, t.org]);
    for (const item of orgs) expect(within(item).getByRole('heading')).not.toBeEmptyDOMElement();
    expect(screen.getAllByTestId('release.reviews.gate')).toHaveLength(1);
  });

  it('shows ten of eleven organizations and leads to the list page with every one', async () => {
    const others = Array.from({ length: 10 }, (_, n) => `0190f000-0000-7000-8000-00000000f${100 + n}`);
    const { t } = await section((w) => answer(w.wg));
    await screen.findByTestId('release.reviews.org');
    cleanup();
    for (const org of others) t.client.on(route(org), () => answer(t.wg));
    profile(t, [...others, t.org]);
    const path = `/github/${REPO}/pull/${NUMBER}`;
    const routes = [
      { path: '/', element: <ReleaseReviews pull={PULL} release={false} /> },
      { path: '/github/:owner/:repo/pull/:number/all', element: <PullDeepLinkAllScreen /> },
    ];
    const { router } = mount(t, routes, '/');
    const all = await screen.findByTestId('release.reviews.orgs.show-all');
    const shown = () => screen.getAllByTestId('release.reviews.org').map((item) => item.getAttribute('data-org'));
    expect(shown()).toEqual(others);
    // the hub names no total of them, so the link names none
    expect(all).toHaveTextContent(/^Show all$/);
    expect(all).toHaveAttribute('href', `${path}/all?list=reviews`);
    fireEvent.click(all);
    const page = await screen.findByTestId('release.reviews.all');
    expect(page).toHaveAttribute('data-calm-page', 'full-list');
    await waitFor(() => expect(shown()).toEqual([...others, t.org]));
    for (const item of screen.getAllByTestId('release.reviews.org'))
      expect(within(item).getByRole('heading')).not.toBeEmptyDOMElement();
    fireEvent.change(screen.getByTestId('release.reviews.all.sort'), { target: { value: 'name' } });
    expect(router.state.location.search).toBe('?list=reviews&sort=name');
    expect(shown()).toHaveLength(11);
    fireEvent.change(screen.getByTestId('calm.filter.search'), { target: { value: 'no such organization' } });
    await waitFor(() => expect(screen.queryByTestId('release.reviews.org')).toBeNull());
  });

  it('says on the list page that there is none only when no read failed', async () => {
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
    // the failed first read is read again from the alert
    given.now = () => answer(t.wg);
    fireEvent.click(screen.getByRole('button', { name: 'Try again' }));
    expect(await rows()).toHaveLength(2);
    expect(screen.queryByTestId('release.reviews.unread')).toBeNull();
  });

  it('names no number on the list page, and speaks of what was read while the read of an organization failed', async () => {
    const others = Array.from({ length: 10 }, (_, n) => `0190f000-0000-7000-8000-00000000f${100 + n}`);
    const { t, given } = await section((w) => answer(w.wg));
    await rows();
    cleanup();
    for (const org of others) t.client.on(route(org), () => answer(t.wg));
    profile(t, [...others, t.org]);
    given.now = () => {
      throw new HubError('unavailable', 503);
    };
    mount(t, [{ path: '/', element: <ReleaseReviewsAll pull={PULL} /> }], '/');
    const shown = () => screen.getAllByTestId('release.reviews.org');
    await waitFor(() => expect(shown()).toHaveLength(10));
    expect(screen.queryByTestId('release.reviews.all.count')).toBeNull();
    // a search without a match speaks of the organizations read alone
    fireEvent.change(screen.getByTestId('calm.filter.search'), { target: { value: 'no such organization' } });
    expect(await screen.findByTestId('release.reviews.all.none-loaded')).toBeInTheDocument();
    expect(screen.queryByTestId('release.reviews.all.none')).toBeNull();
    fireEvent.click(screen.getByTestId('calm.filter.reset'));
    given.now = () => answer(t.wg);
    fireEvent.click(screen.getByTestId('release.reviews.unread.retry'));
    await waitFor(() => expect(shown()).toHaveLength(11));
    expect(screen.queryByTestId('release.reviews.unread')).toBeNull();
    // every organization is read: the page still names no number, because the hub holds none, to a screen reader neither
    expect(screen.queryByTestId('release.reviews.all.count')).toBeNull();
    const sizes = [...screen.getByTestId('release.reviews.all.rows').children].map((row) => row.ariaSetSize);
    expect(new Set(sizes)).toEqual(new Set(['-1']));
    fireEvent.change(screen.getByTestId('calm.filter.search'), { target: { value: 'no such organization' } });
    expect(await screen.findByTestId('release.reviews.all.none')).toBeInTheDocument();
  });

  it('hands on the workgroups of the grants when they change, and keeps them after a failed read', async () => {
    const told: (readonly GrantPlace[])[] = [];
    const { t, given } = await section((w) => answer(w.wg, { start_in: [] }), {
      onPlaces: (places) => void told.push(places),
    });
    await rows();
    expect(told).toEqual([[]]); // no grant: the page learns that the hub answered
    given.now = () => answer(t.wg);
    again();
    await waitFor(() => expect(told).toEqual([[], [{ org: t.org, wg: t.wg }]]));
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
    expect(told[2]).toEqual([]);
  });

  it('names no workgroup of an organization whose first read failed', async () => {
    const told: (readonly GrantPlace[])[] = [];
    const fails = (): Answer => {
      throw new HubError('unavailable', 503);
    };
    const { t } = await section(fails, { release: true, onPlaces: (places) => void told.push(places) });
    await screen.findByTestId('release.reviews.unread');
    expect(t.client.of(route(t.org))).toHaveLength(1);
    expect(told).toEqual([[]]);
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
