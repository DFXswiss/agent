// What the platform knows of one pull request from its records (docs/platform/pull-request-records.md, "The page"), on
// the page `/github/:owner/:repo/pull/:number` once per organization that links it, below the links. Each part is
// behind its switch: the records behind `pull_records`, the to-dos behind `task_todos`; with both off nothing is
// rendered and nothing is read, so the page is as before.
//
// In the order of the concept:
// 1. The decision the hub stores, with every blocker - only when the hub's answer carries one of the current head
//    (`decision.on_head`; served only while the hub's switches allow it). A stored `merge` reads "The pull request's
//    own rules pass", never "can merge": the decision does not judge the conditions of a single merge request
//    (ADR-1869 section 3).
// 2. The reviews of the current head: per run the models of its lanes, its complete passes and its counts per class;
//    its summary (the sealed parameters of its `review.verdict`) and its findings on request, merge blockers first,
//    each by its position, class, harm and to-do (a finding has no sealed words). A review the hub carried over from an
//    earlier head names that head and what proved it; a run without a review names why the one of the earlier head
//    lapsed (ADR-2930).
// 3. The tasks that link the pull request, each with its to-do list (`TodoList`), the to-dos this pull request left
//    marked.
// 4. The other records of the head (the newest of each kind; a release record of each type), with who gave it and when;
//    a local CI record with whether every job passed and its jobs per result, a release record with its outcome, base
//    and count of findings, a visual review record with its result, its baselines and the reviewed head.
// 5. The earlier heads, folded: on request the records of the pull request newest first, a page of 50 at a time up to
//    `EARLIER_MAX`, without those of the current head, by their clear facts.
//
// The page reads only the Agent API (`core/records/api.ts`) and shows what the hub's answers hold; a part the answer
// does not carry is not shown, and nothing is said that the answer does not say. The texts are opened in the browser.
// A pull request outside the core repositories, of which the hub keeps no core row, is read while the hub has
// `pull_records_all_repositories` on as well (`readOutside`): the hub's row of it names its head and counts, the
// reviews and other records of that head and the earlier heads read the same; it has no stored decision, but why the hub
// does not merge its head and who can (`HoldView`), while the hub's answer names a hold. Off, such a pull request reads
// "not kept" as before.
// It is calm: while the page is visible it reads the head's records again every `FRESH_MS`; a change (a new record, a
// new head or a new stored decision) does not move the page but shows one line that offers to show it. With only
// `task_todos` on, the section is named for the to-dos of the linked tasks alone.
//
// Bounded as a calm page (C3): at most ten blockers of the decision as a plain list, each in words (`blockerWords`:
// auto-merge's where the code is the same condition, else `records.decision.blocker.<code>`; not the merge requests'
// `merge.reason.<code>`, which name other codes; an unknown code is named), the rest folded on request; at most ten
// tasks, the rest on the
// sub-page of every link of the pull request (`…/all`, the shared full list of `PullDeepLinkScreen`), each task with the
// compact to-do list whose whole list is the task's own sub-page (`TodoList`).
import '../../core/i18n/lazy/pulls';
import '../../core/i18n/lazy/records';
import { useCallback, useEffect, useId, useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import { formatNumber } from '../../core/i18n';
import type { PullRef } from '../../core/pulls/address';
import { type DeepLinkHit, deepLinkPath } from '../../core/pulls/deeplink';
import {
  type PullBranches,
  type PullView,
  readFindings,
  readOutside,
  readPull,
  readRecords,
  type RecordRow,
} from '../../core/records/api';
import {
  blockersFirst,
  blockerWords,
  type Decision,
  type Finding,
  FINDING_CLASSES,
  holdWords,
  type LocalCiFacts,
  type PullHold,
  type PullRecord,
  type ReleaseFacts,
  type VisualFacts,
} from '../../core/records/model';
import { HubError } from '../../core/net/signedFetch';
import { requestErrorCode } from '../../core/requests/client';
import { pullRecordsAllOn, pullRecordsOn, taskTodosOn } from '../../core/work/features';
import { CARD_SECTION, CARD_TITLE } from '../calm/Card';
import { Disclosure } from '../calm/Disclosure';
import { Info, InfoRow } from '../calm/Info';
import { Overview, OVERVIEW_LIMIT } from '../calm/Overview';
import { type Column, ResponsiveTable } from '../calm/ResponsiveTable';
import { StateLabel } from '../calm/StateLabel';
import { TimeLabel } from '../calm/TimeLabel';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import { BUTTON as KIT_BUTTON } from '../screens/members/ActionDialog';
import { useDirectory } from '../screens/tasks/hooks';
import { useAppEnv } from '../shell/context';
import { TodoList } from './TodoList';

const BUTTON = `${KIT_BUTTON} self-start disabled:opacity-50`;
const LINK = 'inline-flex min-h-11 min-w-0 items-center text-blue-800 underline [overflow-wrap:anywhere]';
const SHORT = 12;
/** How often a visible page reads the head's records again to offer what is new (never applied by itself). */
export const FRESH_MS = 30_000;
/** The most records of earlier heads the page holds (four pages); older ones stay at the hub. */
export const EARLIER_MAX = 200;

/** A task that links the pull request in one organization. */
interface LinkedTask {
  readonly task: string;
  readonly wg: string;
  readonly writer: boolean;
}

/** Whether the page is visible (the fresh read runs only then). */
function useVisible(): boolean {
  const [visible, setVisible] = useState(() => document.visibilityState !== 'hidden');
  useEffect(() => {
    const changed = () => setVisible(document.visibilityState !== 'hidden');
    document.addEventListener('visibilitychange', changed);
    return () => document.removeEventListener('visibilitychange', changed);
  }, []);
  return visible;
}

/** The sections of every organization that links the pull request (module comment); `onBranches` gets the branches of
 *  the hub's row once it is read, so another part of the page needs no read of its own. */
export function PullRecords({
  pull,
  hits,
  onBranches,
}: {
  readonly pull: PullRef;
  readonly hits: readonly DeepLinkHit[];
  readonly onBranches?: (branches: PullBranches) => void;
}) {
  const { app } = useAppEnv();
  const records = useStore(pullRecordsOn, app.store);
  const todos = useStore(taskTodosOn, app.store);
  const orgs = useMemo(() => {
    const found = new Map<string, Map<string, LinkedTask>>();
    for (const hit of hits) {
      const tasks = found.get(hit.org) ?? new Map<string, LinkedTask>();
      if (!tasks.has(hit.link.taskId))
        tasks.set(hit.link.taskId, { task: hit.link.taskId, wg: hit.link.wg, writer: hit.writer });
      found.set(hit.org, tasks);
    }
    return [...found.entries()].map(([org, tasks]) => ({ org, tasks: [...tasks.values()] }));
  }, [hits]);
  if (!records && !todos) return null;
  return (
    <>
      {orgs.map(({ org, tasks }) => (
        <OrgRecords
          key={org}
          org={org}
          pull={pull}
          tasks={tasks}
          records={records}
          todos={todos}
          several={orgs.length > 1}
          onBranches={onBranches}
        />
      ))}
    </>
  );
}

type Load =
  | { readonly kind: 'loading' }
  | { readonly kind: 'failed'; readonly code: string }
  | { readonly kind: 'not_kept' }
  | { readonly kind: 'ready'; readonly view: PullView };

/** What tells two reads of the head apart: the head, the records at it and the stored decision (its verdict, its
 *  blockers and when it was assessed) or the hub's hold outside the core repositories, so a new assessment without a
 *  push or a record is offered as well. */
const signature = (view: PullView): string =>
  JSON.stringify([
    view.headSha,
    view.head.map((row) => row.record.id),
    view.carry.map((item) => item.run),
    view.decision === null ? null : [view.decision.verdict, view.decision.blockers, view.decision.assessed_at],
    view.hold === null ? null : [view.hold.reason, view.hold.merged_by],
  ]);

/** The read of the pull request with its head records, and the newer read the page offers without applying it. */
function usePullRead(org: string, pull: PullRef, wgOf: (task: string | null) => string | null, on: boolean) {
  const { app } = useAppEnv();
  const visible = useVisible();
  // a pull request the hub keeps no core row of is read as one outside the core repositories while the hub serves them
  const all = useStore(pullRecordsAllOn, app.store);
  const [load, setLoad] = useState<Load>({ kind: 'loading' });
  const [attempt, setAttempt] = useState(0);
  const [fresh, setFresh] = useState<PullView | null>(null);
  const read = useCallback(() => {
    const notFound = (caught: unknown): boolean => caught instanceof HubError && caught.code === 'not_found';
    const settled = (view: Promise<PullView>): Promise<Load> =>
      view.then(
        (value): Load => ({ kind: 'ready', view: value }),
        (caught: unknown): Load =>
          notFound(caught) ? { kind: 'not_kept' } : { kind: 'failed', code: requestErrorCode(caught) },
      );
    return settled(
      readPull(app.tasks, org, pull, wgOf).catch((caught: unknown) => {
        if (all && notFound(caught)) return readOutside(app.tasks, org, pull, wgOf);
        throw caught;
      }),
    );
  }, [app, org, pull, wgOf, all]);
  useEffect(() => {
    if (!on) return undefined;
    let live = true;
    void read().then((value) => {
      // what the page shows is new: an offer of an older read is gone with it
      if (live) {
        setLoad(value);
        setFresh(null);
      }
    });
    return () => {
      live = false;
    };
  }, [on, read, attempt]);
  const shown = load.kind === 'ready' ? signature(load.view) : null;
  useEffect(() => {
    if (!on || !visible || shown === null) return undefined;
    let live = true;
    let started = 0;
    let answered = 0;
    const timer = window.setInterval(() => {
      started += 1;
      const turn = started;
      void read().then((value) => {
        // a failed read keeps the page as it is, and an answer a later read overtook says nothing any more; only a
        // change is offered, and an offer goes once the hub is back at what the page shows
        if (!live || turn < answered || value.kind !== 'ready') return;
        answered = turn;
        setFresh(signature(value.view) === shown ? null : value.view);
      });
    }, FRESH_MS);
    return () => {
      live = false;
      window.clearInterval(timer);
    };
  }, [on, visible, shown, read]);
  // an offer differs from what the page shows: it is set only then, and dropped whenever the page shows another read
  // (`apply`, `retry`, the read of the first effect) or a later read finds what the page shows; the line that applies
  // it stands only while there is one
  const apply = () => {
    setLoad({ kind: 'ready', view: fresh! });
    setFresh(null);
  };
  const retry = () => {
    setLoad({ kind: 'loading' });
    setFresh(null);
    setAttempt((value) => value + 1);
  };
  return { load, fresh: fresh !== null, apply, retry };
}

function OrgRecords({
  org,
  pull,
  tasks,
  records,
  todos,
  several,
  onBranches,
}: {
  readonly org: string;
  readonly pull: PullRef;
  readonly tasks: readonly LinkedTask[];
  readonly records: boolean;
  readonly todos: boolean;
  readonly several: boolean;
  readonly onBranches: ((branches: PullBranches) => void) | undefined;
}) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const heading = useId();
  const directory = useDirectory(org, true);
  // the workgroup of a record's task: the page's links first, then the browser's task rows as they are at the read
  // (no subscription, so a change of other task rows reads nothing anew); null: unknown here, the record has no text
  const wgOf = useCallback(
    (task: string | null): string | null =>
      task === null
        ? null
        : (tasks.find((item) => item.task === task)?.wg ?? app.store.getState().tasks.tasks[task]?.wg_id ?? null),
    [tasks, app],
  );
  const { load, fresh, apply, retry } = usePullRead(org, pull, wgOf, records);
  const view = load.kind === 'ready' ? load.view : null;
  const branches = view?.branches ?? null;
  useEffect(() => {
    if (branches !== null) onBranches?.(branches);
  }, [branches, onBranches]);
  return (
    <section className={CARD_SECTION} aria-labelledby={heading} data-testid="records.section" data-org={org}>
      <InfoRow
        info={
          <Info topic={t(records ? 'records.title' : 'records.title.todos')} testId="records.info">
            {t(records ? 'records.intro' : 'records.intro.todos')}
          </Info>
        }
      >
        <h2 id={heading} className={`${CARD_TITLE} flex min-w-0 flex-wrap items-baseline gap-x-2`}>
          {t(records ? 'records.title' : 'records.title.todos')}
          {several && (
            <span className="min-w-0 text-xs font-normal tracking-normal text-gray-500" data-testid="records.org">
              {directory.orgName ?? t('pulls.deeplink.org.unnamed')}
            </span>
          )}
        </h2>
      </InfoRow>
      {records && fresh && (
        <p
          role="status"
          className="m-0 flex flex-wrap items-center gap-2 text-sm text-gray-800"
          data-testid="records.fresh"
        >
          {t('records.fresh')}
          <button type="button" className={BUTTON} onClick={apply} data-testid="records.fresh.show">
            {t('records.fresh.show')}
          </button>
        </p>
      )}
      {records && load.kind === 'loading' && (
        <p role="status" className="text-sm text-gray-600" data-testid="records.loading">
          {t('records.loading')}
        </p>
      )}
      {records && load.kind === 'failed' && (
        <div role="alert" className="flex flex-col gap-2" data-testid="records.failed" data-code={load.code}>
          <p className="text-sm text-red-800">{t('records.failed')}</p>
          <button type="button" className={BUTTON} onClick={retry} data-testid="records.retry">
            {t('records.retry')}
          </button>
        </div>
      )}
      {records && load.kind === 'not_kept' && (
        <p className="m-0 text-sm text-gray-700" data-testid="records.not_kept">
          {t('records.not_kept')}
        </p>
      )}
      {view !== null && view.decision !== null && <DecisionView decision={view.decision} />}
      {view !== null && view.hold !== null && <HoldView hold={view.hold} />}
      {view !== null && view.served && <HeadReviews org={org} view={view} />}
      {view !== null && !view.served && (
        <p className="m-0 text-sm text-gray-700" data-testid="records.unserved">
          {t('records.unserved')}
        </p>
      )}
      {todos && <Tasks org={org} tasks={tasks} pull={pull} headSha={view?.headSha ?? null} />}
      {view !== null && view.served && <OtherRecords org={org} rows={view.head} />}
      {view !== null && view.served && <EarlierHeads org={org} pull={pull} headSha={view.headSha} />}
    </section>
  );
}

/** Blockers of the decision, one line each in words (a code may stand more than once in the stored order). The words
 *  are parts of a sentence, as auto-merge says them after its state, so a line begins with a capital by style. */
function Blockers({ codes, testId }: { readonly codes: readonly string[]; readonly testId: string }) {
  const { t } = useI18n();
  return (
    <ul
      aria-label={t('records.decision.blockers')}
      className="m-0 flex min-w-0 flex-col gap-2 text-sm text-gray-900"
      data-calm-list=""
      data-testid={testId}
    >
      {codes.map((code, place) => (
        <li
          key={`${place} ${code}`}
          className="min-w-0 [overflow-wrap:anywhere] first-letter:uppercase"
          data-calm-item=""
          data-testid="records.decision.blocker"
          data-reason={code}
        >
          {t(blockerWords(code), { code })}
        </li>
      ))}
    </ul>
  );
}

/** Why the hub does not merge a pull request outside the core repositories, and who can. */
function HoldView({ hold }: { readonly hold: PullHold }) {
  const { t } = useI18n();
  return (
    <div
      className="flex min-w-0 flex-col gap-2"
      data-testid="records.hold"
      data-reason={hold.reason}
      data-merged-by={hold.merged_by}
    >
      <h3 className="m-0 text-sm font-semibold text-gray-900">{t('records.hold.title')}</h3>
      <StateLabel
        label={t(`records.hold.${hold.merged_by}`)}
        tone="neutral"
        wrap
        code={hold.merged_by}
        testId="records.hold.merged_by"
      />
      <p
        className="m-0 min-w-0 text-sm text-gray-900 [overflow-wrap:anywhere] first-letter:uppercase"
        data-testid="records.hold.reason"
      >
        {t(holdWords(hold.reason), { code: hold.reason })}
      </p>
      <p className="m-0 flex min-w-0 flex-wrap items-baseline gap-x-2 text-sm text-gray-700">
        <span>{t('records.decision.assessed')}</span>
        <TimeLabel at={Date.parse(hold.at)} testId="records.hold.at" />
      </p>
    </div>
  );
}

/** The stored decision (module comment, point 1). */
function DecisionView({ decision }: { readonly decision: Decision }) {
  const { t, locale } = useI18n();
  const first = decision.blockers.slice(0, OVERVIEW_LIMIT);
  const rest = decision.blockers.slice(first.length);
  return (
    <div className="flex min-w-0 flex-col gap-2" data-testid="records.decision" data-verdict={decision.verdict}>
      <InfoRow
        info={
          <Info topic={t('records.decision.title')} testId="records.decision.info">
            {t('records.decision.info.text')}
          </Info>
        }
      >
        <h3 className="m-0 text-sm font-semibold text-gray-900">{t('records.decision.title')}</h3>
      </InfoRow>
      <StateLabel
        label={t(`records.decision.${decision.verdict}`)}
        tone={decision.verdict === 'merge' ? 'good' : decision.verdict === 'blocked' ? 'bad' : 'neutral'}
        wrap
        code={decision.verdict}
        testId="records.decision.verdict"
      />
      <p className="m-0 flex min-w-0 flex-wrap items-baseline gap-x-2 text-sm text-gray-700">
        <span>{t('records.decision.assessed')}</span>
        <TimeLabel at={Date.parse(decision.assessed_at)} testId="records.decision.assessed" />
      </p>
      {first.length > 0 && (
        <>
          <h4 className="m-0 text-sm font-medium text-gray-900">{t('records.decision.blockers')}</h4>
          <Blockers codes={first} testId="records.decision.blockers" />
        </>
      )}
      {rest.length > 0 && (
        <Disclosure
          summary={t('records.decision.blockers.rest', { count: formatNumber(rest.length, locale) })}
          testId="records.decision.blockers.rest"
        >
          <Blockers codes={rest} testId="records.decision.blockers.more" />
        </Disclosure>
      )}
    </div>
  );
}

/** The reviews of the current head (module comment, point 2). */
function HeadReviews({ org, view }: { readonly org: string; readonly view: PullView }) {
  const { t, locale } = useI18n();
  const reviews = view.head.filter((row) => row.record.kind === 'review');
  const first = reviews.find((row) => row.record.review?.run === 1) ?? null;
  const second = reviews.find((row) => row.record.review?.run === 2) ?? null;
  return (
    <div
      className="flex min-w-0 flex-col gap-3"
      data-testid="records.reviews"
      data-head={view.headSha}
      data-outside={view.outside ? 'true' : undefined}
    >
      <h3 className="m-0 text-sm font-semibold text-gray-900">
        {t('records.reviews.title', { head: view.headSha.slice(0, SHORT) })}
      </h3>
      {view.counts !== null && (
        <p
          className="m-0 text-sm text-gray-700"
          data-testid="records.counts"
          data-blockers={view.counts.open_blockers}
          data-todos={view.counts.todos_left}
        >
          {t('records.counts', {
            blockers: formatNumber(view.counts.open_blockers, locale),
            todos: formatNumber(view.counts.todos_left, locale),
          })}
        </p>
      )}
      {first === null && second === null && (
        <p className="m-0 text-sm text-gray-700" data-testid="records.reviews.none">
          {t('records.reviews.none')}
        </p>
      )}
      {first !== null ? <Review org={org} row={first} /> : <Lapsed run={1} view={view} />}
      {second !== null ? <Review org={org} row={second} /> : <Lapsed run={2} view={view} />}
    </div>
  );
}

/** Why the review of an earlier head lapsed, for a run without a review of the current one (module comment, point 2). */
function Lapsed({ run, view }: { readonly run: 1 | 2; readonly view: PullView }) {
  const { t } = useI18n();
  const found = view.carry.find((item) => item.run === run);
  if (!found?.reason) return null;
  return (
    <p
      className="m-0 text-sm text-gray-700"
      data-testid="records.review.lapsed"
      data-run={run}
      data-reason={found.reason}
    >
      {t('records.review.lapsed', {
        run: String(run),
        head: found.reviewed_head.slice(0, SHORT),
        reason: t(`records.review.lapsed.${found.reason}`),
      })}
    </p>
  );
}

/** One review record: its facts, its summary and its findings on request. */
function Review({ org, row }: { readonly org: string; readonly row: RecordRow }) {
  const { t, locale } = useI18n();
  const review = row.record.review!;
  const total = FINDING_CLASSES.reduce((sum, name) => sum + review.counts[name], 0);
  return (
    <div
      // the tree of merge conditions brings the reader here
      tabIndex={-1}
      className="flex min-w-0 flex-col gap-1 border-t border-gray-200 pt-3"
      data-testid="records.review"
      data-run={review.run}
      data-record={row.record.id}
    >
      <p className="m-0 flex min-w-0 flex-wrap items-baseline gap-x-3 gap-y-1 text-sm">
        <span className="font-semibold text-gray-900">{t('records.review.run', { run: String(review.run) })}</span>
        <TimeLabel at={Date.parse(row.record.at)} testId="records.review.at" />
      </p>
      {review.carried && (
        <p
          className="m-0 text-sm text-gray-700"
          data-testid="records.review.carried"
          data-head={review.carried.head_sha}
          data-proof={review.carried.proof}
        >
          {t(`records.review.carried.${review.carried.proof}`, { head: review.carried.head_sha.slice(0, SHORT) })}
        </p>
      )}
      <p className="m-0 font-mono text-xs text-gray-700 [overflow-wrap:anywhere]" data-testid="records.review.models">
        {t('records.review.models', { models: review.models.join(', ') })}
      </p>
      <p className="m-0 text-sm text-gray-700" data-testid="records.review.passes" data-passes={review.passes}>
        {t(review.passes === 1 ? 'records.review.passes.one' : 'records.review.passes', {
          count: formatNumber(review.passes, locale),
        })}
      </p>
      <p
        className="m-0 text-sm text-gray-700"
        data-testid="records.review.counts"
        data-merge-blocker={review.counts.merge_blocker}
        data-task-todo={review.counts.task_todo}
        data-hint={review.counts.hint}
      >
        {t('records.review.counts', {
          blockers: formatNumber(review.counts.merge_blocker, locale),
          todos: formatNumber(review.counts.task_todo, locale),
          hints: formatNumber(review.counts.hint, locale),
        })}
      </p>
      {row.text === null ? (
        <p className="m-0 text-xs text-gray-500" data-testid="records.review.sealed">
          {t('records.text.sealed')}
        </p>
      ) : (
        <Disclosure summary={t('records.review.summary')} testId="records.review.summary">
          <p
            className="m-0 whitespace-pre-wrap text-sm [overflow-wrap:anywhere]"
            data-testid="records.review.summary.text"
          >
            {row.text.summary}
          </p>
        </Disclosure>
      )}
      {total > 0 && (
        <Disclosure summary={t('records.findings', { count: formatNumber(total, locale) })} testId="records.findings">
          <Findings org={org} record={row.record.id} />
        </Disclosure>
      )}
    </div>
  );
}

/** A finding by its clear facts: the sealed parameters of a review hold no words of a finding (`sealed.ts`). */
interface FindingItem {
  readonly finding: Finding;
}

const findingKey = (item: FindingItem): string => String(item.finding.position);
const findingAttributes = (item: FindingItem) => ({
  'data-testid': 'records.finding',
  'data-class': item.finding.class,
  'data-position': String(item.finding.position),
});

function useFindingColumns(): readonly Column<FindingItem>[] {
  const { t } = useI18n();
  return [
    {
      id: 'class',
      header: t('records.finding.col.class'),
      kind: 'status',
      cell: ({ finding }) => (
        <span className="flex min-w-0 flex-col gap-1">
          <StateLabel
            label={t(`records.class.${finding.class}`)}
            tone={finding.class === 'merge_blocker' ? 'bad' : finding.class === 'task_todo' ? 'warn' : 'neutral'}
            wrap
            testId="records.finding.class"
          />
          {finding.harm !== null && (
            <span className="text-xs text-gray-700" data-testid="records.finding.harm" data-harm={finding.harm}>
              {t(`records.harm.${finding.harm}`)}
            </span>
          )}
        </span>
      ),
    },
    {
      id: 'words',
      header: t('records.finding.col.words'),
      kind: 'title',
      cell: ({ finding }) => (
        <span data-testid="records.finding.position">
          {t('records.finding.position', { position: String(finding.position) })}
        </span>
      ),
    },
    {
      id: 'todo',
      header: t('records.finding.col.todo'),
      kind: 'extra',
      cell: ({ finding }) =>
        finding.todo_id === null ? null : <span data-testid="records.finding.todo">{t('records.finding.todo')}</span>,
    },
  ];
}

/** The findings of one record, read when they are asked for (module comment, point 2). */
function Findings({ org, record }: { readonly org: string; readonly record: string }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const columns = useFindingColumns();
  const [attempt, setAttempt] = useState(0);
  const [load, setLoad] = useState<
    | { readonly kind: 'loading' }
    | { readonly kind: 'failed'; readonly code: string }
    | { readonly kind: 'ready'; readonly items: readonly FindingItem[] }
  >({ kind: 'loading' });
  useEffect(() => {
    let live = true;
    readFindings(app.tasks, org, record).then(
      (found) => live && setLoad({ kind: 'ready', items: blockersFirst(found).map((finding) => ({ finding })) }),
      (caught: unknown) => live && setLoad({ kind: 'failed', code: requestErrorCode(caught) }),
    );
    return () => {
      live = false;
    };
  }, [app, org, record, attempt]);
  if (load.kind === 'loading')
    return (
      <p role="status" className="text-sm text-gray-600" data-testid="records.findings.loading">
        {t('records.loading')}
      </p>
    );
  if (load.kind === 'failed')
    return (
      <div role="alert" className="flex flex-col gap-2" data-testid="records.findings.failed" data-code={load.code}>
        <p className="text-sm text-red-800">{t('records.failed')}</p>
        <button
          type="button"
          className={BUTTON}
          onClick={() => {
            setLoad({ kind: 'loading' });
            setAttempt((value) => value + 1);
          }}
          data-testid="records.findings.retry"
        >
          {t('records.retry')}
        </button>
      </div>
    );
  return (
    <div className="-mx-4 border-y border-gray-200">
      <ResponsiveTable<FindingItem>
        label={t('records.findings.label')}
        columns={columns}
        rows={load.items}
        limit={load.items.length}
        getKey={findingKey}
        rowAttributes={findingAttributes}
        testId="records.findings.list"
        empty={t('records.findings.none')}
      />
    </div>
  );
}

/** The tasks that link the pull request in this organization, each with its to-do list (module comment, point 3). */
function Tasks({
  org,
  tasks,
  pull,
  headSha,
}: {
  readonly org: string;
  readonly tasks: readonly LinkedTask[];
  readonly pull: PullRef;
  readonly headSha: string | null;
}) {
  const { t, locale } = useI18n();
  const page = useMemo(() => ({ ref: pull, headSha }), [pull, headSha]);
  const rest = tasks.length - Math.min(tasks.length, OVERVIEW_LIMIT);
  return (
    <div className="flex min-w-0 flex-col gap-3" data-testid="records.tasks">
      <h3 className="m-0 text-sm font-semibold text-gray-900">{t('records.tasks.title')}</h3>
      {/* at most ten tasks (calm pages C3); the others are rows of the shared full list of every link of the pull
          request, each with the way to its task and the task's own to-do list */}
      <Overview
        {...(rest > 0 && {
          remainder: {
            label: t('records.tasks.rest', { count: formatNumber(rest, locale) }),
            to: `${deepLinkPath(pull)}/all`,
          },
        })}
        testId="records.tasks.overview"
      >
        {tasks.slice(0, OVERVIEW_LIMIT).map((item) => (
          <div
            key={item.task}
            className="flex min-w-0 flex-col gap-2 border-t border-gray-200 pt-3"
            data-testid="records.task"
            data-task={item.task}
          >
            <TaskName org={org} task={item.task} />
            <TodoList org={org} wg={item.wg} task={item.task} writer={item.writer} pull={page} />
          </div>
        ))}
      </Overview>
    </div>
  );
}

/** The way to a task's page, by its number where the browser knows it. */
function TaskName({ org, task }: { readonly org: string; readonly task: string }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const number = useStore((state) => state.tasks.tasks[task]?.number ?? null, app.store);
  return (
    <Link
      className={`${LINK} self-start text-sm`}
      to={`/o/${encodeURIComponent(org)}/t/${encodeURIComponent(task)}`}
      data-testid="records.task.link"
    >
      {number === null ? t('records.task.unnumbered') : t('records.task.number', { number: String(number) })}
    </Link>
  );
}

/** A record of a table with what its row needs. */
interface RecordItem {
  readonly org: string;
  readonly row: RecordRow;
}

const recordKey = (item: RecordItem): string => item.row.record.id;
const recordAttributes = (item: RecordItem) => ({
  'data-testid': 'records.record',
  'data-kind': item.row.record.kind,
  'data-head': item.row.record.head_sha,
});

/** The words of a record's kind (a review with its run, a release record by its type). */
function useKindLabel(): (row: RecordRow) => string {
  const { t } = useI18n();
  return (row) => {
    const { review, release } = row.record;
    if (review !== null) return t('records.review.run', { run: String(review.run) });
    return release ? t(`records.release.${release.type}`) : t(`records.kind.${row.record.kind}`);
  };
}

function useRecordColumns(withHead: boolean): readonly Column<RecordItem>[] {
  const { t, locale } = useI18n();
  const kind = useKindLabel();
  const columns: Column<RecordItem>[] = [
    {
      id: 'kind',
      header: t('records.record.col.kind'),
      kind: 'title',
      cell: ({ row }) => <span data-testid="records.record.kind">{kind(row)}</span>,
    },
  ];
  if (withHead)
    columns.push({
      id: 'head',
      header: t('records.record.col.head'),
      kind: 'extra',
      cell: ({ row }) => (
        <code className="font-mono text-xs" data-testid="records.record.head">
          {row.record.head_sha.slice(0, SHORT)}
        </code>
      ),
    });
  columns.push(
    {
      id: 'facts',
      header: t('records.record.col.facts'),
      cell: ({ row }) =>
        row.record.review === null ? (
          <OtherFacts record={row.record} />
        ) : (
          <span data-testid="records.record.counts">
            {t('records.review.counts', {
              blockers: formatNumber(row.record.review.counts.merge_blocker, locale),
              todos: formatNumber(row.record.review.counts.task_todo, locale),
              hints: formatNumber(row.record.review.counts.hint, locale),
            })}
          </span>
        ),
    },
    {
      id: 'at',
      header: t('records.record.col.at'),
      kind: 'time',
      cell: ({ row }) => <TimeLabel at={Date.parse(row.record.at)} testId="records.record.at" />,
    },
  );
  return columns;
}

/** The facts of a record of another kind than a review: those of a local CI or release record, else who gave it. */
function OtherFacts({ record }: { readonly record: PullRecord }) {
  const { t } = useI18n();
  if (record.local_ci) return <LocalCiCounts facts={record.local_ci} />;
  if (record.release) return <ReleaseCounts facts={record.release} />;
  if (record.visual) return <VisualCounts facts={record.visual} />;
  return (
    <span className="text-gray-600">
      {t(record.session_id === null ? 'records.record.by.hub' : 'records.record.by.session')}
      {record.codes ? (
        <span data-testid="records.record.codes">
          {' · '}
          {record.codes
            .map((code) => t(`records.code.${code}`, { login: record.login ?? t('records.code.nobody') }))
            .join(' · ')}
        </span>
      ) : null}
    </span>
  );
}

/** The facts of a visual review record: its result, the baselines it reviewed and the reviewed head whose reviews it
 *  carries (module comment, point 4). */
function VisualCounts({ facts }: { readonly facts: VisualFacts }) {
  const { t, locale } = useI18n();
  return (
    <span
      data-testid="records.record.visual"
      data-result={facts.result}
      data-defects={facts.defects}
      data-files={facts.files}
    >
      {t(`records.visual.${facts.result}`, {
        files: t(facts.files === 1 ? 'records.visual.files.one' : 'records.visual.files', {
          count: formatNumber(facts.files, locale),
        }),
        defects: t(facts.defects === 1 ? 'records.visual.defects.one' : 'records.visual.defects', {
          count: formatNumber(facts.defects, locale),
        }),
        base: facts.base_sha.slice(0, SHORT),
      })}
    </span>
  );
}

/** The facts of a release record: its outcome, base and count of findings (module comment, point 4). */
function ReleaseCounts({ facts }: { readonly facts: ReleaseFacts }) {
  const { t, locale } = useI18n();
  return (
    <span
      data-testid="records.record.release"
      data-type={facts.type}
      data-outcome={facts.outcome}
      data-findings={facts.findings}
    >
      {t(facts.findings === 1 ? 'records.release.facts.one' : 'records.release.facts', {
        outcome: t(`records.release.outcome.${facts.outcome}`),
        base: facts.base,
        count: formatNumber(facts.findings, locale),
      })}
    </span>
  );
}

/** The facts of a local CI record: whether every job passed and its jobs per result (module comment, point 4). */
function LocalCiCounts({ facts }: { readonly facts: LocalCiFacts }) {
  const { t, locale } = useI18n();
  const failed = facts.counts.fail + facts.counts.error + facts.counts.timeout;
  return (
    <span data-testid="records.record.local_ci" data-passed={String(facts.passed)}>
      {t(facts.passed ? 'records.local_ci.passed' : 'records.local_ci.failed', {
        jobs: formatNumber(facts.jobs.length, locale),
        pass: formatNumber(facts.counts.pass, locale),
        failed: formatNumber(failed, locale),
        skipped: formatNumber(facts.counts.not_applicable, locale),
      })}
    </span>
  );
}

/** The other records of the head (module comment, point 4). */
function OtherRecords({ org, rows }: { readonly org: string; readonly rows: readonly RecordRow[] }) {
  const { t } = useI18n();
  const columns = useRecordColumns(false);
  const items = rows.filter((row) => row.record.kind !== 'review').map((row) => ({ org, row }));
  return (
    <div className="flex min-w-0 flex-col gap-2" data-testid="records.others">
      <h3 className="m-0 text-sm font-semibold text-gray-900">{t('records.others.title')}</h3>
      {items.length === 0 ? (
        <p className="m-0 text-sm text-gray-700" data-testid="records.others.none">
          {t('records.others.none')}
        </p>
      ) : (
        <div className="-mx-4 border-y border-gray-200">
          <ResponsiveTable<RecordItem>
            label={t('records.others.title')}
            columns={columns}
            rows={items}
            getKey={recordKey}
            rowAttributes={recordAttributes}
            testId="records.others.list"
          />
        </div>
      )}
    </div>
  );
}

/** The earlier heads, folded (module comment, point 5). */
function EarlierHeads({
  org,
  pull,
  headSha,
}: {
  readonly org: string;
  readonly pull: PullRef;
  readonly headSha: string;
}) {
  const { t } = useI18n();
  return (
    <Disclosure summary={t('records.earlier.title')} testId="records.earlier">
      <EarlierPages org={org} pull={pull} headSha={headSha} />
    </Disclosure>
  );
}

function EarlierPages({
  org,
  pull,
  headSha,
}: {
  readonly org: string;
  readonly pull: PullRef;
  readonly headSha: string;
}) {
  const { app } = useAppEnv();
  const { t, locale } = useI18n();
  const columns = useRecordColumns(true);
  const [rows, setRows] = useState<readonly RecordRow[]>([]);
  const [next, setNext] = useState<string | null>(null);
  const [state, setState] = useState<{ readonly busy: boolean; readonly code: string | null; readonly read: boolean }>({
    busy: true,
    code: null,
    read: false,
  });
  const page = useCallback(
    async (cursor: string | null, before: readonly RecordRow[]) => {
      setState((value) => ({ ...value, busy: true, code: null }));
      try {
        const found = await readRecords(app.tasks, org, pull, cursor);
        setRows([...before, ...found.rows]);
        setNext(found.nextCursor);
        setState({ busy: false, code: null, read: true });
      } catch (caught) {
        setState((value) => ({ ...value, busy: false, code: requestErrorCode(caught) }));
      }
    },
    [app, org, pull],
  );
  // the page holds at most `EARLIER_MAX` records; older ones stay at the hub
  const full = rows.length >= EARLIER_MAX;
  // the first page when the fold is opened (its content is built only while open); further pages only on request
  useEffect(() => {
    void page(null, []);
  }, [page]);
  const items = rows.filter((row) => row.record.head_sha !== headSha).map((row) => ({ org, row }));
  return (
    <div className="flex min-w-0 flex-col gap-2" data-testid="records.earlier.pages">
      {state.read && items.length === 0 && (
        <p className="m-0 text-sm text-gray-700" data-testid="records.earlier.none">
          {t(next === null ? 'records.earlier.none' : 'records.earlier.none_yet')}
        </p>
      )}
      {items.length > 0 && (
        <div className="-mx-4 border-y border-gray-200">
          <ResponsiveTable<RecordItem>
            label={t('records.earlier.title')}
            columns={columns}
            rows={items}
            limit={items.length}
            getKey={recordKey}
            rowAttributes={recordAttributes}
            testId="records.earlier.list"
          />
        </div>
      )}
      {state.busy && (
        <p role="status" className="text-sm text-gray-600" data-testid="records.earlier.loading">
          {t('records.loading')}
        </p>
      )}
      {state.code !== null && (
        <p role="alert" className="text-sm text-red-800" data-testid="records.earlier.failed" data-code={state.code}>
          {t('records.failed')}
        </p>
      )}
      {!state.busy && full && next !== null && (
        <p className="m-0 text-sm text-gray-700" data-testid="records.earlier.limit">
          {t('records.earlier.limit', { count: formatNumber(EARLIER_MAX, locale) })}
        </p>
      )}
      {!state.busy && ((next !== null && !full) || (state.code !== null && !state.read)) && (
        <button
          type="button"
          className={BUTTON}
          onClick={() => void page(state.read ? next : null, rows)}
          data-testid="records.earlier.more"
        >
          {t(state.read ? 'records.load_more' : 'records.retry')}
        </button>
      )}
    </div>
  );
}
