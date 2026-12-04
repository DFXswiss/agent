// Claude Code item `file-group` (HOT-05, `core/chat/files.ts`): a run of file changes of one session – a checkout or a
// formatter reports thousands – drawn in Claude Code's manner as one call, `● Update(483 files)` with `⎿  Changed 483
// files`; the line opens the files, a `WindowedList` (ADR-086) of `FILES_PAGE` at a time, each drawn as its own change
// (`parts/File.tsx`). Nothing of the list is in the DOM while it is closed.
import { useId, useState } from 'react';
import type { FileGroupBody } from '../../core/chat/files';
import type { TimelineItem } from '../../core/chat/timeline';
import { formatNumber } from '../../core/i18n';
import type { ChatItem, ChatItemProps } from '../registries/chat-items';
import { FILES_MAX, FILES_PAGE } from '../chat-items/file-group';
import { useI18n } from '../i18n';
import { WindowedList } from '../lists/WindowedList';
import { Branch, Bullet, Counted, LINE_BUTTON } from '../task-tabs/terminal/look';
import { CLAUDE } from '../task-tabs/terminal/theme';
import { FileChange } from './parts/File';
import '../../core/i18n/lazy/claude';

const fileKey = (file: TimelineItem): string => file.key;

function File({ item }: { readonly item: TimelineItem }) {
  return <FileChange item={item} />;
}

function FileGroup({ item }: ChatItemProps) {
  const { files } = (item as TimelineItem).body as FileGroupBody;
  const { t, locale } = useI18n();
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
          <WindowedList
            listId="chat.files"
            items={files}
            getKey={fileKey}
            Row={File}
            newest="start"
            size={FILES_PAGE}
            page={FILES_PAGE}
            maxRows={FILES_MAX}
            className="flex flex-col gap-5"
            testId="chat.files.list"
            testIds={{ older: 'chat.files.more', newer: 'chat.files.previous', newest: 'chat.files.first' }}
            labels={{
              older: 'chat-list.files.more',
              newer: 'chat-list.files.previous',
              newest: 'chat-list.files.first',
            }}
          />
        </div>
      )}
    </div>
  );
}

export const claudeItem: ChatItem = { kind: 'file-group', Component: FileGroup };
