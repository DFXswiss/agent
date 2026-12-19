// The open pull requests of one repository of the organization's open pull request overview (owner decision of
// 2026-12-19 on the one entry "Pull Requests"): `/o/:org/pulls/repos/:owner/:name`, the page a selected repository
// opens inside the Agent.
//
// - Its rows are one page of exactly the pull requests the count of the landing page counts (drafts, every author and
//   base, release pull requests, with or without a task, also the ones the reader ignores), newest number first, as the
//   hub answers them (`GET /v1/orgs/{org}/pulls/open-list`); the count stands in the intro, a dash while the hub holds
//   no current read, and then there is no row.
// - The page is addressed: `?after=<number>` names the page after that pull request, so "Next page" and "First page"
//   are links, the browser's back returns to the page before, and a live frame, "Reload" or the 20 s fallback reads the
//   same page again (the shared one-read-at-a-time hook of the landing page, `useOrgRead`).
// - The way back leads to the landing page. Each number leads to the pull request on GitHub, a link the person follows;
//   the page itself reads only the Agent API.
// - An entry the setting does not name is the hub's `not_found`: the page says so and shows no row.
import '../../../core/i18n/lazy/repos';
import { useCallback } from 'react';
import { Link, useLocation, useParams } from 'react-router-dom';
import { formatNumber } from '../../../core/i18n';
import { loadOpenList, type OpenList, type OpenPull } from '../../../core/repos/openCounts';
import type { TasksContext } from '../../../core/tasks/pull';
import { FullListPage } from '../../calm/FullListPage';
import { ReadState } from '../../calm/ReadState';
import { TimeLabel } from '../../calm/TimeLabel';
import { useI18n } from '../../i18n';
import { openPullsPath, PERSON_KEY, PersonFilter, usePersonChoice, useOrgRead } from './OpenPullsScreen';

const AFTER_KEY = 'after';
const PAGER_LINK =
  'inline-flex min-h-11 items-center text-sm font-medium text-blue-800 hover:underline focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700 md:min-h-8';
const BADGE = 'rounded bg-gray-100 px-1.5 py-0.5 text-xs font-medium text-gray-700';

/** The page the address names: the number after which it starts, null for the first page (or a malformed value). */
function pageAfter(search: string): number | null {
  const value = new URLSearchParams(search).get(AFTER_KEY);
  return value !== null && /^[1-9][0-9]{0,9}$/.test(value) ? Number(value) : null;
}

function OpenPullRow({ repo, pull }: { readonly repo: string; readonly pull: OpenPull }) {
  const { t } = useI18n();
  return (
    <li
      className="flex min-h-11 min-w-0 flex-wrap items-center gap-x-3 gap-y-1 px-4 py-2"
      data-testid="open-pulls.repo.row"
      data-number={pull.number}
    >
      <a
        href={`https://github.com/${repo}/pull/${pull.number}`}
        target="_blank"
        rel="noopener noreferrer"
        className="shrink-0 font-medium tabular-nums text-blue-800 hover:underline focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700"
        aria-label={t('repos.open.repo.pull', { number: String(pull.number), title: pull.title })}
        data-testid="open-pulls.repo.number"
      >
        #{pull.number}
      </a>
      <span
        className="min-w-0 flex-1 text-sm text-gray-900 [overflow-wrap:anywhere]"
        data-testid="open-pulls.repo.pull-title"
      >
        {pull.title}
      </span>
      <span className="flex min-w-0 flex-wrap items-center gap-2 text-xs text-gray-600">
        {pull.draft && (
          <span className={BADGE} data-testid="open-pulls.repo.draft">
            {t('repos.open.repo.draft')}
          </span>
        )}
        {pull.release && (
          <span className={BADGE} data-testid="open-pulls.repo.release">
            {t('repos.open.repo.release')}
          </span>
        )}
        {pull.ignored && (
          <span className={BADGE} data-testid="open-pulls.repo.ignored">
            {t('repos.open.repo.ignored')}
          </span>
        )}
        {pull.author !== null && <span data-testid="open-pulls.repo.author">{pull.author}</span>}
        {pull.base !== null && (
          <span data-testid="open-pulls.repo.base">{t('repos.open.repo.base', { base: pull.base })}</span>
        )}
        {pull.updatedAt !== null && <TimeLabel at={Date.parse(pull.updatedAt)} testId="open-pulls.repo.updated" />}
      </span>
    </li>
  );
}

function Body({
  org,
  repo,
  after,
  choice,
  person,
}: {
  readonly org: string;
  readonly repo: string;
  readonly after: number | null;
  readonly choice: string;
  readonly person: string | null;
}) {
  const { t, locale } = useI18n();
  const load = useCallback(
    (tasks: TasksContext) => loadOpenList(tasks, org, repo, after, person),
    [org, repo, after, person],
  );
  const read = useOrgRead<OpenList>(org, `${repo}\n${after ?? ''}\n${person ?? ''}`, load);
  const here = useLocation().pathname;
  // the page's own address keeps the chosen person in "First page" and "Next page"
  const pageTo = (next: number | null): string => {
    const query = new URLSearchParams();
    if (choice !== '') query.set(PERSON_KEY, choice);
    if (next !== null) query.set(AFTER_KEY, String(next));
    const text = query.toString();
    return text === '' ? here : `${here}?${text}`;
  };
  const answer = read.answer;
  return (
    <div className="flex min-w-0 flex-col gap-3">
      <ReadState read={read} failed="repos.open.failed" loading="repos.open.loading" testId="open-pulls.repo" />
      {answer !== null && (
        <>
          <p className="text-sm text-gray-700" data-testid="open-pulls.repo.count">
            {t('repos.open.repo.count')}:{' '}
            <span className="font-bold tabular-nums">
              {answer.open === null ? t('repos.ci.absent') : formatNumber(answer.open, locale)}
            </span>
          </p>
          {answer.pulls.length === 0 ? (
            <p className="text-sm text-gray-600" data-testid="open-pulls.repo.none">
              {answer.open === null ? t('repos.open.repo.uncounted') : t('repos.open.repo.none')}
            </p>
          ) : (
            <ul
              className="min-w-0 divide-y divide-gray-200 rounded-[10px] border border-gray-200 bg-white"
              aria-label={t('repos.open.repo.label', { repo: answer.repo })}
              data-testid="open-pulls.repo.rows"
            >
              {answer.pulls.map((pull) => (
                <OpenPullRow key={pull.number} repo={answer.repo} pull={pull} />
              ))}
            </ul>
          )}
          <nav
            aria-label={t('repos.open.repo.pages')}
            className="flex min-w-0 flex-wrap gap-x-6"
            data-testid="open-pulls.repo.pager"
          >
            {after !== null && (
              <Link className={PAGER_LINK} to={pageTo(null)} data-testid="open-pulls.repo.first">
                {t('repos.open.repo.first')}
              </Link>
            )}
            {answer.next !== null && (
              <Link className={PAGER_LINK} to={pageTo(answer.next)} data-testid="open-pulls.repo.next">
                {t('repos.open.repo.next')}
              </Link>
            )}
          </nav>
        </>
      )}
    </div>
  );
}

export function RepoPullsScreen() {
  const { t } = useI18n();
  const { org, owner, name } = useParams() as { readonly org: string; readonly owner: string; readonly name: string };
  const after = pageAfter(useLocation().search);
  const repo = `${owner}/${name}`;
  const { choice, person } = usePersonChoice();
  const body = useCallback(
    () => <Body org={org} repo={repo} after={after} choice={choice} person={person} />,
    [org, repo, after, choice, person],
  );
  return (
    <FullListPage
      title={t('repos.open.repo.title', { repo })}
      back={{ to: openPullsPath(org, choice), label: t('repos.open.back') }}
      intro={<PersonFilter org={org} />}
      body={body}
      testId="open-pulls.repo"
    />
  );
}
