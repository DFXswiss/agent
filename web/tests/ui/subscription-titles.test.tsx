// U-WEB-ui-subscriptions (owner order of 2026-12-23: every subscription shows its e-mail address, a placeholder name
// is not allowed; ADR-1892 section 6c as amended on 2026-12-23): the one name of a
// subscription (`subscriptionNames` of `texts.ts`) for every kind of row - one the organization owns, one a person
// shares, one of the operator's pool, an own record, the second program's login, a token file - as a plain member sees
// it: its e-mail address, which the hub returns with the row sealed for the reader's organization and the load opens
// with that organization's member key; where none can be shown, exactly why with the ID and the step that repairs it,
// never a person's name or "Name not known yet". A sealed address opens only for its organization, epoch and record.
// Every address is invented (example.com).
import { cleanup, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import { Secret } from '../../src/core/crypto/secret';
import { sealAddress } from '../../src/core/crypto/subaddress';
import { setPhase } from '../../src/core/store/slices/session';
import { hubAddress, type RowAddress } from '../../src/core/subscriptions/addresses';
import { openSharedAddresses, sharedRows, type SubscriptionRow } from '../../src/core/subscriptions/subscriptions';
import { useTexts } from '../../src/ui/subscriptions/texts';
import { credWorld } from '../core/credentials/world';
import { missingAddress, sealedAddress, type WireAddress } from './addresses-world';
import { mount } from './chat-world';

const ORG_OWNED = '0190f000-0000-7000-8000-000000000b01';
const PERSON_SHARE = '0190f000-0000-7000-8000-000000000b02';
const POOLED = '0190f000-0000-7000-8000-000000000b03';
const OWN = '0190f000-0000-7000-8000-000000000b04';
const PROGRAM = '0190f000-0000-7000-8000-000000000b05';
const CLEARED = '0190f000-0000-7000-8000-000000000b06';
const OTHER_ORG = '0190f000-0000-7000-8000-000000000bf0';

const base = {
  provider: 'claude',
  ownSessions: false,
  plainLogin: false,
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

/** A shared row of the list as the hub returns it (`sharedRows`), with its address. */
const item = (id: string, owner: string | null, orgs: readonly string[], address: WireAddress | undefined) => ({
  id,
  owner_id: owner,
  via: { pool: owner === null, orgs },
  reading: null,
  ...(address === undefined ? {} : { address }),
});

const program = (address: RowAddress | undefined): SubscriptionRow =>
  ({
    ...base,
    key: PROGRAM,
    provider: 'openai',
    source: 'program',
    ownSessions: true,
    use: null,
    program: address,
  }) as SubscriptionRow;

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
  screen.getAllByTestId('title').find((node) => node.dataset.key === key)!.firstChild!.textContent;

afterEach(cleanup);

describe('the one name of every subscription', () => {
  it('titles the rows of a plain member with the addresses their rows carry, opened with the member key', async () => {
    // the reader is a plain member (bob); ada is the organization's admin
    const t = await credWorld({ member: true });
    setPhase(t.store, 'unlocked');
    const body = {
      shared: [
        item(ORG_OWNED, t.org, [t.org], await sealedAddress(t.store, t.org, ORG_OWNED, 'org-seat@example.com')),
        item(
          PERSON_SHARE,
          t.ada.id,
          [t.org],
          await sealedAddress(t.store, t.org, PERSON_SHARE, 'adas-seat@example.com'),
        ),
        item(POOLED, null, [], missingAddress('outside')),
        item(CLEARED, t.org, [t.org], missingAddress('admins_login')),
      ],
    };
    const shared = await openSharedAddresses(t.store.getState(), sharedRows(body));
    const rows = [
      ...shared,
      {
        ...base,
        key: OWN,
        source: 'record',
        ownSessions: true,
        email: 'mine@example.com',
        use: { pool: false, orgs: [] },
      } as SubscriptionRow,
      program({ status: 'found', email: 'my-gpt@example.com' }),
      { ...base, key: 'operator:seat-file', source: 'operator', name: 'seat-file', use: { pool: true, orgs: [] } } as SubscriptionRow, // prettier-ignore
    ];
    mount(t, [{ path: '/', element: <Titles rows={rows} /> }], '/');
    await waitFor(() => expect(titleOf(ORG_OWNED)).toBe('org-seat@example.com'));
    expect(titleOf(PERSON_SHARE)).toBe('adas-seat@example.com');
    // Limit 2: only the operator who owns the pool's subscription can seal its address, once a member of the
    // organization (Review 2 of #2312, finding 4)
    expect(titleOf(POOLED)).toBe(
      `Address not stored (pool subscription ${POOLED}) – only the platform operator who owns this subscription ` +
        `can store it, and that operator is no member of this organization; an admin of this organization asks ` +
        `the platform's support, naming the subscription's ID, to add that operator as a member, whose next visit ` +
        `to “All subscriptions” stores it.`,
    );
    // Limit 1: a login with a new account cleared it; the next visit of an admin stores the new one
    expect(titleOf(CLEARED)).toBe(
      `Address cleared by a login with a new account (subscription ${CLEARED}) – an admin of the ` +
        `organization opens “Organization subscriptions that need action”, which stores the new one for every member.`,
    );
    // the own record by its address, "own sessions" its second line
    expect(titleOf(OWN)).toBe('mine@example.com');
    expect(screen.getAllByTestId('title').find((node) => node.dataset.key === OWN)).toHaveTextContent('own sessions');
    // the own login of the second program by the address its opened record names, its program as second line
    expect(titleOf(PROGRAM)).toBe('my-gpt@example.com');
    expect(screen.getAllByTestId('title').find((node) => node.dataset.key === PROGRAM)).toHaveTextContent(
      'Your ChatGPT subscription',
    );
    expect(titleOf('operator:seat-file')).toContain(
      'Token file seat-file (subscription operator:seat-file) – it has no address',
    );
    expect(document.body).not.toHaveTextContent('Name not known yet');
    expect(document.body).not.toHaveTextContent('Subscription of');
  });

  it('says who stores a missing address and why the own program login names none', async () => {
    const t = await credWorld({ member: true });
    setPhase(t.store, 'unlocked');
    const body = {
      shared: [
        item(ORG_OWNED, t.org, [t.org], missingAddress('admins')),
        item(PERSON_SHARE, t.ada.id, [t.org], missingAddress('owner')),
        item(CLEARED, t.ada.id, [t.org], missingAddress('owner_login')),
      ],
    };
    const rows = [
      ...(await openSharedAddresses(t.store.getState(), sharedRows(body))),
      program({ status: 'missing', reason: 'program' }),
    ];
    mount(t, [{ path: '/', element: <Titles rows={rows} /> }], '/');
    await waitFor(() =>
      expect(titleOf(ORG_OWNED)).toBe(
        `Address not stored yet (subscription ${ORG_OWNED}) – an admin of the organization opens ` +
          `“Organization subscriptions that need action”, which stores it for every member.`,
      ),
    );
    expect(titleOf(PERSON_SHARE)).toBe(
      `Address not stored yet (subscription ${PERSON_SHARE}) – the person who owns the subscription opens ` +
        `“All subscriptions”, which stores it for the members.`,
    );
    expect(titleOf(CLEARED)).toBe(
      `Address cleared by a login with a new account (subscription ${CLEARED}) – the person who owns the ` +
        `subscription opens “All subscriptions”, which stores the new one for the members.`,
    );
    expect(titleOf(PROGRAM)).toBe(
      `No address known (subscription ${PROGRAM}) – its ChatGPT login names no address; log it in again ` +
        `under “Model access”, then it shows its account's address.`,
    );
  });

  it('opens an address only with the key, organization and record it is sealed for', async () => {
    const t = await credWorld({ member: true });
    setPhase(t.store, 'unlocked');
    // sealed for another organization, whose member key the reader does not hold
    const foreignKey = Secret.of(Uint8Array.from({ length: 32 }, (_, index) => 255 - index));
    const elsewhere: WireAddress = {
      sealed: {
        org_id: OTHER_ORG,
        epoch: 1,
        sealed: await sealAddress(
          foreignKey,
          { orgId: OTHER_ORG, epoch: 1, recordId: ORG_OWNED },
          'elsewhere@example.com',
        ),
      },
      missing: null,
    };
    // sealed for another record: it does not open as this one
    const moved = await sealedAddress(t.store, t.org, OWN, 'moved@example.com');
    const body = {
      shared: [item(ORG_OWNED, t.org, [t.org], elsewhere), item(PERSON_SHARE, t.ada.id, [t.org], moved)],
    };
    const rows = await openSharedAddresses(t.store.getState(), sharedRows(body));
    mount(t, [{ path: '/', element: <Titles rows={rows} /> }], '/');
    await waitFor(() =>
      expect(titleOf(ORG_OWNED)).toBe(`Address not loaded (subscription ${ORG_OWNED}) – reload the page.`),
    );
    expect(titleOf(PERSON_SHARE)).toBe(
      `Address cannot be opened (subscription ${PERSON_SHARE}) – reload the page; if it stays, whoever ` +
        `stores it opens a page, which stores it anew: an admin “Organization subscriptions that need action” ` +
        `for an organization's subscription, else its owner “All subscriptions”.`,
    );
    expect(document.body).not.toHaveTextContent('elsewhere@example.com');
    expect(document.body).not.toHaveTextContent('moved@example.com');
  });

  it('says the address is loading until the load opened it, and not loaded from a hub that sent none', async () => {
    const t = await credWorld({ member: true });
    setPhase(t.store, 'unlocked');
    const body = {
      shared: [
        item(ORG_OWNED, t.org, [t.org], await sealedAddress(t.store, t.org, ORG_OWNED, 'org-seat@example.com')),
        item(PERSON_SHARE, t.ada.id, [t.org], undefined),
      ],
    };
    mount(t, [{ path: '/', element: <Titles rows={sharedRows(body)} /> }], '/');
    await waitFor(() => expect(titleOf(ORG_OWNED)).toBe('Loading the address …'));
    expect(titleOf(PERSON_SHARE)).toBe(`Address not loaded (subscription ${PERSON_SHARE}) – reload the page.`);
  });

  it('reads only the address forms the hub sends', () => {
    expect(hubAddress({ sealed: null, missing: 'admins' })).toEqual({ missing: 'admins' });
    expect(hubAddress({ sealed: { org_id: OTHER_ORG, epoch: 2, sealed: 'x' }, missing: null })).toEqual({
      sealed: { orgId: OTHER_ORG, epoch: 2, sealed: 'x' },
    });
    for (const malformed of [
      null,
      'team@example.com',
      { sealed: null, missing: 'person' },
      { sealed: null, missing: null },
      { sealed: { org_id: OTHER_ORG, epoch: 2, sealed: 'x' }, missing: 'admins' },
      { sealed: { org_id: OTHER_ORG, epoch: '2', sealed: 'x' }, missing: null },
    ])
      expect(hubAddress(malformed)).toBeNull();
  });

  it('says why a row that lacks its part names no address: another owner, a file, a login, a record', async () => {
    const t = await credWorld({ member: true });
    setPhase(t.store, 'unlocked');
    const row = (key: string, extra: Partial<SubscriptionRow>) =>
      ({ ...base, key, source: 'record', ownSessions: true, use: null, ...extra }) as SubscriptionRow;
    const rows = [
      row(ORG_OWNED, { source: 'shared' }),
      row('operator:seat-file', { source: 'operator' }),
      program(undefined),
      row(OWN, { status: 'unverifiable' }),
    ];
    mount(t, [{ path: '/', element: <Titles rows={rows} /> }], '/');
    await waitFor(() =>
      expect(titleOf(ORG_OWNED)).toBe(`Address not loaded (subscription ${ORG_OWNED}) – reload the page.`),
    );
    // a token file without a label is named by its key
    expect(titleOf('operator:seat-file')).toContain('Token file operator:seat-file');
    expect(titleOf(PROGRAM)).toBe('Loading the address …');
    expect(titleOf(OWN)).toBe(
      `Address cannot be read: the subscription does not verify (subscription ${OWN}) – log it in again.`,
    );
  });

  it('titles a served subscription of another owner by the address its entry carried', async () => {
    const t = await credWorld({ member: true });
    setPhase(t.store, 'unlocked');
    function Served() {
      const { titleById } = useTexts();
      return (
        <>
          <p data-testid="served">{titleById(OWN, { status: 'found', email: 'adas-own@example.com' })}</p>
          <p data-testid="missing">{titleById(PERSON_SHARE, { status: 'missing', reason: 'owner' })}</p>
        </>
      );
    }
    mount(t, [{ path: '/', element: <Served /> }], '/');
    await waitFor(() => expect(screen.getByTestId('served')).toHaveTextContent(/^adas-own@example\.com$/));
    expect(screen.getByTestId('missing')).toHaveTextContent(`Address not stored yet (subscription ${PERSON_SHARE})`);
  });

  it('says it in German', async () => {
    const t = await credWorld({ member: true });
    setPhase(t.store, 'unlocked');
    const rows = sharedRows({ shared: [item(ORG_OWNED, t.org, [t.org], missingAddress('admins'))] });
    mount(t, [{ path: '/', element: <Titles rows={rows} /> }], '/', 'de');
    await waitFor(() =>
      expect(titleOf(ORG_OWNED)).toBe(
        `Adresse noch nicht hinterlegt (Abo ${ORG_OWNED}) – ein Admin der Organisation öffnet ` +
          `„Organisations-Abos mit Handlungsbedarf“, ` +
          `dann wird sie für alle Mitglieder hinterlegt.`,
      ),
    );
    expect(document.body).not.toHaveTextContent('Name noch nicht bekannt');
  });
});
