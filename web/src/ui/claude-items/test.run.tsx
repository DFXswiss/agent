// Claude Code item `test.run` (ADR-080, 13-work-vm.md section 12): a test run in its own fresh VM, in the form Claude
// Code gives a shell command – `● Kind(command)`, the bullet dim while it runs, green when it passed, red when it
// failed – with `⎿` lines: the summary ("Tests: 3 failed, 12 passed", red for a failed run), state, exit code,
// duration and the time until the VM was ready, the reason of an error or cancellation (also a run the hub ended with
// `device_failed`, `shownRun`), the size the run got and why, the output tail folded like Claude Code's output and the
// run's log. A body that does not follow the contract is a dim line with the code.
import type { TimelineItem } from '../../core/chat/timeline';
import { textLines } from '../../core/chat/claude';
import { parseTestRun, runFailed, shownRun } from '../../core/chat/testrun';
import type { ChatItem, ChatItemProps } from '../registries/chat-items';
import { useSummaryText } from '../chat-items/test.run';
import { useResourcesText } from '../chat-items/workvm.run';
import { useSeconds } from '../countdown/parts';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import { EventLog } from '../logs/LogView';
import { useAppEnv } from '../shell/context';
import { Branch, Bullet, CLAUDE_LINES, Meta } from '../task-tabs/terminal/look';
import { CLAUDE } from '../task-tabs/terminal/theme';
import { FoldedLines } from './parts/common';
import { ClaudeInvalid } from './workvm.run';
import '../../core/i18n/lazy/testrun';

function Item({ item }: ChatItemProps) {
  const { at, body, seq } = item as TimelineItem;
  const { app } = useAppEnv();
  const { t } = useI18n();
  const seconds = useSeconds();
  const summaryText = useSummaryText();
  const resourcesText = useResourcesText();
  const run = parseTestRun(body);
  const operation = useStore(
    (state) => (run === null ? undefined : state.operations.rows[run.operation_id]),
    app.store,
  );
  if (run === null) return <ClaudeInvalid />;
  const shown = shownRun(run, operation);
  const failed = runFailed(shown);
  const summary = summaryText(run.summary);
  const facts = [
    t(`testrun.state.${shown.state}`),
    ...(run.exit_code === null ? [] : [t('testrun.exit', { code: run.exit_code })]),
    ...(run.state === 'running' ? [] : [t('testrun.duration', { seconds: seconds(run.duration_ms) })]),
    ...(run.ready_ms > 0 ? [t('testrun.ready', { seconds: seconds(run.ready_ms) })] : []),
  ];
  const resources = run.resources === undefined ? null : resourcesText(run.resources);
  // a tail of white space only has no line to show either
  const tail = textLines(run.tail ?? '');
  return (
    <div data-testid="chat.test.run" data-run={run.run_id} data-state={shown.state}>
      <Meta at={at} who={null} />
      <Bullet color={shown.state === 'running' ? CLAUDE.inactive : failed ? CLAUDE.error : CLAUDE.success}>
        <b>{t(`testrun.kind.${run.kind}`)}</b>
        <span data-testid="chat.test.run.command">{`(${run.command === '' ? t('testrun.command.not_stored') : run.command})`}</span>
      </Bullet>
      {summary !== null && (
        <Branch color={failed ? CLAUDE.error : undefined} testId="chat.test.run.summary">
          <span data-failed={failed}>{summary}</span>
        </Branch>
      )}
      <Branch first={summary === null} color={CLAUDE.inactive} testId="chat.test.run.state">
        <span data-failed={failed}>{facts.join(' · ')}</span>
      </Branch>
      {shown.reason !== null && (
        <Branch first={false} color={CLAUDE.inactive} testId="chat.test.run.reason">
          <span data-reason={shown.reason}>{t('testrun.reason', { reason: t(`testrun.reason.${shown.reason}`) })}</span>
        </Branch>
      )}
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
      {run.tail === undefined && run.state === 'running' ? null : run.tail === undefined ? (
        <Branch first={false} color={CLAUDE.inactive} testId="chat.test.run.not-stored">
          {t('testrun.tail.not_stored')}
        </Branch>
      ) : tail.length === 0 ? (
        <Branch first={false} color={CLAUDE.inactive} testId="chat.test.run.no-tail">
          {t('testrun.tail.empty')}
        </Branch>
      ) : (
        <FoldedLines lines={tail} testId="chat.test.run.text" first={false} />
      )}
      {run.log !== null && (
        <div className={`pl-[5ch] ${CLAUDE_LINES}`}>
          <EventLog seq={seq} body={body} runId={run.run_id} log={run.log} label={t('testrun.log')} />
        </div>
      )}
    </div>
  );
}

export const claudeItem: ChatItem = { kind: 'test.run', Component: Item };
