// One tool call as Claude Code's detailed transcript draws it (reference Claude Code 2.1.330): `● Name(args)` with the
// bullet green for a result and red for a failure and the name in bold, below it `⎿` and the result – "Read 2 lines",
// "12 lines of output" (an event keeps only the line count of a result since the owner's decision of 2026-12-12; an
// older event shows "Found 1 file" with the paths or the output), "Error: …" in red, or for a call that ended without a
// result "Interrupted · What should Claude do instead?". The head comes from the call's input facts
// (`core/chat/claude.ts`).
import { resultLines, toolHead, toolResult } from '../../../core/chat/claude';
import { formatNumber } from '../../../core/i18n';
import { isRecord } from '../../../core/registry';
import type { TimelineItem } from '../../../core/chat/timeline';
import { useI18n } from '../../i18n';
import { Branch, Bullet, Counted, useAgentWord } from '../../task-tabs/terminal/look';
import { CLAUDE } from '../../task-tabs/terminal/theme';
import { FoldedLines, plural } from './common';
import '../../../core/i18n/lazy/claude';

const text = (body: unknown, field: string): string =>
  isRecord(body) && typeof body[field] === 'string' ? body[field] : '';

export function ToolCall({ item }: { readonly item: TimelineItem }) {
  const { t, locale } = useI18n();
  const agent = useAgentWord();
  const { body } = item;
  const name = text(body, 'name');
  const failed = isRecord(body) && body.is_error === true;
  const head = toolHead(name, text(body, 'input'), text(body, 'input_summary'));
  const result = toolResult(name, text(body, 'result_summary'), failed, resultLines(body));
  const first = result.lines[0] ?? '';
  const prefixed = result.error && !first.startsWith('Error');
  return (
    <div data-testid="claude.tool" data-error={failed}>
      <Bullet color={failed ? CLAUDE.error : CLAUDE.success}>
        <b data-testid="claude.tool.name">{head.name}</b>
        <span data-testid="claude.tool.args">{head.args === '' ? '' : `(${head.args})`}</span>
      </Bullet>
      {result.interrupted ? (
        <Branch color={CLAUDE.inactive} testId="claude.tool.interrupted">
          {t('claude.interrupted', { agent })}
        </Branch>
      ) : (
        <>
          {result.summary !== null && (
            <Branch testId="claude.tool.summary">
              <Counted
                text={t(
                  `claude.result.${result.summary.key}${result.summary.key === 'empty' ? '' : `.${plural(locale, result.summary.count)}`}`,
                )}
                count={formatNumber(result.summary.count, locale)}
              />
            </Branch>
          )}
          {result.lines.length > 0 && (
            <FoldedLines
              lines={prefixed ? [t('claude.result.error', { text: first }), ...result.lines.slice(1)] : result.lines}
              color={result.error ? CLAUDE.error : undefined}
              testId="claude.tool.result"
              first={result.summary === null}
            />
          )}
        </>
      )}
    </div>
  );
}
