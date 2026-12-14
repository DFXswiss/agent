// U-WEB-work-cold-names (ADR-906 section 2, "Keys everywhere"; WM-06): a place that names a task through the store
// (`keyedTitle` of `core/work/label.ts`) pulls the sealed names itself (`useWorkNamesOf`) - on a cold start, without a
// page with a part having pulled them first - and its text follows a switch or a log that arrives late. No test here
// puts the names into the store before the place asks: the hub's answer to the pull stands for the opened names.
import { readdirSync, readFileSync, statSync } from 'node:fs';
import { join, relative } from 'node:path';
import { act, render, screen, waitFor } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { createI18n } from '../../../src/core/i18n';
import { notificationNames } from '../../../src/core/notifications/text';
import { putEvents } from '../../../src/core/store/slices/events';
import { putTasks, type TaskRow } from '../../../src/core/store/slices/tasks';
import { I18nProvider } from '../../../src/ui/i18n';
import { namesSelector, useNames } from '../../../src/ui/screens/notifications/text';
import { useStore } from '../../../src/ui/hooks/useStore';
import { AppEnvProvider } from '../../../src/ui/shell/context';
import { useWorkNamesOf } from '../../../src/ui/work/hooks';
import { notification } from '../../core/notifications/rows';
import { taskRow } from '../../core/tasks/world';
import { names, putSealed, setSwitch, TOPIC } from '../../core/work/fixtures';
import { workWorld, type WorkWorld } from './world';

const TASK = '0190f000-0000-7000-8000-00000000b001';
const OTHER_ORG = '0190f000-0000-7000-8000-00000000b0ff';

/** The hub answers the pull of the names: the opened names are in the store afterwards. */
function servesNames(t: WorkWorld) {
  t.client.on(`GET /v1/scopes/${t.org}/events`, (_body, target) => {
    if (decodeURIComponent(target).includes('topic.key')) putSealed(t.store, t.org, names(t.org));
    return { events: [], next_before: null, head: 0 };
  });
}
const namePulls = (t: WorkWorld) =>
  t.client.of(`GET /v1/scopes/${t.org}/events`).filter((call) => decodeURIComponent(call.target).includes('topic.key'));

function frame(t: WorkWorld, node: React.ReactNode) {
  return (
    <I18nProvider value={createI18n('en')}>
      <AppEnvProvider value={{ app: t.app, credentials: {} as never, origin: 'https://agent.test' }}>
        {node}
      </AppEnvProvider>
    </I18nProvider>
  );
}

function Pulls({ orgs }: { readonly orgs: readonly string[] }) {
  useWorkNamesOf(orgs);
  return null;
}

describe('useWorkNamesOf', () => {
  it('pulls the names of each readable organization once, only while the switch is on, and again when it arrives', async () => {
    const t = await workWorld(false);
    servesNames(t);
    const view = render(frame(t, <Pulls orgs={[t.org, t.org, '', OTHER_ORG]} />));
    await act(async () => undefined);
    // off: nothing is read
    expect(namePulls(t)).toHaveLength(0);
    // the switch arrives late: the names are pulled now - for the reader's org only (no log of the other org)
    act(() => setSwitch(t.store, true));
    await waitFor(() => expect(namePulls(t)).toHaveLength(1));
    expect(t.client.of(`GET /v1/scopes/${OTHER_ORG}/events`)).toHaveLength(0);
    // once per sign-in, also when the place renders again
    view.rerender(frame(t, <Pulls orgs={[t.org]} />));
    await act(async () => undefined);
    expect(namePulls(t)).toHaveLength(1);
  });

  it('leaves the titles as they are when the pull of the names fails', async () => {
    const t = await workWorld();
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => {
      throw new Error('network');
    });
    render(frame(t, <Pulls orgs={[t.org]} />));
    await waitFor(() => expect(namePulls(t)).toHaveLength(1));
    await act(async () => undefined);
    expect(t.store.getState().events[t.org]).toBeUndefined();
  });

  it('pulls nothing for no organization and outside the app', async () => {
    const t = await workWorld();
    servesNames(t);
    render(frame(t, <Pulls orgs={[]} />));
    render(<Pulls orgs={[t.org]} />);
    await act(async () => undefined);
    expect(namePulls(t)).toHaveLength(0);
  });
});

describe('a notification names its task by its key on a cold start', () => {
  it('pulls the names itself and follows a late switch', async () => {
    const t = await workWorld(false);
    servesNames(t);
    t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_before: null, head: 0 }));
    putTasks(t.store, [taskRow(t, { task_id: TASK, number: 9, key: { topic_id: TOPIC, number: 12 } }) as TaskRow]);
    putEvents(t.store, t.wg, [
      {
        org: t.org,
        scopeId: t.wg,
        scopeSeq: 1,
        receivedAt: null,
        event: {},
        status: 'verified',
        code: null,
        header: { kind: 'task.meta', id: 'title-1', task: TASK, author: t.me.id },
        body: { title: 'Fix the login' },
      },
    ]);
    const rows = [notification('n1', { org_id: t.org, wg_id: t.wg, task_id: TASK })];
    function Probe() {
      useNames(rows);
      const all = useStore(namesSelector(rows), t.app.store);
      return <output data-testid="task">{all.get('n1')?.task ?? ''}</output>;
    }
    render(frame(t, <Probe />));
    await waitFor(() => expect(screen.getByTestId('task')).toHaveTextContent(/^Fix the login$/));
    expect(namePulls(t)).toHaveLength(0);
    // the switch arrives late: the names are pulled and the text follows (the cache keys the switch and the logs)
    act(() => setSwitch(t.store, true));
    await waitFor(() => expect(screen.getByTestId('task')).toHaveTextContent(/^SEC-12 Fix the login$/));
    expect(namePulls(t)).toHaveLength(1);
    // the reader's log goes and comes back (verified late): the text follows, by the handle meanwhile
    const orgs = t.store.getState().orgs;
    const { [t.org]: _gone, ...rest } = orgs.byId;
    act(() => t.store.update('orgs', () => ({ ...orgs, byId: rest })));
    expect(screen.getByTestId('task')).toHaveTextContent(/^#9 Fix the login$/);
    act(() => t.store.update('orgs', () => orgs));
    expect(screen.getByTestId('task')).toHaveTextContent(/^SEC-12 Fix the login$/);
    // the page keeps one selector per list of rows: that selector itself follows the logs, not only a new one
    const select = namesSelector(rows);
    expect(select(t.store.getState()).get('n1')?.task).toBe('SEC-12 Fix the login');
    act(() => t.store.update('orgs', () => ({ ...orgs, byId: rest })));
    expect(select(t.store.getState()).get('n1')?.task).toBe('#9 Fix the login');
    act(() => t.store.update('orgs', () => orgs));
    expect(select(t.store.getState()).get('n1')?.task).toBe('SEC-12 Fix the login');
    // the switch alone goes off (the names stay in the store): the text is the title as before, also in a toast
    act(() => setSwitch(t.store, false));
    expect(screen.getByTestId('task')).toHaveTextContent(/^Fix the login$/);
    expect(notificationNames(t.store.getState(), rows[0]!).task).toBe('Fix the login');
  });
});

/** The source files below `dir`. */
function sources(dir: string): string[] {
  return readdirSync(dir).flatMap((name) => {
    const path = join(dir, name);
    return statSync(path).isDirectory() ? sources(path) : /\.tsx?$/.test(name) ? [path] : [];
  });
}

describe('every place that names a task through the store pulls the names and the rows', () => {
  it('asks for them where it reads `keyedTitle` or `taskWords` (`useWorkTasksOf`), or renders a part that does', () => {
    const root = join(__dirname, '../../../src');
    // the place of a selector: the screen module that subscribes to it
    const screenOf: Readonly<Record<string, string>> = {
      'core/notifications/text.ts': 'ui/screens/notifications/text.tsx',
      'ui/screens/audit/select.ts': 'ui/screens/audit/AuditView.tsx',
      // the moved row's name in an announcement; the rows render `TaskKey`, which pulls the names
      'ui/screens/tasks/TaskTable.tsx': 'ui/screens/tasks/TaskItem.tsx',
    };
    const users = sources(root)
      .map((path) => relative(root, path))
      .filter((path) => !path.startsWith('core/work/') && !path.startsWith('ui/work/'))
      .filter((path) => /\b(keyedTitle|taskWords)\b/.test(readFileSync(join(root, path), 'utf8')));
    expect(users.length).toBeGreaterThan(0);
    for (const path of users) {
      const screenFile = screenOf[path] ?? path;
      const text = readFileSync(join(root, screenFile), 'utf8');
      expect(/useWorkTasksOf\(|<TaskKey\b|useWorkNames\(/.test(text), `${path} (${screenFile})`).toBe(true);
    }
  });
});
