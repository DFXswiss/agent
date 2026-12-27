// The open steps of the signed-in person (ADR-2911, `core/attention/steps.ts`): what only they can do, across every
// organization, the most urgent and longest waiting first. On Home the first ten above the other cards, and only these
// are read (calm pages, C3), with "Show all {n}" to the full list at the one sub-page of the situations
// (`/o/:org/situation?show=steps`, `OpenStepsPage`), which brings the hub's next page while scrolling (C4). A row names
// the action (the title of the task, the link to it with the exact step), its urgency, its organization and since when
// it waits; closing the task ends the step.
// The list is read again on a new `task.attention` notification, when the hub's number of tasks that wait for a person
// changes, and after a reconnect; a failed read keeps the rows of the last good one and says so.
import '../../../core/i18n/lazy/home';
import '../../../core/i18n/lazy/tickets';
import { useCallback, useEffect, useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import { loadOpenSteps, type OpenStep, type OpenSteps, STEPS_PAGE } from '../../../core/attention/steps';
import { parseTime } from '../../../core/encoding/time';
import { sendErrorCode } from '../../../core/tasks/send';
import { FullListPage } from '../../calm/FullListPage';
import { Info } from '../../calm/Info';
import { Overview, OVERVIEW_LIMIT, OverviewList } from '../../calm/Overview';
import { ReadState, StaleFailure } from '../../calm/ReadState';
import { TimeLabel } from '../../calm/TimeLabel';
import { useLiveReload } from '../../hooks/useLiveReload';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import type { RowProps } from '../../lists/WindowedList';
import { useAppEnv } from '../../shell/context';
import { useDirectory, useTitle, useTitles } from '../tasks/hooks';
import { UrgencyBadge } from '../tasks/tickets';

/** The value of `?show=` that names the open steps on the sub-page of the situations. */
export const STEPS_SHOW = 'steps';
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

/** The first page of `limit` steps, and one page more with each `next`; after a failed read `next` reads the same pages
 *  again. */
export function useOpenSteps(limit: number): StepsRead {
  const { app } = useAppEnv();
  const notices = useStore((state) => attentionNotices(state.notifications.rows), app.store);
  const waiting = useStore((state) => state.attention.across?.total.open_person ?? null, app.store);
  const [pages, setPages] = useState(1);
  const [reload, setReload] = useState(0);
  const [read, setRead] = useState<{ readonly found: OpenSteps | null; readonly error: string | null }>({
    found: null,
    error: null,
  });
  const [loading, setLoading] = useState(false);
  const again = useCallback(() => setReload((n) => n + 1), []);
  const failed = read.error !== null;
  const next = useCallback(() => {
    setLoading(true);
    if (failed) again();
    else setPages((n) => n + 1);
  }, [failed, again]);
  useLiveReload(app.store, again);
  useEffect(() => {
    let live = true;
    loadOpenSteps(app.tasks, pages, limit).then(
      (found) => {
        if (!live) return;
        setRead({ found, error: null });
        setLoading(false);
      },
      (failure: unknown) => {
        if (!live) return;
        setRead((last) => ({ found: last.found, error: sendErrorCode(failure) }));
        setLoading(false);
      },
    );
    return () => {
      live = false;
    };
  }, [app, pages, limit, reload, notices, waiting]);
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

/** The first open steps on Home; nothing while none waits or no read answered yet. */
export function OpenStepList({ org }: { readonly org: string }) {
  const { t } = useI18n();
  const { found } = useOpenSteps(OVERVIEW_LIMIT);
  if (found === null || found.steps.length === 0) return null;
  return (
    <section className="flex min-w-0 flex-col gap-2" aria-labelledby="home-steps-title" data-testid="home.steps.card">
      <h2 id="home-steps-title" className="text-lg font-bold tracking-tight">
        {t('home.steps.title')}
      </h2>
      <Overview testId="home.steps" total={found.total} allTo={`/o/${encodeURIComponent(org)}/situation?show=steps`}>
        <OverviewList
          items={found.steps}
          getKey={stepKey}
          Row={StepRow}
          label={t('home.steps.title')}
          limit={OVERVIEW_LIMIT}
          testId="home.steps.list"
        />
      </Overview>
    </section>
  );
}

/** Every open step of the person, the full list of the sub-page of the situations (`?show=steps`). */
export function OpenStepsPage({ org }: { readonly org: string }) {
  const { t } = useI18n();
  const { found, error, loading, again, next } = useOpenSteps(STEPS_PAGE);
  const status = {
    read: { answer: found, error, reload: again },
    failed: 'home.steps.failed',
    loading: 'home.steps.loading',
    testId: 'home.steps',
  };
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
      items={found?.steps ?? []}
      getKey={stepKey}
      Row={StepRow}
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
      hasMore={found?.more ?? false}
      loading={loading}
      onLoadMore={next}
      failed={error !== null}
      byScroll
    />
  );
}
