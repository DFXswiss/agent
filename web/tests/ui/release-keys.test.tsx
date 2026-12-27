// The first use of the one-step production release in jsdom against the simulated hub (`ui/release`): the one
// key step of a release and the two of a deploy request from zero, the reasons a step did not add a key (a cancelled
// gesture, an authenticator that holds the other key, a refusal of the hub), a list that does not load and its retry,
// the operator's details, and the card that shows only with a live release grant of DFXswiss/agent into
// `main` while the hub serves merge requests.
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import type { ReactNode } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { register } from '../../src/core/account/register';
import { signIn } from '../../src/core/account/login';
import type { PlatformConfig } from '../../src/core/config/check';
import { createI18n } from '../../src/core/i18n';
import { setConfig } from '../../src/core/store/slices/config';
import { I18nProvider } from '../../src/ui/i18n';
import { ApprovalKeys } from '../../src/ui/release/ApprovalKeys';
import { ReleaseCard } from '../../src/ui/release/ReleaseCard';
import { AppEnvProvider } from '../../src/ui/shell/context';
import { HubFailure, ORIGIN } from '../core/account/hub';
import { makeApp } from './harness';
import { withoutLazyScreens } from './lazy-screens';
import { explained } from './explained';

// the key steps and the card are rendered directly: no route, so no lazy screen
withoutLazyScreens();

const LIST = 'GET /v1/me/approval-passkeys';
const BEGIN = 'POST /v1/me/approval-passkeys/register/begin';
const WG = '0193002d-0000-7000-8000-0000000000a1';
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
      <I18nProvider value={createI18n('en')}>{children}</I18nProvider>
    </AppEnvProvider>,
  );
}

const keys = () => screen.getByTestId('release.keys');

describe('the key steps', () => {
  it('asks for one key where one is enough, and says when it is registered', async () => {
    const made = await signedIn();
    const counts: number[] = [];
    inApp(made, <ApprovalKeys needed={1} onCount={(count) => counts.push(count)} />);
    await waitFor(() => expect(keys()).toHaveAttribute('data-step', 'only'));
    // one key: no step is counted; what the key is stands behind the (i) of the button
    expect(screen.queryByTestId('release.keys.step')).toBeNull();
    expect(screen.getByTestId('release.keys.create')).toHaveTextContent('Create approval key');
    expect(explained('release.keys.info')).toBe('A passkey only for approving releases. It never signs you in.');
    fireEvent.click(screen.getByTestId('release.keys.create'));
    await waitFor(() => expect(keys()).toHaveAttribute('data-step', 'done'));
    expect(screen.getByTestId('release.keys.ready')).toHaveTextContent(
      'Your approval key is registered. It approves a release once an operator has allowlisted it',
    );
    expect(screen.queryByTestId('release.keys.notice')).toBeNull();
    expect(screen.queryByTestId('release.keys.create')).toBeNull();
    expect(counts).toEqual([0, 1]);
    expect(made.hub.users.get(made.userId)!.approvalKeys).toHaveLength(1);
  });

  it('adds a further key once the needed one is registered', async () => {
    const made = await signedIn();
    let added = 0;
    inApp(made, <ApprovalKeys needed={1} onAdded={() => (added += 1)} />);
    await waitFor(() => expect(keys()).toHaveAttribute('data-step', 'only'));
    expect(screen.queryByTestId('release.keys.further')).toBeNull();
    fireEvent.click(screen.getByTestId('release.keys.create'));
    await waitFor(() => expect(keys()).toHaveAttribute('data-step', 'done'));
    expect(added).toBe(0);
    fireEvent.click(screen.getByTestId('release.keys.further'));
    expect(keys()).toHaveAttribute('data-step', 'further');
    // where the new key must be is needed now, so it stands on the page and not behind the symbol
    expect(screen.getByTestId('release.keys.step')).toHaveTextContent(
      'The new key must be on another passkey provider, device or security key.',
    );
    expect(screen.getByTestId('release.keys.create')).toHaveTextContent('Create further approval key');
    expect(explained('release.keys.info')).toContain('because you lost one');
    fireEvent.click(screen.getByTestId('release.keys.create.other'));
    await waitFor(() => expect(keys()).toHaveAttribute('data-step', 'done'));
    expect(screen.getByTestId('release.keys.notice')).toHaveTextContent('Your further approval key is registered');
    expect(added).toBe(1);
    expect(made.hub.users.get(made.userId)!.approvalKeys).toHaveLength(2);
  });

  it('creates the first and the second key; the operator details hold their fingerprints', async () => {
    const made = await signedIn();
    const counts: number[] = [];
    inApp(made, <ApprovalKeys needed={2} onCount={(count) => counts.push(count)} />);
    await waitFor(() => expect(keys()).toHaveAttribute('data-step', 'first'));
    expect(screen.queryByTestId('release.keys.details')).toBeNull();
    expect(screen.getByTestId('release.keys.step')).toHaveTextContent('Step 1 of 2');
    fireEvent.click(screen.getByTestId('release.keys.create'));
    await waitFor(() => expect(keys()).toHaveAttribute('data-step', 'second'));
    expect(screen.getByTestId('release.keys.notice')).toHaveTextContent('Your first approval key is registered');
    expect(screen.getByTestId('release.keys.step')).toHaveTextContent('Step 2 of 2');
    expect(explained('release.keys.info')).toContain('It must be a key of its own');
    // the second key on a security key or another device
    fireEvent.click(screen.getByTestId('release.keys.create.other'));
    await waitFor(() => expect(keys()).toHaveAttribute('data-step', 'done'));
    expect(made.auth.lastCreate!.authenticatorSelection!.authenticatorAttachment).toBe('cross-platform');
    // one line says that both keys are registered (not allowlisted), no notice repeats it
    expect(screen.getByTestId('release.keys.ready')).toHaveTextContent(
      'Your two approval keys are registered. They approve a release once an operator has allowlisted them',
    );
    expect(screen.queryByTestId('release.keys.notice')).toBeNull();
    expect(screen.queryByTestId('release.keys.create')).toBeNull();
    // the operator's details: closed until asked for
    const details = screen.getByTestId('release.keys.details');
    expect(details).toHaveAttribute('data-open', 'false');
    expect(screen.queryAllByTestId('release.keys.list.item')).toHaveLength(0);
    fireEvent.click(screen.getByTestId('release.keys.details.toggle'));
    expect(details).toHaveAttribute('data-open', 'true');
    expect(details).toHaveTextContent('Creating a key does not allowlist it.');
    // the shared list of the calm building blocks, one row per key with its number, fingerprint and line
    const rows = screen.getAllByTestId('release.keys.list.item');
    expect(rows).toHaveLength(2);
    expect(rows[0]).toHaveTextContent('Approval key 1');
    expect(rows[1]).toHaveTextContent('Approval key 2');
    expect(new Set(rows.map((row) => row.getAttribute('data-fingerprint'))).size).toBe(2);
    expect(rows[0]!.getAttribute('data-credential')).toBe(made.hub.users.get(made.userId)!.approvalKeys![0]!.id);
    expect(counts).toEqual([0, 1, 2]);
    expect(made.hub.users.get(made.userId)!.approvalKeys).toHaveLength(2);
  });

  it('says why a step added no key, and reads the keys again after a failed read', async () => {
    const made = await signedIn();
    made.hub.override.set(LIST, new HubFailure(503, 'unavailable'));
    inApp(made, <ApprovalKeys needed={2} />);
    await waitFor(() => expect(keys()).toHaveAttribute('data-status', 'failed'));
    expect(screen.getByTestId('release.keys.failed')).toHaveTextContent('Service unavailable');
    made.hub.override.delete(LIST);
    fireEvent.click(screen.getByText('Try again'));
    await waitFor(() => expect(keys()).toHaveAttribute('data-step', 'first'));
    // the confirmation cancelled
    made.auth.refuse = 'NotAllowedError';
    fireEvent.click(screen.getByTestId('release.keys.create'));
    await waitFor(() =>
      expect(screen.getByTestId('release.keys.notice')).toHaveTextContent('The passkey step was cancelled'),
    );
    // the authenticator holds the other approval key (the hub's excludeCredentials): only now the hint
    await waitFor(() => expect(keys()).toHaveAttribute('data-step', 'first'));
    made.auth.refuse = 'InvalidStateError';
    fireEvent.click(screen.getByTestId('release.keys.create'));
    await waitFor(() =>
      expect(screen.getByTestId('release.keys.notice')).toHaveTextContent('already holds your other approval key'),
    );
    // a refusal of the hub
    await waitFor(() => expect(keys()).toHaveAttribute('data-step', 'first'));
    made.hub.override.set(BEGIN, new HubFailure(503, 'unavailable'));
    fireEvent.click(screen.getByTestId('release.keys.create'));
    await waitFor(() => expect(screen.getByTestId('release.keys.notice')).toHaveTextContent('Service unavailable'));
    expect(made.hub.users.get(made.userId)!.approvalKeys ?? []).toHaveLength(0);
    await waitFor(() => expect(keys()).toHaveAttribute('data-step', 'first'));
  });

  it('drops an answer that comes after the keys were left', async () => {
    const made = await signedIn();
    let answer: ((value: unknown) => void) | null = null;
    let fail: ((reason: unknown) => void) | null = null;
    made.hub.override.set(LIST, () => new Promise((resolve) => (answer = resolve)));
    const view = inApp(made, <ApprovalKeys needed={2} />);
    await waitFor(() => expect(answer).not.toBeNull());
    view.unmount();
    await act(async () => answer!({ rp_id: 'hub.example', approval_passkeys: [] }));
    made.hub.override.set(LIST, () => new Promise((_resolve, reject) => (fail = reject)));
    const again = inApp(made, <ApprovalKeys needed={2} />);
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
    const view = inApp(made, <ReleaseCard wg={WG} />);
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
    inApp(made, <ReleaseCard wg={WG} />);
    await act(async () => undefined);
    expect(screen.queryByTestId('release.card')).toBeNull();
  });

  it('shows the entry with a live release grant and opens the key step in a dialog', async () => {
    const made = await signedIn();
    serve(made, [grant(made.userId)]);
    on(made);
    inApp(made, <ReleaseCard wg={WG} />);
    expect(await screen.findByTestId('release.card')).toHaveTextContent('Production release');
    expect(explained('release.info')).toContain('Set up your approval key once.');
    fireEvent.click(screen.getByTestId('release.keys.open'));
    await waitFor(() => expect(keys()).toHaveAttribute('data-step', 'only'));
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
    inApp(made, <ReleaseCard wg={WG} />);
    await waitFor(() => expect(refused).toHaveBeenCalled());
    // the refusal reaches the card (the answer is checked and signed first)
    await act(async () => new Promise((resolve) => setTimeout(resolve, 100)));
    expect(screen.queryByTestId('release.card')).toBeNull();
    cleanup();
    let answer: ((value: unknown) => void) | null = null;
    let fail: ((reason: unknown) => void) | null = null;
    made.hub.override.set(GRANTS, () => new Promise((resolve) => (answer = resolve)));
    const view = inApp(made, <ReleaseCard wg={WG} />);
    await waitFor(() => expect(answer).not.toBeNull());
    view.unmount();
    await act(async () => answer!({ grants: [grant(made.userId)], cut: false, can_manage: false }));
    made.hub.override.set(GRANTS, () => new Promise((_resolve, reject) => (fail = reject)));
    const again = inApp(made, <ReleaseCard wg={WG} />);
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
          <ReleaseCard wg={WG} />
        </I18nProvider>
      </AppEnvProvider>,
    );
    await act(async () => undefined);
    expect(sent).not.toHaveBeenCalled();
  });
});
