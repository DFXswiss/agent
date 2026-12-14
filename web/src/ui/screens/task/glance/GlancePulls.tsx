// The pull requests of the task at a glance (contracts/changes/TASK-GLANCE.md): how many there are – "none yet" as
// well – and for each its repository and number (the link to GitHub) with its title, its branches, Review 1 and
// Review 2 on its current head, its CI and, while it is open, whether the hub counts it ready to merge. A merged pull
// request shows the stages of its repository's release flow as a stepper: each branch with whether it contains the
// change, since when and how the hub knows it, an outstanding one with the open release pull request into it, an
// unknown one with the hub's reason in plain words; a reverted one names the pull request that took it back.
// What the row of a pull request on the tab "Pull requests" shows – its state, its conflict state, who opened it, the
// task's review verdict and the actions – is not repeated for a pull request that tab lists: the tab is their one place
// on the task page (rule E-61, ADR-642; Review 2 of #1175, defect 2), and both stand on one page while it is open. The
// card then adds only the hub's facts no other view shows, around the identity both render through `PullName`. A pull
// request the tab does not list (linked to the task by its title only, ADR-1137 section 6) has no row there, so its
// card is the one place of its state, its conflict state and its author. Which ones the tab lists only a reader with
// the workgroup key knows: a link's tag and body are sealed (04-crypto.md sections 4.11, 4.11a), so the hub cannot
// say it. The card reads the tab's own data (`useLinks`: the task's links the reader opened) through `TabPulls`; while
// they are not read, or for a link that does not open, a pull request counts as not listed, so no fact is lost.
// Everything is shown as the hub answered it: the client derives no state of its own (CONTRIBUTING.md "The frontend
// shows what the database holds"). At most `SHOWN` pull requests stand on the page (calm pages, C3); with more, "Show
// all {n}" leads to the full list on the sub-page `/o/:org/t/:task/pulls` (C4, `GlancePullsScreen.tsx`).
import { createContext, useContext, useId, useMemo } from 'react';
import { LINK_REL } from '../../../../core/chat/links';
import { useLinks } from '../../../pulls/LinkList';
import { parseTime } from '../../../../core/encoding/time';
import type { GlancePull, GlanceReview, GlanceStage } from '../../../../core/tasks/glance';
import { Overview, OverviewList } from '../../../calm/Overview';
import { TimeLabel } from '../../../calm/TimeLabel';
import type { RowProps } from '../../../lists/WindowedList';
import type { Tone } from '../../../calm/tone';
import { useI18n } from '../../../i18n';
import { PullName } from '../../../pulls/PullRow';
import { Icon, type IconName, Pill } from './marks';

/** Pull requests on the page before "Show all" (06-web.md section 12.3c, C3). */
export const SHOWN = 10;

/** The address of the full list of a task's pull requests at a glance (C4). */
export const glancePullsPath = (org: string, task: string): string =>
  `/o/${encodeURIComponent(org)}/t/${encodeURIComponent(task)}/pulls`;

/** `owner/name#n` in lower case: GitHub's names ignore case, a link's body keeps GitHub's spelling. */
const pullKey = (repo: string, number: number): string => `${repo.toLowerCase()}#${number}`;

/** The pull requests the tab "Pull requests" of the task lists (module comment); empty: none known to be listed. */
export const TabPulls = createContext<ReadonlySet<string>>(new Set());

/** The pull requests of the task's links the reader opened: the data of the tab "Pull requests" (`useLinks`). */
export function useTabPulls(org: string, wg: string, task: string): ReadonlySet<string> {
  const { items } = useLinks(org, wg, task);
  return useMemo(
    () => new Set(items.flatMap((link) => (link.pull === null ? [] : [pullKey(link.pull.repo, link.pull.number)]))),
    [items],
  );
}

const PULL_MARK: Readonly<Record<GlancePull['state'], readonly [Tone, IconName]>> = {
  draft: ['neutral', 'draft'],
  open: ['busy', 'pull'],
  merged: ['good', 'merge'],
  closed: ['bad', 'closed'],
};

const MERGE_MARK: Readonly<Record<GlancePull['mergeable'], readonly [Tone, IconName]>> = {
  clean: ['good', 'check'],
  conflict: ['bad', 'alert'],
  unknown: ['neutral', 'question'],
};

const CI_MARK: Readonly<Record<GlancePull['ci'], readonly [Tone, IconName]>> = {
  success: ['good', 'check'],
  failure: ['bad', 'cross'],
  pending: ['busy', 'clock'],
  none: ['neutral', 'minus'],
};

type ReviewWord = 'done' | 'defects' | 'invalid' | 'old' | 'waiting' | 'none';

const REVIEW_MARK: Readonly<Record<ReviewWord, readonly [Tone, IconName]>> = {
  done: ['good', 'check'],
  defects: ['bad', 'cross'],
  invalid: ['bad', 'alert'],
  old: ['warn', 'clock'],
  waiting: ['busy', 'clock'],
  none: ['neutral', 'minus'],
};

/** The word of a review run as the hub states it: `done` and `on_head` are the hub's, the result the newest comment's. */
function reviewWord(review: GlanceReview): ReviewWord {
  if (review.done) return 'done';
  if (review.count === 0) return 'none';
  if (!review.on_head) return 'old';
  if (review.result === 'defects') return 'defects';
  if (review.result === 'invalid') return 'invalid';
  return 'waiting';
}

function Review({
  review,
  run,
  testId,
}: {
  readonly review: GlanceReview;
  readonly run: 1 | 2;
  readonly testId: string;
}) {
  const { t } = useI18n();
  const word = reviewWord(review);
  const [tone, icon] = REVIEW_MARK[word];
  return (
    <li>
      <Pill tone={tone} icon={icon} testId={testId} code={word}>
        {t(`glance.review.${word}`, { review: t(`glance.review${run}`) })}
      </Pill>
    </li>
  );
}

const STAGE_MARK: Readonly<Record<GlanceStage['state'], readonly [string, IconName]>> = {
  // the same in both themes: a mark in a status colour under white (`SAME` of web/theme/tokens.ts)
  reached: ['border-transparent bg-green-600 text-white', 'check'],
  outstanding: ['border-gray-400 bg-white text-gray-600', 'clock'],
  unknown: ['border-dashed border-gray-400 bg-gray-100 text-gray-700', 'question'],
};

function ReleaseLink({ stage, testId }: { readonly stage: GlanceStage; readonly testId: string }) {
  const { t } = useI18n();
  const release = stage.release_pull;
  if (release === null) return null;
  return (
    <a
      className="inline-flex min-h-11 items-center gap-1 text-blue-800 underline"
      href={release.url}
      target="_blank"
      rel={LINK_REL}
      data-testid={testId}
      data-state={release.state}
    >
      {t(`glance.stage.release.${release.state}`, { number: release.number })}
      <Icon name="external" className="h-3.5 w-3.5" />
    </a>
  );
}

/** One branch of the release flow (module comment). */
function Stage({ stage, last }: { readonly stage: GlanceStage; readonly last: boolean }) {
  const { t } = useI18n();
  const [mark, icon] = STAGE_MARK[stage.state];
  const testId = 'glance.stage';
  return (
    <li
      className="relative flex min-w-0 gap-3 pb-4 last:pb-0 sm:flex-1 sm:flex-col sm:gap-2 sm:pb-0"
      data-testid={testId}
      data-branch={stage.branch}
      data-state={stage.state}
    >
      {/* the line to the next stage: down on a phone, to the right from `sm`; solid once this stage is reached */}
      {!last && (
        <span
          className={`absolute left-[13px] top-7 h-[calc(100%-1.75rem)] w-0.5 sm:left-7 sm:top-[13px] sm:h-0.5 sm:w-[calc(100%-1.75rem)] ${
            stage.state === 'reached' ? 'bg-green-600' : 'bg-gray-200'
          }`}
          aria-hidden="true"
        />
      )}
      <span
        className={`relative z-10 flex h-7 w-7 shrink-0 items-center justify-center rounded-full border-2 ${mark}`}
        aria-hidden="true"
      >
        <Icon name={icon} className="h-4 w-4" />
      </span>
      <div className="flex min-w-0 flex-col gap-0.5 text-sm sm:pr-2">
        <span className="break-all font-mono font-semibold text-gray-900" data-testid={`${testId}.branch`}>
          {stage.branch}
        </span>
        <span className="font-medium text-gray-800" data-testid={`${testId}.word`}>
          {t(`glance.stage.${stage.state}`)}
        </span>
        {stage.state === 'reached' && (
          <span className="flex flex-wrap items-center gap-x-1 text-gray-600" data-testid={`${testId}.via`}>
            {stage.via !== null && <span>{t(`glance.stage.via.${stage.via}`)}</span>}
            {stage.at !== null && <TimeLabel at={parseTime(stage.at)} testId={`${testId}.at`} />}
          </span>
        )}
        {stage.state === 'unknown' && stage.reason !== null && (
          <span className="text-gray-600" data-testid={`${testId}.reason`} data-reason={stage.reason}>
            {t(`glance.stage.reason.${stage.reason}`)}
          </span>
        )}
        {stage.state === 'outstanding' && stage.release_pull === null && (
          <span className="text-gray-600" data-testid={`${testId}.none`}>
            {t('glance.stage.none')}
          </span>
        )}
        <ReleaseLink stage={stage} testId={`${testId}.release`} />
        {/* when the hub last asked about a stage it has not reached: "not yet" and "not known" are as of then */}
        {stage.state !== 'reached' && stage.checked_at !== null && (
          <span className="flex flex-wrap items-center gap-x-1 text-gray-600" data-testid={`${testId}.checked`}>
            <span>{t('glance.stage.checked')}</span>
            <TimeLabel at={parseTime(stage.checked_at)} testId={`${testId}.checked.at`} />
          </span>
        )}
      </div>
    </li>
  );
}

function Stages({ pull }: { readonly pull: GlancePull }) {
  const { t } = useI18n();
  if (pull.stages.length === 0) return null;
  return (
    <div className="flex flex-col gap-2" data-testid="glance.stages">
      <h4 className="text-xs font-medium uppercase tracking-wide text-gray-600">{t('glance.stages')}</h4>
      <ol className="flex flex-col sm:flex-row sm:items-start" aria-label={t('glance.stages')}>
        {pull.stages.map((stage, index) => (
          <Stage key={stage.branch} stage={stage} last={index === pull.stages.length - 1} />
        ))}
      </ol>
    </div>
  );
}

/** One pull request (module comment). */
export function PullCard({ pull }: { readonly pull: GlancePull }) {
  const { t } = useI18n();
  const [ciTone, ciIcon] = CI_MARK[pull.ci];
  const [tone, icon] = PULL_MARK[pull.state];
  const [mergeTone, mergeIcon] = MERGE_MARK[pull.mergeable];
  const open = pull.state === 'open' || pull.state === 'draft';
  // the facts of its row on the tab "Pull requests" only where the tab does not list it (module comment)
  const own = !useContext(TabPulls).has(pullKey(pull.repo, pull.number));
  const headingId = useId();
  return (
    <article
      className="flex min-w-0 flex-col gap-3 rounded-xl border border-gray-200 bg-white p-3 sm:p-4"
      aria-labelledby={headingId}
      data-testid="glance.pull"
      data-repo={pull.repo}
      data-number={pull.number}
      data-state={pull.state}
      data-tab={own ? 'no' : 'yes'}
    >
      <div className="flex min-w-0 flex-wrap items-start justify-between gap-2">
        <div className="flex min-w-0 flex-col gap-1">
          {/* the identity of the pull request as its row on the tab "Pull requests" shows it (one rendering) */}
          <PullName
            pull={{ repo: pull.repo, number: pull.number }}
            url={pull.url}
            title={pull.title === '' ? t('glance.pull.untitled') : pull.title}
            testId="glance.pull"
            titleId={headingId}
          />
          <p className="flex flex-wrap items-center gap-x-2 text-sm text-gray-600">
            <span data-testid="glance.pull.branches">
              <span className="font-mono">{pull.head}</span> → <span className="font-mono">{pull.base}</span>
            </span>
            {own && <span data-testid="glance.pull.author">{t('glance.pull.by', { author: pull.author })}</span>}
          </p>
        </div>
        {own && (
          <Pill tone={tone} icon={icon} testId="glance.pull.state" code={pull.state}>
            {t(`glance.pull.state.${pull.state}`)}
          </Pill>
        )}
      </div>
      <ul className="flex flex-wrap gap-2" aria-label={t('glance.pull.checks')} data-testid="glance.pull.checks">
        <Review review={pull.review1} run={1} testId="glance.pull.review1" />
        <Review review={pull.review2} run={2} testId="glance.pull.review2" />
        <li>
          <Pill tone={ciTone} icon={ciIcon} testId="glance.pull.ci" code={pull.ci}>
            {t(`glance.ci.${pull.ci}`)}
          </Pill>
        </li>
        {own && open && (
          <li>
            <Pill tone={mergeTone} icon={mergeIcon} testId="glance.pull.mergeable" code={pull.mergeable}>
              {t(`glance.merge.${pull.mergeable}`)}
            </Pill>
          </li>
        )}
        {open && pull.merge_ready && (
          <li>
            <Pill tone="good" icon="merge" testId="glance.pull.ready">
              {t('glance.merge.ready')}
            </Pill>
          </li>
        )}
      </ul>
      {pull.reverted_by !== null && (
        <p
          className="flex flex-wrap items-center gap-x-2 gap-y-1 rounded-lg border border-amber-300 bg-amber-50 px-3 py-2 text-sm text-amber-900"
          data-testid="glance.pull.reverted"
        >
          <Icon name="undo" />
          <span className="font-medium">{t('glance.reverted.label')}</span>
          <a
            className="inline-flex min-h-11 items-center gap-1 underline"
            href={pull.reverted_by.url}
            target="_blank"
            rel={LINK_REL}
            data-testid="glance.pull.reverted.link"
          >
            {t('glance.reverted', { number: pull.reverted_by.number })}
            <Icon name="external" className="h-3.5 w-3.5" />
          </a>
          <TimeLabel at={parseTime(pull.reverted_by.merged_at)} testId="glance.pull.reverted.at" />
        </p>
      )}
      <Stages pull={pull} />
    </article>
  );
}

const keyOf = (pull: GlancePull): string => `${pull.repo}#${pull.number}`;

/** One row of the overview list: the card of the pull request. */
function CardRow({ item }: RowProps<GlancePull>) {
  return <PullCard pull={item} />;
}

/** The section "Pull requests" (module comment): the first `SHOWN`, and "Show all {n}" to the full list. */
export function GlancePulls({
  org,
  wg,
  task,
  pulls,
  total,
}: {
  readonly org: string;
  readonly wg: string;
  readonly task: string;
  readonly pulls: readonly GlancePull[];
  readonly total: number;
}) {
  const { t } = useI18n();
  const tab = useTabPulls(org, wg, task);
  const count =
    total === 0
      ? t('glance.pulls.count.none')
      : total === 1
        ? t('glance.pulls.count.one')
        : t('glance.pulls.count.other', { count: total });
  const merged = pulls.some((pull) => pull.stages.length > 0);
  const headingId = useId();
  return (
    <section
      className="flex min-w-0 flex-col gap-3"
      aria-labelledby={headingId}
      data-testid="glance.pulls"
      data-total={total}
    >
      <h2 id={headingId} className="flex flex-wrap items-baseline gap-x-2 text-lg font-semibold">
        {t('glance.pulls.heading')}
        <span className="text-sm font-normal text-gray-600" data-testid="glance.pulls.count">
          {count}
        </span>
      </h2>
      {pulls.length === 0 ? (
        <p
          className="rounded-xl border border-dashed border-gray-300 px-4 py-3 text-sm text-gray-600"
          data-testid="glance.pulls.none"
        >
          {t('glance.pulls.none')}
        </p>
      ) : (
        <>
          {/* the calm overview (ADR-796): the first `SHOWN` and "Show all {n}" to the sub-page */}
          <Overview total={total} limit={SHOWN} allTo={glancePullsPath(org, task)} testId="glance.pulls.overview">
            <TabPulls.Provider value={tab}>
              <OverviewList
                items={pulls}
                getKey={keyOf}
                Row={CardRow}
                label={t('glance.pulls.heading')}
                limit={SHOWN}
                testId="glance.pulls.list"
              />
            </TabPulls.Provider>
          </Overview>
          {merged && <p className="text-xs text-gray-600">{t('glance.stage.note')}</p>}
        </>
      )}
    </section>
  );
}
