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

/** The least width of the open panel in a cell of a table from `md` (ADR-3670): the table gives an auto-width cell
 *  only what its content asks for, and a chart narrower than this reads no course; a wider one made the German table
 *  scroll sideways at 861 px. */
const CELL_LEAST_WIDTH = 'md:min-w-[18rem]';

function MemoryPanel({ id, inCell }: { readonly id: string; readonly inCell: boolean }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const entry = useStore((state) => jobEntry(state.monitoring, id), app.store);
  useEffect(() => {
    void loadJob(app.tasks, id);
  }, [app, id]);
  // the panel spans the width of the card it opens in, so its charts do too (ADR-3670), although its button does not;
  // in a cell of a table it keeps a readable least width from `md`, where the cell is a column of the table
  return (
    <div
      id={`job-memory-${id}`}
      className={`flex min-w-0 flex-col gap-2 self-stretch${inCell ? ` ${CELL_LEAST_WIDTH}` : ''}`}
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

/** A button that opens the memory timeline of the ended job `id` (`tr-…` or `j-…`) below it, and closes it again;
 *  `inCell` as `OpenJobMemory` of `JobMemory.tsx` takes it. */
export default function OpenJobMemory({ id, inCell = false }: { readonly id: string; readonly inCell?: boolean }) {
  const { t } = useI18n();
  const [open, setOpen] = useState(false);
  return (
    <div className="flex w-full min-w-0 flex-col items-start gap-1">
      <Toggle open={open} onToggle={() => setOpen(!open)} testId="job.memory.open" controls={`job-memory-${id}`}>
        {t('testrun.memory.open')}
      </Toggle>
      {open && <MemoryPanel id={id} inCell={inCell} />}
    </div>
  );
}
