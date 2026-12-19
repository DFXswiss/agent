// The workgroups of the active org in the sidebar from `lg` (06-web.md section 12.1): the ones the user can read, by
// name (verified `wg.profile`), linking to their task lists; the one in view is marked. As the design lists them: the
// default workgroup first, then the others by name (`sidebarOrder`). Their heading is the design's quiet group label in
// sentence case (12 px, the secondary text colour, 16 px above and 8 px below), no uppercase eyebrow; the names stand
// directly below it as rows of 32 px, indented in line with the labels of the entries above.
import { Link, matchPath, useLocation } from 'react-router-dom';
import { type WorkgroupRow, workgroupRows } from '../../core/org/workgroups';
import { useI18n } from '../i18n';
import { useDirectory, useOrgView } from '../screens/tasks/hooks';

/** The order of the sidebar: the default workgroup first, then by name (a workgroup without a read name last), then by
 *  ID. */
export function sidebarOrder(rows: readonly WorkgroupRow[], locale: string): WorkgroupRow[] {
  const collator = new Intl.Collator(locale, { sensitivity: 'base', numeric: true });
  return [...rows].sort(
    (a, b) =>
      Number(b.isDefault) - Number(a.isDefault) ||
      Number(a.name === null) - Number(b.name === null) ||
      collator.compare(a.name ?? '', b.name ?? '') ||
      (a.id < b.id ? -1 : a.id > b.id ? 1 : 0),
  );
}

export function SidebarWorkgroups({ org }: { readonly org: string }) {
  const { t, locale } = useI18n();
  const location = useLocation();
  const { state, userId } = useOrgView(org);
  const directory = useDirectory(org, state !== null);
  if (state === null || userId === null) return null;
  const current = matchPath('/o/:org/w/:wg/*', location.pathname)?.params.wg ?? null;
  const rows = sidebarOrder(
    workgroupRows(state, userId, directory).filter((row) => row.myAccess !== null && !row.archived),
    locale,
  );
  return (
    <section aria-labelledby="sidebar-workgroups" className="flex flex-col" data-testid="shell.sidebar.workgroups">
      <h2 id="sidebar-workgroups" className="px-4 pb-2 pt-4 text-xs font-normal text-gray-600">
        {t('shell.sidebar.workgroups')}
      </h2>
      <ul>
        {rows.map((row) => (
          <li key={row.id}>
            <Link
              className="flex min-h-8 items-center rounded pl-12 pr-4 font-medium text-gray-600 hover:text-gray-900 aria-[current=page]:bg-blue-50 aria-[current=page]:text-blue-800"
              to={`/o/${encodeURIComponent(org)}/w/${encodeURIComponent(row.id)}`}
              aria-current={row.id === current ? 'page' : undefined}
              data-testid="shell.sidebar.workgroup"
              data-wg={row.id}
            >
              {row.name ?? t('shell.sidebar.unnamed')}
            </Link>
          </li>
        ))}
      </ul>
    </section>
  );
}
