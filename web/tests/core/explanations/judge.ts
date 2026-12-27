// The judgement of the explanation guard (`../explanations.test.ts`): the data file of an area says for every text that
// may explain something and stands visibly on a page why it does, and `problems` names each point where the files and
// the web client differ.

/** Why a text stands visibly: the closed set of REVIEW.md "Calm pages", and `open` for one that still has to go. */
export const KINDS = [
  /** What failed, why, or what to do about it. */
  'error',
  /** What a person must know before an action that cannot be undone, costs money or gives something away. */
  'warning',
  /** What a person agrees to, or who will read what they enter. */
  'consent',
  /** What is the case now, or why: also why a control is off and what a figure or a list leaves out. */
  'state',
  /** The one sentence of an empty list. */
  'empty',
  /** The next step a person has to take here. */
  'action',
  /** A long heading, label, choice or accessible name. */
  'label',
  /** Only on a page whose purpose is this text (an offer, the security page, the text of a prompt or a file): never an
   *  explanation of a page, a figure, a filter or a control, however long or important. */
  'content',
  /** An explanation that still has to move behind the i symbol or be deleted. */
  'open',
] as const;

/** The data file of one area (`<area>.json`). */
export interface Area {
  /** The catalogs of `src/core/i18n` the area answers for. */
  readonly catalogs: readonly string[];
  /** The exact number of its texts of the kind `open`: a change stands in the diff, and a review refuses a rise. */
  readonly open: number;
  /** The kind of each text, by its key. */
  readonly texts: Readonly<Record<string, string>>;
}

/** What to do about a visible text without an entry: the criterion and where its kinds are defined. */
const RULE =
  'an explanation stands behind the i symbol (C15 of docs/platform/spec/06-web.md section 12.3c), move it into <Info>; ' +
  'for any other text name its kind (KINDS in web/tests/core/explanations/judge.ts)';

const catalogOf = (key: string): string => key.slice(0, key.indexOf('.'));

/** Every point where the data files do not fit the client: `catalogs` are its catalogs, `visible` the keys of the texts
 *  that may explain something and are not only behind the symbol. */
export function problems(
  areas: Readonly<Record<string, Area>>,
  catalogs: readonly string[],
  visible: ReadonlySet<string>,
): readonly string[] {
  const found: string[] = [];
  const files = Object.entries(areas);
  for (const catalog of catalogs) {
    const owners = files.filter(([, area]) => area.catalogs.includes(catalog)).map(([name]) => `${name}.json`);
    if (owners.length === 0) found.push(`catalog ${catalog}: no file names it, add it to the file of its area`);
    if (owners.length > 1) found.push(`catalog ${catalog}: named by ${owners.join(' and ')}, keep one`);
  }
  for (const [name, area] of files) {
    const file = `${name}.json`;
    for (const catalog of area.catalogs) {
      if (!catalogs.includes(catalog)) found.push(`${file}: there is no catalog ${catalog}, remove it`);
    }
    for (const key of visible) {
      if (!area.catalogs.includes(catalogOf(key)) || Object.hasOwn(area.texts, key)) continue;
      found.push(`${file}: ${key} is visible: ${RULE}`);
    }
    for (const [key, kind] of Object.entries(area.texts)) {
      if (!area.catalogs.includes(catalogOf(key))) found.push(`${file}: ${key} is of a catalog of another file`);
      else if (!visible.has(key)) found.push(`${file}: ${key} is gone, short or behind the symbol, remove its entry`);
      if (!KINDS.some((known) => known === kind)) found.push(`${file}: ${key} has the unknown kind "${kind}"`);
    }
    const open = Object.values(area.texts).filter((kind) => kind === 'open').length;
    if (open > area.open) found.push(`${file}: ${open} texts are open, not ${area.open}: move one, never raise "open"`);
    if (open < area.open) found.push(`${file}: only ${open} texts are open, lower "open" from ${area.open} to ${open}`);
  }
  return found;
}
