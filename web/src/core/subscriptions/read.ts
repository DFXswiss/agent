// What a page holds of a read it repeats (the list of the subscriptions, the hub's figures: `useRead`), as one state that
// only these functions change:
// - Every read has a generation, the later the read the higher. What a read says counts only while no later read has
//   answered: a slow answer never takes the place of a newer one, and an earlier failure says nothing about it.
// - Every read belongs to the right it was made with (for the figures: with the names of the holder of the role
//   `operator` or without). Once the reader has another right, neither the value nor the failure of the earlier one is
//   shown (`readFor`).
// - A failure keeps the value of before, marked as of an earlier read (`failed`), until that read or a later one answers.

/** One read: the right it was made with and its place in the order of the reads. */
export interface ReadId {
  readonly right: boolean;
  readonly generation: number;
}

export interface Read<T> {
  readonly right: boolean;
  /** The newest value, null until the first one, and the generation it is of (0: none). */
  readonly value: T | null;
  readonly valued: number;
  /** The newest answered read failed, and the generation it is of (0: none). */
  readonly failed: boolean;
  readonly refusedAt: number;
  /** Why it failed; null also once the reader asked again (`quieted`), while `failed` stays until an answer. */
  readonly error: string | null;
}

/** Nothing read yet with this right. */
export const unread = <T>(right: boolean): Read<T> => ({
  right,
  value: null,
  valued: 0,
  failed: false,
  refusedAt: 0,
  error: null,
});

/** What is known with `right`: nothing of a read made with another one. */
export const readFor = <T>(known: Read<T>, right: boolean): Read<T> => (known.right === right ? known : unread(right));

/** Whether a later read than `read` has already said something `read` cannot replace: the value of a later one, and for
 *  another right anything of a later one. */
const overtaken = <T>(known: Read<T>, { right, generation }: ReadId): boolean =>
  generation < known.valued || (known.right !== right && generation < known.refusedAt);

/** A value `read` has before its end: it says nothing yet about a failure known. */
export function offered<T>(known: Read<T>, read: ReadId, next: (held: T | null) => T): Read<T> {
  if (overtaken(known, read)) return known;
  const held = readFor(known, read.right);
  return { ...held, value: next(held.value), valued: read.generation };
}

/** The answer of `read`: its value, and the end of a failure that is not of a later read. */
export function answered<T>(known: Read<T>, read: ReadId, next: (held: T | null) => T): Read<T> {
  const found = offered(known, read, next);
  return found === known || read.generation < found.refusedAt ? found : { ...found, failed: false, error: null };
}

/** `read` failed (`error` null: without a reason of its own). */
export function refused<T>(known: Read<T>, read: ReadId, error: string | null): Read<T> {
  if (overtaken(known, read) || read.generation < known.refusedAt) return known;
  return { ...readFor(known, read.right), failed: true, refusedAt: read.generation, error };
}

/** Something added to the value known with the right of `read`, whichever read it is of (`next` decides). */
export const amended = <T>(known: Read<T>, read: ReadId, next: (held: T) => T): Read<T> =>
  known.right !== read.right || known.value === null ? known : { ...known, value: next(known.value) };

/** The reader asks again: the reason goes at once, `failed` stays until an answer. */
export const quieted = <T>(known: Read<T>): Read<T> => ({ ...known, error: null });
