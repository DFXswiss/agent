// The full action record of a session's platform browser (06-web.md section 5.4b; calm pages C3): route
// `/o/:org/t/:task/sessions/:session/record`, below the session page, whose tab "Browser" shows the ten newest entries
// and "Show all" to here. Every entry, newest first, read in pages of 100 as the list is scrolled, each as the row of
// the tab. The page watches the browser like the tab, so a new action appears by itself; it shows no picture.
import { useMemo, useSyncExternalStore } from 'react';
import { useParams } from 'react-router-dom';
import type { RecordEntry } from '../../../core/browser/record';
import type { BrowserWatch } from '../../../core/browser/watch';
import type { TaskRow } from '../../../core/store/slices/tasks';
import { newestFirst, RECORD_READ, recordAttributes, recordKey, RecordRow, useWatch } from '../../browser/record';
import { FullListPage } from '../../calm/FullListPage';
import { useI18n } from '../../i18n';
import { useTaskWords } from './work/parts';
import { FailedRead, TaskOfPage } from './work/TaskOfPage';

const NONE: readonly RecordEntry[] = [];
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
  return (
    <FullListPage<RecordEntry>
      title={t('browser.record.page.title', { task })}
      back={{
        to: `/o/${encodeURIComponent(org)}/s/${encodeURIComponent(session)}?tab=browser`,
        label: t('browser.record.page.back'),
      }}
      listId="browser.record"
      items={items}
      getKey={recordKey}
      Row={RecordRow}
      rowAttributes={recordAttributes}
      ready={items.length > 0 || (record !== null && !record.loading && code === null)}
      hasMore={record?.more ?? false}
      loading={record?.loading ?? false}
      failed={code !== null}
      onLoadMore={() => void watch?.record.older()}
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
