// The session detail (06-web.md section 5.5): tabs **Chat** (default: the text protocol of this session only, with its
// work VM jobs, the agent's messages and the prompts as the design's messages; KONZEPT E-46 – there is no terminal
// recording, and an old link to the former tab `terminal` opens the chat, the first tab), **Subagents** (its subagent
// sessions, `children/ChildrenTab.tsx`, address `?tab=children`), **Browser** (the session's platform browser: live
// picture and action record, `browser/BrowserTab.tsx`, section 5.4b) and **Details** (the session's IDs and its start,
// `SessionFacts`), as the prototype names them. The head is the design's head: the task's title, below it the session's
// name as its sub-line ("Main session", "Subagent 1.2 · started by subagent 1"), on its right the session's state ring
// and "Make this session an orchestrator" for the task owner where the hub allows it (`OrchestratorAction`, ADR-082
// section 6). The page of the task's main session has the task's composer on top of its chat for writers, as the
// design's session page (a prompt goes to the task and so to its main session); a subagent's page has none. The session row comes from
// `GET /v1/sessions/{id}`, the task (title, sibling and child rows) from `GET /v1/tasks/{task}`; the chat events of the
// session are read newest page first, older pages as the chat is scrolled (`useChatPaging`). In the DFX Work design the
// page is a stack of cards below its head: "Sessions" (`SessionGraph`), "Overview" (the session's facts as tiles,
// `SessionOverview`), then side by side "Subscriptions" - the subscriptions that served the session with their
// figures (`SessionServed`, ADR-103 section 5) and why it runs on its model access (`SessionAccess`, ADR-818 section 8)
// - and "Work VM" with the runtimes (`WorkvmPanel`), and last the card of the tabs.
import { lazy, Suspense, useEffect, useId, useMemo } from 'react';
import { useLocation, useParams } from 'react-router-dom';
import { CHAT_KINDS } from '../../../core/chat/actions';
import type { SessionSubscriptions } from '../../../core/consumption/consumption';
import { servedText, useServedName } from '../../subscriptions/served';
import { selectTimeline } from '../../../core/chat/timeline';
import { selectSessionIndex, type SessionNode } from '../../../core/sessions/tree';
import { loadSession } from '../../../core/store/slices/sessions';
import type { SessionEntry, TaskRow } from '../../../core/store/slices/tasks';
import { parseTime } from '../../../core/encoding/time';
import { sessionVm } from '../../../core/tasks/placement';
import { Card } from '../../calm/Card';
import { TimeLabel } from '../../calm/TimeLabel';
import { useTitle } from '../tasks/hooks';
import '../../../core/i18n/lazy/tasks';
import { pullOnce } from '../../../core/tasks/pull';
import { useNow } from '../../countdown/useNow';
import { useLiveReload } from '../../hooks/useLiveReload';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { ChunkBoundary } from '../../lazy/ChunkBoundary';
import { useAppEnv } from '../../shell/context';
import { taskPages } from '../../task-pages';
import { LoadError } from '../errors/pages';
import { SessionState } from '../../task-tabs/sessions/SessionsTab';
import { ChildrenTab } from './children/ChildrenTab';
import { OrchestratorAction } from './OrchestratorAction';
import { SessionGraph } from './SessionGraph';
import { SessionAccess } from './SessionAccess';
import { SessionOverview } from './SessionOverview';
import { WorkvmPanel } from './WorkvmPanel';
import { useSessionWorkvms } from './WorkvmRuntime';
import { CARD_BODY, FACT_LABEL, FACT_VALUE, FACTS, PAGE } from '../task/look';
import { PAGE_TITLE } from '../../calm/Page';
import { Timeline } from '../../task-tabs/chat/Timeline';
import { useChatPaging } from '../../task-tabs/chat/useChatPaging';
import { ChatComposer } from '../../task-tabs/chat/ChatComposer';
import { ExpiredNote } from '../../task-tabs/chat/ExpiredNote';
import { useOrgView } from '../tasks/hooks';
import { activeTab, Tabs } from '../task/Tabs';

const BrowserTab = lazy(() => import('../../browser/BrowserTab'));

const TAB_IDS = ['chat', 'children', 'browser', 'details'] as const;

/** The tab "Details": the session's IDs and when it started, as the prototype's facts (full IDs in the monospace). */
function SessionFacts({ entry }: { readonly entry: SessionEntry }) {
  const { t } = useI18n();
  const row = entry.row;
  const vm = sessionVm(row);
  return (
    <dl className={FACTS} data-testid="session.facts">
      <div className="flex min-w-0 flex-col gap-2">
        <dt className={FACT_LABEL}>{t('session.facts.id')}</dt>
        <dd className={`${FACT_VALUE} font-mono text-xs`} data-testid="session.facts.id">
          {row.session_id}
        </dd>
      </div>
      <div className="flex min-w-0 flex-col gap-2">
        <dt className={FACT_LABEL}>{t('session.facts.vm')}</dt>
        <dd className={`${FACT_VALUE} ${vm === null ? '' : 'font-mono text-xs'}`} data-testid="session.facts.vm">
          {vm ?? t('session.facts.none')}
        </dd>
      </div>
      <div className="flex min-w-0 flex-col gap-2">
        <dt className={FACT_LABEL}>{t('session.facts.started')}</dt>
        <dd className={FACT_VALUE} data-testid="session.facts.started">
          <TimeLabel at={parseTime(row.created_at)} testId="session.facts.started.time" />
        </dd>
      </div>
    </dl>
  );
}

/** The title of the session's task (its verified title, as the task page names it). */
function TaskTitle({ task }: { readonly task: string }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const row = useStore((state) => state.tasks.tasks[task] ?? null, app.store);
  if (row === null) return <>{t('tasks.title.loading')}</>;
  return <KnownTitle row={row} />;
}

function KnownTitle({ row }: { readonly row: TaskRow }) {
  const { t } = useI18n();
  const title = useTitle(row);
  if (title.status === 'verified') return <>{title.text}</>;
  if (title.status === 'unverifiable') return <>{t('tasks.title.unverifiable', { code: title.code })}</>;
  return <>{t('tasks.title.loading')}</>;
}

/** The sub-line of the head: the session's name, for a subagent who started it. */
function SessionSubLine({ node }: { readonly node: SessionNode | undefined }) {
  const { t } = useI18n();
  const path = node === undefined ? [] : node.path;
  const sub = node !== undefined && node.depth > 0;
  const parent = path.slice(0, -1).join('.');
  return (
    <p className="flex min-w-0 flex-wrap items-center gap-x-2 text-sm text-gray-600" data-testid="session.subline">
      <span data-testid="session.title">
        {sub ? t('task.chat.subagent', { path: path.join('.') }) : t('task.sessions.main')}
      </span>
      {sub && <span aria-hidden="true">·</span>}
      {sub && (
        <span data-testid="session.started-by">
          {parent === '' ? t('session.started.main') : t('session.started.by', { path: parent })}
        </span>
      )}
    </p>
  );
}

function SessionChat({ entry }: { readonly entry: SessionEntry }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const { wg_id: wg, task_id: task, session_id: session, org_id: org } = entry.row;
  const select = useMemo(() => selectTimeline(wg, task, session), [wg, task, session]);
  const items = useStore(select, app.store);
  const paging = useChatPaging(org, wg, task, session);
  const row = useStore((state) => state.tasks.tasks[task] ?? null, app.store);
  const { state, userId } = useOrgView(org);
  const writer = state !== null && userId !== null && state.canWriteWg(userId, wg);
  // newest first, as the conversation card of the design (the task tab "Chat" reads the same way); the composer on
  // top for a writer on the page of the task's main session, where a prompt goes (`POST /v1/tasks/{task}/prompts`) -
  // a subagent takes no prompt of a person, its page has none
  return (
    <>
      {writer && row !== null && row.main_session_id === session && <ChatComposer task={row} main={entry} />}
      <Timeline
        listId="session.chat"
        pages={taskPages(org, task)}
        items={items}
        paging={paging}
        newestFirst
        empty={t('session.chat.empty')}
      />
      <ExpiredNote of={session} />
    </>
  );
}

const NO_BLOCKS: readonly (SessionSubscriptions | null)[] = [];

/** The subscriptions that served the session (ADR-103 section 5), from the session's detail answer. */
function SessionServed({ session }: { readonly session: string }) {
  const { app } = useAppEnv();
  const { t, locale } = useI18n();
  const found = useStore((state) => state.sessions.details[session]?.subscriptions ?? null, app.store);
  const blocks = useMemo(() => (found === null ? NO_BLOCKS : [found]), [found]);
  const name = useServedName(blocks);
  // the times of the uses read relative to now ("12:10"), refreshed each minute
  const now = useNow(true, 60_000);
  return (
    <p
      className="text-sm text-gray-600"
      data-testid="session.subscriptions"
      data-current={found?.current?.subscriptionId ?? ''}
    >
      {servedText(t, locale, found, name, now)}
    </p>
  );
}

/** The card "Subscriptions": which subscriptions served the session and why it runs on its access. */
function SubscriptionsCard({ session }: { readonly session: string }) {
  const { t } = useI18n();
  const id = useId();
  return (
    <Card title={t('session.subscriptions.title')} titleId={id} headBelow={16} testId="session.subscriptions.card">
      <div className={CARD_BODY}>
        <SessionServed session={session} />
        <SessionAccess session={session} />
      </div>
    </Card>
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
  const workvms = useSessionWorkvms(entry.row);
  // the chat events of the task, whichever tab is open
  useEffect(() => {
    pullOnce(app.tasks, org, wg, { kinds: CHAT_KINDS, task }).catch(() => 0);
  }, [app, org, wg, task]);
  return (
    <main
      // the design's page frame, as on the task page (`look.ts`): the whole content column with the inset of every page
      className={PAGE}
      data-testid="session.screen"
    >
      {/* the design's page head: the task's title with the session's name below it, on its right the session's state
          ring and the orchestrator action */}
      <header className="grid min-w-0 grid-cols-1 items-start gap-4 md:grid-cols-[minmax(0,1fr)_auto]">
        <div className="flex min-w-0 flex-col gap-2">
          <h1 className={`${PAGE_TITLE} text-gray-900`} data-testid="session.task-title">
            <TaskTitle task={task} />
          </h1>
          <SessionSubLine node={node} />
        </div>
        <div className="flex min-w-0 flex-wrap items-center gap-4 md:justify-end">
          <span className="inline-flex min-h-11 items-center">
            <SessionState row={entry.row} />
          </span>
          <OrchestratorAction entry={entry} depth={node?.depth ?? 0} />
        </div>
      </header>
      <SessionGraph entry={entry} />
      <SessionOverview entry={entry} workvms={workvms} />
      {/* the subscriptions that served the session beside its work VM, one below the other where they do not fit */}
      <div className="grid min-w-0 grid-cols-[repeat(auto-fit,minmax(min(100%,27rem),1fr))] items-stretch gap-6">
        <SubscriptionsCard session={session} />
        <WorkvmPanel task={task} session={session} workvms={workvms} />
      </div>
      {/* the conversation card: the session's views as the card's tabs, the open view below them */}
      <section className="flex min-w-0 flex-col gap-4 rounded-xl border border-gray-200 bg-white pb-4">
        <Tabs tabs={tabs} label={t('session.tabs.label')} testId="session.tabs" />
        <div className="flex min-w-0 flex-col gap-4 px-4">
          {active === 'chat' && <SessionChat entry={entry} />}
          {active === 'children' && <ChildrenTab entry={entry} />}
          {active === 'details' && <SessionFacts entry={entry} />}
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
