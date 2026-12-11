// The agent vault of the user (ADR-101 decision 5, ADR-904 stage S1e; 06-web.md section 8.5): one collection at a
// time - the personal one, an organization's or a workgroup's, chosen by name - with its items by their metadata only
// (name, kind, purpose, tags, version, expiry, revocation; the policy and the VM release behind "Details"), "Add an
// item" where the user writes the collection, and per item its actions (`VaultItem`). No value of an item is ever in
// this view except the one field the user reveals in an own personal item (`VaultReveal`). The items are the shared
// `WindowedList` (list `settings.vault`): the first ten, the rest on request (ADR-796 C3, ADR-086 section 1). The
// choice of the collection is native <option>s of the user's collections. Loaded on demand by `index.tsx`, so it is not
// part of the first load.
import { useCallback, useEffect, useMemo, useState } from 'react';
import '../../../../core/i18n/lazy/vault-view';
import { requestErrorCode } from '../../../../core/requests/client';
import { type Collection, collectionKey, collections, loadVault, type VaultEntry } from '../../../../core/vault/items';
import { useStore } from '../../../hooks/useStore';
import { useI18n } from '../../../i18n';
import { type RowProps, WindowedList } from '../../../lists/WindowedList';
import { useDirectory } from '../../../screens/tasks/hooks';
import { useAppEnv } from '../../../shell/context';
import { BUTTON, PRIMARY } from '../credentials/DevicePicker';
import { useReason } from '../github/reason';
import { VaultForm } from './VaultForm';
import { VaultItem } from './VaultItem';

/** The items a collection shows at first (ADR-796 C3); the rest comes on request, `PAGE` at a time, at most `MAX_ROWS`
 *  rendered at once (the shared `WindowedList`, ADR-086 section 1: a collection has no fixed count). */
export const FIRST = 10;
const PAGE = 50;
const MAX_ROWS = 200;

/** A row of the list: the item and what its card needs of the view. */
interface Row {
  readonly entry: VaultEntry;
  readonly writable: boolean;
  readonly onChanged: () => void;
}

const rowKey = (row: Row): string => row.entry.meta.id;
const sameRow = (a: Row, b: Row): boolean =>
  a.entry === b.entry && a.writable === b.writable && a.onChanged === b.onChanged;

function ItemRow({ item }: RowProps<Row>) {
  return <VaultItem item={item.entry} writable={item.writable} onChanged={item.onChanged} />;
}

type State =
  | { readonly kind: 'loading'; readonly items: readonly VaultEntry[] | null }
  | { readonly kind: 'ready'; readonly items: readonly VaultEntry[] }
  | { readonly kind: 'error'; readonly code: string };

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

export function VaultSection() {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const reason = useReason();
  const me = useStore((state) => state.me, app.store);
  const orgs = useStore((state) => state.orgs, app.store);
  const found = useMemo(() => collections({ me, orgs }), [me, orgs]);
  const [chosen, setChosen] = useState<string | null>(null);
  const current = found.find((item) => collectionKey(item) === chosen) ?? found[0];
  const [state, setState] = useState<State>({ kind: 'loading', items: null });
  const [adding, setAdding] = useState(false);
  const reload = useCallback(
    () => setState((was) => ({ kind: 'loading', items: was.kind === 'ready' ? was.items : null })),
    [],
  );
  const loading = state.kind === 'loading';
  useEffect(() => {
    if (current === undefined || !loading) return;
    let live = true;
    loadVault(app.tasks, current).then(
      (items) => live && setState({ kind: 'ready', items }),
      (error: unknown) => live && setState({ kind: 'error', code: requestErrorCode(error) }),
    );
    return () => {
      live = false;
    };
  }, [app, current, loading]);
  if (current === undefined) return <p data-testid="vault.signed-out">{t('vault-view.signed-out')}</p>;
  const key = collectionKey(current);
  const byOrg = [...new Set(found.flatMap((item) => (item.org === null ? [] : [item.org])))];
  const items = state.kind === 'error' ? [] : (state.items ?? []);
  const choose = (value: string) => {
    setChosen(value);
    setAdding(false);
    setState({ kind: 'loading', items: null });
  };
  const rows = items.map((entry) => ({ entry, writable: current.writable, onChanged: reload }));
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
          onChange={(event) => choose(event.target.value)}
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
      {state.kind === 'loading' && state.items === null && (
        <p aria-live="polite" data-testid="vault.items-loading">
          {t('vault-view.loading')}
        </p>
      )}
      {state.kind === 'error' && (
        <>
          <p role="alert" data-testid="vault.failed" data-code={state.code}>
            {t('vault-view.load-failed', { reason: reason(state.code) })}
          </p>
          <button type="button" className={BUTTON} onClick={reload} data-testid="vault.retry">
            {t('vault-view.retry')}
          </button>
        </>
      )}
      {state.kind === 'ready' && items.length === 0 && <p data-testid="vault.empty">{t('vault-view.empty')}</p>}
      <WindowedList
        listId="settings.vault"
        items={rows}
        getKey={rowKey}
        Row={ItemRow}
        same={sameRow}
        newest="start"
        size={FIRST}
        page={PAGE}
        maxRows={MAX_ROWS}
        rowHeight="lg"
        className="flex flex-col gap-3"
        testId="vault.items"
      />
    </div>
  );
}

export default VaultSection;
