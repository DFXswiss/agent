// One file change (06-web.md section 5.2), a line of the timeline: the state ring with "Changed" (or "Deleted"), `path` with its size and its time; the chat item
// `session.file` and each file of a `file-group`. A new `session.file` event carries no patch (owner decision of
// 2026-12-12, ADR-025 addendum: the hub stores no copy of code, git holds the change). The frontend shows what the
// database holds: an event stored before that decision that holds a patch shows it behind a button (`FilePatch`), as
// stored.
import { formatBytes } from '../../../core/monitoring/units';
import { isRecord } from '../../../core/registry';
import type { TimelineItem } from '../../../core/chat/timeline';
import { useI18n } from '../../i18n';
import { EventTime } from '../../task-tabs/chat/EventTime';
import { FilePatch } from './FilePatch';
import { StateLabel } from '../../calm/StateLabel';

const OPS = new Set(['write', 'edit', 'delete']);

/** The size of a written or changed file, else null (a deletion, a summary of many files, an invalid value); shown
 * in binary units by the monitoring's `formatBytes` (`12 B`, `1.2 KiB`). */
function sizeOf(body: unknown, op: string): number | null {
  if (op === 'delete' || !isRecord(body)) return null;
  const { size } = body;
  return typeof size === 'number' && Number.isSafeInteger(size) && size >= 0 ? size : null;
}

export function FileChange({ item }: { readonly item: TimelineItem }) {
  const { at, body } = item;
  const { t, locale } = useI18n();
  const path = isRecord(body) && typeof body.path === 'string' ? body.path : '';
  const op = isRecord(body) && typeof body.op === 'string' && OPS.has(body.op) ? body.op : 'edit';
  const size = sizeOf(body, op);
  const patch = isRecord(body) && typeof body.patch === 'string' ? body.patch : null;
  return (
    <div className="flex flex-col gap-1 text-sm" data-testid="chat.file" data-op={op}>
      <p className="flex flex-wrap items-center gap-2">
        {/* the line's state ring and word: changed or written, deleted */}
        <StateLabel label={t(`task.chat.file.${op}`)} ring={op === 'delete' ? 'cancel' : 'done'} code={op} />
        <code className="break-all font-mono text-xs" data-testid="chat.file.path">
          {path}
        </code>
        {size !== null && (
          <span className="text-xs text-gray-500" data-testid="chat.file.size">
            {formatBytes(size, locale)}
          </span>
        )}
        <EventTime at={at} />
      </p>
      {patch !== null && <FilePatch patch={patch} />}
    </div>
  );
}
