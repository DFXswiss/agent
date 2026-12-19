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
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import '../../../../core/i18n/lazy/vault-view';
import { formatNumber } from '../../../../core/i18n';
import { requestErrorCode } from '../../../../core/requests/client';
import {
  type Collection,
  collectionKey,
  collections,
  readVault,
  type VaultEntry,
  type VaultRead,
} from '../../../../core/vault/items';
import { FullListPage } from '../../../calm/FullListPage';
import { Overview, OverviewList } from '../../../calm/Overview';
import { useQueryParam } from '../../../calm/useQuery';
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

function ItemRow({ item }: RowProps<Row>) {
  return <VaultItem item={item.entry} writable={item.writable} onChanged={item.onChanged} />;
}

/** What was read, always for the collection `key` names: the entries and the hub's figures of the collection. */
type State =
  | { readonly kind: 'loading'; readonly key: string; readonly read: VaultRead | null }
  | { readonly kind: 'ready'; readonly key: string; readonly read: VaultRead }
  | { readonly kind: 'error'; readonly key: string; readonly code: string };

/** The user's collections, from the verified logs of the store. */
function useCollections(): Collection[] {
  const { app } = useAppEnv();
  const me = useStore((state) => state.me, app.store);
  const orgs = useStore((state) => state.orgs, app.store);
  return useMemo(() => collections({ me, orgs }), [me, orgs]);
}

/** The items of `current`, read again on `reload`; a state read for another collection is never shown: another key
 *  starts reading `current` (the chosen collection changed, or left the user's collections). Every `reload` starts a
 *  read of its own (`generation`), keeps the items while they are known - also during an earlier re-read - and an
 *  older answer is discarded, so a second action during a re-read is shown once its own read arrives. */
function useVault(current: Collection | undefined) {
  const { app } = useAppEnv();
  const key = current === undefined ? '' : collectionKey(current);
  const [held, setState] = useState<State>({ kind: 'loading', key, read: null });
  const [generation, setGeneration] = useState(0);
  const state: State = held.key === key ? held : { kind: 'loading', key, read: null };
  if (held !== state) setState(state);
  // The read in force, stamped at once by `reload`: an answer of an older read that lands after `reload` and before
  // the next commit (the cleanup of its effect has not run yet) is discarded too.
  const request = useRef(0);
  const reload = useCallback(() => {
    request.current += 1;
    setState((was) => ({ kind: 'loading', key: was.key, read: was.kind === 'error' ? null : was.read }));
    setGeneration((was) => was + 1);
  }, []);
  const loading = state.kind === 'loading';
  useEffect(() => {
    if (current === undefined || !loading) return;
    let live = true;
    const stamp = request.current;
    const inForce = (): boolean => live && stamp === request.current;
    readVault(app.tasks, current).then(
      (read) => inForce() && setState({ kind: 'ready', key, read }),
      (error: unknown) => inForce() && setState({ kind: 'error', key, code: requestErrorCode(error) }),
    );
    return () => {
      live = false;
    };
  }, [app, current, key, loading, generation]);
  const read = state.kind === 'error' ? null : state.read;
  const rows = useMemo(
    () =>
      (read?.entries ?? []).map((entry): Row => ({ entry, writable: current?.writable === true, onChanged: reload })),
    [read, current, reload],
  );
  return { state, reload, rows, counts: read?.counts ?? null };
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
  if (state.kind === 'loading' && state.read === null)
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
  const { state, reload, rows, counts } = useVault(current);
  const [adding, setAdding] = useState(false);
  if (current === undefined) return <p data-testid="vault.signed-out">{t('vault-view.signed-out')}</p>;
  const key = collectionKey(current);
  const byOrg = [...new Set(found.flatMap((item) => (item.org === null ? [] : [item.org])))];
  // the hub's figures of the collection (`counts` of the list answer): the client counts nothing
  const figures =
    counts === null
      ? []
      : [
          { id: 'items', label: t('vault-view.figure.items'), value: formatNumber(counts.items, locale) },
          { id: 'revoked', label: t('vault-view.figure.revoked'), value: formatNumber(counts.revoked, locale) },
        ];
  return (
    <div
      className="flex flex-col gap-2"
      data-testid="vault.section"
      data-collection={current.scope}
      data-state={state.kind}
    >
      <p className="text-sm text-gray-600">{t('vault-view.intro')}</p>
      {/* the name of the choice beside it, which wraps above it where the width ends: the select keeps its content
          width (basis auto, at most the row) and only then grows, so it never shrinks below the chosen collection */}
      <label className="flex flex-wrap items-center gap-x-2 gap-y-1">
        <span>{t('vault-view.collection')}</span>
        <select
          className="min-h-11 min-w-0 max-w-full grow rounded border border-gray-400 px-2"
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
      {counts !== null && rows.length > 0 && (
        <Overview
          figures={figures}
          total={counts.items}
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
  const known = state.kind !== 'error' && state.read !== null;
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
