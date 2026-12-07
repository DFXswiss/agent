// Production logs of a workgroup (ADR-734 section 3; `core/wg-settings/productionLogs.ts`): whether its sessions may
// query the production logs through the hub, a switch for the admins of the organization, and the record of the log
// queries of its sessions newest first (the LogQL text and metadata, never a log line), paged with "More". The one
// place of this view; the audit view lists the same queries as `loki.read` rows by their metadata.
import { useEffect, useId, useState } from 'react';
import { formatEventTime, localTimeZone } from '../../../core/i18n';
import { requestErrorCode } from '../../../core/requests/client';
import { type LogQuery, type LogsView, loadLogs, setLogsRelease } from '../../../core/wg-settings/productionLogs';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import '../../../core/i18n/lazy/wg-settings';

const BUTTON = 'min-h-11 self-start rounded border border-gray-400 px-4';

function QueryRow({ item, when }: { readonly item: LogQuery; readonly when: (time: string) => string }) {
  const { t } = useI18n();
  return (
    <li className="flex flex-col gap-1 border-b border-gray-200 py-2" data-testid="wg-settings.logs.query">
      <code className="break-all text-sm">{item.query}</code>
      <span className="text-xs text-gray-700">
        {t('wg-settings.logs.row', {
          started: when(item.startedAt),
          outcome: item.outcome ?? t('wg-settings.logs.running'),
          entries: item.entries ?? 0,
          task: item.taskId,
        })}
      </span>
    </li>
  );
}

export function ProductionLogsSection({ wg, admin }: { readonly wg: string; readonly admin: boolean }) {
  const { app } = useAppEnv();
  const { t, error, locale } = useI18n();
  const id = useId();
  const when = (time: string) =>
    formatEventTime(Date.parse(time), { locale, timeZone: localTimeZone(), now: app.tasks.now() });
  const [view, setView] = useState<LogsView | null>(null);
  const [failed, setFailed] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    let current = true;
    loadLogs(app.tasks, wg).then(
      (found) => current && setView(found),
      (caught: unknown) => current && setFailed(requestErrorCode(caught)),
    );
    return () => {
      current = false;
    };
  }, [app.tasks, wg]);

  const toggle = async (enabled: boolean) => {
    setBusy(true);
    setFailed(null);
    try {
      const release = await setLogsRelease(app.tasks, wg, enabled);
      setView((shown) => (shown === null ? shown : { ...shown, ...release }));
    } catch (caught) {
      setFailed(requestErrorCode(caught));
    } finally {
      setBusy(false);
    }
  };

  const more = async (before: string) => {
    try {
      const page = await loadLogs(app.tasks, wg, before);
      setView((shown) =>
        shown === null
          ? shown
          : { ...shown, queries: [...shown.queries, ...page.queries], nextBefore: page.nextBefore },
      );
    } catch (caught) {
      setFailed(requestErrorCode(caught));
    }
  };

  return (
    <section className="flex flex-col gap-2" data-testid="wg-settings.logs" aria-labelledby={`${id}-title`}>
      <h2 id={`${id}-title`} className="font-medium">
        {t('wg-settings.logs.title')}
      </h2>
      <p className="text-sm text-gray-700">{t('wg-settings.logs.intro')}</p>
      {failed !== null && (
        <p role="alert" className="text-sm text-red-800" data-testid="wg-settings.logs.failed">
          {error(failed).title}
        </p>
      )}
      {view !== null && (
        <>
          <p data-testid="wg-settings.logs.state">
            {view.released
              ? t('wg-settings.logs.released', { since: view.setAt === null ? '' : when(view.setAt) })
              : t('wg-settings.logs.not-released')}
          </p>
          {!view.configured && <p className="text-sm text-gray-700">{t('wg-settings.logs.unconfigured')}</p>}
          {admin && (
            <button
              type="button"
              className={BUTTON}
              disabled={busy}
              onClick={() => void toggle(!view.released)}
              data-testid="wg-settings.logs.toggle"
            >
              {view.released ? t('wg-settings.logs.off') : t('wg-settings.logs.on')}
            </button>
          )}
          {view.queries.length === 0 ? (
            <p className="text-sm text-gray-700" data-testid="wg-settings.logs.none">
              {t('wg-settings.logs.none')}
            </p>
          ) : (
            <ul data-testid="wg-settings.logs.queries">
              {view.queries.map((item) => (
                <QueryRow key={`${item.operationId}/${item.attempt}`} item={item} when={when} />
              ))}
            </ul>
          )}
          {view.nextBefore !== null && (
            <button
              type="button"
              className={BUTTON}
              onClick={() => void more(view.nextBefore as string)}
              data-testid="wg-settings.logs.more"
            >
              {t('wg-settings.logs.more')}
            </button>
          )}
        </>
      )}
    </section>
  );
}
