// The list pages of the release views in jsdom: everything a release brings (`ReleaseListAll.tsx`), every step of its
// rollout (`RolloutStepsAll.tsx`), the deploy targets of a workgroup (`DeployTargetsAll.tsx`) and the people to ask of
// one (`DeployTargetPeople.tsx`). Each shows every entry, filters and searches it, changes a row in its place, says in
// words that nothing is there or could not be read, and reads nothing while the switch `merge_requests` is off or the
// address names no release.
import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import type { PlatformConfig } from '../../src/core/config/check';
import { sealEntry } from '../../src/core/deploy/mailbox';
import { NS_STATUS } from '../../src/core/deploy/sshsig';
import { prepareTarget, sealTarget, storeTarget } from '../../src/core/deploy/targets';
import { b64uEncode } from '../../src/core/encoding/b64u';
import { uuid7 } from '../../src/core/encoding/ids';
import { HubError } from '../../src/core/net/signedFetch';
import { setConfig } from '../../src/core/store/slices/config';
import { routes as pullRoutes } from '../../src/ui/screens/github-pull/routes';
import { routes as settingsRoutes } from '../../src/ui/screens/wg-settings/routes';
import { releaseOverview, TargetsHub } from '../core/deploy/targets-hub';
import { device, header, NOW } from '../core/deploy/world';
import { T0 } from '../core/log/world';
import { taskWorld, type TaskWorld } from '../core/tasks/world';
import { mount } from './chat-world';
import { readOn, toEnd } from './reach';

const PULL = '/github/DFXswiss/agent/pull/2274';
const REQUEST = 'a'.repeat(64);

afterEach(() => cleanup());

const open = (t: TaskWorld, path: string, on = true) => {
  if (on) act(() => setConfig(t.store, { features: { merge_requests: true } } as unknown as PlatformConfig));
  return mount(t, [...settingsRoutes, ...pullRoutes] as never, path);
};

async function world() {
  const t = await taskWorld();
  return { t, hub: new TargetsHub(t.client, t.wg, t.me.id) };
}

/** A stored target of the workgroup, the one of the one-step release. */
async function stored(t: TaskWorld, ask: readonly string[] = []) {
  const by = await device();
  const draft = {
    label: 'Hub',
    repository: 'DFXswiss/agent',
    target: 'agent-core/agent-hub',
    deviceSig: by.line,
    deviceKem: b64uEncode(by.kem.publicKey),
    ask,
  };
  const request = await sealTarget(t.context, t.org, t.wg, await prepareTarget(draft, T0));
  return { by, target: await storeTarget(t.context, t.org, t.wg, request) };
}

describe('the list page of what a release brings', () => {
  const page = (t: TaskWorld, query = '') => `${PULL}/release/${t.org}/${t.wg}${query}`;
  const parts = () => screen.getAllByTestId('release.brings.part').map((part) => part.textContent);
  /** The reader scrolls on until the list holds `count` entries: the hub's page of the next list follows each time. */
  const scrollTo = async (count: number) => {
    while (parts().length < count) {
      const before = parts().length;
      readOn('release.brings.rows');
      await waitFor(() => expect(parts().length).toBeGreaterThan(before));
    }
  };
  const checks = [
    { name: 'platform / unit', state: 'failed', run: 11 },
    { name: 'platform / docs', state: 'skipped', run: null },
    { name: 'platform / lint', state: 'passed', run: 13 },
  ];

  it('lists every entry with its part, and the part of the address alone', async () => {
    const { t, hub } = await world();
    hub.overview = () => releaseOverview({ checks, open: ['platform / unit'] });
    open(t, page(t));
    await screen.findAllByTestId('release.brings.part');
    await scrollTo(7);
    expect(parts()).toEqual([
      'Checks',
      'Checks',
      'Checks',
      'Pull requests',
      'Pull requests',
      'Migrations',
      'Feature switches',
    ]);
    expect(screen.getByTestId('release.brings.back')).toHaveAttribute('href', PULL);
    expect(screen.queryByTestId('release.brings.note')).toBeNull();
    // the hub's page of each list, one after the other
    const asked = () =>
      t.client
        .of(`GET /v1/workgroups/${t.wg}/release-overview`)
        .map((call) => new URLSearchParams(call.target.split('?')[1]).get('part'));
    expect(asked()).toEqual(['checks', 'pulls', 'migrations', 'switches']);
    cleanup();
    open(t, page(t, '?part=pulls'));
    await screen.findAllByTestId('release.brings.part');
    expect(parts()).toEqual(['Pull requests', 'Pull requests']);
    expect(asked().slice(4)).toEqual(['pulls']);
    expect(screen.getAllByTestId('release.overview.pull')[0]).toHaveTextContent('#2273The page shows the release');
  });

  it('reads every list before it orders the entries by name', async () => {
    const { t, hub } = await world();
    hub.overview = () => releaseOverview({ checks });
    open(t, page(t, '?sort=name'));
    // nobody scrolls: an order is one of the whole list, never of the rows read so far
    await waitFor(() => expect(screen.getAllByTestId('release.brings.part')).toHaveLength(7));
    expect(screen.getByTestId('release.brings.count')).toHaveAttribute('data-count', '7');
    const names = parts().filter((part) => part === 'Checks');
    expect(names).toHaveLength(3);
  });

  it('says how many pull requests are listed of more, and that the hub has not read the commit yet', async () => {
    const { t, hub } = await world();
    hub.overview = () => releaseOverview({ pulls_total: 300 });
    open(t, page(t));
    await screen.findAllByTestId('release.brings.part');
    expect(screen.queryByTestId('release.brings.note')).toBeNull();
    await scrollTo(3);
    expect(screen.getByTestId('release.brings.note')).toHaveTextContent('newest 2 of 300 pull requests');
    cleanup();
    // the pull requests alone: their last page is the last one of the list
    open(t, page(t, '?part=pulls'));
    expect(await screen.findByTestId('release.brings.note')).toHaveTextContent('newest 2 of 300 pull requests');
    expect(parts()).toEqual(['Pull requests', 'Pull requests']);
    const none = { read_at: null, pulls: null, pulls_total: null, migrations: null, switches: null };
    hub.overview = () => releaseOverview(none);
    cleanup();
    open(t, page(t));
    expect(await screen.findByTestId('release.brings.note')).toHaveTextContent('has not read');
    expect(parts()).toEqual(['Checks']);
    hub.overview = () => releaseOverview({ ...none, checks: [] });
    cleanup();
    open(t, page(t));
    await waitFor(() => expect(screen.getByTestId('release.brings.empty')).toHaveTextContent('has not read'));
    expect(screen.queryByTestId('release.brings.note')).toBeNull();
  });

  it('begins anew when the release moved between two pages', async () => {
    const { t, hub } = await world();
    open(t, page(t));
    await screen.findAllByTestId('release.brings.part');
    hub.overview = () => releaseOverview({ head: '3'.repeat(40), checks });
    readOn('release.brings.rows');
    await waitFor(() => expect(parts()).toEqual(['Checks', 'Checks', 'Checks']));
    await scrollTo(7);
    expect(screen.getByTestId('release.brings.count')).toHaveAttribute('data-count', '7');
  });

  it('says a release without content, a failed read, a hub without merges and an address of none', async () => {
    const { t, hub } = await world();
    hub.overview = () => releaseOverview({ checks: [], pulls: [], pulls_total: 0, migrations: [], switches: [] });
    open(t, page(t));
    await waitFor(() => expect(screen.getByTestId('release.brings.empty')).toHaveTextContent('brings nothing'));
    hub.overview = () => {
      throw new HubError('unavailable', 503);
    };
    cleanup();
    open(t, page(t));
    expect(await screen.findByTestId('release.brings.failed')).toHaveAttribute('data-code', 'unavailable');
    const other = await world();
    open(other.t, page(other.t), false);
    expect(await screen.findByTestId('release.brings.off')).toBeVisible();
    cleanup();
    for (const path of [`${PULL}/release/x/${t.wg}`, `/github/example-org/service/pull/1/release/${t.org}/${t.wg}`]) {
      open(other.t, path);
      expect(await screen.findByTestId('release.brings.invalid')).toBeVisible();
      cleanup();
    }
    expect(other.t.client.of(`GET /v1/workgroups/${other.t.wg}/release-overview`)).toHaveLength(0);
  });
});

describe('the list page of the steps of a rollout', () => {
  const page = (t: TaskWorld) => `${PULL}/release-steps/${t.org}/${t.wg}`;
  const route = (t: TaskWorld) => `GET /v1/workgroups/${t.wg}/release-approvals`;
  const shown = () => screen.getAllByTestId('release.rollout.step').map((row) => row.dataset.n);
  const step = (n: number, name: string, change: Record<string, unknown> = {}) => ({
    v: 1,
    request: REQUEST,
    n,
    step: name,
    device: null,
    state: 'done',
    started: '2026-12-19T09:10:00.000Z',
    ended: '2026-12-19T09:10:05.000Z',
    cause: null,
    ...change,
  });

  /** A world whose release is ordered and whose target reported `steps` in one signed status. */
  async function reported(steps: readonly Record<string, unknown>[]) {
    const { t, hub } = await world();
    t.clock.now = NOW;
    const { by, target } = await stored(t);
    hub.approvals.unshift({
      request_id: REQUEST,
      pull: 2274,
      approvals: [],
      count: 0,
      state: 'ordered',
      merge_request: null,
    });
    const head = ['dfx-deploy-status-v1', 'target agent-core/agent-hub', 'time 2026-12-19T09:30:00Z'];
    const lines = steps.map((item) => JSON.stringify(item));
    const text = [...head, 'deployed none', 'request none', ...lines, ''].join('\n');
    const body = { sig: await by.sign(text, NS_STATUS), text, v: 1 };
    const keys = { reader: target.readerKem };
    hub.append(target.id, await sealEntry(header('status', { deployed: '' }, target.id), body, keys as never));
    return t;
  }

  it('finds a step by its name, its state and its device, also one that is not readable', async () => {
    const t = await reported([
      step(1, 'hub'),
      step(2, 'canary', { device: 'runner-1', state: 'of a later version' }),
      step(3, 'done', { state: 'not_permitted', cause: 'Incomplete: the devices are not updated yet' }),
    ]);
    open(t, page(t));
    await screen.findAllByTestId('release.rollout.step');
    expect(shown()).toEqual(['1', '2', '3']);
    for (const [text, found] of [
      ['Update the hub', '1'],
      ['not readable', '2'],
      ['Finish Incomplete', '3'],
      ['devices are not updated', '3'],
    ] as const) {
      fireEvent.change(screen.getByTestId('calm.filter.search'), { target: { value: text } });
      await waitFor(() => expect(shown(), text).toEqual([found]));
    }
    // an incomplete end is never found as one that was not permitted
    fireEvent.change(screen.getByTestId('calm.filter.search'), { target: { value: 'Not permitted' } });
    expect(await screen.findByTestId('release.steps.none')).toBeVisible();
  });

  it('lists every reported step in its order, and keeps them when a later read fails', async () => {
    const steps = Array.from({ length: 12 }, (_, index) =>
      step(index + 1, 'device', { device: `runner-${index + 1}` }),
    );
    const t = await reported(steps);
    open(t, page(t));
    const rows = await screen.findAllByTestId('release.rollout.step');
    expect(rows.map((row) => row.dataset.n)).toEqual(steps.map((_, index) => String(index + 1)));
    // the order of the rollout, or its newest step first; the search finds a step by its device
    fireEvent.change(screen.getByTestId('release.steps.sort'), { target: { value: 'newest' } });
    expect(shown()).toEqual(steps.map((_, index) => String(12 - index)));
    fireEvent.change(screen.getByTestId('calm.filter.search'), { target: { value: 'runner-12' } });
    await waitFor(() => expect(shown()).toEqual(['12']));
    expect(screen.getByTestId('release.steps.title')).toHaveTextContent('DFXswiss/agent#2274');
    expect(screen.queryByTestId('release.steps.stale')).toBeNull();
    // the reader comes back to the page while the hub does not answer: the steps stay and are said to be old
    fireEvent.change(screen.getByTestId('calm.filter.search'), { target: { value: '' } });
    const reads = t.client.of(route(t)).length;
    t.client.on(route(t), () => {
      throw new HubError('unavailable', 503);
    });
    act(() => void document.dispatchEvent(new Event('visibilitychange')));
    expect(await screen.findByTestId('release.steps.stale')).toBeVisible();
    expect(t.client.of(route(t)).length).toBeGreaterThan(reads);
    expect(shown()).toEqual(steps.map((_, index) => String(12 - index)));
  });

  it('says that newer steps may be missing when a read ends at its bound', async () => {
    const { t, hub } = await world();
    const { target } = await stored(t);
    hub.approvals.unshift({
      request_id: REQUEST,
      pull: 2274,
      approvals: [],
      count: 0,
      state: 'ordered',
      merge_request: null,
    });
    let seq = 0;
    t.client.on(`GET /v1/deploy-targets/${target.id}/entries`, () => {
      seq += 1;
      return { entries: [{ entry: {}, received: '2026-12-19T09:00:05.000Z', seq }], more: true, next: seq };
    });
    open(t, page(t));
    expect(await screen.findByTestId('release.steps.cut')).toBeVisible();
    expect(screen.queryByTestId('release.steps.stale')).toBeNull();
  });

  it('says that nothing is reported, a failed read, a hub without merges and an address of none', async () => {
    const { t } = await world();
    open(t, page(t));
    await waitFor(() => expect(screen.getByTestId('release.steps.empty')).toHaveAttribute('data-status', 'ready'));
    expect(screen.getByTestId('release.steps.empty')).toHaveTextContent('No step is reported yet.');
    t.client.on(route(t), () => {
      throw new HubError('unavailable', 503);
    });
    cleanup();
    open(t, page(t));
    expect(await screen.findByTestId('release.steps.failed')).toBeVisible();
    t.client.on(route(t), () => ({ requests: [], target: null }));
    fireEvent.click(screen.getByTestId('release.steps.retry'));
    await waitFor(() => expect(screen.getByTestId('release.steps.empty')).toHaveAttribute('data-status', 'ready'));
    cleanup();
    open(t, `/github/example-org/service/pull/1/release-steps/${t.org}/${t.wg}`);
    expect(await screen.findByTestId('release.steps.invalid')).toBeVisible();
    const other = await world();
    cleanup();
    open(other.t, page(other.t), false);
    expect(await screen.findByTestId('release.steps.off')).toBeVisible();
    expect(other.t.client.of(route(other.t))).toHaveLength(0);
  });
});

describe('the list page of the deploy targets', () => {
  const page = (t: TaskWorld) => `/o/${t.org}/w/${t.wg}/settings/deploy-targets`;

  it('reads the targets page by page and shows a retired one in its place', async () => {
    const { t, hub } = await world();
    const { target } = await stored(t);
    const row = hub.row(target.id);
    for (let index = 0; index < 51; index += 1) {
      const id = uuid7(Date.UTC(2026, 10, 1) + index);
      hub.rows.push({ ...row, id, record: null, retired_at: '2026-12-19T10:00:00.000Z' });
    }
    open(t, page(t));
    await screen.findAllByTestId('release.targets.item');
    expect(screen.getByTestId('release.targets.all.back')).toHaveAttribute('href', `/o/${t.org}/w/${t.wg}/settings`);
    toEnd('release.targets.all.rows');
    readOn('release.targets.all.rows');
    await waitFor(() => expect(screen.getByTestId('release.targets.all.count')).toHaveTextContent('52'));
    const asked = t.client.of(`GET /v1/workgroups/${t.wg}/deploy-targets`).map((call) => call.target.split('?')[1]);
    expect(asked).toEqual(['limit=50&people=10', `limit=50&before=${hub.rows[49]!.id}&people=10`]);
    cleanup();
    hub.rows.length = 1;
    open(t, page(t));
    const item = await screen.findByTestId('release.targets.item');
    fireEvent.click(within(item).getByTestId('release.targets.retire.actions.more'));
    fireEvent.click(screen.getByTestId('release.targets.retire'));
    fireEvent.click(screen.getByTestId('release.targets.retire.confirm.confirm'));
    await waitFor(() => expect(screen.getByTestId('release.targets.item')).toHaveAttribute('data-retired', 'true'));
  });

  it('orders the targets by name, the ones without a readable name last, and finds them by it', async () => {
    const { t, hub } = await world();
    const { target } = await stored(t);
    // the newest one does not open in this browser
    const unread = uuid7(Date.UTC(2026, 11, 20));
    hub.rows.unshift({ ...hub.row(target.id), id: unread, record: null });
    open(t, page(t));
    await waitFor(() => expect(screen.getAllByTestId('release.targets.item')).toHaveLength(2));
    const shown = () => screen.getAllByTestId('release.targets.item').map((item) => item.dataset.target);
    expect(shown()).toEqual([unread, target.id]);
    fireEvent.change(screen.getByTestId('release.targets.all.sort'), { target: { value: 'name' } });
    await waitFor(() => expect(shown()).toEqual([target.id, unread]));
    fireEvent.change(screen.getByTestId('calm.filter.search'), { target: { value: 'agent-core' } });
    await waitFor(() => expect(shown()).toEqual([target.id]));
    // the other one is found by its ID alone
    fireEvent.change(screen.getByTestId('calm.filter.search'), { target: { value: unread } });
    await waitFor(() => expect(shown()).toEqual([unread]));
  });

  it('reads nothing before the verified log of the organization is there', async () => {
    const { t } = await world();
    const { target } = await stored(t);
    const log = t.world.log!;
    const withLog = (value: typeof log | null) =>
      act(() =>
        t.store.update('orgs', (orgs) => ({
          ...orgs,
          byId: { ...orgs.byId, [t.org]: { ...orgs.byId[t.org]!, log: value } },
        })),
      );
    const people = `${page(t)}/${target.id}/people`;
    for (const [path, route, list, found] of [
      [page(t), `GET /v1/workgroups/${t.wg}/deploy-targets`, 'release.targets.all', 'release.targets.item'],
      [people, `GET /v1/deploy-targets/${target.id}`, 'release.targets.people', 'release.targets.people.target'],
    ] as const) {
      withLog(null);
      const before = t.client.of(route).length;
      open(t, path);
      expect(await screen.findByTestId(`${list}.empty`)).toHaveAttribute('data-status', 'loading');
      expect(t.client.of(route)).toHaveLength(before);
      withLog(log);
      expect(await screen.findByTestId(found)).toHaveTextContent('Hub');
      expect(t.client.of(route)).toHaveLength(before + 1);
      cleanup();
    }
  });

  it('says that there is none and that the read failed', async () => {
    const { t } = await world();
    open(t, page(t));
    await waitFor(() => expect(screen.getByTestId('release.targets.all.empty')).toHaveTextContent('no deploy target'));
    t.client.on(`GET /v1/workgroups/${t.wg}/deploy-targets`, () => {
      throw new HubError('unavailable', 503);
    });
    cleanup();
    open(t, page(t));
    expect(await screen.findByTestId('release.targets.all.failed')).toHaveAttribute('data-code', 'unavailable');
    t.client.on(`GET /v1/workgroups/${t.wg}/deploy-targets`, () => ({ targets: [], more: false }));
    fireEvent.click(screen.getByTestId('release.targets.all.retry'));
    await waitFor(() =>
      expect(screen.getByTestId('release.targets.all.empty')).toHaveAttribute('data-status', 'ready'),
    );
  });
});

describe('the list page of the people to ask of a deploy target', () => {
  const page = (t: TaskWorld, target: string) => `/o/${t.org}/w/${t.wg}/settings/deploy-targets/${target}/people`;

  it('lists every person and names the target', async () => {
    const { t, hub } = await world();
    const others = Array.from({ length: 12 }, (_, n) => uuid7(Date.UTC(2026, 11, 1) + n));
    const { target } = await stored(t, [t.me.id, ...others]);
    open(t, page(t, target.id));
    expect(await screen.findAllByTestId('release.targets.person')).toHaveLength(13);
    expect(screen.getByTestId('release.targets.people.target')).toHaveTextContent('Hub');
    expect(screen.getByTestId('release.targets.people.back')).toHaveAttribute(
      'href',
      `/o/${t.org}/w/${t.wg}/settings/deploy-targets`,
    );
    // by name, the people without a known one last
    fireEvent.change(screen.getByTestId('release.targets.people.sort'), { target: { value: 'name' } });
    expect(screen.getAllByTestId('release.targets.person')).toHaveLength(13);
    // a record that does not open: the target in words, its ID only on demand (calm pages C9)
    Object.assign(hub.row(target.id), { record: null, ask: [] });
    cleanup();
    open(t, page(t, target.id));
    expect(await screen.findByTestId('release.targets.people.target')).toHaveTextContent(
      'Deploy target without a readable name',
    );
    expect(document.body.textContent).not.toContain(target.id);
    expect(screen.getByTestId('release.targets.people.empty')).toHaveTextContent('Nobody');
  });

  it('says that the target could not be read', async () => {
    const { t } = await world();
    const { target } = await stored(t);
    t.client.on(`GET /v1/deploy-targets/${target.id}`, () => {
      throw new HubError('not_found', 404);
    });
    open(t, page(t, target.id));
    expect(await screen.findByTestId('release.targets.people.failed')).toHaveAttribute('data-code', 'not_found');
    t.client.on(`GET /v1/deploy-targets/${target.id}`, () => {
      throw new HubError('unavailable', 503);
    });
    fireEvent.click(screen.getByTestId('release.targets.people.retry'));
    await waitFor(() =>
      expect(screen.getByTestId('release.targets.people.failed')).toHaveAttribute('data-code', 'unavailable'),
    );
  });
});
