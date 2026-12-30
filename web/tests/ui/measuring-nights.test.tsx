// U-WEB-ui-measuring-nights (ADR-2852, 06-web.md section 5.5b): the nights without a measuring run in jsdom against the
// core test world and a fake hub - the card of the page with the newest ones and the way to every one, each reason in a
// sentence, the list page with its search, filters and further pages in the two orders of the hub, and an organization
// without a setting.
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter, useRoutes } from 'react-router-dom';
import { describe, expect, it } from 'vitest';
import { createI18n } from '../../src/core/i18n';
import { HubError } from '../../src/core/net/signedFetch';
import { I18nProvider } from '../../src/ui/i18n';
import { routes } from '../../src/ui/screens/repos/routes';
import { AppEnvProvider } from '../../src/ui/shell/context';
import { nightRow, OLDER, OLDEST, RUN, runPage, TASK } from '../core/measuring/answers';
import { taskWorld } from '../core/tasks/world';
import { appStandIn } from './app-stand-in';
import { readOn } from './reach';

const Pages = () => useRoutes(routes);
const API = { repo: null, alias: 'api' };

/** The page over a hub that answers `answer.now`, or refuses while it is null, and `further` for a further page of the
 *  nights; `reads` are the places asked for, `sorts` the orders. */
async function open(first: unknown, page = '', further: unknown = runPage([]), locale: 'de' | 'en' = 'en') {
  const t = await taskWorld({});
  const answer = { now: first };
  const reads: (string | null)[] = [];
  const sorts: (string | null)[] = [];
  t.client.on(`GET /v1/orgs/${t.org}/measuring-runs`, (_body, target) => {
    const asked = new URLSearchParams(target.split('?')[1] ?? '');
    const before = asked.get('nights_before');
    reads.push(before);
    sorts.push(asked.get('nights_sort'));
    if (answer.now === null) throw new HubError('unavailable', 503);
    return before === null ? answer.now : further;
  });
  const app = appStandIn({ store: t.store, tasks: t.context });
  render(
    <AppEnvProvider value={{ app, credentials: {} as never, origin: 'https://hub.example' }}>
      <I18nProvider value={createI18n(locale)}>
        <MemoryRouter initialEntries={[`/o/${t.org}/repos/measuring${page}`]}>
          <Pages />
        </MemoryRouter>
      </I18nProvider>
    </AppEnvProvider>,
  );
  return { t, answer, reads, sorts };
}

const shown = () => screen.getAllByTestId('measuring.night').map((night) => night.textContent);

describe('the nights on the page of the measuring runs', () => {
  it('are not there while every night had its run', async () => {
    await open(runPage([]));
    expect(await screen.findByTestId('measuring.repositories')).toBeInTheDocument();
    expect(screen.queryByTestId('measuring.nights')).toBeNull();
  });

  it('name the repository, the date and the reason, and explain themselves behind the symbol', async () => {
    await open(runPage([], { nights: [nightRow(RUN), nightRow(OLDER, { ...API, night: '2026-12-25' })] }));
    const [core, api] = await screen.findAllByTestId('measuring.night');
    expect(core).toHaveTextContent('dfxswiss/front-api');
    expect(core).toHaveTextContent('Dec 26, 2026');
    expect(core).toHaveTextContent('The hub did not look at the repository in that time');
    expect(api).toHaveTextContent('apiDec 25, 2026');
    expect(screen.queryByText(/Every night between 02:00 and 05:00/)).toBeNull();
    // both are here
    expect(screen.queryByRole('link', { name: 'Show all nights without a run' })).toBeNull();
  });

  it('show the three newest and lead to every one', async () => {
    const id = (n: number) => `${RUN.slice(0, -2)}c${n}`;
    await open(runPage([], { nights: [0, 1, 2, 3].map((n) => nightRow(id(n), { night: `2026-12-2${6 - n}` })) }));
    expect(await screen.findAllByTestId('measuring.night')).toHaveLength(3);
    fireEvent.click(screen.getByRole('link', { name: 'Show all nights without a run' }));
    await waitFor(() => expect(screen.getAllByTestId('measuring.night')).toHaveLength(4));
    expect(screen.getByTestId('measuring.nights.all.title')).toHaveTextContent('All nights without a run');
    fireEvent.click(screen.getByTestId('measuring.nights.all.back'));
    expect(await screen.findByTestId('measuring.repositories')).toBeInTheDocument();
  });

  it('lead to every one while the hub has more, however few are shown', async () => {
    await open(runPage([], { nights: [nightRow(RUN)], next_nights_before: RUN }));
    expect(await screen.findByRole('link', { name: 'Show all nights without a run' })).toBeInTheDocument();
  });

  it('stand beside the sentence that no run starts without a task', async () => {
    await open(runPage([], { setting: null, nights: [nightRow(RUN, { reason: 'no_task' })] }));
    expect(await screen.findByTestId('measuring.setting.none')).toHaveTextContent('neither at night nor by hand');
    expect(screen.getByTestId('measuring.night')).toHaveTextContent('The task the VMs belong to was not named.');
  });
});

describe('the list of every night without a run', () => {
  it.each([
    ['no_task', 'Die Aufgabe, zu der die VMs gehören, war nicht festgelegt.'],
    ['run_under_way', 'Ein anderer Lauf des Repositorys war noch im Gang.'],
    ['not_read', 'Der Hub hatte develop, die Listen dort oder ein weiteres nötiges Repository nicht gelesen.'],
    ['lists_not_read', 'Der Hub konnte die Listen des Repositorys nicht lesen.'],
    ['lists_moved', 'Die Listen auf develop änderten sich gerade.'],
    ['start_failed', 'Der Start scheiterte an einem Fehler des Hubs.'],
    ['no_pass', 'Der Hub sah in dieser Zeit nicht nach dem Repository, zum Beispiel weil er nicht lief.'],
  ])('says the reason %s in a sentence', async (reason, sentence) => {
    await open(runPage([], { nights: [nightRow(RUN, { reason })] }), '/nights/all', undefined, 'de');
    const night = await screen.findByTestId('measuring.night');
    expect(night).toHaveTextContent(sentence);
    expect(within(night).queryByTestId('measuring.code')).toBeNull();
  });

  it('shows the code of a reason without a sentence on demand', async () => {
    await open(runPage([], { nights: [nightRow(RUN, { reason: 'odd_one' })] }), '/nights/all');
    const night = await screen.findByTestId('measuring.night');
    expect(night).toHaveTextContent('The reason has no sentence on this page.');
    expect(night).not.toHaveTextContent('odd_one');
    fireEvent.click(within(night).getByRole('button', { name: 'Show the code' }));
    expect(night).toHaveTextContent('odd_one');
  });

  it('narrows by its filters and its search', async () => {
    const nights = [nightRow(RUN), nightRow(OLDER, { ...API, reason: 'not_read' }), nightRow(OLDEST, API)];
    await open(runPage([], { nights }), '/nights/all?reason=not_read');
    expect(await screen.findByTestId('measuring.night')).toHaveTextContent('api');
    fireEvent.click(screen.getByRole('button', { name: 'Reset' }));
    await waitFor(() => expect(shown()).toHaveLength(3));
    fireEvent.change(screen.getByRole('combobox', { name: 'Repository' }), { target: { value: 'dfxswiss/front-api' } });
    await waitFor(() => expect(shown()).toHaveLength(1));
    fireEvent.click(screen.getByRole('button', { name: 'Reset' }));
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'had not read' } });
    await waitFor(() => expect(shown()).toHaveLength(1));
    expect(shown()[0]).toContain('api');
    // the hub names no number of the nights, so the page states none, narrowed or whole
    expect(screen.queryByTestId('measuring.nights.all.count')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Reset' }));
    await waitFor(() => expect(shown()).toHaveLength(3));
    expect(screen.queryByTestId('measuring.nights.all.count')).toBeNull();
  });

  it("keeps the hub's order over its pages, the newest first for an address that names an unknown one", async () => {
    const further = runPage([], { nights: [nightRow(OLDEST, API)] });
    const first = runPage([], { nights: [nightRow(TASK), nightRow(RUN)], next_nights_before: RUN });
    const { reads, sorts } = await open(first, '/nights/all?sort=repo', further);
    expect(await screen.findAllByTestId('measuring.night')).toHaveLength(2);
    readOn('measuring.nights.all.rows');
    await waitFor(() => expect(shown()).toHaveLength(3));
    expect(reads).toEqual([null, RUN]);
    expect(sorts).toEqual(['newest', 'newest']);
    expect(shown().map((night) => night?.includes('front-api'))).toEqual([true, true, false]);
    expect(screen.getByTestId('measuring.nights.all.sort')).toHaveValue('newest');
  });

  it('asks the hub for the oldest first and for the further pages of that order', async () => {
    const further = runPage([], { nights: [nightRow(TASK)] });
    const { answer, reads, sorts } = await open(runPage([], { nights: [nightRow(TASK)] }), '/nights/all', further);
    expect(await screen.findAllByTestId('measuring.night')).toHaveLength(1);
    answer.now = runPage([], { nights: [nightRow(OLDEST, API), nightRow(RUN)], next_nights_before: RUN });
    fireEvent.change(screen.getByTestId('measuring.nights.all.sort'), { target: { value: 'oldest' } });
    await waitFor(() => expect(shown()).toHaveLength(2));
    readOn('measuring.nights.all.rows');
    await waitFor(() => expect(shown()).toHaveLength(3));
    expect(reads).toEqual([null, null, RUN]);
    expect(sorts).toEqual(['newest', 'oldest', 'oldest']);
    expect(shown().map((night) => night?.includes('front-api'))).toEqual([false, true, true]);
    expect(screen.getByTestId('measuring.nights.all.sort')).toHaveValue('oldest');
  });

  it('says that the first read failed, and that no night passed without a run', async () => {
    const { answer } = await open(null, '/nights/all');
    expect(await screen.findByRole('alert')).toHaveTextContent('The nights without a run could not be read.');
    answer.now = runPage([]);
    fireEvent.click(screen.getByTestId('measuring.nights.all.retry'));
    expect(await screen.findByText('No night has passed without a measuring run.')).toBeInTheDocument();
  });
});
