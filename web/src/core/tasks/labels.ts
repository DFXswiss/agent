// Labels of the organization (ADR-455 section 3): the org-scope kind `label.profile` `{name, color?, archived?}`,
// header `ref` = the label ID, sealed under the org key, any member writes it (`org-events.ts`). The newest verified
// event of a label names it (`selectLabels`); an archived label stays readable on the tasks that carry it and is offered
// no more. A task carries the IDs of its labels in its `task.fields` (`fields.ts`).
import { isRecord } from '../registry';
import { memoize } from '../store/selectors';
import type { EventEntry } from '../store/slices/events';
import type { StoreState } from '../store/store';
import { changeOrgEvent, newestByRef, writeOrgEvent } from './org-events';
import { pullOnce, type TasksContext } from './pull';
import { SendError } from './send';
import { TOPIC_PAGES } from './tickets';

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

const labelsOf = memoize((newest: ReadonlyMap<string, EventEntry>): readonly Label[] =>
  [...newest]
    .flatMap(([id, entry]): Label[] => {
      const body = entry.body;
      if (!isRecord(body) || typeof body.name !== 'string') return [];
      return [
        { id, name: body.name, color: isColor(body.color) ? body.color : null, archived: body.archived === true },
      ];
    })
    .sort((a, b) => a.name.localeCompare(b.name) || Number(a.id > b.id) - Number(a.id < b.id)),
);

const NO_LABELS: readonly Label[] = [];

/** The labels of `org` by name, archived ones included (the newest verified `label.profile` of each `ref`). */
export const selectLabels =
  (org: string) =>
  (state: StoreState): readonly Label[] => {
    const scope = state.events[org];
    return scope === undefined ? NO_LABELS : labelsOf(newestByRef(scope, LABEL_KIND));
  };

/** Pulls the labels of `org` once per sign-in (newest pages first). */
export function loadLabels(context: TasksContext, org: string): Promise<number> {
  return pullOnce(context, org, org, { kinds: [LABEL_KIND], pages: TOPIC_PAGES });
}

/** The trimmed label name, or null when it is empty, longer than 50 characters or not one line. */
export function labelName(input: string): string | null {
  const name = input.trim();
  return name.length >= 1 && name.length <= LABEL_NAME_MAX && !/[\r\n]/.test(name) ? name : null;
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
 * name another label of the organization has already (any case, archived ones included, as the agent tool checks) is
 * `duplicate`.
 */
export async function writeLabel(
  context: TasksContext,
  org: string,
  input: LabelInput,
  change?: { readonly id: string; readonly base: LabelInput },
): Promise<string> {
  const name = labelName(input.name);
  if (name === null || (input.color !== null && !isColor(input.color))) throw new SendError('request_invalid');
  const body = (state: StoreState) => {
    const newest = change && selectLabels(org)(state).find((label) => label.id === change.id);
    // what the user left as it was is taken from the newest version
    const pick = <K extends keyof LabelInput>(key: K, value: LabelInput[K]): LabelInput[K] =>
      newest !== undefined && value === change!.base[key] ? newest[key] : value;
    const written = { name: pick('name', name), color: pick('color', input.color) };
    const folded = written.name.trim().toLocaleLowerCase();
    const taken = selectLabels(org)(state).some(
      (label) => label.id !== change?.id && label.name.trim().toLocaleLowerCase() === folded,
    );
    if (taken) throw new SendError('duplicate');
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
