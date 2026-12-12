// A file change as Claude Code draws the call that made it (reference Claude Code 2.1.330): `● Update(path)` with
// `⎿  Updated path`, a written file `● Write(path)` with `⎿  Wrote path`, a deleted file `● Delete(path)` with
// `⎿  Deleted path`. A `session.file` event carries no patch (owner decision of 2026-12-12, ADR-025 addendum: the hub
// stores no copy of code, git holds the change), so no diff rows are drawn. An event stored before that decision may
// still hold a patch: it is drawn the same way and its patch is not read.
import { isRecord } from '../../../core/registry';
import type { TimelineItem } from '../../../core/chat/timeline';
import { useI18n } from '../../i18n';
import { Branch, Bullet } from '../../task-tabs/terminal/look';
import { CLAUDE } from '../../task-tabs/terminal/theme';
import '../../../core/i18n/lazy/claude';

const OPS = new Set(['write', 'edit', 'delete']);
/** The summary below the head per operation. */
const SUMMARY: Readonly<Record<string, string>> = {
  write: 'claude.file.wrote',
  edit: 'claude.file.updated',
  delete: 'claude.file.deleted',
};

export function FileChange({ item }: { readonly item: TimelineItem }) {
  const { t } = useI18n();
  const { body } = item;
  const path = isRecord(body) && typeof body.path === 'string' ? body.path : '';
  const op = isRecord(body) && typeof body.op === 'string' && OPS.has(body.op) ? body.op : 'edit';
  return (
    <div data-testid="chat.file" data-op={op}>
      <Bullet color={CLAUDE.success}>
        <b>{t(`claude.file.${op}`)}</b>
        <span data-testid="chat.file.path">{`(${path})`}</span>
      </Bullet>
      <Branch testId="claude.file.summary">{t(SUMMARY[op]!, { path })}</Branch>
    </div>
  );
}
