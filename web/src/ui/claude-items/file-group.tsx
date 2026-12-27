// Claude Code item `file-group` (HOT-05, `core/chat/files.ts`): a run of file changes of one session – a checkout or a
// formatter reports thousands – drawn in Claude Code's manner as one call, `● Update(483 files)` with `⎿  Changed 483
// files`; the line opens the newest ten (`chat-items/files.ts`), each drawn as its own change (`parts/File.tsx`), and
// with more "Show all" leads to their list page. Nothing of the list is in the DOM while it is closed.
import { useId, useState } from 'react';
import { Link } from 'react-router-dom';
import type { FileGroupBody } from '../../core/chat/files';
import type { TimelineItem } from '../../core/chat/timeline';
import { formatNumber } from '../../core/i18n';
import type { ChatItem, ChatItemProps } from '../registries/chat-items';
import { useI18n } from '../i18n';
import { Branch, Bullet, Counted, LINE_BUTTON } from '../task-tabs/terminal/look';
import { CLAUDE } from '../task-tabs/terminal/theme';
import { fileKey, newestFiles, useFilesPage } from '../chat-items/files';
import { FileChange } from './parts/File';
import '../../core/i18n/lazy/calm';
import '../../core/i18n/lazy/chat-list';
import '../../core/i18n/lazy/claude';

function FileGroup({ item }: ChatItemProps) {
  const { files } = (item as TimelineItem).body as FileGroupBody;
  const { t, locale } = useI18n();
  const to = useFilesPage(files);
  const id = useId();
  const [open, setOpen] = useState(false);
  const count = formatNumber(files.length, locale);
  return (
    <div data-testid="chat.files" data-count={files.length}>
      <Bullet color={CLAUDE.success}>
        <b>{t('claude.file.edit')}</b>
        {`(${t('claude.files.args', { count })})`}
      </Bullet>
      <Branch>
        <button
          type="button"
          className={LINE_BUTTON}
          aria-expanded={open}
          {...(open && { 'aria-controls': id })}
          onClick={() => setOpen(!open)}
          data-testid="chat.files.toggle"
        >
          <Counted text={t('claude.files.changed')} count={count} />
        </button>
      </Branch>
      {open && (
        <div id={id} className="mt-5 pl-[5ch]">
          <ul className="flex flex-col gap-5" aria-label={t('chat-list.files.label')} data-testid="chat.files.list">
            {newestFiles(files).map((file) => (
              <li key={fileKey(file)} data-testid="chat.files.list.item">
                <FileChange item={file} />
              </li>
            ))}
          </ul>
          {to !== null && (
            <Link className={`${LINE_BUTTON} mt-5 inline-block`} to={to} data-testid="chat.files.show-all">
              {t('calm.overview.show-all.unknown')}
            </Link>
          )}
        </div>
      )}
    </div>
  );
}

export const claudeItem: ChatItem = { kind: 'file-group', Component: FileGroup };
