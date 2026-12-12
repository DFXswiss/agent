// Claude Code item `workvm.run` (13-work-vm.md sections 8 and 10): a job of the session's work VM is the platform's
// own, drawn in the form Claude Code gives a shell command – `● Kind(command)`, the bullet dim while it runs, green
// for exit code 0 and red otherwise – with `⎿` lines in the secondary colour: state, exit code, duration and the size
// the job got and why (ADR-390, without a declaration in Claude Code's warning colour); then the output tail, folded
// after three lines like Claude Code's output (`parts/common.tsx`), "(No output)" for none, and the job's full log
// when the event holds less than the output. A body that does not follow the contract is a dim line with the code.
import type { TimelineItem } from '../../core/chat/timeline';
import { outputTruncated, parseWorkvmRun } from '../../core/chat/workvm';
import { formatNumber } from '../../core/i18n';
import type { ChatItem, ChatItemProps } from '../registries/chat-items';
import { useResourcesText } from '../chat-items/workvm.run';
import { useSeconds } from '../countdown/parts';
import { useI18n } from '../i18n';
import { EventLog } from '../logs/LogView';
import { Branch, Bullet, CLAUDE_LINES, ClaudeLine, Meta } from '../task-tabs/terminal/look';
import { CLAUDE } from '../task-tabs/terminal/theme';
import { FoldedLines } from './parts/common';
import { textLines } from '../../core/chat/claude';
import '../../core/i18n/lazy/workvm';

/** A verified body that does not follow the contract (06-web.md section 1). */
export function ClaudeInvalid() {
  const { t } = useI18n();
  return (
    <ClaudeLine dim testId="chat.workvm.invalid">
      {t('task.chat.unverifiable', { code: 'body_invalid' })}
    </ClaudeLine>
  );
}

function Run({ item }: ChatItemProps) {
  const { at, body, seq } = item as TimelineItem;
  const { t, locale } = useI18n();
  const seconds = useSeconds();
  const resourcesText = useResourcesText();
  const run = parseWorkvmRun(body);
  if (run === null) return <ClaudeInvalid />;
  const running = run.state === 'running';
  const failed = !running && (run.state !== 'exited' || run.exit_code !== 0);
  const facts = [
    t(`workvm.run.state.${run.state}`),
    ...(run.exit_code === null ? [] : [t('workvm.run.exit', { code: run.exit_code })]),
    ...(running ? [] : [t('workvm.run.duration', { seconds: seconds(run.duration_ms) })]),
  ];
  const resources = run.resources === undefined ? null : resourcesText(run.resources);
  // output of white space only has no line to show either
  const lines = textLines(run.output ?? '');
  return (
    <div data-testid="chat.workvm.run" data-job={run.job_id} data-state={run.state}>
      <Meta at={at} who={null} />
      <Bullet color={running ? CLAUDE.inactive : failed ? CLAUDE.error : CLAUDE.success}>
        <b>{t(`workvm.run.kind.${run.kind}`)}</b>
        <span data-testid="chat.workvm.run.command">{`(${run.command === '' ? t('workvm.run.command.not_stored') : run.command})`}</span>
      </Bullet>
      <Branch color={CLAUDE.inactive} testId="chat.workvm.run.state">
        <span data-failed={failed}>{facts.join(' · ')}</span>
      </Branch>
      {resources !== null && (
        <Branch
          first={false}
          color={resources.declared ? CLAUDE.inactive : CLAUDE.warning}
          testId="chat.workvm.resources"
        >
          {resources.text}
        </Branch>
      )}
      {/* the output is said not to be stored only once the run ended (while it runs it simply has none yet) */}
      {run.output === undefined && run.state === 'running' ? null : run.output === undefined ? (
        <Branch first={false} color={CLAUDE.inactive} testId="chat.workvm.run.not-stored">
          {t('workvm.run.output.not_stored')}
        </Branch>
      ) : lines.length === 0 ? (
        <Branch first={false} color={CLAUDE.inactive} testId="chat.workvm.run.no-output">
          {t('workvm.run.output.empty')}
        </Branch>
      ) : (
        <FoldedLines lines={lines} testId="chat.workvm.run.text" first={false} />
      )}
      {outputTruncated(run) && (
        <Branch first={false} color={CLAUDE.inactive} testId="chat.workvm.run.tail">
          {t('workvm.run.output.tail', { bytes: formatNumber(run.output_bytes, locale) })}
        </Branch>
      )}
      {run.log != null && (
        <div className={`pl-[5ch] ${CLAUDE_LINES}`}>
          <EventLog seq={seq} body={body} runId={run.job_id} log={run.log} label={t('workvm.run.log')} />
        </div>
      )}
    </div>
  );
}

export const claudeItem: ChatItem = { kind: 'workvm.run', Component: Run };
