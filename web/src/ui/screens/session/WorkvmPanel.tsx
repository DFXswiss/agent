// The work VM panel of a session (13-work-vm.md section 10, KONZEPT ideas 27, 28 and 46, ADR-080): the state of the
// session's work VM – none, starting (countdown to the 10 s target while its `workvm.request` operation is open or
// an implicit start wrote `starting`), running, stopped (paused session; it starts again on the next use) or deleted
// with the reason –, its size (its cores, in packages of 1 CPU core, 2 GiB RAM, 15 GiB disk; the old size name of a VM of
// before the packages) and the runtime of this VM (ticking every second while it runs). The runs and test runs
// of the session are the `workvm.run` and `test.run` items of its chat, their one place on the page (rule E-61,
// ADR-642: until then this panel listed them a second time).
// The panel has no "release" button: only the session can request operations (decision UI-1 of KOR-29); the VM is
// torn down when the session releases it, after the idle time or when the session ends.
import { useEffect, useMemo } from 'react';
import {
  formatRuntime,
  selectWorkvmRequests,
  selectWorkvmStates,
  sizeText,
  START_TARGET_MS,
  workvmPanel,
  workvmRuntime,
  type WorkvmState,
} from '../../../core/chat/workvm';
import { ensureOperations } from '../../../core/operations/load';
import { useStateTitle } from '../../chat-items/workvm.state';
import { Digits, Ring, useSeconds } from '../../countdown/parts';
import { TICK_MS, useNow } from '../../countdown/useNow';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import '../../../core/i18n/lazy/workvm';
import { WorkvmRuntime } from './WorkvmRuntime';

function Facts({ vm, now }: { readonly vm: WorkvmState; readonly now: number }) {
  const { t, locale } = useI18n();
  const memory = new Intl.NumberFormat(locale, { maximumFractionDigits: 1 }).format(vm.memory_mib / 1024);
  return (
    <div className="flex flex-wrap gap-x-4 gap-y-2 text-sm text-gray-900">
      <span data-testid="workvm.panel.resources">
        {t('workvm.state.resources', {
          size: t(sizeText(vm).key, sizeText(vm).values),
          cpus: vm.cpus,
          memory,
          disk: vm.disk_gib,
        })}
      </span>
      <span data-testid="workvm.panel.runtime">
        {t('workvm.state.runtime', { runtime: formatRuntime(workvmRuntime([vm], now).ms) })}
      </span>
    </div>
  );
}

export function WorkvmPanel({
  wg,
  task,
  session,
}: {
  readonly wg: string;
  readonly task: string;
  readonly session: string;
}) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const seconds = useSeconds();
  const states = useStore(
    useMemo(() => selectWorkvmStates(wg, task, session), [wg, task, session]),
    app.store,
  ).session;
  const requests = useStore(
    useMemo(() => selectWorkvmRequests(session), [session]),
    app.store,
  );
  const stateTitle = useStateTitle();
  useEffect(() => {
    ensureOperations(app.tasks, task).catch(() => undefined);
  }, [app, task]);
  // the phase does not depend on the time: tick fast while starting, every second while running
  const phase = workvmPanel(states, requests, 0).phase;
  const now = useNow(phase === 'starting' || phase === 'running', phase === 'starting' ? TICK_MS : 1000);
  const panel = workvmPanel(states, requests, now);
  return (
    <section
      className="flex min-w-0 flex-col gap-4 rounded-xl border border-gray-200 bg-white p-4"
      aria-labelledby="workvm-panel-title"
      data-testid="workvm.panel"
      data-phase={panel.phase}
    >
      <h2
        id="workvm-panel-title"
        className="flex flex-wrap items-center gap-x-4 gap-y-2 text-lg font-bold tracking-tight text-gray-900"
      >
        {t('workvm.panel.title')}
        <span className="text-sm font-normal tracking-normal text-gray-600" data-testid="workvm.panel.state">
          {panel.phase === 'deleted' ? stateTitle(panel.vm!) : t(`workvm.panel.phase.${panel.phase}`)}
        </span>
      </h2>
      {panel.phase === 'starting' && (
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
      {(panel.phase === 'running' || panel.phase === 'stopped' || panel.phase === 'deleted') && (
        <Facts vm={panel.vm!} now={now} />
      )}
      {/* the runtime of the session's work VMs and of the task's (`WorkvmRuntime`) */}
      <WorkvmRuntime wg={wg} task={task} session={session} />
      <p className="text-xs text-gray-500" data-testid="workvm.panel.note">
        {t(panel.phase === 'none' ? 'workvm.panel.none' : 'workvm.panel.release')}
      </p>
    </section>
  );
}
