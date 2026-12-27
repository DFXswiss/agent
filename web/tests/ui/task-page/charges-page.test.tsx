// U-WEB-task-charges-page (12-billing.md section 9; calm pages C4): the two full lists of the costs of a task - the
// sessions read page by page as the list is scrolled, a failed further page said above them and read again, a failed
// first read instead of the list; the people of the hub's answer with a search by name - and the tab "Costs", which
// shows the first ten people and links to all.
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
    expect(screen.getByTestId('task.charges.page.title')).toHaveTextContent('Charges per session of #7 Own task');
    expect(screen.getByTestId('task.charges.page.back')).toHaveAttribute(
      'href',
      `/o/${t.org}/t/${TASK}?tab=charges`,
    );
    toEnd('task.charges.page.rows');
    readOn('task.charges.page.rows');
    const failed = await screen.findByTestId('task.charges.page.more-failed');
    fail = false;
    fireEvent.click(within(failed).getByTestId('task.charges.page.more-failed.retry'));
    await waitFor(() => expect(screen.queryByTestId('task.charges.page.more-failed')).toBeNull());
    expect(t.client.of(CHARGES).map((call) => call.target.split('?')[1])).toEqual([
      'limit=100',
      'before=c1&limit=100',
      'before=c1&limit=100',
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
  const people = (t: World) => [
    person(t.me.id),
    ...Array.from({ length: 10 }, (_, n) => person(`u${n}`)),
    person(null),
  ];

  it('shows the first ten in the tab with one link to all', async () => {
    const t = await world();
    t.client.on(CHARGES, () => ({
      sessions: [session('s1000000')],
      total_micro_usd: 1,
      next_before: null,
      people: people(t),
    }));
    mountPath(t, '/tab', <ChargesTab orgId={t.org} taskId={TASK} />, '/tab');
    expect(await screen.findAllByTestId('charges.people.item')).toHaveLength(10);
    const all = screen.getByTestId('charges.people.overview.show-all');
    expect(all).toHaveTextContent(/^Show all$/);
    expect(all).toHaveAttribute('href', `/o/${t.org}/t/${TASK}/charges/people`);
    expect(screen.queryByTestId('charges.sessions.overview.show-all')).toBeNull();
  });

  it('lists every person of the answer and searches them by name', async () => {
    const t = await world();
    t.client.on(CHARGES, () => ({ sessions: [], total_micro_usd: 1, next_before: null, people: people(t) }));
    showPeople(t);
    const rows = await screen.findByTestId('task.charges.people.page.rows');
    await waitFor(() => expect(rows.querySelectorAll('[data-user]')).toHaveLength(12));
    fireEvent.change(screen.getByRole('searchbox', { name: 'Search people' }), { target: { value: 'not attr' } });
    await waitFor(() =>
      expect(screen.getByTestId('task.charges.people.page.rows').querySelectorAll('[data-user]')).toHaveLength(1),
    );
  });
});
