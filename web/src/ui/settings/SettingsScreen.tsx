// One page of the settings registry (ADR-642, `settings/pages.ts`): the discovered sections
// (`settings/sections/<area>/index.tsx`, ADR-027 section 4) of that page, each under its heading as before.
// `/settings` (06-web.md sections 2.4, 3.6, 8; the page "Account and security") also has "Sign out"
// (`POST /v1/session/end`, IndexedDB session entries deleted, memory cleared, section 2.6): push of this browser is
// switched off first (`pushSignOut`), its subscription is deleted at the hub while the session still exists, so no
// notifications of the account reach a browser that signed out. A former address `/settings#<section>` of a section
// that is on another page now leads there (`formerTarget`). An address with the anchor of a section
// (`#settings-<id>`, `sectionAnchor`, as the credential list's link to the section "Telegram") scrolls that section into
// view once it is on the page, also after lazy sections rendered (`useHashScroll`). A page with sections in a second
// column (`SECOND_COLUMN`, the page "Connections") shows them beside the others from `lg` on, one column below it, with
// a denser spacing (ADR-796 C2).
import { useRef, useState } from 'react';
import { Navigate, useLocation, useNavigate } from 'react-router-dom';
import { featureCheck } from '../../core/work/features';
import { settingsSections, shownSections, type SettingsSection } from '../registries/settings-sections';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import { signOutHere } from '../push/start';
import { useAppEnv } from '../shell/context';
import { formerTarget, PAGE_TITLES, SECOND_COLUMN, sectionAnchor, type SettingsPage } from './pages';
import { useHashScroll } from './useHashScroll';

export function SettingsScreen({
  page = 'account',
  sections = settingsSections(),
}: {
  readonly page?: SettingsPage;
  readonly sections?: readonly SettingsSection[];
}) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const navigate = useNavigate();
  const { hash } = useLocation();
  const org = useStore((state) => state.session.activeOrg, app.store);
  const [leaving, setLeaving] = useState(false);
  const main = useRef<HTMLElement>(null);
  useHashScroll(main, hash);
  const former = page === 'account' && hash.length > 1 ? formerTarget(hash.slice(1), sections, org) : null;
  if (former !== null) return <Navigate to={former} replace />;
  // a section of a feature this hub has switched off is not on its page (ADR-906 section 11)
  const shown = shownSections(sections, page, featureCheck(app.config));
  // a page with a second column on a wide screen (`SECOND_COLUMN`): its sections after the others, the first of them
  // starting the second column, and the page laid out denser (ADR-796 C2)
  const aside = SECOND_COLUMN[page] ?? [];
  const second = shown.filter((section) => aside.includes(section.id));
  const columns = second.length > 0 && second.length < shown.length;
  const ordered = columns ? [...shown.filter((section) => !aside.includes(section.id)), ...second] : shown;
  const signOut = async () => {
    setLeaving(true);
    await signOutHere(app);
    navigate('/login', { replace: true });
  };
  const list = ordered.map(({ id, titleKey, Component }) => (
    <section
      key={id}
      className={
        columns
          ? `flex min-w-0 flex-col gap-2 lg:mb-6 lg:break-inside-avoid${id === second[0]!.id ? ' lg:break-before-column' : ''}`
          : 'flex flex-col gap-3'
      }
      aria-labelledby={sectionAnchor(id)}
      data-testid={`settings.${id}`}
    >
      <h2 id={sectionAnchor(id)} className="text-xl font-semibold">
        {t(titleKey)}
      </h2>
      <Component />
    </section>
  ));
  return (
    <main
      ref={main}
      className={
        columns
          ? 'mx-auto flex max-w-2xl flex-col gap-4 p-4 lg:max-w-6xl lg:p-6'
          : 'mx-auto flex max-w-2xl flex-col gap-6 p-6'
      }
      data-testid="settings.page"
      data-page={page}
    >
      <h1 className="text-2xl font-semibold">{t(PAGE_TITLES[page])}</h1>
      {page === 'account' && app.landingOrg() === null && <p data-testid="settings.no-org">{t('settings.no-org')}</p>}
      {columns ? (
        // one column below `lg`; from `lg` two, the second starting with the first section of `SECOND_COLUMN`
        <div className="flex flex-col gap-4 lg:block lg:columns-2 lg:gap-x-8" data-testid="settings.columns">
          {list}
        </div>
      ) : (
        list
      )}
      {page === 'account' && (
        <button
          type="button"
          className="min-h-11 self-start rounded border border-gray-400 px-4"
          onClick={() => void signOut()}
          disabled={leaving}
          data-testid="settings.sign-out"
        >
          {t('settings.sign-out')}
        </button>
      )}
    </main>
  );
}

/** The page "Account and security" (`/settings`); the export the lazy routes load. */
export const AccountPage = () => <SettingsScreen page="account" />;
/** The page "Preferences" (`/settings/preferences`). */
export const PreferencesPage = () => <SettingsScreen page="preferences" />;
/** The page "Connections" (`/settings/connections`). */
export const ConnectionsPage = () => <SettingsScreen page="connections" />;
/** The page "Manage subscriptions" of the category "AI subscriptions" (`/subscriptions/manage`). */
export const ManagePage = () => <SettingsScreen page="manage" />;
/** The page "Model access" of the category "AI subscriptions" (`/subscriptions/access`). */
export const AccessPage = () => <SettingsScreen page="access" />;
/** The page "Organization skills" of the category "Organization" (`/o/:org/skills`, ADR-433 section 6). */
export const OrgSkillsPage = () => <SettingsScreen page="skills" />;
/** The page "Credit and usage" of the category "Organization" (`/o/:org/billing`). */
export const BillingPage = () => <SettingsScreen page="billing" />;
