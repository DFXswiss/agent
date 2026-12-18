// The entries of the monitoring not assigned to a listed device or VM (06-web.md section 9.1, route
// `/o/:org/monitoring/unassigned`, right org:member): VMs whose device the overview does not list and sessions without
// a known VM – mostly paused sessions without a VM and sessions being continued. The same rows, charts and live values
// as below the open card of a device on the page "Devices" (`view.tsx`), reached through the quiet link of the
// monitoring page; a link leads back.
import '../../../core/i18n/lazy/monitoring';
import { Link } from 'react-router-dom';
import { useI18n } from '../../i18n';
import { OverviewNotes, TreeList, useMonitoringView } from './view';
import { PAGE } from '../../calm/Page';

export function UnassignedScreen() {
  const { t } = useI18n();
  const view = useMonitoringView();
  return (
    <section className={PAGE} data-testid="monitoring.unassigned.screen">
      <Link
        className="inline-flex min-h-11 items-center self-start text-sm text-gray-700 underline"
        to={`/o/${encodeURIComponent(view.org)}/monitoring`}
        data-testid="monitoring.unassigned.back"
      >
        {t('monitoring.unassigned.back')}
      </Link>
      <h1 className="text-[26px] leading-8 font-bold tracking-tight" data-testid="monitoring.unassigned.title">
        {t('monitoring.unassigned.title')}
      </h1>
      <p className="text-sm text-gray-700" data-testid="monitoring.unassigned.hint">
        {t('monitoring.unassigned.hint')}
      </p>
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
