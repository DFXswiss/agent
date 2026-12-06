// The responsive app header: brand below 768 px (plus footer controls, and the bell and a text Settings link when no
// organization can provide the bottom navigation and More). From 768 px to 860 px the same header adds the bell and
// the settings gear on the right. From 861 px the unlocked shell uses the sidebar and the white top band instead. The
// brand links into the app (`/app`) while unlocked, else to the landing page (`/`).
import { lazy, Suspense } from 'react';
import { Link, NavLink } from 'react-router-dom';
import { APP_START } from '../screens/login/StartRedirect';
import { headerItems, type HeaderItem } from '../registries/header-items';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import { ChunkBoundary } from '../lazy/ChunkBoundary';
import { useAppEnv } from './context';
import { DfxLogo } from './DfxLogo';

const GearIcon = lazy(() => import('./icons').then((module) => ({ default: module.GearIcon })));

export function SettingsGear() {
  const { t } = useI18n();
  const label = t('shell.settings');
  return (
    <NavLink className="dw-brand-tool" to="/settings" end aria-label={label} title={label} data-testid="shell.settings">
      <ChunkBoundary fallback={null}>
        <Suspense fallback={null}>
          <GearIcon />
        </Suspense>
      </ChunkBoundary>
    </NavLink>
  );
}

/** Bell (brand slot, unchanged component) and the settings gear, right-aligned by the caller. */
export function BrandTools({ items }: { readonly items: readonly HeaderItem[] }) {
  const brand = items.filter((item) => item.slot === 'brand');
  return (
    <div className="dw-brand-tools">
      {brand.map(({ id, Component }) => (
        <Component key={id} />
      ))}
      <SettingsGear />
    </div>
  );
}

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
      className={`dw-top-header flex min-h-14 flex-wrap items-center gap-2 border-b border-[var(--border)] bg-[var(--surface)] px-4 py-2 ${unlocked ? 'min-[861px]:hidden' : ''}`}
      data-testid="shell.header"
      data-bottom-nav={unlocked && !footer && activeOrg !== null ? 'true' : undefined}
    >
      <Link
        className="mr-auto flex min-h-11 items-center gap-4"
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
      {unlocked && footer && <BrandTools items={items} />}
      {unlocked && !footer && brandItems.map(({ id, Component }) => <Component key={id} />)}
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
