// U-WEB-ui-subscriptions (owner order of 2026-12-23: every subscription shows its e-mail address, a placeholder name
// is not allowed; ADR-1892 section 6e: none is stored without it): the one name of a subscription
// (`subscriptionNames` of `texts.ts`) for every kind of row - one the organization owns, one a person shares, one of
// the operator's pool, an own record, one of the second provider, a token file - as a plain member sees it: its e-mail
// address, which the hub returns with the row sealed for the reader's organization and the load opens with that
// organization's member key. Where it is not opened here the record ID names the subscription, never a sentence, a
// person's name or "Name not known yet". A sealed address opens only for its organization, epoch and record. Every
// address is invented (example.com).
import { cleanup, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import { Secret } from '../../src/core/crypto/secret';
import { sealAddress } from '../../src/core/crypto/subaddress';
import { setPhase } from '../../src/core/store/slices/session';
import { hubAddress } from '../../src/core/subscriptions/addresses';
import { openSharedAddresses, sharedRows, type SubscriptionRow } from '../../src/core/subscriptions/subscriptions';
import { useTexts } from '../../src/ui/subscriptions/texts';
import { credWorld } from '../core/credentials/world';
import { sealedAddress, type WireAddress } from './addresses-world';
import { mount } from './chat-world';

const ORG_OWNED = '0190f000-0000-7000-8000-000000000b01';
const PERSON_SHARE = '0190f000-0000-7000-8000-000000000b02';
const POOLED = '0190f000-0000-7000-8000-000000000b03';
const OWN = '0190f000-0000-7000-8000-000000000b04';
const PROGRAM = '0190f000-0000-7000-8000-000000000b05';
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
const item = (id: string, owner: string | null, orgs: readonly string[], address: WireAddress) => ({
  id,
  owner_id: owner,
  via: { pool: owner === null, orgs },
  reading: null,
  address,
});

const second = (email: string | null): SubscriptionRow =>
  ({
    ...base,
    key: PROGRAM,
    provider: 'openai',
    source: 'record',
    ownSessions: true,
    use: { pool: false, orgs: [] },
    email,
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

const rowOf = (key: string) => screen.getAllByTestId('title').find((node) => node.dataset.key === key)!;
const titleOf = (key: string) => rowOf(key).firstChild!.textContent;

afterEach(cleanup);

describe('the one name of every subscription', () => {
  it('titles the rows of a plain member with the addresses their rows carry, opened with the member key', async () => {
    // the reader is a plain member (bob); ada is the organization's admin
    const t = await credWorld({ member: true });
    setPhase(t.store, 'unlocked');
    const sealed = (id: string, email: string) => sealedAddress(t.store, t.org, id, email);
    const body = {
      shared: [
        item(ORG_OWNED, t.org, [t.org], await sealed(ORG_OWNED, 'org-seat@example.com')),
        item(PERSON_SHARE, t.ada.id, [t.org], await sealed(PERSON_SHARE, 'adas-seat@example.com')),
        item(POOLED, null, [], await sealed(POOLED, 'pool-seat@example.com')),
      ],
    };
    const rows = [
      ...(await openSharedAddresses(t.store.getState(), sharedRows(body))),
      {
        ...base,
        key: OWN,
        source: 'record',
        ownSessions: true,
        email: 'mine@example.com',
        use: { pool: false, orgs: [] },
      } as SubscriptionRow,
      second('my-gpt@example.com'),
      { ...base, key: 'operator:seat-file', source: 'operator', name: 'seat-file', use: { pool: true, orgs: [] } } as SubscriptionRow, // prettier-ignore
    ];
    mount(t, [{ path: '/', element: <Titles rows={rows} /> }], '/');
    await waitFor(() => expect(titleOf(ORG_OWNED)).toBe('org-seat@example.com'));
    expect(titleOf(PERSON_SHARE)).toBe('adas-seat@example.com');
    expect(titleOf(POOLED)).toBe('pool-seat@example.com');
    // the own record by its address, "own sessions" its second line
    expect(titleOf(OWN)).toBe('mine@example.com');
    expect(rowOf(OWN)).toHaveTextContent('own sessions');
    // one of the second provider alike
    expect(titleOf(PROGRAM)).toBe('my-gpt@example.com');
    expect(rowOf(PROGRAM)).toHaveTextContent('own sessions');
    // a token file is no record and has no address: its label
    expect(titleOf('operator:seat-file')).toBe('seat-file');
    expect(document.body).not.toHaveTextContent('Name not known yet');
    expect(document.body).not.toHaveTextContent('Subscription of');
  });

  it.each(['en', 'de'] as const)(
    'names one whose address is not opened here by its record ID alone (%s)',
    async (locale) => {
      const t = await credWorld({ member: true });
      setPhase(t.store, 'unlocked');
      const record = (key: string, changes: Partial<SubscriptionRow>) =>
        ({ ...base, key, source: 'record', use: null, ...changes }) as SubscriptionRow;
      const rows = [
        // the hub holds its address, sealed under a key this browser does not hold
        record(OWN, { status: 'login_needed', need: { cause: 'token_expired', blocker: 'manual', since: 0 } }),
        // one that does not verify is never named by what it claims
        record(ORG_OWNED, { status: 'unverifiable', code: 'header_invalid', email: 'claimed@example.com' }),
        second(null),
      ];
      mount(t, [{ path: '/', element: <Titles rows={rows} /> }], '/', locale);
      await waitFor(() => expect(titleOf(OWN)).toBe(OWN));
      expect(titleOf(ORG_OWNED)).toBe(ORG_OWNED);
      expect(titleOf(PROGRAM)).toBe(PROGRAM);
      expect(document.body).not.toHaveTextContent('claimed@example.com');
      expect(document.body).not.toHaveTextContent(/address|adresse/i);
    },
  );

  it('opens an address only with the key, organization and record it is sealed for', async () => {
    const t = await credWorld({ member: true });
    setPhase(t.store, 'unlocked');
    // sealed for another organization, whose member key the reader does not hold
    const foreignKey = Secret.of(Uint8Array.from({ length: 32 }, (_, index) => 255 - index));
    const slot = { orgId: OTHER_ORG, epoch: 1, recordId: ORG_OWNED };
    const elsewhere: WireAddress = {
      sealed: { org_id: OTHER_ORG, epoch: 1, sealed: await sealAddress(foreignKey, slot, 'elsewhere@example.com') },
    };
    // sealed for another record: it does not open as this one
    const moved = await sealedAddress(t.store, t.org, OWN, 'moved@example.com');
    const body = {
      shared: [item(ORG_OWNED, t.org, [t.org], elsewhere), item(PERSON_SHARE, t.ada.id, [t.org], moved)],
    };
    const rows = await openSharedAddresses(t.store.getState(), sharedRows(body));
    mount(t, [{ path: '/', element: <Titles rows={rows} /> }], '/');
    await waitFor(() => expect(titleOf(ORG_OWNED)).toBe(ORG_OWNED));
    expect(titleOf(PERSON_SHARE)).toBe(PERSON_SHARE);
    expect(document.body).not.toHaveTextContent('elsewhere@example.com');
    expect(document.body).not.toHaveTextContent('moved@example.com');
  });

  it('names a shared row by its record ID until the load opened its address', async () => {
    const t = await credWorld({ member: true });
    setPhase(t.store, 'unlocked');
    const sealed = await sealedAddress(t.store, t.org, ORG_OWNED, 'org-seat@example.com');
    const rows = sharedRows({ shared: [item(ORG_OWNED, t.org, [t.org], sealed)] });
    mount(t, [{ path: '/', element: <Titles rows={rows} /> }], '/');
    await waitFor(() => expect(titleOf(ORG_OWNED)).toBe(ORG_OWNED));
  });

  it('reads only the address form the hub sends', () => {
    expect(hubAddress({ sealed: { org_id: OTHER_ORG, epoch: 2, sealed: 'x' } })).toEqual({
      orgId: OTHER_ORG,
      epoch: 2,
      sealed: 'x',
    });
    for (const malformed of [
      null,
      'team@example.com',
      { sealed: null },
      { sealed: { org_id: OTHER_ORG, epoch: '2', sealed: 'x' } },
      { sealed: { org_id: OTHER_ORG, epoch: 2 } },
    ])
      expect(hubAddress(malformed)).toBeNull();
  });

  it('names a row that lacks its part by its ID, a token file by its key', async () => {
    const t = await credWorld({ member: true });
    setPhase(t.store, 'unlocked');
    const row = (key: string, extra: Partial<SubscriptionRow>) =>
      ({ ...base, key, source: 'record', ownSessions: true, use: null, ...extra }) as SubscriptionRow;
    const rows = [
      row(ORG_OWNED, { source: 'shared' }),
      row('operator:seat-file', { source: 'operator' }),
      second(null),
      row(OWN, { status: 'unverifiable' }),
    ];
    mount(t, [{ path: '/', element: <Titles rows={rows} /> }], '/');
    await waitFor(() => expect(titleOf(ORG_OWNED)).toBe(ORG_OWNED));
    // a token file without a label is named by its key
    expect(titleOf('operator:seat-file')).toBe('operator:seat-file');
    expect(titleOf(PROGRAM)).toBe(PROGRAM);
    expect(titleOf(OWN)).toBe(OWN);
  });

  it('titles a served subscription of another owner by the address its entry carried', async () => {
    const t = await credWorld({ member: true });
    setPhase(t.store, 'unlocked');
    function Served() {
      const { titleById } = useTexts();
      return (
        <>
          <p data-testid="served">{titleById(OWN, 'adas-own@example.com')}</p>
          <p data-testid="closed">{titleById(PERSON_SHARE, null)}</p>
        </>
      );
    }
    mount(t, [{ path: '/', element: <Served /> }], '/');
    await waitFor(() => expect(screen.getByTestId('served')).toHaveTextContent(/^adas-own@example\.com$/));
    expect(screen.getByTestId('closed').textContent).toBe(PERSON_SHARE);
  });
});
