// Shared pieces of the merge views: the name of a person (calm pages C9), the choice of a person in a form, and the
// line of a failed change with the words of the reason the hub named.
import { useId, useMemo } from 'react';
import { mergeErrorReason } from '../../core/merges/api';
import { reasonKey, reasonValues } from '../../core/merges/model';
import { requestErrorCode } from '../../core/requests/client';
import { NameWithId } from '../calm/NameWithId';
import { useI18n } from '../i18n';
import { Picker } from '../lists/Picker';
import type { RowProps } from '../lists/WindowedList';
import { knownPersonName } from '../names/names';
import { useDirectory } from '../screens/tasks/hooks';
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
