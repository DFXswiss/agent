// WM-11 (ADR-906 section 6): the query field of the task overview beside the simple filters, in jsdom against the
// core test world - only while the hub has work management on; its completion; a refusal with its place; the hub part
// in the list's request with the reader's zone and the browser part over the loaded rows (and the rows a lock passed
// over, in the list and in the table); a key resolved by the hub; and the saved filters (save as private or shared,
// apply, rename, share, delete; a refusal in words).
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { createMemoryRouter, RouterProvider } from 'react-router-dom';
import { afterEach, describe, expect, it } from 'vitest';
import { b64uDecode } from '../../src/core/encoding/b64u';
import { fromUtf8 } from '../../src/core/encoding/bytes';
import { openEvent } from '../../src/core/crypto/event';
import { createI18n } from '../../src/core/i18n';
import { epochKey, ORG } from '../../src/core/log/state';
import { HubError } from '../../src/core/net/signedFetch';
import { setConfig } from '../../src/core/store/slices/config';
import { type EventEntry, putEvents } from '../../src/core/store/slices/events';
import type { TaskRow } from '../../src/core/store/slices/tasks';
import { WORK_MANAGEMENT } from '../../src/core/work/features';
import { I18nProvider } from '../../src/ui/i18n';
import { PROVIDER_FUTURE, ROUTER_FUTURE } from '../../src/ui/router';
import { OverviewScreen } from '../../src/ui/screens/tasks/OverviewScreen';
import { AppEnvProvider } from '../../src/ui/shell/context';
import { CONFIG } from '../core/account/hub';
import { taskRow, type TaskWorld, taskWorld } from '../core/tasks/world';
import { appStandIn } from './app-stand-in';
import { infoText } from './calm/info-text';

const A = '0190f000-0000-7000-8000-00000000000a';
const B = '0190f000-0000-7000-8000-00000000000b';
const C = '0190f000-0000-7000-8000-00000000000c';
const TOPIC = '0190f000-0000-7000-8000-0000000000c1';
const FILTER = '0190f000-0000-7000-8000-0000000000f1';
const OTHER = '0190f000-0000-7000-8000-0000000000ee';
const LABEL = '0190f000-0000-7000-8000-0000000000e1';

afterEach(cleanup);

/** The answer to the key `SEC-2`, which the hub gives only when the test says so (after the query moved on). */
const late = (() => {
  let resolve: (value: unknown) => void = () => undefined;
  const promise = new Promise((done) => {
    resolve = done;
  });
  return { promise, resolve: (value: unknown) => resolve(value) };
})();

let seq = 100;
function event(t: TaskWorld, scope: string, header: Record<string, unknown>, body: unknown): EventEntry {
  seq += 1;
  return {
    org: t.org,
    scopeId: scope,
    scopeSeq: seq,
    receivedAt: null,
    event: {},
    status: 'verified',
    code: null,
    header: { id: `${scope}-${seq}`, ts: '2026-11-21T12:00:00.000Z', author: t.me.id, ...header },
    body,
  };
}

/** The body of a sealed org-scope event of the user. */
async function opened(t: TaskWorld, sealed: unknown): Promise<Record<string, unknown>> {
  const key = t.world.held.get(t.me.id)!.get(epochKey(ORG, t.org, t.world.state.epoch(ORG, t.org)))!;
  return JSON.parse(fromUtf8(await openEvent(key, sealed, b64uDecode(t.me.identity.public().sig))));
}

/** Ada's org with three tasks (the third's title cannot be verified), a topic with the key prefix SEC and a filter
 *  another member shares; `on`: the hub has work management on. */
async function world(on = true) {
  const t = await taskWorld();
  t.store.update('me', (me) => ({
    ...me,
    profile: { orgs: [{ org_id: t.org, role: 'admin', private: true, default_wg: t.wg }] },
  }));
  setConfig(t.store, { ...CONFIG, features: { [WORK_MANAGEMENT]: on } } as never);
  const rowA = taskRow(t, { task_id: A, number: 1, topic_id: TOPIC, status: 'todo', main_session_id: null }) as TaskRow;
  const rowB = taskRow(t, { task_id: B, number: 2, status: 'todo', main_session_id: null }) as TaskRow;
  const rowC = taskRow(t, { task_id: C, number: 3, status: 'todo', main_session_id: null, title_event_id: 'bad' });
  putEvents(t.store, t.org, [
    event(t, t.org, { kind: 'org.profile' }, { name: 'Acme' }),
    event(t, t.org, { kind: 'wg.profile', wg: t.wg }, { name: 'Default' }),
    event(t, t.org, { kind: 'member.profile', ref: t.me.id }, { display_name: 'Ada' }),
    event(t, t.org, { kind: 'topic.profile', ref: TOPIC }, { name: 'Security' }),
    event(t, t.org, { kind: 'topic.key', ref: TOPIC }, { key: 'SEC', former_keys: [] }),
    event(t, t.org, { kind: 'label.profile', ref: LABEL }, { name: 'backend', color: 'blue' }),
    event(
      t,
      t.org,
      { kind: 'filter.profile', ref: FILTER, author: OTHER },
      { name: 'Team open', shared: true, query: 'status = todo' },
    ),
  ]);
  putEvents(t.store, t.wg, [
    event(t, t.wg, { kind: 'task.meta', task: A }, { title: 'Rotate keys' }),
    event(t, t.wg, { kind: 'task.meta', task: B }, { title: 'Audit logs' }),
    {
      org: t.org,
      scopeId: t.wg,
      scopeSeq: 999,
      receivedAt: null,
      event: { header: { id: 'bad' } },
      // the third task's ticket is sealed under a key this browser does not hold
      status: 'locked',
      code: 'key_missing',
      header: { id: 'bad', author: t.me.id, kind: 'task.meta', task: C },
      body: null,
    } as unknown as EventEntry,
  ]);
  t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, () => ({ tasks: [rowA, rowB, rowC], next_before: null }));
  t.client.on(`GET /v1/orgs/${t.org}/tasks/counts`, () => ({
    by_status: { todo: 3, inProgress: 0, completed: 0 },
    by_urgency: { low: 0, normal: 3, high: 0, urgent: 0 },
    by_overview: { working: 0, waiting: 0, no_agent: 3 },
    total: 3,
  }));
  t.client.on(`GET /v1/orgs/${t.org}/topics/${TOPIC}/keys/1`, () => ({ task_id: A, current: true }));
  t.client.on(`GET /v1/orgs/${t.org}/topics/${TOPIC}/keys/2`, () => late.promise);
  t.client.on(`GET /v1/orgs/${t.org}/topics/${TOPIC}/keys/9`, () => {
    throw new HubError('not_found', 404);
  });
  t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_before: null }));
  t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_before: null }));
  // the hub keeps a written filter and the reader reads it back
  let written = 0;
  t.client.on('POST /v1/events', async (body) => {
    written += 1;
    const sealed = (body as { events: { event: { header: Record<string, unknown> } }[] }).events[0]!.event;
    putEvents(t.store, t.org, [
      { ...event(t, t.org, sealed.header, await opened(t, sealed)), scopeSeq: 500 + written },
    ]);
    return { results: [{ id: 'x', scope_id: t.org, scope_seq: 500 + written }] };
  });
  return t;
}

function mount(t: TaskWorld, search = '') {
  const router = createMemoryRouter([{ path: '/o/:org/tasks/all', element: <OverviewScreen /> }], {
    initialEntries: [`/o/${t.org}/tasks/all${search}`],
    future: ROUTER_FUTURE,
  });
  const app = appStandIn({ store: t.store, tasks: t.context });
  render(
    <AppEnvProvider value={{ app, credentials: {} as never, origin: 'https://hub.example' }}>
      <I18nProvider value={createI18n('en')}>
        <RouterProvider router={router} future={PROVIDER_FUTURE} />
      </I18nProvider>
    </AppEnvProvider>,
  );
  return router;
}

const titles = () => screen.queryAllByTestId('tasks.row.title').map((item) => item.textContent);
const input = () => screen.getByTestId('query.input') as HTMLInputElement;
const type = (text: string) => {
  fireEvent.focusIn(input());
  fireEvent.change(input(), { target: { value: text, selectionStart: text.length } });
};
const apply = (text: string) => {
  type(text);
  fireEvent.click(screen.getByTestId('query.apply'));
};
const listTargets = (t: TaskWorld) => t.client.of(`GET /v1/workgroups/${t.wg}/tasks`).map((call) => call.target);

describe('the query field of the task overview (WM-11)', () => {
  it('is no part of the page while the hub has work management off', async () => {
    const t = await world(false);
    mount(t, '#query=status%20%3D%20todo');
    await waitFor(() => expect(titles()).toHaveLength(3));
    expect(screen.queryByTestId('query')).toBeNull();
    expect(listTargets(t).some((target) => target.includes('query='))).toBe(false);
  });

  it('keeps the text of the query in the fragment: never in the query of the address nor in a request', async () => {
    const t = await world();
    // a link of the page with the query in its fragment applies it
    const router = mount(t, '?open=1#query=title%20~%20rotat');
    await waitFor(() => expect(titles()).toEqual([expect.stringContaining('Rotate keys')]));
    expect(input().value).toBe('title ~ rotat');
    // a query with a sealed name and title words: the address's fragment holds it, its query keeps what it had
    apply('assignee = Ada AND title ~ rotat');
    await waitFor(() => expect(router.state.location.hash).toBe('#query=assignee+%3D+Ada+AND+title+%7E+rotat'));
    expect(router.state.location.search).toBe('?open=1');
    await waitFor(() => expect(titles()).toEqual([expect.stringContaining('Rotate keys')]));
    // no request names the text, a sealed name or a title word: the hub gets the tree of IDs alone
    const targets = t.client.calls.map((call) => decodeURIComponent(call.target.replaceAll('+', ' ')));
    expect(targets.some((target) => target.includes(t.me.id))).toBe(true);
    for (const word of ['Ada', 'rotat', 'title ~', 'assignee = ']) {
      expect(targets.filter((target) => target.includes(word))).toEqual([]);
    }
    // cleared: the fragment holds nothing more, the query of the address stays
    fireEvent.click(screen.getByTestId('query.clear'));
    await waitFor(() => expect(router.state.location.hash).toBe(''));
    expect(router.state.location.search).toBe('?open=1');
  });

  it('offers the options only while the field or one of its controls has the focus', async () => {
    const t = await world();
    mount(t);
    await waitFor(() => expect(titles()).toHaveLength(3));
    // at rest the landing page shows no list of options (ADR-796, C3 and C8)
    expect(screen.queryByTestId('query.suggestions')).toBeNull();
    fireEvent.focusIn(input());
    expect(screen.getAllByTestId('query.suggestion')).toHaveLength(20);
    // tabbing from the field to an option keeps them; a press on an option keeps the focus in the field
    const option = screen.getAllByTestId('query.suggestion')[0]!;
    fireEvent.focusOut(input(), { relatedTarget: option });
    fireEvent.focusIn(option);
    expect(screen.getByTestId('query.suggestions')).toBeInTheDocument();
    expect(fireEvent.mouseDown(option)).toBe(false);
    fireEvent.mouseUp(option);
    // leaving the field and its controls closes them
    fireEvent.focusOut(option, { relatedTarget: document.body });
    expect(screen.queryByTestId('query.suggestions')).toBeNull();
  });

  it('closes the options when the query is applied or on Escape, and opens them on the next input or caret move', async () => {
    const t = await world();
    mount(t);
    await waitFor(() => expect(titles()).toHaveLength(3));
    const options = () => screen.queryAllByTestId('query.suggestion').map((node) => node.textContent);
    act(() => input().focus());
    type('status = tod');
    expect(options()).toEqual(['todo']);
    // applied by Enter: the refusal is shown and no option floats over it, the focus stays in the field
    fireEvent.submit(input().form!);
    await waitFor(() => expect(screen.getByTestId('query.problem')).toHaveTextContent('No such name (status)'));
    expect(screen.queryByTestId('query.suggestions')).toBeNull();
    expect(document.activeElement).toBe(input());
    // the next input opens them again
    type('status = to');
    expect(options()).toEqual(['todo']);
    // applied by the button: closed as well
    fireEvent.click(screen.getByTestId('query.apply'));
    expect(screen.queryByTestId('query.suggestions')).toBeNull();
    // a move of the caret opens them again; staying at the same place does not
    act(() => input().focus());
    fireEvent.keyUp(input(), { key: 'Enter' });
    expect(screen.queryByTestId('query.suggestions')).toBeNull();
    input().setSelectionRange(0, 0);
    fireEvent.keyUp(input(), { key: 'Home' });
    expect(options()).toContain('status');
    // Escape closes them and does nothing else: no handler further up hears it, the text stays
    let heard = 0;
    const listen = () => (heard += 1);
    document.addEventListener('keydown', listen);
    expect(fireEvent.keyDown(input(), { key: 'Escape' })).toBe(false);
    expect(screen.queryByTestId('query.suggestions')).toBeNull();
    expect(input().value).toBe('status = to');
    // with the options closed, Escape is the page's again
    expect(fireEvent.keyDown(input(), { key: 'Escape' })).toBe(true);
    expect(heard).toBe(1);
    // Escape on an option closes them and puts the focus back into the field
    type('status = t');
    const option = screen.getAllByTestId('query.suggestion')[0]!;
    act(() => option.focus());
    fireEvent.keyDown(option, { key: 'Escape' });
    expect(screen.queryByTestId('query.suggestions')).toBeNull();
    expect(document.activeElement).toBe(input());
    document.removeEventListener('keydown', listen);
  });

  it('completes, refuses with the place, sends the hub part with the zone and evaluates the rest', async () => {
    const t = await world();
    const router = mount(t);
    await waitFor(() => expect(titles()).toHaveLength(3));
    // the completion: the values of the field, inserted at the caret
    type('status = ');
    await waitFor(() => expect(screen.getAllByTestId('query.suggestion').map((n) => n.textContent)).toContain('todo'));
    fireEvent.click(screen.getAllByTestId('query.suggestion').find((node) => node.textContent === 'todo')!);
    expect(input().value).toBe('status = todo');
    // the caret moved to the start (Home): what may stand there, the fields
    act(() => input().focus());
    input().setSelectionRange(0, 0);
    fireEvent.keyUp(input(), { key: 'Home' });
    await waitFor(() =>
      expect(screen.getAllByTestId('query.suggestion').map((n) => n.textContent)).toContain('status'),
    );
    // a text that is no query: the parser's refusal with its character, the resolver's with its field
    apply('title ~');
    await waitFor(() => expect(screen.getByTestId('query.problem')).toHaveTextContent('character 8'));
    // a text the field refuses is not offered for saving as a filter
    expect(screen.queryByTestId('query.filters.save-as')).toBeNull();
    apply('nosuch = 1');
    await waitFor(() => expect(screen.getByTestId('query.problem')).toHaveTextContent('No such field (nosuch)'));
    apply('status = maybe');
    await waitFor(() => expect(screen.getByTestId('query.problem')).toHaveTextContent('No such name (status)'));
    apply('number = x');
    await waitFor(() => expect(screen.getByTestId('query.problem')).toHaveTextContent('takes (number)'));
    // the hub part goes to the hub with the reader's zone; the browser evaluates the title
    apply('status = todo AND title ~ rot');
    await waitFor(() => expect(titles()).toEqual([expect.stringContaining('Rotate keys')]));
    expect(router.state.location.hash).toContain('query=');
    expect(router.state.location.search).not.toContain('query=');
    expect(screen.getByTestId('query.scan')).toBeInTheDocument();
    const tree = encodeURIComponent(JSON.stringify({ where: { field: 'status', op: '=', value: 'todo' } }));
    await waitFor(() => expect(listTargets(t).some((target) => target.includes(`query=${tree}`))).toBe(true));
    expect(listTargets(t).some((target) => target.includes('tz='))).toBe(true);
    // the third task's title cannot be verified: a lock passed it over, and the list says so
    expect(screen.getByTestId('query.locked')).toHaveTextContent('1 loaded tasks were passed over');
    // the table says it as well
    fireEvent.click(screen.getByTestId('tasks.mode.table'));
    await waitFor(() => expect(screen.getByTestId('table')).toBeInTheDocument());
    expect(screen.getByTestId('query.locked')).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('tasks.mode.list'));
    // an order of the query orders the loaded rows in the browser
    apply('ORDER BY number DESC');
    await waitFor(() =>
      expect(titles()).toEqual([
        expect.any(String),
        expect.stringContaining('Audit logs'),
        expect.stringContaining('Rotate keys'),
      ]),
    );
    // a key the hub resolves to no task is a name the resolver does not know
    apply('key = SEC-9');
    await waitFor(() => expect(screen.getByTestId('query.problem')).toHaveTextContent('No such name (task)'));
    // a key is resolved by the hub to its task, which the hub part names by its ID; a resolution that comes after
    // the query changed is dropped
    apply('key = SEC-2');
    // nor is a query whose keys the hub has not resolved yet
    expect(screen.queryByTestId('query.filters.save-as')).toBeNull();
    apply('key = SEC-1 AND label = backend');
    const byKey = encodeURIComponent(JSON.stringify({ where: { field: 'task', op: '=', value: A } }));
    await waitFor(() => expect(listTargets(t).some((target) => target.includes(`query=${byKey}`))).toBe(true));
    await act(async () => late.resolve({ task_id: B, current: true }));
    // an empty text applies no query
    apply('  ');
    await waitFor(() => expect(router.state.location.hash).not.toContain('query='));
    apply('status = todo');
    // clearing the query leaves the address and the list as before
    fireEvent.click(screen.getByTestId('query.clear'));
    await waitFor(() => expect(router.state.location.hash).not.toContain('query='));
    expect(input().value).toBe('');
  });

  it('applies, saves, renames, shares and deletes saved filters', async () => {
    const t = await world();
    mount(t);
    // another member's shared filter is listed and applied
    await waitFor(() => expect(screen.getAllByTestId('query.filters.option')).toHaveLength(1));
    expect(screen.getByTestId('query.filters.option')).toHaveTextContent('Team open (shared by a member)');
    fireEvent.click(screen.getByTestId('query.filters.option'));
    await waitFor(() => expect(input().value).toBe('status = todo'));
    expect(screen.getByTestId('query.filters.applied')).toHaveTextContent('Team open');
    expect(screen.queryByTestId('query.filters.rename')).toBeNull();
    // saved as an own shared filter: listed and applied
    fireEvent.click(screen.getByTestId('query.filters.save-as'));
    fireEvent.change(screen.getByTestId('query.filters.name'), { target: { value: 'Mine' } });
    fireEvent.click(screen.getByTestId('query.filters.shared'));
    fireEvent.click(screen.getByTestId('query.filters.submit'));
    await waitFor(() => expect(screen.getByTestId('query.filters.applied')).toHaveTextContent('Mine (shared)'));
    // renamed, then made private
    await waitFor(() => expect(screen.getByTestId('query.filters.rename')).toBeEnabled());
    fireEvent.click(screen.getByTestId('query.filters.rename'));
    fireEvent.change(screen.getByTestId('query.filters.name'), { target: { value: 'Ours' } });
    fireEvent.click(screen.getByTestId('query.filters.submit'));
    await waitFor(() => expect(screen.getByTestId('query.filters.applied')).toHaveTextContent('Ours (shared)'));
    await waitFor(() => expect(screen.getByTestId('query.filters.share')).toBeEnabled());
    fireEvent.click(screen.getByTestId('query.filters.share'));
    await waitFor(() => expect(screen.getByTestId('query.filters.share')).toHaveTextContent(/^Share$/));
    expect(screen.getByTestId('query.filters.applied')).toHaveTextContent(/^Applied: Ours$/);
    // a rename form left open closes once another query is applied, and stays closed when the filter comes back
    fireEvent.click(screen.getByTestId('query.filters.rename'));
    fireEvent.change(screen.getByTestId('query.filters.name'), { target: { value: 'Stale' } });
    apply('status = todo AND label = backend');
    await waitFor(() => expect(screen.queryByTestId('query.filters.applied')).toBeNull());
    expect(screen.queryByTestId('query.filters.form')).toBeNull();
    expect(screen.queryByTestId('query.filters.error')).toBeNull();
    fireEvent.click(screen.getAllByTestId('query.filters.option').find((node) => node.textContent === 'Ours')!);
    await waitFor(() => expect(screen.getByTestId('query.filters.applied')).toHaveTextContent(/^Applied: Ours$/));
    expect(screen.queryByTestId('query.filters.form')).toBeNull();
    // a second filter under the same name is refused in words; cancelling closes the form
    fireEvent.click(screen.getByTestId('query.filters.save-as'));
    fireEvent.change(screen.getByTestId('query.filters.name'), { target: { value: 'ours' } });
    fireEvent.click(screen.getByTestId('query.filters.submit'));
    await waitFor(() =>
      expect(screen.getByTestId('query.filters.error')).toHaveTextContent('You have a filter of this name already.'),
    );
    fireEvent.click(screen.getByTestId('query.filters.cancel'));
    expect(screen.queryByTestId('query.filters.form')).toBeNull();
    // a refusal of the hub without words of its own
    t.client.on('POST /v1/events', () => {
      throw new HubError('unavailable', 503);
    });
    fireEvent.click(screen.getByTestId('query.filters.share'));
    await waitFor(() =>
      expect(screen.getByTestId('query.filters.error')).toHaveTextContent('could not be saved (unavailable)'),
    );
    t.client.on('POST /v1/events', async (body) => {
      const sealed = (body as { events: { event: { header: Record<string, unknown> } }[] }).events[0]!.event;
      putEvents(t.store, t.org, [{ ...event(t, t.org, sealed.header, await opened(t, sealed)), scopeSeq: 900 }]);
      return { results: [{ id: 'x', scope_id: t.org, scope_seq: 900 }] };
    });
    // deleted after confirming (keeping it first)
    fireEvent.click(screen.getByTestId('query.filters.delete'));
    fireEvent.click(screen.getByTestId('query.filters.keep'));
    expect(screen.queryByTestId('query.filters.confirm')).toBeNull();
    fireEvent.click(screen.getByTestId('query.filters.delete'));
    // the confirmation is a named alert dialog (ADR-906 section 10, "Accessibility")
    expect(screen.getByRole('alertdialog', { name: /^Delete the filter Ours\?/ })).toBeInTheDocument();
    await act(async () => {
      fireEvent.click(screen.getByTestId('query.filters.confirm-delete'));
    });
    await waitFor(() => expect(screen.getAllByTestId('query.filters.option')).toHaveLength(1));
    expect(screen.queryByTestId('query.filters.applied')).toBeNull();
  });

  it('searches the saved filters when there are more than the picker shows', async () => {
    const t = await world();
    const ids = Array.from(
      { length: 21 },
      (_, index) => `0190f000-0000-7000-8000-0000000002${String(index).padStart(2, '0')}`,
    );
    putEvents(
      t.store,
      t.org,
      ids.map((id, index) =>
        event(
          t,
          t.org,
          { kind: 'filter.profile', ref: id, author: OTHER },
          { name: `Filter ${index}`, shared: true, query: '' },
        ),
      ),
    );
    mount(t);
    await waitFor(() => expect(screen.getByTestId('query.filters.picker.search')).toBeInTheDocument());
    fireEvent.change(screen.getByTestId('query.filters.picker.search'), { target: { value: 'filter 20' } });
    await waitFor(() =>
      expect(screen.getAllByTestId('query.filters.option').map((node) => node.textContent)).toEqual([
        'Filter 20 (shared by a member)',
      ]),
    );
  });

  it('shows the field when the names and filters cannot be read', async () => {
    const t = await world();
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => {
      throw new HubError('unavailable', 503);
    });
    mount(t);
    await waitFor(() => expect(screen.getByTestId('query.filters.none')).toBeInTheDocument());
    expect(screen.getByTestId('query.input')).toBeInTheDocument();
    expect(infoText('query.info')).toContain('your browser the sealed fields');
  });

  it('applies an empty saved filter as no query, and says when no filter is saved', async () => {
    const t = await world();
    putEvents(t.store, t.org, [
      event(t, t.org, { kind: 'filter.profile', ref: FILTER, author: OTHER }, { name: 'All', shared: true, query: '' }),
    ]);
    mount(t, '#query=status%20%3D%20todo');
    await waitFor(() => expect(screen.getAllByTestId('query.filters.option')).toHaveLength(1));
    fireEvent.click(screen.getByTestId('query.filters.option'));
    await waitFor(() => expect(input().value).toBe(''));
    putEvents(t.store, t.org, [
      event(
        t,
        t.org,
        { kind: 'filter.profile', ref: FILTER, author: OTHER },
        { name: 'All', shared: true, query: '', deleted: true },
      ),
    ]);
    await waitFor(() => expect(screen.getByTestId('query.filters.none')).toBeInTheDocument());
    // "Reset" of the filter card clears the query with every other filter
    apply('status = todo');
    await waitFor(() => expect(screen.getByTestId('query.clear')).toBeInTheDocument());
  });
});
