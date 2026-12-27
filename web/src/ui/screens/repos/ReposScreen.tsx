// The repository overview of an organization (ADR-1035 section 7 as ADR-1137 section 9 keeps it): the landing page
// `/o/:org/repos` in the DFX Work design (the prototype's `reposPage`) - the notes of a red develop or staging (it
// blocks every merge there) and of a reader that does not read, the search card (it applies while typing), two ring
// tiles (the blocked repositories and the superseded pull requests, which no column shows; each filters the table), the
// card table with one row per core repository (CI of develop / staging / main as rings, open, ready to merge, red CI,
// conflicts, drafts, open issues, the age of the read or the reader's state) and the total row with the hub's totals
// (the one place of the column totals: no figure repeats them), at most ten rows with "Show all" to
// `/o/:org/repos/all` - and that sub-page with every repository. It reads `GET /v1/orgs/{org}/pulls/summary` (ADR-1137 section 7) and again on every
// frame `pulls` of the org (`useSummary`). The page shows the hub's figures as they are and computes none (owner rule
// 2026-12-10); the open pull requests the user ignores are left out by the hub, the page names how many.
import '../../../core/i18n/lazy/measuring';
import '../../../core/i18n/lazy/repos';
import { useMemo, useState } from 'react';
import { Link, useParams } from 'react-router-dom';
import { formatNumber } from '../../../core/i18n';
import type { RepoRow, RepoSummary } from '../../../core/repos/overview';
import { Card } from '../../calm/Card';
import { FullListPage } from '../../calm/FullListPage';
import { type Figure, Overview, OVERVIEW_LIMIT } from '../../calm/Overview';
import { Info } from '../../calm/Info';
import { Page, PageHead } from '../../calm/Page';
import { ResponsiveTable } from '../../calm/ResponsiveTable';
import { useTableSort } from '../../calm/useTableSort';
import { useI18n } from '../../i18n';
import type { RowProps } from '../../lists/WindowedList';
import { BUTTON } from '../members/ActionDialog';
import { useSummary } from './hooks';
import {
  BlockedNote,
  Branches,
  measuringPath,
  ReaderNote,
  ReadState,
  repoLabel,
  repoPath,
  Status,
  useColumns,
  useTotalFooter,
} from './parts';

const FIELD = 'min-h-11 w-full min-w-0 rounded-[10px] border border-gray-300 bg-white px-3 text-sm md:min-h-10';
const FIELD_LABEL = 'flex min-w-0 flex-col gap-1 text-xs font-medium text-gray-600';
const QUIET =
  'inline-flex min-h-11 items-center rounded-lg px-2 text-sm font-medium text-gray-700 hover:bg-gray-100 ' +
  'focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700 md:min-h-8';
const TILE_BUTTON =
  'after:absolute after:inset-0 focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700';
const MORE_LINK = 'inline-flex min-h-11 items-center text-sm font-medium text-blue-800 hover:underline md:min-h-8';

/** The tile that filters the table: the repositories blocked by a red develop or staging, or those with superseded
 *  pull requests. */
type RepoTile = 'blocked' | 'superseded';

/** The note of the open pull requests the user ignores (left out of every figure, ADR-1035 amendment 1). */
function IgnoredNote({ count }: { readonly count: number }) {
  const { t, locale } = useI18n();
  if (count === 0) return null;
  return (
    <p className="text-sm text-gray-700" data-testid="repos.ignored">
      {count === 1 ? t('repos.ignored.one') : t('repos.ignored', { count: formatNumber(count, locale) })}
    </p>
  );
}

/** The search card, the ring tiles and the card table of the repositories (the prototype's `reposPage`). */
function Repositories({ org, summary }: { readonly org: string; readonly summary: RepoSummary }) {
  const { t, locale } = useI18n();
  const [query, setQuery] = useState('');
  const [tile, setTile] = useState<RepoTile | null>(null);
  const columns = useColumns(org);
  const footer = useTotalFooter(summary);
  const needle = query.trim().toLowerCase();
  const rows = useMemo(
    () =>
      summary.repos.filter(
        (row) =>
          (tile !== 'blocked' || row.blocked) &&
          (tile !== 'superseded' || (row.counts.superseded ?? 0) > 0) &&
          (needle === '' || repoLabel(row).toLowerCase().includes(needle)),
      ),
    [summary, tile, needle],
  );
  const sorted = useTableSort(columns, rows, { locale });
  const all = `${repoPath(org)}/all`;
  const press = (id: RepoTile, value: number) => (
    <button
      type="button"
      className={TILE_BUTTON}
      aria-pressed={tile === id}
      onClick={() => setTile(tile === id ? null : id)}
      data-testid={`repos.filter.${id}`}
    >
      {formatNumber(value, locale)}
    </button>
  );
  // the summary: what the table does not show - the repositories whose red develop or staging blocks every merge and
  // the superseded pull requests, both as the hub counted them (the totals of the columns stand in the total row)
  const figures: Figure[] = [
    {
      id: 'blocked',
      label: t('repos.figure.blocked'),
      ring: 'bad',
      value: press('blocked', summary.blocked),
      ...(summary.blocked > 0 && { tone: 'bad' as const }),
    },
    {
      id: 'superseded',
      label: t('repos.figure.superseded'),
      ring: 'warn',
      value: press('superseded', summary.totals.superseded ?? 0),
    },
  ];
  return (
    <>
      <Card testId="repos.filters">
        <form role="search" className="flex min-w-0 flex-wrap items-end gap-4 p-4" onSubmit={(e) => e.preventDefault()}>
          <label className={`${FIELD_LABEL} basis-80 grow`}>
            {t('repos.all.search')}
            <input
              type="search"
              className={FIELD}
              value={query}
              onChange={(event) => setQuery(event.target.value)}
              data-testid="repos.filter.search"
            />
          </label>
        </form>
      </Card>
      <Card
        title={t('repos.title')}
        tools={
          tile === null ? undefined : (
            <button type="button" className={QUIET} onClick={() => setTile(null)} data-testid="repos.filter.clear">
              {t('repos.open.clear')}
            </button>
          )
        }
        testId="repos.tiles"
      >
        <div className="px-4 pb-4">
          <Overview figures={figures} testId="repos.overview" />
        </div>
      </Card>
      {/* no number beside the title: the rows are narrowed by the chosen tile and the search in the browser, the hub's
          figures are the tiles' (rule E-58) */}
      <Card title={t('repos.title')} testId="repos.list">
        <div className="border-t border-gray-200">
          <ResponsiveTable<RepoRow>
            label={t('repos.title')}
            columns={columns}
            rows={sorted.rows}
            getKey={(row) => row.id}
            limit={OVERVIEW_LIMIT}
            sort={sorted.sort}
            onSort={sorted.onSort}
            footer={footer}
            rowAttributes={(row) => ({ 'data-repo': row.id, 'data-blocked': String(row.blocked) })}
            empty={t('repos.open.none')}
            testId="repos.table"
          />
        </div>
        {summary.repos.length > OVERVIEW_LIMIT && (
          <div className="border-t border-gray-200 px-4 py-2">
            <Link
              className={MORE_LINK}
              to={all}
              data-testid="repos.overview.show-all"
              data-total={summary.repos.length}
            >
              {t('calm.overview.show-all', { count: formatNumber(summary.repos.length, locale) })}
            </Link>
          </div>
        )}
      </Card>
    </>
  );
}

function Landing({ org }: { readonly org: string }) {
  const { t } = useI18n();
  const status = useSummary(org);
  const summary = status.kind === 'ready' ? status.summary : null;
  return (
    <Page
      head={
        <PageHead
          info={
            <Info topic={t('repos.title')} testId="repos.info">
              {t('repos.intro')}
            </Info>
          }
          title={t('repos.title')}
          testId="repos"
          tools={
            <>
              <Link className={BUTTON} to={measuringPath(org)} data-testid="repos.measuring.open">
                {t('measuring.title')}
              </Link>
              <Link className={BUTTON} to={`${repoPath(org)}/all`} data-testid="repos.all.open">
                {t('repos.all.open')}
              </Link>
            </>
          }
        />
      }
      testId="repos.screen"
    >
      <Status status={status} />
      {summary !== null && (
        <>
          <ReaderNote repos={summary.repos} />
          <BlockedNote repos={summary.repos} />
          <IgnoredNote count={summary.ignored} />
          {summary.repos.length === 0 ? (
            <p className="text-sm text-gray-600" data-testid="repos.empty">
              {t('repos.empty')}
            </p>
          ) : (
            <Repositories org={org} summary={summary} />
          )}
        </>
      )}
    </Page>
  );
}

export function ReposScreen() {
  const { org } = useParams() as { readonly org: string };
  return <Landing org={org} />;
}

function RepoLine({ item }: RowProps<RepoRow & { readonly org: string }>) {
  const { t, locale } = useI18n();
  const count = (value: number) => formatNumber(value, locale);
  return (
    <div className="flex flex-wrap items-center justify-between gap-2 py-2" data-testid="repos.all.row">
      {item.repo === null ? (
        <span className="text-gray-700">{repoLabel(item)}</span>
      ) : (
        <Link className="text-blue-800 underline" to={repoPath(item.org, item.repo)}>
          {item.repo}
        </Link>
      )}
      <span className="text-sm text-gray-700">
        {t('repos.column.open')} {count(item.counts.open)} · {t('repos.column.conflict')} {count(item.counts.conflict)}{' '}
        · {t('repos.column.red')} {count(item.counts.red)}
      </span>
      <Branches row={item} named />
      <ReadState row={item} />
    </div>
  );
}

function All({ org }: { readonly org: string }) {
  const { t } = useI18n();
  const status = useSummary(org);
  const items = status.kind === 'ready' ? status.summary.repos.map((row) => ({ ...row, org })) : [];
  return (
    <FullListPage<RepoRow & { readonly org: string }>
      title={t('repos.all.title')}
      back={{ to: repoPath(org), label: t('repos.title') }}
      listId="repos.all"
      items={items}
      getKey={(item) => item.id}
      Row={RepoLine}
      text={(item) => repoLabel(item)}
      searchLabel={t('repos.all.search')}
      ready={status.kind === 'ready'}
      intro={
        status.kind === 'ready' ? (
          <div className="flex flex-col gap-2">
            <ReaderNote repos={status.summary.repos} />
            <BlockedNote repos={status.summary.repos} />
          </div>
        ) : (
          <Status status={status} />
        )
      }
      empty={
        status.kind === 'ready' ? (
          <p className="text-sm text-gray-600" data-testid="repos.empty">
            {t('repos.empty')}
          </p>
        ) : null
      }
      testId="repos.all"
    />
  );
}

export function AllReposScreen() {
  const { org } = useParams() as { readonly org: string };
  return <All org={org} />;
}
