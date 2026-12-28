// The community screen (14-community.md sections 4.2 and 6), route `/community`: one group chat of every user of the
// platform, independent of the org in view. The screen starts the community client of this sign-in if the background
// job has not (`Community.start` runs once) and keeps a live channel open (the landing org's, if no org is active), so
// new messages, removals and mutes arrive without a reload. Every visit of a running client reads the state and the
// newest page again (`useVisitRead`); `data-read` marks the screen once that read is back (06-web.md section 12.2a).
//
// States: loading; a hub without the community; errors through the error catalog with "Try again"; waiting for the
// key ("Community is being unlocked …", after two minutes "… as soon as another user is online"); a failed key; empty;
// muted (no composer). "Load older messages" at the top; moderators see the muted users (a tool of the page head).
// While the page is visible the read position follows the newest message shown. States and notices are quiet lines
// (no tinted boxes, the DFX Work design).
import { useEffect, useState, useSyncExternalStore } from 'react';
import { Navigate, useLocation } from 'react-router-dom';
import { type Community, codeOf, community } from '../../../core/community/engine';
import { useNow } from '../../countdown/useNow';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import { loginTarget } from '../../shell/guard';
import { Composer } from './Composer';
import { Messages } from './Messages';
import { MutedUsers } from './MutedUsers';
import { PAGE, PageHead } from '../../calm/Page';
import { BUTTON, CARD } from '../task/look';

/** After this long without a key the waiting text says that another user has to be online. */
export const LONG_WAIT_MS = 120_000;

/** The community client of the signed-in browser (the job's, or created here). */
export function useCommunity(): Community {
  const { app } = useAppEnv();
  // a new sign-in renews the client (`community` compares the store's generation)
  useStore((state) => state.me.userId, app.store);
  return community({ store: app.store, client: app.client, prefs: app.prefs });
}

function subscribeVisibility(changed: () => void): () => void {
  document.addEventListener('visibilitychange', changed);
  return () => document.removeEventListener('visibilitychange', changed);
}

/** Whether the page is visible (not a background tab, not minimised). */
export function usePageVisible(): boolean {
  return useSyncExternalStore(subscribeVisibility, () => document.visibilityState === 'visible');
}

function Waiting({ since }: { readonly since: number | null }) {
  const { t } = useI18n();
  const now = useNow(true, 5_000);
  const long = since !== null && now - since >= LONG_WAIT_MS;
  return (
    <p role="status" className="text-sm text-gray-700" data-testid="community.waiting" data-long={long}>
      {t(long ? 'community.waiting.long' : 'community.waiting')}
    </p>
  );
}

function Older({ engine }: { readonly engine: Community }) {
  const { t, error } = useI18n();
  const [busy, setBusy] = useState(false);
  // the failure text, empty while there is none
  const [failure, setFailure] = useState('');
  const load = async () => {
    setBusy(true);
    setFailure('');
    try {
      await engine.loadOlder();
    } catch (caught) {
      setFailure(error(codeOf(caught)).title);
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="flex flex-col items-center gap-2">
      <button
        type="button"
        className={BUTTON}
        disabled={busy}
        onClick={() => void load()}
        data-testid="community.older"
      >
        {busy ? t('community.older.loading') : t('community.older')}
      </button>
      <p role="alert" hidden={failure === ''} className="text-sm text-red-800" data-testid="community.older.error">
        {failure}
      </p>
    </div>
  );
}

function Ready({ engine }: { readonly engine: Community }) {
  const { app } = useAppEnv();
  const { t, error } = useI18n();
  const state = useStore((s) => s.community, app.store);
  const visible = usePageVisible();
  const [notice, setNotice] = useState<string | null>(null);
  const newest = state.messages[state.messages.length - 1]?.seq ?? 0;
  useEffect(() => {
    if (!visible || newest <= state.lastRead) return;
    engine.markRead(newest).catch(() => undefined);
  }, [engine, visible, newest, state.lastRead]);
  const firstPost = !state.posted; // the hub's `posted`
  return (
    <>
      {/* the head of the card (the DFX Work design): the composer on top, then what the key or a moderation says */}
      <div className="flex min-w-0 flex-none flex-col gap-4 border-b border-gray-200 pb-4" data-testid="community.top">
        {state.muted ? (
          <p role="status" className="text-sm text-gray-700" data-testid="community.muted">
            {t('community.muted')}
          </p>
        ) : (
          state.key === 'ready' && <Composer engine={engine} firstPost={firstPost} />
        )}
        {(state.key === 'none' || state.key === 'waiting') && <Waiting since={state.waitingSince} />}
        {state.key === 'failed' && (
          <div role="alert" className="flex flex-col gap-2 text-sm text-red-800" data-testid="community.key-failed">
            <p className="font-semibold">{t('community.key-failed')}</p>
            <p>{error(state.keyCode!).body}</p>
          </div>
        )}
        {notice !== null && (
          <p role="status" className="text-sm text-gray-700" data-testid="community.status">
            {notice}
          </p>
        )}
      </div>
      {/* the conversation newest first; from `md` only this list scrolls, inside the card (a phone scrolls the page) */}
      <div
        className="flex min-h-0 min-w-0 flex-1 flex-col gap-4 md:-mr-4 md:overflow-y-auto md:overscroll-contain md:pr-4"
        data-testid="community.feed"
      >
        {state.loaded && state.messages.length === 0 && (
          <p className="py-8 text-center text-sm text-gray-600" data-testid="community.empty">
            {t('community.empty')}
          </p>
        )}
        <Messages messages={state.messages} me={state.me} engine={engine} onNotice={setNotice} />
        {state.older && <Older engine={engine} />}
      </div>
    </>
  );
}

/** A failure from the error catalog with "Try again": a failed start, or a failed read of a visit. */
function Failure(props: {
  readonly code: string;
  readonly onRetry: () => void;
  readonly testId: string;
  readonly retryId: string;
}) {
  const { t, error } = useI18n();
  return (
    <div
      role="alert"
      className="flex flex-col gap-2 text-sm text-red-800"
      data-testid={props.testId}
      data-code={props.code}
    >
      <p className="font-semibold">{error(props.code).title}</p>
      <p>{error(props.code).body}</p>
      <button type="button" className={`${BUTTON} self-start`} onClick={props.onRetry} data-testid={props.retryId}>
        {t('community.retry')}
      </button>
    </div>
  );
}

/** The read of one visit: running, back (`read`), or failed with its catalog code. */
type VisitRead = 'reading' | 'read' | { readonly code: string };

/**
 * The read of this visit (06-web.md section 12.2a, CONTRIBUTING.md "The frontend shows what the database holds"): a
 * client that already runs reads `GET /v1/community` and the newest page again, side by side, a new one starts and
 * reads both (`Community.visit`); what the store holds shows meanwhile. The visit is read once
 * that is back and the client is ready (a failed start shows the start error); a failed read is shown with "Try
 * again". An answer of an earlier attempt or of a left screen changes nothing. While the screen is open the client
 * follows the messages (`Community.watch`).
 */
function useVisitRead(engine: Community, unlocked: boolean): { readonly read: VisitRead; readonly retry: () => void } {
  const { app } = useAppEnv();
  const [read, setRead] = useState<VisitRead>('reading');
  const [attempt, setAttempt] = useState(0);
  // before the read of the visit, whose start reads the messages only for an open screen
  useEffect(() => (unlocked ? engine.watch() : undefined), [engine, unlocked]);
  useEffect(() => {
    if (!unlocked) return;
    let live = true;
    const done = (next: VisitRead) => {
      if (live) setRead(next);
    };
    engine.visit().then(
      () => done(app.store.getState().community.phase === 'ready' ? 'read' : 'reading'),
      (caught: unknown) => done({ code: codeOf(caught) }),
    );
    return () => {
      live = false;
    };
  }, [app, engine, unlocked, attempt]);
  const retry = () => {
    setRead('reading');
    setAttempt((count) => count + 1);
  };
  return { read, retry };
}

export function CommunityScreen() {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const location = useLocation();
  const unlocked = useStore((state) => state.session.phase === 'unlocked', app.store);
  const phase = useStore((state) => state.community.phase, app.store);
  const code = useStore((state) => state.community.code, app.store);
  const moderator = useStore((state) => state.community.moderator, app.store);
  const engine = useCommunity();
  const visit = useVisitRead(engine, unlocked);
  useEffect(() => {
    if (!unlocked) return;
    // the live channel follows the active org; without one, the landing org's channel carries the community frames
    if (app.store.getState().session.activeOrg !== null) return;
    const org = app.landingOrg();
    if (org !== null) app.activate(org);
  }, [app, unlocked]);
  if (!unlocked) return <Navigate to={loginTarget(location.pathname, location.search, location.hash)} replace />;
  const failed = typeof visit.read === 'object' ? visit.read.code : null;
  return (
    // the chat card fills the window down to its bottom edge (the DFX Work design): the page takes the rest of the
    // shell's content column (a flex column: below the header, the notices and the category tabs, above a phone's
    // bottom navigation), and the card takes what the head leaves; a longer conversation lets the page scroll, so the
    // conversation keeps following its newest message
    <main
      className={`${PAGE} min-h-0 flex-1`}
      data-fill=""
      data-testid="community.screen"
      data-phase={phase}
      data-read={visit.read === 'read'}
    >
      <PageHead
        title={t('community.title')}
        testId="community.head"
        tools={phase === 'ready' && moderator ? <MutedUsers engine={engine} /> : undefined}
      />
      {(phase === 'idle' || phase === 'loading') && (
        <p role="status" className="text-sm text-gray-700" data-testid="community.loading">
          {t('community.loading')}
        </p>
      )}
      {phase === 'absent' && (
        <p className="text-sm text-gray-700" data-testid="community.absent">
          {t('community.absent')}
        </p>
      )}
      {phase === 'error' && (
        // "Try again" is a new read of the visit, which starts the client again
        <Failure code={code!} onRetry={visit.retry} testId="community.error" retryId="community.retry" />
      )}
      {phase === 'ready' && failed !== null && (
        <Failure code={failed} onRetry={visit.retry} testId="community.read-error" retryId="community.read-retry" />
      )}
      {phase === 'ready' && (
        <section className={`${CARD} min-h-0 flex-1 gap-4 p-4 md:overflow-hidden md:p-6`} data-testid="community.card">
          <Ready engine={engine} />
        </section>
      )}
    </main>
  );
}
