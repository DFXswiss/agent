// The entries of the monitoring not assigned to a listed device or VM (06-web.md section 9.1, route
// `/o/:org/monitoring/unassigned`, right org:member): VMs whose device the overview does not list and sessions without
// a known VM – mostly paused sessions without a VM and sessions being continued. A list page of the monitoring page,
// whose quiet link leads here: the hub's pages of these entries alone (`core/monitoring/unassigned.ts`), read on while
// the list is scrolled, with the same rows and charts as below the open card of a device on the page "Devices"
// (`tree.ts`, `rows.tsx`), searched and ordered entry by entry (`tree-list.ts`). Live: the `metrics` frames of the
// org's channel reach the loaded entries through the store (`showEntities`); the loaded pages are read again every
// `POLL_MS`.
import '../../../core/i18n/lazy/monitoring';
import { useCallback, useEffect, useMemo, useState } from 'react';
import { useParams } from 'react-router-dom';
import { entryKey, loadedEntities, loadUnassigned } from '../../../core/monitoring/unassigned';
import { LIMIT } from '../../../core/org/pages';
import { showEntities } from '../../../core/store/slices/monitoring';
import { FullListPage } from '../../calm/FullListPage';
import { Info } from '../../calm/Info';
import { ListFailed } from '../../calm/ReadState';
import { useFreshReload } from '../../hooks/useFreshReload';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import { PagedNotes } from '../members/PagedNotes';
import { usePagedList } from '../members/usePagedList';
import { TreeContext, TreeRowView, treeRowAttributes } from './rows';
import { rowKey, sameRow, type TreeRow, unassignedRows } from './tree';
import { useTreeList } from './tree-list';
import { POLL_MS, useTreeData } from './view';

/** The loaded pages of the unassigned entries of `org`, and their entities with the live samples (null until read). */
function useUnassigned(org: string) {
  const { app } = useAppEnv();
  const [turn, setTurn] = useState(0);
  useEffect(() => app.watchMonitoring(org), [app, org]);
  useFreshReload(app.store, () => setTurn((value) => value + 1), POLL_MS);
  const read = useCallback((before: string | null) => loadUnassigned(app.tasks, org, before, LIMIT), [app, org]);
  const pages = usePagedList(read, entryKey, turn);
  const { rows } = pages;
  useEffect(() => showEntities(app.store, org, rows === null ? null : loadedEntities(rows)), [app, org, rows]);
  useEffect(() => () => showEntities(app.store, org, null), [app, org]);
  const shown = useStore((state) => state.monitoring.shown, app.store);
  return { pages, entities: shown?.org === org ? shown.entities : null };
}

export function UnassignedScreen() {
  const { org } = useParams() as { readonly org: string };
  const { t } = useI18n();
  const { pages, entities } = useUnassigned(org);
  const { actions, input } = useTreeData(org, entities);
  const items = useMemo(() => (input === null ? [] : unassignedRows(input)), [input]);
  const { hasMore, loading, failed, loadMore } = pages.paging;
  const { text, sorts } = useTreeList(
    items,
    0,
    { given: { label: t('monitoring.sort.vms') }, back: { label: t('monitoring.sort.sessions') }, named: true },
    pages.paging,
  );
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
        text={text}
        sorts={sorts}
        ready={input !== null}
        empty={
          input === null ? (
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
