// Shared parts of the renderers of the tab "Claude Code" (ADR-105 addendum of 2026-12-02): the plural form of a
// catalog key, the model of a session in Claude Code's words, the meta line of an item (time and author or model in
// the detailed transcript), and output lines below `⎿` that fold after `FOLD_LINES` lines into "… +N lines (ctrl+o to
// expand)" as Claude Code does – a click opens them, the detailed transcript shows them all; a very long text shows
// `CLIP_CHARS` characters at a time with "Show more" and "Download" (HOT-05).
import { useState } from 'react';
import { labelledModel } from '../../../core/chat/claude';
import type { TimelineItem } from '../../../core/chat/timeline';
import { binding } from '../../../core/sessions/binding';
import { formatNumber } from '../../../core/i18n';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { useClipped } from '../../lists/Clipped';
import { useAppEnv } from '../../shell/context';
import { Branch, LINE_BUTTON, Meta, useDetailed } from '../../task-tabs/terminal/look';
import { CLAUDE } from '../../task-tabs/terminal/theme';
import '../../../core/i18n/lazy/claude';

/** The plural form of `count` for a catalog key (`<key>.one`, `<key>.other`). */
export const plural = (locale: string, count: number): 'one' | 'other' =>
  new Intl.PluralRules(locale).select(count) === 'one' ? 'one' : 'other';

/** The model of session `id` in words (`labelledModel`), else null. A bound session (ADR-791) shows the model it is
 * bound to with its provider family; an unbound one (an older hub) the model it runs on. */
export function useModel(id: string | null): string | null {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const entry = useStore((state) => (id === null ? undefined : state.tasks.sessions[id]), app.store);
  const bound = binding(entry);
  const running = entry?.row.model_id ?? null;
  // the hub's name belongs to the model the session runs on
  const label = entry?.row.model_label;
  if (bound !== null) {
    const { family, modelId } = bound;
    // an older hub names the running model only
    const named = bound.label ?? (modelId === running ? label : null);
    const model = modelId === null ? t('claude.binding.default') : labelledModel(modelId, named);
    return t(`claude.binding.${family}`, { model });
  }
  return running === null ? null : labelledModel(running, label);
}

/** The meta line of an item of the session: its time, its subagent's label and the session's model. */
export function SessionMeta({ item }: { readonly item: TimelineItem }) {
  const { t } = useI18n();
  const model = useModel(item.sessionId);
  const label = item.subagent === null ? null : t('task.chat.subagent', { path: item.subagent.path.join('.') });
  const who = [label, model].filter((part): part is string => part !== null).join(' · ');
  return <Meta at={item.at} who={who === '' ? null : who} />;
}

/** Lines Claude Code shows before "… +N lines". */
export const FOLD_LINES = 3;

/** `lines` below `⎿` (module comment); `first` false continues an earlier `⎿`. */
export function FoldedLines({
  lines,
  color,
  testId,
  first = true,
}: {
  readonly lines: readonly string[];
  readonly color?: string | undefined;
  readonly testId: string;
  readonly first?: boolean;
}) {
  const { t, locale } = useI18n();
  const detailed = useDetailed();
  const [open, setOpen] = useState(false);
  const all = detailed || open || lines.length <= FOLD_LINES + 1;
  const shown = all ? lines : lines.slice(0, FOLD_LINES);
  const { shown: text, more } = useClipped(shown.join('\n'), { controls: testId });
  const hidden = lines.length - shown.length;
  return (
    <>
      <Branch color={color} testId={testId} first={first}>
        {text}
      </Branch>
      {more !== null && <Branch first={false}>{more}</Branch>}
      {hidden > 0 && (
        <Branch first={false}>
          <button
            type="button"
            className={LINE_BUTTON}
            style={{ color: CLAUDE.inactive }}
            onClick={() => setOpen(true)}
            data-testid={`${testId}.expand`}
          >
            {t(`claude.more.${plural(locale, hidden)}`, { count: formatNumber(hidden, locale) })}
          </button>
        </Branch>
      )}
    </>
  );
}
