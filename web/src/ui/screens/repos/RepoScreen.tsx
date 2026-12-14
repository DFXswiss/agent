// One watched repository's pull requests (ADR-1035 section 7): `/o/:org/repos/:watch` - the hub's figures of the
// repository, its CI of develop / staging / main, and every open pull request with number, title, author, draft, head
// and base branch, mergeable, CI, review, the time of its last change and its task; filters by class (ready, draft,
// conflict, red CI, superseded), author and "without living task"; the release pull requests only on request
// (`?release=1`). Every pull request links to GitHub and every task to its page. Live without a reload (`useOverview`).
// Each person ignores pull requests for themselves (ADR-1035 amendment 1): "Ignore" takes one out of the person's list
// and counts, "Show ignored" (`?ignored=1`) lists only those, each with "Unignore".
import '../../../core/i18n/lazy/repos';
import { useCallback, useMemo, useState } from 'react';
import { Link, useParams } from 'react-router-dom';
import { formatNumber } from '../../../core/i18n';
import { CLASSES, filterPulls, ignorePull, type RepoPull, unignorePull } from '../../../core/repos/overview';
import { sendErrorCode } from '../../../core/tasks/send';
import { FullListPage } from '../../calm/FullListPage';
import type { FilterDef } from '../../calm/FilterBar';
import { TimeLabel } from '../../calm/TimeLabel';
import { useQueryParam } from '../../calm/useQuery';
import { useI18n } from '../../i18n';
import type { RowProps } from '../../lists/WindowedList';
import { useAppEnv } from '../../shell/context';
import { Unlocking } from '../../unlock/Unlocking';
import { useOrgView } from '../tasks/hooks';
import { useOverview } from './hooks';
import { BlockedNote, Branches, CiLabel, repoPath, Status } from './parts';
import { useStoredLabel } from '../../work/TaskName';
import '../../../core/i18n/lazy/work';

type Item = RepoPull & { readonly org: string; readonly onToggle: (item: RepoPull) => void };

/** The task of a pull request by its number - while work management is on, by its key where it has one (ADR-906
 *  section 2; WM-06). */
export function RepoTaskName({ task, number }: { readonly task: string; readonly number: number | null }) {
  const { t } = useI18n();
  const label = useStoredLabel(task);
  if (label?.kind === 'key') return <>{t('work.key.label', { key: label.text })}</>;
  return <>{number === null ? t('repos.pull.task.unnumbered') : t('repos.pull.task', { number: String(number) })}</>;
}

function PullLine({ item }: RowProps<Item>) {
  const { t } = useI18n();
  const task = item.task;
  return (
    <div
      className="flex flex-col gap-1 py-2"
      data-testid="repos.pull"
      data-class={item.cls}
      data-number={item.number}
      data-ignored={String(item.ignored)}
    >
      <div className="flex flex-wrap items-baseline gap-2">
        <a className="font-medium text-blue-800 underline" href={item.url} target="_blank" rel="noreferrer">
          #{item.number} {item.title}
        </a>
        <span className="rounded bg-gray-100 px-2 text-xs text-gray-800" data-testid="repos.pull.class">
          {t(`repos.class.${item.cls}`)}
        </span>
        <button
          type="button"
          className="min-h-11 text-sm text-blue-800 underline"
          onClick={() => item.onToggle(item)}
          data-testid="repos.pull.ignore"
        >
          {item.ignored ? t('repos.pull.unignore') : t('repos.pull.ignore')}
        </button>
      </div>
      <div className="flex flex-wrap gap-3 text-sm text-gray-700">
        <span>{item.author}</span>
        <span>{t('repos.pull.branches', { head: item.head, base: item.base })}</span>
        <CiLabel state={item.ci} branch="head" />
        <span>{t(`repos.pull.review.${item.review}`)}</span>
        <TimeLabel at={Date.parse(item.updatedAt)} testId="repos.pull.updated" />
        {task === null ? (
          <span data-testid="repos.pull.task" data-living="none">
            {t('repos.pull.task.none')}
          </span>
        ) : (
          <Link
            className="text-blue-800 underline"
            to={`/o/${encodeURIComponent(item.org)}/t/${encodeURIComponent(task.id)}`}
            data-testid="repos.pull.task"
            data-living={String(task.living)}
          >
            <RepoTaskName task={task.id} number={task.number} />
            {!task.living && ` ${t('repos.pull.task.ended')}`}
          </Link>
        )}
      </div>
    </div>
  );
}

function Repo({ org, watch }: { readonly org: string; readonly watch: string }) {
  const { t, locale, error } = useI18n();
  const { app } = useAppEnv();
  const [releaseParam, setRelease] = useQueryParam('release');
  const [ignoredParam, setIgnored] = useQueryParam('ignored');
  const release = releaseParam === '1';
  const ignored = ignoredParam === '1';
  const [refresh, setRefresh] = useState(0);
  const [note, setNote] = useState<string | null>(null);
  const status = useOverview(org, { watch, release, ignored }, refresh);
  const toggle = useCallback(
    (item: RepoPull) => {
      setNote(null);
      (item.ignored ? unignorePull : ignorePull)(app.tasks, org, watch, item.tag).then(
        () => setRefresh((value) => value + 1),
        (failure: unknown) => setNote(t('repos.ignore.failed', { error: error(sendErrorCode(failure)).title })),
      );
    },
    [app, org, watch, t, error],
  );
  const repo = status.kind === 'ready' ? (status.overview.repos[0] ?? null) : null;
  const pulls = useMemo(() => repo?.pulls ?? [], [repo]);
  const authors = useMemo(() => [...new Set(pulls.map((item) => item.author))].sort(), [pulls]);
  const filters: FilterDef[] = useMemo(
    () => [
      {
        key: 'class',
        label: t('repos.filter.class'),
        options: CLASSES.filter((name) => name !== 'release').map((name) => ({
          value: name,
          label: t(`repos.class.${name}`),
        })),
      },
      {
        key: 'author',
        label: t('repos.filter.author'),
        options: authors.map((name) => ({ value: name, label: name })),
      },
      { key: 'task', label: t('repos.filter.task'), options: [{ value: 'none', label: t('repos.filter.task.none') }] },
    ],
    [t, authors],
  );
  const items: Item[] = pulls.map((item) => ({ ...item, org, onToggle: toggle }));
  return (
    <FullListPage<Item>
      title={repo?.repo ?? t('repos.title')}
      back={{ to: repoPath(org), label: t('repos.repo.back') }}
      listId="repos.pulls"
      items={items}
      getKey={(item) => item.tag}
      Row={PullLine}
      text={(item) => `#${item.number} ${item.title} ${item.author} ${item.head}`}
      searchLabel={t('repos.repo.search')}
      filters={filters}
      matches={(item, chosen) =>
        filterPulls([item], { cls: chosen.class, author: chosen.author, withoutTask: chosen.task === 'none' }).length >
        0
      }
      ready={status.kind === 'ready'}
      intro={
        <div className="flex flex-col gap-2">
          {repo !== null && (
            <>
              <BlockedNote repos={[repo]} />
              <p className="flex flex-wrap gap-3 text-sm text-gray-700" data-testid="repos.repo.facts">
                <span>
                  {t('repos.column.open')} {formatNumber(repo.counts.open, locale)}
                </span>
                <span>
                  {t('repos.column.issues')} {formatNumber(repo.counts.open_issues, locale)}
                </span>
                <Branches row={repo} named />
              </p>
            </>
          )}
          <div className="flex flex-wrap gap-4">
            {!ignored && (
              <button
                type="button"
                className="min-h-11 text-sm text-blue-800 underline"
                onClick={() => setRelease(release ? null : '1')}
                data-testid="repos.repo.release"
              >
                {release ? t('repos.repo.feature') : t('repos.repo.release')}
              </button>
            )}
            <button
              type="button"
              className="min-h-11 text-sm text-blue-800 underline"
              onClick={() => setIgnored(ignored ? null : '1')}
              data-testid="repos.repo.ignored"
            >
              {ignored
                ? t('repos.repo.ignored.hide')
                : t('repos.repo.ignored.show', { count: formatNumber(repo?.ignored ?? 0, locale) })}
            </button>
          </div>
          {note !== null && (
            <p role="status" className="text-sm text-gray-800" data-testid="repos.repo.note">
              {note}
            </p>
          )}
          {status.kind === 'error' && <Status status={status} />}
        </div>
      }
      empty={
        <p className="text-sm text-gray-600" data-testid="repos.repo.empty">
          {status.kind === 'ready' ? t('repos.repo.empty') : t('repos.loading')}
        </p>
      }
      testId="repos.repo"
    />
  );
}

export function RepoScreen() {
  const { org, watch } = useParams() as { readonly org: string; readonly watch: string };
  const { state } = useOrgView(org);
  if (state === null) return null;
  return (
    <Unlocking org={org} wg={state.defaultWg}>
      <Repo org={org} watch={watch} />
    </Unlocking>
  );
}
