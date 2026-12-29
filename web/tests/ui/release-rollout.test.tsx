// The rollout steps on the page of the release pull request in jsdom (ADR-1821 section 11, `ui/release/RolloutSteps.tsx`)
// with the device's real signature against the simulated routes: nothing before a request is ordered, "not reported yet",
// each step with its state, device, times and cause, a stop and a record that is not readable in words, more than ten
// steps, a failed read, and the repeated read while the rollout has not finished.
import { act, cleanup, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { sealEntry } from '../../src/core/deploy/mailbox';
import { NS_STATUS } from '../../src/core/deploy/sshsig';
import { prepareTarget, sealTarget, storeTarget } from '../../src/core/deploy/targets';
import { b64uEncode } from '../../src/core/encoding/b64u';
import { createI18n } from '../../src/core/i18n';
import { HubError } from '../../src/core/net/signedFetch';
import { I18nProvider } from '../../src/ui/i18n';
import { FRESH_MS, RolloutSteps } from '../../src/ui/release/RolloutSteps';
import { AppEnvProvider } from '../../src/ui/shell/context';
import { TargetsHub } from '../core/deploy/targets-hub';
import { device, header, NOW } from '../core/deploy/world';
import { T0 } from '../core/log/world';
import { taskWorld } from '../core/tasks/world';
import { appStandIn } from './app-stand-in';

const ID = 'a'.repeat(64);

afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

const record = (n: number, step: string, change: Record<string, unknown> = {}) => ({
  v: 1,
  request: ID,
  n,
  step,
  device: null,
  state: 'done',
  started: '2026-12-19T09:10:00.000Z',
  ended: '2026-12-19T09:10:05.000Z',
  cause: null,
  ...change,
});

async function setup(locale: 'en' | 'de' = 'en') {
  const t = await taskWorld();
  t.clock.now = NOW;
  const hub = new TargetsHub(t.client, t.wg, t.me.id);
  const by = await device();
  const prepared = await prepareTarget(
    {
      label: 'Hub',
      repository: 'DFXswiss/agent',
      target: 'agent-core/agent-hub',
      deviceSig: by.line,
      deviceKem: b64uEncode(by.kem.publicKey),
      ask: [],
    },
    T0,
  );
  const target = await storeTarget(t.context, t.org, t.wg, await sealTarget(t.context, t.org, t.wg, prepared));
  const order = () =>
    hub.approvals.unshift({
      request_id: ID,
      pull: 2274,
      approvals: [],
      count: 0,
      state: 'ordered',
      merge_request: null,
    });
  const report = async (...records: (object | string)[]) => {
    const head = ['dfx-deploy-status-v1', 'target agent-core/agent-hub', 'time 2026-12-19T09:30:00Z'];
    const lines = records.map((item) => (typeof item === 'string' ? item : JSON.stringify(item)));
    const text = [...head, 'deployed none', 'request none', ...lines, ''].join('\n');
    const body = { sig: await by.sign(text, NS_STATUS), text, v: 1 };
    const entry = await sealEntry(header('status', { deployed: '' }, target.id), body, {
      reader: target.readerKem,
    } as never);
    hub.append(target.id, entry);
  };
  const app = appStandIn({ store: t.store, tasks: t.context, client: t.client, userId: t.me.id, config: {} });
  const page = (refresh = '0') => (
    <AppEnvProvider value={{ app, credentials: {} as never, origin: 'https://agent.dfx.swiss' }}>
      <I18nProvider value={createI18n(locale)}>
        <MemoryRouter>
          <RolloutSteps org={t.org} wg={t.wg} number={2274} refresh={refresh} />
        </MemoryRouter>
      </I18nProvider>
    </AppEnvProvider>
  );
  const route = `GET /v1/workgroups/${t.wg}/release-approvals`;
  return { t, hub, order, report, page, route };
}

const flow = () => screen.getByTestId('release.rollout');
const says = (kind: string) => waitFor(() => expect(flow()).toHaveAttribute('data-flow', kind));

describe('the rollout steps', () => {
  it('shows nothing before a request is ordered, then that nothing is reported, then every step', async () => {
    const made = await setup();
    const view = render(made.page());
    await waitFor(() => expect(made.t.client.of(made.route)).toHaveLength(1));
    expect(screen.queryByTestId('release.rollout')).toBeNull();
    made.order();
    view.rerender(made.page('1'));
    await says('unreported');
    expect(flow()).toHaveTextContent('No report of the target has been read yet.');
    expect(screen.queryByTestId('release.rollout.reported')).toBeNull();
    await made.report(record(1, 'pause'), record(2, 'canary', { device: 'runner-1', state: 'running', ended: null }));
    view.rerender(made.page('2'));
    await says('running');
    expect(flow()).toHaveTextContent('Step 2 is running: Update the first device.');
    expect(screen.getByTestId('release.rollout.reported')).toBeVisible();
    const rows = screen.getAllByTestId('release.rollout.step');
    expect(rows.map((row) => row.getAttribute('data-state'))).toEqual(['done', 'running']);
    expect(rows[1]).toHaveTextContent('runner-1');
    expect(screen.getAllByTestId('release.rollout.step.started')).toHaveLength(2);
    expect(screen.getAllByTestId('release.rollout.step.ended')).toHaveLength(1);
  });

  it('says in German that the flow stopped at a step that was not permitted', async () => {
    const made = await setup('de');
    made.order();
    await made.report(
      record(1, 'pause'),
      record(2, 'executor', { state: 'not_permitted', cause: 'kein Zugang' }),
      record(3, 'done', { state: 'failed', cause: 'x' }),
    );
    render(made.page());
    await says('stopped');
    expect(flow()).toHaveTextContent('Der Rollout ist bei Schritt 2 stehen geblieben: Executor aktualisieren');
    expect(flow()).toHaveTextContent('Nicht erlaubt');
    expect(flow()).toHaveTextContent('kein Zugang');
  });

  it('says plainly that a rollout is incomplete, never that it finished', async () => {
    const made = await setup();
    made.order();
    const cause = 'Incomplete: the devices are not updated yet';
    await made.report(record(1, 'hub'), record(2, 'done', { state: 'not_permitted', cause }));
    render(made.page());
    await says('incomplete');
    expect(screen.getByTestId('release.rollout.flow')).toHaveTextContent('The rollout ended incomplete.');
    expect(screen.getByTestId('release.rollout.flow')).toHaveClass('text-red-800');
    const end = screen.getAllByTestId('release.rollout.step')[1]!;
    expect(end).toHaveTextContent(/2\. Finish\s*Incomplete/);
    expect(end).not.toHaveTextContent('Not permitted');
    expect(end).toHaveTextContent(cause);
  });

  it('shows a record it cannot read as such, and ten of more steps with the link to all of them', async () => {
    const made = await setup();
    made.order();
    const many = Array.from({ length: 20 }, (_, index) =>
      record(index + 1, 'device', { device: `runner-${index + 1}` }),
    );
    await made.report(...many, record(21, 'drain'), { v: 1 });
    render(made.page());
    await says('unclear');
    expect(screen.getAllByTestId('release.rollout.step')).toHaveLength(10);
    expect(screen.getAllByTestId('release.rollout.step').map((row) => row.dataset.n)[0]).toBe('12');
    const all = screen.getByTestId('release.rollout.newest.show-all');
    expect(all).toHaveAttribute('data-total', '21');
    expect(all).toHaveAttribute('href', `/github/DFXswiss/agent/pull/2274/release-steps/${made.t.org}/${made.t.wg}`);
    expect(flow()).toHaveTextContent('21. Record not readable');
    expect(screen.getByTestId('release.rollout.lost')).toHaveAttribute('data-count', '1');
  });

  it('says what the target answered without a step, with its reason, and names no target of its own', async () => {
    const made = await setup();
    made.order();
    made.hub.bound = null;
    const view = render(made.page());
    await says('unbound');
    expect(flow()).toHaveTextContent('names no release target that an operator has bound');
    made.hub.bound = undefined;
    await made.report(`rejected ${ID} agent-core/agent-hub pull 1 head x: 1 of 2 keys`);
    view.rerender(made.page('1'));
    await says('waiting');
    expect(screen.getByTestId('release.rollout.flow')).toHaveTextContent('has not started this release yet');
    expect(screen.getByTestId('release.rollout.flow')).not.toHaveClass('text-red-800');
    expect(screen.queryByTestId('release.rollout.before_approval')).toBeNull();
    expect(screen.getByTestId('release.rollout.why')).toHaveTextContent('Reason given by the target: ');
    expect(screen.getByTestId('release.rollout.why')).toHaveTextContent('1 of 2 keys');
    expect(screen.getByTestId('release.rollout.reported')).toBeVisible();
    await made.report(`rejected ${ID} agent-core/agent-hub pull 1 head x: nonce already used`);
    view.rerender(made.page('2'));
    await says('used');
    expect(screen.queryByTestId('release.rollout.why')).toBeNull();
    await made.report(`rejected ${ID} agent-core/agent-hub pull 1 head x: deployed commit x is not base y`);
    view.rerender(made.page('3'));
    await says('rejected');
    expect(screen.getByTestId('release.rollout.flow')).toHaveClass('text-red-800');
  });

  it('gives the reason of a rollout the target cannot follow and blames no record for it', async () => {
    const made = await setup('de');
    made.order();
    const reason = `running ${ID} no new step since 2026-12-19T05:20:00Z`;
    await made.report(reason, '{"unreadable":true}', record(1, 'hub', { state: 'running', ended: null }));
    const view = render(made.page());
    await says('stuck');
    expect(screen.getByTestId('release.rollout.flow')).toHaveTextContent('Das Ziel kann nicht sagen');
    expect(screen.getByTestId('release.rollout.why')).toHaveTextContent('no new step since 2026-12-19T05:20:00Z');
    expect(screen.queryByTestId('release.rollout.lost')).toBeNull();
    await made.report(reason, '{"unreadable":true}', '{"cut":3}');
    view.rerender(made.page('1'));
    await waitFor(() => expect(screen.getByTestId('release.rollout.lost')).toHaveAttribute('data-count', '1'));
  });

  it('says that the report is older than the last approval', async () => {
    const made = await setup();
    made.order();
    const given = { fingerprint: `SHA256:${'A'.repeat(43)}`, person_id: made.t.me.id, at: '2026-12-19T09:31:00.000Z' };
    Object.assign(made.hub.approvals[0] as object, { approvals: [given], count: 1 });
    await made.report(`rejected ${ID} agent-core/agent-hub pull 1 head x: 0 of 1 keys`);
    render(made.page());
    await says('waiting');
    expect(screen.getByTestId('release.rollout.before_approval')).toHaveTextContent('older than the last approval');
  });

  it('gives the known beginnings of a cause in the language of the page', async () => {
    const made = await setup('de');
    made.order();
    await made.report(
      record(1, 'pause', { state: 'failed', cause: 'State unknown: a' }),
      record(2, 'hub', { state: 'not_permitted', cause: 'Not available: b' }),
      record(3, 'backup', { state: 'not_permitted', cause: 'Incomplete: c' }),
      record(4, 'done', { state: 'not_permitted', cause: 'Incomplete: d' }),
    );
    render(made.page());
    await says('incomplete');
    expect(screen.getAllByTestId('release.rollout.step.cause').map((item) => item.textContent)).toEqual([
      'Zustand unbekannt: a',
      'Nicht verfügbar: b',
      'Incomplete: c',
      'Unvollständig: d',
    ]);
  });

  it('says a failed read and that newer entries may be missing', async () => {
    const made = await setup();
    made.order();
    const answer = made.t.client.routes.get(made.route)!;
    made.t.client.on(made.route, () => {
      throw new HubError('unavailable', 503);
    });
    const view = render(made.page());
    await waitFor(() => expect(screen.getByTestId('release.rollout.failed')).toBeVisible());
    made.t.client.on(made.route, answer);
    // a mailbox that always has more: one read follows a bounded number of pages
    const entries = `GET /v1/deploy-targets/${made.hub.rows[0]!.id}/entries`;
    let seq = 0;
    made.t.client.on(entries, () => {
      seq += 1;
      return { entries: [{ entry: {}, received: '2026-12-19T09:00:05.000Z', seq }], more: true, next: seq };
    });
    view.rerender(made.page('1'));
    await waitFor(() => expect(screen.getByTestId('release.rollout.cut')).toBeVisible());
    expect(screen.queryByTestId('release.rollout.failed')).toBeNull();
  });

  it('names no number of the steps while newer entries may be missing', async () => {
    const made = await setup();
    made.order();
    const many = Array.from({ length: 12 }, (_, index) =>
      record(index + 1, 'device', { device: `runner-${index + 1}` }),
    );
    await made.report(...many);
    const view = render(made.page());
    await waitFor(() =>
      expect(screen.getByTestId('release.rollout.newest.show-all')).toHaveAttribute('data-total', '12'),
    );
    let seq = 1;
    made.t.client.on(`GET /v1/deploy-targets/${made.hub.rows[0]!.id}/entries`, () => {
      seq += 1;
      return { entries: [{ entry: {}, received: '2026-12-19T09:00:05.000Z', seq }], more: true, next: seq };
    });
    view.rerender(made.page('1'));
    await waitFor(() => expect(screen.getByTestId('release.rollout.cut')).toBeVisible());
    // the steps read before stay
    expect(screen.getAllByTestId('release.rollout.step')).toHaveLength(10);
    const all = screen.getByTestId('release.rollout.newest.show-all');
    expect(all).toHaveTextContent(/^Show all$/);
    expect(all).not.toHaveAttribute('data-total');
  });

  it.each([
    ['finished', record(2, 'done')],
    ['stopped', record(2, 'done', { state: 'failed', cause: 'x' })],
  ])('reads again while the page is visible until the rollout has %s', async (kind, end) => {
    const made = await setup();
    made.order();
    await made.report(record(1, 'hub'));
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    render(made.page());
    await says('between');
    await made.report(record(1, 'hub'), end);
    act(() => void vi.advanceTimersByTime(FRESH_MS));
    await says(kind);
    const reads = made.t.client.of(made.route).length;
    act(() => void vi.advanceTimersByTime(3 * FRESH_MS));
    expect(made.t.client.of(made.route)).toHaveLength(reads);
  });
});
