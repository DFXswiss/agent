// The card "Overview" of the session page (the DFX Work design, the prototype's `pages/task.js`): the facts of the
// session as tiles - its state, where it runs (the device by its label; quiet and monospace below it the session's
// VM and whether the hub reaches the device), its model (its name, the model ID quiet below it), its tokens (in and out), its cost with the basis of the figure, and its runtime.
// Every value is the one the session page showed as its facts before (`SessionFacts` of the task tab "Sessions": the
// session row, the device names and presence, the usage slice); nothing is computed here but the sum of the tokens in
// and out, which the line of the task tab names as well.
import type { ReactNode } from 'react';
import { useId } from 'react';
import { formatMoney, formatNumber } from '../../../core/i18n';
import '../../../core/i18n/lazy/model';
import { formatDuration } from '../../../core/monitoring/units';
import { runtimeRuns, runtimeSeconds } from '../../../core/sessions/runtime';
import { sessionMeta } from '../../../core/sessions/tree';
import type { SessionEntry } from '../../../core/store/slices/tasks';
import { sessionVm } from '../../../core/tasks/placement';
import { useNow } from '../../countdown/useNow';
import { endWaitsSince, shownState } from '../../../core/sessions/shown';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { EndWait, RUNTIME_TICK_MS } from '../../task-tabs/sessions/SessionsTab';
import { useAppEnv } from '../../shell/context';
import { Card } from '../../calm/Card';
import { formatRuntime } from '../../../core/chat/workvm';
import type { SessionWorkvms } from './WorkvmRuntime';
import { labelledModel } from '../../../core/chat/claude';
import { useDeviceNames } from '../devices/labels';
import { useDevicePresence } from '../devices/presence';

/** One tile: its label, its value and an optional quiet line below it. */
function Tile({
  label,
  value,
  quiet,
  testId,
}: {
  readonly label: string;
  readonly value: ReactNode;
  readonly quiet?: ReactNode;
  readonly testId: string;
}) {
  return (
    <div className="flex min-w-0 flex-col gap-1" data-testid={`session.tile.${testId}`}>
      <span className="text-xs text-gray-600">{label}</span>
      <span className="min-w-0 text-sm font-semibold text-gray-900 [overflow-wrap:anywhere]">{value}</span>
      {quiet !== undefined && quiet !== null && (
        <span className="min-w-0 text-xs text-gray-500 [overflow-wrap:anywhere]">{quiet}</span>
      )}
    </div>
  );
}

export function SessionOverview({
  entry,
  workvms,
}: {
  readonly entry: SessionEntry;
  readonly workvms: SessionWorkvms;
}) {
  const { app } = useAppEnv();
  const { t, locale } = useI18n();
  const id = useId();
  const row = entry.row;
  const name = useDeviceNames([row.org_id]);
  const presence = useDevicePresence(row.org_id, row.device_id === null ? [] : [row.device_id]);
  const usage = useStore((state) => state.usage.bySession[row.session_id]?.usage ?? null, app.store);
  const now = useNow(runtimeRuns(row), RUNTIME_TICK_MS);
  const seconds = runtimeSeconds(row, now);
  const model = sessionMeta(entry).modelId;
  const reachable = row.device_id === null ? undefined : presence?.get(row.device_id);
  const vm = sessionVm(row);
  const shown = shownState(row);
  return (
    <Card title={t('session.overview.title')} titleId={id} testId="session.overview">
      {/* six tiles in a row where they fit, three and three, two by two on a phone */}
      <div className="grid min-w-0 grid-cols-2 gap-4 px-4 pb-4 sm:grid-cols-3 [@container_(min-width:1014px)]:grid-cols-6">
        {/* the state's word; its ring stands once, beside the page's heading */}
        <Tile
          label={t('session.overview.session')}
          value={t(`task.state.${shown}`)}
          quiet={endWaitsSince(row) === null ? null : <EndWait row={row} />}
          testId="state"
        />
        <Tile
          label={t('session.overview.runs-on')}
          value={
            <span data-testid="session.device" data-vm={vm ?? ''}>
              {row.device_id === null ? t('task.sessions.device.none') : name(row.device_id)}
            </span>
          }
          quiet={
            vm === null && reachable === undefined ? null : (
              <span className="font-mono">
                {vm}
                {vm !== null && reachable !== undefined && ' · '}
                {reachable !== undefined && (
                  <span
                    className={reachable ? undefined : 'text-red-800'}
                    data-testid="session.device.reachable"
                    data-reachable={reachable}
                  >
                    {t(reachable ? 'session.overview.reachable' : 'session.overview.unreachable')}
                  </span>
                )}
              </span>
            )
          }
          testId="device"
        />
        <Tile
          label={t('session.overview.model')}
          value={
            <span
              className={model === null ? 'font-normal' : undefined}
              data-testid="session.model"
              data-model={model ?? ''}
            >
              {model === null ? t('task.sessions.model.none') : labelledModel(model, row.model_label)}
            </span>
          }
          quiet={model === null ? null : <span className="font-mono">{model}</span>}
          testId="model"
        />
        <Tile
          label={t('session.overview.tokens')}
          value={
            <span className="font-mono" data-testid="session.usage">
              {usage === null
                ? t('task.sessions.usage.none')
                : formatNumber(usage.input_tokens + usage.output_tokens, locale)}
            </span>
          }
          quiet={
            usage === null
              ? null
              : t('session.overview.tokens.split', {
                  input: formatNumber(usage.input_tokens, locale),
                  output: formatNumber(usage.output_tokens, locale),
                })
          }
          testId="tokens"
        />
        <Tile
          label={t('session.overview.cost')}
          value={usage === null ? '–' : formatMoney(usage.cost_micro_usd / 1_000_000, locale)}
          quiet={usage === null ? null : t(`model.usage.basis.${usage.cost_basis}`)}
          testId="cost"
        />
        {/* the prototype's "Work VM time": the measured time of this session's work VMs, the task's quiet below it;
            without a measured work VM of the task the session's runtime. When the hub's list left work VMs out, the
            session's figure is the least it was, a dash when the list names none of the session */}
        {workvms.vms === 0 ? (
          <Tile
            label={t('session.overview.runtime')}
            value={seconds === null ? '–' : <span data-testid="session.runtime">{formatDuration(seconds)}</span>}
            testId="runtime"
          />
        ) : (
          <Tile
            label={t('session.overview.workvm')}
            value={
              <span className="font-mono" data-testid="session.workvm-runtime">
                {!workvms.partial
                  ? formatRuntime(workvms.sessionMs)
                  : workvms.rows.length === 0
                    ? '–'
                    : t('session.overview.workvm.partial', { runtime: formatRuntime(workvms.sessionMs) })}
              </span>
            }
            quiet={
              <span className="font-mono" data-testid="session.workvm-runtime.task">
                {t('session.overview.workvm.task', { task: formatRuntime(workvms.taskMs) })}
                {workvms.partial &&
                  ` · ${t('session.overview.workvm.listed', { count: formatNumber(workvms.listed, locale) })}`}
              </span>
            }
            testId="workvm"
          />
        )}
      </div>
    </Card>
  );
}
