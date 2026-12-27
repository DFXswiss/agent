// The collapsible monitoring sections of the web client (06-web.md section 12.3c, `ui/calm/Disclosure.tsx`): which
// state a section shows and the locks that pin it.
//
// - A section is closed while what it shows is calm and opens by itself while it has an existing warning or error of
//   the hub (`attention`; the page names it, this module judges nothing and knows no threshold).
// - A person's own choice (the chevron) stays over routine updates of the data; a new warning (attention turning on)
//   opens the section again over an earlier "closed", which is cleared where it is kept (the address too); an "open"
//   choice stays when the warning clears.
// - A lock pins the state the section shows at the moment it is locked, open or closed: while locked, neither the
//   chevron nor a warning changes it, across updates, navigation and reloads. Unlocking resumes the automatic
//   behaviour: a section with a warning opens, a calm one keeps the state it was pinned in as the person's choice.
// - The locks are this browser's preference of the signed-in user (`Prefs.collapseLocks`, scoped by the user's ID;
//   the section IDs carry their organization or device where they belong to one), never sent to the hub.
import type { Prefs } from '../account/prefs';

/** The pinned state of a locked section. */
export type Pin = 'open' | 'closed';

export const isPin = (value: unknown): value is Pin => value === 'open' || value === 'closed';

/** The ID of a section of organization `org` among the locks: the same section of two organizations is locked apart. */
export const orgSection = (org: string, section: string): string => `o:${org}:${section}`;

/** The ID of a section of a platform page among the locks (the charts of the platform's fleet page). */
export const platformSection = (section: string): string => `p:${section}`;

/** The ID of a section of a device among the locks (the platform's fleet pages). */
export const deviceSection = (device: string, section: string): string => `d:${device}:${section}`;

/** The locks of the sections a page shows. */
export interface CollapseLocks {
  /** The pin of section `id`, null while it is not locked. */
  pin(id: string): Pin | null;
  /** Locks section `id` in `pin`, or unlocks it (null). */
  setPin(id: string, pin: Pin | null): void;
  /** Listens to changes of any lock; returns the end of listening. */
  subscribe(listener: () => void): () => void;
}

/** The locks of one user in this browser's preferences. */
export function prefsCollapseLocks(
  prefs: Pick<Prefs, 'collapseLocks' | 'setCollapseLocks' | 'onCollapseLocks'>,
  userId: string,
): CollapseLocks {
  return {
    pin: (id) => {
      const value = prefs.collapseLocks(userId)[id];
      return isPin(value) ? value : null;
    },
    setPin: (id, pin) => {
      const locks = { ...prefs.collapseLocks(userId) };
      if (pin === null) delete locks[id];
      else locks[id] = pin;
      prefs.setCollapseLocks(userId, locks);
    },
    subscribe: (listener) => prefs.onCollapseLocks(listener),
  };
}

/** Whether a section is shown open: its pin wins, then the person's own choice, then the automatic state. */
export function shownOpen(pin: Pin | null, choice: boolean | null, auto: boolean): boolean {
  if (pin !== null) return pin === 'open';
  return choice ?? auto;
}

/** The person's choice a section keeps after it was unlocked from `pin`: none while it has a warning (it opens by
 *  itself), else the pinned state. */
export function choiceAfterUnlock(pin: Pin, attention: boolean): boolean | null {
  return attention ? null : pin === 'open';
}

/** The choice to keep for a chevron click that shows `next`: none where it equals the automatic state (the section
 *  follows it again, and the address stays as it is). */
export function choiceOf(next: boolean, auto: boolean): boolean | null {
  return next === auto ? null : next;
}
