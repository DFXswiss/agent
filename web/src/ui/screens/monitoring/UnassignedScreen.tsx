// The entries of the monitoring not assigned to a listed device or VM (06-web.md section 9.1, route
// `/o/:org/monitoring/unassigned`, right org:member): VMs whose device the overview does not list and sessions without
// a known VM – mostly paused sessions without a VM and sessions being continued. The same rows, charts and live values
// as below the open card of a device on the page "Devices" (`view.tsx`), reached through the quiet link of the
// monitoring page; a link leads back.
import '../../../core/i18n/lazy/monitoring';
import { Link } from 'react-router-dom';
import { useI18n } from '../../i18n';
import { OverviewNotes, TreeList, useMonitoringView } from './view';
import { Info } from '../../calm/Info';
import { PAGE, PageHead } from '../../calm/Page';

export function UnassignedScreen() {
  const { t } = useI18n();
  const view = useMonitoringView();
  return (
    <section className={PAGE} data-testid="monitoring.unassigned.screen">
      {/* the design's head: the heading and the way back to the monitoring as its tool, no sentence below it */}
      <PageHead
        info={
          <Info topic={t('monitoring.unassigned.title')} testId="monitoring.unassigned.info">
            {t('monitoring.unassigned.hint')}
          </Info>
        }
        title={<span data-testid="monitoring.unassigned.title">{t('monitoring.unassigned.title')}</span>}
        tools={
          <Link
            className="inline-flex min-h-11 items-center text-sm font-medium text-blue-800 hover:underline"
            to={`/o/${encodeURIComponent(view.org)}/monitoring`}
            data-testid="monitoring.unassigned.back"
          >
            {t('monitoring.unassigned.back')}
          </Link>
        }
        testId="monitoring.unassigned.head"
      />
      <OverviewNotes view={view} />
      <TreeList
        view={view}
        testId="monitoring.unassigned.list"
        empty={
          <p className="text-gray-600" data-testid="monitoring.unassigned.empty">
            {t('monitoring.unassigned.empty')}
          </p>
        }
      />
    </section>
  );
}
