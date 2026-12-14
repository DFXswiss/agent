// The full list of the open pull requests of a workgroup (calm pages WP-6, ADR-796 C4): `/o/:org/pulls/all` (the
// default workgroup) and `/o/:org/w/:wg/pulls/all`, the sub-page "Show all {n}" of the landing page leads to. In the
// shared sub-page shell (`FullListPage`): the way back, the heading with the workgroup's name, the level bar of the
// workgroups the user reads (the same list of another workgroup), a search over the pull requests (`owner/name#n`), the
// filters "State" (a merge state the platform keeps, past the bound of ADR-608, or none kept yet) and "Auto-merge" (the
// hub's states of ADR-695), the order ("Needs action first", the default and the order of the landing page, or "Newest
// first", the hub's order), and every loaded row (`PullRow`) in the shared windowed list – only the rendered rows read
// their state through a device –, with "Load more" while the hub has further pages. Search, filters and order stand in
// the address, the search text in the fragment (D-796-4).
import { useMemo } from 'react';
import { pullLabel } from '../../../core/pulls/address';
import { AUTO_FILTERS, matchesFilters, needRank, STATE_FILTERS } from '../../../core/pulls/order';
import { FullListPage, type SortDef } from '../../calm/FullListPage';
import type { FilterDef } from '../../calm/FilterBar';
import { useI18n } from '../../i18n';
import { type LinkEntry, LinkError, linkKey, LinkRow, LinkState, useLinks } from '../../pulls/LinkList';
import { Unlocking } from '../../unlock/Unlocking';
import { sameValue } from '../members/lists';
import { Levels, type PullsScope, ScopeGate, useLocked } from './parts';

export function PullsAllScreen() {
  return <ScopeGate>{(scope) => <All key={scope.wg} scope={scope} />}</ScopeGate>;
}

/** What the search matches: the pull request's address (a link without details has none). */
const searchText = (entry: LinkEntry): string => (entry.link.pull === null ? '' : pullLabel(entry.link.pull));

const matches = (entry: LinkEntry, values: Readonly<Record<string, string>>): boolean =>
  matchesFilters(entry.link, values);

function All({ scope }: { readonly scope: PullsScope }) {
  const { t } = useI18n();
  const { org, wg, writer } = scope;
  const locked = useLocked(org, wg);
  // read once the workgroup's key is there: a body read without it never opens (Review 2, defect 1)
  const links = useLinks(org, wg, null, !locked);
  const { list, items } = links;
  // a failure after rows were loaded (a failed "Load more" or new read) stands above them (Review 2, defect 2)
  const failedAbove = !locked && list.status === 'error' && items.length > 0;
  const intro =
    scope.workgroups.length > 1 || failedAbove ? (
      <>
        <Levels scope={scope} all />
        {failedAbove && <LinkError links={links} />}
      </>
    ) : undefined;
  const entries = useMemo(
    () => items.map((link): LinkEntry => ({ org, link, writer, showTask: true })),
    [items, org, writer],
  );
  const filters = useMemo(
    (): FilterDef[] => [
      {
        key: 'state',
        label: t('pulls.filter.state'),
        options: STATE_FILTERS.map((value) => ({ value, label: t(`pulls.filter.state.${value}`) })),
      },
      {
        key: 'auto',
        label: t('pulls.filter.auto'),
        options: AUTO_FILTERS.map((value) => ({ value, label: t(`pulls.filter.auto.${value}`) })),
      },
    ],
    [t],
  );
  const sorts = useMemo(
    (): SortDef<LinkEntry>[] => [
      { id: 'need', label: t('pulls.sort.need'), compare: (a, b) => needRank(a.link) - needRank(b.link) },
      // the hub's order is newest first: a stable sort that compares nothing keeps it
      { id: 'newest', label: t('pulls.sort.newest'), compare: () => 0 },
    ],
    [t],
  );
  return (
    <FullListPage<LinkEntry>
      title={t('pulls.all.title', { wg: scope.wgName(wg) })}
      back={{ to: scope.path(wg), label: t('pulls.all.back') }}
      {...(intro !== undefined && { intro })}
      searchLabel={t('pulls.all.search')}
      searchPlaceholder={t('pulls.all.search')}
      filters={filters}
      sorts={sorts}
      listId="pulls"
      items={entries}
      getKey={linkKey}
      Row={LinkRow}
      same={sameValue}
      text={searchText}
      matches={matches}
      // while the workgroup is being unlocked the page keeps its heading, way back and workgroup bar and shows that
      // line in place of the list (ADR-058 section 2)
      ready={!locked && (list.status === 'ready' || items.length > 0)}
      empty={locked ? <Unlocking org={org} wg={wg} /> : <LinkState links={links} empty={t('pulls.empty')} />}
      hasMore={list.nextCursor !== null}
      loading={list.status === 'loading'}
      onLoadMore={links.more}
      testId="pulls.all"
    />
  );
}
