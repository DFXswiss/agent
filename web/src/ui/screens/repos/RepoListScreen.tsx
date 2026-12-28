// Every pull request of one core repository (06-web.md section 12.3c, C3 and C4): `/o/:org/repos/:owner/:name/pulls`,
// the list page of the page of that repository (`RepoScreen`), which leads here with its filters. It reads the hub's
// pages of 50 after `next` while the reader scrolls; the filters stand in the address and are the hub's, the search
// (`#q=`) looks through the rows read and reads on where none of them matches; an order other than the hub's, the
// newest number first, reads the whole list. A live frame `pulls` of the org reads the pages the list holds again
// (`usePulls`).
import '../../../core/i18n/lazy/repos';
import { useMemo } from 'react';
import { useParams } from 'react-router-dom';
import { addressWith } from '../../../core/calm/query';
import { FullListPage, type SortDef } from '../../calm/FullListPage';
import { asGiven, useWholeList } from '../../calm/orders';
import { ReadState } from '../../calm/ReadState';
import { useI18n } from '../../i18n';
import { usePulls } from './hooks';
import { repoPath } from './parts';
import { type Item, PullLine, Switches, useRepoFilters } from './repoPulls';

function Every({ org, repo }: { readonly org: string; readonly repo: string }) {
  const { t } = useI18n();
  const { values, query, filters, custom, set } = useRepoFilters(repo);
  const { status, loadMore, reload } = usePulls(org, query);
  const ready = status.kind === 'ready';
  const items: readonly Item[] = ready ? status.pulls.map((item) => ({ ...item, org })) : [];
  const sorts = useMemo<readonly SortDef<Item>[]>(
    () => [
      { id: 'newest', label: t('repos.open.repo.sort.newest'), compare: asGiven },
      { id: 'oldest', label: t('repos.open.repo.sort.oldest'), compare: (a, b) => a.number - b.number },
      {
        id: 'updated',
        label: t('repos.open.repo.sort.updated'),
        compare: (a, b) => Date.parse(b.updatedAt) - Date.parse(a.updatedAt),
      },
    ],
    [t],
  );
  const further = {
    hasMore: ready && status.next !== null,
    loading: ready && status.more,
    failed: ready && status.failed,
    loadMore,
  };
  useWholeList(sorts, further);
  return (
    <FullListPage<Item>
      title={t('repos.repo.list', { repo })}
      back={{ to: addressWith(repoPath(org, repo), values), label: repo }}
      listId="repos.pulls"
      items={items}
      getKey={(item) => item.id}
      Row={PullLine}
      text={(item) => `#${item.number} ${item.title} ${item.author} ${item.head}`}
      searchLabel={t('repos.repo.search')}
      sorts={sorts}
      filters={filters}
      custom={custom}
      filteredByHub
      ready={ready}
      hasMore={further.hasMore}
      loading={further.loading}
      failed={further.failed}
      onLoadMore={loadMore}
      intro={<Switches query={query} set={set} />}
      empty={
        status.kind === 'error' ? (
          <ReadState
            read={{ answer: null, error: status.code, reload }}
            failed="repos.open.failed"
            loading="repos.repo.loading"
            testId="repos.repo.all"
          />
        ) : (
          <p className="text-sm text-gray-600" data-testid="repos.repo.all.empty">
            {status.kind === 'loading' ? t('repos.repo.loading') : t('repos.repo.empty')}
          </p>
        )
      }
      testId="repos.repo.all"
    />
  );
}

export function RepoListScreen() {
  const { org, owner, name } = useParams() as { readonly org: string; readonly owner: string; readonly name: string };
  return <Every org={org} repo={`${owner}/${name}`} />;
}
