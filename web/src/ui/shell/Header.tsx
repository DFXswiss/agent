// The responsive app header: brand and bell below `md` (plus footer controls and Settings when no organization can
// provide More), all discovered controls from `md` to `lg`, and the sign-in link while locked. From `lg` the unlocked
// shell uses the sidebar instead. The brand links into the app (`/app`) while unlocked, else to the landing page (`/`).
import { Link } from 'react-router-dom';
import { APP_START } from '../screens/login/StartRedirect';
import { headerItems, type HeaderItem } from '../registries/header-items';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import { useAppEnv } from './context';
import { DfxLogo } from './DfxLogo';

export function Header({
  items = headerItems(),
  footer = true,
}: {
  readonly items?: readonly HeaderItem[];
  readonly footer?: boolean;
}) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const phase = useStore((state) => state.session.phase, app.store);
  const activeOrg = useStore((state) => state.session.activeOrg, app.store);
  const unlocked = phase === 'unlocked';
  const brandItems = items.filter((item) => item.slot === 'brand');
  const footerItems = items.filter((item) => item.slot === 'footer');
  return (
    <header
      className={`dw-top-header flex min-h-14 flex-wrap items-center gap-2 border-b border-[var(--border)] bg-[var(--surface)] px-4 py-2 ${unlocked ? 'lg:hidden' : ''}`}
      data-testid="shell.header"
    >
      <Link
        className="mr-auto flex min-h-11 items-center gap-3"
        to={unlocked ? APP_START : '/'}
        data-testid="shell.brand"
      >
        <DfxLogo label={t('shell.logo.alt')} />
        <span className="text-sm font-bold tracking-tight text-[var(--navy-900)]">{t('shell.brand')}</span>
      </Link>
      {unlocked &&
        footerItems
          .filter((item) => footer || activeOrg === null || item.id === 'credentials' || item.id === 'joined')
          .map(({ id, Component }) => (
            <div key={id} className="contents">
              <Component />
            </div>
          ))}
      {unlocked && brandItems.map(({ id, Component }) => <Component key={id} />)}
      {unlocked && !footer && activeOrg === null && (
        <Link
          className="flex min-h-11 min-w-11 items-center rounded px-2 text-sm font-medium text-[var(--primary)] hover:bg-[var(--primary-soft)] hover:underline"
          to="/settings"
          data-testid="shell.settings"
        >
          {t('shell.settings')}
        </Link>
      )}
      {!unlocked && (
        <Link
          className="flex min-h-11 items-center text-[var(--primary)] hover:underline"
          to="/login"
          data-testid="shell.signin"
        >
          {t('shell.signin')}
        </Link>
      )}
    </header>
  );
}
