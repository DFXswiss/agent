// U-WEB-ui-measuring (ADR-2852, 06-web.md section 5.5b): the page of the measuring runs and their list page in jsdom
// against the core test world and a fake hub - the newest runs with state, counts, reason and pull request and the way
// to every one, the start of one repository and of all with what each gave, the stop, the setting, what a member who is
// no administrator sees, the search, filters and further pages of the list, the read again and its failure.
import { act, cleanup, fireEvent, render, renderHook, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter, useRoutes } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { createI18n } from '../../src/core/i18n';
import { HubError } from '../../src/core/net/signedFetch';
import { putEvents } from '../../src/core/store/slices/events';
import { frames } from '../../src/core/store/slices/repos';
import { I18nProvider } from '../../src/ui/i18n';
import { routes } from '../../src/ui/screens/repos/routes';
import { useRuns } from '../../src/ui/screens/repos/useRuns';
import { AppEnvProvider } from '../../src/ui/shell/context';
import { givenUpRow, OLDER, OLDEST, RUN, runPage, runRow, SETTING, TASK } from '../core/measuring/answers';
import { type TaskWorld, taskWorld, type WorldOptions } from '../core/tasks/world';
import { appStandIn } from './app-stand-in';
import { readOn } from './reach';
import { entry } from './ticketing-kit';

const Pages = () => useRoutes(routes);

/** The page over a hub that answers `answer.now`, or refuses while it is null, and `older` (else one run) for a further
 *  page; `reads` are the queries asked. */
async function open(
  first: unknown,
  options: WorldOptions = {},
  locale: 'de' | 'en' = 'en',
  page = '',
  older?: () => unknown,
) {
  const t = await taskWorld(options);
  const answer = { now: first as unknown };
  const further = { now: older ?? (() => runPage([runRow(OLDER, { night: null, started_by: t.me.id })])) };
  const reads: (string | null)[] = [];
  t.client.on(`GET /v1/orgs/${t.org}/measuring-runs`, (_body, target) => {
    const asked = new URLSearchParams(target.split('?')[1] ?? '');
    // the place of a further page, of the runs or of the rows given up
    const before = asked.get('before') ?? asked.get('given_from');
    reads.push(before);
    if (answer.now === null) throw new HubError('unavailable', 503);
    return before === null ? answer.now : further.now();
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
  return { t, answer, further, reads };
}

/** The reader is at the end of the list at once. */
function stubEnd() {
  vi.stubGlobal(
    'IntersectionObserver',
    class {
      readonly report;
      constructor(report: (entries: readonly object[]) => void) {
        this.report = report;
      }
      observe(target: Element) {
        setTimeout(() => act(() => this.report([{ target, isIntersecting: true }])));
      }
      disconnect() {}
    },
  );
}

const again = () => act(() => void document.dispatchEvent(new Event('visibilitychange')));
const writes = (t: TaskWorld) =>
  t.client.calls.filter((call) => call.method !== 'GET').map((call) => [call.method, call.target, call.body]);

afterEach(() => vi.unstubAllGlobals());

describe('the page of the measuring runs', () => {
  it('shows each run with its state, counts, reason and pull request', async () => {
    const { t } = await open(
      runPage([
        runRow(RUN, {
          state: 'measuring',
          number: null,
          ended_at: null,
          vms: { waiting: 3, placed: 2, done: 1, unfinished: 0 },
          rows: { total: 1310, passed: 1300, failed: 10 },
        }),
        runRow(OLDER, { repo: null, alias: 'api', state: 'failed', reason: 'nothing_measured', number: null }),
        runRow(TASK, { reason: 'github_odd' }),
        runRow(OLDEST, { state: 'failed', reason: 'odd', number: null }),
      ]),
    );
    const [running, failed, done, odd] = await screen.findAllByTestId('measuring.run');
    expect(running).toHaveTextContent('dfxswiss/front-api');
    expect(running).toHaveTextContent('Measuring');
    expect(running).toHaveTextContent('VMs: 1 done, 2 assigned, 3 waiting, 0 not finished');
    expect(running).toHaveTextContent('Values: 1,300 in order, 10 red or too slow, of 1,310');
    expect(running).toHaveTextContent('Nightly run');
    expect(within(running!).queryByTestId('measuring.run.pull')).toBeNull();
    expect(failed).toHaveTextContent('api');
    expect(failed).toHaveTextContent('No value could be measured.');
    // the code of a reason only on demand
    expect(done).toHaveTextContent('could not be written on GitHub');
    expect(done).not.toHaveTextContent('github_odd');
    fireEvent.click(within(done!).getByRole('button', { name: 'Show the code' }));
    expect(done).toHaveTextContent('github_odd');
    expect(odd).toHaveTextContent('this page has no sentence for');
    expect(within(done!).getByTestId('measuring.run.pull')).toHaveAttribute(
      'href',
      'https://github.com/dfxswiss/front-api/pull/141',
    );
    expect(screen.getByTestId('measuring.setting')).toHaveTextContent('30% of the VM memory');
    expect(screen.getByTestId('measuring.setting.bounds')).toHaveTextContent(
      'Test VMs at the same time, at most: 1 per device (cores: 2), 6 in all (cores: 16).',
    );
    expect(screen.getByTestId('measuring.setting.renew')).toHaveTextContent('again 24 hours before it is too old');
    expect(within(screen.getByTestId('measuring.setting')).getByRole('link')).toHaveAttribute(
      'href',
      `/o/${t.org}/t/${TASK}`,
    );
    // only a run under way can be stopped
    expect(screen.getAllByTestId('measuring.run.stop')).toHaveLength(1);
    // every run is on the page
    expect(screen.queryByRole('link', { name: 'Show all measuring runs' })).toBeNull();
  });

  it('says since when a run stands still, when the hub noticed, and why as of that time', async () => {
    const under = { state: 'measuring', number: null, ended_at: null };
    const stands = (reason: string) => ({
      stands: { since: '2026-12-31T01:00:00.000Z', at: '2026-12-31T03:15:00.000Z', reason },
    });
    const vms = { waiting: 384, placed: 0, done: 0, unfinished: 0 };
    await open(
      runPage([
        runRow(RUN, { ...under, ...stands('not_placed'), vms }),
        runRow(OLDER, { ...under, ...stands('odd') }),
        runRow(OLDEST, { ...under, stands: null }),
      ]),
    );
    const [still, odd, moving] = await screen.findAllByTestId('measuring.run');
    const said = within(still!).getByTestId('measuring.run.stands');
    expect(said).toHaveTextContent(
      /^No progress since .+\. Noticed .+: Devices were online, but the hub had not placed a VM of this run on them in time\.$/,
    );
    expect(said).toHaveAttribute('data-code', 'not_placed');
    // the hub read the reason once: the time it noticed stands beside it, not only since when nothing moved
    expect(within(said).getByTestId('measuring.run.stands.at').querySelector('time')).toHaveAttribute(
      'datetime',
      '2026-12-31T03:15:00.000Z',
    );
    expect(still).toHaveTextContent('384 waiting');
    expect(within(still!).queryByRole('button', { name: 'Show the code' })).toBeNull();
    // a reason of a later hub: its code on demand
    expect(odd).toHaveTextContent('The reason has no sentence on this page.');
    fireEvent.click(within(odd!).getByRole('button', { name: 'Show the code' }));
    expect(odd).toHaveTextContent('odd');
    expect(within(moving!).queryByTestId('measuring.run.stands')).toBeNull();
  });

  it('says since when the hub cannot record a standstill, with the code of the error on demand', async () => {
    const under = { state: 'measuring', number: null, ended_at: null };
    const stands_failed = { since: '2026-12-31T03:16:00.000Z', reason: 'check_violation' };
    await open(runPage([runRow(RUN, { ...under, stands_failed }), runRow(OLDER, under)]));
    const [failing, sound] = await screen.findAllByTestId('measuring.run');
    const said = within(failing!).getByTestId('measuring.run.stands.failed');
    expect(said).toHaveTextContent(/^The hub cannot record whether this run makes progress\. It has failed since .+/);
    expect(said.querySelector('time')).toHaveAttribute('datetime', stands_failed.since);
    fireEvent.click(within(failing!).getByRole('button', { name: 'Show the code' }));
    expect(failing).toHaveTextContent('check_violation');
    expect(within(sound!).queryByTestId('measuring.run.stands.failed')).toBeNull();
  });

  it('reads the runs again at once when the hub says that a standstill began or ended', async () => {
    const under = { state: 'measuring', number: null, ended_at: null };
    const stands = { since: '2026-12-31T01:00:00.000Z', at: '2026-12-31T03:15:00.000Z', reason: 'vm_silent' };
    const { t, answer, reads } = await open(runPage([runRow(RUN, { ...under, stands })]));
    expect(await screen.findByTestId('measuring.run.stands')).toHaveTextContent(
      'A VM had started and reported nothing since.',
    );
    const before = reads.length;
    act(() => frames.pulls(t.store, { org_id: t.org })); // a change of a pull request
    expect(reads).toHaveLength(before);
    answer.now = runPage([runRow(RUN, { ...under, stands: null })]);
    act(() => frames.pulls(t.store, { org_id: t.org, measuring: true }));
    await waitFor(() => expect(screen.queryByTestId('measuring.run.stands')).toBeNull());
    expect(reads).toHaveLength(before + 1);
  });

  it.each([
    ['en', 'The hub refused a list of the repository'],
    ['de', 'Der Hub hat eine Liste des Repositorys abgelehnt'],
  ] as const)('names a refused list (%s)', async (locale, text) => {
    const refused = runRow(RUN, { state: 'failed', reason: 'lists_refused', number: null });
    await open(runPage([refused]), {}, locale);
    expect(await screen.findByTestId('measuring.run')).toHaveTextContent(text);
  });

  it('shows the five newest runs and leads to every one', async () => {
    const id = (n: number) => `${RUN.slice(0, -2)}c${n}`;
    const { reads } = await open(runPage([0, 1, 2, 3, 4, 5].map((n) => runRow(id(n)))));
    expect(await screen.findAllByTestId('measuring.run')).toHaveLength(5);
    fireEvent.click(screen.getByRole('link', { name: 'Show all measuring runs' }));
    await waitFor(() => expect(screen.getAllByTestId('measuring.run')).toHaveLength(6));
    expect(screen.getByTestId('measuring.all.title')).toHaveTextContent('All measuring runs');
    fireEvent.click(screen.getByTestId('measuring.all.back'));
    expect(await screen.findByTestId('measuring.repositories')).toBeInTheDocument();
    expect(reads.every((before) => before === null)).toBe(true);
  });

  it('reads the newest page alone again, also when a run under way has left it', async () => {
    const running = runRow(OLDER, { state: 'measuring', number: null, ended_at: null });
    const { answer, reads } = await open(runPage([runRow(RUN), running], { next_before: OLDER }));
    expect(await screen.findAllByTestId('measuring.run')).toHaveLength(2);
    answer.now = runPage([runRow(TASK, { number: 8 }), runRow(RUN)], { next_before: RUN });
    again();
    expect(await screen.findByText('Pull request #8')).toBeInTheDocument();
    expect(screen.getAllByTestId('measuring.run').map((run) => run.getAttribute('data-state'))).toEqual([
      'done',
      'done',
    ]);
    expect(reads).toEqual([null, null]);
  });

  it('leads to every run while the hub has a further page, however few are shown', async () => {
    await open(runPage([runRow(RUN)], { next_before: RUN }));
    expect(await screen.findByRole('link', { name: 'Show all measuring runs' })).toBeInTheDocument();
  });

  it('starts one repository or all and says what each start gave', async () => {
    const { t, reads } = await open(runPage([]));
    t.client.on(`POST /v1/orgs/${t.org}/measuring-runs`, (body) => ({
      runs:
        (body as { repo: string | null }).repo === null
          ? [
              { repo: 'dfxswiss/front-api', alias: null, id: RUN, joined: true, reason: null },
              { repo: null, alias: 'api', id: null, joined: false, reason: 'not_read' },
            ]
          : [{ repo: 'dfxswiss/front-api', alias: null, id: RUN, joined: false, reason: null }],
    }));
    expect(await screen.findByText('There was no measuring run yet.')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Start a measuring run of dfxswiss/front-api' }));
    fireEvent.click(screen.getByTestId('measuring.start.dialog.confirm'));
    expect(await screen.findByTestId('measuring.outcome')).toHaveTextContent('the measuring run has begun');
    await waitFor(() => expect(reads).toHaveLength(2));
    fireEvent.click(screen.getByTestId('measuring.start.all'));
    fireEvent.click(screen.getByTestId('measuring.start.dialog.confirm'));
    await waitFor(() => expect(screen.getByTestId('measuring.outcome')).toHaveTextContent('under way already'));
    expect(screen.getByTestId('measuring.outcome')).toHaveTextContent('api: not started, the hub has not read');
    expect(writes(t)).toEqual([
      ['POST', `/v1/orgs/${t.org}/measuring-runs`, { repo: 'dfxswiss/front-api' }],
      ['POST', `/v1/orgs/${t.org}/measuring-runs`, { repo: null }],
    ]);
  });

  it('says that a start gave no run for a reason it does not know, with the code on demand', async () => {
    const { t } = await open(runPage([]));
    t.client.on(`POST /v1/orgs/${t.org}/measuring-runs`, () => ({
      runs: [{ repo: null, alias: 'api', id: null, joined: false, reason: 'odd_one' }],
    }));
    fireEvent.click(await screen.findByTestId('measuring.start.all'));
    fireEvent.click(screen.getByTestId('measuring.start.dialog.confirm'));
    const outcome = await screen.findByTestId('measuring.outcome');
    expect(outcome).toHaveTextContent('api: not started, for a reason this page has no sentence for.');
    expect(outcome).not.toHaveTextContent('odd_one');
    fireEvent.click(within(outcome).getByRole('button', { name: 'Show the code' }));
    expect(outcome).toHaveTextContent('odd_one');
  });

  it('says that a run began only until the runs show its end, and names the cost before the start', async () => {
    const { t, answer } = await open(runPage([]));
    t.client.on(`POST /v1/orgs/${t.org}/measuring-runs`, () => {
      const going = { state: 'measuring', number: null, ended_at: null };
      answer.now = runPage([runRow(RUN, going), runRow(OLDER, { ...going, repo: null, alias: 'other' })]);
      return {
        runs: [
          { repo: 'dfxswiss/front-api', alias: null, id: RUN, joined: false, reason: null },
          { repo: null, alias: 'other', id: OLDER, joined: true, reason: null },
          { repo: null, alias: 'api', id: null, joined: false, reason: null },
        ],
      };
    });
    fireEvent.click(await screen.findByTestId('measuring.start.all'));
    expect(screen.getByTestId('measuring.start.dialog')).toHaveTextContent('billed to the task the setting names');
    fireEvent.click(screen.getByTestId('measuring.start.dialog.confirm'));
    expect(await screen.findAllByTestId('measuring.run')).toHaveLength(2);
    const outcome = screen.getByTestId('measuring.outcome');
    expect(outcome).toHaveTextContent('the measuring run has begun');
    expect(outcome).toHaveTextContent('other: a measuring run is under way already');
    // a start without a run and without a reason: the sentence alone, no code
    expect(outcome).toHaveTextContent('api: not started, for a reason this page has no sentence for.');
    expect(within(outcome).queryByTestId('measuring.code')).toBeNull();
    answer.now = runPage([runRow(RUN), runRow(OLDER, { repo: null, alias: 'other', state: 'stopped', number: null })]);
    again();
    await waitFor(() => expect(screen.getByTestId('measuring.outcome')).not.toHaveTextContent('has begun'));
    expect(screen.getByTestId('measuring.outcome')).not.toHaveTextContent('under way already');
    expect(screen.getByTestId('measuring.outcome')).toHaveTextContent('api: not started');
    // newer runs push the ended ones out of the page: nothing is said of them again
    answer.now = runPage([runRow(OLDEST)]);
    again();
    await waitFor(() => expect(screen.getAllByTestId('measuring.run')).toHaveLength(1));
    expect(screen.getByTestId('measuring.outcome')).not.toHaveTextContent('has begun');
    expect(screen.getByTestId('measuring.outcome')).not.toHaveTextContent('under way already');
  });

  it('names who started and who stopped a run, once the organization has their name', async () => {
    const { t, answer } = await open(runPage([]));
    putEvents(t.store, t.org, [entry(t, t.org, 1, { kind: 'member.profile', ref: t.me.id }, { display_name: 'Ada' })]);
    const by = { night: null, state: 'stopped', number: null, started_by: t.me.id, stopped_by: t.me.id };
    answer.now = runPage([
      runRow(RUN, by),
      runRow(OLDER, { night: null, started_by: '0190f000-0000-7000-8000-00000000cc01' }),
      runRow(OLDEST, { night: null }),
    ]);
    again();
    const [named, unnamed, renewal] = await screen.findAllByTestId('measuring.run');
    expect(named).toHaveTextContent('Started by Ada');
    expect(named).toHaveTextContent('Stopped by Ada');
    expect(unnamed).toHaveTextContent('Started by hand');
    // neither a night nor a person: the hub renews rows
    expect(renewal).toHaveTextContent('Renews values soon too old');
    expect(renewal).not.toHaveTextContent('Started by hand');
  });

  it('says that the night took over from a run', async () => {
    await open(runPage([runRow(RUN, { night: null, state: 'failed', reason: 'night_began', number: null })]));
    const run = await screen.findByTestId('measuring.run');
    expect(run).toHaveTextContent('The nightly run took over: it measures these values as well.');
    expect(within(run).queryByTestId('measuring.code')).toBeNull();
  });

  it.each([
    ['before', 5.5, 'in 5 h'],
    ['after', -2.5, '2 h ago'],
  ] as const)('names the pull request to merge and its deadline, %s it', async (_, hours, said) => {
    const due = new Date(Date.now() + hours * 3_600_000).toISOString();
    const over = { due_at: due, tries: 0, reason: 'to_merge', number: 142 };
    const rows = [givenUpRow('hub/1', over), givenUpRow('hub/2', { ...over, repo: null, alias: 'api' })];
    await open(runPage([], { given_up: { total: 2, rows } }));
    const [named, unnamed] = await screen.findAllByTestId('measuring.given');
    expect(named).toHaveTextContent(`Merge deadline: ${said}`);
    expect(named).toHaveTextContent('The new value waits in its pull request. A person has to merge it.');
    expect(named).not.toHaveTextContent('Tries');
    const link = within(named!).getByRole('link', { name: 'Pull request #142' });
    expect(link).toHaveAttribute('href', 'https://github.com/dfxswiss/front-api/pull/142');
    // the exact time without hovering: one click or tap
    expect(within(named!).getByTestId('calm.time.exact')).toBeEmptyDOMElement();
    fireEvent.click(within(named!).getByTestId('calm.time.toggle'));
    expect(within(named!).getByTestId('calm.time.exact')).toHaveTextContent(/\d{2}:\d{2}/);
    // the hub knows the repository by its alias alone: no address, the number all the same
    expect(unnamed).toHaveTextContent('Pull request #142');
    expect(within(unnamed!).queryByRole('link')).toBeNull();
  });

  it.each([
    [
      'en',
      'No run can start: the hub could not read the lists of the repository.',
      'No run can start: the hub refused a list of the repository, because it does not know its form or the list is too long.',
    ],
    [
      'de',
      'Kein Lauf kann starten: Der Hub konnte die Listen des Repositorys nicht lesen.',
      'Kein Lauf kann starten: Der Hub hat eine Liste des Repositorys abgelehnt, weil er ihre Form nicht kennt oder sie zu lang ist.',
    ],
  ] as const)('says in %s, on both pages, that no run starts without the lists', async (locale, unread, refused) => {
    const rows = [
      givenUpRow('hub/1', { tries: 0, reason: 'lists_not_read' }),
      givenUpRow('hub/2', { tries: 0, reason: 'lists_refused' }),
    ];
    for (const page of ['', '/given/all']) {
      await open(runPage([], { given_up: { total: 2, rows } }), {}, locale, page);
      const [first, second] = await screen.findAllByTestId('measuring.given');
      expect(first).toHaveTextContent(unread);
      expect(second).toHaveTextContent(refused);
      cleanup();
    }
  });

  it.each([
    [
      'en',
      'The run waits: for more than an hour no device could take its test VM. The hub goes on trying.',
      'Tries: 1',
    ],
    [
      'de',
      'Der Lauf wartet: Seit mehr als einer Stunde konnte kein Gerät seine Test-VM aufnehmen. Der Hub versucht es weiter.',
      'Versuche: 1',
    ],
  ] as const)('says in %s, on both pages, that no device takes the VM of a row', async (locale, said, tries) => {
    const rows = [givenUpRow('hub/1', { tries: 1, reason: 'not_placed' })];
    for (const page of ['', '/given/all']) {
      await open(runPage([], { given_up: { total: 1, rows } }), {}, locale, page);
      const row = await screen.findByTestId('measuring.given');
      expect(row).toHaveTextContent(said);
      expect(row).toHaveTextContent(tries);
      cleanup();
    }
  });

  it('shows the first rows that need a person, with the reason, and leads to every one', async () => {
    const rows = [
      givenUpRow('repository/contracts'),
      givenUpRow('GET /v1/me', { list: 'response-times', reason: 'odd', tries: 1 }),
      ...[1, 2, 3, 4].map((n) => givenUpRow(`hub/${n}`, { reason: 'not_merged' })),
    ];
    await open(runPage([], { given_up: { total: 14, rows } }));
    const [first, second, ...others] = await screen.findAllByTestId('measuring.given');
    expect(first).toHaveTextContent('repository/contracts');
    expect(first).toHaveTextContent('Test run');
    expect(first).toHaveTextContent('Tries: 3');
    expect(first).toHaveTextContent('No device had room for the test VM in time.');
    expect(first).toHaveTextContent('Too old:');
    expect(within(first!).queryByRole('link')).toBeNull();
    expect(second).toHaveTextContent('Response time');
    expect(second).toHaveTextContent('a reason this page has no sentence for');
    expect(second).not.toHaveTextContent('odd');
    fireEvent.click(within(second!).getByRole('button', { name: 'Show the code' }));
    expect(second).toHaveTextContent('odd');
    expect(others).toHaveLength(1);
    // the number is the hub's
    fireEvent.click(screen.getByRole('link', { name: 'Show all 14' }));
    await waitFor(() => expect(screen.getAllByTestId('measuring.given')).toHaveLength(6));
    expect(screen.getByTestId('measuring.given.all.title')).toHaveTextContent('All values that wait for a person');
    fireEvent.click(screen.getByTestId('measuring.given.all.back'));
    expect(await screen.findByTestId('measuring.repositories')).toBeInTheDocument();
  });

  it.each([
    [0, []],
    [1, [givenUpRow('repository/contracts')]],
  ] as const)('names no further rows while the card shows every one of %i', async (total, rows) => {
    await open(runPage([], { given_up: { total, rows } }));
    expect(await screen.findByTestId('measuring.repositories')).toBeInTheDocument();
    expect(screen.queryAllByTestId('measuring.given')).toHaveLength(total);
    expect(screen.queryAllByTestId('measuring.given.card')).toHaveLength(total);
    expect(screen.queryByTestId('measuring.given.first.show-all')).toBeNull();
  });

  it('lists every row that needs a person, page by page, with search and filters and without a number', async () => {
    const first = [givenUpRow('hub/1'), givenUpRow('GET /v1/me', { list: 'response-times', reason: 'too_late' })];
    // the hub stored the list anew in between: a row of the first page stands on the second one as well
    const second = [givenUpRow('hub/1'), givenUpRow('hub/2', { repo: null, alias: 'api' })];
    const { reads } = await open(
      runPage([], { given_up: { total: 3, rows: first }, next_given_from: 10 }),
      {},
      'en',
      '/given/all',
      () => runPage([], { given_up: { total: 3, rows: second } }),
    );
    expect(await screen.findAllByTestId('measuring.given')).toHaveLength(2);
    readOn('measuring.given.all.rows');
    await waitFor(() => expect(screen.getAllByTestId('measuring.given')).toHaveLength(3));
    expect(reads).toEqual([null, '10']);
    const first3 = () => screen.getAllByTestId('measuring.given').map((row) => row.textContent?.slice(0, 5));
    expect(first3()).toEqual(['hub/1', 'GET /', 'hub/2']);
    fireEvent.change(screen.getByTestId('measuring.given.all.sort'), { target: { value: 'repo' } });
    await waitFor(() => expect(first3()).toEqual(['hub/2', 'hub/1', 'GET /']));
    const only = async (text: string) => {
      await waitFor(() => expect(screen.getAllByTestId('measuring.given')).toHaveLength(1));
      expect(screen.getByTestId('measuring.given')).toHaveTextContent(text);
      fireEvent.click(screen.getByRole('button', { name: 'Reset' }));
      await waitFor(() => expect(screen.getAllByTestId('measuring.given')).toHaveLength(3));
    };
    fireEvent.change(screen.getByRole('combobox', { name: 'Kind' }), { target: { value: 'response-times' } });
    await only('GET /v1/me');
    fireEvent.change(screen.getByRole('combobox', { name: 'Repository' }), { target: { value: 'api' } });
    await only('hub/2');
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'did not end in time' } });
    await only('GET /v1/me');
    expect(screen.queryByTestId('measuring.given.all.count')).toBeNull();
  });

  const told = (t: TaskWorld) => act(() => frames.pulls(t.store, { org_id: t.org, measuring: true }));
  const reconnected = (t: TaskWorld) =>
    act(() => t.store.update('connection', (connection) => ({ ...connection, round: connection.round + 1 })));

  it.each([
    ['the live frame', told],
    ['a reconnect', reconnected],
  ] as const)('shows the rows that need a person anew on %s, on the card', async (_, news) => {
    const given = (rows: readonly ReturnType<typeof givenUpRow>[]) => ({ given_up: { total: rows.length, rows } });
    const { t, answer, reads } = await open(runPage([], given([givenUpRow('hub/1')])));
    expect(await screen.findByTestId('measuring.given')).toHaveTextContent('hub/1');
    const before = reads.length;
    answer.now = runPage([], given([givenUpRow('hub/2')]));
    news(t);
    await waitFor(() => expect(screen.getByTestId('measuring.given')).toHaveTextContent('hub/2'));
    expect(reads).toHaveLength(before + 1);
  });

  it.each([
    ['the live frame', told],
    ['a reconnect', reconnected],
  ] as const)('reads every page shown again on %s, and the rows stay meanwhile', async (_, news) => {
    const page = (entry: string, next: number | null) =>
      runPage([], { given_up: { total: 2, rows: [givenUpRow(entry)] }, next_given_from: next });
    const older = () => page('hub/2', null);
    const { t, answer, further, reads } = await open(page('hub/1', 10), {}, 'en', '/given/all', older);
    expect(await screen.findAllByTestId('measuring.given')).toHaveLength(1);
    readOn('measuring.given.all.rows');
    await waitFor(() => expect(screen.getAllByTestId('measuring.given')).toHaveLength(2));
    const names = () => screen.getAllByTestId('measuring.given').map((row) => row.textContent?.slice(0, 5));
    // a read that fails takes nothing away
    answer.now = null;
    news(t);
    await waitFor(() => expect(reads).toEqual([null, '10', null]));
    expect(names()).toEqual(['hub/1', 'hub/2']);
    answer.now = page('hub/3', 10);
    further.now = () => page('hub/4', null);
    news(t);
    expect(names()).toEqual(['hub/1', 'hub/2']);
    await waitFor(() => expect(names()).toEqual(['hub/3', 'hub/4']));
    expect(reads).toEqual([null, '10', null, null, '10']);
    act(() => frames.pulls(t.store, { org_id: t.org })); // a change of a pull request
    expect(reads).toHaveLength(5);
  });

  it('reads the list again after the live frame when its first read failed', async () => {
    const { t, answer } = await open(null, {}, 'en', '/given/all');
    expect(await screen.findByRole('alert')).toBeInTheDocument();
    answer.now = runPage([], { given_up: { total: 1, rows: [givenUpRow('hub/1')] } });
    told(t);
    expect(await screen.findByTestId('measuring.given')).toHaveTextContent('hub/1');
  });

  it('says that the rows that need a person could not be read, and that there is none', async () => {
    const { answer } = await open(null, {}, 'en', '/given/all');
    expect(await screen.findByRole('alert')).toHaveTextContent('The values that wait for a person could not be read.');
    answer.now = runPage([]);
    fireEvent.click(screen.getByTestId('measuring.given.all.retry'));
    expect(await screen.findByText('No value waits for a person.')).toBeInTheDocument();
  });

  it.each(['', '/runs/all'])('stops a run after the question (page "%s")', async (page) => {
    const running = runRow(RUN, { state: 'listing', number: null, ended_at: null });
    const { t } = await open(runPage([running]), {}, 'en', page);
    t.client.on(`POST /v1/orgs/${t.org}/measuring-runs/${RUN}/stop`, () => ({ id: RUN, stopped: true }));
    fireEvent.click(await screen.findByTestId('measuring.run.stop'));
    expect(screen.getByTestId('measuring.stop.dialog')).toHaveTextContent(
      'It opens no pull request, unless the hub is writing it already.',
    );
    fireEvent.click(screen.getByTestId('measuring.stop.dialog.confirm'));
    await waitFor(() => expect(screen.queryByTestId('measuring.stop.dialog')).toBeNull());
    expect(writes(t)).toEqual([['POST', `/v1/orgs/${t.org}/measuring-runs/${RUN}/stop`, {}]]);
  });

  it('starts nothing before the setting names a task, and an administrator names it', async () => {
    const { t, answer } = await open(runPage([], { setting: null }));
    t.client.on(`PUT /v1/orgs/${t.org}/measuring-setting`, (body) => ({ ...SETTING, ...(body as object) }));
    expect(await screen.findByTestId('measuring.setting.none')).toBeInTheDocument();
    for (const button of [screen.getByTestId('measuring.start.all'), ...screen.getAllByTestId('measuring.start')])
      expect(button).toBeDisabled();
    fireEvent.click(screen.getByTestId('measuring.setting.edit'));
    const confirm = screen.getByTestId('measuring.setting.dialog.confirm');
    expect(confirm).toBeDisabled();
    const type = (field: string, value: string) =>
      fireEvent.change(screen.getByTestId(`measuring.setting.dialog.${field}`), { target: { value } });
    type('task', `https://agent.dfx.swiss/o/x/t/${TASK}`);
    expect(confirm).toBeEnabled();
    for (const free of ['91', '', '3.5', 'x']) {
      type('free', free);
      expect(confirm).toBeDisabled();
    }
    type('free', '40');
    // a first setting begins with the bounds the hub has by itself, and no bound opens a whole device
    for (const [bound, first, under, over] of [
      ['device_vms', '2', '0', '5'],
      ['device_cores', '4', '0', '7'],
      ['total_vms', '8', '0', '33'],
      ['total_cores', '24', '15', '65'],
      ['renew_hours', '24', '3', '49'],
    ] as const) {
      expect(screen.getByTestId(`measuring.setting.dialog.${bound}`)).toHaveValue(first);
      for (const value of [over, under, '']) {
        type(bound, value);
        expect(confirm).toBeDisabled();
      }
      type(bound, first);
      expect(confirm).toBeEnabled();
    }
    expect(screen.getByLabelText('Cores of the test VMs in all (16 to 64)')).toHaveValue('24');
    type('total_vms', '3');
    // what it costs stands in the dialog, not behind a symbol
    expect(screen.getByTestId('measuring.setting.dialog')).toHaveTextContent('are billed to this task');
    answer.now = runPage([]);
    fireEvent.click(confirm);
    expect(await screen.findByTestId('measuring.setting')).toBeInTheDocument();
    expect(writes(t)).toEqual([
      ['PUT', `/v1/orgs/${t.org}/measuring-setting`, { task_id: TASK, free_percent: 40, total_vms: 3 }],
    ]);
  });

  it.each([true, false])('says of a hub from before the renewal nothing it does not do (setting %s)', async (set) => {
    const before = { ...SETTING, renew_hours: undefined };
    const { t } = await open(runPage([], { setting: set ? before : null, given_up: undefined }));
    t.client.on(`PUT /v1/orgs/${t.org}/measuring-setting`, () => before);
    expect(await screen.findByTestId(set ? 'measuring.setting.bounds' : 'measuring.setting.none')).toBeInTheDocument();
    expect(screen.queryByTestId('measuring.setting.renew')).toBeNull();
    fireEvent.click(screen.getByTestId('measuring.setting.edit'));
    expect(screen.getByTestId('measuring.setting.dialog.total_cores')).toBeInTheDocument();
    expect(screen.queryByTestId('measuring.setting.dialog.renew_hours')).toBeNull();
    fireEvent.change(screen.getByTestId('measuring.setting.dialog.task'), { target: { value: TASK } });
    fireEvent.click(screen.getByTestId('measuring.setting.dialog.confirm'));
    await waitFor(() => expect(screen.queryByTestId('measuring.setting.dialog')).toBeNull());
    expect(writes(t)).toEqual([['PUT', `/v1/orgs/${t.org}/measuring-setting`, { task_id: TASK }]]);
  });

  it('sends no number of a dialog nobody changed, also one that was changed back', async () => {
    const { t } = await open(runPage([]));
    t.client.on(`PUT /v1/orgs/${t.org}/measuring-setting`, () => SETTING);
    fireEvent.click(await screen.findByTestId('measuring.setting.edit'));
    const cores = screen.getByTestId('measuring.setting.dialog.total_cores');
    for (const value of ['32', '16']) fireEvent.change(cores, { target: { value } });
    fireEvent.click(screen.getByTestId('measuring.setting.dialog.confirm'));
    await waitFor(() => expect(screen.queryByTestId('measuring.setting.dialog')).toBeNull());
    expect(writes(t)).toEqual([['PUT', `/v1/orgs/${t.org}/measuring-setting`, { task_id: TASK }]]);
  });

  it('sends only the changed number and shows the setting the hub answers', async () => {
    const { t, answer } = await open(runPage([]));
    fireEvent.click(await screen.findByTestId('measuring.setting.edit'));
    // meanwhile somebody else changes two other numbers, and the page reads them below the open dialog
    const theirs = { ...SETTING, free_percent: 50, device_vms: 3 };
    answer.now = runPage([], { setting: theirs });
    again();
    await waitFor(() => expect(screen.getByTestId('measuring.setting')).toHaveTextContent('50% of the VM memory'));
    // and a third one, which only the answer of the hub names: the read after the change fails
    t.client.on(`PUT /v1/orgs/${t.org}/measuring-setting`, (body) => {
      answer.now = null;
      return { ...theirs, total_cores: 32, ...(body as object) };
    });
    fireEvent.change(screen.getByTestId('measuring.setting.dialog.total_vms'), { target: { value: '4' } });
    fireEvent.click(screen.getByTestId('measuring.setting.dialog.confirm'));
    expect(await screen.findByTestId('measuring.failed')).toBeInTheDocument();
    expect(writes(t)).toEqual([['PUT', `/v1/orgs/${t.org}/measuring-setting`, { task_id: TASK, total_vms: 4 }]]);
    expect(screen.getByTestId('measuring.setting')).toHaveTextContent('50% of the VM memory');
    expect(screen.getByTestId('measuring.setting.bounds')).toHaveTextContent(
      'Test VMs at the same time, at most: 3 per device (cores: 2), 4 in all (cores: 32).',
    );
  });

  it('says that the organization has no such task, and names another refusal as the error catalog does', async () => {
    const { t } = await open(runPage([]));
    const refusal = { now: new HubError('not_found', 404) };
    t.client.on(`PUT /v1/orgs/${t.org}/measuring-setting`, () => {
      throw refusal.now;
    });
    fireEvent.click(await screen.findByTestId('measuring.setting.edit'));
    fireEvent.click(screen.getByTestId('measuring.setting.dialog.confirm'));
    expect(await screen.findByRole('alert')).toHaveTextContent(
      'The organization has no such task, or the task has no session yet.',
    );
    refusal.now = new HubError('unavailable', 503);
    fireEvent.click(screen.getByTestId('measuring.setting.dialog.confirm'));
    await waitFor(() => expect(screen.getByRole('alert')).toHaveAttribute('data-code', 'unavailable'));
    expect(screen.getByRole('alert')).not.toHaveTextContent('no such task');
  });

  it.each(['', '/runs/all'])('lets a member who is no administrator read only (page "%s")', async (page) => {
    const running = runRow(RUN, { state: 'measuring', number: null, ended_at: null });
    await open(runPage([running]), { member: true }, 'en', page);
    expect(await screen.findByTestId('measuring.run')).toBeInTheDocument();
    for (const id of ['start', 'start.all', 'run.stop', 'setting.edit'])
      expect(screen.queryByTestId(`measuring.${id}`)).toBeNull();
  });

  it('narrows the list by its search and its filters, which stand in the address', async () => {
    await open(
      runPage([runRow(RUN), runRow(OLDER, { repo: null, alias: 'api', state: 'failed', number: 7 })]),
      {},
      'en',
      '/runs/all?state=failed',
    );
    expect(await screen.findByTestId('measuring.run')).toHaveTextContent('api');
    fireEvent.click(screen.getByRole('button', { name: 'Reset' }));
    await waitFor(() => expect(screen.getAllByTestId('measuring.run')).toHaveLength(2));
    fireEvent.change(screen.getByRole('combobox', { name: 'Repository' }), { target: { value: 'dfxswiss/front-api' } });
    await waitFor(() => expect(screen.getByTestId('measuring.run')).toHaveTextContent('dfxswiss/front-api'));
    fireEvent.click(screen.getByRole('button', { name: 'Reset' }));
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: '#7' } });
    await waitFor(() => expect(screen.getByTestId('measuring.run')).toHaveTextContent('api'));
  });

  it('orders the list by repository, the newest run of each first', async () => {
    const api = { repo: null, alias: 'api' };
    await open(
      runPage([
        runRow(RUN, { number: 4 }),
        runRow(OLDER, { ...api, number: 3 }),
        runRow(OLDEST, { ...api, number: 2 }),
      ]),
      {},
      'en',
      '/runs/all',
    );
    const pulls = () => screen.getAllByTestId('measuring.run').map((run) => /#(\d)/.exec(run.textContent)?.[1]);
    const order = await screen.findByTestId('measuring.all.sort');
    expect(pulls()).toEqual(['4', '3', '2']);
    fireEvent.change(order, { target: { value: 'repo' } });
    await waitFor(() => expect(pulls()).toEqual(['3', '2', '4']));
  });

  it('orders by repository once the last page is read: a late and a failed page keep the order of the hub', async () => {
    const api = { repo: null, alias: 'api' };
    const waiting: { answer: (page: unknown) => void; fail: () => void }[] = [];
    const late = () =>
      new Promise((resolve, reject) =>
        waiting.push({ answer: resolve, fail: () => reject(new HubError('unavailable', 503)) }),
      );
    const first = [runRow(RUN, { number: 4 }), runRow(OLDER, { repo: null, alias: 'bot', number: 3 })];
    await open(runPage(first, { next_before: OLDER }), {}, 'en', '/runs/all', late);
    const pulls = () => screen.getAllByTestId('measuring.run').map((run) => /#(\d)/.exec(run.textContent)?.[1]);
    fireEvent.change(await screen.findByTestId('measuring.all.sort'), { target: { value: 'repo' } });
    // the last page is late: the runs stand as the hub gave them, and the page says so
    await waitFor(() => expect(waiting).toHaveLength(1));
    expect(screen.getByTestId('measuring.all.reading')).toHaveTextContent('once the whole list is loaded');
    expect(pulls()).toEqual(['4', '3']);
    // it fails: still no order over a part of the list, and nothing is asked for again by itself
    await act(async () => waiting[0]!.fail());
    const retry = await screen.findByRole('button', { name: 'Try again' });
    expect(pulls()).toEqual(['4', '3']);
    expect(waiting).toHaveLength(1);
    fireEvent.click(retry);
    await waitFor(() => expect(waiting).toHaveLength(2));
    await act(async () => waiting[1]!.answer(runPage([runRow(OLDEST, { ...api, number: 2 })])));
    await waitFor(() => expect(pulls()).toEqual(['2', '3', '4']));
    expect(screen.queryByTestId('measuring.all.reading')).toBeNull();
  });

  it('reads further pages, reads again and keeps the runs when a read fails', async () => {
    stubEnd();
    const { answer, reads } = await open(runPage([runRow(RUN)], { next_before: RUN }), {}, 'en', '/runs/all');
    await waitFor(() => expect(reads).toContain(RUN));
    await waitFor(() => expect(screen.getAllByTestId('measuring.run')).toHaveLength(2));
    answer.now = null;
    again();
    expect(await screen.findByTestId('measuring.failed')).toHaveTextContent('not current any more');
    expect(screen.getAllByTestId('measuring.run')).toHaveLength(2);
    answer.now = runPage([runRow(RUN, { state: 'stopped', number: null })], { next_before: RUN });
    fireEvent.click(screen.getByTestId('measuring.retry'));
    await waitFor(() => expect(screen.queryByTestId('measuring.failed')).toBeNull());
  });

  it('says that a further page could not be read, and reads it again on request', async () => {
    stubEnd();
    const failing = () => {
      throw new HubError('unavailable', 503);
    };
    const { further } = await open(runPage([runRow(RUN)], { next_before: RUN }), {}, 'en', '/runs/all', failing);
    const retry = await screen.findByRole('button', { name: 'Try again' });
    expect(screen.getAllByTestId('measuring.run')).toHaveLength(1);
    further.now = () => runPage([runRow(OLDER)]);
    fireEvent.click(retry);
    await waitFor(() => expect(screen.getAllByTestId('measuring.run')).toHaveLength(2));
  });

  it('drops a further page that came after the list began anew', async () => {
    stubEnd();
    let answered: (page: unknown) => void = () => undefined;
    const waiting = () => new Promise<unknown>((resolve) => (answered = resolve));
    const first = runPage([runRow(RUN)], { next_before: RUN });
    const { answer, reads } = await open(first, {}, 'en', '/runs/all', waiting);
    await waitFor(() => expect(reads).toContain(RUN));
    answer.now = runPage([runRow(TASK, { number: 8 })]);
    again();
    expect(await screen.findByText('Pull request #8')).toBeInTheDocument();
    await act(async () => answered(runPage([runRow(OLDER, { number: 7 })])));
    expect(screen.queryByText('Pull request #7')).toBeNull();
    expect(screen.getAllByTestId('measuring.run')).toHaveLength(1);
  });

  it('shows the end of a run on an older page, and closes the question once a stop would come too late', async () => {
    stubEnd();
    const running = (state: string) => runRow(OLDER, { state, number: null, ended_at: null });
    const first = runPage([runRow(RUN)], { next_before: RUN });
    const { further } = await open(first, {}, 'en', '/runs/all', () => runPage([running('entering')]));
    fireEvent.click(await screen.findByTestId('measuring.run.stop'));
    expect(screen.getByTestId('measuring.stop.dialog')).toBeInTheDocument();
    further.now = () => runPage([running('publishing')]);
    again();
    await waitFor(() => expect(screen.queryByTestId('measuring.stop.dialog')).toBeNull());
    expect(screen.queryByTestId('measuring.run.stop')).toBeNull();
    expect(screen.getAllByTestId('measuring.run')[1]).toHaveAttribute('data-state', 'publishing');
    further.now = () => runPage([runRow(OLDER, { state: 'stopped', number: null })]);
    again();
    await waitFor(() => expect(screen.getAllByTestId('measuring.run')[1]).toHaveAttribute('data-state', 'stopped'));
  });

  it('says on the list page that the first read failed, and that there is no run', async () => {
    const { answer } = await open(null, {}, 'en', '/runs/all');
    expect(await screen.findByTestId('measuring.failed')).toHaveTextContent('could not be read');
    answer.now = runPage([]);
    fireEvent.click(screen.getByTestId('measuring.retry'));
    expect(await screen.findByTestId('measuring.empty')).toHaveTextContent('There was no measuring run yet.');
  });

  it('says in German that the first read failed, and that no repository is entered', async () => {
    const { answer } = await open(null, {}, 'de');
    expect(await screen.findByTestId('measuring.failed')).toHaveTextContent('konnten nicht gelesen werden');
    answer.now = runPage([], { repositories: [] });
    fireEvent.click(screen.getByTestId('measuring.retry'));
    expect(await screen.findByTestId('measuring.repositories.none')).toHaveTextContent('noch kein Repository');
    expect(screen.queryByTestId('measuring.start.all')).toBeNull();
  });
});

describe('the reads of the runs', () => {
  it('drops the answer and the failure of a read a newer one replaced, and reads one further page at a time', async () => {
    const t = await taskWorld();
    const reads: { before: string | null; answer: (page: unknown) => void; fail: (error: Error) => void }[] = [];
    t.client.on(`GET /v1/orgs/${t.org}/measuring-runs`, (_body, target) => {
      const before = new URLSearchParams(target.split('?')[1] ?? '').get('before');
      return new Promise((answer, fail) => reads.push({ before, answer, fail }));
    });
    const value = {
      app: appStandIn({ store: t.store, tasks: t.context }),
      credentials: {} as never,
      origin: 'https://hub.example',
    };
    const { result } = renderHook(() => useRuns(t.org, true), {
      wrapper: ({ children }) => <AppEnvProvider value={value}>{children}</AppEnvProvider>,
    });
    // before the first answer there is no further page to read, and no page that could show a setting
    act(() => result.current.loadMore());
    const bounds = { device_vms: 1, device_cores: 2, total_vms: 6, total_cores: 16, renew_hours: 12 };
    act(() => result.current.showSetting({ taskId: TASK, freePercent: 50, bounds }));
    expect(result.current.page).toBeNull();
    await waitFor(() => expect(reads).toHaveLength(1));
    act(() => result.current.reload());
    await waitFor(() => expect(reads).toHaveLength(2));
    await act(async () => reads[1]!.answer(runPage([runRow(RUN)], { next_before: RUN })));
    await act(async () => reads[0]!.answer(runPage([runRow(OLDEST)])));
    expect(result.current.page?.runs.map((run) => run.id)).toEqual([RUN]);
    expect(result.current.page?.setting?.freePercent).toBe(30);
    act(() => result.current.reload());
    act(() => result.current.reload());
    await waitFor(() => expect(reads).toHaveLength(4));
    await act(async () => reads[2]!.fail(new HubError('unavailable', 503)));
    expect(result.current.code).toBeNull();
    act(() => {
      result.current.loadMore();
      result.current.loadMore();
    });
    await waitFor(() => expect(reads).toHaveLength(5));
    await act(async () => reads[4]!.answer(runPage([runRow(OLDER)])));
    expect(result.current.page?.runs.map((run) => run.id)).toEqual([RUN, OLDER]);
    expect(reads.map((read) => read.before)).toEqual([null, null, null, null, RUN]);
  });
});
