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
// pinned to (`TaskCombination`, ADR-1027) with what is missing when it cannot run; a task of another agent program
// than Claude Code has no tab "Claude Code" and opens the chat where an address asks for the terminal.
// The task's GitHub identity is shown below it; writers change it (`TaskIdentity.tsx`, ADR-078). Below the title the
// name and handle of the task's main agent, with "Rename" for writers (`TaskAgent.tsx`, ADR-095).
// An analysis task carries the badge "Analysis" next to its state (ADR-097 section 6). Below identity and profile the
// task's working modes as chips with "Switch off" and the notice line of the newest choice (`TaskModes.tsx`, ADR-098).
// Below the header the ticket fields with "Edit", the status as a choice and, for a task without an agent, "Start
// agent" (`TaskFields.tsx`, E-41, ADR-107 section 7) – on every tab but "Details", which shows them itself (06-web.md
// section 5.2b).
// While the hub answers the task at a glance (`GET /v1/tasks/{task}/glance`, feature `task_glance`) the head is the
// glance instead (`glance/TaskGlance.tsx`): where the task belongs, title and starter, what it waits for with its next
// step, its state with the last step and its figures, and its pull requests with their stages; the parts of the head
// above (agent, analysis badge, placement, combination, identity, profile, modes, menu) stay in it. Without a glance
// (switch off, an older hub, the first read failed) the head is exactly as described above.
import { type ReactNode, useEffect, useMemo, useState } from 'react';
import { Link, useLocation, useParams } from 'react-router-dom';
import { closeTask, loadChat } from '../../../core/chat/actions';
import { formatDuration } from '../../../core/monitoring/units';
import { selectNewestTitle, selectRenamed } from '../../../core/operations/renamed';
import { runtimeRuns, runtimeSeconds } from '../../../core/sessions/runtime';
import type { TaskRow } from '../../../core/store/slices/tasks';
import { type TaskAction, taskAction } from '../../../core/tasks/details';
import { loadTask, sendErrorCode } from '../../../core/tasks/send';
import { useNow } from '../../countdown/useNow';
import { useLiveReload } from '../../hooks/useLiveReload';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { taskTabs } from '../../registries/task-tabs';
import { useAppEnv } from '../../shell/context';
import { RUNTIME_TICK_MS } from '../../task-tabs/sessions/SessionsTab';
import { FullScreen, useFillHeight } from '../../task-tabs/terminal/follow';
import { THEME } from '../../task-tabs/terminal/theme';
import { OwnLook } from '../../theme/ownLook';
import { LoadError } from '../errors/pages';
import { useDirectory, useOrgView, useTitle } from '../tasks/hooks';
import { TaskKey } from '../../work/TaskName';
import { AgentStateLine } from '../home/AgentStateLine';
import { ContextNotice } from './ContextNotice';
import { DeviceFailureNotice } from './DeviceFailureNotice';
import { ModelSwitchLine } from './ModelSwitchLine';
import { TaskMoveNote } from './TaskMoveNote';
import { UrgencyHoldLine } from './UrgencyHoldLine';
import { TaskAgent } from './TaskAgent';
import { GlanceListed, GlanceShown, glancePullKey } from './glance/context';
import { SHOWN } from './glance/GlancePulls';
import { TaskGlance } from './glance/TaskGlance';
import { useGlance } from './glance/useGlance';
import { TaskFields } from './TaskFields';
import { activeTab, Tabs } from './Tabs';
import { TaskIdentity } from './TaskIdentity';
import { TaskModes } from './TaskModes';
import { TaskProfile } from './TaskProfile';
import { AnalysisBadge } from '../../analysis/AnalysisBadge';
import { Unlocking } from '../../unlock/Unlocking';
import { sessionVm } from '../../../core/tasks/placement';
import { useDeviceNames } from '../devices/labels';
import { placementText } from '../../task-tabs/sessions/SessionsTab';
import { TaskCombination } from '../../combination/TaskCombination';
import { otherProgram } from '../../../core/tasks/combination';
import { TaskOrg } from '../../task-org';
import '../../../core/i18n/lazy/operations';
import '../../../core/i18n/lazy/tasks';
import { BUTTON, PAGE } from './look';
import { PAGE_TITLE } from '../../calm/Page';
import { RowMenu } from '../../calm/RowMenu';
import { TaskSubLine, WorkStateMark } from './TaskHeadLine';

/** Where the task's main session runs (nothing before it has a device). */
function TaskPlacement({ row }: { readonly row: TaskRow }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const name = useDeviceNames([row.org_id]);
  const session = useStore(
    (state) => (row.main_session_id === null ? null : (state.tasks.sessions[row.main_session_id]?.row ?? null)),
    app.store,
  );
  if (session?.device_id == null) return null;
  const vm = sessionVm(session);
  return (
    <span
      className="text-sm text-gray-600"
      data-testid="task.placement"
      data-device={session.device_id}
      data-vm={vm ?? ''}
    >
      {t('task.sessions.device', { device: placementText(name(session.device_id), vm) })}
    </span>
  );
}

const TABS = taskTabs();

function TaskMenu({ task }: { readonly task: TaskRow }) {
  const { app } = useAppEnv();
  const { t, error } = useI18n();
  const [confirm, setConfirm] = useState(false);
  const [code, setCode] = useState<string | null>(null);
  if (!taskAction(task, 'close')) return null;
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
              id: 'close',
              label: t('task.close'),
              danger: true,
              onSelect: () => setConfirm(true),
              testId: 'task.close',
            },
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
  // the writer right from the verified log (zero trust) and the actions the hub allows by the task's state
  const writer = state !== null && userId !== null && state.canWriteWg(userId, row.wg_id);
  const may = (action: TaskAction) => writer && taskAction(row, action);
  // the task's attention record for its one state in the head (absent: the main session and the row decide)
  const record = useStore((store) => store.attention.rows[row.task_id] ?? null, app.store);
  // the task at a glance, read again on the task's frames (`glance/useGlance.ts`); without it the head is as before
  const glance = useGlance(row, record);
  // the pull requests the head lists while it is the glance: its first `SHOWN` cards, in the hub's order (null: none,
  // every row of the tab keeps its words; a pull request beyond them keeps its words on the tab as well)
  const glancePulls = glance.read.status === 'ready' ? glance.read.glance.pulls : null;
  const listed = useMemo(
    () =>
      glancePulls === null
        ? null
        : new Set(glancePulls.slice(0, SHOWN).map((pull) => glancePullKey(pull.repo, pull.number))),
    [glancePulls],
  );
  const now = useNow(false);
  // a task of another agent program than Claude Code has no Claude Code terminal: its sessions are followed in the
  // shared chat (ADR-1027), also when an address asks for the terminal
  const other = otherProgram(row);
  const shown = other ? TABS.filter((tab) => tab.id !== 'terminal') : TABS;
  const tabs = shown.map((tab) => ({ id: tab.id, label: t(tab.labelKey) }));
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
  const renamedLine = renamed && (
    <span className="text-xs text-gray-600" data-testid="task.renamed">
      {t('operations.renamed')}
    </span>
  );
  const agentLine = <TaskAgent row={row} writer={may('rename_agent')} />;
  // where the task runs, what it is pinned to, its GitHub identity, profile and modes: the same parts in both heads
  const rest = (
    <>
      <TaskPlacement row={row} />
      <TaskCombination row={row} />
      <div className="flex flex-wrap items-start gap-x-4">
        <TaskIdentity row={row} writer={may('set_identity')} orgName={directory.orgName} />
        <TaskProfile row={row} writer={writer} />
      </div>
      <TaskModes row={row} writer={may('set_modes')} directory={directory} />
    </>
  );
  // on the right of the title: the state in the design's words with its ring, and the task menu for writers
  const menu = (
    <div className="flex min-w-0 flex-wrap items-start gap-4 md:justify-end">
      <span className="inline-flex min-h-11 items-center">
        <WorkStateMark task={row.task_id} />
      </span>
      {writer && <TaskMenu task={row} />}
    </div>
  );
  const head =
    glance.read.status === 'ready' ? (
      // the task at a glance (`glance/TaskGlance.tsx`): it replaces the head below while the hub answers it
      <TaskGlance
        row={row}
        glance={glance.read.glance}
        attention={record ?? glance.read.glance.attention}
        failed={glance.read.failed}
        again={glance.again}
        userId={userId}
        writer={writer}
        assign={state !== null && userId !== null && (state.isAdmin(userId) || (state.private && writer))}
        directory={directory}
        heading={heading}
        under={
          <>
            {renamedLine}
            {agentLine}
            <AnalysisBadge row={row} testId="task.analysis" />
          </>
        }
        menu={menu}
        rest={<div className="flex min-w-0 flex-col gap-2">{rest}</div>}
      />
    ) : (
      // the design's page head: the title with the task menu on its right, the lines of the task below it
      <header className="grid min-w-0 grid-cols-1 items-start gap-4 md:grid-cols-[minmax(0,1fr)_auto]">
        <div className="flex min-w-0 flex-col gap-2">
          <h1 className={`${PAGE_TITLE} text-gray-900`} data-testid="task.title">
            {heading}
          </h1>
          <TaskSubLine
            row={row}
            workgroup={directory.workgroups.get(row.wg_id) ?? t('names.workgroup.unknown')}
            glance={null}
          />
          {renamedLine}
          {agentLine}
          <span className="flex flex-wrap items-center gap-2">
            {/* the one state of the task in the words of the start page (06-web.md section 4.0) */}
            <span className="text-sm text-gray-600" data-testid="task.state" data-state={row.state}>
              <AgentStateLine attention={record} now={now} testId="task.agent" />
            </span>
            <AnalysisBadge row={row} testId="task.analysis" />
          </span>
          <TaskRuntime row={row} />
          {rest}
        </div>
        {menu}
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
      {/* the tab "Details" holds the fields panel itself: the page never shows it twice */}
      {active.id !== 'details' && <TaskFields row={row} writer={writer} directory={directory} />}
      <ContextNotice sessionId={row.main_session_id} />
      <DeviceFailureNotice row={row} />
      <TaskMoveNote row={row} />
      <ModelSwitchLine row={row} />
      <UrgencyHoldLine row={row} />
      <Tabs tabs={tabs} label={t('task.tabs.label')} testId="task.tabs" activeId={selected} />
      {active.id === 'details' ? (
        // the tab holds the task's metadata (number, state, fields of the hub): the line stands above it, as above a
        // task list; the tab waits for the key itself where it reads sealed content (its pull requests)
        <>
          <Unlocking org={row.org_id} wg={row.wg_id} />
          {/* with the glance in the head the tab leaves out what the head shows (`glance/context.ts`) */}
          <GlanceShown.Provider value={glance.read.status === 'ready'}>
            <active.Component orgId={row.org_id} taskId={row.task_id} />
          </GlanceShown.Provider>
        </>
      ) : (
        <Unlocking org={row.org_id} wg={row.wg_id}>
          {/* with the glance in the head the tab "Pull requests" leaves its state words to it (`glance/context.ts`) */}
          <GlanceListed.Provider value={listed}>
            <active.Component orgId={row.org_id} taskId={row.task_id} />
          </GlanceListed.Provider>
        </Unlocking>
      )}
    </main>
  );
}

/** The runtime of the task the hub serves (KOR-40; from its creation to its close); its clock runs while it is open. */
export function TaskRuntime({ row }: { readonly row: TaskRow }) {
  const { t } = useI18n();
  const now = useNow(runtimeRuns(row), RUNTIME_TICK_MS);
  const seconds = runtimeSeconds(row, now);
  if (seconds === null) return null;
  return (
    <span className="text-xs text-gray-600" data-testid="task.runtime">
      {t('task.runtime', { duration: formatDuration(seconds) })}
    </span>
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
