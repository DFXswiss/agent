// The empty state of the tasks while the user has none (06-web.md section 5.1a): one piece for the landing page of the
// tasks (`OverviewScreen`) and Home, so both say the same. While the hub has the start
// page of net free off it says behind the (i) how to create a task on the start page and links there. While it is on (ADR-1189), whose
// start page has no composer, it leads with "Create a task in <workgroup>" to "New task" of the workgroup the start
// page's composer preselected (`newTaskTarget`), and offers nothing to create for a user who may write no workgroup.
// A workgroup is named as the start page's composer named it (`workgroupLabel`).
import '../../../core/i18n/lazy/home';
import { Link } from 'react-router-dom';
import type { I18n } from '../../../core/i18n';
import type { OrgState } from '../../../core/log/state';
import type { Directory } from '../../../core/tasks/directory';
import { newTaskTarget } from '../../../core/tasks/send';
import { startNetFreeOn } from '../../../core/work/features';
import { Info, InfoRow } from '../../calm/Info';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import '../../../core/i18n/lazy/tasks';

/** A workgroup's name from the directory; without one the default workgroup is "Default workgroup", any other
 *  "Workgroup" – the words of the start page's composer, which uses this too. */
export const workgroupLabel = (t: I18n['t'], directory: Directory, state: OrgState, wg: string): string =>
  directory.workgroups.get(wg) ?? t(wg === state.defaultWg ? 'home.wg.default' : 'home.wg.unnamed');

export function FirstTask(props: {
  readonly org: string;
  readonly state: OrgState;
  readonly userId: string;
  readonly directory: Directory;
}) {
  const { org, state } = props;
  const { t } = useI18n();
  const { app } = useAppEnv();
  const netFree = useStore(startNetFreeOn, app.store);
  const create = netFree ? newTaskTarget(org, state, props.userId) : { wg: null, to: `/o/${encodeURIComponent(org)}` };
  const createLabel =
    create === null || create.wg === null
      ? t('tasks.overview.create')
      : t('tasks.overview.create.workgroup', { wg: workgroupLabel(t, props.directory, state, create.wg) });
  return (
    <div className="flex flex-col items-start gap-2 text-gray-700">
      {create === null ? (
        <p>{t('tasks.overview.empty')}</p>
      ) : (
        <InfoRow
          info={
            <Info topic={createLabel} testId="tasks.overview.info">
              {t(netFree ? 'tasks.overview.how.workgroup' : 'tasks.overview.how')}
            </Info>
          }
        >
          <p>{t('tasks.overview.empty')}</p>
        </InfoRow>
      )}
      {create !== null && (
        <Link
          className="flex min-h-11 items-center rounded bg-blue-700 px-4 text-white"
          to={create.to}
          data-testid="tasks.overview.create"
        >
          {createLabel}
        </Link>
      )}
    </div>
  );
}
