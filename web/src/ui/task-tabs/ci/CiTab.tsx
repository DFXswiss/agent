// Tab "CI" of a task (ADR-691, 06-web.md section 5.6a): the checks of `.agent/ci.json` that the platform's own CI ran
// for the pull request heads of this task - per head (one run) the repository, number and commit, and per check its
// name, state (waiting for Review 1, queued, running, passed, failed, timed out, cancelled, error, superseded), start,
// duration, exit code and test counts, and "Open log" once it ended for a log stored before 2026-12-12 (`ui/logs/LogView`:
// text only, one page at a time) or "Full log not kept by the hub" since then (ADR-080 addendum), with the memory and CPU timeline of its job (JOB-TIMELINE, `OpenJobMemory`: the check's one place for it). The runs are a windowed list (`task.ci`, ADR-086), newest first; the checks of one run are at most 20 (the
// limit of `.agent/ci.json`). `?tab=ci&run=<run>` shows one run alone: the stable address the CI controller gives the head's aggregated
// commit status (`CiConfig.page`). Everything shown comes from verified, decrypted `ci.check` events checked against
// the contract (`core/ci/checks`); React renders it as text, so nothing from a pull request becomes markup or a link.
// The live channel adds new states while the tab is open; a log exists only after its check ended. A red check shows
// its failure tail, the last 8 KiB of its output with secrets masked (ADR-080 clarification of 2026-12-16), as text.
import '../../../core/i18n/lazy/ci';
import { useEffect, useMemo, useState } from 'react';
import { Link, useLocation } from 'react-router-dom';
import {
  CI_OPEN,
  type CiCheck,
  type CiRun,
  ciFailed,
  pullCiChecks,
  runParam,
  runState,
  selectCiRuns,
} from '../../../core/ci/checks';
import { parseTime } from '../../../core/encoding/time';
import { requestErrorCode } from '../../../core/requests/client';
import { useSummaryText } from '../../chat-items/test.run';
import { useSeconds } from '../../countdown/parts';
import { useStore } from '../../hooks/useStore';
import { Disclosure } from '../../calm/Disclosure';
import { NameWithId } from '../../calm/NameWithId';
import { useI18n } from '../../i18n';
import { type RowProps, WindowedList } from '../../lists/WindowedList';
import { OpenLog } from '../../logs/LogView';
import type { TaskTabProps } from '../../registries/task-tabs';
import { LoadError } from '../../screens/errors/pages';
import { OpenJobMemory } from '../../screens/monitoring/JobMemory';
import { useAppEnv } from '../../shell/context';
import { EventTime } from '../chat/EventTime';

const BADGE: Record<string, string> = {
  held: 'bg-gray-100 text-gray-800',
  queued: 'bg-gray-100 text-gray-800',
  running: 'bg-blue-100 text-blue-900',
  passed: 'bg-green-100 text-green-900',
  failed: 'bg-red-100 text-red-900',
  error: 'bg-red-100 text-red-900',
  timed_out: 'bg-amber-100 text-amber-900',
  cancelled: 'bg-gray-200 text-gray-800',
  superseded: 'bg-gray-200 text-gray-800',
};

type Load = { readonly status: 'loading' | 'ready' | 'failed'; readonly code: string | null };

function CheckRow({ run, check }: { readonly run: CiRun; readonly check: CiCheck }) {
  const { t } = useI18n();
  const seconds = useSeconds();
  const summary = useSummaryText()(check.summary);
  const reason = check.reason === null ? null : t('ci.reason', { reason: t(`ci.reason.${check.reason}`) });
  return (
    <tr
      className="border-t border-gray-200 align-top"
      data-testid="ci.check"
      data-check={check.check}
      data-state={check.state}
      data-failed={String(ciFailed(check))}
    >
      <td className="py-1 pr-2 font-mono text-sm">{check.check}</td>
      <td className="py-1 pr-2 text-sm">
        <span className={`rounded px-1.5 py-0.5 text-xs ${BADGE[check.state]}`} data-testid="ci.check.state">
          {t(`ci.state.${check.state}`)}
        </span>
        {reason !== null && (
          <span className="ml-2 text-xs text-gray-600" data-testid="ci.check.reason">
            {reason}
          </span>
        )}
        {check.exit_code !== null && (
          <span className="ml-2 text-xs text-gray-600" data-testid="ci.check.exit">
            {t('ci.exit', { code: check.exit_code })}
          </span>
        )}
        {summary !== null && (
          <span className="ml-2 text-xs text-gray-600" data-testid="ci.check.summary">
            {summary}
          </span>
        )}
      </td>
      <td className="py-1 pr-2" data-testid="ci.check.started">
        {check.started_at === null ? t('ci.none') : <EventTime at={parseTime(check.started_at)} />}
      </td>
      <td className="py-1 pr-2 text-sm" data-testid="ci.check.duration">
        {check.duration_ms === null ? t('ci.none') : t('ci.duration', { seconds: seconds(check.duration_ms) })}
      </td>
      <td className="py-1 text-sm" data-testid="ci.check.log">
        {check.log !== null && check.job_id !== null ? (
          <OpenLog
            source={{ wg: run.wg, task: run.task, ref: check.job_id, log: check.log }}
            label={t('ci.log.open')}
          />
        ) : (
          <span className="text-gray-600">{t(CI_OPEN.has(check.state) ? 'ci.log.pending' : 'ci.log.none')}</span>
        )}
        {!CI_OPEN.has(check.state) && check.job_id !== null && <OpenJobMemory id={check.job_id} />}
        {check.tail !== null && <FailureTail tail={check.tail} checkId={check.check_id} />}
      </td>
    </tr>
  );
}

/**
 * The failure tail of a red check (ADR-080 clarification of 2026-12-16): the last 8 KiB of its output, secrets masked
 * by the runner, closed until opened (`Disclosure`, ADR-796); text only, so nothing of the output becomes markup. The
 * check ID - the log reference of its `ci.job` audit row and of `agent-platform task ci --job` - is never on the page,
 * only behind the copy control (`NameWithId`, C9).
 */
function FailureTail({ tail, checkId }: { readonly tail: string; readonly checkId: string | null }) {
  const { t } = useI18n();
  return (
    <Disclosure summary={t('ci.tail.open')} testId="ci.check.tail">
      <p className="text-xs text-gray-600">{t('ci.tail.note')}</p>
      {checkId !== null && <NameWithId name={t('ci.tail.check')} id={checkId} testId="ci.check.tail.id" />}
      <pre
        className="max-h-96 overflow-auto whitespace-pre-wrap break-all rounded bg-gray-50 p-2 font-mono text-xs"
        data-testid="ci.check.tail.text"
      >
        {tail}
      </pre>
    </Disclosure>
  );
}

function RunView({ run, single }: { readonly run: CiRun; readonly single: boolean }) {
  const { t } = useI18n();
  const location = useLocation();
  const state = runState(run);
  return (
    <section
      className="flex flex-col gap-2 rounded border border-gray-300 p-2"
      data-testid="ci.run"
      data-run={run.run}
      data-state={state}
    >
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-medium" data-testid="ci.run.head">
          {t('ci.run.head', { repo: run.repo, number: run.number, sha: run.sha.slice(0, 12) })}
        </span>
        <span className={`rounded px-1.5 py-0.5 text-xs ${BADGE[state]}`} data-testid="ci.run.state">
          {t(`ci.run.state.${state}`)}
        </span>
        <span className="text-xs text-gray-600">{t('ci.run.queued')}</span>
        <EventTime at={parseTime(run.queued_at)} />
        {!single && (
          <Link
            to={{ pathname: location.pathname, search: `?tab=ci&run=${run.run}` }}
            className="min-h-11 text-sm text-blue-800 underline"
            data-testid="ci.run.open"
          >
            {t('ci.run.open')}
          </Link>
        )}
      </div>
      {single && run.replaced_by !== null && (
        <p className="text-sm text-amber-900" data-testid="ci.run.replaced">
          {t('ci.run.replaced')}{' '}
          <Link
            to={{ pathname: location.pathname, search: `?tab=ci&run=${run.replaced_by}` }}
            className="min-h-11 text-blue-800 underline"
            data-testid="ci.run.newest"
          >
            {t('ci.run.newest')}
          </Link>
        </p>
      )}
      <table className="w-full text-left">
        <thead>
          <tr className="text-xs text-gray-600">
            <th className="pr-2 font-normal">{t('ci.col.check')}</th>
            <th className="pr-2 font-normal">{t('ci.col.state')}</th>
            <th className="pr-2 font-normal">{t('ci.col.started')}</th>
            <th className="pr-2 font-normal">{t('ci.col.duration')}</th>
            <th className="font-normal">{t('ci.col.log')}</th>
          </tr>
        </thead>
        <tbody>
          {run.checks.map((check) => (
            <CheckRow key={check.check} run={run} check={check} />
          ))}
        </tbody>
      </table>
    </section>
  );
}

/** Runs rendered at first and added per move; the most rendered at once (ADR-086 section 1). */
const PAGE = 20;
const MAX_ROWS = 100;
const runKey = (run: CiRun) => run.run;

/** One run of the list (a stable component for `WindowedList`). */
function RunRow({ item }: RowProps<CiRun>) {
  return <RunView run={item} single={false} />;
}

export function CiTab({ orgId, taskId }: TaskTabProps) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const location = useLocation();
  const wg = useStore((state) => state.tasks.tasks[taskId]?.wg_id, app.store);
  const run = runParam(location.search);
  const [attempt, setAttempt] = useState(0);
  // the outcome of the pull of `key`; another key (task, run, attempt) is loading until its pull ends
  const key = `${wg ?? ''} ${run ?? ''} ${attempt}`;
  const [loaded, setLoaded] = useState<Load & { readonly key: string }>({ key: '', status: 'loading', code: null });
  useEffect(() => {
    if (wg === undefined) return undefined;
    let live = true;
    pullCiChecks(app.tasks, orgId, wg, taskId, run ?? undefined).then(
      () => live && setLoaded({ key, status: 'ready', code: null }),
      (failure: unknown) => live && setLoaded({ key, status: 'failed', code: requestErrorCode(failure) }),
    );
    return () => {
      live = false;
    };
  }, [app, orgId, wg, taskId, run, key]);
  const load: Load = loaded.key === key ? loaded : { status: 'loading', code: null };
  const select = useMemo(() => selectCiRuns(wg ?? '', taskId), [wg, taskId]);
  const runs = useStore(select, app.store);
  // the list shows the newest run of each head; an older one stays reachable by its address
  const current = useMemo(() => runs.filter((found) => found.replaced_by === null), [runs]);
  const shown = run === null ? current : runs.filter((found) => found.run === run);
  return (
    <section className="flex flex-col gap-3" aria-label={t('ci.title')} data-testid="task.ci" data-status={load.status}>
      <p className="text-sm text-gray-700">{t('ci.intro')}</p>
      {run !== null && (
        <Link
          to={{ pathname: location.pathname, search: '?tab=ci' }}
          className="min-h-11 self-start text-sm text-blue-800 underline"
          data-testid="ci.all"
        >
          {t('ci.run.all')}
        </Link>
      )}
      {load.status === 'failed' && (
        <LoadError code={load.code!} testId="ci.failed" retry={() => setAttempt((count) => count + 1)} />
      )}
      {shown.length === 0 && load.status === 'loading' && (
        <p className="text-sm text-gray-600" data-testid="ci.loading">
          {t('ci.loading')}
        </p>
      )}
      {shown.length === 0 && load.status === 'ready' && (
        <p className="text-sm text-gray-600" data-testid="ci.empty">
          {t(run === null ? 'ci.empty' : 'ci.run.missing')}
        </p>
      )}
      {run !== null && shown.length > 0 && <RunView run={shown[0]!} single />}
      {run === null && (
        <WindowedList
          listId="task.ci"
          items={current}
          getKey={runKey}
          Row={RunRow}
          newest="start"
          page={PAGE}
          maxRows={MAX_ROWS}
          testId="ci.runs"
          className="flex flex-col gap-3"
          rowHeight="lg"
        />
      )}
    </section>
  );
}
