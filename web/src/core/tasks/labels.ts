// Labels of the organization (ADR-455 section 3): the org-scope kind `label.profile` `{name, color?, archived?}`,
// header `ref` = the label ID, sealed under the org key, any member writes it (`org-events.ts`). The newest verified
// event of a label names it (`selectLabels`); an archived label stays readable on the tasks that carry it and is offered
// no more. A task carries the IDs of its labels in its `task.fields` (`fields.ts`).
import { isRecord } from '../registry';
import { memoize } from '../store/selectors';
import type { EventEntry } from '../store/slices/events';
import type { StoreState } from '../store/store';
import { byCodePoints, codePoints, folded, stripped } from './fields';
import {
  changeOrgEvent,
  loadKindToStart,
  newestByRef,
  readKindToStart,
  readToStart,
  refEntries,
  writeOrgEvent,
} from './org-events';
import type { TasksContext } from './pull';
import { SendError } from './send';

export const LABEL_KIND = 'label.profile';
export const LABEL_NAME_MAX = 50;
/** The closed list of label colors. */
export const LABEL_COLORS = ['gray', 'red', 'orange', 'yellow', 'green', 'blue', 'purple', 'pink'] as const;
export type LabelColor = (typeof LABEL_COLORS)[number];

export interface Label {
  readonly id: string;
  readonly name: string;
  readonly color: LabelColor | null;
  readonly archived: boolean;
}

const isColor = (value: unknown): value is LabelColor => (LABEL_COLORS as readonly unknown[]).includes(value);

/** The keys of `body_label_profile` (`additionalProperties: false`). */
const BODY_KEYS: ReadonlySet<string> = new Set(['name', 'color', 'archived']);

/**
 * Whether a `label.profile` body fits the contract whole – a name of 1–50 characters on one line, a color of the closed
 * list when there is one, a boolean `archived`, no other key – as the agent tool reads it: a change never builds on a
 * newest version that does not (`writeLabel`: `label_locked`), so nothing of another or newer client is dropped.
 */
export const labelComplete = (body: unknown): boolean =>
  isRecord(body) &&
  Object.keys(body).every((key) => BODY_KEYS.has(key)) &&
  typeof body.name === 'string' &&
  body.name.length >= 1 &&
  codePoints(body.name) <= LABEL_NAME_MAX &&
  !/[\r\n]/.test(body.name) &&
  (body.color === undefined || isColor(body.color)) &&
  (body.archived === undefined || typeof body.archived === 'boolean');

/**
 * The labels of the newest complete `label.profile` of each ref (`labelComplete`; the agent tool's `newest_labels`: a
 * newest version that does not fit is not shown in part – the one before it names the label, and a change is refused).
 */
const labelsOf = memoize((byRef: ReadonlyMap<string, readonly EventEntry[]>): readonly Label[] =>
  [...byRef]
    .flatMap(([id, entries]): Label[] => {
      const body = entries.findLast((entry) => labelComplete(entry.body))?.body;
      if (!isRecord(body) || typeof body.name !== 'string') return [];
      return [
        { id, name: body.name, color: isColor(body.color) ? body.color : null, archived: body.archived === true },
      ];
    })
    // by name in the one rule of case (`folded`), then by ID, both by code points – the agent tool's `label list`
    .sort((a, b) => byCodePoints(folded(a.name), folded(b.name)) || byCodePoints(a.id, b.id)),
);

const NO_LABELS: readonly Label[] = [];

/** The labels of `org` by name, archived ones included (the newest complete `label.profile` of each `ref`). */
export const selectLabels =
  (org: string) =>
  (state: StoreState): readonly Label[] => {
    const scope = state.events[org];
    return scope === undefined ? NO_LABELS : labelsOf(refEntries(scope, LABEL_KIND));
  };

/** Reads the labels of `org`, newest first to the start (`loadKindToStart`). */
export function loadLabels(context: TasksContext, org: string): Promise<number> {
  return loadKindToStart(context, org, LABEL_KIND);
}

/** The trimmed label name, or null when it is empty, longer than 50 characters or not one line. */
export function labelName(input: string): string | null {
  const name = stripped(input);
  return name.length >= 1 && codePoints(name) <= LABEL_NAME_MAX && !/[\r\n]/.test(name) ? name : null;
}

/** What a label is written with. */
export interface LabelInput {
  readonly name: string;
  readonly color: LabelColor | null;
  readonly archived: boolean;
}

/**
 * Creates a label (a new ID) or changes `id` – over its newest event read from the hub first (`changeOrgEvent`);
 * returns the label ID. Any member of the org. A change takes only what the user changed from `base` (the label as the
 * form started from it) over the newest version: a name, color or archive mark someone else saved meanwhile stays. A
 * new name another label of the organization has already (any case, archived ones included, as the agent tool checks;
 * every `label.profile` of the organization read from the hub first, never the bounded pull) is `duplicate` – a label
 * that keeps its name is never refused for it, so after two writers chose one name each label can still be recolored
 * or renamed; a new name is `names_unchecked` when that read stopped before the start (an eviction, or a concurrent
 * read took the list over), never checked on part of the labels; a newest version that does not fit the contract
 * (`labelComplete`) is `label_locked`.
 */
export async function writeLabel(
  context: TasksContext,
  org: string,
  input: LabelInput,
  change?: { readonly id: string; readonly base: LabelInput },
): Promise<string> {
  const name = labelName(input.name);
  if (name === null || (input.color !== null && !isColor(input.color))) throw new SendError('request_invalid');
  // a new name is checked against every label of the organization (a new label always has one)
  const renamed = change === undefined || folded(name) !== folded(change.base.name);
  if (renamed) await readKindToStart(context, org, LABEL_KIND);
  const body = (state: StoreState) => {
    const scope = state.events[org];
    const stored = change && scope !== undefined ? newestByRef(scope, LABEL_KIND).get(change.id) : undefined;
    // a newest version that does not fit the contract is like a locked one: nothing is written over it
    if (stored !== undefined && !labelComplete(stored.body)) throw new SendError('label_locked');
    const newest = change && selectLabels(org)(state).find((label) => label.id === change.id);
    // what the user left as it was is taken from the newest version
    const pick = <K extends keyof LabelInput>(key: K, value: LabelInput[K]): LabelInput[K] =>
      newest !== undefined && value === change!.base[key] ? newest[key] : value;
    const written = { name: pick('name', name), color: pick('color', input.color) };
    const wanted = folded(written.name);
    // only a name that changes is checked (`renamed`; one equal to the newest name in any case is no change)
    const changes = renamed && (newest === undefined || folded(newest.name) !== wanted);
    // a read that stopped early (an eviction, or a concurrent read took the list over) leaves the names unknown
    if (changes && !readToStart(state, org, LABEL_KIND)) throw new SendError('names_unchecked');
    const taken = selectLabels(org)(state).some((label) => label.id !== change?.id && folded(label.name) === wanted);
    if (changes && taken) throw new SendError('duplicate');
    return {
      name: written.name,
      ...(written.color !== null && { color: written.color }),
      ...(pick('archived', input.archived) && { archived: true }),
    };
  };
  return change === undefined
    ? writeOrgEvent(context, org, LABEL_KIND, body(context.store.getState()))
    : changeOrgEvent(context, org, LABEL_KIND, change.id, body);
}
