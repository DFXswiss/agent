import { createPortal } from 'react-dom';
import { Link, useLocation } from 'react-router-dom';
import { useI18n } from '../i18n';
import type { NavEntry } from '../nav';
import { DIALOG_BUTTON, DialogActions, Sheet } from '../responsive/Sheet';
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
    // the prototype's More sheet rises from the lower edge on a phone (`placement` bottom)
    <Sheet title={t('shell.more.title')} testId="shell.more" onClose={onClose} placement="bottom">
      <ul className="flex flex-col">
        {links.map((link) => (
          <li key={link.id}>
            {/* the design's More list: rows of 44 px with a 1 px line, the label in medium weight, a quiet count */}
            <Link
              className="flex h-11 items-center gap-2 border-b border-gray-200 text-sm font-medium text-gray-900 hover:underline focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700"
              to={link.to}
              aria-current={link.current ? 'page' : undefined}
              onClick={onClose}
              data-testid={`shell.more.${link.id}`}
            >
              {link.label}
              <NavBadge count={link.count} testId={`shell.more.${link.id}.badge`} rail={false} />
            </Link>
          </li>
        ))}
      </ul>
      <DialogActions>
        <button type="button" className={DIALOG_BUTTON} onClick={onClose} data-testid="shell.more.close">
          {t('shell.more.close')}
        </button>
      </DialogActions>
    </Sheet>,
    document.body,
  );
}
