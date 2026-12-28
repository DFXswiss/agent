// Chat item `file-group` (06-web.md section 5.2, HOT-05): a run of file changes of one session as one row – "483 files
// changed" with the time span. "Show files" opens the newest ten of them (`files.ts`), each with its size, and with
// more "Show all" leads to their list page. Nothing of the list is in the DOM while the group is closed.
import '../../core/i18n/lazy/chat-list';
import { useId, useState } from 'react';
import type { FileGroupBody } from '../../core/chat/files';
import type { TimelineItem } from '../../core/chat/timeline';
import { formatNumber } from '../../core/i18n';
import { Overview, OverviewList } from '../calm/Overview';
import type { ChatItem, ChatItemProps } from '../registries/chat-items';
import { useI18n } from '../i18n';
import { EventTime } from '../task-tabs/chat/EventTime';
import { FileChange } from './file/FileChange';
import { fileKey, newestFiles, useFilesPage } from './files';

function File({ item }: { readonly item: TimelineItem }) {
  return <FileChange item={item} />;
}

const LINK = 'min-h-11 self-start py-2 text-left text-blue-800 underline';

function FileGroup({ item }: ChatItemProps) {
  const { at, body } = item as TimelineItem;
  const { files, last } = body as FileGroupBody;
  const { t, locale } = useI18n();
  const to = useFilesPage(files);
  const id = useId();
  const [open, setOpen] = useState(false);
  return (
    <div className="flex flex-col gap-1 text-sm" data-testid="chat.files" data-count={files.length}>
      <p className="flex flex-wrap items-center gap-2">
        <span data-testid="chat.files.summary">
          {t('chat-list.files.summary', { count: formatNumber(files.length, locale) })}
        </span>
        <EventTime at={at} />
        <span aria-hidden="true">–</span>
        <EventTime at={last} />
      </p>
      <button
        type="button"
        className={LINK}
        aria-expanded={open}
        {...(open && { 'aria-controls': id })}
        onClick={() => setOpen(!open)}
        data-testid="chat.files.toggle"
      >
        {t(open ? 'chat-list.files.hide' : 'chat-list.files.show')}
      </button>
      {open && (
        <div id={id}>
          <Overview total={null} more={to !== null} {...(to !== null && { allTo: to })} testId="chat.files" inner>
            <OverviewList<TimelineItem>
              items={newestFiles(files)}
              getKey={fileKey}
              Row={File}
              label={t('chat-list.files.label')}
              framed={false}
              testId="chat.files.list"
            />
          </Overview>
        </div>
      )}
    </div>
  );
}

export const chatItem: ChatItem = { kind: 'file-group', Component: FileGroup };
