// U-WEB-task-charges-page (12-billing.md section 9; calm pages C4): the two full lists of the costs of a task - the
// sessions read page by page as the list is scrolled, a failed further page said above them and read again, a failed
// first read instead of the list; the people, read the same way, with a search by name - and the tab "Costs", which
// shows the first ten of each and links to all with the hub's number.
import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { HubError } from '../../../src/core/net/signedFetch';
import { putTasks, type TaskRow } from '../../../src/core/store/slices/tasks';
import { ChargesPeopleScreen, ChargesScreen } from '../../../src/ui/screens/task/ChargesScreen';
import { ChargesTab } from '../../../src/ui/task-tabs/charges/ChargesTab';
import { taskRow } from '../../core/tasks/world';
import { readOn, toEnd } from '../reach';
import { meta, mountPath, TASK, ticketWorld } from '../ticketing-kit';

afterEach(() => vi.restoreAllMocks());

const CHARGES = `GET /v1/tasks/${TASK}/charges`;
const totals = {
  tokens_micro_usd: 445_200,
  runtime_micro_usd: 3_000,
  total_micro_usd: 448_200,
  tokens: 1_100_000,
  runtime_ms: 30_000,
};
const session = (id: string) => ({ session_id: id, ...totals });
const person = (id: string | null) => ({ user_id: id, ...totals });

async function world() {
  const { t } = await ticketWorld();
  putTasks(t.store, [taskRow(t, { number: 7 }) as TaskRow]);
  meta(t, 10, TASK, { title: 'Own task' });
  return t;
}
type World = Awaited<ReturnType<typeof world>>;

const showSessions = (t: World) =>
  mountPath(t, '/o/:org/t/:task/charges', <ChargesScreen />, `/o/${t.org}/t/${TASK}/charges`);
const showPeople = (t: World) =>
  mountPath(t, '/o/:org/t/:task/charges/people', <ChargesPeopleScreen />, `/o/${t.org}/t/${TASK}/charges/people`);

describe('the full list of the charges of a task per session', () => {
  it('reads the further pages while scrolling and says a failed one with Read again', async () => {
    const t = await world();
    let fail = true;
    t.client.on(CHARGES, (_body, target) => {
      if (!target.includes('before='))
        return {
          sessions: Array.from({ length: 100 }, (_, n) => session(`s${String(n).padStart(7, '0')}`)),
          total_micro_usd: 1,
          next_before: 'c1',
        };
      if (fail) throw new HubError('unavailable', 503);
      return { sessions: [session('zlast000')], next_before: null };
    });
    showSessions(t);
    expect(await screen.findByText(/Session s0000000/)).toBeVisible();
    expect(screen.getByTestId('task.charges.page.title')).toHaveTextContent('Charges per session of Own task');
    expect(screen.getByTestId('task.charges.page.back')).toHaveAttribute('href', `/o/${t.org}/t/${TASK}?tab=charges`);
    // the end is watched once the page is settled
    await waitFor(() => toEnd('task.charges.page.rows'));
    await waitFor(() => readOn('task.charges.page.rows'));
    const failed = await screen.findByTestId('task.charges.page.more-failed');
    fail = false;
    fireEvent.click(within(failed).getByTestId('task.charges.page.more-failed.retry'));
    await waitFor(() => expect(screen.queryByTestId('task.charges.page.more-failed')).toBeNull());
    expect(t.client.of(CHARGES).map((call) => call.target.split('?')[1])).toEqual([
      'people=10&limit=100',
      'people=10&before=c1&limit=100',
      'people=10&before=c1&limit=100',
    ]);
  });

  it('says a failed first read instead of the list, then that the task has no charges', async () => {
    const t = await world();
    let fail = true;
    t.client.on(CHARGES, () => {
      if (fail) throw new HubError('unavailable', 503);
      return { sessions: [], total_micro_usd: 0, next_before: null };
    });
    showSessions(t);
    const failed = await screen.findByTestId('task.charges.page.failed');
    fail = false;
    fireEvent.click(within(failed).getByTestId('task.charges.page.failed.retry'));
    await waitFor(() =>
      expect(screen.getByTestId('task.charges.page.empty')).toHaveTextContent('No charges for this task.'),
    );
  });

  it('says when a hub without paging cut the list', async () => {
    const t = await world();
    t.client.on(CHARGES, (_body, target) => {
      if (target.includes('?')) throw new HubError('request_invalid', 400);
      return { sessions: [session('s1000000')], total_micro_usd: 1, truncated: true };
    });
    showSessions(t);
    expect(await screen.findByTestId('task.charges.page.truncated')).toBeVisible();
  });
});

describe('the charges of a task per person', () => {
  const PEOPLE = `${CHARGES}/people`;
  const newest = { sessions: [session('s1000000')], total_micro_usd: 1, next_before: null };

  it('shows the first ten in the tab with one link to all, named by the number of the hub', async () => {
    const t = await world();
    const people = [person(t.me.id), ...Array.from({ length: 9 }, (_, n) => person(`u${n}`))];
    t.client.on(CHARGES, () => ({ ...newest, total: 1, people, people_total: 12 }));
    mountPath(t, '/tab', <ChargesTab orgId={t.org} taskId={TASK} />, '/tab');
    expect(await screen.findAllByTestId('charges.people.item')).toHaveLength(10);
    const all = screen.getByTestId('charges.people.overview.show-all');
    expect(all).toHaveTextContent('12');
    expect(all).toHaveAttribute('href', `/o/${t.org}/t/${TASK}/charges/people`);
    expect(screen.queryByTestId('charges.sessions.overview.show-all')).toBeNull();
    expect(t.client.of(CHARGES).map((call) => call.target.split('?')[1])).toEqual(['people=10&limit=10']);
  });

  it('names the number of the sessions in the link to all of them', async () => {
    const t = await world();
    const sessions = Array.from({ length: 10 }, (_, n) => session(`s${n}000000`));
    t.client.on(CHARGES, () => ({ ...newest, sessions, next_before: 'c1', total: 41, people: [], people_total: 0 }));
    mountPath(t, '/tab', <ChargesTab orgId={t.org} taskId={TASK} />, '/tab');
    const all = await screen.findByTestId('charges.sessions.overview.show-all');
    expect(all).toHaveTextContent('41');
    expect(all).toHaveAttribute('href', `/o/${t.org}/t/${TASK}/charges`);
  });

  it('searches every person by name, reading the further pages by itself', async () => {
    const t = await world();
    const first = [person(t.me.id), ...Array.from({ length: 99 }, (_, n) => person(`u${n}`))];
    t.client.on(PEOPLE, (_body, target) =>
      target.includes('before=')
        ? { people: [person(null)], next_before: null, total: 101 }
        : { people: first, next_before: 'c1', total: 101 },
    );
    showPeople(t);
    await screen.findByTestId('task.charges.people.page.rows');
    fireEvent.change(screen.getByRole('searchbox', { name: 'Search people' }), { target: { value: 'not attr' } });
    // no loaded person matches: the end of the list is in view and asks for the next page
    await waitFor(() => {
      if (t.client.of(PEOPLE).length < 2) readOn('task.charges.people.page.rows');
      expect(t.client.of(PEOPLE)).toHaveLength(2);
    });
    await waitFor(() =>
      expect(screen.getByTestId('task.charges.people.page.rows').querySelectorAll('[data-user]')).toHaveLength(1),
    );
    expect(t.client.of(PEOPLE).map((call) => call.target.split('?')[1])).toEqual(['limit=100', 'before=c1&limit=100']);
  });

  it('orders the people by name on demand', async () => {
    const t = await world();
    t.client.on(PEOPLE, () => ({ people: [person(null), person(t.me.id)], next_before: null, total: 2 }));
    mountPath(
      t,
      '/o/:org/t/:task/charges/people',
      <ChargesPeopleScreen />,
      `/o/${t.org}/t/${TASK}/charges/people?sort=name`,
    );
    const rows = await screen.findByTestId('task.charges.people.page.rows');
    const words = [...rows.querySelectorAll('[data-user]')].map((row) => row.textContent!);
    expect(words).toHaveLength(2);
    expect(words).toEqual([...words].sort((a, b) => a.localeCompare(b, 'en')));
    expect(screen.getByTestId('task.charges.people.page.sort')).toBeInTheDocument();
  });

  it('says a failed first read of the people instead of the list, then that the task has no charges', async () => {
    const t = await world();
    let fail = true;
    t.client.on(PEOPLE, () => {
      if (fail) throw new HubError('unavailable', 503);
      return { people: [], next_before: null, total: 0 };
    });
    showPeople(t);
    const failed = await screen.findByTestId('task.charges.people.page.failed');
    expect(failed).toHaveAttribute('data-code', 'unavailable');
    fail = false;
    fireEvent.click(within(failed).getByTestId('task.charges.people.page.failed.retry'));
    await waitFor(() =>
      expect(screen.getByTestId('task.charges.people.page.empty')).toHaveTextContent('No charges for this task.'),
    );
    expect(t.client.of(PEOPLE)).toHaveLength(2);
  });

  it('says a failed further page above the people read before, with Read again', async () => {
    const t = await world();
    let fail = true;
    t.client.on(PEOPLE, (_body, target) => {
      if (!target.includes('before='))
        return { people: Array.from({ length: 100 }, (_, n) => person(`u${n}`)), next_before: 'c1', total: 101 };
      if (fail) throw new HubError('unavailable', 503);
      return { people: [person(null)], next_before: null, total: 101 };
    });
    showPeople(t);
    await screen.findByTestId('task.charges.people.page.rows');
    // the end is watched once the page is settled
    await waitFor(() => toEnd('task.charges.people.page.rows'));
    await waitFor(() => readOn('task.charges.people.page.rows'));
    const failed = await screen.findByTestId('task.charges.people.page.more-failed');
    fail = false;
    fireEvent.click(within(failed).getByTestId('task.charges.people.page.more-failed.retry'));
    await waitFor(() => expect(screen.queryByTestId('task.charges.people.page.more-failed')).toBeNull());
    expect(t.client.of(PEOPLE)).toHaveLength(3);
  });
});
