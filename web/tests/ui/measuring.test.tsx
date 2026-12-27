// U-WEB-ui-measuring (ADR-2852, 06-web.md section 5.5b): the page of the measuring runs in jsdom against the core test
// world and a fake hub - the runs with state, counts, reason and pull request, the start of one repository and of all
// with what each gave, the stop, the setting, what a member who is no administrator sees, further pages, the read
// again and its failure.
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter, useRoutes } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { createI18n } from '../../src/core/i18n';
import { HubError } from '../../src/core/net/signedFetch';
import { I18nProvider } from '../../src/ui/i18n';
import { routes } from '../../src/ui/screens/repos/routes';
import { AppEnvProvider } from '../../src/ui/shell/context';
import { OLDER, RUN, runPage, runRow, TASK } from '../core/measuring/answers';
import { type TaskWorld, taskWorld, type WorldOptions } from '../core/tasks/world';
import { appStandIn } from './app-stand-in';

const Pages = () => useRoutes(routes);

/** The page over a hub that answers `answer.now`, or refuses while it is null; `reads` are the queries asked. */
async function open(first: unknown, options: WorldOptions = {}, locale: 'de' | 'en' = 'en') {
  const t = await taskWorld(options);
  const answer = { now: first as unknown };
  const reads: (string | null)[] = [];
  t.client.on(`GET /v1/orgs/${t.org}/measuring-runs`, (_body, target) => {
    const before = new URLSearchParams(target.split('?')[1] ?? '').get('before');
    reads.push(before);
    if (answer.now === null) throw new HubError('unavailable', 503);
    return before === null ? answer.now : runPage([runRow(OLDER, { night: null, started_by: t.me.id })]);
  });
  const app = appStandIn({ store: t.store, tasks: t.context });
  render(
    <AppEnvProvider value={{ app, credentials: {} as never, origin: 'https://hub.example' }}>
      <I18nProvider value={createI18n(locale)}>
        <MemoryRouter initialEntries={[`/o/${t.org}/repos/measuring`]}>
          <Pages />
        </MemoryRouter>
      </I18nProvider>
    </AppEnvProvider>,
  );
  return { t, answer, reads };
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
        }),
        runRow(OLDER, { repo: null, alias: 'api', state: 'failed', reason: 'nothing_measured', number: null }),
        runRow(TASK, { reason: 'github_odd' }),
      ]),
    );
    const [running, failed, done] = await screen.findAllByTestId('measuring.run');
    expect(running).toHaveTextContent('dfxswiss/front-api');
    expect(running).toHaveTextContent('Measuring');
    expect(running).toHaveTextContent('VMs: 1 done, 2 running, 3 waiting, 0 not finished');
    expect(running).toHaveTextContent('Values: 22 in order, 2 red or too slow, of 24');
    expect(running).toHaveTextContent('Nightly run');
    expect(within(running!).queryByTestId('measuring.run.pull')).toBeNull();
    expect(failed).toHaveTextContent('api');
    expect(failed).toHaveTextContent('No value could be measured.');
    expect(done).toHaveTextContent('Reason: github_odd');
    expect(within(done!).getByTestId('measuring.run.pull')).toHaveAttribute(
      'href',
      'https://github.com/dfxswiss/front-api/pull/141',
    );
    expect(screen.getByTestId('measuring.setting')).toHaveTextContent('30% of the VM memory');
    expect(within(screen.getByTestId('measuring.setting')).getByRole('link')).toHaveAttribute(
      'href',
      `/o/${t.org}/t/${TASK}`,
    );
    // only a run under way can be stopped
    expect(screen.getAllByTestId('measuring.run.stop')).toHaveLength(1);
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

  it('stops a run after the question', async () => {
    const { t } = await open(runPage([runRow(RUN, { state: 'listing', number: null, ended_at: null })]));
    t.client.on(`POST /v1/orgs/${t.org}/measuring-runs/${RUN}/stop`, () => ({ id: RUN, stopped: true }));
    fireEvent.click(await screen.findByTestId('measuring.run.stop'));
    expect(screen.getByTestId('measuring.stop.dialog')).toHaveTextContent('it opens no pull request');
    fireEvent.click(screen.getByTestId('measuring.stop.dialog.confirm'));
    await waitFor(() => expect(screen.queryByTestId('measuring.stop.dialog')).toBeNull());
    expect(writes(t)).toEqual([['POST', `/v1/orgs/${t.org}/measuring-runs/${RUN}/stop`, {}]]);
  });

  it('starts nothing before the setting names a task, and an administrator names it', async () => {
    const { t, answer } = await open(runPage([], { setting: null }));
    t.client.on(`PUT /v1/orgs/${t.org}/measuring-setting`, (body) => body);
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
    type('free', '91');
    expect(confirm).toBeDisabled();
    type('free', '40');
    answer.now = runPage([]);
    fireEvent.click(confirm);
    expect(await screen.findByTestId('measuring.setting')).toBeInTheDocument();
    expect(writes(t)).toEqual([['PUT', `/v1/orgs/${t.org}/measuring-setting`, { task_id: TASK, free_percent: 40 }]]);
  });

  it('lets a member who is no administrator read only', async () => {
    await open(runPage([runRow(RUN, { state: 'measuring', number: null, ended_at: null })]), { member: true });
    expect(await screen.findByTestId('measuring.run')).toBeInTheDocument();
    for (const id of ['start', 'start.all', 'run.stop', 'setting.edit'])
      expect(screen.queryByTestId(`measuring.${id}`)).toBeNull();
  });

  it('reads further pages, reads again and keeps the runs when a read fails', async () => {
    // the reader is at the end of the list at once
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
    const { answer, reads } = await open(runPage([runRow(RUN)], { next_before: RUN }));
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

  it('says in German that the first read failed, and that no repository is entered', async () => {
    const { answer } = await open(null, {}, 'de');
    expect(await screen.findByTestId('measuring.failed')).toHaveTextContent('konnten nicht gelesen werden');
    answer.now = runPage([], { repositories: [] });
    fireEvent.click(screen.getByTestId('measuring.retry'));
    expect(await screen.findByTestId('measuring.repositories.none')).toHaveTextContent('noch kein Repository');
    expect(screen.queryByTestId('measuring.start.all')).toBeNull();
  });
});
