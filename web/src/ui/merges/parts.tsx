// Shared pieces of the merge views: the name of a person (calm pages C9), the choice of a person in a form, a change
// with the line of its failure in the words of the reason the hub named, the state and the reason of a merge, and a
// row of a list page made of the cells of the card table that shows its first ones.
import { useId, useMemo, useState } from 'react';
import { mergeErrorReason } from '../../core/merges/api';
import { reasonKey, reasonValues, type RequestState } from '../../core/merges/model';
import { requestErrorCode } from '../../core/requests/client';
import { NameWithId } from '../calm/NameWithId';
import type { Column } from '../calm/ResponsiveTable';
import type { RingKind } from '../calm/ring';
import { useI18n } from '../i18n';
import { Picker } from '../lists/Picker';
import type { RowProps } from '../lists/WindowedList';
import { knownPersonName } from '../names/names';
import { useDirectory } from '../screens/tasks/hooks';
import '../../core/i18n/lazy/calm';
import '../../core/i18n/lazy/merge';

/** A failed change of the merge settings: its code and the words of the reason the hub named (such as
 *  `not_merge_manager`), else the general words. */
export interface ChangeFailure {
  readonly code: string;
  readonly text: string;
  readonly values: Record<string, string>;
}

export const changeFailure = (caught: unknown): ChangeFailure => {
  const reason = mergeErrorReason(caught);
  return {
    code: requestErrorCode(caught),
    text: reason === null ? 'merge.failed' : reasonKey(reason),
    values: reasonValues(reason ?? ''),
  };
};

/** The line of a failed change (`role=alert`), with its code for support. */
export function ChangeFailed({ failure, testId }: { readonly failure: ChangeFailure; readonly testId: string }) {
  const { t } = useI18n();
  return (
    <p role="alert" className="text-sm text-red-800" data-testid={testId} data-code={failure.code}>
      {t(failure.text, failure.values)}
    </p>
  );
}

/** One change at a time of the settings of the merges: `act` runs it and hands its answer to `done`, or keeps why it
 *  failed. */
export function useChange() {
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState<ChangeFailure | null>(null);
  const act = async <T,>(work: () => Promise<T>, done: (answer: T) => void) => {
    setBusy(true);
    setFailed(null);
    try {
      done(await work());
    } catch (caught) {
      setFailed(changeFailure(caught));
    } finally {
      setBusy(false);
    }
  };
  return { busy, failed, act };
}

/** The ring of each state of a request (`StateLabel`): waiting, working, done, failed, cancelled. */
export const STATE_RING: Readonly<Record<RequestState, RingKind>> = {
  queued: 'wait',
  running: 'work',
  merged: 'done',
  refused: 'bad',
  failed: 'bad',
  cancelled: 'cancel',
};
/** The ring of a state the hub names; an unknown one stands idle. */
export const ringOf = (state: string): RingKind => STATE_RING[state as RequestState] ?? 'idle';

/** A reason in words, its code on request (calm pages C8). */
export function Reason({ code, testId }: { readonly code: string; readonly testId: string }) {
  const { t } = useI18n();
  return (
    <span className="flex min-w-0 flex-col" data-testid={testId} data-reason={code}>
      <span>{t(reasonKey(code), reasonValues(code))}</span>
      <details className="text-xs text-gray-500">
        <summary className="min-h-11 cursor-pointer py-3">{t('merge.reason')}</summary>
        {t('merge.reason.code', { code })}
      </details>
    </span>
  );
}

/** "Try again" beside the words of a failed read. */
export function Again({ onClick, testId }: { readonly onClick: () => void; readonly testId: string }) {
  const { t } = useI18n();
  return (
    <button
      type="button"
      className="min-h-11 min-w-11 text-left text-sm text-blue-800 underline"
      onClick={onClick}
      data-testid={testId}
    >
      {t('calm.list.retry')}
    </button>
  );
}

/** What a list page shows in place of its rows: the switch `merge_requests` is off, the list is being read, its first
 *  page could not be read (with "Try again", `reload`), or it has no row. */
export function ListState({
  on,
  read,
  words,
  testId,
}: {
  readonly on: boolean;
  readonly read: {
    readonly status: 'loading' | 'ready' | 'failed';
    readonly code: string | null;
    /** Reads the first page again. */
    readonly reload?: () => void;
  };
  /** The keys of the texts of the three states of the read. */
  readonly words: { readonly loading: string; readonly failed: string; readonly none: string };
  readonly testId: string;
}) {
  const { t } = useI18n();
  if (!on)
    return (
      <p className="text-sm text-gray-700" data-testid={`${testId}.off`}>
        {t('merge.off')}
      </p>
    );
  if (read.status === 'failed')
    return (
      <p role="alert" className="text-sm text-red-800" data-testid={`${testId}.failed`} data-code={read.code}>
        {t(words.failed)}
        {read.reload !== undefined && (
          <>
            {' '}
            <Again onClick={read.reload} testId={`${testId}.retry`} />
          </>
        )}
      </p>
    );
  return (
    <p role="status" className="text-sm text-gray-700" data-testid={`${testId}.empty`} data-status={read.status}>
      {t(read.status === 'loading' ? words.loading : words.none)}
    </p>
  );
}

/** One row of a list page: the cells of the card table's columns in one wrapping line, the menu at its end. */
export function ColumnsLine<T>({ columns, item }: { readonly columns: readonly Column<T>[]; readonly item: T }) {
  return (
    <div className="flex min-w-0 flex-wrap items-center gap-x-4 gap-y-1 text-sm">
      {columns.map((column) => (
        <div key={column.id} className={`min-w-0 empty:hidden ${column.kind === 'menu' ? 'ml-auto' : ''}`}>
          {column.cell(item)}
        </div>
      ))}
    </div>
  );
}

/** One person of a form's searchable picker (ADR-086: the members grow with the organization). */
interface PersonChoice {
  readonly id: string;
  readonly name: string;
  readonly group: string;
  readonly chosen: boolean;
  readonly choose: (id: string) => void;
  readonly testId: string;
}

const choiceKey = (item: PersonChoice): string => item.id;
const choiceText = (item: PersonChoice): string => item.name;
const choiceChosen = (item: PersonChoice): string | null => (item.chosen ? item.name : null);

function PersonRow({ item }: RowProps<PersonChoice>) {
  return (
    <label className="flex min-h-11 items-center gap-2 text-sm">
      <input
        type="radio"
        name={item.group}
        checked={item.chosen}
        onChange={() => item.choose(item.id)}
        data-testid={`${item.testId}.choice`}
      />
      {item.name}
    </label>
  );
}

/** The choice of one person of `candidates` in a form (a grant, a merge manager): a searchable picker of radio
 *  choices with its legend. A person without a known name is told apart by the ID beside the words (as `NoName` with
 *  `showId` does in a list), so a right never goes to the wrong one of two; the search finds the ID as well. Enter in
 *  the picker's search field narrows the list and never submits the form (implicit submission). */
export function PersonPicker({
  org,
  candidates,
  value,
  onChange,
  legend,
  search,
  testId,
}: {
  readonly org: string;
  readonly candidates: readonly string[];
  readonly value: string;
  readonly onChange: (person: string) => void;
  readonly legend: string;
  /** The accessible name of the search field. */
  readonly search: string;
  readonly testId: string;
}) {
  const { t } = useI18n();
  const directory = useDirectory(org, true);
  const group = useId();
  const choices = useMemo(
    () =>
      candidates.map((candidate) => ({
        id: candidate,
        name:
          knownPersonName(t, directory, candidate) ??
          `${t('names.person.unknown')} · ${t('names.id.value', { id: candidate })}`,
        group,
        chosen: candidate === value,
        choose: onChange,
        testId,
      })),
    [candidates, t, directory, group, value, onChange, testId],
  );
  return (
    // a field of the DFX Work design's form (`CARD_FORM`): at most 560 px, its legend the quiet label above it
    <fieldset
      className="flex min-w-0 max-w-[560px] flex-col gap-1"
      data-testid={testId}
      onKeyDown={(event) => {
        if (event.key === 'Enter' && event.target instanceof HTMLInputElement && event.target.type === 'search') {
          event.preventDefault();
        }
      }}
    >
      <legend className="text-xs text-gray-600">{legend}</legend>
      <Picker
        items={choices}
        getKey={choiceKey}
        text={choiceText}
        Row={PersonRow}
        testId={testId}
        label={search}
        chosen={choiceChosen}
      />
    </fieldset>
  );
}

/** The name of a person, or the words for one whose name the browser does not know (calm pages C9: never the bare
 *  ID); the ID only on demand, behind the shared copy control. */
export function PersonName({
  org,
  id,
  testId,
}: {
  readonly org: string;
  readonly id: string;
  readonly testId: string;
}) {
  const { t } = useI18n();
  const directory = useDirectory(org, true);
  const known = knownPersonName(t, directory, id);
  if (known !== undefined) return <span data-testid={testId}>{known}</span>;
  return <NameWithId name={t('names.person.unknown')} id={id} testId={testId} />;
}
