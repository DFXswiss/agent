// The session detail (06-web.md section 5.5): tabs **Chat** (default: the text protocol of this session only, with its
// work VM jobs; the header adds the work VM runtime; KONZEPT E-46 – there is no terminal recording, and an old link to
// the former tab `terminal` opens the chat, the first tab), **Children** (its subagent sessions,
// `children/ChildrenTab.tsx`) and **Browser** (the session's platform browser: live picture and action record,
// `browser/BrowserTab.tsx`, section 5.4b). The header offers the task owner "Make this
// session an orchestrator" where the hub allows it (`OrchestratorAction`, ADR-082 section 6). The session row comes from
// `GET /v1/sessions/{id}`, the task (title, sibling and child rows) from `GET /v1/tasks/{task}`; the chat events of the
// session are read newest page first, older pages on "Load more" (`useChatPaging`). Below the facts the header names
// the Claude subscriptions that served the session with their figures (`SessionServed`, ADR-103 section 5) and why it
// runs on its model access (`SessionAccess`, ADR-818 section 8).
import { lazy, Suspense, useEffect, useMemo } from 'react';
import { useLocation, useParams } from 'react-router-dom';
import { CHAT_KINDS } from '../../../core/chat/actions';
import type { SessionSubscriptions } from '../../../core/consumption/consumption';
import { servedText, useServedName } from '../../subscriptions/served';
import { selectTimeline } from '../../../core/chat/timeline';
import { selectSessionIndex } from '../../../core/sessions/tree';
import { loadSession } from '../../../core/store/slices/sessions';
import type { SessionEntry } from '../../../core/store/slices/tasks';
import { pullOnce } from '../../../core/tasks/pull';
import { useNow } from '../../countdown/useNow';
import { useLiveReload } from '../../hooks/useLiveReload';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { ChunkBoundary } from '../../lazy/ChunkBoundary';
import { useAppEnv } from '../../shell/context';
import { LoadError } from '../errors/pages';
import { SessionFacts, SessionState } from '../../task-tabs/sessions/SessionsTab';
import { ChildrenTab } from './children/ChildrenTab';
import { OrchestratorAction } from './OrchestratorAction';
import { SessionGraph } from './SessionGraph';
import { SessionAccess } from './SessionAccess';
import { WorkvmPanel } from './WorkvmPanel';
import { WorkvmRuntime } from './WorkvmRuntime';
import { Timeline } from '../../task-tabs/chat/Timeline';
import { useChatPaging } from '../../task-tabs/chat/useChatPaging';
import { activeTab, Tabs } from '../task/Tabs';

const BrowserTab = lazy(() => import('../../browser/BrowserTab'));

const TAB_IDS = ['chat', 'children', 'browser'] as const;

function SessionChat({ entry }: { readonly entry: SessionEntry }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const { wg_id: wg, task_id: task, session_id: session, org_id: org } = entry.row;
  const select = useMemo(() => selectTimeline(wg, task, session), [wg, task, session]);
  const items = useStore(select, app.store);
  const paging = useChatPaging(org, wg, task, session);
  return <Timeline listId="session.chat" items={items} paging={paging} empty={t('session.chat.empty')} />;
}

const NO_BLOCKS: readonly (SessionSubscriptions | null)[] = [];

/** The Claude subscriptions that served the session (ADR-103 section 5), from the session's detail answer. */
function SessionServed({ org, session }: { readonly org: string; readonly session: string }) {
  const { app } = useAppEnv();
  const { t, locale } = useI18n();
  const found = useStore((state) => state.sessions.details[session]?.subscriptions ?? null, app.store);
  const blocks = useMemo(() => (found === null ? NO_BLOCKS : [found]), [found]);
  const name = useServedName(org, blocks);
  // the times of the uses read relative to now ("12:10"), refreshed each minute
  const now = useNow(true, 60_000);
  return (
    <p className="text-sm text-gray-600" data-testid="session.subscriptions" data-current={found?.current ?? ''}>
      {servedText(t, locale, found, name, now)}
    </p>
  );
}

function SessionView({ entry }: { readonly entry: SessionEntry }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const location = useLocation();
  const select = useMemo(() => selectSessionIndex(entry.row.task_id), [entry.row.task_id]);
  const node = useStore(select, app.store).get(entry.row.session_id);
  const tabs = TAB_IDS.map((id) => ({ id, label: t(`session.tab.${id}`) }));
  const active = activeTab(location.search, tabs);
  const { org_id: org, wg_id: wg, task_id: task, session_id: session } = entry.row;
  // the chat events of the task (also the `workvm.state` events of the header), whichever tab is open
  useEffect(() => {
    pullOnce(app.tasks, org, wg, { kinds: CHAT_KINDS, task }).catch(() => 0);
  }, [app, org, wg, task]);
  return (
    <main
      // the design's page frame, as on the task page: 16 px on a phone, 24 px from a tablet, 32 px on a wide screen
      className="mx-auto flex w-full min-w-0 max-w-6xl flex-col gap-6 p-4 md:p-6 lg:px-8"
      data-testid="session.screen"
    >
      {/* the design's page head: the session's name with its state ring on the right, its facts below */}
      <header className="grid min-w-0 grid-cols-1 items-start gap-x-4 gap-y-2 md:grid-cols-[minmax(0,1fr)_auto]">
        <h1
          className="flex min-w-0 flex-wrap items-center gap-x-4 gap-y-2 text-[26px] font-bold leading-8 tracking-tight text-gray-900 [overflow-wrap:anywhere]"
          data-testid="session.title"
        >
          {node !== undefined && node.depth > 0
            ? t('task.chat.subagent', { path: node.path.join('.') })
            : t('session.title')}
          <SessionState state={entry.row.state} />
        </h1>
        <div className="md:col-start-2 md:row-start-1">
          <OrchestratorAction entry={entry} depth={node?.depth ?? 0} />
        </div>
        <div className="flex min-w-0 flex-col gap-2 text-sm text-gray-600 md:col-span-2">
          <SessionFacts node={{ entry }} />
          <SessionServed org={org} session={session} />
          <SessionAccess session={session} />
          <WorkvmRuntime wg={wg} task={task} session={session} />
        </div>
      </header>
      <SessionGraph entry={entry} />
      <WorkvmPanel wg={wg} task={task} session={session} />
      {/* the conversation card: the session's views as the card's tabs, the open view below them */}
      <section className="flex min-w-0 flex-col gap-4 rounded-xl border border-gray-200 bg-white pb-4">
        <Tabs tabs={tabs} label={t('session.tabs.label')} testId="session.tabs" />
        <div className="flex min-w-0 flex-col gap-4 px-4">
          {active === 'chat' && <SessionChat entry={entry} />}
          {active === 'children' && <ChildrenTab entry={entry} />}
          {active === 'browser' && (
            <ChunkBoundary
              fallback={
                <p className="text-sm text-red-800" role="alert" data-testid="browser.chunk-unavailable">
                  {t('app.screen-unavailable.title')}
                </p>
              }
            >
              <Suspense fallback={<p data-testid="browser.loading">{t('app.loading')}</p>}>
                <BrowserTab org={org} wg={wg} task={task} session={session} />
              </Suspense>
            </ChunkBoundary>
          )}
        </div>
      </section>
    </main>
  );
}

export function SessionScreen() {
  const { session } = useParams() as { readonly session: string };
  const { app } = useAppEnv();
  const { t } = useI18n();
  const entry = useStore((state) => state.tasks.sessions[session] ?? null, app.store);
  const detail = useStore((state) => state.sessions.details[session] ?? null, app.store);
  useEffect(() => {
    void loadSession(app.tasks, session);
  }, [app, session]);
  useLiveReload(app.store, () => void loadSession(app.tasks, session));
  if (entry !== null) return <SessionView entry={entry} />;
  if (detail?.status === 'error') {
    return <LoadError code={detail.code!} testId="session.error" retry={() => void loadSession(app.tasks, session)} />;
  }
  return (
    <p className="p-4" data-testid="session.loading">
      {t('session.loading')}
    </p>
  );
}
