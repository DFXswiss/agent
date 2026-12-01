// The app shell (registration point `src/ui/shell/layout.tsx`, export `Layout`, see `ui/router.tsx`): skip link,
// header, navigation, the banners (connection, main orchestrator on another computer, session renewal, recovery
// reminder), the screen and the footer.
// Responsive layout of 06-web.md section 12.1: below `md` a bottom navigation (hidden while the on-screen keyboard is
// open; the page is then padded by the keyboard's height so a composer can stay above it), from `md` a navigation row,
// from `lg` a left sidebar. Routes that need an unlocked identity send a locked or anonymous browser to
// `/login?next=…`; inside `/o/:org` the org becomes the active one (its live channel runs), outside an org path the
// landing org does when none is active yet (`AppSession.landingOrg`, KOR-68); the user's own name is
// written into it once its log is verified if the user has none there yet (ADR-073, `ensureOwnNameOnce`), an admin's
// client labels its devices without a label by their hardware names (`labelUnnamedDevicesOnce`), an admin names a
// default workgroup still called "Default" like the org and the founder a private org still called "Private" (or
// after a new own name) "Privat <own name>" (`ensureNamesOnce`), and an org in the blocking error state shows that
// state instead of the screen.
import { lazy, Suspense, useEffect, useMemo, useState } from 'react';
import { matchPath, Navigate, Outlet, useLocation } from 'react-router-dom';
import { watchSessionExpiry } from '../../core/account/expiry';
import { ensureOwnNameOnce } from '../../core/account/own-name';
import { meOrgs } from '../../core/account/session';
import { orgEntry } from '../../core/store/slices/orgs';
import { setOnline } from '../../core/store/slices/connection';
import { CONTENT_ID, SkipLink } from '../a11y/SkipLink';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import { Footer } from '../responsive/Footer';
import { useKeyboardInset } from '../responsive/keyboard';
import { BlockedOrg } from './BlockedOrg';
import { ConnectionBanner } from './ConnectionBanner';
import { useAppEnv } from './context';
import { loginTarget, needsUnlock } from './guard';
import { Header } from './Header';
import { Nav } from './Nav';
import { RemoteAgentBanner } from './RemoteAgentBanner';
import { RenewalNotice } from './RenewalNotice';

const BottomNav = lazy(() => import('../responsive/BottomNav').then((module) => ({ default: module.BottomNav })));
const Sidebar = lazy(() => import('./Sidebar').then((module) => ({ default: module.Sidebar })));

const MD = '(min-width: 768px)';
const LG = '(min-width: 1024px)';

function useShellViewport(): { readonly medium: boolean; readonly desktop: boolean } {
  const read = () => {
    if (typeof window.matchMedia !== 'function') return { medium: true, desktop: true };
    return { medium: window.matchMedia(MD).matches, desktop: window.matchMedia(LG).matches };
  };
  const [viewport, setViewport] = useState(read);
  useEffect(() => {
    if (typeof window.matchMedia !== 'function') return;
    const medium = window.matchMedia(MD);
    const desktop = window.matchMedia(LG);
    const change = () => setViewport({ medium: medium.matches, desktop: desktop.matches });
    medium.addEventListener('change', change);
    desktop.addEventListener('change', change);
    return () => {
      medium.removeEventListener('change', change);
      desktop.removeEventListener('change', change);
    };
  }, []);
  return viewport;
}

export function Layout() {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const location = useLocation();
  const keyboard = useKeyboardInset();
  const viewport = useShellViewport();
  const phase = useStore((state) => state.session.phase, app.store);
  const org = matchPath('/o/:org/*', location.pathname)?.params.org ?? null;
  const block = useStore((state) => (org === null ? null : orgEntry(state.orgs, org).blocked), app.store);
  const unlocked = phase === 'unlocked';
  const member = useStore(
    (state) =>
      org !== null && state.me.userId !== null && orgEntry(state.orgs, org).log?.state.member(state.me.userId) != null,
    app.store,
  );
  const profile = useStore((state) => state.me.profile, app.store);
  const namingAttempt = useMemo(() => ({ org, unlocked, member }), [org, unlocked, member]);
  const [namingFailure, setNamingFailure] = useState<object | null>(null);
  useEffect(() => {
    if (!unlocked) return;
    if (org !== null) {
      app.activate(org);
      return;
    }
    // a page outside an org (settings, community, …) opened directly: the landing org becomes the active one, so
    // the sections of the active org have one without a further step (KOR-68)
    const landing = app.store.getState().session.activeOrg === null ? app.landingOrg() : null;
    if (landing !== null) app.activate(landing);
  }, [app, org, unlocked, profile]);
  useEffect(() => {
    if (org === null || !unlocked || !member) return;
    const orgs = meOrgs(app.store.getState().me.profile).map((item) => item.org_id);
    void ensureOwnNameOnce(app.tasks, org, orgs);
    // the naming jobs run once per org and nothing waits for them: their code loads with them, not with the first
    // load (06-web.md section 12.2). The module is a plain parameter: a destructured one makes the bundler wrap the
    // import() in an async function that the integrity check cannot read (HOT-47). A chunk that cannot be loaded
    // (network, a build replaced by a newer one, a refused integrity check) ends the attempt like a failed job: nothing
    // is left unhandled, and the next open of the org tries again (the job itself was not started, so nothing marks
    // it as done).
    void import('../../core/org/device-names')
      .then((names) => names.labelUnnamedDevicesOnce(app.tasks, org))
      .catch(() => null);
    void import('../../core/org/orgname').then((names) => names.ensureNamesOnce(app.tasks, org)).catch(() => null);
  }, [app, org, unlocked, member]);
  useEffect(() => watchSessionExpiry(app.store), [app]);
  useEffect(() => {
    const update = () => setOnline(app.store, navigator.onLine);
    update();
    window.addEventListener('online', update);
    window.addEventListener('offline', update);
    return () => {
      window.removeEventListener('online', update);
      window.removeEventListener('offline', update);
    };
  }, [app]);
  if (!unlocked && needsUnlock(location.pathname)) {
    return <Navigate to={loginTarget(location.pathname, location.search)} replace />;
  }
  // the public landing page (06-web.md section 2.4a) brings its own header and footer, in the look of dfx.swiss
  if (location.pathname === '/') return <Outlet />;
  const docked = unlocked && keyboard === 0;
  return (
    <div
      className={`min-h-screen bg-[var(--bg)] text-[var(--text)] ${docked ? 'pb-14 md:pb-0' : ''}`}
      style={keyboard > 0 ? { paddingBottom: keyboard } : undefined}
      data-testid="shell.layout"
      data-keyboard={keyboard}
    >
      <SkipLink />
      <div className="flex min-h-screen">
        {unlocked && viewport.desktop && (
          <Suspense fallback={null}>
            <Sidebar />
          </Suspense>
        )}
        <div className="flex min-w-0 flex-1 flex-col">
          {(!unlocked || !viewport.desktop) && <Header footer={viewport.medium} />}
          {unlocked && <ConnectionBanner />}
          {unlocked && <RemoteAgentBanner />}
          <RenewalNotice />
          {namingFailure === namingAttempt && org !== null && unlocked && member && (
            <div
              className="flex flex-wrap items-center gap-2 border-b border-[var(--border)] bg-[var(--surface)] px-4 text-sm"
              role="status"
              data-testid="shell.naming.failed"
            >
              <span>{t('shell.naming.failed')}</span>
              <button
                type="button"
                className="min-h-11 underline"
                onClick={() => window.location.reload()}
                data-testid="shell.naming.reload"
              >
                {t('app.error.reload')}
              </button>
            </div>
          )}
          {unlocked && viewport.medium && !viewport.desktop && <Nav />}
          <div id={CONTENT_ID} tabIndex={-1} className="min-w-0 flex-1 focus:outline-none">
            {block === null ? <Outlet /> : <BlockedOrg block={block} />}
          </div>
          <Footer />
        </div>
      </div>
      {docked && (
        <Suspense fallback={null}>
          <BottomNav />
        </Suspense>
      )}
    </div>
  );
}
