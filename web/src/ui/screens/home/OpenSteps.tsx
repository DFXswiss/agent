// The open steps of the signed-in person (ADR-2911, `core/attention/steps.ts`): what only they can do, across every
// organization, the most urgent and longest waiting first. On Home the first eight above the other cards, and only these
// are read (calm pages, C3), with "Show all {n}" to the full list at the one sub-page of the situations
// (`/o/:org/situation?show=steps`, `OpenStepsPage`), which brings the hub's next page while scrolling (C4). A row names
// the action (the title of the task, the link to it with the exact step), its urgency, its organization and since when
// it waits; closing the task ends the step. On the full list a search and an order by title work on the titles of the
// loaded steps (sealed: the hub cannot search them), as on the list of a situation.
// The list is read again on a new `task.attention` notification, when the hub's number of tasks that wait for a person
// changes, and after a reconnect; a failed read says so with "Reload" at both places and keeps the rows of the last
// good one, so nobody takes a failure for "nothing waits". Scrolling reads the hub's next page alone.
import '../../../core/i18n/lazy/home';
import '../../../core/i18n/lazy/tickets';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import {
  loadOpenSteps,
  loadStepsAfter,
  type OpenStep,
  type OpenSteps,
  STEPS_PAGE,
} from '../../../core/attention/steps';
import { parseTime } from '../../../core/encoding/time';
import { sendErrorCode } from '../../../core/tasks/send';
import { FullListPage, type SortDef } from '../../calm/FullListPage';
import { Info } from '../../calm/Info';
import { Overview, OverviewList } from '../../calm/Overview';
import { ReadState, StaleFailure } from '../../calm/ReadState';
import { TimeLabel } from '../../calm/TimeLabel';
import { useLiveReload } from '../../hooks/useLiveReload';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import type { RowProps } from '../../lists/WindowedList';
import { useAppEnv } from '../../shell/context';
import { useDirectory, useRowInfo, useTitle, useTitles } from '../tasks/hooks';
import { UrgencyBadge } from '../tasks/tickets';
import { titleText } from './AttentionGroup';

/** The value of `?show=` that names the open steps on the sub-page of the situations. */
export const STEPS_SHOW = 'steps';
/** The steps Home shows and reads: with ten the page beside its charts is 75 to 100 px higher than C2 allows on the
 *  desktop, with eight it keeps to it (06-web.md section 4.0). */
export const HOME_STEPS = 8;
/** Rows added by a move and the most rows in the DOM (the windows of the other full lists of Home). */
const STEP = 50;
const WINDOW = 200;

export const stepKey = (step: OpenStep): string => step.task.task_id;

/** The number of `task.attention` rows the store holds: a new one reads the steps again. */
function attentionNotices(rows: Readonly<Record<string, { readonly kind: string }>>): number {
  return Object.values(rows).filter((row) => row.kind === 'task.attention').length;
}

/** The read of the open steps: null until one answered; `error` the code of the newest read while that failed. */
export interface StepsRead {
  readonly found: OpenSteps | null;
  readonly error: string | null;
  readonly loading: boolean;
  readonly again: () => void;
  readonly next: () => void;
}

/** The first page of `limit` steps, and the page after the read ones with each `next`; a reload, and `next` after a
 *  failed read or while a reload is still running, read every page again. Only the newest read counts. */
export function useOpenSteps(limit: number): StepsRead {
  const { app } = useAppEnv();
  const notices = useStore((state) => attentionNotices(state.notifications.rows), app.store);
  const waiting = useStore((state) => state.attention.across?.total.open_person ?? null, app.store);
  // the pages asked for, the number of the newest read (the answer of an older one is dropped), and whether that read
  // is a reload still running
  const asked = useRef({ pages: 1, read: 0, reloading: false });
  const [reload, setReload] = useState(0);
  const [read, setRead] = useState<{ readonly found: OpenSteps | null; readonly error: string | null }>({
    found: null,
    error: null,
  });
  const [loading, setLoading] = useState(false);
  const again = useCallback(() => setReload((n) => n + 1), []);
  const take = useCallback((answer: Promise<OpenSteps>, reloading: boolean) => {
    const own = (asked.current.read += 1);
    asked.current.reloading = reloading;
    const settle = (change: (last: { readonly found: OpenSteps | null }) => Pick<StepsRead, 'found' | 'error'>) => {
      if (own !== asked.current.read) return;
      asked.current.reloading = false;
      setRead(change);
      setLoading(false);
    };
    answer.then(
      (found) => settle(() => ({ found, error: null })),
      (failure: unknown) => settle((last) => ({ found: last.found, error: sendErrorCode(failure) })),
    );
  }, []);
  const next = useCallback(() => {
    setLoading(true);
    if (read.error !== null || read.found === null) return again();
    asked.current.pages += 1;
    // the page after the shown rows would drop the reload's answer, and with it the news it was started for
    if (asked.current.reloading) return again();
    take(loadStepsAfter(app.tasks, read.found, limit), false);
  }, [app, limit, read, again, take]);
  useLiveReload(app.store, again);
  useEffect(() => {
    const newest = asked.current;
    take(loadOpenSteps(app.tasks, newest.pages, limit), true);
    return () => {
      newest.read += 1;
    };
  }, [app, limit, reload, notices, waiting, take]);
  const rows = useMemo(() => (read.found?.steps ?? []).map((step) => step.task), [read.found]);
  useTitles(rows);
  return { ...read, loading, again, next };
}

/** One open step: the action as the link to its task, its urgency, its organization and since when it waits. */
export function StepRow({ item }: RowProps<OpenStep>) {
  const { t } = useI18n();
  const { task, attention } = item;
  const title = useTitle(task);
  const directory = useDirectory(task.org_id, true);
  return (
    <div className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1">
      <Link
        className="inline-flex min-h-11 min-w-0 items-center break-words text-sm font-medium text-blue-800 underline md:min-h-8"
        to={`/o/${encodeURIComponent(task.org_id)}/t/${encodeURIComponent(task.task_id)}`}
        data-testid="home.steps.open"
        data-task={task.task_id}
      >
        {title.status === 'verified' ? title.text : t('home.steps.untitled')}
      </Link>
      <UrgencyBadge row={task} testId="home.steps.urgency" />
      <span className="text-xs text-gray-600" data-testid="home.steps.org">
        {directory.orgName ?? t('home.org.unnamed')}
      </span>
      <TimeLabel at={parseTime(attention.since)} variant="relative" testId="home.steps.since" />
    </div>
  );
}

/** What the shared state of a read says of the open steps (`calm/ReadState.tsx`). */
const statusOf = ({ found, error, again }: StepsRead) => ({
  read: { answer: found, error, reload: again },
  failed: 'home.steps.failed',
  loading: 'home.steps.loading',
  testId: 'home.steps',
});

/** The first open steps on Home, or that they could not be read; nothing while none waits or no read answered yet. */
export function OpenStepList({ org }: { readonly org: string }) {
  const { t } = useI18n();
  const read = useOpenSteps(HOME_STEPS);
  const { found } = read;
  const steps = found?.steps ?? [];
  if (read.error === null && steps.length === 0) return null;
  return (
    <section className="flex min-w-0 flex-col gap-2" aria-labelledby="home-steps-title" data-testid="home.steps.card">
      <h2 id="home-steps-title" className="text-lg font-bold tracking-tight">
        {t('home.steps.title')}
      </h2>
      {read.error !== null && <ReadState {...statusOf(read)} />}
      {found !== null && steps.length > 0 && (
        <Overview
          testId="home.steps"
          total={found.total}
          limit={HOME_STEPS}
          allTo={`/o/${encodeURIComponent(org)}/situation?show=steps`}
        >
          <OverviewList
            items={steps}
            getKey={stepKey}
            Row={StepRow}
            label={t('home.steps.title')}
            limit={HOME_STEPS}
            testId="home.steps.list"
          />
        </Overview>
      )}
    </section>
  );
}

const NO_STEPS: readonly OpenStep[] = [];

/** Every open step of the person, the full list of the sub-page of the situations (`?show=steps`). */
export function OpenStepsPage({ org }: { readonly org: string }) {
  const { t, locale } = useI18n();
  const read = useOpenSteps(STEPS_PAGE);
  const { found, error, loading, next } = read;
  const steps = found?.steps ?? NO_STEPS;
  const info = useRowInfo(useMemo(() => steps.map((step) => step.task), [steps]));
  const text = useCallback((step: OpenStep) => titleText(info.get(stepKey(step))?.title), [info]);
  const sorts = useMemo(
    (): readonly SortDef<OpenStep>[] => [
      { id: 'hub', label: t('home.steps.sort.hub'), compare: () => 0 },
      {
        id: 'title',
        label: t('attention.sort.title'),
        // a step whose title is not readable last, as in the list of a situation
        compare: (a, b) => Number(text(a) === '') - Number(text(b) === '') || text(a).localeCompare(text(b), locale),
      },
    ],
    [t, text, locale],
  );
  const status = statusOf(read);
  return (
    <FullListPage<OpenStep>
      title={t('home.steps.title')}
      back={{ to: `/o/${encodeURIComponent(org)}`, label: t('home.nav') }}
      testId="home.steps.page"
      info={
        <Info topic={t('home.steps.title')} testId="home.steps.info">
          {t('home.steps.hint')}
        </Info>
      }
      intro={<StaleFailure {...status} />}
      listId="attention.list"
      items={steps}
      getKey={stepKey}
      Row={StepRow}
      text={text}
      searchLabel={t('attention.search')}
      sorts={sorts}
      ready={found !== null}
      empty={
        found === null ? (
          <ReadState {...status} />
        ) : (
          <p className="text-sm text-gray-600" data-testid="home.steps.empty">
            {t('home.steps.empty')}
          </p>
        )
      }
      page={STEP}
      maxRows={WINDOW}
      hasMore={found !== null && found.before !== null}
      loading={loading}
      onLoadMore={next}
      failed={error !== null}
      byScroll
    />
  );
}
