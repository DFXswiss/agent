// The one-step production release end to end against the real hub (ADR-1821 on ADR-849's mailbox) with Chromium's
// virtual authenticator: a person with a live release grant sets up two approval keys, registers the deploy target
// agent-core/agent-hub in the workgroup's settings, and a simulated receiving device proposes the release of the pull
// request staging -> main through the hub's device API. On the pull request's page:
// - a key that is registered but not in the trusted allowlist is refused (`key_not_allowlisted`);
// - a request collecting with one approval becomes void as soon as the hub observes a replaced head (its background
//   facts pass, ADR-1821 section 6): the page shows it void with the reason `stale_head` and offers no approval, with
//   no write to find it out; the branch returning to the old head never revives it; a closed pull request voids a
//   collecting request the same way (`not_open`), and reopening it does not revive it either;
// - the device's next proposal is a new request at 0/2;
// - an unsafe trusted configuration is refused (`trust_unavailable`), a withdrawn key leaves 1/2 with its reason;
// - 0/2 -> 1/2 -> 2/2 on one proposal orders exactly one merge request (origin release);
// - a lost reply of each write (the sealed signature entry, the approval at the hub) is sent again from the page's
//   memory: no third gesture, and the hub counts each key once.
//
// The trusted configuration (allowed_signers with the virtual authenticators' keys, device_sig.pub, target) lives only
// in the lane's temporary directory the global setup made and started the test hub with (`--release-trust-fixture-dir`);
// the facts a GitHub reader would keep are written into the lane's database on the superuser connection of
// `AGENT_HUB_TEST_POSTGRES`. The hub voids in its genuine scheduled job (`release.facts`, every 30 seconds): the spec
// polls the hub's state for each transition and waits one full pass where it shows that nothing changes.
import type { Page } from '@playwright/test';
import { laneOf, releaseTrustDir } from './fixtures/env.ts';
import { expect, test } from './fixtures/test.ts';
import { addAuthenticator, type VirtualAuthenticator } from './helpers/authenticator.ts';
import { newDevice } from './helpers/director.ts';
import { navigateInApp, onboard } from './helpers/onboard.ts';
import {
  allowedSignersLine,
  b64u,
  fromB64u,
  PULL,
  propose,
  pullState,
  receivingDevice,
  releasePull,
  releaseText,
  trust,
  unsafeTrust,
  voidAudits,
} from './helpers/release-gate.ts';
import { sendPrompt } from './helpers/tasks.ts';
import { PageUser } from './helpers/user.ts';
import { visit } from './helpers/whiteboard.ts';

const HEAD_1 = '2'.repeat(40);
const HEAD_2 = '4'.repeat(40);
const TREE_2 = '5'.repeat(40);
const HEAD_3 = '6'.repeat(40);
const TREE_3 = '7'.repeat(40);
/** The hub reads the trusted configuration every 30 seconds (`release.trust`). */
const TRUST_RELOAD_MS = 40_000;
/** The hub's background facts pass (`release.facts`, then its sweep) runs every 30 seconds: a transition shows within
 *  this time, and a wait of this long spans at least one whole pass. */
const FACTS_PASS_MS = 40_000;

type Approval = {
  request_id: string;
  count: number;
  state: string;
  reason?: string | null;
  approvals: { fingerprint: string }[];
};

/** Counts, across the reloads of the page, each WebAuthn `get` that names exactly one credential (an approval
 *  gesture), by that credential's b64u ID, in the session storage `e2e.gestures`. */
const COUNT_GESTURES = `(() => {
  const read = () => JSON.parse(sessionStorage.getItem('e2e.gestures') ?? '{}');
  const get = navigator.credentials.get.bind(navigator.credentials);
  const b64u = (raw) => btoa(String.fromCharCode(...new Uint8Array(raw.buffer ?? raw, raw.byteOffset ?? 0, raw.byteLength)))
    .replace(/\\+/g, '-').replace(/\\//g, '_').replace(/=+$/, '');
  navigator.credentials.get = (options) => {
    const allow = options?.publicKey?.allowCredentials ?? [];
    if (allow.length === 1) {
      const id = b64u(allow[0].id);
      const counts = read();
      counts[id] = (counts[id] ?? 0) + 1;
      sessionStorage.setItem('e2e.gestures', JSON.stringify(counts));
    }
    return get(options);
  };
})();`;

async function gestures(page: Page, credential: string): Promise<number> {
  return page.evaluate(
    (id) => (JSON.parse(sessionStorage.getItem('e2e.gestures') ?? '{}') as Record<string, number>)[id] ?? 0,
    credential,
  );
}

test('two allowlisted approval keys release once; a refused key, a new head and lost replies change nothing else', async ({
  page,
  baseURL,
}) => {
  // about seven minutes: the trusted configuration and the facts are read by the hub's own 30-second jobs
  test.setTimeout(720_000);
  const origin = baseURL!;
  const trustDir = releaseTrustDir(laneOf(test.info().project.name));
  await page.addInitScript(COUNT_GESTURES);
  // the person's own authenticator (sign-in passkey and, later, both approval keys), a device for the task
  const platform = await addAuthenticator(page);
  await newDevice({});
  const user = await onboard(page, { origin });
  const api = await PageUser.open(page, user.recoveryCode);
  const wg = (await api.log(user.org)).state.defaultWg;

  // a task with the release pull request linked to it (the page of the pull request lists its links)
  await sendPrompt(page, 'Release DFXswiss/agent');
  await page.getByTestId('task.tabs.pulls').click();
  const panel = page.getByTestId('task.pulls');
  await panel.getByTestId('pulls.link.input').fill(`DFXswiss/agent#${PULL}`);
  await panel.getByTestId('pulls.link.submit').click();
  await expect(panel.getByTestId('pulls.link.created')).toBeVisible();

  // the release grant of dfxswiss/agent into main
  await api.request('POST', `/v1/orgs/${user.org}/merge-managers`, { person_id: api.userId });
  await api.request('POST', `/v1/workgroups/${wg}/merge-grants`, {
    person_id: api.userId,
    repo: 'dfxswiss/agent',
    base: 'main',
    release: true,
  });

  // two approval keys: the first on this device, the second on a security key
  await visit(page, `/o/${user.org}/pulls`);
  await page.getByTestId('release.keys.open').click();
  const keys = page.getByTestId('release.keys');
  await page.getByTestId('release.keys.create').click();
  await expect(keys).toHaveAttribute('data-step', 'second');
  const roaming: { authenticator?: VirtualAuthenticator } = {};
  await page.route('**/v1/me/approval-passkeys/register/begin', async (route) => {
    roaming.authenticator ??= await addAuthenticator(page, { transport: 'usb', hasPrf: false });
    await route.continue();
  });
  await page.getByTestId('release.keys.create.other').click();
  await expect(keys).toHaveAttribute('data-step', 'done');
  await page.unroute('**/v1/me/approval-passkeys/register/begin');
  // Chromium's virtual environment reaches only the newest of several authenticators (a credential on an older one is
  // NotAllowedError): the security key's credential moves into the person's own authenticator, which then holds both
  const moved = await roaming.authenticator!.credentials();
  expect(moved).toHaveLength(1);
  for (const credential of moved) {
    await platform.cdp.send('WebAuthn.addCredential', {
      authenticatorId: platform.id,
      // `credentials()` hands back what `WebAuthn.getCredentials` returned, the shape `addCredential` takes
      credential: credential as never,
    });
  }
  await roaming.authenticator!.cdp.send('WebAuthn.removeVirtualAuthenticator', {
    authenticatorId: roaming.authenticator!.id,
  });
  // from here on the app is only navigated inside (a reload signs in again): leave the page and come back to read anew
  const go = async (path: string) => {
    await navigateInApp(page, `/o/${user.org}`);
    await navigateInApp(page, path);
  };
  const listed = (await api.request('GET', '/v1/me/approval-passkeys')) as {
    rp_id: string;
    approval_passkeys: { credential_id: string; public_key: string }[];
  };
  const [first, second] = listed.approval_passkeys;
  const lineOf = (key: { public_key: string }) => allowedSignersLine(fromB64u(key.public_key), listed.rp_id);

  // the deploy target in the workgroup's settings, with the receiving device's keys as its installer printed them
  const receiver = receivingDevice();
  await go(`/o/${user.org}/w/${wg}/settings`);
  const type = (name: string, value: string) => page.getByTestId(`release.targets.field.${name}`).fill(value);
  await type('label', 'Agent hub PRD');
  await type('repository', 'DFXswiss/agent');
  await type('target', 'agent-core/agent-hub');
  await type('deviceSig', receiver.line);
  await type('deviceKem', b64u(receiver.kemPublic));
  await page.getByTestId('release.targets.check').click();
  await page.getByTestId('release.targets.store').click();
  await expect(page.getByTestId('release.targets.created_notice')).toBeVisible();
  const target = (await page.getByTestId('release.targets.item').getAttribute('data-target'))!;
  const row = (await api.request('GET', `/v1/deploy-targets/${target}`)) as { target: { reader_kem: string } };
  const reader = fromB64u(row.target.reader_kem);

  // the trusted configuration: the target and its device, but only the SECOND key in the allowlist
  trust(trustDir, target, receiver.bareLine, [lineOf(second!)]);
  releasePull(target, user.org, HEAD_1);
  expect((await propose(receiver, origin, target, reader, releaseText(HEAD_1))).seq).toBe(1);

  const count = page.getByTestId('release.approve.count');
  const give = page.getByTestId('release.approve.give');
  const notice = page.getByTestId('release.approve.notice');
  const flow = page.getByTestId('release.approve.flow');
  const approvals = async (): Promise<Approval[]> =>
    (
      (await api.request('GET', `/v1/workgroups/${wg}/release-approvals?repo=DFXswiss%2Fagent&number=${PULL}`)) as {
        requests: Approval[];
      }
    ).requests;
  await go(`/github/DFXswiss/agent/pull/${PULL}`);
  await expect(flow).toHaveAttribute('data-view', 'ready', { timeout: 60_000 });
  await expect(page.getByTestId('release.approve.line')).toHaveCount(13);
  await expect(count).toHaveAttribute('data-count', '0');

  // (1) the first key is registered, not allowlisted: once the hub read the trusted configuration, it refuses it
  await page.waitForTimeout(TRUST_RELOAD_MS);
  await expect(give).toHaveAttribute('data-credential', first!.credential_id);
  await give.click();
  await expect(notice).toHaveAttribute('data-reason', 'key_not_allowlisted', { timeout: 30_000 });
  await expect(notice).toContainText('does not allowlist it');
  await expect(count).toHaveAttribute('data-count', '0');

  // the operator adds the first key's line; the hub reads it with its next reload
  trust(trustDir, target, receiver.bareLine, [lineOf(first!), lineOf(second!)]);
  await page.waitForTimeout(TRUST_RELOAD_MS);
  await give.click();
  await expect(count).toHaveAttribute('data-count', '1', { timeout: 30_000 });
  const old = (await approvals())[0]!;
  expect([old.count, old.state]).toEqual([1, 'open']);

  // (2) the hub observes a replaced head while the request collects (no new proposal yet): its background facts pass
  // voids it, and the page shows it void with the reason - read only, no write of the page finds it out
  const reason = page.getByTestId('release.approve.reason');
  const pullPage = `/github/DFXswiss/agent/pull/${PULL}`;
  const approvalsPath = `/v1/workgroups/${wg}/release-approvals`;
  const writes: string[] = [];
  page.on('request', (request) => {
    if (request.method() === 'POST' && new URL(request.url()).pathname === approvalsPath) writes.push(request.url());
  });
  const shownVoid = async (why: string) => {
    await go(pullPage);
    await expect(flow).toHaveAttribute('data-view', 'ready', { timeout: 60_000 });
    // a void request counts nothing (its approvals never count again, ADR-1821 section 6): 0/2, never an active count
    await expect(count).toHaveAttribute('data-state', 'void');
    await expect(count).toHaveAttribute('data-count', '0');
    await expect(reason).toHaveAttribute('data-reason', why);
    await expect(give).toHaveCount(0);
  };
  /** The hub's state of request `id`: state, reason, the approvals that count, and the approvals it keeps (E-66). */
  const stateOf = async (id: string) => {
    const found = (await approvals()).find((item) => item.request_id === id)!;
    return [found.state, found.reason, found.count, found.approvals.length];
  };
  /** Polls the hub's state of request `id` until its scheduled facts pass voided it: it then counts nothing and keeps
   *  its `kept` approvals. */
  const voided = (id: string, why: string, kept: number) =>
    expect.poll(() => stateOf(id), { timeout: FACTS_PASS_MS, intervals: [2_000] }).toEqual(['void', why, 0, kept]);
  const before = writes.length;
  releasePull(target, user.org, HEAD_2, TREE_2);
  await voided(old.request_id, 'stale_head', 1);
  // the history apart from the API's count: one void audit row with the one approval that counted at the void
  expect(voidAudits(target, old.request_id)).toEqual(['stale_head 1']);
  await shownVoid('stale_head');
  await expect(reason).toContainText('Staging has a new head');
  expect(writes).toHaveLength(before);
  // the branch returns to the old head: one whole pass later the void request is not revived
  releasePull(target, user.org, HEAD_1);
  await page.waitForTimeout(FACTS_PASS_MS);
  await shownVoid('stale_head');
  expect(writes).toHaveLength(before);
  expect(await stateOf(old.request_id)).toEqual(['void', 'stale_head', 0, 1]);
  expect(voidAudits(target, old.request_id)).toEqual(['stale_head 1']);

  // a new head of staging: the device proposes anew; the page offers the new request at 0/2
  releasePull(target, user.org, HEAD_2, TREE_2);
  expect((await propose(receiver, origin, target, reader, releaseText(HEAD_2, TREE_2))).seq).toBeGreaterThan(1);
  await go(`/github/DFXswiss/agent/pull/${PULL}`);
  await expect(flow).toHaveAttribute('data-view', 'ready', { timeout: 60_000 });
  await expect(page.locator('[data-testid="release.approve.line"][data-field="head"]')).toContainText(HEAD_2);
  await expect(count).toHaveAttribute('data-count', '0');
  await give.click();
  await expect(count).toHaveAttribute('data-count', '1', { timeout: 30_000 });

  // (5) the trusted configuration becomes unsafe (a file writable by others): the hub trusts nothing and says so; the
  // page keeps the second key's signed approval and offers only to send it again
  const secondGestures = await gestures(page, second!.credential_id);
  unsafeTrust(trustDir);
  await page.waitForTimeout(TRUST_RELOAD_MS);
  await give.click();
  await expect(notice).toHaveAttribute('data-reason', 'trust_unavailable', { timeout: 30_000 });
  await expect(notice).toContainText('cannot read the trusted configuration');
  await expect(count).toHaveAttribute('data-count', '1');
  await expect(give).toHaveCount(0);
  const resend = page.getByTestId('release.approve.resend');
  await expect(resend).toHaveAttribute('data-credential', second!.credential_id);

  // (6) the operator withdraws the first key: the kept approval of the second key, sent again with the same bytes and
  // no new gesture, leaves the request open at 1/2, and the page shows the hub's reason under the count
  trust(trustDir, target, receiver.bareLine, [lineOf(second!)]);
  await page.waitForTimeout(TRUST_RELOAD_MS);
  await resend.click();
  await expect(reason).toBeVisible({ timeout: 30_000 });
  expect(await gestures(page, second!.credential_id)).toBe(secondGestures + 1);
  await expect(count).toHaveAttribute('data-count', '1');
  await expect(count).toHaveAttribute('data-state', 'open');
  const withdrawn = (await approvals()).find((item) => item.state === 'open' && item.approvals.length === 2)!;
  expect(withdrawn.count).toBe(1);
  expect(
    (
      (await api.request('GET', `/v1/workgroups/${wg}/merge-requests`)) as { requests: { number: number }[] }
    ).requests.filter((item) => item.number === PULL),
  ).toHaveLength(0);

  // (6b) the operator allowlists the withdrawn key again, with no gesture of anyone: the hub counts both stored
  // approvals, but restoring trust orders nothing and creates no approval - the request stays open at 2/2 with no merge
  // request, and the page claims no merge, offers no approval and says that the device must propose anew
  const restoredBefore = writes.length;
  trust(trustDir, target, receiver.bareLine, [lineOf(first!), lineOf(second!)]);
  await page.waitForTimeout(TRUST_RELOAD_MS);
  expect(await stateOf(withdrawn.request_id)).toEqual(['open', null, 2, 2]);
  await go(pullPage);
  await expect(flow).toHaveAttribute('data-view', 'ready', { timeout: 60_000 });
  await expect(count).toHaveAttribute('data-state', 'open');
  await expect(count).toHaveAttribute('data-count', '2');
  await expect(page.getByTestId('release.approve.state')).toHaveText(
    'Both approvals are given, but this request was not ordered. The device must propose the release again.',
  );
  await expect(page.getByTestId('release.approve.merge')).toHaveCount(0);
  await expect(give).toHaveCount(0);
  await expect(page.getByTestId('release.approve.resend')).toHaveCount(0);
  expect(writes).toHaveLength(restoredBefore);
  expect(
    (
      (await api.request('GET', `/v1/workgroups/${wg}/merge-requests`)) as { requests: { number: number }[] }
    ).requests.filter((item) => item.number === PULL),
  ).toHaveLength(0);
  // the operator withdraws it once more: back to 1/2, nothing ordered on the way
  trust(trustDir, target, receiver.bareLine, [lineOf(second!)]);
  await page.waitForTimeout(TRUST_RELOAD_MS);
  expect(await stateOf(withdrawn.request_id)).toEqual(['open', 'key_not_allowlisted', 1, 2]);

  // (7) the pull request closes while that request collects: void `not_open`, shown without a write; reopened, it is
  // not revived
  const closedBefore = writes.length;
  pullState(target, user.org, 'closed');
  await voided(withdrawn.request_id, 'not_open', 2);
  // its history: one void audit row; at the void one of its two stored approvals counted (the other key withdrawn)
  expect(voidAudits(target, withdrawn.request_id)).toEqual(['not_open 1']);
  await shownVoid('not_open');
  await expect(reason).toContainText('no longer open');
  expect(writes).toHaveLength(closedBefore);
  pullState(target, user.org, 'open');
  await page.waitForTimeout(FACTS_PASS_MS);
  await shownVoid('not_open');
  expect(await stateOf(withdrawn.request_id)).toEqual(['void', 'not_open', 0, 2]);

  // the operator allowlists the withdrawn key again: the void request's count never rises, no gesture, no order, and
  // the page shows it void, never an active 2/2
  trust(trustDir, target, receiver.bareLine, [lineOf(first!), lineOf(second!)]);
  await page.waitForTimeout(TRUST_RELOAD_MS);
  expect(await stateOf(withdrawn.request_id)).toEqual(['void', 'not_open', 0, 2]);
  expect(voidAudits(target, withdrawn.request_id)).toEqual(['not_open 1']);
  await shownVoid('not_open');
  await expect(count).not.toHaveText(/2\/2/);
  expect(writes).toHaveLength(closedBefore);

  // a third head: a fresh request
  releasePull(target, user.org, HEAD_3, TREE_3);
  expect((await propose(receiver, origin, target, reader, releaseText(HEAD_3, TREE_3))).seq).toBeGreaterThan(2);
  await go(`/github/DFXswiss/agent/pull/${PULL}`);
  await expect(flow).toHaveAttribute('data-view', 'ready', { timeout: 60_000 });
  await expect(page.locator('[data-testid="release.approve.line"][data-field="head"]')).toContainText(HEAD_3);
  await expect(count).toHaveAttribute('data-count', '0');

  // (3) 0/2 -> 1/2 with a lost reply of the mailbox: the identical entry is sent again, no new gesture
  const firstBefore = await gestures(page, first!.credential_id);
  const entries: string[] = [];
  const signatures = `/v1/deploy-targets/${target}/signatures`;
  page.on('request', (request) => {
    if (request.method() === 'POST' && new URL(request.url()).pathname === signatures) {
      entries.push(request.postData() ?? '');
    }
  });
  await page.route(
    (url) => url.pathname === signatures,
    async (route) => {
      await route.fetch();
      await route.abort('failed');
    },
    { times: 1 },
  );
  await give.click();
  await expect(notice).toHaveAttribute('data-kind', 'unclear');
  await expect(count).toHaveAttribute('data-count', '0');
  await page.getByTestId('release.approve.resend').click();
  await expect(count).toHaveAttribute('data-count', '1');
  await expect(notice).toHaveAttribute('data-kind', 'done');
  expect(await gestures(page, first!.credential_id)).toBe(firstBefore + 1);
  expect(entries).toHaveLength(2);
  expect(entries[1]).toBe(entries[0]);

  // (4) 1/2 -> 2/2 with a lost reply of the hub while its state cannot be read either: the same signature is sent
  // again, the hub answers its stored state, the second key counts once
  const secondBefore = await gestures(page, second!.credential_id);
  const bodies: string[] = [];
  page.on('request', (request) => {
    if (request.method() === 'POST' && new URL(request.url()).pathname === approvalsPath) {
      bodies.push(request.postData() ?? '');
    }
  });
  await page.route(
    (url) => url.pathname === approvalsPath && url.search === '',
    async (route) => {
      if (route.request().method() !== 'POST') return route.fallback();
      await route.fetch();
      await route.abort('failed');
    },
    { times: 1 },
  );
  await page.route(
    (url) => url.pathname === approvalsPath && url.search !== '',
    (route) => route.abort('failed'),
    {
      times: 1,
    },
  );
  await give.click();
  await expect(notice).toHaveAttribute('data-kind', 'unclear');
  await page.getByTestId('release.approve.resend').click();
  await expect(count).toHaveAttribute('data-count', '2');
  await expect(count).toHaveAttribute('data-state', 'ordered');
  await expect(page.getByTestId('release.approve.state')).toContainText('the hub merges this pull request now');
  expect(await gestures(page, second!.credential_id)).toBe(secondBefore + 1);
  expect(await gestures(page, first!.credential_id)).toBe(firstBefore + 1);
  expect(bodies).toHaveLength(2);
  expect(bodies[1]).toBe(bodies[0]);

  // exactly one merge request, ordered by the release; the request holds two distinct keys
  const requests = await approvals();
  const current = requests.find((item) => item.state === 'ordered')!;
  expect(current.count).toBe(2);
  expect(new Set(current.approvals.map((item) => item.fingerprint)).size).toBe(2);
  const merges = (await api.request('GET', `/v1/workgroups/${wg}/merge-requests`)) as {
    requests: { number: number; origin: string; base: string }[];
  };
  const release = merges.requests.filter((item) => item.number === PULL);
  expect(release).toHaveLength(1);
  expect([release[0]!.origin, release[0]!.base]).toEqual(['release', 'main']);
  // the requests of the old head and of the closed pull request stayed void with their reasons and approvals; theirs did
  // not count towards the new one
  expect(await stateOf(old.request_id)).toEqual(['void', 'stale_head', 0, 1]);
  expect(await stateOf(withdrawn.request_id)).toEqual(['void', 'not_open', 0, 2]);
  expect(voidAudits(target, old.request_id)).toEqual(['stale_head 1']);
  expect(voidAudits(target, withdrawn.request_id)).toEqual(['not_open 1']);
  expect(requests.filter((item) => item.state === 'ordered')).toHaveLength(1);
  expect(current.approvals).toHaveLength(2);
});
