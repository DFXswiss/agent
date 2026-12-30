// The keys of the one-step production release in jsdom against the simulated hub (`ui/release`): the sign-in passkeys
// that approve without any step, the reason when no key can approve, the dedicated key a person may create in
// addition, the reasons a step did not add a key (a cancelled gesture, an authenticator that holds the other key, a
// refusal of the hub), a list that does not load and its retry, the operator's details with at most ten keys and the way
// to all of them, the card that shows only with a live release grant of DFXswiss/agent into `main` while the hub serves
// merge requests, and the page of every key below the workgroup's pull requests.
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import type { ReactNode } from 'react';
import { Link, MemoryRouter } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { register } from '../../src/core/account/register';
import { signIn } from '../../src/core/account/login';
import type { PlatformConfig } from '../../src/core/config/check';
import { fingerprint, skKeyBlob } from '../../src/core/deploy/sshsig';
import { b64uDecode, b64uEncode } from '../../src/core/encoding/b64u';
import { createI18n } from '../../src/core/i18n';
import { HubError } from '../../src/core/net/signedFetch';
import type { ApprovalKey, ApprovalKeys as Keys } from '../../src/core/release/approvalKeys';
import { chooseApprovalKey } from '../../src/core/store/slices/approvalKey';
import { setConfig } from '../../src/core/store/slices/config';
import { I18nProvider } from '../../src/ui/i18n';
import { ApprovalKeys } from '../../src/ui/release/ApprovalKeys';
import { ReleaseCard } from '../../src/ui/release/ReleaseCard';
import { ReleaseKeysScreen } from '../../src/ui/screens/pulls/ReleaseKeysScreen';
import { AppEnvProvider } from '../../src/ui/shell/context';
import { HubFailure, ORIGIN } from '../core/account/hub';
import { type HeldKeys, keysAnswer } from '../core/release/key-pages';
import { taskWorld, type TaskWorld } from '../core/tasks/world';
import { mount } from './chat-world';
import { makeApp } from './harness';
import { withoutLazyScreens } from './lazy-screens';

// the key steps and the card are rendered directly: no route, so no lazy screen
withoutLazyScreens();

const LIST = 'GET /v1/me/approval-passkeys';
const BEGIN = 'POST /v1/me/approval-passkeys/register/begin';
const ORG = '0193002d-0000-7000-8000-0000000000a0';
const WG = '0193002d-0000-7000-8000-0000000000a1';
const ALL = `/o/${ORG}/w/${WG}/pulls/release-keys`;
const GRANTS = `GET /v1/workgroups/${WG}/merge-grants`;

afterEach(() => cleanup());

async function signedIn() {
  const made = await makeApp();
  const registration = await register(made.app.anon, made.auth, made.hub.addInvite());
  await made.app.begin(await signIn({ anon: made.app.anon, credentials: made.auth, origin: ORIGIN }));
  await made.app.unlock(registration.identity);
  await made.app.loadMe();
  return { ...made, userId: registration.userId };
}

function inApp(made: Awaited<ReturnType<typeof signedIn>>, children: ReactNode) {
  return render(
    <AppEnvProvider value={{ app: made.app, credentials: made.auth, origin: ORIGIN }}>
      <I18nProvider value={createI18n('en')}>
        <MemoryRouter>{children}</MemoryRouter>
      </I18nProvider>
    </AppEnvProvider>,
  );
}

const keys = () => screen.getByTestId('release.keys');

/** A key as the hub's records hold it: its credential ID and a real P-256 point. */
async function record(id: string): Promise<{ id: string; point: string }> {
  const pair = await crypto.subtle.generateKey({ name: 'ECDSA', namedCurve: 'P-256' }, true, ['sign']);
  const point = b64uEncode(new Uint8Array(await crypto.subtle.exportKey('raw', pair.publicKey)));
  return { id: b64uEncode(new TextEncoder().encode(id)), point };
}

describe('the keys', () => {
  it('needs no step with a sign-in passkey: it approves, and nothing asks for a separate key', async () => {
    const made = await signedIn();
    const user = made.hub.users.get(made.userId)!;
    user.signInKeys = [await record('sign-in')];
    const read: ApprovalKey[][] = [];
    const onKeys = (found: Keys) => void read.push([...found.keys]);
    inApp(made, <ApprovalKeys allTo={ALL} onKeys={onKeys} />);
    await waitFor(() => expect(keys()).toHaveAttribute('data-step', 'done'));
    expect(keys()).toHaveAttribute('data-count', '1');
    expect(screen.getByTestId('release.keys.ready')).toHaveTextContent(
      'You approve with the passkey you sign in with, once an operator has allowlisted it',
    );
    expect(screen.queryByTestId('release.keys.step')).toBeNull();
    expect(screen.queryByTestId('release.keys.create')).toBeNull();
    expect(read.map((list) => list.map((key) => key.kind))).toEqual([['sign-in']]);
    // the operator's details name its kind
    fireEvent.click(screen.getByTestId('release.keys.details.toggle'));
    const row = screen.getByTestId('release.keys.list.item');
    expect(row).toHaveTextContent('Sign-in passkey');
    expect(row).toHaveAttribute('data-kind', 'sign-in');
    expect(row).toHaveAttribute('data-credential', user.signInKeys[0]!.id);
  });

  it('names several keys, the sign-in passkeys first; the operator details hold every line and its kind', async () => {
    const made = await signedIn();
    const user = made.hub.users.get(made.userId)!;
    user.signInKeys = [await record('recent'), await record('older')];
    user.approvalKeys = [await record('dedicated')];
    inApp(made, <ApprovalKeys allTo={ALL} />);
    await waitFor(() => expect(keys()).toHaveAttribute('data-step', 'done'));
    expect(screen.getByTestId('release.keys.ready')).toHaveTextContent('You approve with one of your keys, once');
    // the operator's details: closed until asked for
    const details = screen.getByTestId('release.keys.details');
    expect(details).toHaveAttribute('data-open', 'false');
    expect(screen.queryAllByTestId('release.keys.list.item')).toHaveLength(0);
    fireEvent.click(screen.getByTestId('release.keys.details.toggle'));
    expect(details).toHaveAttribute('data-open', 'true');
    // what the operator does with a line stands behind the (i), not on the page (C15)
    expect(details).not.toHaveTextContent('An operator adds each line to the target');
    fireEvent.click(screen.getByTestId('release.keys.details.info'));
    const explained = screen.getByRole('dialog');
    expect(explained).toHaveTextContent('An operator adds each line to the target');
    expect(explained).toHaveTextContent('When you remove a passkey, its line must also be removed from the allowlist');
    fireEvent.keyDown(explained, { key: 'Escape' });
    // the shared list of the calm building blocks, one row per key with its kind, fingerprint and line
    const rows = screen.getAllByTestId('release.keys.list.item');
    expect(rows.map((row) => row.getAttribute('data-credential'))).toEqual(
      [...user.signInKeys, ...user.approvalKeys].map((key) => key.id),
    );
    expect(rows[1]).toHaveTextContent('Sign-in passkey');
    expect(rows[2]).toHaveTextContent('Only for approvals');
    expect(new Set(rows.map((row) => row.getAttribute('data-fingerprint'))).size).toBe(3);
    expect(screen.getAllByTestId('release.keys.line')).toHaveLength(3);
  });

  it('leads to the page of every line where the page lists the keys itself, and lists none again', async () => {
    const made = await signedIn();
    made.hub.users.get(made.userId)!.signInKeys = [await record('sign-in')];
    inApp(made, <ApprovalKeys allTo={ALL} listed />);
    await waitFor(() => expect(keys()).toHaveAttribute('data-step', 'done'));
    expect(screen.queryByTestId('release.keys.details')).toBeNull();
    expect(screen.queryByTestId('release.keys.fingerprint')).toBeNull();
    const link = screen.getByTestId('release.keys.lines');
    expect(link).toHaveTextContent('Show the allowlist lines of your keys');
    expect(link).toHaveAttribute('href', ALL);
    fireEvent.click(screen.getByTestId('release.keys.details.info'));
    expect(screen.getByRole('dialog')).toHaveTextContent('An operator adds each line to the target');
  });

  it('says in one sentence why no key can approve, and only then offers to create one', async () => {
    const made = await signedIn();
    const user = made.hub.users.get(made.userId)!;
    const none = inApp(made, <ApprovalKeys allTo={ALL} />);
    await waitFor(() => expect(keys()).toHaveAttribute('data-step', 'only'));
    expect(screen.getByTestId('release.keys.step')).toHaveTextContent('You have no active passkey that can approve.');
    expect(screen.queryByTestId('release.keys.ready')).toBeNull();
    expect(screen.queryByTestId('release.keys.further')).toBeNull();
    expect(screen.queryByTestId('release.keys.details')).toBeNull();
    none.unmount();
    user.signInUnusable = 1;
    const counts: number[] = [];
    const onKeys = (found: Keys) => void counts.push(found.keys.length);
    inApp(made, <ApprovalKeys allTo={ALL} onKeys={onKeys} />);
    await waitFor(() => expect(keys()).toHaveAttribute('data-step', 'only'));
    expect(screen.getByTestId('release.keys.step')).toHaveTextContent(
      'None of your sign-in passkeys can approve, because an approval needs a passkey of the type ES256.',
    );
    // the created key then approves; the page's own line says so, and no notice repeats it
    fireEvent.click(screen.getByTestId('release.keys.create'));
    await waitFor(() => expect(keys()).toHaveAttribute('data-step', 'done'));
    expect(screen.getByTestId('release.keys.ready')).toHaveTextContent('You approve with your separate approval key');
    expect(screen.queryByTestId('release.keys.notice')).toBeNull();
    expect(counts).toEqual([0, 1]);
    expect(user.approvalKeys).toHaveLength(1);
  });

  it('creates a separate key beside the sign-in passkey, on another device as well', async () => {
    const made = await signedIn();
    const user = made.hub.users.get(made.userId)!;
    user.signInKeys = [await record('sign-in')];
    let added = 0;
    inApp(made, <ApprovalKeys allTo={ALL} onAdded={() => (added += 1)} />);
    await waitFor(() => expect(keys()).toHaveAttribute('data-step', 'done'));
    fireEvent.click(screen.getByTestId('release.keys.further'));
    expect(keys()).toHaveAttribute('data-step', 'further');
    // the button says what it makes; what such a key is stands behind the (i) beside it, not on the page (C15)
    expect(screen.queryByTestId('release.keys.step')).toBeNull();
    expect(keys()).not.toHaveTextContent('a passkey only for approvals');
    fireEvent.click(screen.getByTestId('release.keys.create.info'));
    expect(screen.getByRole('dialog')).toHaveTextContent('A separate approval key is a passkey only for approvals');
    fireEvent.keyDown(screen.getByRole('dialog'), { key: 'Escape' });
    fireEvent.click(screen.getByTestId('release.keys.create.other'));
    await waitFor(() => expect(keys()).toHaveAttribute('data-count', '2'));
    expect(keys()).toHaveAttribute('data-step', 'done');
    expect(made.auth.lastCreate!.authenticatorSelection!.authenticatorAttachment).toBe('cross-platform');
    expect(screen.getByTestId('release.keys.notice')).toHaveTextContent('Your separate approval key is registered');
    expect(added).toBe(1);
    expect(user.approvalKeys).toHaveLength(1);
  });

  it('says in words that the hub takes no further separate key', async () => {
    const made = await signedIn();
    const user = made.hub.users.get(made.userId)!;
    user.signInKeys = [await record('sign-in')];
    inApp(made, <ApprovalKeys allTo={ALL} />);
    await waitFor(() => expect(keys()).toHaveAttribute('data-step', 'done'));
    // the page reads ten keys and counts none: the hub's refusal says it
    made.hub.override.set(BEGIN, new HubFailure(413, 'quota_exceeded'));
    fireEvent.click(screen.getByTestId('release.keys.further'));
    fireEvent.click(screen.getByTestId('release.keys.create'));
    await waitFor(() =>
      expect(screen.getByTestId('release.keys.notice')).toHaveTextContent(
        'You already have 20 separate approval keys, and more are not possible.',
      ),
    );
  });

  it('reads and shows ten of more keys, the sign-in passkeys first, and leads to the page of all of them', async () => {
    const made = await signedIn();
    const user = made.hub.users.get(made.userId)!;
    user.signInKeys = await Promise.all(Array.from({ length: 23 }, (_, index) => record(`sign-in ${index}`)));
    user.approvalKeys = [await record('dedicated')];
    const sent = made.hub.log.length;
    const reads = () =>
      made.hub.log
        .slice(sent)
        .map((entry) => entry.target)
        .filter((target) => target.startsWith('/v1/me/approval-passkeys'));
    const view = inApp(made, <ApprovalKeys allTo={ALL} />);
    await waitFor(() => expect(keys()).toHaveAttribute('data-count', '10'));
    expect(reads()).toEqual(['/v1/me/approval-passkeys?limit=10']);
    expect(screen.getByTestId('release.keys.ready')).toHaveTextContent('You approve with one of your keys, once');
    // the operator's details hold at most ten keys and lead to the page of all of them (C3)
    fireEvent.click(screen.getByTestId('release.keys.details.toggle'));
    const shown = () => screen.getAllByTestId('release.keys.list.item').map((row) => row.dataset.credential);
    expect(shown()).toEqual(user.signInKeys.slice(0, 10).map((key) => key.id));
    const all = screen.getByTestId('release.keys.overview.show-all');
    // the hub names no number of all keys: the link stands without one
    expect(all).toHaveTextContent(/^Show all$/);
    expect(all).toHaveAttribute('href', ALL);
    view.unmount();
    // a chosen key comes before the first nine
    const chosen = user.approvalKeys[0]!.id;
    act(() => chooseApprovalKey(made.app.store, chosen));
    inApp(made, <ApprovalKeys allTo={ALL} />);
    await waitFor(() => expect(keys()).toHaveAttribute('data-count', '10'));
    expect(reads().at(-1)).toBe(`/v1/me/approval-passkeys?limit=10&first=${chosen}`);
    fireEvent.click(screen.getByTestId('release.keys.details.toggle'));
    expect(shown()).toEqual([chosen, ...user.signInKeys.slice(0, 9).map((key) => key.id)]);
    const rows = screen.getAllByTestId('release.keys.list.item');
    expect(rows[0]).toHaveTextContent('Only for approvals');
    expect(rows[1]).toHaveTextContent('Sign-in passkey');
  });

  it('shows ten keys without a way to more', async () => {
    const made = await signedIn();
    const user = made.hub.users.get(made.userId)!;
    user.signInKeys = await Promise.all(Array.from({ length: 10 }, (_, index) => record(`key ${index}`)));
    inApp(made, <ApprovalKeys allTo={ALL} />);
    await waitFor(() => expect(keys()).toHaveAttribute('data-count', '10'));
    fireEvent.click(screen.getByTestId('release.keys.details.toggle'));
    expect(screen.getAllByTestId('release.keys.list.item')).toHaveLength(10);
    expect(screen.queryByTestId('release.keys.overview.show-all')).toBeNull();
  });

  it('says why a step added no key, and reads the keys again after a failed read', async () => {
    const made = await signedIn();
    made.hub.override.set(LIST, new HubFailure(503, 'unavailable'));
    inApp(made, <ApprovalKeys allTo={ALL} />);
    await waitFor(() => expect(keys()).toHaveAttribute('data-status', 'failed'));
    expect(screen.getByTestId('release.keys.failed')).toHaveTextContent('Service unavailable');
    made.hub.override.delete(LIST);
    fireEvent.click(screen.getByText('Try again'));
    await waitFor(() => expect(keys()).toHaveAttribute('data-step', 'only'));
    // the confirmation cancelled
    made.auth.refuse = 'NotAllowedError';
    fireEvent.click(screen.getByTestId('release.keys.create'));
    await waitFor(() =>
      expect(screen.getByTestId('release.keys.notice')).toHaveTextContent('The passkey step was cancelled'),
    );
    // the authenticator holds the other approval key (the hub's excludeCredentials): only now the hint
    await waitFor(() => expect(keys()).toHaveAttribute('data-step', 'only'));
    made.auth.refuse = 'InvalidStateError';
    fireEvent.click(screen.getByTestId('release.keys.create'));
    await waitFor(() =>
      expect(screen.getByTestId('release.keys.notice')).toHaveTextContent('already holds an approval key of yours'),
    );
    // a refusal of the hub
    await waitFor(() => expect(keys()).toHaveAttribute('data-step', 'only'));
    made.hub.override.set(BEGIN, new HubFailure(503, 'unavailable'));
    fireEvent.click(screen.getByTestId('release.keys.create'));
    await waitFor(() => expect(screen.getByTestId('release.keys.notice')).toHaveTextContent('Service unavailable'));
    expect(made.hub.users.get(made.userId)!.approvalKeys ?? []).toHaveLength(0);
    await waitFor(() => expect(keys()).toHaveAttribute('data-step', 'only'));
  });

  it('drops an answer that comes after the keys were left', async () => {
    const made = await signedIn();
    let answer: ((value: unknown) => void) | null = null;
    let fail: ((reason: unknown) => void) | null = null;
    made.hub.override.set(LIST, () => new Promise((resolve) => (answer = resolve)));
    const view = inApp(made, <ApprovalKeys allTo={ALL} />);
    await waitFor(() => expect(answer).not.toBeNull());
    view.unmount();
    await act(async () => answer!(keysAnswer({ rpId: 'hub.example', signIn: [], dedicated: [] })));
    made.hub.override.set(LIST, () => new Promise((_resolve, reject) => (fail = reject)));
    const again = inApp(made, <ApprovalKeys allTo={ALL} />);
    await waitFor(() => expect(fail).not.toBeNull());
    again.unmount();
    await act(async () => fail!(new HubFailure(503, 'unavailable')));
  });
});

describe('the card of the release flow', () => {
  const grant = (person: string, extra: Record<string, unknown> = {}) => ({
    id: '0193002d-0000-7000-8000-0000000000b1',
    person_id: person,
    repo: 'dfxswiss/agent',
    base: 'main',
    release: true,
    until: null,
    set_by: person,
    set_at: '2026-12-19T10:00:00.000Z',
    revoked_by: null,
    revoked_at: null,
    ...extra,
  });
  const serve = (made: Awaited<ReturnType<typeof signedIn>>, grants: unknown[]) =>
    made.hub.override.set(GRANTS, () => ({ grants, cut: false, can_manage: false }));
  const on = (made: Awaited<ReturnType<typeof signedIn>>) =>
    act(() => setConfig(made.app.store, { features: { merge_requests: true } } as unknown as PlatformConfig));

  it('shows nothing while the hub serves no merge requests, and nothing without a release grant', async () => {
    const made = await signedIn();
    const sent = vi.fn();
    made.hub.override.set(GRANTS, () => {
      sent();
      return { grants: [], cut: false, can_manage: false };
    });
    const view = inApp(made, <ReleaseCard org={ORG} wg={WG} />);
    await act(async () => undefined);
    expect(sent).not.toHaveBeenCalled();
    expect(view.container).toBeEmptyDOMElement();
    on(made);
    await waitFor(() => expect(sent).toHaveBeenCalled());
    expect(screen.queryByTestId('release.card')).toBeNull();
    // a grant of another person, a revoked one, one into develop: still nothing
    view.unmount();
    serve(made, [
      grant('0193002d-0000-7000-8000-0000000000c1'),
      grant(made.userId, { revoked_by: made.userId, revoked_at: '2026-12-19T11:00:00.000Z' }),
      grant(made.userId, { base: 'develop', release: false }),
    ]);
    inApp(made, <ReleaseCard org={ORG} wg={WG} />);
    await act(async () => undefined);
    expect(screen.queryByTestId('release.card')).toBeNull();
  });

  it('shows the entry with a live release grant and opens the keys in a dialog', async () => {
    const made = await signedIn();
    const user = made.hub.users.get(made.userId)!;
    user.signInKeys = await Promise.all(Array.from({ length: 11 }, (_, index) => record(`key ${index}`)));
    serve(made, [grant(made.userId)]);
    on(made);
    inApp(made, <ReleaseCard org={ORG} wg={WG} />);
    // the title and the button, no sentence about the page (C15)
    expect((await screen.findByTestId('release.card')).textContent).toBe('Production releaseShow approval keys');
    fireEvent.click(screen.getByTestId('release.keys.open'));
    await waitFor(() => expect(keys()).toHaveAttribute('data-step', 'done'));
    fireEvent.click(screen.getByTestId('release.keys.details.toggle'));
    // the address of the page of every key in the card's organization and workgroup
    expect(screen.getByTestId('release.keys.overview.show-all')).toHaveAttribute('href', ALL);
    fireEvent.click(screen.getByTestId('release.keys.close'));
    expect(screen.queryByTestId('release.keys.dialog')).toBeNull();
  });

  it('shows nothing when the grants do not read, and drops an answer after the card was left', async () => {
    const made = await signedIn();
    const refused = vi.fn();
    made.hub.override.set(GRANTS, () => {
      refused();
      throw new HubFailure(503, 'unavailable');
    });
    on(made);
    inApp(made, <ReleaseCard org={ORG} wg={WG} />);
    await waitFor(() => expect(refused).toHaveBeenCalled());
    // the refusal reaches the card (the answer is checked and signed first)
    await act(async () => new Promise((resolve) => setTimeout(resolve, 100)));
    expect(screen.queryByTestId('release.card')).toBeNull();
    cleanup();
    let answer: ((value: unknown) => void) | null = null;
    let fail: ((reason: unknown) => void) | null = null;
    made.hub.override.set(GRANTS, () => new Promise((resolve) => (answer = resolve)));
    const view = inApp(made, <ReleaseCard org={ORG} wg={WG} />);
    await waitFor(() => expect(answer).not.toBeNull());
    view.unmount();
    await act(async () => answer!({ grants: [grant(made.userId)], cut: false, can_manage: false }));
    made.hub.override.set(GRANTS, () => new Promise((_resolve, reject) => (fail = reject)));
    const again = inApp(made, <ReleaseCard org={ORG} wg={WG} />);
    await waitFor(() => expect(fail).not.toBeNull());
    again.unmount();
    await act(async () => fail!(new HubFailure(503, 'unavailable')));
  });

  it('asks nothing before the person is known', async () => {
    const made = await makeApp();
    const sent = vi.fn();
    made.hub.override.set(GRANTS, () => {
      sent();
      return { grants: [], cut: false, can_manage: false };
    });
    act(() => setConfig(made.app.store, { features: { merge_requests: true } } as unknown as PlatformConfig));
    render(
      <AppEnvProvider value={{ app: made.app, credentials: made.auth, origin: ORIGIN }}>
        <I18nProvider value={createI18n('en')}>
          <ReleaseCard org={ORG} wg={WG} />
        </I18nProvider>
      </AppEnvProvider>,
    );
    await act(async () => undefined);
    expect(sent).not.toHaveBeenCalled();
  });
});

describe('the page of every key', () => {
  const listed = async (prefix: string, count: number) =>
    (await Promise.all(Array.from({ length: count }, (_, index) => record(`${prefix} ${index}`)))).map((key) => ({
      credential_id: key.id,
      public_key: key.point,
      created_at: '2026-12-19T08:00:00.000Z',
    }));
  const serve = (t: TaskWorld, held: Omit<HeldKeys, 'rpId'>) =>
    t.client.on(LIST, (_body, target) => keysAnswer({ rpId: 'hub.example', ...held }, target));
  const open = (t: TaskWorld, state?: unknown) => {
    const page = `/o/${t.org}/w/${t.wg}/pulls/release-keys`;
    return mount(
      t,
      [
        { path: '/o/:org/w/:wg/pulls/release-keys', element: <ReleaseKeysScreen /> },
        { path: '/o/:org/w/:wg/pulls', element: <p data-testid="landing">pulls</p> },
        { path: '/start', element: <Link to={page} state={state} data-testid="start" /> },
      ],
      state === undefined ? page : '/start',
      'en',
      undefined,
      undefined,
      { client: t.client },
    );
  };
  const rows = () => screen.queryAllByTestId('release.keys.fingerprint');
  /** The fingerprint that names a key on every page. */
  const nameOf = (key: { readonly public_key: string }) =>
    fingerprint(skKeyBlob(b64uDecode(key.public_key), 'hub.example'));

  it('lists every key with its line, the sign-in passkeys first, finds one and leads back', async () => {
    const t = await taskWorld();
    const signInKeys = await listed('sign-in', 20);
    const dedicated = await listed('dedicated', 20);
    serve(t, { signIn: signInKeys, dedicated });
    open(t);
    expect(await screen.findByTestId('release.keys.all.title')).toHaveTextContent('Your approval keys');
    await waitFor(() => expect(screen.getByTestId('release.keys.all.count')).toHaveAttribute('data-count', '40'));
    expect(screen.queryByText(/An operator adds each line to the target/)).toBeNull();
    fireEvent.click(screen.getByTestId('release.keys.all.info'));
    expect(screen.getByRole('dialog')).toHaveTextContent('An operator adds each line to the target');
    fireEvent.keyDown(screen.getByRole('dialog'), { key: 'Escape' });
    // the first window of the shared list, in the hub's order
    expect(screen.getAllByTestId('release.keys.line')).toHaveLength(rows().length);
    const first = rows()[0]!.textContent!;
    expect(first).toBe(await nameOf(signInKeys[0]!));
    // a key is found by its fingerprint, which names it on every page and which an operator compares
    const last = await nameOf(dedicated[19]!);
    fireEvent.change(screen.getByTestId('calm.filter.search'), { target: { value: last } });
    await waitFor(() => expect(rows().map((row) => row.textContent)).toEqual([last]));
    expect(screen.getByText('Only for approvals')).toBeInTheDocument();
    fireEvent.change(screen.getByTestId('calm.filter.search'), { target: { value: first } });
    await waitFor(() => expect(rows().map((row) => row.textContent)).toEqual([first]));
    expect(screen.getByText('Sign-in passkey')).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('release.keys.all.back'));
    expect(await screen.findByTestId('landing')).toBeInTheDocument();
  });

  it("keeps the hub's order by default and sorts by fingerprint when asked", async () => {
    const t = await taskWorld();
    const held = { signIn: await listed('sign-in', 3), dedicated: await listed('dedicated', 3) };
    serve(t, held);
    open(t);
    const names = await Promise.all([...held.signIn, ...held.dedicated].map(nameOf));
    const shown = () => rows().map((row) => row.textContent);
    await waitFor(() => expect(shown()).toEqual(names));
    const sort = screen.getByRole('combobox', { name: 'Sort by' });
    expect(sort).toBe(screen.getByTestId('release.keys.all.sort'));
    const orders = within(sort).getAllByRole('option');
    expect(orders.map((option) => option.textContent)).toEqual(['Sign-in passkeys first', 'By fingerprint']);
    fireEvent.change(sort, { target: { value: 'fingerprint' } });
    await waitFor(() => expect(shown()).toEqual([...names].sort((a, b) => a.localeCompare(b, 'en'))));
    fireEvent.change(sort, { target: { value: 'hub' } });
    await waitFor(() => expect(shown()).toEqual(names));
  });

  it('reads every page of the hub, and chooses a key for the approvals and takes the choice back', async () => {
    const t = await taskWorld();
    // an old passkey far beyond the first page of the hub
    const every = await listed('sign-in', 130);
    serve(t, { signIn: every, dedicated: [] });
    open(t);
    await waitFor(() => expect(screen.getByTestId('release.keys.all.count')).toHaveAttribute('data-count', '130'));
    expect(t.client.of(LIST).map((call) => call.target.split('?')[1])).toEqual(['limit=100', 'limit=100&after=k100']);
    // the further rows come while scrolling, without a control (C4)
    expect(screen.queryByText('Show more')).toBeNull();
    const name = await nameOf(every[126]!);
    fireEvent.change(screen.getByTestId('calm.filter.search'), { target: { value: name } });
    await waitFor(() => expect(rows().map((row) => row.textContent)).toEqual([name]));
    // every row has the same words: the fingerprint says which key a button chooses
    const use = () => screen.getByRole('button', { name: 'Use this key for approvals', description: name });
    expect(use()).toHaveAttribute('aria-pressed', 'false');
    expect(screen.queryByTestId('release.keys.used')).toBeNull();
    fireEvent.click(use());
    expect(use()).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByTestId('release.keys.used')).toHaveTextContent('Offered first when you approve');
    expect(t.store.getState().approvalKey.chosen).toBe(every[126]!.credential_id);
    fireEvent.click(use());
    expect(use()).toHaveAttribute('aria-pressed', 'false');
    expect(t.store.getState().approvalKey.chosen).toBeNull();
    // the choice asks the hub for nothing, and a sign-out forgets it
    expect(t.client.of(LIST)).toHaveLength(2);
    fireEvent.click(use());
    act(() => t.store.reset());
    expect(t.store.getState().approvalKey.chosen).toBeNull();
  });

  it.each([
    ['the release', '/o/x/github/pull/1?tab=2', 'Back to the release', '/o/x/github/pull/1?tab=2'],
    ['an address of another host', '//evil.example', 'Pull Requests', null],
    ['no address', 7, 'Pull Requests', null],
  ])('leads back to where the person came from: %s', async (_, from, label, to) => {
    const t = await taskWorld();
    serve(t, { signIn: await listed('sign-in', 1), dedicated: [] });
    open(t, { from });
    fireEvent.click(screen.getByTestId('start'));
    const back = await screen.findByTestId('release.keys.all.back');
    expect(back).toHaveTextContent(label);
    expect(back).toHaveAttribute('href', to ?? `/o/${t.org}/w/${t.wg}/pulls`);
  });

  it('says a failed read with its reason and reads again, and says when no key can approve', async () => {
    const t = await taskWorld();
    t.client.on(LIST, () => {
      throw new HubError('unavailable', 503);
    });
    open(t);
    expect(screen.getByTestId('release.keys.all.read.loading')).toBeInTheDocument();
    const failed = await screen.findByTestId('release.keys.all.read.failed');
    expect(failed).toHaveAttribute('data-code', 'unavailable');
    expect(failed).toHaveTextContent('Your approval keys could not be read:');
    // no number of a list that is not known
    expect(screen.queryByTestId('release.keys.all.count')).toBeNull();
    serve(t, { signIn: [], dedicated: [] });
    fireEvent.click(screen.getByTestId('release.keys.all.read.reload'));
    expect(await screen.findByTestId('release.keys.all.empty')).toHaveTextContent(
      'You have no active passkey that can approve.',
    );
    // with passkeys that cannot approve the reason is the one of the approval page
    cleanup();
    serve(t, { signIn: [], dedicated: [], unusable: 2 });
    open(t);
    expect(await screen.findByTestId('release.keys.all.empty')).toHaveTextContent(
      'None of your sign-in passkeys can approve, because an approval needs a passkey of the type ES256.',
    );
  });

  it('says how many keys it has read so far while a further page follows', async () => {
    const t = await taskWorld();
    const [one] = await listed('sign-in', 1);
    const signIn = Array.from({ length: 101 }, (_, index) => ({
      ...one!,
      credential_id: b64uEncode(new Uint8Array([1, index])),
    }));
    const held = { rpId: 'hub.example', signIn, dedicated: [] };
    let more: (() => void) | null = null;
    t.client.on(LIST, (_body, target) =>
      target.includes('after=')
        ? new Promise((resolve) => (more = () => resolve(keysAnswer(held, target))))
        : keysAnswer(held, target),
    );
    open(t);
    expect(screen.getByTestId('release.keys.all.read.loading')).toHaveTextContent(/^Reading your approval keys…$/);
    await waitFor(() =>
      expect(screen.getByTestId('release.keys.all.read.loading')).toHaveTextContent(
        'Reading your approval keys… (100 so far)',
      ),
    );
    await waitFor(() => expect(more).not.toBeNull());
    await act(async () => more!());
    await waitFor(() => expect(screen.getByTestId('release.keys.all.count')).toHaveAttribute('data-count', '101'));
    expect(screen.queryByTestId('release.keys.all.read.loading')).toBeNull();
  });

  it('drops an answer that comes after the page was left', async () => {
    const t = await taskWorld();
    let answer: ((value: unknown) => void) | null = null;
    let fail: ((reason: unknown) => void) | null = null;
    t.client.on(LIST, () => new Promise((resolve) => (answer = resolve)));
    open(t);
    await waitFor(() => expect(answer).not.toBeNull());
    cleanup();
    await act(async () => answer!(keysAnswer({ rpId: 'hub.example', signIn: [], dedicated: [] })));
    t.client.on(LIST, () => new Promise((_resolve, reject) => (fail = reject)));
    open(t);
    await waitFor(() => expect(fail).not.toBeNull());
    cleanup();
    await act(async () => fail!(new HubError('unavailable', 503)));
    expect(rows()).toHaveLength(0);
  });
});
