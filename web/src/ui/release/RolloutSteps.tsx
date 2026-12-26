// The rollout of the pull request's ordered release as the target reports it (ADR-1821 section 11,
// `core/release/rollout.ts`), below the approval on the page of the release pull request. Nothing is shown before a
// request is ordered. Then one sentence says how the flow stands - also that no target is bound, what the target says
// without a step, that it stopped, that it is incomplete, that a record is not readable or that the report is too old -,
// with the target's own reason, the time of its last report, that this report is older than the newest approval, and
// each step with its state, device, times and cause. A release the target only waits with is no fault.
// While the page is visible and the target has not said its last word (`isOver`), it is read again every `FRESH_MS`;
// the steps shown stay while it reads. The newest ten steps are shown; the earlier ones are folded, ten to a fold, so
// no list of this landing page holds more than ten rows (ADR-796).
import { useEffect, useRef, useState } from 'react';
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
import { Disclosure } from '../calm/Disclosure';
import { OVERVIEW_LIMIT, OverviewList } from '../calm/Overview';
import type { RingKind } from '../calm/ring';
import { StateLabel } from '../calm/StateLabel';
import { TimeLabel } from '../calm/TimeLabel';
import { useFreshReload } from '../hooks/useFreshReload';
import { useI18n } from '../i18n';
import type { RowProps } from '../lists/WindowedList';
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
  const { app } = useAppEnv();
  const { t } = useI18n();
  const [rollout, setRollout] = useState<Rollout | null>(null);
  const [failed, setFailed] = useState(false);
  const [round, setRound] = useState(0);
  // the last read, continued by the next one
  const last = useRef<Rollout | null>(null);
  useEffect(() => {
    let live = true;
    readRollout(app.tasks, org, wg, number, last.current).then(
      (next) => {
        if (!live) return;
        last.current = next;
        setRollout(next);
        setFailed(false);
      },
      () => live && setFailed(true),
    );
    return () => {
      live = false;
    };
  }, [app, org, wg, number, refresh, round]);
  useFreshReload(
    app.store,
    () => {
      if (last.current === null || !isOver(last.current)) setRound((value) => value + 1);
    },
    FRESH_MS,
  );
  if (rollout === null && !failed) return null;
  return (
    <div className="flex min-w-0 flex-col gap-2" data-testid="release.rollout" data-flow={rollout?.flow.kind ?? ''}>
      <h3 className="m-0 text-sm font-semibold text-gray-900">{t('release.rollout.title')}</h3>
      {failed && (
        <p role="alert" className="m-0 text-sm text-red-800" data-testid="release.rollout.failed">
          {t('release.rollout.failed')}
        </p>
      )}
      {rollout !== null && <Reported rollout={rollout} />}
    </div>
  );
}

const rowKey = (row: Row): string => String(row.n);

/** The rows before the newest ten, ten to a fold. */
function foldsOf(rows: readonly Row[]): (readonly Row[])[] {
  const earlier = rows.slice(0, -OVERVIEW_LIMIT);
  return Array.from({ length: Math.ceil(earlier.length / OVERVIEW_LIMIT) }, (_, index) =>
    earlier.slice(index * OVERVIEW_LIMIT, (index + 1) * OVERVIEW_LIMIT),
  );
}

const rangeOf = (fold: readonly Row[]): string =>
  fold.length === 1 ? String(fold[0]!.n) : `${fold[0]!.n}–${fold.at(-1)!.n}`;

function Reported({ rollout }: { readonly rollout: Rollout }) {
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
      {foldsOf(records.rows).map((fold) => (
        <Disclosure
          key={fold[0]!.n}
          summary={t('release.rollout.earlier', { range: rangeOf(fold) })}
          testId="release.rollout.earlier"
        >
          <OverviewList
            items={fold}
            getKey={rowKey}
            Row={StepRow}
            label={t('release.rollout.steps')}
            testId="release.rollout.earlier.steps"
          />
        </Disclosure>
      ))}
      {records.rows.length > 0 && (
        <OverviewList
          items={records.rows.slice(-OVERVIEW_LIMIT)}
          getKey={rowKey}
          Row={StepRow}
          label={t('release.rollout.steps')}
          testId="release.rollout.steps"
        />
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

function StepRow({ item }: RowProps<Row>) {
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
