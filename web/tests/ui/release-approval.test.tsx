// The one release action on the release pull request's page in jsdom (ADR-1821 on ADR-849's mailbox,
// `ui/release/ReleaseSection.tsx`) against the simulated routes: shown only for an open `staging` -> `main` pull request
// of DFXswiss/agent to a person with a live release grant while the hub serves merge requests; the key step inline
// without a registered key; the device's proposal with every line; one gesture, and the approval is the merge order;
// every reason no approval is offered or stored, in words.
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import type { ReactNode } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { PlatformConfig } from '../../src/core/config/check';
import { prepareTarget, sealTarget, storeTarget } from '../../src/core/deploy/targets';
import { fingerprint, skKeyBlob } from '../../src/core/deploy/sshsig';
import { b64uDecode, b64uEncode } from '../../src/core/encoding/b64u';
import { createI18n } from '../../src/core/i18n';
import { enrollApprovalKey } from '../../src/core/release/approvalKeys';
import { HubError } from '../../src/core/net/signedFetch';
import { setConfig } from '../../src/core/store/slices/config';
import { setLog } from '../../src/core/store/slices/orgs';
import { I18nProvider } from '../../src/ui/i18n';
import { ReleaseSections } from '../../src/ui/release/ReleaseSection';
import { AppEnvProvider } from '../../src/ui/shell/context';
import { TargetsHub } from '../core/deploy/targets-hub';
import { approvalAuthenticator, device, NOW, proposal, releaseText, requestIdOf } from '../core/deploy/world';
import { actor, T0 } from '../core/log/world';
import { taskWorld, type TaskWorld } from '../core/tasks/world';
import { appStandIn } from './app-stand-in';

// the registration itself is covered by release-keys.test.tsx; here one test stands in for it
vi.mock('../../src/core/release/approvalKeys', async (original) => {
  const real = await original<typeof import('../../src/core/release/approvalKeys')>();
  return { ...real, enrollApprovalKey: vi.fn(real.enrollApprovalKey) };
});

const RP = 'agent.dfx.swiss';
const ORIGIN = 'https://agent.dfx.swiss';
const PULL = { repo: 'DFXswiss/agent', number: 2274 };

afterEach(() => cleanup());

async function setup(options: { keys?: number } = {}) {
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
  const auth = await approvalAuthenticator(RP, ORIGIN);
  const keys: { id: string; point: string }[] = [];
  for (let index = 0; index < (options.keys ?? 2); index += 1)
    keys.push(await auth.add(new Uint8Array([index + 1, 7])));
  const keyList = (list = keys) => ({
    rp_id: RP,
    approval_passkeys: list.map((key) => ({
      credential_id: key.id,
      public_key: key.point,
      created_at: '2026-12-19T08:00:00.000Z',
    })),
  });
  t.client.on('GET /v1/me/approval-passkeys', () => keyList());
  t.client.on(`GET /v1/workgroups/${t.wg}/merge-grants`, () => ({
    grants: [
      {
        id: '0193002d-0000-7000-8000-0000000000b1',
        person_id: t.me.id,
        repo: 'dfxswiss/agent',
        base: 'main',
        release: true,
        until: null,
        set_by: t.me.id,
        set_at: '2026-12-19T08:00:00.000Z',
        revoked_by: null,
        revoked_at: null,
      },
    ],
    cut: false,
    can_manage: false,
  }));
  const pull = (changes: Record<string, unknown> = {}) =>
    t.client.on(`GET /v1/orgs/${t.org}/pulls/DFXswiss/agent/2274`, () => ({
      repo: 'DFXswiss/agent',
      number: 2274,
      base: 'main',
      head: 'staging',
      head_sha: '2'.repeat(40),
      state: 'open',
      ...changes,
    }));
  pull();
  const propose = async (text = releaseText()) =>
    hub.append(target.id, await proposal(by, target.readerKem, text, { target: target.id }));
  t.client.on('GET /v1/me/devices', () => ({ devices: [] })); // no central executor
  setConfig(t.store, { features: { merge_requests: true } } as unknown as PlatformConfig);
  return { t, hub, by, target, auth, keys, keyList, pull, propose };
}

function inApp(t: TaskWorld, credentials: unknown, children: ReactNode, hits = [{ org: t.org, link: { wg: t.wg } }]) {
  const app = appStandIn({ store: t.store, tasks: t.context, client: t.client, userId: t.me.id, config: {} });
  return render(
    <AppEnvProvider value={{ app, credentials: credentials as never, origin: ORIGIN }}>
      <I18nProvider value={createI18n('en')}>
        <ReleaseSections pull={PULL} hits={hits as never} />
        {children}
      </I18nProvider>
    </AppEnvProvider>,
  );
}

const flow = () => screen.getByTestId('release.approve.flow');
const answer = (
  requestId: string,
  approvals: { fingerprint: string; person_id: string }[],
  state = 'open',
  merge: unknown = null,
) => ({
  request_id: requestId,
  pull: 2274,
  approvals: approvals.map((item) => ({ ...item, at: '2026-12-19T10:00:00.000Z' })),
  // as the hub answers: a void request counts nothing, its approvals are kept
  count: state === 'void' ? 0 : approvals.length,
  state,
  merge_request: merge,
});

describe('the release action', () => {
  it('shows the signed request; one approval is the merge order', async () => {
    const made = await setup();
    await made.propose();
    const requestId = await requestIdOf(releaseText());
    const given: string[] = [];
    // the hub names each approval by the fingerprint of the key that gave it
    const printOf = new Map<string, string>();
    for (const key of made.keys) printOf.set(key.id, await fingerprint(skKeyBlob(b64uDecode(key.point), RP)));
    made.hub.approve = (body) => {
      given.push(body.credential_id as string);
      const fingerprints = given.map((id) => ({ fingerprint: printOf.get(id)!, person_id: made.t.me.id }));
      return answer(requestId, fingerprints, 'ordered', {
        id: '0193002d-0000-7000-8000-0000000000c1',
        repo: 'dfxswiss/agent',
        number: 2274,
        base: 'main',
        head_sha: '2'.repeat(40),
        // the merge request of #1830's contract: a person's, origin release, with its further fields
        actor_kind: 'user',
        actor_id: made.t.me.id,
        origin: 'release',
        grant_id: '0193002d-0000-7000-8000-000000000081',
        order_id: null,
        policy_version: null,
        idempotency_key: `release-${'a'.repeat(48)}`,
        attempts: 0,
        ended_at: null,
        state: 'queued',
        reason: null,
        created_at: '2026-12-19T10:00:00.000Z',
        updated_at: '2026-12-19T10:00:00.000Z',
      });
    };
    inApp(made.t, made.auth.credentials, null);
    await waitFor(() => expect(flow()).toHaveAttribute('data-view', 'ready'));
    expect(screen.getByTestId('release.approve.warning')).toHaveTextContent(
      'your approval merges this pull request into main',
    );
    expect(screen.getAllByTestId('release.approve.line')).toHaveLength(13);
    expect(screen.getByTestId('release.approve.text')).toHaveAttribute('data-request', requestId);
    expect(screen.getByTestId('release.approve.text')).toHaveTextContent('2'.repeat(40));
    expect(screen.getByTestId('release.approve.compare')).toHaveAttribute(
      'href',
      `https://github.com/DFXswiss/agent/compare/${'1'.repeat(40)}...${'2'.repeat(40)}`,
    );
    expect(screen.getByTestId('release.approve.count')).toHaveTextContent('Not approved yet');
    fireEvent.click(screen.getByTestId('release.approve.give'));
    await waitFor(() => expect(screen.getByTestId('release.approve.count')).toHaveAttribute('data-state', 'ordered'));
    expect(screen.getByTestId('release.approve.count')).toHaveAttribute('data-count', '1');
    expect(screen.getByTestId('release.approve.count')).toHaveTextContent('Approved');
    expect(screen.getByTestId('release.approve.notice')).toHaveTextContent('Your approval is stored.');
    expect(screen.getByTestId('release.approve.state')).toHaveTextContent('the hub merges this pull request now');
    expect(screen.getByTestId('release.approve.merge')).toHaveTextContent("Merge: Waiting in the hub's queue");
    expect(screen.queryByTestId('release.approve.give')).toBeNull();
    expect(screen.getAllByTestId('release.approve.approval')).toHaveLength(1);
    // one gesture of one key; its signature went to the device's mailbox
    expect(given).toEqual([made.keys[0]!.id]);
    expect(made.auth.state.gestures).toBe(1);
    expect(made.hub.signatures).toHaveLength(1);
    expect(made.auth.state.lastGet!.userVerification).toBe('required');
    // read again: the hub's state with a merge request still to come
    made.hub.approvals[0] = answer(
      requestId,
      [{ fingerprint: `SHA256:${'A'.repeat(43)}`, person_id: made.t.me.id }],
      'ordered',
    );
    fireEvent.click(screen.getByTestId('release.approve.reload'));
    await waitFor(() =>
      expect(screen.getByTestId('release.approve.merge')).toHaveTextContent('Merge: the hub is starting it.'),
    );
  });

  it('hands the sealed GitHub approval in with the approval and shows its state', async () => {
    const made = await setup({ keys: 2 });
    const giver = await actor('dev-central');
    await made.t.world.admitDevice(made.t.me, giver, [made.t.wg]);
    setLog(made.t.store, made.t.org, made.t.world.log!);
    const row = { device_id: giver.id, kind: 'platform', org_id: made.t.org, wg_ids: [made.t.wg], online: true };
    const central = [giver.id];
    made.t.client.on('GET /v1/me/devices', () => ({
      devices: [{ ...row, last_seen_at: null, features: ['github.release_review'] }],
      central,
    }));
    await made.propose();
    const requestId = await requestIdOf(releaseText());
    const print = { fingerprint: `SHA256:${'A'.repeat(43)}`, person_id: made.t.me.id };
    const other = { ...print, fingerprint: `SHA256:${'B'.repeat(43)}` };
    const ordered = (github: unknown, merge: unknown = null) => ({
      ...answer(requestId, [print, other], 'ordered', merge),
      github_approval: github,
    });
    const bodies: Record<string, unknown>[] = [];
    made.hub.approve = (body) => {
      bodies.push(body);
      return ordered({ state: 'waiting', reason: null, at: null });
    };
    inApp(made.t, made.auth.credentials, null);
    await waitFor(() => expect(flow()).toHaveAttribute('data-view', 'ready'));
    expect(screen.queryByTestId('release.approve.github')).toBeNull();
    fireEvent.click(screen.getByTestId('release.approve.give'));
    const github = () => screen.getByTestId('release.approve.github');
    await waitFor(() => expect(github()).toHaveAttribute('data-state', 'waiting'));
    expect((bodies[0]!.review as { header: unknown }).header).toMatchObject({
      kind: 'github.release_review',
      device: giver.id,
    });
    expect(screen.queryByTestId('release.approve.github.open')).toBeNull();
    // the central executor gave it, with the time
    const at = '2026-12-19T10:01:00.000Z';
    made.hub.approvals.push(ordered({ state: 'given', reason: null, at }));
    fireEvent.click(screen.getByTestId('release.approve.reload'));
    await waitFor(() => expect(github()).toHaveAttribute('data-state', 'given'));
    expect(screen.getByTestId('release.approve.github.at')).toBeVisible();
    // refused: one sentence says what the person does once
    made.hub.approvals[0] = ordered({ state: 'refused', reason: 'review_not_connected', at });
    fireEvent.click(screen.getByTestId('release.approve.reload'));
    await waitFor(() => expect(github()).toHaveAttribute('data-state', 'refused'));
    expect(screen.getByTestId('release.approve.github.reason')).toHaveTextContent('Connect your own GitHub account');
    expect(screen.getByTestId('release.approve.github.open')).toHaveAttribute(
      'href',
      'https://github.com/DFXswiss/agent/pull/2274',
    );
    // the central executor could not take it: the person approves at GitHub
    made.hub.approvals[0] = ordered(null);
    fireEvent.click(screen.getByTestId('release.approve.reload'));
    await waitFor(() => expect(github()).toHaveAttribute('data-state', 'none'));
    expect(screen.getByTestId('release.approve.github.open')).toBeVisible();
  });

  it('approves without the GitHub approval when no central executor is there, and says what is left to do', async () => {
    const made = await setup({ keys: 2 });
    const device = await actor('dev-own');
    await made.t.world.admitDevice(made.t.me, device, [made.t.wg]);
    setLog(made.t.store, made.t.org, made.t.world.log!);
    // an own device of the person, online and able: it is no central executor, so nothing is sealed to it
    const row = { device_id: device.id, kind: 'own', org_id: made.t.org, wg_ids: [made.t.wg], online: true };
    made.t.client.on('GET /v1/me/devices', () => ({
      devices: [{ ...row, last_seen_at: null, features: ['github.release_review'] }],
    }));
    await made.propose();
    const requestId = await requestIdOf(releaseText());
    const print = { fingerprint: `SHA256:${'A'.repeat(43)}`, person_id: made.t.me.id };
    const bodies: Record<string, unknown>[] = [];
    made.hub.approve = (body) => {
      bodies.push(body);
      const both = [print, { ...print, fingerprint: `SHA256:${'B'.repeat(43)}` }];
      return { ...answer(requestId, both, 'ordered'), github_approval: null };
    };
    inApp(made.t, made.auth.credentials, null);
    await waitFor(() => expect(flow()).toHaveAttribute('data-view', 'ready'));
    fireEvent.click(screen.getByTestId('release.approve.give'));
    const github = () => screen.getByTestId('release.approve.github');
    await waitFor(() => expect(github()).toHaveAttribute('data-state', 'none'));
    expect(bodies).toHaveLength(1);
    expect(bodies[0]).not.toHaveProperty('review');
    expect(github()).toHaveTextContent('approve this pull request at GitHub yourself; the hub then merges');
    expect(screen.getByTestId('release.approve.github.open')).toBeVisible();
  });

  /** A release both keys ordered whose merge request ended refused; `end` changes the hub's record of it. */
  async function refusedMerge(reason: string) {
    const made = await setup();
    await made.propose();
    const requestId = await requestIdOf(releaseText());
    const prints: { fingerprint: string; person_id: string }[] = [];
    for (const key of made.keys)
      prints.push({ fingerprint: await fingerprint(skKeyBlob(b64uDecode(key.point), RP)), person_id: made.t.me.id });
    const end = (state: string, why: string | null, github: unknown = null) => ({
      ...answer(requestId, prints, 'ordered', {
        id: '0193002d-0000-7000-8000-0000000000c1',
        repo: 'dfxswiss/agent',
        number: 2274,
        base: 'main',
        head_sha: '2'.repeat(40),
        actor_kind: 'user',
        actor_id: made.t.me.id,
        origin: 'release',
        grant_id: '0193002d-0000-7000-8000-000000000081',
        order_id: null,
        policy_version: null,
        idempotency_key: `release-${'a'.repeat(48)}`,
        attempts: 0,
        ended_at: state === 'refused' ? '2026-12-19T10:00:00.000Z' : null,
        state,
        reason: why,
        created_at: '2026-12-19T10:00:00.000Z',
        updated_at: '2026-12-19T10:00:00.000Z',
      }),
      reason: state === 'refused' ? why : null,
      github_approval: github,
    });
    made.hub.approvals.push(end('refused', reason));
    inApp(made.t, made.auth.credentials, null);
    await waitFor(() => expect(flow()).toHaveAttribute('data-view', 'ready'));
    return { ...made, end };
  }
  const again = () => screen.queryByTestId('release.approve.again');
  const noticeKind = (kind: string) =>
    waitFor(() => expect(screen.getByTestId('release.approve.notice')).toHaveAttribute('data-kind', kind));

  it('offers the same request again after the facts came too late', async () => {
    await refusedMerge('review_facts_missing');
    expect(again()).not.toBeNull();
    expect(screen.getByTestId('release.approve.reason')).toHaveTextContent('approve this release again');
  });

  it('names a protection rule the hub does not know and offers nothing', async () => {
    await refusedMerge('rule_required_signatures');
    expect(again()).toBeNull();
    expect(screen.getByTestId('release.approve.reason')).toHaveTextContent('(required_signatures)');
  });

  it('offers the same request again after a merge refused for want of the GitHub approval', async () => {
    const made = await refusedMerge('review_not_connected');
    expect(screen.getByTestId('release.approve.state')).toHaveTextContent('it can be approved again');
    expect(screen.getByTestId('release.approve.reason')).toHaveTextContent('then approve this release again');
    expect(screen.queryByTestId('release.approve.give')).toBeNull();
    // the reply is lost before the hub took it: the key's first approval does not count as this one
    made.hub.approve = () => {
      throw new HubError('unavailable', 502);
    };
    fireEvent.click(again()!);
    await noticeKind('unclear');
    expect(again()).toBeNull();
    // the hub takes the kept approval; the device list does not read, and the page says what is left to do
    made.t.client.on('GET /v1/me/devices', () => {
      throw new HubError('unavailable', 503);
    });
    made.hub.approve = () => made.end('queued', null);
    fireEvent.click(screen.getByTestId('release.approve.resend'));
    await noticeKind('unsealed');
    expect(screen.getByTestId('release.approve.notice')).toHaveTextContent('Approve this pull request at GitHub');
    expect(screen.getByTestId('release.approve.count')).toHaveAttribute('data-count', '2');
    expect(screen.getByTestId('release.approve.state')).toHaveTextContent('the hub merges this pull request now');
    expect(again()).toBeNull();
    expect(made.auth.state.gestures).toBe(1);
  });

  it('takes a renewal whose reply was lost as given once the hub ordered the merge again', async () => {
    const made = await refusedMerge('approvals_missing');
    made.hub.approve = () => {
      made.hub.approvals[0] = made.end('queued', null);
      throw new HubError('unavailable', 504);
    };
    fireEvent.click(again()!);
    await noticeKind('done');
    expect(again()).toBeNull();
    expect(screen.queryByTestId('release.approve.resend')).toBeNull();
  });

  it('offers the other key to approve again once the target no longer allowlists the first', async () => {
    const made = await refusedMerge('review_no_access');
    made.hub.approve = () => {
      throw new HubError('forbidden', 403, { reason: 'key_not_allowlisted' });
    };
    for (const [offered, next] of [
      [0, 1],
      [1, 0],
    ] as const) {
      expect(again()).toHaveAttribute('data-credential', made.keys[offered]!.id);
      fireEvent.click(again()!);
      await waitFor(() => expect(again()).toHaveAttribute('data-credential', made.keys[next]!.id));
      await waitFor(() => expect(again()).toBeEnabled());
    }
  });

  it('offers nothing again for another refusal, a closed pull request or an expired request', async () => {
    const made = await refusedMerge('checks_not_green');
    expect(again()).toBeNull();
    expect(screen.queryByTestId('release.approve.withheld')).toBeNull();
    made.hub.approvals[0] = made.end('refused', 'review_unanswered');
    made.t.clock.now = Date.UTC(2026, 11, 20, 10);
    fireEvent.click(screen.getByTestId('release.approve.reload'));
    await waitFor(() =>
      expect(screen.getByTestId('release.approve.withheld')).toHaveAttribute('data-reason', 'expired'),
    );
    expect(again()).toBeNull();
    cleanup();
    made.t.clock.now = NOW;
    made.pull({ state: 'closed' });
    inApp(made.t, made.auth.credentials, null);
    await waitFor(() =>
      expect(screen.getByTestId('release.approve.withheld')).toHaveAttribute('data-reason', 'not_open'),
    );
    expect(again()).toBeNull();
  });

  it('shows a request the hub voided in the background with its reason, and the next proposal without an approval', async () => {
    const made = await setup();
    await made.propose();
    const requestId = await requestIdOf(releaseText());
    // one approval collected, then the hub observed a replaced head: void with its reason, read without any write
    made.hub.approvals.push({
      ...answer(requestId, [{ fingerprint: `SHA256:${'C'.repeat(43)}`, person_id: made.t.me.id }], 'void'),
      reason: 'stale_head',
    });
    inApp(made.t, made.auth.credentials, null);
    await waitFor(() => expect(screen.getByTestId('release.approve.count')).toHaveAttribute('data-state', 'void'));
    expect(screen.getByTestId('release.approve.count')).toHaveAttribute('data-count', '0');
    expect(screen.getByTestId('release.approve.count')).toHaveTextContent('Not approved yet');
    expect(screen.getAllByTestId('release.approve.approval')).toHaveLength(1);
    expect(screen.getByTestId('release.approve.reason')).toHaveAttribute('data-reason', 'stale_head');
    expect(screen.getByTestId('release.approve.reason')).toHaveTextContent('Staging has a new head');
    expect(screen.getByTestId('release.approve.state')).toHaveTextContent('This request is void');
    expect(screen.queryByTestId('release.approve.give')).toBeNull();
    expect(made.t.client.of(`POST /v1/workgroups/${made.t.wg}/release-approvals`)).toHaveLength(0);
    // a closed pull request voids it as well
    made.hub.approvals[0] = { ...made.hub.approvals[0]!, reason: 'not_open' };
    fireEvent.click(screen.getByTestId('release.approve.reload'));
    await waitFor(() =>
      expect(screen.getByTestId('release.approve.reason')).toHaveAttribute('data-reason', 'not_open'),
    );
    expect(screen.getByTestId('release.approve.reason')).toHaveTextContent('no longer open');
    // the device proposes anew: a new request, offered without an approval; the void one stays void
    const next = releaseText(2274, { nonce: 'a'.repeat(32) });
    const nextId = await requestIdOf(next);
    await made.propose(next);
    fireEvent.click(screen.getByTestId('release.approve.reload'));
    await waitFor(() => expect(screen.getByTestId('release.approve.text')).toHaveAttribute('data-request', nextId));
    expect(screen.getByTestId('release.approve.count')).toHaveAttribute('data-state', 'open');
    expect(screen.getByTestId('release.approve.count')).toHaveAttribute('data-count', '0');
    expect(screen.queryByTestId('release.approve.reason')).toBeNull();
    expect(screen.getByTestId('release.approve.give')).toBeVisible();
  });

  it('withholds the approval of an expired request the hub still holds open, and shows the hub void once it is', async () => {
    const made = await setup();
    const late = releaseText(2274, { issued: '2026-12-18T08:00:00Z', 'not-after': '2026-12-19T08:00:00Z' });
    await made.propose(late);
    const requestId = await requestIdOf(late);
    made.hub.approvals.push(answer(requestId, [{ fingerprint: `SHA256:${'C'.repeat(43)}`, person_id: made.t.me.id }]));
    inApp(made.t, made.auth.credentials, null);
    // the hub's state and count as answered; the page only withholds the approval and says why
    await waitFor(() =>
      expect(screen.getByTestId('release.approve.withheld')).toHaveAttribute('data-reason', 'expired'),
    );
    expect(screen.getByTestId('release.approve.withheld')).toHaveTextContent('The release request expired');
    expect(screen.getByTestId('release.approve.count')).toHaveAttribute('data-state', 'open');
    expect(screen.getByTestId('release.approve.count')).toHaveAttribute('data-count', '1');
    expect(screen.getByTestId('release.approve.state')).not.toHaveTextContent('void');
    expect(screen.queryByTestId('release.approve.reason')).toBeNull();
    expect(screen.queryByTestId('release.approve.give')).toBeNull();
    // without any approval yet the approval is withheld as well
    cleanup();
    made.hub.approvals.length = 0;
    inApp(made.t, made.auth.credentials, null);
    await waitFor(() =>
      expect(screen.getByTestId('release.approve.withheld')).toHaveAttribute('data-reason', 'expired'),
    );
    expect(screen.getByTestId('release.approve.count')).toHaveAttribute('data-count', '0');
    expect(screen.queryByTestId('release.approve.give')).toBeNull();
    // the hub voided it in its pass: its own state, reason and count 0; nothing is withheld on top
    cleanup();
    made.hub.approvals.push({
      ...answer(requestId, [{ fingerprint: `SHA256:${'C'.repeat(43)}`, person_id: made.t.me.id }], 'void'),
      reason: 'expired',
    });
    inApp(made.t, made.auth.credentials, null);
    await waitFor(() => expect(screen.getByTestId('release.approve.reason')).toHaveAttribute('data-reason', 'expired'));
    expect(screen.getByTestId('release.approve.count')).toHaveAttribute('data-state', 'void');
    expect(screen.getByTestId('release.approve.count')).toHaveAttribute('data-count', '0');
    expect(screen.queryByTestId('release.approve.withheld')).toBeNull();
    // an ordered request stays ordered whatever its time
    cleanup();
    made.hub.approvals[0] = answer(
      requestId,
      [
        { fingerprint: `SHA256:${'C'.repeat(43)}`, person_id: made.t.me.id },
        { fingerprint: `SHA256:${'D'.repeat(43)}`, person_id: made.t.me.id },
      ],
      'ordered',
    );
    inApp(made.t, made.auth.credentials, null);
    await waitFor(() => expect(screen.getByTestId('release.approve.count')).toHaveAttribute('data-state', 'ordered'));
    expect(screen.queryByTestId('release.approve.reason')).toBeNull();
  });

  it('withholds the approval of a closed release pull request the hub still holds open, without relabelling it', async () => {
    const made = await setup();
    await made.propose();
    const requestId = await requestIdOf(releaseText());
    made.pull({ state: 'closed' });
    // the hub has not voided it yet: its state and count as answered, the approval withheld with the reason
    made.hub.approvals.push(answer(requestId, [{ fingerprint: `SHA256:${'C'.repeat(43)}`, person_id: made.t.me.id }]));
    inApp(made.t, made.auth.credentials, null);
    await waitFor(() =>
      expect(screen.getByTestId('release.approve.withheld')).toHaveAttribute('data-reason', 'not_open'),
    );
    expect(screen.getByTestId('release.approve.withheld')).toHaveTextContent('no longer open');
    expect(screen.getByTestId('release.approve.count')).toHaveAttribute('data-state', 'open');
    expect(screen.getByTestId('release.approve.count')).toHaveAttribute('data-count', '1');
    expect(screen.queryByTestId('release.approve.reason')).toBeNull();
    expect(screen.queryByTestId('release.approve.give')).toBeNull();
    // the hub voided it: its own state, reason and count 0, its approval still listed
    cleanup();
    made.hub.approvals[0] = {
      ...answer(requestId, [{ fingerprint: `SHA256:${'C'.repeat(43)}`, person_id: made.t.me.id }], 'void'),
      reason: 'not_open',
    };
    inApp(made.t, made.auth.credentials, null);
    await waitFor(() =>
      expect(screen.getByTestId('release.approve.reason')).toHaveAttribute('data-reason', 'not_open'),
    );
    expect(screen.getByTestId('release.approve.count')).toHaveAttribute('data-state', 'void');
    expect(screen.getByTestId('release.approve.count')).toHaveAttribute('data-count', '0');
    expect(screen.getByTestId('release.approve.count')).toHaveTextContent('Not approved yet');
    expect(screen.getAllByTestId('release.approve.approval')).toHaveLength(1);
    expect(screen.queryByTestId('release.approve.withheld')).toBeNull();
    expect(screen.queryByTestId('release.approve.give')).toBeNull();
    // a merged pull request with an ordered request stays ordered
    cleanup();
    made.pull({ state: 'merged' });
    made.hub.approvals[0] = answer(
      requestId,
      [
        { fingerprint: `SHA256:${'C'.repeat(43)}`, person_id: made.t.me.id },
        { fingerprint: `SHA256:${'D'.repeat(43)}`, person_id: made.t.me.id },
      ],
      'ordered',
    );
    inApp(made.t, made.auth.credentials, null);
    await waitFor(() => expect(screen.getByTestId('release.approve.count')).toHaveAttribute('data-state', 'ordered'));
    expect(screen.queryByTestId('release.approve.reason')).toBeNull();
  });

  it('says a void request, an open one with its approval, and approvals that no longer count', async () => {
    const made = await setup();
    await made.propose();
    const requestId = await requestIdOf(releaseText());
    const other = '0193002d-0000-7000-8000-0000000000d1';
    made.hub.approvals.push(answer(requestId, [{ fingerprint: `SHA256:${'C'.repeat(43)}`, person_id: other }], 'void'));
    inApp(made.t, made.auth.credentials, null);
    await waitFor(() => expect(screen.getByTestId('release.approve.count')).toHaveAttribute('data-state', 'void'));
    expect(screen.getByTestId('release.approve.state')).toHaveTextContent('This request is void');
    expect(screen.queryByTestId('release.approve.give')).toBeNull();
    cleanup();
    made.hub.approvals[0] = answer(requestId, [
      { fingerprint: `SHA256:${'C'.repeat(43)}`, person_id: other },
      { fingerprint: `SHA256:${'D'.repeat(43)}`, person_id: other },
    ]);
    inApp(made.t, made.auth.credentials, null);
    await waitFor(() => expect(screen.getByTestId('release.approve.count')).toHaveAttribute('data-count', '2'));
    expect(screen.queryByTestId('release.approve.give')).toBeNull();
    // another person's approval that stopped counting: the hub keeps the request open, names why, and one is needed
    const withdrawn = (reason: string) => ({
      ...answer(requestId, [{ fingerprint: `SHA256:${'C'.repeat(43)}`, person_id: other }]),
      count: 0,
      reason,
    });
    for (const [reason, words] of [
      ['key_not_allowlisted', 'does not allowlist it'],
      ['release_unapproved', 'no longer holds a valid approval of an allowlisted key'],
      ['brand_new', 'reason brand_new'],
    ]) {
      cleanup();
      made.hub.approvals[0] = withdrawn(reason!);
      inApp(made.t, made.auth.credentials, null);
      await waitFor(() => expect(screen.getByTestId('release.approve.reason')).toHaveAttribute('data-reason', reason));
      expect(screen.getByTestId('release.approve.count')).toHaveTextContent('Not approved yet');
      expect(screen.getByTestId('release.approve.give')).toHaveTextContent('Approve with your approval key');
      expect(screen.getByTestId('release.approve.reason')).toHaveTextContent(words!);
    }
  });

  it('offers the next registered key after one the target does not allowlist, and the first again after both', async () => {
    const made = await setup();
    await made.propose();
    inApp(made.t, made.auth.credentials, null);
    await waitFor(() => expect(flow()).toHaveAttribute('data-view', 'ready'));
    made.hub.approve = () => {
      throw new HubError('forbidden', 403, { reason: 'key_not_allowlisted' });
    };
    const give = () => screen.getByTestId('release.approve.give');
    for (const [offered, next] of [
      [0, 1],
      [1, 0],
      [0, 1],
    ] as const) {
      expect(give()).toHaveAttribute('data-credential', made.keys[offered]!.id);
      fireEvent.click(give());
      await waitFor(() => expect(give()).toHaveAttribute('data-credential', made.keys[next]!.id));
      expect(screen.getByTestId('release.approve.notice')).toHaveAttribute('data-reason', 'key_not_allowlisted');
      await waitFor(() => expect(give()).toBeEnabled());
    }
    expect(made.auth.state.gestures).toBe(3);
  });

  it('offers another key after a cancelled gesture, and names the key the button asks for', async () => {
    const made = await setup();
    await made.propose();
    inApp(made.t, made.auth.credentials, null);
    await waitFor(() => expect(flow()).toHaveAttribute('data-view', 'ready'));
    const give = () => screen.getByTestId('release.approve.give');
    const named = () => screen.getByTestId('release.approve.key');
    expect(named()).toHaveTextContent('Approval key 1');
    // the first key is lost: its gesture is cancelled, nothing is refused by the hub
    made.auth.state.refuse = 'NotAllowedError';
    fireEvent.click(give());
    await waitFor(() => expect(screen.getByTestId('release.approve.notice')).toHaveAttribute('data-kind', 'cancelled'));
    await waitFor(() => expect(give()).toBeEnabled());
    expect(give()).toHaveAttribute('data-credential', made.keys[0]!.id);
    fireEvent.click(screen.getByTestId('release.approve.other_key'));
    expect(screen.queryByTestId('release.approve.notice')).toBeNull();
    expect(give()).toHaveAttribute('data-credential', made.keys[1]!.id);
    expect(named()).toHaveTextContent('Approval key 2');
    fireEvent.click(screen.getByTestId('release.approve.other_key'));
    expect(give()).toHaveAttribute('data-credential', made.keys[0]!.id);
  });

  it('offers no other key to a person with one, and keeps the keys in reach', async () => {
    const made = await setup({ keys: 1 });
    await made.propose();
    inApp(made.t, made.auth.credentials, null);
    await waitFor(() => expect(flow()).toHaveAttribute('data-view', 'ready'));
    expect(screen.getByTestId('release.approve.give')).toBeVisible();
    expect(screen.queryByTestId('release.approve.other_key')).toBeNull();
    fireEvent.click(screen.getByTestId('release.approve.keys.toggle'));
    expect(await screen.findByTestId('release.keys.further')).toBeVisible();
    // a further key is read without closing the key area, so what its registration said stays readable
    const reads = () => made.t.client.of('GET /v1/me/approval-passkeys').length;
    const before = reads();
    vi.mocked(enrollApprovalKey).mockResolvedValueOnce(undefined as never);
    fireEvent.click(screen.getByTestId('release.keys.further'));
    fireEvent.click(screen.getByTestId('release.keys.create'));
    await waitFor(() => expect(reads()).toBeGreaterThanOrEqual(before + 2));
    await waitFor(() => expect(screen.getByTestId('release.keys')).toHaveAttribute('data-step', 'done'));
    expect(flow()).toHaveAttribute('data-view', 'ready');
    expect(screen.getByTestId('release.keys.notice')).toHaveTextContent('An operator allowlists it on the target');
  });

  it('says every refusal of an approval in words', async () => {
    const made = await setup();
    await made.propose();
    inApp(made.t, made.auth.credentials, null);
    await waitFor(() => expect(flow()).toHaveAttribute('data-view', 'ready'));
    const notice = () => screen.getByTestId('release.approve.notice');
    made.auth.state.refuse = 'NotAllowedError';
    fireEvent.click(screen.getByTestId('release.approve.give'));
    await waitFor(() => expect(notice()).toHaveAttribute('data-kind', 'cancelled'));
    expect(notice()).toHaveTextContent('nothing was approved');
    const refusals: [HubError, string][] = [
      [new HubError('conflict', 409, { reason: 'stale_head' }), 'Staging has a new head'],
      [new HubError('forbidden', 403, { reason: 'no_grant' }), 'no live release grant'],
      [new HubError('forbidden', 403, { reason: 'key_not_allowlisted' }), 'does not allowlist it'],
      [new HubError('conflict', 409, { reason: 'target_untrusted' }), 'not the production target'],
      [new HubError('conflict', 409, { reason: 'brand_new' }), 'reason brand_new'],
      [new HubError('signature_invalid', 400), 'The approval was not stored.'],
    ];
    for (const [error, words] of refusals) {
      made.hub.approve = () => {
        throw error;
      };
      fireEvent.click(screen.getByTestId('release.approve.give'));
      await waitFor(() => expect(notice()).toHaveAttribute('data-code', error.code));
      expect(notice()).toHaveTextContent(words);
    }
    // the authenticator answered with another credential: nothing is sent
    made.auth.state.wrongId = true;
    fireEvent.click(screen.getByTestId('release.approve.give'));
    await waitFor(() => expect(notice()).toHaveAttribute('data-code', 'credential_invalid'));
    expect(screen.queryByTestId('release.approve.resend')).toBeNull();
  });
});

describe('a lost reply', () => {
  async function lostReply() {
    const made = await setup();
    await made.propose();
    const requestId = await requestIdOf(releaseText());
    const first = await fingerprint(skKeyBlob(b64uDecode(made.keys[0]!.point), RP));
    made.hub.approve = () => answer(requestId, [{ fingerprint: first, person_id: made.t.me.id }], 'ordered');
    inApp(made.t, made.auth.credentials, null);
    await waitFor(() => expect(flow()).toHaveAttribute('data-view', 'ready'));
    return { ...made, requestId, first };
  }

  it('keeps the approval after a lost reply of the mailbox and sends the identical entry again', async () => {
    const made = await lostReply();
    const route = `POST /v1/deploy-targets/${made.target.id}/signatures`;
    const store = made.t.client.routes.get(route)!;
    made.t.client.on(route, (body, target) => {
      store(body, target);
      throw new HubError('unavailable', 503);
    });
    fireEvent.click(screen.getByTestId('release.approve.give'));
    await waitFor(() => expect(screen.getByTestId('release.approve.notice')).toHaveAttribute('data-kind', 'unclear'));
    // the hub's own state is shown: not counted yet
    expect(screen.getByTestId('release.approve.count')).toHaveAttribute('data-count', '0');
    expect(screen.queryByTestId('release.approve.give')).toBeNull();
    made.t.client.on(route, store);
    fireEvent.click(screen.getByTestId('release.approve.resend'));
    await waitFor(() => expect(screen.getByTestId('release.approve.count')).toHaveAttribute('data-count', '1'));
    expect(screen.getByTestId('release.approve.notice')).toHaveAttribute('data-kind', 'done');
    const sent = made.t.client.of(route).map((call) => JSON.stringify(call.body));
    expect(sent).toHaveLength(2);
    expect(sent[1]).toBe(sent[0]);
    expect(made.auth.state.gestures).toBe(1);
    expect(made.t.client.of(`POST /v1/workgroups/${made.t.wg}/release-approvals`)).toHaveLength(1);
  });

  it('shows the hub state after a lost reply of the hub and sends nothing again once it counted', async () => {
    const made = await lostReply();
    made.hub.approve = (body) => {
      // the hub counts it, the reply is lost
      made.hub.approvals.splice(
        0,
        Infinity,
        answer(made.requestId, [{ fingerprint: made.first, person_id: made.t.me.id }], 'ordered'),
      );
      void body;
      throw new HubError('unavailable', 504);
    };
    fireEvent.click(screen.getByTestId('release.approve.give'));
    await waitFor(() => expect(screen.getByTestId('release.approve.notice')).toHaveAttribute('data-kind', 'done'));
    expect(screen.getByTestId('release.approve.count')).toHaveAttribute('data-count', '1');
    expect(screen.queryByTestId('release.approve.resend')).toBeNull();
    expect(made.t.client.of(`POST /v1/deploy-targets/${made.target.id}/signatures`)).toHaveLength(1);
    expect(made.auth.state.gestures).toBe(1);
  });

  it('keeps the approval while the hub state cannot be read either, and resends only the hub call', async () => {
    const made = await lostReply();
    const answerOf = made.hub.approve;
    made.hub.approve = () => {
      throw new Error('network');
    };
    made.t.client.on(`GET /v1/workgroups/${made.t.wg}/release-approvals`, () => {
      throw new HubError('unavailable', 503);
    });
    fireEvent.click(screen.getByTestId('release.approve.give'));
    await waitFor(() => expect(screen.getByTestId('release.approve.resend')).toBeVisible());
    expect(screen.getByTestId('release.approve.notice')).toHaveTextContent('send it again');
    made.hub.approve = answerOf;
    fireEvent.click(screen.getByTestId('release.approve.resend'));
    await waitFor(() => expect(screen.getByTestId('release.approve.count')).toHaveAttribute('data-count', '1'));
    expect(made.t.client.of(`POST /v1/deploy-targets/${made.target.id}/signatures`)).toHaveLength(1);
    const bodies = made.t.client
      .of(`POST /v1/workgroups/${made.t.wg}/release-approvals`)
      .map((call) => JSON.stringify(call.body));
    expect(bodies).toHaveLength(2);
    expect(bodies[1]).toBe(bodies[0]);
    expect(made.auth.state.gestures).toBe(1);
  });

  it('drops a kept approval the hub refuses when it is sent again', async () => {
    const made = await lostReply();
    made.hub.approve = () => {
      throw new HubError('unavailable', 503);
    };
    fireEvent.click(screen.getByTestId('release.approve.give'));
    await waitFor(() => expect(screen.getByTestId('release.approve.resend')).toBeVisible());
    made.hub.approve = () => {
      throw new HubError('conflict', 409, { reason: 'stale_head' });
    };
    fireEvent.click(screen.getByTestId('release.approve.resend'));
    await waitFor(() =>
      expect(screen.getByTestId('release.approve.notice')).toHaveAttribute('data-reason', 'stale_head'),
    );
    expect(screen.queryByTestId('release.approve.resend')).toBeNull();
    expect(screen.getByTestId('release.approve.give')).toBeVisible();
  });

  it('keeps the approval the hub found undelivered, says why, and posts the same entry again before it', async () => {
    const made = await lostReply();
    const answerOf = made.hub.approve;
    made.hub.approve = () => {
      throw new HubError('conflict', 409, { reason: 'signature_undelivered' });
    };
    fireEvent.click(screen.getByTestId('release.approve.give'));
    await waitFor(() =>
      expect(screen.getByTestId('release.approve.notice')).toHaveAttribute('data-reason', 'signature_undelivered'),
    );
    expect(screen.getByTestId('release.approve.notice')).toHaveTextContent(
      "Approval not counted. The signature is missing from the deployment service's mailbox.",
    );
    expect(screen.getByTestId('release.approve.count')).toHaveAttribute('data-count', '0');
    expect(screen.queryByTestId('release.approve.give')).toBeNull();
    made.hub.approve = answerOf;
    fireEvent.click(screen.getByTestId('release.approve.resend'));
    await waitFor(() => expect(screen.getByTestId('release.approve.count')).toHaveAttribute('data-count', '1'));
    expect(screen.getByTestId('release.approve.notice')).toHaveAttribute('data-kind', 'done');
    const entries = made.t.client
      .of(`POST /v1/deploy-targets/${made.target.id}/signatures`)
      .map((call) => JSON.stringify(call.body));
    expect(entries).toHaveLength(2);
    expect(entries[1]).toBe(entries[0]);
    const bodies = made.t.client
      .of(`POST /v1/workgroups/${made.t.wg}/release-approvals`)
      .map((call) => JSON.stringify(call.body));
    expect(bodies).toHaveLength(2);
    expect(bodies[1]).toBe(bodies[0]);
    expect(made.auth.state.gestures).toBe(1);
  });

  it.each([
    ['trust_unavailable', 'send it again later'],
    ['facts_missing', 'send it again in a moment'],
    ['frozen', 'send it again once they are unfrozen'],
  ])(
    'keeps the approval after %s, which clears up by itself, and sends the same bytes again',
    async (reason, words) => {
      const made = await lostReply();
      const answerOf = made.hub.approve;
      made.hub.approve = () => {
        throw new HubError('conflict', 409, { reason });
      };
      fireEvent.click(screen.getByTestId('release.approve.give'));
      await waitFor(() => expect(screen.getByTestId('release.approve.notice')).toHaveAttribute('data-reason', reason));
      expect(screen.getByTestId('release.approve.notice')).toHaveTextContent(words);
      expect(screen.getByTestId('release.approve.notice')).toHaveTextContent('no new confirmation with your key');
      // no new gesture is offered: only "Send again" with the kept approval
      expect(screen.queryByTestId('release.approve.give')).toBeNull();
      made.hub.approve = answerOf;
      fireEvent.click(screen.getByTestId('release.approve.resend'));
      await waitFor(() => expect(screen.getByTestId('release.approve.count')).toHaveAttribute('data-count', '1'));
      // the mailbox took the entry once; the hub got the identical approval twice
      expect(made.t.client.of(`POST /v1/deploy-targets/${made.target.id}/signatures`)).toHaveLength(1);
      const bodies = made.t.client
        .of(`POST /v1/workgroups/${made.t.wg}/release-approvals`)
        .map((call) => JSON.stringify(call.body));
      expect(bodies).toHaveLength(2);
      expect(bodies[1]).toBe(bodies[0]);
      expect(made.auth.state.gestures).toBe(1);
    },
  );

  it('offers no "Send again" for a kept approval once the page sees the request expired', async () => {
    const made = await lostReply();
    made.hub.approve = () => {
      throw new HubError('conflict', 409, { reason: 'trust_unavailable' });
    };
    fireEvent.click(screen.getByTestId('release.approve.give'));
    await waitFor(() => expect(screen.getByTestId('release.approve.resend')).toBeVisible());
    // the request's not-after passes; read again: the approval is withheld, the kept one is not sent
    made.t.clock.now = Date.UTC(2026, 11, 20, 10);
    fireEvent.click(screen.getByTestId('release.approve.reload'));
    await waitFor(() =>
      expect(screen.getByTestId('release.approve.withheld')).toHaveAttribute('data-reason', 'expired'),
    );
    expect(screen.queryByTestId('release.approve.resend')).toBeNull();
    expect(screen.queryByTestId('release.approve.give')).toBeNull();
    expect(made.t.client.of(`POST /v1/workgroups/${made.t.wg}/release-approvals`)).toHaveLength(1);
  });
});

describe('an open request with its approval but no order', () => {
  it('claims no merge, invites no further signature and says a fresh proposal is needed', async () => {
    const made = await setup();
    await made.propose();
    const requestId = await requestIdOf(releaseText());
    // a withdrawn key allowlisted again: the hub counts the stored approval, but it orders only with a new approval
    made.hub.approvals.push(answer(requestId, [{ fingerprint: `SHA256:${'C'.repeat(43)}`, person_id: made.t.me.id }]));
    inApp(made.t, made.auth.credentials, null);
    await waitFor(() => expect(screen.getByTestId('release.approve.count')).toHaveAttribute('data-count', '1'));
    expect(screen.getByTestId('release.approve.count')).toHaveAttribute('data-state', 'open');
    expect(screen.getByTestId('release.approve.state')).toHaveTextContent(
      'The approval is given, but this request was not ordered. The device must propose the release again.',
    );
    expect(screen.getByTestId('release.approve.flow')).not.toHaveTextContent('merges this pull request');
    expect(screen.queryByTestId('release.approve.merge')).toBeNull();
    expect(screen.queryByTestId('release.approve.give')).toBeNull();
    expect(screen.queryByTestId('release.approve.resend')).toBeNull();
    expect(made.t.client.of(`POST /v1/workgroups/${made.t.wg}/release-approvals`)).toHaveLength(0);
  });
});

describe('a reason of the hub that is no refusal', () => {
  it('says that an approval whose key was retired no longer counts', async () => {
    const made = await setup();
    await made.propose();
    const requestId = await requestIdOf(releaseText());
    made.hub.approvals.push({
      ...answer(requestId, [{ fingerprint: `SHA256:${'C'.repeat(43)}`, person_id: made.t.me.id }]),
      count: 0,
      reason: 'key_retired',
    });
    inApp(made.t, made.auth.credentials, null);
    await waitFor(() =>
      expect(screen.getByTestId('release.approve.reason')).toHaveAttribute('data-reason', 'key_retired'),
    );
    expect(screen.getByTestId('release.approve.reason')).toHaveTextContent(
      'This approval no longer counts: its approval key was retired.',
    );
    expect(screen.getByTestId('release.approve.reason')).not.toHaveTextContent('refused');
    expect(screen.queryByTestId('release.approve.notice')).toBeNull();
    expect(screen.getByTestId('release.approve.count')).toHaveAttribute('data-state', 'open');
    expect(screen.getByTestId('release.approve.count')).toHaveAttribute('data-count', '0');
  });
});

describe('what the action offers instead', () => {
  it('shows the key step inline without a key, then the request', async () => {
    const made = await setup({ keys: 1 });
    await made.propose();
    // the action's own read finds no key, the key step's read finds one (it was just registered)
    let reads = 0;
    made.t.client.on('GET /v1/me/approval-passkeys', () => {
      reads += 1;
      return made.keyList(reads === 1 ? [] : made.keys);
    });
    inApp(made.t, made.auth.credentials, null);
    await waitFor(() => expect(flow()).toHaveAttribute('data-view', 'ready'));
    expect(reads).toBeGreaterThanOrEqual(3);
  });

  it('keeps the key step while no key is registered', async () => {
    const made = await setup({ keys: 0 });
    inApp(made.t, made.auth.credentials, null);
    await waitFor(() => expect(screen.getByTestId('release.keys')).toHaveAttribute('data-step', 'only'));
    expect(flow()).toHaveAttribute('data-view', 'keys');
    expect(screen.queryByTestId('release.approve.reload')).toBeNull();
  });

  it('says a missing target, a missing proposal, a cut mailbox and a refused proposal', async () => {
    const made = await setup();
    made.hub.rows.splice(0);
    inApp(made.t, made.auth.credentials, null);
    await waitFor(() =>
      expect(screen.getByTestId('release.approve.no_target')).toHaveTextContent('agent-core/agent-hub'),
    );
    cleanup();
    const fresh = await setup();
    inApp(fresh.t, fresh.auth.credentials, null);
    await waitFor(() => expect(screen.getByTestId('release.approve.none')).toHaveAttribute('data-cut', 'false'));
    expect(screen.getByTestId('release.approve.none')).toHaveTextContent('has not proposed a release');
    // the target proposes after "Read again"
    await fresh.propose(releaseText(2274, { pull: '02274' }));
    fireEvent.click(screen.getByTestId('release.approve.reload'));
    await waitFor(() => expect(screen.getByTestId('release.approve.refused')).toHaveAttribute('data-reason', 'pull'));
    cleanup();
    let seq = 0;
    fresh.t.client.on(`GET /v1/deploy-targets/${fresh.target.id}/entries`, () => {
      seq += 1;
      return {
        entries: [{ entry: { header: { kind: 'status' } }, received: '2026-12-19T09:00:05.000Z', seq }],
        more: true,
        next: seq,
      };
    });
    inApp(fresh.t, fresh.auth.credentials, null);
    await waitFor(() => expect(screen.getByTestId('release.approve.none')).toHaveAttribute('data-cut', 'true'));
  });

  it('says a failed read and reads again', async () => {
    const made = await setup();
    await made.propose();
    made.t.client.on(`GET /v1/workgroups/${made.t.wg}/release-approvals`, () => {
      throw new HubError('unavailable', 503);
    });
    inApp(made.t, made.auth.credentials, null);
    await waitFor(() =>
      expect(screen.getByTestId('release.approve.failed')).toHaveAttribute('data-code', 'unavailable'),
    );
    made.t.client.on(`GET /v1/workgroups/${made.t.wg}/release-approvals`, () => ({ requests: [], target: null }));
    fireEvent.click(screen.getByTestId('release.approve.retry'));
    await waitFor(() => expect(flow()).toHaveAttribute('data-view', 'ready'));
  });

  it('drops an answer that comes after the action was left', async () => {
    const made = await setup();
    let release: ((value: unknown) => void) | null = null;
    made.t.client.on('GET /v1/me/approval-passkeys', () => new Promise((resolve) => (release = resolve)));
    const view = inApp(made.t, made.auth.credentials, null);
    await waitFor(() => expect(release).not.toBeNull());
    view.unmount();
    await act(async () => release!(made.keyList()));
    let fail: ((reason: unknown) => void) | null = null;
    made.t.client.on('GET /v1/me/approval-passkeys', () => new Promise((_resolve, reject) => (fail = reject)));
    const again = inApp(made.t, made.auth.credentials, null);
    await waitFor(() => expect(fail).not.toBeNull());
    again.unmount();
    await act(async () => fail!(new HubError('unavailable', 503)));
  });
});

describe('where the action shows', () => {
  it('shows nothing without the switch, for another repository, without a grant or a release pull request', async () => {
    const made = await setup();
    const absent = async () => {
      await act(async () => new Promise((resolve) => setTimeout(resolve, 20)));
      expect(screen.queryByTestId('release.approve')).toBeNull();
      cleanup();
    };
    setConfig(made.t.store, { features: {} } as unknown as PlatformConfig);
    inApp(made.t, made.auth.credentials, null);
    await absent();
    setConfig(made.t.store, { features: { merge_requests: true } } as unknown as PlatformConfig);
    const app = appStandIn({
      store: made.t.store,
      tasks: made.t.context,
      client: made.t.client,
      userId: made.t.me.id,
      config: {},
    });
    render(
      <AppEnvProvider value={{ app, credentials: made.auth.credentials, origin: ORIGIN }}>
        <I18nProvider value={createI18n('en')}>
          <ReleaseSections
            pull={{ repo: 'DFXswiss/app', number: 2274 }}
            hits={[{ org: made.t.org, link: { wg: made.t.wg } }] as never}
          />
        </I18nProvider>
      </AppEnvProvider>,
    );
    await absent();
    for (const change of [{ head: 'develop' }, { base: 'develop' }]) {
      made.pull(change);
      inApp(made.t, made.auth.credentials, null);
      await absent();
    }
    made.t.client.on(`GET /v1/orgs/${made.t.org}/pulls/DFXswiss/agent/2274`, () => {
      throw new HubError('not_found', 404);
    });
    inApp(made.t, made.auth.credentials, null);
    await absent();
    made.pull();
    made.t.client.on(`GET /v1/workgroups/${made.t.wg}/merge-grants`, () => ({
      grants: [],
      cut: false,
      can_manage: false,
    }));
    inApp(made.t, made.auth.credentials, null);
    await absent();
  });

  it('shows one action per workgroup and drops a pull request read after the action was left', async () => {
    const made = await setup();
    const hit = { org: made.t.org, link: { wg: made.t.wg } };
    inApp(made.t, made.auth.credentials, null, [hit, { ...hit }]);
    await waitFor(() => expect(screen.getAllByTestId('release.approve')).toHaveLength(1));
    cleanup();
    let release: ((value: unknown) => void) | null = null;
    made.t.client.on(
      `GET /v1/orgs/${made.t.org}/pulls/DFXswiss/agent/2274`,
      () => new Promise((resolve) => (release = resolve)),
    );
    const view = inApp(made.t, made.auth.credentials, null);
    await waitFor(() => expect(release).not.toBeNull());
    view.unmount();
    await act(async () => release!(null));
    let fail: ((reason: unknown) => void) | null = null;
    made.t.client.on(
      `GET /v1/orgs/${made.t.org}/pulls/DFXswiss/agent/2274`,
      () => new Promise((_r, reject) => (fail = reject)),
    );
    const again = inApp(made.t, made.auth.credentials, null);
    await waitFor(() => expect(fail).not.toBeNull());
    again.unmount();
    await act(async () => fail!(new HubError('unavailable', 503)));
  });
});
