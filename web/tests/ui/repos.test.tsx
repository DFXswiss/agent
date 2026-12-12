// U-WEB-ui-repos (ADR-1035, 06-web.md section 5.5b): the repository overview in jsdom against the core test world and a
// fake hub - the landing page with the note of a red develop, the table with the total row (the one place of the
// totals) and the link to a repository; a repository's pull requests with their filters and tasks; the live reload on
// the frame `repo_overview`; the watched list of an admin with the confirmation of a removal and the state of each
// read; failures as readable texts.
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import type { ReactNode } from 'react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { describe, expect, it } from 'vitest';
import { repoKeys, sealWatch } from '../../src/core/crypto/repos';
import { createI18n } from '../../src/core/i18n';
import { epochKey, WG } from '../../src/core/log/state';
import { HubError } from '../../src/core/net/signedFetch';
import { frames } from '../../src/core/store/slices/repos';
import { I18nProvider } from '../../src/ui/i18n';
import { ManageScreen } from '../../src/ui/screens/repos/ManageScreen';
import { RepoScreen } from '../../src/ui/screens/repos/RepoScreen';
import { AllReposScreen, ReposScreen } from '../../src/ui/screens/repos/ReposScreen';
import { AppEnvProvider } from '../../src/ui/shell/context';
import { sealPull } from '../core/repos/seal';
import { type TaskWorld, taskWorld } from '../core/tasks/world';

const WATCH = '0190f000-0000-7000-8000-00000000a001';
const TASK = '0190f000-0000-7000-8000-000000000001';
const AT = '2026-12-12T12:00:00.000Z';
const COUNTS = { open: 2, draft: 1, conflict: 0, red: 0, ready: 1, superseded: 0, open_issues: 3 };

function wrap(t: TaskWorld, children: ReactNode) {
  const app = { store: t.store, tasks: t.context } as never;
  return (
    <AppEnvProvider value={{ app, credentials: {} as never, origin: 'https://hub.example' }}>
      <I18nProvider value={createI18n('en')}>{children}</I18nProvider>
    </AppEnvProvider>
  );
}

function mount(t: TaskWorld, path: string) {
  return render(
    wrap(
      t,
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route path="/o/:org/repos" element={<ReposScreen />} />
          <Route path="/o/:org/repos/all" element={<AllReposScreen />} />
          <Route path="/o/:org/repos/manage" element={<ManageScreen />} />
          <Route path="/o/:org/repos/:watch" element={<RepoScreen />} />
        </Routes>
      </MemoryRouter>,
    ),
  );
}

async function keys(t: TaskWorld) {
  return repoKeys(t.world.held.get(t.me.id)!.get(epochKey(WG, t.wg, 1))!);
}

async function watchRow(t: TaskWorld) {
  const k = await keys(t);
  return {
    id: WATCH,
    wg_id: t.wg,
    epoch: 1,
    sealed: await sealWatch(k.watch, { org: t.org, wg: t.wg, epoch: 1, watchId: WATCH }, 'Example-Org/Backend'),
    added_by: t.me.id,
    added_at: AT,
    read_at: AT,
    read_error: null,
  };
}

async function pullItem(t: TaskWorld, number: number, extra: Record<string, unknown>) {
  const body = {
    author: number === 2 ? 'other' : 'someone',
    base: 'develop',
    head: `feature/${number}`,
    number,
    repo: 'Example-Org/Backend',
    title: `Change ${number}`,
    updated_at: AT,
  };
  const { tag, sealed } = await sealPull(await keys(t), WATCH, 1, body);
  return {
    tag,
    state: 'open',
    class: 'ready',
    draft: false,
    release: false,
    counted: true,
    ci: 'success',
    mergeable: 'clean',
    review: 'approved',
    epoch: 1,
    sealed,
    changed_at: AT,
    task: null,
    ...extra,
  };
}

async function serve(t: TaskWorld) {
  const row = {
    ...(await watchRow(t)),
    private: false,
    blocked: true,
    branches: { develop: 'failure', staging: 'success', main: null },
    counts: COUNTS,
  };
  const pulls = [
    await pullItem(t, 1, { task: { id: TASK, number: 4, state: 'working', living: true } }),
    await pullItem(t, 2, { class: 'draft', draft: true }),
  ];
  const release = [await pullItem(t, 3, { class: 'release', release: true, counted: false })];
  const state = { reads: 0, fail: false };
  t.client.on(`GET /v1/orgs/${t.org}/repo-overview`, (_body, target) => {
    state.reads += 1;
    if (state.fail) throw new HubError('unavailable', 503);
    const query = new URLSearchParams(target.split('?')[1] ?? '');
    const repo = query.get('pulls') === '1' ? { ...row, pulls: query.get('release') === '1' ? release : pulls } : row;
    return { repos: [repo], totals: COUNTS, blocked: 1 };
  });
  return state;
}

describe('the repository overview', () => {
  it('shows the red develop, the table with its total row and reloads on the live frame', async () => {
    const t = await taskWorld();
    const state = await serve(t);
    mount(t, `/o/${t.org}/repos`);
    expect(await screen.findByTestId('repos.blocked')).toHaveTextContent('Example-Org/Backend');
    expect(screen.getAllByTestId('repos.row.link')).toHaveLength(1);
    expect(screen.getByTestId('repos.row.link')).toHaveAttribute('href', `/o/${t.org}/repos/${WATCH}`);
    expect(screen.getByTestId('repos.total')).toHaveTextContent('Total');
    // the summary names what no column shows (the hub's blocked count and superseded total); the column totals stand
    // once, in the total row
    expect(screen.getByTestId('repos.overview.figure.blocked')).toHaveTextContent('1');
    expect(screen.getByTestId('repos.overview.figure.superseded')).toHaveTextContent('0');
    expect(screen.queryByTestId('repos.overview.figure.open')).toBeNull();
    expect(screen.getAllByTestId('repos.read-at')).toHaveLength(1);
    expect(screen.getByTestId('repos.manage')).toBeInTheDocument();
    const before = state.reads;
    act(() => frames.repo_overview(t.store, { org_id: t.org, wg_id: t.wg }));
    await waitFor(() => expect(state.reads).toBe(before + 1));
    state.fail = true;
    act(() => frames.repo_overview(t.store, { org_id: t.org, wg_id: t.wg }));
    const failed = await screen.findByTestId('repos.error');
    expect(failed).toHaveAttribute('data-code', 'unavailable');
    expect(failed).toHaveTextContent('The overview could not be read: Service unavailable');
  });

  it('names why a read failed and the age of a read', async () => {
    const t = await taskWorld();
    const listed = [
      { ...(await watchRow(t)), read_error: 'repo_unreadable' },
      { ...(await watchRow(t)), id: TASK, read_at: new Date(Date.now() - 120_000).toISOString() },
    ];
    t.client.on(`GET /v1/orgs/${t.org}/repo-watches`, () => ({ watches: listed, max: 50 }));
    mount(t, `/o/${t.org}/repos/manage`);
    const failed = await screen.findByTestId('repos.read-error');
    expect(failed).toHaveTextContent('does not reach this repository');
    expect(screen.getByTestId('repos.read-at')).toHaveTextContent('2 min');
  });

  it('lists every repository on its sub-page', async () => {
    const t = await taskWorld();
    await serve(t);
    mount(t, `/o/${t.org}/repos/all`);
    expect(await screen.findByTestId('repos.all.row')).toHaveTextContent('Example-Org/Backend');
  });

  it('shows a repository with its pull requests, filters and release pull requests', async () => {
    const t = await taskWorld();
    await serve(t);
    mount(t, `/o/${t.org}/repos/${WATCH}?class=draft`);
    const rows = await screen.findAllByTestId('repos.pull');
    expect(rows.map((row) => row.dataset.number)).toEqual(['2']);
    expect(screen.getByTestId('repos.repo.facts')).toHaveTextContent('Issues 3');
    fireEvent.click(screen.getByTestId('repos.repo.release'));
    await waitFor(() => expect(screen.getByTestId('repos.repo.count')).toHaveTextContent('0 of 1'));
  });

  it('names the task of a pull request', async () => {
    const t = await taskWorld();
    await serve(t);
    mount(t, `/o/${t.org}/repos/${WATCH}`);
    const tasks = await screen.findAllByTestId('repos.pull.task');
    expect(tasks.map((item) => item.dataset.living)).toEqual(['true', 'none']);
    expect(tasks[0]).toHaveAttribute('href', `/o/${t.org}/t/${TASK}`);
  });

  it('lets an admin add and remove a watched repository', async () => {
    const t = await taskWorld();
    const listed = [await watchRow(t)];
    t.client.on(`GET /v1/orgs/${t.org}/repo-watches`, () => ({ watches: listed, max: 50 }));
    const added: unknown[] = [];
    t.client.on(`POST /v1/orgs/${t.org}/repo-watches`, (body) => {
      added.push(body);
      return { id: (body as { id: string }).id };
    });
    t.client.on(`POST /v1/orgs/${t.org}/repo-watches/${WATCH}/remove`, () => ({ id: WATCH, removed: true }));
    mount(t, `/o/${t.org}/repos/manage`);
    expect(await screen.findByText('Example-Org/Backend')).toBeInTheDocument();
    fireEvent.change(screen.getByTestId('repos.manage.name'), { target: { value: 'example-org/backend' } });
    fireEvent.submit(screen.getByTestId('repos.manage.form'));
    expect(await screen.findByTestId('repos.manage.note')).toHaveTextContent('listed already');
    fireEvent.change(screen.getByTestId('repos.manage.name'), { target: { value: 'no slash' } });
    fireEvent.submit(screen.getByTestId('repos.manage.form'));
    await waitFor(() => expect(screen.getByTestId('repos.manage.note')).toHaveTextContent('owner/name'));
    fireEvent.change(screen.getByTestId('repos.manage.name'), { target: { value: 'Example-Org/App' } });
    fireEvent.submit(screen.getByTestId('repos.manage.form'));
    await waitFor(() => expect(added).toHaveLength(1));
    // removing asks first: "Cancel" keeps the entry, the confirmation removes it
    fireEvent.click(screen.getByTestId('repos.manage.remove'));
    fireEvent.click(screen.getByTestId('repos.manage.remove.no'));
    expect(t.client.of(`POST /v1/orgs/${t.org}/repo-watches/${WATCH}/remove`)).toHaveLength(0);
    fireEvent.click(screen.getByTestId('repos.manage.remove'));
    expect(screen.getByTestId('repos.manage.confirm')).toHaveTextContent('Example-Org/Backend');
    fireEvent.click(screen.getByTestId('repos.manage.remove.yes'));
    await waitFor(() => expect(t.client.of(`POST /v1/orgs/${t.org}/repo-watches/${WATCH}/remove`)).toHaveLength(1));
  });
});
