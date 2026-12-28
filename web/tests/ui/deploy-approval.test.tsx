// The approval page of one production deploy request in jsdom (ADR-849 section 7,
// `ui/screens/deploy/DeployApprovalScreen.tsx`) against the simulated deploy-target routes: a malformed address, a
// failed read and "Reload", the request with its lines, compare or commit link and an image's digest, the device's
// status, every refusal in words, two signatures with two keys, a gesture refused on a page read before the request
// expired, one signature with the one passkey the person signs in with, no usable key, a cancelled gesture, a
// refused send, and a send whose answer was lost: found in the mailbox, or kept and sent again with the same bytes.
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { createMemoryRouter, RouterProvider } from 'react-router-dom';
import { afterEach, describe, expect, it } from 'vitest';
import { loadApproval, sign } from '../../src/core/deploy/approval';
import { sealEntry } from '../../src/core/deploy/mailbox';
import { allowedSignersLine, fingerprint, NS_STATUS, skKeyBlob } from '../../src/core/deploy/sshsig';
import { prepareTarget, sealTarget, storeTarget } from '../../src/core/deploy/targets';
import { b64uDecode, b64uEncode } from '../../src/core/encoding/b64u';
import { createI18n } from '../../src/core/i18n';
import { HubError } from '../../src/core/net/signedFetch';
import type { ApprovalKey } from '../../src/core/release/approvalKeys';
import { chooseApprovalKey } from '../../src/core/store/slices/approvalKey';
import { setProfile } from '../../src/core/store/slices/me';
import { I18nProvider } from '../../src/ui/i18n';
import { routes } from '../../src/ui/screens/deploy/routes';
import { AppEnvProvider } from '../../src/ui/shell/context';
import { TargetsHub } from '../core/deploy/targets-hub';
import {
  approvalAuthenticator,
  approvalText,
  BASE,
  COMMIT,
  device,
  header,
  NOW,
  proposal,
  requestIdOf,
} from '../core/deploy/world';
import { T0 } from '../core/log/world';
import { keysAnswer } from '../core/release/key-pages';
import { taskWorld } from '../core/tasks/world';
import { appStandIn } from './app-stand-in';
import { explained } from './explained';

const RP = 'agent.dfx.swiss';
const ORIGIN = 'https://agent.dfx.swiss';
const DIGEST = `sha256:${'a'.repeat(64)}`;

afterEach(() => cleanup());

/** `keys`: how many keys the person has (2); the first `signIn` of them (none) are passkeys they sign in with, the
 *  others dedicated keys. */
async function setup(options: { keys?: number; signIn?: number; unusable?: number } = {}) {
  const t = await taskWorld();
  t.clock.now = NOW;
  setProfile(t.store, { orgs: [{ org_id: t.org, default_wg: t.wg, private: true }] });
  const hub = new TargetsHub(t.client, t.wg, t.me.id);
  const by = await device();
  const prepared = await prepareTarget(
    {
      label: 'Example service',
      repository: 'example-org/service',
      target: 'host-a/api/service',
      deviceSig: by.line,
      deviceKem: b64uEncode(by.kem.publicKey),
      ask: [],
    },
    T0,
  );
  const target = await storeTarget(t.context, t.org, t.wg, await sealTarget(t.context, t.org, t.wg, prepared));
  const auth = await approvalAuthenticator(RP, ORIGIN);
  const keys: { id: string; point: string; kind: ApprovalKey['kind'] }[] = [];
  for (let index = 0; index < (options.keys ?? 2); index += 1) {
    const kind = index < (options.signIn ?? 0) ? 'sign-in' : 'dedicated';
    keys.push({ ...(await auth.add(new Uint8Array([index + 1, 7]))), kind });
  }
  const listed = (kind: ApprovalKey['kind']) =>
    keys
      .filter((key) => key.kind === kind)
      .map((key) => ({ credential_id: key.id, public_key: key.point, created_at: '2026-12-19T08:00:00.000Z' }));
  t.client.on('GET /v1/me/approval-passkeys', (_body, target) =>
    keysAnswer(
      { rpId: RP, signIn: listed('sign-in'), dedicated: listed('dedicated'), unusable: options.unusable ?? 0 },
      target,
    ),
  );
  const propose = async (text = approvalText()) => {
    hub.append(target.id, await proposal(by, target.readerKem, text, { target: target.id }));
    return requestIdOf(text);
  };
  const status = async (text: string) =>
    hub.append(
      target.id,
      await sealEntry(
        header('status', { deployed: '' }, target.id),
        { sig: await by.sign(text, NS_STATUS), text, v: 1 },
        { reader: target.readerKem } as never,
      ),
    );
  const open = (path: string) => {
    const app = appStandIn({ store: t.store, tasks: t.context, client: t.client, userId: t.me.id, config: {} });
    const router = createMemoryRouter(
      routes.map((route) => ({ path: route.path!, element: route.element })),
      { initialEntries: [path] },
    );
    return render(
      <AppEnvProvider value={{ app, credentials: auth.credentials, origin: ORIGIN }}>
        <I18nProvider value={createI18n('en')}>
          <RouterProvider router={router} />
        </I18nProvider>
      </AppEnvProvider>,
    );
  };
  const page = (id: string) => open(`/deploy/${target.id}/${id}`);
  const signatures = `POST /v1/deploy-targets/${target.id}/signatures`;
  const entries = `GET /v1/deploy-targets/${target.id}/entries`;
  /** The sealed signature entry of the person's key `index` over request `id`, as another tab of the person made it
   *  (one gesture of the authenticator); appended to the mailbox by the test where it needs it. */
  const signedBy = async (id: string, index: number) => {
    const raw = keys[index]!;
    const point = b64uDecode(raw.point);
    const key: ApprovalKey = {
      kind: raw.kind,
      credentialId: raw.id,
      createdAt: NOW,
      fingerprint: await fingerprint(skKeyBlob(point, RP)),
      line: allowedSignersLine(point, RP),
      point,
    };
    const { view } = await loadApproval(t.context, target.id, id, ORIGIN);
    return (await sign(t.context, auth.credentials, view, key, RP, ORIGIN)).entry;
  };
  /** Retires the person's key `index`: the hub lists it no more. */
  const retire = (index: number) => keys.splice(index, 1);
  return { t, hub, by, target, auth, keys, propose, status, open, page, signatures, entries, signedBy, retire };
}

const ready = () => waitFor(() => expect(screen.getByTestId('deploy.screen')).toHaveAttribute('data-status', 'ready'));
const count = () => screen.getByTestId('deploy.count');
const notice = () => screen.getByTestId('deploy.notice');
/** The query of each read of the approval keys. */
const keyReads = (made: Awaited<ReturnType<typeof setup>>) =>
  made.t.client.of('GET /v1/me/approval-passkeys').map((call) => call.target.split('?')[1]);
/** The fingerprint that names the person's key `index` on every page. */
const nameOf = (made: Awaited<ReturnType<typeof setup>>, index: number) =>
  fingerprint(skKeyBlob(b64uDecode(made.keys[index]!.point), RP));
const refusals = () => screen.queryAllByTestId('deploy.refusal').map((node) => node.dataset.kind);

describe('the approval page', () => {
  it('says a malformed address in the frame of the error pages', async () => {
    const made = await setup();
    made.open(`/deploy/${made.target.id}/${'A'.repeat(64)}`);
    expect(await screen.findByTestId('deploy.invalid')).toHaveTextContent('This is no deploy request address');
    expect(screen.getByTestId('deploy.home')).toBeVisible();
  });

  it('says a failed read with its code and reads again', async () => {
    const made = await setup();
    const id = await made.propose();
    const route = `GET /v1/deploy-targets/${made.target.id}`;
    const row = made.t.client.routes.get(route)!;
    made.t.client.on(route, () => {
      throw new HubError('forbidden', 403);
    });
    made.page(id);
    // the calm read state: "Loading", then the failure with its reason in words and "Reload"
    expect(screen.getByTestId('deploy.read.loading')).toHaveTextContent('Reading the deploy request');
    await waitFor(() => expect(screen.getByTestId('deploy.read.failed')).toHaveAttribute('data-code', 'forbidden'));
    expect(screen.getByTestId('deploy.read.failed')).toHaveTextContent('The deploy request could not be read:');
    made.t.client.on(route, row);
    fireEvent.click(screen.getByTestId('deploy.read.reload'));
    await ready();
  });

  it('reads the approval keys side by side with the request, not after it', async () => {
    const made = await setup();
    const id = await made.propose();
    const route = `GET /v1/deploy-targets/${made.target.id}`;
    const row = made.t.client.routes.get(route)!;
    let release = () => {};
    const held = new Promise<void>((resolve) => {
      release = resolve;
    });
    made.t.client.on(route, async (body, target) => {
      await held;
      return row(body, target);
    });
    made.page(id);
    await waitFor(() => expect(made.t.client.of('GET /v1/me/approval-passkeys')).toHaveLength(1));
    expect(screen.getByTestId('deploy.screen')).toHaveAttribute('data-status', 'loading');
    release();
    await ready();
  });

  it('shows the request, the compare link, the device status, and takes two signatures with two keys', async () => {
    const made = await setup();
    const id = await made.propose();
    made.page(id);
    await ready();
    expect(screen.getByTestId('deploy.warning')).toHaveTextContent('Production');
    expect(screen.getByTestId('deploy.label')).toHaveTextContent('Example service');
    expect(screen.getByTestId('deploy.compare')).toHaveAttribute(
      'href',
      `https://github.com/example-org/service/compare/${BASE}...${COMMIT}`,
    );
    expect(screen.queryByTestId('deploy.image')).toBeNull();
    expect(screen.getByTestId('deploy.status.none')).toBeVisible();
    expect(count()).toHaveAttribute('data-count', '0');
    expect(screen.queryByTestId('deploy.keys.setup')).toBeNull();
    fireEvent.click(screen.getAllByTestId('deploy.sign.key')[0]!);
    await waitFor(() => expect(count()).toHaveAttribute('data-count', '1'));
    expect(notice()).toHaveAttribute('data-kind', 'signed');
    expect(screen.getByTestId('deploy.sign.second')).toBeVisible();
    expect(screen.getAllByTestId('deploy.key.signed')).toHaveLength(1);
    // the state in words is the calm block, with its tone
    expect(screen.getByTestId('deploy.key.signed')).toHaveAttribute('data-tone', 'good');
    expect(screen.getAllByTestId('deploy.sign.key')).toHaveLength(1);
    fireEvent.click(screen.getByTestId('deploy.sign.key'));
    await waitFor(() => expect(count()).toHaveAttribute('data-count', '2'));
    expect(screen.queryByTestId('deploy.sign.key')).toBeNull();
    expect(screen.queryByTestId('deploy.sign.second')).toBeNull();
    expect(made.hub.signatures).toHaveLength(2);
    expect(made.auth.state.gestures).toBe(2);
    // ten entries per read, the newest first, and each recount asks only for what came after the last one it knows
    const reads = made.t.client.of(made.entries).map((call) => call.target.split('?')[1]);
    expect(reads[0]).toBe(`before=${Number.MAX_SAFE_INTEGER}&limit=10`);
    expect(new Set(reads.slice(1))).toEqual(new Set(['after=1&limit=10', 'after=2&limit=10']));
    // the device's status after "Read again"
    await made.status(
      [
        'dfx-deploy-status-v1',
        'target host-a/api/service',
        'time 2026-12-19T09:30:00Z',
        `deployed ${COMMIT}`,
        `request ${id}`,
        `approved ${id} ${COMMIT} ops=SHA256:x,dev=SHA256:y`,
        '',
      ].join('\n'),
    );
    fireEvent.click(screen.getByTestId('deploy.reload'));
    await waitFor(() => expect(screen.getByTestId('deploy.status.result')).toHaveAttribute('data-kind', 'approved'));
    expect(refusals()).toEqual(['deployed']);
  });

  it('asks each step of a signature only for what came after the last entry the step before it read', async () => {
    const made = await setup();
    const id = await made.propose();
    made.page(id);
    await ready();
    await made.status(
      `dfx-deploy-status-v1\ntarget host-a/api/service\ntime 2026-12-19T09:30:00Z\ndeployed ${BASE}\nrequest none\n`,
    );
    fireEvent.click(screen.getAllByTestId('deploy.sign.key')[0]!);
    await waitFor(() => expect(count()).toHaveAttribute('data-count', '1'));
    // the status is read once, before the passkey step; the reads after it start behind it
    const reads = made.t.client.of(made.entries).map((call) => call.target.split('?')[1]);
    expect(reads.slice(1)).toEqual(['after=1&limit=10', 'after=2&limit=10', 'after=2&limit=10']);
  });

  it('shows an image with its digest, the commit link of a first deploy, and no revision line', async () => {
    const made = await setup();
    const id = await made.propose(approvalText({ base: 'none' }, [`image example-org/service@${DIGEST}`]));
    await made.status(
      [
        'dfx-deploy-status-v1',
        'target host-a/api/service',
        'time 2026-12-19T09:30:00Z',
        'deployed none',
        'request none',
        '',
      ].join('\n'),
    );
    made.page(id);
    await ready();
    expect(screen.getByTestId('deploy.commit')).toHaveAttribute(
      'href',
      `https://github.com/example-org/service/commit/${COMMIT}`,
    );
    expect(screen.queryByTestId('deploy.compare')).toBeNull();
    expect(screen.getByTestId('deploy.image')).toHaveTextContent(DIGEST);
    expect(screen.getByTestId('deploy.image')).toHaveTextContent('Your signature confirms this image digest');
    expect(screen.getByTestId('deploy.screen')).not.toHaveTextContent('org.opencontainers.image.revision');
    expect(screen.getByTestId('deploy.status.silent')).toBeVisible();
  });

  it('names each reason it refuses signing for, and shows the raw text the gate refuses', async () => {
    const made = await setup();
    const text = approvalText({ branch: 'develop' });
    const id = await made.propose(text);
    made.page(id);
    await ready();
    expect(refusals()).toEqual(['text']);
    expect(screen.getByTestId('deploy.refusal')).toHaveAttribute('data-reason', 'environment_branch');
    expect(screen.getByTestId('deploy.refusal')).toHaveTextContent('environment and branch do not match');
    expect(screen.getByTestId('deploy.raw')).toHaveTextContent('branch develop');
    expect(screen.queryByTestId('deploy.sign.key')).toBeNull();
    cleanup();
    made.page('b'.repeat(64));
    await ready();
    expect(refusals()).toEqual(['not_found']);
  });

  it('withholds signing while the read of the mailbox stopped before it had everything of the request', async () => {
    const made = await setup();
    const id = await made.propose();
    const [own] = made.hub.entries.get(made.target.id)!;
    // the proposal on the first page, then always one more page of the time it was made in
    made.t.client.on(made.entries, (_body, target) => {
      const before = Number(new URLSearchParams(target.split('?')[1]).get('before'));
      if (before > 1000) return { entries: [{ ...own!, seq: 1000 }], more: true, next: 1000 };
      const filler = { entry: { header: { kind: 'status' } }, received: '2026-12-19T09:00:05.000Z', seq: before - 1 };
      return { entries: [filler], more: true, next: before - 1 };
    });
    made.page(id);
    await ready();
    expect(refusals()).toContain('cut');
    expect(screen.queryByTestId('deploy.sign.key')).toBeNull();
  });

  it('signs nothing when the request expired after the page was read, and says why', async () => {
    const made = await setup();
    const id = await made.propose();
    made.page(id);
    await ready();
    made.t.clock.now = Date.UTC(2026, 11, 21);
    fireEvent.click(screen.getAllByTestId('deploy.sign.key')[0]!);
    await waitFor(() => expect(refusals()).toEqual(['expired']));
    expect(made.auth.state.gestures).toBe(0);
    expect(screen.queryByTestId('deploy.sign.key')).toBeNull();
    expect(made.hub.signatures).toHaveLength(0);
  });

  it('stores nothing when the device proposed a newer request while the passkey step ran', async () => {
    const made = await setup();
    const id = await made.propose();
    made.page(id);
    await ready();
    const get = made.auth.credentials.get;
    made.auth.credentials.get = async (options) => {
      const answer = await get(options);
      await made.propose(approvalText({ commit: 'e'.repeat(40) }));
      return answer;
    };
    fireEvent.click(screen.getAllByTestId('deploy.sign.key')[0]!);
    await waitFor(() => expect(refusals()).toEqual(['superseded']));
    expect(made.auth.state.gestures).toBe(1);
    expect(made.hub.signatures).toHaveLength(0);
    expect(screen.queryByTestId('deploy.sign.key')).toBeNull();
  });

  it('lists the first ten keys in their order, two at rest, and links every key with "Show all"', async () => {
    const made = await setup({ keys: 12 });
    const id = await made.propose();
    // the first key signed in another tab: it stays first and is shown as signed
    made.hub.append(made.target.id, await made.signedBy(id, 0));
    made.page(id);
    await ready();
    expect(keyReads(made)).toEqual(['limit=10']);
    expect(screen.getAllByTestId('deploy.keys.item')).toHaveLength(2);
    expect(screen.getAllByTestId('deploy.key')[0]).toHaveAttribute('data-state', 'signed');
    // every button has the same words: the fingerprint says which key it asks for
    const signs = screen.getAllByTestId('deploy.sign.key')[0];
    expect(signs).toHaveTextContent('Sign with this key');
    expect(signs).toHaveAccessibleDescription(`Only for approvals: ${await nameOf(made, 1)}`);
    const toggle = screen.getByTestId('deploy.keys.rest.toggle');
    expect(toggle).toHaveTextContent('8 more approval keys');
    // "Show all" stands beside the toggle, visible while the rest is closed (C3)
    expect(screen.getByTestId('deploy.keys.rest')).toHaveAttribute('data-open', 'false');
    const all = screen.getByTestId('deploy.keys.all');
    expect(all).toBeVisible();
    expect(all).toHaveTextContent(/^Show all$/);
    expect(all).toHaveAttribute('href', `/deploy/${made.target.id}/${id}/keys`);
    fireEvent.click(toggle);
    expect(screen.getAllByTestId('deploy.keys.rest.list.item')).toHaveLength(8);
    expect(screen.getAllByTestId('deploy.key')).toHaveLength(10);
    // the sub-page lists every key, the first as signed, and the last signs this request from there
    fireEvent.click(all);
    await waitFor(() => expect(screen.getAllByTestId('deploy.all.rows')).toHaveLength(1));
    await waitFor(() => expect(screen.getAllByTestId('deploy.key')).toHaveLength(12));
    expect(screen.getAllByTestId('deploy.key')[0]).toHaveAttribute('data-state', 'signed');
    // every key with the line an operator adds to the target's allowlist
    expect(screen.getAllByTestId('deploy.all.line')).toHaveLength(12);
    expect(screen.getAllByTestId('deploy.all.line')[11]).toHaveTextContent('sk-ecdsa-sha2-nistp256@openssh.com');
    expect(screen.getByTestId('deploy.count')).toHaveAttribute('data-count', '1');
    expect(explained('deploy.count.info')).toContain('The device counts only the keys on its own list');
    expect(explained('deploy.count.info')).toContain('You can give both signatures yourself');
    // no key signs a text that is not shown above it: the warning and every line of the request precede each button
    expect(screen.getByTestId('deploy.warning')).toBeVisible();
    const what = screen.getByTestId('deploy.lines.what');
    const when = screen.getByTestId('deploy.lines.when');
    expect(what).toHaveTextContent(`commit${COMMIT}`);
    expect(when).toHaveTextContent('nonce');
    const status = screen.getByTestId('deploy.status');
    for (const button of screen.getAllByTestId('deploy.sign.key')) {
      expect(when.compareDocumentPosition(button) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
      expect(status.compareDocumentPosition(button) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    }
    const last = screen.getAllByTestId('deploy.sign.key').at(-1)!;
    const lastName = `Only for approvals: ${await nameOf(made, 11)}`;
    expect(last).toHaveAccessibleDescription(lastName);
    fireEvent.click(last);
    await waitFor(() => expect(count()).toHaveAttribute('data-count', '2'));
    expect(made.hub.signatures).toHaveLength(1);
    expect(notice()).toHaveAttribute('data-kind', 'signed');
    expect(screen.getByTestId('deploy.all.back')).toHaveAttribute('href', `/deploy/${made.target.id}/${id}`);
    // back on the page, that key stands before the first nine under the same name: the page knows that it signed
    fireEvent.click(screen.getByTestId('deploy.all.back'));
    await waitFor(() => expect(screen.getAllByTestId('deploy.keys.item')).toHaveLength(2));
    await waitFor(() => expect(keyReads(made).at(-1)).toBe(`limit=10&first=${made.keys[11]!.id}`));
    await waitFor(() => expect(screen.getAllByTestId('deploy.key')[0]).toHaveTextContent(lastName));
    expect(screen.getAllByTestId('deploy.key')[0]).toHaveAttribute('data-state', 'signed');
    expect(screen.getAllByTestId('deploy.key')[1]).toHaveTextContent(await nameOf(made, 0));
    expect(screen.getByTestId('deploy.keys.all')).toHaveTextContent(/^Show all$/);
  });

  it("keeps the hub's order on the sub-page of keys and sorts by fingerprint when asked", async () => {
    const made = await setup({ keys: 5, signIn: 2 });
    made.open(`/deploy/${made.target.id}/${await made.propose()}/keys`);
    await waitFor(() => expect(screen.getAllByTestId('deploy.key')).toHaveLength(5));
    const ids = () => screen.getAllByTestId('deploy.key').map((row) => row.dataset.credential);
    const named = await Promise.all(made.keys.map(async ({ id }, index) => ({ id, name: await nameOf(made, index) })));
    expect(ids()).toEqual(named.map((key) => key.id));
    fireEvent.change(screen.getByTestId('deploy.all.sort'), { target: { value: 'fingerprint' } });
    const sorted = [...named].sort((a, b) => a.name.localeCompare(b.name, 'en')).map((key) => key.id);
    await waitFor(() => expect(ids()).toEqual(sorted));
    fireEvent.change(screen.getByTestId('deploy.all.sort'), { target: { value: 'hub' } });
    await waitFor(() => expect(ids()).toEqual(named.map((key) => key.id)));
  });

  it('offers a key chosen in the full list first, under the name it has there', async () => {
    const made = await setup({ keys: 23, signIn: 23 });
    chooseApprovalKey(made.t.store, made.keys[22]!.id);
    made.page(await made.propose());
    await ready();
    expect(keyReads(made)).toEqual([`limit=10&first=${made.keys[22]!.id}`]);
    const [first, second] = screen.getAllByTestId('deploy.sign.key');
    expect(first).toHaveAccessibleDescription(`Sign-in passkey: ${await nameOf(made, 22)}`);
    expect(second).toHaveAccessibleDescription(`Sign-in passkey: ${await nameOf(made, 0)}`);
    fireEvent.click(screen.getAllByTestId('deploy.sign.key')[0]!);
    await waitFor(() => expect(count()).toHaveAttribute('data-count', '1'));
    expect(made.hub.signatures).toHaveLength(1);
  });

  it.each([
    ['a cancelled confirmation', 'cancelled'],
    ['a failed pre-check', 'forbidden'],
    ['a request expired since', 'expired'],
    ['a refused send', 'event_conflict'],
  ])('keeps the key chosen before after %s on the sub-page of keys', async (_, end) => {
    const made = await setup({ keys: 3 });
    const id = await made.propose();
    const chosen = () => made.t.store.getState().approvalKey.chosen;
    chooseApprovalKey(made.t.store, made.keys[1]!.id);
    made.open(`/deploy/${made.target.id}/${id}/keys`);
    await waitFor(() => expect(screen.getAllByTestId('deploy.sign.key')).toHaveLength(3));
    const refuse = (route: string, code: string, status: number) =>
      made.t.client.on(route, () => {
        throw new HubError(code, status);
      });
    if (end === 'cancelled') made.auth.state.refuse = 'NotAllowedError';
    if (end === 'forbidden') refuse(made.entries, end, 403);
    if (end === 'expired') made.t.clock.now = Date.UTC(2026, 11, 21);
    if (end === 'event_conflict') refuse(made.signatures, end, 409);
    fireEvent.click(screen.getAllByTestId('deploy.sign.key')[2]!);
    if (end === 'expired') await waitFor(() => expect(refusals()).toEqual(['expired']));
    else if (end === 'cancelled') await waitFor(() => expect(notice()).toHaveAttribute('data-kind', end));
    else await waitFor(() => expect(notice()).toHaveAttribute('data-code', end));
    expect(chosen()).toBe(made.keys[1]!.id);
    expect(made.hub.signatures).toHaveLength(0);
  });

  it('chooses the key of the sub-page only once the mailbox holds its signature', async () => {
    const made = await setup({ keys: 3 });
    const id = await made.propose();
    const chosen = () => made.t.store.getState().approvalKey.chosen;
    chooseApprovalKey(made.t.store, made.keys[1]!.id);
    const take = made.t.client.routes.get(made.signatures)!;
    made.t.client.on(made.signatures, () => {
      throw new Error('network');
    });
    made.open(`/deploy/${made.target.id}/${id}/keys`);
    await waitFor(() => expect(screen.getAllByTestId('deploy.sign.key')).toHaveLength(3));
    fireEvent.click(screen.getAllByTestId('deploy.sign.key')[2]!);
    await waitFor(() => expect(screen.getByTestId('deploy.resend')).toBeEnabled());
    expect(chosen()).toBe(made.keys[1]!.id);
    made.t.client.on(made.signatures, take);
    fireEvent.click(screen.getByTestId('deploy.resend'));
    await waitFor(() => expect(notice()).toHaveAttribute('data-kind', 'signed'));
    expect(chosen()).toBe(made.keys[2]!.id);
  });

  it('chooses the key of the sub-page when the mailbox holds its signature after an unclear answer', async () => {
    const made = await setup({ keys: 3 });
    const id = await made.propose();
    const chosen = () => made.t.store.getState().approvalKey.chosen;
    chooseApprovalKey(made.t.store, made.keys[1]!.id);
    const store = made.t.client.routes.get(made.signatures)!;
    made.t.client.on(made.signatures, (body, target) => {
      store(body, target);
      throw new HubError('unavailable', 503);
    });
    made.open(`/deploy/${made.target.id}/${id}/keys`);
    await waitFor(() => expect(screen.getAllByTestId('deploy.sign.key')).toHaveLength(3));
    fireEvent.click(screen.getAllByTestId('deploy.sign.key')[2]!);
    await waitFor(() => expect(notice()).toHaveAttribute('data-kind', 'signed'));
    expect(screen.queryByTestId('deploy.resend')).toBeNull();
    expect(chosen()).toBe(made.keys[2]!.id);
  });

  it('chooses the key of the sub-page when "Send again" finds its signature in the mailbox', async () => {
    const made = await setup({ keys: 3 });
    const id = await made.propose();
    const chosen = () => made.t.store.getState().approvalKey.chosen;
    chooseApprovalKey(made.t.store, made.keys[1]!.id);
    const store = made.t.client.routes.get(made.signatures)!;
    const read = made.t.client.routes.get(made.entries)!;
    made.t.client.on(made.signatures, (body, target) => {
      // stored, but the answer is lost and the mailbox cannot be read right after
      store(body, target);
      made.t.client.on(made.entries, () => {
        throw new HubError('unavailable', 503);
      });
      throw new Error('network');
    });
    made.open(`/deploy/${made.target.id}/${id}/keys`);
    await waitFor(() => expect(screen.getAllByTestId('deploy.sign.key')).toHaveLength(3));
    fireEvent.click(screen.getAllByTestId('deploy.sign.key')[2]!);
    await waitFor(() => expect(screen.getByTestId('deploy.resend')).toBeEnabled());
    expect(chosen()).toBe(made.keys[1]!.id);
    made.t.client.on(made.entries, read);
    fireEvent.click(screen.getByTestId('deploy.resend'));
    await waitFor(() => expect(notice()).toHaveAttribute('data-kind', 'signed'));
    expect(chosen()).toBe(made.keys[2]!.id);
    // found there, not sent a second time
    expect(made.t.client.of(made.signatures)).toHaveLength(1);
  });

  it('opens the rest in place without "Show all" while the person has at most ten keys', async () => {
    const made = await setup({ keys: 3 });
    made.page(await made.propose());
    await ready();
    fireEvent.click(screen.getByTestId('deploy.keys.rest.toggle'));
    expect(screen.getAllByTestId('deploy.keys.rest.list.item')).toHaveLength(1);
    expect(screen.queryByTestId('deploy.keys.all')).toBeNull();
  });

  it('says on the sub-page of keys a failed read, no key, a refusal and a send to repeat', async () => {
    const made = await setup({ keys: 2 });
    const id = await made.propose();
    const route = `GET /v1/deploy-targets/${made.target.id}`;
    const row = made.t.client.routes.get(route)!;
    made.t.client.on(route, () => {
      throw new HubError('forbidden', 403);
    });
    made.open(`/deploy/${made.target.id}/${id}/keys`);
    await waitFor(() => expect(screen.getByTestId('deploy.read.failed')).toHaveAttribute('data-code', 'forbidden'));
    made.t.client.on(route, row);
    made.t.client.on(made.signatures, () => {
      throw new Error('network');
    });
    fireEvent.click(screen.getByTestId('deploy.read.reload'));
    await waitFor(() => expect(screen.getAllByTestId('deploy.sign.key')).toHaveLength(2));
    fireEvent.click(screen.getAllByTestId('deploy.sign.key')[0]!);
    await waitFor(() => expect(screen.getByTestId('deploy.resend')).toBeEnabled());
    expect(notice()).toHaveAttribute('data-kind', 'unclear');
    made.t.clock.now = Date.UTC(2026, 11, 21);
    fireEvent.click(screen.getByTestId('deploy.resend'));
    await waitFor(() => expect(refusals()).toEqual(['expired']));
    expect(screen.queryByTestId('deploy.resend')).toBeNull();
    cleanup();
    const none = await setup({ keys: 0 });
    none.open(`/deploy/${none.target.id}/${await none.propose()}/keys`);
    expect(await screen.findByTestId('deploy.all.empty')).toHaveTextContent(
      'You have no active passkey that can approve.',
    );
    // with passkeys that cannot approve the reason is the one of the page itself
    cleanup();
    const unusable = await setup({ keys: 0, unusable: 1 });
    unusable.open(`/deploy/${unusable.target.id}/${await unusable.propose()}/keys`);
    expect(await screen.findByTestId('deploy.all.empty')).toHaveTextContent('passkey of the type ES256');
  });

  it('says on the sub-page how many keys are read so far, and never over a failed read', async () => {
    const made = await setup({ keys: 101 });
    const id = await made.propose();
    const route = 'GET /v1/me/approval-passkeys';
    const list = made.t.client.routes.get(route)!;
    // each page of the keys waits until the test lets it go
    const pages: (() => void)[] = [];
    made.t.client.on(route, (body, at) => new Promise((resolve) => void pages.push(() => resolve(list(body, at)))));
    made.open(`/deploy/${made.target.id}/${id}/keys`);
    await waitFor(() => expect(pages).toHaveLength(1));
    expect(screen.getByTestId('deploy.read.loading')).toHaveTextContent('Reading the deploy request');
    await act(async () => pages[0]!());
    await waitFor(() =>
      expect(screen.getByTestId('deploy.read.loading')).toHaveTextContent('Reading your approval keys… (100 so far)'),
    );
    await waitFor(() => expect(pages).toHaveLength(2));
    await act(async () => pages[1]!());
    await waitFor(() => expect(screen.getByTestId('deploy.all.count')).toHaveAttribute('data-count', '101'));
    cleanup();
    made.t.client.on(`GET /v1/deploy-targets/${made.target.id}`, () => {
      throw new HubError('forbidden', 403);
    });
    made.open(`/deploy/${made.target.id}/${id}/keys`);
    await waitFor(() => expect(screen.getByTestId('deploy.read.failed')).toHaveAttribute('data-code', 'forbidden'));
    await waitFor(() => expect(pages).toHaveLength(3));
    await act(async () => pages[2]!());
    await waitFor(() => expect(pages).toHaveLength(4));
    expect(screen.getByTestId('deploy.read.failed')).toHaveAttribute('data-code', 'forbidden');
    expect(screen.queryByTestId('deploy.read.loading')).toBeNull();
  });

  it('takes one signature with the one passkey the person signs in with, and asks for no second key', async () => {
    const made = await setup({ keys: 1, signIn: 1 });
    made.page(await made.propose());
    await ready();
    expect(screen.queryByTestId('deploy.keys.setup')).toBeNull();
    expect(screen.queryByTestId('release.keys')).toBeNull();
    expect(screen.queryByTestId('deploy.sign.second')).toBeNull();
    expect(screen.getByTestId('deploy.key')).toHaveTextContent('Sign-in passkey: SHA256:');
    expect(screen.getByTestId('deploy.sign.key')).toHaveTextContent('Sign with your passkey');
    fireEvent.click(screen.getByTestId('deploy.sign.key'));
    await waitFor(() => expect(count()).toHaveAttribute('data-count', '1'));
    expect(notice()).toHaveAttribute('data-kind', 'signed');
    expect(made.auth.state.gestures).toBe(1);
    expect(made.hub.signatures).toHaveLength(1);
    // the second signature may come from another person: the page says so and demands nothing
    expect(screen.getByTestId('deploy.sign.second')).toHaveTextContent('from another person or from another key');
    expect(screen.queryByTestId('deploy.sign.key')).toBeNull();
    expect(screen.queryByTestId('deploy.keys.setup')).toBeNull();
    // the keys stay closed in reach, with the quiet way to a separate one
    expect(screen.getByTestId('deploy.keys.details')).toHaveAttribute('data-open', 'false');
    fireEvent.click(screen.getByTestId('deploy.keys.details.toggle'));
    await waitFor(() => expect(screen.getByTestId('release.keys')).toHaveAttribute('data-step', 'done'));
    expect(screen.getByTestId('release.keys.further')).toBeVisible();
    // the page lists each key once: the operator's lines are on the sub-page, one link away
    expect(screen.queryByTestId('release.keys.details')).toBeNull();
    expect(screen.getAllByText(await nameOf(made, 0), { exact: false })).toHaveLength(1);
    const lines = screen.getByTestId('release.keys.lines');
    expect(lines.getAttribute('href')).toMatch(new RegExp(`^/deploy/${made.target.id}/[0-9a-f]{64}/keys$`));
  });

  it('offers the sign-in passkeys before the dedicated keys and names the kind of each', async () => {
    const made = await setup({ keys: 2, signIn: 1 });
    made.page(await made.propose());
    await ready();
    const [first, second] = screen.getAllByTestId('deploy.key');
    expect(first).toHaveTextContent(`Sign-in passkey: ${await nameOf(made, 0)}`);
    expect(second).toHaveTextContent(`Only for approvals: ${await nameOf(made, 1)}`);
  });

  it('says why no key can approve, and offers a key the inline read finds without reading the page again', async () => {
    const unusable = await setup({ keys: 0, unusable: 1 });
    unusable.page(await unusable.propose());
    await waitFor(() => expect(screen.getByTestId('deploy.keys.setup')).toHaveTextContent('passkey of the type ES256'));
    expect(screen.queryByTestId('deploy.keys.details')).toBeNull();
    cleanup();
    const made = await setup({ keys: 1 });
    const id = await made.propose();
    // the page's first read finds no key, every later read one (it was just created inline)
    const list = made.t.client.routes.get('GET /v1/me/approval-passkeys')!;
    let reads = 0;
    made.t.client.on('GET /v1/me/approval-passkeys', (body, target) => {
      reads += 1;
      const answer = list(body, target) as { approval_passkeys: unknown[] };
      return reads === 1 ? { ...answer, approval_passkeys: [] } : answer;
    });
    // storing the target in `setup` read it once already: only the page's own reads count
    const target = `GET /v1/deploy-targets/${made.target.id}`;
    const before = made.t.client.of(target).length;
    made.page(id);
    await waitFor(() => expect(screen.getAllByTestId('deploy.sign.key')).toHaveLength(1));
    expect(screen.queryByTestId('deploy.keys.setup')).toBeNull();
    expect(reads).toBe(2);
    expect(made.t.client.of(target)).toHaveLength(before + 1);
  });

  it('says a cancelled gesture and a refused send', async () => {
    const made = await setup();
    const id = await made.propose();
    made.page(id);
    await ready();
    made.auth.state.refuse = 'NotAllowedError';
    fireEvent.click(screen.getAllByTestId('deploy.sign.key')[0]!);
    await waitFor(() => expect(notice()).toHaveAttribute('data-kind', 'cancelled'));
    made.t.client.on(made.signatures, () => {
      throw new HubError('event_conflict', 409);
    });
    fireEvent.click(screen.getAllByTestId('deploy.sign.key')[0]!);
    await waitFor(() => expect(notice()).toHaveAttribute('data-code', 'event_conflict'));
    expect(screen.queryByTestId('deploy.resend')).toBeNull();
    // a failed read at the gesture says its code; nothing is signed
    made.t.client.on(made.entries, () => {
      throw new HubError('forbidden', 403);
    });
    const gestures = made.auth.state.gestures;
    fireEvent.click(screen.getAllByTestId('deploy.sign.key')[0]!);
    await waitFor(() => expect(notice()).toHaveAttribute('data-code', 'forbidden'));
    expect(made.auth.state.gestures).toBe(gestures);
  });

  it('counts a signature whose answer was lost once the mailbox holds it', async () => {
    const made = await setup();
    const id = await made.propose();
    const store = made.t.client.routes.get(made.signatures)!;
    made.t.client.on(made.signatures, (body, target) => {
      store(body, target);
      throw new HubError('unavailable', 503);
    });
    made.page(id);
    await ready();
    fireEvent.click(screen.getAllByTestId('deploy.sign.key')[0]!);
    await waitFor(() => expect(count()).toHaveAttribute('data-count', '1'));
    expect(notice()).toHaveAttribute('data-kind', 'signed');
    expect(screen.queryByTestId('deploy.resend')).toBeNull();
  });

  it('offers no approval passkey retired after the page was read', async () => {
    const made = await setup();
    const id = await made.propose();
    made.page(id);
    await ready();
    const { id: retired } = made.keys[0]!;
    made.retire(0);
    fireEvent.click(screen.getAllByTestId('deploy.sign.key')[0]!);
    await waitFor(() => expect(screen.getAllByTestId('deploy.key')).toHaveLength(1));
    // the hub is asked for exactly this key, and then for the list again
    expect(keyReads(made)).toEqual(['limit=10', `limit=1&first=${retired}`, 'limit=10']);
    expect(made.auth.state.gestures).toBe(0);
    expect(made.hub.signatures).toHaveLength(0);
  });

  it('starts no passkey step for a key that signed in another tab after the page was read', async () => {
    const made = await setup();
    const id = await made.propose();
    const entry = await made.signedBy(id, 0);
    made.page(id);
    await ready();
    const gestures = made.auth.state.gestures;
    made.hub.append(made.target.id, entry);
    fireEvent.click(screen.getAllByTestId('deploy.sign.key')[0]!);
    await waitFor(() => expect(count()).toHaveAttribute('data-count', '1'));
    await waitFor(() => expect(screen.getByTestId('deploy.reload')).toBeEnabled());
    // the page stops before the passkey step: no refusal of `sign` reaches the person as an error
    expect(screen.queryByTestId('deploy.notice')).toBeNull();
    expect(made.auth.state.gestures).toBe(gestures);
    expect(made.hub.signatures).toHaveLength(0);
  });

  it('stores nothing when the key signed in another tab during the passkey step', async () => {
    const made = await setup();
    const id = await made.propose();
    const entry = await made.signedBy(id, 0);
    made.page(id);
    await ready();
    const gestures = made.auth.state.gestures;
    const get = made.auth.credentials.get;
    made.auth.credentials.get = async (options) => {
      const answer = await get(options);
      made.hub.append(made.target.id, entry);
      return answer;
    };
    fireEvent.click(screen.getAllByTestId('deploy.sign.key')[0]!);
    await waitFor(() => expect(count()).toHaveAttribute('data-count', '1'));
    expect(made.auth.state.gestures).toBe(gestures + 1);
    expect(made.hub.signatures).toHaveLength(0);
  });

  it('stores nothing when the key was retired during the passkey step', async () => {
    const made = await setup();
    const id = await made.propose();
    made.page(id);
    await ready();
    const get = made.auth.credentials.get;
    made.auth.credentials.get = async (options) => {
      const answer = await get(options);
      made.retire(0);
      return answer;
    };
    fireEvent.click(screen.getAllByTestId('deploy.sign.key')[0]!);
    await waitFor(() => expect(screen.getAllByTestId('deploy.key')).toHaveLength(1));
    await waitFor(() => expect(screen.getByTestId('deploy.reload')).toBeEnabled());
    expect(made.auth.state.gestures).toBe(1);
    expect(made.hub.signatures).toHaveLength(0);
    expect(count()).toHaveAttribute('data-count', '0');
  });

  it('drops a kept signature on "Send again" when its key was retired meanwhile', async () => {
    const made = await setup();
    const id = await made.propose();
    made.t.client.on(made.signatures, () => {
      throw new Error('network');
    });
    made.page(id);
    await ready();
    fireEvent.click(screen.getAllByTestId('deploy.sign.key')[0]!);
    await waitFor(() => expect(screen.getByTestId('deploy.resend')).toBeEnabled());
    made.retire(0);
    fireEvent.click(screen.getByTestId('deploy.resend'));
    await waitFor(() => expect(screen.queryByTestId('deploy.resend')).toBeNull());
    // the request is still offered; only the other key is
    expect(refusals()).toEqual([]);
    expect(screen.getAllByTestId('deploy.key')).toHaveLength(1);
    expect(made.t.client.of(made.signatures)).toHaveLength(1);
    expect(made.auth.state.gestures).toBe(1);
  });

  it('drops a kept signature instead of sending it again once the request expired', async () => {
    const made = await setup();
    const id = await made.propose();
    made.t.client.on(made.signatures, () => {
      throw new Error('network');
    });
    made.page(id);
    await ready();
    fireEvent.click(screen.getAllByTestId('deploy.sign.key')[0]!);
    await waitFor(() => expect(screen.getByTestId('deploy.resend')).toBeEnabled());
    made.t.clock.now = Date.UTC(2026, 11, 21);
    // read again: the request expired, "Send again" is no longer offered
    fireEvent.click(screen.getByTestId('deploy.reload'));
    await waitFor(() => expect(refusals()).toEqual(['expired']));
    expect(screen.queryByTestId('deploy.resend')).toBeNull();
    expect(made.t.client.of(made.signatures)).toHaveLength(1);
  });

  it('drops a kept signature on "Send again" when the request expired meanwhile', async () => {
    const made = await setup();
    const id = await made.propose();
    made.t.client.on(made.signatures, () => {
      throw new Error('network');
    });
    made.page(id);
    await ready();
    fireEvent.click(screen.getAllByTestId('deploy.sign.key')[0]!);
    await waitFor(() => expect(screen.getByTestId('deploy.resend')).toBeEnabled());
    made.t.clock.now = Date.UTC(2026, 11, 21);
    fireEvent.click(screen.getByTestId('deploy.resend'));
    await waitFor(() => expect(refusals()).toEqual(['expired']));
    expect(screen.queryByTestId('deploy.resend')).toBeNull();
    expect(made.t.client.of(made.signatures)).toHaveLength(1);
  });

  it('sends nothing on "Send again" once the mailbox holds the kept signature', async () => {
    const made = await setup();
    const id = await made.propose();
    const store = made.t.client.routes.get(made.signatures)!;
    const read = made.t.client.routes.get(made.entries)!;
    made.t.client.on(made.signatures, (body, target) => {
      // stored, but the answer is lost and the mailbox cannot be read right after
      store(body, target);
      made.t.client.on(made.entries, () => {
        throw new HubError('unavailable', 503);
      });
      throw new Error('network');
    });
    made.page(id);
    await ready();
    fireEvent.click(screen.getAllByTestId('deploy.sign.key')[0]!);
    await waitFor(() => expect(screen.getByTestId('deploy.resend')).toBeEnabled());
    made.t.client.on(made.entries, read);
    fireEvent.click(screen.getByTestId('deploy.resend'));
    await waitFor(() => expect(count()).toHaveAttribute('data-count', '1'));
    expect(notice()).toHaveAttribute('data-kind', 'signed');
    expect(screen.queryByTestId('deploy.resend')).toBeNull();
    expect(made.t.client.of(made.signatures)).toHaveLength(1);
  });

  it('keeps a signature on "Send again" while nothing can be read', async () => {
    const made = await setup();
    const id = await made.propose();
    made.t.client.on(made.signatures, () => {
      throw new Error('network');
    });
    made.page(id);
    await ready();
    fireEvent.click(screen.getAllByTestId('deploy.sign.key')[0]!);
    await waitFor(() => expect(screen.getByTestId('deploy.resend')).toBeEnabled());
    made.t.client.on(made.entries, () => {
      throw new HubError('unavailable', 503);
    });
    fireEvent.click(screen.getByTestId('deploy.resend'));
    // the click clears the notice; the failed read sets it again
    await waitFor(() => expect(notice()).toHaveAttribute('data-kind', 'unclear'));
    await waitFor(() => expect(screen.getByTestId('deploy.resend')).toBeEnabled());
    expect(made.t.client.of(made.entries).length).toBeGreaterThan(0);
    expect(made.t.client.of(made.signatures)).toHaveLength(1);
  });

  it('keeps a signature whose send is unclear while the readable mailbox does not hold it', async () => {
    const made = await setup();
    const id = await made.propose();
    made.t.client.on(made.signatures, () => {
      throw new Error('network');
    });
    made.page(id);
    await ready();
    fireEvent.click(screen.getAllByTestId('deploy.sign.key')[0]!);
    await waitFor(() => expect(screen.getByTestId('deploy.resend')).toBeVisible());
    expect(notice()).toHaveAttribute('data-kind', 'unclear');
    expect(count()).toHaveAttribute('data-count', '0');
  });

  it('keeps a signature whose send is unclear and sends the same bytes again', async () => {
    const made = await setup();
    const id = await made.propose();
    const store = made.t.client.routes.get(made.signatures)!;
    const read = made.t.client.routes.get(made.entries)!;
    made.t.client.on(made.signatures, () => {
      // the send is lost and the mailbox cannot be read either
      made.t.client.on(made.entries, () => {
        throw new HubError('unavailable', 503);
      });
      throw new Error('network');
    });
    made.page(id);
    await ready();
    fireEvent.click(screen.getAllByTestId('deploy.sign.key')[0]!);
    await waitFor(() => expect(screen.getByTestId('deploy.resend')).toBeEnabled());
    expect(notice()).toHaveAttribute('data-kind', 'unclear');
    expect(screen.queryByTestId('deploy.sign.key')).toBeNull();
    made.t.client.on(made.signatures, store);
    made.t.client.on(made.entries, read);
    fireEvent.click(screen.getByTestId('deploy.resend'));
    await waitFor(() => expect(count()).toHaveAttribute('data-count', '1'));
    expect(notice()).toHaveAttribute('data-kind', 'signed');
    const sent = made.t.client.of(made.signatures).map((call) => JSON.stringify(call.body));
    expect(sent).toHaveLength(2);
    expect(sent[1]).toBe(sent[0]);
    expect(made.auth.state.gestures).toBe(1);
  });

  it('drops an answer that comes after the page was left', async () => {
    const made = await setup();
    const id = await made.propose();
    let release: ((value: unknown) => void) | null = null;
    const route = `GET /v1/deploy-targets/${made.target.id}`;
    const row = made.t.client.routes.get(route)!;
    made.t.client.on(route, (body, target) => new Promise((resolve) => (release = () => resolve(row(body, target)))));
    const view = made.page(id);
    await waitFor(() => expect(release).not.toBeNull());
    view.unmount();
    await act(async () => release!(null));
    let fail: ((reason: unknown) => void) | null = null;
    made.t.client.on(route, () => new Promise((_resolve, reject) => (fail = reject)));
    const again = made.page(id);
    await waitFor(() => expect(fail).not.toBeNull());
    again.unmount();
    await act(async () => fail!(new HubError('unavailable', 503)));
  });
});
