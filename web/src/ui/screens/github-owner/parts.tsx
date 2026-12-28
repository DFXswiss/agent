// Shared parts of the overview page of a GitHub owner and its lists (ADR-2895): the addresses, the counts that link to
// the rows they count, the age of a repository's facts, the state of a list in words, when an ignored entry
// counts again and who repairs it.
import type { ReactNode } from 'react';
import { Link } from 'react-router-dom';
import { shortDate } from '../../../core/calm/time';
import {
  type Entry,
  type EntryFilter,
  type ListBranch,
  type ListFile,
  type ListName,
  type ReadFacts,
  SKIPPED,
  TESTS,
} from '../../../core/github/owner';
import { formatNumber, localTimeZone } from '../../../core/i18n';
import type { CountedAs } from '../../../core/repos/overview';
import { StateLabel } from '../../calm/StateLabel';
import { TimeLabel } from '../../calm/TimeLabel';
import type { Tone } from '../../calm/tone';
import { useI18n } from '../../i18n';
import { repoPath } from '../repos/parts';

export const LINK =
  'text-blue-800 underline-offset-4 hover:underline focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700';

/** A link on a line of its own or beside short facts: a full touch target below `md`, as high as its text from there. */
export const TOUCH = 'inline-flex min-h-11 min-w-11 max-w-full items-center md:min-h-0 md:min-w-0';
/** The same inside a row of a table or list: the negative margin keeps the row as high as its text. */
const TOUCH_IN_ROW = `relative z-[1] -my-3 md:my-0 ${TOUCH}`;

/** The words of a list in the keys of the catalog. */
export const listKey = (list: ListName): 'tests' | 'times' => (list === TESTS ? 'tests' : 'times');

/** The word of a state or reason in the keys of the catalog: an endpoint is measured, only a test run runs. */
export const wordOf = (name: string, list: ListName | 'ignored'): string =>
  name === 'never' && list !== TESTS ? 'unmeasured' : name;

/** The name of a repository without its owner. */
export const bareName = (repo: string): string => repo.slice(repo.indexOf('/') + 1);

export const ownerPath = (owner: string): string => `/github/${encodeURIComponent(owner)}`;

export interface EntriesAddress {
  /** The page of one list, or of the ignored entries of both. */
  readonly page: ListName | 'ignored';
  readonly org: string;
  readonly repo?: string;
  readonly branch?: ListBranch;
  readonly state?: EntryFilter | typeof SKIPPED;
}

/** The address of the rows behind a figure; `org` is the organization the figure is of. */
export function entriesPath(owner: string, { page, org, repo, branch, state }: EntriesAddress): string {
  const params = new URLSearchParams();
  if (state !== undefined) params.set('state', state);
  if (repo !== undefined) params.set('repo', bareName(repo));
  if (branch === 'staging') params.set('branch', branch);
  params.set('org', org);
  const name = page === 'ignored' ? page : page === TESTS ? 'tests' : 'endpoints';
  return `${ownerPath(owner)}/${name}?${params.toString()}`;
}

/** The address of the list of every repository with how much it ignores, in the organization `org`. */
export const ignoredReposPath = (owner: string, org: string): string =>
  `${ownerPath(owner)}/ignored/repositories?${new URLSearchParams({ org }).toString()}`;

/** A count in words, in the singular where the catalog has one (`<key>.one`). */
export function useCount(): (key: string, count: number, one?: boolean) => string {
  const { t, locale } = useI18n();
  return (key, count, one = false) =>
    one && count === 1 ? t(`${key}.one`) : t(key, { count: formatNumber(count, locale) });
}

const PROBLEMS = new Set(['never_read', 'stale', 'not_installed', 'forbidden', 'rate_limited']);

/** When GitHub was read last, and in words why the facts are not current. */
export function ReadAt({ facts, now }: { readonly facts: ReadFacts; readonly now: number }) {
  const { t } = useI18n();
  const { problem, readAt } = facts;
  return (
    <span
      className="flex min-w-0 flex-wrap items-center gap-x-2 text-xs text-gray-600"
      data-testid="github-owner.read-at"
    >
      {problem !== null && (
        <StateLabel
          label={t(`github-owner.problem.${PROBLEMS.has(problem) ? problem : 'other'}`)}
          tone="warn"
          code={problem}
          wrap
          testId="github-owner.problem"
        />
      )}
      {readAt !== null && (
        <span className="inline-flex items-center gap-1">
          {t('github-owner.read-at')} <TimeLabel at={Date.parse(readAt)} now={now} />
        </span>
      )}
    </span>
  );
}

const FILE_TONE: Readonly<Record<string, Tone>> = { refused: 'bad', none: 'neutral' };

/** The words of the states that name the figures of the last list, where the hub never held one. */
const FIRST: Readonly<Partial<Record<ListFile['state'], string>>> = {
  waiting: 'unread',
  refused: 'unreadable',
  failed: 'silent',
};

/** The state of a list that is not simply current: that there is none, or which figures the page shows instead. */
export function FileNote({ file, now }: { readonly file: ListFile; readonly now: number }) {
  const { t } = useI18n();
  if (file.state === 'current') return null;
  const word = (file.counts === null && FIRST[file.state]) || file.state;
  return (
    <span className="flex min-w-0 flex-wrap items-center gap-x-2 text-xs text-gray-600">
      <StateLabel
        label={t(`github-owner.file.${word}`)}
        tone={FILE_TONE[file.state] ?? 'warn'}
        code={file.state}
        wrap
        testId="github-owner.file"
      />
      {file.writtenAt !== null && (
        <span className="inline-flex items-center gap-1">
          {t('github-owner.file.at')} <TimeLabel at={Date.parse(file.writtenAt)} now={now} />
        </span>
      )}
    </span>
  );
}

/** When an ignored entry counts again: the date itself, and beside it the time left. */
export function Expiry({ at, now }: { readonly at: string; readonly now: number }) {
  const { locale } = useI18n();
  const time = Date.parse(at);
  return (
    <span className="inline-flex min-w-0 flex-wrap items-center gap-x-2" data-testid="github-owner.expiry">
      <time dateTime={at} className="whitespace-nowrap font-mono text-xs tabular-nums text-gray-900">
        {shortDate(time, { locale, timeZone: localTimeZone() })}
      </time>
      <TimeLabel at={time} now={now} />
    </span>
  );
}

/** Who repairs an ignored entry; nobody is said loudly, as someone has to take it. */
export function TargetLabel({ org, entry }: { readonly org: string; readonly entry: Entry }) {
  const { t } = useI18n();
  const { target } = entry;
  if (target === null) {
    return (
      <span
        className="inline-flex items-center rounded border border-red-300 bg-red-50 px-2 text-xs font-semibold text-red-900"
        data-testid="github-owner.target"
        data-kind="none"
      >
        {t('github-owner.target.none')}
      </span>
    );
  }
  if (target.kind === 'pull') {
    return (
      <Link
        className={`${TOUCH_IN_ROW} ${LINK}`}
        to={`${ownerPath(target.repo.split('/')[0]!)}/${encodeURIComponent(bareName(target.repo))}/pull/${target.number}`}
        data-testid="github-owner.target"
        data-kind="pull"
      >
        {t('github-owner.target.pull', { number: String(target.number) })}
      </Link>
    );
  }
  if (target.taskId === null) {
    return (
      <span className="text-gray-700" data-testid="github-owner.target" data-kind="hidden">
        {t('github-owner.target.task.hidden')}
      </span>
    );
  }
  return (
    <Link
      className={`${TOUCH_IN_ROW} ${LINK}`}
      to={`/o/${encodeURIComponent(org)}/t/${encodeURIComponent(target.taskId)}`}
      data-testid="github-owner.target"
      data-kind="task"
    >
      {t('github-owner.target.task')}
    </Link>
  );
}

/** The result of an entry in words: a test's colour, an endpoint's milliseconds, or that there is none. */
export function useResult(): (entry: Entry) => { readonly text: string; readonly tone: Tone } {
  const { t, locale } = useI18n();
  return (entry) => {
    if (entry.reason === 'unreadable' || entry.reason === 'never') {
      return { text: t(`github-owner.reason.${wordOf(entry.reason, entry.list)}`), tone: 'warn' };
    }
    if (entry.list !== TESTS && entry.duration !== null) {
      const value = formatNumber(Math.round(entry.duration * 10) / 10, locale);
      // the hub does not judge the time of an ignored endpoint (`slow` is false then), so the page calls it neither
      const tone = entry.slow ? 'bad' : entry.state === 'ignored' ? 'neutral' : 'good';
      return { text: t('github-owner.result.ms', { value }), tone };
    }
    if (entry.result === null) return { text: t('github-owner.unknown'), tone: 'neutral' };
    return { text: t(`github-owner.result.${entry.result}`), tone: entry.result === 'pass' ? 'good' : 'bad' };
  };
}

/** A count of a repository's open pull requests, as the link to exactly those in the app. */
export function RepoLink(props: {
  org: string;
  repo: string;
  counted: CountedAs;
  className?: string;
  children: ReactNode;
}) {
  const { org, repo, counted, className = '', children } = props;
  return (
    <Link
      className={`${LINK} ${TOUCH} ${className}`.trim()}
      to={`${repoPath(org, repo)}?counted=${counted}`}
      data-testid="github-owner.repo.link"
    >
      {children}
    </Link>
  );
}
