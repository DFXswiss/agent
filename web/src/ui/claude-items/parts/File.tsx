// A file change as Claude Code draws the call that made it (reference Claude Code 2.1.330). A new `session.file` event
// carries no patch (owner decision of 2026-12-12, ADR-025 addendum: the hub stores no copy of code, git holds the
// change): `● Update(path)` with `⎿  Updated path`, a written file `● Write(path)` with `⎿  Wrote path`, a deleted file
// `● Delete(path)` with `⎿  Deleted path`. The frontend shows what the database holds: an event stored before that
// decision that holds a patch is drawn as Claude Code draws it - `⎿  Added 1 line, removed 1 line` and the numbered rows
// of the diff (removed rows on Claude Code's red, added rows on its green, the other rows with a dim number), a new
// file `⎿  Wrote 3 lines to path` with its numbered lines; the rows fold after `DIFF_ROWS` (a new file after
// `WRITE_ROWS`) into "… +N lines (ctrl+o to expand)". The diff comes from the stored patch (`core/chat/claude.ts`
// `diffRows`).
import { useState } from 'react';
import { type DiffRow, diffRows } from '../../../core/chat/claude';
import { formatNumber } from '../../../core/i18n';
import { isRecord } from '../../../core/registry';
import type { TimelineItem } from '../../../core/chat/timeline';
import { useI18n } from '../../i18n';
import { Branch, Bullet, Counted, LINE_BUTTON, useDetailed } from '../../task-tabs/terminal/look';
import { CLAUDE, DIFF_ADDED_SIGN, DIFF_REMOVED_SIGN } from '../../task-tabs/terminal/theme';
import { plural } from './common';
import '../../../core/i18n/lazy/claude';

const OPS = new Set(['write', 'edit', 'delete']);
/** Rows of a stored diff and of a stored new file's preview shown before "… +N lines". */
export const DIFF_ROWS = 50;
export const WRITE_ROWS = 10;
/** The summary below the head of a change without a stored patch, per operation. */
const SUMMARY: Readonly<Record<string, string>> = {
  write: 'claude.file.written',
  edit: 'claude.file.updated',
  delete: 'claude.file.deleted',
};

/** Per kind of row: its background, the colour of its number and sign, and the sign. */
const ROW_STYLE: Readonly<
  Record<DiffRow['kind'], { readonly background?: string; readonly color: string; readonly sign: string }>
> = {
  add: { background: CLAUDE.diffAdded, color: DIFF_ADDED_SIGN, sign: '+' },
  remove: { background: CLAUDE.diffRemoved, color: DIFF_REMOVED_SIGN, sign: '-' },
  context: { color: CLAUDE.inactive, sign: ' ' },
  gap: { color: CLAUDE.inactive, sign: ' ' },
};

function Row({ row, width, signs }: { readonly row: DiffRow; readonly width: number; readonly signs: boolean }) {
  const style = ROW_STYLE[row.kind];
  const number = row.number === null ? '' : String(row.number);
  return (
    <div
      className="flex whitespace-pre-wrap [overflow-wrap:anywhere]"
      style={{ background: signs ? style.background : undefined }}
      data-testid="claude.diff.row"
      data-kind={row.kind}
    >
      <span className="shrink-0 whitespace-pre" style={{ color: signs ? style.color : CLAUDE.inactive }}>
        {` ${number.padStart(width)} ${signs ? style.sign : ''}`}
      </span>
      <span className="min-w-0 flex-1" style={{ color: row.kind === 'gap' ? CLAUDE.inactive : undefined }}>
        {row.text}
      </span>
    </div>
  );
}

/** A change stored with its patch (before 2026-12-12): Claude Code's summary and the numbered rows of the diff. */
function StoredPatch({ path, op, patch }: { readonly path: string; readonly op: string; readonly patch: string }) {
  const { t, locale } = useI18n();
  const detailed = useDetailed();
  const [open, setOpen] = useState(false);
  const created = /^--- \/dev\/null$/m.test(patch);
  const name = op === 'delete' ? 'delete' : created ? 'write' : 'edit';
  const diff = op === 'delete' ? null : diffRows(patch);
  const limit = created ? WRITE_ROWS : DIFF_ROWS;
  const rows = diff === null ? [] : detailed || open ? diff.rows : diff.rows.slice(0, limit);
  const hidden = diff === null ? 0 : diff.rows.length - rows.length;
  const width = String(Math.max(0, ...rows.map((row) => row.number ?? 0))).length;
  // "Added 2 lines, removed 1 line", "Removed 1 line", "Wrote 3 lines to notes.md" (the first word capitalised)
  const parts: [string, number][] =
    diff === null
      ? []
      : created
        ? [['wrote', diff.added]]
        : [
            ...(diff.added > 0 ? ([['added', diff.added]] as [string, number][]) : []),
            ...(diff.removed > 0 ? ([['removed', diff.removed]] as [string, number][]) : []),
          ];
  let summary;
  if (op === 'delete') summary = t('claude.file.deleted', { path });
  else if (parts.length === 0) summary = t('claude.file.updated', { path });
  else
    summary = parts.map(([key, value], index) => {
      const text = t(`claude.file.${key}.${plural(locale, value)}`, { path });
      return (
        <span key={key}>
          {index === 0 ? '' : ', '}
          <Counted text={index === 0 ? capitalised(text) : text} count={formatNumber(value, locale)} />
        </span>
      );
    });
  return (
    <div data-testid="chat.file" data-op={op}>
      <Bullet color={CLAUDE.success}>
        <b>{t(`claude.file.${name}`)}</b>
        <span data-testid="chat.file.path">{`(${path})`}</span>
      </Bullet>
      <Branch testId="claude.file.summary">{summary}</Branch>
      {rows.length > 0 && (
        <div className="pl-[5ch]" data-testid="chat.file.patch">
          {rows.map((row, index) => (
            <Row key={index} row={row} width={width} signs={!created} />
          ))}
        </div>
      )}
      {hidden > 0 && (
        <Branch first={false}>
          <button
            type="button"
            className={LINE_BUTTON}
            style={{ color: CLAUDE.inactive }}
            onClick={() => setOpen(true)}
            data-testid="claude.file.more"
          >
            {t(`claude.more.${plural(locale, hidden)}`, { count: formatNumber(hidden, locale) })}
          </button>
        </Branch>
      )}
    </div>
  );
}

export function FileChange({ item }: { readonly item: TimelineItem }) {
  const { t } = useI18n();
  const { body } = item;
  const path = isRecord(body) && typeof body.path === 'string' ? body.path : '';
  const op = isRecord(body) && typeof body.op === 'string' && OPS.has(body.op) ? body.op : 'edit';
  const patch = isRecord(body) && typeof body.patch === 'string' ? body.patch : null;
  if (patch !== null) return <StoredPatch path={path} op={op} patch={patch} />;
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

const capitalised = (text: string): string => text.charAt(0).toUpperCase() + text.slice(1);
