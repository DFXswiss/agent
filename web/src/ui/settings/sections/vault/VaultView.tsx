// The agent vault of the user (ADR-101 decision 5, ADR-904 stage S1e; 06-web.md section 8.5): one collection at a
// time - the personal one, an organization's or a workgroup's, chosen by name - with its items by their metadata only
// (name, kind, purpose, tags, version, expiry, revocation; the policy and the VM release behind "Details"), "Add an
// item" where the user writes the collection, and per item its actions (`VaultItem`). No value of an item is ever in
// this view except the one field the user reveals in an own personal item (`VaultReveal`).
//
// A calm landing page (ADR-796): the section shares the page "Connections" with GitHub, the mailboxes and Telegram, so it
// shows a compact overview - the hub's figures of the collection and its first `LANDING` items (`Overview`,
// `OverviewList`) - and "Show all {n}" leads to the sub-page `/settings/connections/vault?collection=<key>`
// (`VaultAllPage`, the shared `FullListPage` with the windowed list `settings.vault`, a search over name, purpose and
// tags). The choice of the collection is native <option>s of the user's collections. The items loaded belong to the
// collection they were read for (`useVault`): when the chosen collection leaves the user's collections (a blocked log,
// a lost access) the view falls back to the personal one and reads it. Loaded on demand by `index.tsx` and the route of
// the sub-page, so it is not part of the first load.
import { useCallback, useEffect, useMemo, useState } from 'react';
import '../../../../core/i18n/lazy/vault-view';
import { formatNumber } from '../../../../core/i18n';
import { requestErrorCode } from '../../../../core/requests/client';
import { type Collection, collectionKey, collections, loadVault, type VaultEntry } from '../../../../core/vault/items';
import { FullListPage } from '../../../calm/FullListPage';
import { Overview, OverviewList } from '../../../calm/Overview';
import { CLOCK_MS } from '../../../calm/TimeLabel';
import { useQueryParam } from '../../../calm/useQuery';
import { useNow } from '../../../countdown/useNow';
import { useStore } from '../../../hooks/useStore';
import { useI18n } from '../../../i18n';
import type { RowProps } from '../../../lists/WindowedList';
import { useDirectory } from '../../../screens/tasks/hooks';
import { useAppEnv } from '../../../shell/context';
import { BUTTON, PRIMARY } from '../credentials/DevicePicker';
import { useReason } from '../github/reason';
import { VaultForm } from './VaultForm';
import { VaultItem } from './VaultItem';

/** The items the landing page shows (ADR-796 C2/C3: the section shares its page with three others, and an item is a
 *  card with its actions); every item is on the sub-page. */
export const LANDING = 3;
/** The sub-page of the full list (ADR-642: below its landing page `/settings/connections`). */
export const ALL_PATH = '/settings/connections/vault';
/** The address key of the collection on the sub-page. */
export const COLLECTION_KEY = 'collection';

/** A row of the lists: the item and what its card needs of the view. */
interface Row {
  readonly entry: VaultEntry;
  readonly writable: boolean;
  readonly onChanged: () => void;
}

const rowKey = (row: Row): string => row.entry.meta.id;
const sameRow = (a: Row, b: Row): boolean =>
  a.entry === b.entry && a.writable === b.writable && a.onChanged === b.onChanged;
const rowText = (row: Row): string => [row.entry.name ?? '', row.entry.purpose ?? '', ...row.entry.tags].join(' ');

/** The item is released into the VMs of a task now: the hub keeps the release of an item after its time has passed
 *  and on a revoked item, and treats both as no release (`agent_hub.vault.store`). */
const releasedNow = (entry: VaultEntry, now: number): boolean =>
  entry.meta.vm !== null && entry.meta.revokedAt === null && Date.parse(entry.meta.vm.until) > now;

function ItemRow({ item }: RowProps<Row>) {
  return <VaultItem item={item.entry} writable={item.writable} onChanged={item.onChanged} />;
}

/** What was read, always for the collection `key` names. */
type State =
  | { readonly kind: 'loading'; readonly key: string; readonly items: readonly VaultEntry[] | null }
  | { readonly kind: 'ready'; readonly key: string; readonly items: readonly VaultEntry[] }
  | { readonly kind: 'error'; readonly key: string; readonly code: string };

/** The user's collections, from the verified logs of the store. */
function useCollections(): Collection[] {
  const { app } = useAppEnv();
  const me = useStore((state) => state.me, app.store);
  const orgs = useStore((state) => state.orgs, app.store);
  return useMemo(() => collections({ me, orgs }), [me, orgs]);
}

/** The items of `current`, read again on `reload`; a state read for another collection is never shown: another key
 *  starts reading `current` (the chosen collection changed, or left the user's collections). */
function useVault(current: Collection | undefined) {
  const { app } = useAppEnv();
  const key = current === undefined ? '' : collectionKey(current);
  const [read, setState] = useState<State>({ kind: 'loading', key, items: null });
  const state: State = read.key === key ? read : { kind: 'loading', key, items: null };
  if (read !== state) setState(state);
  const reload = useCallback(
    () => setState((was) => ({ kind: 'loading', key: was.key, items: was.kind === 'ready' ? was.items : null })),
    [],
  );
  const loading = state.kind === 'loading';
  useEffect(() => {
    if (current === undefined || !loading) return;
    let live = true;
    loadVault(app.tasks, current).then(
      (items) => live && setState({ kind: 'ready', key, items }),
      (error: unknown) => live && setState({ kind: 'error', key, code: requestErrorCode(error) }),
    );
    return () => {
      live = false;
    };
  }, [app, current, key, loading]);
  const items = state.kind === 'error' ? null : state.items;
  const rows = useMemo(
    () => (items ?? []).map((entry): Row => ({ entry, writable: current?.writable === true, onChanged: reload })),
    [items, current, reload],
  );
  return { state, reload, rows };
}

/** The options of one organization: its own collection and those of its workgroups, by their names. */
function OrgOptions({ org, items }: { readonly org: string; readonly items: readonly Collection[] }) {
  const { t } = useI18n();
  const directory = useDirectory(org, true);
  const name = directory.orgName ?? t('vault-view.collection.unnamed-org');
  return (
    <optgroup label={name}>
      {items.map((item) => (
        <option key={collectionKey(item)} value={collectionKey(item)}>
          {item.scope === 'org'
            ? t('vault-view.collection.org', { org: name })
            : t('vault-view.collection.wg', {
                workgroup: directory.workgroups.get(item.scopeId) ?? t('vault-view.collection.unnamed-wg'),
              })}
        </option>
      ))}
    </optgroup>
  );
}

/** The name of a collection in words (the sub-page's introduction). */
function CollectionName({ collection }: { readonly collection: Collection }) {
  const { t } = useI18n();
  const directory = useDirectory(collection.org ?? '', collection.org !== null);
  if (collection.org === null) return <>{t('vault-view.collection.personal')}</>;
  const org = directory.orgName ?? t('vault-view.collection.unnamed-org');
  return (
    <>
      {collection.scope === 'org'
        ? t('vault-view.collection.org', { org })
        : t('vault-view.collection.wg', {
            workgroup: directory.workgroups.get(collection.scopeId) ?? t('vault-view.collection.unnamed-wg'),
          })}
    </>
  );
}

/** The state of a list that is not read yet: loading, or the failure with "Try again"; null once it is read. */
function LoadState({ state, reload }: { readonly state: State; readonly reload: () => void }) {
  const { t } = useI18n();
  const reason = useReason();
  if (state.kind === 'loading' && state.items === null)
    return (
      <p aria-live="polite" data-testid="vault.items-loading">
        {t('vault-view.loading')}
      </p>
    );
  if (state.kind !== 'error') return null;
  return (
    <>
      <p role="alert" data-testid="vault.failed" data-code={state.code}>
        {t('vault-view.load-failed', { reason: reason(state.code) })}
      </p>
      <button type="button" className={BUTTON} onClick={reload} data-testid="vault.retry">
        {t('vault-view.retry')}
      </button>
    </>
  );
}

export function VaultSection() {
  const { t, locale } = useI18n();
  const found = useCollections();
  const [chosen, setChosen] = useState<string | null>(null);
  const current = found.find((item) => collectionKey(item) === chosen) ?? found[0];
  const { state, reload, rows } = useVault(current);
  const [adding, setAdding] = useState(false);
  // the clock of the view's time labels (`TimeLabel`): a release whose time has passed counts no more
  const now = useNow(true, CLOCK_MS);
  if (current === undefined) return <p data-testid="vault.signed-out">{t('vault-view.signed-out')}</p>;
  const key = collectionKey(current);
  const byOrg = [...new Set(found.flatMap((item) => (item.org === null ? [] : [item.org])))];
  const count = (value: number) => formatNumber(value, locale);
  const figures = [
    { id: 'items', label: t('vault-view.figure.items'), value: count(rows.length) },
    {
      id: 'revoked',
      label: t('vault-view.figure.revoked'),
      value: count(rows.filter((row) => row.entry.meta.revokedAt !== null).length),
    },
    {
      id: 'vm',
      label: t('vault-view.figure.vm'),
      value: count(rows.filter((row) => releasedNow(row.entry, now)).length),
    },
  ];
  return (
    <div
      className="flex flex-col gap-3"
      data-testid="vault.section"
      data-collection={current.scope}
      data-state={state.kind}
    >
      <p className="text-sm text-gray-600">{t('vault-view.intro')}</p>
      <label className="flex flex-col gap-1">
        <span>{t('vault-view.collection')}</span>
        <select
          className="min-h-11 rounded border border-gray-400 px-2"
          value={key}
          onChange={(event) => {
            setChosen(event.target.value);
            setAdding(false);
          }}
          data-testid="vault.collection"
        >
          <option value={collectionKey(found[0]!)}>{t('vault-view.collection.personal')}</option>
          {byOrg.map((org) => (
            <OrgOptions key={org} org={org} items={found.filter((item) => item.org === org)} />
          ))}
        </select>
      </label>
      <p className="text-sm text-gray-600" data-testid="vault.collection.about">
        {t(
          current.scope === 'cred'
            ? 'vault-view.about.personal'
            : current.writable
              ? 'vault-view.about.shared'
              : 'vault-view.about.read-only',
        )}
      </p>
      {current.writable &&
        (adding ? (
          <VaultForm
            collection={current}
            item={null}
            onSaved={() => {
              setAdding(false);
              reload();
            }}
            onClose={() => setAdding(false)}
          />
        ) : (
          <button type="button" className={PRIMARY} onClick={() => setAdding(true)} data-testid="vault.add">
            {t('vault-view.add')}
          </button>
        ))}
      <LoadState state={state} reload={reload} />
      {state.kind === 'ready' && rows.length === 0 && <p data-testid="vault.empty">{t('vault-view.empty')}</p>}
      {rows.length > 0 && (
        <Overview
          figures={figures}
          total={rows.length}
          limit={LANDING}
          allTo={`${ALL_PATH}?${COLLECTION_KEY}=${encodeURIComponent(key)}`}
          testId="vault.overview"
        >
          <OverviewList
            items={rows}
            getKey={rowKey}
            Row={ItemRow}
            label={t('vault-view.list')}
            limit={LANDING}
            testId="vault.items"
          />
        </Overview>
      )}
    </div>
  );
}

/** The sub-page of the full list (`/settings/connections/vault?collection=<key>`; module comment): every item of the
 *  collection the address names - the personal one when it names none or one the user cannot see. */
export function VaultAllPage() {
  const { t } = useI18n();
  const found = useCollections();
  const [chosen] = useQueryParam(COLLECTION_KEY);
  const current = found.find((item) => collectionKey(item) === chosen) ?? found[0];
  const { state, reload, rows } = useVault(current);
  if (current === undefined) return <p data-testid="vault.signed-out">{t('vault-view.signed-out')}</p>;
  // ready once the items are known: a re-read after an action keeps the rows, their count and the acted-on card (as the
  // landing page does); only the first read and a failure show the load state
  const known = state.kind !== 'error' && state.items !== null;
  return (
    <FullListPage<Row>
      title={t('vault-view.all.title')}
      back={{ to: '/settings/connections', label: t('vault-view.all.back') }}
      intro={
        <p className="text-sm text-gray-700" data-testid="vault.all.collection">
          {t('vault-view.all.collection')} <CollectionName collection={current} />
        </p>
      }
      listId="settings.vault"
      items={rows}
      getKey={rowKey}
      Row={ItemRow}
      same={sameRow}
      text={rowText}
      searchLabel={t('vault-view.all.search')}
      ready={known}
      empty={
        known ? <p data-testid="vault.empty">{t('vault-view.empty')}</p> : <LoadState state={state} reload={reload} />
      }
      testId="vault.all"
    />
  );
}

export default VaultSection;
