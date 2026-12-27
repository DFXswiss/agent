// The task page (06-web.md sections 2.4 and 5, route `/o/:org/t/:task`, right `task:read`): title and state, the task
// menu with "Close task" for writers, "Renamed by session" after a `task.set_title` (WEB-09), and the tab frame. Tabs are discovered at `ui/task-tabs/<area>/index.tsx`
// (ADR-027 section 4): Details (the task itself, the default since the owner's decision of 2026-12-02, ADR-105
// addendum), Claude Code (KONZEPT E-43), Chat and Sessions here; Operations, Whiteboard and Audit join from their
// packages. While "Claude Code" is open the page is the text protocol in Claude Code's look with one slim bar (back to
// the tasks, title, tabs, "Full screen") – no header, notices or task menu; those are on every other tab. It sits in the
// page frame like every other tab (the app's header and navigation stay) and fills the height left below them; "Full
// screen" lays it over the whole window, and the same button or Esc leaves it (`ProtocolPage`, pull request #1014 of
// 2026-12-12).
// Below the header, how the current main session took over the context after a resume (ContextNotice, KOR-33), its
// interruption by a device failure or its continuation after one (DeviceFailureNotice, ADR-087), its move off a device
// that was short of room (TaskMoveNote, ADR-631 section 9), and the newest switch of the model access (ModelSwitchLine,
// ADR-081 section 5), and beside it the hold of the task by its urgency (UrgencyHoldLine, ADR-1148 section 7).
// The send sequence of the home screen navigates here at once (WEB-04); the countdown is part of the chat. The header
// names device and VM of the main session ("on <device> · vm-…", ADR-075 section 6). Below it the agent the task is
// pinned to (`TaskCombination`, ADR-1027) with what is missing when it cannot run. The tab "Claude Code" bears the name
// of the task's agent program; a task of the third program has none and opens the chat where an address asks for it.
// The task's GitHub identity is shown below it; writers change it (`TaskIdentity.tsx`, ADR-078). Below the title the
// name and handle of the task's main agent, with "Rename" for writers (`TaskAgent.tsx`, ADR-095).
// An analysis task carries the badge "Analysis" next to its state (ADR-097 section 6). Below identity and profile the
// task's working modes as chips with "Switch off" and the notice line of the newest choice (`TaskModes.tsx`, ADR-098).
// The ticket fields with "Edit", the status as a choice and, for a task without an agent, "Start agent" (`TaskFields.tsx`,
// E-41, ADR-107 section 7) are the tab "Details" (06-web.md section 5.2b); the other tabs show their own content only, as
// the DFX Work design does.
// The head is the design's head on every tab but "Claude Code" (the prototype's `pages/task.js`): the title, one quiet
// sub-line (`TaskHeadLine.tsx`: number, workgroup, pull requests, "Analysis", "Renamed by session") and on its right
// the state ring with its word and the task menu - nothing else. The task's agent with "Rename", its state line,
// placement, combination, GitHub identity, profile and modes are the card "Agent" of the tab "Details"
// (`TaskAgentParts.tsx`), its runtime a figure of the card "Activity".
// While the hub answers the task at a glance (`GET /v1/tasks/{task}/glance`, feature `task_glance`) its parts stand in
// their places (`glance/TaskGlance.tsx`): a decision it waits for right below the head, its pull requests in the
// sub-line (their cards with the release stages on their full list, linked from the tab "Pull requests"), its last
// step and subagents on the tab "Details".
import { type ReactNode, useEffect, useMemo, useState } from 'react';
import { Link, useLocation, useNavigate, useParams } from 'react-router-dom';
import { closeTask, loadChat } from '../../../core/chat/actions';
import { selectNewestTitle, selectRenamed } from '../../../core/operations/renamed';
import type { TaskRow } from '../../../core/store/slices/tasks';
import { taskAction } from '../../../core/tasks/details';
import { loadTask, sendErrorCode } from '../../../core/tasks/send';
import { useLiveReload } from '../../hooks/useLiveReload';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { taskTabs } from '../../registries/task-tabs';
import { useAppEnv } from '../../shell/context';
import { FullScreen, useFillHeight } from '../../task-tabs/terminal/follow';
import { THEME } from '../../task-tabs/terminal/theme';
import { OwnLook } from '../../theme/ownLook';
import { LoadError } from '../errors/pages';
import { useDirectory, useOrgView, useTitle } from '../tasks/hooks';
import { TaskKey } from '../../work/TaskName';
import { ContextNotice } from './ContextNotice';
import { DeviceFailureNotice } from './DeviceFailureNotice';
import { ModelSwitchLine } from './ModelSwitchLine';
import { TaskMoveNote } from './TaskMoveNote';
import { UrgencyHoldLine } from './UrgencyHoldLine';
import { GlanceNow } from './glance/context';
import { GlanceRefresh, GlanceWaiting } from './glance/TaskGlance';
import { useGlance } from './glance/useGlance';
import { activeTab, Tabs } from './Tabs';
import { Unlocking } from '../../unlock/Unlocking';
import { programOf, terminalTab } from '../../../core/tasks/combination';
import { useCombinationText } from '../../composer/AgentChoice';
import { TaskOrg } from '../../task-org';
import '../../../core/i18n/lazy/operations';
import '../../../core/i18n/lazy/tasks';
import { BUTTON, PAGE } from './look';
import { PAGE_TITLE } from '../../calm/Page';
import { RowMenu } from '../../calm/RowMenu';
import { TaskSubLine, WorkStateMark } from './TaskHeadLine';

const TABS = taskTabs();

/** The tab of the task page at `tab`, asking it to open one of its forms (`open`): the ways of the task menu. */
const tabLink = (task: TaskRow, tab: string, open?: string): string =>
  `/o/${encodeURIComponent(task.org_id)}/t/${encodeURIComponent(task.task_id)}?tab=${tab}${
    open === undefined ? '' : `&open=${open}`
  }`;

/** The task menu of the head (for writers only, as the prototype's `taskMenuItems`): "Edit fields" and "Add label"
 *  open their forms on the tab "Details", "Link a pull request" leads to the form of the tab "Pull requests", "Close
 *  task" (while the hub offers it) is its destructive action with its confirmation. */
function TaskMenu({ task }: { readonly task: TaskRow }) {
  const { app } = useAppEnv();
  const { t, error } = useI18n();
  const navigate = useNavigate();
  const [confirm, setConfirm] = useState(false);
  const [code, setCode] = useState<string | null>(null);
  const closable = taskAction(task, 'close');
  const close = async () => {
    setCode(null);
    try {
      await closeTask(app.tasks, task.task_id);
      setConfirm(false);
    } catch (failure) {
      setCode(sendErrorCode(failure));
    }
  };
  return (
    <div className="flex min-w-0 flex-col items-start gap-2 md:items-end" data-testid="task.menu">
      {confirm ? (
        <div className="flex flex-wrap items-center gap-2 md:justify-end" role="group" aria-label={t('task.menu')}>
          <span className="text-sm text-gray-900">{t('task.close.confirm')}</span>
          <button
            type="button"
            className="inline-flex min-h-11 items-center rounded-lg bg-red-700 px-4 text-sm font-medium text-white"
            onClick={() => void close()}
            data-testid="task.close.confirm"
          >
            {t('task.close.yes')}
          </button>
          <button type="button" className={BUTTON} onClick={() => setConfirm(false)} data-testid="task.close.cancel">
            {t('task.close.no')}
          </button>
        </div>
      ) : (
        // the design's task menu: the three dots of a row, "Close task" its destructive action
        <RowMenu
          name={t('task.menu')}
          items={[
            {
              id: 'edit',
              label: t('task.menu.edit'),
              onSelect: () => navigate(tabLink(task, 'details', 'fields')),
              testId: 'task.menu.edit',
            },
            {
              id: 'label',
              label: t('task.menu.label'),
              onSelect: () => navigate(tabLink(task, 'details', 'labels')),
              testId: 'task.menu.label',
            },
            {
              id: 'pull',
              label: t('task.menu.pull'),
              onSelect: () => navigate(tabLink(task, 'pulls')),
              testId: 'task.menu.pull',
            },
            ...(closable
              ? [
                  {
                    id: 'close',
                    label: t('task.close'),
                    danger: true,
                    onSelect: () => setConfirm(true),
                    testId: 'task.close',
                  },
                ]
              : []),
          ]}
          testId="task.menu.actions"
        />
      )}
      {code !== null && (
        <p className="text-sm text-red-800" role="alert" data-testid="task.close.error" data-code={code}>
          {t('task.close.failed', { reason: error(code).title })}
        </p>
      )}
    </div>
  );
}

/**
 * The page of the tab "Claude Code" (KONZEPT E-43, E-46; 06-web.md section 5.2a): the dark protocol with its slim bar.
 * In the page frame by default, filling the height left below the app's header and navigation (`useFillHeight`); the
 * frame keeps the theme, only this box is dark (`theme-base` and `.claude-protocol` carry their own tokens). "Full
 * screen" lays it over the whole window; while it is there no theme is applied to the document (`OwnLook`), and the
 * same button or Esc brings it back into the frame. Esc leaves full screen before it interrupts a working session: a
 * second Esc in the frame interrupts.
 */
function ProtocolPage({
  row,
  back,
  heading,
  tabs,
  children,
}: {
  readonly row: TaskRow;
  /** Where "Back" leads (absent: the task's workgroup). */
  readonly back: string | undefined;
  readonly heading: ReactNode;
  readonly tabs: ReactNode;
  readonly children: ReactNode;
}) {
  const { t } = useI18n();
  const [full, setFull] = useState(false);
  const page = useFillHeight(!full);
  useEffect(() => {
    if (!full) return undefined;
    // in the capture phase of the window: before the input's Esc, which would interrupt the session
    const onKey = (event: globalThis.KeyboardEvent) => {
      if (event.key !== 'Escape') return;
      event.preventDefault();
      event.stopPropagation();
      setFull(false);
    };
    window.addEventListener('keydown', onKey, true);
    return () => window.removeEventListener('keydown', onKey, true);
  }, [full]);
  return (
    <main
      ref={page}
      // `theme-base`: the protocol keeps its own dark look in both themes (KONZEPT E-43; 06-web.md section 12.3a)
      className={`theme-base flex flex-col ${full ? 'fixed inset-0 z-50' : 'w-full min-w-0'}`}
      style={{ background: THEME.background, color: THEME.foreground }}
      data-testid="task.screen"
      data-layout="terminal"
      data-frame={full ? 'full' : 'framed'}
    >
      {/* over the whole window no theme is applied to the document; in the frame the frame keeps its theme */}
      {full && <OwnLook />}
      <header className="flex min-w-0 items-center gap-4 border-b border-white/10 px-2 text-xs">
        <Link
          to={back ?? `/o/${encodeURIComponent(row.org_id)}/w/${encodeURIComponent(row.wg_id)}`}
          className="flex min-h-11 shrink-0 items-center px-1 text-gray-300 hover:text-white"
          data-testid="task.back"
        >
          {t('task.terminal.back')}
        </Link>
        <h1 className="min-w-0 truncate font-normal text-gray-300" data-testid="task.title">
          {heading}
        </h1>
        <div className="ml-auto min-w-0">{tabs}</div>
        <button
          type="button"
          className="flex min-h-11 min-w-11 shrink-0 items-center justify-center whitespace-nowrap px-2 text-gray-300 hover:text-white"
          onClick={() => setFull((shown) => !shown)}
          data-testid="task.fullscreen"
          data-full={full}
        >
          {t(full ? 'task.terminal.fullscreen.leave' : 'task.terminal.fullscreen')}
        </button>
      </header>
      {/* the status line of the protocol names what the first Esc does in full screen */}
      <FullScreen.Provider value={full}>{children}</FullScreen.Provider>
    </main>
  );
}

function TaskView({ row, back }: { readonly row: TaskRow; readonly back: string | undefined }) {
  const { t } = useI18n();
  const location = useLocation();
  const title = useTitle(row);
  const { app } = useAppEnv();
  const renamed = useStore(
    useMemo(() => selectRenamed(row.org_id, row.wg_id, row.task_id), [row.org_id, row.wg_id, row.task_id]),
    app.store,
  );
  const newestTitle = useStore(
    useMemo(() => selectNewestTitle(row.wg_id, row.task_id), [row.wg_id, row.task_id]),
    app.store,
  );
  // a title event newer than the one the row names (a rename by the session): the row is reloaded (WEB-09)
  useEffect(() => {
    if (newestTitle !== null && newestTitle !== row.title_event_id) loadTask(app.tasks, row.task_id).catch(() => null);
  }, [app, newestTitle, row.title_event_id, row.task_id]);
  // the task with its sessions and their usage after a reconnect or resync (frames may have been lost, KOR-11)
  useLiveReload(app.store, () => void loadTask(app.tasks, row.task_id).catch(() => null));
  const { state, userId } = useOrgView(row.org_id);
  const directory = useDirectory(row.org_id, state !== null);
  // the writer right from the verified log (zero trust)
  const writer = state !== null && userId !== null && state.canWriteWg(userId, row.wg_id);
  // the task's attention record (absent: the main session and the row decide)
  const record = useStore((store) => store.attention.rows[row.task_id] ?? null, app.store);
  // the task at a glance, read again on the task's frames (`glance/useGlance.ts`); without it the head is as before
  const glance = useGlance(row, record);
  // the agent's tab bears the name of the task's program; the third program has none: its sessions are followed in the
  // shared chat (ADR-1027), also when an address asks for the terminal
  const { program } = useCombinationText();
  const other = !terminalTab(row);
  const shown = other ? TABS.filter((tab) => tab.id !== 'terminal') : TABS;
  const tabs = shown.map((tab) => ({ id: tab.id, label: t(tab.labelKey, { program: program(programOf(row)) }) }));
  const asked = new URLSearchParams(location.search).get('tab');
  const selected = other && asked === 'terminal' ? 'chat' : activeTab(location.search, tabs);
  const active = shown.find((tab) => tab.id === selected)!;
  const heading = (
    <>
      {/* work management on: the key (or handle) before the title (ADR-906 section 2; WM-06) */}
      <TaskKey row={row} className="whitespace-nowrap opacity-80" testId="task.key" />
      {title.status === 'verified' && title.text}
      {title.status === 'missing' && t('tasks.title.loading')}
      {title.status === 'unverifiable' && t('tasks.title.unverifiable', { code: title.code })}
    </>
  );
  if (active.id === 'terminal') {
    // "Claude Code" (KONZEPT E-43, E-46): the text protocol below one slim bar – back to the tasks, the title, the tabs
    // and "Full screen"; the details of the task are on the other tabs
    return (
      <ProtocolPage
        row={row}
        back={back}
        heading={heading}
        tabs={<Tabs tabs={tabs} label={t('task.tabs.label')} testId="task.tabs" tone="dark" activeId={selected} />}
      >
        <Unlocking org={row.org_id} wg={row.wg_id}>
          <active.Component orgId={row.org_id} taskId={row.task_id} />
        </Unlocking>
      </ProtocolPage>
    );
  }
  // the glance while the hub answers it: its parts stand in their places on the tabs (`glance/context.ts`)
  const now = glance.read.status === 'ready' ? glance.read.glance : null;
  // the design's page head (the prototype's `pages/task.js`): the title with one quiet sub-line below it, the state in
  // the design's words with its ring and the task menu for writers on its right - nothing else
  const head = (
    <header className="grid min-w-0 grid-cols-1 items-start gap-4 md:grid-cols-[minmax(0,1fr)_auto]">
      <div className="flex min-w-0 flex-col gap-2">
        <h1 className={`${PAGE_TITLE} text-gray-900`} data-testid="task.title">
          {heading}
        </h1>
        <TaskSubLine
          row={row}
          workgroup={directory.workgroups.get(row.wg_id) ?? t('names.workgroup.unknown')}
          glance={now === null ? null : now.pulls}
          renamed={renamed}
        />
      </div>
      <div className="flex min-w-0 flex-wrap items-start gap-4 md:justify-end">
        <span className="inline-flex min-h-11 items-center">
          <WorkStateMark task={row.task_id} />
        </span>
        {writer && <TaskMenu task={row} />}
      </div>
    </header>
  );
  return (
    <main
      // the design's page frame on every tab: the whole content column with the inset of every app page, the size
      // container of the two columns of the tab "Details" (`look.ts`)
      className={PAGE}
      data-testid="task.screen"
      data-glance={glance.read.status}
    >
      {head}
      {/* a decision the task waits for stands right below the head, before the tabs (`glance/TaskGlance.tsx`) */}
      {now !== null && (
        <GlanceWaiting
          row={row}
          glance={now}
          attention={record ?? now.attention}
          userId={userId}
          writer={writer}
          assign={state !== null && userId !== null && (state.isAdmin(userId) || (state.private && writer))}
          directory={directory}
        />
      )}
      {glance.read.status === 'ready' && <GlanceRefresh failed={glance.read.failed} again={glance.again} />}
      <ContextNotice sessionId={row.main_session_id} />
      <DeviceFailureNotice row={row} />
      <TaskMoveNote row={row} />
      <ModelSwitchLine row={row} />
      <UrgencyHoldLine row={row} />
      {/* the design's tab bar spans the whole content column, its line from edge to edge and its tabs 16 px from the
          column's edge (out of the page's inset), so the task's tabs fit at 1470 px */}
      <Tabs
        tabs={tabs}
        label={t('task.tabs.label')}
        testId="task.tabs"
        activeId={selected}
        className="-mx-4 px-4 md:-mx-6 lg:-mx-8"
      />
      {/* the fields and the agent of the task are the tab "Details" (its cards "About this task", "Activity", "Agent"
          and "Labels"): the other tabs show their own content only, as the design does */}
      <GlanceNow.Provider value={now}>
        {active.id === 'details' ? (
          // the tab holds the task's metadata (number, state, fields of the hub); it waits for the key itself where it
          // reads sealed content
          <>
            <Unlocking org={row.org_id} wg={row.wg_id} />
            <active.Component orgId={row.org_id} taskId={row.task_id} />
          </>
        ) : (
          <Unlocking org={row.org_id} wg={row.wg_id}>
            <active.Component orgId={row.org_id} taskId={row.task_id} />
          </Unlocking>
        )}
      </GlanceNow.Provider>
    </main>
  );
}

/**
 * The task page. Its task is the route's `task`, or `taskId` where a page of no organization shows a task (the hosted
 * orchestrator at `/orchestrator`, ADR-763); `back` is then where "Back" of "Claude Code" leads instead of the task's
 * workgroup, so that page never leads into the task's organization by itself.
 */
export function TaskScreen({ taskId, back }: { readonly taskId?: string; readonly back?: string } = {}) {
  const params = useParams() as { readonly task?: string };
  const task = taskId ?? params.task!;
  const { app } = useAppEnv();
  const { t } = useI18n();
  const row = useStore((state) => state.tasks.tasks[task] ?? null, app.store);
  const load = useStore((state) => state.chat.loads[task] ?? null, app.store);
  useEffect(() => {
    void loadChat(app.tasks, task);
  }, [app, task]);
  // one view per task: a link to another task starts with nothing of this one (drafts, editors, dialogs, links)
  // the parts of the page work in the task's org, whatever org the address names or the user selected (`task-org.ts`)
  if (row !== null)
    return (
      <TaskOrg.Provider value={row.org_id}>
        <TaskView key={row.task_id} row={row} back={back} />
      </TaskOrg.Provider>
    );
  if (load?.status === 'error') {
    return <LoadError code={load.code!} testId="task.error" retry={() => void loadChat(app.tasks, task)} />;
  }
  return (
    <p className="p-4" data-testid="task.loading">
      {t('task.loading')}
    </p>
  );
}
