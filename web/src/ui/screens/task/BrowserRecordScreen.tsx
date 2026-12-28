// The full action record of a session's platform browser (06-web.md section 5.4b; calm pages C3): route
// `/o/:org/t/:task/sessions/:session/record`, below the session page, whose tab "Browser" shows the ten newest entries
// and "Show all" to here. Every entry, newest first, read in pages of 100 as the list is scrolled, each as the row of
// the tab. The page watches the browser like the tab, so a new action appears by itself; it shows no picture.
import { useCallback, useMemo, useSyncExternalStore } from 'react';
import { useParams } from 'react-router-dom';
import type { RecordEntry } from '../../../core/browser/record';
import type { BrowserWatch } from '../../../core/browser/watch';
import type { TaskRow } from '../../../core/store/slices/tasks';
import { newestFirst, RECORD_READ, recordAttributes, recordKey, RecordRow, useWatch } from '../../browser/record';
import { FullListPage } from '../../calm/FullListPage';
import { useI18n } from '../../i18n';
import { useTaskWords } from './work/parts';
import { useListSorts } from './work/sorts';
import { FailedRead, TaskOfPage } from './work/TaskOfPage';

const NONE: readonly RecordEntry[] = [];
/** What the row says of an entry: the tool and its action, the target, the typed text, the address and the title. */
const entryText = ({ action }: RecordEntry): string =>
  action === null
    ? ''
    : [action.tool, action.action, action.target, action.text, action.url, action.title, action.error, action.notice]
        .filter((part) => part !== null)
        .join(' ');
const nothing = () => () => undefined;

/** The record of `watch` as it is now, null before the watch started. */
const useRecord = (watch: BrowserWatch | null) =>
  useSyncExternalStore(watch?.subscribe ?? nothing, () => watch?.view.record ?? null);

function RecordPage({ row, session }: { readonly row: TaskRow; readonly session: string }) {
  const { t } = useI18n();
  const task = useTaskWords(row);
  const { org_id: org, wg_id: wg, task_id: id } = row;
  const watch = useWatch({ org, wg, task: id, session }, RECORD_READ);
  const record = useRecord(watch);
  const entries = record?.entries ?? NONE;
  const items = useMemo(() => newestFirst(entries), [entries]);
  const code = record?.error ?? null;
  // the record reads on by itself after a failure; the button asks at once
  const again = () => void (record?.more ? watch?.record.older() : watch?.record.pull());
  const failedFirst = code !== null && items.length === 0;
  const loadMore = useCallback(() => void watch?.record.older(), [watch]);
  const paging = {
    hasMore: record?.more ?? false,
    loading: record?.loading ?? false,
    failed: code !== null,
    loadMore,
  };
  const sorts = useListSorts(items, recordKey, { given: 'newest', back: true }, paging);
  return (
    <FullListPage<RecordEntry>
      title={t('browser.record.page.title', { task })}
      back={{
        to: `/o/${encodeURIComponent(org)}/s/${encodeURIComponent(session)}?tab=browser`,
        label: t('browser.record.page.back'),
      }}
      searchLabel={t('browser.record.page.search')}
      searchPlaceholder={t('browser.record.page.search')}
      text={entryText}
      sorts={sorts}
      listId="browser.record"
      items={items}
      getKey={recordKey}
      Row={RecordRow}
      rowAttributes={recordAttributes}
      ready={items.length > 0 || (record !== null && !record.loading && code === null)}
      hasMore={paging.hasMore}
      loading={paging.loading}
      failed={paging.failed}
      onLoadMore={loadMore}
      testId="browser.record.page"
      {...(code !== null &&
        !failedFirst && {
          intro: (
            <FailedRead
              textKey="browser.record.failed"
              code={code}
              retry={again}
              testId="browser.record.page.more-failed"
            />
          ),
        })}
      empty={
        failedFirst ? (
          <FailedRead textKey="browser.record.failed" code={code} retry={again} testId="browser.record.page.failed" />
        ) : (
          <p className="text-sm text-gray-600" data-testid="browser.record.page.empty">
            {t(record === null || record.loading ? 'browser.record.loading' : 'browser.record.empty')}
          </p>
        )
      }
    />
  );
}

export function BrowserRecordScreen() {
  const { session = '' } = useParams();
  return (
    <TaskOfPage testId="browser.record.page">
      {(row) => <RecordPage key={`${row.task_id} ${session}`} row={row} session={session} />}
    </TaskOfPage>
  );
}
