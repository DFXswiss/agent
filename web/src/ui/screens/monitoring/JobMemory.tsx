// The memory timeline of an ended test run or work VM job (08-monitoring.md section 4.1): a button opens it below
// itself and only then reads it (`GET /v1/monitoring/job`, like the log viewer reads a log on demand). It shows the
// peak of the job's bytes, a clear marker when the OOM killer ended the job, and the monitoring chart of the job's
// bytes with the VM's available bytes (a missed point is a gap); a job without a timeline (`404`) gets a short note.
import { useEffect, useState } from 'react';
import { jobChartData, jobPeak, type JobTimeline } from '../../../core/monitoring/job';
import { jobEntry, loadJob } from '../../../core/store/slices/monitoring';
import { Chart } from '../../charts/Chart';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import { useUnits } from './units';
import '../../../core/i18n/lazy/testrun';

function Timeline({ timeline }: { readonly timeline: JobTimeline }) {
  const { t } = useI18n();
  const units = useUnits();
  const peak = jobPeak(timeline);
  return (
    <>
      <div className="flex flex-wrap items-center gap-2">
        <span className="text-sm" data-testid="job.memory.peak">
          {t('testrun.memory.peak', { bytes: peak === null ? '–' : units.bytes(peak) })}
        </span>
        {timeline.oom_killed && (
          <span className="rounded bg-red-100 px-2 text-sm font-medium text-red-900" data-testid="job.memory.oom">
            {t('testrun.memory.oom')}
          </span>
        )}
      </div>
      <Chart
        id="job-memory"
        title={t('testrun.memory.title')}
        data={jobChartData(timeline)}
        labels={[t('testrun.memory.job'), t('testrun.memory.available')]}
        format={units.bytes}
        formatTime={(seconds) => units.time(seconds * 1000)}
        formatTick={units.tick}
      />
    </>
  );
}

function MemoryPanel({ id }: { readonly id: string }) {
  const { app } = useAppEnv();
  const { t, error } = useI18n();
  const entry = useStore((state) => jobEntry(state.monitoring, id), app.store);
  useEffect(() => {
    void loadJob(app.tasks, id);
  }, [app, id]);
  return (
    <div className="flex flex-col gap-2" data-testid="job.memory" data-status={entry.status}>
      {entry.status === 'loading' && <p className="text-sm text-gray-600">{t('testrun.memory.loading')}</p>}
      {entry.status === 'missing' && (
        <p className="text-sm text-gray-600" data-testid="job.memory.none">
          {t('testrun.memory.none')}
        </p>
      )}
      {entry.status === 'error' && (
        <p role="alert" className="text-sm text-red-800" data-testid="job.memory.failed" data-code={entry.code}>
          {t('testrun.memory.failed', { reason: error(entry.code!).title })}
        </p>
      )}
      {entry.timeline !== null && <Timeline timeline={entry.timeline} />}
    </div>
  );
}

/** A button that opens the memory timeline of the ended job `id` (`tr-…` or `j-…`) below it, and closes it again. */
export function OpenJobMemory({ id }: { readonly id: string }) {
  const { t } = useI18n();
  const [open, setOpen] = useState(false);
  return (
    <div className="flex flex-col gap-1">
      <button
        type="button"
        className="min-h-11 self-start text-sm text-blue-800 underline"
        aria-expanded={open}
        onClick={() => setOpen(!open)}
        data-testid="job.memory.open"
      >
        {t('testrun.memory.open')}
      </button>
      {open && <MemoryPanel id={id} />}
    </div>
  );
}
