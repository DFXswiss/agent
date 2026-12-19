// The tab bar of one workgroup's pages in the DFX Work design (the prototype's `wgTabs`): Tasks, All tasks, Pull
// requests, Whiteboard and Settings, each the existing page of the workgroup (`/o/:org/w/:wg`, `.../all`,
// `.../pulls`, `.../whiteboard`, `.../settings`), the current one in the text colour on its 2 px line. Only the way
// between the pages: it reads nothing and decides no right (each page keeps its own).
import { Link } from 'react-router-dom';
import { useI18n } from '../../i18n';
import { TONES } from '../task/Tabs';

/** The pages of the bar in the prototype's order. */
export const WORKGROUP_TABS = ['tasks', 'all', 'pulls', 'whiteboard', 'settings'] as const;
export type WorkgroupTab = (typeof WORKGROUP_TABS)[number];

const SUFFIX: Readonly<Record<WorkgroupTab, string>> = {
  tasks: '',
  all: '/all',
  pulls: '/pulls',
  whiteboard: '/whiteboard',
  settings: '/settings',
};

export function WorkgroupTabs({
  org,
  wg,
  current,
}: {
  readonly org: string;
  readonly wg: string;
  readonly current: WorkgroupTab;
}) {
  const { t } = useI18n();
  const base = `/o/${encodeURIComponent(org)}/w/${encodeURIComponent(wg)}`;
  const look = TONES.light;
  return (
    <nav aria-label={t('workgroupnav.tabs')} className={look.bar} data-testid="workgroup.tabs">
      <Link
        to={`${base}${SUFFIX.tasks}`}
        aria-current={current === 'tasks' ? 'page' : undefined}
        className={`${look.tab} text-sm ${current === 'tasks' ? look.active : look.other}`}
        data-testid="workgroup.tabs.tasks"
      >
        {t('workgroupnav.tab.tasks')}
      </Link>
      <Link
        to={`${base}${SUFFIX.all}`}
        aria-current={current === 'all' ? 'page' : undefined}
        className={`${look.tab} text-sm ${current === 'all' ? look.active : look.other}`}
        data-testid="workgroup.tabs.all"
      >
        {t('workgroupnav.tab.all')}
      </Link>
      <Link
        to={`${base}${SUFFIX.pulls}`}
        aria-current={current === 'pulls' ? 'page' : undefined}
        className={`${look.tab} text-sm ${current === 'pulls' ? look.active : look.other}`}
        data-testid="workgroup.tabs.pulls"
      >
        {t('workgroupnav.tab.pulls')}
      </Link>
      <Link
        to={`${base}${SUFFIX.whiteboard}`}
        aria-current={current === 'whiteboard' ? 'page' : undefined}
        className={`${look.tab} text-sm ${current === 'whiteboard' ? look.active : look.other}`}
        data-testid="workgroup.tabs.whiteboard"
      >
        {t('workgroupnav.tab.whiteboard')}
      </Link>
      <Link
        to={`${base}${SUFFIX.settings}`}
        aria-current={current === 'settings' ? 'page' : undefined}
        className={`${look.tab} text-sm ${current === 'settings' ? look.active : look.other}`}
        data-testid="workgroup.tabs.settings"
      >
        {t('workgroupnav.tab.settings')}
      </Link>
    </nav>
  );
}
