// The list page of the reviews of a release (`/github/:owner/:repo/pull/:number/all?list=reviews`, 06-web.md section
// 12.3c C3): every organization of the user that keeps the release with its two reviews, in the shared sub-page shell,
// in the order of the person's organizations or by name, with a search over the names. The reads and the starts are
// those of the section on the page of the pull request (`ReleaseReviews.tsx`). It says that there is none only when no
// read failed.
import { useCallback, useMemo } from 'react';
import { type PullRef, pullLabel } from '../../core/pulls/address';
import { deepLinkPath } from '../../core/pulls/deeplink';
import type { StoreState } from '../../core/store/store';
import { selectDirectory } from '../../core/tasks/directory';
import { FullListPage, type SortDef } from '../calm/FullListPage';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import { useAppEnv } from '../shell/context';
import { OrgItem, orgKey, type OrgRows, ReviewNotes, useReleaseReviews } from './ReleaseReviews';

/** The names of the organizations `orgs` (their IDs in one text) as the store holds them, '' for an unknown one. */
function useOrgNames(orgs: string): ReadonlyMap<string, string> {
  const { app } = useAppEnv();
  const select = useCallback(
    (state: StoreState): string =>
      JSON.stringify(
        (orgs === '' ? [] : orgs.split(' ')).map((org) => [org, selectDirectory(org)(state).orgName ?? '']),
      ),
    [orgs],
  );
  const encoded = useStore(select, app.store);
  return useMemo(() => new Map(JSON.parse(encoded) as [string, string][]), [encoded]);
}

export function ReleaseReviewsAll({ pull }: { readonly pull: PullRef }) {
  const { t } = useI18n();
  const { reads, shown } = useReleaseReviews(pull, false);
  const failed = (reads ?? []).some((read) => read.answer === null);
  const names = useOrgNames(shown.map(orgKey).join(' '));
  // every row is one of `shown`, so the map holds its name
  const text = useCallback((item: OrgRows) => names.get(item.org)!, [names]);
  const sorts = useMemo<readonly SortDef<OrgRows>[]>(
    () => [
      { id: 'own', label: t('release.reviews.all.sort.own'), compare: () => 0 },
      { id: 'name', label: t('release.reviews.all.sort.name'), compare: (a, b) => text(a).localeCompare(text(b)) },
    ],
    [t, text],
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
      testId="release.reviews.all"
      intro={<ReviewNotes shown={shown} unread={failed} />}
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
