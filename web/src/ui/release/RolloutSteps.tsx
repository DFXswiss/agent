// The rollout of the pull request's ordered release as the target reports it (ADR-1821 section 11,
// `core/release/rollout.ts`), below the approval on the page of the release pull request. Nothing is shown before a
// request is ordered. Then one sentence says how the flow stands - also that no target is bound, what the target says
// without a step, that it stopped, that it is incomplete, that a record is not readable or that the report is too old
// -, with the target's own reason, the time of its last report, that this report is older than the newest approval, and
// each step with its state, device, times and cause. A release the target only waits with is no fault. While the page
// is visible and the target has not said its last word (`isOver`), it is read again every `FRESH_MS`; the steps shown
// stay while it reads. The newest ten steps are shown, in the order of the rollout; with more, one link leads to the
// list page of all of them (`RolloutStepsAll.tsx`).
import { useCallback, useEffect, useRef, useState } from 'react';
import {
  type FlowState,
  isIncomplete,
  isOver,
  knownCause,
  readRollout,
  type Rollout,
  type Row,
  type Step,
  type StepState,
} from '../../core/release/rollout';
import { RELEASE_REPOSITORY } from '../../core/release/releaseText';
import { OVERVIEW_LIMIT, Overview, OverviewList } from '../calm/Overview';
import type { RingKind } from '../calm/ring';
import { StateLabel } from '../calm/StateLabel';
import { TimeLabel } from '../calm/TimeLabel';
import { useFreshReload } from '../hooks/useFreshReload';
import { useI18n } from '../i18n';
import type { RowProps } from '../lists/WindowedList';
import { pullListPath } from '../merges/place';
import { useAppEnv } from '../shell/context';
import '../../core/i18n/lazy/release';

/** How often a visible page reads the target's reports again. */
export const FRESH_MS = 30_000;

const RING: Readonly<Record<StepState, RingKind>> = {
  running: 'work',
  done: 'done',
  failed: 'bad',
  not_permitted: 'bad',
  skipped: 'cancel',
};

/** What the page knows of the rollout. */
export interface RolloutState {
  /** The last read rollout, null while no request is ordered. */
  readonly rollout: Rollout | null;
  /** Whether it was read at least once. */
  readonly read: boolean;
  /** Whether the last read failed. */
  readonly failed: boolean;
  /** Reads it again now. */
  readonly reload: () => void;
}

/** The rollout of the ordered release of pull request `number`, read again while it goes on; a change of `refresh`
 *  reads at once. Nothing is read while `on` is false. */
export function useRollout(org: string, wg: string, number: number, refresh: string, on = true): RolloutState {
  const { app } = useAppEnv();
  const [rollout, setRollout] = useState<Rollout | null>(null);
  const [read, setRead] = useState(false);
  const [failed, setFailed] = useState(false);
  const [round, setRound] = useState(0);
  // the last read, continued by the next one
  const last = useRef<Rollout | null>(null);
  useEffect(() => {
    if (!on) return undefined;
    let live = true;
    readRollout(app.tasks, org, wg, number, last.current).then(
      (next) => {
        if (!live) return;
        last.current = next;
        setRollout(next);
        setRead(true);
        setFailed(false);
      },
      () => live && setFailed(true),
    );
    return () => {
      live = false;
    };
  }, [app, org, wg, number, refresh, round, on]);
  useFreshReload(
    app.store,
    () => {
      if (last.current === null || !isOver(last.current)) setRound((value) => value + 1);
    },
    FRESH_MS,
  );
  const reload = useCallback(() => {
    setFailed(false);
    setRound((value) => value + 1);
  }, []);
  return { rollout, read, failed, reload };
}

export function RolloutSteps({
  org,
  wg,
  number,
  refresh,
}: {
  readonly org: string;
  readonly wg: string;
  readonly number: number;
  /** A change reads at once (the page's "Read again", a new approval). */
  readonly refresh: string;
}) {
  const { t } = useI18n();
  const { rollout, failed } = useRollout(org, wg, number, refresh);
  if (rollout === null && !failed) return null;
  return (
    <div className="flex min-w-0 flex-col gap-2" data-testid="release.rollout" data-flow={rollout?.flow.kind ?? ''}>
      <h3 className="m-0 text-sm font-semibold text-gray-900">{t('release.rollout.title')}</h3>
      {failed && (
        <p role="alert" className="m-0 text-sm text-red-800" data-testid="release.rollout.failed">
          {t('release.rollout.failed')}
        </p>
      )}
      {rollout !== null && (
        <Reported
          rollout={rollout}
          allTo={pullListPath({ pull: { repo: RELEASE_REPOSITORY, number }, org, wg }, 'release-steps')}
        />
      )}
    </div>
  );
}

export const stepKey = (row: Row): string => String(row.n);

function Reported({ rollout, allTo }: { readonly rollout: Rollout; readonly allTo: string }) {
  const { t } = useI18n();
  const { status, records, flow, cut, beforeApproval } = rollout;
  // the target's own mark for steps it cannot tell of is no record this page fails to read: the flow says it
  const lost = records.lost - (flow.kind === 'stuck' ? 1 : 0);
  return (
    <>
      <FlowLine flow={flow} />
      {flow.why !== null && (
        <p className="m-0 text-sm text-gray-800 [overflow-wrap:anywhere]" data-testid="release.rollout.why">
          {t('release.rollout.why', { why: flow.why })}
        </p>
      )}
      {status !== null && (
        <span className="flex min-w-0 flex-wrap items-center gap-x-2 text-xs text-gray-600">
          {t('release.rollout.reported')}
          <TimeLabel at={status.status.time} testId="release.rollout.reported" />
        </span>
      )}
      {beforeApproval && (
        <p className="m-0 text-sm text-gray-800" data-testid="release.rollout.before_approval">
          {t('release.rollout.before_approval')}
        </p>
      )}
      {cut && (
        <p className="m-0 text-sm text-amber-900" data-testid="release.rollout.cut">
          {t('release.rollout.cut')}
        </p>
      )}
      {lost > 0 && (
        <p className="m-0 text-sm text-amber-900" data-testid="release.rollout.lost" data-count={lost}>
          {t('release.rollout.lost', { count: lost })}
        </p>
      )}
      {records.rows.length > 0 && (
        // while newer reports may be missing (`cut`) the steps read are not all of them: the link names no number
        <Overview
          total={cut ? null : records.rows.length}
          more={records.rows.length > OVERVIEW_LIMIT}
          allTo={allTo}
          testId="release.rollout.newest"
        >
          <OverviewList
            items={records.rows.slice(-OVERVIEW_LIMIT)}
            getKey={stepKey}
            Row={StepRow}
            label={t('release.rollout.steps')}
            testId="release.rollout.steps"
          />
        </Overview>
      )}
    </>
  );
}

const FAULTY: readonly FlowState['kind'][] = [
  'refused',
  'stopped',
  'incomplete',
  'ended_faulty',
  'running_faulty',
  'failed',
  'rejected',
  'stuck',
  'stale',
];

function FlowLine({ flow }: { readonly flow: FlowState }) {
  const { t } = useI18n();
  const values =
    flow.at === null
      ? {}
      : {
          n: flow.at.n,
          step: t(`release.rollout.step.${flow.at.step}`),
          state: t(`release.rollout.state.${flow.at.state}`),
        };
  return (
    <p
      role="status"
      className={`m-0 text-sm ${FAULTY.includes(flow.kind) ? 'text-red-800' : 'text-gray-800'}`}
      data-testid="release.rollout.flow"
    >
      {t(`release.rollout.flow.${flow.kind}`, values)}
    </p>
  );
}

export function StepRow({ item }: RowProps<Row>) {
  const { t } = useI18n();
  const { n, record } = item;
  return (
    <div
      className="flex min-w-0 flex-col gap-1"
      data-testid="release.rollout.step"
      data-n={n}
      data-state={record?.state ?? 'unreadable'}
    >
      {record === null ? (
        <StateLabel
          label={t('release.rollout.item', { n, step: t('release.rollout.unreadable') })}
          tone="warn"
          code="unreadable"
          wrap
        />
      ) : (
        <Known step={record} />
      )}
    </div>
  );
}

function Known({ step }: { readonly step: Step }) {
  const { t } = useI18n();
  const known = knownCause(step);
  return (
    <>
      <div className="flex min-w-0 flex-wrap items-center gap-x-4 gap-y-1">
        <span className="min-w-0 text-sm text-gray-900 [overflow-wrap:anywhere]">
          {t('release.rollout.item', { n: step.n, step: t(`release.rollout.step.${step.step}`) })}
        </span>
        <StateLabel
          label={t(isIncomplete(step) ? 'release.rollout.incomplete' : `release.rollout.state.${step.state}`)}
          ring={RING[step.state]}
          code={step.state}
        />
        {step.device !== null && (
          <span
            className="min-w-0 text-sm text-gray-700 [overflow-wrap:anywhere]"
            data-testid="release.rollout.step.device"
          >
            {step.device}
          </span>
        )}
      </div>
      <div className="flex min-w-0 flex-wrap items-center gap-x-4 gap-y-1 text-xs text-gray-600">
        <span className="flex items-center gap-x-2">
          {t('release.rollout.started')}
          <TimeLabel at={step.started} variant="log" testId="release.rollout.step.started" />
        </span>
        {step.ended !== null && (
          <span className="flex items-center gap-x-2">
            {t('release.rollout.ended')}
            <TimeLabel at={step.ended} variant="log" testId="release.rollout.step.ended" />
          </span>
        )}
      </div>
      {step.cause !== null && (
        <p className="m-0 text-sm text-gray-800 [overflow-wrap:anywhere]" data-testid="release.rollout.step.cause">
          {known === null ? step.cause : t(`release.rollout.cause.${known.kind}`, { cause: known.rest })}
        </p>
      )}
    </>
  );
}
