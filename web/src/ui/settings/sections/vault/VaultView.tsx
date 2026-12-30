// The agent vault of the user (ADR-101 decision 5, ADR-904 stage S1e; 06-web.md section 8.5): one collection at a
// time - the personal one, an organization's or a workgroup's, chosen by name - with its items by their metadata only
// (name, kind, purpose, tags, version, expiry, revocation; the policy and the VM release behind "Details"), "Add an
// item" where the user writes the collection, and per item its actions (`VaultItem`). No value of an item is ever in
// this view except the one field the user reveals in an own personal item (`VaultReveal`).
//
// A calm landing page (ADR-796): the section shares the page "Connections" with GitHub, the mailboxes and Telegram, so it
// shows a compact overview - the hub's figures of the collection and its first `LANDING` items, which alone it reads
// (`Overview`, `OverviewList`) - and "Show all {n}" leads to the sub-page
// `/settings/connections/vault?collection=<key>` (`VaultAllPage`, the shared `FullListPage` with the windowed list
// `settings.vault`, a search over name, purpose and tags). The collection is chosen in a
// `PickerSelect` of the user's collections. The items loaded belong to the collection they were read for (`useVault`):
// when the chosen collection leaves the user's collections (a blocked log,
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
import { Info } from '../../../calm/Info';
import { Overview, OverviewList } from '../../../calm/Overview';
import { useQueryParam } from '../../../calm/useQuery';
import { useStore } from '../../../hooks/useStore';
import { useI18n } from '../../../i18n';
import { type PickerOption, PickerSelect } from '../../../lists/PickerSelect';
import type { RowProps } from '../../../lists/WindowedList';
import { useListSorts } from '../../../screens/task/work/sorts';
import { useDirectories, useDirectory } from '../../../screens/tasks/hooks';
import { useAppEnv } from '../../../shell/context';
import { BUTTON } from '../credentials/DevicePicker';
import { CARD, CARD_BODY, CARD_HEAD, CARD_TITLE, COUNT, TOOLS } from '../../../screens/task/look';
import { useReason } from '../github/reason';
import { ALL_PATH, COLLECTION_KEY, collectionPath } from './paths';
import { VaultForm } from './VaultForm';
import { VaultItem } from './VaultItem';

/** The items the landing page shows: the first rows of the design's vault table (ADR-796 C2/C3, the calm overview's
 *  ten); every item is on the sub-page. */
export const LANDING = 10;

/** A row of the lists: the item and what its card needs of the view. */
interface Row {
  readonly entry: VaultEntry;
  readonly writable: boolean;
  readonly onChanged: () => void;
}

const rowKey = (row: Row): string => row.entry.meta.id;
const sameRow = (a: Row, b: Row): boolean =>
  a.entry === b.entry && a.writable === b.writable && a.onChanged === b.onChanged;
const rowName = (row: Row): string => row.entry.name ?? '';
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
 *  older answer is discarded, so a second action during a re-read is shown once its own read arrives. With `first` only
 *  the newest items are read (the landing page), the hub's figures stay those of the whole collection. */
function useVault(current: Collection | undefined, first?: number) {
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
    readVault(app.tasks, current, first).then(
      (read) => inForce() && setState({ kind: 'ready', key, read }),
      (error: unknown) => inForce() && setState({ kind: 'error', key, code: requestErrorCode(error) }),
    );
    return () => {
      live = false;
    };
  }, [app, current, first, key, loading, generation]);
  const read = state.kind === 'error' ? null : state.read;
  const rows = useMemo(
    () =>
      (read?.entries ?? []).map((entry): Row => ({ entry, writable: current?.writable === true, onChanged: reload })),
    [read, current, reload],
  );
  return { state, reload, rows, counts: read?.counts ?? null };
}

/** The collections to choose from: the personal one, then each organization's own and those of its workgroups. */
function useCollectionOptions(found: readonly Collection[]): readonly PickerOption[] {
  const { t } = useI18n();
  const orgs = [...new Set(found.flatMap((item) => (item.org === null ? [] : [item.org])))];
  const directories = useDirectories(orgs);
  return [
    ...found
      .filter((item) => item.org === null)
      .map((item) => ({ value: collectionKey(item), label: t('vault-view.collection.personal') })),
    ...orgs.flatMap((org) => {
      const directory = directories.get(org)!;
      const name = directory.orgName ?? t('vault-view.collection.unnamed-org');
      return found
        .filter((item) => item.org === org)
        .map((item) => ({
          value: collectionKey(item),
          label:
            item.scope === 'org'
              ? t('vault-view.collection.org', { org: name })
              : t('vault-view.collection.wg', {
                  workgroup: directory.workgroups.get(item.scopeId) ?? t('vault-view.collection.unnamed-wg'),
                }),
          group: name,
        }));
    }),
  ];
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
  const options = useCollectionOptions(found);
  const [chosen, setChosen] = useState<string | null>(null);
  const current = found.find((item) => collectionKey(item) === chosen) ?? found[0];
  const { state, reload, rows, counts } = useVault(current, LANDING);
  // a new round of the inline form after a save or "Cancel": its fields start empty again
  const [formRound, setFormRound] = useState(0);
  if (current === undefined) return <p data-testid="vault.signed-out">{t('vault-view.signed-out')}</p>;
  const key = collectionKey(current);
  return (
    // the design's vault page: the card "Add an item" with the form inline (writers of the collection), then the card
    // "Agent vault" with the collection to show in its head and its items; from `lg` the two cards stand side by side
    // (one below the other in the full width they made the page 1 488 px high, over the 1 385 of ADR-796 C2), the items
    // alone take the whole width
    <div
      className={`flex min-w-0 flex-col gap-6 ${current.writable ? 'lg:grid lg:grid-cols-2 lg:items-start' : ''}`}
      data-testid="vault.section"
      data-collection={current.scope}
      data-state={state.kind}
    >
      {current.writable && (
        <section className={CARD} aria-labelledby="vault-add" data-testid="vault.add.card">
          <div className={CARD_HEAD}>
            <h2 id="vault-add" className={CARD_TITLE} data-testid="vault.add">
              {t('vault-view.add')}
            </h2>
          </div>
          <div className={CARD_BODY}>
            <VaultForm
              key={`${key} ${formRound}`}
              collection={current}
              item={null}
              onSaved={() => {
                setFormRound((round) => round + 1);
                reload();
              }}
              onClose={() => setFormRound((round) => round + 1)}
            />
          </div>
        </section>
      )}
      <section className={CARD} aria-labelledby="vault-items" data-testid="vault.items.card">
        <div className={CARD_HEAD}>
          <h2 id="vault-items" className={CARD_TITLE}>
            {t('vault.title')}
          </h2>
          <Info topic={t('vault.title')} testId="vault.collection.info">
            {t(current.scope === 'cred' ? 'vault-view.about.personal.info' : 'vault-view.about.policy')}
          </Info>
          {/* the hub's figures of the collection (`counts` of the list answer): the client counts nothing */}
          {counts !== null && (
            <span className={COUNT} data-testid="vault.count">
              {formatNumber(counts.items, locale)}
            </span>
          )}
          {counts !== null && counts.revoked > 0 && (
            <span className={COUNT} data-testid="vault.revoked-count">
              {t('vault-view.revoked-count', { count: formatNumber(counts.revoked, locale) })}
            </span>
          )}
          <div className={TOOLS}>
            {/* the field keeps its content width (basis auto, at most the row) and only then grows: where the width
                ends it wraps below its name (#1727); searched, it is sized for at most 40 characters of a name */}
            <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
              <label htmlFor="vault-collection" className="text-xs text-gray-500">
                {t('vault-view.collection')}
              </label>
              <PickerSelect
                id="vault-collection"
                className="min-h-11 min-w-0 max-w-full grow rounded-[10px] border border-gray-300 bg-white px-4 text-sm md:min-h-9"
                options={options}
                value={key}
                onChange={setChosen}
                testId="vault.collection"
                overlay
              />
            </div>
          </div>
        </div>
        <div className={CARD_BODY}>
          {/* who can use or open the items, or why the collection offers no change, stays in the open (C15) */}
          <p className="text-xs text-gray-500" data-testid="vault.collection.about">
            {current.scope === 'cred'
              ? t('vault-view.about.personal')
              : t(current.writable ? 'vault-view.about.shared' : 'vault-view.about.read-only')}
          </p>
          <LoadState state={state} reload={reload} />
          {state.kind === 'ready' && rows.length === 0 && (
            <p className="text-sm text-gray-600" data-testid="vault.empty">
              {t('vault-view.empty')}
            </p>
          )}
          {counts !== null && rows.length > 0 && (
            <Overview total={counts.items} limit={LANDING} allTo={collectionPath(current)} testId="vault.overview">
              {/* the design's card table: the head of its columns from `md`, the rows across the card's width */}
              <div className="-mx-4 min-w-0 border-t border-gray-200" data-testid="vault.table">
                <div
                  className="hidden min-w-0 gap-x-4 border-b border-gray-200 px-4 py-2 text-xs text-gray-500 md:grid md:grid-cols-[minmax(0,2fr)_minmax(0,1fr)_minmax(0,2fr)_auto]"
                  aria-hidden="true"
                >
                  <span>{t('vault-view.col.item')}</span>
                  <span>{t('vault-view.col.kind')}</span>
                  <span>{t('vault-view.col.purpose')}</span>
                  <span className="w-8" />
                </div>
                <OverviewList
                  items={rows}
                  getKey={rowKey}
                  Row={ItemRow}
                  label={t('vault-view.list')}
                  limit={LANDING}
                  framed={false}
                  testId="vault.items"
                />
              </div>
            </Overview>
          )}
        </div>
      </section>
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
  // every item is read, the newest first; the names are sealed, so only the browser orders by them
  const sorts = useListSorts(rows, rowKey, { given: 'newest', back: true, name: rowName });
  if (current === undefined) return <p data-testid="vault.signed-out">{t('vault-view.signed-out')}</p>;
  // ready once the items are known: a re-read after an action keeps the rows, their count and the acted-on card (as the
  // landing page does); only the first read and a failure show the load state
  const known = state.kind !== 'error' && state.read !== null;
  return (
    <FullListPage<Row>
      title={t('vault-view.all.title')}
      back={{ to: ALL_PATH, label: t('vault-view.all.back') }}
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
      sorts={sorts}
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
