// The list page of the reviews of a release (`/github/:owner/:repo/pull/:number/all?list=reviews`, 06-web.md section
// 12.3c C3): every organization of the user that keeps the release with its two reviews, in the shared sub-page shell,
// ten at a time from the hub while scrolling, with the hub's total. The reads and the starts are those of the section on
// the page of the pull request (`ReleaseReviews.tsx`). The names are sealed for the hub, so the order by name and the
// search over the names read every further page first and apply only to the whole list. After a failed read the page
// says so with "Try again" and never that there is none.
import { useCallback, useMemo } from 'react';
import { SEARCH_KEY, SORT_KEY } from '../../core/calm/query';
import { type PullRef, pullLabel } from '../../core/pulls/address';
import { deepLinkPath } from '../../core/pulls/deeplink';
import { FullListPage, type SortDef } from '../calm/FullListPage';
import { asGiven, byText, useWholeList } from '../calm/orders';
import { useQueryParam } from '../calm/useQuery';
import { useI18n } from '../i18n';
import { useOrgNames } from '../subscriptions/orgNames';
import { OrgItem, orgKey, type OrgRows, ReviewNotes, useReleaseReviews } from './ReleaseReviews';

export function ReleaseReviewsAll({ pull }: { readonly pull: PullRef }) {
  const { t, locale } = useI18n();
  const { read, shown, total } = useReleaseReviews(pull);
  const { done, answer, reload } = read;
  const known = useOrgNames(shown.map(orgKey));
  const names = useMemo(() => new Map(known), [known]);
  // every row is one of `shown`, so the map holds its name
  const text = useCallback((item: OrgRows) => names.get(item.org)!, [names]);
  const sorts = useMemo<readonly SortDef<OrgRows>[]>(
    () => [
      { id: 'hub', label: t('release.reviews.all.sort.hub'), compare: asGiven },
      { id: 'name', label: t('release.reviews.all.sort.name'), compare: byText(text, locale) },
    ],
    [t, text, locale],
  );
  const query = useQueryParam(SEARCH_KEY)[0].trim();
  const [sort] = useQueryParam(SORT_KEY);
  // without an organization that knows the release as open no further page shows one (`useReleaseReviews`)
  const paging = { ...read.more, hasMore: answer !== null && total !== null && read.more.hasMore };
  const searching = query !== '';
  useWholeList(sorts, paging, searching);
  const waits = searching && paging.hasMore;
  const failed = (done && answer === null) || (waits && paging.failed);
  const name = pullLabel(pull);
  return (
    <FullListPage<OrgRows>
      title={t('release.reviews.all.title', { name })}
      back={{ to: deepLinkPath(pull), label: t('pulls.deeplink.all.back', { name }) }}
      listId="pulls.deeplink"
      items={shown}
      getKey={orgKey}
      Row={OrgItem}
      text={text}
      searchLabel={t('release.reviews.all.search')}
      searchPlaceholder={t('release.reviews.all.search')}
      sorts={sorts}
      byHub={{
        searched: true,
        narrowed: searching,
        asked: JSON.stringify([query, sort]),
        resting: false,
        total,
        exact: true,
      }}
      // the search says nothing of a list that is not whole
      ready={answer !== null && !waits}
      hasMore={paging.hasMore}
      loading={paging.loading}
      failed={paging.failed}
      onLoadMore={paging.loadMore}
      testId="release.reviews.all"
      intro={<ReviewNotes shown={shown} unread={failed} onRetry={() => void reload()} />}
      empty={
        !failed && (
          <p
            className="text-sm text-gray-700"
            data-testid="release.reviews.all.empty"
            data-status={answer === null || waits ? 'loading' : 'ready'}
          >
            {t(answer === null || waits ? 'pulls.deeplink.loading' : 'release.reviews.all.empty')}
          </p>
        )
      }
    />
  );
}
