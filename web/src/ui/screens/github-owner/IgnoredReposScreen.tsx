// How many response times and tests each maintained repository of a GitHub owner ignores, the list page
// `/github/:owner/ignored/repositories` (ADR-3234, 06-web.md section 5.6c): every row of the table of the overview page,
// in the order of the hub or by name, with a search over the names. The hub answers all of them with the read of the
// overview page, which asks for the first ten only, so the page reads that answer and nothing else.
import '../../../core/i18n/lazy/github-owner';
import { useMemo } from 'react';
import { useParams } from 'react-router-dom';
import type { IgnoredRow, OwnerPage } from '../../../core/github/owner';
import { FullListPage, type SortDef } from '../../calm/FullListPage';
import { useQueryParam } from '../../calm/useQuery';
import { useI18n } from '../../i18n';
import type { RowProps } from '../../lists/WindowedList';
import { Failures, Ignoring, NoOwner, RepoName, useOrgs, useOwner } from './OwnerScreen';
import { bareName, ownerPath } from './parts';

interface Item {
  readonly page: OwnerPage;
  readonly row: IgnoredRow;
}

const keyOf = (item: Item): string => item.row.repo;
const textOf = (item: Item): string => bareName(item.row.repo);

/** One of the two numbers of a repository, with its name. */
function Kind({ item, kind }: { readonly item: Item; readonly kind: 'measurements' | 'tests' }) {
  const { t } = useI18n();
  const { page, row } = item;
  return (
    <div className="flex min-w-0 flex-wrap items-center gap-x-2">
      <dt className="text-gray-600">{t(`github-owner.by-repo.${kind}`)}</dt>
      <dd className="min-w-0">
        <Ignoring page={page} row={row} kind={kind} now={Date.parse(page.now)} />
      </dd>
    </div>
  );
}

function RepoLine({ item }: RowProps<Item>) {
  return (
    <div className="flex min-w-0 flex-col gap-1" data-testid="github-owner.ignored-repo">
      <span className="font-medium">
        <RepoName org={item.page.org} repo={item.row.repo} />
      </span>
      <dl className="flex min-w-0 flex-wrap gap-x-6 gap-y-1 text-sm">
        <Kind item={item} kind="measurements" />
        <Kind item={item} kind="tests" />
      </dl>
    </div>
  );
}

export function IgnoredReposScreen() {
  const { owner = '' } = useParams();
  const [wanted] = useQueryParam('org');
  const known = useOrgs();
  // the organization of the table comes with its link; an address without one, or with another, asks each
  const orgs = known !== null && known.split(' ').includes(wanted) ? wanted : known;
  return <Repos key={JSON.stringify([owner, orgs])} owner={owner} orgs={orgs} />;
}

/** The page of one owner in one set of organizations, with a state of its own (as the overview's `Visit`). */
function Repos({ owner, orgs }: { readonly owner: string; readonly orgs: string | null }) {
  const { t, locale } = useI18n();
  const { found, retry } = useOwner(owner, orgs);
  const page = found?.pages[0] ?? null;
  const failed = found?.failed ?? [];
  const items = useMemo<Item[]>(() => (page === null ? [] : page.ignoredByRepo.map((row) => ({ page, row }))), [page]);
  const sorts = useMemo<readonly SortDef<Item>[]>(
    () => [
      { id: 'hub', label: t('github-owner.by-repo.sort.hub'), compare: () => 0 },
      {
        id: 'name',
        label: t('github-owner.by-repo.sort.name'),
        compare: (a, b) => textOf(a).localeCompare(textOf(b), locale),
      },
    ],
    [t, locale],
  );
  if (found !== null && page === null && failed.length === 0) return <NoOwner owner={owner} />;
  return (
    <FullListPage<Item>
      title={t('github-owner.by-repo.title')}
      back={{ to: ownerPath(owner), label: t('github-owner.entries.back', { owner }) }}
      listId="github-owner.ignored-repos"
      items={items}
      getKey={keyOf}
      Row={RepoLine}
      text={textOf}
      sorts={sorts}
      ready={page !== null}
      {...(failed.length > 0 && { intro: <Failures failed={failed} retry={retry} /> })}
      empty={
        found === null && (
          <p role="status" className="text-sm text-gray-600" data-testid="github-owner.loading">
            {t('github-owner.loading')}
          </p>
        )
      }
      testId="github-owner.ignored-repos"
    />
  );
}
