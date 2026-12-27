// U-WEB-ui-costs (ADR-1010, 06-web.md section 9.3; finding of Review 1): every page of the cost monitoring shows every
// state of its read - "Loading" until the first answer, a failure with its reason and "Reload" in place of the rows
// while nothing was read, the rows of the answer, and a failed re-read (on the interval, when visible again, after a
// reconnect) beside the rows it keeps, so they never look current, gone once a later read succeeds; the list
// of one person's tasks also a further page on its way and its failure beside the rows.
import { act, cleanup, fireEvent, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { HubError } from '../../../src/core/net/signedFetch';
import { REFRESH_MS } from '../../../src/ui/shell/header/billing';
import { ADA, ORG, overview, personAnswer, personTask, TASK_A, TASK_B } from '../../core/costs/fixtures';
import { open, paramsOf, reconnect, showPage } from './world';
import { readOn } from '../reach';

vi.mock('../../../src/ui/charts/UPlotChart', () => ({ default: () => <p data-testid="uplot" /> }));
vi.mock('../../../src/ui/pulls/hooks', () => ({ useTaskTitle: () => ({ status: 'missing' }) }));

const COSTS = `/o/${ORG}/costs`;

/** The seven pages: their address, the hub's answer and the rows that answer shows. */
const PAGES = [
  { page: 'overview', path: COSTS, body: () => overview(), rows: 'costs.person.row', count: 2 },
  { page: 'every person', path: `${COSTS}/people`, body: () => overview(), rows: 'costs.person.row', count: 2 },
  { page: 'every task', path: `${COSTS}/tasks`, body: () => overview(), rows: 'costs.task.row', count: 2 },
  { page: 'every model', path: `${COSTS}/models`, body: () => overview(), rows: 'costs.model.row', count: 2 },
  {
    page: 'one person',
    path: `${COSTS}/people/${ADA}`,
    body: () => personAnswer(ADA, [personTask(TASK_A, 1, true), personTask(TASK_B, 2, true)]),
    rows: 'costs.task.row',
    count: 2,
  },
  {
    page: "one person's tasks",
    path: `${COSTS}/people/${ADA}/tasks`,
    body: () => personAnswer(ADA, [personTask(TASK_A, 1, true), personTask(TASK_B, 2, true)]),
    rows: 'costs.task.row',
    count: 2,
  },
  {
    page: "one person's models",
    path: `${COSTS}/people/${ADA}/models`,
    body: () => personAnswer(ADA, []),
    rows: 'costs.model.row',
    count: 2,
  },
] as const;

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  showPage('visible');
});

const rows = (testId: string) => screen.queryAllByTestId(testId);

describe.each(PAGES)('the page $page', ({ path, body, rows: rowId, count }) => {
  it('shows "Loading" until the hub answers, and no rows', async () => {
    open(path, () => new Promise(() => undefined));
    expect(await screen.findByTestId('costs.loading')).toBeVisible();
    expect(screen.queryByTestId('costs.failed')).toBeNull();
    expect(rows(rowId)).toHaveLength(0);
  });

  it('shows a failure with "Reload" in place of the rows while nothing was read', async () => {
    open(path, () => {
      throw new HubError('unavailable', 503);
    });
    expect(await screen.findByTestId('costs.failed')).toHaveAttribute('data-code', 'unavailable');
    expect(screen.getAllByTestId('costs.failed')).toHaveLength(1);
    expect(screen.getByTestId('costs.reload')).toBeVisible();
    expect(screen.queryByTestId('costs.loading')).toBeNull();
    expect(rows(rowId)).toHaveLength(0);
  });

  it('shows the rows of the answer without a loading or failure line', async () => {
    open(path, body);
    await waitFor(() => expect(rows(rowId)).toHaveLength(count));
    expect(screen.queryByTestId('costs.loading')).toBeNull();
    expect(screen.queryByTestId('costs.failed')).toBeNull();
  });

  it('shows a failed re-read beside the rows it keeps, and drops it once a later read succeeds', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    let fail = false;
    const { targets, store } = open(path, () => {
      if (fail) throw new HubError('unavailable', 503);
      return body();
    });
    await waitFor(() => expect(rows(rowId)).toHaveLength(count));
    // the interval of the credit badge reads again and fails: the rows stay, the failure stands beside them
    fail = true;
    act(() => void vi.advanceTimersByTime(REFRESH_MS));
    expect(await screen.findByTestId('costs.failed')).toHaveAttribute('data-code', 'unavailable');
    expect(screen.getAllByTestId('costs.failed')).toHaveLength(1);
    expect(screen.getByTestId('costs.reload')).toBeVisible();
    expect(rows(rowId)).toHaveLength(count);
    // a reconnect reads again and succeeds: the failure is gone, the rows are current
    fail = false;
    act(() => reconnect(store));
    await waitFor(() => expect(screen.queryByTestId('costs.failed')).toBeNull());
    expect(rows(rowId)).toHaveLength(count);
    // visible again: it reads again and fails, said beside the rows once more
    fail = true;
    act(() => showPage('hidden'));
    act(() => showPage('visible'));
    expect(await screen.findByTestId('costs.failed')).toHaveAttribute('data-code', 'unavailable');
    expect(rows(rowId)).toHaveLength(count);
    // "Reload" beside the rows reads again
    fail = false;
    fireEvent.click(screen.getByTestId('costs.reload'));
    await waitFor(() => expect(screen.queryByTestId('costs.failed')).toBeNull());
    await waitFor(() => expect(rows(rowId)).toHaveLength(count));
    expect(targets()).toHaveLength(5);
  });
});

describe('the list of one person with a further page', () => {
  it('keeps its rows while the further page is on its way, says it is busy, and shows its failure beside them', async () => {
    let failMore: (failure: unknown) => void = () => undefined;
    open(`${COSTS}/people/${ADA}/tasks`, (target) => {
      if (paramsOf(target).before === 'c2') return new Promise((_, reject) => (failMore = reject));
      return personAnswer(ADA, [personTask(TASK_A, 1, true)], 'c2');
    });
    await waitFor(() => expect(rows('costs.task.row')).toHaveLength(1));
    readOn('costs.person.tasks.page.rows');
    const more = screen.getByTestId('costs.person.tasks.page.rows.older');
    expect(more).toHaveTextContent('Loading…');
    expect(rows('costs.task.row')).toHaveLength(1);
    expect(screen.queryByTestId('costs.failed')).toBeNull();
    await act(async () => failMore(new HubError('unavailable', 503)));
    expect(screen.getByTestId('costs.failed')).toHaveAttribute('data-code', 'unavailable');
    expect(rows('costs.task.row')).toHaveLength(1);
    expect(screen.getByTestId('costs.person.tasks.page.rows.retry')).toBeInTheDocument();
  });
});
