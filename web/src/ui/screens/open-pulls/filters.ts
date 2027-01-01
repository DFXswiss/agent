// The effective choice of the two filters of the pull request pages (ADR-1516 sections 6, 9 and 11; what a value of the
// address means: `core/pulls/filters.ts`). Every part of these pages - the controls, the chart, the figures, the lists,
// the links - takes the choice from here and none reads the address by itself. The one page `/o/:org/pulls` wraps its
// parts in `PageDefaults`: there an address that names no person means "Mine" and one that names no age "> 24h". Only an
// address that names no person and leads to the numbers per person (`#people`) or names "No task" (`otask=none`) means
// "All", because both stand on the page only while no person is chosen. On every other page an absent value is "All".
import { createContext, useContext } from 'react';
import { useLocation } from 'react-router-dom';
import { AGE_KEY, type AgeChoice } from '../../../core/pulls/age';
import { ALL, DEFAULT_AGE, DEFAULT_PERSON, MINE, namedAge, namedPerson, PERSON_KEY } from '../../../core/pulls/filters';
import { NO_TASK } from '../../../core/repos/openAll';
import { pullsAgeFilterActive, pullsOnePageOn } from '../../../core/work/features';
import { useQueryParam } from '../../calm/useQuery';
import { useStore } from '../../hooks/useStore';
import { useAppEnv } from '../../shell/context';
import { sectionOf, TASK_KEY, WG_KEY } from './onePage';

/** Whether the defaults of the one page apply to the parts below (module comment). */
export const PageDefaults = createContext(false);

export interface PersonChoice {
  /** '' for "All", `mine`, a user ID, or `none` and `hidden` (`core/pulls/filters.ts`). */
  readonly choice: string;
  /** What the reads send: the choice, with the user ID for "Mine"; null for "All" (and for "Mine" while `ready` is
   *  false). */
  readonly person: string | null;
  /** False while "Mine" is chosen and the signed-in user is not known yet: a page with the defaults reads nothing then,
   *  never everyone's pull requests in between. */
  readonly ready: boolean;
}

/** The chosen responsible person (module comment). */
export function usePersonChoice(): PersonChoice {
  const { app } = useAppEnv();
  const defaults = useContext(PageDefaults);
  const [value] = useQueryParam(PERSON_KEY);
  const [task] = useQueryParam(TASK_KEY);
  const { hash } = useLocation();
  const me = useStore((state) => state.me.userId, app.store);
  const start = sectionOf(hash) === 'people' || task === NO_TASK ? '' : DEFAULT_PERSON;
  // on a page without the defaults any other value stays as it is, for the hub to refuse
  const choice = namedPerson(value) ?? (defaults ? start : value);
  const person = choice === '' ? null : choice === MINE ? me : choice;
  return { choice, person, ready: choice === '' || person !== null };
}

/** The workgroup of the address (`wg`), null for the default one: the one whose linked pull requests the one page shows.
 *  A person's figures, lists and course hold every workgroup (ADR-1516 sections 16 and 17), so none of their reads names
 *  it; every link between the pages keeps it (`useNamedChoices`). */
export function useWgChoice(): string | null {
  const [value] = useQueryParam(WG_KEY);
  return value === '' ? null : value;
}

/** The chosen age (module comment): `choice` is '' for "All", `age` the query of the reads (null for "All"). Always
 *  "All" while the hub has the feature `pulls_age_filter` or the one page `pulls_one_page` off
 *  (`pullsAgeFilterActive`), so every read and every part of the pages stay as before. */
export function useAgeChoice(): { readonly choice: '' | AgeChoice; readonly age: AgeChoice | null } {
  const { app } = useAppEnv();
  const on = useStore(pullsAgeFilterActive, app.store);
  const defaults = useContext(PageDefaults);
  const [value] = useQueryParam(AGE_KEY);
  const choice = on ? (namedAge(value) ?? (defaults ? DEFAULT_AGE : '')) : '';
  return { choice, age: choice === '' ? null : choice };
}

/** Both choices as a link between the pages of the pull requests names them, "All" as `all`, so nothing changes on the
 *  way to or from the one page and its defaults. '' adds nothing: the age while the page has no age filter, and "All"
 *  while the hub has the one page off. `wg` is the workgroup of the address as it is ('' for the default one). */
export function useNamedChoices(): { readonly person: string; readonly age: string; readonly wg: string } {
  const { app } = useAppEnv();
  const on = useStore(pullsOnePageOn, app.store);
  const aged = useStore(pullsAgeFilterActive, app.store);
  const { choice: person } = usePersonChoice();
  const { choice: age } = useAgeChoice();
  const wg = useWgChoice();
  const named = (choice: string) => (choice === '' ? ALL : choice);
  return { person: on ? named(person) : person, age: aged ? named(age) : '', wg: wg ?? '' };
}
