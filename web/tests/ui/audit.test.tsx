// U-WEB-ui-audit (screen and task tab): rows with names (members, device labels, workgroups, task titles), results,
// targets, details and event links; the filters (URL state, validation, apply, reset, a URL from elsewhere), paging,
// load and error states; the chain verification for admins only; the task tab with the task fixed – in jsdom against
// the org world.
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { fromLocalInput, localInput, MAX_ROWS } from '../../src/ui/screens/audit/AuditView';
import { AuditScreen } from '../../src/ui/screens/audit/AuditScreen';
import { AuditTab } from '../../src/ui/task-tabs/audit/AuditTab';
import { tab } from '../../src/ui/task-tabs/audit';
import { setAgents } from '../../src/core/store/slices/agents';
import { putEvents } from '../../src/core/store/slices/events';
import { HubError } from '../../src/core/net/signedFetch';
import { orgWorld, type OrgWorld } from '../core/org/world';
import { idOf } from '../core/log/world';
import { auditRow, iso, T0 } from '../core/monitoring/fixtures';
import { choices, choose } from './lists/choose';
import { mount, names } from './org-world';
import { readOn, toEnd } from './reach';
import { putTasks, type TaskRow } from '../../src/core/store/slices/tasks';
import { taskRow } from '../core/tasks/world';
import { names as workNames, putSealed, setSwitch, TOPIC as WORK_TOPIC } from '../core/work/fixtures';

const TASK = '01930000-0000-7000-8000-00000000c001';
const TASK2 = '01930000-0000-7000-8000-00000000c002';
const SESSION = '01930000-0000-7000-8000-00000000e001';
const UNKNOWN_WG = '01930000-0000-7000-8000-00000000a0ff';

async function world(as: 'ada' | 'bob' = 'ada') {
  const one = await idOf('wg one');
  const w = await orgWorld({
    as,
    setup: async (world, a) => {
      await world.batch(a.ada, [{ type: 'wg_create', wg: one, epoch: 1 }]);
      await world.admitUser(a.ada, a.bob, 'member', { [one]: 'read' });
      await world.admitDevice(a.ada, a.dev1, [world.defaultWg]);
      await world.admitDevice(a.ada, a.dev2, [world.defaultWg]);
    },
  });
  w.hub.now = T0 + 60_000;
  names(w, { [w.others.ada.id]: 'Ada' }, { [w.world.defaultWg]: 'Default' });
  const wg = w.world.defaultWg;
  putEvents(w.store, w.org, [
    {
      org: w.org,
      scopeId: w.org,
      scopeSeq: 40,
      receivedAt: null,
      event: {},
      status: 'verified',
      code: null,
      header: { kind: 'device.profile', ref: w.others.dev1.id, author: w.others.ada.id, id: 'label-1' },
      body: { label: 'Mac Studio' },
    },
  ]);
  putEvents(w.store, wg, [
    {
      org: w.org,
      scopeId: wg,
      scopeSeq: 1,
      receivedAt: null,
      event: {},
      status: 'verified',
      code: null,
      header: { kind: 'task.meta', id: 'title-1', task: TASK },
      body: { title: 'Fix the build' },
    },
  ]);
  return { w, one, wg };
}

function rowsOf(w: OrgWorld, wg: string) {
  const { ada, dev1, dev2 } = w.others;
  return [
    auditRow(9, T0 + 9000, {
      actor_id: ada.id,
      action: 'event.append',
      wg_id: wg,
      task_id: TASK,
      session_id: SESSION,
      event_id: 'e1',
      target_kind: 'event',
      target_id: 'e1',
      detail: { kind: 'session.output', scope_seq: 4 },
    }),
    auditRow(8, T0 + 8000, {
      actor_id: dev1.id,
      actor_kind: 'device',
      action: 'operation.failed',
      result: 'failed',
      device_id: dev1.id,
      wg_id: UNKNOWN_WG,
      task_id: TASK2,
    }),
    auditRow(7, T0 + 7000, {
      actor_id: null,
      actor_kind: 'hub',
      action: 'invite.expire',
      target_kind: 'invite',
      target_id: 'inv-1',
    }),
    auditRow(6, T0 + 6000, { actor_id: w.others.bob.id, action: 'log.grant', target_kind: 'user', target_id: ada.id }),
    auditRow(5, T0 + 5000, {
      actor_id: dev2.id,
      actor_kind: 'device',
      action: 'device.connect',
      device_id: dev2.id,
      target_kind: 'device',
      target_id: null,
    }),
  ];
}

function mountScreen(w: OrgWorld, search = '') {
  return mount(w, [{ path: '/o/:org/audit', element: <AuditScreen /> }], `/o/${w.org}/audit${search}`);
}

const row = (seq: number) => screen.getAllByTestId('audit.row').find((node) => node.dataset.seq === String(seq))!;

describe('audit view', () => {
  it('shows rows newest first with names, results, targets, details and links', async () => {
    const { w, wg } = await world();
    w.client.on(`GET /v1/orgs/${w.org}/audit`, () => ({ rows: rowsOf(w, wg), next_before: null }));
    mountScreen(w);
    expect(await screen.findAllByTestId('audit.row')).toHaveLength(5);
    const first = within(row(9));
    // a log's time: the kit's absolute local HH:MM:SS (the date in front when not today), never milliseconds
    expect(first.getByTestId('audit.row.time')).toHaveAttribute('data-variant', 'log');
    expect(first.getByTestId('audit.row.time')).toHaveTextContent(/\d{2}:\d{2}:\d{2}$/);
    expect(first.getByTestId('audit.row.actor')).toHaveTextContent('Ada');
    expect(first.getByTestId('audit.row.result')).toHaveTextContent('Passed');
    expect(first.getByTestId('audit.row.target')).toHaveTextContent('event e1');
    // in a narrow cell the kind gives way, and the ID's copy control is a 24 px target inside its row from md
    expect(first.getByTestId('audit.row.target').firstElementChild).toHaveClass('min-w-0', 'truncate');
    expect(first.getByTestId('audit.row.id')).toHaveClass('md:my-0', 'md:min-h-6');
    // the link to the task is a touch target of 44 px below md (its line of 20 px and 12 px above and below it), also
    // with a short title
    expect(first.getByTestId('audit.row.task')).toHaveClass('inline-block', 'py-3', 'max-md:!min-w-11', 'md:py-0.5');
    expect(first.getByTestId('audit.row.wg')).toHaveTextContent(/^Default$/);
    expect(first.getByTestId('audit.row.task')).toHaveTextContent('Fix the build');
    // the details and the referenced event in the row's dialog (the design: no column of code)
    expect(first.queryByTestId('audit.row.detail')).toBeNull();
    fireEvent.click(first.getByTestId('audit.row.detail.open'));
    expect(first.getByTestId('audit.row.event')).toHaveAttribute('href', `/o/${w.org}/s/${SESSION}`);
    expect(first.getByTestId('audit.row.detail')).toHaveTextContent('kind=session.output scope_seq=4');
    fireEvent.click(first.getByTestId('audit.row.dialog.dismiss'));
    expect(first.queryByTestId('audit.row.dialog')).toBeNull();
    // the action on one line, its whole code on hover
    expect(first.getByTestId('audit.row.action')).toHaveClass('truncate');
    expect(first.getByTestId('audit.row.action')).toHaveAttribute('title');
    const second = within(row(8));
    expect(second.getByTestId('audit.row.actor')).toHaveTextContent('Mac Studio');
    expect(second.getByTestId('audit.row.result')).toHaveAttribute('data-result', 'failed');
    expect(second.getByTestId('audit.row.device')).toHaveTextContent('Device: Mac Studio');
    expect(second.getByTestId('audit.row.wg')).toHaveTextContent('Workgroup without a name');
    expect(second.getByTestId('audit.row.task')).toHaveTextContent('Task without a readable title');
    expect(second.queryByTestId('audit.row.detail.open')).toBeNull();
    expect(second.queryByTestId('audit.row.target')).toBeNull();
    expect(within(row(7)).getByTestId('audit.row.actor')).toHaveTextContent('Hub');
    expect(within(row(7)).getByTestId('audit.row.target')).toHaveTextContent('invite inv-1');
    expect(within(row(6)).getByTestId('audit.row.actor')).toHaveTextContent('Name not known yet');
    expect(within(row(6)).getByTestId('audit.row.target')).toHaveTextContent(/^Ada$/);
    const fifth = within(row(5));
    expect(fifth.getByTestId('audit.row.actor')).toHaveTextContent('Device without a name');
    expect(fifth.getByTestId('audit.row.device')).toHaveTextContent('Device: Device without a name');
    expect(fifth.getByTestId('audit.row.target')).toHaveTextContent(/^device$/);
    // the filter options: actors (users and devices of the log) and workgroups by name
    const actors = within(screen.getByTestId('audit.filter.actor'))
      .getAllByRole('option')
      .map((o) => o.textContent);
    expect(actors).toEqual(expect.arrayContaining(['Anyone', 'Ada', 'Mac Studio', 'Name not known yet']));
    const wgs = within(screen.getByTestId('audit.filter.wg'))
      .getAllByRole('option')
      .map((o) => o.textContent);
    expect(wgs).toContain('Default');
  });

  it('shortens an ID it has no name for to eight monospace characters, the whole ID on hover and to copy', async () => {
    const { w, wg } = await world();
    const id = '01a1ee56-5e00-7242-9e24-f87629ad2977';
    const other = '01a1ee56-5e00-79bc-ad68-1fafbfc5d917';
    w.client.on(`GET /v1/orgs/${w.org}/audit`, () => ({
      rows: [
        auditRow(3, T0, {
          action: 'event.append',
          wg_id: wg,
          target_kind: 'session',
          target_id: id,
          detail: { session: other },
        }),
      ],
      next_before: null,
    }));
    mountScreen(w);
    const target = within(await screen.findByTestId('audit.row.target'));
    const short = target.getByTestId('audit.row.id');
    expect(short).toHaveTextContent(/^01a1ee56$/);
    expect(short).toHaveAttribute('title', id);
    expect(short).toHaveClass('font-mono');
    fireEvent.click(screen.getByTestId('audit.row.detail.open'));
    expect(screen.getByTestId('audit.row.detail')).toHaveTextContent(/^session=01a1ee56$/);
    expect(screen.getByTestId('audit.rows')).not.toHaveTextContent(id);
    expect(screen.getByTestId('audit.rows')).not.toHaveTextContent(other);
  });

  it('validates, applies and resets the filters through the URL', async () => {
    const { w, wg } = await world();
    w.client.on(`GET /v1/orgs/${w.org}/audit`, () => ({ rows: rowsOf(w, wg), next_before: null }));
    const { router } = mountScreen(w, `?from=${encodeURIComponent(iso(T0 + 6500))}`);
    // the hub applies the time window (rule E-58): the view sends it and shows the rows the hub answers
    expect(await screen.findAllByTestId('audit.row')).toHaveLength(5);
    const sent = new URL(w.client.of(`GET /v1/orgs/${w.org}/audit`)[0]!.target, 'http://x').searchParams;
    expect(sent.get('from')).toBe(iso(T0 + 6500));
    expect((screen.getByTestId('audit.filter.from') as HTMLInputElement).value).toBe(localInput(T0 + 6000));
    const field = (name: string) => screen.getByTestId(`audit.filter.${name}`);
    // the action is a select of the known actions and groups; the further filters stand under "More filters"
    expect(screen.getByTestId('audit.filter.more')).toHaveAttribute('open');
    fireEvent.change(field('task'), { target: { value: 'nope' } });
    fireEvent.change(field('session'), { target: { value: 'nope' } });
    expect(screen.getByTestId('audit.filter.invalid')).toBeInTheDocument();
    expect(field('task')).toHaveAttribute('aria-invalid', 'true');
    fireEvent.submit(screen.getByTestId('audit.filters'));
    expect(router.state.location.search).toBe(`?from=${encodeURIComponent(iso(T0 + 6500))}`);
    choose(field('action'), 'operation');
    fireEvent.change(field('task'), { target: { value: TASK } });
    fireEvent.change(field('session'), { target: { value: SESSION } });
    fireEvent.change(field('actor'), { target: { value: w.others.ada.id } });
    fireEvent.change(field('wg'), { target: { value: wg } });
    fireEvent.change(field('from'), { target: { value: '' } });
    fireEvent.change(field('to'), { target: { value: localInput(T0 + 9000) } });
    const query = new URLSearchParams(router.state.location.search);
    expect(Object.fromEntries(query)).toEqual({
      action: 'operation',
      actor: w.others.ada.id,
      wg,
      task: TASK,
      session: SESSION,
      to: iso(T0 + 9999),
    });
    await waitFor(() =>
      expect(w.client.of(`GET /v1/orgs/${w.org}/audit`).at(-1)!.target).toContain('action=operation'),
    );
    const last = new URL(w.client.of(`GET /v1/orgs/${w.org}/audit`).at(-1)!.target, 'http://x').searchParams;
    expect([last.get('from'), last.get('to')]).toEqual([null, iso(T0 + 9999)]);
    // a URL from elsewhere replaces the draft
    await act(async () => {
      await router.navigate(`/o/${w.org}/audit?action=log`);
    });
    expect((field('action') as HTMLInputElement).value).toBe('log');
    expect((field('task') as HTMLInputElement).value).toBe('');
    // applying empty fields filters by nothing
    choose(field('action'), 'All');
    expect(router.state.location.search).toBe('');
    await act(async () => {
      await router.navigate(`/o/${w.org}/audit?action=log`);
    });
    fireEvent.click(field('reset'));
    expect(router.state.location.search).toBe('');
    expect(field('action')).toHaveAttribute('data-value', '');
  });

  it('pages, and shows the load, error and empty states', async () => {
    const { w, wg } = await world();
    let answer: (target: string) => unknown = () => new Promise(() => undefined);
    w.client.on(`GET /v1/orgs/${w.org}/audit`, (_body, target) => answer(target));
    const { router } = mountScreen(w);
    expect(await screen.findByTestId('audit.loading')).toBeInTheDocument();
    expect(screen.queryByTestId('audit.empty')).toBeNull();
    answer = (target) =>
      target.includes('before=')
        ? { rows: rowsOf(w, wg).slice(3), next_before: null }
        : { rows: rowsOf(w, wg).slice(0, 3), next_before: 'c1' };
    await act(async () => {
      await router.navigate(`/o/${w.org}/audit?action=event`);
    });
    expect(await screen.findAllByTestId('audit.row')).toHaveLength(3);
    // the reader scrolls to the end of the list: the next page is read, no control asks for it
    readOn('audit.rows');
    await waitFor(() => expect(screen.getAllByTestId('audit.row')).toHaveLength(5));
    expect(screen.queryByTestId('audit.more')).toBeNull();
    answer = () => {
      throw new HubError('not_found', 404);
    };
    await act(async () => {
      await router.navigate(`/o/${w.org}/audit?action=log`);
    });
    expect(await screen.findByTestId('audit.error')).toHaveTextContent('(not_found)');
    // nothing was read: the list is not called empty, and it can be read again
    expect(screen.queryByTestId('audit.empty')).toBeNull();
    answer = () => ({ rows: rowsOf(w, wg).slice(0, 3), next_before: null });
    fireEvent.click(screen.getByTestId('audit.error.retry'));
    expect(await screen.findAllByTestId('audit.row')).toHaveLength(3);
    expect(screen.queryByTestId('audit.error')).toBeNull();
  });

  it('turns the log to the oldest first, as the hub gives it, and keeps the order with a filter', async () => {
    const { w, wg } = await world();
    w.client.on(`GET /v1/orgs/${w.org}/audit`, (_body, target) => {
      const query = new URL(target, 'http://x').searchParams;
      const found = query.get('sort') === 'oldest' ? rowsOf(w, wg).reverse() : rowsOf(w, wg);
      return query.has('before')
        ? { rows: found.slice(3), next_before: null }
        : { rows: found.slice(0, 3), next_before: 'c1' };
    });
    const { router } = mountScreen(w);
    const seqs = () => screen.getAllByTestId('audit.row').map((node) => node.dataset.seq);
    await screen.findAllByTestId('audit.row');
    expect(seqs()).toEqual(['9', '8', '7']);
    fireEvent.change(screen.getByTestId('audit.sort'), { target: { value: 'oldest' } });
    await waitFor(() => expect(seqs()).toEqual(['5', '6', '7']));
    readOn('audit.rows');
    await waitFor(() => expect(seqs()).toEqual(['5', '6', '7', '8', '9']));
    expect(w.client.of(`GET /v1/orgs/${w.org}/audit`).at(-1)!.target).toContain('before=c1&sort=oldest');
    // a filter keeps the order the reader chose, and removing every filter does as well
    choose(screen.getByTestId('audit.filter.action'), 'event');
    expect(Object.fromEntries(new URLSearchParams(router.state.location.search))).toEqual({
      action: 'event',
      sort: 'oldest',
    });
    await waitFor(() =>
      expect(w.client.of(`GET /v1/orgs/${w.org}/audit`).at(-1)!.target).toContain('action=event&limit='),
    );
    expect(w.client.of(`GET /v1/orgs/${w.org}/audit`).at(-1)!.target).toContain('sort=oldest');
    fireEvent.click(screen.getByTestId('audit.filter.reset'));
    expect(router.state.location.search).toBe('?sort=oldest');
  });

  it('states no number, and says each filter to a screen reader, also that no entry matches', async () => {
    const { w, wg } = await world();
    w.client.on(`GET /v1/orgs/${w.org}/audit`, (_body, target) => {
      const query = new URL(target, 'http://x').searchParams;
      if (query.get('action') !== 'log') return { rows: rowsOf(w, wg), next_before: null };
      // the walk of the hub finds none on its first page and none on its last
      return { rows: [], next_before: query.has('before') ? null : 'c1' };
    });
    mountScreen(w);
    await screen.findAllByTestId('audit.row');
    const region = screen.getByTestId('audit.changed');
    const size = () => row(9).closest('[aria-setsize]')?.getAttribute('aria-setsize');
    expect(region).toBeEmptyDOMElement();
    expect(size()).toBe('-1');
    expect(screen.queryByTestId('audit.count')).toBeNull();
    choose(screen.getByTestId('audit.filter.action'), 'event');
    await waitFor(() => expect(region).toHaveTextContent(/^The list was updated\.$/));
    expect(size()).toBe('-1');
    expect(screen.queryByTestId('audit.count')).toBeNull();
    choose(screen.getByTestId('audit.filter.action'), 'log');
    await screen.findByTestId('audit.rows.older');
    // the hub has more: neither the page nor the region says that nothing matches
    expect(screen.queryByTestId('audit.empty')).toBeNull();
    expect(region).not.toHaveTextContent('No entry');
    readOn('audit.rows');
    await waitFor(() => expect(region).toHaveTextContent(/^No entry matches this selection\.$/));
    expect(screen.getByTestId('audit.empty')).toBeVisible();
    expect(screen.queryByTestId('audit.count')).toBeNull();
    // without the filter the whole log stands again, and that is said as well
    fireEvent.click(screen.getByTestId('audit.filter.reset'));
    await waitFor(() => expect(region).toHaveTextContent(/^The list was updated\.$/));
    expect(screen.getAllByTestId('audit.row')).toHaveLength(5);
  });

  it('shows the log of an older hub, the newest first, and offers no order then', async () => {
    const { w, wg } = await world();
    w.client.on(`GET /v1/orgs/${w.org}/audit`, (_body, target) => {
      if (target.includes('sort=')) throw new HubError('request_invalid', 400);
      return { rows: rowsOf(w, wg), next_before: null };
    });
    mountScreen(w, '?sort=oldest');
    expect(await screen.findAllByTestId('audit.row')).toHaveLength(5);
    expect(screen.getAllByTestId('audit.row')[0]).toHaveAttribute('data-seq', '9');
    expect(screen.queryByTestId('audit.sort')).toBeNull();
    expect(screen.queryByTestId('audit.error')).toBeNull();
  });

  it('goes on from a page without a row that names a next one, and never calls it empty', async () => {
    const { w, wg } = await world();
    w.client.on(`GET /v1/orgs/${w.org}/audit`, (_body, target) =>
      target.includes('before=')
        ? { rows: rowsOf(w, wg).slice(3), next_before: null }
        : { rows: [], next_before: 'c1' },
    );
    mountScreen(w);
    await screen.findByTestId('audit.rows.older');
    expect(screen.queryByTestId('audit.empty')).toBeNull();
    readOn('audit.rows');
    expect(await screen.findAllByTestId('audit.row')).toHaveLength(2);
    expect(screen.queryByTestId('audit.more')).toBeNull();
  });

  it('windows many rows, pages with the cursor and pulls each task title once (ADR-086 section 1)', async () => {
    const { w, wg } = await world();
    w.client.on(`GET /v1/scopes/${wg}/events`, () => ({ events: [], next_before: null, head: 0 }));
    const page = (newest: number, count: number) =>
      Array.from({ length: count }, (_, i) =>
        auditRow(newest - i, T0 + newest - i, {
          action: 'event.append',
          wg_id: wg,
          task_id: i % 2 === 0 ? TASK : TASK2,
        }),
      );
    w.client.on(`GET /v1/orgs/${w.org}/audit`, (_body, target) =>
      target.includes('before=')
        ? { rows: page(150, 150), next_before: null }
        : { rows: page(300, 150), next_before: 'c1' },
    );
    mountScreen(w);
    // an audit row is heavy: at most `MAX_ROWS` (100) rows of the first hub page stand in the list at a time
    expect(MAX_ROWS).toBe(100);
    await waitFor(() => expect(screen.getAllByTestId('audit.row').length).toBeGreaterThan(0));
    const list = screen.getByTestId('audit.rows');
    // the shared list `audit` (core/lists/ids.ts), as the volume checks read it
    expect(list.closest('[data-list]')).toHaveAttribute('data-list', 'audit');
    expect(row(300)).toBeInTheDocument();
    expect(within(row(300)).getByTestId('audit.row.task')).toHaveTextContent('Fix the build');
    toEnd('audit.rows');
    readOn('audit.rows');
    await waitFor(() => expect(list).toHaveAttribute('data-total', '300'));
    expect(w.client.of(`GET /v1/orgs/${w.org}/audit`).at(-1)!.target).toContain('before=c1');
    toEnd('audit.rows');
    expect(screen.getAllByTestId('audit.row').length).toBeLessThanOrEqual(MAX_ROWS);
    expect(row(1)).toBeInTheDocument();
    // the orders are the hub's: no head of a column orders a loaded part of the log
    expect(screen.queryByTestId('audit.rows.sort')).toBeNull();
    expect(within(screen.getByTestId('audit.sort')).getAllByRole('option')).toHaveLength(2);
    // the titles are read per list and workgroup (`task.meta` pages, core/tasks/list.ts `titles`), never per row
    const pulls = w.client
      .of(`GET /v1/scopes/${wg}/events`)
      .map((call) => new URL(call.target, 'http://x').searchParams);
    expect(pulls.length).toBeGreaterThan(0);
    expect(pulls.length).toBeLessThanOrEqual(3);
    for (const params of pulls) {
      expect(params.get('task')).toBeNull();
      expect(params.get('kinds')).toBe('task.meta');
    }
  });

  it('names the date of a kept row once the local day changed, as of a new row (rows are memoized)', async () => {
    const { w, wg } = await world();
    w.client.on(`GET /v1/scopes/${wg}/events`, () => ({ events: [], next_before: null, head: 0 }));
    const page = (seq: number) => auditRow(seq, T0 + seq, { action: 'event.append', wg_id: wg, task_id: TASK });
    w.client.on(`GET /v1/orgs/${w.org}/audit`, (_body, target) =>
      target.includes('before=') ? { rows: [page(1)], next_before: null } : { rows: [page(2)], next_before: 'c1' },
    );
    mountScreen(w);
    const time = (seq: number) => within(row(seq)).getByTestId('audit.row.time').textContent;
    await screen.findByTestId('audit.row');
    // today: the time alone
    expect(time(2)).not.toContain('/');
    // two days later a further page comes in: the row that was there and the new one both name their date
    w.hub.now = T0 + 2 * 86_400_000;
    readOn('audit.rows');
    await waitFor(() => expect(screen.getAllByTestId('audit.row')).toHaveLength(2));
    expect(time(1)).toContain('/');
    expect(time(2)).toContain('/');
  });

  it('marks rows written by an agent: the name of an own agent, else "by agent" (11-agent-access.md section 7)', async () => {
    const { w } = await world();
    const own = '01a1ee56-5e00-7242-9e24-f87629ad2977';
    const foreign = '01a1ee56-5e00-79bc-ad68-1fafbfc5d917';
    w.client.on('GET /v1/me/agents', () => ({ agents: [] }));
    w.client.on(`GET /v1/orgs/${w.org}/audit`, () => ({
      rows: [
        { ...auditRow(3, T0 + 3000, { action: 'read.org' }), agent_id: own },
        { ...auditRow(2, T0 + 2000, { action: 'read.org' }), agent_id: foreign },
        auditRow(1, T0 + 1000, { action: 'read.org' }),
      ],
      next_before: null,
    }));
    mountScreen(w);
    expect(await screen.findAllByTestId('audit.row')).toHaveLength(3);
    act(() =>
      setAgents(w.store, [
        {
          agentId: own,
          state: 'active',
          label: { name: 'Claude Code', host: 'Mac' },
          createdAt: iso(T0),
          confirmedAt: iso(T0),
          claimedAt: null,
          lastUsedAt: null,
          revokedAt: null,
          replaces: null,
          remote: false,
          ownIdentity: false,
          heldIdentity: false,
          passkeys: 0,
          gen: null,
          revokedReason: null,
          sessionId: null,
        },
      ]),
    );
    expect(within(row(3)).getByTestId('audit.row.agent')).toHaveTextContent('by agent Claude Code');
    expect(within(row(2)).getByTestId('audit.row.agent')).toHaveTextContent('by agent');
    expect(within(row(1)).queryByTestId('audit.row.agent')).toBeNull();
  });

  it('verifies the chain for admins: intact, broken, failed', async () => {
    const { w } = await world();
    w.client.on(`GET /v1/orgs/${w.org}/audit`, () => ({ rows: [], next_before: null }));
    const head = { seq: 12, hash: 'ab'.repeat(32) };
    let answer: () => unknown = () => ({
      ok: true,
      head,
      checkpoint: { hub_key_id: 'hub-1', seq: 10, hash: 'cd'.repeat(32), published_at: iso(T0), signature: 's' },
    });
    w.client.on(`GET /v1/orgs/${w.org}/audit/verify`, () => answer());
    mountScreen(w);
    fireEvent.click(await screen.findByTestId('audit.verify.run'));
    const result = await screen.findByTestId('audit.verify.result');
    expect(result).toHaveAttribute('data-ok', 'true');
    expect(result).toHaveTextContent('The audit chain is intact.');
    expect(screen.getByTestId('audit.verify.head')).toHaveTextContent(`Head: row 12, hash ${'ab'.repeat(8)}…`);
    expect(screen.getByTestId('audit.verify.checkpoint')).toHaveTextContent(/row 10, published .* by key hub-1/);
    answer = () => new Promise(() => undefined);
    fireEvent.click(screen.getByTestId('audit.verify.run'));
    expect(screen.getByTestId('audit.verify.run')).toHaveTextContent('Verifying…');
    expect(screen.getByTestId('audit.verify.run')).toBeDisabled();
    answer = () => ({ ok: false, head, checkpoint: null });
    act(() => w.store.update('audit', (state) => ({ ...state, verify: {} })));
    fireEvent.click(screen.getByTestId('audit.verify.run'));
    await waitFor(() => expect(screen.getByTestId('audit.verify.result')).toHaveAttribute('data-ok', 'false'));
    expect(screen.getByTestId('audit.verify.result')).toHaveTextContent('The audit chain is broken');
    expect(screen.getByTestId('audit.verify.checkpoint')).toHaveTextContent('No checkpoint published yet.');
    answer = () => {
      throw new HubError('forbidden', 403);
    };
    fireEvent.click(screen.getByTestId('audit.verify.run'));
    expect(await screen.findByTestId('audit.verify.error')).toHaveTextContent('(forbidden)');
  });

  it("shows the hub's state with its text and colour, and the stored verification", async () => {
    const { w } = await world();
    w.client.on(`GET /v1/orgs/${w.org}/audit`, () => ({ rows: [], next_before: null }));
    const head = { seq: 12, hash: 'ab'.repeat(32) };
    const none = { verified: { seq: 0, hash: '0'.repeat(64), at: null }, broken_seq: null, swept: null };
    let answer: () => unknown = () => ({
      ok: true,
      state: 'pending',
      head,
      checkpoint: null,
      ...none,
      unverified: 1200,
    });
    w.client.on(`GET /v1/orgs/${w.org}/audit/verify`, () => answer());
    mountScreen(w);
    const run = async (state: string) => {
      act(() => w.store.update('audit', (s) => ({ ...s, verify: {} })));
      fireEvent.click(await screen.findByTestId('audit.verify.run'));
      await waitFor(() => expect(screen.getByTestId('audit.verify.result')).toHaveAttribute('data-state', state));
    };
    // before the job's first step: no broken row found, nothing verified yet
    await run('pending');
    expect(screen.getByTestId('audit.verify.result')).toHaveAttribute('data-ok', 'true');
    expect(screen.getByTestId('audit.verify.verdict')).toHaveTextContent(
      'No broken row found so far; the hub has not verified every row yet.',
    );
    expect(screen.getByTestId('audit.verify.verdict')).toHaveAttribute('data-tone', 'neutral');
    expect(screen.getByTestId('audit.verify.verified')).toHaveTextContent('The hub has not verified any row yet.');
    expect(screen.getByTestId('audit.verify.unverified')).toHaveTextContent('1,200 rows not verified yet.');
    expect(screen.getByTestId('audit.verify.swept')).toHaveTextContent('No full re-check from row 1 yet.');
    // one row left
    const verified = { seq: 11, hash: 'cd'.repeat(32), at: iso(T0) };
    answer = () => ({ ok: true, state: 'pending', head, checkpoint: null, ...none, verified, unverified: 1 });
    await run('pending');
    expect(screen.getByTestId('audit.verify.verified')).toHaveTextContent(/^Verified up to row 11 \(.+\)\.$/);
    expect(screen.getByTestId('audit.verify.unverified')).toHaveTextContent('1 row not verified yet.');
    // every row verified and a complete re-check: intact
    const swept = { started_at: iso(T0), seq: 11 };
    answer = () => ({ ok: true, state: 'intact', head, checkpoint: null, ...none, verified, unverified: 0, swept });
    await run('intact');
    expect(screen.getByTestId('audit.verify.verdict')).toHaveTextContent('The audit chain is intact.');
    expect(screen.getByTestId('audit.verify.verdict')).toHaveAttribute('data-tone', 'good');
    expect(screen.getByTestId('audit.verify.unverified')).toHaveTextContent('Every row is verified.');
    expect(screen.getByTestId('audit.verify.swept')).toHaveTextContent(
      /^Last full re-check from row 1 up to row 11, started .+\.$/,
    );
    // a broken row: named, red, never intact
    answer = () => ({
      ok: false,
      state: 'broken_row',
      head,
      checkpoint: null,
      ...none,
      verified,
      unverified: 1,
      broken_seq: 12,
      swept,
    });
    await run('broken_row');
    expect(screen.getByTestId('audit.verify.result')).toHaveAttribute('data-ok', 'false');
    expect(screen.getByTestId('audit.verify.verdict')).toHaveTextContent('The audit chain is broken at row 12');
    expect(screen.getByTestId('audit.verify.verdict')).toHaveAttribute('data-tone', 'bad');
    // the checkpoint does not hold: broken without a row
    answer = () => ({ ok: false, state: 'broken', head, checkpoint: null, ...none, verified, unverified: 0, swept });
    await run('broken');
    expect(screen.getByTestId('audit.verify.verdict')).toHaveTextContent('The audit chain is broken: the hub');
    expect(screen.getByTestId('audit.verify.verdict')).toHaveAttribute('data-tone', 'bad');
    // the page computes nothing of its own: it shows the hub's state as it comes, whatever the other fields hold
    answer = () => ({ ok: true, state: 'pending', head, checkpoint: null, ...none, verified, unverified: 0, swept });
    await run('pending');
    expect(screen.getByTestId('audit.verify.verdict')).toHaveAttribute('data-tone', 'neutral');
    // a broken row without its row: the answer is unavailable, never an empty row number
    answer = () => ({
      ok: false,
      state: 'broken_row',
      head,
      checkpoint: null,
      ...none,
      verified,
      unverified: 0,
      swept,
    });
    act(() => w.store.update('audit', (s) => ({ ...s, verify: {} })));
    fireEvent.click(screen.getByTestId('audit.verify.run'));
    expect(await screen.findByTestId('audit.verify.error')).toHaveTextContent('(unavailable)');
    expect(screen.queryByTestId('audit.verify.result')).toBeNull();
  });

  it('says when the hub proves the chain from the signed anchor, and words the re-check from it', async () => {
    const { w } = await world();
    w.client.on(`GET /v1/orgs/${w.org}/audit`, () => ({ rows: [], next_before: null }));
    const head = { seq: 1300, hash: 'ab'.repeat(32) };
    const verified = { seq: 1300, hash: 'ab'.repeat(32), at: iso(T0) };
    const anchor = {
      hub_key_id: 'hub-1',
      seq: 1200,
      hash: 'cd'.repeat(32),
      kept: 200,
      kept_digest: 'ef'.repeat(32),
      removed: 1000,
      removed_first: 3,
      removed_last: 1150,
      session_reads_before: iso(T0),
      device_reads_before: iso(T0),
      published_at: iso(T0),
      signature: 's',
    };
    const stored = { verified, unverified: 0, broken_seq: null };
    let answer: () => unknown = () => ({
      ok: true,
      state: 'intact',
      head,
      checkpoint: null,
      ...stored,
      swept: null,
      proof: 'from_anchor',
      anchor,
    });
    w.client.on(`GET /v1/orgs/${w.org}/audit/verify`, () => answer());
    mountScreen(w);
    fireEvent.click(await screen.findByTestId('audit.verify.run'));
    await screen.findByTestId('audit.verify.result');
    expect(screen.getByTestId('audit.verify.anchor')).toHaveTextContent(
      /^The chain is provable without a gap from the signed anchor at row 1,200 \(.+\) on; before it, only up to the anchor\.$/,
    );
    expect(screen.getByTestId('audit.verify.swept')).toHaveTextContent(
      "No full re-check yet; re-checks start at the anchor's row 1,200.",
    );
    // a complete re-check: shown as the hub stored it, with where re-checks start since the anchor
    answer = () => ({
      ok: true,
      state: 'intact',
      head,
      checkpoint: null,
      ...stored,
      swept: { started_at: iso(T0), seq: 1300 },
      proof: 'from_anchor',
      anchor,
    });
    act(() => w.store.update('audit', (s) => ({ ...s, verify: {} })));
    fireEvent.click(screen.getByTestId('audit.verify.run'));
    await waitFor(() =>
      expect(screen.getByTestId('audit.verify.swept')).toHaveTextContent(
        /^Last full re-check up to row 1,300, started .+; since the anchor, re-checks start at its row 1,200\.$/,
      ),
    );
    // without an anchor (`proof` `full`): no anchor line, the re-check from row 1 as before
    answer = () => ({
      ok: true,
      state: 'intact',
      head,
      checkpoint: null,
      ...stored,
      swept: null,
      proof: 'full',
      anchor: null,
    });
    act(() => w.store.update('audit', (s) => ({ ...s, verify: {} })));
    fireEvent.click(screen.getByTestId('audit.verify.run'));
    await waitFor(() =>
      expect(screen.getByTestId('audit.verify.swept')).toHaveTextContent('No full re-check from row 1 yet.'),
    );
    expect(screen.queryByTestId('audit.verify.anchor')).toBeNull();
    // a malformed anchor: the answer is unavailable, never a page that names a wrong anchor
    answer = () => ({
      ok: true,
      state: 'intact',
      head,
      checkpoint: null,
      ...stored,
      swept: null,
      proof: 'from_anchor',
      anchor: { ...anchor, seq: 'x' },
    });
    act(() => w.store.update('audit', (s) => ({ ...s, verify: {} })));
    fireEvent.click(screen.getByTestId('audit.verify.run'));
    expect(await screen.findByTestId('audit.verify.error')).toHaveTextContent('(unavailable)');
    expect(screen.queryByTestId('audit.verify.anchor')).toBeNull();
  });

  it('shows no verification to members and works before the log is verified', async () => {
    const { w } = await world('bob');
    w.client.on(`GET /v1/orgs/${w.org}/audit`, () => ({ rows: [], next_before: null }));
    mountScreen(w);
    expect(await screen.findByTestId('audit.empty')).toBeInTheDocument();
    expect(screen.queryByTestId('audit.verify')).toBeNull();
  });

  it('works for an org whose log is not verified yet', async () => {
    const { w } = await world();
    w.client.on('GET /v1/orgs/other-org/audit', () => ({ rows: [], next_before: null }));
    // the own agents are known already: read again all the same on the view's open (owner rule 2026-12-10)
    setAgents(w.store, []);
    mount(w, [{ path: '/o/:org/audit', element: <AuditScreen /> }], '/o/other-org/audit');
    expect(await screen.findByTestId('audit.empty')).toBeInTheDocument();
    await waitFor(() => expect(w.client.of('GET /v1/me/agents')).toHaveLength(1));
    expect(within(screen.getByTestId('audit.filter.actor')).getAllByRole('option')).toHaveLength(1);
    expect(screen.queryByTestId('audit.verify')).toBeNull();
  });
});

describe('agent actors (ADR-095 section 4)', () => {
  const MAIN = '01930000-0000-7000-8000-00000000e011';
  const SUB = '01930000-0000-7000-8000-00000000e012';
  const LOST = '01930000-0000-7000-8000-00000000e013';
  const OTHER = '01930000-0000-7000-8000-00000000e014';
  const UNREAD = '01930000-0000-7000-8000-00000000e015';
  const TASK3 = '01930000-0000-7000-8000-00000000c003';
  const handles = (main: string, handle = main) => ({ handle, main_handle: main });

  it('shows the handles of the shared fixture as the agent tool prints them (rule E-58)', async () => {
    // contracts/fixtures/api/org-audit.response/valid/agent-handles.json: the hub test checks that the hub produces
    // it, tests/platform/tool/test_mainagents.py prints the same texts from it
    const file = join(
      import.meta.dirname,
      '../../../contracts/fixtures/api/org-audit.response/valid/agent-handles.json',
    );
    const fixture = JSON.parse(readFileSync(file, 'utf8')) as { rows: { seq: number; org_id: string }[] };
    const { w } = await world();
    w.client.on(`GET /v1/orgs/${w.org}/audit`, () => fixture);
    mountScreen(w);
    expect(await screen.findAllByTestId('audit.row')).toHaveLength(3);
    const texts = fixture.rows.map((item) => within(row(item.seq)).getByTestId('audit.row.actor').textContent);
    expect(texts).toEqual([
      'Main agent #42 (no single person)',
      'Subagent #42.1 of #42 (no single person)',
      'Subagent #42.1.2 of #42 (no single person)',
    ]);
  });

  it('names the main agent and the subagent on behalf of a person, with the name when it is known', async () => {
    const { w, wg } = await world();
    const ada = w.others.ada.id;
    putEvents(w.store, wg, [
      {
        org: w.org,
        scopeId: wg,
        scopeSeq: 2,
        receivedAt: null,
        event: {},
        status: 'verified',
        code: null,
        header: { kind: 'task.agent_name', id: 'name-1', task: TASK },
        body: { name: 'Build doctor' },
      },
      {
        org: w.org,
        scopeId: wg,
        scopeSeq: 3,
        receivedAt: null,
        event: {},
        status: 'verified',
        code: null,
        header: { kind: 'task.meta', id: 'title-2', task: TASK2 },
        body: { title: 'Deploy the site to production today please' },
      },
    ]);
    const agentRow = (seq: number, extra: Record<string, unknown>) =>
      auditRow(seq, T0 + seq * 1000, { action: 'operation.succeeded', wg_id: wg, task_id: TASK, ...extra });
    w.client.on(`GET /v1/orgs/${w.org}/audit`, () => ({
      rows: [
        agentRow(5, { actor_kind: 'main_agent', actor_id: MAIN, session_id: MAIN, on_behalf_of: ada }),
        agentRow(4, { actor_kind: 'subagent', actor_id: SUB, session_id: SUB }),
        agentRow(3, { actor_kind: 'subagent', actor_id: SUB, session_id: SUB, on_behalf_of: ada }),
        agentRow(2, { actor_kind: 'main_agent', actor_id: MAIN, session_id: MAIN, wg_id: null }),
        agentRow(1, { actor_kind: 'main_agent', actor_id: LOST, session_id: LOST }),
        agentRow(0, { actor_kind: 'main_agent', actor_id: OTHER, session_id: OTHER, task_id: TASK2 }),
        agentRow(-1, { actor_kind: 'main_agent', actor_id: UNREAD, session_id: UNREAD, task_id: TASK3 }),
      ],
      next_before: null,
      actors: {
        [MAIN]: { task_id: TASK, number: 42, agent_path: null, parent_session_id: null, ...handles('#42') },
        [SUB]: { task_id: TASK, number: 42, agent_path: '1', parent_session_id: MAIN, ...handles('#42', '#42.1') },
        [OTHER]: { task_id: TASK2, number: 43, agent_path: null, parent_session_id: null, ...handles('#43') },
        [UNREAD]: { task_id: TASK3, number: 44, agent_path: null, parent_session_id: null, ...handles('#44') },
      },
    }));
    mountScreen(w);
    expect(await screen.findAllByTestId('audit.row')).toHaveLength(7);
    const actor = (seq: number) => within(row(seq)).getByTestId('audit.row.actor');
    // without a given name: the automatic name of the title
    expect(actor(0)).toHaveTextContent('Main agent Deploy the site to production #43 (no single person)');
    expect(actor(5)).toHaveAttribute('data-actor-kind', 'main_agent');
    expect(actor(5)).toHaveTextContent('Main agent Build doctor #42 on behalf of Ada');
    expect(actor(4)).toHaveTextContent('Subagent #42.1 of Build doctor #42 (no single person)');
    expect(actor(3)).toHaveTextContent('Subagent #42.1 of Build doctor #42 on behalf of Ada');
    // a row without a workgroup names the agent by the name read for its task from the other rows
    expect(actor(2)).toHaveTextContent('Main agent Build doctor #42 (no single person)');
    // a task whose name and title are not readable: the handle alone
    expect(actor(-1)).toHaveTextContent('Main agent #44 (no single person)');
    // an agent the page does not name is shown by its kind
    expect(actor(1)).toHaveAttribute('data-actor-kind', 'main_agent');
    expect(actor(1)).toHaveTextContent('Main agent');
    const pulls = w.client.of(`GET /v1/scopes/${wg}/events`).map((call) => call.target);
    expect(pulls.some((target) => target.includes('kinds=task.agent_name'))).toBe(true);
  });

  it("applies the period of the prototype's filter card as the time window up to now", async () => {
    const { w, wg } = await world();
    w.client.on(`GET /v1/orgs/${w.org}/audit`, () => ({ rows: rowsOf(w, wg), next_before: null }));
    const { router } = mountScreen(w);
    await screen.findAllByTestId('audit.row');
    expect(screen.getByTestId('audit.filter.more')).not.toHaveAttribute('open');
    fireEvent.change(screen.getByTestId('audit.filter.period'), { target: { value: 'week' } });
    const from = new URLSearchParams(router.state.location.search).get('from');
    expect(from).not.toBeNull();
    expect(Date.now() - Date.parse(from!)).toBeGreaterThan(6 * 86_400_000);
    expect(Date.now() - Date.parse(from!)).toBeLessThan(8 * 86_400_000);
    fireEvent.click(screen.getByTestId('audit.filter.reset'));
    expect(router.state.location.search).toBe('');
    expect(screen.getByTestId('audit.filter.period')).toHaveValue('');
    // "All" takes the window away again
    fireEvent.change(screen.getByTestId('audit.filter.period'), { target: { value: 'day' } });
    expect(new URLSearchParams(router.state.location.search).get('from')).not.toBeNull();
    fireEvent.change(screen.getByTestId('audit.filter.period'), { target: { value: '' } });
    expect(router.state.location.search).toBe('');
  });

  it('applies no period while a typed field is not well-formed, and applies the whole form on Enter', async () => {
    const { w, wg } = await world();
    w.client.on(`GET /v1/orgs/${w.org}/audit`, () => ({ rows: rowsOf(w, wg), next_before: null }));
    const start = `?from=${encodeURIComponent(iso(T0 + 6500))}`;
    const { router } = mountScreen(w, start);
    await screen.findAllByTestId('audit.row');
    const field = (name: string) => screen.getByTestId(`audit.filter.${name}`);
    fireEvent.change(field('session'), { target: { value: 'nope' } });
    fireEvent.change(field('period'), { target: { value: 'week' } });
    expect(field('invalid')).toHaveAttribute('role', 'alert');
    expect(router.state.location.search).toBe(start);
    // once the field is well-formed the period chosen meanwhile counts too
    fireEvent.change(field('session'), { target: { value: SESSION } });
    const query = new URLSearchParams(router.state.location.search);
    expect(query.get('session')).toBe(SESSION);
    expect(Date.now() - Date.parse(query.get('from')!)).toBeGreaterThan(6 * 86_400_000);
    expect(Date.parse(query.get('from')!)).toBeGreaterThan(T0 + 6500);
    // a link names milliseconds, the form whole seconds: Enter in the form applies what the form shows
    await act(async () => {
      await router.navigate(`/o/${w.org}/audit${start}`);
    });
    fireEvent.submit(screen.getByTestId('audit.filters'));
    expect(router.state.location.search).toBe(`?from=${encodeURIComponent(iso(T0 + 6000))}`);
  });

  it('keeps an action of a link chosen that is no known one, and offers it no more once another is chosen', async () => {
    const { w, wg } = await world();
    w.client.on(`GET /v1/orgs/${w.org}/audit`, () => ({ rows: rowsOf(w, wg), next_before: null }));
    const { router } = mountScreen(w, '?action=future.thing');
    await screen.findAllByTestId('audit.row');
    expect(w.client.of(`GET /v1/orgs/${w.org}/audit`)[0]!.target).toContain('action=future.thing');
    const action = screen.getByTestId('audit.filter.action');
    expect(action).toHaveValue('future.thing');
    const offered = () => {
      fireEvent.click(action);
      fireEvent.change(action, { target: { value: 'future' } });
      return choices(action).map((option) => option.dataset.value);
    };
    expect(offered()).toContain('future.thing');
    choose(action, 'log');
    expect(action).toHaveAttribute('data-value', 'log');
    expect(router.state.location.search).toBe('?action=log');
    expect(offered()).not.toContain('future.thing');
  });

  it('keeps the further filters open while the person clears the last of them', async () => {
    const { w, wg } = await world();
    w.client.on(`GET /v1/orgs/${w.org}/audit`, () => ({ rows: rowsOf(w, wg), next_before: null }));
    const { router } = mountScreen(w, `?from=${encodeURIComponent(iso(T0 + 6500))}`);
    await screen.findAllByTestId('audit.row');
    const more = screen.getByTestId('audit.filter.more');
    expect(more).toHaveAttribute('open');
    // the part is open in the browser (its `toggle` event), the person clears the start to fill in the end next
    fireEvent(more, new Event('toggle'));
    fireEvent.change(screen.getByTestId('audit.filter.from'), { target: { value: '' } });
    expect(router.state.location.search).toBe('');
    expect(more).toHaveAttribute('open');
    expect(screen.getByTestId('audit.filter.to')).toBeVisible();
  });

  it('filters by the person an agent acted for', async () => {
    const { w, wg } = await world();
    w.client.on(`GET /v1/orgs/${w.org}/audit`, () => ({ rows: rowsOf(w, wg), next_before: null }));
    const { router } = mountScreen(w);
    await screen.findAllByTestId('audit.row');
    const people = within(screen.getByTestId('audit.filter.on_behalf_of'))
      .getAllByRole('option')
      .map((option) => option.textContent);
    expect(people[0]).toBe('Any person');
    expect(people).toContain('Ada');
    expect(people).not.toContain('Mac Studio');
    fireEvent.change(screen.getByTestId('audit.filter.on_behalf_of'), { target: { value: w.others.ada.id } });
    expect(new URLSearchParams(router.state.location.search).get('on_behalf_of')).toBe(w.others.ada.id);
    await waitFor(() =>
      expect(w.client.of(`GET /v1/orgs/${w.org}/audit`).at(-1)!.target).toContain(`on_behalf_of=${w.others.ada.id}`),
    );
    expect((screen.getByTestId('audit.filter.on_behalf_of') as HTMLSelectElement).value).toBe(w.others.ada.id);
  });
});

describe('audit task tab', () => {
  it('fixes the task filter and keeps the tab on apply', async () => {
    const { w, wg } = await world();
    w.client.on(`GET /v1/orgs/${w.org}/audit`, () => ({ rows: rowsOf(w, wg).slice(0, 1), next_before: null }));
    expect(tab).toMatchObject({ id: 'audit', order: 50, labelKey: 'audit.tab' });
    const element = <AuditTab orgId={w.org} taskId={TASK} />;
    const { router } = mount(w, [{ path: '/o/:org/t/:task', element }], `/o/${w.org}/t/${TASK}?tab=audit`);
    expect(await screen.findAllByTestId('audit.row')).toHaveLength(1);
    // at most ten rows are asked for; a task with no more of them needs no link
    expect(w.client.of(`GET /v1/orgs/${w.org}/audit`)[0]!.target).toContain('limit=10');
    expect(screen.queryByTestId('audit.newest.show-all')).toBeNull();
    // the tab's rows are the shared list `task.audit`, not the org's `audit`
    expect(screen.getByTestId('audit.rows')).toHaveAttribute('data-list', 'task.audit');
    expect(screen.queryByTestId('audit.filter.task')).toBeNull();
    expect(w.client.of(`GET /v1/orgs/${w.org}/audit`)[0]!.target).toContain(`task=${TASK}`);
    // more than ten actions: the field is searched
    fireEvent.change(screen.getByTestId('audit.filter.action'), { target: { value: 'event' } });
    fireEvent.click(
      screen.getAllByTestId('audit.filter.action.option').find((option) => option.dataset.value === 'event')!,
    );
    expect(router.state.location.search).toBe('?action=event&tab=audit');
    expect(screen.getByTestId('audit.filter.action')).toHaveValue('event');
    fireEvent.click(screen.getByTestId('audit.filter.reset'));
    expect(router.state.location.search).toBe('?tab=audit');
    await waitFor(() => expect(w.client.of(`GET /v1/orgs/${w.org}/audit`).at(-1)!.target).toContain(`task=${TASK}`));
  });
});

describe('the link of the task tab', () => {
  it('leads to the list page with the task and the filters, and names no number the hub does not give', async () => {
    const { w, wg } = await world();
    w.client.on(`GET /v1/orgs/${w.org}/audit`, () => ({ rows: rowsOf(w, wg), next_before: 'c1' }));
    const element = <AuditTab orgId={w.org} taskId={TASK} />;
    mount(w, [{ path: '/o/:org/t/:task', element }], `/o/${w.org}/t/${TASK}?tab=audit&action=event`);
    const link = await screen.findByTestId('audit.newest.show-all');
    expect(link).toHaveTextContent(/^Show all$/);
    expect(link).toHaveAttribute('href', `/o/${w.org}/audit?action=event&task=${TASK}`);
    expect(screen.queryByTestId('audit.more')).toBeNull();
  });

  it('never calls a first page without a row empty that names a next one, and still leads to the list page', async () => {
    const { w } = await world();
    w.client.on(`GET /v1/orgs/${w.org}/audit`, () => ({ rows: [], next_before: 'c1' }));
    const element = <AuditTab orgId={w.org} taskId={TASK} />;
    mount(w, [{ path: '/o/:org/t/:task', element }], `/o/${w.org}/t/${TASK}?tab=audit`);
    expect(await screen.findByTestId('audit.newest.show-all')).toBeInTheDocument();
    expect(screen.queryByTestId('audit.empty')).toBeNull();
  });
});

// WM-06 (ADR-906 section 2): a row names its task by its key while work management is on; the page pulls the sealed
// names itself (no name is in the store before it asks) and follows a switch that arrives late.
describe('audit view with work management', () => {
  it('names a task by its key on a cold start, after a late switch', async () => {
    const { w, wg } = await world();
    setSwitch(w.store, false);
    putTasks(w.store, [
      taskRow(
        { org: w.org, wg, me: w.me },
        { task_id: TASK, number: 7, key: { topic_id: WORK_TOPIC, number: 12 } },
      ) as TaskRow,
    ]);
    w.client.on(`GET /v1/scopes/${w.org}/events`, (_body, target) => {
      if (decodeURIComponent(target).includes('topic.key')) putSealed(w.store, w.org, workNames(w.org));
      return { events: [], next_before: null, head: 0 };
    });
    w.client.on(`GET /v1/scopes/${wg}/events`, () => ({ events: [], next_before: null, head: 0 }));
    w.client.on(`GET /v1/orgs/${w.org}/audit`, () => ({ rows: rowsOf(w, wg), next_before: null }));
    mountScreen(w);
    await waitFor(() => expect(within(row(9)).getByTestId('audit.row.task')).toHaveTextContent('Fix the build'));
    expect(within(row(9)).getByTestId('audit.row.task')).not.toHaveTextContent('SEC-12');
    act(() => setSwitch(w.store, true));
    await waitFor(() => expect(within(row(9)).getByTestId('audit.row.task')).toHaveTextContent('SEC-12 Fix the build'));
  });

  it('reads the row of a task the store does not hold once and names it by its key (a sign-in on this page)', async () => {
    const { w, wg } = await world();
    setSwitch(w.store, true);
    // no row of the task in the store: the page has it read
    w.client.on(`GET /v1/tasks/${TASK}`, () => ({
      task: taskRow(
        { org: w.org, wg, me: w.me },
        { task_id: TASK, number: 7, key: { topic_id: WORK_TOPIC, number: 12 } },
      ),
      sessions: [],
    }));
    w.client.on(`GET /v1/scopes/${w.org}/events`, (_body, target) => {
      if (decodeURIComponent(target).includes('topic.key')) putSealed(w.store, w.org, workNames(w.org));
      return { events: [], next_before: null, head: 0 };
    });
    w.client.on(`GET /v1/scopes/${wg}/events`, () => ({ events: [], next_before: null, head: 0 }));
    w.client.on(`GET /v1/orgs/${w.org}/audit`, () => ({ rows: rowsOf(w, wg), next_before: null }));
    expect(w.store.getState().tasks.tasks[TASK]).toBeUndefined();
    mountScreen(w);
    await waitFor(() => expect(within(row(9)).getByTestId('audit.row.task')).toHaveTextContent('SEC-12 Fix the build'));
    expect(w.client.of(`GET /v1/tasks/${TASK}`)).toHaveLength(1);
  });
});

describe('time inputs', () => {
  it('converts between unix ms and datetime-local values', () => {
    expect(localInput(null)).toBe('');
    const value = localInput(T0);
    expect(fromLocalInput(value)).toBe(T0);
    expect(fromLocalInput('')).toBeNull();
    expect(fromLocalInput('not a time')).toBeNull();
  });
});
