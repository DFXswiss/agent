// The type, the epic with an epic's colour and the key in the detail column of the task page (ADR-906 sections 2 and
// 10; work package WM-08).
//
// - **Type.** The type icon and the type's name - an own type by its sealed name, for a reader without the organization
//   key by the built-in label of its level (invariant 16). A writer who is a member of the organization changes it
//   among the types the task's topic offers (`core/work/offer.ts`), each with its icon; the hub judges the choice again.
// - **Epic.** An epic has a colour from the closed list of the label colours (WM-03), drawn with the theme's tokens and
//   always named in words; a writer changes it. Any other task names its epic - the hub derives it from the parents -
//   by the shared epic badge.
// - **Key.** The key of the task (`<prefix>-<number>`; the handle `#<number>` where the topic has no keys and for a
//   reader without the organization key), as a value that can be copied.
import { useEffect, useId, useMemo, useRef, useState } from 'react';
import { COLORS, type ColorName, isColorName, isIssueType } from '../../../../core/work/codes';
import { type TypeLabel, typeLabel, type WorkRow } from '../../../../core/work/naming';
import { loadOffer, type Offered, withHeld } from '../../../../core/work/offer';
import { orgSealed } from '../../../../core/work/names';
import { loadTypes } from '../../../../core/work/types';
import { sendErrorCode } from '../../../../core/tasks/send';
import type { OrgTypes } from '../../../../core/store/slices/work';
import type { StoreState } from '../../../../core/store/store';
import { CopyButton } from '../../../calm/CopyButton';
import { useStore } from '../../../hooks/useStore';
import { useI18n } from '../../../i18n';
import { useAppEnv } from '../../../shell/context';
import { PendingMark } from '../../../work/DragDrop';
import { EpicBadge } from '../../../work/EpicBadge';
import { useOwnType, useWorkNames } from '../../../work/hooks';
import { useTaskLabel } from '../../../work/TaskName';
import { COLOR_SURFACE, TypeIcon } from '../../../work/TypeIcon';
import { ChoiceMenu, type Choice } from './ChoiceMenu';
import { DetailItem, RefusedNote, refusedText, Said, useTaskWords } from './parts';
import { useFieldWrite } from './useFieldWrite';
import '../../../../core/i18n/lazy/ticketing';
import '../../../../core/i18n/lazy/work';

type Translate = (key: string, values?: Record<string, string | number>) => string;

/** The name of a type label in words (module comment). */
const typeName = (t: Translate, type: TypeLabel): string => type.name ?? t(`work.type.${type.builtIn}`);

const NO_TYPES: OrgTypes = { status: 'loading', types: {} };
const noTypes = (): OrgTypes => NO_TYPES;

/** The key of an offered type in the menu. */
const offeredId = (item: Offered): string => `${item.issue_type} ${item.type_id ?? ''}`;

/** The type of the task, changed by a writer who is a member of the organization (module comment). */
export function TypeField({ row, writer }: { readonly row: WorkRow; readonly writer: boolean }) {
  const { app } = useAppEnv();
  const { t, error } = useI18n();
  const names = useWorkNames(row.org_id);
  const own = useOwnType(row.org_id, row.issue_type === 'custom' ? (row.type_id ?? null) : null);
  const type = typeLabel(row, own, names);
  const task = useTaskWords(row);
  const member = useStore(orgSealed(row.org_id), app.store);
  const canChange = writer && member;
  // the organization's own types, read once per sign-in (`loadTypes`): the offer names them with their icons
  const types = useStore(
    canChange ? (state: StoreState) => state.work.types[row.org_id] ?? NO_TYPES : noTypes,
    app.store,
  );
  useEffect(() => {
    if (canChange) void loadTypes(app.tasks, row.org_id);
  }, [app, canChange, row.org_id]);
  const [offer, setOffer] = useState<{ status: 'loading' } | { status: 'error'; code: string } | Offered[]>({
    status: 'loading',
  });
  const known = types.status !== 'loading';
  useEffect(() => {
    if (!canChange || !known) return;
    let live = true;
    loadOffer(app.tasks, row.org_id, row.topic_id ?? null, types.types).then(
      (found) => live && setOffer(found),
      (failure: unknown) => live && setOffer({ status: 'error', code: sendErrorCode(failure) }),
    );
    return () => {
      live = false;
    };
  }, [app, canChange, known, row.org_id, row.topic_id, types.types]);
  const button = useRef<HTMLButtonElement>(null);
  const { pending, refused, said, write, dismiss } = useFieldWrite(row);
  const held: Offered = {
    issue_type: isIssueType(row.issue_type) ? row.issue_type : 'task',
    type_id: row.issue_type === 'custom' ? (row.type_id ?? null) : null,
  };
  const labelOf = (item: Offered): TypeLabel =>
    typeLabel(
      { ...row, issue_type: item.issue_type, type_id: item.type_id },
      item.type_id === null ? null : (types.types[item.type_id] ?? null),
      names,
    );
  const choices = Array.isArray(offer)
    ? {
        list: withHeld(offer, held).map((item): Choice => ({
          id: offeredId(item),
          current: offeredId(item) === offeredId(held),
          label: (
            <>
              <TypeIcon type={labelOf(item)} testId="task.type.choice.icon" />
              {typeName(t, labelOf(item))}
            </>
          ),
        })),
      }
    : {
        note:
          offer.status === 'loading'
            ? t('work.page.type.loading')
            : t('work.page.type.failed', { reason: error(offer.code).title }),
      };
  const choose = (id: string) => {
    const item = (offer as Offered[]).find((found) => offeredId(found) === id)!;
    const name = typeName(t, labelOf(item));
    void write(
      item.type_id === null ? { issue_type: item.issue_type } : { issue_type: 'custom', type_id: item.type_id },
      {
        pending: t('work.dnd.pending', { task, target: name }),
        accepted: t('work.page.type.accepted', { task, type: name }),
        refused: (found) =>
          refusedText(t, found, task, name, 'field', {
            invalid: 'work.page.type.refused.invalid',
            hierarchy: 'work.page.type.refused.hierarchy',
          }),
      },
      () => button.current,
    );
  };
  const value = (
    <>
      <TypeIcon type={type} testId="task.type.icon" />
      <span data-testid="task.type.name">{typeName(t, type)}</span>
    </>
  );
  return (
    <DetailItem label={t('work.page.type.label')} testId="task.type">
      {canChange ? (
        <ChoiceMenu
          value={value}
          label={`${t('work.page.type.label')}: ${typeName(t, type)} – ${t('work.page.type.change')}`}
          menuLabel={t('work.page.type.change')}
          choices={choices}
          busy={pending}
          onChoose={choose}
          buttonRef={button}
          testId="task.type.button"
        />
      ) : (
        <span className="inline-flex items-center gap-2">{value}</span>
      )}
      {pending && <PendingMark testId="task.type.pending" />}
      {refused !== null && (
        <RefusedNote
          text={refused.text}
          reason={refused.refused.reason}
          onDismiss={() => {
            dismiss();
            button.current?.focus();
          }}
          testId="task.type.refused"
        />
      )}
      <Said said={said} testId="task.type.live" />
    </DetailItem>
  );
}

/** The colour of an epic: a writer picks one of the closed list; every colour is named in words (module comment). */
function EpicColour({ row, writer }: { readonly row: WorkRow; readonly writer: boolean }) {
  const { t } = useI18n();
  const id = useId();
  const task = useTaskWords(row);
  const color: ColorName = isColorName(row.color) ? row.color : 'gray';
  const { pending, refused, said, write, dismiss } = useFieldWrite(row);
  const group = useRef<HTMLDivElement>(null);
  // the control a choice came from keeps the focus; after a dismissal the colour the hub holds takes it
  const chosen = useRef<string>(color);
  const control = (name: string) => group.current?.querySelector<HTMLElement>(`[data-color="${name}"]`) ?? null;
  const swatch = (name: ColorName) => (
    <span
      className={`inline-block h-4 w-4 shrink-0 rounded-full border border-theme-border-strong ${COLOR_SURFACE[name]}`}
      aria-hidden="true"
    />
  );
  return (
    <DetailItem label={<span id={`${id}-label`}>{t('work.page.color.label')}</span>} testId="task.color">
      {writer ? (
        // buttons, not radios: the arrow keys of a radio group would choose - and write - on every step
        <div
          ref={group}
          role="group"
          aria-labelledby={`${id}-label`}
          aria-busy={pending || undefined}
          className="grid w-full grid-cols-2 gap-1"
          data-testid="task.color.choices"
        >
          {COLORS.map((name) => (
            <button
              key={name}
              type="button"
              className="flex min-h-11 min-w-0 items-center gap-2 rounded px-2 text-left text-sm text-theme-text hover:bg-theme-surface-sunken focus-visible:outline focus-visible:outline-2 focus-visible:outline-theme-focus aria-pressed:bg-theme-accent-surface aria-pressed:font-semibold"
              // the colour the hub holds; a choice waits for its answer
              aria-pressed={name === color}
              aria-disabled={pending || undefined}
              onClick={() => {
                if (pending || name === color) return;
                chosen.current = name;
                const words = t(`ticketing.color.${name}`);
                void write(
                  { color: name },
                  {
                    pending: t('work.dnd.pending', { task, target: words }),
                    accepted: t('work.page.color.accepted', { task, color: words }),
                    refused: (found) => refusedText(t, found, task, words, 'field'),
                  },
                  () => control(chosen.current),
                );
              }}
              data-testid="task.color.choice"
              data-color={name}
            >
              {swatch(name)}
              {t(`ticketing.color.${name}`)}
            </button>
          ))}
        </div>
      ) : (
        <span className="inline-flex items-center gap-2" data-testid="task.color.value" data-color={color}>
          {swatch(color)}
          {t(`ticketing.color.${color}`)}
        </span>
      )}
      {pending && <PendingMark testId="task.color.pending" />}
      {refused !== null && (
        <RefusedNote
          text={refused.text}
          reason={refused.refused.reason}
          onDismiss={() => {
            dismiss();
            control(chosen.current)?.focus();
          }}
          testId="task.color.refused"
        />
      )}
      <Said said={said} testId="task.color.live" />
    </DetailItem>
  );
}

/** The epic of the task - its colour on an epic, its epic's badge on any other task (module comment). */
export function EpicField({ row, writer }: { readonly row: WorkRow; readonly writer: boolean }) {
  const { t } = useI18n();
  const own = useOwnType(row.org_id, row.issue_type === 'custom' ? (row.type_id ?? null) : null);
  const level = typeLabel(row, own, null).level;
  if (level === 'epic') return <EpicColour row={row} writer={writer} />;
  return (
    <DetailItem label={t('work.page.epic.label')} testId="task.epic">
      {row.epic_id == null ? (
        <span className="text-theme-text-muted">{t('work.page.epic.none')}</span>
      ) : (
        <EpicBadge row={row} testId="task.epic.badge" />
      )}
    </DetailItem>
  );
}

/** The key of the task as a value that can be copied (module comment). */
export function KeyField({ row }: { readonly row: WorkRow }) {
  const { t } = useI18n();
  const label = useTaskLabel(row);
  const text = useMemo(() => (label === null || label.kind === 'none' ? null : label.text), [label]);
  if (text === null) return null;
  return (
    <DetailItem
      label={t(label!.kind === 'key' ? 'work.page.key.label' : 'work.page.key.handle')}
      testId="task.key.field"
    >
      <span className="font-semibold tabular-nums" data-testid="task.key.value" data-kind={label!.kind}>
        {text}
      </span>
      <CopyButton
        text={text}
        icon
        label={t('work.page.key.copy', { key: text })}
        status={{ copied: t('work.page.key.copied'), failed: t('work.page.key.copy-failed') }}
        resetMs={4000}
        testId="task.key.copy"
      />
    </DetailItem>
  );
}
