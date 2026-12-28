// Claude Code item `tool-group` (client kind, `core/chat/claude.ts` `groupTools`; reference Claude Code 2.1.330): a run
// of tool calls in Claude Code's normal view is one dim line – "Read 1 file, searched for 2 patterns, called platform
// 2 times · 1 failed", the counts in bold, the failures in red – and below it the denials of the run (`parts/Hook.tsx`)
// and, for a call that ended without a result, "Interrupted · What should Claude do instead?". The line opens the calls
// (each `● Name(args)` with its result, `parts/Tool.tsx`) and closes them again; the detailed transcript (Ctrl+O) shows
// every call and every hook decision of the run without the line, as Claude Code does.
import { useId, useState } from 'react';
import { INTERRUPTED, type ToolGroupBody, toolSummary } from '../../core/chat/claude';
import { formatNumber } from '../../core/i18n';
import { isRecord } from '../../core/registry';
import type { TimelineItem } from '../../core/chat/timeline';
import type { ChatItem, ChatItemProps } from '../registries/chat-items';
import { useI18n } from '../i18n';
import { Branch, Counted, LINE_BUTTON, useAgentWord, useDetailed } from '../task-tabs/terminal/look';
import { CLAUDE } from '../task-tabs/terminal/theme';
import { plural } from './parts/common';
import { Denied, HookLine, isDenial } from './parts/Hook';
import { ToolCall } from './parts/Tool';
import '../../core/i18n/lazy/claude';

/** "Read 1 file, called platform 2 times · 1 failed" (module comment). */
function Summary({ items }: { readonly items: readonly TimelineItem[] }) {
  const { t, locale } = useI18n();
  const { parts, failed } = toolSummary(items);
  return (
    <>
      {parts.map((part, index) => {
        const text = t(`claude.group.${part.verb}.${plural(locale, part.count)}`, { target: part.target ?? '' });
        const shown = index === 0 ? text.charAt(0).toUpperCase() + text.slice(1) : text;
        return (
          <span key={`${part.verb} ${part.target ?? ''}`} data-testid="claude.tools.part">
            {index === 0 ? '' : ', '}
            <Counted text={shown} count={formatNumber(part.count, locale)} />
          </span>
        );
      })}
      {failed > 0 && (
        <>
          {' · '}
          <span style={{ color: CLAUDE.error }} data-testid="claude.tools.failed">
            {t('claude.group.failed', { count: formatNumber(failed, locale) })}
          </span>
        </>
      )}
    </>
  );
}

const interrupted = (member: TimelineItem): boolean =>
  member.kind === 'session.tool' &&
  isRecord(member.body) &&
  member.body.is_error === true &&
  member.body.result_summary === INTERRUPTED;

function ToolGroup({ item }: ChatItemProps) {
  const { items } = (item as TimelineItem).body as ToolGroupBody;
  const { t } = useI18n();
  const agent = useAgentWord();
  const detailed = useDetailed();
  const [open, setOpen] = useState(false);
  const calls = useId();
  if (detailed)
    return (
      <div className="flex flex-col gap-5" data-testid="claude.tools" data-open="true">
        {items.map((member) =>
          member.kind === 'session.tool' ? (
            <ToolCall key={member.key} item={member} />
          ) : (
            <HookLine key={member.key} item={member} />
          ),
        )}
      </div>
    );
  return (
    <div className="flex flex-col" data-testid="claude.tools" data-open={open}>
      <div className="flex">
        <span aria-hidden="true" className="w-[2ch] shrink-0" />
        <button
          type="button"
          className={`${LINE_BUTTON} min-w-0 flex-1`}
          style={{ color: CLAUDE.inactive }}
          aria-expanded={open}
          aria-controls={open ? calls : undefined}
          onClick={() => setOpen(!open)}
          data-testid="claude.tools.summary"
        >
          <Summary items={items} />
        </button>
      </div>
      {open ? (
        <div id={calls} className="mt-5 flex flex-col gap-5">
          {items
            .filter((member) => member.kind === 'session.tool')
            .map((member) => (
              <ToolCall key={member.key} item={member} />
            ))}
        </div>
      ) : (
        <>
          <Denied items={items.filter(isDenial)} />
          {items.some(interrupted) && (
            <Branch color={CLAUDE.inactive} testId="claude.tools.interrupted">
              {t('claude.interrupted', { agent })}
            </Branch>
          )}
        </>
      )}
    </div>
  );
}

export const claudeItem: ChatItem = { kind: 'tool-group', Component: ToolGroup };
