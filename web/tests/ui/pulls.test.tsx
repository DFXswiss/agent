// The pull-request views in jsdom (KOR-48, ADR-084): the workgroup's "Pull requests" screen (levels, rows with state,
// conflict state, GitHub link and task, "Fix conflicts" with the instruction as the task's prompt, "Check again",
// unlink, "Load more", errors), "Paste a pull-request address" (invalid, created, linked already, refused), the
// task's tab, readers without controls, the row variants (fork, not found, Connect GitHub, being checked, merged,
// closed, draft, details unavailable, the fix feedback) and the compact line of the situation view – against the
// core task world with sealed link bodies. The Playwright specs run the views against the hub.
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { createMemoryRouter, RouterProvider } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { prLinkBodyKey, sealPrLink } from '../../src/core/crypto/context';
import { b64uDecode } from '../../src/core/encoding/b64u';
import { fromUtf8 } from '../../src/core/encoding/bytes';
import { openEvent } from '../../src/core/crypto/event';
import { createI18n, formatClock, localTimeZone } from '../../src/core/i18n';
import { epochKey, WG } from '../../src/core/log/state';
import { applyFrame } from '../../src/core/net/frames';
import { HubError } from '../../src/core/net/signedFetch';
import { type PullRef, pullKey } from '../../src/core/pulls/address';
import { fixConflictsInstruction } from '../../src/core/pulls/instruction';
import type { PullState } from '../../src/core/pulls/checks';
import type { LinkQuery } from '../../src/core/pulls/queries';
import { HUB_CODES } from '../../src/core/pulls/hubState';
import { type EventEntry, putEvents } from '../../src/core/store/slices/events';
import pullsDe from '../../src/core/i18n/lazy/pulls.de.json';
import pullsEn from '../../src/core/i18n/lazy/pulls.en.json';
import { setQueue } from '../../src/core/store/slices/jobs';
import { addKeys, setLog } from '../../src/core/store/slices/orgs';
import { type PullStatus, pullStatus, setStatuses } from '../../src/core/pulls/state';
import { putTasks, type TaskRow } from '../../src/core/store/slices/tasks';
import { useStore } from '../../src/ui/hooks/useStore';
import { I18nProvider } from '../../src/ui/i18n';
import { LINE_MAX, PullLine } from '../../src/ui/screens/home/PullLine';
import { nav } from '../../src/ui/screens/pulls/nav';
import { PULLS_MAX_ROWS } from '../../src/ui/pulls/LinkList';
import { useLinkQuery } from '../../src/ui/pulls/useLinkQuery';
import { PULL_GRID_MENU } from '../../src/ui/pulls/columns';
import { PullsAllScreen } from '../../src/ui/screens/pulls/PullsAllScreen';
import { PullsObligationsScreen } from '../../src/ui/screens/pulls/PullsObligationsScreen';
import { PullsPeopleScreen } from '../../src/ui/screens/pulls/PullsPeopleScreen';
import { PullsScreen } from '../../src/ui/screens/pulls/PullsScreen';
import { routes } from '../../src/ui/screens/pulls/routes';
import { AppEnvProvider } from '../../src/ui/shell/context';
import { tab } from '../../src/ui/task-tabs/pulls';
import { PullDeepLinkAllScreen } from '../../src/ui/screens/github-pull/PullDeepLinkScreen';
import { TaskPullsScreen } from '../../src/ui/screens/task/TaskPullsScreen';
import { PullsTab } from '../../src/ui/task-tabs/pulls/PullsTab';
import { idOf } from '../core/log/world';
import { ENDED_AT, sealedRow, wgKey, tookPart } from '../core/pulls/rows';
import { taskRow, taskWorld, type TaskWorld } from '../core/tasks/world';
import { mount } from './chat-world';
import { names } from './org-world';
import { appStandIn } from './app-stand-in';
import { explained } from './explained';
import { readOn } from './reach';

const TASK = '0190f000-0000-7000-8000-000000000001';
const OTHER = '0190f000-0000-7000-8000-000000000002';
/** A person set for a link by hand who is no member of the test world. */
const SOMEONE = '0190f000-0000-7000-8000-0000000000e1';
const DEVICE = '0190f000-0000-7000-8000-0000000000d1';
const A: PullRef = { repo: 'Org/App', number: 7 };
const B: PullRef = { repo: 'Org/Lib', number: 8 };
const SHA = 'a'.repeat(40);

afterEach(() => vi.useRealTimers());

const state = (ref: PullRef, extra: Partial<Record<string, unknown>> = {}): PullState =>
  ({
    repo: ref.repo,
    number: ref.number,
    found: true,
    title: `Title of ${ref.number}`,
    state: 'open',
    draft: false,
    merged: false,
    mergeable: false,
    mergeable_state: 'dirty',
    head_ref: 'feature',
    head_sha: SHA,
    head_repo: ref.repo,
    base_ref: 'main',
    url: `https://github.com/${ref.repo}/pull/${ref.number}`,
    updated_at: '2026-11-24T12:00:00Z',
    ...extra,
  }) as PullState;

const ready = (ref: PullRef, extra: Partial<Record<string, unknown>> = {}): PullStatus => ({
  status: 'ready',
  state: state(ref, extra),
  at: 1,
});

function statuses(t: TaskWorld, entries: [PullRef, PullStatus][], wg = t.wg) {
  setStatuses(
    t.store,
    wg,
    entries.map(([ref, value]) => [pullKey(ref), value]),
  );
}

const title = (t: TaskWorld, task: string, text: string, seq: number, wg = t.wg): EventEntry => ({
  org: t.org,
  scopeId: wg,
  scopeSeq: seq,
  receivedAt: null,
  event: {},
  status: 'verified',
  code: null,
  header: { id: `title-${seq}`, kind: 'task.meta', task, author: t.me.id, ts: '2026-11-24T12:00:00.000Z' },
  body: { title: text },
});

/** The routes every view needs besides the links. */
function base(t: TaskWorld, rows: TaskRow[]) {
  putTasks(t.store, rows);
  for (const row of rows) t.client.on(`GET /v1/tasks/${row.task_id}`, () => ({ task: row, sessions: [] }));
  t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_after: null, head: 0 }));
  t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_after: null, head: 0 }));
  t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, () => ({ tasks: rows, next_before: null }));
  t.client.on('GET /v1/me/devices', () => ({ devices: [] }));
  t.client.on(`POST /v1/tasks/${TASK}/prompts`, () => ({ session_id: 's1', scope_seq: 9 }));
}

const SCREEN = [
  { path: '/o/:org/w/:wg/pulls', element: <PullsScreen /> },
  { path: '/o/:org/w/:wg/pulls/all', element: <PullsAllScreen /> },
  { path: '/o/:org/w/:wg/pulls/people', element: <PullsPeopleScreen /> },
  { path: '/o/:org/w/:wg/pulls/obligations', element: <PullsObligationsScreen /> },
  { path: '/o/:org/t/:task', element: <p data-testid="task-page">task</p> },
];

const item = (ref: PullRef | null) =>
  screen
    .getAllByTestId('pulls.item')
    .find((node) => node.dataset.pull === (ref === null ? '' : `${ref.repo}#${ref.number}`))!;

/** A state word that wraps inside its cell and never runs into the next column (ADR-1516 section 15): neither its text
 *  nor what holds it keeps the width of the whole sentence. */
function wraps(label: HTMLElement) {
  expect(label).toHaveClass('min-w-0', 'max-w-full');
  expect(label).not.toHaveClass('whitespace-nowrap');
  expect(label.lastElementChild).toHaveClass('[overflow-wrap:anywhere]');
  expect(label.parentElement).toHaveClass('min-w-0', 'max-w-full');
  expect(label.parentElement).not.toHaveClass('shrink-0');
}

/** Opens the details of a row (calm pages WP-6: who opened it, the migration check in full, "Who worked on it"): the
 *  row's dialog in a list, the disclosure on the deep link. */
function details(row: HTMLElement) {
  const toggle = within(row).getByTestId('pulls.details.toggle');
  if (toggle.getAttribute('aria-expanded') !== 'true' && within(row).queryByRole('dialog') === null)
    fireEvent.click(toggle);
}

/** Opens the action menu of a row ("Check again", and "Unlink" apart). */
function menu(row: HTMLElement) {
  fireEvent.click(within(row).getByTestId('pulls.actions.more'));
}

/** Opens "Link a pull request" of the landing page (the one control that opens the form). */
async function linkForm() {
  fireEvent.click(await screen.findByTestId('pulls.link.open'));
  return screen.findByTestId('pulls.link');
}

/** The form of the card "Who worked on a pull request?" of the landing page. */
async function lookupForm() {
  return screen.findByTestId('pulls.involved.lookup');
}

/** The texts of the prompts sent to TASK. */
async function prompts(t: TaskWorld): Promise<string[]> {
  const key = wgKey(t);
  const sig = b64uDecode(t.me.identity.public().sig);
  return Promise.all(
    t.client.of(`POST /v1/tasks/${TASK}/prompts`).map(async (call) => {
      const event = (call.body as { event: never }).event;
      return (JSON.parse(fromUtf8(await openEvent(key, event, sig))) as { text: string }).text;
    }),
  );
}

/** The reads of the hub's state of pull requests (ADR-1316: the summary of the organization, then each row). */
const hubReads = (t: { client: { calls: readonly { target: string }[] } }): readonly unknown[] =>
  t.client.calls.filter((call) => call.target.endsWith('/pulls/summary'));

describe('registration', () => {
  it('adds the view, its navigation entry and the task tab', () => {
    // the landing page `/o/:org/pulls` is the organization's overview of the one entry (`../open-pulls/routes.tsx`)
    expect(routes.map((route) => route.path)).toEqual([
      '/o/:org/w/:wg/pulls',
      '/o/:org/pulls/all',
      '/o/:org/w/:wg/pulls/all',
      '/o/:org/pulls/people',
      '/o/:org/w/:wg/pulls/people',
      '/o/:org/pulls/obligations',
      '/o/:org/w/:wg/pulls/obligations',
      '/o/:org/w/:wg/pulls/release-keys',
    ]);
    expect(nav).toEqual([
      {
        id: 'pulls',
        order: 20,
        to: '/o/:org/pulls',
        labelKey: 'pullnav.nav',
        category: 'work',
        also: [
          '/o/:org/pulls/open',
          '/o/:org/pulls/repos',
          '/o/:org/pulls/repos/:owner/:name',
          '/o/:org/open-pulls',
          '/o/:org/open-pulls/all',
          '/o/:org/w/:wg/pulls',
          '/o/:org/pulls/all',
          '/o/:org/w/:wg/pulls/all',
          '/o/:org/pulls/people',
          '/o/:org/w/:wg/pulls/people',
          '/o/:org/pulls/obligations',
          '/o/:org/w/:wg/pulls/obligations',
          '/o/:org/w/:wg/pulls/release-keys',
        ],
      },
    ]);
    expect(tab).toMatchObject({ id: 'pulls', labelKey: 'pulls.tab', Component: PullsTab });
  });
});

describe('Pull requests screen', () => {
  it('waits for the user and the log and hides a workgroup the user cannot read', async () => {
    const t = await taskWorld();
    base(t, []);
    act(() => t.store.update('me', (me) => ({ ...me, userId: null })));
    mount(t, SCREEN, `/o/${t.org}/w/${t.wg}/pulls`);
    expect(screen.getByTestId('pulls.screen.loading')).toBeInTheDocument();
    cleanup();
    const s = await taskWorld();
    base(s, []);
    mount(s, SCREEN, `/o/other-org/w/${s.wg}/pulls`);
    expect(screen.getByTestId('pulls.screen.loading')).toBeInTheDocument();
    cleanup();
    const u = await taskWorld();
    base(u, []);
    mount(u, SCREEN, `/o/${u.org}/w/${await idOf('nowhere')}/pulls`);
    expect(screen.getByTestId('pulls.not-found')).toBeInTheDocument();
  });

  it('lists the links with state, conflict state, GitHub link and task, and fixes a conflict', async () => {
    const t = await taskWorld();
    const row = taskRow(t, { task_id: TASK }) as TaskRow;
    const other = taskRow(t, { task_id: OTHER, main_session_id: null }) as TaskRow;
    base(t, [row, other]);
    putEvents(t.store, t.wg, [title(t, TASK, 'Release notes', 1)]);
    const device = await sealedRow(t, { task: TASK, ref: A });
    const person = await sealedRow(t, { task: OTHER, ref: B, linkedBy: t.me.id });
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, (_body, target) =>
      target.includes('cursor=')
        ? { items: [{ ...person, tag: 'legacy-tag', sealed: null }], next_cursor: null }
        : { items: [device, person], next_cursor: 'c1' },
    );
    statuses(t, [
      [A, ready(A, { opened_by: 'acme-bot' })],
      [B, ready(B, { mergeable: true })],
    ]);
    mount(t, SCREEN, `/o/${t.org}/w/${t.wg}/pulls`);
    expect(await screen.findByTestId('pulls.screen')).toHaveAttribute('data-wg', t.wg);
    await waitFor(() => expect(screen.getAllByTestId('pulls.item')).toHaveLength(2));
    const first = item(A);
    expect(first).toHaveAttribute('data-state', 'open');
    expect(first).toHaveAttribute('data-conflict', 'conflict');
    expect(within(first).getByTestId('pulls.title')).toHaveTextContent('Title of 7');
    // the title it shows starts the name of the row's target (WCAG 2.5.3), then what it opens
    expect(within(first).getByTestId('pulls.details.toggle').getAttribute('aria-label')).toMatch(
      /^Title of 7 – Details of /,
    );
    // a 24 px target from `md` (WCAG 2.5.8), and the time a control above the row's hit area (C7)
    expect(within(first).getByTestId('pulls.details.toggle').className).toContain('md:min-h-6');
    expect(within(first).getByTestId('pulls.age.time.toggle').closest('.z-\\[1\\]')).not.toBeNull();
    // 12 px between the name and the title: the name's GitHub link reaches 12 px beyond its line for its 44 px target
    // (`-my-3`), a smaller gap lets it cover the title's target (axe `target-size`)
    const cell = within(first).getByTestId('pulls.details.toggle').parentElement!;
    expect(cell).toContainElement(within(first).getByTestId('pulls.name'));
    expect(cell.classList).toContain('gap-3');
    expect(cell.classList).not.toContain('gap-1');
    // which GitHub account opened it (ADR-113), in the row's details; a device of before names none
    expect(within(first).queryByTestId('pulls.opened-by')).toBeNull();
    details(first);
    details(item(B));
    expect(within(first).getByTestId('pulls.opened-by')).toHaveTextContent('Opened by the GitHub account acme-bot');
    expect(within(item(B)).queryByTestId('pulls.opened-by')).toBeNull();
    // the details are the row's one dialog (the prototype's `pullDialog`), opened by the row's title; the row keeps
    // only its cells, and "Close" ends the dialog
    expect(within(first).getByRole('dialog')).toContainElement(within(first).getByTestId('pulls.opened-by'));
    expect(within(first).getByTestId('pulls.details.toggle')).toHaveAttribute('aria-haspopup', 'dialog');
    fireEvent.click(within(item(B)).getByTestId('pulls.details.dismiss'));
    expect(within(item(B)).queryByRole('dialog')).toBeNull();
    expect(within(item(B)).queryByTestId('pulls.details.panel')).toBeNull();
    details(item(B));
    // the pull request's address is the link to GitHub, with its name
    expect(within(first).getByTestId('pulls.github')).toHaveAttribute('href', 'https://github.com/Org/App/pull/7');
    expect(within(first).getByTestId('pulls.github')).toHaveTextContent('Org/App#7');
    expect(within(first).getByTestId('pulls.github')).toHaveAccessibleName('Org/App#7 on GitHub');
    expect(within(first).getByTestId('pulls.task')).toHaveTextContent('Task: Release notes');
    // author, task and responsible person stand under the title at every width, a failed read's sentence in the cell of
    // the state, the auto-merge in the one of what happens next: the columns of every list of pull requests
    const who = within(first).getByTestId('pulls.cell.who');
    expect(who).toContainElement(within(first).getByTestId('pulls.task'));
    expect(who).toContainElement(within(first).getByTestId('pulls.person'));
    expect(within(who).getByTestId('pulls.author')).toHaveTextContent('by acme-bot');
    expect(who.className).not.toContain('hidden');
    expect(within(first).getByTestId('pulls.checks').parentElement).toContainElement(
      within(first).getByTestId('pulls.state'),
    );
    const head = screen.getAllByTestId('pulls.head')[0]!;
    expect([...head.children].map((cell) => cell.textContent)).toEqual([
      'Pull request',
      'State and what blocks it',
      'What happens next',
      'Opened',
      'Actions',
    ]);
    // the row stands on the same grid as its head
    expect(first.className).toContain(PULL_GRID_MENU);
    expect(head.className).toContain(PULL_GRID_MENU);
    // a device's link cannot be unlinked: the menu holds "Check again" only
    menu(first);
    expect(within(first).getByTestId('pulls.recheck')).toBeInTheDocument();
    expect(within(first).queryByTestId('pulls.unlink')).toBeNull();
    menu(first);
    const second = item(B);
    expect(within(second).getByTestId('pulls.conflict')).toHaveTextContent('No conflict');
    expect(within(second).queryByTestId('pulls.fix')).toBeNull();
    // the other task's title is not read: "loading" stays
    expect(within(second).getByTestId('pulls.task')).toHaveTextContent('Loading the task');
    // "Fix conflicts" is an item of the row's menu (the prototype's row menu)
    menu(first);
    fireEvent.click(within(first).getByTestId('pulls.fix'));
    expect(await within(first).findByTestId('pulls.fix.sent')).toBeInTheDocument();
    expect(await prompts(t)).toEqual([fixConflictsInstruction(A)]);
    // a failed send shows its error
    t.client.on(`POST /v1/tasks/${TASK}/prompts`, () => {
      throw new HubError('forbidden', 403);
    });
    menu(first);
    fireEvent.click(within(first).getByTestId('pulls.fix'));
    expect(await within(first).findByTestId('pulls.error')).toHaveAttribute('data-code', 'forbidden');
    // a hub without figures: the client counts nothing itself and says '–'; with a further page the way on is the full
    // list without a number
    expect(screen.getByTestId('pulls.summary.figure.open')).toHaveTextContent(/Open\s*–/);
    expect(screen.queryByTestId('pulls.summary.link.open')).toBeNull();
    expect(screen.queryByTestId('pulls.summary.show-all')).toBeNull();
    fireEvent.click(screen.getByTestId('pulls.summary.remainder'));
    expect(await screen.findByTestId('pulls.all')).toBeInTheDocument();
    // the next page, on the full list (once it read its first page again)
    await waitFor(() => {
      if (screen.queryByTestId('pulls.all.rows.older') !== null) readOn('pulls.all.rows');
      expect(screen.getAllByTestId('pulls.item')).toHaveLength(3);
    });
    expect(within(item(null)).getByTestId('pulls.unavailable')).toHaveAttribute('data-code', 'legacy');
    expect(within(item(null)).getByTestId('pulls.task')).toBeInTheDocument();
    expect(screen.queryByTestId('pulls.all.rows.older')).toBeNull();
    fireEvent.click(within(item(A)).getByTestId('pulls.task'));
    expect(await screen.findByTestId('task-page')).toBeInTheDocument();
  });

  it('checks again and unlinks a link a person made', async () => {
    const t = await taskWorld();
    base(t, [taskRow(t, { task_id: TASK }) as TaskRow]);
    const person = await sealedRow(t, { task: TASK, ref: B, linkedBy: t.me.id });
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => ({ items: [person], next_cursor: null }));
    statuses(t, [[B, ready(B, { state: 'closed', merged: true })]]);
    mount(t, SCREEN, `/o/${t.org}/w/${t.wg}/pulls`);
    const row = await screen.findByTestId('pulls.item');
    expect(row).toHaveAttribute('data-state', 'merged');
    expect(within(row).queryByTestId('pulls.conflict')).toBeNull();
    // the row's menu opts in to opening above where below it would be covered (`flipUp`)
    expect(within(row).getByTestId('pulls.actions')).toHaveAttribute('data-flips-up', 'true');
    // no device serves the workgroup: the read fails with its reason
    menu(row);
    fireEvent.click(within(row).getByTestId('pulls.recheck'));
    await waitFor(() => expect(screen.getByTestId('pulls.item')).toHaveAttribute('data-state', 'failed'));
    // in three words on the row; the reason in the row's "Details" (ADR-796 C6)
    expect(within(screen.getByTestId('pulls.item')).getByTestId('pulls.state')).toHaveTextContent(
      /^State not readable$/,
    );
    expect(within(screen.getByTestId('pulls.item')).queryByTestId('pulls.state.reason')).toBeNull();
    fireEvent.click(within(screen.getByTestId('pulls.item')).getByTestId('pulls.details.toggle'));
    expect(within(screen.getByTestId('pulls.item')).getByTestId('pulls.state.reason')).toHaveTextContent(
      'The state could not be read',
    );
    fireEvent.click(within(screen.getByTestId('pulls.item')).getByTestId('pulls.details.toggle'));
    const route = `DELETE /v1/workgroups/${t.wg}/pr-links/1/${person.tag}`;
    t.client.on(route, () => {
      throw new HubError('forbidden', 403);
    });
    // "Unlink" stands apart from the harmless action, in the danger tone (C13)
    menu(screen.getByTestId('pulls.item'));
    const unlink = within(screen.getByTestId('pulls.item')).getByTestId('pulls.unlink');
    expect(unlink).toHaveAttribute('data-destructive', 'true');
    expect(within(screen.getByTestId('pulls.actions.destructive')).getByTestId('pulls.unlink')).toBe(unlink);
    fireEvent.click(unlink);
    expect(await screen.findByTestId('pulls.error')).toHaveAttribute('data-code', 'forbidden');
    t.client.on(route, () => ({ deleted: true }));
    menu(screen.getByTestId('pulls.item'));
    fireEvent.click(within(screen.getByTestId('pulls.item')).getByTestId('pulls.unlink'));
    expect(await screen.findByTestId('pulls.empty')).toBeInTheDocument();
  });

  it('shows the load error with "Try again" and the workgroup levels', async () => {
    const t = await taskWorld();
    const one = await idOf('wg pulls one');
    await t.world.batch(t.ada, [{ type: 'wg_create', wg: one, epoch: 1 }]);
    setLog(t.store, t.org, t.world.log!);
    addKeys(t.store, t.org, t.world.held.get(t.me.id)!);
    base(t, []);
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => {
      throw new HubError('unavailable', 503);
    });
    t.client.on(`GET /v1/workgroups/${one}/pr-links`, () => ({ items: [], next_cursor: null }));
    const { router } = mount(t, SCREEN, `/o/${t.org}/w/${t.wg}/pulls`);
    expect(await screen.findByTestId('pulls.error.list')).toHaveAttribute('data-code', 'unavailable');
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => ({ items: [], next_cursor: null }));
    fireEvent.click(screen.getByTestId('pulls.reload'));
    expect(await screen.findByTestId('pulls.empty')).toHaveTextContent('No open pull request is linked');
    act(() => names(t as never, {}, { [t.wg]: 'Main' }));
    const levels = screen.getAllByTestId('pulls.level');
    expect(levels.map((node) => node.dataset.wg)).toEqual([t.wg, one]);
    expect(levels[0]).toHaveAttribute('aria-current', 'page');
    expect(levels[0]).toHaveTextContent('Main');
    // the workgroup is named by its tab, the heading is the page's
    expect(screen.getByTestId('pulls.title')).toHaveTextContent(/^Pull Requests$/);
    expect(levels[1]).toHaveTextContent('Unnamed workgroup');
    fireEvent.click(levels[1]!);
    await waitFor(() => expect(router.state.location.pathname).toBe(`/o/${t.org}/w/${one}/pulls`));
    expect(await screen.findByTestId('pulls.screen')).toHaveAttribute('data-wg', one);
  });

  it('leads from the filter card to the full list with the chosen state, order or search', async () => {
    const t = await taskWorld();
    base(t, []);
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => ({ items: [], next_cursor: null }));
    const { router } = mount(t, SCREEN, `/o/${t.org}/w/${t.wg}/pulls`);
    const all = `/o/${t.org}/w/${t.wg}/pulls/all`;
    expect(await screen.findByRole('search', { name: 'Filters' })).toBeInTheDocument();
    fireEvent.change(screen.getByTestId('pulls.filter.state'), { target: { value: 'conflict' } });
    await waitFor(() => expect(router.state.location.pathname).toBe(all));
    expect(router.state.location.search).toBe('?state=conflict');
    await act(() => router.navigate(`/o/${t.org}/w/${t.wg}/pulls`));
    fireEvent.change(await screen.findByTestId('pulls.filter.sort'), { target: { value: 'oldest' } });
    await waitFor(() => expect(router.state.location.search).toBe('?sort=oldest'));
    await act(() => router.navigate(`/o/${t.org}/w/${t.wg}/pulls`));
    fireEvent.change(await screen.findByTestId('pulls.filter.search'), { target: { value: 'Org/App#7' } });
    fireEvent.submit(screen.getByTestId('pulls.filter.search').closest('form')!);
    await waitFor(() => expect(router.state.location.pathname).toBe(all));
    expect(router.state.location.hash).toBe('#q=Org%2FApp%237');
    // "All" is no filter: it opens nothing; a search without words opens the full list as it is
    await act(() => router.navigate(`/o/${t.org}/w/${t.wg}/pulls`));
    fireEvent(await screen.findByTestId('pulls.filter.state'), new Event('change', { bubbles: true }));
    expect(router.state.location.pathname).toBe(`/o/${t.org}/w/${t.wg}/pulls`);
    fireEvent.change(screen.getByTestId('pulls.filter.search'), { target: { value: '  ' } });
    fireEvent.submit(screen.getByTestId('pulls.filter.search').closest('form')!);
    await waitFor(() => expect(router.state.location.pathname).toBe(all));
    expect(router.state.location.search).toBe('');
    expect(router.state.location.hash).toBe('');
  });

  it('shows a reader the rows without controls', async () => {
    const t = await taskWorld({ member: true });
    const one = await idOf('wg pulls read');
    await t.world.batch(t.ada, [{ type: 'wg_create', wg: one, epoch: 1 }]);
    await t.world.batch(t.ada, [{ type: 'grant', subject: t.me.id, wg: one, access: 'read' }]);
    setLog(t.store, t.org, t.world.log!);
    addKeys(t.store, t.org, t.world.held.get(t.me.id)!);
    base(t, []);
    const link = await sealedRow(t, { task: TASK, ref: A, linkedBy: t.ada.id, wg: one });
    t.client.on(`GET /v1/workgroups/${one}/pr-links`, () => ({ items: [link], next_cursor: null }));
    t.client.on(`GET /v1/scopes/${one}/events`, () => ({ events: [], next_after: null, head: 0 }));
    setStatuses(t.store, one, [[pullKey(A), ready(A)]]);
    mount(t, SCREEN, `/o/${t.org}/w/${one}/pulls`);
    const row = await screen.findByTestId('pulls.item');
    expect(row).toHaveAttribute('data-conflict', 'conflict');
    expect(within(row).queryByTestId('pulls.fix')).toBeNull();
    // a reader may read again, never unlink
    menu(row);
    expect(within(row).getByTestId('pulls.recheck')).toBeInTheDocument();
    expect(within(row).queryByTestId('pulls.unlink')).toBeNull();
    expect(screen.queryByTestId('pulls.link.open')).toBeNull();
    expect(screen.queryByTestId('pulls.link')).toBeNull();
    // and the settings of the row's auto-merge are not offered
    details(row);
    expect(within(row).queryByTestId('pulls.auto-merge.settings')).toBeNull();
  });
});

describe('row variants', () => {
  async function rows(entries: [PullRef, PullStatus | null][], extra?: (t: TaskWorld) => void) {
    const t = await taskWorld();
    base(t, [taskRow(t, { task_id: TASK, title_event_id: 'tev' }) as TaskRow]);
    putEvents(t.store, t.wg, [
      {
        ...title(t, TASK, 'x', 1),
        status: 'unverifiable',
        code: 'signature_invalid',
        event: { header: { id: 'tev' } },
      },
    ]);
    const items = await Promise.all(entries.map(([ref]) => sealedRow(t, { task: TASK, ref })));
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => ({ items, next_cursor: null }));
    statuses(
      t,
      entries.filter((entry): entry is [PullRef, PullStatus] => entry[1] !== null),
    );
    extra?.(t);
    mount(t, SCREEN, `/o/${t.org}/w/${t.wg}/pulls`);
    await waitFor(() => expect(screen.getAllByTestId('pulls.item')).toHaveLength(entries.length));
    return t;
  }

  it('says at once what will not run for a pull request whose branch is in a fork', async () => {
    const t = await taskWorld();
    base(t, [taskRow(t, { task_id: TASK }) as TaskRow]);
    const open = { state: 'open', state_reason: null };
    const items = [
      { ...(await sealedRow(t, { task: TASK, ref: A })), ...open, fork: true },
      { ...(await sealedRow(t, { task: TASK, ref: B })), ...open },
    ];
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => ({ items, next_cursor: null }));
    mount(t, SCREEN, `/o/${t.org}/w/${t.wg}/pulls`);
    await waitFor(() => expect(screen.getAllByTestId('pulls.item')).toHaveLength(2));
    // the hub's stored word, before any read of the pull request itself
    const note = within(item(A)).getByTestId('pulls.fork-checks');
    expect(note).toHaveTextContent('the hub starts no light checks for it');
    expect(note).toHaveTextContent('Create the branch in the repository itself');
    expect(within(item(B)).queryByTestId('pulls.fork-checks')).toBeNull();
  });

  it('shows forks, drafts, closed and unreadable pull requests', async () => {
    const refs = [1, 2, 3, 4, 5].map((number) => ({ repo: 'o/r', number }));
    await rows([
      [refs[0]!, ready(refs[0]!, { head_repo: 'someone/r' })],
      [refs[1]!, ready(refs[1]!, { draft: true, mergeable_state: 'draft' })],
      [refs[2]!, ready(refs[2]!, { state: 'closed' })],
      [refs[3]!, { status: 'failed', code: 'not_kept' }],
      [refs[4]!, { status: 'checking' }],
    ]);
    const fork = item(refs[0]!);
    expect(within(fork).getByTestId('pulls.fork')).toBeInTheDocument();
    // the fork's row menu holds no "Fix conflicts"
    menu(fork);
    expect(within(fork).getByTestId('pulls.recheck')).toBeInTheDocument();
    expect(within(fork).queryByTestId('pulls.fix')).toBeNull();
    menu(fork);
    expect(within(fork).getByTestId('pulls.task')).toHaveTextContent('Title cannot be verified (signature_invalid)');
    expect(item(refs[1]!)).toHaveAttribute('data-state', 'draft');
    menu(item(refs[1]!));
    expect(within(item(refs[1]!)).getByTestId('pulls.fix')).toBeInTheDocument();
    menu(item(refs[1]!));
    expect(item(refs[2]!)).toHaveAttribute('data-state', 'closed');
    expect(item(refs[3]!)).toHaveAttribute('data-state', 'failed');
    expect(within(item(refs[3]!)).queryByTestId('pulls.github')).toBeNull();
    expect(item(refs[4]!)).toHaveAttribute('data-state', 'checking');
    // while a read runs nothing is offered: no "Check again", no menu at all (a device's link is never unlinked)
    expect(within(item(refs[4]!)).queryByTestId('pulls.recheck')).toBeNull();
    expect(within(item(refs[4]!)).queryByTestId('pulls.actions')).toBeNull();
  });

  it('shows a link the hub knows as merged or closed without a device read, and reads it on "Check again"', async () => {
    const t = await taskWorld();
    base(t, [taskRow(t, { task_id: TASK }) as TaskRow]);
    const items = [
      await sealedRow(t, { task: TASK, ref: A, outcome: 'merged' }),
      await sealedRow(t, { task: TASK, ref: B, outcome: 'closed' }),
    ];
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => ({ items, next_cursor: null }));
    mount(t, SCREEN, `/o/${t.org}/w/${t.wg}/pulls`);
    await waitFor(() => expect(screen.getAllByTestId('pulls.item')).toHaveLength(2));
    const merged = item(A);
    expect(merged).toHaveAttribute('data-state', 'merged');
    expect(within(merged).getByTestId('pulls.state')).toHaveAttribute('data-at', ENDED_AT);
    expect(within(merged).getByTestId('pulls.state')).toHaveTextContent('Merged');
    expect(within(merged).getByTestId('pulls.github')).toHaveAttribute('href', 'https://github.com/Org/App/pull/7');
    expect(item(B)).toHaveAttribute('data-state', 'closed');
    expect(hubReads(t)).toHaveLength(0);
    menu(merged);
    fireEvent.click(within(merged).getByTestId('pulls.recheck'));
    // the hub's row is read; its failed read does not hide the outcome of the link
    await waitFor(() => expect(hubReads(t).length).toBeGreaterThan(0));
    await waitFor(() => expect(item(A)).toHaveAttribute('data-state', 'merged'));
    expect(within(item(A)).getByTestId('pulls.state')).toHaveAttribute('data-at', ENDED_AT);
  });

  it('shows the state the platform keeps at once and lets a device read replace it when it arrives', async () => {
    // PR-LIST-OPEN: the row never waits for a device - the kept state (`watch`) shows at once; only a state the hub does
    // not call current, a missing one and a kept conflict are read through a device, in the background
    const t = await taskWorld();
    base(t, [taskRow(t, { task_id: TASK }) as TaskRow]);
    const C: PullRef = { repo: 'Org/Cli', number: 9 };
    const D: PullRef = { repo: 'Org/Doc', number: 10 };
    const watch = (value: string, current: boolean) => ({
      state: value,
      checked_at: ENDED_AT,
      conflict_since: null,
      told_at: null,
      current,
    });
    const items = [
      { ...(await sealedRow(t, { task: TASK, ref: A })), watch: watch('clean', true) },
      { ...(await sealedRow(t, { task: TASK, ref: B })), watch: watch('clean', false) },
      { ...(await sealedRow(t, { task: TASK, ref: C })), watch: watch('conflict', true) },
      { ...(await sealedRow(t, { task: TASK, ref: D })), watch: null },
    ];
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => ({ items, next_cursor: null }));
    mount(t, SCREEN, `/o/${t.org}/w/${t.wg}/pulls`);
    await waitFor(() => expect(screen.getAllByTestId('pulls.item')).toHaveLength(4));
    const shown = (ref: PullRef) => [item(ref).dataset.state, item(ref).dataset.conflict, item(ref).dataset.source];
    const marked = (ref: PullRef, id: string) => within(item(ref)).queryByTestId(id) !== null;
    expect(shown(A)).toEqual(['open', 'clean', 'platform']);
    expect(shown(B)).toEqual(['open', 'clean', 'platform']);
    expect(shown(C)).toEqual(['open', 'conflict', 'platform']);
    expect(within(item(A)).getByTestId('pulls.github')).toHaveAttribute('href', 'https://github.com/Org/App/pull/7');
    expect([marked(A, 'pulls.kept-updating'), marked(A, 'pulls.kept-failed')]).toEqual([false, false]);
    // the current clean state is not read again; the others are queued for one device request
    const pulls = () => t.store.getState().pulls;
    expect(pullStatus(pulls(), t.wg, pullKey(A))).toBeNull();
    for (const ref of [B, C, D]) expect(pullStatus(pulls(), t.wg, pullKey(ref))).not.toBeNull();
    // a state the hub does not call current says it is being read; a read that fails (no device here) leaves it
    expect(marked(B, 'pulls.kept-updating') || marked(B, 'pulls.kept-failed')).toBe(true);
    await waitFor(() => expect(marked(B, 'pulls.kept-failed')).toBe(true));
    expect(shown(B)).toEqual(['open', 'clean', 'platform']);
    expect(marked(C, 'pulls.kept-updating')).toBe(false);
    // a device without GitHub: the kept state stays, with "Connect GitHub"
    act(() => statuses(t, [[B, { status: 'failed', code: 'github_not_connected' }]]));
    await waitFor(() => expect(marked(B, 'pulls.connect')).toBe(true));
    const failed = within(item(B)).getByTestId('pulls.kept-failed');
    expect(failed).toHaveAttribute('data-code', 'github_not_connected');
    // only the newest details are missing: the row never says beside a known state that the state could not be read,
    // and the sentence breaks inside its own cell
    expect(failed).toHaveTextContent(/^The newest details could not be read: /);
    expect(failed).toHaveClass('min-w-0', '[overflow-wrap:anywhere]');
    expect(shown(B)).toEqual(['open', 'clean', 'platform']);
    // the read of the hub's row replaces the kept state in the row, live
    act(() => statuses(t, [[B, ready(B, { mergeable: false })]]));
    await waitFor(() => expect(shown(B)).toEqual(['open', 'conflict', 'hub']));
    expect(shown(A)).toEqual(['open', 'clean', 'platform']);
  });

  it('takes the pr_watch frame of a closed task’s link with the cause of the hub’s failed read', async () => {
    // ADR-1316 D-2, Review 1 of 55cfb275: the hub frames the cause of a failed read of a closed task's named pull
    // request (`untold` reason `reader` with `read`) as it appears, changes and goes away; the open page takes it live
    const t = await taskWorld();
    base(t, [taskRow(t, { task_id: TASK, state: 'closed' }) as TaskRow]);
    const row = await sealedRow(t, { task: TASK, ref: A });
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => ({ items: [row], next_cursor: null }));
    mount(t, SCREEN, `/o/${t.org}/w/${t.wg}/pulls`);
    await waitFor(() => expect(item(A)).toBeInTheDocument());
    const id = `${t.wg} ${row.epoch} ${row.tag}`;
    const link = () => t.store.getState().pulls.links[id];
    const frame = { wg_id: t.wg, epoch: row.epoch, tag: row.tag, watch: null };
    for (const code of ['failed', 'rate_limited']) {
      const read = { source: 'hub', code, at: ENDED_AT, ...(code === 'rate_limited' ? { reset_at: ENDED_AT } : {}) };
      const untold = { since: ENDED_AT, basis: 'linked', reason: 'reader', read };
      act(() => void applyFrame(t.store, 'pr_watch', { ...frame, untold }, 0));
      expect(link()?.untold).toMatchObject({ reason: 'reader', read: { source: 'hub', code } });
    }
    act(() => void applyFrame(t.store, 'pr_watch', { ...frame, untold: null }, 0)); // a read answered
    expect(link()?.untold).toBeUndefined();
  });

  it('updates a row live when the hub sends the new kept state of its link (pr_watch)', async () => {
    const t = await taskWorld();
    base(t, [taskRow(t, { task_id: TASK }) as TaskRow]);
    const row = await sealedRow(t, { task: TASK, ref: A });
    const kept = { state: 'clean', checked_at: ENDED_AT, conflict_since: null, told_at: null, current: true };
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => ({ items: [{ ...row, watch: kept }], next_cursor: null }));
    mount(t, SCREEN, `/o/${t.org}/w/${t.wg}/pulls`);
    await waitFor(() => expect(item(A)).toHaveAttribute('data-conflict', 'clean'));
    const reads = hubReads(t).length;
    // the device's watch report found a conflict: the hub's frame reaches the open page through the live channel
    const watch = { ...kept, state: 'conflict', conflict_since: ENDED_AT };
    act(() => {
      applyFrame(t.store, 'pr_watch', { wg_id: t.wg, epoch: row.epoch, tag: row.tag, watch }, 0);
    });
    await waitFor(() => expect(item(A)).toHaveAttribute('data-conflict', 'conflict'));
    expect(item(A)).toHaveAttribute('data-source', 'platform');
    // a state the hub no longer calls current says that it is being read
    act(() => {
      applyFrame(
        t.store,
        'pr_watch',
        { wg_id: t.wg, epoch: row.epoch, tag: row.tag, watch: { ...watch, current: false } },
        0,
      );
    });
    expect(reads).toBe(0); // the page loaded without asking a device
    // a state the hub no longer calls current is read again in the background; the kept state stays meanwhile
    await waitFor(() => expect(hubReads(t).length).toBeGreaterThan(0));
    expect(item(A)).toHaveAttribute('data-conflict', 'conflict');
  });

  it('lets a newer kept state from the live channel win over an older device answer', async () => {
    const t = await taskWorld();
    base(t, [taskRow(t, { task_id: TASK }) as TaskRow]);
    const row = await sealedRow(t, { task: TASK, ref: A });
    const kept = { state: 'clean', checked_at: ENDED_AT, conflict_since: null, told_at: null, current: true };
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => ({ items: [{ ...row, watch: kept }], next_cursor: null }));
    mount(t, SCREEN, `/o/${t.org}/w/${t.wg}/pulls`);
    await waitFor(() => expect(item(A)).toHaveAttribute('data-source', 'platform'));
    // a device answered: a conflict
    act(() => statuses(t, [[A, ready(A, { mergeable: false })]]));
    await waitFor(() => expect(item(A)).toHaveAttribute('data-source', 'hub'));
    expect(item(A)).toHaveAttribute('data-conflict', 'conflict');
    const frame = (watch: Record<string, unknown>) =>
      act(() => {
        applyFrame(t.store, 'pr_watch', { wg_id: t.wg, epoch: row.epoch, tag: row.tag, watch }, 0);
      });
    // the same kept state again changes nothing: the device's answer is newer
    frame(kept);
    expect(item(A)).toHaveAttribute('data-source', 'hub');
    // the conflict was solved and the platform's newer read says clean: the row shows it, without a device read
    frame({ ...kept, checked_at: '2026-12-05T09:00:00.000Z' });
    await waitFor(() => expect(item(A)).toHaveAttribute('data-source', 'platform'));
    expect(item(A)).toHaveAttribute('data-conflict', 'clean');
    expect(hubReads(t)).toHaveLength(0);
    // the device's state stays as the last checked one (the fix feedback reads its head branch)
    const status = pullStatus(t.store.getState().pulls, t.wg, pullKey(A));
    expect(status).toMatchObject({ status: 'ready', superseded: true, state: { head_ref: 'feature' } });
    // a newer kept state the hub does not call current is read again in the background, as an unread row is
    frame({ ...kept, state: 'merged', checked_at: '2026-12-05T10:00:00.000Z', current: false });
    await waitFor(() => expect(hubReads(t).length).toBeGreaterThan(0));
    expect(item(A)).toHaveAttribute('data-state', 'merged');
  });

  it('lets a newer kept state from a reloaded list win over an older device answer', async () => {
    const t = await taskWorld();
    base(t, [taskRow(t, { task_id: TASK }) as TaskRow]);
    const row = await sealedRow(t, { task: TASK, ref: A });
    const kept = { state: 'conflict', checked_at: ENDED_AT, conflict_since: ENDED_AT, told_at: null, current: true };
    let watch: Record<string, unknown> = kept;
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => ({ items: [{ ...row, watch }], next_cursor: null }));
    // the device answered for the kept conflict before the page was opened again
    statuses(t, [[A, ready(A, { mergeable: false })]]);
    mount(t, SCREEN, `/o/${t.org}/w/${t.wg}/pulls`);
    await waitFor(() => expect(item(A)).toHaveAttribute('data-source', 'hub'));
    // the list again with the same kept state: the device's answer stays
    cleanup();
    mount(t, SCREEN, `/o/${t.org}/w/${t.wg}/pulls`);
    await waitFor(() => expect(item(A)).toHaveAttribute('data-source', 'hub'));
    // the list again with a newer kept state: merged in the meantime
    watch = { ...kept, state: 'merged', checked_at: '2026-12-05T09:00:00.000Z' };
    cleanup();
    mount(t, SCREEN, `/o/${t.org}/w/${t.wg}/pulls`);
    await waitFor(() => expect(item(A)).toHaveAttribute('data-source', 'platform'));
    expect(item(A)).toHaveAttribute('data-state', 'merged');
    expect(hubReads(t)).toHaveLength(0);
  });

  it('shows the migration check: the commit status agent/migrations of the head (HOT-54, ADR-1316)', async () => {
    const refs = [1, 2, 3, 4].map((number) => ({ repo: 'o/r', number }));
    await rows([
      [refs[0]!, ready(refs[0]!, { migrations: 'failed' })],
      [refs[1]!, ready(refs[1]!, { migrations: 'passed' })],
      [refs[2]!, ready(refs[2]!, { migrations: 'pending' })],
      [refs[3]!, ready(refs[3]!)],
    ]);
    // the check in one sentence on the row (calm pages WP-6)
    const summary = within(item(refs[0]!)).getByTestId('pulls.migrations.summary');
    expect(summary).toHaveAttribute('data-status', 'failed');
    expect(summary).toHaveTextContent('Not mergeable: the migration check agent/migrations fails');
    // a sentence wider than its cell at every width: it wraps inside it
    wraps(within(summary).getByTestId('pulls.migrations.state'));
    expect(within(item(refs[1]!)).getByTestId('pulls.migrations.summary')).toHaveTextContent('Migration check passed');
    expect(within(item(refs[2]!)).getByTestId('pulls.migrations.summary')).toHaveTextContent('Migration check running');
    expect(within(item(refs[3]!)).queryByTestId('pulls.migrations.summary')).toBeNull();
  });

  it.each([
    ['not_kept', 'The hub keeps no state for this repository: it is no core repository'],
    ['not_open', 'The hub lists no open pull request with this number in this repository.'],
    ['no_row', 'The hub keeps this repository but holds no pull request of this number yet.'],
    ['no_row_throttled', "The hub holds no pull request of this number yet: GitHub's budget of its reader is used up"],
    ['no_row_not_configured', 'The hub holds no pull request of this number: it has no GitHub App to read with'],
    ['read_not_installed', "The hub's GitHub App is not installed on this repository"],
    ['read_forbidden', "GitHub refuses the hub's GitHub App this repository"],
    ['read_alias_unmapped', "The hub cannot map this repository's alias to a repository on GitHub"],
    ['response_invalid', 'The hub answered the state of this pull request in another form.'],
  ])("says in the hub's words why it cannot show the state: %s (ADR-1316)", async (code, words) => {
    await rows([[A, { status: 'failed', code }]]);
    // the row says it in three words, its "Details" in the hub's words
    expect(within(item(A)).getByTestId('pulls.state')).toHaveTextContent(/^State not readable$/);
    fireEvent.click(within(item(A)).getByTestId('pulls.details.toggle'));
    expect(within(item(A)).getByTestId('pulls.state.reason')).toHaveTextContent(words);
    expect(within(item(A)).getByTestId('pulls.state.reason')).toHaveAttribute('data-code', code);
  });

  it("names the hub's reader when it is not ok: the row is its last read (REVIEW.md E-88, ADR-1316)", async () => {
    const refs = [1, 2, 3, 4, 5].map((number) => ({ repo: 'o/r', number }));
    const until = Date.parse('2026-11-24T15:30:00Z');
    await rows([
      [refs[0]!, ready(refs[0]!, { reader: { state: 'throttled', reset_at: '2026-11-24T15:30:00Z' } })],
      [refs[1]!, ready(refs[1]!, { reader: { state: 'throttled', reset_at: null } })],
      [refs[2]!, ready(refs[2]!, { reader: { state: 'not_configured' } })],
      [refs[3]!, ready(refs[3]!)],
      [refs[4]!, ready(refs[4]!, { reader: { state: 'failing' } })],
    ]);
    const line = (ref: PullRef) => within(item(ref)).getByTestId('pulls.reader');
    expect(line(refs[0]!)).toHaveAttribute('data-reader', 'throttled');
    const time = formatClock(until, { locale: 'en', timeZone: localTimeZone(), now: Date.now() });
    expect(line(refs[0]!)).toHaveTextContent(
      `GitHub's budget of the hub's reader is used up until ${time}: this is the hub's last read.`,
    );
    expect(line(refs[1]!)).toHaveTextContent(
      "GitHub's budget of the hub's reader is used up: this is the hub's last read.",
    );
    expect(line(refs[2]!)).toHaveAttribute('data-reader', 'not_configured');
    expect(line(refs[2]!)).toHaveTextContent("The hub has no GitHub App to read with: this is the hub's last read.");
    expect(within(item(refs[3]!)).queryByTestId('pulls.reader')).toBeNull();
    // the states route's reader of a repository outside the core ones (ADR-4518)
    expect(line(refs[4]!)).toHaveAttribute('data-reader', 'failing');
    expect(line(refs[4]!)).toHaveTextContent(
      "The hub's newest read of this repository failed: this is the read before it, and the hub tries again by itself.",
    );
    // the row's state is the hub's, never a device's
    expect(item(refs[3]!)).toHaveAttribute('data-source', 'hub');
  });

  it("has German words for the hub's reader (ADR-1316)", () => {
    const german = pullsDe as Record<string, string>;
    const english = pullsEn as Record<string, string>;
    for (const key of ['reader.throttled', 'reader.throttled_until', 'reader.not_configured', 'reader.failing']) {
      expect(german[key], key).toMatch(/Hub/);
      expect(german[key]).not.toBe(english[key]);
    }
    expect(german['reader.throttled_until']).toContain('{time}');
  });

  it("has German words for every failure of the hub's state (ADR-1316)", () => {
    const german = pullsDe as Record<string, string>;
    const english = pullsEn as Record<string, string>;
    for (const code of HUB_CODES) {
      expect(german[`hub.${code}`], code).toMatch(/Hub/);
      expect(german[`hub.${code}`]).not.toBe(english[`hub.${code}`]);
    }
  });

  it('offers "Connect GitHub" when the device has no usable GitHub account', async () => {
    await rows([[A, { status: 'failed', code: 'github_not_connected' }]]);
    const row = item(A);
    expect(within(row).getByTestId('pulls.state')).toHaveTextContent(/^State not readable$/);
    // "Connect GitHub" stays in sight in the row; the reason in its "Details"
    expect(within(row).getByTestId('pulls.connect')).toBeInTheDocument();
    fireEvent.click(within(row).getByTestId('pulls.details.toggle'));
    expect(within(row).getByTestId('pulls.state.reason')).toHaveTextContent(
      'No GitHub account you may use is connected.',
    );
    expect(await within(row).findByTestId('github.connect')).toBeInTheDocument();
  });

  it('says "Conflicts fixed, branch updated" with the merge commit and reads the state again', async () => {
    const merge = 'c'.repeat(40);
    const op = (id: string, type: string, params: object, result: object, seq: number): EventEntry[] =>
      (['operation.params', 'operation.result'] as const).map((kind, index) => ({
        org: 'org',
        scopeId: 'wg',
        scopeSeq: seq + index,
        receivedAt: null,
        event: {},
        status: 'verified',
        code: null,
        header: { id: `${id}-${index}`, kind, ref: id, task: TASK, author: DEVICE, ts: '2026-11-24T12:10:00.000Z' },
        body: index === 0 ? { operation_id: id, type, params } : { operation_id: id, status: 'succeeded', result },
      }));
    const t = await rows([[A, ready(A)]], (w) =>
      putEvents(w.store, w.wg, [
        ...op('c1', 'github.commit', { repo: A.repo, merge: true }, { commit_sha: merge }, 10),
        ...op('p1', 'github.push', { repo: A.repo }, { branch: 'feature', sha: merge }, 20),
      ]),
    );
    // the fresh read (the hub keeps no row here: it fails with its reason); the feedback stays
    await waitFor(() => expect(item(A)).toHaveAttribute('data-state', 'failed'));
    expect(within(item(A)).getByTestId('pulls.fixed')).toHaveTextContent('merge commit ccccccc');
    expect(hubReads(t).length).toBeGreaterThan(0);
  });

  it("shows the task's review verdict and marks it when the head has moved on", async () => {
    const verdict = (id: string, number: number, outcome: string, head: string, seq: number): EventEntry[] => {
      const ts = `2026-11-24T12:${seq}:00.000Z`;
      const params = { repo: 'org/app', number, head_sha: head, outcome };
      return (['operation.params', 'operation.result'] as const).map((kind, index) => ({
        org: 'org',
        scopeId: 'wg',
        scopeSeq: seq + index,
        receivedAt: null,
        event: {},
        status: 'verified',
        code: null,
        header: { id: `${id}-${index}`, kind, ref: id, task: TASK, author: DEVICE, ts },
        body:
          index === 0
            ? { operation_id: id, type: 'review.verdict', params }
            : { operation_id: id, status: 'succeeded', result: { verdict_id: id, ...params, profile: 'review' } },
      }));
    };
    await rows([[A, ready(A)]], (w) =>
      putEvents(w.store, w.wg, [
        ...verdict('v1', 7, 'rejected', 'b'.repeat(40), 10),
        ...verdict('v2', 7, 'passed', SHA, 20),
      ]),
    );
    const line = await within(item(A)).findByTestId('pulls.verdict');
    expect(line).toHaveAttribute('data-outcome', 'passed');
    expect(line).toHaveAttribute('data-applies', 'yes');
    expect(line).toHaveTextContent('Review passed on aaaaaaa.');
    expect(within(line).getByTestId('pulls.verdict.state')).toHaveAttribute('data-tone', 'good');
    cleanup();
    // a rejection of the current head is red
    await rows([[A, ready(A)]], (w) => putEvents(w.store, w.wg, verdict('v5', 7, 'rejected', SHA, 10)));
    const rejected = await within(item(A)).findByTestId('pulls.verdict');
    expect(rejected).toHaveAttribute('data-applies', 'yes');
    expect(within(rejected).getByTestId('pulls.verdict.state')).toHaveAttribute('data-tone', 'bad');
    wraps(within(rejected).getByTestId('pulls.verdict.state'));
    cleanup();
    await rows([[A, ready(A)]], (w) => putEvents(w.store, w.wg, verdict('v3', 7, 'rejected', 'b'.repeat(40), 10)));
    const old = await within(item(A)).findByTestId('pulls.verdict');
    expect(old).toHaveAttribute('data-applies', 'no');
    expect(old).toHaveTextContent('Review rejected on bbbbbbb.');
    expect(old).toHaveTextContent('the verdict does not cover them');
    // a verdict of an older head is neither green nor red: it says nothing about the head now
    expect(within(old).getByTestId('pulls.verdict.state')).toHaveAttribute('data-tone', 'neutral');
    cleanup();
    // no state read yet: the head GitHub reports is unknown, so the verdict is shown without saying whether it applies
    await rows([[A, null]], (w) => putEvents(w.store, w.wg, verdict('v4', 7, 'passed', SHA, 20)));
    const unknown = await within(item(A)).findByTestId('pulls.verdict');
    expect(unknown).toHaveAttribute('data-applies', '');
    expect(unknown).toHaveTextContent('Review passed on aaaaaaa.');
    expect(unknown).not.toHaveTextContent('the verdict does not cover them');
  });
});

describe('lazy reads', () => {
  it('reads a state once the row is shown and keeps going when pulls fail', async () => {
    const t = await taskWorld();
    base(t, [taskRow(t, { task_id: TASK }) as TaskRow]);
    t.client.routes.delete(`GET /v1/scopes/${t.wg}/events`);
    const items = [
      await sealedRow(t, { task: TASK, ref: A }),
      await sealedRow(t, { task: TASK, ref: B }),
      { ...(await sealedRow(t, { task: OTHER, ref: { repo: 'o/z', number: 3 } })), task_id: TASK },
    ];
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => ({ items, next_cursor: null }));
    statuses(t, [[B, ready(B)]]);
    mount(t, SCREEN, `/o/${t.org}/w/${t.wg}/pulls`);
    await waitFor(() => expect(screen.getAllByTestId('pulls.item')).toHaveLength(3));
    // no device serves the workgroup: the lazy read of A fails with its reason
    await waitFor(() => expect(item(A)).toHaveAttribute('data-state', 'failed'));
    expect(item(B)).toHaveAttribute('data-conflict', 'conflict');
    expect(within(item(null)).getByTestId('pulls.unavailable')).toHaveTextContent('cannot be verified');
    expect(within(item(B)).getByTestId('pulls.task')).toHaveTextContent('Loading the task');
  });
});

describe('a list the page cannot name yet', () => {
  /** The list of `query` with its two ways to read. */
  function Listed({ t, query }: { readonly t: TaskWorld; readonly query: LinkQuery | null }) {
    const { items, more, reload } = useLinkQuery(t.org, t.wg, query);
    return (
      <>
        <p data-testid="listed">{items.length}</p>
        <button type="button" onClick={more} data-testid="listed.more" />
        <button type="button" onClick={reload} data-testid="listed.reload" />
      </>
    );
  }

  it('reads nothing, also when it is asked to, and reads once the page names it', async () => {
    const t = await taskWorld();
    base(t, []);
    const link = await sealedRow(t, { task: TASK, ref: A });
    const route = `GET /v1/workgroups/${t.wg}/pr-links`;
    t.client.on(route, () => ({ items: [link], next_cursor: null }));
    const { router } = mount(
      t,
      [
        { path: '/unnamed', element: <Listed t={t} query={null} /> },
        { path: '/named', element: <Listed t={t} query={{ limit: 10 }} /> },
      ],
      '/unnamed',
    );
    for (const way of ['listed.more', 'listed.reload']) fireEvent.click(screen.getByTestId(way));
    expect(screen.getByTestId('listed')).toHaveTextContent('0');
    await act(() => router.navigate('/named'));
    await waitFor(() => expect(screen.getByTestId('listed')).toHaveTextContent('1'));
    // the one read is that of the named list
    expect(t.client.of(route).map((call) => new URL(call.target, 'https://hub.example').search)).toEqual([
      '?state=open&limit=10&total=true',
    ]);
  });
});

describe('paste a pull-request address', () => {
  async function form() {
    const t = await taskWorld();
    const row = taskRow(t, { task_id: TASK }) as TaskRow;
    base(t, [row]);
    putEvents(t.store, t.wg, [title(t, TASK, 'Release notes', 1)]);
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => ({ items: [], next_cursor: null }));
    mount(t, SCREEN, `/o/${t.org}/w/${t.wg}/pulls`);
    await screen.findByTestId('pulls.empty');
    // the form is one control on the page and opens in a dialog
    expect(screen.queryByTestId('pulls.link')).toBeNull();
    expect(screen.getByTestId('pulls.link.open')).toHaveAttribute('aria-haspopup', 'dialog');
    await linkForm();
    expect(screen.getByTestId('pulls.link.sheet')).toHaveAccessibleName('Link a pull request');
    return t;
  }

  it('refuses an invalid address and links a new one to the chosen task', async () => {
    const t = await form();
    const submit = screen.getByTestId('pulls.link.submit');
    expect(submit).toBeDisabled();
    fireEvent.change(screen.getByTestId('pulls.link.input'), { target: { value: 'not a pull request' } });
    expect(submit).toBeDisabled();
    // Enter without a chosen task does nothing
    fireEvent.submit(screen.getByTestId('pulls.link'));
    expect(screen.queryByTestId('pulls.link.invalid')).toBeNull();
    await waitFor(() => expect(within(screen.getByTestId('pulls.link.task')).getAllByRole('option')).toHaveLength(2));
    expect(screen.getByRole('option', { name: 'Release notes' })).toBeInTheDocument();
    fireEvent.change(screen.getByTestId('pulls.link.task'), { target: { value: TASK } });
    expect(screen.getByTestId('pulls.link.task')).toHaveValue(TASK);
    fireEvent.click(submit);
    expect(await screen.findByTestId('pulls.link.invalid')).toBeInTheDocument();
    t.client.on(`POST /v1/workgroups/${t.wg}/pr-links`, (body) => ({
      created: true,
      link: {
        ...(body as object),
        session_id: null,
        linked_by: t.me.id,
        created_at: '2026-11-24T12:00:00.000Z',
        outcome: null,
        outcome_at: null,
      },
    }));
    statuses(t, [[A, ready(A)]]);
    fireEvent.change(screen.getByTestId('pulls.link.input'), {
      target: { value: 'https://github.com/Org/App/pull/7' },
    });
    fireEvent.submit(screen.getByTestId('pulls.link'));
    expect(await screen.findByTestId('pulls.link.created')).toBeInTheDocument();
    expect(screen.getByTestId('pulls.link.input')).toHaveValue('');
    expect(await screen.findByTestId('pulls.item')).toHaveAttribute('data-pull', 'Org/App#7');
    // the dialog closes with its button and by Escape
    fireEvent.click(screen.getByTestId('pulls.link.close'));
    expect(screen.queryByTestId('pulls.link.sheet')).toBeNull();
    await linkForm();
    fireEvent.keyDown(screen.getByTestId('pulls.link.sheet'), { key: 'Escape' });
    expect(screen.queryByTestId('pulls.link.sheet')).toBeNull();
  });

  it('shows a pull request linked already with its task, and a refusal', async () => {
    const t = await form();
    const existing = await sealedRow(t, { task: TASK, ref: A });
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links/1/${existing.tag}`, () => existing);
    await waitFor(() => expect(within(screen.getByTestId('pulls.link.task')).getAllByRole('option')).toHaveLength(2));
    fireEvent.change(screen.getByTestId('pulls.link.task'), { target: { value: TASK } });
    fireEvent.change(screen.getByTestId('pulls.link.input'), { target: { value: 'Org/App#7' } });
    fireEvent.click(screen.getByTestId('pulls.link.submit'));
    expect(await screen.findByTestId('pulls.link.exists')).toBeInTheDocument();
    expect(await screen.findByTestId('pulls.link.exists.task')).toHaveTextContent('Release notes');
    expect(screen.getByTestId('pulls.link.input')).toHaveValue('Org/App#7');
    t.client.on(`POST /v1/workgroups/${t.wg}/pr-links`, () => {
      throw new HubError('forbidden', 403);
    });
    fireEvent.change(screen.getByTestId('pulls.link.input'), { target: { value: 'Org/Lib#8' } });
    fireEvent.click(screen.getByTestId('pulls.link.submit'));
    expect(await screen.findByTestId('pulls.link.error')).toHaveAttribute('data-code', 'forbidden');
  });

  it('names a task without a verified title neutrally', async () => {
    const t = await taskWorld();
    base(t, [taskRow(t, { task_id: OTHER }) as TaskRow]);
    const existing = await sealedRow(t, { task: OTHER, ref: A });
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => ({ items: [], next_cursor: null }));
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links/1/${existing.tag}`, () => existing);
    mount(t, SCREEN, `/o/${t.org}/w/${t.wg}/pulls`);
    await linkForm();
    await waitFor(() => expect(within(screen.getByTestId('pulls.link.task')).getAllByRole('option')).toHaveLength(2));
    expect(screen.getByRole('option', { name: 'Untitled task' })).toBeInTheDocument();
    fireEvent.change(screen.getByTestId('pulls.link.task'), { target: { value: OTHER } });
    fireEvent.change(screen.getByTestId('pulls.link.input'), { target: { value: 'Org/App#7' } });
    fireEvent.click(screen.getByTestId('pulls.link.submit'));
    expect(await screen.findByTestId('pulls.link.exists.task')).toHaveTextContent('Untitled task');
  });
});

describe('task tab', () => {
  it('waits for the task row, then lists its links without naming the task again', async () => {
    const t = await taskWorld();
    base(t, []);
    const link = await sealedRow(t, { task: TASK, ref: A });
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, (_body, target) => {
      expect(target).toContain(`task=${TASK}`);
      return { items: [{ ...link, sealed: null, tag: 'old' }, link], next_cursor: null };
    });
    statuses(t, [[A, ready(A)]]);
    mount(t, [{ path: '/o/:org/t/:task', element: <PullsTab orgId={t.org} taskId={TASK} /> }], `/o/${t.org}/t/${TASK}`);
    expect(screen.getByTestId('task.pulls.loading')).toBeInTheDocument();
    act(() => putTasks(t.store, [taskRow(t, { task_id: TASK }) as TaskRow]));
    const panel = await screen.findByTestId('task.pulls');
    await waitFor(() => expect(within(panel).getAllByTestId('pulls.item')).toHaveLength(2));
    // the tab belongs to the task, so no row names it again; every action ("Fix conflicts" too) stands in the row's menu
    expect(within(panel).queryByTestId('pulls.task')).toBeNull();
    expect(within(panel).queryByTestId('pulls.link.task')).toBeNull();
    expect(within(panel).queryByTestId('pulls.fix')).toBeNull();
    const fixable = within(panel)
      .getAllByTestId('pulls.item')
      .find((row) => within(row).queryByTestId('pulls.actions.more') !== null)!;
    menu(fixable);
    expect(within(fixable).getByTestId('pulls.fix')).toBeInTheDocument();
  });

  it('shows an ended link by its stored state, without a time the hub does not name', async () => {
    const t = await taskWorld();
    base(t, []);
    putTasks(t.store, [taskRow(t, { task_id: TASK }) as TaskRow]);
    const ended = { state: 'ended', state_reason: 'merged', opened_at: null };
    const link = { ...(await sealedRow(t, { task: TASK, ref: A })), ...ended };
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => ({ items: [link], next_cursor: null }));
    mount(t, [{ path: '/o/:org/t/:task', element: <PullsTab orgId={t.org} taskId={TASK} /> }], `/o/${t.org}/t/${TASK}`);
    const state = within(await screen.findByTestId('pulls.item')).getByTestId('pulls.state');
    expect(state).toHaveAttribute('data-state', 'merged');
    expect(state).not.toHaveAttribute('data-at');
  });

  it('shows the empty text of a task and no form to a reader', async () => {
    const t = await taskWorld({ member: true });
    const one = await idOf('wg pulls tab read');
    await t.world.batch(t.ada, [{ type: 'wg_create', wg: one, epoch: 1 }]);
    await t.world.batch(t.ada, [{ type: 'grant', subject: t.me.id, wg: one, access: 'read' }]);
    setLog(t.store, t.org, t.world.log!);
    base(t, []);
    putTasks(t.store, [taskRow(t, { task_id: TASK, wg_id: one }) as TaskRow]);
    t.client.on(`GET /v1/workgroups/${one}/pr-links`, () => ({ items: [], next_cursor: null }));
    mount(t, [{ path: '/o/:org/t/:task', element: <PullsTab orgId={t.org} taskId={TASK} /> }], `/o/${t.org}/t/${TASK}`);
    expect(await screen.findByTestId('pulls.empty')).toHaveTextContent('No pull request is linked to this task yet.');
    expect(screen.queryByTestId('pulls.link')).toBeNull();
  });
});

describe('situation view line', () => {
  function line(t: TaskWorld, writer: boolean, locale: 'en' | 'de' = 'en', untold = false) {
    const task = t.store.getState().tasks.tasks[TASK]!;
    const router = createMemoryRouter(
      [{ path: '*', element: <PullLine org={t.org} task={task} writer={writer} untold={untold} /> }],
      { initialEntries: ['/'] },
    );
    render(
      <AppEnvProvider
        value={{ app: appStandIn({ store: t.store, tasks: t.context }), credentials: {} as never, origin: 'x' }}
      >
        <I18nProvider value={createI18n(locale)}>
          <RouterProvider router={router} />
        </I18nProvider>
      </AppEnvProvider>,
    );
  }

  it('shows what a merge left open in the catalog’s words, in the line and in the row (ADR-1153)', async () => {
    const t = await taskWorld();
    base(t, [taskRow(t, { task_id: TASK, pr_links: 3, pr_open: 0 }) as TaskRow]);
    const refs = [1, 2, 3].map((number): PullRef => ({ repo: 'Org/App', number }));
    const rows = await Promise.all(refs.map((ref) => sealedRow(t, { task: TASK, ref })));
    const merged = { outcome: 'merged', outcome_at: ENDED_AT };
    const owed = (state: string) => ({ state, opened_at: ENDED_AT, fix: null });
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => ({
      items: [
        { ...rows[0]!, ...merged, obligation: owed('review') },
        { ...rows[1]!, ...merged, obligation: owed('fix') },
        { ...rows[2]!, ...merged, obligation: owed('met') },
      ],
      next_cursor: null,
    }));
    line(t, false, 'de');
    await waitFor(() => expect(screen.getAllByTestId('attention.pull')).toHaveLength(3));
    const shown = screen.getAllByTestId('attention.pull.obligation');
    expect(shown.map((node) => node.dataset.obligation)).toEqual(['review', 'fix']); // a met one shows nothing
    expect(shown[0]).toHaveTextContent('Gemergt, Review ausstehend');
    expect(shown[1]).toHaveTextContent('Gemergt, Behebung ausstehend');
    cleanup();
    mount(t, [{ path: '/o/:org/t/:task', element: <PullsTab orgId={t.org} taskId={TASK} /> }], `/o/${t.org}/t/${TASK}`);
    await waitFor(() => expect(screen.getAllByTestId('pulls.obligation')).toHaveLength(2));
    const words = screen.getAllByTestId('pulls.obligation.label');
    expect(words.map((node) => [node.dataset.state, node.dataset.tone])).toEqual([
      ['review', 'warn'],
      ['fix', 'warn'],
    ]);
    expect(words[0]).toHaveTextContent('Merged, review pending');
    expect(words[1]).toHaveTextContent('Merged, fix pending');
    for (const word of [...words, ...screen.getAllByTestId('pulls.state.label')]) wraps(word);
  });

  it('names the linked pull requests of the entry and fixes a conflict from there', async () => {
    const t = await taskWorld();
    base(t, [taskRow(t, { task_id: TASK, pr_links: 3, pr_open: 3 }) as TaskRow]);
    const links = await Promise.all([
      sealedRow(t, { task: TASK, ref: A }),
      sealedRow(t, { task: TASK, ref: B }),
      sealedRow(t, { task: OTHER, ref: { repo: 'o/x', number: 1 } }),
    ]);
    // a hub that slips another task's link into the task's list: it is left out
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => ({
      items: [...links, { ...links[0]!, tag: 'old', sealed: null }],
      next_cursor: null,
    }));
    statuses(t, [
      [A, ready(A)],
      [B, { status: 'failed', code: 'timeout' }],
    ]);
    line(t, true);
    await waitFor(() => expect(screen.getAllByTestId('attention.pull')).toHaveLength(3));
    expect(t.client.of(`GET /v1/workgroups/${t.wg}/pr-links`).map((call) => call.target)).toEqual([
      `/v1/workgroups/${t.wg}/pr-links?task=${TASK}&limit=100`,
    ]);
    const [a, b, old] = screen.getAllByTestId('attention.pull');
    expect(within(a!).getByTestId('attention.pull.state')).toHaveTextContent('Open · Conflict');
    expect(within(b!).getByTestId('attention.pull.state')).toHaveTextContent('State not readable');
    expect(old).toHaveTextContent('Pull request (details unavailable)');
    t.client.on(`POST /v1/tasks/${TASK}/prompts`, () => {
      throw new HubError('forbidden', 403);
    });
    fireEvent.click(within(a!).getByTestId('attention.fix-conflicts'));
    expect(await within(a!).findByTestId('attention.fix-conflicts.error')).toHaveAttribute('data-code', 'forbidden');
    t.client.on(`POST /v1/tasks/${TASK}/prompts`, () => ({ session_id: 's1', scope_seq: 9 }));
    fireEvent.click(within(a!).getByTestId('attention.fix-conflicts'));
    expect(await within(a!).findByTestId('attention.fix-conflicts.sent')).toBeInTheDocument();
    expect(within(a!).queryByTestId('attention.fix-conflicts')).toBeNull();
    expect(await prompts(t)).toEqual([fixConflictsInstruction(A), fixConflictsInstruction(A)]);
  });

  it('shows why a link is past the bound of ADR-608, in the catalog’s words and since when', async () => {
    // Review 1 of the bound, defect 2: the attention text `blocked/conflict_untold` points to the pull request's
    // reason, which the line dropped; it shows the hub's `untold` now - a conflict, a read, a link never read
    vi.useFakeTimers({ toFake: ['Date'] });
    vi.setSystemTime(new Date('2026-12-12T12:00:00.000Z'));
    const t = await taskWorld();
    base(t, [taskRow(t, { task_id: TASK, pr_links: 3, pr_open: 3 }) as TaskRow]);
    const refs = [1, 2, 3].map((number): PullRef => ({ repo: 'Org/App', number }));
    const [conflict, clean, never] = await Promise.all(refs.map((ref) => sealedRow(t, { task: TASK, ref })));
    const since = '2026-12-12T11:40:00.000Z';
    const kept = (state: string) => ({ state, checked_at: since, conflict_since: null, told_at: null, current: true });
    // what `since` is comes from the hub (`basis`), never from the row's `watch` (E-58): the third row's kept state
    // is `checking`, its basis `linked`
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => ({
      items: [
        { ...conflict, watch: kept('conflict'), untold: { since, basis: 'conflict', reason: 'device_away' } },
        { ...clean, watch: kept('clean'), untold: { since, basis: 'read', reason: 'unread' } },
        { ...never, watch: kept('checking'), untold: { since, basis: 'linked', reason: 'unreported' } },
      ],
      next_cursor: null,
    }));
    line(t, false);
    await waitFor(() => expect(screen.getAllByTestId('attention.pull')).toHaveLength(LINE_MAX));
    const shown = screen.getAllByTestId('attention.pull.untold');
    expect(shown.map((node) => [node.dataset.basis, node.dataset.reason])).toEqual([
      ['conflict', 'device_away'],
      ['read', 'unread'],
      ['linked', 'unreported'],
    ]);
    expect(shown[0]).toHaveTextContent(
      "Conflict not told to the agent: the device of the task's session is offline · conflict reported 20 min ago",
    );
    expect(shown[1]).toHaveTextContent('State not read: no device could read the pull request · last read');
    expect(shown[2]).toHaveTextContent('State not read: no device has reported on this pull request yet · linked');
    expect(within(shown[0]!).getByTestId('attention.pull.untold.since.toggle')).toBeInTheDocument();
    cleanup();
    // German, in step with the English catalog
    line(t, false, 'de');
    await waitFor(() => expect(screen.getAllByTestId('attention.pull.untold')).toHaveLength(3));
    expect(screen.getAllByTestId('attention.pull.untold')[0]).toHaveTextContent(
      'Konflikt dem Agenten nicht gemeldet: das Gerät der Session des Tasks ist offline · Konflikt gemeldet',
    );
  });

  it('shows and clears the reason live from the pr_watch frame while the page is open', async () => {
    // review 1 of the bound, round 2, defect 1: the frame carried only `watch`, so a told link kept its old reason and
    // a link crossing the bound showed none until the page was loaded again
    const t = await taskWorld();
    base(t, [taskRow(t, { task_id: TASK, pr_links: 1, pr_open: 1 }) as TaskRow]);
    const row = await sealedRow(t, { task: TASK, ref: A });
    const watch = { state: 'conflict', checked_at: ENDED_AT, conflict_since: ENDED_AT, told_at: null, current: true };
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => ({ items: [{ ...row, watch }], next_cursor: null }));
    line(t, false);
    await waitFor(() => expect(screen.getAllByTestId('attention.pull')).toHaveLength(1));
    expect(screen.queryByTestId('attention.pull.untold')).toBeNull();
    const untold = { since: ENDED_AT, basis: 'conflict', reason: 'keeper' };
    const frame = { wg_id: t.wg, epoch: row.epoch, tag: row.tag, watch };
    act(() => void applyFrame(t.store, 'pr_watch', { ...frame, untold }, 0)); // the bound passed
    expect(await screen.findByTestId('attention.pull.untold')).toHaveAttribute('data-reason', 'keeper');
    act(() => void applyFrame(t.store, 'pr_watch', { ...frame, untold: null }, 0)); // a session was told
    await waitFor(() => expect(screen.queryByTestId('attention.pull.untold')).toBeNull());
    expect(screen.getByTestId('attention.pull.state')).toHaveTextContent('Conflict');
  });

  it('loads the list of a task whose record is conflict_untold although it has no link of its own', async () => {
    // review 1 of the bound, round 2, defect 2: the untold link may be a closed task's that this task works on
    const t = await taskWorld();
    base(t, [taskRow(t, { task_id: TASK, pr_links: 0, pr_open: 0 }) as TaskRow]);
    const row = await sealedRow(t, { task: OTHER, ref: A });
    const untold = { since: ENDED_AT, basis: 'conflict', reason: 'device_away' };
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => ({
      items: [{ ...row, untold, watching_task_id: TASK }],
      next_cursor: null,
    }));
    line(t, false, 'en', true);
    expect(await screen.findByTestId('attention.pull.untold')).toHaveAttribute('data-reason', 'device_away');
    expect(screen.getByTestId('attention.pull')).toHaveAttribute('data-pull', 'Org/App#7');
    cleanup();
    line(t, false); // another record: nothing is read for a task without links
    expect(t.client.of(`GET /v1/workgroups/${t.wg}/pr-links`)).toHaveLength(1);
  });

  it('names at most LINE_MAX links and links the task tab with the hub’s number of all', async () => {
    const t = await taskWorld();
    base(t, [taskRow(t, { task_id: TASK, pr_links: 5, pr_open: 5 }) as TaskRow]);
    const refs = [1, 2, 3, 4, 5].map((number): PullRef => ({ repo: 'Org/App', number }));
    const links = await Promise.all(refs.map((ref) => sealedRow(t, { task: TASK, ref })));
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => ({ items: links, next_cursor: null }));
    statuses(
      t,
      refs.map((ref) => [ref, ready(ref)]),
    );
    line(t, false);
    const more = await screen.findByTestId('attention.pulls.more');
    expect(screen.getAllByTestId('attention.pull')).toHaveLength(LINE_MAX);
    expect(more).toHaveAttribute('data-count', '5');
    expect(more).toHaveTextContent(/^Show all 5$/);
    expect(more).toHaveAttribute('href', `/o/${t.org}/t/${TASK}?tab=pulls`);
  });

  it('reads nothing for a task the hub names without links and shows no button to a reader', async () => {
    const t = await taskWorld();
    base(t, [taskRow(t, { task_id: TASK, pr_links: 0, pr_open: 0 }) as TaskRow]);
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => ({ items: [], next_cursor: null }));
    line(t, true);
    expect(screen.queryByTestId('attention.pulls')).toBeNull();
    cleanup();
    // a row of an older hub without the counts names no links either
    base(t, [taskRow(t, { task_id: TASK }) as TaskRow]);
    line(t, true);
    expect(screen.queryByTestId('attention.pulls')).toBeNull();
    await act(async () => {});
    expect(t.client.of(`GET /v1/workgroups/${t.wg}/pr-links`)).toHaveLength(0);
    // the hub names links, but the list is still empty (a link removed meanwhile): nothing to show
    cleanup();
    base(t, [taskRow(t, { task_id: TASK, pr_links: 1, pr_open: 1 }) as TaskRow]);
    line(t, true);
    await waitFor(() => expect(t.client.of(`GET /v1/workgroups/${t.wg}/pr-links`)).toHaveLength(1));
    expect(screen.queryByTestId('attention.pulls')).toBeNull();
    cleanup();
    const u = await taskWorld();
    base(u, [taskRow(u, { task_id: TASK, pr_links: 1, pr_open: 1 }) as TaskRow]);
    const link = await sealedRow(u, { task: TASK, ref: A });
    u.client.on(`GET /v1/workgroups/${u.wg}/pr-links`, () => ({ items: [link], next_cursor: null }));
    statuses(u, [[A, ready(A)]]);
    line(u, false);
    expect(await screen.findByTestId('attention.pull')).toHaveAttribute('data-conflict', 'conflict');
    expect(screen.queryByTestId('attention.fix-conflicts')).toBeNull();
  });

  it('reads the links again when the hub reports an outcome, so the ended link shows it at once', async () => {
    const t = await taskWorld();
    base(t, [taskRow(t, { task_id: TASK, pr_links: 1, pr_open: 1 }) as TaskRow]);
    const open = await sealedRow(t, { task: TASK, ref: A });
    const ended = await sealedRow(t, { task: TASK, ref: A, outcome: 'merged' });
    let answer = open;
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => ({ items: [answer], next_cursor: null }));
    statuses(t, [[A, ready(A)]]);
    function Live() {
      const row = useStore((state) => state.tasks.tasks[TASK]!, t.store);
      return <PullLine org={t.org} task={row} writer={false} />;
    }
    const router = createMemoryRouter([{ path: '*', element: <Live /> }], { initialEntries: ['/'] });
    render(
      <AppEnvProvider
        value={{ app: appStandIn({ store: t.store, tasks: t.context }), credentials: {} as never, origin: 'x' }}
      >
        <I18nProvider value={createI18n('en')}>
          <RouterProvider router={router} />
        </I18nProvider>
      </AppEnvProvider>,
    );
    expect(await screen.findByTestId('attention.pull')).toHaveAttribute('data-state', 'open');
    // the task frame of the outcome: the same number of links, one open less
    answer = ended;
    act(() => putTasks(t.store, [taskRow(t, { task_id: TASK, pr_links: 1, pr_open: 0 }) as TaskRow]));
    await waitFor(() => expect(screen.getByTestId('attention.pull')).toHaveAttribute('data-state', 'merged'));
    expect(t.client.of(`GET /v1/workgroups/${t.wg}/pr-links`)).toHaveLength(2);
    expect(hubReads(t)).toHaveLength(0);
  });

  it('shows a link the hub knows as merged without a device read', async () => {
    const t = await taskWorld();
    base(t, [taskRow(t, { task_id: TASK, pr_links: 1, pr_open: 0 }) as TaskRow]);
    const link = await sealedRow(t, { task: TASK, ref: A, outcome: 'merged' });
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => ({ items: [link], next_cursor: null }));
    line(t, true);
    const entry = await screen.findByTestId('attention.pull');
    expect(entry).toHaveAttribute('data-state', 'merged');
    expect(entry).toHaveAttribute('data-at', ENDED_AT);
    expect(entry).toHaveTextContent('Merged');
    expect(hubReads(t)).toHaveLength(0);
    expect(screen.queryByTestId('attention.fix-conflicts')).toBeNull();
  });
});

/** The hub's frame that the lists and figures of a workgroup's links answer something else than before. */
const storedFrame = (t: TaskWorld, wg = t.wg) =>
  act(() => void applyFrame(t.store, 'pr_links', { org_id: t.org, wg_id: wg }, 0));

describe('an end the live channel brings to a row held as open', () => {
  const TASK_PATH = '/o/:org/t/:task';
  const VIEWS = {
    'the workgroup’s list': 'pulls.item',
    'the task’s tab': 'pulls.item',
    'the compact line': 'attention.pull',
  } as const;
  type View = keyof typeof VIEWS;

  /** The row in `view`, loaded as stored `open` with its read answered. */
  async function shown(view: View) {
    const t = await taskWorld();
    const task = taskRow(t, { task_id: TASK, pr_links: 1, pr_open: 1 }) as TaskRow;
    base(t, [task]);
    const kept = (state: string, checked_at: string) => ({
      state,
      checked_at,
      conflict_since: null,
      told_at: null,
      current: true,
    });
    const open = { state: 'open', state_reason: null, opened_at: ENDED_AT, opened_known: true };
    const row = { ...(await sealedRow(t, { task: TASK, ref: A })), ...open, watch: kept('clean', ENDED_AT) };
    let answer: Record<string, unknown> = row;
    const route = `GET /v1/workgroups/${t.wg}/pr-links`;
    t.client.on(route, () => ({ items: [answer], next_cursor: null }));
    statuses(t, [[A, ready(A, { mergeable: true })]]);
    if (view === 'the workgroup’s list') mount(t, SCREEN, `/o/${t.org}/w/${t.wg}/pulls`);
    else {
      const element =
        view === 'the task’s tab' ? (
          <PullsTab orgId={t.org} taskId={TASK} />
        ) : (
          <PullLine org={t.org} task={task} writer={false} />
        );
      mount(t, [{ path: TASK_PATH, element }], `/o/${t.org}/t/${TASK}`);
    }
    const state = () => screen.getByTestId(VIEWS[view]).dataset.state;
    await waitFor(() => expect(state()).toBe('open'));
    const later = '2026-12-05T09:00:00.000Z';
    return {
      t,
      state,
      reads: () => t.client.of(route).length,
      /** The end as the frame brings it, and the hub's row from then on. */
      end(end: string, next: Record<string, unknown>) {
        answer = { ...row, watch: kept(end, later), ...next };
        const frame = { wg_id: t.wg, epoch: row.epoch, tag: row.tag, watch: kept(end, later) };
        act(() => void applyFrame(t.store, 'pr_watch', frame, 0));
      },
      stored: () => t.store.getState().pulls.links[`${t.wg} ${row.epoch} ${row.tag}`]?.state,
    };
  }

  it.each(
    (Object.keys(VIEWS) as View[]).flatMap((view) =>
      (['merged', 'closed'] as const).map((end) => [end, view] as const),
    ),
  )('shows %s at once in %s and reads the list again once the hub stored it', async (end, view) => {
    const { t, state, reads, end: sendEnd, stored } = await shown(view);
    const before = reads();
    sendEnd(end, { state: 'ended', state_reason: end });
    expect(state()).toBe(end);
    expect(stored()).toBe('open');
    expect(reads()).toBe(before);
    // the read begins with the frame, and one of another workgroup begins none
    storedFrame(t, OTHER);
    expect(reads()).toBe(before);
    storedFrame(t);
    await waitFor(() => expect(reads()).toBe(before + 1));
    await waitFor(() => expect(stored()).toBe('ended'));
    expect(state()).toBe(end);
    expect(reads()).toBe(before + 1);
    // the end is the hub's: the row asked for no read of its own
    expect(hubReads(t)).toHaveLength(0);
  });

  it.each(Object.keys(VIEWS) as View[])('reads %s again after a new connection of the live channel', async (view) => {
    const { t, reads, end, stored } = await shown(view);
    const before = reads();
    end('merged', { state: 'ended', state_reason: 'merged' });
    act(() => t.store.update('connection', (connection) => ({ ...connection, round: connection.round + 1 })));
    await waitFor(() => expect(stored()).toBe('ended'));
    expect(reads()).toBe(before + 1);
  });

  it('shows a row loaded afterwards as open with the kept end as open', async () => {
    const { t, state, end } = await shown('the workgroup’s list');
    end('closed', {});
    expect(state()).toBe('closed');
    storedFrame(t);
    await waitFor(() => expect(state()).toBe('open'));
  });

  it('offers no "Check again" for a link of an unknown state, also after the frame of its end', async () => {
    const t = await taskWorld();
    base(t, [taskRow(t, { task_id: TASK }) as TaskRow]);
    const lost = { state: 'unknown', state_reason: 'not_core', opened_at: null };
    const row = { ...(await sealedRow(t, { task: TASK, ref: A })), ...lost };
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => ({ items: [row], next_cursor: null }));
    mount(t, SCREEN, `/o/${t.org}/w/${t.wg}/pulls`);
    await waitFor(() => expect(item(A)).toHaveAttribute('data-state', 'unknown'));
    const watch = { state: 'closed', checked_at: ENDED_AT, conflict_since: null, told_at: null, current: true };
    act(() => void applyFrame(t.store, 'pr_watch', { wg_id: t.wg, epoch: row.epoch, tag: row.tag, watch }, 0));
    expect(item(A)).toHaveAttribute('data-state', 'closed');
    expect(within(item(A)).queryByTestId('pulls.actions.more')).toBeNull();
    expect(within(item(A)).queryByTestId('pulls.recheck')).toBeNull();
  });
});

describe('an end that arrives while the first list is read', () => {
  /** After the check the row was answered with (`ENDED_AT`). */
  const LATER = '2026-12-05T09:00:00.000Z';

  /** A tab whose reads of the list wait for the test, while the hub's own row of the pull request says merged. */
  async function opened(current: boolean) {
    const t = await taskWorld();
    base(t, [taskRow(t, { task_id: TASK }) as TaskRow]);
    const kept = (value: string, at: string) => ({
      state: value,
      checked_at: at,
      conflict_since: null,
      told_at: null,
      current: value === 'merged' || current,
    });
    const held = { state: 'open', state_reason: null, opened_at: ENDED_AT, opened_known: true };
    const open = { ...(await sealedRow(t, { task: TASK, ref: A })), ...held, watch: kept('clean', ENDED_AT) };
    const ended = { ...open, state: 'ended', state_reason: 'merged', watch: kept('merged', LATER) };
    const answers: ((rows: readonly unknown[]) => Promise<void>)[] = [];
    t.client.on(
      `GET /v1/workgroups/${t.wg}/pr-links`,
      () =>
        new Promise((resolve) => {
          // the rows are opened before the list takes them over
          answers.push(async (rows) => {
            const { links } = t.store.getState().pulls;
            resolve({ items: rows, next_cursor: null });
            await waitFor(() => expect(t.store.getState().pulls.links).not.toBe(links));
          });
        }),
    );
    const repo = { repo: A.repo, read_error: null, reader: { state: 'ok' } };
    t.client.on(`GET /v1/orgs/${t.org}/pulls/summary`, () => ({ repos: [repo] }));
    t.client.on(`GET /v1/orgs/${t.org}/pulls/Org/App/7`, () => ({
      ...{ repo: A.repo, number: A.number, title: 'Title', author: 'someone', state: 'merged', draft: false },
      ...{ base: 'main', head: 'feature', head_sha: SHA, mergeable: null, mergeable_current: false },
      updated_at: LATER,
    }));
    mount(t, SCREEN, `/o/${t.org}/w/${t.wg}/pulls`);
    await waitFor(() => expect(answers).toHaveLength(1));
    return {
      t,
      open,
      ended,
      answers,
      merge: () => {
        const frame = { wg_id: t.wg, epoch: open.epoch, tag: open.tag, watch: ended.watch };
        act(() => void applyFrame(t.store, 'pr_watch', frame, 0));
      },
    };
  }

  // two tabs of one person: the frame reaches one before the answer of its list, the other after it
  it.each(['before', 'after'])('shows the merge in a tab whose frame arrives %s the answer', async (arrives) => {
    const { t, open, ended, answers, merge } = await opened(true);
    if (arrives === 'before') merge();
    // the hub answered before it knew the merge
    await answers[0]!([open]);
    if (arrives === 'after') merge();
    // a row stands as the hub answered it; the frame of the commit that stored the merge brings the next one
    expect(item(A)).toHaveAttribute('data-state', arrives === 'after' ? 'merged' : 'open');
    storedFrame(t);
    await waitFor(() => expect(answers).toHaveLength(2));
    await answers[1]!([ended]);
    expect(item(A)).toHaveAttribute('data-state', 'merged');
    expect(answers).toHaveLength(2);
  });

  it.each([false, true])(
    'reads the list again once for a read that says merged (stored by then: %s)',
    async (stored) => {
      // no frame reached this tab
      const { t, open, ended, answers } = await opened(false);
      await answers[0]!([open]);
      // the row reads the pull request by itself, and its answer is not what the hub stored of the link
      await waitFor(() => expect(answers).toHaveLength(2));
      await answers[1]!([stored ? ended : open]);
      expect(item(A)).toHaveAttribute('data-state', stored ? 'merged' : 'open');
      // the same answer once more is no news: the hub stays at what it stored
      menu(item(A));
      fireEvent.click(screen.getByTestId('pulls.recheck'));
      await waitFor(() => expect(hubReads(t)).toHaveLength(2));
      await act(() => new Promise((done) => setTimeout(done, 20)));
      expect(answers).toHaveLength(2);
    },
  );
});

const TOOK_PART = 'GET /v1/me/pr-involvement';
/** What the hub's page of who took part says beside its places and tasks. */
const PAGE = { unread: [], total: 2, next_before: null, first_review_at: null };

describe('Who is responsible (PR-LIST-OPEN)', () => {
  const SUB_SESSION = '0190f000-0000-7000-8000-0000000000e2';

  it('answers the responsible task and person as the person submits, says when none is linked, flags no person', async () => {
    const t = await taskWorld();
    base(t, [taskRow(t, { task_id: TASK }) as TaskRow]);
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => ({ items: [], next_cursor: null }));
    const link = await sealedRow(t, { task: TASK, ref: A });
    const row = (extra: Record<string, unknown>) => ({
      task_id: TASK,
      org_id: t.org,
      wg_id: t.wg,
      number: 41,
      state: 'working',
      owner_id: t.me.id,
      owner_kind: 'user',
      person_id: t.me.id,
      title: null,
      opened: [],
      ...extra,
    });
    const pushed = {
      id: '0190f000-0000-7000-8000-0000000000e1',
      task_id: OTHER,
      session_id: SUB_SESSION,
      user_id: null,
      role: 'pushed',
      at: '2026-12-12T10:00:00.000Z',
      sealed: await sealPrLink(await prLinkBodyKey(wgKey(t)), {
        wgId: t.wg,
        epoch: 1,
        tag: link.tag,
        taskId: OTHER,
        origin: `device:${SUB_SESSION}`,
        repo: A.repo,
        number: A.number,
      }),
    };
    let answer: unknown = {
      places: [
        {
          wg_id: t.wg,
          org_id: t.org,
          epoch: 1,
          tag: link.tag,
          answer: { link, involved: [pushed], truncated: false, tasks: [] },
        },
      ],
      tasks: [row({ assignee_id: t.me.id }), row({ task_id: OTHER, number: 42, assignee_id: t.me.id })],
      ...PAGE,
    };
    t.client.on('GET /v1/me/pr-involvement', () => answer);
    mount(t, SCREEN, `/o/${t.org}/w/${t.wg}/pulls`);
    // one form on the page, the design's card "Who worked on a pull request?": it answers who is responsible first
    expect(await screen.findByTestId('pulls.lookup.head')).toHaveTextContent('Who worked on a pull request?');
    await lookupForm();
    expect(await screen.findAllByTestId('pulls.involved.lookup')).toHaveLength(1);
    expect(screen.queryByTestId('pulls.responsible.input')).toBeNull();
    const input = screen.getByTestId('pulls.involved.lookup.input');
    const submit = () => fireEvent.click(screen.getByTestId('pulls.involved.lookup.submit'));
    fireEvent.change(input, { target: { value: 'not an address' } });
    submit();
    expect(await screen.findByTestId('pulls.involved.lookup.invalid')).toBeInTheDocument();
    fireEvent.change(input, { target: { value: 'https://github.com/Org/App/pull/7' } });
    submit();
    const task = await screen.findByTestId('pulls.responsible.task');
    expect(task).toHaveAttribute('data-task', TASK);
    expect(within(task).getByTestId('pulls.responsible.link')).toHaveAttribute('href', `/o/${t.org}/t/${TASK}`);
    expect(within(task).getByTestId('pulls.responsible.link')).toHaveTextContent('#41');
    const person = within(task).getByTestId('pulls.responsible.person');
    expect([person.dataset.user, person.dataset.rule]).toEqual([t.me.id, 'assignee']);
    // a person the directory names no name for: the catalog word, the ID only behind the copy control (C9)
    expect(person).toHaveTextContent('Responsible: a member of the organization (assignee)');
    expect(person).not.toHaveTextContent(t.me.id);
    expect(within(person).getByTestId('pulls.responsible.copy-id')).toHaveAttribute(
      'aria-label',
      "Copy the person's ID",
    );
    // the responsible part comes first; the other task of this workgroup stands once, in the list of who worked on it
    const lookup = screen.getByTestId('pulls.involved.lookup');
    const order = [...lookup.querySelectorAll('[data-testid="pulls.responsible"], [data-testid="pulls.involved"]')];
    expect(order.map((node) => node.getAttribute('data-testid'))).toEqual(['pulls.responsible', 'pulls.involved']);
    expect(screen.queryAllByTestId('pulls.responsible.other')).toEqual([]);
    expect(
      screen
        .getAllByTestId('pulls.involved.task')
        .map((node) => node.dataset.task)
        .sort(),
    ).toEqual([TASK, OTHER].sort());
    // one page of ten for the list and for who is responsible (there is no other workgroup); no device
    const limited = t.client.of(TOOK_PART).map(({ target }) => target.endsWith('&limit=10&made=1'));
    expect(limited).toEqual([true]);
    expect(hubReads(t)).toHaveLength(0);
    // a person that cannot be resolved is said in words with the request to report it - never as a code (C8)
    for (const [extra, code, words] of [
      [{ assignee_id: null }, 'opener_unresolved', 'Who opened the task could not be determined. Please report this.'],
      [
        { assignee_id: '0190f000-0000-7000-8000-0000000000ff' },
        'assignee_unresolved',
        "The task's assignee is not a member of the organization. Please report this.",
      ],
      [{ assignee_id: undefined, opened: undefined }, 'older_hub', 'an older version'],
    ] as const) {
      const shaped = row(extra);
      for (const key of Object.keys(extra))
        if ((extra as Record<string, unknown>)[key] === undefined) delete (shaped as Record<string, unknown>)[key];
      answer = { ...(answer as object), tasks: [shaped] };
      submit();
      await waitFor(() =>
        expect(
          within(screen.getByTestId('pulls.responsible.task')).getByTestId('pulls.responsible.unresolved'),
        ).toHaveAttribute('data-code', code),
      );
      const flagged = within(screen.getByTestId('pulls.responsible.task')).getByTestId('pulls.responsible.unresolved');
      expect(flagged).toHaveTextContent(words);
      expect(flagged).not.toHaveTextContent(code);
    }
    // no linked task
    answer = { places: [], tasks: [], ...PAGE };
    submit();
    expect(await screen.findByTestId('pulls.responsible.none')).toHaveTextContent('No task of the workgroups you read');
    // a failed read
    t.client.on('GET /v1/me/pr-involvement', () => {
      throw new HubError('unavailable', 503);
    });
    submit();
    expect(await screen.findByTestId('pulls.involved.error')).toHaveAttribute('data-code', 'unavailable');
  });

  it('names a person with a name by that name, and the tasks of another workgroup below the responsible one', async () => {
    const t = await taskWorld({ member: true });
    const other = await idOf('other wg');
    await t.world.batch(t.ada, [
      { type: 'wg_create', wg: other, epoch: 1 },
      { type: 'grant', subject: t.me.id, wg: other, access: 'read' },
    ]);
    setLog(t.store, t.org, t.world.log!);
    addKeys(t.store, t.org, t.world.held.get(t.me.id)!);
    base(t, [taskRow(t, { task_id: TASK }) as TaskRow]);
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => ({ items: [], next_cursor: null }));
    const here = await sealedRow(t, { task: TASK, ref: A });
    const there = await sealedRow(t, { task: OTHER, ref: A, wg: other, linkedBy: t.ada.id });
    const row = (task: string, wg: string) => ({
      task_id: task,
      org_id: t.org,
      wg_id: wg,
      number: 41,
      state: 'working',
      owner_id: t.ada.id,
      owner_kind: 'user',
      person_id: t.ada.id,
      title: null,
      opened: [],
      assignee_id: t.ada.id,
    });
    const place = (wg: string, link: Record<string, unknown>) => ({
      wg_id: wg,
      org_id: t.org,
      epoch: 1,
      tag: link.tag,
      answer: { link, involved: [], truncated: false, tasks: [] },
    });
    t.client.on('GET /v1/me/pr-involvement', () => ({
      places: [place(t.wg, here), place(other, there)],
      tasks: [row(TASK, t.wg), row(OTHER, other)],
      ...PAGE,
    }));
    act(() => names(t as never, { [t.ada.id]: 'Ada' }, {}));
    mount(t, SCREEN, `/o/${t.org}/w/${t.wg}/pulls`);
    await lookupForm();
    fireEvent.change(await screen.findByTestId('pulls.involved.lookup.input'), { target: { value: 'Org/App#7' } });
    fireEvent.click(screen.getByTestId('pulls.involved.lookup.submit'));
    const lead = await screen.findByTestId('pulls.responsible.task');
    expect(lead).toHaveAttribute('data-task', TASK); // a device's link before a person's
    expect(within(lead).getByTestId('pulls.responsible.person')).toHaveTextContent('Responsible: Ada (assignee)');
    expect(within(lead).queryByTestId('pulls.responsible.copy-id')).toBeNull();
    expect(screen.getAllByTestId('pulls.responsible.other').map((node) => node.dataset.task)).toEqual([OTHER]);
    // a task without number and title is named by the catalog's untitled word; a row that does not verify is counted
    t.client.on('GET /v1/me/pr-involvement', () => ({
      places: [
        {
          ...place(t.wg, here),
          answer: {
            link: here,
            involved: [
              {
                id: '0190f000-0000-7000-8000-0000000000e9',
                task_id: TASK,
                session_id: TASK,
                user_id: null,
                role: 'pushed',
                sealed: 'AAAA',
                at: '2026-12-12T10:00:00.000Z',
              },
            ],
            truncated: false,
            tasks: [],
          },
        },
      ],
      tasks: [{ ...row(TASK, t.wg), number: null }],
      ...PAGE,
    }));
    fireEvent.click(screen.getByTestId('pulls.involved.lookup.submit'));
    await waitFor(() => expect(screen.queryByTestId('pulls.responsible.unverified')).not.toBeNull());
    expect(
      within(screen.getByTestId('pulls.responsible.task')).getByTestId('pulls.responsible.link'),
    ).toHaveTextContent(/^Untitled task$/);
    expect(screen.queryAllByTestId('pulls.responsible.other')).toEqual([]);
  });

  it('names at most ten tasks of other workgroups and leads to all of them with their total', async () => {
    const t = await taskWorld({ member: true });
    // eleven other workgroups, each with one linked task: one more than the answer names
    const others: string[] = [];
    for (let i = 0; i < 11; i += 1) others.push(await idOf(`other wg ${i}`));
    await t.world.batch(
      t.ada,
      others.flatMap((wg) => [
        { type: 'wg_create', wg, epoch: 1 },
        { type: 'grant', subject: t.me.id, wg, access: 'read' },
      ]),
    );
    setLog(t.store, t.org, t.world.log!);
    addKeys(t.store, t.org, t.world.held.get(t.me.id)!);
    base(t, [taskRow(t, { task_id: TASK }) as TaskRow]);
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => ({ items: [], next_cursor: null }));
    const row = (task: string, wg: string) => ({
      task_id: task,
      org_id: t.org,
      wg_id: wg,
      number: 41,
      state: 'working',
      owner_id: t.ada.id,
      owner_kind: 'user',
      person_id: t.ada.id,
      title: null,
      opened: [],
      assignee_id: t.ada.id,
    });
    const place = (wg: string, link: Record<string, unknown>) => ({
      wg_id: wg,
      org_id: t.org,
      epoch: 1,
      tag: link.tag,
      answer: { link, involved: [], truncated: false, tasks: [] },
    });
    const tasks = Array.from(
      { length: 11 },
      (_, i) => `0190f000-0000-7000-8000-0000000001${String(i).padStart(2, '0')}`,
    );
    const places = [place(t.wg, await sealedRow(t, { task: TASK, ref: A }))];
    for (const [i, task] of tasks.entries()) {
      const other = others[i]!;
      places.push(place(other, await sealedRow(t, { task, ref: A, wg: other, linkedBy: t.ada.id })));
    }
    t.client.on('GET /v1/me/pr-involvement', () => ({
      places,
      // the hub's page holds ten of the eleven
      tasks: [row(TASK, t.wg), ...tasks.slice(0, 10).map((task, i) => row(task, others[i]!))],
      ...PAGE,
      total: 11,
      next_before: 'behind',
    }));
    mount(t, SCREEN, `/o/${t.org}/w/${t.wg}/pulls`);
    await lookupForm();
    fireEvent.change(await screen.findByTestId('pulls.involved.lookup.input'), { target: { value: 'Org/App#7' } });
    fireEvent.click(screen.getByTestId('pulls.involved.lookup.submit'));
    expect(await screen.findByTestId('pulls.responsible.task')).toHaveAttribute('data-task', TASK);
    expect(screen.getAllByTestId('pulls.responsible.other')).toHaveLength(10);
    const all = screen.getByTestId('pulls.responsible.others.overview.show-all');
    expect(all).toHaveTextContent('Show all 11');
    const list = `/github/${A.repo}/pull/${A.number}/all?list=tasks&org=${t.org}&without=${t.wg}`;
    expect(all).toHaveAttribute('href', list);
  });
});

describe('Who worked on it (ADR-650)', () => {
  const REVIEW = '0190f000-0000-7000-8000-0000000000b1';
  const SUB = '0190f000-0000-7000-8000-0000000000a1';

  async function row(t: TaskWorld, tag: string, task: string, session: string, role: string, at: string, epoch = 1) {
    const key = wgKey(t);
    const sealed = await sealPrLink(await prLinkBodyKey(key), {
      wgId: t.wg,
      epoch,
      tag,
      taskId: task,
      origin: `device:${session}`,
      repo: A.repo,
      number: A.number,
    });
    return {
      id: `0190f000-0000-7000-8000-0000000000${role.length}${at.slice(-6, -5)}`,
      task_id: task,
      session_id: session,
      user_id: null,
      role,
      sealed,
      at,
    };
  }

  it('shows every task and session with its roles, on request', async () => {
    const t = await taskWorld();
    base(t, [taskRow(t, { task_id: TASK }) as TaskRow, taskRow(t, { task_id: OTHER }) as TaskRow]);
    putEvents(t.store, t.wg, [title(t, TASK, 'Release notes', 1)]);
    const link = await sealedRow(t, { task: TASK, ref: A });
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => ({ items: [link], next_cursor: null }));
    statuses(t, [[A, ready(A)]]);
    const rows = [
      await row(t, link.tag, TASK, SUB, 'created', '2026-12-04T10:01:00.000Z'),
      { ...(await row(t, link.tag, TASK, REVIEW, 'reviewed', '2026-12-04T10:02:00.000Z')), review: 1 },
      await row(t, link.tag, OTHER, DEVICE, 'pushed', '2026-12-04T10:03:00.000Z'),
    ];
    const sessions = [
      {
        session_id: SUB,
        parent_session_id: null,
        depth: 0,
        state: 'idle',
        model_id: null,
        created_at: rows[0]!.at,
        ended_at: null,
      },
      {
        session_id: REVIEW,
        parent_session_id: SUB,
        depth: 1,
        state: 'stopped',
        model_id: 'gpt-6.3-astra',
        model_label: 'GPT-6.3 Astra',
        created_at: rows[0]!.at,
        ended_at: null,
      },
      // a subagent that took no part: counted, not named
      {
        session_id: '0190f000-0000-7000-8000-0000000000b9',
        parent_session_id: SUB,
        depth: 1,
        state: 'stopped',
        model_id: null,
        created_at: rows[0]!.at,
        ended_at: null,
      },
    ];
    const answer = {
      link,
      involved: [...rows, { ...rows[0], role: 'linked' }],
      truncated: true,
      tasks: [{ task_id: TASK, state: 'idle', created_at: rows[0]!.at, sessions, sessions_truncated: false }],
    };
    t.client.on(TOOK_PART, () => tookPart(t, [{ tag: link.tag, answer }]));
    mount(t, SCREEN, `/o/${t.org}/w/${t.wg}/pulls`);
    const first = await screen.findByTestId('pulls.item');
    expect(t.client.of(TOOK_PART)).toHaveLength(0); // read only when opened
    details(first);
    expect(t.client.of(TOOK_PART)).toHaveLength(0); // the details alone read nothing
    fireEvent.click(within(first).getByTestId('pulls.involved.open'));
    const panel = await within(first).findByTestId('pulls.involved');
    const tasks = within(panel).getAllByTestId('pulls.involved.task');
    // newest first: the other task pushed last
    expect(tasks.map((node) => node.dataset.task)).toEqual([OTHER, TASK]);
    tasks.reverse();
    // the row names its task already: the part says "the linked task" instead of the title again
    expect(within(tasks[0]!).getByTestId('pulls.involved.own')).toHaveTextContent('The linked task');
    expect(within(tasks[0]!).queryByTestId('pulls.involved.task-link')).toBeNull();
    expect(within(tasks[1]!).getByTestId('pulls.involved.task-link')).toHaveTextContent('Untitled task');
    // one line per task: each session with its kind, model and roles, every entry once
    const line = within(tasks[0]!).getByTestId('pulls.involved.line').textContent!;
    expect(line).toMatch(
      /^Main session: Opened it \(.+\); Subagent · GPT-6\.3 Astra: Review 1 \(.+\); 1 more sessions of the task took no part$/,
    );
    // the other task's session is not named by the hub: its push stands in the task's line, after the review
    expect(within(tasks[1]!).getByTestId('pulls.involved.line')).toHaveTextContent(/^Pushed after a review \(.+\)$/);
    expect(within(panel).getByTestId('pulls.involved.truncated')).toBeInTheDocument();
    expect(within(panel).getByTestId('pulls.involved.unverified')).toHaveTextContent('1 entries could not be verified');
  });

  /** The hub's pages of a pull request twelve tasks worked on: ten that pushed, then the eleventh and the link's. */
  async function twelve(t: TaskWorld, link: { readonly tag: string }) {
    const id = (index: number) => `0190f000-0000-7000-8000-0000000003${String(index).padStart(2, '0')}`;
    const pushed = await Promise.all(
      Array.from({ length: 11 }, async (_, index) => ({
        ...(await row(t, link.tag, id(index), SUB, 'pushed', '2026-12-04T10:03:00.000Z')),
        id: id(index + 20),
      })),
    );
    const page = (involved: typeof pushed, tasks: string[], next: string | null) =>
      tookPart(t, [{ tag: link.tag, answer: { link, involved } }], {
        tasks: tasks.map((task_id) => ({ task_id })),
        total: 12,
        next_before: next,
      });
    const newest = pushed.slice(0, 10);
    const first = page(
      newest,
      newest.map((entry) => entry.task_id),
      'behind',
    );
    const second = page(pushed.slice(10), [id(10), TASK], null);
    // the oldest first: the task of the link took part again between the two pages, so it stands on both
    const oldest = page(pushed.slice(10), [TASK, id(10)], 'later');
    const latest = page(newest, [...newest.map((entry) => entry.task_id).reverse(), TASK], null);
    t.client.on(TOOK_PART, (_body, target) => {
      if (target.includes('sort=oldest')) return target.includes('before=later') ? latest : oldest;
      return target.includes('before=behind') ? second : first;
    });
  }

  it('shows ten tasks and leads to all of them, read page by page, with a search', async () => {
    const t = await taskWorld();
    base(t, [taskRow(t, { task_id: TASK }) as TaskRow]);
    putEvents(t.store, t.wg, [title(t, TASK, 'Release notes', 1)]);
    const link = await sealedRow(t, { task: TASK, ref: A });
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => ({ items: [link], next_cursor: null }));
    statuses(t, [[A, ready(A)]]);
    await twelve(t, link);
    const { router } = mount(
      t,
      [...SCREEN, { path: '/github/:owner/:repo/pull/:number/all', element: <PullDeepLinkAllScreen /> }],
      `/o/${t.org}/w/${t.wg}/pulls`,
    );
    const first = await screen.findByTestId('pulls.item');
    details(first);
    fireEvent.click(within(first).getByTestId('pulls.involved.open'));
    const panel = await within(first).findByTestId('pulls.involved');
    expect(within(panel).getAllByTestId('pulls.involved.task')).toHaveLength(10);
    expect(within(panel).getByTestId('pulls.involved.overview.show-all')).toHaveTextContent('Show all 12');
    fireEvent.click(within(panel).getByTestId('pulls.involved.overview.show-all'));
    expect(router.state.location.pathname).toBe(`/github/${A.repo}/pull/${A.number}/all`);
    expect(router.state.location.search).toBe(`?list=involved&org=${t.org}&wg=${t.wg}`);
    // the eleven that pushed and the task of the link
    await screen.findByTestId('pulls.involved.all.rows');
    readOn('pulls.involved.all.rows');
    await waitFor(() => expect(screen.getAllByTestId('pulls.involved.task')).toHaveLength(12));
    // the other order is the hub's as well: it is asked for it, and the pages come in it
    const shown = () => screen.getAllByTestId('pulls.involved.task').map((node) => node.dataset.task);
    const newest = shown();
    fireEvent.change(screen.getByTestId('pulls.involved.all.sort'), { target: { value: 'oldest' } });
    await waitFor(() => expect(shown()).toEqual([TASK, newest[10]]));
    expect(t.client.of(TOOK_PART).at(-1)!.target).toContain('&sort=oldest');
    readOn('pulls.involved.all.rows');
    // a task that took part again meanwhile stands once, at its later place
    await waitFor(() => expect(shown()).toEqual([...newest.slice(0, 11).reverse(), TASK]));
    expect(t.client.of(TOOK_PART).at(-1)!.target).toContain('&before=later&sort=oldest');
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'release' } });
    await waitFor(() => expect(screen.getAllByTestId('pulls.involved.task')).toHaveLength(1));
    expect(screen.getByTestId('pulls.involved.task')).toHaveAttribute('data-task', TASK);
  });

  it('leads on without a number where epochs stay unread, also when nothing it read verifies', async () => {
    const t = await taskWorld();
    base(t, [taskRow(t, { task_id: TASK }) as TaskRow]);
    const link = await sealedRow(t, { task: TASK, ref: A });
    const epochs = Array.from({ length: 1000 }, (_, at) => [epochKey(WG, t.wg, at + 2), wgKey(t)] as const);
    addKeys(t.store, t.org, new Map(epochs));
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => ({ items: [link], next_cursor: null }));
    statuses(t, [[A, ready(A)]]);
    const at = '2026-12-04T10:03:00.000Z';
    const tasks = Array.from({ length: 10 }, (_, index) => `0190f000-0000-7000-8000-00000000060${index}`);
    const rows = await Promise.all(tasks.map((task) => row(t, link.tag, task, SUB, 'pushed', at, 2)));
    for (const [involved, shown] of [
      [rows, 10],
      [rows.map((entry) => ({ ...entry, sealed: 'AAAA' })), 0],
    ] as const) {
      const place = { tag: link.tag, epoch: 2, answer: { involved } };
      t.client.on('POST /v1/me/pr-involvement', () => tookPart(t, [place]));
      mount(t, SCREEN, `/o/${t.org}/w/${t.wg}/pulls`);
      const first = await screen.findByTestId('pulls.item');
      details(first);
      fireEvent.click(within(first).getByTestId('pulls.involved.open'));
      // real WebCrypto makes a key and a tag for each of the 1,001 epochs first: allow it time on a loaded machine
      const panel = await within(first).findByTestId('pulls.involved', {}, { timeout: 10_000 });
      expect(within(panel).queryAllByTestId('pulls.involved.task')).toHaveLength(shown);
      expect(within(panel).getByTestId('pulls.involved.overview.show-all')).toHaveTextContent(/^Show all$/);
      expect(within(panel).getByTestId('pulls.involved.truncated')).toHaveTextContent('may be missing');
      expect(within(panel).queryByTestId('pulls.involved.none')).toBeNull();
      cleanup();
    }
    // the ten of the newest epochs fill the list: the oldest one is never asked for
    expect(t.client.of(TOOK_PART)).toHaveLength(0);
    // room for both waits above
  }, 30_000);

  it('leads from a link of an older version to all of its tasks by its epoch and tag', async () => {
    const t = await taskWorld();
    base(t, [taskRow(t, { task_id: TASK }) as TaskRow]);
    // no body: neither the repository nor the number is known, only the place of the link
    const link = { ...(await sealedRow(t, { task: TASK, ref: A })), sealed: null };
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => ({ items: [link], next_cursor: null }));
    await twelve(t, link);
    const { router } = mount(t, SCREEN, `/o/${t.org}/w/${t.wg}/pulls`);
    const first = await screen.findByTestId('pulls.item');
    details(first);
    fireEvent.click(within(first).getByTestId('pulls.involved.open'));
    const panel = await within(first).findByTestId('pulls.involved');
    expect(within(panel).getAllByTestId('pulls.involved.task')).toHaveLength(10);
    expect(within(panel).getByTestId('pulls.involved.overview.show-all')).toHaveTextContent('Show all 12');
    fireEvent.click(within(panel).getByTestId('pulls.involved.overview.show-all'));
    const all = `/o/${t.org}/w/${t.wg}/pulls/all`;
    expect(router.state.location.pathname).toBe(all);
    expect(router.state.location.search).toBe(`?list=involved&epoch=1&tag=${link.tag}`);
    await screen.findByTestId('pulls.involved.all.rows');
    readOn('pulls.involved.all.rows');
    await waitFor(() => expect(screen.getAllByTestId('pulls.involved.task')).toHaveLength(12));
    expect(screen.getByTestId('pulls.involved.all.back')).toHaveAttribute('href', `/o/${t.org}/w/${t.wg}/pulls`);
    // a link of an epoch whose key is not held waits for it, an address that names no link finds nobody: both read nothing
    const reads = t.client.of(TOOK_PART).length;
    await act(() => router.navigate(`${all}?list=involved&epoch=2&tag=${link.tag}`));
    expect(await screen.findByTestId('pulls.involved.all.empty')).toHaveTextContent('still being unlocked');
    await act(() => router.navigate(`${all}?list=involved&epoch=x&tag=${link.tag}`));
    await waitFor(() =>
      expect(screen.getByTestId('pulls.involved.all.empty')).toHaveTextContent('No task or session of this workgroup'),
    );
    expect(t.client.of(TOOK_PART)).toHaveLength(reads);
  });

  it('says a failed read of all of them with a way to try again, and finds nobody at a wrong address', async () => {
    const t = await taskWorld();
    base(t, []);
    let fail = true;
    t.client.on(TOOK_PART, () => {
      if (fail) throw new HubError('unavailable', 503);
      return tookPart(t, []);
    });
    const routes = [{ path: '/github/:owner/:repo/pull/:number/all', element: <PullDeepLinkAllScreen /> }];
    const at = `/github/${A.repo}/pull/${A.number}/all?list=involved`;
    mount(t, routes, `${at}&org=${t.org}&wg=${t.wg}`);
    expect(await screen.findByTestId('pulls.involved.all.failed')).toHaveAttribute('data-code', 'unavailable');
    fail = false;
    fireEvent.click(screen.getByTestId('pulls.involved.all.retry'));
    await waitFor(() =>
      expect(screen.getByTestId('pulls.involved.all.empty')).toHaveTextContent('No task or session of this workgroup'),
    );
    cleanup();
    mount(t, routes, `${at}&org=${t.org}&wg=none`);
    expect(await screen.findByTestId('pulls.involved.all.empty')).toHaveAttribute('data-status', 'ready');
  });

  it('finds a task by the model of a session, and says when the hub records nobody', async () => {
    const t = await taskWorld();
    base(t, []);
    const { tag } = await sealedRow(t, { task: TASK, ref: A });
    const at = '2026-12-04T10:03:00.000Z';
    const session = (session_id: string, parent_session_id: string | null, model_id: string | null) => ({
      session_id,
      parent_session_id,
      depth: parent_session_id === null ? 0 : 1,
      state: 'idle',
      model_id,
      created_at: at,
      ended_at: null,
    });
    const answer = {
      link: null,
      involved: [await row(t, tag, TASK, SUB, 'pushed', at), await row(t, tag, OTHER, DEVICE, 'pushed', at)],
      tasks: [
        {
          task_id: TASK,
          state: 'idle',
          created_at: at,
          // the main session without a model of its own, and a subagent with one
          sessions: [session(SUB, null, null), session(REVIEW, SUB, 'model-x')],
          sessions_truncated: false,
        },
      ],
    };
    t.client.on(TOOK_PART, () => tookPart(t, [{ tag, answer }]));
    const routes = [{ path: '/github/:owner/:repo/pull/:number/all', element: <PullDeepLinkAllScreen /> }];
    const address = `/github/${A.repo}/pull/${A.number}/all?list=involved&org=${t.org}&wg=${t.wg}`;
    mount(t, routes, address);
    await waitFor(() => expect(screen.getAllByTestId('pulls.involved.task')).toHaveLength(2));
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'model-x' } });
    await waitFor(() => expect(screen.getAllByTestId('pulls.involved.task')).toHaveLength(1));
    expect(screen.getByTestId('pulls.involved.task')).toHaveAttribute('data-task', TASK);
    cleanup();
    // a hub without the route records nothing: it says so instead of "nobody"
    t.client.on(TOOK_PART, () => {
      throw new HubError('not_found', 404);
    });
    mount(t, routes, address);
    // while it is read the same place says that it loads
    await waitFor(() =>
      expect(screen.getByTestId('pulls.involved.all.empty')).toHaveTextContent('does not record yet'),
    );
  });

  it('shows the loading state and a failure', async () => {
    const t = await taskWorld();
    base(t, [taskRow(t, { task_id: TASK }) as TaskRow]);
    const link = await sealedRow(t, { task: TASK, ref: A });
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => ({ items: [link], next_cursor: null }));
    statuses(t, [[A, ready(A)]]);
    let release: (value: unknown) => void = () => undefined;
    t.client.on(TOOK_PART, () => new Promise((resolve) => (release = resolve)));
    mount(t, SCREEN, `/o/${t.org}/w/${t.wg}/pulls`);
    const first = await screen.findByTestId('pulls.item');
    details(first);
    fireEvent.click(within(first).getByTestId('pulls.involved.open'));
    expect(await within(first).findByTestId('pulls.involved.loading')).toBeInTheDocument();
    // the request goes out after the tag is computed: release the answer only once the hub was asked
    await waitFor(() => expect(t.client.of(TOOK_PART)).toHaveLength(1));
    act(() => release(null));
    expect(await within(first).findByTestId('pulls.involved.error')).toHaveAttribute('data-code', 'unavailable');
    // a failed read can be repeated
    t.client.on(TOOK_PART, () => tookPart(t, [{ tag: link.tag, answer: { link } }]));
    fireEvent.click(within(first).getByTestId('pulls.involved.open'));
    const panel = await within(first).findByTestId('pulls.involved');
    expect(within(panel).getByTestId('pulls.involved.line')).toHaveTextContent(/^Opened it \(.+\)$/);
  });

  it('looks any pull request up by its address, also one without a link', async () => {
    const t = await taskWorld();
    base(t, [taskRow(t, { task_id: TASK }) as TaskRow]);
    putEvents(t.store, t.wg, [title(t, TASK, 'Release notes', 1)]);
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => ({ items: [], next_cursor: null }));
    const tag = (await sealedRow(t, { task: TASK, ref: A })).tag;
    t.client.on(TOOK_PART, () => tookPart(t, []));
    mount(t, SCREEN, `/o/${t.org}/w/${t.wg}/pulls`);
    const lookup = await lookupForm();
    const input = within(lookup).getByTestId('pulls.involved.lookup.input');
    expect(within(lookup).getByTestId('pulls.involved.lookup.submit')).toBeDisabled();
    fireEvent.change(input, { target: { value: 'not an address' } });
    fireEvent.click(within(lookup).getByTestId('pulls.involved.lookup.submit'));
    expect(await within(lookup).findByTestId('pulls.involved.lookup.invalid')).toBeInTheDocument();
    // a pull request no platform task touched says so
    fireEvent.change(input, { target: { value: 'https://github.com/Org/App/pull/7' } });
    fireEvent.click(within(lookup).getByTestId('pulls.involved.lookup.submit'));
    const none = await within(lookup).findByTestId('pulls.involved.none');
    expect(none).toHaveTextContent('No task or session of this workgroup');
    expect(none).toHaveAttribute('data-older', 'no');
    expect(within(lookup).queryByTestId('pulls.involved.lookup.invalid')).toBeNull();
    // one a session commented on without a link: its task with its title
    const comment = await row(t, tag, TASK, DEVICE, 'commented', '2026-12-04T10:05:00.000Z');
    // the hub names the task's main session, which took no part: it stands with its kind only
    const main = {
      session_id: '0190f000-0000-7000-8000-0000000000c7',
      parent_session_id: null,
      depth: 0,
      state: 'idle',
      model_id: null,
      created_at: comment.at,
      ended_at: null,
    };
    const answer = { link: null, involved: [comment], tasks: [{ task_id: TASK, sessions: [main] }] };
    t.client.on(TOOK_PART, () => tookPart(t, [{ tag, answer }]));
    fireEvent.change(input, { target: { value: 'Org/App#7' } });
    fireEvent.click(within(lookup).getByTestId('pulls.involved.lookup.submit'));
    const task = await within(lookup).findByTestId('pulls.involved.task');
    expect(within(task).getByTestId('pulls.involved.task-link')).toHaveTextContent('Release notes');
    expect(within(task).getByTestId('pulls.involved.line')).toHaveTextContent(/^Main session; Commented \(.+\)$/);
    // a hub without the route records nothing: it says so instead of "nobody"
    t.client.on(TOOK_PART, () => {
      throw new HubError('not_found', 404);
    });
    fireEvent.click(within(lookup).getByTestId('pulls.involved.lookup.submit'));
    await waitFor(() => expect(within(lookup).getByTestId('pulls.involved.none')).toHaveAttribute('data-older', 'yes'));
    expect(within(lookup).getByTestId('pulls.involved.none')).toHaveTextContent('does not record yet');
  });
});

describe('calm pages (WP-6): the landing page and the full list', () => {
  const kept = (state: string, current = true) => ({
    state,
    checked_at: ENDED_AT,
    conflict_since: null,
    told_at: null,
    current,
  });
  const auto = (state: string) => ({
    setting: 'on',
    conditions: null,
    effective: true,
    state,
    reason: null,
    refusals: 0,
    updated_at: ENDED_AT,
  });
  const ref = (number: number): PullRef => ({ repo: 'o/r', number });
  const shown = () => screen.getAllByTestId('pulls.item').map((node) => node.dataset.pull);

  /** Twelve open links of one task, newest first as the hub lists them, each with what the hub keeps of it. */
  async function twelve(t: TaskWorld) {
    const extra: Record<number, Record<string, unknown>> = {
      1: { watch: kept('clean') },
      2: { watch: kept('conflict') },
      // no kept state yet
      3: { watch: null },
      4: { watch: kept('clean'), untold: { since: ENDED_AT, basis: 'read', reason: 'unread' } },
      5: { watch: kept('clean'), auto_merge: auto('stopped') },
      6: { watch: kept('clean'), auto_merge: auto('waiting') },
      // older than 24 hours as the hub decided it, and a person set for the link by hand (PR-AGE-RESPONSIBLE)
      7: { stale: true, assignee_id: null },
      8: { stale: false, assignee_id: SOMEONE },
      12: { created_at: '2026-11-20T12:00:00.000Z' },
    };
    const items = [];
    for (let number = 1; number <= 12; number += 1)
      items.push({ ...(await sealedRow(t, { task: TASK, ref: ref(number) })), watch: kept('clean'), ...extra[number] });
    return items;
  }

  it('opens with the summary and the ten pull requests that need a person first, then "Show all 12"', async () => {
    const t = await taskWorld();
    base(t, [taskRow(t, { task_id: TASK }) as TaskRow]);
    const items = await twelve(t);
    // the hub's figures of the twelve (the client counts nothing)
    const counts = { open: 12, conflict: 1, untold: 1, waiting: 1, stale: 1 };
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => ({ items, next_cursor: null, counts }));
    const { router } = mount(t, SCREEN, `/o/${t.org}/w/${t.wg}/pulls`);
    await waitFor(() => expect(screen.getAllByTestId('pulls.item')).toHaveLength(10));
    // a conflict, past the bound, a stopped auto-merge, no state yet, then the clean ones in the hub's order
    expect(shown()).toEqual([
      'o/r#2',
      'o/r#4',
      'o/r#5',
      'o/r#3',
      'o/r#1',
      'o/r#6',
      'o/r#7',
      'o/r#8',
      'o/r#9',
      'o/r#10',
    ]);
    expect(screen.getByTestId('pulls.list')).toHaveAttribute('data-calm-list', '');
    // the hub's figures, each a link to the filter of the same exact value
    const figure = (id: string) => screen.getByTestId(`pulls.summary.figure.${id}`);
    expect(figure('open')).toHaveTextContent(/Open\s*12/);
    expect(figure('open')).not.toHaveTextContent('loaded so far');
    expect(figure('conflict')).toHaveTextContent(/With a conflict\s*1/);
    expect(figure('conflict').querySelector('[data-tone]')).toHaveAttribute('data-tone', 'bad');
    expect(figure('untold')).toHaveTextContent(/Not told or not read\s*1/);
    expect(figure('waiting')).toHaveTextContent(/Auto-merge waiting\s*1/);
    // older than 24 hours: should be 0, in the bad tone while it is not
    expect(figure('stale')).toHaveTextContent(/Older than 24 h\s*1/);
    expect(figure('stale')).toHaveTextContent('should be 0');
    expect(figure('stale').querySelector('[data-tone]')).toHaveAttribute('data-tone', 'bad');
    const all = `/o/${t.org}/w/${t.wg}/pulls/all`;
    expect(screen.getByTestId('pulls.summary.link.open')).toHaveAttribute('href', all);
    expect(screen.getByTestId('pulls.summary.link.conflict')).toHaveAttribute('href', `${all}?state=conflict`);
    expect(screen.getByTestId('pulls.summary.link.untold')).toHaveAttribute('href', `${all}?state=untold`);
    expect(screen.getByTestId('pulls.summary.link.waiting')).toHaveAttribute('href', `${all}?auto=waiting`);
    expect(screen.getByTestId('pulls.summary.link.stale')).toHaveAttribute('href', `${all}?age=stale`);
    const more = screen.getByTestId('pulls.summary.show-all');
    expect(more).toHaveTextContent('12');
    expect(more).toHaveAttribute('href', all);
    // the states in words, the conflict with its tone
    expect(within(item(ref(2))).getByTestId('pulls.conflict')).toHaveTextContent('Conflict');
    expect(within(item(ref(2))).getByTestId('pulls.conflict.label')).toHaveAttribute('data-tone', 'bad');
    expect(within(item(ref(1))).getByTestId('pulls.conflict.label')).toHaveAttribute('data-tone', 'good');
    // a figure leads to the full list with its filter set
    fireEvent.click(screen.getByTestId('pulls.summary.link.conflict'));
    expect(await screen.findByTestId('pulls.all')).toBeInTheDocument();
    expect(router.state.location.search).toBe('?state=conflict');
    await waitFor(() => expect(shown()).toEqual(['o/r#2']));
    expect(screen.queryByTestId('pulls.all.count')).toBeNull();
  });

  it('shows the full list with its search, its filters and its three orders, and leads back', async () => {
    const t = await taskWorld();
    // the task's person is the user: every link follows it, except the one with a person of its own
    base(t, [taskRow(t, { task_id: TASK, assignee_id: t.me.id }) as TaskRow]);
    const items = await twelve(t);
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => ({ items, next_cursor: null }));
    const { router } = mount(t, SCREEN, `/o/${t.org}/w/${t.wg}/pulls/all`);
    expect(await screen.findByTestId('pulls.all.title')).toHaveTextContent('Open pull requests linked to tasks of');
    await waitFor(() => expect(shown()).toHaveLength(12));
    // the default order is the landing page's: what needs a person first
    expect(shown().slice(0, 5)).toEqual(['o/r#2', 'o/r#4', 'o/r#5', 'o/r#3', 'o/r#1']);
    expect(screen.getByTestId('pulls.all.count')).toHaveTextContent('12');
    // newest first: the hub's order
    fireEvent.change(screen.getByTestId('pulls.all.sort'), { target: { value: 'newest' } });
    await waitFor(() => expect(shown().slice(0, 3)).toEqual(['o/r#1', 'o/r#2', 'o/r#3']));
    expect(router.state.location.search).toBe('?sort=newest');
    // oldest first: the time of the link
    fireEvent.change(screen.getByTestId('pulls.all.sort'), { target: { value: 'oldest' } });
    await waitFor(() => expect(shown().slice(0, 2)).toEqual(['o/r#12', 'o/r#1']));
    expect(router.state.location.search).toBe('?sort=oldest');
    // the search matches the pull request's address
    fireEvent.change(screen.getByTestId('calm.filter.search'), { target: { value: '#12' } });
    await waitFor(() => expect(shown()).toEqual(['o/r#12']));
    fireEvent.click(screen.getByTestId('calm.filter.reset'));
    await waitFor(() => expect(shown()).toHaveLength(12));
    // the age and the responsible person stand in the bar; the state and auto-merge behind "More filters"
    const filter = (key: string, value: string) => {
      const find = () => screen.queryAllByTestId('calm.filter.select').find((node) => node.dataset.key === key);
      if (find() === undefined) fireEvent.click(screen.getByTestId('calm.filter.more'));
      fireEvent.change(find()!, { target: { value } });
    };
    filter('age', 'stale');
    await waitFor(() => expect(shown()).toEqual(['o/r#7']));
    expect(router.state.location.search).toContain('age=stale');
    filter('age', '');
    filter('person', 'mine');
    await waitFor(() => expect(shown()).toHaveLength(11));
    expect(shown()).not.toContain('o/r#8');
    filter('person', 'nobody');
    expect(await screen.findByTestId('pulls.all.none')).toBeInTheDocument();
    filter('person', t.me.id);
    await waitFor(() => expect(shown()).toHaveLength(11));
    filter('person', '');
    await waitFor(() => expect(shown()).toHaveLength(12));
    // the filters: the kept state, past the bound, none kept yet, and the hub's auto-merge state
    filter('state', 'untold');
    await waitFor(() => expect(shown()).toEqual(['o/r#4']));
    filter('state', 'unknown');
    await waitFor(() => expect(shown()).toEqual(['o/r#3']));
    filter('state', 'clean');
    await waitFor(() => expect(shown()).toHaveLength(10));
    filter('auto', 'stopped');
    await waitFor(() => expect(shown()).toEqual(['o/r#5']));
    filter('state', '');
    filter('auto', 'waiting');
    await waitFor(() => expect(shown()).toEqual(['o/r#6']));
    filter('auto', 'merging');
    expect(await screen.findByTestId('pulls.all.none')).toBeInTheDocument();
    // the way back to the landing page of the workgroup
    expect(screen.getByTestId('pulls.all.back')).toHaveAttribute('href', `/o/${t.org}/w/${t.wg}/pulls`);
    fireEvent.click(screen.getByTestId('pulls.all.back'));
    expect(await screen.findByTestId('pulls.screen')).toBeInTheDocument();
  });

  it('leads to the merged pull requests with reviews or fixes pending, which the hub lists on their own (ADR-1153)', async () => {
    const t = await taskWorld();
    base(t, [taskRow(t, { task_id: TASK }) as TaskRow]);
    const open = await sealedRow(t, { task: TASK, ref: { repo: 'o/r', number: 1 } });
    const owedRows = await Promise.all(
      [2, 3].map((number) => sealedRow(t, { task: TASK, ref: { repo: 'o/r', number } })),
    );
    const merged = { outcome: 'merged', outcome_at: ENDED_AT };
    const owed = (state: string) => ({ state, opened_at: ENDED_AT, fix: null });
    // the hub answers the open list and the list of the open obligations apart: a merged link is in the second only
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, (_body, target) =>
      target.includes('state=obligation')
        ? {
            items: [
              { ...owedRows[0]!, ...merged, obligation: owed('review') },
              { ...owedRows[1]!, ...merged, obligation: owed('fix') },
            ],
            next_cursor: null,
          }
        : { items: [open], next_cursor: null },
    );
    const { router } = mount(t, SCREEN, `/o/${t.org}/w/${t.wg}/pulls`);
    const link = await screen.findByTestId('pulls.obligations.link');
    expect(link).toHaveTextContent('Merged, reviews or fixes pending');
    expect(link).toHaveAttribute('href', `/o/${t.org}/w/${t.wg}/pulls/obligations`);
    await waitFor(() => expect(shown()).toEqual(['o/r#1']));
    fireEvent.click(link);
    expect(await screen.findByTestId('pulls.obligations.title')).toHaveTextContent('Merged pull requests of');
    expect(router.state.location.pathname).toBe(`/o/${t.org}/w/${t.wg}/pulls/obligations`);
    await waitFor(() => expect(shown()).toEqual(['o/r#2', 'o/r#3']));
    expect(explained('pulls.obligations.info')).toContain('Their tasks stay open until that is done.');
    // one workgroup and no failed read: nothing stands between the heading and the list
    expect(screen.queryByTestId('pulls.obligations.intro')).toBeNull();
    expect(screen.getAllByTestId('pulls.obligation.label').map((node) => node.dataset.state)).toEqual([
      'review',
      'fix',
    ]);
    // the hub makes both orders of the list
    const owedReads = () =>
      t.client
        .of(`GET /v1/workgroups/${t.wg}/pr-links`)
        .map((call) => Object.fromEntries(new URLSearchParams(call.target.split('?')[1])))
        .filter((query) => query.state === 'obligation');
    expect(owedReads().at(-1)).toMatchObject({ sort: 'newest', limit: '50' });
    fireEvent.change(screen.getByTestId('pulls.obligations.sort'), { target: { value: 'oldest' } });
    await waitFor(() => expect(owedReads().at(-1)).toMatchObject({ sort: 'oldest', limit: '50' }));
    await waitFor(() => expect(shown()).toEqual(['o/r#2', 'o/r#3']));
    // the search matches the pull request's address; the way back leads to the landing page
    fireEvent.change(screen.getByTestId('calm.filter.search'), { target: { value: '#3' } });
    await waitFor(() => expect(shown()).toEqual(['o/r#3']));
    expect(screen.getByTestId('pulls.obligations.back')).toHaveAttribute('href', `/o/${t.org}/w/${t.wg}/pulls`);
    fireEvent.click(screen.getByTestId('pulls.obligations.back'));
    expect(await screen.findByTestId('pulls.screen')).toBeInTheDocument();
  });

  it('says so when no merged pull request has reviews or fixes pending', async () => {
    const t = await taskWorld();
    base(t, [taskRow(t, { task_id: TASK }) as TaskRow]);
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => ({ items: [], next_cursor: null }));
    mount(t, SCREEN, `/o/${t.org}/w/${t.wg}/pulls/obligations`);
    expect(await screen.findByTestId('pulls.empty')).toHaveTextContent(
      'No merged pull request of this workgroup has reviews or fixes pending.',
    );
  });

  it('searches the merged pull requests, shows a failed "Load more" above them and leads to another workgroup', async () => {
    const t = await taskWorld();
    const one = await idOf('wg pulls obligations');
    await t.world.batch(t.ada, [{ type: 'wg_create', wg: one, epoch: 1 }]);
    setLog(t.store, t.org, t.world.log!);
    addKeys(t.store, t.org, t.world.held.get(t.me.id)!);
    base(t, [taskRow(t, { task_id: TASK }) as TaskRow]);
    t.client.on(`GET /v1/scopes/${one}/events`, () => ({ events: [], next_after: null, head: 0 }));
    const merged = {
      outcome: 'merged',
      outcome_at: ENDED_AT,
      obligation: { state: 'review', opened_at: ENDED_AT, fix: null },
    };
    const owed = { ...(await sealedRow(t, { task: TASK, ref: A })), ...merged };
    // a link without details (no sealed body): no address to search
    const bare = { ...(await sealedRow(t, { task: TASK, ref: B })), ...merged, tag: 'legacy-tag', sealed: null };
    const later = { ...(await sealedRow(t, { task: TASK, ref: { repo: 'o/r', number: 4 } })), ...merged };
    let fail = true;
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, (_body, target) => {
      if (!target.includes('cursor=')) return { items: [owed, bare], next_cursor: 'c1' };
      if (fail) throw new HubError('unavailable', 503);
      return { items: [later], next_cursor: null };
    });
    t.client.on(`GET /v1/workgroups/${one}/pr-links`, () => ({ items: [], next_cursor: null }));
    const { router } = mount(t, SCREEN, `/o/${t.org}/w/${t.wg}/pulls/obligations`);
    await waitFor(() => expect([...shown()].sort()).toEqual(['', 'Org/App#7']));
    // the search matches the address; the link without details has none
    fireEvent.change(screen.getByTestId('calm.filter.search'), { target: { value: '#7' } });
    await waitFor(() => expect(shown()).toEqual(['Org/App#7']));
    fireEvent.click(screen.getByTestId('calm.filter.reset'));
    await waitFor(() => expect(shown()).toHaveLength(2));
    // a failed further page stands above the rows already loaded, with "Try again"
    await waitFor(() => expect(screen.getByTestId('pulls.obligations.rows.older')).toBeEmptyDOMElement());
    readOn('pulls.obligations.rows');
    const failed = await screen.findByTestId('pulls.error.list');
    expect(failed).toHaveAttribute('data-code', 'unavailable');
    expect(within(screen.getByTestId('pulls.obligations.intro')).getByTestId('pulls.error.list')).toBe(failed);
    expect(shown()).toHaveLength(2);
    fail = false;
    fireEvent.click(screen.getByTestId('pulls.reload'));
    await waitFor(() => expect(screen.queryByTestId('pulls.error.list')).toBeNull());
    await waitFor(() => expect(screen.getByTestId('pulls.obligations.rows.older')).toBeEmptyDOMElement());
    readOn('pulls.obligations.rows');
    await waitFor(() => expect(shown()).toHaveLength(3));
    // the level bar of the workgroups the user reads leads to the same list of the other one
    const levels = within(screen.getByTestId('pulls.obligations.intro')).getAllByTestId('pulls.level');
    expect(levels.map((node) => node.dataset.wg)).toEqual([t.wg, one]);
    expect(levels[1]).toHaveAttribute('href', `/o/${t.org}/w/${one}/pulls/obligations`);
    fireEvent.click(levels[1]!);
    await waitFor(() => expect(router.state.location.pathname).toBe(`/o/${t.org}/w/${one}/pulls/obligations`));
    expect(await screen.findByTestId('pulls.empty')).toBeInTheDocument();
  });

  it('shows the "being unlocked" line in place of the merged pull requests while the key is missing', async () => {
    const t = await taskWorld();
    base(t, [taskRow(t, { task_id: TASK }) as TaskRow]);
    const owed = {
      ...(await sealedRow(t, { task: TASK, ref: A })),
      outcome: 'merged',
      outcome_at: ENDED_AT,
      obligation: { state: 'fix', opened_at: ENDED_AT, fix: null },
    };
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => ({ items: [owed], next_cursor: null }));
    const reads = () => t.client.of(`GET /v1/workgroups/${t.wg}/pr-links`).length;
    const keys = t.store.getState().orgs.byId[t.org]!.keys;
    const setKeys = (value: typeof keys) =>
      t.store.update('orgs', (orgs) => ({
        ...orgs,
        byId: { ...orgs.byId, [t.org]: { ...orgs.byId[t.org]!, keys: value } },
      }));
    act(() => {
      setKeys(new Map());
      setQueue(t.store, t.org, { running: null, waiting: 0, last: { name: 'catch-up', ok: true, code: null, at: 1 } });
    });
    mount(t, SCREEN, `/o/${t.org}/w/${t.wg}/pulls/obligations`);
    expect(await screen.findByTestId('unlocking')).toBeInTheDocument();
    expect(screen.getByTestId('pulls.obligations.title')).toBeInTheDocument();
    expect(screen.getByTestId('pulls.obligations.back')).toBeInTheDocument();
    expect(screen.queryByTestId('pulls.item')).toBeNull();
    // nothing is read without the key
    expect(reads()).toBe(0);
    act(() => setKeys(keys));
    expect(await screen.findByTestId('pulls.item')).toHaveAttribute('data-pull', 'Org/App#7');
    expect(screen.queryByTestId('unlocking')).toBeNull();
    expect(screen.getByTestId('pulls.obligation.label')).toHaveAttribute('data-state', 'fix');
  });

  it("counts every open pull request with the hub's figures, not only the loaded page", async () => {
    // the owner's order of 2026-12-14: no "of the pull requests loaded so far" while the hub sends its figures
    const t = await taskWorld();
    base(t, [taskRow(t, { task_id: TASK }) as TaskRow]);
    const items = await twelve(t);
    const counts = { open: 250, conflict: 4, untold: 3, waiting: 2, stale: 0 };
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => ({ items, next_cursor: 'c1', counts }));
    mount(t, SCREEN, `/o/${t.org}/w/${t.wg}/pulls`);
    await waitFor(() => expect(screen.getAllByTestId('pulls.item')).toHaveLength(10));
    const figure = (id: string) => screen.getByTestId(`pulls.summary.figure.${id}`);
    expect(figure('open')).toHaveTextContent(/Open\s*250/);
    expect(figure('open')).not.toHaveTextContent('loaded so far');
    expect(figure('conflict')).toHaveTextContent(/With a conflict\s*4/);
    expect(figure('untold')).toHaveTextContent(/Not told or not read\s*3/);
    expect(figure('waiting')).toHaveTextContent(/Auto-merge waiting\s*2/);
    // none older than 24 hours: the goal, in no bad tone
    expect(figure('stale')).toHaveTextContent(/Older than 24 h\s*0/);
    expect(figure('stale')).toHaveTextContent('should be 0');
    expect(figure('stale').querySelector('[data-tone="bad"]')).toBeNull();
  });

  it('reads every page while a filter or "Oldest first" is set, so the old ones on the last page are found', async () => {
    // Review 1, defect 1: the hub lists newest first; the pull requests older than 24 hours stand on its last pages
    const t = await taskWorld();
    base(t, [taskRow(t, { task_id: TASK }) as TaskRow]);
    const items = await twelve(t);
    const asked: string[] = [];
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, (_body, target) => {
      asked.push(target);
      if (!target.includes('cursor=')) return { items: items.slice(0, 6), next_cursor: 'c1' };
      return { items: items.slice(6), next_cursor: null };
    });
    const { router } = mount(t, SCREEN, `/o/${t.org}/w/${t.wg}/pulls/all`);
    await waitFor(() => expect(shown()).toHaveLength(6));
    // without a filter the page waits for "Load more"
    expect(asked).toHaveLength(1);
    await act(() => router.navigate(`/o/${t.org}/w/${t.wg}/pulls/all?age=stale`));
    await waitFor(() => expect(shown()).toEqual(['o/r#7']));
    expect(asked).toHaveLength(2);
    expect(screen.queryByTestId('pulls.all.count')).toBeNull();
  });

  it('says that no linked pull request is without a person, and asks the hub for none', async () => {
    const t = await taskWorld();
    base(t, []);
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => ({ items: [], next_cursor: null }));
    const features = { pulls_one_page: true, pulls_stale_by_person: true };
    t.store.update('config', (config) => ({ ...config, config: { ...config.config, features } as never }));
    mount(t, SCREEN, `/o/${t.org}/w/${t.wg}/pulls/all?person=none`);
    expect(await screen.findByTestId('pulls.list.nobody')).toBeVisible();
    expect(t.client.of(`GET /v1/workgroups/${t.wg}/pr-links`)).toHaveLength(0);
  });

  it('names a person of the address who is no member, never by the ID (C9, Review 2)', async () => {
    const t = await taskWorld();
    base(t, [taskRow(t, { task_id: TASK, assignee_id: t.me.id }) as TaskRow]);
    const items = await twelve(t);
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => ({ items, next_cursor: null }));
    mount(t, SCREEN, `/o/${t.org}/w/${t.wg}/pulls/all?person=${SOMEONE}`);
    await waitFor(() => expect(shown()).toEqual(['o/r#8']));
    const chips = screen.getByTestId('calm.filter.chips');
    expect(chips).toHaveTextContent('Responsible');
    expect(chips).not.toHaveTextContent(SOMEONE);
  });

  it('renders at most PULLS_MAX_ROWS rows of the full list, below the window of a table (KOR-35)', async () => {
    const t = await taskWorld();
    base(t, [taskRow(t, { task_id: TASK }) as TaskRow]);
    const items: Record<string, unknown>[] = [];
    for (let number = 1; number <= PULLS_MAX_ROWS + 50; number += 1)
      items.push({ ...(await sealedRow(t, { task: TASK, ref: ref(number) })), watch: kept('clean') });
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => ({ items, next_cursor: null }));
    mount(t, SCREEN, `/o/${t.org}/w/${t.wg}/pulls/all`);
    await waitFor(() => expect(shown().length).toBeGreaterThan(0));
    // a pull request row is heavy: four pages of 25, not the 200 of a table
    expect(PULLS_MAX_ROWS).toBe(100);
    let moves = 0;
    while (screen.queryByTestId('pulls.all.rows.older') !== null && moves < 10) {
      readOn('pulls.all.rows');
      moves += 1;
      expect(shown().length).toBeLessThanOrEqual(PULLS_MAX_ROWS);
    }
    expect(shown()).toHaveLength(PULLS_MAX_ROWS);
    expect(screen.getByTestId('pulls.all.rows')).toHaveAttribute('data-shown', String(PULLS_MAX_ROWS));
    // 150 sealed links and a window of 100 rendered rows per move take longer than the default bound in jsdom
  }, 30_000);

  it('shows ten links on the task tab and at most PULLS_MAX_ROWS rows on their list page (KOR-35)', async () => {
    const t = await taskWorld();
    base(t, [taskRow(t, { task_id: TASK }) as TaskRow]);
    const items: Record<string, unknown>[] = [];
    for (let number = 1; number <= PULLS_MAX_ROWS + 50; number += 1)
      items.push({ ...(await sealedRow(t, { task: TASK, ref: ref(number) })), watch: kept('clean') });
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => ({ items, next_cursor: null, total: items.length }));
    const { router } = mount(
      t,
      [
        { path: '/o/:org/t/:task', element: <PullsTab orgId={t.org} taskId={TASK} /> },
        { path: '/o/:org/t/:task/pulls/linked', element: <TaskPullsScreen /> },
      ],
      `/o/${t.org}/t/${TASK}`,
    );
    await waitFor(() => expect(shown()).toHaveLength(10));
    fireEvent.click(screen.getByRole('link', { name: /^Show all/ }));
    expect(router.state.location.pathname).toBe(`/o/${t.org}/t/${TASK}/pulls/linked`);
    await waitFor(() => expect(shown().length).toBeGreaterThan(10));
    let moves = 0;
    while (screen.queryByTestId('task.pulls.page.rows.older') !== null && moves < 10) {
      readOn('task.pulls.page.rows');
      moves += 1;
      expect(shown().length).toBeLessThanOrEqual(PULLS_MAX_ROWS);
    }
    expect(moves).toBeGreaterThan(0);
    expect(screen.getByTestId('task.pulls.page.rows')).toHaveAttribute('data-shown', String(PULLS_MAX_ROWS));
    // as above: longer than the default bound in jsdom
  }, 30_000);

  it("says a failed further page above the rows of the task's list page and reads the list again", async () => {
    const t = await taskWorld();
    base(t, [taskRow(t, { task_id: TASK }) as TaskRow]);
    const items = await twelve(t);
    let fail = true;
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, (_body, target) => {
      if (!target.includes('cursor=')) return { items: items.slice(0, 6), next_cursor: 'c1' };
      if (fail) throw new HubError('unavailable', 503);
      return { items: items.slice(6), next_cursor: null };
    });
    mount(
      t,
      [{ path: '/o/:org/t/:task/pulls/linked', element: <TaskPullsScreen /> }],
      `/o/${t.org}/t/${TASK}/pulls/linked`,
    );
    await waitFor(() => expect(shown()).toHaveLength(6));
    await waitFor(() => readOn('task.pulls.page.rows'));
    const failed = await screen.findByTestId('pulls.error.list');
    expect(failed).toHaveAttribute('data-code', 'unavailable');
    expect(shown()).toHaveLength(6);
    fail = false;
    fireEvent.click(within(failed).getByTestId('pulls.reload'));
    await waitFor(() => expect(screen.queryByTestId('pulls.error.list')).toBeNull());
    // the end counts once the list is read again
    await waitFor(() => {
      if (shown().length < 12) readOn('task.pulls.page.rows');
      expect(shown()).toHaveLength(12);
    });
  });

  it("finds a link on the task's list page by its address, never one without details", async () => {
    const t = await taskWorld();
    base(t, [taskRow(t, { task_id: TASK }) as TaskRow]);
    const own = await sealedRow(t, { task: TASK, ref: A });
    // a link of an older runner: the hub holds no body of it
    const bare = { ...(await sealedRow(t, { task: TASK, ref: B })), tag: 'legacy-tag', sealed: null };
    let answer: Record<string, unknown> = { next_cursor: null };
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => ({ items: [own, bare], ...answer }));
    mount(
      t,
      [{ path: '/o/:org/t/:task/pulls/linked', element: <TaskPullsScreen /> }],
      `/o/${t.org}/t/${TASK}/pulls/linked`,
    );
    await waitFor(() => expect(shown()).toHaveLength(2));
    // without a stored total of the hub there is no number, and never that of the rows it holds
    expect(screen.queryByTestId('task.pulls.page.total')).toBeNull();
    expect(screen.queryByTestId('task.pulls.page.count')).toBeNull();
    // the hub's two orders by time: the page orders nothing itself
    const sort = screen.getByTestId('task.pulls.page.sort');
    expect([...sort.querySelectorAll('option')].map((option) => option.value)).toEqual(['newest', 'oldest']);
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: '#7' } });
    await waitFor(() => expect(shown()).toEqual(['Org/App#7']));
    expect(screen.queryByTestId('task.pulls.page.count')).toBeNull();
    // the stored total stands as the hub sent it; one that is behind the rows, or equal to them while there are more, not
    for (const [total, next, said] of [
      [2, null, '2 in total'],
      [7, 'c', '7 in total'],
      [1, null, null],
      [2, 'c', null],
    ] as const) {
      cleanup();
      answer = { next_cursor: next, total };
      mount(
        t,
        [{ path: '/o/:org/t/:task/pulls/linked', element: <TaskPullsScreen /> }],
        `/o/${t.org}/t/${TASK}/pulls/linked`,
      );
      await waitFor(() => expect(shown()).toHaveLength(2));
      if (said === null) await waitFor(() => expect(screen.queryByTestId('task.pulls.page.total')).toBeNull());
      else await waitFor(() => expect(screen.getByTestId('task.pulls.page.total')).toHaveTextContent(said));
      expect(screen.queryByTestId('task.pulls.page.count')).toBeNull();
    }
  });

  it('reads every page for "Oldest first"', async () => {
    const t = await taskWorld();
    base(t, [taskRow(t, { task_id: TASK }) as TaskRow]);
    const items = await twelve(t);
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, (_body, target) =>
      target.includes('cursor=')
        ? { items: items.slice(6), next_cursor: null }
        : { items: items.slice(0, 6), next_cursor: 'c1' },
    );
    mount(t, SCREEN, `/o/${t.org}/w/${t.wg}/pulls/all?sort=oldest`);
    await waitFor(() => expect(shown()).toHaveLength(12));
    expect(shown()[0]).toBe('o/r#12');
  });

  it("reads the hub's figures anew after an unlink on the page", async () => {
    // Review 1, defect 2: the figures follow an unlink, and they are the hub's (the client computes none)
    const t = await taskWorld();
    base(t, [taskRow(t, { task_id: TASK }) as TaskRow]);
    const own = { ...(await sealedRow(t, { task: TASK, ref: A, linkedBy: t.me.id })), stale: true };
    let linked = true;
    const asked: string[] = [];
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, (_body, target) => {
      asked.push(target);
      return linked
        ? { items: [own], next_cursor: null, counts: { open: 40, conflict: 0, untold: 0, waiting: 0, stale: 1 } }
        : { items: [], next_cursor: null, counts: { open: 39, conflict: 0, untold: 0, waiting: 0, stale: 0 } };
    });
    t.client.on(`DELETE /v1/workgroups/${t.wg}/pr-links/1/${own.tag}`, () => {
      linked = false;
      return { deleted: true };
    });
    mount(t, SCREEN, `/o/${t.org}/w/${t.wg}/pulls`);
    const figure = (id: string) => screen.getByTestId(`pulls.summary.figure.${id}`);
    await waitFor(() => expect(figure('open')).toHaveTextContent(/Open\s*40/));
    expect(figure('stale')).toHaveTextContent(/Older than 24 h\s*1/);
    fireEvent.click(within(item(A)).getByTestId('pulls.actions.more'));
    fireEvent.click(await screen.findByTestId('pulls.unlink'));
    await waitFor(() => expect(figure('open')).toHaveTextContent(/Open\s*39/));
    expect(figure('stale')).toHaveTextContent(/Older than 24 h\s*0/);
    // one read of a single row for the figures
    expect(asked.at(-1)).toContain('limit=1');
  });

  it('names who is responsible for the pull requests older than 24 h, each a way to exactly their rows', async () => {
    // PR-STALE-BY-PERSON: the hub's numbers per person in its order, adding up to the figure; the rows carry the
    // hub's person of each link, so the filtered full list holds exactly the counted ones
    const t = await taskWorld();
    base(t, [taskRow(t, { task_id: TASK, assignee_id: t.me.id }) as TaskRow]);
    const items = (await twelve(t)).map((row, index) => ({
      ...row,
      person_id: index < 6 ? SOMEONE : t.me.id,
      stale: index < 3 || index === 6,
    }));
    const counts = { open: 12, conflict: 1, untold: 1, waiting: 1, stale: 4 };
    const twoPeople = [
      { person_id: SOMEONE, count: 3 },
      { person_id: t.me.id, count: 1 },
    ];
    let answer: Record<string, unknown> | Error = { items, next_cursor: null, counts, stale_people: twoPeople };
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => {
      if (answer instanceof Error) throw answer;
      return answer;
    });
    const { router } = mount(t, SCREEN, `/o/${t.org}/w/${t.wg}/pulls`);
    const block = await screen.findByTestId('pulls.stale.people');
    // closed until asked for (C6); the address opens it, so a link leads to it
    expect(block).toHaveAttribute('data-open', 'false');
    expect(block).toHaveTextContent('By responsible person');
    expect(within(block).queryByTestId('pulls.stale.people.table')).toBeNull();
    fireEvent.click(within(block).getByTestId('pulls.stale.people.toggle'));
    expect(router.state.location.search).toBe('?people=1');
    const rows = within(block).getAllByTestId('pulls.stale.people.table.row');
    expect(rows.map((row) => within(row).getByTestId('pulls.stale.people.link').dataset.person)).toEqual([
      SOMEONE,
      t.me.id,
    ]);
    expect(rows.map((row) => row.querySelector('[data-column="count"]')!.textContent)).toEqual(['3', '1']);
    // named as the rows name them, never by the ID (C9)
    expect(block).not.toHaveTextContent(SOMEONE);
    const all = `/o/${t.org}/w/${t.wg}/pulls/all`;
    const link = within(rows[0]!).getByTestId('pulls.stale.people.link');
    expect(link).toHaveAttribute('href', `${all}?age=stale&person=${SOMEONE}`);
    // the calm overview block (`Overview`) holds the table; "Show all {n}" only beyond ten
    expect(within(block).getByTestId('pulls.stale.people.overview')).toContainElement(rows[0]!);
    expect(within(block).queryByTestId('pulls.stale.people.overview.show-all')).toBeNull();
    fireEvent.click(link);
    expect(await screen.findByTestId('pulls.all')).toBeInTheDocument();
    expect(router.state.location.search).toBe(`?age=stale&person=${SOMEONE}`);
    await waitFor(() => expect(shown().sort()).toEqual(['o/r#1', 'o/r#2', 'o/r#3']));
    await act(() => router.navigate(`${all}?age=stale&person=${t.me.id}`));
    await waitFor(() => expect(shown()).toEqual(['o/r#7']));
    // more than ten persons: the first ten and "Show all 23" to the sub-page of every person (C3, C4)
    const many = Array.from({ length: 23 }, (_, index) => ({
      person_id: index === 22 ? t.me.id : `0190f000-0000-7000-8000-0000000001${String(index).padStart(2, '0')}`,
      count: 30 - index,
    }));
    answer = { items, next_cursor: null, counts: { ...counts, open: 1000, stale: 465 }, stale_people: many };
    await act(() => router.navigate(`/o/${t.org}/w/${t.wg}/pulls?people=1`));
    const tableRows = () =>
      within(screen.getByTestId('pulls.stale.people')).getAllByTestId('pulls.stale.people.table.row');
    await waitFor(() => expect(tableRows()).toHaveLength(10));
    const every = screen.getByTestId('pulls.stale.people.overview.show-all');
    expect(every).toHaveTextContent('23');
    expect(every).toHaveAttribute('href', `/o/${t.org}/w/${t.wg}/pulls/people`);
    fireEvent.click(every);
    // the sub-page: every person of the hub's answer in its order, with its number, each a way to their rows
    expect(await screen.findByTestId('pulls.people.title')).toHaveTextContent('older than 24 h by responsible person');
    const people = () => screen.getAllByTestId('pulls.people.row');
    await waitFor(() => expect(people()).toHaveLength(23));
    expect(people().map((row) => row.dataset.person)).toEqual(many.map((entry) => entry.person_id));
    expect(within(people()[0]!).getByTestId('pulls.people.number')).toHaveTextContent('30');
    expect(within(people()[22]!).getByTestId('pulls.people.link')).toHaveAttribute(
      'href',
      `${all}?age=stale&person=${t.me.id}`,
    );
    expect(screen.getByTestId('pulls.people.count')).toHaveAttribute('data-count', '23');
    expect(screen.getByTestId('pulls.people.back')).toHaveAttribute('href', `/o/${t.org}/w/${t.wg}/pulls`);
    // "By name" orders by the names the rows show: the named member, last in the hub's order, before the 22 persons
    // whose name is not known
    act(() => names(t as never, { [t.me.id]: 'Aaron' }, {}));
    fireEvent.change(screen.getByTestId('pulls.people.sort'), { target: { value: 'name' } });
    expect(router.state.location.search).toBe('?sort=name');
    await waitFor(() => expect(people()[0]!.dataset.person).toBe(t.me.id));
    expect(within(people()[0]!).getByTestId('pulls.people.link')).toHaveTextContent('Aaron');
    // the search matches the names
    fireEvent.change(screen.getByTestId('calm.filter.search'), { target: { value: 'Aaron' } });
    await waitFor(() => expect(people().map((row) => row.dataset.person)).toEqual([t.me.id]));
    fireEvent.change(screen.getByTestId('calm.filter.search'), { target: { value: 'nobody by this name' } });
    expect(await screen.findByTestId('pulls.people.none')).toBeInTheDocument();
    // no pull request older than 24 hours (an empty breakdown): no person has one
    answer = { items, next_cursor: null, counts: { ...counts, stale: 0 }, stale_people: [] };
    await act(() => router.navigate(`/o/${t.org}/w/${t.wg}/pulls`));
    await act(() => router.navigate(`/o/${t.org}/w/${t.wg}/pulls/people`));
    expect(await screen.findByTestId('pulls.people.empty')).toHaveTextContent('No person has an open pull request');
    expect(screen.queryByTestId('pulls.people.unavailable')).toBeNull();
    // a hub with the feature off (or an older one) sends no breakdown although 4 are old: the page says it has none
    // and leads back - it never claims that no person has one
    answer = { items, next_cursor: null, counts };
    await act(() => router.navigate(`/o/${t.org}/w/${t.wg}/pulls`));
    await act(() => router.navigate(`/o/${t.org}/w/${t.wg}/pulls/people`));
    const unavailable = await screen.findByTestId('pulls.people.unavailable');
    expect(unavailable).toHaveTextContent('The breakdown by responsible person is not available here.');
    expect(screen.queryByTestId('pulls.people.empty')).toBeNull();
    expect(within(unavailable).getByTestId('pulls.people.unavailable.back')).toHaveAttribute(
      'href',
      `/o/${t.org}/w/${t.wg}/pulls`,
    );
    // a failed read is said with "Try again", never as "no person"
    answer = new HubError('unavailable', 503);
    await act(() => router.navigate(`/o/${t.org}/w/${t.wg}/pulls`));
    await act(() => router.navigate(`/o/${t.org}/w/${t.wg}/pulls/people`));
    expect(await screen.findByTestId('pulls.error.list')).toHaveAttribute('data-code', 'unavailable');
    expect(screen.queryByTestId('pulls.people.empty')).toBeNull();
    expect(screen.queryByTestId('pulls.people.unavailable')).toBeNull();
    // none older than 24 hours, or a hub with the feature off: no table, the page as before
    const reopen = async (next: Record<string, unknown>) => {
      answer = next;
      await act(() => router.navigate(`${all}`));
      await act(() => router.navigate(`/o/${t.org}/w/${t.wg}/pulls`));
    };
    for (const next of [
      { items, next_cursor: null, counts: { ...counts, stale: 0 }, stale_people: [] },
      { items, next_cursor: null, counts },
    ]) {
      await reopen({ items, next_cursor: null, counts, stale_people: twoPeople });
      expect(await screen.findByTestId('pulls.stale.people')).toBeInTheDocument();
      await reopen(next);
      await waitFor(() => expect(screen.queryByTestId('pulls.stale.people')).toBeNull());
      expect(screen.getAllByTestId('pulls.item')).toHaveLength(10);
    }
    // a malformed breakdown refuses the answer
    await reopen({ items, next_cursor: null, counts, stale_people: [{ person_id: SOMEONE, count: 0 }] });
    expect(await screen.findByTestId('pulls.error.list')).toHaveAttribute('data-code', 'unavailable');
  });

  it('offers no "nobody" while the hub names the person of every row (PR-STALE-BY-PERSON)', async () => {
    const t = await taskWorld();
    base(t, [taskRow(t, { task_id: TASK }) as TaskRow]);
    const items = (await twelve(t)).map((row) => ({ ...row, person_id: t.me.id }));
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => ({ items, next_cursor: null }));
    const feature = (on: boolean) =>
      act(() =>
        t.store.update('config', (config) => ({
          ...config,
          config: { ...config.config, features: { pulls_stale_by_person: on } } as never,
        })),
      );
    const select = () => screen.queryAllByTestId('calm.filter.select').find((node) => node.dataset.key === 'person');
    const choices = () => [...select()!.querySelectorAll('option')].map((option) => option.value);
    feature(true);
    mount(t, SCREEN, `/o/${t.org}/w/${t.wg}/pulls/all`);
    await waitFor(() => expect(shown()).toHaveLength(12));
    if (select() === undefined) fireEvent.click(screen.getByTestId('calm.filter.more'));
    expect(choices()).toContain('mine');
    expect(choices()).not.toContain('nobody');
    feature(false);
    await waitFor(() => expect(choices()).toContain('nobody'));
  });

  it('takes an older address with "nobody" as no filter while the hub names the person of every row', async () => {
    const t = await taskWorld();
    base(t, [taskRow(t, { task_id: TASK }) as TaskRow]);
    const items = (await twelve(t)).map((row) => ({ ...row, person_id: t.me.id }));
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => ({ items, next_cursor: null }));
    act(() =>
      t.store.update('config', (config) => ({
        ...config,
        config: { ...config.config, features: { pulls_stale_by_person: true } } as never,
      })),
    );
    const { router } = mount(t, SCREEN, `/o/${t.org}/w/${t.wg}/pulls/all?person=nobody&sort=newest`);
    // the value leaves the address, the other keys stay; every row shows and no chip stands without a choice
    await waitFor(() => expect(router.state.location.search).toBe('?sort=newest'));
    await waitFor(() => expect(shown()).toHaveLength(12));
    expect(screen.queryAllByTestId('calm.filter.chip')).toHaveLength(0);
  });

  it('refuses a list answer with malformed figures', async () => {
    const t = await taskWorld();
    base(t, [taskRow(t, { task_id: TASK }) as TaskRow]);
    const items = await twelve(t);
    const counts = { open: 1, conflict: 4, untold: 0, waiting: 0, stale: 0 };
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => ({ items, next_cursor: null, counts }));
    mount(t, SCREEN, `/o/${t.org}/w/${t.wg}/pulls`);
    expect(await screen.findByTestId('pulls.error.list')).toHaveAttribute('data-code', 'unavailable');
  });

  it('shows the age and the responsible person of a row, and a writer changes the person by hand', async () => {
    const t = await taskWorld();
    base(t, [taskRow(t, { task_id: TASK, assignee_id: t.me.id }) as TaskRow]);
    const own = { ...(await sealedRow(t, { task: TASK, ref: A })), stale: true, assignee_id: null, opened_known: true };
    const linked = {
      ...(await sealedRow(t, { task: TASK, ref: B, linkedBy: t.me.id })),
      stale: false,
      assignee_id: SOMEONE,
    };
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => ({ items: [own, linked], next_cursor: null }));
    const put = vi.fn((body: unknown) => body);
    t.client.on(`PUT /v1/workgroups/${t.wg}/pr-links/1/${own.tag}/assignee`, (body) => put(body));
    mount(t, SCREEN, `/o/${t.org}/w/${t.wg}/pulls/all`);
    await waitFor(() => expect(item(A)).toBeDefined());
    const row = item(A);
    // the age: "Opened" where the hub knows the opening, else "Linked". The time alone says how old it is: no badge repeats
    // the filter "Age"
    const age = within(row).getByTestId('pulls.age');
    expect(age).toHaveTextContent(/^Opened/);
    expect(row).not.toHaveTextContent('Older than');
    expect(within(item(B)).getByTestId('pulls.age')).toHaveTextContent(/^Linked/);
    // a person set by hand who is no member any more is still named and stays the chosen value
    expect(within(item(B)).getByTestId('pulls.person')).toHaveAttribute('data-person', SOMEONE);
    expect(within(item(B)).getByTestId('pulls.person')).toHaveAttribute('data-own', 'yes');
    fireEvent.click(within(item(B)).getByTestId('pulls.details.toggle'));
    expect(within(item(B)).getByTestId('pulls.person.select')).toHaveValue(SOMEONE);
    // the responsible person follows the task's person
    const person = within(row).getByTestId('pulls.person');
    await waitFor(() => expect(person).toHaveAttribute('data-person', t.me.id));
    expect(person).toHaveAttribute('data-own', 'no');
    // a writer sets another person in the details; the hub's answer enters the row
    fireEvent.click(within(row).getByTestId('pulls.details.toggle'));
    const select = within(row).getByTestId('pulls.person.select');
    expect(select).toHaveValue('');
    fireEvent.change(select, { target: { value: t.me.id } });
    expect(await within(row).findByTestId('pulls.person.saved')).toHaveTextContent('Saved');
    expect(put).toHaveBeenCalledWith({ assignee_id: t.me.id });
    await waitFor(() => expect(within(item(A)).getByTestId('pulls.person')).toHaveAttribute('data-own', 'yes'));
    // "As the task" returns it to the task's person
    t.client.on(`PUT /v1/workgroups/${t.wg}/pr-links/1/${own.tag}/assignee`, () => ({ assignee_id: null }));
    fireEvent.change(within(item(A)).getByTestId('pulls.person.select'), { target: { value: '' } });
    await waitFor(() => expect(within(item(A)).getByTestId('pulls.person')).toHaveAttribute('data-own', 'no'));
    // a refusal is said in the row
    t.client.on(`PUT /v1/workgroups/${t.wg}/pr-links/1/${own.tag}/assignee`, () => {
      throw new HubError('forbidden', 403);
    });
    fireEvent.change(within(item(A)).getByTestId('pulls.person.select'), { target: { value: t.me.id } });
    expect(await within(item(A)).findByTestId('pulls.person.error')).toHaveAttribute('data-code', 'forbidden');
    // an answer of another form is refused
    t.client.on(`PUT /v1/workgroups/${t.wg}/pr-links/1/${own.tag}/assignee`, () => ({ assignee_id: 'someone' }));
    fireEvent.change(within(item(A)).getByTestId('pulls.person.select'), { target: { value: t.me.id } });
    await waitFor(() =>
      expect(within(item(A)).getByTestId('pulls.person.error')).toHaveAttribute('data-code', 'unavailable'),
    );
  });

  it('says "nobody" for a link whose task opener can never be known, and "being read" before', async () => {
    const t = await taskWorld();
    const THIRD = '0190f000-0000-7000-8000-000000000003';
    // TASK: its task.meta is read and its author is no member of the log - nobody, ever (`attributionOf`);
    // THIRD: its opener is not read yet; OTHER: its row cannot be read
    base(t, [taskRow(t, { task_id: TASK }) as TaskRow, taskRow(t, { task_id: THIRD }) as TaskRow]);
    putEvents(t.store, t.wg, [
      {
        org: t.org,
        scopeId: t.wg,
        scopeSeq: 1,
        receivedAt: null,
        event: { header: { id: 'm1' } },
        status: 'verified',
        code: null,
        header: { id: 'm1', kind: 'task.meta', task: TASK, author: SOMEONE, ts: '2026-12-12T00:00:00.000Z' },
        body: { title: 'a task' },
      } as EventEntry,
    ]);
    const nobody = await sealedRow(t, { task: TASK, ref: A });
    const pending = await sealedRow(t, { task: THIRD, ref: B });
    const unread = await sealedRow(t, { task: OTHER, ref: { repo: 'Org/App', number: 9 } });
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => ({ items: [nobody, pending, unread], next_cursor: null }));
    t.client.on(`GET /v1/tasks/${OTHER}`, () => {
      throw new HubError('not_found', 404);
    });
    mount(t, SCREEN, `/o/${t.org}/w/${t.wg}/pulls/all?person=nobody`);
    await screen.findByTestId('pulls.all');
    // only the link whose person can never be known is "nobody"; one not read yet passes no person filter
    await waitFor(() =>
      expect(screen.getAllByTestId('pulls.item').map((node) => node.dataset.pull)).toEqual(['Org/App#7']),
    );
    expect(within(item(A)).getByTestId('pulls.person')).toHaveTextContent('Responsible: nobody');
    fireEvent.click(screen.getByTestId('calm.filter.reset'));
    await waitFor(() => expect(screen.getAllByTestId('pulls.item')).toHaveLength(3));
    expect(within(item(B)).getByTestId('pulls.person')).toHaveAttribute('data-person', 'pending');
    expect(within(item(B)).getByTestId('pulls.person')).toHaveTextContent('being read');
  });

  it('shows a failed "Load more" of the full list above the rows it loaded, with "Try again"', async () => {
    // Review 2, defect 2: the failure of a further page must not hide behind the rows read before
    const t = await taskWorld();
    base(t, [taskRow(t, { task_id: TASK }) as TaskRow]);
    const first = await sealedRow(t, { task: TASK, ref: A });
    const second = await sealedRow(t, { task: TASK, ref: B });
    let fail = true;
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, (_body, target) => {
      if (!target.includes('cursor=')) return { items: [first], next_cursor: 'c1' };
      if (fail) throw new HubError('unavailable', 503);
      return { items: [second], next_cursor: null };
    });
    mount(t, SCREEN, `/o/${t.org}/w/${t.wg}/pulls/all`);
    await screen.findByTestId('pulls.item');
    await waitFor(() => expect(screen.getByTestId('pulls.all.rows.older')).toBeEmptyDOMElement());
    readOn('pulls.all.rows');
    const failed = await screen.findByTestId('pulls.error.list');
    expect(failed).toHaveAttribute('data-code', 'unavailable');
    expect(within(screen.getByTestId('pulls.all.intro')).getByTestId('pulls.error.list')).toBe(failed);
    expect(screen.getAllByTestId('pulls.item')).toHaveLength(1);
    // "Try again" reads the list anew
    fail = false;
    fireEvent.click(screen.getByTestId('pulls.reload'));
    await waitFor(() => expect(screen.queryByTestId('pulls.error.list')).toBeNull());
    // the first page is read anew; the list reads on once that read is done
    await waitFor(() => expect(screen.getByTestId('pulls.all.rows.older')).toBeEmptyDOMElement());
    readOn('pulls.all.rows');
    await waitFor(() => expect(screen.getAllByTestId('pulls.item')).toHaveLength(2));
  });

  it('shows the word "Open" in the task tab, which lists every link of its task, and hides it in the open list', async () => {
    // Review 2, defect 3
    const t = await taskWorld();
    base(t, [taskRow(t, { task_id: TASK }) as TaskRow]);
    const link = await sealedRow(t, { task: TASK, ref: A });
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => ({ items: [link], next_cursor: null }));
    statuses(t, [[A, ready(A)]]);
    mount(t, [{ path: '/o/:org/t/:task', element: <PullsTab orgId={t.org} taskId={TASK} /> }], `/o/${t.org}/t/${TASK}`);
    const tabState = await within(await screen.findByTestId('task.pulls')).findByTestId('pulls.state');
    expect(tabState).toHaveTextContent('Open');
    expect(tabState).not.toHaveClass('sr-only');
    cleanup();
    mount(t, SCREEN, `/o/${t.org}/w/${t.wg}/pulls`);
    const listState = await within(await screen.findByTestId('pulls.item')).findByTestId('pulls.state');
    expect(listState).toHaveTextContent('Open');
    expect(listState).toHaveClass('sr-only');
  });

  it('says Task and Workgroup in German, never Aufgabe or Arbeitsgruppe (C10, D-796-2)', () => {
    // Review 1, defect 1: the measured defect of WP-6, "Aufgabe" and "Arbeitsgruppe" beside "Task" and "Workgroup"
    const old = Object.entries(pullsDe as Record<string, string>).filter(([, text]) =>
      /Aufgabe|Arbeitsgruppe/.test(text),
    );
    expect(old).toEqual([]);
    expect(Object.keys(pullsDe).sort()).toEqual(Object.keys(pullsEn).sort());
  });

  it('offers no link and shows the "being unlocked" line while the key of the workgroup is missing', async () => {
    // Review 1, defect 3: a link is sealed with the key of the current epoch, so "Link a pull request" waits for it
    const t = await taskWorld();
    base(t, [taskRow(t, { task_id: TASK }) as TaskRow]);
    const link = await sealedRow(t, { task: TASK, ref: A });
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => ({ items: [link], next_cursor: null }));
    const reads = () => t.client.of(`GET /v1/workgroups/${t.wg}/pr-links`).length;
    const keys = t.store.getState().orgs.byId[t.org]!.keys;
    const setKeys = (value: typeof keys) =>
      t.store.update('orgs', (orgs) => ({
        ...orgs,
        byId: { ...orgs.byId, [t.org]: { ...orgs.byId[t.org]!, keys: value } },
      }));
    act(() => {
      setKeys(new Map());
      setQueue(t.store, t.org, { running: null, waiting: 0, last: { name: 'catch-up', ok: true, code: null, at: 1 } });
    });
    const { router } = mount(t, SCREEN, `/o/${t.org}/w/${t.wg}/pulls`);
    expect(await screen.findByTestId('unlocking')).toBeInTheDocument();
    expect(screen.getByTestId('pulls.title')).toBeInTheDocument();
    expect(screen.queryByTestId('pulls.link.open')).toBeNull();
    expect(screen.queryByTestId('pulls.summary')).toBeNull();
    // the full list keeps its heading, way back and filters, and shows the line in place of the list
    act(() => void router.navigate(`/o/${t.org}/w/${t.wg}/pulls/all`));
    expect(await screen.findByTestId('pulls.all.title')).toBeInTheDocument();
    expect(screen.getByTestId('pulls.all.back')).toBeInTheDocument();
    expect(screen.getByTestId('unlocking')).toBeInTheDocument();
    expect(screen.queryByTestId('pulls.all.count')).toBeNull();
    expect(screen.queryByTestId('pulls.item')).toBeNull();
    // and so does the sub-page of every person of the old ones (PR-STALE-BY-PERSON)
    act(() => void router.navigate(`/o/${t.org}/w/${t.wg}/pulls/people`));
    expect(await screen.findByTestId('pulls.people.title')).toBeInTheDocument();
    expect(screen.getByTestId('unlocking')).toBeInTheDocument();
    expect(screen.queryByTestId('pulls.people.count')).toBeNull();
    act(() => void router.navigate(`/o/${t.org}/w/${t.wg}/pulls/all`));
    expect(await screen.findByTestId('pulls.all.title')).toBeInTheDocument();
    // nothing is read without the key: no body could be opened (Review 2, defect 1)
    expect(reads()).toBe(0);
    // with the key the list is read, its rows open, and the control comes
    act(() => setKeys(keys));
    expect(await screen.findByTestId('pulls.item')).toHaveAttribute('data-pull', 'Org/App#7');
    expect(screen.queryByTestId('pulls.unavailable')).toBeNull();
    expect(screen.queryByTestId('unlocking')).toBeNull();
    act(() => void router.navigate(`/o/${t.org}/w/${t.wg}/pulls`));
    expect(await screen.findByTestId('pulls.link.open')).toBeInTheDocument();
    await waitFor(() => expect(screen.getByTestId('pulls.item')).toHaveAttribute('data-pull', 'Org/App#7'));
  });

  it('shows the full list of another workgroup, its load error and its empty state, and hides an unreadable one', async () => {
    const t = await taskWorld();
    const one = await idOf('wg pulls all');
    await t.world.batch(t.ada, [{ type: 'wg_create', wg: one, epoch: 1 }]);
    setLog(t.store, t.org, t.world.log!);
    addKeys(t.store, t.org, t.world.held.get(t.me.id)!);
    base(t, []);
    t.client.on(`GET /v1/scopes/${one}/events`, () => ({ events: [], next_after: null, head: 0 }));
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => {
      throw new HubError('unavailable', 503);
    });
    t.client.on(`GET /v1/workgroups/${one}/pr-links`, () => ({ items: [], next_cursor: null }));
    const { router } = mount(t, SCREEN, `/o/${t.org}/w/${t.wg}/pulls/all`);
    // a failed read: no count of a list that is not known, the error with "Try again"
    expect(await screen.findByTestId('pulls.error.list')).toHaveAttribute('data-code', 'unavailable');
    expect(screen.queryByTestId('pulls.all.count')).toBeNull();
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => ({ items: [], next_cursor: null }));
    fireEvent.click(screen.getByTestId('pulls.reload'));
    expect(await screen.findByTestId('pulls.empty')).toBeInTheDocument();
    // the level bar leads to the full list of the other workgroup
    const levels = within(screen.getByTestId('pulls.all.intro')).getAllByTestId('pulls.level');
    expect(levels.map((node) => node.dataset.wg)).toEqual([t.wg, one]);
    expect(levels[1]).toHaveAttribute('href', `/o/${t.org}/w/${one}/pulls/all`);
    fireEvent.click(levels[1]!);
    await waitFor(() => expect(router.state.location.pathname).toBe(`/o/${t.org}/w/${one}/pulls/all`));
    expect(await screen.findByTestId('pulls.empty')).toBeInTheDocument();
    cleanup();
    const u = await taskWorld();
    base(u, []);
    mount(u, SCREEN, `/o/${u.org}/w/${await idOf('nowhere')}/pulls/all`);
    expect(screen.getByTestId('pulls.not-found')).toBeInTheDocument();
  });
});
