// U-WEB-credentials-org-kas: the organization's KAS login in the settings section "Credentials" (ADR-418 and
// ADR-1892 as amended on 2026-12-23, behind the switch `org_kas`). An admin stores it, a second admin's record is
// revealed only after the hub recorded the reveal and hidden again, an admin deletes it with a confirmation, the user's
// own record from before says that it must be moved and moves with one click (also when the organization holds one
// already: `exists`), a member who is no admin sees nothing, and with the switch off the section is as before. The
// password is never in the page before the reveal or after hiding, and never on the console.
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { Profiler, type ProfilerOnRenderCallback } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { Secret } from '../../src/core/crypto/secret';
import { VerifiedLog } from '../../src/core/log/verify';
import { HubError } from '../../src/core/net/signedFetch';
import { putEvents } from '../../src/core/store/slices/events';
import { CredentialsSection } from '../../src/ui/settings/sections/credentials';
import { KAS_ALL_PATH, OrgKasAllPage, REVEAL_MS } from '../../src/ui/settings/sections/credentials/OrgKas';
import {
  KAS,
  kasWorld,
  type KasWorld,
  mixedEpochs,
  orgWrap,
  OTHER_KAS,
  OWN_RECORD_ID,
  seedOrgKas,
} from '../core/credentials/org-kas-hub';
import { meOrgs } from '../../src/core/account/session';
import type { PlatformConfig } from '../../src/core/config/check';
import { setConfig } from '../../src/core/store/slices/config';
import { setProfile } from '../../src/core/store/slices/me';
import { frames as connectionFrames } from '../../src/core/store/slices/connection';
import { blockOrg, ensureOrg, setLog } from '../../src/core/store/slices/orgs';
import { OVERVIEW_LIMIT } from '../../src/ui/calm/Overview';
import { CLOCK_MS } from '../../src/ui/calm/TimeLabel';
import { REFRESH_MS as SUBSCRIPTIONS_REFRESH_MS } from '../../src/ui/subscriptions/useSubscriptions';
import { seed } from '../core/credentials/world';
import { actor, idOf, World } from '../core/log/world';
import { mount } from './chat-world';
import { readOn } from './reach';

const consoleText: string[] = [];

beforeEach(() => {
  consoleText.length = 0;
  for (const level of ['log', 'info', 'warn', 'error', 'debug'] as const)
    vi.spyOn(console, level).mockImplementation((...args: unknown[]) => {
      consoleText.push(
        args.map((item) => (item instanceof Error ? `${item.message} ${item.stack}` : String(item))).join(' '),
      );
    });
});

afterEach(() => {
  // no secret on the console, whatever happened
  expect(consoleText.join('\n')).not.toContain(KAS.password);
  expect(consoleText.join('\n')).not.toContain(OTHER_KAS.password);
  vi.restoreAllMocks();
  vi.useRealTimers();
});

const show = (w: KasWorld) => mount(w.t, [{ path: '/settings', element: <CredentialsSection /> }], '/settings');

const page = (): string => document.body.innerHTML;

/** An action of the card's menu (`ActionGroup`, ADR-796 C13: "Replace" in it, "Delete" apart in red): opens it first. */
async function menuAction(id: 'edit' | 'delete'): Promise<HTMLElement> {
  fireEvent.click(await screen.findByTestId('orgkas.actions.more'));
  const found = screen.getByTestId(`orgkas.${id}`);
  expect(found).toHaveAttribute('data-destructive', String(id === 'delete'));
  return found;
}

describe("the organization's KAS login", () => {
  it('lets an admin store it, showing the login and never the password', async () => {
    const w = await kasWorld();
    show(w);
    const card = await screen.findByTestId('orgkas.org');
    expect(await within(card).findByTestId('orgkas.none')).toHaveTextContent('No KAS login is stored.');
    fireEvent.click(within(card).getByTestId('orgkas.edit'));
    fireEvent.change(screen.getByTestId('orgkas.form.login'), { target: { value: KAS.login } });
    fireEvent.change(screen.getByTestId('orgkas.form.password'), { target: { value: KAS.password } });
    fireEvent.click(screen.getByTestId('orgkas.form.save'));
    expect(await screen.findByTestId('orgkas.saved')).toBeInTheDocument();
    expect(await screen.findByTestId('orgkas.stored')).toHaveTextContent(`Login ${KAS.login}, version 1, changed`);
    expect(w.kas.stored).not.toBeNull();
    expect(screen.queryByTestId('orgkas.form')).toBeNull();
    expect(page()).not.toContain(KAS.password);
  });

  it('says what a login must look like and sends nothing for a broken one', async () => {
    const w = await kasWorld();
    show(w);
    fireEvent.click(await screen.findByTestId('orgkas.edit'));
    fireEvent.change(screen.getByTestId('orgkas.form.login'), { target: { value: 'Not Valid' } });
    fireEvent.change(screen.getByTestId('orgkas.form.password'), { target: { value: KAS.password } });
    fireEvent.click(screen.getByTestId('orgkas.form.save'));
    expect(await screen.findByTestId('orgkas.form.invalid')).toBeInTheDocument();
    expect(w.t.client.of(`PUT /v1/orgs/${w.t.org}/kas`)).toEqual([]);
  });

  it("reveals a second admin's password only after the hub recorded it, and hides it again", async () => {
    const w = await kasWorld();
    await seedOrgKas(w, KAS, { author: w.cara });
    let recorded = false;
    w.t.client.on(`POST /v1/orgs/${w.t.org}/kas/reveal`, (body) => {
      // the password is not on the page while the hub records the reveal
      expect(page()).not.toContain(KAS.password);
      recorded = true;
      return w.kas.reveal(body as never);
    });
    show(w);
    expect(await screen.findByTestId('orgkas.stored')).toHaveTextContent(`Login ${KAS.login}`);
    expect(page()).not.toContain(KAS.password);
    fireEvent.click(screen.getByTestId('orgkas.reveal'));
    expect(await screen.findByTestId('orgkas.password')).toHaveTextContent(KAS.password);
    expect(recorded).toBe(true);
    expect(w.kas.reveals).toEqual([1]);
    expect(screen.getByTestId('orgkas.copy')).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('orgkas.hide'));
    expect(screen.queryByTestId('orgkas.password')).toBeNull();
    expect(page()).not.toContain(KAS.password);
  });

  it('hides a revealed password after a short time', async () => {
    const w = await kasWorld();
    await seedOrgKas(w);
    vi.useFakeTimers({ shouldAdvanceTime: true });
    show(w);
    fireEvent.click(await screen.findByTestId('orgkas.reveal'));
    await screen.findByTestId('orgkas.password');
    act(() => {
      vi.advanceTimersByTime(REVEAL_MS - 1000);
    });
    expect(screen.getByTestId('orgkas.password')).toBeInTheDocument();
    act(() => {
      vi.advanceTimersByTime(1000);
    });
    expect(screen.queryByTestId('orgkas.password')).toBeNull();
    expect(page()).not.toContain(KAS.password);
  });

  it('hides a revealed password when the page is hidden', async () => {
    const w = await kasWorld();
    await seedOrgKas(w);
    show(w);
    fireEvent.click(await screen.findByTestId('orgkas.reveal'));
    await screen.findByTestId('orgkas.password');
    const state = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('hidden');
    act(() => {
      document.dispatchEvent(new Event('visibilitychange'));
    });
    state.mockRestore();
    expect(screen.queryByTestId('orgkas.password')).toBeNull();
    expect(page()).not.toContain(KAS.password);
  });

  it('shows nothing of the password when the hub refuses the reveal', async () => {
    const w = await kasWorld();
    await seedOrgKas(w);
    w.t.client.on(`POST /v1/orgs/${w.t.org}/kas/reveal`, () => {
      throw new HubError('forbidden', 403, { reason: 'human_only' });
    });
    show(w);
    fireEvent.click(await screen.findByTestId('orgkas.reveal'));
    expect(await screen.findByTestId('orgkas.reveal-failed')).toHaveAttribute('data-code', 'forbidden');
    expect(screen.queryByTestId('orgkas.password')).toBeNull();
    expect(page()).not.toContain(KAS.password);
  });

  it('deletes it after a confirmation', async () => {
    const w = await kasWorld();
    await seedOrgKas(w);
    show(w);
    fireEvent.click(await menuAction('delete'));
    expect(w.kas.stored).not.toBeNull();
    fireEvent.click(screen.getByTestId('orgkas.delete.confirm'));
    expect(await screen.findByTestId('orgkas.none')).toBeInTheDocument();
    expect(w.kas.stored).toBeNull();
    expect(w.kas.deletes).toEqual([1]);
    expect(w.t.client.of(`DELETE /v1/orgs/${w.t.org}/kas`)).toHaveLength(1);
  });
});

describe('an organization without a credential key yet', () => {
  const store = (w: KasWorld) => {
    show(w);
    return (async () => {
      fireEvent.click(await screen.findByTestId('orgkas.edit'));
      fireEvent.change(screen.getByTestId('orgkas.form.login'), { target: { value: KAS.login } });
      fireEvent.change(screen.getByTestId('orgkas.form.password'), { target: { value: KAS.password } });
      fireEvent.click(screen.getByTestId('orgkas.form.save'));
    })();
  };

  it('stores the first KAS login, making the first key epoch on the way', async () => {
    const w = await kasWorld({ noKey: true });
    await store(w);
    expect(await screen.findByTestId('orgkas.stored')).toHaveTextContent(`Login ${KAS.login}`);
    expect(w.kas.rotations).toHaveLength(1);
    expect(page()).not.toContain(KAS.password);
  });

  it('names both causes of a key the admin does not hold and the safe order', async () => {
    const w = await kasWorld({ noKey: true });
    w.kas.orgEpoch = 1;
    await store(w);
    const failed = await screen.findByTestId('orgkas.form.failed');
    expect(failed).toHaveAttribute('data-code', 'org_key_missing');
    expect(failed).toHaveTextContent('you do not hold its current version');
    expect(failed).toHaveTextContent('try again in a few minutes');
    // the key of an epoch whose maker left never arrives (ADR-1892, open questions): the text says so
    expect(failed).toHaveTextContent(
      'If the admin who made it was removed or lost the admin role, it never reaches you',
    );
    // the safe order in words, the command only behind its copy control (calm rules C9 and C11)
    expect(failed).toHaveTextContent("an admin who stays rotates the organization's key with the agent tool");
    expect(failed.textContent).not.toContain('agent-platform');
    const copy = screen.getByTestId('orgkas.rotation.copy');
    expect(copy).toHaveTextContent('Copy the rotation command');
    expect(copy.textContent).not.toContain('agent-platform');
    const copied: string[] = [];
    Object.defineProperty(navigator, 'clipboard', {
      value: { writeText: (text: string) => Promise.resolve(void copied.push(text)) },
      configurable: true,
    });
    fireEvent.click(copy);
    await waitFor(() => expect(copied).toEqual([`agent-platform subscriptions org-rotate --org ${w.t.org}`]));
    expect(failed.textContent).not.toContain(KAS.password);
    // the form stays open with what the admin typed, the password masked
    expect(screen.getByTestId('orgkas.form.password')).toHaveAttribute('type', 'password');
    expect(w.kas.stored).toBeNull();
  });
});

/** A further organization the user founded (an active admin of it), `own` its private one, listed in the profile
 *  after the world's team organization; the hub answers its first key epoch and records a move to it. */
async function addOrg(
  w: KasWorld,
  own: boolean,
  name: string = own ? 'private' : 'team',
): Promise<{ readonly org: string; readonly moves: unknown[] }> {
  // `World.create` names every organization alike: a further one gets IDs of its own
  const world = new World(await idOf(`org ${name}`), await idOf(`wg ${name}`));
  world.add(w.t.me);
  await world.batch(w.t.me, [
    {
      type: 'genesis',
      subject: w.t.me.id,
      pub: w.t.me.identity.public(),
      default_wg: world.defaultWg,
      private: own,
    },
  ]);
  ensureOrg(w.t.store, world.org);
  setLog(w.t.store, world.org, world.log!);
  const profile = w.t.store.getState().me.profile!;
  setProfile(w.t.store, {
    ...profile,
    orgs: [...meOrgs(profile), { org_id: world.org, role: 'admin', private: own, default_wg: world.defaultWg }],
  });
  const moves: unknown[] = [];
  w.t.client.on(`POST /v1/orgs/${world.org}/credentials/rotate`, (body) => {
    for (const wrap of (body as { wraps: Record<string, unknown>[] }).wraps)
      w.t.hub.wraps.push({ ...wrap, wrapped_by: w.t.me.id });
    return {};
  });
  w.t.client.on(`POST /v1/orgs/${world.org}/kas/move`, (body) => {
    moves.push(body);
    w.t.hub.records.delete('kas');
    return { version: 2 };
  });
  return { org: world.org, moves };
}

/** The world's team organization as one an admin added the user to (`admit`, ADR-060: `consented` false). */
function addedByAdmin(w: KasWorld): void {
  const log = w.t.world.log!;
  const member = log.state.principals.get(w.t.me.id)!;
  const state = log.state.with({
    principals: new Map(log.state.principals).set(member.id, { ...member, consented: false }),
  });
  setLog(w.t.store, w.t.org, new VerifiedLog(log.entries, [...log.states.slice(0, -1), state]));
}

/** The radio of `org` in the move's choice (the shared `Picker`). */
async function target(org: string): Promise<HTMLInputElement> {
  return (await screen.findByTestId(`credentials.item.kas.move.org.${org}`)) as HTMLInputElement;
}

describe('the organization a KAS login moves to', () => {
  it('preselects the only team organization, the private one only as an explicit, labelled choice', async () => {
    const w = await kasWorld();
    const own = await addOrg(w, true);
    await seed(w.t, 'kas', KAS, { id: OWN_RECORD_ID });
    show(w);
    const choice = await screen.findByTestId('credentials.item.kas.move.org');
    expect(within(choice).getAllByRole('radio')).toHaveLength(2);
    expect(await target(w.t.org)).toBeChecked();
    expect(await target(own.org)).not.toBeChecked();
    expect((await target(own.org)).closest('label')!.textContent).toMatch(/\(private\)$/);
    expect((await target(w.t.org)).closest('label')!.textContent).not.toMatch(/private/);
    expect(screen.getByTestId('credentials.item.kas.move')).toBeEnabled();
    // the private organization's row and card say so (two organizations: each card opens from its row)
    const rows = screen.getAllByTestId('orgkas.row');
    expect(rows.find((row) => row.dataset.org === own.org)!.textContent).toMatch(/\(private\)/);
    fireEvent.click(screen.getByTestId(`orgkas.open.${own.org}`));
    fireEvent.click(screen.getByTestId(`orgkas.open.${w.t.org}`));
    const cards = await screen.findAllByTestId('orgkas.org');
    expect(cards.find((card) => card.dataset.org === own.org)).toHaveAttribute('data-private', 'true');
    expect(cards.find((card) => card.dataset.org === w.t.org)).toHaveAttribute('data-private', 'false');
    fireEvent.click(screen.getByTestId('credentials.item.kas.move'));
    await waitFor(() => expect(w.kas.stored).not.toBeNull());
    expect(own.moves).toEqual([]);
  });

  it('preselects nothing among two team organizations and moves only after a choice', async () => {
    const w = await kasWorld();
    const second = await addOrg(w, false);
    await seed(w.t, 'kas', KAS, { id: OWN_RECORD_ID });
    show(w);
    const choice = await screen.findByTestId('credentials.item.kas.move.org');
    expect(
      within(choice)
        .getAllByRole('radio')
        .filter((radio) => (radio as HTMLInputElement).checked),
    ).toEqual([]);
    const move = screen.getByTestId('credentials.item.kas.move');
    expect(move).toBeDisabled();
    fireEvent.click(move);
    expect(w.t.client.calls.some((call) => call.target.endsWith('/kas/move'))).toBe(false);
    fireEvent.click(await target(second.org));
    expect(move).toBeEnabled();
    fireEvent.click(move);
    await waitFor(() => expect(second.moves).toHaveLength(1));
    expect(w.kas.stored).toBeNull();
  });

  it('preselects no organization an admin added the user to: it moves there only after a choice', async () => {
    const w = await kasWorld();
    addedByAdmin(w);
    await seed(w.t, 'kas', KAS, { id: OWN_RECORD_ID });
    show(w);
    expect(await target(w.t.org)).not.toBeChecked();
    const move = screen.getByTestId('credentials.item.kas.move');
    expect(move).toBeDisabled();
    fireEvent.click(move);
    expect(w.t.client.calls.some((call) => call.target.endsWith('/kas/move'))).toBe(false);
    fireEvent.click(await target(w.t.org));
    expect(move).toBeEnabled();
    fireEvent.click(move);
    await waitFor(() => expect(w.kas.stored).not.toBeNull());
  });

  it('preselects the one team organization the user joined itself beside one an admin added it to', async () => {
    const w = await kasWorld();
    addedByAdmin(w);
    const joined = await addOrg(w, false);
    await seed(w.t, 'kas', KAS, { id: OWN_RECORD_ID });
    show(w);
    expect(await target(joined.org)).toBeChecked();
    expect(await target(w.t.org)).not.toBeChecked();
  });

  it.each(['missing', 'blocked'] as const)(
    'preselects nothing while the log of another organization of the user is %s: the choice stays possible',
    async (gap) => {
      const w = await kasWorld();
      const own = await addOrg(w, true);
      if (gap === 'blocked') {
        blockOrg(w.t.store, own.org, { code: 'signature_invalid', stored: null, served: null, lh: null });
      } else {
        w.t.store.update('orgs', (orgs) => ({
          ...orgs,
          byId: { ...orgs.byId, [own.org]: { ...orgs.byId[own.org]!, log: null } },
        }));
      }
      await seed(w.t, 'kas', KAS, { id: OWN_RECORD_ID });
      show(w);
      expect(await target(w.t.org)).not.toBeChecked();
      const move = screen.getByTestId('credentials.item.kas.move');
      expect(move).toBeDisabled();
      fireEvent.click(await target(w.t.org));
      expect(move).toBeEnabled();
      fireEvent.click(move);
      await waitFor(() => expect(w.kas.stored).not.toBeNull());
    },
  );

  it('never moves to another organization when the chosen one stops being a target before "Move"', async () => {
    const w = await kasWorld();
    const second = await addOrg(w, false);
    await seed(w.t, 'kas', KAS, { id: OWN_RECORD_ID });
    show(w);
    fireEvent.click(await target(second.org));
    const move = screen.getByTestId('credentials.item.kas.move');
    expect(move).toBeEnabled();
    // a membership refresh: the user left the chosen organization, the first one stays the only team organization,
    // which would be preselected without a choice
    const profile = w.t.store.getState().me.profile!;
    act(() => {
      setProfile(w.t.store, { ...profile, orgs: meOrgs(profile).filter((item) => item.org_id !== second.org) });
    });
    await waitFor(() => expect(screen.queryByTestId(`credentials.item.kas.move.org.${second.org}`)).toBeNull());
    // the choice stays shown and empty, and "Move" waits for a new one
    const choice = screen.getByTestId('credentials.item.kas.move.org');
    expect(choice).toHaveAttribute('data-chosen', '');
    expect(await target(w.t.org)).not.toBeChecked();
    expect(move).toBeDisabled();
    fireEvent.click(move);
    expect(w.t.client.calls.some((call) => call.target.endsWith('/kas/move'))).toBe(false);
    expect(w.kas.stored).toBeNull();
    // a new explicit choice moves it there
    fireEvent.click(await target(w.t.org));
    expect(move).toBeEnabled();
    fireEvent.click(move);
    await waitFor(() => expect(w.kas.stored).not.toBeNull());
    expect(second.moves).toEqual([]);
  });

  it('moves to the private organization only when it is chosen explicitly', async () => {
    const w = await kasWorld();
    // the user is admin of no team organization: only its private one
    setProfile(w.t.store, { ...w.t.store.getState().me.profile!, orgs: [] });
    const own = await addOrg(w, true);
    await seed(w.t, 'kas', KAS, { id: OWN_RECORD_ID });
    show(w);
    expect(await target(own.org)).not.toBeChecked();
    expect(screen.getByTestId('credentials.item.kas.move')).toBeDisabled();
    fireEvent.click(await target(own.org));
    fireEvent.click(screen.getByTestId('credentials.item.kas.move'));
    await waitFor(() => expect(own.moves).toHaveLength(1));
    expect((own.moves[0] as { record: { header: { owner: string } } }).record.header.owner).toBe(own.org);
  });
});

describe("the user's own KAS login from before", () => {
  it('says that it must be moved and moves it with one click, without losing it', async () => {
    const w = await kasWorld();
    await seed(w.t, 'kas', KAS, { id: OWN_RECORD_ID });
    show(w);
    const row = await screen.findByTestId('credentials.item.kas');
    expect(within(row).getByTestId('credentials.item.kas.move-needed')).toHaveTextContent(
      'This KAS login belongs to the organization now: move it there.',
    );
    expect(within(row).getByTestId('credentials.item.kas.delete')).toBeInTheDocument();
    // one organization: no choice to make
    expect(within(row).queryByTestId('credentials.item.kas.move.org')).toBeNull();
    fireEvent.click(within(row).getByTestId('credentials.item.kas.move'));
    await waitFor(() => expect(screen.queryByTestId('credentials.item.kas')).toBeNull());
    expect(await screen.findByTestId('orgkas.stored')).toHaveTextContent(`Login ${KAS.login}`);
    expect((w.kas.stored!.record.header as Record<string, unknown>).id).toBe(OWN_RECORD_ID);
    expect(page()).not.toContain(KAS.password);
  });

  it('keeps it and says why when the organization holds one already', async () => {
    const w = await kasWorld();
    await seed(w.t, 'kas', KAS, { id: OWN_RECORD_ID });
    await seedOrgKas(w, OTHER_KAS);
    show(w);
    fireEvent.click(await screen.findByTestId('credentials.item.kas.move'));
    const failed = await screen.findByTestId('credentials.item.kas.move-failed');
    expect(failed).toHaveAttribute('data-code', 'kas_exists');
    expect(failed).toHaveTextContent(
      'This organization held a KAS login of its own when you moved yours, so nothing was moved.',
    );
    expect(w.t.hub.records.has('kas')).toBe(true);
    expect(screen.getByTestId('credentials.item.kas')).toBeInTheDocument();
  });

  it('is listed as today with the switch off: no notice, no move, no organization card', async () => {
    const w = await kasWorld({ on: false });
    await seed(w.t, 'kas', KAS);
    await seedOrgKas(w, OTHER_KAS);
    show(w);
    expect(await screen.findByTestId('credentials.item.kas.detail')).toHaveTextContent(`Login ${KAS.login}`);
    expect(screen.queryByTestId('credentials.item.kas.move-needed')).toBeNull();
    expect(screen.queryByTestId('orgkas')).toBeNull();
    expect(w.t.client.calls.some((call) => call.target.includes('/kas') && call.target.startsWith('/v1/orgs/'))).toBe(
      false,
    );
  });

  it('is listed as today with org_kas on and org_subscriptions off: no notice, no move, no organization card', async () => {
    const w = await kasWorld();
    // the organization's KAS login is on exactly while both switches are on (as at the hub and in the agent tool)
    setConfig(w.t.store, { features: { org_subscriptions: false, org_kas: true } } as unknown as PlatformConfig);
    await seed(w.t, 'kas', KAS);
    show(w);
    expect(await screen.findByTestId('credentials.item.kas.detail')).toHaveTextContent(`Login ${KAS.login}`);
    expect(screen.queryByTestId('credentials.item.kas.move-needed')).toBeNull();
    expect(screen.queryByTestId('credentials.item.kas.move')).toBeNull();
    expect(screen.queryByTestId('orgkas')).toBeNull();
    expect(w.t.client.calls.some((call) => call.target.includes('/kas') && call.target.startsWith('/v1/orgs/'))).toBe(
      false,
    );
  });
});

describe('a member who is no admin', () => {
  it("sees nothing of the organization's KAS login", async () => {
    const w = await kasWorld({ member: true });
    await seedOrgKas(w);
    await seed(w.t, 'kas', KAS);
    show(w);
    await screen.findByTestId('credentials.item.kas');
    expect(screen.queryByTestId('orgkas')).toBeNull();
    expect(screen.queryByTestId('credentials.item.kas.move')).toBeNull();
    expect(screen.getByTestId('credentials.item.kas.move-needed')).toHaveTextContent(
      'Only an admin of the organization can move it there',
    );
    expect(w.t.client.calls.some((call) => call.target.startsWith(`/v1/orgs/${w.t.org}/kas`))).toBe(false);
  });

  it('is never told to move an own KAS login that does not open: an admin stores it, then the user deletes it', async () => {
    const w = await kasWorld({ member: true });
    await seed(w.t, 'kas', KAS, { id: OWN_RECORD_ID, key: Secret.random() });
    show(w);
    const row = await screen.findByTestId('credentials.item.kas');
    expect(row).toHaveAttribute('data-status', 'unverifiable');
    const note = within(row).getByRole('note');
    expect(note).toHaveAttribute('data-opens', 'false');
    expect(note).toHaveTextContent(
      'Only an admin of the organization can move it there: ask an admin to store it for the organization, then delete yours.',
    );
    // no step the user cannot take: no move here and none with the agent tool
    expect(row.textContent).not.toMatch(/move-kas|move it there with|move it to the organization here/);
    expect(within(row).queryByTestId('credentials.item.kas.move')).toBeNull();
    expect(within(row).getByTestId('credentials.item.kas.delete')).toBeInTheDocument();
  });

  it('names the repair first for an own KAS login a replaced agent wrote, then the way of a user who is no admin', async () => {
    const w = await kasWorld({ member: true });
    await seed(w.t, 'kas', KAS, { id: OWN_RECORD_ID, author: await actor('replaced agent') });
    show(w);
    const row = await screen.findByTestId('credentials.item.kas');
    expect(within(row).getByTestId('credentials.item.kas.code')).toHaveTextContent('author_not_writer');
    const note = within(row).getByRole('note');
    expect(note).toHaveTextContent(
      'First run agent-platform credentials rotate --force, which signs it again under your name. Only an admin of the organization can move it there: ask an admin to store it for the organization, then delete yours.',
    );
    const text = row.textContent!;
    expect(text.indexOf('rotate --force')).toBeLessThan(text.indexOf('then delete yours'));
    expect(text).not.toMatch(/move-kas|move it to the organization here/);
    expect(within(row).queryByTestId('credentials.item.kas.move')).toBeNull();
  });
});

/** A reveal the hub answers only when the test says so (`answer`, or `refuse` with a code). */
function delayedReveal(w: KasWorld): { readonly answer: () => Promise<void>; readonly refuse: () => Promise<void> } {
  let settle: ((fail: boolean) => void) | null = null;
  w.t.client.on(
    `POST /v1/orgs/${w.t.org}/kas/reveal`,
    (body) =>
      new Promise((resolve, reject) => {
        settle = (fail) => (fail ? reject(new HubError('forbidden', 403)) : resolve(w.kas.reveal(body as never)));
      }),
  );
  const done = async (fail: boolean) => {
    await waitFor(() => expect(settle).not.toBeNull());
    await act(async () => {
      settle!(fail);
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
  };
  return { answer: () => done(false), refuse: () => done(true) };
}

const setVisibility = (state: 'visible' | 'hidden') => {
  const spy = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue(state);
  act(() => {
    document.dispatchEvent(new Event('visibilitychange'));
  });
  return spy;
};

describe('a reveal that is still on its way', () => {
  it('shows nothing when the page was hidden meanwhile', async () => {
    const w = await kasWorld();
    await seedOrgKas(w);
    const reveal = delayedReveal(w);
    show(w);
    fireEvent.click(await screen.findByTestId('orgkas.reveal'));
    expect(screen.getByTestId('orgkas.reveal')).toBeDisabled();
    setVisibility('hidden').mockRestore();
    await reveal.answer();
    expect(screen.queryByTestId('orgkas.password')).toBeNull();
    expect(screen.getByTestId('orgkas.reveal')).toBeEnabled();
    expect(page()).not.toContain(KAS.password);
  });

  it('shows nothing when the page is hidden at the time of the answer', async () => {
    const w = await kasWorld();
    await seedOrgKas(w);
    const reveal = delayedReveal(w);
    show(w);
    fireEvent.click(await screen.findByTestId('orgkas.reveal'));
    const hidden = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('hidden');
    await reveal.answer();
    hidden.mockRestore();
    expect(screen.queryByTestId('orgkas.password')).toBeNull();
    expect(page()).not.toContain(KAS.password);
  });

  it('shows nothing after "Replace" was opened meanwhile, nor a late failure', async () => {
    const w = await kasWorld();
    await seedOrgKas(w);
    const reveal = delayedReveal(w);
    show(w);
    fireEvent.click(await screen.findByTestId('orgkas.reveal'));
    fireEvent.click(await menuAction('edit'));
    await reveal.refuse();
    expect(screen.queryByTestId('orgkas.reveal-failed')).toBeNull();
    fireEvent.click(screen.getByTestId('orgkas.form.cancel'));
    const again = delayedReveal(w);
    fireEvent.click(screen.getByTestId('orgkas.reveal'));
    fireEvent.click(await menuAction('edit'));
    await again.answer();
    expect(screen.queryByTestId('orgkas.password')).toBeNull();
    expect(page()).not.toContain(KAS.password);
  });

  it('shows nothing after "Delete" was started meanwhile', async () => {
    const w = await kasWorld();
    await seedOrgKas(w);
    const reveal = delayedReveal(w);
    show(w);
    fireEvent.click(await screen.findByTestId('orgkas.reveal'));
    fireEvent.click(await menuAction('delete'));
    await reveal.answer();
    expect(screen.queryByTestId('orgkas.password')).toBeNull();
    expect(page()).not.toContain(KAS.password);
  });

  it('shows nothing after the page was left', async () => {
    const w = await kasWorld();
    await seedOrgKas(w);
    const reveal = delayedReveal(w);
    const { router } = show(w);
    fireEvent.click(await screen.findByTestId('orgkas.reveal'));
    await act(async () => {
      await router.navigate('/elsewhere');
    });
    await reveal.answer();
    expect(screen.getByTestId('elsewhere')).toBeInTheDocument();
    expect(page()).not.toContain(KAS.password);
  });

  it('keeps a shown password while the page only becomes visible again', async () => {
    const w = await kasWorld();
    await seedOrgKas(w);
    show(w);
    fireEvent.click(await screen.findByTestId('orgkas.reveal'));
    await screen.findByTestId('orgkas.password');
    setVisibility('visible').mockRestore();
    expect(screen.getByTestId('orgkas.password')).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('orgkas.hide'));
  });
});

describe('every state of the card and the move', () => {
  it('shows the version in both languages', async () => {
    const w = await kasWorld();
    await seedOrgKas(w, KAS, { version: 3 });
    show(w);
    expect(await screen.findByTestId('orgkas.stored')).toHaveTextContent(`Login ${KAS.login}, version 3, changed`);
    const de = await kasWorld();
    await seedOrgKas(de, KAS, { version: 4 });
    document.body.innerHTML = '';
    mount(de.t, [{ path: '/settings', element: <CredentialsSection /> }], '/settings', 'de');
    expect(await screen.findByTestId('orgkas.stored')).toHaveTextContent(`Login ${KAS.login}, Version 4, geändert`);
  });

  it('says why the login could not be loaded, and when it does not open here', async () => {
    const w = await kasWorld();
    w.t.client.on(`GET /v1/orgs/${w.t.org}/kas`, () => {
      throw new HubError('forbidden', 403);
    });
    show(w);
    expect(await screen.findByTestId('orgkas.load-failed')).toHaveAttribute('data-code', 'forbidden');
    const other = await kasWorld();
    await seedOrgKas(other, KAS, { key: Secret.random() });
    document.body.innerHTML = '';
    show(other);
    expect(await screen.findByTestId('orgkas.unverifiable')).toBeInTheDocument();
    expect(screen.getByTestId('orgkas.edit')).toHaveTextContent('Replace KAS login');
    expect(screen.queryByTestId('orgkas.reveal')).toBeNull();
  });

  it('says that the read failed with "Reload" when only the key read fails, never "replace or delete it"', async () => {
    const w = await kasWorld();
    await seedOrgKas(w);
    // only the card's read of the organization's keys fails, once; every other read is the double's own
    const wraps = w.t.client.routes.get('GET /v1/wraps')!;
    let failures = 1;
    w.t.client.on('GET /v1/wraps', (body, target) => {
      if (failures > 0 && target.includes(`scope_id=${w.t.org}`)) {
        failures -= 1;
        throw new HubError('unavailable', 503);
      }
      return wraps(body, target);
    });
    show(w);
    const failed = await screen.findByTestId('orgkas.load-failed');
    expect(failures).toBe(0);
    expect(failed).toHaveAttribute('data-code', 'unavailable');
    expect(screen.queryByTestId('orgkas.unverifiable')).toBeNull();
    expect(page()).not.toContain('Replace or delete it');
    fireEvent.click(within(failed).getByTestId('orgkas.reload'));
    expect(await screen.findByTestId('orgkas.stored')).toHaveTextContent(`Login ${KAS.login}, version 1`);
    expect(screen.queryByTestId('orgkas.load-failed')).toBeNull();
  });

  it('names a key the admin lacks because the admin who made its epoch left, also on a store', async () => {
    const w = await kasWorld();
    await mixedEpochs(w);
    show(w);
    const missing = await screen.findByTestId('orgkas.unverifiable');
    expect(missing).toHaveAttribute('data-code', 'org_key_missing');
    expect(missing).toHaveTextContent(
      'If the admin who made it was removed or lost the admin role, it never reaches you',
    );
    expect(missing).not.toHaveTextContent('Replace or delete it');
    expect(missing.textContent).not.toContain('agent-platform');
    expect(screen.getByTestId('orgkas.rotation.copy')).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('orgkas.edit'));
    fireEvent.change(screen.getByTestId('orgkas.form.login'), { target: { value: OTHER_KAS.login } });
    fireEvent.change(screen.getByTestId('orgkas.form.password'), { target: { value: OTHER_KAS.password } });
    fireEvent.click(screen.getByTestId('orgkas.form.save'));
    const failed = await screen.findByTestId('orgkas.form.failed');
    expect(failed).toHaveAttribute('data-code', 'org_key_missing');
    expect(failed).not.toHaveTextContent('another admin changed the KAS login meanwhile');
  });

  it('replaces a stored login, and names a concurrent change of another admin', async () => {
    const w = await kasWorld();
    await seedOrgKas(w);
    show(w);
    fireEvent.click(await menuAction('edit'));
    expect(screen.getByTestId('orgkas.form.save')).toHaveTextContent('Replace KAS login');
    let epoch = 1;
    for (const code of ['version_conflict', 'epoch_stale']) {
      w.t.client.on(`PUT /v1/orgs/${w.t.org}/kas`, async () => {
        // a stale epoch is a concurrent change only while a newer epoch reaches the admin: a rotation of the second
        // admin, who stays, lands with every write (without it, the text of a missing key applies)
        if (code === 'epoch_stale') {
          epoch += 1;
          w.t.hub.wraps.push(await orgWrap(w.t.org, w.t.me, Secret.random(), w.cara, epoch));
        }
        throw new HubError(code, 409);
      });
      fireEvent.change(screen.getByTestId('orgkas.form.login'), { target: { value: OTHER_KAS.login } });
      fireEvent.change(screen.getByTestId('orgkas.form.password'), { target: { value: OTHER_KAS.password } });
      fireEvent.click(screen.getByTestId('orgkas.form.save'));
      expect(await screen.findByTestId('orgkas.form.failed')).toHaveTextContent('another admin changed the KAS login');
      await waitFor(() => expect(screen.getByTestId('orgkas.form.save')).toBeEnabled());
    }
  });

  it('says why a delete failed, and cancels it', async () => {
    const w = await kasWorld();
    await seedOrgKas(w);
    w.t.client.on(`DELETE /v1/orgs/${w.t.org}/kas`, () => {
      throw new HubError('forbidden', 403);
    });
    show(w);
    fireEvent.click(await menuAction('delete'));
    fireEvent.click(screen.getByTestId('orgkas.delete.confirm'));
    expect(await screen.findByTestId('orgkas.delete.failed')).toHaveAttribute('data-code', 'forbidden');
    fireEvent.click(screen.getByTestId('orgkas.delete.cancel'));
    expect(screen.queryByTestId('orgkas.delete.dialog')).toBeNull();
    // Escape closes it as well
    fireEvent.click(await menuAction('delete'));
    fireEvent.keyDown(screen.getByTestId('orgkas.delete.dialog'), { key: 'Escape' });
    expect(screen.queryByTestId('orgkas.delete.dialog')).toBeNull();
    expect(w.kas.stored).not.toBeNull();
  });

  it('deletes only the version the dialog was opened for, never one another admin stored meanwhile', async () => {
    const w = await kasWorld();
    await seedOrgKas(w);
    show(w);
    expect(await screen.findByTestId('orgkas.stored')).toHaveTextContent('version 1');
    fireEvent.click(await menuAction('delete'));
    await seedOrgKas(w, OTHER_KAS, { version: 2 }); // another admin replaced it while the dialog was open
    // and the card read it (a live reconnect): the dialog still deletes the version it was opened for
    act(() => connectionFrames.hello!(w.t.store));
    await waitFor(() => expect(screen.getByTestId('orgkas.stored')).toHaveTextContent('version 2'));
    fireEvent.click(screen.getByTestId('orgkas.delete.confirm'));
    // the refusal closes the dialog, so no click can send the old version again, and the card says why
    await waitFor(() => expect(screen.queryByTestId('orgkas.delete.dialog')).toBeNull());
    const failed = await screen.findByTestId('orgkas.delete.failed');
    expect(failed).toHaveAttribute('data-code', 'version_conflict');
    expect(failed).toHaveTextContent('Another admin changed the KAS login meanwhile, so it was not deleted.');
    expect(failed).toHaveTextContent('The card now shows the stored KAS login; use “Delete” again');
    expect(screen.queryByTestId('orgkas.delete.confirm')).toBeNull();
    expect(w.kas.deletes).toEqual([]);
    expect(w.t.client.of(`DELETE /v1/orgs/${w.t.org}/kas`)).toEqual([]);
    // the card reads the record again and shows the replacement; "Delete" opened anew deletes that one
    expect(await screen.findByTestId('orgkas.stored')).toHaveTextContent('version 2');
    fireEvent.click(await menuAction('delete'));
    expect(screen.queryByTestId('orgkas.delete.failed')).toBeNull();
    fireEvent.click(screen.getByTestId('orgkas.delete.confirm'));
    await waitFor(() => expect(w.kas.deletes).toEqual([2]));
    expect(await screen.findByTestId('orgkas.none')).toBeInTheDocument();
  });

  /** A delete refused as `version_conflict` (another admin replaced the login while the dialog was open), after which
   *  `reread` prepares the card's next read; the dialog is confirmed and has closed. */
  async function conflictThen(w: KasWorld, reread: () => Promise<void> | void): Promise<HTMLElement> {
    await seedOrgKas(w);
    show(w);
    expect(await screen.findByTestId('orgkas.stored')).toHaveTextContent('version 1');
    fireEvent.click(await menuAction('delete'));
    w.t.client.on(`DELETE /v1/orgs/${w.t.org}/kas`, async () => {
      await reread();
      throw new HubError('version_conflict', 409);
    });
    fireEvent.click(screen.getByTestId('orgkas.delete.confirm'));
    await waitFor(() => expect(screen.queryByTestId('orgkas.delete.dialog')).toBeNull());
    return screen.findByTestId('orgkas.delete.failed');
  }

  it('claims no stored login after a conflict whose read again finds none', async () => {
    const w = await kasWorld();
    // another admin deleted the login meanwhile: the read after the refusal finds none
    const failed = await conflictThen(w, () => {
      w.kas.stored = null;
    });
    expect(await screen.findByTestId('orgkas.none')).toBeInTheDocument();
    expect(failed).toHaveAttribute('data-code', 'version_conflict');
    expect(failed).toHaveTextContent('Another admin changed the KAS login meanwhile, so it was not deleted.');
    expect(failed).toHaveTextContent('Check what the card shows before you delete it again.');
    expect(failed).not.toHaveTextContent('The card now shows the stored KAS login');
    expect(failed).not.toHaveTextContent('use “Delete” again');
  });

  it('claims no stored login after a conflict whose read again fails', async () => {
    const w = await kasWorld();
    const failed = await conflictThen(w, () => {
      w.t.client.on(`GET /v1/orgs/${w.t.org}/kas`, () => {
        throw new HubError('unavailable', 503);
      });
    });
    expect(await screen.findByTestId('orgkas.load-failed')).toBeInTheDocument();
    expect(failed).toHaveTextContent('Another admin changed the KAS login meanwhile, so it was not deleted.');
    expect(failed).toHaveTextContent('Check what the card shows before you delete it again.');
    expect(failed).not.toHaveTextContent('The card now shows the stored KAS login');
    expect(w.kas.deletes).toEqual([]);
  });

  /** A login a takeover of the agent tool holds for ten minutes, the page's clock at the hub world's time; `until`. */
  async function heldByTakeover(w: KasWorld): Promise<string> {
    vi.useFakeTimers({ shouldAdvanceTime: true, now: w.t.context.now() });
    const until = new Date(w.t.context.now() + 600_000).toISOString();
    await seedOrgKas(w, { ...KAS, takeover: { by: w.cara.id, run: '0190f000-0000-7000-8000-0000000000e1', until } });
    return until;
  }

  it('never deletes a login a takeover of the agent tool holds, says until when, and deletes its next version', async () => {
    const w = await kasWorld();
    await heldByTakeover(w);
    show(w);
    fireEvent.click(await menuAction('delete'));
    fireEvent.click(screen.getByTestId('orgkas.delete.confirm'));
    // the refusal closes the dialog and the card says until when, so the old version is never sent again
    await waitFor(() => expect(screen.queryByTestId('orgkas.delete.dialog')).toBeNull());
    const failed = await screen.findByTestId('orgkas.delete.failed');
    expect(failed).toHaveAttribute('data-code', 'kas_takeover_running');
    expect(failed).toHaveTextContent(
      'The KAS login was not deleted: when you chose “Delete”, the agent tool was taking subscription mailboxes over with it.',
    );
    // `until` is the reservation's current expiry, which a running takeover extends (`Reservation.renew`)
    expect(failed).toHaveTextContent('Its reservation currently runs until');
    expect(failed).toHaveTextContent('and a running takeover extends it');
    expect(failed).toHaveTextContent('once the run has ended, delete the KAS login again if it is still stored.');
    expect(failed).not.toHaveTextContent('at the latest');
    expect(screen.getByTestId('orgkas.delete.running')).toBeInTheDocument();
    expect(w.t.client.of(`DELETE /v1/orgs/${w.t.org}/kas`)).toEqual([]);
    expect(w.kas.stored).not.toBeNull();
    // the takeover releases its reservation, which writes version 2, and the card reads it (a live reconnect)
    await seedOrgKas(w, KAS, { version: 2 });
    act(() => connectionFrames.hello!(w.t.store));
    await waitFor(() => expect(screen.getByTestId('orgkas.stored')).toHaveTextContent('version 2'));
    fireEvent.click(await menuAction('delete'));
    fireEvent.click(screen.getByTestId('orgkas.delete.confirm'));
    await waitFor(() => expect(w.kas.deletes).toEqual([2]));
  });

  it('ends the note of a takeover once its time passed, and "Delete" then deletes the same version', async () => {
    const w = await kasWorld();
    const until = await heldByTakeover(w);
    show(w);
    fireEvent.click(await menuAction('delete'));
    fireEvent.click(screen.getByTestId('orgkas.delete.confirm'));
    expect(await screen.findByTestId('orgkas.delete.failed')).toHaveAttribute('data-code', 'kas_takeover_running');
    // the run ended without its release (a crash): the record stays at version 1, its reservation runs out
    w.t.clock.now = Date.parse(until);
    act(() => vi.advanceTimersByTime(600_000 + CLOCK_MS));
    await waitFor(() => expect(screen.queryByTestId('orgkas.delete.failed')).toBeNull());
    expect(screen.getByTestId('orgkas.stored')).toHaveTextContent('version 1');
    fireEvent.click(await menuAction('delete'));
    fireEvent.click(screen.getByTestId('orgkas.delete.confirm'));
    await waitFor(() => expect(w.kas.deletes).toEqual([1]));
    expect(await screen.findByTestId('orgkas.none')).toBeInTheDocument();
  });

  it('closes the note of a failed delete with its dialog', async () => {
    const w = await kasWorld();
    await seedOrgKas(w);
    w.t.client.on(`DELETE /v1/orgs/${w.t.org}/kas`, () => {
      throw new HubError('unavailable', 503);
    });
    show(w);
    fireEvent.click(await menuAction('delete'));
    fireEvent.click(screen.getByTestId('orgkas.delete.confirm'));
    // a failure that is no refusal of the record keeps the dialog open for another try of the same record
    expect(await screen.findByTestId('orgkas.delete.failed')).toHaveAttribute('data-code', 'unavailable');
    expect(screen.getByTestId('orgkas.delete.dialog')).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('orgkas.delete.cancel'));
    expect(screen.queryByTestId('orgkas.delete.failed')).toBeNull();
  });

  /** A refused delete of version 1 while version 2 is stored: the dialog closes and the card names the refusal beside
   *  version 2. */
  async function refusedBesideVersion2(w: KasWorld): Promise<void> {
    await seedOrgKas(w);
    show(w);
    expect(await screen.findByTestId('orgkas.stored')).toHaveTextContent('version 1');
    fireEvent.click(await menuAction('delete'));
    await seedOrgKas(w, OTHER_KAS, { version: 2 });
    fireEvent.click(screen.getByTestId('orgkas.delete.confirm'));
    expect(await screen.findByTestId('orgkas.delete.failed')).toHaveAttribute('data-code', 'version_conflict');
    expect(screen.getByTestId('orgkas.stored')).toHaveTextContent('version 2');
  }

  it('ends the note of a refused delete with "Delete", and a cancelled dialog does not bring it back', async () => {
    const w = await kasWorld();
    await refusedBesideVersion2(w);
    fireEvent.click(await menuAction('delete'));
    // the dialog names version 2, the record the card shows; the note about version 1 is gone
    expect(screen.getByTestId('orgkas.delete.dialog')).toBeInTheDocument();
    expect(screen.getByTestId('orgkas.stored')).toHaveTextContent('version 2');
    expect(screen.queryByTestId('orgkas.delete.failed')).toBeNull();
    fireEvent.click(screen.getByTestId('orgkas.delete.cancel'));
    expect(screen.queryByTestId('orgkas.delete.dialog')).toBeNull();
    expect(screen.queryByTestId('orgkas.delete.failed')).toBeNull();
    // nor a refresh that reads the same version 2
    const reads = w.t.client.of(`GET /v1/orgs/${w.t.org}/kas`).length;
    act(() => connectionFrames.hello!(w.t.store));
    await waitFor(() => expect(w.t.client.of(`GET /v1/orgs/${w.t.org}/kas`).length).toBeGreaterThan(reads));
    await act(() => new Promise((resolve) => setTimeout(resolve, 50))); // its answer rendered
    expect(screen.getByTestId('orgkas.stored')).toHaveTextContent('version 2');
    expect(screen.queryByTestId('orgkas.delete.failed')).toBeNull();
    expect(w.kas.deletes).toEqual([]);
  });

  it.each(['deleted', 'newer'] as const)(
    'ends the note of a refused delete once a refresh reads the login %s',
    async (next) => {
      const w = await kasWorld();
      await refusedBesideVersion2(w);
      if (next === 'deleted') w.kas.stored = null;
      else await seedOrgKas(w, KAS, { version: 3 });
      // the card reads it (a live reconnect): the note described version 2, so it ends
      act(() => connectionFrames.hello!(w.t.store));
      await waitFor(() => expect(screen.queryByTestId('orgkas.delete.failed')).toBeNull());
      if (next === 'deleted') expect(screen.getByTestId('orgkas.none')).toBeInTheDocument();
      else expect(screen.getByTestId('orgkas.stored')).toHaveTextContent('version 3');
    },
  );

  it('ends the note of a refused delete with "Replace", and the saved note once another admin deletes the login', async () => {
    const w = await kasWorld();
    await refusedBesideVersion2(w);
    fireEvent.click(await menuAction('edit'));
    expect(screen.queryByTestId('orgkas.delete.failed')).toBeNull();
    fireEvent.change(screen.getByTestId('orgkas.form.login'), { target: { value: KAS.login } });
    fireEvent.change(screen.getByTestId('orgkas.form.password'), { target: { value: KAS.password } });
    fireEvent.click(screen.getByTestId('orgkas.form.save'));
    expect(await screen.findByTestId('orgkas.saved')).toBeInTheDocument();
    expect(screen.getByTestId('orgkas.stored')).toHaveTextContent('version 3');
    expect(screen.queryByTestId('orgkas.delete.failed')).toBeNull();
    // "stored for the organization" described version 3: a refresh that reads it deleted ends it
    w.kas.stored = null;
    act(() => connectionFrames.hello!(w.t.store));
    await waitFor(() => expect(screen.queryByTestId('orgkas.saved')).toBeNull());
    expect(screen.getByTestId('orgkas.none')).toBeInTheDocument();
  });

  it.each(['deleted', 'replaced', 'unread'] as const)(
    'never says the login is stored when the first read after the store finds it %s',
    async (next) => {
      const w = await kasWorld();
      const put = w.t.client.routes.get(`PUT /v1/orgs/${w.t.org}/kas`)!;
      const get = w.t.client.routes.get(`GET /v1/orgs/${w.t.org}/kas`)!;
      let failRead = false;
      // the store succeeds; before the card's first read after it another admin deletes or replaces the login, or that
      // read fails
      w.t.client.on(`PUT /v1/orgs/${w.t.org}/kas`, async (body, target) => {
        const answer = await put(body, target);
        if (next === 'deleted') w.kas.stored = null;
        else if (next === 'replaced') await seedOrgKas(w, OTHER_KAS, { author: w.cara, version: 2 });
        else failRead = true;
        return answer;
      });
      w.t.client.on(`GET /v1/orgs/${w.t.org}/kas`, (body, target) => {
        if (failRead) {
          failRead = false;
          throw new HubError('unavailable', 503);
        }
        return get(body, target);
      });
      show(w);
      fireEvent.click(await screen.findByTestId('orgkas.edit'));
      fireEvent.change(screen.getByTestId('orgkas.form.login'), { target: { value: KAS.login } });
      fireEvent.change(screen.getByTestId('orgkas.form.password'), { target: { value: KAS.password } });
      fireEvent.click(screen.getByTestId('orgkas.form.save'));
      await waitFor(() => expect(screen.queryByTestId('orgkas.form')).toBeNull());
      if (next === 'deleted') expect(await screen.findByTestId('orgkas.none')).toBeInTheDocument();
      else if (next === 'replaced') expect(await screen.findByTestId('orgkas.stored')).toHaveTextContent('version 2');
      else expect(await screen.findByTestId('orgkas.load-failed')).toHaveAttribute('data-code', 'unavailable');
      expect(screen.queryByTestId('orgkas.saved')).toBeNull();
      // the next read of the card (a live reconnect) does not bring the note back, also when it shows the login written
      if (next === 'unread') {
        act(() => connectionFrames.hello!(w.t.store));
        expect(await screen.findByTestId('orgkas.stored')).toHaveTextContent('version 1');
      }
      expect(screen.queryByTestId('orgkas.saved')).toBeNull();
    },
  );

  it("shows the only organization's card directly, with no control that would not close it", async () => {
    const w = await kasWorld();
    await seedOrgKas(w);
    show(w);
    expect(await screen.findByTestId('orgkas.stored')).toBeInTheDocument();
    expect(screen.getByTestId('orgkas.row')).toHaveAttribute('data-open', 'true');
    expect(screen.queryByTestId(`orgkas.open.${w.t.org}`)).toBeNull();
    expect(screen.queryByText('Close')).toBeNull();
  });

  it('names a concurrent change and any other failure of the move, and lets the choice be changed', async () => {
    const w = await kasWorld();
    await seed(w.t, 'kas', KAS, { id: OWN_RECORD_ID });
    const second = await addOrg(w, false);
    show(w);
    const other = await target(second.org);
    expect(screen.getByTestId('credentials.item.kas.move')).toBeDisabled();
    fireEvent.click(other);
    expect(await target(second.org)).toBeChecked();
    fireEvent.click(await target(w.t.org));
    expect(await target(w.t.org)).toBeChecked();
    expect(await target(second.org)).not.toBeChecked();
    for (const [code, text] of [
      ['version_conflict', 'Your KAS login changed meanwhile'],
      ['forbidden', 'Moving failed:'],
    ] as const) {
      w.t.client.on(`POST /v1/orgs/${w.t.org}/kas/move`, () => {
        throw new HubError(code, 409);
      });
      fireEvent.click(screen.getByTestId('credentials.item.kas.move'));
      await waitFor(() =>
        expect(screen.getByTestId('credentials.item.kas.move-failed')).toHaveAttribute('data-code', code),
      );
      expect(screen.getByTestId('credentials.item.kas.move-failed')).toHaveTextContent(text);
    }
  });

  it('says that the members cannot be verified when the admin lost its rights during the move', async () => {
    const w = await kasWorld({ noKey: true });
    await seed(w.t, 'kas', KAS, { id: OWN_RECORD_ID });
    const wraps = w.t.client.routes.get('GET /v1/wraps')!;
    let demoted = false;
    w.t.client.on('GET /v1/wraps', async (body, target) => {
      if (!demoted && target.includes(`scope_id=${w.t.org}`)) {
        demoted = true;
        await w.t.world.batch(w.cara, [{ type: 'role', subject: w.t.me.id, role: 'member' }]);
        setLog(w.t.store, w.t.org, w.t.world.log!);
      }
      return wraps(body, target);
    });
    show(w);
    fireEvent.click(await screen.findByTestId('credentials.item.kas.move'));
    const failed = await screen.findByTestId('credentials.item.kas.move-failed');
    expect(failed).toHaveAttribute('data-code', 'org_readers_unknown');
    expect(failed).toHaveTextContent('the members of the organization cannot be verified');
    expect(w.t.hub.records.has('kas')).toBe(true);
  });

  /** The move's failure and its rotation command inside the user's row, null when not shown. */
  const moveFailure = () =>
    within(screen.getByTestId('credentials.item.kas')).queryByTestId('credentials.item.kas.move-failed');
  const moveRotation = () => within(screen.getByTestId('credentials.item.kas')).queryByTestId('orgkas.rotation.copy');

  it('ends a failed move with its rotation command once another organization is chosen', async () => {
    const w = await kasWorld();
    await seed(w.t, 'kas', KAS, { id: OWN_RECORD_ID });
    const second = await addOrg(w, false);
    // the hub refuses the move's epoch, and no newer epoch reaches the admin: the key is missing
    w.t.client.on(`POST /v1/orgs/${w.t.org}/kas/move`, () => {
      throw new HubError('epoch_stale', 409);
    });
    show(w);
    fireEvent.click(await target(w.t.org));
    fireEvent.click(screen.getByTestId('credentials.item.kas.move'));
    await waitFor(() => expect(moveFailure()).toHaveAttribute('data-code', 'org_key_missing'));
    expect(moveFailure()).toHaveAttribute('data-org', w.t.org);
    expect(moveRotation()).toBeInTheDocument();
    // another organization chosen: neither the failure nor a rotation command for it
    fireEvent.click(await target(second.org));
    expect(await target(second.org)).toBeChecked();
    expect(moveFailure()).toBeNull();
    expect(moveRotation()).toBeNull();
    // choosing the first one again does not bring the old failure back
    fireEvent.click(await target(w.t.org));
    expect(await target(w.t.org)).toBeChecked();
    expect(moveFailure()).toBeNull();
    expect(moveRotation()).toBeNull();
    expect(second.moves).toEqual([]);
  });

  it('ignores a failure that arrives after a refresh of the memberships preselected another organization', async () => {
    const w = await kasWorld();
    await seed(w.t, 'kas', KAS, { id: OWN_RECORD_ID });
    const added: { org?: string } = {};
    let answered = false;
    // while the move to the only team organization is on its way, the user is demoted there and becomes the admin of
    // another team organization, which is preselected then; the move's answer (a missing key) comes after
    w.t.client.on(`POST /v1/orgs/${w.t.org}/kas/move`, async () => {
      await w.t.world.batch(w.cara, [{ type: 'role', subject: w.t.me.id, role: 'member' }]);
      setLog(w.t.store, w.t.org, w.t.world.log!);
      added.org = (await addOrg(w, false)).org;
      await new Promise((resolve) => setTimeout(resolve, 50)); // the page renders the new target first
      answered = true;
      throw new HubError('epoch_stale', 409);
    });
    show(w);
    fireEvent.click(await screen.findByTestId('credentials.item.kas.move'));
    await waitFor(() => expect(answered).toBe(true));
    await act(() => new Promise((resolve) => setTimeout(resolve, 50))); // the answer rendered
    // the move ended; the organization preselected meanwhile is no silent substitute: "Move" waits for an explicit
    // choice, and the page says that the organization changed
    expect(screen.getByTestId('credentials.item.kas.move')).toBeDisabled();
    expect(screen.getByTestId('credentials.item.kas.move.changed')).toBeInTheDocument();
    expect(screen.queryByTestId('credentials.item.kas.move.target')).toBeNull();
    expect(moveFailure()).toBeNull();
    expect(moveRotation()).toBeNull();
    expect(page()).not.toContain(`org-rotate --org ${added.org!}`);
    expect(w.t.hub.records.has('kas')).toBe(true);
  });
});

describe('the calm rules of the card and the move (ADR-796)', () => {
  it('shows the exact local time of the last change on demand, in the card and in the list (C7)', async () => {
    const w = await kasWorld();
    await seedOrgKas(w);
    await seed(w.t, 'kas', KAS, { id: OWN_RECORD_ID });
    show(w);
    for (const id of ['orgkas.stored.time', 'credentials.item.kas.time']) {
      const toggle = await screen.findByTestId(`${id}.toggle`);
      expect(screen.getByTestId(`${id}.exact`)).toBeEmptyDOMElement();
      fireEvent.click(toggle);
      expect(screen.getByTestId(`${id}.exact`)).not.toBeEmptyDOMElement();
    }
  });

  it('keeps the explanation closed until asked for (C6), and formats its numbers by locale (C10)', async () => {
    const w = await kasWorld();
    await seedOrgKas(w);
    show(w);
    expect(await screen.findByTestId('orgkas.info')).toHaveAccessibleName(/KAS login/);
    expect(screen.getByTestId('orgkas.readers')).toHaveTextContent('Every active admin can store, show and delete');
    expect(screen.queryByText(/of the mail provider belongs to the organization/)).toBeNull();
    fireEvent.click(screen.getByTestId('orgkas.info'));
    expect(screen.getByTestId('orgkas.info.text')).toHaveTextContent('belongs to the organization');
    fireEvent.click(screen.getByTestId('orgkas.info.close'));
    fireEvent.click(await screen.findByTestId('orgkas.reveal'));
    expect(await screen.findByTestId('orgkas.revealed')).toHaveTextContent('hidden again after 30 seconds');
    fireEvent.click(screen.getByTestId('orgkas.hide'));
    fireEvent.click(await menuAction('edit'));
    fireEvent.change(screen.getByTestId('orgkas.form.login'), { target: { value: 'X' } });
    fireEvent.click(screen.getByTestId('orgkas.form.save'));
    expect(await screen.findByTestId('orgkas.form.invalid')).toHaveTextContent(
      'at most 32 characters) and a password of at most 1,024 characters',
    );
  });

  it('says that an own KAS login that does not open cannot move from here, and where it can, before any delete', async () => {
    const w = await kasWorld();
    await seed(w.t, 'kas', KAS, { id: OWN_RECORD_ID, key: Secret.random() });
    show(w);
    const row = await screen.findByTestId('credentials.item.kas');
    expect(row).toHaveAttribute('data-status', 'unverifiable');
    const note = within(row).getByRole('note');
    expect(note).toHaveAttribute('data-opens', 'false');
    expect(note).toHaveTextContent('it does not open here, so it cannot be moved from here');
    // deleting it is never the only step: first the move on a computer where it opens
    expect(note).toHaveTextContent(
      'If it opens on another computer of yours, move it there with agent-platform credentials move-kas; only otherwise delete it',
    );
    expect(within(row).queryByTestId('credentials.item.kas.move')).toBeNull();
    expect(within(row).getByTestId('credentials.item.kas.delete')).toBeInTheDocument();
  });

  it('names the repair first for an own KAS login a replaced agent wrote, in the row and in its notice alike', async () => {
    const w = await kasWorld();
    await seed(w.t, 'kas', KAS, { id: OWN_RECORD_ID, author: await actor('replaced agent') });
    show(w);
    const row = await screen.findByTestId('credentials.item.kas');
    expect(row).toHaveAttribute('data-status', 'unverifiable');
    // the row's code: the error catalog's repair
    const code = within(row).getByTestId('credentials.item.kas.code');
    expect(code).toHaveTextContent('author_not_writer');
    expect(code).toHaveTextContent('credentials rotate --force');
    // the notice: the same repair first, then the move; deleting only when no agent of the user wrote it
    const note = within(row).getByRole('note');
    expect(note).toHaveTextContent(
      'First run agent-platform credentials rotate --force, which signs it again under your name; then move it to the organization here.',
    );
    expect(note).toHaveTextContent('Only if no agent of yours wrote it, delete it');
    expect(note).not.toHaveTextContent('so it cannot be moved');
    // the rendered instructions together: the repair is named before any delete, and nothing says to delete it alone
    const text = row.textContent!;
    expect(text.indexOf('rotate --force')).toBeGreaterThanOrEqual(0);
    expect(text.indexOf('rotate --force')).toBeLessThan(text.indexOf('delete it'));
    expect(text).not.toMatch(/Delete it, and let an admin/);
    expect(within(row).queryByTestId('credentials.item.kas.move')).toBeNull();
  });
});

/** The page becomes visible again (the section's shared refresh, `useFreshReload`). */
function returnToPage(): void {
  act(() => {
    document.dispatchEvent(new Event('visibilitychange'));
  });
}

describe("the card joins the section's refresh, and a reveal belongs to the record it shows", () => {
  it('reads an external replacement on the return to the page and ends the reveal of the record before', async () => {
    const w = await kasWorld();
    await seedOrgKas(w, KAS);
    show(w);
    fireEvent.click(await screen.findByTestId('orgkas.reveal'));
    expect(await screen.findByTestId('orgkas.password')).toHaveTextContent(KAS.password);
    // another admin replaces the login (same record, next version) while the page shows the password
    await seedOrgKas(w, OTHER_KAS, { version: 2 });
    returnToPage();
    await waitFor(() =>
      expect(screen.getByTestId('orgkas.stored')).toHaveTextContent(`Login ${OTHER_KAS.login}, version 2`),
    );
    // the password shown belonged to version 1: it is gone with it, and nothing of either is on the page
    expect(screen.queryByTestId('orgkas.password')).toBeNull();
    expect(page()).not.toContain(KAS.password);
    expect(page()).not.toContain(OTHER_KAS.password);
    // a new reveal is the one of version 2, with its own login and version
    fireEvent.click(screen.getByTestId('orgkas.reveal'));
    expect(await screen.findByTestId('orgkas.password')).toHaveTextContent(OTHER_KAS.password);
    expect(w.kas.reveals).toEqual([1, 2]);
  });

  it('reads a deletion on a live reconnect and ends the reveal', async () => {
    const w = await kasWorld();
    await seedOrgKas(w, KAS);
    show(w);
    fireEvent.click(await screen.findByTestId('orgkas.reveal'));
    await screen.findByTestId('orgkas.password');
    w.kas.stored = null;
    act(() => connectionFrames.hello!(w.t.store));
    expect(await screen.findByTestId('orgkas.none')).toBeInTheDocument();
    expect(screen.queryByTestId('orgkas.password')).toBeNull();
    expect(page()).not.toContain(KAS.password);
  });

  it('refuses a reveal of a record the page no longer shows and reads the record again', async () => {
    const w = await kasWorld();
    await seedOrgKas(w, KAS);
    show(w);
    expect(await screen.findByTestId('orgkas.stored')).toHaveTextContent(`Login ${KAS.login}, version 1`);
    // deleted and stored anew by another admin (version 1 again, another record) before the page read it
    await seedOrgKas(w, OTHER_KAS, { id: '0190f000-0000-7000-8000-0000000000d9' });
    fireEvent.click(screen.getByTestId('orgkas.reveal'));
    // no reveal of a record the page did not show: refused before any report, the card shows the new login
    await waitFor(() => expect(screen.getByTestId('orgkas.stored')).toHaveTextContent(`Login ${OTHER_KAS.login}`));
    expect(screen.queryByTestId('orgkas.password')).toBeNull();
    expect(w.t.client.of(`POST /v1/orgs/${w.t.org}/kas/reveal`)).toEqual([]);
    expect(page()).not.toContain(OTHER_KAS.password);
  });
});

/** The reads of the organizations' KAS logins (`GET /v1/orgs/{org}/kas`), all or of one organization. */
const kasReads = (w: KasWorld, org?: string): number =>
  w.t.client.calls.filter((call) =>
    org === undefined ? /^\/v1\/orgs\/[^/]+\/kas$/.test(call.target) : call.target === `/v1/orgs/${org}/kas`,
  ).length;

/** The pulls of the profile of `org` (its name, `GET /v1/scopes/{org}/events` with the profile kinds). */
const profilePulls = (w: KasWorld, org: string): number =>
  w.t.client.calls.filter((call) => call.target.startsWith(`/v1/scopes/${org}/events`)).length;

/** `count` further organizations the user is an active admin of, their profiles not read yet. */
async function manyOrgs(w: KasWorld, count: number): Promise<string[]> {
  const orgs: string[] = [];
  for (let index = 0; index < count; index += 1) orgs.push((await addOrg(w, false, `team ${index}`)).org);
  return orgs;
}

/** The verified name of `org` as its profile's pull stores it (`org.profile`, read by `selectDirectory`). */
function nameOrg(w: KasWorld, org: string, name: string): void {
  const header = { id: `profile-${org}`, kind: 'org.profile' };
  act(() =>
    putEvents(w.t.store, org, [
      {
        org,
        scopeId: org,
        scopeSeq: 1,
        receivedAt: null,
        event: { header },
        status: 'verified',
        code: null,
        header,
        body: { name },
      },
    ]),
  );
}

describe('the organizations of the KAS login: the shared overview and its full list (ADR-796 C2 to C4)', () => {
  it('lists compact rows on the landing page, reads a card only when it is opened, and links the full list', async () => {
    const w = await kasWorld();
    // twelve organizations the user is an admin of: the world's and eleven more
    const further = await manyOrgs(w, 11);
    show(w);
    await waitFor(() => expect(screen.getAllByTestId('orgkas.row')).toHaveLength(OVERVIEW_LIMIT));
    expect(screen.queryByTestId('orgkas.org')).toBeNull();
    // nothing of a KAS login is read on entry: a card reads its record only while it is open
    expect(kasReads(w)).toBe(0);
    const all = screen.getByTestId('orgkas.overview.show-all');
    expect(all).toHaveAttribute('href', KAS_ALL_PATH);
    expect(all).toHaveAttribute('data-total', '12');
    expect(all).toHaveTextContent('Show all 12');
    const first = screen.getAllByTestId('orgkas.row')[0]!.dataset.org!;
    fireEvent.click(screen.getByTestId(`orgkas.open.${first}`));
    expect(await screen.findByTestId('orgkas.org')).toHaveAttribute('data-org', first);
    await waitFor(() => expect(kasReads(w)).toBe(1));
    fireEvent.click(screen.getByTestId(`orgkas.open.${first}`));
    expect(screen.queryByTestId('orgkas.org')).toBeNull();
    // the names of every organization are read, not only of the rows shown
    for (const org of [w.t.org, ...further]) expect(profilePulls(w, org)).toBeGreaterThan(0);
  });

  it('reaches every organization on the full list, also the last one whose name was not read before', async () => {
    const w = await kasWorld();
    // more than thirty organizations, their profiles not read before the page opens
    const further = await manyOrgs(w, 30);
    // and the user's private organization, found by the word "private"
    const mine = (await addOrg(w, true, 'mine')).org;
    const orgs = [w.t.org, ...further].sort();
    mount(w.t, [{ path: KAS_ALL_PATH, element: <OrgKasAllPage /> }], KAS_ALL_PATH);
    await waitFor(() => expect(screen.getAllByTestId('orgkas.row').length).toBeGreaterThan(0));
    expect(screen.getByTestId('orgkas.all.count')).toHaveTextContent('32');
    expect(kasReads(w)).toBe(0);
    // the page reads the name of every organization, whether its row is shown or not
    await waitFor(() => {
      for (const org of orgs) expect(profilePulls(w, org)).toBeGreaterThan(0);
    });
    orgs.forEach((org, index) => nameOrg(w, org, `Firm ${String(index).padStart(2, '0')}`));
    nameOrg(w, mine, 'Mine');
    fireEvent.change(screen.getByTestId('calm.filter.search'), { target: { value: 'private' } });
    await waitFor(() => expect(screen.getAllByTestId('orgkas.row').map((row) => row.dataset.org)).toEqual([mine]));
    const last = orgs.at(-1)!;
    fireEvent.change(screen.getByTestId('calm.filter.search'), { target: { value: 'Firm 30' } });
    await waitFor(() => expect(screen.getAllByTestId('orgkas.row').map((row) => row.dataset.org)).toEqual([last]));
    fireEvent.click(screen.getByTestId(`orgkas.open.${last}`));
    expect(await screen.findByTestId('orgkas.org')).toHaveAttribute('data-org', last);
    await waitFor(() => expect(kasReads(w, last)).toBe(1));
    // the full list joins the refresh of the subscription list: an open card reads its record again
    returnToPage();
    await waitFor(() => expect(kasReads(w, last)).toBe(2));
    expect(screen.getByTestId('orgkas.all.back')).toHaveAttribute('href', '/subscriptions/access');
  });

  it("finds every target of the move by its name, also beyond the picker's rows", async () => {
    const w = await kasWorld();
    const targets = await manyOrgs(w, 22);
    await seed(w.t, 'kas', KAS, { id: OWN_RECORD_ID });
    show(w);
    const choice = await screen.findByTestId('credentials.item.kas.move.org');
    // the shared picker shows ten rows; the names of all targets are read, so its search reaches each of them
    expect(within(choice).getAllByRole('radio')).toHaveLength(10);
    await waitFor(() => {
      for (const org of targets) expect(profilePulls(w, org)).toBeGreaterThan(0);
    });
    const orgs = [w.t.org, ...targets].sort();
    orgs.forEach((org, index) => nameOrg(w, org, `Company ${String(index).padStart(2, '0')}`));
    const last = orgs.at(-1)!;
    expect(screen.queryByTestId(`credentials.item.kas.move.org.${last}`)).toBeNull();
    fireEvent.change(screen.getByTestId('credentials.item.kas.move.targets.search'), {
      target: { value: `company ${orgs.length - 1}` },
    });
    fireEvent.click(await target(last));
    expect(screen.getByTestId('credentials.item.kas.move.org')).toHaveAttribute('data-chosen', last);
    expect(within(choice).getAllByRole('radio')).toHaveLength(1);
  });
});

/** The line beside "Move" that names the target (`MoveTarget`), or null. */
const moveTarget = (): HTMLElement | null => screen.queryByTestId('credentials.item.kas.move.target');

describe('the move names its target beside "Move" at all times, and never substitutes another one silently', () => {
  it('moves to the chosen organization, named beside "Move", also while a search hides its radio', async () => {
    const w = await kasWorld();
    const further = await manyOrgs(w, 21);
    const mine = await addOrg(w, true, 'mine');
    await seed(w.t, 'kas', KAS, { id: OWN_RECORD_ID });
    show(w);
    await screen.findByTestId('credentials.item.kas.move.org');
    const orgs = [w.t.org, ...further].sort();
    orgs.forEach((org, index) => nameOrg(w, org, `Company ${String(index).padStart(2, '0')}`));
    nameOrg(w, mine.org, 'Mine');
    // nothing chosen among several: no target named, "Move" waits
    expect(moveTarget()).toBeNull();
    const search = screen.getByTestId('credentials.item.kas.move.targets.search');
    fireEvent.change(search, { target: { value: 'private' } });
    fireEvent.click(await target(mine.org));
    await waitFor(() => expect(moveTarget()).toHaveAttribute('data-org', mine.org));
    expect(moveTarget()).toHaveTextContent('Moves to: Mine (private)');
    // a search that hides the chosen radio, and one no row matches: the target stays named beside "Move"
    fireEvent.change(search, { target: { value: 'company 01' } });
    await waitFor(() => expect(screen.queryByTestId(`credentials.item.kas.move.org.${mine.org}`)).toBeNull());
    expect(moveTarget()).toHaveTextContent('Moves to: Mine (private)');
    fireEvent.change(search, { target: { value: 'no such organization' } });
    await waitFor(() => expect(screen.queryAllByRole('radio')).toHaveLength(0));
    expect(moveTarget()).toHaveTextContent('Moves to: Mine (private)');
    const move = screen.getByTestId('credentials.item.kas.move');
    expect(move).toHaveAttribute('aria-describedby', moveTarget()!.id);
    // the real move request goes to the organization named
    fireEvent.click(move);
    await waitFor(() => expect(mine.moves).toHaveLength(1));
    expect((mine.moves[0] as { record: { header: { owner: string } } }).record.header.owner).toBe(mine.org);
    expect(w.kas.stored).toBeNull();
  });

  it('asks for a choice when the preselected organization disappears with a refresh of the memberships', async () => {
    const w = await kasWorld();
    await seed(w.t, 'kas', KAS, { id: OWN_RECORD_ID });
    show(w);
    nameOrg(w, w.t.org, 'First');
    await waitFor(() => expect(moveTarget()).toHaveTextContent('Moves to: First'));
    expect(moveTarget()).toHaveAttribute('data-org', w.t.org);
    // the refresh: a second team organization, so none is preselected any more
    const added: { value?: Awaited<ReturnType<typeof addOrg>> } = {};
    await act(async () => {
      added.value = await addOrg(w, false);
    });
    const second = added.value!;
    expect(await screen.findByTestId('credentials.item.kas.move.changed')).toHaveTextContent(
      'The organization the login would move to changed when your memberships were read again.',
    );
    expect(moveTarget()).toBeNull();
    const move = screen.getByTestId('credentials.item.kas.move');
    expect(move).toBeDisabled();
    fireEvent.click(move);
    expect(w.t.client.calls.some((call) => call.target.endsWith('/kas/move'))).toBe(false);
    // an explicit choice moves it there, named beside "Move"
    fireEvent.click(await target(second.org));
    expect(moveTarget()).toHaveAttribute('data-org', second.org);
    expect(screen.queryByTestId('credentials.item.kas.move.changed')).toBeNull();
    fireEvent.click(move);
    await waitFor(() => expect(second.moves).toHaveLength(1));
    expect(w.kas.stored).toBeNull();
  });

  it('asks for a choice when a refresh of the memberships preselects another organization', async () => {
    const w = await kasWorld();
    await seed(w.t, 'kas', KAS, { id: OWN_RECORD_ID });
    show(w);
    await waitFor(() => expect(moveTarget()).toHaveAttribute('data-org', w.t.org));
    // the refresh: the user left the shown organization and became the admin of another team organization, which is
    // now the only one and would be preselected
    const added: { value?: Awaited<ReturnType<typeof addOrg>> } = {};
    await act(async () => {
      added.value = await addOrg(w, false, 'other');
      const profile = w.t.store.getState().me.profile!;
      setProfile(w.t.store, { ...profile, orgs: meOrgs(profile).filter((item) => item.org_id !== w.t.org) });
    });
    const other = added.value!;
    expect(await screen.findByTestId('credentials.item.kas.move.changed')).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByTestId(`credentials.item.kas.move.org.${w.t.org}`)).toBeNull());
    expect(await target(other.org)).not.toBeChecked();
    expect(moveTarget()).toBeNull();
    const move = screen.getByTestId('credentials.item.kas.move');
    expect(move).toBeDisabled();
    fireEvent.click(move);
    expect(w.t.client.calls.some((call) => call.target.endsWith('/kas/move'))).toBe(false);
    // confirmed explicitly: the real move goes to it
    fireEvent.click(await target(other.org));
    expect(moveTarget()).toHaveAttribute('data-org', other.org);
    fireEvent.click(move);
    await waitFor(() => expect(other.moves).toHaveLength(1));
    expect((other.moves[0] as { record: { header: { owner: string } } }).record.header.owner).toBe(other.org);
    expect(w.kas.stored).toBeNull();
  });
});

describe('the revealed password belongs to the record it was asked for', () => {
  it('is never committed beside a replacement, not even in the render that shows the replacement', async () => {
    const w = await kasWorld();
    await seedOrgKas(w, KAS);
    const together: string[] = [];
    // after every commit of the section: a password on the page beside the login of version 2 is the defect
    const check: ProfilerOnRenderCallback = () => {
      const stored = document.querySelector('[data-testid="orgkas.stored"]')?.textContent ?? '';
      const shown = document.querySelector('[data-testid="orgkas.password"]');
      if (stored.includes('version 2') && shown !== null) together.push(shown.textContent ?? '');
    };
    mount(
      w.t,
      [
        {
          path: '/settings',
          element: (
            <Profiler id="credentials" onRender={check}>
              <CredentialsSection />
            </Profiler>
          ),
        },
      ],
      '/settings',
    );
    fireEvent.click(await screen.findByTestId('orgkas.reveal'));
    expect(await screen.findByTestId('orgkas.password')).toHaveTextContent(KAS.password);
    await seedOrgKas(w, OTHER_KAS, { version: 2 });
    returnToPage();
    await waitFor(() => expect(screen.getByTestId('orgkas.stored')).toHaveTextContent('version 2'));
    expect(together).toEqual([]);
    expect(screen.queryByTestId('orgkas.copy')).toBeNull();
    expect(page()).not.toContain(KAS.password);
  });

  it('keeps every space, tab and line break of a revealed password', async () => {
    const w = await kasWorld();
    const spaced = { login: KAS.login, password: 'two  spaces\tand\na line  ' };
    await seedOrgKas(w, spaced);
    show(w);
    fireEvent.click(await screen.findByTestId('orgkas.reveal'));
    const shown = await screen.findByTestId('orgkas.password');
    expect(shown.textContent).toBe(spaced.password);
    expect(shown).toHaveClass('whitespace-pre-wrap');
    expect(shown).toHaveClass('break-all');
  });

  it('formats a large version by the locale (C10)', async () => {
    const w = await kasWorld();
    await seedOrgKas(w, KAS, { version: 12345 });
    show(w);
    expect(await screen.findByTestId('orgkas.stored')).toHaveTextContent(`Login ${KAS.login}, version 12,345, changed`);
    const de = await kasWorld();
    await seedOrgKas(de, KAS, { version: 12345 });
    document.body.innerHTML = '';
    mount(de.t, [{ path: '/settings', element: <CredentialsSection /> }], '/settings', 'de');
    expect(await screen.findByTestId('orgkas.stored')).toHaveTextContent(
      `Login ${KAS.login}, Version 12.345, geändert`,
    );
  });
});

/** `value` as JSON text, each object once (a store holds shared references), for a search of a secret in it. */
function serialized(value: unknown): string {
  const seen = new WeakSet<object>();
  return (
    JSON.stringify(value, (_key, item: unknown) => {
      if (typeof item === 'bigint') return String(item);
      if (typeof item !== 'object' || item === null) return item;
      if (seen.has(item)) return undefined;
      seen.add(item);
      return item;
    }) ?? ''
  );
}

describe("the words and the behaviour of the section on the card and its full list (06-web.md, the organization's KAS login)", () => {
  it('names the section, says while the card loads, and offers "Store KAS login" without a login', async () => {
    const w = await kasWorld();
    let release: (() => void) | null = null;
    w.t.client.on(
      `GET /v1/orgs/${w.t.org}/kas`,
      () =>
        new Promise((resolve, reject) => {
          release = () => {
            try {
              resolve(w.kas.get());
            } catch (error) {
              reject(error);
            }
          };
        }),
    );
    show(w);
    expect(await screen.findByText('KAS login of your organizations')).toBeInTheDocument();
    expect(await screen.findByTestId('orgkas.loading')).toHaveTextContent('Loading the KAS login…');
    expect(screen.getByTestId('orgkas.org')).toHaveTextContent('KAS login of the organization –');
    await waitFor(() => expect(release).not.toBeNull());
    await act(async () => release!());
    expect(await screen.findByTestId('orgkas.none')).toBeInTheDocument();
    expect(screen.queryByTestId('orgkas.loading')).toBeNull();
    expect(screen.getByTestId('orgkas.edit')).toHaveTextContent('Store KAS login');
  });

  it('labels the actions, the revealed password and the delete dialog, and keeps the password out of the store and the address', async () => {
    const w = await kasWorld();
    await seedOrgKas(w);
    const { router } = show(w);
    expect(await screen.findByTestId('orgkas.reveal')).toHaveTextContent('Show password');
    expect(screen.getByTestId('orgkas.actions.more')).toHaveAccessibleName('More actions for the KAS login');
    fireEvent.click(screen.getByTestId('orgkas.reveal'));
    expect(await screen.findByTestId('orgkas.revealed')).toHaveTextContent(
      'Password (hidden again after 30 seconds and when you leave the page):',
    );
    expect(screen.getByTestId('orgkas.copy')).toHaveTextContent('Copy password');
    expect(screen.getByTestId('orgkas.hide')).toHaveTextContent('Hide password');
    // the password lives only in the card's state: never in the store or the address
    expect(serialized(w.t.store.getState())).not.toContain(KAS.password);
    expect(serialized(router.state.location)).not.toContain(KAS.password);
    // "Replace KAS login" in the menu: its form never holds the password before
    const replace = await menuAction('edit');
    expect(replace).toHaveTextContent('Replace KAS login');
    fireEvent.click(replace);
    expect(screen.getByTestId('orgkas.form.password')).toHaveValue('');
    fireEvent.click(screen.getByTestId('orgkas.form.cancel'));
    const remove = await menuAction('delete');
    expect(remove).toHaveTextContent('Delete');
    fireEvent.click(remove);
    const dialog = screen.getByTestId('orgkas.delete.dialog');
    expect(dialog).toHaveTextContent("Delete the organization's KAS login?");
    expect(dialog).toHaveTextContent(
      'The KAS login is deleted for every admin of the organization, and the agent tool can no longer take subscription mailboxes over with it.',
    );
    expect(within(dialog).getByTestId('orgkas.delete.cancel')).toHaveTextContent('Cancel');
  });

  it('words a failed read and a record that does not open as the section says', async () => {
    const w = await kasWorld();
    w.t.client.on(`GET /v1/orgs/${w.t.org}/kas`, () => {
      throw new HubError('forbidden', 403);
    });
    show(w);
    expect(await screen.findByTestId('orgkas.load-failed')).toHaveTextContent('The KAS login could not be loaded:');
    const other = await kasWorld();
    await seedOrgKas(other, KAS, { key: Secret.random() });
    document.body.innerHTML = '';
    show(other);
    const unopened = await screen.findByTestId('orgkas.unverifiable');
    expect(unopened).toHaveTextContent('The stored KAS login cannot be opened here (');
    expect(unopened).toHaveTextContent('Replace or delete it.');
  });

  it('words every failure, reads the card again after a refused reveal, and deletes the same record on another try', async () => {
    const w = await kasWorld();
    await seedOrgKas(w);
    w.t.client.on(`POST /v1/orgs/${w.t.org}/kas/reveal`, () => {
      throw new HubError('forbidden', 403);
    });
    w.t.client.on(`PUT /v1/orgs/${w.t.org}/kas`, () => {
      throw new HubError('forbidden', 403);
    });
    w.t.client.on(`DELETE /v1/orgs/${w.t.org}/kas`, () => {
      throw new HubError('unavailable', 503);
    });
    show(w);
    await screen.findByTestId('orgkas.stored');
    const reads = kasReads(w);
    fireEvent.click(screen.getByTestId('orgkas.reveal'));
    expect(await screen.findByTestId('orgkas.reveal-failed')).toHaveTextContent('The password could not be shown:');
    // the reveal's own read of the record, then the card's read again
    await waitFor(() => expect(kasReads(w)).toBe(reads + 2));
    fireEvent.click(await menuAction('edit'));
    fireEvent.change(screen.getByTestId('orgkas.form.login'), { target: { value: OTHER_KAS.login } });
    fireEvent.change(screen.getByTestId('orgkas.form.password'), { target: { value: OTHER_KAS.password } });
    fireEvent.click(screen.getByTestId('orgkas.form.save'));
    expect(await screen.findByTestId('orgkas.form.failed')).toHaveTextContent('Storing failed:');
    fireEvent.click(screen.getByTestId('orgkas.form.cancel'));
    fireEvent.click(await menuAction('delete'));
    fireEvent.click(screen.getByTestId('orgkas.delete.confirm'));
    expect(await screen.findByTestId('orgkas.delete.failed')).toHaveTextContent('Deleting failed:');
    // the dialog stays for the same record: another try deletes it
    w.t.client.on(`DELETE /v1/orgs/${w.t.org}/kas`, (_body, target) => w.kas.delete(target));
    fireEvent.click(screen.getByTestId('orgkas.delete.confirm'));
    await waitFor(() => expect(w.kas.deletes).toEqual([1]));
    expect(await screen.findByTestId('orgkas.none')).toBeInTheDocument();
  });

  it('reads an open card again at the interval of the subscription list', async () => {
    const w = await kasWorld();
    await seedOrgKas(w);
    vi.useFakeTimers({ shouldAdvanceTime: true });
    show(w);
    await screen.findByTestId('orgkas.stored');
    const reads = kasReads(w);
    act(() => {
      vi.advanceTimersByTime(SUBSCRIPTIONS_REFRESH_MS);
    });
    await waitFor(() => expect(kasReads(w)).toBeGreaterThan(reads));
  });

  it('offers the rotation command beside a missing key of a reveal and of a move', async () => {
    const w = await kasWorld();
    await seedOrgKas(w);
    show(w);
    await screen.findByTestId('orgkas.stored');
    // the second admin made epoch 2 and sealed the login under it, then was demoted: the reveal finds the key missing
    await mixedEpochs(w);
    fireEvent.click(screen.getByTestId('orgkas.reveal'));
    const refused = await screen.findByTestId('orgkas.reveal-failed');
    expect(refused).toHaveAttribute('data-code', 'org_key_missing');
    // the command follows the reveal's own failure (the card read again names the key as well)
    const next = refused.nextElementSibling;
    expect(
      next?.getAttribute('data-testid') === 'orgkas.rotation.copy' ||
        next?.querySelector('[data-testid="orgkas.rotation.copy"]') != null,
    ).toBe(true);
    const mover = await kasWorld();
    await seed(mover.t, 'kas', KAS, { id: OWN_RECORD_ID });
    // the hub refuses the move's epoch, and no newer epoch reaches the admin: the key is missing
    mover.t.client.on(`POST /v1/orgs/${mover.t.org}/kas/move`, () => {
      throw new HubError('epoch_stale', 409);
    });
    document.body.innerHTML = '';
    show(mover);
    fireEvent.click(await screen.findByTestId('credentials.item.kas.move'));
    const failed = await screen.findByTestId('credentials.item.kas.move-failed');
    expect(failed).toHaveAttribute('data-code', 'org_key_missing');
    expect(within(screen.getByTestId('credentials.item.kas')).getByTestId('orgkas.rotation.copy')).toBeInTheDocument();
  });

  it('names each row with "Open" and "Close" and each card from the verified log, private ones marked', async () => {
    const w = await kasWorld();
    const own = (await addOrg(w, true, 'mine')).org;
    show(w);
    await waitFor(() => expect(screen.getAllByTestId('orgkas.row')).toHaveLength(2));
    nameOrg(w, w.t.org, 'Firm');
    nameOrg(w, own, 'Mine');
    await waitFor(() =>
      expect(screen.getByTestId(`orgkas.open.${own}`).closest('[data-testid="orgkas.row"]')).toHaveTextContent(
        'Mine (private)',
      ),
    );
    const open = screen.getByTestId(`orgkas.open.${own}`);
    expect(open).toHaveTextContent('Open');
    fireEvent.click(open);
    expect(screen.getByTestId(`orgkas.open.${own}`)).toHaveTextContent('Close');
    expect(await screen.findByTestId('orgkas.org')).toHaveTextContent('KAS login of the organization – Mine (private)');
    fireEvent.click(screen.getByTestId(`orgkas.open.${own}`));
    fireEvent.click(screen.getByTestId(`orgkas.open.${w.t.org}`));
    expect(await screen.findByTestId('orgkas.org')).toHaveTextContent('KAS login of the organization – Firm');
    expect(screen.getByTestId('orgkas.org')).not.toHaveTextContent('(private)');
  });

  it('orders the full list by the names, which only the browser knows', async () => {
    const w = await kasWorld();
    const own = (await addOrg(w, true, 'mine')).org;
    mount(w.t, [{ path: KAS_ALL_PATH, element: <OrgKasAllPage /> }], KAS_ALL_PATH);
    await waitFor(() => expect(screen.getAllByTestId('orgkas.row')).toHaveLength(2));
    const names = () => screen.getAllByTestId('orgkas.row').map((row) => /Alpha|Zebra/.exec(row.textContent!)?.[0]);
    nameOrg(w, w.t.org, 'Zebra');
    nameOrg(w, own, 'Alpha');
    await waitFor(() => expect(names()).toEqual(['Zebra', 'Alpha']));
    fireEvent.change(screen.getByTestId('orgkas.all.sort'), { target: { value: 'name' } });
    await waitFor(() => expect(names()).toEqual(['Alpha', 'Zebra']));
    expect(screen.getAllByTestId('orgkas.row')[0]).toHaveTextContent('Alpha (private)');
  });

  it('titles the full list, names its way back and shows its remaining rows at the end', async () => {
    const w = await kasWorld();
    // more organizations than the window's 50 rows
    await manyOrgs(w, 54);
    mount(w.t, [{ path: KAS_ALL_PATH, element: <OrgKasAllPage /> }], KAS_ALL_PATH);
    expect(await screen.findByTestId('orgkas.all.title')).toHaveTextContent('KAS login of every organization');
    expect(screen.getByTestId('orgkas.all.back')).toHaveTextContent('Model access');
    expect(screen.getByTestId('calm.filter.search')).toHaveAccessibleName('Search organizations');
    await waitFor(() => expect(screen.getAllByTestId('orgkas.row').length).toBeGreaterThan(0));
    expect(screen.getAllByTestId('orgkas.row')).toHaveLength(50);
    readOn('orgkas.all.rows');
    await waitFor(() => expect(screen.getAllByTestId('orgkas.row')).toHaveLength(55));
  });
});
