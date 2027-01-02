// One core repository (ADR-1035 section 7 as ADR-1137 section 9 keeps it): `/o/:org/repos/:owner/:name` - the hub's
// figures of the repository from the summary, the state of develop / staging / main - the card of the hub's verdicts
// (`light.tsx`, ADR-4679), the CI of a branch only while it has none - and its first five open pull requests of
// `GET /v1/orgs/{org}/pulls?repo=owner/name` with number, title, author, head and base branch, CI, review, the time
// of the last change and the task where the hub names one. No more are read (06-web.md section 12.3c, C3): with more,
// one link names the hub's number of all of them and leads to their list page (`RepoListScreen`) with the filters. The
// search stands on that page, which looks through all of them: "Search a pull request" leads there however few there
// are, and an address with a search text (`#q=`, a link from before the list page) goes on there with its filters.
// The filters class, author and "without task" stand in the address and are the hub's, the release pull requests come
// only on request (`?release=1`). The user's own ignore list (ADR-1035 amendment 1): "Ignore" and "Unignore" on each
// pull request, "Show ignored" (`?ignored=1`) lists only the ignored ones. Live without a reload: every frame `pulls`
// of the org reads the page again (`usePulls`, `useSummary`). The counts of the overview page of a GitHub owner lead
// here with `?counted=`: exactly the pull requests of that count, ignored ones too, without the two switches.
import '../../../core/i18n/lazy/repos';
import { Link, Navigate, useLocation, useParams } from 'react-router-dom';
import { addressWith, SEARCH_KEY } from '../../../core/calm/query';
import { formatNumber } from '../../../core/i18n';
import { PULLS_COUNTED, type RepoRow } from '../../../core/repos/overview';
import { Card } from '../../calm/Card';
import { FilterBar } from '../../calm/FilterBar';
import { OverviewList } from '../../calm/Overview';
import { Page, PageHead } from '../../calm/Page';
import { useQueryParam } from '../../calm/useQuery';
import { useI18n } from '../../i18n';
import { BUTTON } from '../members/ActionDialog';
import { usePulls, useSummary } from './hooks';
import { Lights } from './light';
import {
  BlockedNote,
  Branches,
  ReaderNote,
  ReadState,
  repoBranchesPath,
  repoLabel,
  repoPath,
  repoPullsPath,
  Status,
} from './parts';
import { type Item, PullLine, Switches, useRepoFilters } from './repoPulls';

/** How many of the open pull requests the page shows: below the facts and the filters of the repository, more rows make
 *  it taller than criterion C2 allows a landing page (06-web.md section 12.3c). */
const PULLS_SHOWN = 5;
const MORE_LINK = 'inline-flex min-h-11 items-center text-sm font-medium text-blue-800 hover:underline md:min-h-8';

/** What the summary says about the repository: the notes, the link to GitHub, the figures, the CI, the read and the
 *  hub's verdict on its branches (ADR-4679). */
function Facts({
  org,
  repo,
  row,
  counted,
}: {
  readonly org: string;
  readonly repo: string;
  readonly row: RepoRow;
  /** The list holds the pull requests of a count (`?counted=`). */
  readonly counted: boolean;
}) {
  const { t, locale } = useI18n();
  return (
    <>
      <ReaderNote reader={row.reader} />
      <BlockedNote org={org} names={row.blocked ? [repoLabel(row)] : []} total={row.blocked ? 1 : 0} />
      <p className="flex flex-wrap gap-4 text-sm text-gray-700" data-testid="repos.repo.facts">
        <a
          className="text-blue-800 underline"
          href={`https://github.com/${repo}`}
          target="_blank"
          rel="noreferrer"
          data-testid="repos.repo.github"
        >
          {t('repos.repo.github')}
        </a>
        {/* it counts without the ignored ones, a list of `counted` holds them too: beside it, it would contradict */}
        {!counted && (
          <span>
            {t('repos.column.open')} {formatNumber(row.counts.open, locale)}
          </span>
        )}
        <span>
          {t('repos.column.issues')}{' '}
          {row.counts.open_issues === null ? t('repos.ci.absent') : formatNumber(row.counts.open_issues, locale)}
        </span>
        <Branches row={row} unjudged />
        <ReadState row={row} />
      </p>
      <Lights org={org} repo={repo} lights={row.lights} allTo={repoBranchesPath(org, repo)} />
    </>
  );
}

function Repo({ org, repo }: { readonly org: string; readonly repo: string }) {
  const { t, locale } = useI18n();
  const { values, query, filters, custom, set, reset } = useRepoFilters(repo);
  // only this repository's row of the summary
  const { status: summary, reload: reloadSummary } = useSummary(org, { repo, limit: 1 });
  const { status, reload } = usePulls(org, { ...query, limit: PULLS_SHOWN, total: true });
  const row =
    summary.kind === 'ready'
      ? (summary.summary.repos.find((item) => item.repo?.toLowerCase() === repo.toLowerCase()) ?? null)
      : null;
  const items: readonly Item[] = status.kind === 'ready' ? status.pulls.map((item) => ({ ...item, org })) : [];
  // a hub that names no number: the link stands while it has more than it answered, and names none
  const total = status.kind === 'ready' ? status.total : 0;
  const more = total === null ? status.kind === 'ready' && status.next !== null : total > PULLS_SHOWN;
  return (
    <Page
      head={
        <PageHead
          title={repo}
          testId="repos.repo"
          tools={
            <>
              <Link
                className={BUTTON}
                to={addressWith(repoPullsPath(org, repo), values)}
                data-testid="repos.repo.search.open"
              >
                {t('repos.repo.search')}
              </Link>
              <Link className={BUTTON} to={repoPath(org)} data-testid="repos.repo.back">
                {t('repos.repo.back')}
              </Link>
            </>
          }
        />
      }
      testId="repos.repo.screen"
    >
      {/* the facts are missing because their read failed; while it reads, the list below says so */}
      {summary.kind === 'error' && <Status status={summary} reload={reloadSummary} />}
      {row !== null && <Facts org={org} repo={repo} row={row} counted={query.countedAs !== undefined} />}
      <Switches query={query} set={set} />
      <FilterBar filters={filters} values={values} onChange={set} onReset={reset} custom={custom} />
      <Status status={status} reload={reload} />
      {status.kind === 'ready' && items.length === 0 && (
        <p className="text-sm text-gray-600" data-testid="repos.repo.empty">
          {t('repos.repo.empty')}
        </p>
      )}
      {items.length > 0 && (
        <Card title={t('repos.repo.list', { repo })} testId="repos.repo.pulls">
          <div className="border-t border-gray-200">
            <OverviewList<Item>
              items={items}
              getKey={(item) => item.id}
              Row={PullLine}
              label={t('repos.repo.list', { repo })}
              framed={false}
              testId="repos.repo.rows"
            />
          </div>
          {more && (
            <div className="border-t border-gray-200 px-4 py-2">
              <Link
                className={MORE_LINK}
                to={addressWith(repoPullsPath(org, repo), values)}
                data-testid="repos.repo.show-all"
                {...(total !== null &&
                  (total > PULLS_COUNTED ? { 'data-over': PULLS_COUNTED } : { 'data-total': total }))}
              >
                {total === null
                  ? t('calm.overview.show-all.more')
                  : total > PULLS_COUNTED
                    ? t('calm.overview.show-all.over', { count: formatNumber(PULLS_COUNTED, locale) })
                    : t('calm.overview.show-all', { count: formatNumber(total, locale) })}
              </Link>
            </div>
          )}
        </Card>
      )}
    </Page>
  );
}

export function RepoScreen() {
  const { org, owner, name } = useParams() as { readonly org: string; readonly owner: string; readonly name: string };
  const repo = `${owner}/${name}`;
  const { search, hash } = useLocation();
  const [text] = useQueryParam(SEARCH_KEY);
  if (text !== '') return <Navigate to={{ pathname: repoPullsPath(org, repo), search, hash }} replace />;
  return <Repo org={org} repo={repo} />;
}
