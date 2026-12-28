// The memory and CPU timeline of an ended test run or work VM job (JOB-TIMELINE, 08-monitoring.md section 4.1), a lazy
// chunk of `JobMemory.tsx`: a button opens it below itself and only then reads it (`GET /v1/monitoring/job`, like the
// log viewer reads a log on demand). It shows the job's peak, a marker when the OOM killer ended the job (#385's `vm-memory.alarm.oom`),
// the chart of the job's bytes with the VM's available bytes (a missed point is a gap), then the VM's memory pressure (PSI
// `some`/`full` avg10 in percent, with its highest value); a job without a timeline (`404`) gets a short note and the
// task tabs' "Reload" button (`billing.reload`; the runner hands the timeline to the hub a few seconds after the job's
// end; reopening reads it again too).
// Below it the job's CPU use: its peak and the chart of the cores it used between neighbouring points (a pair with a
// missed point is a gap, never 0). Every figure is the hub's (`summary`, `cores`; E-58): this panel only formats it.
import '../../../core/i18n/lazy/monitoring';
import { useEffect, useState } from 'react';
import {
  jobChartData,
  jobCpuChartData,
  jobEntry,
  jobPressureChartData,
  type JobTimeline,
  loadJob,
} from '../../../core/monitoring/job';
import { Chart } from '../../charts/Chart';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import { Toggle } from './parts';
import { useUnits } from './units';
import '../../../core/i18n/lazy/consumption';
import '../../../core/i18n/lazy/testrun';
import '../../../core/i18n/lazy/vm-memory';

function JobCharts({ timeline }: { readonly timeline: JobTimeline }) {
  const { t } = useI18n();
  const units = useUnits();
  const { peak_bytes: peak, max_job_cores: peakCores, max_psi_some_avg10: peakPressure } = timeline.summary;
  return (
    <>
      <div className="flex flex-wrap items-center gap-2">
        <span className="text-sm" data-testid="job.memory.peak">
          {t('consumption.memory.short', { peak: peak === null ? '–' : units.bytes(peak) })}
        </span>
        {timeline.oom_killed && (
          <span className="rounded bg-red-100 px-2 text-sm font-medium text-red-900" data-testid="job.memory.oom">
            {t('vm-memory.alarm.oom')}
          </span>
        )}
      </div>
      <Chart
        id="job-memory"
        title={t('testrun.memory.title')}
        data={jobChartData(timeline)}
        labels={[t('testrun.memory.job'), t('vm-memory.available')]}
        format={units.bytes}
        formatTime={(seconds) => units.time(seconds * 1000)}
        formatTick={units.tick}
      />
      <span className="text-sm" data-testid="job.pressure.peak">
        {t('testrun.pressure.peak', { value: peakPressure === null ? '–' : units.psi(peakPressure) })}
      </span>
      <Chart
        id="job-pressure"
        title={t('testrun.pressure.title')}
        data={jobPressureChartData(timeline)}
        labels={[t('testrun.pressure.some'), t('testrun.pressure.full')]}
        format={units.psi}
        formatTime={(seconds) => units.time(seconds * 1000)}
        formatTick={units.tick}
      />
      <span className="text-sm" data-testid="job.cpu.peak">
        {t('consumption.memory.short', { peak: peakCores === null ? '–' : units.cores(peakCores) })}
      </span>
      <Chart
        id="job-cpu"
        title={t('testrun.cpu.title')}
        data={jobCpuChartData(timeline)}
        labels={[t('testrun.cpu.job')]}
        format={units.cores}
        formatTime={(seconds) => units.time(seconds * 1000)}
        formatTick={units.tick}
      />
    </>
  );
}

/** The open timeline of the ended job `id`: read when it opens. It spans the width of the card or the row of a table it
 *  opens in, so its charts do too, one below the other (ADR-3670, ADR-3757); in a table it stands in a row of its own
 *  below the check's row (`ResponsiveTable.below`), never in a cell beside other cells. */
export function MemoryPanel({ id }: { readonly id: string }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const entry = useStore((state) => jobEntry(state.monitoring, id), app.store);
  useEffect(() => {
    void loadJob(app.tasks, id);
  }, [app, id]);
  return (
    <div
      id={`job-memory-${id}`}
      className="flex w-full min-w-0 flex-col gap-2 self-stretch"
      data-testid="job.memory"
      data-status={entry.status}
    >
      {entry.status === 'loading' && <p className="text-sm text-gray-600">{t('monitoring.chart.loading')}</p>}
      {entry.status === 'missing' && (
        <div className="flex flex-wrap items-center gap-2">
          <p className="text-sm text-gray-600" data-testid="job.memory.none">
            {t('testrun.memory.none')}
          </p>
          <button
            type="button"
            className="min-h-11 rounded border border-gray-300 px-4 text-sm"
            onClick={() => void loadJob(app.tasks, id)}
            data-testid="job.memory.retry"
          >
            {t('billing.reload')}
          </button>
        </div>
      )}
      {entry.status === 'error' && (
        <p role="alert" className="text-sm text-red-800" data-testid="job.memory.failed" data-code={entry.code}>
          {t('monitoring.chart.failed', { title: t('testrun.memory.title'), code: entry.code! })}
        </p>
      )}
      {entry.timeline !== null && <JobCharts timeline={entry.timeline} />}
    </div>
  );
}

/** The button of the memory timeline of the ended job `id`, alone: its panel opens where the caller puts it
 *  (`MemoryPanel`, in a table the row below the check's row). */
export function TimelineToggle({
  id,
  open,
  onToggle,
}: {
  readonly id: string;
  readonly open: boolean;
  readonly onToggle: () => void;
}) {
  const { t } = useI18n();
  return (
    <Toggle open={open} onToggle={onToggle} testId="job.memory.open" controls={`job-memory-${id}`}>
      {t('testrun.memory.open')}
    </Toggle>
  );
}

/** A button that opens the memory timeline of the ended job `id` (`tr-…` or `j-…`) below it, and closes it again. The
 *  column stretches its items, so the panel and its charts take the card's whole content width (ADR-3757: no
 *  `items-start` or `self-start` that narrows a chart); the button keeps its own width in a row of its own. */
export default function OpenJobMemory({ id }: { readonly id: string }) {
  const [open, setOpen] = useState(false);
  return (
    <div className="flex w-full min-w-0 flex-col gap-1">
      <div className="flex">
        <TimelineToggle id={id} open={open} onToggle={() => setOpen(!open)} />
      </div>
      {open && <MemoryPanel id={id} />}
    </div>
  );
}
