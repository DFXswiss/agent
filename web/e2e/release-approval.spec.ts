// The one-step production release end to end against the real hub (ADR-1821 on ADR-849's mailbox) with Chromium's
// virtual authenticator, which holds only the passkey the person signs in with: no other key is created. A person with
// a live release grant registers the deploy target agent-core/agent-hub in the workgroup's settings, and a simulated
// receiving device proposes the release of the pull request staging -> main through the hub's device API. On the pull
// request's page the release review and the security review are offered, a start of one shows it as running, and the
// first ten lines of the release text lead to the page of the approval, the only one with its button. There:
// - the passkey is refused while it is not in the trusted allowlist (`key_not_allowlisted`), nothing is ordered;
// - an unsafe trusted configuration is refused (`trust_unavailable`) and the page keeps the signed approval;
// - an approval of a head that was replaced meanwhile is refused (`stale_head`) and orders nothing, and
//   with its next read the page itself locks the old head;
// - the device's next proposal is a new request without an approval;
// - its one approval orders exactly one merge request (origin release);
// - a lost reply of each write (the sealed signature entry, the approval at the hub) is sent again from the page's
//   memory: no second gesture, and exactly one order;
// - afterwards the same passkey signs the person in again.
// A request that collects several approvals, and its voiding in the background, are tested at the hub with a threshold
// of two (`tests/platform/hub/release/`): with one approval no request stays open with a counting approval.
//
// The trusted configuration (allowed_signers with the virtual authenticator's key, device_sig.pub, target) lives only
// in the lane's temporary directory the global setup made and started the test hub with (`--release-trust-fixture-dir`);
// the facts a GitHub reader would keep are written into the lane's database on the superuser connection of
// `AGENT_HUB_TEST_POSTGRES`.
import { generateKeyPairSync } from 'node:crypto';
import type { Page } from '@playwright/test';
import { laneOf, releaseTrustDir } from './fixtures/env.ts';
import { expect, test } from './fixtures/test.ts';
import { addAuthenticator } from './helpers/authenticator.ts';
import { newDevice } from './helpers/director.ts';
import { navigateInApp, onboard } from './helpers/onboard.ts';
import {
  allowedSignersLine,
  b64u,
  fromB64u,
  PULL,
  propose,
  receivingDevice,
  releasePull,
  releaseText,
  trust,
  unsafeTrust,
} from './helpers/release-gate.ts';
import { sendPrompt } from './helpers/tasks.ts';
import { PageUser } from './helpers/user.ts';
import { visit } from './helpers/whiteboard.ts';

const HEAD_1 = '2'.repeat(40);
const HEAD_2 = '4'.repeat(40);
const TREE_2 = '5'.repeat(40);
/** The hub reads the trusted configuration every 30 seconds (`release.trust`). */
const TRUST_RELOAD_MS = 40_000;

type Approval = {
  request_id: string;
  count: number;
  state: string;
  reason?: string | null;
  approvals: { fingerprint: string }[];
};

/** A P-256 point no authenticator of the test holds: the allowlist's only key while the person's is not in it. */
function foreignPoint(): Buffer {
  const { x, y } = generateKeyPairSync('ec', { namedCurve: 'P-256' }).publicKey.export({ format: 'jwk' });
  return Buffer.concat([Buffer.from([4]), fromB64u(x!), fromB64u(y!)]);
}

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

test('the allowlisted sign-in passkey releases once and signs in again; a refused key, a new head and lost replies change nothing else', async ({
  page,
  baseURL,
}) => {
  // about three minutes: the trusted configuration and the facts are read by the hub's own 30-second jobs
  test.setTimeout(420_000);
  const origin = baseURL!;
  const trustDir = releaseTrustDir(laneOf(test.info().project.name));
  await page.addInitScript(COUNT_GESTURES);
  // the person's own authenticator with their sign-in passkey, a device for the task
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

  // the passkey the person signs in with is the key: nothing is created
  await visit(page, `/o/${user.org}/pulls`);
  await page.getByTestId('release.keys.open').click();
  await expect(page.getByTestId('release.keys')).toHaveAttribute('data-step', 'done');
  await expect(page.getByTestId('release.keys')).toHaveAttribute('data-count', '1');
  await page.getByTestId('release.keys.close').click();
  // from here on the app is only navigated inside (a reload signs in again): leave the page and come back to read anew
  const go = async (path: string) => {
    await navigateInApp(page, `/o/${user.org}`);
    await navigateInApp(page, path);
  };
  const listed = (await api.request('GET', '/v1/me/approval-passkeys')) as {
    rp_id: string;
    approval_passkeys: unknown[];
    sign_in_passkeys: { credential_id: string; public_key: string }[];
    sign_in_unusable: number;
  };
  expect([listed.approval_passkeys.length, listed.sign_in_unusable]).toEqual([0, 0]);
  expect(listed.sign_in_passkeys).toHaveLength(1);
  const key = listed.sign_in_passkeys[0]!;
  const line = allowedSignersLine(fromB64u(key.public_key), listed.rp_id);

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

  // the trusted configuration: the target and its device, but another key in the allowlist
  trust(trustDir, target, receiver.bareLine, [allowedSignersLine(foreignPoint(), listed.rp_id)]);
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
  // the first ten lines, and nothing to sign beside the other lists of the page
  await expect(page.getByTestId('release.approve.line')).toHaveCount(10);
  await expect(page.getByTestId('release.approve.first.show-all')).toHaveAttribute('data-total', '13');
  await expect(give).toHaveCount(0);
  await expect(count).toHaveAttribute('data-count', '0');

  // the two reviews of the release beside it (`ui/release/ReleaseReviews.tsx`): both offered to the person with the
  // grant on a phone, a tablet and a desktop; one start is one running task, and the other review stays as it is
  const review = (type: string) => page.locator(`[data-testid="release.reviews.row"][data-type="${type}"]`);
  const size = page.viewportSize()!;
  for (const width of [390, 768, 1440]) {
    await page.setViewportSize({ width, height: 900 });
    for (const type of ['release_review', 'security_review']) {
      await expect(review(type)).toHaveAttribute('data-state', 'not_started');
      await expect(review(type).getByTestId('release.reviews.start')).toBeVisible();
    }
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
  }
  await page.setViewportSize(size);
  await review('release_review').getByTestId('release.reviews.start').click();
  await expect(review('release_review')).toHaveAttribute('data-state', 'running');
  await expect(review('release_review').getByTestId('release.reviews.start')).toHaveCount(0);
  await expect(review('release_review').getByTestId('release.reviews.task')).toBeVisible();
  await expect(review('security_review')).toHaveAttribute('data-state', 'not_started');

  const resend = page.getByTestId('release.approve.resend');
  const signPage = `/github/DFXswiss/agent/pull/${PULL}/release-sign/${user.org}/${wg}`;
  const approvalsPath = `/v1/workgroups/${wg}/release-approvals`;
  const merges = async () =>
    (
      (await api.request('GET', `/v1/workgroups/${wg}/merge-requests`)) as {
        requests: { number: number; origin: string; base: string; head_sha: string }[];
      }
    ).requests.filter((item) => item.number === PULL);

  // the page of the approval: every line of the text alone below the one button
  await navigateInApp(page, signPage);
  await expect(flow).toHaveAttribute('data-view', 'ready', { timeout: 60_000 });
  await expect(page.getByTestId('release.approve.line')).toHaveCount(13);

  // (1) the key is not allowlisted: once the hub read the trusted configuration, it refuses it
  await page.waitForTimeout(TRUST_RELOAD_MS);
  await expect(give).toHaveAttribute('data-credential', key.credential_id);
  await give.click();
  await expect(notice).toHaveAttribute('data-reason', 'key_not_allowlisted', { timeout: 30_000 });
  await expect(notice).toContainText('does not allowlist it');
  await expect(count).toHaveAttribute('data-count', '0');
  expect(await merges()).toHaveLength(0);

  // (2) the operator adds the key's line, but the configuration is unsafe (a file writable by others): the hub trusts
  // nothing and says so; the page keeps the signed approval and offers only to send it again
  trust(trustDir, target, receiver.bareLine, [line]);
  unsafeTrust(trustDir);
  await page.waitForTimeout(TRUST_RELOAD_MS);
  const before = await gestures(page, key.credential_id);
  await give.click();
  await expect(notice).toHaveAttribute('data-reason', 'trust_unavailable', { timeout: 30_000 });
  await expect(notice).toContainText('cannot read the trusted configuration');
  await expect(count).toHaveAttribute('data-count', '0');
  await expect(give).toHaveCount(0);
  await expect(resend).toHaveAttribute('data-credential', key.credential_id);

  // (3) the trust is safe again, then staging gets a new head right after the page read the release (it reads again only
  // every 30 seconds): the approval of the old head, sent again before the page knows the new one, orders nothing
  trust(trustDir, target, receiver.bareLine, [line]);
  releasePull(target, user.org, HEAD_1); // read again meanwhile, as the hub's reader keeps its facts young
  await page.waitForTimeout(TRUST_RELOAD_MS);
  await page.waitForResponse((answer) => new URL(answer.url()).pathname === `/v1/workgroups/${wg}/release-overview`);
  await expect(resend).toBeVisible();
  releasePull(target, user.org, HEAD_2, TREE_2);
  await resend.click();
  await expect(notice).toHaveAttribute('data-reason', 'stale_head', { timeout: 30_000 });
  await expect(notice).toContainText('Staging has a new head');
  expect(await gestures(page, key.credential_id)).toBe(before + 1);
  expect(await merges()).toHaveLength(0);
  expect((await approvals()).filter((item) => item.state === 'ordered')).toHaveLength(0);
  // with its next read the page sees the new head itself and offers no approval of the old one any more
  await expect(page.getByTestId('release.approve.withheld')).toHaveAttribute('data-reason', 'stale_head', {
    timeout: 40_000,
  });
  await expect(give).toHaveCount(0);
  await expect(resend).toHaveCount(0);

  // the device proposes anew; the page offers the new request without an approval
  expect((await propose(receiver, origin, target, reader, releaseText(HEAD_2, TREE_2))).seq).toBeGreaterThan(1);
  await go(signPage);
  await expect(flow).toHaveAttribute('data-view', 'ready', { timeout: 60_000 });
  await expect(page.locator('[data-testid="release.approve.line"][data-field="head"]')).toContainText(HEAD_2);
  await expect(count).toHaveAttribute('data-count', '0');

  // (4) a lost reply of the mailbox: the identical entry is sent again, no new gesture
  const entries: string[] = [];
  const bodies: string[] = [];
  const signatures = `/v1/deploy-targets/${target}/signatures`;
  page.on('request', (request) => {
    if (request.method() !== 'POST') return;
    const path = new URL(request.url()).pathname;
    if (path === signatures) entries.push(request.postData() ?? '');
    if (path === approvalsPath) bodies.push(request.postData() ?? '');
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
  expect(bodies).toHaveLength(0);

  // (5) then a lost reply of the hub while its state cannot be read either: the same signature is sent again, the hub
  // answers its stored state, and the release is ordered once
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
    { times: 1 },
  );
  await resend.click();
  await expect.poll(() => bodies.length).toBe(1);
  await expect(notice).toHaveAttribute('data-kind', 'unclear');
  await resend.click();
  await expect(count).toHaveAttribute('data-state', 'ordered');
  await expect(count).toHaveAttribute('data-count', '1');
  await expect(page.getByTestId('release.approve.state')).toContainText('the hub merges this pull request now');
  expect(await gestures(page, key.credential_id)).toBe(before + 2);
  expect(entries).toHaveLength(2);
  expect(entries[1]).toBe(entries[0]);
  expect(bodies).toHaveLength(2);
  expect(bodies[1]).toBe(bodies[0]);

  // exactly one merge request, ordered by the release at exactly the approved head
  const ordered = (await approvals()).filter((item) => item.state === 'ordered');
  expect(ordered).toHaveLength(1);
  expect([ordered[0]!.count, ordered[0]!.approvals.length]).toEqual([1, 1]);
  const release = await merges();
  expect(release).toHaveLength(1);
  expect([release[0]!.origin, release[0]!.base, release[0]!.head_sha]).toEqual(['release', 'main', HEAD_2]);

  // the same passkey, still the only one, signs in again after a reload
  expect(await platform.credentials()).toHaveLength(1);
  await visit(page, `/o/${user.org}/pulls`);
  await expect(page.getByTestId('pulls.screen')).toBeVisible();
});
