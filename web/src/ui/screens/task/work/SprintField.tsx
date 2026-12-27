// The sprint and the story points of a task in the detail column of the task page (ADR-906 sections 4 and 10, "The task
// page ... sprint and points"; work package WM-21), the section `sprint` of `DETAIL_SECTIONS`.
//
// - **What it shows.** The task's sprint by its name (its sealed `sprint.profile`, else its number, read once from the
//   hub: `GET /v1/orgs/{org}/sprints/{sprint}`), or "Backlog" for none, and its story points or "none" - the values the
//   row holds; the client computes no figure of its own.
// - **A change** (a writer): "Change" opens a small form: the sprint - the open sprints of the Scrum boards of the
//   task's topic, read when the form opens (`GET …/topics/{topic}/boards`, then `loadOpenSprints` per Scrum board), and
//   "Backlog" - and the points (a whole number from 0 to 999, empty for none); where it offers no sprint it says why (no
//   topic, no Scrum board, or no planned or active sprint on its Scrum boards). An epic takes no sprint, so its form has
//   the points alone. "Save" sends what changed in one write of the task's fields (`sprint_id`, `points`), which the hub
//   judges - a full sprint, a sub-task that follows its parent, a sprint that no longer takes tasks (completed or
//   archived meanwhile; the form reads the open sprints anew when it opens again) - and answers with the row; the form
//   says points it would refuse before it sends anything, the write waits with the pending mark, the refusal is said in
//   words with "Dismiss", and the focus goes back to "Change" (`useFieldWrite`). "Cancel" and Escape close the form.
import { type KeyboardEvent, useEffect, useId, useRef, useState } from 'react';
import { sendErrorCode } from '../../../../core/tasks/send';
import { loadBoards, scrumBoard } from '../../../../core/work/board';
import { ownTypeId, typeLabel } from '../../../../core/work/naming';
import {
  followsParent,
  loadOpenSprints,
  loadSprint,
  pointsOf,
  type Sprint,
  sprintOfRow,
  typedPoints,
} from '../../../../core/work/sprints';
import { LiveRegion } from '../../../a11y/LiveRegion';
import { Info, InfoField } from '../../../calm/Info';
import { useI18n } from '../../../i18n';
import { PickerSelect } from '../../../lists/PickerSelect';
import { useAppEnv } from '../../../shell/context';
import { PendingMark, RefusalBox } from '../../../work/DragDrop';
import { useOwnType } from '../../../work/hooks';
import { unitFigure, useSprintNames } from '../../backlog/parts';
import type { DetailSectionProps } from './DetailColumn';
import { DetailItem, refusedText, useTaskWords } from './parts';
import { BUTTON, FIELD } from './TimeField';
import { useFieldWrite } from './useFieldWrite';
import '../../../../core/i18n/lazy/backlog';
import '../../../../core/i18n/lazy/work';

/** The sprint the row names, read once for its number (the name of a sprint without a sealed one). */
function useRowSprint(org: string, sprint: string | null): Sprint | null {
  const { app } = useAppEnv();
  const [found, setFound] = useState<Sprint | null>(null);
  useEffect(() => {
    if (sprint === null) return;
    let live = true;
    loadSprint(app.tasks, org, sprint).then(
      (item) => live && setFound(item),
      // without it the sprint is named "Sprint"
      () => undefined,
    );
    return () => {
      live = false;
    };
  }, [app, org, sprint]);
  return found !== null && found.id === sprint ? found : null;
}

/** The open sprints of the Scrum boards of a topic, read while `asked` (the form is open); "Create" offers the same
 *  (`tasks/CaptureWork.tsx`). */
export type Choices =
  | { readonly status: 'loading' }
  /** `scrum`: the Scrum boards of the topic, so the form says why it offers no sprint (none, or none open on them). */
  | { readonly status: 'ready'; readonly sprints: readonly Sprint[]; readonly scrum: number }
  | { readonly status: 'error'; readonly code: string };

export function useSprintChoices(org: string, topic: string | null, asked: boolean): Choices {
  const { app } = useAppEnv();
  // the answer of the read of one organization and topic: another one is still loading
  const [read, setRead] = useState<{ readonly key: string; readonly choices: Choices } | null>(null);
  const key = `${org} ${topic ?? ''}`;
  useEffect(() => {
    if (!asked || topic === null) return;
    let live = true;
    loadBoards(app.tasks, org, topic)
      .then(async (found) => {
        const boards = found.boards.filter(scrumBoard);
        const lists = await Promise.all(boards.map((board) => loadOpenSprints(app.tasks, org, board.id)));
        if (live) setRead({ key, choices: { status: 'ready', sprints: lists.flat(), scrum: boards.length } });
      })
      .catch((failure: unknown) => {
        if (live) setRead({ key, choices: { status: 'error', code: sendErrorCode(failure) } });
      });
    return () => {
      live = false;
    };
  }, [app, org, topic, asked, key]);
  if (topic === null) return NO_CHOICES;
  return read !== null && read.key === key ? read.choices : LOADING;
}

const NO_CHOICES: Choices = { status: 'ready', sprints: [], scrum: 0 };
const LOADING: Choices = { status: 'loading' };

/** Why the form offers no sprint: the task has no topic, its topic has no Scrum board, or its Scrum boards have no
 *  planned or active sprint. */
const noSprintKey = (topic: string | null, scrum: number): string =>
  topic === null
    ? 'backlog.field.no-topic'
    : scrum === 0
      ? 'backlog.field.no-board'
      : scrum === 1
        ? 'backlog.field.no-sprint'
        : 'backlog.field.no-sprint.many';

export function SprintSection({ row, writer }: DetailSectionProps) {
  const { t, locale, error } = useI18n();
  const id = useId();
  const task = useTaskWords(row);
  const own = useOwnType(row.org_id, ownTypeId(row));
  const epic = typeLabel(row, own, null).level === 'epic';
  const sprint = sprintOfRow(row);
  const points = pointsOf(row);
  const names = useSprintNames(row.org_id);
  const stored = useRowSprint(row.org_id, sprint);
  const { pending, refused, said, write, dismiss } = useFieldWrite(row);
  const button = useRef<HTMLButtonElement>(null);
  const [editing, setEditing] = useState<{ readonly sprint: string; readonly points: string } | null>(null);
  const choices = useSprintChoices(row.org_id, row.topic_id ?? null, editing !== null && !epic);
  const typed = editing === null ? null : typedPoints(editing.points);
  const invalid = editing !== null && typed === undefined;
  const sprintName = (value: string | null, known: Sprint | null): string => {
    if (value === null) return t('backlog.part.backlog');
    if (known !== null) return names.name(known);
    // a sprint without a sealed name whose number is not read (yet): "Sprint"
    return names.named(value) ?? t('backlog.sprint.unknown');
  };
  const close = () => {
    setEditing(null);
    // the form went: the button it came from takes the focus
    requestAnimationFrame(() => button.current?.focus());
  };
  const save = () => {
    if (editing === null || invalid || pending) return;
    const nextSprint = editing.sprint === '' ? null : editing.sprint;
    const nextPoints = typed ?? null;
    const fields = {
      ...(!epic && nextSprint !== sprint && { sprint_id: nextSprint }),
      ...(nextPoints !== points && { points: nextPoints }),
    };
    close();
    if (Object.keys(fields).length === 0) return;
    const known = choices.status === 'ready' ? (choices.sprints.find((item) => item.id === nextSprint) ?? null) : null;
    const pointsWords = t('backlog.field.points-value', {
      points: nextPoints === null ? t('backlog.field.points.none') : unitFigure(t, locale, 'points', nextPoints),
    });
    const words = epic
      ? pointsWords
      : t('backlog.field.words', { sprint: sprintName(nextSprint, known), points: pointsWords });
    // the points are checked before the write, so a refused write of a sprint is about the sprint: the hub answers alike
    // for a sub-task that follows its parent and for a sprint that no longer takes tasks, and the task tells them apart
    const refusedSprint =
      'sprint_id' in fields
        ? followsParent(row, own)
          ? 'backlog.field.refused.parent'
          : 'backlog.field.refused.closed'
        : 'backlog.field.refused.invalid';
    void write(
      fields,
      {
        pending: t('backlog.field.pending', { task, value: words }),
        accepted: t('backlog.field.accepted', { task, value: words }),
        refused: (found) =>
          refusedText(t, found, task, words, 'field', {
            quota: 'backlog.field.refused.capacity',
            invalid: refusedSprint,
          }),
      },
      () => button.current,
    );
  };
  const onKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    if (event.key === 'Escape') {
      event.preventDefault();
      close();
    }
  };
  const options = choices.status === 'ready' ? choices.sprints : [];
  // the task's own sprint stays a choice while it is not among the open ones (a closed sprint of a completed task)
  const keepOwn = sprint !== null && !options.some((item) => item.id === sprint);
  return (
    <DetailItem label={t('backlog.field.label')} testId="task.sprint">
      <div className="flex min-w-0 flex-col gap-2">
        <span className="flex min-w-0 flex-col gap-1">
          {!epic && (
            <span className="[overflow-wrap:anywhere]" data-testid="task.sprint.value" data-sprint={sprint ?? ''}>
              {t('backlog.field.sprint-value', { sprint: sprintName(sprint, stored) })}
            </span>
          )}
          <span data-testid="task.sprint.points">
            {t('backlog.field.points-value', {
              points: points === null ? t('backlog.field.points.none') : unitFigure(t, locale, 'points', points),
            })}
          </span>
        </span>
        {writer && editing === null && (
          <span>
            <button
              ref={button}
              type="button"
              className={`${BUTTON} aria-disabled:opacity-50`}
              aria-expanded={false}
              aria-disabled={pending || undefined}
              onClick={() => {
                if (!pending) setEditing({ sprint: sprint ?? '', points: points === null ? '' : String(points) });
              }}
              data-testid="task.sprint.change"
            >
              {t('backlog.field.change')}
            </button>
          </span>
        )}
        {editing !== null && (
          <div
            role="group"
            aria-labelledby={`${id}-legend`}
            className="flex w-full min-w-0 flex-col gap-2 rounded border border-theme-border p-2"
            onKeyDown={onKeyDown}
            data-testid="task.sprint.form"
          >
            <span id={`${id}-legend`} className="sr-only">
              {t('backlog.field.form', { task })}
            </span>
            <div className="grid min-w-0 grid-cols-1 gap-2 sm:grid-cols-2">
              {!epic && (
                <div className="flex min-w-0 flex-col gap-1 text-xs text-theme-text-subtle">
                  <label htmlFor={`${id}-sprint`}>{t('backlog.field.sprint')}</label>
                  <PickerSelect
                    id={`${id}-sprint`}
                    className={FIELD}
                    options={[
                      { value: '', label: t('backlog.field.backlog') },
                      ...(keepOwn ? [{ value: sprint, label: sprintName(sprint, stored) }] : []),
                      ...options.map((item) => ({
                        value: item.id,
                        label: `${names.name(item)} (${t(`backlog.state.${item.state}`)})`,
                      })),
                    ]}
                    value={editing.sprint}
                    // the first field takes the focus where the form opens
                    autoFocus
                    disabled={choices.status !== 'ready'}
                    onChange={(next) => setEditing({ ...editing, sprint: next })}
                    testId="task.sprint.input"
                  />
                </div>
              )}
              <InfoField
                info={
                  <Info topic={t('backlog.field.points')} testId="task.sprint.points.info">
                    {t('backlog.field.points.hint')}
                  </Info>
                }
              >
                <label className="flex min-w-0 flex-col gap-1 text-xs text-theme-text-subtle">
                  {t('backlog.field.points')}
                  <input
                    type="text"
                    inputMode="numeric"
                    className={FIELD}
                    value={editing.points}
                    autoFocus={epic}
                    maxLength={3}
                    aria-invalid={invalid || undefined}
                    aria-describedby={invalid ? `${id}-problem` : undefined}
                    onChange={(event) => setEditing({ ...editing, points: event.target.value })}
                    data-testid="task.sprint.points.input"
                  />
                </label>
              </InfoField>
            </div>
            {!epic && choices.status === 'loading' && (
              <p className="text-sm text-theme-text-muted" role="status" data-testid="task.sprint.loading">
                {t('backlog.field.loading')}
              </p>
            )}
            {!epic && choices.status === 'error' && (
              <p className="text-sm text-theme-danger-text" data-testid="task.sprint.failed" data-code={choices.code}>
                {t('backlog.field.failed', { reason: error(choices.code).title })}
              </p>
            )}
            {!epic && choices.status === 'ready' && options.length === 0 && (
              <p className="text-sm text-theme-text-muted" data-testid="task.sprint.none">
                {t(noSprintKey(row.topic_id ?? null, choices.scrum))}
              </p>
            )}
            {invalid && (
              <p id={`${id}-problem`} className="text-sm text-theme-danger-text" data-testid="task.sprint.problem">
                {t('backlog.field.points.invalid')}
              </p>
            )}
            <div className="flex flex-wrap gap-2">
              <button
                type="button"
                className={`${BUTTON} aria-disabled:opacity-50`}
                aria-disabled={invalid || undefined}
                onClick={save}
                data-testid="task.sprint.save"
              >
                {t('backlog.field.save')}
              </button>
              <button type="button" className={BUTTON} onClick={close} data-testid="task.sprint.cancel">
                {t('backlog.dialog.cancel')}
              </button>
            </div>
          </div>
        )}
        {pending && <PendingMark testId="task.sprint.pending" />}
        {refused !== null && (
          <RefusalBox
            text={refused.text}
            reason={refused.refused.reason}
            onDismiss={() => {
              dismiss();
              button.current?.focus();
            }}
            testId="task.sprint.refused"
          />
        )}
      </div>
      <LiveRegion text={said.text} round={said.round} testId="task.sprint.live" />
    </DetailItem>
  );
}
