// U-WEB-ui-subscriptions (owner order of 2026-12-23: "bei all diesen abos muss die email addresse des abos stehen.
// 'name nocht nicht bekannt' ist nicht erlaubt"; ADR-1892 amendment of 2026-12-23): the one name of a subscription
// (`subscriptionNames` of `texts.ts`) for every kind of row - one the organization owns, one a person shares, one of
// the operator's pool, an own record, the second program's login, a token file - as an admin and as a plain member
// sees it: its e-mail address, sealed for the members by whoever may open the record; where none can be shown, exactly
// that with the ID and the step that repairs it, never a person's name or "Name not known yet". A member of another
// organization reads none of it. Every address is invented (example.com).
import { act, cleanup, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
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

const titleOf = (key: string) =>
  screen.getAllByTestId('title').find((item) => item.dataset.key === key)!.firstChild!.textContent;

afterEach(cleanup);

describe('the one name of every subscription', () => {
  it('titles the rows of a plain member with the addresses the right authors sealed', async () => {
    // the reader is a plain member (bob); ada is the organization's admin
    const t = await credWorld({ member: true });
    setPhase(t.store, 'unlocked');
    const owner = t.ada.id;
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
    expect(titleOf('operator:seat-file')).toContain('Token file seat-file – it has no address');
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
