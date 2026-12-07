// Chunk groups of the production build (06-web.md sections 10.3 and 12.2; decisions WEB-13, HOT-16 and HOT-18). Few,
// larger chunks for the first load: the framework and the app modules of the first load (`$initial`: imported
// statically from the entry) each go into one chunk, so a phone on a slow network does not wait for a cascade of small
// requests. Screens, charts and Markdown are lazy chunks; what only they share stays out of the first load.
//
// The bundler hands the groups absolute module ids. Every rule therefore looks at the path relative to web/: a rule
// on the absolute id (`/src/`) also matched every library when the checkout itself lay below a directory named `src`,
// and the same commit gave other chunks there (HOT-18).
import { isAbsolute, relative, sep } from 'node:path';

export interface ChunkGroup {
  readonly name: string;
  readonly test: (id: string) => boolean;
  readonly priority: number;
  readonly tags?: '$initial'[];
}

const FRAMEWORK = /(?:^|\/)node_modules\/(?:react|react-dom|react-router|react-router-dom|@remix-run|scheduler)\//;
const APP = /^src\//;
/**
 * The lazily loaded parts that keep chunks of their own with their libraries (Markdown, chart) and the
 * platform browser's views (KOR-44) and the views of the settings sections "Mailboxes" (KOR-74) and "Push
 * notifications", which the screens load lazily: in the screens chunk the bundler would turn their
 * lazy import into one of the chunk itself, which the integrity loader cannot place and refuses. The push code
 * (`src/core/push/`) is loaded lazily by the shell of the first load as well (only in a browser with the push worker)
 * and must not pull the screens chunk with it. The terminal view of "Open in browser" (ADR-647: `src/ui/terminal/` with
 * xterm.js, and the SSH client and tunnel only it uses, `src/core/ssh/`, `src/core/terminal/`) is loaded lazily by the
 * session screen in the same way; its button (`screens/session/TerminalAction.tsx`) stays a screen part. The public landing page (06-web.md section 2.4a) and its texts are the
 * first thing an anonymous visitor loads after the first load: a chunk of their own, without the screens of the app.
 */
const LAZY_PARTS =
  /^src\/(?:ui\/(?:task-tabs\/chat\/Markdown\.tsx$|charts\/UPlotChart\.tsx$|browser\/|terminal\/|settings\/sections\/(?:mailboxes|push)\/(?!index\.tsx$)|screens\/landing\/(?!routes\.tsx$))|core\/(?:push\/|ssh\/|terminal\/|i18n\/lazy\/landing\.))/;

/** Path of a module relative to `web` with `/` separators; '' for a virtual module or one outside `web`. */
export function fromWebDir(web: string, id: string): string {
  if (!isAbsolute(id)) return '';
  const path = relative(web, id);
  return path.startsWith('..') || isAbsolute(path) ? '' : path.split(sep).join('/');
}

export function chunkGroups(web: string): ChunkGroup[] {
  const at = (rule: RegExp, except?: RegExp) => (id: string) => {
    const path = fromWebDir(web, id);
    return rule.test(path) && !except?.test(path);
  };
  return [
    { name: 'framework', test: at(FRAMEWORK), priority: 30 },
    { name: 'start', test: at(APP), tags: ['$initial'], priority: 20 },
    // every lazily loaded screen in one chunk (the heavy parts – Markdown, charts – stay apart)
    { name: 'screens', test: at(APP, LAZY_PARTS), priority: 10 },
  ];
}

/** The group with the highest priority whose rule matches `id` (tags aside); for tests. */
export function groupOf(groups: readonly ChunkGroup[], id: string): string | undefined {
  return [...groups].sort((a, b) => b.priority - a.priority).find((group) => group.test(id))?.name;
}
