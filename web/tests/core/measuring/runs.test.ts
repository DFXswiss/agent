// U-WEB-core-measuring (ADR-2852): the reads and writes of the measuring runs - the form of an answer, the requests, and
// how a page read again meets the rows shown.
import { describe, expect, it } from 'vitest';
import {
  BOUNDS,
  extended,
  loadGivenUp,
  loadNights,
  loadRuns,
  nameOf,
  refreshed,
  rereadRuns,
  saveSetting,
  startRuns,
  stopRun,
  taskIn,
} from '../../../src/core/measuring/runs';
import { HubError } from '../../../src/core/net/signedFetch';
import { taskWorld } from '../tasks/world';
import { givenUpRow, nightRow, OLDER, OLDEST, RUN, runPage, runRow, TASK } from './answers';

const OLDEST_FIRST = { sort: 'oldest', text: '', filters: {} } as const;

async function served(answer: unknown) {
  const t = await taskWorld();
  const asked: string[] = [];
  t.client.on(`GET /v1/orgs/${t.org}/measuring-runs`, (_body, target) => {
    asked.push(target);
    return answer;
  });
  return { t, asked, read: (before?: string) => loadRuns(t.context, t.org, before) };
}

describe('the reads of the measuring runs', () => {
  it('reads a page and asks for the one after it', async () => {
    const { t, asked, read } = await served(runPage([runRow(RUN)], { next_before: RUN }));
    const page = await read();
    expect(page.next).toBe(RUN);
    expect(page.setting).toEqual({
      taskId: TASK,
      freePercent: 30,
      bounds: { device_vms: 1, device_cores: 2, total_vms: 6, total_cores: 16, renew_hours: 24 },
    });
    expect(page.repositories.map(nameOf)).toEqual(['dfxswiss/front-api', 'api']);
    expect(page.runs[0]).toMatchObject({ id: RUN, state: 'done', number: 141, rows: { total: 24, failed: 2 } });
    await read(RUN);
    expect(asked).toEqual([`/v1/orgs/${t.org}/measuring-runs`, `/v1/orgs/${t.org}/measuring-runs?before=${RUN}`]);
  });

  it('reads since when a run stands still, when the hub noticed and why, also from a hub without them', async () => {
    const stands = { since: '2026-12-31T01:00:00.000Z', at: '2026-12-31T03:15:00.000Z', reason: 'not_placed' };
    const under = { state: 'measuring', number: null, ended_at: null };
    const rows = [runRow(RUN, { ...under, stands }), runRow(OLDER, { ...under, stands: null }), runRow(TASK)];
    const { read } = await served(runPage(rows));
    expect((await read()).runs.map((run) => run.stands)).toEqual([stands, null, null]);
    for (const name of ['since', 'at', 'reason']) {
      const broken = await served(runPage([runRow(RUN, { stands: { ...stands, [name]: undefined } })]));
      await expect(broken.read()).rejects.toMatchObject({ code: 'response_invalid' });
    }
  });

  it('reads since when and by which error the hub cannot write a standstill, also from a hub without it', async () => {
    const stands_failed = { since: '2026-12-31T03:16:00.000Z', reason: 'check_violation' };
    const { read } = await served(runPage([runRow(RUN, { stands_failed }), runRow(OLDER)]));
    expect((await read()).runs.map((run) => run.standsFailed)).toEqual([stands_failed, null]);
    const broken = await served(runPage([runRow(RUN, { stands_failed: { since: stands_failed.since } })]));
    await expect(broken.read()).rejects.toMatchObject({ code: 'response_invalid' });
  });

  it('reads which repository gave a run no source and why, also from a hub without it', async () => {
    const lacks = { repo: null, alias: 'api', reason: 'source_http_404' };
    const { read } = await served(runPage([runRow(RUN, { lacks }), runRow(OLDER, { lacks: null }), runRow(TASK)]));
    expect((await read()).runs.map((run) => run.lacks)).toEqual([lacks, null, null]);
    for (const over of [{ alias: null }, { reason: undefined }]) {
      const broken = await served(runPage([runRow(RUN, { lacks: { ...lacks, ...over } })]));
      await expect(broken.read()).rejects.toMatchObject({ code: 'response_invalid' });
    }
  });

  it('reads the nights without a run, with the page after them', async () => {
    const nights = { nights: [nightRow(OLDER, { repo: null, alias: 'api' })], next_nights_before: OLDER };
    const { t, asked, read } = await served(runPage([], nights));
    const night = { id: OLDER, repo: null, alias: 'api', night: '2026-12-26', reason: 'no_pass' };
    expect(await read()).toMatchObject({ nights: [night], moreNights: true });
    asked.length = 0;
    const page = await loadNights(t.context, t.org, null);
    expect(page).toMatchObject({ nights: [night], next: OLDER });
    expect(page.repositories.map(nameOf)).toEqual(['dfxswiss/front-api', 'api']);
    await loadNights(t.context, t.org, page.next);
    const path = `/v1/orgs/${t.org}/measuring-runs`;
    expect(asked).toEqual([path, `${path}?nights_before=${OLDER}`]);
  });

  it('reads the nights in the order asked for, page by page', async () => {
    const { t, asked } = await served(runPage([], { nights: [nightRow(OLDER)], next_nights_before: OLDER }));
    expect(await loadNights(t.context, t.org, null, OLDEST_FIRST)).toMatchObject({ next: OLDER, viewed: true });
    await loadNights(t.context, t.org, OLDER, OLDEST_FIRST);
    const path = `/v1/orgs/${t.org}/measuring-runs`;
    expect(asked).toEqual([`${path}?nights_sort=oldest`, `${path}?nights_before=${OLDER}&nights_sort=oldest`]);
  });

  it('reads the nights of a hub from before their orders without one', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/orgs/${t.org}/measuring-runs`, (_body, target) => {
      if (target.includes('nights_sort')) throw new HubError('request_invalid', 400);
      return runPage([], { nights: [nightRow(OLDER)] });
    });
    const page = await loadNights(t.context, t.org, null, OLDEST_FIRST);
    expect(page.nights).toHaveLength(1);
    expect(page.viewed).toBe(false);
  });

  it('reads an answer of a hub from before the nights', async () => {
    const { read } = await served(runPage([]));
    expect(await read()).toMatchObject({ nights: [], moreNights: false, givenUp: { total: 0, rows: [] } });
  });

  it('reads the rows that need a person', async () => {
    const rows = [givenUpRow('repository/contracts'), givenUpRow('hub', { tries: 0, reason: 'to_merge', number: 42 })];
    const { read } = await served(runPage([], { given_up: { total: 12, rows } }));
    const row = {
      repo: 'dfxswiss/front-api',
      alias: null,
      list: 'test-results',
      entry: 'repository/contracts',
      dueAt: '2026-12-27T00:20:48.000Z',
      tries: 3,
      reason: 'no_room',
      number: null,
    };
    const toMerge = { ...row, entry: 'hub', tries: 0, reason: 'to_merge', number: 42 };
    expect((await read()).givenUp).toEqual({ total: 12, rows: [row, toMerge] });
  });

  it('reads the rows given up page by page', async () => {
    const given = { given_up: { total: 12, rows: [givenUpRow('repository/contracts')] } };
    const { t, asked } = await served(runPage([], { ...given, next_given_from: 10 }));
    const page = await loadGivenUp(t.context, t.org, null);
    expect(page).toMatchObject({ total: 12, rows: [{ entry: 'repository/contracts' }], next: '10' });
    await loadGivenUp(t.context, t.org, page.next);
    const path = `/v1/orgs/${t.org}/measuring-runs`;
    expect(asked).toEqual([path, `${path}?given_from=10`]);
  });

  it('reads the rows given up of a hub from before them as none', async () => {
    const { t } = await served(runPage([]));
    expect(await loadGivenUp(t.context, t.org, null)).toEqual({ total: 0, rows: [], next: null });
  });

  it.each([
    ['no object', null],
    ['a night that is no day', runPage([], { nights: [nightRow(RUN, { night: '2026-02-31' })] })],
    ['a night without a reason', runPage([], { nights: [nightRow(RUN, { reason: null })] })],
    ['a row given up of no list', runPage([], { given_up: { total: 1, rows: [givenUpRow('x', { list: 'y' })] } })],
    ['a number that is none', runPage([], { given_up: { total: 1, rows: [givenUpRow('x', { number: '4' })] } })],
    ['rows given up without their number', runPage([], { given_up: { rows: [] } })],
    ['no runs', { ...runPage([]), runs: null }],
    ['an unknown state', runPage([runRow(RUN, { state: 'odd' })])],
    ['no name at all', runPage([runRow(RUN, { repo: null })])],
    ['an ID that is none', runPage([runRow('x')])],
    ['a text that is none', runPage([runRow(RUN, { head: 7 })])],
    ['a repository that is no object', runPage([], { repositories: ['api'] })],
    ['a setting without its task', runPage([], { setting: { task_id: null, free_percent: 30 } })],
    ['a setting without its bounds', runPage([], { setting: { task_id: TASK, free_percent: 30 } })],
    ['a count below 0', runPage([runRow(RUN, { rows: { total: -1, passed: 0, failed: 0 } })])],
  ])('refuses an answer with %s', async (_name, answer) => {
    const { read } = await served(answer);
    await expect(read()).rejects.toMatchObject({ code: 'response_invalid' });
  });

  it('keeps the older rows while the newest page meets them, else begins anew', async () => {
    const { t } = await served(null);
    const page = async (runs: unknown[], over: Record<string, unknown> = {}) => {
      t.client.on(`GET /v1/orgs/${t.org}/measuring-runs`, () => runPage(runs as never, over));
      return loadRuns(t.context, t.org);
    };
    const ids = (found: { readonly runs: readonly { readonly id: string }[] }) => found.runs.map((run) => run.id);
    const shown = extended(
      await page([runRow(OLDER)], { next_before: OLDER }),
      await page([runRow(OLDER), runRow(OLDEST)]),
    );
    expect(ids(shown)).toEqual([OLDER, OLDEST]);
    const newest = await page([runRow(RUN), runRow(OLDER, { state: 'failed', reason: 'x' })], { next_before: OLDER });
    const met = refreshed(shown, newest);
    expect(ids(met)).toEqual([RUN, OLDER, OLDEST]);
    expect(met.runs[1]!.state).toBe('failed');
    expect(met.next).toBeNull(); // the last page is shown already
    const apart = refreshed(shown, await page([runRow(RUN)], { next_before: RUN }));
    expect(ids(apart)).toEqual([RUN]);
    expect(apart.next).toBe(RUN);
  });

  it('reads the older pages again only while a run shown under way stands on one of them', async () => {
    const t = await taskWorld();
    const asked: (string | null)[] = [];
    const last = { state: 'measuring' };
    t.client.on(`GET /v1/orgs/${t.org}/measuring-runs`, (_body, target) => {
      const before = new URLSearchParams(target.split('?')[1] ?? '').get('before');
      asked.push(before);
      if (before === null) return runPage([runRow(RUN)], { next_before: RUN });
      if (before === RUN) return runPage([runRow(OLDER, last)], { next_before: OLDER });
      return runPage([runRow(OLDEST)]);
    });
    const newest = await rereadRuns(t.context, t.org, null);
    expect(newest.next).toBe(RUN);
    const shown = extended(newest, await loadRuns(t.context, t.org, RUN));
    asked.length = 0;
    last.state = 'stopped';
    const again = await rereadRuns(t.context, t.org, shown);
    expect(asked).toEqual([null, RUN]);
    expect(again.runs.map((run) => run.state)).toEqual(['done', 'stopped']);
    expect(again.next).toBe(OLDER);
    asked.length = 0;
    await rereadRuns(t.context, t.org, again);
    expect(asked).toEqual([null]);
  });
});

describe('the writes of the measuring runs', () => {
  it('starts, stops and names the task', async () => {
    const t = await taskWorld();
    const sent: unknown[] = [];
    const base = `/v1/orgs/${t.org}/measuring-runs`;
    t.client.on(`POST ${base}`, (body) => {
      sent.push(body);
      return { runs: [{ repo: null, alias: 'api', id: RUN, joined: true, reason: null }] };
    });
    t.client.on(`POST ${base}/${RUN}/stop`, (body) => {
      sent.push(body);
      return { id: RUN, stopped: true };
    });
    t.client.on(`PUT /v1/orgs/${t.org}/measuring-setting`, (body) => {
      sent.push(body);
      return { free_percent: 30, device_vms: 1, device_cores: 2, total_vms: 6, total_cores: 16, ...(body as object) };
    });
    expect(await startRuns(t.context, t.org, 'api')).toEqual([
      { repo: null, alias: 'api', id: RUN, joined: true, reason: null },
    ]);
    await stopRun(t.context, t.org, RUN);
    // the hub answers with the whole setting, also with what the request does not name
    expect(await saveSetting(t.context, t.org, TASK, { free_percent: 40, total_vms: 3 })).toEqual({
      taskId: TASK,
      freePercent: 40,
      // this hub is from before the renewal and names no hours
      bounds: { device_vms: 1, device_cores: 2, total_vms: 3, total_cores: 16, renew_hours: BOUNDS.renew_hours.first },
    });
    expect(sent).toEqual([{ repo: 'api' }, {}, { task_id: TASK, free_percent: 40, total_vms: 3 }]);
  });

  it('refuses the answer of a start that does not say whether the run was joined', async () => {
    const t = await taskWorld();
    t.client.on(`POST /v1/orgs/${t.org}/measuring-runs`, () => ({
      runs: [{ repo: null, alias: 'api', id: RUN, joined: 1, reason: null }],
    }));
    await expect(startRuns(t.context, t.org, 'api')).rejects.toMatchObject({ code: 'response_invalid' });
  });

  it('finds the task in its address', () => {
    expect(taskIn(TASK)).toBe(TASK);
    expect(taskIn(` https://agent.dfx.swiss/o/x/t/${TASK}?tab=1#a `)).toBe(TASK);
    expect(taskIn(`https://agent.dfx.swiss/o/x/t/${TASK}/`)).toBe(TASK);
    expect(taskIn(`https://agent.dfx.swiss/o/x/t/${TASK.toUpperCase()}/files/a.txt?line=2`)).toBe(TASK);
    // another address with an ID in it names no task
    expect(taskIn(`https://agent.dfx.swiss/o/${TASK}`)).toBeNull();
    expect(taskIn(`https://agent.dfx.swiss/o/${TASK}/t/x`)).toBeNull();
    expect(taskIn(`https://agent.dfx.swiss/o/x/wg?next=/o/x/t/${TASK}`)).toBeNull();
    expect(taskIn(`https://example.com/t/${TASK}`)).toBeNull();
    // the task the browser would open, not one the text only passes
    expect(taskIn(`https://agent.dfx.swiss/o/x/t/${RUN}/../${TASK}`)).toBe(TASK);
    expect(taskIn(`https://agent.dfx.swiss/o/x/t/${TASK}/../../wg`)).toBeNull();
    expect(taskIn(`https://no host/o/x/t/${TASK}`)).toBeNull();
    expect(taskIn(`ftp://agent.dfx.swiss/o/x/t/${TASK}`)).toBeNull();
    expect(taskIn('task 7')).toBeNull();
    expect(taskIn('0190f000-0000-4000-8000-00000000aa01')).toBeNull();
  });
});
