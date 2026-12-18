// U-WEB-ui-open-pulls (ADR-1516): the open pull request overview in jsdom against the core task world and a fake hub -
// the page `/o/:org/open-pulls` is one table with "Repository" and "Open PRs" in the setting's order, a dash where the
// hub holds no count and a zero where it counts none, read again on every live frame `pulls`, and nothing else; the
// page `/o/:org/settings/pull-overview` lets an admin save the whole list, names the refused lines and is read-only for
// a member; the core reads refuse an answer outside the contract.
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { HubError } from '../../src/core/net/signedFetch';
import {
  loadOpenCounts,
  loadOverviewSetting,
  parseLines,
  parseRepos,
  refusedEntries,
  refusedLines,
} from '../../src/core/repos/openCounts';
import { frames } from '../../src/core/store/slices/repos';
import { navEntries } from '../../src/ui/nav';
import { screenRoutes } from '../../src/ui/router';
import { OpenPullsScreen } from '../../src/ui/screens/open-pulls/OpenPullsScreen';
import { PullOverviewScreen } from '../../src/ui/screens/pull-overview/PullOverviewScreen';
import { taskWorld, type TaskWorld } from '../core/tasks/world';
import { mount } from './chat-world';

const COUNTS = {
  repos: [
    { repo: 'example-org/app', open: 1234 },
    { repo: 'example-org/docs', open: 0 },
    { repo: 'example-org/unread', open: null },
  ],
};

function serveCounts(t: TaskWorld, answer: () => unknown = () => COUNTS) {
  const state = { reads: 0, fail: false };
  t.client.on(`GET /v1/orgs/${t.org}/pulls/open-counts`, () => {
    state.reads += 1;
    if (state.fail) throw new HubError('unavailable', 503);
    return answer();
  });
  return state;
}

describe('the page "Open pull requests"', () => {
  it('is a page of the category "Tasks" and the setting one of "Organization"', () => {
    const page = navEntries().find((entry) => entry.id === 'open-pulls')!;
    expect([page.to, page.category]).toEqual(['/o/:org/open-pulls', 'work']);
    const setting = navEntries().find((entry) => entry.id === 'pull-overview')!;
    expect([setting.to, setting.category]).toEqual(['/o/:org/settings/pull-overview', 'org']);
    const paths = screenRoutes().map((route) => route.path);
    expect(paths).toContain('/o/:org/open-pulls');
    expect(paths).toContain('/o/:org/settings/pull-overview');
  });

  it('shows only the table of the setting in its order, a dash for a missing count, and reloads live', async () => {
    const t = await taskWorld();
    const state = serveCounts(t);
    mount(t, [{ path: '/o/:org/open-pulls', element: <OpenPullsScreen /> }], `/o/${t.org}/open-pulls`);
    const table = await screen.findByTestId('open-pulls.table');
    await waitFor(() => expect(within(table).getAllByTestId('open-pulls.table.row')).toHaveLength(3));
    const rows = within(table).getAllByTestId('open-pulls.table.row');
    expect(rows.map((row) => row.dataset.repo)).toEqual(['example-org/app', 'example-org/docs', 'example-org/unread']);
    expect(rows[0]).toHaveTextContent('example-org/app');
    expect(rows[0]).toHaveTextContent('1,234');
    expect(rows[1]).toHaveTextContent('0');
    expect(within(rows[2]!).getByTestId('open-pulls.absent')).toHaveTextContent('–');
    expect(table).toHaveAttribute('aria-label', 'Open pull requests per repository');
    expect(
      within(table)
        .getAllByRole('columnheader')
        .map((cell) => cell.textContent),
    ).toEqual(['Repository', 'Open PRs']);
    // nothing but the table: no heading, figure, note, control or link
    const page = screen.getByTestId('open-pulls');
    expect(page.children).toHaveLength(1);
    expect(within(page).queryAllByRole('heading')).toHaveLength(0);
    expect(within(page).queryAllByRole('button')).toHaveLength(0);
    expect(within(page).queryAllByRole('link')).toHaveLength(0);
    // the live frame of the org reads again; a newer answer replaces the rows
    const before = state.reads;
    act(() => frames.pulls(t.store, { org_id: t.org }));
    await waitFor(() => expect(state.reads).toBe(before + 1));
    // a failed read leaves the table without a row, never a false zero
    state.fail = true;
    act(() => frames.pulls(t.store, { org_id: t.org }));
    await waitFor(() => expect(within(table).queryAllByTestId('open-pulls.table.row')).toHaveLength(0));
  });

  it.each([
    ['answer', true],
    ['failure', false],
  ] as const)('drops an older %s that arrives after a newer read', async (_kind, succeeds) => {
    const t = await taskWorld();
    let release: (() => void) | null = null;
    let calls = 0;
    t.client.on(`GET /v1/orgs/${t.org}/pulls/open-counts`, () => {
      calls += 1;
      if (calls === 1) {
        // the first read waits until the newer one has answered
        return new Promise((resolve, reject) => {
          release = () =>
            succeeds
              ? resolve({ repos: [{ repo: 'example-org/old', open: 1 }] })
              : reject(new HubError('unavailable', 503));
        });
      }
      return { repos: [{ repo: 'example-org/new', open: 2 }] };
    });
    mount(t, [{ path: '/o/:org/open-pulls', element: <OpenPullsScreen /> }], `/o/${t.org}/open-pulls`);
    await waitFor(() => expect(release).not.toBeNull());
    act(() => frames.pulls(t.store, { org_id: t.org }));
    await waitFor(() =>
      expect(screen.getAllByTestId('open-pulls.table.row').map((row) => row.dataset.repo)).toEqual(['example-org/new']),
    );
    await act(async () => {
      release!();
      await Promise.resolve();
    });
    expect(screen.getAllByTestId('open-pulls.table.row').map((row) => row.dataset.repo)).toEqual(['example-org/new']);
  });

  it('shows every repository of a long setting', async () => {
    const t = await taskWorld();
    const repos = Array.from({ length: 50 }, (_, index) => ({ repo: `example-org/r${index}`, open: index }));
    serveCounts(t, () => ({ repos }));
    mount(t, [{ path: '/o/:org/open-pulls', element: <OpenPullsScreen /> }], `/o/${t.org}/open-pulls`);
    await waitFor(() => expect(screen.getAllByTestId('open-pulls.table.row')).toHaveLength(50));
  });
});

describe('the page "Open pull request overview"', () => {
  async function page(options: { member?: boolean; read?: () => unknown; save?: (body: unknown) => unknown } = {}) {
    const t = await taskWorld({ member: options.member ?? false });
    t.client.on(`GET /v1/orgs/${t.org}/pull-overview`, options.read ?? (() => ({ repos: [], set_at: null })));
    t.client.on(
      `PUT /v1/orgs/${t.org}/pull-overview`,
      options.save ?? ((body) => ({ repos: (body as { repos: string[] }).repos, set_at: '2026-12-17T20:00:00.000Z' })),
    );
    mount(
      t,
      [{ path: '/o/:org/settings/pull-overview', element: <PullOverviewScreen /> }],
      `/o/${t.org}/settings/pull-overview`,
    );
    return t;
  }

  it('lets an admin save the whole list in its order', async () => {
    const t = await page();
    expect(await screen.findByTestId('pull-overview.form')).toHaveAttribute('data-admin', 'true');
    expect(screen.getByTestId('pull-overview.title')).toHaveTextContent('Open pull request overview');
    expect(screen.getByTestId('pull-overview.stored')).toHaveTextContent('No repository is set yet.');
    expect(screen.getByTestId('pull-overview.page')).toHaveAttribute('href', `/o/${t.org}/open-pulls`);
    fireEvent.change(screen.getByTestId('pull-overview.repos'), {
      target: { value: 'example-org/app\n\n  example-org/backend \nexample-org/agent' },
    });
    fireEvent.click(screen.getByTestId('pull-overview.save'));
    expect(await screen.findByTestId('pull-overview.saved')).toBeInTheDocument();
    expect(t.client.of(`PUT /v1/orgs/${t.org}/pull-overview`).map((call) => call.body)).toEqual([
      { repos: ['example-org/app', 'example-org/backend', 'example-org/agent'] },
    ]);
    expect(screen.getByTestId('pull-overview.repos')).toHaveValue(
      'example-org/app\nexample-org/backend\nexample-org/agent',
    );
    expect(screen.getByTestId('pull-overview.stored')).toHaveTextContent('Changed');
  });

  it('names the lines the hub refuses', async () => {
    await page({
      save: () => {
        throw new HubError('params_invalid', 400, { pointers: ['/repos/1', '/repos/2', '/other'] });
      },
    });
    fireEvent.change(await screen.findByTestId('pull-overview.repos'), {
      target: { value: 'example-org/app\nno slash\nExample-Org/App' },
    });
    fireEvent.click(screen.getByTestId('pull-overview.save'));
    expect(await screen.findByTestId('pull-overview.invalid')).toHaveTextContent('2, 3');
    expect(screen.getByTestId('pull-overview.failed')).toHaveAttribute('data-code', 'params_invalid');
    expect(screen.getByTestId('pull-overview.repos')).toHaveAttribute('aria-invalid', 'true');
  });

  it('names the lines of the field, also below blank lines (Review 2 of #1516)', async () => {
    const t = await page({
      save: () => {
        throw new HubError('params_invalid', 400, { pointers: ['/repos/1'] });
      },
    });
    fireEvent.change(await screen.findByTestId('pull-overview.repos'), {
      target: { value: '\nexample-org/app\n\n  \nno slash\n' },
    });
    fireEvent.click(screen.getByTestId('pull-overview.save'));
    // the hub refuses the second entry; it stands on line 5 of the field
    expect(await screen.findByTestId('pull-overview.invalid')).toHaveTextContent(/\b5\b/);
    expect(screen.getByTestId('pull-overview.invalid')).not.toHaveTextContent(/\b2\b/);
    expect(t.client.of(`PUT /v1/orgs/${t.org}/pull-overview`).map((call) => call.body)).toEqual([
      { repos: ['example-org/app', 'no slash'] },
    ]);
  });

  it('is read-only for a member', async () => {
    const t = await page({
      member: true,
      read: () => ({ repos: ['example-org/app'], set_at: '2026-12-17T20:00:00.000Z' }),
    });
    expect(await screen.findByTestId('pull-overview.form')).toHaveAttribute('data-admin', 'false');
    expect(screen.getByTestId('pull-overview.repos')).toBeDisabled();
    expect(screen.getByTestId('pull-overview.repos')).toHaveValue('example-org/app');
    expect(screen.getByTestId('pull-overview.readonly')).toHaveTextContent(
      'Only an admin of the organization changes this list.',
    );
    expect(screen.queryByTestId('pull-overview.save')).toBeNull();
    expect(t.client.of(`PUT /v1/orgs/${t.org}/pull-overview`)).toHaveLength(0);
  });

  it('says a failed read and reads again on request', async () => {
    let fail = true;
    await page({
      read: () => {
        if (fail) throw new HubError('unavailable', 503);
        return { repos: [], set_at: null };
      },
    });
    expect(await screen.findByTestId('pull-overview.load-failed')).toHaveAttribute('data-code', 'unavailable');
    fail = false;
    fireEvent.click(screen.getByTestId('pull-overview.reload'));
    expect(await screen.findByTestId('pull-overview.form')).toBeInTheDocument();
  });
});

describe('the core reads of the overview', () => {
  it('refuse an answer outside the contract', async () => {
    const t = await taskWorld();
    const answers: unknown[] = [
      null,
      { repos: 'x' },
      { repos: [{ repo: 'a/b', open: -1 }] },
      { repos: [{ repo: 'a/b', open: 1.5 }] },
      { repos: [{ repo: 1, open: 1 }] },
    ];
    for (const answer of answers) {
      t.client.on(`GET /v1/orgs/${t.org}/pulls/open-counts`, () => answer);
      await expect(loadOpenCounts(t.context, t.org)).rejects.toThrow('response_invalid');
    }
    for (const answer of [null, { repos: [1], set_at: null }, { repos: [], set_at: 1 }, { set_at: null }]) {
      t.client.on(`GET /v1/orgs/${t.org}/pull-overview`, () => answer);
      await expect(loadOverviewSetting(t.context, t.org)).rejects.toThrow('response_invalid');
    }
  });

  it('take the lines of the field and the refused entries', () => {
    expect(parseRepos(' a/b \n\n c/d\n')).toEqual(['a/b', 'c/d']);
    expect(parseRepos('')).toEqual([]);
    expect(refusedEntries(new HubError('params_invalid', 400, { pointers: ['/repos/0', '/repos/4', 7] }))).toEqual([
      1, 5,
    ]);
    expect(refusedEntries(new HubError('params_invalid', 400, null))).toEqual([]);
    expect(refusedEntries(new HubError('params_invalid', 400, { pointers: 'x' }))).toEqual([]);
    expect(refusedEntries(new Error('x'))).toEqual([]);
    expect(parseLines('\n a/b \n\n c/d\n')).toEqual({ repos: ['a/b', 'c/d'], lines: [2, 4] });
    const refused = new HubError('params_invalid', 400, { pointers: ['/repos/1', '/repos/9'] });
    expect(refusedLines(refused, [2, 4])).toEqual([4]);
  });
});
