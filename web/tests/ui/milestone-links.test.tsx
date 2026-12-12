// The entry points of milestones in jsdom (ADR-1049 sections 9 and 10): the routes and the navigation entry with the
// feature switch, the line on Home, the links on a task's tab "Details" and the sentence of a notification - every one
// hidden while the hub has the feature off.
import { screen, waitFor } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { setConfig } from '../../src/core/store/slices/config';
import { HubError } from '../../src/core/net/signedFetch';
import { featureCheck, MILESTONES } from '../../src/core/work/features';
import { TaskMilestones } from '../../src/ui/milestones/TaskMilestones';
import { MilestoneLine } from '../../src/ui/screens/home/MilestoneLine';
import { nav } from '../../src/ui/screens/milestones/nav';
import { routes } from '../../src/ui/screens/milestones/routes';
import { NotificationMessage } from '../../src/ui/screens/notifications/text';
import { servedRoutes } from '../../src/ui/router';
import { listAnswer, M1, M2, milestoneRow, TASK } from '../core/milestones/fixtures';
import { notification } from '../core/notifications/rows';
import type { TaskWorld } from '../core/tasks/world';
import { mount } from './chat-world';

const M3 = '0190f000-0000-7000-8000-0000000000e3';
import { config, listPath, milestoneWorld } from './milestones-kit';

const reads = (t: TaskWorld) => t.client.calls.filter((call) => call.target.startsWith(`${listPath(t)}?`));

describe('the registration', () => {
  it('adds the pages of the feature and its navigation entry after "Pull requests"', () => {
    expect(routes.map((route) => route.path)).toEqual([
      '/o/:org/milestones',
      '/o/:org/milestones/all',
      '/o/:org/milestones/new',
      '/o/:org/milestones/:milestone',
      '/o/:org/milestones/:milestone/edit',
      '/o/:org/milestones/:milestone/prs',
      '/o/:org/milestones/:milestone/tasks',
      '/o/:org/milestones/:milestone/items',
    ]);
    expect(routes.every((route) => (route.handle as { feature: string }).feature === MILESTONES)).toBe(true);
    expect(nav).toMatchObject([
      { id: 'milestones', order: 21, to: '/o/:org/milestones', category: 'work', nested: true },
    ]);
  });

  it('leaves the pages and the entry out while the hub has the feature off', async () => {
    expect(servedRoutes(routes, featureCheck(config(false)))).toEqual([]);
    expect(servedRoutes(routes, featureCheck(config(true)))).toHaveLength(routes.length);
    const t = await milestoneWorld();
    expect(nav[0]!.hidden!(t.store.getState())).toBe(false);
    setConfig(t.store, config(false));
    expect(nav[0]!.hidden!(t.store.getState())).toBe(true);
  });
});

describe('the line on Home', () => {
  const home = (t: TaskWorld) => mount(t, [{ path: '/o/:org', element: <MilestoneLine org={t.org} /> }], `/o/${t.org}`);

  it("names the hub's counts as one link to the milestones", async () => {
    const t = await milestoneWorld();
    const answer = await listAnswer(t, [milestoneRow(t)]);
    t.client.on(`GET ${listPath(t)}`, () => ({
      ...answer,
      counts: { open: 2, at_risk: 1, overdue: 0, live: 3, ended: 1, all: 4 },
    }));
    home(t);
    const line = await screen.findByTestId('home.milestones');
    expect(line).toHaveTextContent('Milestones: 0 overdue, 1 at risk, 2 open');
    expect(line).toHaveAttribute('href', `/o/${t.org}/milestones`);
    expect(reads(t).map((call) => call.target)).toEqual([`${listPath(t)}?state=open&limit=1`]);
  });

  it('is not there while no milestone is open, when the read fails or the feature is off', async () => {
    const t = await milestoneWorld();
    t.client.on(`GET ${listPath(t)}`, () => ({
      items: [],
      counts: { open: 0, at_risk: 0, overdue: 0, live: 0, ended: 0, all: 0 },
      next_cursor: null,
    }));
    home(t);
    await waitFor(() => expect(reads(t)).toHaveLength(1));
    expect(screen.queryByTestId('home.milestones')).toBeNull();
    const u = await milestoneWorld();
    u.client.on(`GET ${listPath(u)}`, () => {
      throw new HubError('forbidden', 403);
    });
    home(u);
    await waitFor(() => expect(reads(u)).toHaveLength(1));
    expect(screen.queryByTestId('home.milestones')).toBeNull();
    const v = await milestoneWorld();
    setConfig(v.store, config(false));
    home(v);
    expect(screen.queryByTestId('home.milestones')).toBeNull();
    expect(reads(v)).toEqual([]);
  });
});

describe('the milestones of a task', () => {
  const details = (t: TaskWorld) =>
    mount(
      t,
      [{ path: '/o/:org/t/:task', element: <TaskMilestones org={t.org} task={TASK} /> }],
      `/o/${t.org}/t/${TASK}`,
    );

  const NONE = { items: [], counts: { open: 0, at_risk: 0, overdue: 0, live: 0, ended: 0, all: 0 }, next_cursor: null };
  const allOfTask = (t: TaskWorld) => `/o/${t.org}/milestones/all?task=${TASK}`;

  const COUNTS = (all: number) => ({ open: 2, at_risk: 0, overdue: 0, live: 2, ended: all - 2, all });

  it('names the open and then the ended milestones of the task as links only', async () => {
    const t = await milestoneWorld();
    const open = await listAnswer(t, [milestoneRow(t), milestoneRow(t, { id: M2 })], { counts: COUNTS(3) });
    const ended = await listAnswer(t, [milestoneRow(t, { id: M3, state: 'reached', reasons: [] })], {
      counts: COUNTS(3),
    });
    t.client.on(`GET ${listPath(t)}`, (_body, target) => (target.includes('state=ended') ? ended : open));
    details(t);
    await waitFor(() => expect(screen.getAllByTestId('task.details.milestone')).toHaveLength(3));
    expect(
      reads(t)
        .map((call) => call.target)
        .sort(),
    ).toEqual(
      [`${listPath(t)}?state=open&task=${TASK}&limit=10`, `${listPath(t)}?state=ended&task=${TASK}&limit=10`].sort(),
    );
    const links = screen.getAllByTestId('task.details.milestone.link');
    expect(links.map((link) => [link.textContent, link.getAttribute('href')])).toEqual([
      ['Title e1', `/o/${t.org}/milestones/${M1}`],
      ['Title e2', `/o/${t.org}/milestones/${M2}`],
      ['Title e3', `/o/${t.org}/milestones/${M3}`],
    ]);
    // no state, no figure: those are the milestone pages'
    expect(screen.getByTestId('task.details.milestones').querySelector('[data-state]')).toBeNull();
    // three fit: no way on
    expect(screen.queryByTestId('task.details.milestones.all')).toBeNull();
  });

  it('shows at most ten and "Show all {n}" with the hub\'s number of all of them', async () => {
    const t = await milestoneWorld();
    const ids = Array.from(
      { length: 10 },
      (_, index) => `0190f000-0000-7000-8000-0000000002${String(index).padStart(2, '0')}`,
    );
    const open = { ...NONE, items: ids.map((id) => milestoneRow(t, { id })), counts: COUNTS(14), profiles: {} };
    const ended = { ...NONE, items: [milestoneRow(t, { id: M3, state: 'reached', reasons: [] })], counts: COUNTS(14) };
    t.client.on(`GET ${listPath(t)}`, (_body, target) => (target.includes('state=ended') ? ended : open));
    details(t);
    const all = await screen.findByTestId('task.details.milestones.all');
    expect(all).toHaveTextContent('Show all 14 milestones of this task');
    expect(all).toHaveAttribute('href', allOfTask(t));
    expect(all).toHaveAttribute('data-total', '14');
    expect(screen.getAllByTestId('task.details.milestone')).toHaveLength(10);
    expect(screen.getAllByTestId('task.details.milestone.link')[0]).toHaveTextContent('Milestone');
  });

  it('shows nothing for a task of no milestone and while the feature is off', async () => {
    const t = await milestoneWorld();
    t.client.on(`GET ${listPath(t)}`, () => ({
      items: [],
      counts: { open: 0, at_risk: 0, overdue: 0, live: 0, ended: 0, all: 0 },
      next_cursor: null,
    }));
    details(t);
    await waitFor(() => expect(reads(t)).toHaveLength(2));
    expect(screen.queryByTestId('task.details.milestones')).toBeNull();
    const u = await milestoneWorld();
    setConfig(u.store, config(false));
    details(u);
    expect(screen.queryByTestId('task.details.milestones')).toBeNull();
    expect(reads(u)).toEqual([]);
  });
});

describe('the sentence of a notification', () => {
  it('names the sealed title, and says the sentence without it while it is not read', async () => {
    const t = await milestoneWorld();
    const row = notification('n1', {
      kind: 'milestone.reached',
      detail: { milestone: M1, seq: 3 },
      target: { kind: 'milestone', org: t.org, milestone: M1 },
    });
    const names = { org: null, wg: null, task: null, subject: null, agent: null };
    mount(
      t,
      [
        {
          path: '/',
          element: (
            <>
              <NotificationMessage row={row} names={{ ...names, milestone: 'Staff login' }} />
              <NotificationMessage row={row} names={{ ...names, milestone: null }} />
            </>
          ),
        },
      ],
      '/',
    );
    expect(screen.getAllByTestId('notifications.text').map((text) => text.textContent)).toEqual([
      'Milestone Staff login is reached',
      'A milestone is reached',
    ]);
  });
});
