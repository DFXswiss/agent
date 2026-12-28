// The list page of the reviews of a release (`/github/:owner/:repo/pull/:number/all?list=reviews`, 06-web.md section
// 12.3c C3): every organization of the user that keeps the release with its two reviews, in the shared sub-page shell,
// in the order of the person's organizations or by name, with a search over the names. The reads and the starts are
// those of the section on the page of the pull request (`ReleaseReviews.tsx`). While the read of an organization failed
// the list is not known to be whole: the page says so with "Try again" and never that there is none. It names no number
// of entries, because the hub holds none.
import { useCallback, useMemo } from 'react';
import { type PullRef, pullLabel } from '../../core/pulls/address';
import { deepLinkPath } from '../../core/pulls/deeplink';
import { FullListPage, type SortDef } from '../calm/FullListPage';
import { asGiven, byText } from '../calm/orders';
import { useI18n } from '../i18n';
import { useOrgNames } from '../subscriptions/orgNames';
import { OrgItem, orgKey, type OrgRows, ReviewNotes, useReleaseReviews } from './ReleaseReviews';

export function ReleaseReviewsAll({ pull }: { readonly pull: PullRef }) {
  const { t, locale } = useI18n();
  const { reads, shown, reload } = useReleaseReviews(pull, false);
  const failed = (reads ?? []).some((read) => read.answer === null);
  const known = useOrgNames(shown.map(orgKey));
  const names = useMemo(() => new Map(known), [known]);
  // every row is one of `shown`, so the map holds its name
  const text = useCallback((item: OrgRows) => names.get(item.org)!, [names]);
  const sorts = useMemo<readonly SortDef<OrgRows>[]>(
    () => [
      { id: 'own', label: t('release.reviews.all.sort.own'), compare: asGiven },
      { id: 'name', label: t('release.reviews.all.sort.name'), compare: byText(text, locale) },
    ],
    [t, text, locale],
  );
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
      ready={reads !== null && (shown.length > 0 || !failed)}
      // an organization that did not answer may keep the release too: "Try again" reads it, scrolling does not
      hasMore={failed}
      uncounted
      testId="release.reviews.all"
      intro={<ReviewNotes shown={shown} unread={failed} onRetry={() => void reload()} />}
      empty={
        !failed && (
          <p
            className="text-sm text-gray-700"
            data-testid="release.reviews.all.empty"
            data-status={reads === null ? 'loading' : 'ready'}
          >
            {t(reads === null ? 'pulls.deeplink.loading' : 'release.reviews.all.empty')}
          </p>
        )
      }
    />
  );
}
