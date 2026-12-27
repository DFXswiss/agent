// Every maintained repository of a GitHub owner with how many response times and tests it ignores (ADR-3234):
// `/github/:owner/ignored-by-repo`, the full list of the overview's table, which shows the first ten. It reads the same
// answer as the overview, in the order of the hub, and again on a live frame; `?org=` names the organization the table
// stands for, and an address without it, or with another one, asks each organization of the user.
import '../../../core/i18n/lazy/github-owner';
import { useMemo } from 'react';
import { Link, useParams } from 'react-router-dom';
import type { IgnoredRow, OwnerPage } from '../../../core/github/owner';
import { FullListPage } from '../../calm/FullListPage';
import { Info } from '../../calm/Info';
import { useQueryParam } from '../../calm/useQuery';
import { useI18n } from '../../i18n';
import type { RowProps } from '../../lists/WindowedList';
import { repoPath } from '../repos/parts';
import { Failed, Ignoring, NoOwner, useOrgs, useOwner } from './OwnerScreen';
import { bareName, LINK, ownerPath, TOUCH } from './parts';

interface Item {
  readonly page: OwnerPage;
  readonly row: IgnoredRow;
}

const keyOf = ({ page, row }: Item) => `${page.org} ${row.repo}`;
const nameOf = ({ row }: Item) => bareName(row.repo);

function RepoLine({ item }: RowProps<Item>) {
  const { t } = useI18n();
  const { page, row } = item;
  return (
    <div
      className="grid min-w-0 grid-cols-1 gap-x-4 gap-y-1 text-sm md:grid-cols-3 md:items-center"
      data-testid="github-owner.by-repo.entry"
    >
      <Link
        className={`${LINK} ${TOUCH} font-medium [overflow-wrap:anywhere]`}
        to={repoPath(page.org, row.repo)}
        data-testid="github-owner.by-repo.repo"
      >
        {nameOf(item)}
      </Link>
      {(['measurements', 'tests'] as const).map((kind) => (
        <span key={kind} className="flex min-w-0 flex-wrap items-center justify-between gap-x-3 md:justify-start">
          <span className="text-gray-600">{t(`github-owner.by-repo.${kind}`)}</span>
          <Ignoring page={page} row={row} kind={kind} now={Date.parse(page.now)} />
        </span>
      ))}
    </div>
  );
}

export function ByRepoScreen() {
  const { owner = '' } = useParams();
  const [wanted] = useQueryParam('org');
  const known = useOrgs();
  const orgs = known !== null && known.split(' ').includes(wanted) ? wanted : known;
  return <ByRepo key={JSON.stringify([owner, orgs])} owner={owner} orgs={orgs} />;
}

/** The page of one owner in one set of organizations, with a state of its own (as the overview's `Visit`). */
function ByRepo({ owner, orgs }: { readonly owner: string; readonly orgs: string | null }) {
  const { t } = useI18n();
  const { found, retry } = useOwner(owner, orgs);
  const items = useMemo<Item[]>(
    () => (found?.pages ?? []).flatMap((page) => page.ignoredByRepo.map((row) => ({ page, row }))),
    [found],
  );
  if (found !== null && found.pages.length === 0 && found.failed.length === 0) return <NoOwner owner={owner} />;
  const title = t('github-owner.by-repo.title');
  return (
    <FullListPage<Item>
      title={t('github-owner.by-repo.all', { owner })}
      info={
        <Info topic={title} testId="github-owner.by-repo.all.info">
          {t('github-owner.by-repo.table.info')}
        </Info>
      }
      back={{ to: ownerPath(owner), label: t('github-owner.entries.back', { owner }) }}
      listId="github-owner.by-repo"
      items={items}
      getKey={keyOf}
      Row={RepoLine}
      text={nameOf}
      ready={items.length > 0}
      {...(found !== null &&
        found.failed.length > 0 && {
          intro: found.failed.map((item) => <Failed key={item.org} {...item} retry={retry} />),
        })}
      empty={
        found === null && (
          <p role="status" className="text-sm text-gray-600" data-testid="github-owner.by-repo.all.loading">
            {t('github-owner.entries.loading')}
          </p>
        )
      }
      testId="github-owner.by-repo.all"
    />
  );
}
