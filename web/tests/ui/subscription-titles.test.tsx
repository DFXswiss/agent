// U-WEB-ui-subscriptions (owner order of 2026-12-23: "bei all diesen abos muss die email addresse des abos stehen.
// 'name nocht nicht bekannt' ist nicht erlaubt"; ADR-1892 amendment of 2026-12-23): the one name of a subscription
// (`subscriptionNames` of `texts.ts`) for every kind of row - one the organization owns, one a person shares, one of
// the operator's pool, an own record, the second program's login, a token file - as an admin and as a plain member
// sees it: its e-mail address, sealed for the members by whoever may open the record; where none can be shown, exactly
// that with the ID and the step that repairs it, never a person's name or "Name not known yet". A member of another
// organization reads none of it. Every address is invented (example.com).
import { act, cleanup, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import { HubError } from '../../src/core/net/signedFetch';
import type { Store } from '../../src/core/store';
import { setProfile } from '../../src/core/store/slices/me';
import { setPhase } from '../../src/core/store/slices/session';
import type { SubscriptionRow } from '../../src/core/subscriptions/subscriptions';
import { useTexts } from '../../src/ui/subscriptions/texts';
import { credWorld } from '../core/credentials/world';
import { addresses } from './addresses-world';
import { mount } from './chat-world';

const ORG_OWNED = '0190f000-0000-7000-8000-000000000b01';
const PERSON_SHARE = '0190f000-0000-7000-8000-000000000b02';
const POOLED = '0190f000-0000-7000-8000-000000000b03';
const OWN = '0190f000-0000-7000-8000-000000000b04';
const PROGRAM = '0190f000-0000-7000-8000-000000000b05';
const OTHER_ORG = '0190f000-0000-7000-8000-000000000bf0';

const base = {
  provider: 'claude',
  primary: false,
  name: null,
  note: null,
  email: null,
  status: 'measured',
  code: null,
  state: null,
  reading: null,
  changedAt: null,
  need: null,
  mailbox: false,
} as const;

const shared = (key: string, owner: string | null, orgs: readonly string[]): SubscriptionRow => ({
  ...base,
  key,
  source: 'shared',
  use: { pool: owner === null, orgs },
  shared: { owner },
});

function Titles({ rows }: { readonly rows: readonly SubscriptionRow[] }) {
  const { title, detail } = useTexts();
  return (
    <ul>
      {rows.map((row) => (
        <li key={row.key} data-testid="title" data-key={row.key}>
          {title(row)}
          {detail(row) !== null && <span data-testid="detail"> | {detail(row)}</span>}
        </li>
      ))}
    </ul>
  );
}

/** The verified platform log of the store with `operator` the one holder of the platform role `operator`. */
function withOperator(store: Store, operator: string): void {
  store.update('orgs', (orgs) => {
    const platform = orgs.platform!;
    const state = new Proxy(platform.state, {
      get(target, key) {
        if (key === 'hasRole') return (user: string, role: string) => user === operator && role === 'operator';
        const value: unknown = Reflect.get(target, key);
        return typeof value === 'function' ? (value as (...args: unknown[]) => unknown).bind(target) : value;
      },
    });
    return { ...orgs, platform: { ...platform, state } };
  });
}

const titleOf = (key: string) =>
  screen.getAllByTestId('title').find((item) => item.dataset.key === key)!.firstChild!.textContent;

afterEach(cleanup);

describe('the one name of every subscription', () => {
  it('titles the rows of a plain member with the addresses the right authors sealed', async () => {
    // the reader is a plain member (bob); ada is the organization's admin
    const t = await credWorld({ member: true });
    setPhase(t.store, 'unlocked');
    const owner = t.ada.id;
    // the admin holds the platform role `operator` here, so the pool's address can be stored in this organization
    withOperator(t.store, t.ada.id);
    addresses(t.store, t.org, {
      [ORG_OWNED]: ['org-seat@example.com', t.ada.id],
      [PERSON_SHARE]: ['adas-seat@example.com', owner],
    });
    // a member who is no admin cannot rename the organization's subscription
    addresses(t.store, t.org, { [ORG_OWNED]: ['renamed-by-member@example.com', t.me.id] });
    const rows = [
      shared(ORG_OWNED, t.org, [t.org]),
      shared(PERSON_SHARE, owner, [t.org]),
      shared(POOLED, null, []),
      { ...base, key: OWN, source: 'record', primary: true, email: 'mine@example.com', use: 'own' } as SubscriptionRow,
      { ...base, key: PROGRAM, provider: 'openai', source: 'program', use: 'own' } as SubscriptionRow,
      { ...base, key: 'operator:seat-file', source: 'operator', name: 'seat-file', use: { pool: true, orgs: [] } } as SubscriptionRow, // prettier-ignore
    ];
    mount(t, [{ path: '/', element: <Titles rows={rows} /> }], '/');
    await waitFor(() => expect(titleOf(ORG_OWNED)).toBe('org-seat@example.com'));
    expect(titleOf(PERSON_SHARE)).toBe('adas-seat@example.com');
    // the pool's address is the operator's to store: that fact with the ID, never a name
    expect(titleOf(POOLED)).toBe(
      `Address not stored yet (subscription ${POOLED}) – the operator opens “My subscriptions”, which stores it for the members.`,
    );
    // the own record by its address, "own sessions" its second line
    expect(titleOf(OWN)).toBe('mine@example.com');
    expect(screen.getAllByTestId('title').find((item) => item.dataset.key === OWN)).toHaveTextContent('own sessions');
    // the own login of the second program before its address is sealed: that fact with the repair, its program as
    // second line
    expect(titleOf(PROGRAM)).toBe(
      `No address known (subscription ${PROGRAM}) – its ChatGPT login names no address; log it in again under “Model access”, then it shows its account's address.`,
    );
    expect(titleOf('operator:seat-file')).toContain(
      'Token file seat-file (subscription operator:seat-file) – it has no address',
    );
    expect(document.body).not.toHaveTextContent('Name not known yet');
    expect(document.body).not.toHaveTextContent('Subscription of');
    // the reader's browser sealed the address its access token names (`ownProgramRecord`): the title
    act(() => addresses(t.store, t.org, { [PROGRAM]: ['my-gpt@example.com', t.me.id] }));
    await waitFor(() => expect(titleOf(PROGRAM)).toBe('my-gpt@example.com'));
    expect(screen.getAllByTestId('title').find((item) => item.dataset.key === PROGRAM)).toHaveTextContent(
      'Your ChatGPT subscription',
    );
  });

  it("titles another person's own subscription by the address its owner sealed where its row is visible", async () => {
    const t = await credWorld({ member: true });
    setPhase(t.store, 'unlocked');
    // the admin's own subscription served sessions of the organization: the owner sealed its address there
    addresses(t.store, t.org, { [OWN]: ['adas-own@example.com', t.ada.id] });
    function Served() {
      const { titleById } = useTexts();
      return <p data-testid="served">{titleById(OWN, t.ada.id)}</p>;
    }
    mount(t, [{ path: '/', element: <Served /> }], '/');
    await waitFor(() => expect(screen.getByTestId('served')).toHaveTextContent(/^adas-own@example\.com$/));
  });

  it("says who stores a missing address: the organization's admins, the owner", async () => {
    const t = await credWorld({ member: true });
    setPhase(t.store, 'unlocked');
    mount(
      t,
      [
        {
          path: '/',
          element: <Titles rows={[shared(ORG_OWNED, t.org, [t.org]), shared(PERSON_SHARE, t.ada.id, [t.org])]} />,
        },
      ],
      '/',
    );
    await waitFor(() =>
      expect(titleOf(ORG_OWNED)).toBe(
        `Address not stored yet (subscription ${ORG_OWNED}) – an admin of the organization opens “My subscriptions”, which stores it for every member.`,
      ),
    );
    expect(titleOf(PERSON_SHARE)).toBe(
      `Address not stored yet (subscription ${PERSON_SHARE}) – the person who owns the subscription opens “My subscriptions”, which stores it for the members.`,
    );
  });

  it('reads nothing of an organization the reader is no member of', async () => {
    const t = await credWorld();
    setPhase(t.store, 'unlocked');
    // events of another organization's scope (which the browser could never open) name nothing here
    addresses(t.store, OTHER_ORG, { [ORG_OWNED]: ['elsewhere@example.com', t.me.id] });
    mount(t, [{ path: '/', element: <Titles rows={[shared(ORG_OWNED, OTHER_ORG, [OTHER_ORG])]} /> }], '/');
    await waitFor(() => expect(titleOf(ORG_OWNED)).toContain(`(subscription ${ORG_OWNED})`));
    expect(document.body).not.toHaveTextContent('elsewhere@example.com');
  });

  it('says that the address is not loaded when the read failed, never that it is not stored', async () => {
    // Review 1 of pull request 2260 (D8): a failed read is no answer; the reload repairs it
    const t = await credWorld({ member: true });
    setPhase(t.store, 'unlocked');
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => {
      throw new HubError('unavailable', 503);
    });
    mount(
      t,
      [
        {
          path: '/',
          element: <Titles rows={[shared(ORG_OWNED, t.org, [t.org]), shared(PERSON_SHARE, t.ada.id, [t.org])]} />,
        },
      ],
      '/',
    );
    await waitFor(() =>
      expect(titleOf(ORG_OWNED)).toBe(`Address not loaded (subscription ${ORG_OWNED}) – reload the page.`),
    );
    expect(titleOf(PERSON_SHARE)).toBe(`Address not loaded (subscription ${PERSON_SHARE}) – reload the page.`);
    expect(document.body).not.toHaveTextContent('not stored yet');
  });

  it("names the step that works for a pool's subscription where the operator is no member", async () => {
    // Review 1 of pull request 2260 (D3): an organization's scope has no key a non-member could seal to, so the
    // operator cannot store the address of its pool's subscription in an organization it is no member of
    const t = await credWorld({ member: true });
    setPhase(t.store, 'unlocked');
    const operator = '0190f000-0000-7000-8000-0000000008fe';
    withOperator(t.store, operator);
    mount(t, [{ path: '/', element: <Titles rows={[shared(POOLED, null, [])]} /> }], '/');
    await waitFor(() =>
      expect(titleOf(POOLED)).toBe(
        `Address not stored (pool subscription ${POOLED}) – its address reaches only organizations with a platform operator as a member; an admin of this organization adds a platform operator as a member, then the operator's next visit to “My subscriptions” stores it.`,
      ),
    );
    // once the operator is a member (here: the admin holds the role), its own step is named again
    act(() => withOperator(t.store, t.ada.id));
    await waitFor(() => expect(titleOf(POOLED)).toContain('the operator opens “My subscriptions”'));
  });

  it("says that a pool's address is not loaded while the platform log that names the operators cannot be read", async () => {
    // Review 1 of pull request 2260 (D8): without the verified platform log nobody is known as the operator
    const t = await credWorld({ member: true });
    setPhase(t.store, 'unlocked');
    t.store.update('orgs', (orgs) => ({ ...orgs, platform: null }));
    mount(t, [{ path: '/', element: <Titles rows={[shared(POOLED, null, [])]} /> }], '/');
    await waitFor(() => expect(titleOf(POOLED)).toBe(`Address not loaded (subscription ${POOLED}) – reload the page.`));
    expect(document.body).not.toHaveTextContent('the operator opens');
  });

  it("titles an organization's subscription by its admins' step also where the reader cannot open the organization", async () => {
    // Review 1 of pull request 2260 (D9): an owner the reader knows as an organization is never taken for a person
    const t = await credWorld({ member: true });
    setPhase(t.store, 'unlocked');
    const known = '0190f000-0000-7000-8000-0000000000e7';
    setProfile(t.store, {
      orgs: [
        { org_id: t.org, role: 'member', private: true, default_wg: t.wg },
        { org_id: known, role: 'member', private: false, default_wg: t.wg },
      ],
      settings: { model_access: 'auto', model_id: null, locale: 'en' },
    });
    mount(t, [{ path: '/', element: <Titles rows={[shared(ORG_OWNED, known, [known])]} /> }], '/');
    await waitFor(() =>
      expect(titleOf(ORG_OWNED)).toBe(
        `Address not stored yet (subscription ${ORG_OWNED}) – an admin of the organization opens “My subscriptions”, which stores it for every member.`,
      ),
    );
  });

  it('says it in German', async () => {
    const t = await credWorld({ member: true });
    setPhase(t.store, 'unlocked');
    mount(t, [{ path: '/', element: <Titles rows={[shared(ORG_OWNED, t.org, [t.org])]} /> }], '/', 'de');
    await waitFor(() =>
      expect(titleOf(ORG_OWNED)).toBe(
        `Adresse noch nicht hinterlegt (Abo ${ORG_OWNED}) – ein Admin der Organisation öffnet „Meine Abos“, dann wird sie für alle Mitglieder hinterlegt.`,
      ),
    );
    expect(document.body).not.toHaveTextContent('Name noch nicht bekannt');
  });
});
