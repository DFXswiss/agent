// The entries of the monitoring not assigned to a listed device or VM (06-web.md section 9.1, route
// `/o/:org/monitoring/unassigned`, right org:member): VMs whose device the overview does not list and sessions without
// a known VM – mostly paused sessions without a VM and sessions being continued. A list page of the monitoring page,
// whose quiet link leads here: the hub's pages of these entries alone (`core/monitoring/unassigned.ts`), read on while
// the list is scrolled, with the same rows and charts as below the open card of a device on the page "Devices"
// (`tree.ts`, `rows.tsx`). Live: the `metrics` frames of the org's channel reach the loaded entries through the store
// (`showEntities`); the loaded pages are read again when a device was retired, after a reconnect and every `POLL_MS`. The hub gives the newest or the oldest first
// (`useHubView`): the VMs by their creation, then the sessions by their last activity. The search covers the IDs and
// the names of an entry and of its opened rows; the titles are sealed, so the browser searches them.
import '../../../core/i18n/lazy/monitoring';
import { useCallback, useEffect, useMemo, useState } from 'react';
import { useParams } from 'react-router-dom';
import { entryKey, loadedEntities, loadUnassigned } from '../../../core/monitoring/unassigned';
import { LIMIT } from '../../../core/org/pages';
import { showEntities } from '../../../core/store/slices/monitoring';
import { FullListPage } from '../../calm/FullListPage';
import { Info } from '../../calm/Info';
import { ListFailed } from '../../calm/ReadState';
import { type AskedView, useHubView } from '../../calm/useHubView';
import { useRetirements } from '../../hooks/useDeviceRound';
import { useFreshReload } from '../../hooks/useFreshReload';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import { PagedNotes } from '../members/PagedNotes';
import { usePagedList } from '../members/usePagedList';
import { TreeContext, TreeRowView, treeRowAttributes } from './rows';
import { entryTexts, rowKey, sameRow, type TreeRow, unassignedRows } from './tree';
import { POLL_MS, useTreeData } from './view';

/** The loaded pages of the unassigned entries of `org` in the order of the page's view, and their entities with the
 *  live samples (null until read). */
function useUnassigned(org: string, { view, took }: AskedView) {
  const { app } = useAppEnv();
  const [turn, setTurn] = useState(0);
  useEffect(() => app.watchMonitoring(org), [app, org]);
  useFreshReload(app.store, () => setTurn((value) => value + 1), POLL_MS);
  const read = useCallback(
    (before: string | null) => loadUnassigned(app.tasks, org, before, LIMIT, view).then(took),
    [app, org, view, took],
  );
  const pages = usePagedList(read, entryKey, turn + useRetirements(app.store));
  const { rows } = pages;
  useEffect(() => showEntities(app.store, org, rows === null ? null : loadedEntities(rows)), [app, org, rows]);
  useEffect(() => () => showEntities(app.store, org, null), [app, org]);
  const shown = useStore((state) => state.monitoring.shown, app.store);
  return { pages, entities: shown?.org === org ? shown.entities : null };
}

export function UnassignedScreen() {
  const { org } = useParams() as { readonly org: string };
  const { t } = useI18n();
  const asked = useHubView<TreeRow>();
  const { pages, entities } = useUnassigned(org, asked);
  const { actions, input } = useTreeData(org, entities);
  const items = useMemo(() => (input === null ? [] : unassignedRows(input)), [input]);
  const texts = useMemo(() => entryTexts(items), [items]);
  const { hasMore, loading, failed, loadMore } = pages.paging;
  // the entities follow the rows through the store: those of another order are none of this one
  const ready = pages.rows !== null && input !== null;
  const { sorts } = asked.controls;
  const title = t('monitoring.unassigned.title');
  return (
    <TreeContext.Provider value={actions}>
      <FullListPage<TreeRow>
        listId="monitoring.tree"
        title={title}
        info={
          <Info topic={title} testId="monitoring.unassigned.info">
            {t('monitoring.unassigned.hint')}
          </Info>
        }
        back={{ to: `/o/${encodeURIComponent(org)}/monitoring`, label: t('monitoring.title') }}
        {...((pages.code !== null || pages.truncated) && {
          intro: (
            <>
              <ListFailed
                code={pages.code}
                reload={pages.reload}
                testId="monitoring.error"
                failed="monitoring.failed"
              />
              <PagedNotes list={pages} note="monitoring.unassigned.truncated" testId="monitoring.unassigned" />
            </>
          ),
        })}
        items={items}
        getKey={rowKey}
        Row={TreeRowView}
        same={sameRow}
        rowAttributes={treeRowAttributes}
        text={(row) => texts.get(row.key)!}
        // a VM stands with the rows of its opened sessions, so the rows are no number of the entries; the hub's number
        // of them stands at the link that leads here
        uncounted
        {...(sorts !== undefined && { sorts })}
        sortStays
        ready={ready}
        empty={
          !ready ? (
            pages.code === null && (
              <p className="text-gray-600" role="status" data-testid="monitoring.loading">
                {t('monitoring.loading')}
              </p>
            )
          ) : (
            <p className="text-gray-600" data-testid="monitoring.unassigned.empty">
              {t('monitoring.unassigned.empty')}
            </p>
          )
        }
        hasMore={hasMore}
        loading={loading}
        failed={failed}
        onLoadMore={loadMore}
        testId="monitoring.unassigned"
      />
    </TreeContext.Provider>
  );
}
