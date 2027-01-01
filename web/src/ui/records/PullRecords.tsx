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
//    its summary (the sealed parameters of its `review.verdict`) and its first ten findings on request, merge blockers
//    first, each by its position, class, harm and to-do (a finding has no sealed words); "Show all" with the hub's
//    number leads to the page of all of them (`RecordLists.tsx`). A review the hub carried over from an
//    earlier head names that head and what proved it; a run without a review names why the one of the earlier head
//    lapsed (ADR-2930).
// 3. The tasks that link the pull request, each with its to-do list (`TodoList`), the to-dos this pull request left
//    marked.
// 4. The other records of the head (the newest of each kind; a release record of each type), with who gave it and when;
//    a local CI record with whether every job passed and its jobs per result, a release record with its outcome, base
//    and count of findings, a visual review record with its result, its baselines and the reviewed head.
// 5. The earlier heads, folded: on request their ten newest records by their clear facts, and "Show all" with the hub's
//    number to the page of all of them (`RecordLists.tsx`).
//
// The page reads only the Agent API (`core/records/api.ts`) and shows what the hub's answers hold; a part the answer
// does not carry is not shown, and nothing is said that the answer does not say. The texts are opened in the browser.
// A pull request outside the core repositories, of which the hub keeps no core row, is read while the hub has
// `pull_records_all_repositories` on as well (`readOutside`): the hub's row of it names its head and counts, the
// reviews and other records of that head and the earlier heads read the same; it has no stored decision, but why the hub
// does not merge its head and who can (`HoldView`), while the hub's answer names a hold. Off, such a pull request reads
// "not kept" as before.
// It is calm: while the page is visible it reads the head's records again every `FRESH_MS`; a change (a new record, a
// new head or a new stored decision) does not move the page but shows one line that offers to show it. Only the hub's
// hold of the head outside the core repositories follows by itself, with the live frame `pulls`. With only
// `task_todos` on, the section is named for the to-dos of the linked tasks alone.
//
// Bounded as a calm page (C3): at most ten blockers of the decision as a plain list, each in words (`blockerWords`:
// auto-merge's where the code is the same condition, else `records.decision.blocker.<code>`; not the merge requests'
// `merge.reason.<code>`, which name other codes; an unknown code is named), and "Show all" to the page of all of them
// (`RecordLists.tsx`); at most ten tasks, the rest on the sub-page of every link of the pull request (`…/all`, the
// shared full list of `PullDeepLinkScreen`), each task with the compact to-do list whose whole list is the task's own
// sub-page (`TodoList`).
import '../../core/i18n/lazy/pulls';
import '../../core/i18n/lazy/records';
import { type ReactNode, useCallback, useEffect, useId, useMemo, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { formatNumber } from '../../core/i18n';
import type { PullRef } from '../../core/pulls/address';
import {
  BLOCKERS_LIST,
  type DeepLinkHit,
  deepLinkPath,
  FINDINGS_LIST,
  LIST_KEY,
  RECORDS_LIST,
} from '../../core/pulls/deeplink';
import {
  type PullBranches,
  type PullView,
  readFirstFindings,
  readOutside,
  readPull,
  readRecords,
  type RecordRow,
} from '../../core/records/api';
import {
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
import { COUNTED_MAX } from '../../core/org/pages';
import { requestErrorCode } from '../../core/requests/client';
import { pullRecordsAllOn, pullRecordsOn, taskTodosOn } from '../../core/work/features';
import { CARD_SECTION, CARD_TITLE } from '../calm/Card';
import { Disclosure } from '../calm/Disclosure';
import { Info, InfoRow } from '../calm/Info';
import { Overview, OVERVIEW_LIMIT } from '../calm/Overview';
import { type Column, ResponsiveTable } from '../calm/ResponsiveTable';
import { StateLabel } from '../calm/StateLabel';
import { TimeLabel } from '../calm/TimeLabel';
import { usePullChanges } from '../hooks/usePullChanges';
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
/** How long after a failed read of a change the page reads it again, one entry per try; then `FRESH_MS` finds it. */
export const RETRY_MS: readonly number[] = [300, 1_000, 3_000];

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
 *  blockers and when it was assessed), so a new assessment without a push or a record is offered as well. The hub's hold
 *  outside the core repositories is no offer: the page shows it at once (`holding`). */
const signature = (view: PullView): string =>
  JSON.stringify([
    view.headSha,
    view.head.map((row) => row.record.id),
    view.carry.map((item) => item.run),
    view.decision === null
      ? null
      : [view.decision.verdict, view.decision.blockers, view.decision.blockers_total, view.decision.assessed_at],
  ]);

/** What the page shows with the hold of a newer read of the same head: why the hub does not merge it is a state, no
 *  record, so a new or ended hold is shown without a click. */
const holding = (load: Load, view: PullView): Load =>
  load.kind === 'ready' && load.view.headSha === view.headSha
    ? { kind: 'ready', view: { ...load.view, hold: view.hold } }
    : load;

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
      readPull(app.tasks, org, pull, wgOf, OVERVIEW_LIMIT).catch((caught: unknown) => {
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
  const active = on && visible && shown !== null;
  // the reads since the page shows what it shows: another one, or a hidden page, drops their answers
  const turns = useRef({ started: 0, answered: 0 });
  const changed = `${usePullChanges(org)} ${useStore((state) => state.connection.round, app.store)}`;
  // the change the page shows an answer for: one whose read failed or was dropped is still open
  const followed = useRef(changed);
  const again = useCallback(
    (change?: string) => {
      const reads = turns.current;
      const ask = (failed: number): void => {
        reads.started += 1;
        const turn = reads.started;
        void read().then((value) => {
          // an answer a later read overtook says nothing any more
          if (reads !== turns.current || turn < reads.answered) return;
          if (value.kind !== 'ready') {
            // a failed read keeps the page as it is; the one of a change is tried again a few times, since no frame
            // and no reconnect may follow, unless the page shows another read by then
            const wait = change === undefined ? undefined : RETRY_MS[failed];
            if (wait === undefined) return;
            window.setTimeout(() => {
              if (reads === turns.current && turn >= reads.answered) ask(failed + 1);
            }, wait);
            return;
          }
          reads.answered = turn;
          if (change !== undefined) followed.current = change;
          setLoad((now) => holding(now, value.view));
          // only a change is offered, and an offer goes once the hub is back at what the page shows
          setFresh(signature(value.view) === shown ? null : value.view);
        });
      };
      ask(0);
    },
    [read, shown],
  );
  useEffect(() => {
    if (!active) return undefined;
    const timer = window.setInterval(() => again(), FRESH_MS);
    return () => {
      turns.current = { started: 0, answered: 0 };
      window.clearInterval(timer);
    };
  }, [active, again]);
  // outside the core repositories the page reads again as soon as the hub says that a pull request changed, and after a
  // reconnect, whose lost frames are not replayed (KONZEPT E-105); what came while it was hidden or still loading, once
  // it is shown
  const outside = load.kind === 'ready' && load.view.outside;
  useEffect(() => {
    if (!active || !outside || changed === followed.current) return;
    again(changed);
  }, [active, outside, changed, again]);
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
      {view !== null && view.decision !== null && <DecisionView org={org} pull={pull} decision={view.decision} />}
      {view !== null && view.hold !== null && <HoldView hold={view.hold} />}
      {view !== null && view.served && <HeadReviews org={org} pull={pull} view={view} />}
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

/** The first blockers of the decision, one line each in words (a code may stand more than once in the stored order),
 *  and the way to all of them. The words are parts of a sentence, as auto-merge says them after its state, so a line
 *  begins with a capital by style. */
function Blockers({
  org,
  pull,
  codes,
  total,
}: {
  readonly org: string;
  readonly pull: PullRef;
  readonly codes: readonly string[];
  /** The hub's number of them. */
  readonly total: number;
}) {
  const { t } = useI18n();
  return (
    <Overview
      total={total}
      allTo={`${deepLinkPath(pull)}/all`}
      filters={{ [LIST_KEY]: BLOCKERS_LIST, org }}
      testId="records.decision.blockers.overview"
    >
      <ul
        aria-label={t('records.decision.blockers')}
        className="m-0 flex min-w-0 flex-col gap-2 text-sm text-gray-900"
        data-calm-list=""
        data-testid="records.decision.blockers"
      >
        {codes.slice(0, OVERVIEW_LIMIT).map((code, place) => (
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
    </Overview>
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
function DecisionView({
  org,
  pull,
  decision,
}: {
  readonly org: string;
  readonly pull: PullRef;
  readonly decision: Decision;
}) {
  const { t } = useI18n();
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
      {decision.blockers.length > 0 && (
        <>
          <h4 className="m-0 text-sm font-medium text-gray-900">{t('records.decision.blockers')}</h4>
          <Blockers
            org={org}
            pull={pull}
            codes={decision.blockers}
            total={decision.blockers_total ?? decision.blockers.length}
          />
        </>
      )}
    </div>
  );
}

/** The reviews of the current head (module comment, point 2). */
function HeadReviews({ org, pull, view }: { readonly org: string; readonly pull: PullRef; readonly view: PullView }) {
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
      {first !== null ? <Review org={org} pull={pull} row={first} /> : <Lapsed run={1} view={view} />}
      {second !== null ? <Review org={org} pull={pull} row={second} /> : <Lapsed run={2} view={view} />}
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
function Review({ org, pull, row }: { readonly org: string; readonly pull: PullRef; readonly row: RecordRow }) {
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
          <Findings org={org} pull={pull} record={row.record.id} />
        </Disclosure>
      )}
    </div>
  );
}

/** An answer that is read when its part is opened, again on request after a failure. */
type Answer<T> =
  | { readonly kind: 'loading' }
  | { readonly kind: 'failed'; readonly code: string }
  | { readonly kind: 'ready'; readonly found: T };

/** Reads `ask` (one function per thing that is read) once its part is shown. */
function useAnswer<T>(ask: () => Promise<T>) {
  const [answer, setAnswer] = useState<Answer<T>>({ kind: 'loading' });
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    let live = true;
    ask().then(
      (found) => live && setAnswer({ kind: 'ready', found }),
      (caught: unknown) => live && setAnswer({ kind: 'failed', code: requestErrorCode(caught) }),
    );
    return () => {
      live = false;
    };
  }, [ask, attempt]);
  const again = () => {
    setAnswer({ kind: 'loading' });
    setAttempt((value) => value + 1);
  };
  return { answer, again };
}

/** What a part shows of its answer: that it is read, that it failed with "Read again", or `children` of what was found. */
function Answered<T>({
  read: { answer, again },
  testId,
  children,
}: {
  readonly read: ReturnType<typeof useAnswer<T>>;
  readonly testId: string;
  readonly children: (found: T) => ReactNode;
}) {
  const { t } = useI18n();
  if (answer.kind === 'loading')
    return (
      <p role="status" className="text-sm text-gray-600" data-testid={`${testId}.loading`}>
        {t('records.loading')}
      </p>
    );
  if (answer.kind === 'failed')
    return (
      <div role="alert" className="flex flex-col gap-2" data-testid={`${testId}.failed`} data-code={answer.code}>
        <p className="text-sm text-red-800">{t('records.failed')}</p>
        <button type="button" className={BUTTON} onClick={again} data-testid={`${testId}.retry`}>
          {t('records.retry')}
        </button>
      </div>
    );
  return children(answer.found);
}

/** A finding by its clear facts: the sealed parameters of a review hold no words of a finding (`sealed.ts`). */
export interface FindingItem {
  readonly finding: Finding;
}

export const findingKey = (item: FindingItem): string => String(item.finding.position);
export const findingAttributes = (item: FindingItem) => ({
  'data-testid': 'records.finding',
  'data-class': item.finding.class,
  'data-position': String(item.finding.position),
});

export function useFindingColumns(): readonly Column<FindingItem>[] {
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

/** The first findings of one record, read when they are asked for (module comment, point 2). */
function Findings({ org, pull, record }: { readonly org: string; readonly pull: PullRef; readonly record: string }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const columns = useFindingColumns();
  const read = useAnswer(
    useCallback(() => readFirstFindings(app.tasks, org, record, OVERVIEW_LIMIT), [app, org, record]),
  );
  return (
    <Answered read={read} testId="records.findings">
      {({ findings, total }) => (
        <Overview
          total={total}
          allTo={`${deepLinkPath(pull)}/all`}
          filters={{ [LIST_KEY]: FINDINGS_LIST, org, record }}
          testId="records.findings.overview"
        >
          <div className="-mx-4 border-y border-gray-200">
            <ResponsiveTable<FindingItem>
              label={t('records.findings.label')}
              columns={columns}
              rows={findings.map((finding) => ({ finding }))}
              getKey={findingKey}
              rowAttributes={findingAttributes}
              testId="records.findings.list"
              empty={t('records.findings.none')}
            />
          </div>
        </Overview>
      )}
    </Answered>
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
export interface RecordItem {
  readonly org: string;
  readonly row: RecordRow;
}

export const recordKey = (item: RecordItem): string => item.row.record.id;
export const recordAttributes = (item: RecordItem) => ({
  'data-testid': 'records.record',
  'data-kind': item.row.record.kind,
  'data-head': item.row.record.head_sha,
});

/** The words of a record's kind (a review with its run, a release record by its type). */
export function useKindLabel(): (row: RecordRow) => string {
  const { t } = useI18n();
  return (row) => {
    const { review, release } = row.record;
    if (review !== null) return t('records.review.run', { run: String(review.run) });
    return release ? t(`records.release.${release.type}`) : t(`records.kind.${row.record.kind}`);
  };
}

export function useRecordColumns(withHead: boolean): readonly Column<RecordItem>[] {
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
      <Earlier org={org} pull={pull} headSha={headSha} />
    </Disclosure>
  );
}

function Earlier({ org, pull, headSha }: { readonly org: string; readonly pull: PullRef; readonly headSha: string }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const columns = useRecordColumns(true);
  const read = useAnswer(
    useCallback(
      () => readRecords(app.tasks, org, pull, null, { limit: OVERVIEW_LIMIT, earlier: true }),
      [app, org, pull],
    ),
  );
  return (
    <Answered read={read} testId="records.earlier">
      {({ rows, total, nextCursor }) => {
        // the hub's current head may be newer than the one the page shows, whose records stand above
        const items = rows.filter((row) => row.record.head_sha !== headSha).map((row) => ({ org, row }));
        return (
          <Overview
            total={total}
            bound={COUNTED_MAX}
            more={nextCursor !== null}
            allTo={`${deepLinkPath(pull)}/all`}
            filters={{ [LIST_KEY]: RECORDS_LIST, org }}
            testId="records.earlier.overview"
          >
            <div className="-mx-4 border-y border-gray-200">
              <ResponsiveTable<RecordItem>
                label={t('records.earlier.title')}
                columns={columns}
                rows={items}
                getKey={recordKey}
                rowAttributes={recordAttributes}
                testId="records.earlier.list"
                empty={t('records.earlier.none')}
              />
            </div>
          </Overview>
        );
      }}
    </Answered>
  );
}
