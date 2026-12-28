// Chat item `workvm.run` (13-work-vm.md sections 8 and 10): a job of the session's work VM – kind, command, a state
// badge, exit code and duration, the size the job got and why (`resources`, ADR-390); the output tail in a collapsed
// monospace block ("show all" opens it) and, when the output was longer than the event keeps, its log reference
// (`ui/logs`: the size and that the output stays on the machine, or "Open full log" for a log the hub stored before
// 2026-12-12); an ended job offers its
// memory timeline (JOB-TIMELINE, `OpenJobMemory`; on the chat card only, not in the work VM panel's list of the same
// jobs, and not for a job of a dedicated Mac, which records none). The timeline keeps
// only the latest event of a job, so a running item is replaced by its final one (`core/chat/workvm.ts`). A body
// that does not follow the contract is a neutral row with a code, never content.
import type { ReactNode } from 'react';
import { formatNumber } from '../../core/i18n';
import type { TimelineItem } from '../../core/chat/timeline';
import type { WorkvmResources } from '../../core/chat/shape';
import { outputTruncated, parseWorkvmRun, resourcesText, type RunState, type WorkvmRun } from '../../core/chat/workvm';
import type { ChatItem, ChatItemProps } from '../registries/chat-items';
import { useSeconds } from '../countdown/parts';
import { useI18n } from '../i18n';
import { EventTime } from '../task-tabs/chat/EventTime';
import { EventLog } from '../logs/LogView';
import { OpenJobMemory } from '../screens/monitoring/JobMemory';
import type { RingKind } from '../calm/ring';
import { StateLabel } from '../calm/StateLabel';
import '../../core/i18n/lazy/workvm';

/** The ring of a job's state (the design's ring and word); an exit with a code other than 0 has the failed ring. */
const RING: Record<RunState, RingKind> = {
  running: 'work',
  exited: 'ok',
  killed: 'cancel',
  timed_out: 'bad',
  lost: 'bad',
};

/** A verified body that does not follow the contract: a neutral row with the code (06-web.md section 1). */
export function Invalid() {
  const { t } = useI18n();
  return (
    <p className="text-sm text-gray-500" data-testid="chat.workvm.invalid">
      {t('task.chat.unverifiable', { code: 'body_invalid' })}
    </p>
  );
}

/**
 * The size a job (or a test run) got and why (ADR-390): the declaration of its script or the cores the request named,
 * and the VM (its cores in packages of 1 CPU core, 2 GiB RAM, 15 GiB disk; an old size name for a record written before), or –
 * amber – that the script declares nothing (a record written before the packages, which ran on the standard size).
 */
/** The text of the size a job got and why, and whether its script declared what it needs. */
export function useResourcesText(): (resources: WorkvmResources) => {
  readonly text: string;
  readonly declared: boolean;
} {
  const { t, locale } = useI18n();
  return (resources) => {
    const shown = resourcesText(resources);
    // GiB as the work VM's own line shows them (`workvm.state.tsx`)
    const gib = new Intl.NumberFormat(locale, { maximumFractionDigits: 1 });
    const need =
      shown.need === null
        ? ''
        : t(shown.need.disk === null ? 'workvm.resources.need' : 'workvm.resources.need.disk', {
            cpus: shown.need.cpus,
            memory: gib.format(shown.need.memory_mib / 1024),
            disk: shown.need.disk ?? 0,
          });
    const size = t(shown.size.key, shown.size.values);
    const text = t(shown.key, { size, sources: shown.need?.sources ?? '', need });
    // a size the request named (`cpus`) is as deliberate as a declaration: no amber
    return { text, declared: shown.need !== null || resources.reason === 'requested' };
  };
}

export function ResourcesLine({ resources }: { readonly resources: WorkvmResources }) {
  const { text, declared } = useResourcesText()(resources);
  return (
    <p
      className={`text-xs ${declared ? 'text-gray-600' : 'text-amber-800'}`}
      data-testid="chat.workvm.resources"
      data-reason={resources.reason}
      data-size={resources.size ?? resources.cpus}
    >
      {text}
    </p>
  );
}

/**
 * A job with its state and output; `log` is the button of its full log (or null), `memory` the button of its memory
 * timeline (null for a dedicated Mac's job, which records none).
 */
export function RunView({
  run,
  at,
  log,
  memory,
}: {
  readonly run: WorkvmRun;
  readonly at: number;
  readonly log: ReactNode;
  readonly memory: ReactNode;
}) {
  const { t, locale } = useI18n();
  const seconds = useSeconds();
  const failed = run.state !== 'running' && (run.state !== 'exited' || run.exit_code !== 0);
  return (
    <div
      className="flex flex-col gap-1 rounded border border-gray-200 px-4 py-2 text-sm"
      data-testid="chat.workvm.run"
      data-job={run.job_id}
      data-state={run.state}
    >
      <div className="flex flex-wrap items-center gap-2">
        <span className="text-xs font-medium text-gray-600">{t(`workvm.run.kind.${run.kind}`)}</span>
        <StateLabel
          label={t(`workvm.run.state.${run.state}`)}
          ring={run.state === 'exited' && failed ? 'bad' : RING[run.state]}
          testId="chat.workvm.run.state"
          data={{ 'data-failed': String(failed) }}
        />
        {run.exit_code !== null && (
          <span className="text-xs text-gray-600" data-testid="chat.workvm.run.exit">
            {t('workvm.run.exit', { code: run.exit_code })}
          </span>
        )}
        {run.state !== 'running' && (
          <span className="text-xs text-gray-500" data-testid="chat.workvm.run.duration">
            {t('workvm.run.duration', { seconds: seconds(run.duration_ms) })}
          </span>
        )}
        <EventTime at={at} />
      </div>
      <code className="break-all font-mono text-xs" data-testid="chat.workvm.run.command">
        {run.command === '' ? t('workvm.run.command.not_stored') : run.command}
      </code>
      {run.resources !== undefined && <ResourcesLine resources={run.resources} />}
      {/* the output is said not to be stored only once the run ended (while it runs it simply has none yet) */}
      {run.output === undefined && run.state === 'running' ? null : run.output === undefined ? (
        <p className="text-xs text-gray-500" data-testid="chat.workvm.run.not-stored">
          {t('workvm.run.output.not_stored')}
        </p>
      ) : run.output === '' ? (
        <p className="text-xs text-gray-500" data-testid="chat.workvm.run.no-output">
          {t('workvm.run.output.empty')}
        </p>
      ) : (
        <details data-testid="chat.workvm.run.output">
          <summary className="flex min-h-11 cursor-pointer items-center gap-2 text-xs text-blue-800">
            {t('workvm.run.output')}
            {outputTruncated(run) && (
              <span className="text-gray-500" data-testid="chat.workvm.run.tail">
                {t('workvm.run.output.tail', { bytes: formatNumber(run.output_bytes, locale) })}
              </span>
            )}
          </summary>
          <pre
            className="max-h-96 overflow-auto whitespace-pre-wrap break-all rounded bg-gray-50 p-2 font-mono text-xs"
            data-testid="chat.workvm.run.text"
          >
            {run.output}
          </pre>
        </details>
      )}
      {log}
      {run.state !== 'running' && memory}
    </div>
  );
}

function Run({ item }: ChatItemProps) {
  const { at, body, seq } = item as TimelineItem;
  const { t } = useI18n();
  const run = parseWorkvmRun(body);
  if (run === null) return <Invalid />;
  const ref = run.log ?? null;
  const log =
    ref === null ? null : <EventLog seq={seq} body={body} runId={run.job_id} log={ref} label={t('workvm.run.log')} />;
  // a job of a dedicated Mac (`workvm_id` is its `mac-…` ID) has no timeline: only the work VM's helper samples one
  const memory = run.workvm_id.startsWith('wvm-') ? <OpenJobMemory id={run.job_id} /> : null;
  return <RunView run={run} at={at} log={log} memory={memory} />;
}

// its memory timeline is a chart: the row is never indented (`ChatItem.charts`)
export const chatItem: ChatItem = { kind: 'workvm.run', Component: Run, charts: true };
