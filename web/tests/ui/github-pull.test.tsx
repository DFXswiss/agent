// The GitHub-shaped deep link of one pull request in jsdom (PR-DEEP-LINK, `ui/screens/github-pull`): the route and its
// sign-in guard (a locked or anonymous browser signs in and comes back to the address), the view type, the overview
// of the exact example with its links, organization and workgroup, task, state and responsible part, a merged link,
// several links over workgroups, a pull request nobody linked (the same words as one the user cannot read), a malformed
// address, the lines of what could not be searched and "Try again" – against the core task world with sealed link
// bodies. The volume spec opens the route against the hub (`e2e/volume/github-pull.spec.ts`).
import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { type EventEntry, putEvents } from '../../src/core/store/slices/events';
import { describe, expect, it, vi } from 'vitest';
import type { PlatformConfig } from '../../src/core/config/check';
import { HubError } from '../../src/core/net/signedFetch';
import { setConfig } from '../../src/core/store/slices/config';
import { prLinkBodyKey, prLinkKey, prLinkTag, sealPrLink } from '../../src/core/crypto/context';
import { newHeader, sealEvent } from '../../src/core/crypto/event';
import { bodyJson } from '../../src/core/encoding/json';
import { epochKey, WG } from '../../src/core/log/state';
import { viewOf } from '../../src/core/monitoring/views';
import type { PullRef } from '../../src/core/pulls/address';
import { pullPath } from '../../src/core/records/api';
import { addKeys, setLog } from '../../src/core/store/slices/orgs';
import { frames } from '../../src/core/store/slices/repos';
import { putTasks, type TaskRow } from '../../src/core/store/slices/tasks';
import {
  MERGE_WAIT_MS,
  PullDeepLinkAllScreen,
  PullDeepLinkScreen,
} from '../../src/ui/screens/github-pull/PullDeepLinkScreen';
import { routes } from '../../src/ui/screens/github-pull/routes';
import { DEEP_LINK_ROUTE } from '../../src/core/pulls/deeplink';
import { afterSignIn, loginTarget, needsUnlock } from '../../src/ui/shell/guard';
import { limited, releaseOverview } from '../core/deploy/targets-hub';
import { idOf, TS } from '../core/log/world';
import { metPoints, treeAnswer } from '../core/merges/tree-answers';
import { actsPage, actsRoute, connectAccount, right } from '../core/personacts/acts-hub';
import { pullAnswer } from '../core/records/fixtures';
import { answer, MINE, mine } from '../core/release/reviews-hub';
import { taskRow, taskWorld, type TaskWorld } from '../core/tasks/world';
import { mount } from './chat-world';
import { readOn } from './reach';
import type { Responsible, ResponsibleTask } from '../../src/core/pulls/responsible';
import { ResponsibleAnswer } from '../../src/ui/pulls/Responsible';

/** The example of the task: `https://github.com/DFXswiss/agent/pull/1526`. */
const EXAMPLE: PullRef = { repo: 'DFXswiss/agent', number: 1526 };
const PATH = '/github/DFXswiss/agent/pull/1526';
const TASK = '0190f000-0000-7000-8000-000000000001';
const OTHER = '0190f000-0000-7000-8000-000000000002';
const SESSION = '0190f000-0000-7000-8000-0000000000a1';

const SCREEN = [
  { path: '/github/:owner/:repo/pull/:number', element: <PullDeepLinkScreen /> },
  { path: '/github/:owner/:repo/pull/:number/all', element: <PullDeepLinkAllScreen /> },
  { path: '/o/:org/t/:task', element: <p data-testid="task-page">task</p> },
  { path: '/o/:org/w/:wg/pulls', element: <p data-testid="wg-pulls">pulls</p> },
  { path: '/app', element: <p data-testid="app">app</p> },
];

/** The organizations of the user as `GET /v1/me` names them. */
function profile(t: TaskWorld, orgs: readonly string[] = [t.org]) {
  act(() =>
    t.store.update('me', (me) => ({
      ...me,
      profile: { orgs: orgs.map((org) => ({ org_id: org, role: 'admin', private: false, default_wg: t.wg })) },
    })),
  );
}

/** The routes the rows read besides the lookup (task rows, events, devices). */
function base(t: TaskWorld, wgs: readonly string[], tasks: readonly string[] = [TASK]) {
  const rows = tasks.map((task, index) => taskRow(t, { task_id: task, wg_id: wgs[index % wgs.length] }) as TaskRow);
  putTasks(t.store, rows);
  for (const row of rows) t.client.on(`GET /v1/tasks/${row.task_id}`, () => ({ task: row, sessions: [] }));
  t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_after: null, head: 0 }));
  for (const wg of wgs) t.client.on(`GET /v1/scopes/${wg}/events`, () => ({ events: [], next_after: null, head: 0 }));
  t.client.on('GET /v1/me/devices', () => ({ devices: [] }));
}

/** New workgroups of the org that the user (its founder) reads, with their keys in the browser. */
async function workgroups(t: TaskWorld, count: number): Promise<string[]> {
  const wgs = await Promise.all(Array.from({ length: count }, (_, index) => idOf(`deep link wg ${index}`)));
  await t.world.batch(
    t.ada,
    wgs.map((wg) => ({ type: 'wg_create' as const, wg, epoch: 1 })),
  );
  setLog(t.store, t.org, t.world.log!);
  addKeys(t.store, t.org, t.world.held.get(t.me.id)!);
  return wgs;
}

/** A link row of `ref` in `wg`, sealed like a device seals it, with the kept state of a clean pull request (read by
 *  the hub just now: the row reads nothing by itself) unless `extra` says otherwise; `epoch` has the key of the first. */
async function linkIn(
  t: TaskWorld,
  wg: string,
  task: string,
  ref: PullRef,
  extra: Record<string, unknown> = {},
  epoch = 1,
) {
  const key = t.world.held.get(t.me.id)!.get(epochKey(WG, wg, 1))!;
  const tag = await prLinkTag(await prLinkKey(key), ref.repo, ref.number);
  const sealed = await sealPrLink(await prLinkBodyKey(key), {
    wgId: wg,
    epoch,
    tag,
    taskId: task,
    origin: `device:${SESSION}`,
    repo: ref.repo,
    number: ref.number,
  });
  return {
    epoch,
    tag,
    sealed,
    task_id: task,
    session_id: SESSION,
    linked_by: null,
    created_at: '2026-12-01T10:00:00.000Z',
    outcome: null,
    outcome_at: null,
    watch: { state: 'clean', checked_at: '2026-12-17T10:00:00.000Z', current: true },
    ...extra,
  };
}

type Link = Awaited<ReturnType<typeof linkIn>>;

/** A verified title of `task` in `wg` as the event reader stores it. */
const titled = (t: TaskWorld, wg: string, task: string, text: string, seq: number): EventEntry => ({
  org: t.org,
  scopeId: wg,
  scopeSeq: seq,
  receivedAt: null,
  event: {},
  status: 'verified',
  code: null,
  header: { id: `title-${seq}`, kind: 'task.meta', task, author: t.me.id, ts: '2026-12-01T10:00:00.000Z' },
  body: { title: text },
});

/** What the hub's page of who took part says beside its places and tasks. */
const PAGE = { unread: [], total: 0, next_before: null, first_review_at: null };

/** The hub's one read answering the given links at their places. */
function oneRead(t: TaskWorld, links: readonly (readonly [string, Link])[]) {
  t.client.on('GET /v1/me/pr-involvement', () => ({
    places: links.map(([wg, link]) => ({
      wg_id: wg,
      org_id: t.org,
      epoch: 1,
      tag: link.tag,
      answer: { link, involved: [], truncated: false, tasks: [] },
    })),
    tasks: links.map(([, link]) => ({ task_id: link.task_id })),
    ...PAGE,
  }));
}

describe('the responsible part without a workgroup of the view', () => {
  /** A responsible answer with the first ten of the others, `total` in the whole list. */
  const answer = (t: TaskWorld, unverified: number): Responsible => {
    const task = (index: number): ResponsibleTask => ({
      taskId: `0190f000-0000-7000-8000-0000000001${String(index).padStart(2, '0')}`,
      orgId: t.org,
      wgId: t.wg,
      number: index,
      title: `Task ${index}`,
      person: null,
      personError: 'task_unread',
    });
    const tasks = Array.from({ length: 10 }, (_, i) => task(i + 1));
    const others = { tasks, total: unverified === 0 ? null : 13, next: 'behind', truncated: unverified === 0 };
    return { linked: true, task: task(0), others, unverified };
  };

  it('shows ten of the others and leads to all of them with the total of the hub', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_after: null, head: 0 }));
    const show = (wg: string | null, unverified: number, locale: 'en' | 'de' = 'en') =>
      mount(
        t,
        [
          {
            path: '/',
            element: <ResponsibleAnswer pull={EXAMPLE} org={t.org} wg={wg} found={answer(t, unverified)} />,
          },
        ],
        '/',
        locale,
      );
    show(null, 1234);
    expect(screen.getAllByTestId('pulls.responsible.other')).toHaveLength(10);
    expect(screen.getByText('Other tasks that took part')).toBeInTheDocument();
    const all = screen.getByTestId('pulls.responsible.others.overview.show-all');
    expect(all).toHaveTextContent('Show all 13');
    expect(all).toHaveAttribute('href', `${PATH}/all?list=tasks&org=${t.org}`);
    expect(screen.getByTestId('pulls.responsible.unverified')).toHaveTextContent('1,234 entries');
    expect(screen.queryByTestId('pulls.responsible.truncated')).toBeNull();
    cleanup();
    // a view of a workgroup names the tasks of the others, and no total where the hub names none
    show('another', 0, 'de');
    expect(screen.getByText('Beteiligte Tasks anderer Workgroups')).toBeInTheDocument();
    const rest = screen.getByTestId('pulls.responsible.others.overview.show-all');
    expect(rest).not.toHaveAttribute('data-total');
    expect(rest).toHaveAttribute('href', `${PATH}/all?list=tasks&org=${t.org}&without=another`);
    expect(screen.getByTestId('pulls.responsible.truncated')).toHaveTextContent('Hier fehlen möglicherweise');
  });
});

describe('the page of every task that took part', () => {
  const ALL = `${PATH}/all?list=tasks`;
  const rows = () => screen.queryAllByTestId('pulls.responsible.other').map((node) => node.dataset.task);

  it('reads on behind the page before, in the order of the hub, with a search', async () => {
    const t = await taskWorld();
    profile(t);
    base(t, [t.wg]);
    const link = await linkIn(t, t.wg, TASK, EXAMPLE);
    const other = await linkIn(t, t.wg, OTHER, EXAMPLE);
    const header = newHeader({
      id: await idOf('the title of the other task'),
      org: t.org,
      scope: WG,
      scope_id: t.wg,
      epoch: 1,
      author: t.ada.id,
      kind: 'task.meta',
      ts: TS,
      lh: t.world.log!.head.seq,
      wg: t.wg,
      task: OTHER,
      ref: '',
    });
    const key = t.world.held.get(t.me.id)!.get(epochKey(WG, t.wg, 1))!;
    const event = await sealEvent(key, header, bodyJson({ title: 'Release notes' }), t.ada.identity.sig.privateKey);
    const title = { scope_seq: 1, received_at: TS, event };
    const page = (row: Link, extra: Record<string, unknown>) => ({
      places: [{ wg_id: t.wg, org_id: t.org, epoch: 1, tag: row.tag, answer: { link: row, involved: [], tasks: [] } }],
      // the first one has no number and no title the browser could read
      tasks: [
        row.task_id === TASK ? { task_id: TASK, number: null } : { task_id: OTHER, wg_id: t.wg, number: 42, title },
      ],
      ...PAGE,
      total: 2,
      ...extra,
    });
    t.client.on('GET /v1/me/pr-involvement', (_body, target) =>
      target.includes('before=behind') ? page(other, {}) : page(link, { next_before: 'behind' }),
    );
    mount(t, SCREEN, `${ALL}&org=${t.org}`);
    await waitFor(() => expect(rows()).toEqual([TASK]));
    readOn('pulls.responsible.all.rows');
    await waitFor(() => expect(rows()).toEqual([TASK, OTHER]));
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('Tasks that took part in DFXswiss/agent#1526');
    expect(t.client.of('GET /v1/me/pr-involvement').every(({ target }) => !target.includes('made'))).toBe(true);
    fireEvent.change(screen.getByTestId('calm.filter.search'), { target: { value: '#42 release' } });
    await waitFor(() => expect(rows()).toEqual([OTHER]));
    cleanup();
    // without the workgroup whose own list names its tasks: here no other one is left to ask
    mount(t, SCREEN, `${ALL}&org=${t.org}&without=${t.wg}`);
    await waitFor(() =>
      expect(screen.getByTestId('pulls.responsible.all.empty')).toHaveTextContent('No task that took part'),
    );
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('Tasks of other workgroups that took part');
  });

  it('has the hub order the whole list the other way round, kept in the address', async () => {
    const t = await taskWorld();
    profile(t);
    base(t, [t.wg]);
    const link = await linkIn(t, t.wg, TASK, EXAMPLE);
    const other = await linkIn(t, t.wg, OTHER, EXAMPLE);
    const page = (row: Link, next: string | null) => ({
      places: [{ wg_id: t.wg, org_id: t.org, epoch: 1, tag: row.tag, answer: { link: row, involved: [], tasks: [] } }],
      tasks: [{ task_id: row.task_id }],
      ...PAGE,
      total: 2,
      next_before: next,
    });
    // the task on the first page took part again before the last one is read, and stands there once more
    const pages: Record<string, unknown> = {
      first: page(link, 'second'),
      second: page(other, 'third'),
      third: page(link, null),
    };
    const ROUTE = 'GET /v1/me/pr-involvement';
    const query = (target: string) => new URLSearchParams(target.split('?')[1]);
    t.client.on(ROUTE, (_body, target) =>
      query(target).get('sort') === 'oldest' ? pages[query(target).get('before') ?? 'first'] : page(other, null),
    );
    for (const locale of ['en', 'de'] as const) {
      mount(t, SCREEN, `${ALL}&org=${t.org}`, locale);
      const words = locale === 'en' ? ['Newest first', 'Oldest first'] : ['Neueste zuerst', 'Älteste zuerst'];
      const order = await screen.findByTestId('pulls.responsible.all.sort');
      expect(order).toHaveTextContent(words[0]!);
      cleanup();
      mount(t, SCREEN, `${ALL}&org=${t.org}&sort=oldest`, locale);
      expect(await screen.findByTestId('pulls.responsible.all.sort')).toHaveTextContent(words[1]!);
      await waitFor(() => expect(rows()).toEqual([TASK]));
      readOn('pulls.responsible.all.rows');
      await waitFor(() => expect(rows()).toEqual([TASK, OTHER]));
      readOn('pulls.responsible.all.rows');
      await waitFor(() => expect(rows()).toEqual([OTHER, TASK]));
      cleanup();
    }
    // the order without the parameter is the hub's first one, which the request does not name
    const sorts = t.client.of(ROUTE).map(({ target }) => query(target).get('sort'));
    expect(sorts.slice(0, 4)).toEqual([null, 'oldest', 'oldest', 'oldest']);
  });

  it('says no number and never "none" while the oldest of 1,001 epochs is left out, like the list of a workgroup', async () => {
    const t = await taskWorld();
    profile(t);
    base(t, [t.wg]);
    const key = t.world.held.get(t.me.id)!.get(epochKey(WG, t.wg, 1))!;
    const hold = (count: number) =>
      addKeys(
        t.store,
        t.org,
        new Map(Array.from({ length: count - 1 }, (_, at) => [epochKey(WG, t.wg, at + 2), key] as const)),
      );
    const oldest = await linkIn(t, t.wg, TASK, EXAMPLE);
    const newer = await linkIn(t, t.wg, OTHER, EXAMPLE, {}, 2);
    const page = (links: readonly Link[]) => ({
      places: links.map((link) => ({
        wg_id: t.wg,
        org_id: t.org,
        epoch: link.epoch,
        tag: link.tag,
        answer: { link, involved: [], tasks: [] },
      })),
      tasks: links.map((link) => ({ task_id: link.task_id })),
      ...PAGE,
      total: links.length,
    });
    // the hub answers for the epochs it is asked for: the only task of the oldest one stands on no page
    const POST = 'POST /v1/me/pr-involvement';
    let links: Link[] = [];
    t.client.on(POST, (body) =>
      page(links.filter(({ epoch, tag }) => (body as { at: string[] }).at.includes(`${t.wg}.${epoch}.${tag}`))),
    );
    const LISTS = [
      ['tasks', 'pulls.responsible.all', 'pulls.responsible.other'],
      ['involved', 'pulls.involved.all', 'pulls.involved.task'],
    ] as const;
    const show = (list: string) => mount(t, SCREEN, `${PATH}/all?list=${list}&org=${t.org}&wg=${t.wg}`);
    // every epoch read: the list says that there is none, and the number of its entries
    hold(1000);
    for (const [list, id, row] of LISTS) {
      links = [];
      show(list);
      await waitFor(() => expect(screen.getByTestId(`${id}.empty`)).toHaveAttribute('data-status', 'ready'));
      expect(screen.queryByTestId('pulls.involved.truncated')).toBeNull();
      cleanup();
      links = [oldest];
      show(list);
      expect(await screen.findByTestId(row)).toHaveAttribute('data-task', TASK);
      expect(screen.getByTestId(`${id}.count`)).toHaveTextContent('1 entry');
      cleanup();
    }
    hold(1001);
    for (const [list, id, row] of LISTS) {
      links = [oldest];
      show(list);
      expect(await screen.findByTestId('pulls.involved.truncated')).toHaveTextContent('may be missing');
      for (const part of ['empty', 'count', 'none', 'none-loaded'])
        expect(screen.queryByTestId(`${id}.${part}`), part).toBeNull();
      cleanup();
      links = [oldest, newer];
      show(list);
      expect(await screen.findByTestId(row)).toHaveAttribute('data-task', OTHER);
      expect(screen.getByTestId('pulls.involved.truncated')).toBeInTheDocument();
      expect(screen.queryByTestId(`${id}.count`)).toBeNull();
      // a search speaks of what is loaded, not of the whole list
      fireEvent.change(screen.getByTestId('calm.filter.search'), { target: { value: 'no such task' } });
      expect(await screen.findByTestId(`${id}.none-loaded`)).toHaveTextContent('No entry loaded so far');
      expect(screen.queryByTestId(`${id}.none`)).toBeNull();
      cleanup();
    }
    expect(t.client.of('GET /v1/me/pr-involvement')).toEqual([]);
  });

  it('says a failed read with a way to try again, an older hub, a wrong address and a locked organization', async () => {
    const t = await taskWorld();
    profile(t);
    base(t, [t.wg]);
    let code = 'unavailable';
    t.client.on('GET /v1/me/pr-involvement', () => {
      throw new HubError(code, code === 'unavailable' ? 503 : 404);
    });
    mount(t, SCREEN, `${ALL}&org=${t.org}`);
    expect(await screen.findByTestId('pulls.responsible.all.failed')).toHaveAttribute('data-code', 'unavailable');
    code = 'not_found';
    fireEvent.click(screen.getByTestId('pulls.responsible.all.retry'));
    await waitFor(() =>
      expect(screen.getByTestId('pulls.responsible.all.empty')).toHaveTextContent('does not record yet'),
    );
    const asked = t.client.of('GET /v1/me/pr-involvement').length;
    for (const [address, words] of [
      [`${ALL}&org=nobody`, 'No task that took part'],
      [`${ALL}&org=${t.org}&without=x`, 'No task that took part'],
      [`${ALL}&org=${OTHER}`, 'still being unlocked'],
    ] as const) {
      cleanup();
      mount(t, SCREEN, address);
      expect(await screen.findByTestId('pulls.responsible.all.empty')).toHaveTextContent(words);
    }
    expect(t.client.of('GET /v1/me/pr-involvement')).toHaveLength(asked);
  });
});

describe('registration', () => {
  it('adds the route of the address on GitHub', () => {
    expect(routes.map((route) => route.path)).toEqual([
      '/github/:owner/:repo/pull/:number',
      '/github/:owner/:repo/pull/:number/all',
      '/github/:owner/:repo/pull/:number/ci-starts/:wg',
      '/github/:owner/:repo/pull/:number/notes/:org',
      '/github/:owner/:repo/pull/:number/merge-history/:org/:wg',
      '/github/:owner/:repo/pull/:number/release/:org/:wg',
      '/github/:owner/:repo/pull/:number/release-steps/:org/:wg',
      '/github/:owner/:repo/pull/:number/release-sign/:org/:wg',
    ]);
    expect(DEEP_LINK_ROUTE).toBe(routes[0]!.path);
  });

  it('needs the unlocked identity and brings a sign-in back to the address', () => {
    for (const path of [PATH, '/github/dfxswiss/AGENT/pull/1526/', '/GitHub/DFXswiss/agent/pull/1526'])
      expect(needsUnlock(path), path).toBe(true);
    expect(needsUnlock('/github')).toBe(false);
    const login = loginTarget(PATH, '', '');
    expect(login).toBe('/login?next=%2Fgithub%2FDFXswiss%2Fagent%2Fpull%2F1526');
    const next = new URLSearchParams(login.split('?')[1]).get('next');
    expect(afterSignIn(next, '', '/app')).toBe(PATH);
  });

  it('is reported as the view type `other`', () => {
    expect(viewOf(PATH, '')).toBe('other');
  });
});

describe('the reviews of a release', () => {
  const UNLINKED = { linked: false } as const;
  const RECORDS_OFF = { records: false } as const;
  const RELEASE = { base: 'main', head: 'staging' };

  /** The page of the example, whose row the hub answers with `row` and its release reviews with `reviews`, and the calls
   *  for them. */
  async function page(
    row: Record<string, unknown>,
    reviews: (t: TaskWorld) => unknown,
    { records = true, linked = true } = {},
  ) {
    const t = await taskWorld();
    profile(t);
    base(t, [t.wg]);
    const features = { pull_records: records };
    act(() => t.store.update('config', (config) => ({ ...config, config: { ...config.config, features } as never })));
    oneRead(t, linked ? [[t.wg, await linkIn(t, t.wg, TASK, EXAMPLE)]] : []);
    t.client.on(`GET ${pullPath(t.org, EXAMPLE)}`, () => pullAnswer({ number: EXAMPLE.number, ...row }));
    t.client.on(MINE, () => reviews(t));
    mount(t, SCREEN, PATH);
    return () => t.client.of(MINE);
  }
  /** The hub's answer for the release of the example, with the grants in the workgroups `granted`. */
  const releaseIn = (t: TaskWorld, granted: readonly string[], target?: string) =>
    mine([[t.org, answer(t.wg, { number: EXAMPLE.number, start_in: granted })]], target);
  const kept = (t: TaskWorld) => releaseIn(t, [t.wg]);
  /** No organization keeps the pull request as a release. */
  const nowhere = () => mine([]);
  const fails = (code: string, status: number) => () => {
    throw new HubError(code, status);
  };

  it('stand with their buttons on a release no task links, and while the records are off', async () => {
    for (const [options, shown] of [
      [UNLINKED, 'deeplink.none'],
      [RECORDS_OFF, 'deeplink.hit'],
      [{}, 'deeplink.hit'],
    ] as const) {
      const calls = await page(RELEASE, kept, options);
      expect(await screen.findAllByTestId('release.reviews.row')).toHaveLength(2);
      expect(screen.getAllByTestId('release.reviews.start')).toHaveLength(2);
      expect(screen.getByTestId(shown)).toBeInTheDocument();
      expect(calls()).toHaveLength(1);
      cleanup();
    }
  });

  it('bring the release approval of the workgroup with the grant, also when no task links the release', async () => {
    const t = await taskWorld();
    profile(t);
    base(t, [t.wg]);
    act(() => setConfig(t.store, { features: { merge_requests: true } } as unknown as PlatformConfig));
    oneRead(t, []);
    const row = { ...pullAnswer({ number: EXAMPLE.number }), ...RELEASE, state: 'open' };
    t.client.on(`GET ${pullPath(t.org, EXAMPLE)}`, () => row);
    t.client.on(MINE, () => kept(t));
    const at = '2026-12-01T10:00:00.000Z';
    const grant = { id: OTHER, person_id: t.me.id, repo: 'dfxswiss/agent', base: 'main', release: true, until: null };
    const kept_by = { set_by: t.me.id, set_at: at, revoked_by: null, revoked_at: null };
    t.client.on(`GET /v1/workgroups/${t.wg}/merge-grants`, () => ({
      grants: [{ ...grant, ...kept_by }],
      cut: false,
      can_manage: false,
    }));
    mount(t, SCREEN, PATH, 'en', undefined, undefined, { userId: t.me.id });
    expect(await screen.findByTestId('release.approve')).toHaveAttribute('data-wg', t.wg);
    expect(screen.getByTestId('deeplink.none')).toBeInTheDocument();
    expect(t.client.calls.every((call) => call.target.startsWith('/v1/'))).toBe(true);
  });

  it('bring the release to a person without a grant whom GitHub lets merge it', async () => {
    const t = await taskWorld();
    await connectAccount(t);
    profile(t);
    base(t, [t.wg]);
    act(() => setConfig(t.store, { features: { merge_requests: true } } as unknown as PlatformConfig));
    oneRead(t, []);
    const row = { ...pullAnswer({ number: EXAMPLE.number }), ...RELEASE, state: 'open' };
    t.client.on(`GET ${pullPath(t.org, EXAMPLE)}`, () => row);
    t.client.on(MINE, () => kept(t));
    const none = { grants: [], cut: false, can_manage: false };
    t.client.on(`GET /v1/workgroups/${t.wg}/merge-grants`, () => none);
    t.client.on(`GET ${actsRoute(t)}`, () => actsPage({ ...EXAMPLE, repo: 'dfxswiss/agent', release_wg: t.wg }));
    const own = { act: 'merge', refusal: null, conditions: ['checks_unread'], right: right(), node_id: null };
    t.client.on(`GET /v1/workgroups/${t.wg}/release-overview`, (_body, target) => {
      const query = new URLSearchParams(target.split('?')[1]);
      const answered = releaseOverview({ pull: EXAMPLE.number, own });
      return limited(answered, Number(query.get('limit')), query.get('conditions'));
    });
    mount(t, SCREEN, PATH, 'en', undefined, undefined, { userId: t.me.id });
    expect(await screen.findByTestId('release.approve')).toHaveAttribute('data-wg', t.wg);
    expect(screen.getByTestId('acts')).toHaveAttribute('data-org', t.org);
  });

  it('bring the own workgroup to a page opened before the hub knew the release, by the live frame alone', async () => {
    // red on the old state: the page kept the first 404 of the person's acts for good
    const t = await taskWorld();
    await connectAccount(t);
    profile(t);
    const others = await workgroups(t, 10);
    base(t, [t.wg, ...others]);
    act(() => setConfig(t.store, { features: { merge_requests: true } } as unknown as PlatformConfig));
    oneRead(t, []);
    const acts = `GET ${actsRoute(t)}`;
    t.client.on(MINE, nowhere);
    t.client.on(acts, fails('not_found', 404));
    t.client.on(`GET ${pullPath(t.org, EXAMPLE)}`, fails('not_found', 404));
    const none = { grants: [], cut: false, can_manage: false };
    for (const wg of [t.wg, ...others]) t.client.on(`GET /v1/workgroups/${wg}/merge-grants`, () => none);
    mount(t, SCREEN, PATH, 'en', undefined, undefined, { userId: t.me.id });
    await waitFor(() => expect(t.client.of(acts)).toHaveLength(1));
    await waitFor(() => expect(t.client.of(MINE)).toHaveLength(1));
    await act(async () => undefined);
    expect(screen.queryByTestId('release.approve')).toBeNull();
    // the hub learns of the release: the answer for the grants names ten other workgroups
    const row = { ...pullAnswer({ number: EXAMPLE.number }), ...RELEASE, state: 'open' };
    t.client.on(`GET ${pullPath(t.org, EXAMPLE)}`, () => row);
    t.client.on(MINE, () => releaseIn(t, others));
    t.client.on(acts, () => actsPage({ ...EXAMPLE, repo: 'dfxswiss/agent', release_wg: t.wg }));
    const own = { act: 'merge', refusal: null, conditions: ['checks_unread'], right: right(), node_id: null };
    t.client.on(`GET /v1/workgroups/${t.wg}/release-overview`, (_body, target) => {
      const query = new URLSearchParams(target.split('?')[1]);
      const answered = releaseOverview({ pull: EXAMPLE.number, own });
      return limited(answered, Number(query.get('limit')), query.get('conditions'));
    });
    act(() => frames.pulls(t.store, { org_id: t.org }));
    expect(await screen.findByTestId('release.approve')).toHaveAttribute('data-wg', t.wg);
  });

  it('ask for at most ten of every list: every request of the whole page, not only the one that shows it', async () => {
    const t = await taskWorld();
    await connectAccount(t);
    profile(t);
    base(t, [t.wg]);
    const features = { merge_requests: true, pull_records: true, pull_notes: true, task_todos: true };
    act(() => setConfig(t.store, { features } as unknown as PlatformConfig));
    oneRead(t, [[t.wg, await linkIn(t, t.wg, TASK, EXAMPLE)]]);
    const pull = `GET ${pullPath(t.org, EXAMPLE)}`;
    t.client.on(pull, () => ({ ...pullAnswer({ number: EXAMPLE.number }), ...RELEASE, state: 'open' }));
    t.client.on(MINE, () => kept(t));
    const grants = { grants: [], cut: false, can_manage: false };
    t.client.on(`GET /v1/workgroups/${t.wg}/merge-grants`, () => grants);
    const conditions = Array.from({ length: 12 }, (_, at) => `failed: platform / job-${at}`);
    const own = { act: 'merge', refusal: null, conditions, right: right(), node_id: null };
    t.client.on(`GET ${actsRoute(t)}`, () => actsPage({ ...EXAMPLE, repo: 'dfxswiss/agent', release_wg: t.wg }));
    const overview = `GET /v1/workgroups/${t.wg}/release-overview`;
    t.client.on(overview, (_body, target) => {
      const query = new URLSearchParams(target.split('?')[1]);
      const answered = releaseOverview({ pull: EXAMPLE.number, own });
      return limited(answered, Number(query.get('limit')), query.get('conditions'));
    });
    mount(t, SCREEN, PATH, 'en', undefined, undefined, { userId: t.me.id });
    await screen.findByTestId('release.approve');
    await screen.findByTestId('deeplink.hit');
    const asked = (route: string) =>
      t.client.of(route).map(({ target }) => new URLSearchParams(target.split('?')[1] ?? ''));
    // the records, the merge, the release and the row each read the pull request
    await waitFor(() => expect(asked(pull).length).toBeGreaterThan(2));
    await waitFor(() => expect(asked(overview)).not.toHaveLength(0));
    await act(async () => undefined);
    for (const query of asked(pull)) expect(query.get('blockers')).toBe('10');
    for (const query of asked(overview)) {
      expect(Number(query.get('limit'))).toBeLessThanOrEqual(10);
      expect(query.get('conditions')).toBe(query.get('limit'));
    }
    for (const query of asked(`GET ${actsRoute(t)}`)) expect(query.get('conditions')).toBe('10');
    for (const query of asked('GET /v1/me/pr-involvement')) expect(query.get('limit')).toBe('10');
    // whatever else the page asks for: no request names a number above ten. The sealed events are no list of the page:
    // the browser opens the names of the organization, its workgroups and its members from them
    const above = t.client.calls.flatMap(({ target }) => {
      const [path, search] = target.split('?');
      const query = new URLSearchParams(search);
      const most = ['limit', 'blockers', 'conditions', 'people'].map((name) => Number(query.get(name) ?? '0'));
      return Math.max(...most) > 10 && !/^\/v1\/scopes\/[^/]+\/events$/.test(path!) ? [target] : [];
    });
    expect(above).toEqual([]);
    // and none asks for a list without a number: only these requests go without one, each with why it is no list of the
    // page. A new one belongs here only when the page shows no list of its answer
    const wg = `/v1/workgroups/${t.wg}`;
    const noList: Readonly<Record<string, string>> = {
      'GET /v1/me/credentials/github': 'one record: the account of the person',
      'GET /v1/wraps': 'the wrapped keys the browser opens names with',
      'PUT /v1/me/github-account': 'names the account of the person to the hub',
      [`GET /v1/tasks/${TASK}`]: 'one task',
      [`GET ${wg}/merge-grants`]: 'whether the person holds a grant (`holdsGrant`)',
      [`GET ${wg}/pulls/DFXswiss/agent/${EXAMPLE.number}/merge-conditions`]: 'a tree the hub bounds to ten a level',
      [`GET ${wg}/release-approvals`]: 'the one request of the proposed text',
      [`GET /v1/orgs/${t.org}/pulls/DFXswiss/agent/${EXAMPLE.number}/merge-release`]: 'one record: who released it',
    };
    const unbounded = t.client.calls.flatMap(({ method, target }) => {
      const [path, search] = target.split('?');
      const query = new URLSearchParams(search);
      const route = `${method} ${path}`;
      const bounded = ['limit', 'blockers', 'conditions', 'people'].some((name) => query.has(name));
      return bounded || route in noList ? [] : [route];
    });
    expect(unbounded).toEqual([]);
  });

  it('bring at most ten workgroups to the page and every one to its list, never one that only links it', async () => {
    const t = await taskWorld();
    profile(t);
    const others = await workgroups(t, 11);
    // the eleventh workgroup is the one of the person's own act, without a grant
    const granted = others.slice(0, 10);
    const own = others[10]!;
    base(t, [t.wg, ...others]);
    putEvents(t.store, t.org, [
      {
        ...titled(t, t.org, TASK, 'Acme', 1),
        header: { id: 'profile-1', kind: 'wg.profile', author: t.me.id, ts: '2026-12-01T10:00:00.000Z', wg: own },
        body: { name: 'Release team' },
      } as EventEntry,
    ]);
    act(() => setConfig(t.store, { features: { merge_requests: true } } as unknown as PlatformConfig));
    t.client.on(`GET ${actsRoute(t)}`, () => actsPage({ ...EXAMPLE, repo: 'dfxswiss/agent', release_wg: own }));
    // a further one links the pull request, and the person holds no grant there
    oneRead(t, [[t.wg, await linkIn(t, t.wg, TASK, EXAMPLE)]]);
    t.client.on(`GET ${pullPath(t.org, EXAMPLE)}`, () => pullAnswer({ number: EXAMPLE.number, ...RELEASE }));
    // the answer that names the grants comes last
    let release: () => void = () => undefined;
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    t.client.on(MINE, async () => {
      await gate;
      return releaseIn(t, granted);
    });
    const grants = (wg: string) => `GET /v1/workgroups/${wg}/merge-grants`;
    for (const wg of [t.wg, ...others]) t.client.on(grants(wg), () => ({ grants: [], cut: false, can_manage: false }));
    const { router } = mount(t, SCREEN, PATH, 'en', undefined, undefined, { userId: t.me.id });
    await screen.findByTestId('deeplink.hit');
    await waitFor(() => expect(t.client.of(`GET ${actsRoute(t)}`)).not.toHaveLength(0));
    await act(async () => undefined);
    // no workgroup takes a place or asks for a grant before that answer
    expect(screen.queryByTestId('release.places')).toBeNull();
    const asked = () => [t.wg, ...others].filter((wg) => t.client.of(grants(wg)).length > 0);
    const before = asked();
    await act(async () => release());
    await waitFor(() => expect(screen.getAllByTestId('release.places.item')).toHaveLength(10));
    const all = screen.getByTestId('release.places.overview.show-all');
    expect(all).toHaveAttribute('href', `${PATH}/all?list=release`);
    // the own workgroup is none of the grants: the page adds nothing up, so the link names no number
    expect(all).toHaveTextContent(/^Show all$/);
    const last = granted[9]!;
    await waitFor(() => expect(asked()).toEqual(expect.arrayContaining([own, ...granted.slice(0, 9)])));
    expect(before).toEqual([]);
    expect(asked()).toHaveLength(10);
    fireEvent.click(all);
    const page = await screen.findByTestId('release.all');
    expect(page).toHaveAttribute('data-calm-page', 'full-list');
    const shown = () => within(page).getAllByTestId('release.all.place');
    await waitFor(() => expect(shown()).toHaveLength(11));
    expect(shown().map((row) => row.dataset.wg)).toEqual([own, ...granted]);
    // the list page shows no other list, and asks for the grant of the last one too, never of the one that only links it
    expect(screen.queryByTestId('release.reviews')).toBeNull();
    await waitFor(() => expect(t.client.of(grants(last))).not.toHaveLength(0));
    expect(t.client.of(grants(t.wg))).toEqual([]);
    fireEvent.change(screen.getByTestId('release.all.sort'), { target: { value: 'name' } });
    expect(router.state.location.search).toBe('?list=release&sort=name');
    fireEvent.change(screen.getByTestId('calm.filter.search'), { target: { value: 'release team' } });
    await waitFor(() => expect(shown().map((row) => row.dataset.wg)).toEqual([own]));
    // a reload of the address keeps the list
    expect(router.state.location.search).toBe('?list=release&sort=name');
    fireEvent.click(screen.getByTestId('release.all.back'));
    await waitFor(() => expect(router.state.location.pathname).toBe(PATH));
  });

  it('name the total of the hub on the page and bring every further page of its list', async () => {
    const t = await taskWorld();
    profile(t);
    const granted = await workgroups(t, 12);
    base(t, [t.wg, ...granted]);
    act(() => setConfig(t.store, { features: { merge_requests: true } } as unknown as PlatformConfig));
    oneRead(t, []);
    t.client.on(`GET ${pullPath(t.org, EXAMPLE)}`, () => pullAnswer({ number: EXAMPLE.number, ...RELEASE }));
    t.client.on(`GET ${actsRoute(t)}`, () => actsPage({ ...EXAMPLE, repo: 'dfxswiss/agent', release_wg: granted[0]! }));
    t.client.on(MINE, (_body, target) => releaseIn(t, granted, target));
    for (const wg of granted)
      t.client.on(`GET /v1/workgroups/${wg}/merge-grants`, () => ({ grants: [], cut: false, can_manage: false }));
    mount(t, SCREEN, PATH, 'en', undefined, undefined, { userId: t.me.id });
    await waitFor(() => expect(screen.getAllByTestId('release.places.item')).toHaveLength(10));
    const all = screen.getByTestId('release.places.overview.show-all');
    await waitFor(() => expect(all).toHaveTextContent(/^Show all 12$/));
    fireEvent.click(all);
    await screen.findByTestId('release.all');
    await waitFor(() => expect(screen.getByTestId('release.all.count')).toHaveAttribute('data-count', '12'));
    fireEvent.change(screen.getByTestId('release.all.sort'), { target: { value: 'name' } });
    await waitFor(() => expect(screen.getAllByTestId('release.all.place')).toHaveLength(12));
    const asked = t.client.of(MINE).map(({ target }) => new URLSearchParams(target.split('?')[1]));
    expect(asked.some((query) => query.get('part') === 'places')).toBe(true);
    for (const query of asked) expect(query.get('limit')).toBe('10');
  });

  it('name no number while the hub counts anew, and say a further page a search could not read', async () => {
    const t = await taskWorld();
    profile(t);
    const granted = await workgroups(t, 12);
    base(t, [t.wg, ...granted]);
    act(() => setConfig(t.store, { features: { merge_requests: true } } as unknown as PlatformConfig));
    oneRead(t, []);
    t.client.on(`GET ${pullPath(t.org, EXAMPLE)}`, () => pullAnswer({ number: EXAMPLE.number, ...RELEASE }));
    t.client.on(`GET ${actsRoute(t)}`, () => actsPage({ ...EXAMPLE, repo: 'dfxswiss/agent', release_wg: granted[0]! }));
    t.client.on(MINE, (_body, target) => {
      const further = target.includes('part=places');
      if (further) throw new HubError('unavailable', 503);
      return { ...releaseIn(t, granted, target), places_total: null };
    });
    for (const wg of granted)
      t.client.on(`GET /v1/workgroups/${wg}/merge-grants`, () => ({ grants: [], cut: false, can_manage: false }));
    mount(t, SCREEN, PATH, 'en', undefined, undefined, { userId: t.me.id });
    await waitFor(() => expect(screen.getAllByTestId('release.places.item')).toHaveLength(10));
    const all = screen.getByTestId('release.places.overview.show-all');
    await waitFor(() => expect(all).toHaveTextContent(/^Show all$/));
    fireEvent.click(all);
    await waitFor(() => expect(screen.getAllByTestId('release.all.place')).toHaveLength(10));
    expect(screen.queryByTestId('release.all.failed')).toBeNull();
    fireEvent.change(screen.getByTestId('calm.filter.search'), { target: { value: 'release' } });
    expect(await screen.findByTestId('release.all.failed')).toBeVisible();
  });

  it('list no workgroup of the release action for another repository', async () => {
    const t = await taskWorld();
    profile(t);
    oneRead(t, []);
    t.client.on(MINE, nowhere);
    mount(t, SCREEN, '/github/DFXswiss/app/pull/1526/all?list=release');
    expect(screen.getByTestId('release.all.empty')).toHaveAttribute('data-status', 'loading');
    await waitFor(() => expect(screen.getByTestId('release.all.empty')).toHaveAttribute('data-status', 'ready'));
    expect(screen.queryByTestId('release.all.place')).toBeNull();
    expect(screen.queryByTestId('release.all.failed')).toBeNull();
  });

  it('say on the list that there is none only when the own workgroup is read as well, whatever becomes of the links', async () => {
    const t = await taskWorld();
    base(t, [t.wg]);
    act(() => setConfig(t.store, { features: { merge_requests: true } } as unknown as PlatformConfig));
    t.client.on('GET /v1/me/pr-involvement', fails('unavailable', 503));
    t.client.on(MINE, () => releaseIn(t, []));
    const acts = `GET ${actsRoute(t)}`;
    t.client.on(acts, fails('unavailable', 503));
    mount(t, SCREEN, `${PATH}/all?list=release`, 'en', undefined, undefined, { userId: t.me.id });
    await act(async () => undefined);
    // the page does not know the organizations of the person yet
    expect(screen.getByTestId('release.all.empty')).toHaveAttribute('data-status', 'loading');
    profile(t);
    // without a number: the page counts nothing itself
    expect(await screen.findByTestId('release.all.failed')).toHaveTextContent(
      'Not every organization could be searched right now.',
    );
    expect(screen.queryByTestId('release.all.empty')).toBeNull();
    const again = () => act(() => void document.dispatchEvent(new Event('visibilitychange')));
    t.client.on(acts, () => actsPage({ ...EXAMPLE, repo: 'dfxswiss/agent', release_wg: t.wg }));
    again();
    expect(await screen.findByTestId('release.all.place')).toHaveAttribute('data-wg', t.wg);
    // a failed read keeps the workgroup of the last answer
    t.client.on(acts, fails('unavailable', 503));
    again();
    expect(await screen.findByTestId('release.all.failed')).toBeVisible();
    expect(screen.getByTestId('release.all.place')).toHaveAttribute('data-wg', t.wg);
    t.client.on(acts, () => actsPage({ ...EXAMPLE, repo: 'dfxswiss/agent', release_wg: null }));
    again();
    await waitFor(() => expect(screen.getByTestId('release.all.empty')).toHaveAttribute('data-status', 'ready'));
    // the links name no workgroup of the action: the page does not ask for them
    expect(t.client.of('GET /v1/me/pr-involvement')).toEqual([]);
  });

  it('say on the list that there is none only once the grants are read', async () => {
    const t = await taskWorld();
    profile(t);
    base(t, [t.wg]);
    act(() => setConfig(t.store, { features: { merge_requests: true } } as unknown as PlatformConfig));
    let settle: (fails: boolean) => void = () => undefined;
    const gate = new Promise<boolean>((resolve) => {
      settle = resolve;
    });
    let reads: () => Promise<unknown> = async () => {
      if (await gate) throw new HubError('unavailable', 503);
      return null;
    };
    t.client.on(MINE, () => reads());
    mount(t, SCREEN, `${PATH}/all?list=release`, 'en', undefined, undefined, { userId: t.me.id });
    await waitFor(() => expect(t.client.of(`GET ${actsRoute(t)}`)).toHaveLength(1));
    await act(async () => undefined);
    // the workgroup of the own act is read, the grants not yet
    expect(screen.getByTestId('release.all.empty')).toHaveAttribute('data-status', 'loading');
    await act(async () => settle(true));
    expect(await screen.findByTestId('release.all.failed')).toHaveTextContent(
      'Not every organization could be searched right now.',
    );
    expect(screen.queryByTestId('release.all.empty')).toBeNull();
    // the next read answers and names the workgroup
    reads = async () => kept(t);
    act(() => void document.dispatchEvent(new Event('visibilitychange')));
    expect(await screen.findByTestId('release.all.place')).toHaveAttribute('data-wg', t.wg);
    expect(screen.queryByTestId('release.all.failed')).toBeNull();
  });

  it('name no workgroup on the list of another branch into main', async () => {
    // the hub names the workgroup of a release only for `staging` -> `main` (`release_wg`), and no grants for any other
    const t = await taskWorld();
    profile(t);
    base(t, [t.wg]);
    act(() => setConfig(t.store, { features: { merge_requests: true } } as unknown as PlatformConfig));
    t.client.on(MINE, nowhere);
    const row = { ...EXAMPLE, repo: 'dfxswiss/agent', base: 'main', head: 'hotfix', release_wg: null };
    t.client.on(`GET ${actsRoute(t)}`, () => actsPage(row));
    mount(t, SCREEN, `${PATH}/all?list=release`, 'en', undefined, undefined, { userId: t.me.id });
    await waitFor(() => expect(screen.getByTestId('release.all.empty')).toHaveAttribute('data-status', 'ready'));
    expect(screen.queryByTestId('release.all.place')).toBeNull();
  });

  it('bring the grants and the own workgroup to the open list by the live frame alone', async () => {
    const t = await taskWorld();
    profile(t);
    const [own, granted] = await workgroups(t, 2);
    base(t, [t.wg, own!, granted!]);
    act(() => setConfig(t.store, { features: { merge_requests: true } } as unknown as PlatformConfig));
    t.client.on(MINE, nowhere);
    const acts = `GET ${actsRoute(t)}`;
    t.client.on(acts, () => actsPage({ ...EXAMPLE, repo: 'dfxswiss/agent', release_wg: null }));
    mount(t, SCREEN, `${PATH}/all?list=release`, 'en', undefined, undefined, { userId: t.me.id });
    await waitFor(() => expect(screen.getByTestId('release.all.empty')).toHaveAttribute('data-status', 'ready'));
    // the release opens on GitHub, the hub learns of it and says so
    t.client.on(MINE, () => releaseIn(t, [granted!]));
    t.client.on(acts, () => actsPage({ ...EXAMPLE, repo: 'dfxswiss/agent', release_wg: own! }));
    act(() => frames.pulls(t.store, { org_id: t.org }));
    const shown = () => screen.queryAllByTestId('release.all.place').map((row) => row.dataset.wg);
    await waitFor(() => expect(shown()).toEqual([own, granted]));
  });

  it('keep the own workgroup of the newest read on the list when an older one answers late', async () => {
    const t = await taskWorld();
    profile(t);
    base(t, [t.wg]);
    act(() => setConfig(t.store, { features: { merge_requests: true } } as unknown as PlatformConfig));
    t.client.on(MINE, () => releaseIn(t, []));
    const acts = `GET ${actsRoute(t)}`;
    const named = (wg: string | null) => actsPage({ ...EXAMPLE, repo: 'dfxswiss/agent', release_wg: wg });
    let late: (value: unknown) => void = () => undefined;
    t.client.on(acts, () => new Promise((resolve) => (late = resolve)));
    mount(t, SCREEN, `${PATH}/all?list=release`, 'en', undefined, undefined, { userId: t.me.id });
    await waitFor(() => expect(t.client.of(acts)).toHaveLength(1));
    t.client.on(acts, () => named(t.wg));
    act(() => frames.pulls(t.store, { org_id: t.org }));
    expect(await screen.findByTestId('release.all.place')).toHaveAttribute('data-wg', t.wg);
    await act(async () => late(named(null)));
    expect(screen.getByTestId('release.all.place')).toHaveAttribute('data-wg', t.wg);
  });

  it('keep an own workgroup an older read found while the newer one failed, and try only failed reads again', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      const t = await taskWorld();
      profile(t);
      base(t, [t.wg]);
      act(() => setConfig(t.store, { features: { merge_requests: true } } as unknown as PlatformConfig));
      t.client.on(MINE, () => releaseIn(t, []));
      const acts = `GET ${actsRoute(t)}`;
      const named = actsPage({ ...EXAMPLE, repo: 'dfxswiss/agent', release_wg: t.wg });
      const frame = () => act(() => frames.pulls(t.store, { org_id: t.org }));
      const tick = () => act(async () => vi.advanceTimersByTimeAsync(30_000));
      let first: (value: unknown) => void = () => undefined;
      t.client.on(acts, () => new Promise((resolve) => (first = resolve)));
      mount(t, SCREEN, `${PATH}/all?list=release`, 'en', undefined, undefined, { userId: t.me.id });
      await waitFor(() => expect(t.client.of(acts)).toHaveLength(1));
      let second: (error: HubError) => void = () => undefined;
      t.client.on(acts, () => new Promise((_, reject) => (second = reject)));
      frame();
      await waitFor(() => expect(t.client.of(acts)).toHaveLength(2));
      await act(async () => first(named));
      expect(await screen.findByTestId('release.all.place')).toHaveAttribute('data-wg', t.wg);
      // the timer starts no read beside the one under way
      await tick();
      expect(t.client.of(acts)).toHaveLength(2);
      await act(async () => second(new HubError('unavailable', 503)));
      expect(await screen.findByTestId('release.all.failed')).toBeVisible();
      expect(screen.getByTestId('release.all.place')).toHaveAttribute('data-wg', t.wg);
      // the failed read is tried again, a good one waits for the next frame
      t.client.on(acts, () => named);
      await tick();
      await waitFor(() => expect(screen.queryByTestId('release.all.failed')).toBeNull());
      expect(t.client.of(acts)).toHaveLength(3);
      await tick();
      expect(t.client.of(acts)).toHaveLength(3);
      // a read that hangs stops the timer only until a newer one is shown
      t.client.on(acts, () => new Promise(() => undefined));
      frame();
      await waitFor(() => expect(t.client.of(acts)).toHaveLength(4));
      t.client.on(acts, fails('unavailable', 503));
      frame();
      expect(await screen.findByTestId('release.all.failed')).toBeVisible();
      t.client.on(acts, () => named);
      await tick();
      await waitFor(() => expect(screen.queryByTestId('release.all.failed')).toBeNull());
      expect(t.client.of(acts)).toHaveLength(6);
    } finally {
      vi.useRealTimers();
    }
  });

  it('show nothing on every other pull request, however often the page reads', async () => {
    const again = () => act(() => void document.dispatchEvent(new Event('visibilitychange')));
    for (const options of [{}, UNLINKED]) {
      const calls = await page({ base: 'develop', head: 'fix-typo' }, nowhere, options);
      await waitFor(() => expect(calls()).toHaveLength(1));
      again();
      await waitFor(() => expect(calls()).toHaveLength(2));
      await act(async () => undefined);
      expect(screen.queryByTestId('release.reviews')).toBeNull();
      cleanup();
    }
  });

  it('leave no trace of the release action on every other pull request, however many workgroups link it', async () => {
    for (const count of [1, 11]) {
      const t = await taskWorld();
      profile(t);
      const linked = [t.wg, ...(count > 1 ? await workgroups(t, count - 1) : [])];
      base(t, linked);
      act(() => setConfig(t.store, { features: { merge_requests: true } } as unknown as PlatformConfig));
      oneRead(t, await Promise.all(linked.map(async (wg) => [wg, await linkIn(t, wg, TASK, EXAMPLE)] as const)));
      const row = { ...pullAnswer({ number: EXAMPLE.number }), base: 'develop', head: 'fix-typo', state: 'open' };
      t.client.on(`GET ${pullPath(t.org, EXAMPLE)}`, () => row);
      t.client.on(MINE, nowhere);
      mount(t, SCREEN, PATH, 'en', undefined, undefined, { userId: t.me.id });
      await screen.findAllByTestId('deeplink.hit');
      await waitFor(() => expect(t.client.of(MINE)).not.toHaveLength(0));
      await act(async () => undefined);
      expect(screen.queryByTestId('release.places')).toBeNull();
      expect(screen.queryByTestId('release.places.overview.show-all')).toBeNull();
      cleanup();
    }
  });

  it('say a failed read only where the hub names staging -> main', async () => {
    await page(RELEASE, fails('unavailable', 503));
    expect(await screen.findByTestId('release.reviews.unread')).toHaveTextContent(
      'The reviews of this release could not be read.',
    );
    cleanup();
    for (const row of [{ base: 'staging', head: 'develop' }, { base: 'main', head: 'hotfix' }, { base: 'main' }]) {
      const calls = await page(row, fails('unavailable', 503));
      // the records have read the hub's row
      await screen.findByTestId('records.unserved');
      await waitFor(() => expect(calls()).toHaveLength(1));
      await act(async () => undefined);
      expect(screen.queryByTestId('release.reviews'), JSON.stringify(row)).toBeNull();
      cleanup();
    }
    const calls = await page(RELEASE, fails('unavailable', 503), UNLINKED);
    await waitFor(() => expect(calls()).toHaveLength(1));
    await act(async () => undefined);
    expect(screen.queryByTestId('release.reviews')).toBeNull();
  });
});

describe('the overview of one pull request', () => {
  it('shows the exact example with its workgroup, state, task, GitHub link and responsible part', async () => {
    const t = await taskWorld();
    profile(t);
    base(t, [t.wg]);
    const link = await linkIn(t, t.wg, TASK, EXAMPLE);
    oneRead(t, [[t.wg, link]]);
    mount(t, SCREEN, PATH);
    const page = screen.getByTestId('deeplink.screen');
    expect(page).toHaveAttribute('data-pull', 'DFXswiss/agent#1526');
    expect(screen.getByTestId('deeplink.title')).toHaveTextContent('Pull request DFXswiss/agent#1526');
    const github = screen.getByTestId('deeplink.github');
    expect(github).toHaveAttribute('href', 'https://github.com/DFXswiss/agent/pull/1526');
    expect(github).toHaveAttribute('rel', 'noopener noreferrer');
    // the design's page: "Open on GitHub" in the head's tools
    expect(screen.getByTestId('deeplink.tools')).toContainElement(github);
    const hit = await screen.findByTestId('deeplink.hit');
    expect(page).toHaveAttribute('data-status', 'ready');
    // the links as the card table of the pull request lists: its head of columns, the row's actions in its menu
    expect(within(screen.getByTestId('deeplink.links')).getByTestId('pulls.head')).toBeInTheDocument();
    expect(within(hit).queryByTestId('pulls.details.panel')).toBeNull();
    expect(hit).toHaveAttribute('data-org', t.org);
    expect(hit).toHaveAttribute('data-wg', t.wg);
    expect(hit).toHaveAttribute('data-task', TASK);
    const place = within(hit).getByTestId('deeplink.place');
    expect(place).toHaveAttribute('href', `/o/${t.org}/w/${t.wg}/pulls`);
    expect(place).toHaveTextContent('Unnamed organization · Unnamed workgroup');
    const row = within(hit).getByTestId('pulls.item');
    expect(row).toHaveAttribute('data-pull', 'DFXswiss/agent#1526');
    expect(row).toHaveAttribute('data-conflict', 'clean');
    expect(within(row).getByTestId('pulls.task')).toHaveAttribute('href', `/o/${t.org}/t/${TASK}`);
    // who is responsible: the device's link, in its organization
    const tasks = screen.getByTestId('deeplink.tasks');
    expect(within(tasks).getByTestId('deeplink.org')).toHaveTextContent('Unnamed organization');
    expect(within(tasks).getByTestId('pulls.responsible.task')).toHaveAttribute('data-task', TASK);
    for (const id of ['deeplink.none', 'deeplink.unverified', 'deeplink.locked', 'deeplink.unchecked'])
      expect(screen.queryByTestId(id), id).toBeNull();
    // a click on the workgroup stays in the app
    fireEvent.click(place);
    expect(await screen.findByTestId('wg-pulls')).toBeInTheDocument();
  });

  it('finds the link of the oldest of 1,001 epochs, and never says "none" alone where tasks are missing', async () => {
    const t = await taskWorld();
    profile(t);
    base(t, [t.wg]);
    const key = t.world.held.get(t.me.id)!.get(epochKey(WG, t.wg, 1))!;
    const epochs = Array.from({ length: 1000 }, (_, at) => [epochKey(WG, t.wg, at + 2), key] as const);
    addKeys(t.store, t.org, new Map(epochs));
    const none = { places: [], tasks: [], ...PAGE };
    t.client.on('POST /v1/me/pr-involvement', () => none);
    const link = await linkIn(t, t.wg, TASK, EXAMPLE);
    oneRead(t, [[t.wg, link]]);
    mount(t, SCREEN, PATH);
    expect(await screen.findByTestId('deeplink.hit')).toHaveAttribute('data-task', TASK);
    expect(screen.queryByTestId('pulls.responsible.truncated')).toBeNull();
    cleanup();
    oneRead(t, []);
    t.client.on('POST /v1/me/pr-involvement', () => ({ ...none, total: null }));
    mount(t, SCREEN, PATH);
    expect(await screen.findByTestId('pulls.responsible.truncated')).toHaveTextContent('may be missing');
    // the hub names no total and no next page: the link to the list stands all the same, without a number
    const all = screen.getByTestId('pulls.responsible.others.overview.show-all');
    expect(all).toHaveTextContent(/^Show all$/);
    expect(all).toHaveAttribute('href', `${PATH}/all?list=tasks&org=${t.org}`);
    expect(screen.queryByTestId('deeplink.none')).toBeNull();
  });

  it('leads to every pull request of the workgroup: the link names both filters of the one page as all', async () => {
    const t = await taskWorld();
    profile(t);
    base(t, [t.wg]);
    oneRead(t, [[t.wg, await linkIn(t, t.wg, TASK, EXAMPLE)]]);
    act(() =>
      t.store.update('config', (config) => ({
        ...config,
        config: { ...config.config, features: { pulls_one_page: true, pulls_age_filter: true } } as never,
      })),
    );
    mount(t, SCREEN, PATH);
    expect(await screen.findByTestId('deeplink.place')).toHaveAttribute(
      'href',
      `/o/${t.org}/w/${t.wg}/pulls?person=all&age=all`,
    );
  });

  describe('the card "Merge by the hub"', () => {
    const TARGET = {
      repo: 'dfxswiss/agent',
      number: 1526,
      base: 'develop',
      head: 'feature/x',
      head_sha: 'a'.repeat(40),
      state: 'open',
      draft: false,
      read_at: '2026-12-17T10:00:00.000Z',
    };
    /** Whether `after` stands below `before` on the page. */
    const below = (before: HTMLElement, after: HTMLElement) =>
      expect(before.compareDocumentPosition(after)).toBe(Node.DOCUMENT_POSITION_FOLLOWING);

    /** The page of the example linked in two workgroups, with the merge conditions held back until `release`. */
    async function held() {
      const t = await taskWorld();
      profile(t);
      const [one] = await workgroups(t, 1);
      const wgs = [t.wg, one!];
      base(t, wgs, [TASK, OTHER]);
      oneRead(t, [
        [t.wg, await linkIn(t, t.wg, TASK, EXAMPLE)],
        [one!, await linkIn(t, one!, OTHER, EXAMPLE, { created_at: '2026-12-03T10:00:00.000Z' })],
      ]);
      setConfig(t.store, { features: { merge_requests: true } } as unknown as PlatformConfig);
      let release: () => void = () => undefined;
      const gate = new Promise<void>((resolve) => {
        release = resolve;
      });
      t.client.on(`GET /v1/orgs/${t.org}/pulls/DFXswiss/agent/1526`, () => TARGET);
      for (const wg of wgs) {
        t.client.on(`GET /v1/workgroups/${wg}/pulls/DFXswiss/agent/1526/merge-conditions`, async () => {
          // the second workgroup answers late
          if (wg === one) await gate;
          return treeAnswer(metPoints(), { number: 1526 });
        });
        t.client.on(`GET /v1/workgroups/${wg}/merge-requests`, () => ({ requests: [], cut: false }));
      }
      return { t, wgs, release };
    }

    it('stands first, once per workgroup, and the rest is shown with its first answers', async () => {
      const { t, release } = await held();
      mount(t, SCREEN, PATH);
      const cards = await screen.findAllByTestId('merge.section');
      expect(cards).toHaveLength(2);
      await screen.findByTestId('merge.conditions');
      const rest = screen.getByTestId('deeplink.rest');
      // the rest is loaded already, but not shown while a card may still grow
      const links = within(rest).getByTestId('deeplink.links');
      expect(rest).toHaveClass('invisible');
      await act(async () => release());
      await waitFor(() => expect(rest).not.toHaveClass('invisible'));
      expect(screen.getAllByTestId('merge.conditions')).toHaveLength(2);
      below(screen.getByTestId('deeplink.title'), cards[0]!);
      below(cards[0]!, cards[1]!);
      below(cards[1]!, links);
      below(links, screen.getByTestId('deeplink.tasks'));
    });

    // both within the default second of `waitFor`, before `MERGE_WAIT_MS` would show the rest anyway
    it('shows the rest once the pull request could not be read', async () => {
      const { t } = await held();
      t.client.on(`GET /v1/orgs/${t.org}/pulls/DFXswiss/agent/1526`, () => {
        throw new HubError('not_found', 404);
      });
      mount(t, SCREEN, PATH);
      expect(await screen.findAllByTestId('merge.target.failed')).toHaveLength(2);
      await waitFor(() => expect(screen.getByTestId('deeplink.rest')).not.toHaveClass('invisible'));
    });

    it('holds the rest of a merged pull request back until the history of its merge is read', async () => {
      const { t, wgs } = await held();
      const at = '2026-12-17T11:00:00.000Z';
      const merge = {
        id: '0193002d-0000-7000-8000-0000000000a1',
        repo: 'dfxswiss/agent',
        number: 1526,
        base: 'develop',
        head_sha: TARGET.head_sha,
        actor_kind: 'hub',
        actor_id: null,
        origin: 'coordinator',
        state: 'merged',
        reason: null,
        cancel_requested: false,
        created_at: at,
        updated_at: at,
        merge_sha: 'c'.repeat(40),
      };
      t.client.on(`GET /v1/orgs/${t.org}/pulls/DFXswiss/agent/1526`, () => ({
        ...TARGET,
        state: 'merged',
        merged_at: at,
      }));
      for (const wg of wgs)
        t.client.on(`GET /v1/workgroups/${wg}/merge-requests`, () => ({ requests: [merge], cut: false }));
      let answer: () => void = () => undefined;
      const history = new Promise<void>((resolve) => {
        answer = resolve;
      });
      t.client.on(`GET /v1/orgs/${t.org}/audit`, async () => {
        await history;
        return { rows: [] };
      });
      mount(t, SCREEN, PATH);
      await waitFor(() => expect(screen.getAllByTestId('merge.request')).toHaveLength(2));
      await waitFor(() => expect(t.client.of(`GET /v1/orgs/${t.org}/audit`)).toHaveLength(2));
      const rest = screen.getByTestId('deeplink.rest');
      expect(rest).toHaveClass('invisible');
      await act(async () => answer());
      await waitFor(() => expect(rest).not.toHaveClass('invisible'));
      expect(screen.getAllByTestId('merge.history.empty')).toHaveLength(2);
    });

    it('holds the rest back for a bounded time only, and a late answer does not move it', async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      try {
        const { t, release } = await held();
        mount(t, SCREEN, PATH);
        const rest = await screen.findByTestId('deeplink.rest');
        await screen.findByTestId('merge.conditions');
        const cards = screen.getAllByTestId('deeplink.merge');
        const heldCards = () => cards.map((card) => card.dataset.held);
        expect(rest).toHaveClass('invisible');
        expect(heldCards()).toEqual(['false', 'false']);
        await act(() => vi.advanceTimersByTimeAsync(MERGE_WAIT_MS));
        expect(rest).not.toHaveClass('invisible');
        // only the card without its answer has the fixed height, and keeps it with the answer
        expect(heldCards().sort()).toEqual(['false', 'true']);
        const late = cards.find((card) => card.dataset.held === 'true')!;
        expect(within(late).queryByTestId('merge.conditions')).toBeNull();
        expect(late).toHaveClass('[&>section]:h-80', '[&>section]:overflow-y-auto');
        await act(async () => release());
        expect(await within(late).findByTestId('merge.conditions')).toBeInTheDocument();
        expect(late).toHaveAttribute('data-held', 'true');
        expect(late).toHaveClass('[&>section]:h-80', '[&>section]:overflow-y-auto');
      } finally {
        vi.useRealTimers();
      }
    });

    it('leaves the page as it is while the switch is off', async () => {
      const { t } = await held();
      setConfig(t.store, { features: {} } as unknown as PlatformConfig);
      mount(t, SCREEN, PATH);
      const links = await screen.findByTestId('deeplink.links');
      expect(screen.queryByTestId('merge.section')).toBeNull();
      expect(screen.getByTestId('deeplink.rest')).not.toHaveClass('invisible');
      expect(screen.getByTestId('deeplink.rest').firstElementChild).toBe(links);
    });
  });

  it('finds the same pull request for another spelling of owner and name, and a trailing slash', async () => {
    const t = await taskWorld();
    profile(t);
    base(t, [t.wg]);
    oneRead(t, [[t.wg, await linkIn(t, t.wg, TASK, EXAMPLE)]]);
    mount(t, SCREEN, '/github/dfxswiss/AGENT/pull/1526/');
    expect(screen.getByTestId('deeplink.title')).toHaveTextContent('Pull request dfxswiss/AGENT#1526');
    const row = within(await screen.findByTestId('deeplink.hit')).getByTestId('pulls.item');
    // the row names the pull request as its sealed body spells it
    expect(row).toHaveAttribute('data-pull', 'DFXswiss/agent#1526');
  });

  it('lists several links newest first, a merged one with its outcome, and every other task that took part', async () => {
    const t = await taskWorld();
    profile(t);
    const [one] = await workgroups(t, 1);
    base(t, [t.wg, one!], [TASK, OTHER]);
    const merged = await linkIn(t, t.wg, TASK, EXAMPLE, {
      outcome: 'merged',
      outcome_at: '2026-12-02T10:00:00.000Z',
      watch: null,
    });
    const newer = await linkIn(t, one!, OTHER, EXAMPLE, { created_at: '2026-12-03T10:00:00.000Z' });
    oneRead(t, [
      [t.wg, merged],
      [one!, newer],
    ]);
    mount(t, SCREEN, PATH);
    await waitFor(() => expect(screen.getAllByTestId('deeplink.hit')).toHaveLength(2));
    const hits = screen.getAllByTestId('deeplink.hit');
    expect(hits.map((hit) => [hit.dataset.wg, hit.dataset.task])).toEqual([
      [one, OTHER],
      [t.wg, TASK],
    ]);
    expect(within(hits[1]!).getByTestId('pulls.item')).toHaveAttribute('data-state', 'merged');
    expect(within(hits[1]!).getByTestId('pulls.state')).toHaveAttribute('data-at', '2026-12-02T10:00:00.000Z');
    // the earlier link leads; the other task of the organization follows under its own heading
    const tasks = screen.getByTestId('deeplink.tasks');
    expect(within(tasks).getByTestId('pulls.responsible.task')).toHaveAttribute('data-task', TASK);
    expect(within(tasks).getByTestId('pulls.responsible.other')).toHaveAttribute('data-task', OTHER);
    expect(within(tasks).getByText('Other tasks that took part')).toBeInTheDocument();
    // the calm overview's list, which the guard counts; no "Show all" for two links
    expect(screen.getByTestId('deeplink.list')).toHaveAttribute('data-calm-list', '');
    expect(screen.getAllByTestId('deeplink.list.item')[0]).toHaveAttribute('data-calm-item', '');
    expect(screen.queryByTestId('deeplink.overview.show-all')).toBeNull();
  });

  it('shows the first ten links and "Show all" to the sub-page of every link, which orders them', async () => {
    const t = await taskWorld();
    profile(t);
    const wgs = await workgroups(t, 11);
    base(t, wgs);
    const links = await Promise.all(
      wgs.map(
        async (wg, index) =>
          [
            wg,
            await linkIn(t, wg, TASK, EXAMPLE, {
              created_at: `2026-12-01T10:00:${String(index).padStart(2, '0')}.000Z`,
              outcome: 'merged',
              outcome_at: '2026-12-02T10:00:00.000Z',
              watch: null,
            }),
          ] as const,
      ),
    );
    oneRead(t, links);
    const { router } = mount(t, SCREEN, PATH);
    await waitFor(() => expect(screen.getAllByTestId('deeplink.hit')).toHaveLength(10));
    // the newest first: the link of the last workgroup leads
    expect(screen.getAllByTestId('deeplink.hit')[0]).toHaveAttribute('data-wg', wgs[10]);
    const all = screen.getByTestId('deeplink.overview.show-all');
    expect(all).toHaveAttribute('href', `${PATH}/all`);
    expect(all).toHaveTextContent('11');
    fireEvent.click(all);
    // the sub-page reads anew and lists every link in the shared shell, newest first
    const page = await screen.findByTestId('deeplink.all');
    expect(page).toHaveAttribute('data-calm-page', 'full-list');
    expect(screen.getByTestId('deeplink.all.title')).toHaveTextContent(
      'Every linked task of pull request DFXswiss/agent#1526',
    );
    await waitFor(() => expect(within(page).getAllByTestId('deeplink.hit')).toHaveLength(11));
    expect(within(page).getAllByTestId('deeplink.hit')[0]).toHaveAttribute('data-wg', wgs[10]);
    expect(screen.getByTestId('deeplink.all.count')).toHaveAttribute('data-count', '11');
    // oldest first on request, in the address
    fireEvent.change(screen.getByTestId('deeplink.all.sort'), { target: { value: 'oldest' } });
    await waitFor(() => expect(within(page).getAllByTestId('deeplink.hit')[0]).toHaveAttribute('data-wg', wgs[0]));
    expect(router.state.location.search).toBe('?sort=oldest');
    // and back to the overview
    fireEvent.click(screen.getByTestId('deeplink.all.back'));
    await waitFor(() => expect(router.state.location.pathname).toBe(PATH));
  });

  it('searches the sub-page by the task title and keeps the search text in the fragment', async () => {
    const t = await taskWorld();
    profile(t);
    const [one] = await workgroups(t, 1);
    base(t, [t.wg, one!], [TASK, OTHER]);
    putEvents(t.store, t.wg, [titled(t, t.wg, TASK, 'Release notes', 1)]);
    putEvents(t.store, one!, [titled(t, one!, OTHER, 'Payment fix', 2)]);
    oneRead(t, [
      [t.wg, await linkIn(t, t.wg, TASK, EXAMPLE)],
      [one!, await linkIn(t, one!, OTHER, EXAMPLE, { created_at: '2026-12-03T10:00:00.000Z' })],
    ]);
    const { router } = mount(t, SCREEN, `${PATH}/all`);
    const page = await screen.findByTestId('deeplink.all');
    await waitFor(() => expect(within(page).getAllByTestId('deeplink.hit')).toHaveLength(2));
    const search = screen.getByTestId('calm.filter.search');
    expect(search).toHaveAccessibleName('Search organization, workgroup or task');
    fireEvent.change(search, { target: { value: 'payment' } });
    await waitFor(() =>
      expect(
        within(page)
          .getAllByTestId('deeplink.hit')
          .map((hit) => hit.dataset.task),
      ).toEqual([OTHER]),
    );
    const hash = router.state.location.hash;
    expect(hash).toContain('q=payment');
    // a fresh load of the same address (a reload) shows the same search
    cleanup();
    mount(t, SCREEN, `${PATH}/all${hash}`);
    const again = await screen.findByTestId('deeplink.all');
    await waitFor(() =>
      expect(
        within(again)
          .getAllByTestId('deeplink.hit')
          .map((hit) => hit.dataset.task),
      ).toEqual([OTHER]),
    );
    expect(screen.getByTestId('calm.filter.search')).toHaveValue('payment');
  });

  it('keeps the search text of every link on its own row whatever character a title holds', async () => {
    const t = await taskWorld();
    profile(t);
    const [one] = await workgroups(t, 1);
    base(t, [t.wg, one!], [TASK, OTHER]);
    // the newest link's title holds U+0000 and a quote; the older link's text must stay its own
    putEvents(t.store, one!, [titled(t, one!, OTHER, 'Pay\u0000ment "fix"', 2)]);
    putEvents(t.store, t.wg, [titled(t, t.wg, TASK, 'Release notes', 1)]);
    oneRead(t, [
      [t.wg, await linkIn(t, t.wg, TASK, EXAMPLE)],
      [one!, await linkIn(t, one!, OTHER, EXAMPLE, { created_at: '2026-12-03T10:00:00.000Z' })],
    ]);
    mount(t, SCREEN, `${PATH}/all`);
    const page = await screen.findByTestId('deeplink.all');
    await waitFor(() => expect(within(page).getAllByTestId('deeplink.hit')).toHaveLength(2));
    const shown = () =>
      within(page)
        .getAllByTestId('deeplink.hit')
        .map((hit) => hit.dataset.task);
    const search = (value: string) => fireEvent.change(screen.getByTestId('calm.filter.search'), { target: { value } });
    search('release');
    await waitFor(() => expect(shown()).toEqual([TASK]));
    search('"fix"');
    await waitFor(() => expect(shown()).toEqual([OTHER]));
  });

  it('searches the sub-page by the task number and by the names of organization and workgroup', async () => {
    const t = await taskWorld();
    profile(t);
    const [one, three] = await workgroups(t, 2);
    base(t, [t.wg, one!], [TASK, OTHER]);
    // TASK has the number 7, in the store and in the hub's answer of its row; the task of the third link has no row in
    // the browser
    const numbered = taskRow(t, { task_id: TASK, wg_id: t.wg, number: 7 }) as TaskRow;
    t.client.on(`GET /v1/tasks/${TASK}`, () => ({ task: numbered, sessions: [] }));
    act(() => t.store.update('tasks', (state) => ({ ...state, tasks: { ...state.tasks, [TASK]: numbered } })));
    const THIRD = '0190f000-0000-7000-8000-000000000003';
    t.client.on(`GET /v1/scopes/${three}/events`, () => ({ events: [], next_after: null, head: 0 }));
    // the names of the organization and of the third workgroup, as their verified profile events
    const named = (seq: number, kind: string, extra: Record<string, unknown>, name: string): EventEntry => ({
      org: t.org,
      scopeId: t.org,
      scopeSeq: seq,
      receivedAt: null,
      event: {},
      status: 'verified',
      code: null,
      header: { id: `profile-${seq}`, kind, author: t.me.id, ts: '2026-12-01T10:00:00.000Z', ...extra },
      body: { name },
    });
    putEvents(t.store, t.org, [
      named(1, 'org.profile', {}, 'Acme'),
      named(2, 'wg.profile', { wg: three }, 'Platform team'),
    ]);
    oneRead(t, [
      [t.wg, await linkIn(t, t.wg, TASK, EXAMPLE)],
      [one!, await linkIn(t, one!, OTHER, EXAMPLE, { created_at: '2026-12-02T10:00:00.000Z' })],
      [three!, await linkIn(t, three!, THIRD, EXAMPLE, { created_at: '2026-12-03T10:00:00.000Z' })],
    ]);
    mount(t, SCREEN, `${PATH}/all`);
    const page = await screen.findByTestId('deeplink.all');
    await waitFor(() => expect(within(page).getAllByTestId('deeplink.hit')).toHaveLength(3));
    const shown = () =>
      within(page)
        .getAllByTestId('deeplink.hit')
        .map((hit) => hit.dataset.task);
    const search = (value: string) => fireEvent.change(screen.getByTestId('calm.filter.search'), { target: { value } });
    // the task's number
    search('#7');
    await waitFor(() => expect(shown()).toEqual([TASK]));
    // the workgroup's name finds the link whose task row the browser does not hold
    search('platform team');
    await waitFor(() => expect(shown()).toEqual([THIRD]));
    // the organization's name finds every link of it, newest first
    search('acme');
    await waitFor(() => expect(shown()).toEqual([THIRD, OTHER, TASK]));
  });

  it('says that nothing is linked for a user without an organization, and reads nothing', async () => {
    const t = await taskWorld();
    profile(t, []);
    oneRead(t, []);
    mount(t, SCREEN, PATH);
    expect(await screen.findByTestId('deeplink.none')).toBeInTheDocument();
    expect(t.client.of('GET /v1/me/pr-involvement')).toHaveLength(0);
  });

  it('says on the sub-page what could not be searched, and that nothing is linked', async () => {
    const t = await taskWorld();
    profile(t);
    base(t, [t.wg]);
    oneRead(t, []);
    const failing = await idOf('failing org');
    profile(t, [failing, t.org]);
    mount(t, SCREEN, `${PATH}/all`);
    expect(screen.getByTestId('deeplink.all.empty')).toHaveAttribute('data-status', 'loading');
    expect(await screen.findByTestId('deeplink.unchecked')).toHaveTextContent(
      'One organization could not be searched right now.',
    );
    // the sub-page has no "Try again" of its own: its way back leads to the overview, which has it
    expect(screen.queryByTestId('deeplink.retry')).toBeNull();
    expect(screen.getByTestId('deeplink.all.empty')).toHaveTextContent(
      'No task of the organizations and workgroups you read is linked to this pull request.',
    );
  });

  it('names a count of more than one in the plural', async () => {
    const t = await taskWorld();
    profile(t);
    // two workgroups with a link each that does not open
    const [two] = await workgroups(t, 1);
    base(t, [t.wg, two!]);
    const here = await linkIn(t, t.wg, TASK, EXAMPLE);
    const there = await linkIn(t, two!, TASK, EXAMPLE);
    oneRead(t, [
      [t.wg, { ...here, sealed: 'AAAA' }],
      [two!, { ...there, sealed: 'AAAA' }],
    ]);
    // two workgroups whose keys the browser does not hold yet
    const locked = await Promise.all([idOf('locked a'), idOf('locked b')]);
    await t.world.batch(
      t.ada,
      locked.map((wg) => ({ type: 'wg_create' as const, wg, epoch: 1 })),
    );
    setLog(t.store, t.org, t.world.log!);
    // two organizations that stay unverified
    profile(t, [await idOf('failing a'), await idOf('failing b'), t.org]);
    mount(t, SCREEN, PATH);
    expect(await screen.findByTestId('deeplink.unchecked')).toHaveTextContent(
      '2 organizations could not be searched right now.',
    );
    expect(screen.getByTestId('deeplink.locked')).toHaveTextContent(
      '2 workgroups you read are still being unlocked for you and were not searched.',
    );
    expect(screen.getByTestId('deeplink.unverified')).toHaveTextContent(
      '2 entries could not be verified and are not shown.',
    );
  });

  it('says the same for a pull request nobody linked and for one the user cannot read', async () => {
    const t = await taskWorld({ member: true });
    profile(t);
    base(t, [t.wg]);
    // a workgroup of the founder the member does not read holds the link: it is never asked, so it never shows
    const secret = await idOf('secret wg');
    await t.world.batch(t.ada, [{ type: 'wg_create', wg: secret, epoch: 1 }]);
    setLog(t.store, t.org, t.world.log!);
    oneRead(t, []);
    mount(t, SCREEN, PATH);
    expect(await screen.findByTestId('deeplink.none')).toHaveTextContent(
      'No task of the organizations and workgroups you read is linked to this pull request or worked on it.',
    );
    expect(screen.queryByTestId('deeplink.hit')).toBeNull();
    expect(screen.queryByTestId('deeplink.tasks')).toBeNull();
    const asked = t.client.of('GET /v1/me/pr-involvement')[0]!.target;
    expect(asked).not.toContain(secret);
  });

  it('says what could not be searched, and reads anew with "Try again"', async () => {
    const t = await taskWorld();
    profile(t);
    base(t, [t.wg]);
    // a workgroup without a key of the browser yet, and a link that does not open
    const locked = await idOf('locked wg');
    await t.world.batch(t.ada, [{ type: 'wg_create', wg: locked, epoch: 1 }]);
    setLog(t.store, t.org, t.world.log!);
    const link = await linkIn(t, t.wg, TASK, EXAMPLE);
    oneRead(t, [[t.wg, { ...link, sealed: 'AAAA' }]]);
    const failing = await idOf('failing org');
    profile(t, [failing, t.org]);
    t.context.refreshLog.mockImplementationOnce(async () => {
      throw new Error('offline');
    });
    mount(t, SCREEN, PATH);
    const unchecked = await screen.findByTestId('deeplink.unchecked');
    expect(unchecked).toHaveTextContent('One organization could not be searched right now.');
    expect(screen.getByTestId('deeplink.unverified')).toHaveTextContent(
      'One entry could not be verified and is not shown.',
    );
    expect(screen.getByTestId('deeplink.locked')).toHaveTextContent(
      'One workgroup you read is still being unlocked for you and was not searched.',
    );
    expect(screen.getByTestId('deeplink.none')).toBeInTheDocument();
    // the hub answers the link now; the failing organization stays unverified, which is still said
    oneRead(t, [[t.wg, link]]);
    fireEvent.click(screen.getByTestId('deeplink.retry'));
    expect(await screen.findByTestId('deeplink.hit')).toHaveAttribute('data-task', TASK);
    expect(screen.queryByTestId('deeplink.unverified')).toBeNull();
    expect(screen.getByTestId('deeplink.unchecked')).toBeInTheDocument();
    expect(t.client.of('GET /v1/me/pr-involvement')).toHaveLength(2);
  });

  it('waits for the organizations of the user before it reads', async () => {
    const t = await taskWorld();
    base(t, [t.wg]);
    oneRead(t, []);
    mount(t, SCREEN, PATH);
    expect(screen.getByTestId('deeplink.loading')).toHaveTextContent('Looking for this pull request');
    expect(t.client.of('GET /v1/me/pr-involvement')).toHaveLength(0);
    profile(t);
    expect(await screen.findByTestId('deeplink.none')).toBeInTheDocument();
    expect(t.client.of('GET /v1/me/pr-involvement')).toHaveLength(1);
    // the same organizations in a new profile read nothing anew
    profile(t);
    expect(t.client.of('GET /v1/me/pr-involvement')).toHaveLength(1);
  });

  it('reads anew for another pull request and drops the answer of the one left', async () => {
    const t = await taskWorld();
    profile(t);
    base(t, [t.wg]);
    const link = await linkIn(t, t.wg, TASK, EXAMPLE);
    let release: () => void = () => undefined;
    const held = new Promise<void>((resolve) => {
      release = resolve;
    });
    t.client.on('GET /v1/me/pr-involvement', async (_body, target) => {
      // the first read (of another pull request) answers late
      if (t.client.of('GET /v1/me/pr-involvement').length === 1) await held;
      return {
        places: [{ wg_id: t.wg, org_id: t.org, epoch: 1, tag: link.tag, answer: { link } }],
        tasks: [],
        ...PAGE,
        target,
      };
    });
    const { router } = mount(t, SCREEN, '/github/DFXswiss/app/pull/1526');
    await waitFor(() => expect(t.client.of('GET /v1/me/pr-involvement')).toHaveLength(1));
    await act(async () => router.navigate(PATH));
    expect(await screen.findByTestId('deeplink.hit')).toHaveAttribute('data-task', TASK);
    await act(async () => release());
    expect(screen.getByTestId('deeplink.screen')).toHaveAttribute('data-pull', 'DFXswiss/agent#1526');
    expect(screen.getAllByTestId('deeplink.hit')).toHaveLength(1);
  });

  it.each([
    ['a leading zero', '/github/DFXswiss/agent/pull/01526'],
    ['a word for the number', '/github/DFXswiss/agent/pull/abc'],
    ['an owner GitHub does not allow', '/github/DFX_swiss/agent/pull/1526'],
    ['a malformed number on the sub-page', '/github/DFXswiss/agent/pull/0/all'],
  ])('says that an address with %s is no pull request address and reads nothing', async (_name, path) => {
    const t = await taskWorld();
    profile(t);
    oneRead(t, []);
    mount(t, SCREEN, path);
    const invalid = screen.getByTestId('deeplink.invalid');
    // the shared frame of the error pages: its heading as an alert, the home link of "not available"
    expect(screen.getByTestId('deeplink.invalid.title')).toHaveTextContent('This is not a pull request address');
    expect(within(invalid).getByRole('alert')).toBeInTheDocument();
    expect(within(invalid).getByTestId('deeplink.home')).toHaveTextContent('Go to the start page');
    expect(t.client.of('GET /v1/me/pr-involvement')).toHaveLength(0);
    fireEvent.click(within(invalid).getByTestId('deeplink.home'));
    expect(await screen.findByTestId('app')).toBeInTheDocument();
  });

  it('speaks German', async () => {
    const t = await taskWorld();
    profile(t);
    oneRead(t, []);
    mount(t, SCREEN, PATH, 'de');
    expect(screen.getByTestId('deeplink.title')).toHaveTextContent('Pull Request DFXswiss/agent#1526');
    expect(screen.getByTestId('deeplink.github')).toHaveTextContent('Auf GitHub öffnen');
    expect(await screen.findByTestId('deeplink.none')).toHaveTextContent('Kein Task der Organisationen');
  });
});
