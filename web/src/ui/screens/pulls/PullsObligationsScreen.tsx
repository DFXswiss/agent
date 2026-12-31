// The merged pull requests of a workgroup whose merge left reviews or fixes owed (ADR-1153 decision 8: a merge never
// waives Review 2 or its fixes; calm pages, ADR-796): `/o/:org/w/:wg/pulls/obligations` (the default workgroup's former
// `/o/:org/pulls/obligations` leads here, ADR-1516 section 6), the sub-page the landing page's "Merged, reviews or
// fixes pending" leads to. A merged pull request is no open pull request, so the landing page and its full list
// (`state=open`) never show it; this page reads exactly the links whose obligation the hub keeps as open
// (`state=obligation`) and shows each as the other lists do (`PullRow`, with its line "Merged, review pending" or
// "Merged, fix pending"). In the shared sub-page shell (`FullListPage`): the way back, the heading with the workgroup's
// name and what the list is behind its (i), the level bar of the workgroups the user reads (the same list of another
// workgroup), a search over the pull requests (`owner/name#n`, in the fragment, D-796-4), in the hub's order, the newest
// or the oldest first; it reads on while the hub has further pages. The client decides nothing: which links are listed
// and their state are the hub's (CONTRIBUTING "The frontend shows what the database holds").
import { useMemo } from 'react';
import { pullLabel } from '../../../core/pulls/address';
import { LINK_PAGE } from '../../../core/pulls/queries';
import { pullsOnePageOn } from '../../../core/work/features';
import { FullListPage } from '../../calm/FullListPage';
import { Info } from '../../calm/Info';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { type LinkEntry, LinkError, linkKey, LinkRow, LinkState } from '../../pulls/LinkList';
import { PullHead } from '../../pulls/PullRow';
import { useOrderedLinks } from '../../pulls/useLinkQuery';
import { useAppEnv } from '../../shell/context';
import { Unlocking } from '../../unlock/Unlocking';
import { sameValue } from '../members/lists';
import { Levels, type PullsScope, ScopeGate, useLocked } from './parts';
import { HubObligations } from './PullsHubLists';

/** The list as the hub orders, filters and counts it while the feature `pulls_one_page` is on (`HubObligations`, ADR-1516
 *  section 12), else the page of before. */
export function PullsObligationsScreen() {
  const { app } = useAppEnv();
  const List = useStore(pullsOnePageOn, app.store) ? HubObligations : Obligations;
  return <ScopeGate>{(scope) => <List key={scope.wg} scope={scope} />}</ScopeGate>;
}

/** What the search matches: the pull request's address (a link without details has none). */
const searchText = (entry: LinkEntry): string => (entry.link.pull === null ? '' : pullLabel(entry.link.pull));

function Obligations({ scope }: { readonly scope: PullsScope }) {
  const { t } = useI18n();
  const { org, wg, writer } = scope;
  const locked = useLocked(org, wg);
  // read once the workgroup's key is there: a body read without it never opens
  const { links, order } = useOrderedLinks(org, wg, locked ? null : { obligations: true, limit: LINK_PAGE });
  const { list, items } = links;
  const entries = useMemo(
    () => items.map((link): LinkEntry => ({ org, link, writer, showTask: true })),
    [items, org, writer],
  );
  const failedAbove = !locked && list.status === 'error' && items.length > 0;
  const title = t('pulls.obligations.title', { wg: scope.wgName(wg) });
  const levels = scope.workgroups.length > 1;
  const intro = (levels || failedAbove) && (
    <>
      {levels && <Levels scope={scope} all="obligations" />}
      {failedAbove && <LinkError links={links} />}
    </>
  );
  return (
    <FullListPage<LinkEntry>
      title={title}
      info={
        <Info topic={title} testId="pulls.obligations.info">
          {t('pulls.obligations.intro')}
        </Info>
      }
      back={{ to: scope.path(wg), label: t('pulls.all.back') }}
      {...(intro !== false && { intro })}
      searchLabel={t('pulls.all.search')}
      searchPlaceholder={t('pulls.all.search')}
      {...order}
      listId="pulls"
      items={entries}
      getKey={linkKey}
      Row={LinkRow}
      tableHead={<PullHead />}
      same={sameValue}
      text={searchText}
      ready={!locked && (list.status === 'ready' || items.length > 0)}
      empty={
        locked ? <Unlocking org={org} wg={wg} /> : <LinkState links={links} empty={t('pulls.obligations.empty')} />
      }
      hasMore={list.nextCursor !== null}
      loading={list.status === 'loading'}
      failed={list.status === 'error'}
      onLoadMore={links.more}
      testId="pulls.obligations"
    />
  );
}
