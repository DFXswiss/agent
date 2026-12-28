// The work VM panel of a session (13-work-vm.md section 10, KONZEPT ideas 27, 28 and 46, ADR-080, ADR-3022): while the
// session's `workvm.request` operation is open the countdown to the 10 s target; once the hub measured a work VM of the
// session its measured runtime, CPU and memory with the time of the last measurement. A work VM is not logged: no event
// names its start, its end or its commands, so the panel never says whether it still runs, and "none" only that none
// was measured (`unlisted` when the hub's list left work VMs of the task out: one of the session may be among them).
// The test runs of the session are the `test.run` items of its chat (rule E-61, ADR-642).
// The panel has no "release" button: only the session can request operations (decision UI-1 of KOR-29); the VM is
// torn down when the session releases it, after the idle time or when the session ends.
import { useEffect, useMemo } from 'react';
import { formatRuntime, selectWorkvmRequests, START_TARGET_MS, workvmPanel } from '../../../core/chat/workvm';
import type { WorkvmRow } from '../../../core/consumption/consumption';
import { formatNumber } from '../../../core/i18n';
import { formatBytes, formatCores, formatDuration } from '../../../core/monitoring/units';
import { ensureOperations } from '../../../core/operations/load';
import { Info, InfoRow } from '../../calm/Info';
import { TimeLabel } from '../../calm/TimeLabel';
import { Digits, Ring, useSeconds } from '../../countdown/parts';
import { TICK_MS, useNow } from '../../countdown/useNow';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import type { SessionWorkvms } from './WorkvmRuntime';
import '../../../core/i18n/lazy/workvm';

function Facts({ vm }: { readonly vm: WorkvmRow }) {
  const { t, locale } = useI18n();
  const now = useNow(true, 60_000);
  return (
    <div className="flex flex-wrap items-center gap-x-4 gap-y-2 text-sm text-gray-900" data-workvm={vm.workvmId}>
      <span className="font-mono" data-testid="workvm.panel.id">
        {vm.workvmId}
      </span>
      <span data-testid="workvm.panel.runtime">
        {t('workvm.panel.measured', { runtime: formatRuntime(vm.measuredMs) })}
      </span>
      {vm.cpu !== null && (
        <span data-testid="workvm.panel.cpu">
          {t('workvm.panel.cpu', {
            core: formatDuration(vm.cpu.coreSeconds),
            peak: formatCores(vm.cpu.peakCores, locale),
          })}
        </span>
      )}
      {vm.memory !== null && (
        <span data-testid="workvm.panel.memory">
          {t('workvm.panel.memory', { peak: formatBytes(vm.memory.peakBytes, locale) })}
        </span>
      )}
      <span className="inline-flex items-center gap-1 text-gray-600">
        {t('workvm.panel.last')}
        <TimeLabel at={vm.lastAt} now={now} testId="workvm.panel.last" />
      </span>
    </div>
  );
}

export function WorkvmPanel({
  task,
  session,
  workvms,
}: {
  readonly task: string;
  readonly session: string;
  readonly workvms: SessionWorkvms;
}) {
  const { app } = useAppEnv();
  const { t, locale } = useI18n();
  const seconds = useSeconds();
  const requests = useStore(
    useMemo(() => selectWorkvmRequests(session), [session]),
    app.store,
  );
  useEffect(() => {
    ensureOperations(app.tasks, task).catch(() => undefined);
  }, [app, task]);
  // the phase does not depend on the time: tick only while the countdown shows
  const starting = workvmPanel(workvms.rows, requests, 0).phase === 'starting';
  const now = useNow(starting, TICK_MS);
  const panel = workvmPanel(workvms.rows, requests, now);
  // not read yet, not readable or not in the hub's cut list: never "none"
  const unnamed = workvms.status !== 'ready' ? workvms.status : workvms.partial ? 'unlisted' : 'none';
  const phase = panel.phase === 'none' ? unnamed : panel.phase;
  return (
    <section
      className="flex min-w-0 flex-col gap-4 rounded-xl border border-gray-200 bg-white p-4"
      aria-labelledby="workvm-panel-title"
      data-testid="workvm.panel"
      data-phase={phase}
    >
      <InfoRow
        info={
          <Info topic={t('workvm.panel.title')} testId="workvm.panel.info">
            {t('workvm.panel.release')}
          </Info>
        }
      >
        <h2
          id="workvm-panel-title"
          className="flex flex-wrap items-center gap-x-4 gap-y-2 text-lg font-bold tracking-tight text-gray-900"
        >
          {t('workvm.panel.title')}
          {phase !== 'measured' && (
            <span className="text-sm font-normal tracking-normal text-gray-600" data-testid="workvm.panel.state">
              {t(`workvm.panel.phase.${phase}`, { count: formatNumber(workvms.listed, locale) })}
            </span>
          )}
        </h2>
      </InfoRow>
      {phase === 'starting' && (
        <div className="flex flex-wrap items-center gap-4" data-testid="workvm.panel.countdown" aria-live="polite">
          <Ring progress={panel.remainingMs / START_TARGET_MS}>
            <Digits value={Math.ceil(panel.remainingMs / 100) / 10} fractionDigits={1} />
          </Ring>
          <p className="text-sm" data-testid="workvm.panel.countdown.text" data-overdue={panel.overdue}>
            {panel.overdue
              ? t('workvm.panel.overdue', { seconds: seconds(panel.elapsedMs) })
              : t('workvm.panel.starting', { seconds: seconds(panel.elapsedMs) })}
          </p>
        </div>
      )}
      {panel.vm !== null && <Facts vm={panel.vm} />}
    </section>
  );
}
