// The shared parts of the sprint pages (ADR-906 sections 4 and 10; work package WM-21): the names of a board's sprints
// (their sealed `sprint.profile`, read again at every visit; a sprint without a name this browser can open is named by
// its number, invariant 16), a figure in the board's unit, and a sprint's health, whose one place is the board
// (`BoardScreen.tsx`). The backlog (`BacklogScreen.tsx`), the full list of a part of it (`BacklogPartScreen.tsx`), the
// board's choice of a sprint and the sprint of a task (`task/work/SprintField.tsx`) use them.
import { useCallback, useEffect, useId, useMemo, useState } from 'react';
import { formatNumber, type Locale } from '../../../core/i18n';
import { ORG, USER } from '../../../core/log/state';
import { sendErrorCode } from '../../../core/tasks/send';
import type { Unit } from '../../../core/work/board';
import {
  loadOpenSprints,
  readSprintNames,
  type Sprint,
  type SprintHealth,
  sprintProfile,
} from '../../../core/work/sprints';
import { formatDuration } from '../../../core/work/worklogs';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { PickerSelect } from '../../lists/PickerSelect';
import { useAppEnv } from '../../shell/context';
import { useOrgView } from '../tasks/hooks';
import '../../../core/i18n/lazy/backlog';
import '../../../core/i18n/lazy/tickets';

type Translate = (key: string, values?: Record<string, string>) => string;

/** The names of the sprints of `org` (module comment): read to the start at every visit; `settled` once that read has
 *  ended (also in a failure: the sprints are then named by their numbers). */
export function useSprintNames(org: string): {
  readonly name: (sprint: Pick<Sprint, 'id' | 'number'>) => string;
  /** The sealed name alone (null: none this browser can open). */
  readonly named: (sprint: string) => string | null;
  readonly goal: (sprint: Pick<Sprint, 'id'>) => string | null;
  readonly settled: boolean;
} {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const [settled, setSettled] = useState<string | null>(null);
  useEffect(() => {
    let live = true;
    const done = () => {
      if (live) setSettled(org);
    };
    readSprintNames(app.tasks, org).then(done, done);
    return () => {
      live = false;
    };
  }, [app, org]);
  const scope = useStore((state) => state.events[org], app.store);
  return useMemo(() => {
    const profile = (id: string) => sprintProfile(scope, id);
    return {
      name: (sprint) => {
        const found = profile(sprint.id);
        return found.kind === 'named' ? found.name : t('backlog.sprint.numbered', { number: String(sprint.number) });
      },
      named: (sprint) => {
        const found = profile(sprint);
        return found.kind === 'named' ? found.name : null;
      },
      goal: (sprint) => {
        const found = profile(sprint.id);
        return found.kind === 'named' ? found.goal : null;
      },
      settled: settled === org,
    };
  }, [scope, t, settled, org]);
}

/** The open sprints of a stored Scrum board (`loadOpenSprints`: the active one, then the planned ones by number), read
 *  at every visit and on `reload`; nothing is read for another board (`board` null). */
export function useOpenSprints(
  org: string,
  board: string | null,
): {
  readonly sprints: readonly Sprint[] | null;
  readonly error: string | null;
  readonly reload: () => void;
} {
  const { app } = useAppEnv();
  const [attempt, setAttempt] = useState(0);
  const [read, setRead] = useState<{
    readonly of: string;
    readonly sprints: readonly Sprint[] | null;
    readonly error: string | null;
  }>({ of: '', sprints: null, error: null });
  const of = `${board ?? ''} ${attempt}`;
  useEffect(() => {
    if (board === null) return;
    let live = true;
    loadOpenSprints(app.tasks, org, board).then(
      (sprints) => live && setRead({ of, sprints, error: null }),
      (failure: unknown) => live && setRead((was) => ({ of, sprints: was.sprints, error: sendErrorCode(failure) })),
    );
    return () => {
      live = false;
    };
  }, [app, org, board, of]);
  const reload = useCallback(() => setAttempt((was) => was + 1), []);
  if (board === null) return { sprints: null, error: null, reload };
  return { sprints: read.sprints, error: read.of === of ? read.error : null, reload };
}

/** Whether the signed-in person plans in `org`, exactly as the hub checks it (`_member` of `agent_hub.workplan.store`:
 *  `org:member`, an active person of the organization, admin or member; its `write` only makes a refusal `403`). A
 *  task's own move still needs the write of its workgroup (`Item` of `BacklogScreen.tsx`, as on the board). */
export function usePlanner(org: string): boolean {
  const { state, userId } = useOrgView(org);
  return state !== null && userId !== null && state.canRead(userId, ORG, org) && state.member(userId)?.kind === USER;
}

/** A figure of the hub in the board's unit: story points, time, or tasks (singular and plural). */
export function unitFigure(t: Translate, locale: Locale, unit: Unit, value: number): string {
  if (unit === 'time') return formatDuration(value);
  if (unit === 'points') {
    return value === 1
      ? t('backlog.unit.points.one')
      : t('backlog.unit.points', { count: formatNumber(value, locale) });
  }
  return value === 1 ? t('backlog.unit.tasks.one') : t('backlog.unit.tasks', { count: formatNumber(value, locale) });
}

/** The number of tasks of a part, singular or plural. */
export function taskCount(t: Translate, locale: Locale, count: number): string {
  return unitFigure(t, locale, 'tasks', count);
}

/** A sprint's health on the board (its one place, ADR-906 section 4): its days and the hub's figures by category, in
 *  tasks and - for a board that counts points or time - in its unit. */
export function SprintHealthPanel({
  health,
  name,
  goal,
  testId = 'board.sprint.health',
}: {
  readonly health: SprintHealth;
  readonly name: string;
  readonly goal: string | null;
  readonly testId?: string;
}) {
  const { t, locale } = useI18n();
  const number = (value: number) => formatNumber(value, locale);
  const items: [string, string, string][] = (['todo', 'inProgress', 'completed'] as const).map((category) => [
    category,
    t(`tickets.status.${category}`),
    health.unit === 'tasks'
      ? number(health.tasks[category])
      : t('backlog.figures', {
          tasks: taskCount(t, locale, health.tasks[category]),
          estimate: unitFigure(t, locale, health.unit, health.estimate[category]),
        }),
  ]);
  return (
    <section
      className="flex min-w-0 flex-col gap-2 rounded border border-theme-border bg-theme-surface px-4 py-3"
      aria-label={t('backlog.health.label', { sprint: name })}
      data-testid={testId}
      data-sprint={health.sprint}
      data-state={health.state}
    >
      <p className="flex min-w-0 flex-wrap items-baseline gap-x-3 gap-y-1 text-sm text-theme-text">
        <span className="font-semibold [overflow-wrap:anywhere]" data-testid={`${testId}.name`}>
          {name}
        </span>
        <span className="text-theme-text-muted" data-testid={`${testId}.state`}>
          {t(`backlog.state.${health.state}`)}
        </span>
        <span className="text-theme-text-muted" data-testid={`${testId}.days`}>
          {health.days === null
            ? t('backlog.health.no-days')
            : t('backlog.health.days', {
                elapsed: number(health.days.elapsed),
                total: number(health.days.total),
                remaining: number(health.days.remaining),
              })}
        </span>
      </p>
      {goal !== null && (
        <p className="text-sm text-theme-text-muted [overflow-wrap:anywhere]" data-testid={`${testId}.goal`}>
          {t('backlog.health.goal', { goal })}
        </p>
      )}
      <dl className="grid min-w-0 grid-cols-1 gap-2 sm:grid-cols-3" data-testid={`${testId}.split`}>
        {items.map(([id, label, value]) => (
          <div key={id} className="flex min-w-0 flex-col" data-testid={`${testId}.${id}`}>
            <dt className="text-xs text-theme-text-muted">{label}</dt>
            <dd className="text-sm font-semibold tabular-nums text-theme-text">{value}</dd>
          </div>
        ))}
      </dl>
    </section>
  );
}

/** The board's choice of a sprint (`?sprint=`; none: the hub shows the active sprint): "Active sprint" once, the
 *  board's planned sprints by name, and the sprint of the address where it is another one (a closed sprint a link
 *  names); an address that names the active sprint shows "Active sprint" chosen. */
export function SprintChoice({
  sprints,
  chosen,
  name,
  onChange,
}: {
  readonly sprints: readonly Sprint[];
  readonly chosen: string | null;
  readonly name: (sprint: Pick<Sprint, 'id' | 'number'>) => string;
  readonly onChange: (sprint: string | null) => void;
}) {
  const { t } = useI18n();
  const id = useId();
  const active = sprints.find((sprint) => sprint.state === 'active')?.id ?? null;
  const planned = sprints.filter((sprint) => sprint.state !== 'active');
  const value = chosen === active ? '' : (chosen ?? '');
  const known = value === '' || planned.some((sprint) => sprint.id === value);
  return (
    <div className="flex min-w-0 flex-col gap-1">
      <label htmlFor={id} className="text-xs font-medium text-theme-text-muted">
        {t('backlog.choice')}
      </label>
      <PickerSelect
        id={id}
        className="min-h-11 min-w-0 max-w-full rounded border border-theme-border bg-theme-surface px-2 text-sm text-theme-text focus-visible:outline focus-visible:outline-2 focus-visible:outline-theme-focus md:min-h-9"
        options={[
          { value: '', label: t('backlog.choice.active') },
          ...planned.map((sprint) => ({
            value: sprint.id,
            label: `${name(sprint)} (${t(`backlog.state.${sprint.state}`)})`,
          })),
          ...(known ? [] : [{ value, label: t('backlog.choice.other') }]),
        ]}
        value={value}
        onChange={(sprint) => onChange(sprint === '' ? null : sprint)}
        testId="board.sprint.choice"
        overlay
      />
    </div>
  );
}

/** The address of the backlog of a topic (with the board of `?board=` where one is named). */
export function backlogPath(org: string, topic: string, board: string | null = null): string {
  const base = `/o/${encodeURIComponent(org)}/topics/${encodeURIComponent(topic)}/backlog`;
  return board === null ? base : `${base}?board=${encodeURIComponent(board)}`;
}
