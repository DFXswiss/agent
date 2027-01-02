// The runs of the measuring runs (ADR-2852) as both of their pages show them: `MeasuringScreen.tsx` the newest ones,
// `AllMeasuringScreen.tsx` every one. One run with its state, since when and why it stands still, the counts of its VMs
// and values and its pull request, all as the hub has them (rule E-58), the question before a run is stopped, and the
// failed read.
import '../../../core/i18n/lazy/measuring';
import { useMemo, useState } from 'react';
import { formatNumber } from '../../../core/i18n';
import {
  type Lacking,
  nameOf,
  type Run,
  type RunState,
  type StandsFailure,
  type Standstill,
  stopRun,
  UNDER_WAY,
} from '../../../core/measuring/runs';
import { Disclosure } from '../../calm/Disclosure';
import { StateLabel } from '../../calm/StateLabel';
import { TimeLabel } from '../../calm/TimeLabel';
import type { Tone } from '../../calm/tone';
import { useI18n } from '../../i18n';
import type { RowProps } from '../../lists/WindowedList';
import { knownPersonName } from '../../names/names';
import { useAppEnv } from '../../shell/context';
import { ActionDialog, BUTTON } from '../members/ActionDialog';
import { useDirectory, useOrgView } from '../tasks/hooks';
import { type Runs, useRuns } from './useRuns';

const TONE: Readonly<Record<RunState, Tone>> = {
  listing: 'busy',
  measuring: 'busy',
  entering: 'busy',
  publishing: 'busy',
  done: 'good',
  failed: 'bad',
  stopped: 'neutral',
};
/** The reasons of a run with a sentence of their own. */
const RUN_REASONS: ReadonlySet<string> = new Set([
  'nothing_measured',
  'enter_unfinished',
  'lists_empty',
  'not_measured',
  'lists_not_read',
  'lists_moved',
  'lists_refused',
  'nothing_changed',
  'night_began',
  'source_missing',
]);
/** The reasons of a run that stands still with a sentence of their own. */
const STANDS_REASONS: ReadonlySet<string> = new Set([
  'not_planned',
  'not_published',
  'no_task',
  'no_device',
  'no_order',
  'not_started',
  'not_placed',
  'vm_silent',
  'unknown',
]);

export type Item = Run & {
  readonly by: string | undefined;
  readonly stopper: string | undefined;
  /** Opens the stop of this run, null for a reader who may not or a run that ended. */
  readonly onStop: (() => void) | null;
};

function Facts({ item }: { readonly item: Item }) {
  const { t } = useI18n();
  const time = (key: string, at: string) => (
    <span className="inline-flex items-center gap-x-1">
      {t(key)} <TimeLabel at={Date.parse(at)} />
    </span>
  );
  // neither a night nor a person: the hub renews the rows that would soon be too old
  const byDay = item.startedBy === null ? t('measuring.run.renewal') : t('measuring.run.hand');
  const start = item.night !== null ? t('measuring.run.night') : byDay;
  return (
    <div className="flex min-w-0 flex-wrap items-center gap-x-4 gap-y-1 text-sm text-gray-700">
      <span>{item.by === undefined ? start : t('measuring.run.hand.by', { name: item.by })}</span>
      {time('measuring.run.started', item.createdAt)}
      {item.endedAt !== null && time('measuring.run.ended', item.endedAt)}
      <span title={item.head}>{t('measuring.run.head', { head: item.head.slice(0, 8) })}</span>
      {item.stopper !== undefined && <span>{t('measuring.run.stopped.by', { name: item.stopper })}</span>}
    </div>
  );
}

function Counts({ item }: { readonly item: Item }) {
  const { t, locale } = useI18n();
  const texts = (counts: Readonly<Record<string, number>>) =>
    Object.fromEntries(Object.entries(counts).map(([name, value]) => [name, formatNumber(value, locale)]));
  const vms = Object.values(item.vms).some((value) => value > 0);
  return (
    <div className="flex min-w-0 flex-wrap items-center gap-x-4 gap-y-1 text-sm text-gray-700">
      {vms && <span data-testid="measuring.run.vms">{t('measuring.run.vms', texts(item.vms))}</span>}
      {item.rows.total > 0 && <span data-testid="measuring.run.rows">{t('measuring.run.rows', texts(item.rows))}</span>}
    </div>
  );
}

/** The code behind a sentence that cannot say more: on demand only, for whoever looks for the cause. */
export function Code({ code }: { readonly code: string }) {
  const { t } = useI18n();
  return (
    <Disclosure summary={t('measuring.code')} testId="measuring.code">
      <code className="[overflow-wrap:anywhere]">{code}</code>
    </Disclosure>
  );
}

/** Why a run ended without a pull request, in a sentence. */
function Reason({ code }: { readonly code: string }) {
  const { t } = useI18n();
  const known = RUN_REASONS.has(code);
  // the writer's own codes: every one means that GitHub or its answer kept the pull request from being written
  const said = known ? code : code.startsWith('github_') ? 'github' : 'other';
  return (
    <div className="flex min-w-0 flex-col text-sm text-gray-900">
      <p data-testid="measuring.run.reason" data-code={code}>
        {t(`measuring.reason.${said}`)}
      </p>
      {!known && <Code code={code} />}
    </div>
  );
}

/** The pull request with the results: a link once the hub knows the repository by its name. */
export function PullLink({ repo, number, testId }: Pick<Run, 'repo' | 'number'> & { readonly testId: string }) {
  const { t } = useI18n();
  if (number === null) return null;
  const text = t('measuring.run.pull', { number: String(number) });
  if (repo === null) return <span className="text-sm">{text}</span>;
  return (
    <a
      className="text-sm text-blue-800 underline"
      href={`https://github.com/${repo}/pull/${number}`}
      target="_blank"
      rel="noreferrer"
      data-testid={testId}
    >
      {text}
    </a>
  );
}

/** Since when nothing moved a run under way, when the hub noticed, and why as of that time, in a sentence. */
function Stands({ stands }: { readonly stands: Standstill }) {
  const { t } = useI18n();
  const known = STANDS_REASONS.has(stands.reason);
  return (
    <div className="flex min-w-0 flex-col text-sm text-gray-900">
      <p data-testid="measuring.run.stands" data-code={stands.reason}>
        {t('measuring.stands.since')} <TimeLabel at={Date.parse(stands.since)} />
        {'. '}
        {t('measuring.stands.at')} <TimeLabel at={Date.parse(stands.at)} testId="measuring.run.stands.at" />
        {': '}
        {t(`measuring.stands.reason.${known ? stands.reason : 'other'}`)}
      </p>
      {!known && <Code code={stands.reason} />}
    </div>
  );
}

/** That the hub cannot write whether the run stands still, since when, and the code of its error on demand. */
function StandsFailed({ failed }: { readonly failed: StandsFailure }) {
  const { t } = useI18n();
  return (
    <div className="flex min-w-0 flex-col text-sm text-gray-900">
      <p data-testid="measuring.run.stands.failed" data-code={failed.reason}>
        {t('measuring.stands.failed')} <TimeLabel at={Date.parse(failed.since)} />
      </p>
      <Code code={failed.reason} />
    </div>
  );
}

/** The repository whose code GitHub refused for the run, and the code of that refusal on demand. */
function Lacks({ lacks }: { readonly lacks: Lacking }) {
  const { t } = useI18n();
  return (
    <div className="flex min-w-0 flex-col text-sm text-gray-900">
      <p className="[overflow-wrap:anywhere]" data-testid="measuring.run.lacks" data-code={lacks.reason}>
        {t('measuring.lacks', { repo: nameOf(lacks) })}
      </p>
      <Code code={lacks.reason} />
    </div>
  );
}

/** One run, as both pages show it. */
export function RunLine({ item }: RowProps<Item>) {
  const { t } = useI18n();
  return (
    <div className="flex min-w-0 flex-col gap-1" data-testid="measuring.run" data-state={item.state}>
      <div className="flex min-w-0 flex-wrap items-center gap-x-4 gap-y-1">
        <span className="min-w-0 font-medium [overflow-wrap:anywhere]">{nameOf(item)}</span>
        <StateLabel
          label={t(`measuring.state.${item.state}`)}
          tone={item.stands === null && item.standsFailed === null ? TONE[item.state] : 'warn'}
          code={item.state}
        />
        <PullLink repo={item.repo} number={item.number} testId="measuring.run.pull" />
        {item.onStop !== null && (
          <button
            type="button"
            className="min-h-11 text-sm text-blue-800 underline"
            onClick={item.onStop}
            // every row has this button: its name says which run it stops
            aria-label={t('measuring.stop.named', { repo: nameOf(item) })}
            data-testid="measuring.run.stop"
          >
            {t('measuring.stop')}
          </button>
        )}
      </div>
      {item.reason !== null && <Reason code={item.reason} />}
      {item.lacks !== null && <Lacks lacks={item.lacks} />}
      {item.stands !== null && <Stands stands={item.stands} />}
      {item.standsFailed !== null && <StandsFailed failed={item.standsFailed} />}
      <Counts item={item} />
      <Facts item={item} />
    </div>
  );
}

export interface DialogProps {
  readonly org: string;
  readonly onClose: () => void;
  readonly onDone: () => void;
}

function StopDialog({ org, run, onClose, onDone }: DialogProps & { readonly run: Run }) {
  const { t } = useI18n();
  const { app } = useAppEnv();
  return (
    <ActionDialog
      title={t('measuring.stop.title', { repo: nameOf(run) })}
      testId="measuring.stop.dialog"
      confirmLabel={t('measuring.stop')}
      danger
      run={() => stopRun(app.tasks, org, run.id)}
      onDone={onDone}
      onClose={onClose}
    >
      <p className="text-sm text-gray-700">{t('measuring.stop.text')}</p>
    </ActionDialog>
  );
}

/** The hub is writing the pull request of a run that publishes: a stop could come too late for it. */
const stoppable = (run: Run): boolean => UNDER_WAY.has(run.state) && run.state !== 'publishing';

/** What both pages share: the runs as rows (`all`: with their older pages), who may change something, and the open
 *  question before a stop. */
export function useMeasuring(org: string, all: boolean) {
  const { t } = useI18n();
  const { state: log, userId } = useOrgView(org);
  const directory = useDirectory(org, log !== null);
  const admin = log !== null && userId !== null && log.isAdmin(userId);
  const runs = useRuns(org, all);
  const { page, reload } = runs;
  const [stopping, setStopping] = useState<string | null>(null);
  const items = useMemo<Item[]>(
    () =>
      (page?.runs ?? []).map((run) => ({
        ...run,
        by: knownPersonName(t, directory, run.startedBy),
        stopper: knownPersonName(t, directory, run.stoppedBy),
        onStop: admin && stoppable(run) ? () => setStopping(run.id) : null,
      })),
    [page, directory, admin, t],
  );
  const close = () => setStopping(null);
  const done = () => {
    close();
    reload();
  };
  // the run as it is now: the question goes once a stop would come too late
  const asked = page?.runs.find((run) => run.id === stopping && stoppable(run));
  const dialog = asked !== undefined && <StopDialog org={org} run={asked} onDone={done} onClose={close} />;
  return { runs, items, admin, dialog };
}

/** The failed read of the newest page, with the runs of the read before below it when there are some (`old`). */
export function Failure({ runs, old }: { readonly runs: Runs; readonly old: boolean }) {
  const { t, error } = useI18n();
  if (runs.code === null) return null;
  return (
    <div
      role="alert"
      className="flex flex-col items-start gap-2 text-sm text-red-800"
      data-testid="measuring.failed"
      data-code={runs.code}
    >
      <p>{t(old ? 'measuring.old' : 'measuring.failed', { error: error(runs.code).title })}</p>
      <button type="button" className={BUTTON} onClick={runs.reload} data-testid="measuring.retry">
        {t('measuring.retry')}
      </button>
    </div>
  );
}
