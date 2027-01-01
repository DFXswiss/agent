// The app shell (registration point `src/ui/shell/layout.tsx`, export `Layout`, see `ui/router.tsx`): skip link,
// header (with the state of the live connection), navigation, the banners (an orchestrator on another computer, session
// renewal, recovery reminder, the failed follow-up writes of an action, `FollowUps`), the sub-navigation of the current
// page's category (`CategoryNav`, ADR-642) and the screen. Responsive layout of 06-web.md section 12.1 in the DFX Work design (section 12.3a): below `md` a bottom navigation
// (hidden while the on-screen keyboard is open; the page is then padded by the keyboard's height so a composer can stay
// above it), from `md` a narrow left column with the icon rail, from `lg` the full left sidebar in that column, each the
// whole height of the page with the brand at its top; from `md` the header, the notices and the screen sit in the
// content column next to it. Signed out there is no sidebar: the header spans the page. Routes that need an unlocked identity send a locked or anonymous browser to
// `/login?next=…`; inside `/o/:org` the org becomes the active one (its live channel runs), outside an org path the
// landing org does when none is active yet (`AppSession.landingOrg`, KOR-68). The hosted orchestrator belongs to no org:
// an old link to its task below the user's private org opens `/orchestrator` instead and never makes that org the
// active one (`core/agents/hosted-task.ts`). The user's own name is
// written into it once its log is verified if the user has none there yet (ADR-073, `ensureOwnNameOnce`), an admin
// names a default workgroup still called "Default" like the org and the founder a private org still called "Private" (or
// after a new own name) "Privat <own name>" (`ensureNamesOnce`), and an org in the blocking error state shows that
// state instead of the screen. An address with the unique name of an org that reached the router untranslated (it was
// opened before `GET /v1/me` was answered, or the name is newer than the profile, which is then read once more) becomes
// the one with the ID here, before any screen mounts, and an org the user does not belong to is "not found", whether the
// address names it by its ID or by a name (ADR-2813). A signed-in browser with the push worker starts push
// (`usePushStart`). The public landing page at `/` is rendered without the shell: it has its own header and footer
// (section 2.4a).
import { lazy, useEffect, useState } from 'react';
import { type Location, matchPath, Navigate, Outlet, useLocation, useNavigate } from 'react-router-dom';
import { watchSessionExpiry } from '../../core/account/expiry';
import { HOSTED_PATH, type HostedState, hostedTask, shownOf } from '../../core/agents/hosted-task';
import { ensureOwnNameOnce } from '../../core/account/own-name';
import { meOrgs } from '../../core/account/session';
import { inward, resolveOrg } from '../../core/org/unique-name';
import { orgEntry } from '../../core/store/slices/orgs';
import { setOnline } from '../../core/store/slices/connection';
import { CONTENT_ID, SkipLink } from '../a11y/SkipLink';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import { usePushStart } from '../push/start';
import { useKeyboardInset } from '../responsive/keyboard';
import { Deferred } from '../lazy/Deferred';
import { ScreenLoading } from '../lazy/screen';
import { NotFound } from '../screens/notfound/NotFound';
import { BlockedOrg } from './BlockedOrg';
import { useAppEnv } from './context';
import { loginTarget, needsUnlock } from './guard';
import { Header } from './Header';
import { NamedLinks } from './NamedLinks';
import { PageToolsSlot } from './PageTools';
import { RenewalNotice } from './RenewalNotice';

// The parts of the shell shown only while signed in – the sidebar, the bottom bar, the sub-navigation of the category
// and the banner of an orchestrator on another computer – load with the first signed-in screen, not with the first load
// of the app (06-web.md section 12.2): the sign-in screen carries none of their code. A chunk that cannot be loaded
// leaves its place empty (`Deferred`).
const Nav = lazy(() => import('./Nav').then((module) => ({ default: module.Nav })));
const BottomNav = lazy(() => import('../responsive/BottomNav').then((module) => ({ default: module.BottomNav })));
const CategoryNav = lazy(() => import('./CategoryNav').then((module) => ({ default: module.CategoryNav })));
const RemoteAgentBanner = lazy(() =>
  import('./RemoteAgentBanner').then((module) => ({ default: module.RemoteAgentBanner })),
);
// loaded with the first follow-up write that failed
const FollowUps = lazy(() => import('./FollowUps').then((module) => ({ default: module.FollowUps })));

/** An organization's ID; a unique name never has this form. */
const ORG_ID = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i;

/** The segment after `/o/` of `path`, null outside an org. */
const orgSegment = (path: string) => matchPath('/o/:org/*', path)?.params.org ?? null;

function Shell() {
  const { app } = useAppEnv();
  const location = useLocation();
  const keyboard = useKeyboardInset();
  // the place of the open page's control in the header (`PageTools.tsx`)
  const [pageTools, setPageTools] = useState<HTMLElement | null>(null);
  const phase = useStore((state) => state.session.phase, app.store);
  const profile = useStore((state) => state.me.profile, app.store);
  // the org of the address by its ID, as every page of it reads it; null for an org the user does not belong to. While
  // the profile is not known, an ID is taken as it is and its page loads, and a name waits for the profile
  const segment = orgSegment(location.pathname);
  const unread = profile === null && segment !== null && ORG_ID.test(segment);
  // the segment is as the address has it, a name in it perhaps percent-encoded: `inward` reads it decoded
  const inside = orgSegment(inward(profile, location.pathname)) ?? '';
  const org = segment === null || unread ? segment : resolveOrg(profile, inside);
  const block = useStore((state) => (org === null ? null : orgEntry(state.orgs, org).blocked), app.store);
  const unlocked = phase === 'unlocked';
  // a part of what the person did was not written
  const incomplete = useStore((state) => state.followups.failed.length > 0, app.store);
  // an old link to the hosted orchestrator's task below the user's private org: it opens the orchestrator's own address
  // and never makes that org the active one; until the task's row tells, a task of a private org waits for it
  const task = matchPath('/o/:org/t/:task', location.pathname)?.params.task ?? null;
  const hosted = useStore(
    (state) =>
      task === null || !meOrgs(state.me.profile).some((item) => item.org_id === org && item.private)
        ? 'no'
        : hostedTask(state, task),
    app.store,
  );
  const member = useStore(
    (state) =>
      org !== null && state.me.userId !== null && orgEntry(state.orgs, org).log?.state.member(state.me.userId) != null,
    app.store,
  );
  const navigate = useNavigate();
  const { locale } = useI18n();
  // push of this browser, once signed in: only a browser with the push worker loads the push code (`ui/push/start.ts`)
  usePushStart(unlocked ? app.client : null, locale, navigate);
  useEffect(() => {
    if (!unlocked) return;
    if (org !== null) {
      if (hosted === 'no') app.activate(org);
      return;
    }
    // a page outside an org (settings, community, …) opened directly: the landing org becomes the active one, so
    // the sections of the active org have one without a further step (KOR-68)
    const landing = app.store.getState().session.activeOrg === null ? app.landingOrg() : null;
    if (landing !== null) app.activate(landing);
  }, [app, org, unlocked, profile, hosted]);
  // while the row of a private org's task is still loading, and while an old link to the orchestrator's task leads to
  // its page, that org's channel runs without making it the active one: no stream of the selected org starts in
  // between, neither when the orchestrator page is left for such a task nor on the way to the orchestrator page, which
  // shows it too (`HostedState`); the shell keeps showing the handed-over org itself while `/orchestrator` names it, so
  // the hand-over never depends on when the lazily loaded page mounts
  const handedOver = location.pathname === HOSTED_PATH ? shownOf(location.state) : null;
  const shown = !unlocked ? null : org !== null ? (hosted === 'no' ? null : org) : handedOver;
  useEffect(() => (shown === null ? undefined : app.show(shown)), [app, shown]);
  useEffect(() => {
    if (org === null || !unlocked || !member) return;
    const orgs = meOrgs(app.store.getState().me.profile).map((item) => item.org_id);
    void ensureOwnNameOnce(app.tasks, org, orgs);
    // the naming job runs once per org and nothing waits for it: its code loads with it, not with the first load
    // (06-web.md section 12.2). The module is a plain parameter: a destructured one makes the bundler wrap the
    // import() in an async function that the integrity check cannot read (HOT-47). A chunk that cannot be loaded
    // (network, a build replaced by a newer one, a refused integrity check) ends the attempt like a failed job: nothing
    // is left unhandled, and the next open of the org tries again (the job itself was not started, so nothing marks
    // it as done). The labels of devices are written where devices are shown, not here: that job reads the org's whole
    // device list, which no other page asks for (`DevicesScreen.tsx`, ADR-796)
    void import('../../core/org/orgname').then((names) => names.ensureNamesOnce(app.tasks, org)).catch(() => null);
  }, [app, org, unlocked, member]);
  const signedIn = unlocked && profile !== null;
  useEffect(() => {
    if (!signedIn) return;
    // the hub reads the person's right on GitHub in the background once it knows their account (ADR-3726 point 5), on
    // whichever page the app starts. A name the hub does not take is shown (`FollowUps`); what ends here is a chunk or
    // the person's own record that cannot be loaded, before anything was written: the next start tries again
    void import('../../core/personacts/acts').then((acts) => acts.nameAccount(app.tasks)).catch(() => null);
  }, [app, signedIn]);
  // a name no org of the profile has may be new: this tab hears the frame `org` of the org it shows alone, so a push
  // message can carry a name another org took since. The profile is read once more for each navigation to such a name,
  // before the shell says "not found". `answered` is the navigation whose name was judged on a fresh profile: the page
  // the app starts with and the one the sign-in leads to come right after the first read, so they ask for nothing
  // (state derived during render; null: the next page is that first one)
  const [answered, setAnswered] = useState<Location | null>(null);
  const first = !unlocked || profile === null || location.pathname === '/login';
  if (first !== (answered === null)) setAnswered(first ? null : location);
  const renamed = !first && segment !== null && org === null && !ORG_ID.test(segment) && answered !== location;
  useEffect(() => {
    if (!renamed) return;
    let live = true;
    // a profile that cannot be read leaves the name unknown
    void app
      .loadMe()
      .catch(() => null)
      .then(() => {
        if (live) setAnswered(location);
      });
    return () => {
      live = false;
    };
  }, [app, renamed, location]);
  // an org joined in another browser since this page was loaded: its ID is looked for once in the user's own profile,
  // with "not found" shown meanwhile. Neither read tells whether such an org exists
  const joined = unlocked && segment !== null && org === null && ORG_ID.test(segment) ? segment : null;
  useEffect(() => {
    if (joined !== null) void app.loadMe().catch(() => null);
  }, [app, joined]);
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
    return <Navigate to={loginTarget(location.pathname, location.search, location.hash)} replace />;
  }
  if (hosted === 'yes') {
    const state: HostedState = { shown: org! };
    return <Navigate to={`${HOSTED_PATH}${location.search}${location.hash}`} state={state} replace />;
  }
  if (unlocked && org !== null && segment !== org) {
    const to = `${inward(profile, location.pathname)}${location.search}${location.hash}`;
    return <Navigate to={to} state={location.state} replace />;
  }
  // the public landing page (06-web.md section 2.4a) brings its own header and footer, in the look of dfx.swiss
  if (location.pathname === '/') return <Outlet />;
  const docked = unlocked && keyboard === 0;
  const foreign = segment !== null && org === null;
  const absent = profile === null ? null : renamed ? <ScreenLoading /> : <NotFound />;
  return (
    <div
      className={`grid min-h-screen grid-cols-[minmax(0,1fr)] grid-rows-[4rem_auto_minmax(0,1fr)] bg-gray-50 md:[&:has([data-fill])]:h-[100dvh] ${
        unlocked ? 'md:grid-cols-[4.5rem_minmax(0,1fr)] lg:grid-cols-[15rem_minmax(0,1fr)]' : ''
      } ${docked ? 'pb-[calc(4rem+env(safe-area-inset-bottom))] md:pb-0' : ''}`}
      style={keyboard > 0 ? { paddingBottom: keyboard } : undefined}
      data-testid="shell.layout"
      data-keyboard={keyboard}
    >
      <SkipLink />
      {/* the design's sidebar from `md` (signed in): the whole height of the page beside the header and the content */}
      {unlocked && (
        <div className="hidden min-w-0 md:col-start-1 md:row-span-3 md:row-start-1 md:block" data-testid="shell.side">
          <Deferred>
            <Nav />
          </Deferred>
        </div>
      )}
      <Header pageTools={setPageTools} />
      <div
        className={`row-start-3 flex min-h-0 min-w-0 flex-col ${unlocked ? 'col-start-1 md:col-start-2' : 'col-span-full'}`}
      >
        {unlocked && (
          <Deferred>
            <RemoteAgentBanner />
          </Deferred>
        )}
        <RenewalNotice />
        {unlocked && incomplete && (
          <Deferred>
            <FollowUps />
          </Deferred>
        )}
        {/* a page marked `data-fill` (the community's chat, which fills the window to its bottom) makes the column a
            flex column it takes the rest of, and from `md` the shell exactly the window's height, so only the page's
            own list scrolls; every other page keeps the block layout */}
        <div
          id={CONTENT_ID}
          tabIndex={-1}
          className="min-w-0 flex-1 focus:outline-none [&:has(>[data-fill])]:flex [&:has(>[data-fill])]:min-h-0 [&:has(>[data-fill])]:flex-col"
        >
          {unlocked && block === null && !foreign && (
            <Deferred>
              <CategoryNav />
            </Deferred>
          )}
          <PageToolsSlot.Provider value={pageTools}>
            {foreign ? absent : block === null ? <Outlet /> : <BlockedOrg block={block} />}
          </PageToolsSlot.Provider>
        </div>
      </div>
      {docked && (
        <Deferred>
          <BottomNav />
        </Deferred>
      )}
    </div>
  );
}

export function Layout() {
  return (
    <NamedLinks>
      <Shell />
    </NamedLinks>
  );
}
