// Production logs of a workgroup (ADR-775 section 3; `core/wg-settings/productionLogs.ts`): whether its sessions may
// query the production logs through the hub, a switch for the admins of the organization, and the record of the log
// queries of its sessions newest first (the LogQL text and metadata, never a log line). The record is a
// `WindowedList` (ADR-086 section 1) over the hub's list read page by page on request (`usePagedList`); the
// release comes with its newest page. The one place of this view; the audit view lists the same queries as `loki.read`
// rows by their metadata.
import { type ReactNode, useCallback, useId, useState } from 'react';
import type { ListPage } from '../../../core/org/pages';
import { requestErrorCode } from '../../../core/requests/client';
import { type LogQuery, type LogsRelease, loadLogs, setLogsRelease } from '../../../core/wg-settings/productionLogs';
import { useI18n } from '../../i18n';
import { type RowProps, WindowedList } from '../../lists/WindowedList';
import { useAppEnv } from '../../shell/context';
import { MAX_ROWS, PAGE, sameValue } from '../members/lists';
import { usePagedList } from '../members/usePagedList';
import '../../../core/i18n/lazy/wg-settings';
import { BUTTON as KIT_BUTTON } from '../members/ActionDialog';
import { CARD_SECTION, CARD_TITLE } from '../../calm/Card';
import { Info, InfoRow } from '../../calm/Info';
import { TimeSentence } from '../../calm/TimeSentence';

const BUTTON = `${KIT_BUTTON} self-start`;
const NO_ROWS: readonly LogQuery[] = [];

const queryKey = (item: LogQuery) => `${item.operationId}/${item.attempt}`;
const queryAttributes = () => ({ 'data-testid': 'wg-settings.logs.query' });

/** A sentence of the catalog with its time as the kit's time (relative, or `exact` for "since"), the exact one on
 *  demand. */
function useWhen(): (time: string, testId: string, text: (at: string) => string, exact?: boolean) => ReactNode {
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

function QueryRow({ item }: RowProps<LogQuery>) {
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

export function ProductionLogsSection({ wg, admin }: { readonly wg: string; readonly admin: boolean }) {
  const { app } = useAppEnv();
  const { t, error } = useI18n();
  const id = useId();
  const when = useWhen();
  // the release, from the newest page of the record (read before the rows are shown)
  const [release, setRelease] = useState<Release | null>(null);
  const [failed, setFailed] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  // stable per workgroup (`usePagedList`): it depends on `app`, never on `app.tasks`, a getter that answers a new object
  // on every read - as a dependency it gave every render a new `read`, so the list re-read its first page without end
  // and never showed a row
  const read = useCallback(
    async (before: string | null): Promise<ListPage<LogQuery>> => {
      const page = await loadLogs(app.tasks, wg, before);
      if (before === null) {
        setRelease({ released: page.released, setBy: page.setBy, setAt: page.setAt, configured: page.configured });
      }
      return { rows: [...page.queries], nextBefore: page.nextBefore, truncated: false };
    },
    [app, wg],
  );
  const list = usePagedList(read, queryKey, wg);
  const rows = list.rows ?? NO_ROWS;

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

  const code = failed ?? list.code;
  return (
    <section className={CARD_SECTION} data-testid="wg-settings.logs" aria-labelledby={`${id}-title`}>
      <InfoRow
        info={
          <Info topic={t('wg-settings.logs.title')} testId="wg-settings.logs.info">
            {t('wg-settings.logs.intro')}
          </Info>
        }
      >
        <h2 id={`${id}-title`} className={CARD_TITLE}>
          {t('wg-settings.logs.title')}
        </h2>
      </InfoRow>
      {code !== null && (
        <p role="alert" className="text-sm text-red-800" data-testid="wg-settings.logs.failed">
          {error(code).title}
        </p>
      )}
      {release !== null && (
        <>
          <p data-testid="wg-settings.logs.state">
            {!release.released
              ? t('wg-settings.logs.not-released')
              : release.setAt === null
                ? t('wg-settings.logs.released', { since: '' })
                : when(
                    release.setAt,
                    'wg-settings.logs.since',
                    (since) => t('wg-settings.logs.released', { since }),
                    true,
                  )}
          </p>
          {!release.configured && <p className="text-sm text-gray-700">{t('wg-settings.logs.unconfigured')}</p>}
          {admin && (
            <button
              type="button"
              className={BUTTON}
              disabled={busy}
              onClick={() => void toggle(release, !release.released)}
              data-testid="wg-settings.logs.toggle"
            >
              {release.released ? t('wg-settings.logs.off') : t('wg-settings.logs.on')}
            </button>
          )}
        </>
      )}
      {list.rows !== null && (
        <WindowedList
          listId="wg-settings.logs"
          items={rows}
          getKey={queryKey}
          Row={QueryRow}
          same={sameValue}
          newest="start"
          page={PAGE}
          maxRows={MAX_ROWS}
          byHand
          testId="wg-settings.logs.queries"
          className="flex flex-col"
          rowClassName="border-b border-gray-200 py-2"
          rowAttributes={queryAttributes}
          rowHeight="sm"
          hasMore={list.paging.hasMore}
          loading={list.paging.loading}
          failed={list.paging.failed}
          onLoadMore={list.paging.loadMore}
          empty={
            <p className="text-sm text-gray-700" data-testid="wg-settings.logs.none">
              {t('wg-settings.logs.none')}
            </p>
          }
        />
      )}
    </section>
  );
}
