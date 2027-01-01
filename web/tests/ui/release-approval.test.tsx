// The one release action in jsdom (ADR-1821 on ADR-849's mailbox) against the simulated routes. The release section on
// the release pull request's page (`ui/release/ReleaseSection.tsx`, `inApp`): shown only for an open `staging` -> `main`
// pull request of DFXswiss/agent to a person with a live release grant while the hub serves merge requests; the key step
// inline without a usable key; the first ten entries of every list, and nothing to sign or confirm. The page the
// release is approved on (`ui/release/ReleaseSign.tsx`, `onPage`): the device's proposal with every line; one gesture,
// and the approval is the merge order; every open check on a step of its own before one releases in spite of them; every
// reason no approval is offered or stored, in words.
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import type { ReactNode } from 'react';
import { createMemoryRouter, RouterProvider } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { PlatformConfig } from '../../src/core/config/check';
import { prepareTarget, sealTarget, storeTarget } from '../../src/core/deploy/targets';
import { fingerprint, skKeyBlob } from '../../src/core/deploy/sshsig';
import { b64uDecode, b64uEncode } from '../../src/core/encoding/b64u';
import { createI18n } from '../../src/core/i18n';
import { enrollApprovalKey } from '../../src/core/release/approvalKeys';
import type { GrantPlace } from '../../src/core/release/reviews';
import { HubError } from '../../src/core/net/signedFetch';
import { chooseApprovalKey } from '../../src/core/store/slices/approvalKey';
import { PROOF_MS } from '../../src/core/personacts/acts';
import { setConfig } from '../../src/core/store/slices/config';
import { setLog } from '../../src/core/store/slices/orgs';
import { I18nProvider } from '../../src/ui/i18n';
import { FOLLOW_MS, RIGHT_MS } from '../../src/ui/release/useReleaseFlow';
import { ReleaseSections } from '../../src/ui/release/ReleaseSection';
import { routes as pullRoutes } from '../../src/ui/screens/github-pull/routes';
import { SETTINGS_PAGES } from '../../src/ui/settings/pages';
import { AppEnvProvider } from '../../src/ui/shell/context';
import { limited, releaseOverview, TargetsHub } from '../core/deploy/targets-hub';
import { approvalAuthenticator, device, NOW, proposal, releaseText, requestIdOf } from '../core/deploy/world';
import { actor, T0 } from '../core/log/world';
import { keysAnswer } from '../core/release/key-pages';
import { connectAccount, withExecutor, withProof } from '../core/personacts/acts-hub';
import { sessionRow, taskRow, taskWorld, type TaskWorld } from '../core/tasks/world';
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

/** `keys`: how many keys the person has (2); the first `signIn` of them (none) are passkeys they sign in with, the
 *  others dedicated keys. */
async function setup(options: { keys?: number; signIn?: number; unusable?: number } = {}) {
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
  const keys: { id: string; point: string; signsIn: boolean }[] = [];
  for (let index = 0; index < (options.keys ?? 2); index += 1)
    keys.push({ ...(await auth.add(new Uint8Array([index + 1, 7]))), signsIn: index < (options.signIn ?? 0) });
  const keyList = (list = keys, target = '') => {
    const listed = (signsIn: boolean) =>
      list
        .filter((key) => key.signsIn === signsIn)
        .map((key) => ({ credential_id: key.id, public_key: key.point, created_at: '2026-12-19T08:00:00.000Z' }));
    const held = { rpId: RP, signIn: listed(true), dedicated: listed(false), unusable: options.unusable ?? 0 };
    return keysAnswer(held, target);
  };
  t.client.on('GET /v1/me/approval-passkeys', (_body, target) => keyList(keys, target));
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

type Made = Awaited<ReturnType<typeof setup>>;
const SIGN = `/github/DFXswiss/agent/pull/${PULL.number}/release-sign`;

/** The release section (`children` below it) with the list pages of the pull request behind its links; or `at` one. */
function inApp(
  t: TaskWorld,
  credentials: unknown,
  children: ReactNode,
  granted: readonly GrantPlace[] = [{ org: t.org, wg: t.wg }],
  at = '/',
  own: readonly GrantPlace[] = [],
) {
  const app = appStandIn({ store: t.store, tasks: t.context, client: t.client, userId: t.me.id, config: {} });
  const section = (
    <>
      <ReleaseSections pull={PULL} granted={{ places: granted, total: granted.length }} own={own} />
      {children}
    </>
  );
  const router = createMemoryRouter([{ path: '/', element: section }, ...pullRoutes], { initialEntries: [at] });
  return render(
    <AppEnvProvider value={{ app, credentials: credentials as never, origin: ORIGIN }}>
      <I18nProvider value={createI18n('en')}>
        <RouterProvider router={router} />
      </I18nProvider>
    </AppEnvProvider>,
  );
}

/** The page the release is approved on, or one of its steps. */
const onPage = (made: Pick<Made, 't' | 'auth'>, step = '') =>
  inApp(made.t, made.auth.credentials, null, undefined, `${SIGN}/${made.t.org}/${made.t.wg}${step && `?step=${step}`}`);

/** Confirms more than ten open checks on their step, as a person does: there by the button, back by the confirmation. */
async function confirmChecks() {
  fireEvent.click(await screen.findByTestId('release.exception.open'));
  fireEvent.click(await screen.findByTestId('release.exception.confirm'));
  await screen.findByTestId('release.exception');
}

const flow = () => screen.getByTestId('release.approve.flow');
/** The key the button asks for, as the page names it: its kind and its fingerprint. */
const named = () => screen.getByTestId('release.approve.key');
const nameOf = async (key: { readonly point: string; readonly signsIn: boolean }) =>
  `${key.signsIn ? 'Sign-in passkey' : 'Only for approvals'} ${await fingerprint(skKeyBlob(b64uDecode(key.point), RP))}`;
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
    onPage(made);
    await waitFor(() => expect(flow()).toHaveAttribute('data-view', 'ready'));
    expect(screen.getByTestId('release.approve.warning')).toHaveTextContent(
      'your approval merges this pull request into main',
    );
    expect(screen.getAllByTestId('release.approve.line')).toHaveLength(13);
    expect(screen.getByTestId('release.approve.text')).toHaveAttribute('data-request', requestId);
    const head = screen.getAllByTestId('release.approve.line').find((line) => line.dataset.field === 'head');
    expect(head).toHaveTextContent('2'.repeat(40));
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
    // every approval of the request on a step of its own, and the way back
    cleanup();
    onPage(made, 'approvals');
    expect(await screen.findAllByTestId('release.approve.approval')).toHaveLength(1);
    fireEvent.click(screen.getByTestId('release.sign.approvals.back'));
    expect(await screen.findAllByTestId('release.approve.line')).toHaveLength(13);
  });

  it('is an overview on the pull request: ten lines, the way to all of them, and nothing to sign', async () => {
    const made = await setup();
    await made.propose();
    const requestId = await requestIdOf(releaseText());
    inApp(made.t, made.auth.credentials, null);
    await waitFor(() => expect(flow()).toHaveAttribute('data-view', 'ready'));
    expect(screen.getByTestId('release.approve.warning')).toHaveTextContent('merges this pull request into main');
    expect(screen.getAllByTestId('release.approve.line')).toHaveLength(10);
    const page = `${SIGN}/${made.t.org}/${made.t.wg}`;
    expect(screen.getByTestId('release.approve.first.show-all')).toHaveAttribute('data-total', '13');
    expect(screen.getByTestId('release.approve.first.show-all')).toHaveAttribute('href', page);
    expect(screen.queryByTestId('release.approve.give')).toBeNull();
    // the one way to the approval: every line stands above nothing else, and the button is there
    fireEvent.click(await screen.findByTestId('release.approve.open'));
    expect(await screen.findAllByTestId('release.approve.line')).toHaveLength(13);
    expect(screen.getByTestId('release.sign.back')).toHaveAttribute('href', '/github/DFXswiss/agent/pull/2274');
    expect(await screen.findByTestId('release.approve.give')).toBeEnabled();
    expect(made.auth.state.gestures).toBe(0);
    // the first ten approvals of a request, and the link to every one
    cleanup();
    const given = Array.from({ length: 11 }, (_item, index) => ({
      fingerprint: `SHA256:${String.fromCharCode(65 + index).repeat(43)}`,
      person_id: made.t.me.id,
    }));
    made.hub.approvals.push(answer(requestId, given, 'ordered'));
    inApp(made.t, made.auth.credentials, null);
    expect(await screen.findAllByTestId('release.approve.approval')).toHaveLength(10);
    const all = screen.getByTestId('release.approve.given.show-all');
    expect(all).toHaveAttribute('data-total', '11');
    fireEvent.click(all);
    expect(await screen.findAllByTestId('release.approve.approval')).toHaveLength(11);
    expect(screen.queryByTestId('release.approve.open')).toBeNull();
  });

  it('says on its page that nobody without the grant approves, and reads nothing for a wrong address', async () => {
    const made = await setup();
    await made.propose();
    made.t.client.on(`GET /v1/workgroups/${made.t.wg}/merge-grants`, () => ({
      grants: [],
      cut: false,
      can_manage: false,
    }));
    onPage(made);
    await waitFor(() => expect(screen.getByTestId('release.sign.empty')).toHaveAttribute('data-status', 'ready'));
    expect(screen.getByTestId('release.sign.empty')).toHaveTextContent('live release grant');
    cleanup();
    setConfig(made.t.store, { features: {} } as unknown as PlatformConfig);
    onPage(made);
    expect(await screen.findByTestId('release.sign.off')).toBeVisible();
    cleanup();
    inApp(made.t, made.auth.credentials, null, undefined, `${SIGN}/x/${made.t.wg}`);
    expect(await screen.findByTestId('release.sign.invalid')).toBeVisible();
    expect(made.t.client.of('GET /v1/me/approval-passkeys')).toHaveLength(0);
  });

  it('says a failed read of the grant with its code, never as a missing grant, and reads again', async () => {
    const made = await setup();
    await made.propose();
    const grants = `GET /v1/workgroups/${made.t.wg}/merge-grants`;
    let calls = 0;
    const answer = made.t.client.routes.get(grants)!;
    made.t.client.on(grants, (...given) => {
      calls += 1;
      if (calls === 1) throw new HubError('unavailable', 503);
      return answer(...given);
    });
    onPage(made);
    const failed = await screen.findByTestId('release.sign.failed');
    expect(failed).toHaveAttribute('data-code', 'unavailable');
    expect(failed).not.toHaveTextContent('live release grant');
    expect(screen.queryByTestId('release.sign.empty')).toBeNull();
    fireEvent.click(screen.getByTestId('release.sign.retry'));
    expect((await screen.findAllByTestId('release.approve.line')).length).toBeGreaterThan(0);
    expect(calls).toBe(2);
  });

  it('says a failed read of the pull request with its code, never as a missing grant, and reads again', async () => {
    const made = await setup();
    await made.propose();
    made.t.client.on(`GET /v1/orgs/${made.t.org}/pulls/DFXswiss/agent/2274`, () => {
      throw new HubError('rate_limited', 429);
    });
    onPage(made);
    const failed = await screen.findByTestId('release.sign.failed');
    expect(failed).toHaveAttribute('data-code', 'rate_limited');
    expect(failed).not.toHaveTextContent('live release grant');
    made.pull();
    fireEvent.click(screen.getByTestId('release.sign.retry'));
    expect((await screen.findAllByTestId('release.approve.line')).length).toBeGreaterThan(0);
    expect(screen.queryByTestId('release.sign.failed')).toBeNull();
  });

  it('leads a person without a key back to the key step, and says a failed read', async () => {
    const made = await setup({ keys: 0 });
    onPage(made);
    expect(await screen.findByTestId('release.sign.keys')).toHaveAttribute('href', '/github/DFXswiss/agent/pull/2274');
    expect(screen.getByTestId('release.locked')).toHaveAttribute('data-reason', 'keys');
    expect(screen.getByTestId('release.sign.empty')).toHaveTextContent('no release request');
    made.t.client.on('GET /v1/me/approval-passkeys', () => {
      throw new HubError('unavailable', 503);
    });
    fireEvent.click(screen.getByTestId('release.approve.reload'));
    expect(await screen.findByTestId('release.sign.failed')).toHaveAttribute('data-code', 'unavailable');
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
    onPage(made);
    await waitFor(() => expect(flow()).toHaveAttribute('data-view', 'ready'));
    expect(screen.queryByTestId('release.approve.github')).toBeNull();
    fireEvent.click(screen.getByTestId('release.approve.give'));
    const github = () => screen.getByTestId('release.approve.github');
    await waitFor(() => expect(github()).toHaveAttribute('data-state', 'waiting'));
    expect((bodies[0]!.review as { header: unknown }).header).toMatchObject({
      kind: 'github.release_review',
      device: giver.id,
    });
    // the central executor gave it, with the time
    const at = '2026-12-19T10:01:00.000Z';
    made.hub.approvals.push(ordered({ state: 'given', reason: null, at }));
    fireEvent.click(screen.getByTestId('release.approve.reload'));
    await waitFor(() => expect(github()).toHaveAttribute('data-state', 'given'));
    expect(screen.getByTestId('release.approve.github.at')).toBeVisible();
    // refused: one sentence says why, and nothing sends the person to an account of their own
    made.hub.approvals[0] = ordered({ state: 'refused', reason: 'review_not_connected', at });
    fireEvent.click(screen.getByTestId('release.approve.reload'));
    await waitFor(() => expect(github()).toHaveAttribute('data-state', 'refused'));
    expect(screen.getByTestId('release.approve.github.reason')).toHaveTextContent("organization's GitHub App");
    expect(github()).not.toHaveTextContent('your own');
    // no central executor took it
    made.hub.approvals[0] = ordered(null);
    fireEvent.click(screen.getByTestId('release.approve.reload'));
    await waitFor(() => expect(github()).toHaveAttribute('data-state', 'none'));
    expect(github().querySelector('a')).toBeNull();
  });

  it('approves without the GitHub approval when no central executor is there, and says what follows', async () => {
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
    onPage(made);
    await waitFor(() => expect(flow()).toHaveAttribute('data-view', 'ready'));
    fireEvent.click(screen.getByTestId('release.approve.give'));
    const github = () => screen.getByTestId('release.approve.github');
    await waitFor(() => expect(github()).toHaveAttribute('data-state', 'none'));
    expect(bodies).toHaveLength(1);
    expect(bodies[0]).not.toHaveProperty('review');
    expect(github()).toHaveTextContent('you approve again here');
    expect(github().querySelector('a')).toBeNull();
  });

  /** A release the first `approved` of the person's `keys` ordered whose merge request ended refused; `end` changes the
   *  hub's record of it. */
  async function refusedMerge(reason: string, approved = 2, keys = 2) {
    const made = await setup({ keys });
    await made.propose();
    const requestId = await requestIdOf(releaseText());
    const prints: { fingerprint: string; person_id: string }[] = [];
    for (const key of made.keys.slice(0, approved))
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
    onPage(made);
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
    expect(screen.getByTestId('release.approve.state')).toHaveTextContent('this request can be approved again');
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
    expect(screen.getByTestId('release.approve.notice')).toHaveTextContent('you approve again here');
    expect(screen.getByTestId('release.approve.count')).toHaveAttribute('data-count', '2');
    expect(screen.getByTestId('release.approve.state')).toHaveTextContent('the hub merges this pull request now');
    expect(again()).toBeNull();
    expect(made.auth.state.gestures).toBe(1);
  });

  it('leads from the pull request to the page where the same request is approved again', async () => {
    const made = await refusedMerge('review_not_connected');
    cleanup();
    inApp(made.t, made.auth.credentials, null);
    const open = await screen.findByTestId('release.approve.open');
    expect(open).toHaveTextContent('Check the release request and approve again');
    fireEvent.click(open);
    expect(await screen.findByTestId('release.approve.again')).toBeEnabled();
  });

  it('approves again after failed checks under the same locks, with the exception of this approval', async () => {
    const made = await refusedMerge('assessment_failed');
    expect(again()).toBeEnabled(); // the checks passed since
    const check = { name: 'platform / unit', state: 'failed' };
    const red = { checks: [{ ...check, run: 12 }], checks_state: 'red', open: [check.name], lock: 'checks_red' };
    made.hub.overview = () => releaseOverview({ ...red, exception: { reason: null, checks: [] } });
    fireEvent.click(screen.getByTestId('release.approve.reload'));
    await waitFor(() => expect(again()).toHaveTextContent('Release anyway (1 check open)'));
    const bodies: Record<string, unknown>[] = [];
    made.hub.approve = (body) => {
      bodies.push(body);
      return made.end('queued', null);
    };
    expect(screen.queryByTestId('release.locked')).toBeNull();
    fireEvent.click(again()!);
    await waitFor(() => expect(again()).toBeNull());
    await waitFor(() => expect(bodies.map((body) => body.exception)).toEqual([[check]]));
    expect(screen.queryByTestId('release.exception')).toBeNull();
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

  it('offers the key the person chose to approve again, before the one that approved already', async () => {
    const made = await refusedMerge('review_no_access', 1);
    expect(again()).toHaveAttribute('data-credential', made.keys[0]!.id);
    act(() => chooseApprovalKey(made.t.store, made.keys[1]!.id));
    await waitFor(() => expect(again()).toHaveAttribute('data-credential', made.keys[1]!.id));
  });

  it('names the key that approves again and offers another one, as for the first approval', async () => {
    const made = await refusedMerge('review_no_access', 1);
    const other = () => screen.queryByTestId('release.approve.other_key');
    // the key that approved already comes first; each click goes on to the next one, and round again
    for (const index of [0, 1, 0]) {
      expect(again()).toHaveAttribute('data-credential', made.keys[index]!.id);
      expect(named()).toHaveTextContent(await nameOf(made.keys[index]!));
      expect(again()).toHaveAccessibleDescription(await nameOf(made.keys[index]!));
      fireEvent.click(other()!);
    }
    expect(again()).toHaveAttribute('data-credential', made.keys[1]!.id);
    expect(made.auth.state.gestures).toBe(0);
    // a kept approval is sent again with its own key: no other one is offered beside it
    made.hub.approve = () => {
      throw new HubError('unavailable', 502);
    };
    fireEvent.click(again()!);
    await noticeKind('unclear');
    expect(other()).toBeNull();
    expect(screen.queryByTestId('release.approve.key')).toBeNull();
    // a person with one key is asked for it without a choice
    cleanup();
    await refusedMerge('review_no_access', 1, 1);
    expect(again()).toBeEnabled();
    expect(other()).toBeNull();
    expect(screen.queryByTestId('release.approve.key')).toBeNull();
    expect(again()).not.toHaveAttribute('aria-describedby');
  });

  it('offers nothing again for another refusal, a closed pull request or an expired request', async () => {
    const made = await refusedMerge('branch_protected');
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
    onPage(made);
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
    onPage(made);
    await waitFor(() => expect(screen.getByTestId('release.approve.count')).toHaveAttribute('data-state', 'void'));
    expect(screen.getByTestId('release.approve.count')).toHaveAttribute('data-count', '0');
    expect(screen.getByTestId('release.approve.count')).toHaveTextContent('Not approved yet');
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
    onPage(made);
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
    onPage(made);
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
    onPage(made);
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
    onPage(made);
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
    onPage(made);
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
    onPage(made);
    await waitFor(() =>
      expect(screen.getByTestId('release.approve.reason')).toHaveAttribute('data-reason', 'not_open'),
    );
    expect(screen.getByTestId('release.approve.count')).toHaveAttribute('data-state', 'void');
    expect(screen.getByTestId('release.approve.count')).toHaveAttribute('data-count', '0');
    expect(screen.getByTestId('release.approve.count')).toHaveTextContent('Not approved yet');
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
    onPage(made);
    await waitFor(() => expect(screen.getByTestId('release.approve.count')).toHaveAttribute('data-state', 'ordered'));
    expect(screen.queryByTestId('release.approve.reason')).toBeNull();
  });

  it('says a void request, an open one with its approval, and approvals that no longer count', async () => {
    const made = await setup();
    await made.propose();
    const requestId = await requestIdOf(releaseText());
    const other = '0193002d-0000-7000-8000-0000000000d1';
    made.hub.approvals.push(answer(requestId, [{ fingerprint: `SHA256:${'C'.repeat(43)}`, person_id: other }], 'void'));
    onPage(made);
    await waitFor(() => expect(screen.getByTestId('release.approve.count')).toHaveAttribute('data-state', 'void'));
    expect(screen.getByTestId('release.approve.state')).toHaveTextContent('This request is void');
    expect(screen.queryByTestId('release.approve.give')).toBeNull();
    cleanup();
    made.hub.approvals[0] = answer(requestId, [
      { fingerprint: `SHA256:${'C'.repeat(43)}`, person_id: other },
      { fingerprint: `SHA256:${'D'.repeat(43)}`, person_id: other },
    ]);
    onPage(made);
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
      onPage(made);
      await waitFor(() => expect(screen.getByTestId('release.approve.reason')).toHaveAttribute('data-reason', reason));
      expect(screen.getByTestId('release.approve.count')).toHaveTextContent('Not approved yet');
      expect(screen.getByTestId('release.approve.give')).toHaveTextContent('Approve with your passkey');
      expect(screen.getByTestId('release.approve.reason')).toHaveTextContent(words!);
    }
  });

  it('offers the next key after one the target does not allowlist, and the first again after both', async () => {
    const made = await setup();
    await made.propose();
    onPage(made);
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

  it('takes the approval with the one passkey the person signs in with: one button, one gesture, no other step', async () => {
    const made = await setup({ keys: 1, signIn: 1 });
    await made.propose();
    const given: unknown[] = [];
    made.hub.approve = (body) => {
      given.push(body.credential_id);
      throw new HubError('forbidden', 403, { reason: 'key_not_allowlisted' });
    };
    onPage(made);
    await waitFor(() => expect(flow()).toHaveAttribute('data-view', 'ready'));
    expect(screen.queryByTestId('release.keys')).toBeNull();
    expect(screen.queryByTestId('release.approve.other_key')).toBeNull();
    const give = () => screen.getByTestId('release.approve.give');
    expect(give()).toHaveTextContent('Approve with your passkey');
    fireEvent.click(give());
    const notice = () => screen.getByTestId('release.approve.notice');
    await waitFor(() => expect(notice()).toHaveTextContent('does not allowlist it'));
    expect(given).toEqual([made.keys[0]!.id]);
    expect(made.auth.state.gestures).toBe(1);
    // the gesture asks exactly this passkey with personal user verification, and for no secret of the sign-in (PRF)
    const asked = made.auth.state.lastGet!;
    expect(asked.allowCredentials).toHaveLength(1);
    expect(asked.userVerification).toBe('required');
    expect(asked.extensions).toBeUndefined();
    // the one key stays offered: an operator may allowlist it meanwhile
    await waitFor(() => expect(give()).toBeEnabled());
    expect(give()).toHaveAttribute('data-credential', made.keys[0]!.id);
  });

  it('goes on from sign-in passkeys the target does not allowlist to the dedicated key', async () => {
    const made = await setup({ keys: 3, signIn: 2 });
    await made.propose();
    onPage(made);
    await waitFor(() => expect(flow()).toHaveAttribute('data-view', 'ready'));
    made.hub.approve = () => {
      throw new HubError('forbidden', 403, { reason: 'key_not_allowlisted' });
    };
    const give = () => screen.getByTestId('release.approve.give');
    expect(named()).toHaveTextContent(await nameOf(made.keys[0]!));
    for (const next of [1, 2]) {
      fireEvent.click(give());
      await waitFor(() => expect(give()).toHaveAttribute('data-credential', made.keys[next]!.id));
      expect(named()).toHaveTextContent(await nameOf(made.keys[next]!));
      await waitFor(() => expect(give()).toBeEnabled());
    }
  });

  it('offers a passkey chosen beyond the first ten before the others, by its fingerprint, and approves with it', async () => {
    const made = await setup({ keys: 23, signIn: 23 });
    await made.propose();
    const chosen = made.keys[22]!.id;
    chooseApprovalKey(made.t.store, chosen);
    onPage(made);
    await waitFor(() => expect(flow()).toHaveAttribute('data-view', 'ready'));
    const reads = () => made.t.client.of('GET /v1/me/approval-passkeys').map((call) => call.target.split('?')[1]);
    expect(new Set(reads())).toEqual(new Set([`limit=10&first=${chosen}`]));
    const give = () => screen.getByTestId('release.approve.give');
    expect(give()).toHaveAttribute('data-credential', chosen);
    expect(named()).toHaveTextContent(await nameOf(made.keys[22]!));
    // without a choice the page reads the first ten again
    act(() => chooseApprovalKey(made.t.store, null));
    await waitFor(() => expect(give()).toHaveAttribute('data-credential', made.keys[0]!.id));
    expect(reads().at(-1)).toBe('limit=10');
    act(() => chooseApprovalKey(made.t.store, chosen));
    await waitFor(() => expect(give()).toHaveAttribute('data-credential', chosen));
    fireEvent.click(give());
    await waitFor(() => expect(made.auth.state.gestures).toBe(1));
    const [asked] = made.auth.state.lastGet!.allowCredentials!;
    expect(b64uEncode(new Uint8Array(asked!.id as ArrayBuffer))).toBe(chosen);
  });

  it('shows nothing and reads no key for a person without a release grant', async () => {
    const made = await setup({ keys: 1, signIn: 1 });
    await made.propose();
    const grants = `GET /v1/workgroups/${made.t.wg}/merge-grants`;
    made.t.client.on(grants, () => ({ grants: [], cut: false, can_manage: false }));
    inApp(made.t, made.auth.credentials, null);
    await waitFor(() => expect(made.t.client.of(grants)).not.toHaveLength(0));
    await act(async () => undefined);
    expect(screen.queryByTestId('release.approve.flow')).toBeNull();
    expect(made.t.client.of('GET /v1/me/approval-passkeys')).toHaveLength(0);
  });

  it('offers another key after a cancelled gesture, and names the key the button asks for', async () => {
    const made = await setup({ keys: 2, signIn: 1 });
    await made.propose();
    onPage(made);
    await waitFor(() => expect(flow()).toHaveAttribute('data-view', 'ready'));
    const give = () => screen.getByTestId('release.approve.give');
    expect(named()).toHaveTextContent(await nameOf(made.keys[0]!));
    // the first key is lost: its gesture is cancelled, nothing is refused by the hub
    made.auth.state.refuse = 'NotAllowedError';
    fireEvent.click(give());
    await waitFor(() => expect(screen.getByTestId('release.approve.notice')).toHaveAttribute('data-kind', 'cancelled'));
    await waitFor(() => expect(give()).toBeEnabled());
    expect(give()).toHaveAttribute('data-credential', made.keys[0]!.id);
    fireEvent.click(screen.getByTestId('release.approve.other_key'));
    expect(screen.queryByTestId('release.approve.notice')).toBeNull();
    expect(give()).toHaveAttribute('data-credential', made.keys[1]!.id);
    expect(named()).toHaveTextContent(await nameOf(made.keys[1]!));
    fireEvent.click(screen.getByTestId('release.approve.other_key'));
    expect(give()).toHaveAttribute('data-credential', made.keys[0]!.id);
  });

  it('names the last key left to approve with, and offers no other one', async () => {
    const made = await setup({ keys: 2, signIn: 1 });
    await made.propose();
    // the first key approved, but its approval counts no more: the hub asks for one of a key that has not approved
    const print = await fingerprint(skKeyBlob(b64uDecode(made.keys[0]!.point), RP));
    made.hub.approvals.push({
      ...answer(await requestIdOf(releaseText()), [{ fingerprint: print, person_id: made.t.me.id }]),
      count: 0,
      reason: 'key_not_allowlisted',
    });
    onPage(made);
    await waitFor(() => expect(flow()).toHaveAttribute('data-view', 'ready'));
    const give = screen.getByTestId('release.approve.give');
    expect(give).toHaveAttribute('data-credential', made.keys[1]!.id);
    expect(named()).toHaveTextContent(await nameOf(made.keys[1]!));
    expect(give).toHaveAccessibleDescription(await nameOf(made.keys[1]!));
    expect(screen.queryByTestId('release.approve.other_key')).toBeNull();
  });

  it('offers no other key to a person with one, and keeps the keys in reach', async () => {
    const made = await setup({ keys: 1 });
    await made.propose();
    onPage(made);
    await waitFor(() => expect(flow()).toHaveAttribute('data-view', 'ready'));
    expect(screen.getByTestId('release.approve.give')).toBeVisible();
    expect(screen.getByTestId('release.approve.give')).not.toHaveAttribute('aria-describedby');
    expect(screen.queryByTestId('release.approve.key')).toBeNull();
    expect(screen.queryByTestId('release.approve.other_key')).toBeNull();
    // the keys stand in the release section of the pull request
    cleanup();
    inApp(made.t, made.auth.credentials, null);
    fireEvent.click(await screen.findByTestId('release.approve.keys.toggle'));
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
    expect(screen.getByTestId('release.keys.notice')).toHaveTextContent('an operator has allowlisted it on the target');
  });

  it('says every refusal of an approval in words', async () => {
    const made = await setup();
    await made.propose();
    onPage(made);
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
    onPage(made);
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
    onPage(made);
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
    onPage(made);
    await waitFor(() =>
      expect(screen.getByTestId('release.approve.reason')).toHaveAttribute('data-reason', 'key_retired'),
    );
    expect(screen.getByTestId('release.approve.reason')).toHaveTextContent(
      'This approval no longer counts: its key was removed or retired.',
    );
    expect(screen.getByTestId('release.approve.reason')).not.toHaveTextContent('refused');
    expect(screen.queryByTestId('release.approve.notice')).toBeNull();
    expect(screen.getByTestId('release.approve.count')).toHaveAttribute('data-state', 'open');
    expect(screen.getByTestId('release.approve.count')).toHaveAttribute('data-count', '0');
  });
});

describe('an ordered request whose key counts no more', () => {
  const NOW_MERGING = 'Approved: the hub merges this pull request now.';
  const UNMERGED = 'Approved, but the hub ended the merge without merging this pull request.';
  const LAPSED = 'Approved, but the hub does not merge with this approval.';

  // never "the hub merges now" beside "this approval no longer counts": the hub refuses that merge request
  it.each([
    [null, null, LAPSED, 'key_retired'],
    ['queued', null, LAPSED, 'key_retired'],
    ['running', null, LAPSED, 'key_retired'],
    ['merged', null, 'Approved: the hub merged this pull request.', null],
    ['refused', 'release_unapproved', UNMERGED, 'release_unapproved'],
    ['failed', 'release_untrusted', UNMERGED, 'release_untrusted'],
    ['cancelled', null, UNMERGED, null],
  ])('stays approved and follows the merge request (%s)', async (state, why, sentence, shown) => {
    const made = await setup();
    await made.propose();
    const requestId = await requestIdOf(releaseText());
    const ended = state !== null && !['queued', 'running'].includes(state);
    const merge = state && {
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
      attempts: 1,
      ended_at: ended ? '2026-12-19T10:01:00.000Z' : null,
      state,
      reason: why,
      created_at: '2026-12-19T10:00:00.000Z',
      updated_at: '2026-12-19T10:01:00.000Z',
    };
    // as the hub answers it: the reason of a refused or failed merge request, else why the stored approval lapsed
    made.hub.approvals.push({
      ...answer(requestId, [{ fingerprint: `SHA256:${'C'.repeat(43)}`, person_id: made.t.me.id }], 'ordered', merge),
      count: 0,
      reason: why ?? 'key_retired',
    });
    onPage(made);
    await waitFor(() => expect(screen.getByTestId('release.approve.count')).toHaveAttribute('data-state', 'ordered'));
    expect(screen.getByTestId('release.approve.count')).toHaveAttribute('data-count', '0');
    expect(screen.getByTestId('release.approve.count')).not.toHaveTextContent('Not approved yet');
    expect(screen.getByTestId('release.approve.state')).toHaveTextContent(sentence);
    expect(screen.getByTestId('release.approve.count')).not.toHaveTextContent(NOW_MERGING);
    if (state === null) expect(screen.queryByTestId('release.approve.merge')).toBeNull();
    else expect(screen.getByTestId('release.approve.merge')).toHaveAttribute('data-state', state);
    if (shown === null) expect(screen.queryByTestId('release.approve.reason')).toBeNull();
    else expect(screen.getByTestId('release.approve.reason')).toHaveAttribute('data-reason', shown);
    expect(screen.queryByTestId('release.approve.give')).toBeNull();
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

  it('says why no key can approve, and keeps that view while none is usable', async () => {
    const made = await setup({ keys: 0, unusable: 1 });
    inApp(made.t, made.auth.credentials, null);
    await waitFor(() => expect(screen.getByTestId('release.keys')).toHaveAttribute('data-step', 'only'));
    expect(screen.getByTestId('release.keys.step')).toHaveTextContent('None of your sign-in passkeys can approve');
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

  it('says the same on the page of the approval, with the locked button', async () => {
    const made = await setup();
    onPage(made);
    expect(await screen.findByTestId('release.approve.none')).toHaveTextContent('has not proposed a release');
    expect(screen.getByTestId('release.locked')).toHaveAttribute('data-reason', 'none');
    await made.propose(releaseText(2274, { pull: '02274' }));
    fireEvent.click(screen.getByTestId('release.approve.reload'));
    expect(await screen.findByTestId('release.approve.refused')).toHaveAttribute('data-reason', 'pull');
    expect(screen.getByTestId('release.locked')).toHaveAttribute('data-reason', 'refused');
    made.hub.rows.splice(0);
    fireEvent.click(screen.getByTestId('release.approve.reload'));
    expect(await screen.findByTestId('release.approve.no_target')).toHaveTextContent('agent-core/agent-hub');
    expect(screen.getByTestId('release.locked')).toHaveAttribute('data-reason', 'no_target');
    expect(screen.queryByTestId('release.approve.give')).toBeNull();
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
  it('shows once for a workgroup of a grant, and nothing where the hub names none', async () => {
    const made = await setup();
    await made.propose();
    const place = { org: made.t.org, wg: made.t.wg };
    inApp(made.t, made.auth.credentials, null, [place]);
    await waitFor(() => expect(flow()).toHaveAttribute('data-view', 'ready'));
    expect(screen.getByTestId('release.approve')).toHaveAttribute('data-wg', place.wg);
    // the way to the page of the approval, which asks for the grant alone
    fireEvent.click(await screen.findByTestId('release.approve.open'));
    expect(await screen.findByTestId('release.approve.give')).toBeEnabled();
    cleanup();
    inApp(made.t, made.auth.credentials, null, []);
    expect(screen.queryByTestId('release.places')).toBeNull();
  });

  it('gives a row without its action no space', async () => {
    const made = await setup();
    const grants = `GET /v1/workgroups/${made.t.wg}/merge-grants`;
    made.t.client.on(grants, () => ({ grants: [], cut: false, can_manage: false }));
    inApp(made.t, made.auth.credentials, null);
    await waitFor(() => expect(made.t.client.of(grants)).not.toHaveLength(0));
    await act(async () => undefined);
    const row = screen.getByTestId('release.places.item');
    expect(row).toBeEmptyDOMElement();
    expect(row).toHaveClass('empty:hidden');
  });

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
            granted={{ places: [{ org: made.t.org, wg: made.t.wg }], total: 1 }}
            own={[]}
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
    // only the reader's own open grants are asked for
    const [read] = made.t.client.of(`GET /v1/workgroups/${made.t.wg}/merge-grants`).slice(-1);
    expect(read!.target).toContain(`?state=open&person=${made.t.me.id}`);
  });

  it('shows one action per workgroup and drops a pull request read after the action was left', async () => {
    const made = await setup();
    const place = { org: made.t.org, wg: made.t.wg };
    // named by the grant and by the person's own act
    inApp(made.t, made.auth.credentials, null, [place], '/', [{ ...place }]);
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

describe('the canary task of the release', () => {
  const FACTS = { model_access: true, created: [] as string[] };
  const step = () => screen.getByTestId('release.canary');

  /** The page with a hub that takes a canary; `post` answers or refuses `POST /v1/tasks`. */
  async function shown(options: { facts?: unknown; given?: boolean; post?: () => void } = {}) {
    const made = await setup();
    await made.propose();
    const requestId = await requestIdOf(releaseText());
    const print = await fingerprint(skKeyBlob(b64uDecode(made.keys[0]!.point), RP));
    const approved = (person = made.t.me.id) =>
      answer(requestId, [{ fingerprint: print, person_id: person }], 'ordered');
    made.hub.canary = 'facts' in options ? options.facts : FACTS;
    made.hub.approve = () => {
      made.hub.approvals[0] = approved();
      return made.hub.approvals[0];
    };
    if (options.given) made.hub.approvals.push(approved());
    const tasks: { task_id: string; release_request?: string }[] = [];
    made.t.client.on(`GET /v1/workgroups/${made.t.wg}`, () => ({ devices: [{}] }));
    made.t.client.on('POST /v1/tasks', (body) => {
      const sent = body as { task_id: string; release_request?: string };
      tasks.push(sent);
      options.post?.();
      return {
        task: taskRow(made.t, { task_id: sent.task_id }),
        session: sessionRow(made.t, { task_id: sent.task_id }),
        events: [],
      };
    });
    onPage(made);
    await waitFor(() => expect(flow()).toHaveAttribute('data-view', 'ready'));
    return { ...made, requestId, tasks, approved };
  }
  const give = async () => {
    fireEvent.click(await screen.findByTestId('release.approve.give'));
    await waitFor(() => expect(screen.getByTestId('release.approve.count')).toHaveAttribute('data-state', 'ordered'));
  };

  it('is created by itself after the approval, once', async () => {
    const { tasks, requestId } = await shown();
    expect(screen.queryByTestId('release.canary')).toBeNull();
    expect(screen.queryByTestId('release.canary.model_access')).toBeNull();
    await give();
    await waitFor(() => expect(step()).toHaveAttribute('data-state', 'created'));
    expect(tasks.map((task) => task.release_request)).toEqual([requestId]);
    expect(screen.queryByTestId('release.canary.create')).toBeNull();
  });

  it('warns before the approval that no model access is there, and still takes the approval', async () => {
    const { tasks } = await shown({ facts: { ...FACTS, model_access: false } });
    expect(screen.getByTestId('release.canary.model_access')).toHaveTextContent('no AI model access');
    await give();
    await waitFor(() => expect(step()).toHaveAttribute('data-state', 'created'));
    expect(tasks).toHaveLength(1);
    expect(screen.queryByTestId('release.canary.model_access')).toBeNull();
  });

  it('says why it was not created, keeps the approval and tries again', async () => {
    let refuse = true;
    const { tasks, hub } = await shown({
      post: () => {
        if (refuse) throw new HubError('forbidden', 403, { reason: 'release_approval_required' });
      },
    });
    await give();
    await waitFor(() => expect(step()).toHaveAttribute('data-state', 'failed'));
    expect(step()).toHaveTextContent('Your approval stays as it is.');
    expect(screen.getByTestId('release.canary.reason')).toHaveTextContent('No approval of yours counts');
    expect(screen.getByTestId('release.approve.notice')).toHaveTextContent('Your approval is stored.');
    refuse = false;
    fireEvent.click(screen.getByTestId('release.canary.create'));
    await waitFor(() => expect(step()).toHaveAttribute('data-state', 'created'));
    expect(tasks).toHaveLength(2);
    expect(hub.signatures).toHaveLength(1); // no second approval
  });

  it('says the text of the catalog for another failure', async () => {
    await shown({
      post: () => {
        throw new HubError('unavailable', 503);
      },
    });
    await give();
    await waitFor(() =>
      expect(screen.getByTestId('release.canary.reason')).toHaveAttribute('data-code', 'unavailable'),
    );
    expect(screen.getByTestId('release.canary.reason')).not.toBeEmptyDOMElement();
  });

  it('creates none on a reload: it says the one that is there, or offers the missing one', async () => {
    const requestId = await requestIdOf(releaseText());
    const there = await shown({ given: true, facts: { ...FACTS, created: [requestId] } });
    expect(step()).toHaveAttribute('data-state', 'created');
    expect(there.tasks).toHaveLength(0);
    cleanup();
    const missing = await shown({ given: true });
    expect(step()).toHaveAttribute('data-state', 'none');
    expect(missing.tasks).toHaveLength(0);
    fireEvent.click(screen.getByTestId('release.canary.create'));
    await waitFor(() => expect(step()).toHaveAttribute('data-state', 'created'));
    expect(missing.tasks).toHaveLength(1);
  });

  it('creates the missing one from the pull request as well', async () => {
    const made = await shown({ given: true });
    cleanup();
    inApp(made.t, made.auth.credentials, null);
    fireEvent.click(await screen.findByTestId('release.canary.create'));
    await waitFor(() => expect(step()).toHaveAttribute('data-state', 'created'));
    expect(made.tasks.map((task) => task.release_request)).toEqual([made.requestId]);
  });

  it("offers nothing for another person's approval, a void request or an older hub", async () => {
    const made = await shown({ given: true });
    const reload = async (change: () => void) => {
      change();
      fireEvent.click(screen.getByTestId('release.approve.reload'));
      await waitFor(() => expect(screen.queryByTestId('release.canary')).toBeNull());
      await waitFor(() => expect(flow()).toHaveAttribute('data-view', 'ready'));
      expect(screen.queryByTestId('release.canary')).toBeNull();
    };
    await reload(() => (made.hub.approvals[0] = made.approved('0193002d-0000-7000-8000-0000000000d9')));
    await reload(() => (made.hub.approvals[0] = { ...made.approved(), state: 'void', count: 0 }));
    await reload(() => {
      made.hub.approvals[0] = made.approved();
      made.hub.canary = undefined;
    });
    expect(made.tasks).toHaveLength(0);
  });

  it('follows an approval whose answer was lost once the hub shows it', async () => {
    const made = await shown();
    made.hub.approve = () => {
      made.hub.approvals[0] = made.approved();
      throw new HubError('unavailable', 503);
    };
    await give();
    await waitFor(() => expect(step()).toHaveAttribute('data-state', 'created'));
    expect(made.tasks).toHaveLength(1);
  });
});

describe('what the release brings and what locks the click', () => {
  const RED = ['platform / unit', 'release gate'];
  const FAILED = RED.map((name) => ({ name, state: 'failed' }));
  const PAGE = { page: true } as const;
  const failing = {
    checks: [
      { name: RED[0], state: 'failed', run: 12 },
      { name: RED[1], state: 'failed', run: null },
      { name: 'platform / lint', state: 'passed', run: 13 },
    ],
    checks_state: 'red',
    open: RED,
    exception: { reason: null, checks: [] },
    lock: 'checks_red',
  };

  /** The release section with what the hub holds of the release, or the page of its approval. */
  async function shown(change: Record<string, unknown> = {}, { page = false } = {}) {
    const made = await setup();
    await made.propose();
    made.hub.overview = () => releaseOverview(change);
    if (page) onPage(made);
    else inApp(made.t, made.auth.credentials, null);
    await waitFor(() => expect(flow()).toHaveAttribute('data-view', 'ready'));
    if (page) await waitFor(() => expect(withheld()).not.toBe('overview_unread'));
    else await screen.findByTestId('release.overview');
    return made;
  }
  const withheld = () => screen.queryByTestId('release.approve.withheld')?.dataset.reason;

  it('shows the pull requests, the commit, the checks, the migrations and the switches', async () => {
    const pulls = Array.from({ length: 12 }, (_item, index) => ({ number: 100 + index, title: `Change ${index}` }));
    const made = await shown({ pulls, pulls_total: 300 });
    expect(screen.getByTestId('release.overview.commit')).toHaveAttribute(
      'href',
      `https://github.com/DFXswiss/agent/commit/${'2'.repeat(40)}`,
    );
    expect(screen.getAllByTestId('release.overview.pull')).toHaveLength(10);
    expect(screen.getByTestId('release.overview.pulls')).toHaveAttribute('data-count', '300');
    // the page reads ten of each part; one link with the hub's total leads to the list of all of them
    const asked = made.t.client.of(`GET /v1/workgroups/${made.t.wg}/release-overview`).map((call) => call.target);
    expect(asked.every((target) => target.endsWith('&limit=10&conditions=10'))).toBe(true);
    const list = `/github/DFXswiss/agent/pull/2274/release/${made.t.org}/${made.t.wg}`;
    const all = screen.getByTestId('release.overview.pulls.first.show-all');
    expect(all).toHaveAttribute('href', `${list}?part=pulls`);
    expect(all).toHaveAttribute('data-total', '300');
    expect(screen.queryByTestId('release.overview.migrations.first.show-all')).toBeNull();
    expect(screen.getByTestId('release.overview.migration')).toHaveTextContent('hub20261219080000_release');
    expect(screen.getByTestId('release.overview.switches')).toHaveTextContent('merge_requests');
    expect(screen.queryByTestId('release.overview.check')).toBeNull();
    const checks = screen.getByTestId('release.overview.checks.first.remainder');
    expect(checks).toHaveTextContent('All checks of this commit: 1');
    expect(checks).toHaveAttribute('href', `${list}?part=checks`);
    expect(screen.queryByTestId('release.locked')).toBeNull();
    expect(screen.getByTestId('release.approve.open')).toBeVisible();
  });

  it('offers no click while the hub names a reason, and says it in one sentence', async () => {
    const none = { read_at: null, pulls: null, pulls_total: null, migrations: null, switches: null };
    const reasons: [Record<string, unknown>, string, string][] = [
      [{ ...none, lock: 'overview_missing' }, 'overview_missing', 'still reading what exactly this commit brings'],
      [{ lock: 'checks_running' }, 'checks_running', 'still running'],
      [{ lock: 'checks_missing' }, 'checks_missing', 'has not run'],
      [{ lock: 'checks_unclear' }, 'checks_unclear', 'no exception is possible'],
      [{ lock: 'not_mergeable' }, 'not_mergeable', 'conflict'],
      [{ lock: 'github_unclear' }, 'github_unclear', 'has not said yet'],
      [{ lock: 'github_behind' }, 'github_behind', 'up to date with main'],
      [{ lock: 'github_blocked' }, 'github_blocked', 'A rule of GitHub blocks the merge'],
      [{ lock: 'frozen' }, 'frozen', 'Merges are frozen in this organization.'],
      [{ lock: 'facts_missing' }, 'facts_missing', 'has not read'],
      [{ lock: 'release_reviews' }, 'release_reviews', 'missing or not clean'],
      [{ lock: 'release_head' }, 'release_head', 'no release into main from this branch'],
      [{ lock: 'fork' }, 'fork', 'comes from a fork'],
      [{ lock: 'merge_method' }, 'merge_method', 'no merge method'],
      [{ lock: 'release_blocked' }, 'release_blocked', 'no exception lifts it'],
      [{ lock: 'merge_criteria' }, 'merge_criteria', "no valid copy of this workgroup's merge criteria"],
      [{ lock: 'branch_protected' }, 'branch_protected', 'This workgroup protects main'],
      [{ lock: 'merge_verdicts_unread' }, 'merge_verdicts_unread', 'asks for passed verdicts'],
      [{ lock: 'separate_duties_unread' }, 'separate_duties_unread', 'asks for separate duties'],
      [{ lock: 'facts_unread' }, 'facts_unread', 'has not read the checks and approvals yet'],
      [{ lock: 'checks_not_green' }, 'checks_not_green', 'asks for green checks'],
      [{ head: '9'.repeat(40) }, 'stale_head', 'new head'],
      [{ base: '9'.repeat(40) }, 'stale_base', 'new commit'],
    ];
    for (const [change, code, words] of reasons) {
      await shown(change, PAGE);
      expect(screen.getByTestId('release.locked')).toBeDisabled();
      expect(screen.getByTestId('release.locked')).toHaveAttribute('data-reason', code);
      expect(screen.getByTestId('release.approve.withheld')).toHaveTextContent(words);
      expect(screen.getByTestId('release.approve.withheld')).not.toHaveTextContent('Your approval is kept');
      expect(screen.queryByTestId('release.approve.give')).toBeNull();
      expect(screen.queryByTestId('release.exception')).toBeNull();
      cleanup();
    }
    // the section on the pull request says the same and leads nowhere
    await shown({ lock: 'frozen' });
    expect(screen.getByTestId('release.locked')).toHaveAttribute('data-reason', 'frozen');
    expect(screen.queryByTestId('release.approve.open')).toBeNull();
    expect(screen.queryByTestId('release.exception.open')).toBeNull();
    cleanup();
    // what the hub has not read is said in place of the lists, never as "none"
    await shown({ ...none, lock: 'overview_missing' });
    expect(screen.getByTestId('release.overview.missing')).toHaveTextContent('has not read the pull requests');
    expect(screen.queryByTestId('release.overview.pulls')).toBeNull();
    expect(screen.queryByTestId('release.overview.read')).toBeNull();
  });

  it('locks the click while the overview cannot be read and opens it with the next read', async () => {
    const made = await setup();
    await made.propose();
    made.hub.overview = () => {
      throw new HubError('unavailable', 503);
    };
    inApp(made.t, made.auth.credentials, null);
    await waitFor(() => expect(flow()).toHaveAttribute('data-view', 'ready'));
    await waitFor(() => expect(screen.getByTestId('release.overview.unread')).toHaveAttribute('data-failed', 'true'));
    expect(screen.getByTestId('release.locked')).toHaveAttribute('data-reason', 'overview_unread');
    made.hub.overview = () => releaseOverview();
    fireEvent.click(screen.getByTestId('release.approve.reload'));
    expect(await screen.findByTestId('release.approve.open')).toBeVisible();
  });

  const NAMES = Array.from({ length: 12 }, (_item, index) => `platform / part ${String(index).padStart(2, '0')}`);
  const MANY = NAMES.map((name, index) => ({ name, state: 'failed', run: index + 1 }));
  const many = { ...failing, checks: MANY, open: NAMES };
  const warned = () => within(screen.getByTestId('release.exception.warning')).getAllByTestId('release.overview.check');

  it('releases in spite of open checks with one enabled button beside their names, and sends exactly these', async () => {
    const made = await shown(failing);
    const requestId = await requestIdOf(releaseText());
    const bodies: Record<string, unknown>[] = [];
    const print = await fingerprint(skKeyBlob(b64uDecode(made.keys[0]!.point), RP));
    made.hub.approve = (body) => {
      bodies.push(body);
      return answer(requestId, [{ fingerprint: print, person_id: made.t.me.id }]);
    };
    // the section of the pull request: what is open, and the button that says what it does; no locked one, no link
    const open = screen.getByTestId('release.approve.open');
    expect(open).toHaveTextContent('Release anyway (2 checks open)');
    expect(warned().map((row) => row.textContent)).toEqual(RED.map((name) => `Failed${name}`));
    expect(screen.queryByTestId('release.locked')).toBeNull();
    expect(screen.queryByTestId('release.exception.open')).toBeNull();
    fireEvent.click(open);
    // the page of the approval: the same names, and the one button is the confirmation the gesture follows
    const give = await screen.findByTestId('release.approve.give');
    expect(give).toBeEnabled();
    expect(give).toHaveTextContent('Release anyway (2 checks open)');
    expect(warned().map((row) => row.textContent)).toEqual(RED.map((name) => `Failed${name}`));
    expect(screen.queryByTestId('release.locked')).toBeNull();
    expect(screen.queryByTestId('release.approve.withheld')).toBeNull();
    expect(screen.queryByTestId('release.exception.open')).toBeNull();
    fireEvent.click(give);
    await waitFor(() => expect(screen.getByTestId('release.approve.count')).toHaveAttribute('data-count', '1'));
    expect(bodies.map((body) => body.exception)).toEqual([FAILED]);
    expect(made.auth.state.gestures).toBe(1);
  });

  it('shows ten open checks on the pull request, and every one of them where they are confirmed', async () => {
    const made = await shown(many);
    expect(within(screen.getByTestId('release.overview.checks')).getAllByTestId('release.overview.check')).toHaveLength(
      10,
    );
    expect(warned()).toHaveLength(10);
    expect(screen.getByTestId('release.exception.checks.show-all')).toHaveAttribute('data-total', '12');
    const all = screen.getByTestId('release.overview.checks.first.remainder');
    expect(all).toHaveTextContent('All checks of this commit: 12');
    expect(all).toHaveAttribute('href', expect.stringMatching(/\?part=checks$/));
    expect(screen.queryByTestId('release.exception.confirm')).toBeNull();
    fireEvent.click(screen.getByTestId('release.approve.open'));
    // ten of twelve are no whole list: the enabled button leads to all of them, and nothing is signed before
    const all12 = await screen.findByTestId('release.exception.open');
    expect(all12).toHaveTextContent('Release anyway (12 checks open)');
    expect(screen.queryByTestId('release.approve.give')).toBeNull();
    expect(screen.queryByTestId('release.locked')).toBeNull();
    fireEvent.click(all12);
    await waitFor(() => expect(screen.getAllByTestId('release.overview.check')).toHaveLength(12));
    expect(screen.queryByTestId('release.approve.line')).toBeNull();
    expect(screen.getByTestId('release.exception.confirm')).toHaveTextContent('did not pass (12)');
    fireEvent.click(screen.getByTestId('release.exception.confirm'));
    expect(await screen.findByTestId('release.exception')).toHaveTextContent('although 12 checks did not pass');
    fireEvent.click(screen.getByTestId('release.exception.withdraw'));
    expect(screen.queryByTestId('release.approve.give')).toBeNull();
    await confirmChecks();
    const bodies: Record<string, unknown>[] = [];
    made.hub.approve = (body) => {
      bodies.push(body);
      throw new HubError('conflict', 409, { reason: 'exception_mismatch' });
    };
    fireEvent.click(await screen.findByTestId('release.approve.give'));
    // the hub holds another check open than the ones confirmed: each is to be seen again
    await waitFor(() => expect(screen.getByTestId('release.approve.notice')).toHaveTextContent('changed since you'));
    expect((bodies[0]!.exception as unknown[]).length).toBe(12);
    await waitFor(() => expect(screen.queryByTestId('release.exception')).toBeNull());
    expect(screen.getByTestId('release.exception.open')).toHaveTextContent('Release anyway (12 checks open)');
  });

  it('lists the checks that hold the release alone, and links the number of all of them', async () => {
    const skipped = { name: 'platform / docs', state: 'skipped', run: 14 };
    const change = { ...failing, checks: [...failing.checks, skipped] };
    const list = () => within(screen.getByTestId('release.overview.checks')).getAllByTestId('release.overview.check');
    const rows = () => list().map((row) => row.textContent);
    await shown(change);
    expect(rows()).toEqual(RED.map((name) => `Failed${name}`));
    expect(screen.getByTestId('release.overview.checks')).toHaveAttribute('data-count', '2');
    expect(warned()).toHaveLength(2);
    const all = screen.getByTestId('release.overview.checks.first.remainder');
    expect(all).toHaveTextContent('All checks of this commit: 4');
    expect(all).toHaveAttribute('href', expect.stringMatching(/\?part=checks$/));
    cleanup();
    // where every other check passed, the skipped one an exception must name holds the release
    await shown({ ...failing, checks: [failing.checks[2]!, skipped], open: [skipped.name], checks_state: 'missing' });
    expect(rows()).toEqual([`Skipped${skipped.name}`]);
    expect(screen.getByTestId('release.overview.checks')).toHaveAttribute('data-count', '1');
    cleanup();
    await shown({ checks: [] });
    expect(screen.queryByTestId('release.overview.checks.first')).toBeNull();
    cleanup();
    await shown({ ...change, exception: { reason: 'exception_not_admin', checks: [] } });
    expect(rows()).toEqual(RED.map((name) => `Failed${name}`));
    expect(screen.queryByTestId('release.exception.warning')).toBeNull();
  });

  it('takes the confirmation away when a check the person saw running failed', async () => {
    const running = MANY.map((check, index) => (index === 0 ? { ...check, state: 'running' } : check));
    const made = await shown({ ...many, checks: running, checks_state: 'running', lock: 'checks_running' }, PAGE);
    await confirmChecks();
    expect(screen.getByTestId('release.approve.give')).toBeEnabled();
    made.hub.overview = () => releaseOverview(many);
    fireEvent.click(screen.getByTestId('release.approve.reload'));
    await screen.findByTestId('release.exception.open');
    expect(screen.queryByTestId('release.exception')).toBeNull();
    expect(screen.queryByTestId('release.approve.give')).toBeNull();
  });

  it('takes the confirmation away with a further red check', async () => {
    const made = await shown(many, PAGE);
    await confirmChecks();
    const further = { name: 'platform / further', state: 'failed', run: 14 };
    made.hub.overview = () => releaseOverview({ ...many, checks: [...MANY, further], open: [...NAMES, further.name] });
    fireEvent.click(screen.getByTestId('release.approve.reload'));
    fireEvent.click(await screen.findByTestId('release.exception.open'));
    await waitFor(() => expect(screen.getAllByTestId('release.overview.check')).toHaveLength(13));
  });

  it('names a missing and a running check with its state beside the button that releases anyway', async () => {
    const checks = [
      { name: 'platform / browser', state: 'missing', run: null },
      { name: 'platform / unit', state: 'running', run: 12 },
    ];
    const open = checks.map((check) => check.name);
    await shown({ ...failing, checks, open, checks_state: 'running', lock: 'checks_running' }, PAGE);
    const states = ['Has not runplatform / browser', 'Runningplatform / unit'];
    expect(warned().map((row) => row.textContent)).toEqual(states);
    expect(screen.getByTestId('release.approve.give')).toBeEnabled();
    cleanup();
    // the owner's case: one check still runs
    await shown({
      ...failing,
      checks: [checks[1]!],
      open: [open[1]!],
      checks_state: 'running',
      lock: 'checks_running',
    });
    expect(screen.getByTestId('release.approve.open')).toHaveTextContent('Release anyway (1 check open)');
    expect(screen.queryByTestId('release.locked')).toBeNull();
  });

  it('offers no exception where this person can give none, and says why', async () => {
    const reasons: [string, string[], string][] = [
      ['exception_not_admin', [], 'only an admin of this organization on the platform'],
      ['github_rules_unread', [], 'no fresh reading of which checks GitHub requires'],
      ['github_requires_checks', [RED[0]!], "only an account on GitHub's bypass list could merge"],
    ];
    for (const [reason, checks, words] of reasons) {
      await shown({ ...failing, exception: { reason, checks } });
      expect(screen.queryByTestId('release.exception.warning')).toBeNull();
      expect(screen.queryByTestId('release.approve.open')).toBeNull();
      expect(screen.getByTestId('release.locked')).toHaveAttribute('data-reason', reason);
      expect(screen.getByTestId('release.approve.withheld')).toHaveTextContent(words);
      const required = screen.queryByTestId('release.exception.required');
      if (checks.length === 0) expect(required).toBeNull();
      else {
        expect(required).toHaveTextContent(RED[0]!);
        expect(required).not.toHaveTextContent(RED[1]!);
      }
      cleanup();
      // its step shows the checks and why nobody can confirm them here
      await shown({ ...failing, exception: { reason, checks } }, PAGE);
      expect(screen.queryByTestId('release.exception.warning')).toBeNull();
      expect(screen.queryByTestId('release.approve.give')).toBeNull();
      expect(screen.getByTestId('release.locked')).toHaveAttribute('data-reason', reason);
      cleanup();
      const made = await setup();
      made.hub.overview = () => releaseOverview({ ...failing, exception: { reason, checks } });
      onPage(made, 'checks');
      expect(await screen.findByTestId('release.sign.checks.reason')).toHaveTextContent(words);
      expect(screen.queryByTestId('release.exception.confirm')).toBeNull();
      cleanup();
    }
    // the same reason as the hub's own lock, without the names of the checks: the sentence stands, no check is named
    await shown({ ...failing, lock: 'github_requires_checks', exception: null });
    expect(screen.getByTestId('release.locked')).toHaveAttribute('data-reason', 'github_requires_checks');
    expect(screen.getByTestId('release.approve.withheld')).toHaveTextContent("GitHub's bypass list");
    expect(screen.queryByTestId('release.exception.required.item')).toBeNull();
  });

  it('shows ten of the checks GitHub requires, with the link to every one', async () => {
    const names = Array.from({ length: 11 }, (_item, index) => `platform / required ${index}`);
    const checks = names.map((name, index) => ({ name, state: 'failed', run: index + 1 }));
    await shown({ ...failing, checks, open: names, exception: { reason: 'github_requires_checks', checks: names } });
    expect(screen.getAllByTestId('release.exception.required.item')).toHaveLength(10);
    const all = screen.getByTestId('release.exception.required.first.show-all');
    expect(all).toHaveAttribute('data-total', '11');
    fireEvent.click(all);
    expect(await screen.findByText('platform / required 10')).toBeVisible();
    expect(screen.getByTestId('release.sign.required.count')).toHaveAttribute('data-count', '11');
  });

  it('says that no check is open, and that the checks could not be read', async () => {
    const made = await setup();
    onPage(made, 'checks');
    await waitFor(() => expect(screen.getByTestId('release.sign.checks.empty')).toHaveTextContent('No check holds'));
    cleanup();
    made.hub.overview = () => {
      throw new HubError('unavailable', 503);
    };
    onPage(made, 'checks');
    expect(await screen.findByTestId('release.sign.checks.failed')).toHaveAttribute('data-code', 'unavailable');
  });

  it('sends a kept approval again with the open checks named since', async () => {
    const made = await shown({}, PAGE);
    const requestId = await requestIdOf(releaseText());
    const print = await fingerprint(skKeyBlob(b64uDecode(made.keys[0]!.point), RP));
    const bodies: Record<string, unknown>[] = [];
    made.hub.approve = (body) => {
      bodies.push(body);
      if (bodies.length === 1) throw new HubError('conflict', 409, { reason: 'checks_running' });
      return answer(requestId, [{ fingerprint: print, person_id: made.t.me.id }]);
    };
    fireEvent.click(screen.getByTestId('release.approve.give'));
    await waitFor(() => expect(screen.getByTestId('release.approve.notice')).toHaveTextContent('still running'));
    made.hub.overview = () => releaseOverview(failing);
    fireEvent.click(screen.getByTestId('release.approve.reload'));
    await waitFor(() => expect(screen.getByTestId('release.approve.resend')).toHaveTextContent('Release anyway (2'));
    fireEvent.click(screen.getByTestId('release.approve.resend'));
    await waitFor(() => expect(bodies).toHaveLength(2));
    expect('exception' in bodies[0]!).toBe(false);
    expect(bodies[1]).toEqual({ ...bodies[0], exception: FAILED });
  });

  it('sends no exception for a green head, and says the refusal of one that no longer fits', async () => {
    const made = await shown({}, PAGE);
    const bodies: Record<string, unknown>[] = [];
    made.hub.approve = (body) => {
      bodies.push(body);
      throw new HubError('conflict', 409, { reason: 'exception_mismatch' });
    };
    fireEvent.click(screen.getByTestId('release.approve.give'));
    await waitFor(() => expect(screen.getByTestId('release.approve.notice')).toHaveTextContent('changed since you'));
    expect('exception' in bodies[0]!).toBe(false);
  });

  it('shows a locked button where nothing can be approved yet', async () => {
    const made = await setup();
    inApp(made.t, made.auth.credentials, null);
    await waitFor(() => expect(flow()).toHaveAttribute('data-view', 'none'));
    expect(screen.getByTestId('release.locked')).toHaveAttribute('data-reason', 'none');
  });
});

describe("the person's own act (ADR-3726)", () => {
  const right = { account_id: 42, role: 'admin', read_at: '2026-12-28T10:00:00.000Z', reason: null };
  const own = (change: Record<string, unknown> = {}) => ({
    act: 'merge',
    refusal: null,
    conditions: ['checks_unread', 'draft', 'failed: platform / unit'],
    right,
    node_id: 'PR_kwDOexample2274',
    ...change,
  });
  const ROLLOUT = own({ act: 'rollout', conditions: ['merged_on_github'] });
  const merged = (made: Made, state: string, reason: string | null = null) => ({
    id: '0193002d-0000-7000-8000-0000000000c1',
    repo: 'dfxswiss/agent',
    number: 2274,
    base: 'main',
    head_sha: '2'.repeat(40),
    actor_kind: 'user',
    actor_id: made.t.me.id,
    origin: 'release',
    grant_id: null,
    order_id: null,
    policy_version: null,
    idempotency_key: `release-${'a'.repeat(48)}`,
    attempts: 0,
    ended_at: '2026-12-19T10:00:00.000Z',
    state,
    reason,
    created_at: '2026-12-19T10:00:00.000Z',
    updated_at: '2026-12-19T10:00:00.000Z',
  });

  /** A proposed release whose overview holds `change`; `grant` false: the person has no merge grant of the platform;
   *  `account`: whose GitHub account the person's record holds, null for none. */
  async function ready(
    change: Record<string, unknown>,
    { grant = true, account = 'device_flow' as string | null } = {},
  ) {
    const made = await setup();
    if (account !== null) await connectAccount(made.t, account);
    await made.propose();
    made.hub.overview = () => releaseOverview(change);
    if (!grant)
      made.t.client.on(`GET /v1/workgroups/${made.t.wg}/merge-grants`, () => ({
        grants: [],
        cut: false,
        can_manage: false,
      }));
    const requestId = await requestIdOf(releaseText());
    const print = await fingerprint(skKeyBlob(b64uDecode(made.keys[0]!.point), RP));
    const bodies: Record<string, unknown>[] = [];
    const taken = (merge: unknown = null, state = 'ordered') => ({
      ...answer(requestId, [{ fingerprint: print, person_id: made.t.me.id }], state, merge),
      own_act: true,
    });
    made.hub.approve = (body) => {
      bodies.push(body);
      return taken();
    };
    return { ...made, bodies, taken };
  }
  const give = () => screen.findByTestId('release.approve.give');
  const place = (made: Made) => ({ org: made.t.org, wg: made.t.wg });

  it('releases past every open condition with the one button, which the page lists first', async () => {
    const made = await ready({ lock: 'checks_unread', own: own() });
    const { device } = await withExecutor(made.t);
    // the pull request leads to the page of the approval, where nothing was offered before
    inApp(made.t, made.auth.credentials, null);
    expect(await screen.findByTestId('release.approve.open')).toHaveTextContent('release anyway');
    expect(screen.queryByTestId('release.locked')).toBeNull();
    fireEvent.click(screen.getByTestId('release.approve.open'));
    expect(await give()).toHaveTextContent('Release despite open conditions (3)');
    const items = screen.getAllByTestId('release.own.conditions.item');
    expect(items.map((item) => item.dataset.code)).toEqual(own().conditions);
    expect(screen.getByTestId('release.own')).toHaveTextContent('Your own GitHub account merges this pull request');
    expect(screen.queryByTestId('release.approve.withheld')).toBeNull();
    // the account that writes is named, and the approval carries its number
    const account = own().right.account_id;
    expect(screen.getByTestId('acts.account')).toHaveAttribute('data-account', String(account));
    fireEvent.click(await give());
    await waitFor(() => expect(screen.getByTestId('release.approve.count')).toHaveAttribute('data-state', 'ordered'));
    expect(made.auth.state.gestures).toBe(1);
    const act = made.bodies[0]!.act as { passed_over: unknown; account_id: unknown; request: { header: unknown } };
    expect(act.account_id).toBe(account);
    expect(act.passed_over).toEqual(own().conditions);
    expect(act.request.header).toMatchObject({ kind: 'github.person_act', device: device.id });
    expect('exception' in made.bodies[0]! || 'review' in made.bodies[0]!).toBe(false);
    expect(screen.getByTestId('release.approve.state')).toHaveTextContent('your GitHub account merges');
    // nobody has to approve at GitHub: the person's own account merges
    expect(screen.queryByTestId('release.approve.github')).toBeNull();
  });

  it('shows the first ten open conditions on the pull request, and all of them on a step of the approval', async () => {
    const conditions = Array.from({ length: 12 }, (_, at) => `failed: platform / job-${at}`);
    const made = await ready({ lock: 'checks_red', own: own({ conditions }) });
    inApp(made.t, made.auth.credentials, null);
    await screen.findByTestId('release.approve.open');
    expect(screen.getAllByTestId('release.own.conditions.item')).toHaveLength(10);
    // nothing waits here: neither the buttons of the pages nor the word that every one has to be seen
    expect(screen.queryByTestId('release.own.conditions.next')).toBeNull();
    expect(screen.queryByTestId('release.own.conditions.unseen')).toBeNull();
    // the preview reads ten of every list with their numbers, never a whole one
    const asked = () =>
      made.t.client
        .of(`GET /v1/workgroups/${made.t.wg}/release-overview`)
        .map((call) => call.target.split('&number=')[1]);
    expect(new Set(asked())).toEqual(new Set(['2274&limit=10&conditions=10']));
    const all = screen.getByTestId('release.own.conditions.overview.show-all');
    expect(all).toHaveTextContent('Show all 12');
    fireEvent.click(all);
    await waitFor(() => expect(screen.getAllByTestId('acts.condition')).toHaveLength(12));
    expect(asked()).toContain('2274&part=checks&limit=1');
    expect(screen.getByTestId('release.sign.conditions.title')).toHaveTextContent('Open conditions of');
    fireEvent.click(screen.getByTestId('release.sign.conditions.back'));
    // to have read the list there opens no button: the page of the approval still pages through them
    expect(await give()).toBeDisabled();
  });

  it('says on that step that nothing holds the release, and that the overview could not be read', async () => {
    const made = await ready({});
    onPage(made, 'conditions');
    await waitFor(() =>
      expect(screen.getByTestId('release.sign.conditions.empty')).toHaveTextContent('No condition holds this release'),
    );
    cleanup();
    made.hub.overview = () => {
      throw new HubError('unavailable', 503);
    };
    onPage(made, 'conditions');
    expect(await screen.findByTestId('release.sign.conditions.failed')).toBeVisible();
  });

  it('says on that step by itself that nothing holds the release once the overview is read', async () => {
    const made = await ready({});
    const route = `GET /v1/workgroups/${made.t.wg}/release-overview`;
    const answered = made.t.client.routes.get(route)!;
    let release: () => void = () => undefined;
    const waits = new Promise<void>((resolve) => (release = resolve));
    made.t.client.on(route, async (...given) => {
      await waits;
      return answered(...given);
    });
    onPage(made, 'conditions');
    // the request itself is read to its end
    const approvals = `GET /v1/workgroups/${made.t.wg}/release-approvals`;
    await waitFor(() => expect(made.t.client.of(approvals)).toHaveLength(1));
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    expect(screen.getByTestId('release.sign.conditions.empty')).toHaveAttribute('data-status', 'loading');
    release();
    await waitFor(() =>
      expect(screen.getByTestId('release.sign.conditions.empty')).toHaveTextContent('No condition holds this release'),
    );
  });

  const unlisted = () => screen.findByTestId('release.sign.conditions.unlisted');
  /** The step says neither that nothing holds the release nor that it has no entry. */
  const claimsNothing = () => {
    expect(screen.queryByText('No condition holds this release.')).toBeNull();
    expect(screen.queryByTestId('release.sign.conditions.count')).toBeNull();
  };
  const red = { name: 'platform / unit', state: 'failed' };

  it.each([
    ['no act is offered', { lock: 'draft' }, 'device_flow', 'draft', 'still a draft'],
    ['the act needs a connected account', { lock: 'draft', own: own() }, null, 'draft', 'still a draft'],
    [
      'the open checks can be excepted',
      {
        checks: [{ ...red, run: 12 }],
        checks_state: 'red',
        open: [red.name],
        lock: 'checks_red',
        exception: { reason: null, checks: [] },
        own: own(),
      },
      'device_flow',
      'checks_red',
      'Checks of this commit did not pass',
    ],
  ])('names on that step what holds the release where %s', async (_case, change, account, reason, words) => {
    onPage(await ready(change, { account }), 'conditions');
    expect(await unlisted()).toHaveAttribute('data-view', 'ready');
    expect(screen.getByTestId('release.approve.withheld')).toHaveAttribute('data-reason', reason);
    expect(screen.getByTestId('release.approve.withheld')).toHaveTextContent(words);
    claimsNothing();
  });

  it('names on that step the lock of an act that passes over no condition', async () => {
    const made = await ready({ lock: 'draft', own: own({ conditions: [] }) }, { grant: false });
    onPage(made, 'conditions');
    await unlisted();
    expect(screen.getByTestId('release.approve.withheld')).toHaveAttribute('data-reason', 'draft');
    claimsNothing();
  });

  it.each([
    ['void', 'This request is void'],
    ['ordered', 'the hub merges this pull request now'],
  ])('says on that step the state of a request that waits for nobody (%s)', async (state, words) => {
    const made = await ready({});
    made.hub.approvals.push({ ...made.taken(null, state), own_act: false });
    onPage(made, 'conditions');
    await unlisted();
    expect(screen.getByTestId('release.approve.state')).toHaveTextContent(words);
    claimsNothing();
  });

  it.each([
    ['keys', { keys: 0 }, 'release.sign.keys', 'no active passkey that can approve'],
    ['no_target', { keys: 2 }, 'release.approve.no_target', 'no deploy target'],
    ['none', { keys: 2 }, 'release.approve.none', 'has not proposed a release'],
    ['refused', { keys: 2 }, 'release.approve.refused', 'not a release request the gate would take'],
  ])('says on that step why no request is read, and that the conditions are not known (%s)', async (...given) => {
    const [view, options, testId, words] = given;
    const made = await setup(options);
    if (view === 'no_target') made.hub.rows.splice(0);
    if (view === 'refused') await made.propose(releaseText(2274, { pull: '02274' }));
    onPage(made, 'conditions');
    expect(await unlisted()).toHaveAttribute('data-view', view);
    expect(screen.getByTestId(testId)).toBeVisible();
    expect(await unlisted()).toHaveTextContent(words);
    expect(screen.getByTestId('release.sign.conditions.unread')).toHaveTextContent('is not known here');
    claimsNothing();
  });

  it('claims nothing on that step while the overview is still read', async () => {
    const made = await ready({});
    const route = `GET /v1/workgroups/${made.t.wg}/release-overview`;
    made.t.client.on(route, () => new Promise(() => undefined));
    onPage(made, 'conditions');
    await waitFor(() => expect(made.t.client.of(route)).not.toHaveLength(0));
    // the request itself is read by then, only the overview is not
    await act(async () => new Promise((resolve) => setTimeout(resolve, 50)));
    expect(screen.getByTestId('release.sign.conditions.empty')).toHaveAttribute('data-status', 'loading');
    claimsNothing();
  });

  it('says on the page of the approval itself why no request is read', async () => {
    onPage(await setup());
    expect(await screen.findByTestId('release.approve.none')).toHaveTextContent('has not proposed a release');
    expect(screen.getByTestId('release.locked')).toHaveAttribute('data-reason', 'none');
  });

  it('keeps the button off until every page of the open conditions was opened', async () => {
    const conditions = Array.from({ length: 11 }, (_, at) => `failed: platform / job-${at}`);
    const made = await ready({ lock: 'checks_red', own: own({ conditions }) });
    await withExecutor(made.t);
    onPage(made);
    expect(await give()).toBeDisabled();
    expect(await give()).toHaveTextContent('(11)');
    expect(screen.getAllByTestId('release.own.conditions.item')).toHaveLength(10);
    expect(screen.getByTestId('release.own.conditions.unseen')).toBeVisible();
    fireEvent.click(screen.getByTestId('release.own.conditions.next'));
    expect(screen.getAllByTestId('release.own.conditions.item')).toHaveLength(1);
    expect(await give()).toBeEnabled();
    expect(screen.queryByTestId('release.own.conditions.unseen')).toBeNull();
    // the approval names every one of them, also those the short overview leaves out
    fireEvent.click(await give());
    await waitFor(() => expect(made.bodies).toHaveLength(1));
    expect(made.bodies[0]!.act).toMatchObject({ passed_over: conditions });
  });

  it.each([null, 'operator', 'device_flow'])(
    'gives way to the approval with an exception: no GitHub account is needed (%s)',
    async (account) => {
      // red on the old state: the act went first, and with an operator's account it ended as not connected
      const check = { name: 'release gate', state: 'running' };
      const made = await ready(
        {
          checks: [{ ...check, run: 12 }],
          checks_state: 'running',
          open: [check.name],
          lock: 'checks_running',
          exception: { reason: null, checks: [] },
          own: own({ conditions: ['checks_running', 'running: release gate'] }),
        },
        { account },
      );
      inApp(made.t, made.auth.credentials, null);
      expect(await screen.findByTestId('release.approve.open')).toHaveTextContent('Release anyway (1 check open)');
      expect(screen.queryByTestId('release.locked')).toBeNull();
      expect(screen.queryByTestId('release.own')).toBeNull();
      fireEvent.click(screen.getByTestId('release.approve.open'));
      expect(await give()).toHaveTextContent('Release anyway (1 check open)');
      fireEvent.click(await give());
      await waitFor(() => expect(made.bodies).toHaveLength(1));
      expect(made.bodies[0]!.exception).toEqual([check]);
      expect('act' in made.bodies[0]!).toBe(false);
    },
  );

  it.each([null, 'operator'])('offers no merge to a person without an account of their own (%s)', async (account) => {
    const made = await ready({ lock: 'draft', own: own() }, { account });
    onPage(made);
    expect(await screen.findByTestId('release.locked')).toHaveAttribute('data-reason', 'draft');
    expect(screen.queryByTestId('release.own')).toBeNull();
    cleanup();
    const bare = await ready({ own: own({ conditions: [] }) }, { account, grant: false });
    onPage(bare);
    await waitFor(() => expect(screen.getByTestId('release.sign.empty')).toHaveTextContent('live release grant'));
  });

  it('follows an ordered release to the end of its merge by itself', async () => {
    const made = await ready({});
    made.hub.approvals.push({ ...made.taken(null), own_act: false });
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      onPage(made);
      await waitFor(() => expect(flow()).toHaveAttribute('data-view', 'ready'));
      expect(screen.getByTestId('release.approve.merge')).toHaveTextContent('the hub is starting it');
      made.hub.approvals[0] = { ...made.taken(merged(made, 'merged')), own_act: false };
      await act(async () => vi.advanceTimersByTimeAsync(FOLLOW_MS));
      await waitFor(() =>
        expect(screen.getByTestId('release.approve.state')).toHaveTextContent('the hub merged this pull request'),
      );
      // the rollout goes on here, without another page
      expect(await screen.findByTestId('release.rollout')).toBeVisible();
      // ended: nothing is read any more
      const route = `GET /v1/workgroups/${made.t.wg}/release-approvals`;
      const reads = made.t.client.of(route).length;
      await act(async () => vi.advanceTimersByTimeAsync(3 * FOLLOW_MS));
      expect(made.t.client.of(route)).toHaveLength(reads);
    } finally {
      vi.useRealTimers();
    }
  });

  it('keeps what it shows of an ordered release after a read that failed, names no request or came late', async () => {
    const made = await ready({});
    const taken = (merge: unknown) => ({ ...made.taken(merge), own_act: false });
    made.hub.approvals.push(taken(null));
    const route = `GET /v1/workgroups/${made.t.wg}/release-approvals`;
    const answered = made.t.client.routes.get(route)!;
    const starting = () =>
      expect(screen.getByTestId('release.approve.merge')).toHaveTextContent('the hub is starting it');
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      onPage(made);
      await waitFor(() => expect(flow()).toHaveAttribute('data-view', 'ready'));
      starting();
      const fails = () => {
        throw new HubError('unavailable', 503);
      };
      for (const later of [fails, () => ({ requests: [], target: null })]) {
        made.t.client.on(route, later);
        const reads = made.t.client.of(route).length;
        await act(async () => vi.advanceTimersByTimeAsync(FOLLOW_MS));
        expect(made.t.client.of(route).length).toBeGreaterThan(reads);
        starting();
      }
      // a read the hub answers only after the person read the page again says nothing any more
      let late: (value: unknown) => void = () => undefined;
      made.t.client.on(route, () => new Promise((resolve) => (late = resolve)));
      await act(async () => vi.advanceTimersByTimeAsync(FOLLOW_MS));
      made.t.client.on(route, answered);
      made.hub.approvals[0] = taken(merged(made, 'merged'));
      fireEvent.click(screen.getByTestId('release.approve.reload'));
      const state = () => screen.getByTestId('release.approve.state');
      await waitFor(() => expect(state()).toHaveTextContent('the hub merged this pull request'));
      await act(async () => late({ requests: [taken(null)], target: null }));
      expect(state()).toHaveTextContent('the hub merged this pull request');
    } finally {
      vi.useRealTimers();
    }
  });

  it('offers the act in place of the checks GitHub requires', async () => {
    const checks = {
      lock: 'github_requires_checks',
      exception: { reason: 'github_requires_checks', checks: ['unit'] },
    };
    const made = await ready({ ...checks, own: own() });
    inApp(made.t, made.auth.credentials, null);
    expect(await screen.findByTestId('release.approve.open')).toHaveTextContent('release anyway');
    expect(screen.queryByTestId('release.exception.required.item')).toBeNull();
    expect(screen.queryByTestId('release.locked')).toBeNull();
  });

  it('opens to a person without a merge grant of the platform, also with nothing open', async () => {
    const made = await ready({ own: own({ conditions: [] }) }, { grant: false });
    await withExecutor(made.t);
    inApp(made.t, made.auth.credentials, null, [], '/', [place(made)]);
    fireEvent.click(await screen.findByTestId('release.approve.open'));
    expect(await give()).toHaveTextContent('Release with your GitHub account');
    expect(screen.queryByTestId('release.own.conditions')).toBeNull();
    fireEvent.click(await give());
    await waitFor(() => expect(made.bodies).toHaveLength(1));
    expect(made.bodies[0]!.act).toMatchObject({ passed_over: [] });
  });

  it('stays closed to a person GitHub would refuse too, and says a failed read', async () => {
    const made = await ready({ own: own({ refusal: 'right_missing' }) }, { grant: false });
    inApp(made.t, made.auth.credentials, null, [], '/', [place(made)]);
    const route = `GET /v1/workgroups/${made.t.wg}/release-overview`;
    await waitFor(() => expect(made.t.client.of(route)).toHaveLength(1));
    await act(async () => undefined);
    expect(screen.queryByTestId('release.approve')).toBeNull();
    cleanup();
    made.hub.overview = () => {
      throw new HubError('unavailable', 503);
    };
    onPage(made);
    expect(await screen.findByTestId('release.sign.failed')).toHaveAttribute('data-code', 'unavailable');
    made.hub.overview = () => releaseOverview({ own: own() });
    fireEvent.click(screen.getByTestId('release.sign.retry'));
    expect(await give()).toBeEnabled();
  });

  it.each(['right_unread', 'facts_missing'])('opens by itself once the hub has read it (%s)', async (refusal) => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const made = await ready({ own: own({ refusal }) }, { grant: false });
    onPage(made);
    const route = `GET /v1/workgroups/${made.t.wg}/release-overview`;
    await waitFor(() => expect(made.t.client.of(route)).toHaveLength(1));
    made.hub.overview = () => {
      throw new HubError('unavailable', 503);
    };
    await act(async () => vi.advanceTimersByTimeAsync(RIGHT_MS + 1));
    expect(made.t.client.of(route)).toHaveLength(2);
    made.hub.overview = () => releaseOverview({ own: own() });
    await act(async () => vi.advanceTimersByTimeAsync(RIGHT_MS + 1));
    expect(await give()).toBeEnabled();
    expect(screen.getByTestId('release.own.draft')).toHaveTextContent('stays ready if GitHub then refuses');
    vi.useRealTimers();
  });

  it('drops the right read after the page was left', async () => {
    const made = await ready({ own: own() }, { grant: false });
    const route = `GET /v1/workgroups/${made.t.wg}/release-overview`;
    for (const end of ['answered', 'failed']) {
      let settle: (() => void) | null = null;
      made.t.client.on(
        route,
        () =>
          new Promise((resolve, reject) => {
            settle = () =>
              end === 'answered'
                ? resolve(limited(releaseOverview({ own: own() }), 1, '1'))
                : reject(new HubError('unavailable', 503));
          }),
      );
      const view = onPage(made);
      await waitFor(() => expect(settle).not.toBeNull());
      view.unmount();
      await act(async () => settle!());
      expect(screen.queryByTestId('release.approve.flow')).toBeNull();
    }
  });

  it('keeps the platform way for a person with a grant while nothing is open', async () => {
    const made = await ready({ own: own({ conditions: [] }) });
    onPage(made);
    expect(await give()).not.toHaveTextContent('GitHub account');
    expect(screen.queryByTestId('release.own')).toBeNull();
    fireEvent.click(await give());
    await waitFor(() => expect(made.bodies).toHaveLength(1));
    expect('act' in made.bodies[0]!).toBe(false);
  });

  it('waits for the central executor with the signed approval, and asks again when more is open', async () => {
    const made = await ready({ lock: 'draft', own: own() });
    onPage(made);
    fireEvent.click(await give());
    await waitFor(() =>
      expect(screen.getByTestId('release.approve.notice')).toHaveAttribute('data-reason', 'no_device'),
    );
    expect(screen.getByTestId('release.approve.notice')).toHaveTextContent('central executor is not reachable');
    expect(made.bodies).toHaveLength(0);
    await withExecutor(made.t);
    const more = [...own().conditions, 'release_reviews'];
    made.hub.approve = () => {
      made.hub.overview = () => releaseOverview({ lock: 'draft', own: own({ conditions: more }) });
      throw new HubError('conflict', 409, { reason: 'conditions_changed', open_conditions: more });
    };
    fireEvent.click(screen.getByTestId('release.approve.resend'));
    await waitFor(() => expect(screen.getByTestId('release.approve.notice')).toHaveTextContent('More is open'));
    expect(made.auth.state.gestures).toBe(1);
    await waitFor(() => expect(screen.getByTestId('release.approve.give')).toHaveTextContent('(4)'));
  });

  it('shows the new account when another one took its place, and asks for its own confirmation', async () => {
    const made = await ready({ lock: 'draft', own: own() });
    await withExecutor(made.t);
    onPage(made);
    await give();
    made.hub.approve = () => {
      made.hub.overview = () => releaseOverview({ lock: 'draft', own: own({ right: { ...right, account_id: 43 } }) });
      throw new HubError('conflict', 409, { reason: 'account_changed' });
    };
    fireEvent.click(screen.getByTestId('release.approve.give'));
    await waitFor(() =>
      expect(screen.getByTestId('release.approve.notice')).toHaveTextContent('Another GitHub account'),
    );
    await waitFor(() => expect(screen.getByTestId('acts.account')).toHaveAttribute('data-account', '43'));
    // the refused approval is not kept: the new account needs a gesture of its own
    expect(screen.queryByTestId('release.approve.resend')).toBeNull();
    made.hub.approve = (body) => {
      made.bodies.push(body);
      return made.taken(merged(made, 'merged'));
    };
    fireEvent.click(await give());
    await waitFor(() => expect(made.bodies).toHaveLength(1));
    expect(made.auth.state.gestures).toBe(2);
    expect(made.bodies[0]!.act).toMatchObject({ account_id: 43 });
  });

  it('rolls out a release merged on GitHub: nothing is written there', async () => {
    const made = await ready({ lock: 'not_open', own: ROLLOUT }, { grant: false });
    made.pull({ state: 'merged' });
    inApp(made.t, made.auth.credentials, null, [], '/', [place(made)]);
    expect(await screen.findByTestId('release.approve.open')).toHaveTextContent('roll it out');
    expect(screen.getByTestId('release.approve.warning')).toHaveTextContent('what was merged on GitHub');
    fireEvent.click(screen.getByTestId('release.approve.open'));
    expect(await give()).toHaveTextContent('Roll out the merged release');
    expect(screen.getByTestId('release.own')).toHaveAttribute('data-act', 'rollout');
    made.hub.approve = (body) => {
      made.bodies.push(body);
      return made.taken(merged(made, 'merged'));
    };
    fireEvent.click(await give());
    await waitFor(() => expect(screen.getByTestId('release.approve.state')).toHaveTextContent('the target deploys it'));
    // nothing is written on GitHub, so no account is named
    expect(made.bodies[0]!.act).toEqual({ passed_over: ['merged_on_github'], request: null });
    expect(made.t.client.of('GET /v1/me/devices')).toHaveLength(0);
  });

  it('asks GitHub whose account it is before the rollout of a person without a grant', async () => {
    const unproven = own({ act: 'rollout', refusal: 'account_unconfirmed', conditions: ['merged_on_github'] });
    const made = await ready({ lock: 'not_open', own: unproven }, { grant: false });
    made.pull({ state: 'merged' });
    const { device } = await withExecutor(made.t);
    const taken = withProof(made.t, device, true);
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      inApp(made.t, made.auth.credentials, null, [], '/', [place(made)]);
      await waitFor(() => expect(taken).toEqual(['credential.check']));
      expect(screen.queryByTestId('release.approve.open')).toBeNull();
      made.hub.overview = () => releaseOverview({ lock: 'not_open', own: ROLLOUT });
      await act(async () => vi.advanceTimersByTimeAsync(PROOF_MS + 1));
      expect(await screen.findByTestId('release.approve.open')).toHaveTextContent('roll it out');
    } finally {
      vi.useRealTimers();
    }
  });

  it('says that GitHub did not confirm the account, on the section and on the page of the approval', async () => {
    const unproven = own({ act: 'rollout', refusal: 'account_unconfirmed', conditions: ['merged_on_github'] });
    const made = await ready({ lock: 'not_open', own: unproven }, { grant: false });
    made.pull({ state: 'merged' });
    const { device } = await withExecutor(made.t);
    const taken = withProof(made.t, device, false);
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const said = async (checks: number) => {
      await waitFor(() => expect(taken).toHaveLength(checks));
      await act(async () => vi.advanceTimersByTimeAsync(PROOF_MS + 1));
      expect(await screen.findByTestId('acts.unproven')).toHaveTextContent('GitHub did not confirm');
      expect(screen.getByTestId('acts.connect')).toHaveAttribute('href', SETTINGS_PAGES.connections);
    };
    try {
      inApp(made.t, made.auth.credentials, null, [], '/', [place(made)]);
      await said(1);
      expect(screen.getByTestId('release.unproven')).toHaveTextContent('Release to production');
      expect(screen.queryByTestId('release.approve')).toBeNull();
      cleanup();
      onPage(made);
      await said(2);
    } finally {
      vi.useRealTimers();
    }
  });

  it.each([null, 'operator'])('asks GitHub nothing for an account that is not the own one (%s)', async (account) => {
    // red on the old state: the central executor was asked to check a record that is not the person's own
    const unproven = own({ act: 'rollout', refusal: 'account_unconfirmed', conditions: ['merged_on_github'] });
    const made = await ready({ lock: 'not_open', own: unproven }, { grant: false, account });
    made.pull({ state: 'merged' });
    const { device } = await withExecutor(made.t);
    const taken = withProof(made.t, device, true);
    onPage(made);
    await waitFor(() => expect(screen.getByTestId('release.sign.empty')).toHaveTextContent('live release grant'));
    await waitFor(() => expect(made.t.client.of('GET /v1/me/credentials/github')).not.toHaveLength(0));
    await act(async () => new Promise((resolve) => setTimeout(resolve, 50)));
    expect(made.t.client.of('GET /v1/me/devices')).toHaveLength(0);
    expect(taken).toEqual([]);
    expect(screen.queryByTestId('acts.unproven')).toBeNull();
  });

  it('rolls it out also after a merge of the hub that ended without merging', async () => {
    const made = await ready({ lock: 'not_open', own: ROLLOUT });
    made.pull({ state: 'merged' });
    made.hub.approvals.push({ ...made.taken(merged(made, 'refused', 'not_open')), own_act: false });
    onPage(made);
    const again = await screen.findByTestId('release.approve.again');
    expect(again).toHaveTextContent('Roll out the merged release');
    made.hub.approve = (body) => {
      made.bodies.push(body);
      return made.taken(merged(made, 'merged'));
    };
    fireEvent.click(again);
    await waitFor(() => expect(made.bodies).toHaveLength(1));
    expect(made.bodies[0]!.act).toMatchObject({ request: null });
  });

  it('says why nothing came of the merge, and takes the approval again', async () => {
    const made = await ready({ lock: 'draft', own: own() });
    made.hub.approvals.push({ ...made.taken(merged(made, 'refused', 'act_refused')), reason: 'act_refused' });
    onPage(made);
    await waitFor(() => expect(flow()).toHaveAttribute('data-view', 'ready'));
    expect(await screen.findByTestId('release.approve.again')).toHaveTextContent('despite open conditions (3)');
    expect(screen.getByTestId('release.approve.count')).toHaveTextContent('GitHub refused it.');
  });
});
