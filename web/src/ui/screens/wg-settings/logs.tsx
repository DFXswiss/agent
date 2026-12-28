// The production logs of a workgroup as the section of its settings and the list page of its log queries show them
// (ADR-775 section 3; `core/wg-settings/productionLogs.ts`): the record read page by page (`usePagedList`), the release
// that comes with its newest page, its switch, and one row of the record.
import { type ReactNode, useCallback, useState } from 'react';
import type { ListPage } from '../../../core/org/pages';
import { requestErrorCode } from '../../../core/requests/client';
import { type LogQuery, type LogsRelease, loadLogs, setLogsRelease } from '../../../core/wg-settings/productionLogs';
import '../../../core/i18n/lazy/wg-settings';
import { TimeSentence } from '../../calm/TimeSentence';
import { useI18n } from '../../i18n';
import type { RowProps } from '../../lists/WindowedList';
import { useAppEnv } from '../../shell/context';
import { usePagedList } from '../members/usePagedList';

export const queryKey = (item: LogQuery) => `${item.operationId}/${item.attempt}`;
export const queryAttributes = () => ({ 'data-testid': 'wg-settings.logs.query' });

/** A sentence of the catalog with its time as the kit's time (relative, or `exact` for "since"), the exact one on
 *  demand. */
export function useWhen(): (time: string, testId: string, text: (at: string) => string, exact?: boolean) => ReactNode {
  const { app } = useAppEnv();
  return (time, testId, text, exact = false) => (
    <TimeSentence
      text={text}
      at={Date.parse(time)}
      now={app.tasks.now()}
      testId={testId}
      {...(exact && { variant: 'exact' as const })}
    />
  );
}

export function QueryRow({ item }: RowProps<LogQuery>) {
  const { t } = useI18n();
  const when = useWhen();
  return (
    <div className="flex flex-col gap-1">
      <code className="break-all text-sm">{item.query}</code>
      <span className="text-xs text-gray-700">
        {when(item.startedAt, 'wg-settings.logs.query.started', (started) =>
          t('wg-settings.logs.row', {
            started,
            outcome: item.outcome ?? t('wg-settings.logs.running'),
            entries: item.entries ?? 0,
            task: item.taskId,
          }),
        )}
      </span>
    </div>
  );
}

interface Release extends LogsRelease {
  readonly configured: boolean;
}

/** The log queries of the workgroup newest first, `limit` a page (the page of the list page without one). */
export function useProductionLogs(wg: string, limit?: number) {
  const { app } = useAppEnv();
  // the release, from the newest page of the record (read before the rows are shown)
  const [release, setRelease] = useState<Release | null>(null);
  const [failed, setFailed] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  // stable per workgroup (`usePagedList`): it depends on `app`, never on `app.tasks`, a getter that answers a new
  // object on every read - as a dependency it gave every render a new `read`, so the list re-read its first page
  // without end and never showed a row
  const read = useCallback(
    async (before: string | null): Promise<ListPage<LogQuery>> => {
      const page = await loadLogs(app.tasks, wg, before, limit);
      if (before === null) {
        setRelease({ released: page.released, setBy: page.setBy, setAt: page.setAt, configured: page.configured });
      }
      return {
        rows: [...page.queries],
        nextBefore: page.nextBefore,
        truncated: false,
        ...(page.total !== undefined && { total: page.total }),
      };
    },
    [app, wg, limit],
  );
  const list = usePagedList(read, queryKey, wg);
  const toggle = async (shown: Release, enabled: boolean) => {
    setBusy(true);
    setFailed(null);
    try {
      const changed = await setLogsRelease(app.tasks, wg, enabled);
      setRelease({ ...shown, ...changed });
    } catch (caught) {
      setFailed(requestErrorCode(caught));
    } finally {
      setBusy(false);
    }
  };
  return { list, release, busy, toggle, code: failed ?? list.code };
}
