// Every open deploy request that waits for the signed-in person in one organization (the sub-page `/o/:org/deploys`,
// right `org:member`; ADR-849 section 7, calm pages ADR-796 C4): the full list whose first ten rows Home and the lists
// "Needs a decision" and "Waiting for me" show (`DeployApprovals.tsx`), in the sub-page shell with the way back to
// Home, a search over the workgroup names, the order by workgroup and the shared windowed list (`home.deploys`), which
// reads on as it is scrolled, longest waiting first (the hub's order). A row is the row of the overview: it leads to
// the request's approval page. Loading and a failed read are the shared calm read state (`ui/calm/ReadState.tsx`: the
// reason in words and "Reload"); a failed read again stands above the rows of the last good read (`StaleFailure`); the
// empty sentence stands only for an answer without a request.
import '../../../core/i18n/lazy/home';
import { useCallback, useMemo } from 'react';
import { useParams } from 'react-router-dom';
import { DEPLOY_PAGE } from '../../../core/deploy/attention';
import { FullListPage, type SortDef } from '../../calm/FullListPage';
import { asGiven, byText, useWholeList } from '../../calm/orders';
import { ReadState, StaleFailure } from '../../calm/ReadState';
import { useI18n } from '../../i18n';
import { workgroupLabel } from '../tasks/FirstTask';
import { useDirectory, useOrgView } from '../tasks/hooks';
import { type DeployEntry, deployKey, DeployRow, useDeployEntries } from './DeployApprovals';

/** The most rows in the DOM (the window of the other full lists of Home); a move adds a page of the hub. */
const WINDOW = 200;

const entryText = (entry: DeployEntry): string => entry.wgName;

export function DeploysScreen() {
  const { org } = useParams() as { readonly org: string };
  const { t, locale } = useI18n();
  const { state } = useOrgView(org);
  const directory = useDirectory(org, state !== null);
  const wgName = useCallback(
    (wg: string) => (state === null ? t('home.deploys.wg.unnamed') : workgroupLabel(t, directory, state, wg)),
    [t, directory, state],
  );
  const { entries, error, loading, more, again, further } = useDeployEntries(org, wgName, DEPLOY_PAGE);
  const sorts = useMemo<readonly SortDef<DeployEntry>[]>(
    () => [
      { id: 'waiting', label: t('home.deploys.sort.waiting'), compare: asGiven },
      { id: 'workgroup', label: t('home.deploys.sort.wg'), compare: byText(entryText, locale) },
    ],
    [t, locale],
  );
  useWholeList(sorts, { hasMore: more, loading, failed: error !== null, loadMore: further });
  // the shared calm read state: without rows "Loading" or the failure in place of the list, with rows a failed read
  // again above the rows it keeps; the empty sentence stands only for an answer without a request
  const status = {
    read: { answer: entries, error, reload: again },
    failed: 'home.deploys.failed',
    loading: 'home.deploys.loading',
    testId: 'home.deploys',
  };
  return (
    <FullListPage<DeployEntry>
      title={t('home.deploys.title')}
      back={{ to: `/o/${encodeURIComponent(org)}`, label: t('home.nav') }}
      testId="home.deploys.page"
      intro={<StaleFailure {...status} />}
      searchLabel={t('home.deploys.search')}
      listId="home.deploys"
      items={entries ?? []}
      getKey={deployKey}
      Row={DeployRow}
      text={entryText}
      sorts={sorts}
      ready={entries !== null}
      empty={
        entries === null ? (
          <ReadState {...status} />
        ) : (
          <p className="text-sm text-gray-600">{t('home.deploys.empty')}</p>
        )
      }
      page={DEPLOY_PAGE}
      maxRows={WINDOW}
      hasMore={more}
      loading={loading}
      failed={error !== null}
      onLoadMore={further}
    />
  );
}
