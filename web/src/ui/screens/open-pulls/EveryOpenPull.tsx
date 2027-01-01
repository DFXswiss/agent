// The filters and the row of "every open pull request" (ADR-1516 sections 10, 12 and 14, the owner's orders of
// 2026-12-22, 2026-12-26 and 2026-12-29; contracts/changes/PULLS-EVERY-OPEN.md; the feature `pulls_one_page`): the open
// pull requests GitHub lists of the repositories of the organization's overview setting, of its core repositories and of
// every other repository of a GitHub owner with an active webhook into the hub, also those linked to no task and those
// of other authors, as the hub answers them (`GET /v1/orgs/{org}/pulls/open-all`, `core/repos/openAll.ts`) on their
// list page (`EveryOpenScreen`).
//
// - The filters are the hub's and stand in the address, so a figure of the page "Pull Requests" (`OnePullsPage`), a link
//   and a reload show the same view: the kind (`kind`), the repository (`orepo`), the state (`ostate`),
//   who acts next (`onext`), the age (`oage`) and, while no person is chosen, the pull requests without a responsible
//   task (`otask=none`). While the feature `pulls_age_filter` is on, the page's age filter is the list's `age` (`24h`,
//   `3d`, `7d`) and the bar shows no age of its own (ADR-1516 section 11): one age filter for the whole page.
// - Each row: the repository and number as the link to the pull request on GitHub (a link the person follows; the page
//   reads only the Agent API), the title, the author, the responsible task and person or "No task", when it was opened
//   and changed last, its state in words with its tone, what else blocks it in plain words, the condition of the hub's
//   merge that holds one whose reviews and checks are clean (`MergeHoldLine`), who acts next, and what happens next on
//   it: the step, who has it, since when and until when, or that nothing is running (ADR-3368). Each is the hub's stored
//   word; the row says each fact once and combines none.
//
// The client computes no figure, state or order (CONTRIBUTING "The frontend shows what the database holds").
import { useCallback, useMemo } from 'react';
import { Link, useParams } from 'react-router-dom';
import {
  AGES,
  type Blocker,
  KINDS,
  NEXT,
  NO_TASK,
  type OpenAllPull,
  type OpenAllQuery,
  type OpenKind,
  type OpenState,
  type OpenWork,
  REVIEW,
  STATES,
  type WorkKind,
} from '../../../core/repos/openAll';
import { loadOpenCounts, type OpenCounts } from '../../../core/repos/openCounts';
import type { TasksContext } from '../../../core/tasks/pull';
import { CopyButton } from '../../calm/CopyButton';
import type { FilterDef } from '../../calm/FilterBar';
import { COPIED_MS, NameWithId } from '../../calm/NameWithId';
import { StateLabel } from '../../calm/StateLabel';
import { TimeLabel } from '../../calm/TimeLabel';
import type { Tone } from '../../calm/tone';
import { useI18n } from '../../i18n';
import type { RowProps } from '../../lists/WindowedList';
import { MergeHoldLine } from '../../merges/MergeHoldLine';
import { personName } from '../../names/names';
import { PULL_GRID, PullColumns } from '../../pulls/columns';
import { useDirectory, useOrgView } from '../tasks/hooks';
import { REPO_KEY, TASK_KEY } from './onePage';
import { useOrgRead } from './OpenPullsScreen';

/** The keys of the address of the list's filters (module comment). The order has the key of every list page (`SORT_KEY`);
 *  `sort` is the one an address of the former page "Pull Requests" names it by, which leads to the list. */
export const EVERY_KEYS = {
  repo: REPO_KEY,
  state: 'ostate',
  next: 'onext',
  age: 'oage',
  task: TASK_KEY,
  sort: 'osort',
} as const;
export const EVERY_FILTER_KEYS = [EVERY_KEYS.repo, EVERY_KEYS.state, EVERY_KEYS.age, EVERY_KEYS.task];
/** The key of the kind in the address of the list page (`feature`, `release`; absent: every pull request). */
export const KIND_KEY = 'kind';
/** The keys of the filters of the list page. */
export const OPEN_FILTER_KEYS = [KIND_KEY, EVERY_KEYS.next, ...EVERY_FILTER_KEYS];

/** The tone of each state: what needs a person is bad, what waits is quiet, what is through is good. */
export const STATE_TONE: Readonly<Record<OpenState, Tone>> = {
  draft: 'neutral',
  conflict: 'bad',
  red: 'bad',
  review_defects: 'bad',
  review_missing: 'warn',
  review: 'warn',
  waiting: 'busy',
  ready: 'good',
};

/** The blockers a state's own word says already: the row names each fact once. */
const SAID: Readonly<Partial<Record<OpenState, Blocker>>> = {
  draft: 'draft',
  conflict: 'conflict',
  red: 'checks_red',
};

/** The tone of each kind of next step: a pull request nothing works on is bad, one that waits for the owner a warning. */
export const WORK_TONE: Readonly<Record<WorkKind, Tone>> = {
  running: 'busy',
  ordered: 'busy',
  waiting: 'neutral',
  owner: 'warn',
  idle: 'bad',
  hidden: 'neutral',
};

const LINK =
  'font-medium tabular-nums text-blue-800 hover:underline focus-visible:outline focus-visible:outline-2 ' +
  'focus-visible:outline-blue-700';

/** The address of the list page of `org`. */
export const everyOpenPath = (org: string): string => `/o/${encodeURIComponent(org)}/pulls/open`;

/** A query of the hub that names its order, as every query of the address does. */
type OrderedQuery = OpenAllQuery & { readonly sort: string };

/** The query of the hub the address names for `kind`, with the person of the filter at the top of the page. `top` is the
 *  age filter at the top while the feature `pulls_age_filter` is on (`{ age }`, null for "All"; ADR-1516 section 11):
 *  then the list's age is the page's and its own (`oage`) counts for nothing; without `top` the list keeps its own.
 *  `wg` is the workgroup of the address the person's pull requests are of (null: the default one). A state or next step
 *  the filters do not know (an older link) counts as not chosen: the hub refuses it, and the filter shows it as "All". */
export function queryOf(
  values: Readonly<Record<string, string>>,
  sort: string,
  person: string | null,
  kind: OpenKind,
  top?: { readonly age: string | null },
  wg: string | null = null,
): OrderedQuery {
  return {
    kind,
    wg,
    repo: values[EVERY_KEYS.repo] ?? '',
    state: [...STATES, REVIEW].find((state) => state === values[EVERY_KEYS.state]) ?? '',
    next: NEXT.find((next) => next === values[EVERY_KEYS.next]) ?? '',
    age: top === undefined ? (values[EVERY_KEYS.age] ?? '') : (top.age ?? ''),
    sort,
    // the person at the top of the page wins over "No task", which the bar offers only without a person
    person: person ?? (values[EVERY_KEYS.task] === NO_TASK ? NO_TASK : null),
  };
}

/** The filters of the list (module comment): the repositories are every one the hub counts (`loadOpenCounts` without a
 *  limit), a searched field above ten; `own` adds the list's own age, and `person` (chosen) leaves "No task" out. The
 *  former state `REVIEW` is a choice only while it is chosen (`chosen`), by a kept address. */
export function useEveryFilters(
  org: string,
  person: string | null,
  own: boolean,
  chosen: string | undefined,
): readonly FilterDef[] {
  const { t } = useI18n();
  const load = useCallback((tasks: TasksContext) => loadOpenCounts(tasks, org), [org]);
  const counted = useOrgRead<OpenCounts>(org, 'every repository', load).answer;
  const former = chosen === REVIEW;
  return useMemo((): FilterDef[] => {
    const found: FilterDef[] = [
      {
        key: EVERY_KEYS.state,
        label: t('pulls.every.filter.state'),
        options: (former ? [...STATES, REVIEW] : STATES).map((value) => ({
          value,
          label: t(`pulls.every.state.${value}`),
        })),
      },
      {
        key: EVERY_KEYS.next,
        label: t('pulls.every.filter.next'),
        options: NEXT.map((value) => ({ value, label: t(`pulls.every.filter.next.${value}`) })),
      },
      {
        key: KIND_KEY,
        label: t('pulls.every.filter.kind'),
        options: KINDS.filter((value) => value !== 'all').map((value) => ({
          value,
          label: t(`pulls.every.${value}.title`),
        })),
      },
      {
        key: EVERY_KEYS.repo,
        label: t('pulls.every.filter.repo'),
        options: (counted?.repos ?? []).map((one) => ({ value: one.repo, label: one.repo })),
      },
    ];
    if (own) {
      found.push({
        key: EVERY_KEYS.age,
        label: t('pulls.every.filter.age'),
        options: AGES.map((value) => ({ value, label: t(`pulls.every.age.${value}`) })),
      });
    }
    if (person === null) {
      found.push({
        key: EVERY_KEYS.task,
        label: t('pulls.every.filter.task'),
        options: [{ value: NO_TASK, label: t('pulls.every.task.none') }],
      });
    }
    return found;
  }, [t, counted, person, own, former]);
}

/** The head of the columns from `md` (`ui/pulls/columns.tsx`: every list of pull requests has the same). */
export function Head() {
  return <PullColumns testId="pulls.every.head" />;
}

/** The responsible task and person of a row in words: the task with the person by name (`person`), "No task", or a
 *  task of another workgroup. */
function Responsible({
  item,
  org,
  person,
}: {
  readonly item: OpenAllPull;
  readonly org: string;
  readonly person: string | null;
}) {
  const { t } = useI18n();
  if (item.task === null) {
    return (
      <span data-testid="pulls.every.task.none">
        {t(item.taskHidden ? 'pulls.every.task.hidden' : 'pulls.every.task.none')}
      </span>
    );
  }
  return (
    <span className="min-w-0 [overflow-wrap:anywhere]">
      <Link
        className={LINK}
        to={`/o/${encodeURIComponent(org)}/t/${encodeURIComponent(item.task.id)}`}
        data-testid="pulls.every.task"
      >
        {item.task.number === null
          ? t('pulls.every.task')
          : t('pulls.every.task.number', { number: String(item.task.number) })}
      </Link>
      {person !== null && <span data-testid="pulls.every.person"> · {person}</span>}
    </span>
  );
}

/** Who acts next in words, as the hub names it (module comment): `person` is any person who may go on, never the
 *  responsible one by name, whom the row names with the task. */
function NextActor({ item }: { readonly item: OpenAllPull }) {
  const { t } = useI18n();
  const text =
    item.next === 'author' ? t('pulls.every.next.author', { author: item.author }) : t(`pulls.every.next.${item.next}`);
  return (
    <span
      className="min-w-0 text-sm text-gray-900 [overflow-wrap:anywhere]"
      data-testid="pulls.every.next"
      data-next={item.next}
    >
      {text}
    </span>
  );
}

/** What happens next on the pull request, as the hub stored it (ADR-3368): the kind of its state, the step, who has it,
 *  since when and until when. Who has it stands here only as a session, a review, an operation or a test run with its
 *  ID; every other actor is said above it (`NextActor`). A time the hub does not know is not shown; without an answer
 *  yet the row says so. The ID
 *  of the session or operation and the hub's word for a step this page does not know are there on demand only, behind
 *  a copy control (ADR-796, C8 and C9). */
function Work({ work }: { readonly work: OpenWork | null }) {
  const { t } = useI18n();
  if (work === null) {
    return (
      <span className="text-xs text-gray-600" data-testid="pulls.every.work.none">
        {t('pulls.every.work.none')}
      </span>
    );
  }
  const { by } = work;
  return (
    <span className="flex min-w-0 flex-col gap-1 text-xs text-gray-600" data-testid="pulls.every.work">
      <StateLabel
        label={t(`pulls.every.work.kind.${work.kind}`)}
        tone={work.overdue ? 'bad' : WORK_TONE[work.kind]}
        code={work.kind}
        wrap
        testId="pulls.every.work.kind"
      />
      {work.step !== null && (
        <span className="min-w-0 [overflow-wrap:anywhere]" data-testid="pulls.every.work.step" data-step={work.step}>
          {t(`pulls.every.work.step.${work.step}`)}
          {work.unknown !== null && (
            <CopyButton
              text={work.unknown}
              icon
              label={t('pulls.every.work.code.copy')}
              title={t('pulls.every.work.code.copy')}
              status={{ copied: t('pulls.every.work.code.copied'), failed: t('pulls.every.work.code.failed') }}
              resetMs={COPIED_MS}
              testId="pulls.every.work.code"
            />
          )}
        </span>
      )}
      {work.place !== undefined && (
        <span data-testid="pulls.every.work.place">{t('pulls.every.work.place', { place: String(work.place) })}</span>
      )}
      {work.repeats !== null && (
        <span
          className="min-w-0 text-red-800 [overflow-wrap:anywhere]"
          data-testid="pulls.every.work.repeats"
          data-repeats={work.repeats.reason}
        >
          {t(`pulls.every.work.repeats.${work.repeats.reason}`, { count: String(work.repeats.count) })}
        </span>
      )}
      {by !== null && by.id !== null && (
        <span className="min-w-0 [overflow-wrap:anywhere]" data-testid="pulls.every.work.by" data-by={by.kind}>
          <NameWithId name={t(`pulls.every.work.by.${by.kind}`)} id={by.id} testId="pulls.every.work.by.name" />
        </span>
      )}
      {work.since !== null && (
        <span className="flex items-center gap-1" data-testid="pulls.every.work.since">
          {t('pulls.every.work.since')} <TimeLabel at={Date.parse(work.since)} testId="pulls.every.work.since.at" />
        </span>
      )}
      {work.until !== null && (
        <span className="flex items-center gap-1" data-testid="pulls.every.work.until">
          {t(
            work.overdue
              ? 'pulls.every.work.overdue'
              : work.kind === 'idle'
                ? 'pulls.every.work.again'
                : 'pulls.every.work.until',
          )}{' '}
          <TimeLabel
            at={Date.parse(work.until)}
            variant={work.overdue ? 'relative' : 'until'}
            testId="pulls.every.work.until.at"
          />
        </span>
      )}
    </span>
  );
}

/** What else blocks the pull request beside what its state says (`SAID`), in plain words, one after the other. */
function Blockers({ item }: { readonly item: OpenAllPull }) {
  const { t } = useI18n();
  const blockers = item.blockers.filter((blocker) => blocker !== SAID[item.state]);
  if (blockers.length === 0) return null;
  // a few chips of one row, a labelled group rather than a list of its own (the shared list rule of calm pages)
  return (
    <span
      role="group"
      className="flex min-w-0 flex-wrap gap-1"
      aria-label={t('pulls.every.blockers')}
      data-testid="pulls.every.blockers"
    >
      {blockers.map((blocker) => (
        <span
          key={blocker}
          className="rounded bg-gray-100 px-1.5 py-0.5 text-xs text-gray-700"
          data-testid="pulls.every.blocker"
          data-blocker={blocker}
        >
          {t(`pulls.every.blocker.${blocker}`)}
        </span>
      ))}
    </span>
  );
}

/** One open pull request (module comment): on a phone the parts one below the other, from `md` the four columns. */
export function OpenRow({ item }: RowProps<OpenAllPull>) {
  const { t } = useI18n();
  const { org } = useParams() as { readonly org: string };
  const { state } = useOrgView(org);
  const directory = useDirectory(org, state !== null);
  const person = item.personId === null ? null : personName(t, directory, item.personId);
  return (
    <div className={`flex min-w-0 flex-col gap-2 ${PULL_GRID}`} data-testid="pulls.every.row">
      <div className="flex min-w-0 flex-col gap-1">
        <span className="flex min-w-0 flex-wrap items-baseline gap-x-2">
          <a
            href={`https://github.com/${item.repo}/pull/${item.number}`}
            target="_blank"
            rel="noopener noreferrer"
            className={LINK}
            aria-label={t('repos.open.repo.pull', { number: String(item.number), title: item.title })}
            data-testid="pulls.every.number"
          >
            {item.repo}#{item.number}
          </a>
          {item.release && (
            <span className="rounded bg-gray-100 px-1.5 py-0.5 text-xs font-medium text-gray-700">
              {t('pulls.every.release.badge', { base: item.base })}
            </span>
          )}
        </span>
        <span className="min-w-0 text-sm text-gray-900 [overflow-wrap:anywhere]" data-testid="pulls.every.pull-title">
          {item.title}
        </span>
        <span className="flex min-w-0 flex-wrap gap-x-2 text-xs text-gray-600">
          <span data-testid="pulls.every.author">{t('pulls.every.by', { author: item.author })}</span>
          <span aria-hidden="true">·</span>
          <Responsible item={item} org={org} person={person} />
        </span>
      </div>
      <div className="flex min-w-0 flex-col gap-1">
        <StateLabel
          label={t(`pulls.every.state.${item.state}`)}
          tone={STATE_TONE[item.state]}
          code={item.state}
          wrap
          testId="pulls.every.state"
        />
        <Blockers item={item} />
        <MergeHoldLine hold={item.mergeHold} testId="pulls.every.hold" />
      </div>
      <div className="flex min-w-0 flex-col gap-1">
        <span className="text-xs text-gray-600 md:hidden">{t('pulls.col.next')}</span>
        <NextActor item={item} />
        <Work work={item.work} />
      </div>
      <div className="flex min-w-0 flex-wrap gap-x-3 gap-y-1 text-xs text-gray-600 md:flex-col">
        <span className="flex items-center gap-1" data-testid="pulls.every.opened">
          {t('pulls.every.opened')} <TimeLabel at={Date.parse(item.createdAt)} testId="pulls.every.opened.at" />
        </span>
        <span className="flex items-center gap-1" data-testid="pulls.every.changed">
          {t('pulls.every.changed')} <TimeLabel at={Date.parse(item.changedAt)} testId="pulls.every.changed.at" />
        </span>
      </div>
    </div>
  );
}
