// The workgroups of the active org in the sidebar from 861 px (06-web.md section 12.1): the ones the user can read,
// by name (verified `wg.profile`), linking to their task lists; the one in view is marked. The icon rail hides them.
import { Link, matchPath, useLocation } from 'react-router-dom';
import { workgroupRows } from '../../core/org/workgroups';
import { useI18n } from '../i18n';
import { useDirectory, useOrgView } from '../screens/tasks/hooks';

export function SidebarWorkgroups({ org }: { readonly org: string }) {
  const { t } = useI18n();
  const location = useLocation();
  const { state, userId } = useOrgView(org);
  const directory = useDirectory(org, state !== null);
  if (state === null || userId === null) return null;
  const current = matchPath('/o/:org/w/:wg/*', location.pathname)?.params.wg ?? null;
  const rows = workgroupRows(state, userId, directory).filter((row) => row.myAccess !== null && !row.archived);
  return (
    <section aria-labelledby="sidebar-workgroups" className="dw-wg" data-testid="shell.sidebar.workgroups">
      <h2 id="sidebar-workgroups" className="dw-group">
        {t('shell.sidebar.workgroups')}
      </h2>
      <ul>
        {rows.map((row) => (
          <li key={row.id}>
            <Link
              className="dw-wg-item"
              to={`/o/${encodeURIComponent(org)}/w/${encodeURIComponent(row.id)}`}
              aria-current={row.id === current ? 'page' : undefined}
              title={row.name ?? t('shell.sidebar.unnamed')}
              data-testid="shell.sidebar.workgroup"
              data-wg={row.id}
            >
              <span className="dw-nav-label">{row.name ?? t('shell.sidebar.unnamed')}</span>
            </Link>
          </li>
        ))}
      </ul>
    </section>
  );
}
