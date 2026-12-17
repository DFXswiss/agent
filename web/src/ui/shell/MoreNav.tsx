import { createPortal } from 'react-dom';
import { Link, useLocation } from 'react-router-dom';
import { useI18n } from '../i18n';
import type { NavEntry } from '../nav';
import { DialogActions, Sheet } from '../responsive/Sheet';
import { NavBadge, useMenuLinks } from './Nav';

const BAR_IDS = ['home', 'orchestrator', 'work'];

export default function MoreNav({
  entries,
  org,
  onClose,
}: {
  readonly entries: readonly NavEntry[];
  readonly org: string;
  readonly onClose: () => void;
}) {
  const { t } = useI18n();
  const { pathname } = useLocation();
  // An item of the main navigation is current on every page of it, a category on each of its pages (`MenuLink.current`,
  // ADR-642 section 2), as in the desktop navigation. Platform is therefore present whenever one of its pages is
  // visible; settings stays solely in the header account entry (ADR-765).
  const links = [
    ...useMenuLinks(entries, org)
      .filter((link) => !BAR_IDS.includes(link.id))
      .map(({ id, to, label, count, current }) => ({ id, to, label, count, current })),
    { id: 'security', to: '/security', label: t('securitynav.link'), count: 0, current: pathname === '/security' },
  ];
  return createPortal(
    <Sheet title={t('shell.more.title')} testId="shell.more" onClose={onClose}>
      <ul className="flex flex-col">
        {links.map((link) => (
          <li key={link.id}>
            <Link
              className="flex min-h-12 items-center border-b border-gray-200 px-2 aria-[current=page]:font-semibold aria-[current=page]:text-blue-800"
              to={link.to}
              aria-current={link.current ? 'page' : undefined}
              onClick={onClose}
              data-testid={`shell.more.${link.id}`}
            >
              {link.label}
              <NavBadge count={link.count} testId={`shell.more.${link.id}.badge`} />
            </Link>
          </li>
        ))}
      </ul>
      <DialogActions>
        <button
          type="button"
          className="min-h-11 rounded border border-gray-200 bg-white px-4 font-medium text-gray-900 hover:border-gray-400"
          onClick={onClose}
          data-testid="shell.more.close"
        >
          {t('shell.more.close')}
        </button>
      </DialogActions>
    </Sheet>,
    document.body,
  );
}
