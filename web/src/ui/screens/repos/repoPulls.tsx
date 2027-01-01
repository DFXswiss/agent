// What the page of one core repository (`RepoScreen`, its first five pull requests) and the list page of all of them
// (`RepoListScreen`) share (ADR-1035 section 7 as ADR-1137 section 9 keeps it): one pull request with its task and the
// user's own "Ignore", the filters of the address, which are the hub's, and the two switches for the release and the
// ignored pull requests.
import '../../../core/i18n/lazy/repos';
import { useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import {
  CLASSES,
  COUNTED_AS,
  ignorePull,
  type PullQuery,
  type RepoPull,
  unignorePull,
} from '../../../core/repos/overview';
import { countChange } from '../../../core/store/slices/repos';
import { sendErrorCode } from '../../../core/tasks/send';
import type { CustomFilters, FilterDef } from '../../calm/FilterBar';
import { TimeLabel } from '../../calm/TimeLabel';
import { useUrlFilters } from '../../calm/useQuery';
import { useI18n } from '../../i18n';
import type { RowProps } from '../../lists/WindowedList';
import { MergeHoldLine } from '../../merges/MergeHoldLine';
import { useAppEnv } from '../../shell/context';
import { useStoredLabel } from '../../work/TaskName';
import { BUTTON } from '../members/ActionDialog';
import { CiLabel } from './parts';
import '../../../core/i18n/lazy/work';

export type Item = RepoPull & { readonly org: string };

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

export function PullLine({ item }: RowProps<Item>) {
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
      <MergeHoldLine hold={item.mergeHold} testId="repos.pull.hold" />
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

/** The keys of the filters in the address: the same on both pages, so the link to the list page takes them along. */
const FILTER_KEYS = ['class', 'task', 'author', 'counted'] as const;
const KEYS: readonly string[] = [...FILTER_KEYS, 'release', 'ignored'];
/** What "Reset" of the filter bar clears beside the filters of the bar itself. */
const RESET = { author: null };
/** The form of an author the hub takes (`agent_hub.pulls.routes.AUTHOR_RE`), with spaces around it: a pasted name often
 *  brings them, and they are taken off before the hub is asked. */
const AUTHOR = '\\s*[A-Za-z0-9][A-Za-z0-9._\\[\\]\\-]{0,99}\\s*';

/** The author to filter by, typed and set with Enter or the button: the hub filters by the whole name, and the page
 *  cannot offer the names to choose from, because it has read only a part of the pull requests. */
function AuthorField({ value, onSet }: { readonly value: string; readonly onSet: (author: string) => void }) {
  const { t } = useI18n();
  const [typed, setTyped] = useState(value);
  // the address changed (the chip, "Reset", the way back): the field shows its author
  const [seen, setSeen] = useState(value);
  if (seen !== value) {
    setSeen(value);
    setTyped(value);
  }
  return (
    <form
      className="flex min-w-0 flex-wrap items-end gap-2"
      onSubmit={(event) => {
        event.preventDefault();
        onSet(typed.trim());
      }}
    >
      <label className="flex min-w-0 flex-col gap-1 text-xs text-gray-600">
        {t('repos.repo.author.field')}
        <input
          className="min-h-11 min-w-0 rounded border border-gray-300 bg-white px-2 text-base text-gray-900"
          value={typed}
          pattern={AUTHOR}
          autoCapitalize="none"
          autoComplete="off"
          spellCheck={false}
          onChange={(event) => setTyped(event.target.value)}
          data-testid="repos.repo.author"
        />
      </label>
      <button type="submit" className={BUTTON} data-testid="repos.repo.author.set">
        {t('repos.repo.author.set')}
      </button>
    </form>
  );
}

/** The filters of a repository's pull requests as the address holds them: the query of the read, the choices of the
 *  filter bar and what the bar does with them. */
export function useRepoFilters(repo: string) {
  const { t } = useI18n();
  const { values, set, write } = useUrlFilters(KEYS);
  const { class: cls = '', author = '', task = '', release = '', ignored = '', counted = '' } = values;
  const query: Omit<PullQuery, 'after'> = {
    repo,
    cls: cls === '' ? undefined : cls,
    author: author === '' ? undefined : author,
    withoutTask: task === 'none',
    release: release === '1',
    ignored: ignored === '1',
    countedAs: COUNTED_AS.find((name) => name === counted),
  };
  const filters = useMemo(
    (): readonly FilterDef[] => [
      {
        key: 'class',
        label: t('repos.filter.class'),
        options: CLASSES.filter((name) => name !== 'release').map((name) => ({
          value: name,
          label: t(`repos.class.${name}`),
        })),
      },
      { key: 'task', label: t('repos.filter.task'), options: [{ value: 'none', label: t('repos.filter.task.none') }] },
      {
        key: 'counted',
        label: t('repos.filter.counted'),
        options: COUNTED_AS.map((name) => ({ value: name, label: t(`repos.counted.${name}`) })),
      },
    ],
    [t],
  );
  const custom: CustomFilters & { readonly reset: typeof RESET } = {
    controls: <AuthorField value={author} onSet={(name) => set('author', name)} />,
    chips:
      author === ''
        ? []
        : [{ key: 'author', label: t('repos.filter.author'), value: author, onRemove: () => set('author', '') }],
    reset: RESET,
  };
  return {
    values,
    query,
    filters,
    custom,
    set,
    reset: () => write(Object.fromEntries(FILTER_KEYS.map((key) => [key, null]))),
  };
}

/** The two switches of the address: the release pull requests alone, and the ones the user ignores. A list of a count
 *  (`counted`) says itself which pull requests it holds, and has neither. */
export function Switches({ query, set }: Pick<ReturnType<typeof useRepoFilters>, 'query' | 'set'>) {
  const { t } = useI18n();
  const release = query.release === true;
  const ignored = query.ignored === true;
  if (query.countedAs !== undefined) return null;
  return (
    <div className="flex flex-wrap gap-4">
      <Toggle
        on={release}
        label={t('repos.repo.release')}
        onClick={() => set('release', release ? '' : '1')}
        testId="repos.repo.release"
      />
      <Toggle
        on={ignored}
        label={t('repos.repo.show-ignored')}
        onClick={() => set('ignored', ignored ? '' : '1')}
        testId="repos.repo.ignored"
      />
    </div>
  );
}
