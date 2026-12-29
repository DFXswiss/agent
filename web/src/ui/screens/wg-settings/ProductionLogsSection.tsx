// Production logs of a workgroup (ADR-775 section 3; `logs.tsx`): whether its sessions may query the production logs
// through the hub, a switch for the admins of the organization, and the newest ten log queries of its sessions (the
// LogQL text and metadata, never a log line) with the way to the list page of all of them (`ProductionLogsScreen.tsx`).
// The audit view lists the same queries as `loki.read` rows by their metadata.
import { useId } from 'react';
import '../../../core/i18n/lazy/wg-settings';
import { CARD_SECTION, CARD_TITLE } from '../../calm/Card';
import { Info, InfoRow } from '../../calm/Info';
import { Overview, OVERVIEW_LIMIT, OverviewList } from '../../calm/Overview';
import { ListFailed } from '../../calm/ReadState';
import { useI18n } from '../../i18n';
import { BUTTON as KIT_BUTTON } from '../members/ActionDialog';
import { queryAttributes, queryKey, QueryRow, useProductionLogs, useWhen } from './logs';
import { wgLogsPath } from './paths';

const BUTTON = `${KIT_BUTTON} self-start`;

export function ProductionLogsSection({
  org,
  wg,
  admin,
}: {
  readonly org: string;
  readonly wg: string;
  readonly admin: boolean;
}) {
  const { t, error } = useI18n();
  const id = useId();
  const when = useWhen();
  const { list, release, busy, toggle, failed } = useProductionLogs(wg, OVERVIEW_LIMIT);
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
      {failed !== null && (
        <p role="alert" className="text-sm text-red-800" data-testid="wg-settings.logs.toggle.failed">
          {error(failed).title}
        </p>
      )}
      <ListFailed code={list.code} reload={list.reload} testId="wg-settings.logs.failed" />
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
      {list.rows !== null &&
        (list.rows.length === 0 ? (
          <p className="text-sm text-gray-700" data-testid="wg-settings.logs.none">
            {t('wg-settings.logs.none')}
          </p>
        ) : (
          <Overview total={list.total} more={list.more} allTo={wgLogsPath(org, wg)} testId="wg-settings.logs.newest">
            <OverviewList
              items={list.rows}
              getKey={queryKey}
              Row={QueryRow}
              label={t('wg-settings.logs.queries')}
              rowAttributes={queryAttributes}
              testId="wg-settings.logs.queries"
            />
          </Overview>
        ))}
    </section>
  );
}
