// One core repository's pull requests (ADR-1035 section 7 as ADR-1137 section 9 keeps it): `/o/:org/repos/:owner/:name`
// - the hub's figures of the repository from the summary, its CI of develop / staging / main, and every open pull
// request of `GET /v1/orgs/{org}/pulls?repo=owner/name` with number, title, author, draft, head and base branch,
// mergeable, CI, review, the time of its last change and its task where the hub names one; filters by class, author
// and "without task" as the route offers them (in the address, sent to the hub); the release pull requests only on
// request (`?release=1`); pages of the hub after `next` as the list is scrolled. Every pull request links to GitHub and
// its task to the task's page. The user's own ignore list (ADR-1035 amendment 1): "Ignore" and "Unignore" on each pull
// request, "Show ignored" (`?ignored=1`) lists only the ignored ones. The counts of the overview page of a GitHub owner
// lead here with `?counted=`: exactly the pull requests of that count, ignored ones too, without the two switches. Live
// without a reload: every frame `pulls` of the org reads the page again (`usePulls`, `useSummary`).
import '../../../core/i18n/lazy/repos';
import { useMemo, useState } from 'react';
import { Link, useParams } from 'react-router-dom';
import { formatNumber } from '../../../core/i18n';
import { CLASSES, COUNTED_AS, ignorePull, type RepoPull, unignorePull } from '../../../core/repos/overview';
import { countChange } from '../../../core/store/slices/repos';
import { sendErrorCode } from '../../../core/tasks/send';
import { FullListPage } from '../../calm/FullListPage';
import type { FilterDef } from '../../calm/FilterBar';
import { TimeLabel } from '../../calm/TimeLabel';
import { useQueryParam } from '../../calm/useQuery';
import { useI18n } from '../../i18n';
import type { RowProps } from '../../lists/WindowedList';
import { useAppEnv } from '../../shell/context';
import { useStoredLabel } from '../../work/TaskName';
import { usePulls, useSummary } from './hooks';
import { BlockedNote, Branches, CiLabel, ReaderNote, ReadState, repoPath, Status } from './parts';
import '../../../core/i18n/lazy/work';

type Item = RepoPull & { readonly org: string };

/** The task of a pull request by its number - while work management is on, by its key where it has one (ADR-906
 *  section 2; WM-06). */
export function RepoTaskName({ task, number }: { readonly task: string; readonly number: number | null }) {
  const { t } = useI18n();
  const label = useStoredLabel(task);
  if (label?.kind === 'key') return <>{t('work.key.label', { key: label.text })}</>;
  return <>{number === null ? t('repos.pull.task.unnumbered') : t('repos.pull.task', { number: String(number) })}</>;
}

/** "Ignore" or "Unignore" of one pull request; the page reads again after the change. */
function IgnoreControl({ item }: { readonly item: Item }) {
  const { t, error } = useI18n();
  const { app } = useAppEnv();
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState<string | null>(null);
  const change = () => {
    setBusy(true);
    setFailed(null);
    const done = item.ignored
      ? unignorePull(app.tasks, item.org, item.id)
      : ignorePull(app.tasks, item.org, item.repo, item.number);
    done.then(
      () => {
        setBusy(false);
        countChange(app.store, item.org);
      },
      (failure: unknown) => {
        setBusy(false);
        setFailed(sendErrorCode(failure));
      },
    );
  };
  return (
    <>
      <button
        type="button"
        className="min-h-11 text-sm text-blue-800 underline disabled:text-gray-500"
        onClick={change}
        disabled={busy}
        // every row has this button: its name says which pull request it changes (the visible text comes first)
        aria-label={t(item.ignored ? 'repos.pull.unignore.named' : 'repos.pull.ignore.named', {
          number: String(item.number),
          title: item.title,
        })}
        data-testid="repos.pull.ignore"
        data-ignored={String(item.ignored)}
      >
        {item.ignored ? t('repos.pull.unignore') : t('repos.pull.ignore')}
      </button>
      {failed !== null && (
        <span role="alert" className="text-red-800" data-testid="repos.pull.ignore.failed" data-code={failed}>
          {t('repos.pull.ignore.failed', { error: error(failed).title })}
        </span>
      )}
    </>
  );
}

function PullLine({ item }: RowProps<Item>) {
  const { t } = useI18n();
  const task = item.task;
  return (
    <div className="flex flex-col gap-1 py-2" data-testid="repos.pull" data-class={item.cls} data-number={item.number}>
      <div className="flex flex-wrap items-baseline gap-2">
        <a className="font-medium text-blue-800 underline" href={item.url} target="_blank" rel="noreferrer">
          #{item.number} {item.title}
        </a>
        <span className="rounded bg-gray-100 px-2 text-xs text-gray-800" data-testid="repos.pull.class">
          {t(`repos.class.${item.cls}`)}
        </span>
        {item.ignored && (
          <span className="rounded bg-gray-100 px-2 text-xs text-gray-800" data-testid="repos.pull.ignored">
            {t('repos.pull.ignored')}
          </span>
        )}
      </div>
      <div className="flex flex-wrap items-center gap-4 text-sm text-gray-700">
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
        <IgnoreControl item={item} />
      </div>
    </div>
  );
}

/** A switch of the page in the address (`key=1` on, absent off). */
function Toggle({ on, label, onClick, testId }: { on: boolean; label: string; onClick: () => void; testId: string }) {
  return (
    <button
      type="button"
      className="min-h-11 text-sm text-blue-800 underline"
      aria-pressed={on}
      onClick={onClick}
      data-testid={testId}
    >
      {label}
    </button>
  );
}

function Repo({ org, repo }: { readonly org: string; readonly repo: string }) {
  const { t, locale } = useI18n();
  const [releaseParam, setRelease] = useQueryParam('release');
  const [ignoredParam, setIgnored] = useQueryParam('ignored');
  const [cls] = useQueryParam('class');
  const [author] = useQueryParam('author');
  const [taskParam] = useQueryParam('task');
  const [countedParam] = useQueryParam('counted');
  const release = releaseParam === '1';
  const ignored = ignoredParam === '1';
  const countedAs = COUNTED_AS.find((name) => name === countedParam);
  const summary = useSummary(org);
  const { status, loadMore } = usePulls(org, {
    repo,
    cls: cls === '' ? undefined : cls,
    author: author === '' ? undefined : author,
    withoutTask: taskParam === 'none',
    release,
    ignored,
    countedAs,
  });
  const row =
    summary.kind === 'ready'
      ? (summary.summary.repos.find((item) => item.repo?.toLowerCase() === repo.toLowerCase()) ?? null)
      : null;
  const pulls = useMemo(() => (status.kind === 'ready' ? status.pulls : []), [status]);
  // the authors to choose from stay while a new filter is read, those of another repository do not
  const [known, setKnown] = useState<{ readonly repo: string; readonly pulls: typeof pulls }>({ repo, pulls });
  if (known.repo !== repo || (status.kind === 'ready' && known.pulls !== pulls)) setKnown({ repo, pulls });
  const authors = useMemo(
    () => [...new Set([...known.pulls.map((item) => item.author), ...(author === '' ? [] : [author])])].sort(),
    [known, author],
  );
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
      {
        key: 'counted',
        label: t('repos.filter.counted'),
        options: COUNTED_AS.map((name) => ({ value: name, label: t(`repos.counted.${name}`) })),
      },
    ],
    [t, authors],
  );
  const items: Item[] = pulls.map((item) => ({ ...item, org }));
  return (
    <FullListPage<Item>
      title={repo}
      back={{ to: repoPath(org), label: t('repos.repo.back') }}
      listId="repos.pulls"
      items={items}
      getKey={(item) => item.id}
      Row={PullLine}
      text={(item) => `#${item.number} ${item.title} ${item.author} ${item.head}`}
      searchLabel={t('repos.repo.search')}
      filters={filters}
      // the hub filtered by class, author, task and count already (the address is the query of the read)
      matches={() => true}
      ready={status.kind === 'ready'}
      hasMore={status.kind === 'ready' && status.next !== null}
      loading={status.kind === 'ready' && status.more}
      failed={status.kind === 'ready' && status.failed}
      onLoadMore={loadMore}
      intro={
        <div className="flex flex-col gap-2">
          {row !== null && (
            <>
              <ReaderNote repos={[row]} />
              <BlockedNote repos={[row]} />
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
                {countedAs === undefined && (
                  <span>
                    {t('repos.column.open')} {formatNumber(row.counts.open, locale)}
                  </span>
                )}
                <span>
                  {t('repos.column.issues')}{' '}
                  {row.counts.open_issues === null
                    ? t('repos.ci.absent')
                    : formatNumber(row.counts.open_issues, locale)}
                </span>
                <Branches row={row} named />
                <ReadState row={row} />
              </p>
            </>
          )}
          {countedAs === undefined && (
            <div className="flex flex-wrap gap-4">
              <Toggle
                on={release}
                label={t('repos.repo.release')}
                onClick={() => setRelease(release ? null : '1')}
                testId="repos.repo.release"
              />
              <Toggle
                on={ignored}
                label={t('repos.repo.show-ignored')}
                onClick={() => setIgnored(ignored ? null : '1')}
                testId="repos.repo.ignored"
              />
            </div>
          )}
          {status.kind === 'error' && <Status status={status} />}
        </div>
      }
      empty={
        status.kind === 'error' ? null : (
          <p className="text-sm text-gray-600" data-testid="repos.repo.empty">
            {status.kind === 'loading' ? t('repos.repo.loading') : t('repos.repo.empty')}
          </p>
        )
      }
      testId="repos.repo"
    />
  );
}

export function RepoScreen() {
  const { org, owner, name } = useParams() as { readonly org: string; readonly owner: string; readonly name: string };
  return <Repo org={org} repo={`${owner}/${name}`} />;
}
